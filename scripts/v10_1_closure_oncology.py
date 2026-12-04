"""Verify the Primary Oncology source-binding prompt with one synthetic first pass."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from mdt_v10_multi.budget import INPUT_SEPARATOR, StageBoyue
from mdt_v10_multi.evidence import EvidenceAccess
from mdt_v10_multi.models import Preparation
from mdt_v10_multi.pipeline import digest
from mdt_v10_multi.transport import fingerprint
from mdt_v10_multi.validation import validate_refs
from scripts import v10_1_closure_campaign as campaign
from scripts.v10_1_closure_audit import accepted_stage
from scripts.v10_1_closure_campaign import archive


STAGE = 'primary_oncology'
COMPONENT = 'oncology_prompt'


def settings():
    return campaign.settings('handoff_qualified').model_copy(update={
        'max_model_requests': 1, 'max_physical_requests': 1, 'max_recovery_requests': 0,
        'max_input_tokens': 48_000, 'max_total_output_tokens': 16_384, 'max_total_tokens': 64_384,
        'max_request_input_tokens': 32_000, 'max_output_tokens': 16_384, 'wall_time_seconds': 600,
    })


class OncologyRun(campaign.ClosureRun):
    def reserve_after(self, stage):
        return ()


def reconstruct(out, destination, provider, config, signature=None):
    root = out / 'e2e'
    settlement = archive.read(root / 'settlement.json')
    source = root / settlement['run_id']
    ledger = archive.read(source / 'execution.json')
    run = OncologyRun(config, destination, provider, component=COMPONENT, first_request_stage=STAGE,
                      first_request_signature=signature, input_bytes=archive.FIXTURE.read_bytes(),
                      clinical_as_of=ledger['clinical_as_of'], knowledge_cutoff=ledger['knowledge_cutoff'])
    if (ledger['run_id'] != settlement['run_id'] or ledger['source_sha256'] != settlement['source_sha256']
            or ledger['input_sha256'] != run.input_sha256 or ledger['configuration']['external_tools']):
        raise ValueError('E2E source fixture and configuration do not match the requested synthetic scope')
    p_record, p_data = accepted_stage(source, ledger, 'prepare', require_full=False)
    prepared = Preparation.model_validate(p_data)
    run.stages.append(p_record)
    role = source / 'roles' / STAGE
    previous_call = next(call for call in ledger['model_calls'] if call['stage'] == STAGE and call['attempt'] == 1)
    [previous_attempt] = previous_call['transport_attempts']
    [previous_wire] = [receipt for receipt in archive.read(role / 'provider_requests.json')
                       if receipt['logical_request_id'] == previous_call['logical_request_id']]
    frozen = archive.saved_request(source, previous_call)
    _, _, old_context = frozen['prompt'].partition(INPUT_SEPARATOR)
    context = json.loads(old_context)
    if (previous_attempt['outcome_unknown'] or previous_attempt['http_status'] != 200
            or not previous_wire['request_sha256'] == previous_call['request_fingerprint'] == fingerprint(previous_wire['body'])
            or previous_wire['body']['messages'][-1]['content'] != old_context or context['evidence']
            or context['upstream_opinions']):
        raise ValueError('E2E Primary Oncology context is not reproducible with zero external retrieval and empty upstream')
    records = [EvidenceAccess.model_validate(row) for row in archive.read(source / 'sources/retrieval.json')]
    run.retrieval.records = [row for row in records if row.role in {'shared', STAGE}]
    known_p = {span.id for span in run.spans}
    visible_prepared = prepared.model_copy(update={'evidence_tasks': []})
    validate_refs(visible_prepared.model_dump(mode='json'), known_p, set())
    run.write('sources/imported_prepare.json', {
        'origin_run_id': ledger['run_id'], 'input_sha256': run.input_sha256,
        'prepare_output_sha256': p_record.output_sha256, 'prepare_candidate_integrity': p_record.candidate_integrity,
        'previous_primary_request_sha256': previous_wire['request_sha256'], 'source_sha256': ledger['source_sha256'],
        'patient_snapshot_sha256': digest(context['patient_spans']), 'evidence_ids': [],
    })
    run.write('sources/patient.json', run.spans)
    run.write('sources/retrieval.json', run.retrieval.records)
    run.llm.generate = partial(run.llm.generate, allow_structure_retry=False)
    return run, prepared, old_context, previous_wire['body']


def preflight(out, config):
    provider = StageBoyue(config, api_key='offline-preflight')
    with TemporaryDirectory(prefix='ttbm-oncology-preflight-') as temp:
        run, prepared, old_context, old_body = reconstruct(out, Path(temp), provider, config)
        request = archive.capture(run, lambda: run.specialist(STAGE, prepared, ()))
        schema = request['recovery'].contract.schema
        provider.stage = STAGE
        provider.execution_id = '0' * 32
        body = provider._body(schema, request['prompt'])
        if body['messages'][-1]['content'] != old_context:
            raise ValueError('current Primary Oncology request does not preserve the exact prior patient/specialist context')
        if body['messages'][0]['content'] == old_body['messages'][0]['content']:
            raise ValueError('the Primary Oncology prompt under test is unchanged')
        inputs = provider.estimate_input_tokens(response_model=schema, prompt=request['prompt'])
        context = run.budget.context_input_estimate(inputs)
        shortfalls = run.budget._governed_capacity_shortfalls((1, inputs, config.output_limit(STAGE)), ())
        if shortfalls or context > config.input_limit(STAGE):
            raise ValueError(f'Primary Oncology preflight failed: {shortfalls}, context={context}')
        return {'configuration': config.model_dump(mode='json'), 'model': campaign.MODEL, 'endpoint': campaign.ENDPOINT,
                'source_files': campaign.campaign_source_manifest(), 'source_runtime_sha256': run.source_hash,
                'frozen_context_sha256': hashlib.sha256(old_context.encode()).hexdigest(),
                'previous_wire_schema_sha256': digest(old_body['tools'][0]['function']['parameters']),
                'current_wire_schema_sha256': digest(body['tools'][0]['function']['parameters']),
                'old_prompt_sha256': hashlib.sha256(old_body['messages'][0]['content'].encode()).hexdigest(),
                'new_prompt_sha256': hashlib.sha256(body['messages'][0]['content'].encode()).hexdigest(),
                'first_dispatch_input_estimate': inputs, 'first_context_input_estimate': context,
                'first_request_sha256_excluding_execution_identity': campaign.handoff_request_signature(body, provider.execution_id)}


def execute(out):
    config = settings()
    manifest = preflight(out, config)
    prior = [archive.read(out / name / 'settlement.json') for name in campaign.LIVE_TRANSCRIPTS
             if name != COMPONENT and (out / name).exists()]
    spent = sum(row['settled_input_upper'] + row['settled_output_upper'] for row in prior)
    attempted = sum(row['settled_physical_upper'] for row in prior)
    if spent + config.max_total_tokens > campaign.TOKEN_LIMIT or attempted + 1 > campaign.POST_LIMIT:
        raise ValueError('shared campaign cannot reserve the one-POST Oncology window')
    discovery = archive.read(out / 'provider_models.json')
    provider = StageBoyue(config)
    provider.validate_configuration()
    if provider.url != campaign.ENDPOINT or discovery['status'] != 'VERIFIED' or campaign.MODEL not in discovery['available_ids']:
        raise ValueError('live Oncology provider does not match discovery or authorization')
    destination = out / COMPONENT
    destination.mkdir(mode=0o700)
    archive.write(destination / 'preflight.json', manifest)
    archive.write(destination / 'admission.json', {'manifest_sha256': digest(manifest), 'before_tokens_upper': spent,
        'before_physical_attempts': attempted, 'reserved_tokens': config.max_total_tokens,
        'reserved_attempts': 1, 'source_files': manifest['source_files']})
    run, prepared, _, _ = reconstruct(out, destination, provider, config, manifest['first_request_sha256_excluding_execution_identity'])
    result = None
    try:
        run.specialist(STAGE, prepared, ())
        result = run.specialists[-1].record.model_dump(mode='json')
        run.checkpoint('component_completed')
    except Exception as exc:
        run.abort('failed', f'{type(exc).__name__}: {exc}')
        raise
    finally:
        physical, inputs, outputs = run.budget.totals()
        calls = run.budget.calls
        archive.write(destination / 'settlement.json', {'run_id': run.run_dir.name, 'source_sha256': run.source_hash,
            'logical_requests': len(calls), 'physical_attempts': sum(len(call.transport_attempts) for call in calls),
            'settled_physical_upper': physical, 'settled_input_upper': inputs, 'settled_output_upper': outputs,
            'reported_input_tokens': sum(call.input_tokens or 0 for call in calls),
            'reported_output_tokens': sum(call.output_tokens or 0 for call in calls),
            'outcome_unknown': sum(attempt.outcome_unknown for call in calls for attempt in call.transport_attempts),
            'transport_retries': run.budget.transport_retries, 'result': result})
    print(COMPONENT, run.run_dir, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    if not args.execute:
        print(preflight(args.out, settings())['first_context_input_estimate'])
        return
    with (args.out / 'campaign.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        execute(args.out)


if __name__ == '__main__':
    main()
