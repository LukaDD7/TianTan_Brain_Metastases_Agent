"""Audit the exact, previously unsent qualified synthetic handoff draft in a new run."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from mdt_v10_multi.budget import StageBoyue
from mdt_v10_multi.content import specialist_content_problems
from mdt_v10_multi.models import MDTDraft, PharmacyDeltaOutput, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun
from mdt_v10_multi.pharmacy import PharmacyTarget, action_statuses, bind_delta_isolations, complete_checks, delta_targets
from mdt_v10_multi.pipeline import digest
from mdt_v10_multi.safety import assess_chair_readiness
from mdt_v10_multi.transport import fingerprint
from scripts import v10_1_closure_campaign as campaign
from scripts.v10_1_closure_campaign import archive


COMPONENT = 'audit_qualified'
PHARMACY = 'oncology_pharmacy'
AUDITOR = 'evidence_auditor'


def settings():
    return campaign.settings('handoff_qualified').model_copy(update={
        'max_input_tokens': 226_000, 'max_total_output_tokens': 32_768, 'max_total_tokens': 258_768,
        'max_model_requests': 4, 'max_physical_requests': 4, 'max_recovery_requests': 3,
        'max_request_input_tokens': 44_000, 'max_prompt_chars': 240_000,
    })


def accepted_stage(source, ledger, stage, *, require_full=True):
    folder = source / 'roles' / stage
    record_data = archive.read(folder / 'record.json')
    record = RoleExecutionRecord.model_validate(record_data)
    output = archive.read(folder / 'output.json')
    call = ledger['model_calls'][record.call_indices[-1] - 1]
    [attempt] = call['transport_attempts']
    request = next(row for row in archive.read(folder / 'provider_requests.json')
                   if row['logical_request_id'] == call['logical_request_id'])
    raw = source / 'raw' / attempt['attempt_id']
    receipt = archive.read(raw / 'provider_response.json')
    reply = (raw / 'provider_response.body').read_bytes()
    if (record_data not in ledger['stages'] or record.stage != stage
            or record.execution_status != 'completed' or record.candidate_integrity not in (
                ('full',) if require_full else ('full', 'partial'))
            or record.output_sha256 != digest(output) or call['stage'] != stage or call['status'] != 'completed'
            or not call['logical_request_id'] == request['logical_request_id'] == receipt['logical_request_id']
            or not fingerprint(request['body']) == request['request_sha256'] == call['request_fingerprint']
            or receipt['request_sha256'] != call['request_fingerprint'] or receipt['attempt_id'] != attempt['attempt_id']
            or receipt['http_status'] != 200 or receipt['truncated'] or attempt['outcome_unknown']
            or hashlib.sha256(reply).hexdigest() != receipt['response_sha256']):
        raise ValueError(f'{stage} accepted output does not match its qualified run receipt')
    return record, output


def restore(run, out):
    prior = out / 'handoff_qualified'
    settlement = archive.read(prior / 'settlement.json')
    source = prior / settlement['run_id']
    ledger = archive.read(source / 'execution.json')
    saved_refs = archive.read(source / 'roles' / AUDITOR / 'references.json')
    saved_request = archive.read(source / 'roles' / AUDITOR / 'request_1.json')
    initial_data = archive.read(source / 'drafts/initial.json')
    initial = MDTDraft.model_validate(initial_data)
    [unsent] = [record for record in ledger['stages'] if record['stage'] == AUDITOR]
    if (ledger['run_id'] != settlement['run_id'] or ledger['input_sha256'] != run.input_sha256
            or ledger['source_sha256'] != settlement['source_sha256'] or saved_refs['run_id'] != ledger['run_id']
            or not digest(initial) == ledger['selected_draft_sha256'] == saved_refs['draft_sha256']
            or unsent['execution_status'] != 'not_attempted' or unsent['draft_sha256'] != digest(initial)
            or any(call['stage'] == AUDITOR and call['transport_attempts'] for call in ledger['model_calls'])):
        raise ValueError('qualified draft or unsent Auditor scope does not match its finalized receipt')
    prepared = campaign.snapshot(run, run.run_dir, archive.read(out / 'eligible_historical_roles.json'))
    campaign.repaired_radiation(run, out)
    prepare = next(record for record in ledger['stages'] if record['stage'] == 'prepare')
    run.stages.append(RoleExecutionRecord.model_validate(prepare))

    pharmacy_record, pharmacy_data = accepted_stage(source, ledger, PHARMACY)
    pharmacy = SPECIALTY_MODELS[PHARMACY].model_validate(pharmacy_data)
    if specialist_content_problems(pharmacy, PHARMACY):
        raise ValueError('qualified Pharmacy output fails current narrative validation')
    run.specialists.append(SpecialistRun(record=pharmacy_record, opinion=pharmacy))
    reconciliation = archive.read(source / 'roles' / PHARMACY / 'reconciliation.json')
    run.pharmacy_targets = [PharmacyTarget.model_validate(row) for row in reconciliation['targets']]
    if digest(pharmacy.specialty_details.checks) != digest(reconciliation['checks']):
        raise ValueError('qualified Pharmacy checks differ from the reconciliation receipt')
    chair_record, chair_data = accepted_stage(source, ledger, 'orchestrator')
    chair = MDTDraft.model_validate(chair_data)
    delta_record, delta_data = accepted_stage(source, ledger, 'pharmacy_delta')
    if delta_record.draft_sha256 != chair_record.output_sha256:
        raise ValueError('qualified Pharmacy delta did not inspect the prior Chair draft')
    run.delta_targets = delta_targets(chair.actions, run.pharmacy_targets, owner='chair_delta')
    run.delta_checks = complete_checks(PharmacyDeltaOutput.model_validate(delta_data).checks, run.delta_targets,
                                      {item.id: item for item in run.evidence})
    run.delta_attempted = True
    delta_refs = archive.read(source / 'roles/pharmacy_delta/references.json')
    run.delta_isolations = bind_delta_isolations(delta_record.isolated_items, run.delta_targets, delta_refs['targets'])
    targets, checks = run.pharmacy_coverage()
    reconstructed = chair.model_copy(update={'actions': action_statuses(chair.actions, targets, checks)})
    if digest(reconstructed) != digest(initial):
        raise ValueError('qualified Pharmacy delta does not reconstruct the frozen draft')
    run.chair_readiness = assess_chair_readiness(run.specialists, targets, checks)
    run.synthesis_mode = 'final' if run.chair_readiness.final_ready else 'provisional'
    run.write('chair_readiness.json', run.chair_readiness)
    current_payload, current_refs, _ = run.audit_inputs(initial, include_episode_responses=False)
    if (digest(current_payload) != saved_refs['view_sha256'] or current_refs.by_id != saved_refs['targets']
            or {r.record.role: r.record.output_sha256 for r in run.specialists} != saved_refs['specialist_output_hashes']):
        raise ValueError('reconstructed review evidence or reference snapshot differs')
    run.write('sources/imported_qualified_draft.json', {
        'origin_run_id': ledger['run_id'], 'input_sha256': run.input_sha256, 'draft_sha256': digest(initial),
        'source_sha256': ledger['source_sha256'], 'role_output_hashes': saved_refs['specialist_output_hashes'],
        'pharmacy_delta_output_sha256': delta_record.output_sha256,
        'prior_auditor_wire_attempts': 0, 'review_view_sha256': saved_refs['view_sha256'],
        'prior_selected_report_sha256': ledger['report_sha256'],
    })
    return prepared, initial, saved_request


def preflight(out, config):
    provider = StageBoyue(config, api_key='offline-preflight')
    with TemporaryDirectory(prefix='ttbm-qualified-audit-preflight-') as temp:
        run = make_run(out, Path(temp), provider, config)
        _, draft, frozen = restore(run, out)
        request = archive.capture(run, lambda: run.audit(draft, include_episode_responses=False))
        schema = request['recovery'].contract.schema
        provider.stage = AUDITOR
        provider.execution_id = '0' * 32
        body = provider._body(schema, request['prompt'])
        if request['prompt'] != frozen['prompt'] or body['tools'][0]['function']['parameters'] != frozen['schema']:
            raise ValueError('actual audit prompt or wire schema differs from the frozen unsent request')
        estimated = provider.estimate_input_tokens(response_model=schema, prompt=request['prompt'])
        context = run.budget.context_input_estimate(estimated)
        shortfalls = run.budget._governed_capacity_shortfalls((1, estimated, config.output_limit(AUDITOR)), ())
        if shortfalls or context > config.input_limit(AUDITOR):
            raise ValueError(f'Auditor dispatch preflight failed: {shortfalls}, context={context}')
        return {'model': campaign.MODEL, 'endpoint': campaign.ENDPOINT, 'configuration': config.model_dump(mode='json'),
                'source_files': campaign.campaign_source_manifest(), 'draft_sha256': digest(draft),
                'frozen_request_sha256': digest(frozen), 'first_dispatch_input_estimate': estimated,
                'first_context_input_estimate': context, 'source_runtime_sha256': run.source_hash,
                'first_request_sha256_excluding_execution_identity': campaign.handoff_request_signature(body, provider.execution_id)}


def make_run(out, destination, provider, config, signature=None):
    directory = out / 'handoff_qualified'
    prior = archive.read(directory / 'settlement.json')
    ledger = archive.read(directory / prior['run_id'] / 'execution.json')
    return campaign.ClosureRun(config, destination, provider, component='handoff_qualified',
                               first_request_signature=signature, first_request_stage=AUDITOR,
                               input_bytes=archive.FIXTURE.read_bytes(), clinical_as_of=ledger['clinical_as_of'],
                               knowledge_cutoff=ledger['knowledge_cutoff'])


def execute(out):
    config = settings()
    manifest = preflight(out, config)
    rows = [archive.read(out / name / 'settlement.json') for name in campaign.LIVE_TRANSCRIPTS
            if name != COMPONENT and (out / name).exists()]
    spent = sum(row['settled_input_upper'] + row['settled_output_upper'] for row in rows)
    attempted = sum(row['settled_physical_upper'] for row in rows)
    if spent + config.max_total_tokens > campaign.TOKEN_LIMIT or attempted + config.max_physical_requests > campaign.POST_LIMIT:
        raise ValueError('shared campaign lacks room for the Auditor envelope')
    provider = StageBoyue(config)
    provider.validate_configuration()
    discovery = archive.read(out / 'provider_models.json')
    if provider.url != campaign.ENDPOINT or discovery['status'] != 'VERIFIED' or campaign.MODEL not in discovery['available_ids']:
        raise ValueError('live audit provider does not match discovery or authorization')
    destination = out / COMPONENT
    destination.mkdir(mode=0o700)
    archive.write(destination / 'preflight.json', manifest)
    archive.write(destination / 'admission.json', {'manifest_sha256': digest(manifest), 'before_tokens_upper': spent,
        'before_physical_attempts': attempted, 'reserved_tokens': config.max_total_tokens,
        'reserved_attempts': config.max_physical_requests, 'source_files': manifest['source_files']})
    run = make_run(out, destination, provider, config, manifest['first_request_sha256_excluding_execution_identity'])
    result = None
    try:
        prepared, initial, _ = restore(run, out)
        run.write('drafts/initial.json', initial)
        review = run.audit(initial, include_episode_responses=False)
        run.write('drafts/initial_review.json', review)
        draft, final_review = run.revise_once(prepared, initial, review)
        report = run.finalize(prepared, draft, final_review).report
        result = {'report_status': report.status, 'review_status': report.review_status,
                  'selected_draft_sha256': report.selected_draft_sha256, 'selected_review_stage': report.selected_review_stage,
                  'decision_published': report.decision is not None, 'paired_review': run.audit_matches(draft, final_review)}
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
            'transport_retries': run.budget.transport_retries, 'result': result,
            'stages': [stage.model_dump(mode='json') for stage in run.stages]})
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
