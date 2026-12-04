"""Run a single Radiation field repair on the archived synthetic provider reply."""
from __future__ import annotations

import argparse
from copy import deepcopy
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from mdt_v10.llm import LLMCallError
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.pipeline import digest
from mdt_v10_multi.validation import LocalError
from scripts import v10_1_closure_campaign as campaign
from scripts.v10_1_closure_campaign import archive


STAGE = 'radiation'
REPAIR_PATHS = {
    ('patient_findings', 0, 'statement'),
    ('specialty_details', 'prior_irradiation', 0, 'statement'),
}


def settings():
    return MultiConfig(
        budget_mode='governed', model_name=campaign.MODEL, reasoning_effort='low', temperature=0,
        max_input_tokens=48_000, max_total_output_tokens=4_096, max_total_tokens=52_096,
        max_model_requests=1, max_physical_requests=1, max_recovery_requests=0,
        max_request_input_tokens=32_000, max_output_tokens=4_096, max_transport_retries=0,
        request_timeout_seconds=480, wall_time_seconds=600, finalize_reserve_seconds=60,
        external_tools=[], max_http_calls=0, max_tool_calls=0,
    )


def original():
    stage_path = archive.RUN2 / 'roles' / STAGE
    [accepted] = [row for row in archive.read(stage_path / 'candidates.json') if row['status'] == 'accepted']
    index = accepted['attempt'] - 1
    stage_record = archive.read(stage_path / 'record.json')
    ledger = archive.read(archive.RUN2 / 'execution.json')
    call = ledger['model_calls'][stage_record['call_indices'][index] - 1]
    archive.saved_request(archive.RUN2, call)
    response = archive.read(stage_path / 'provider_outputs.json')[index]
    request = archive.read(stage_path / 'provider_requests.json')[index]
    if (request['request_sha256'] != digest(request['body'])
            or call['logical_request_id'] != request['logical_request_id']
            or call['request_fingerprint'] != request['request_sha256']
            or response['expected_function'] != response['returned_function']
            or response['returned_function'] != request['body']['tool_choice']['function']['name']
            or json.loads(response['wire_arguments']) != accepted['value']):
        raise ValueError('archived source reply does not match its provider request and accepted candidate')
    return accepted['value'], request['request_sha256'], digest(response['provider_envelope'])


def remove_empty_episode_shells(run):
    removed = []
    for index, item in enumerate(run.specialists):
        if item.record.role != 'primary_oncology' or item.opinion is None:
            continue
        details = item.opinion.specialty_details
        episodes = []
        for number, row in enumerate(details.episodes):
            if row.model_dump(mode='json', exclude_none=True, exclude_defaults=True).keys() == {'p_refs'}:
                removed.append({'position': number, 'sha256': digest(row), 'p_refs': row.p_refs})
            else:
                episodes.append(row)
        if removed:
            opinion = item.opinion.model_copy(update={'specialty_details': details.model_copy(
                update={'episodes': episodes})})
            record = item.record.model_copy(update={'output_sha256': digest(opinion)})
            run.specialists[index] = item.model_copy(update={'opinion': opinion, 'record': record})
    return removed


def repair_inputs(out):
    candidate, request_hash, response_hash = original()
    patient = archive.FIXTURE.read_bytes()
    with TemporaryDirectory(prefix='ttbm-radiation-repair-') as directory:
        root = Path(directory)
        historical, _ = archive.restore(archive.RUN2, patient, root / 'original')
        config = settings()
        offline = StageBoyue(config, api_key='offline-preflight')
        run = campaign.ClosureRun(config, root, offline, component=STAGE, input_bytes=patient,
                                  clinical_as_of=historical.clinical_as_of,
                                  knowledge_cutoff=historical.knowledge_cutoff)
        eligible = archive.read(out / 'eligible_historical_roles.json')
        prepared = campaign.snapshot(run, root, eligible)
        omitted_shells = remove_empty_episode_shells(run)
        context = archive.capture(run, lambda: run.specialist(STAGE, prepared, tuple(run.specialists)))
    patient_sources = {row['id']: digest(row) for row in context['payload']['patient_spans']}
    repair_sources = {}
    for path in sorted(REPAIR_PATHS):
        row = candidate
        for part in path[:-1]:
            row = row[part]
        repair_sources['/'.join(map(str, path))] = {ref: patient_sources[ref] for ref in row['p_refs']}
    recovery = context['recovery']
    try:
        recovery.submit(candidate)
    except LocalError as exc:
        if {problem.path for problem in exc.problems} != REPAIR_PATHS:
            raise ValueError('current source contract identifies different repair fields') from exc
    else:
        raise ValueError('archived source reply no longer reproduces the target problem')

    patch = recovery.repair
    prompt = patch.prompt(context['prompt'])
    config = settings()
    adapter = StageBoyue(config, api_key='offline-preflight')
    adapter.stage = STAGE
    adapter.execution_id = '0' * 32
    body = adapter._body(patch.schema, prompt)
    estimated = adapter.estimate_input_tokens(response_model=patch.schema, prompt=prompt)
    manifest = {
        'model': campaign.MODEL, 'endpoint': campaign.ENDPOINT,
        'configuration': config.model_dump(mode='json'),
        'input_sha256': sha256(patient).hexdigest(), 'source_files': archive.source_manifest(),
        'repair_probe_sha256': sha256(Path(__file__).read_bytes()).hexdigest(),
        'archived_request_sha256': request_hash, 'archived_provider_envelope_sha256': response_hash,
        'archived_candidate_sha256': digest(candidate),
        'repair_patient_sources': repair_sources,
        'omitted_reference_only_episode_shells': omitted_shells,
        'repair_prompt_sha256': sha256(prompt.encode()).hexdigest(),
        'repair_schema_sha256': digest(body['tools'][0]['function']['parameters']),
        'context_input_estimate': run.budget.context_input_estimate(estimated),
        'repair_fields': [issue.record() for issue in patch.issues],
    }
    if manifest['context_input_estimate'] > config.input_limit(STAGE):
        raise ValueError('the scoped repair exceeds configured context limit')
    return manifest, recovery, prompt, historical


def admit(out, config):
    spent, posts = 0, 0
    reserve_e2e = 'e2e' not in {p.name for p in out.iterdir() if (p / 'settlement.json').is_file()}
    for name in campaign.WINDOWS:
        folder = out / name
        if not folder.is_dir():
            continue
        row = archive.read(folder / 'settlement.json')
        spent += row['settled_input_upper'] + row['settled_output_upper']
        posts += row['physical_attempts']
    e2e = campaign.settings('e2e')
    token_reserve = e2e.max_total_tokens if reserve_e2e else 0
    post_reserve = e2e.max_physical_requests if reserve_e2e else 0
    if (spent + config.max_total_tokens + token_reserve > campaign.TOKEN_LIMIT
            or posts + config.max_physical_requests + post_reserve > campaign.POST_LIMIT):
        raise ValueError('shared campaign lacks room for this repair and its downstream reservation')
    return {'before_tokens_upper': spent, 'before_physical_attempts': posts,
            'e2e_token_reserve': token_reserve, 'e2e_post_reserve': post_reserve,
            'reserved_tokens': config.max_total_tokens, 'reserved_physical_attempts': config.max_physical_requests}


def preserve_other_fields(original, merged):
    restored = deepcopy(merged)
    for path in REPAIR_PATHS:
        before, after = original, restored
        for key in path[:-1]:
            before, after = before[key], after[key]
        after[path[-1]] = before[path[-1]]
    return restored == original


def execute(out, manifest, recovery, prompt, historical):
    config = settings()
    admission = admit(out, config)
    discovery = archive.read(out / 'provider_models.json')
    if discovery['status'] != 'VERIFIED' or campaign.MODEL not in discovery['available_ids']:
        raise ValueError('exact repair model is absent from provider discovery')
    provider = StageBoyue(config)
    provider.validate_configuration()
    if provider.url != campaign.ENDPOINT:
        raise ValueError('configured provider route differs from the repair endpoint')
    destination = out / 'repair'
    destination.mkdir(mode=0o700)
    archive.write(destination / 'admission.json', admission | {'preflight_sha256': digest(manifest)})
    run = campaign.ClosureRun(config, destination, provider, component=STAGE, input_bytes=archive.FIXTURE.read_bytes(),
                              clinical_as_of=historical.clinical_as_of, knowledge_cutoff=historical.knowledge_cutoff)
    patch = recovery.repair
    run.provider.stage = run.active_stage = STAGE
    run._response_start = len(run.provider.responses)
    parameters = run.provider._parameters(patch.schema)
    run.budget.start_stage(STAGE, parameters, ())
    run.budget.operation = 'field_repair'
    run.write('roles/radiation/request_1.json', {'prompt': prompt, 'schema': parameters})
    run.write('roles/radiation/archived_candidate.json', recovery.submitted)
    result = None
    failure = None
    unchanged = False
    plans_unchanged = None

    def validate(value):
        return recovery.submit(value.model_dump(mode='json', exclude_unset=True), repair=patch, last=True)

    try:
        result = run.llm.generate(stage=STAGE, response_model=patch.schema, prompt=prompt,
                                  validate_output=validate, allow_structure_retry=False)
        unchanged = preserve_other_fields(recovery.submitted, recovery.merged)
        if not unchanged:
            raise ValueError('scoped repair changed unrelated clinical content')
        old = next(record.opinion for record in historical.specialists if record.record.role == STAGE)
        plans_unchanged = result.specialty_details.plans == old.specialty_details.plans
        run.write('roles/radiation/output.json', result)
    except LLMCallError as exc:
        failure = f'{type(exc).__name__}: {exc}'
    finally:
        run.write('roles/radiation/recovery.json', {
            'archived_candidate': recovery.submitted, 'validation_attempts': recovery.attempts,
            'provider_candidates': run.llm.candidates, 'provider_outputs': run.provider.responses,
            'preserved_all_unedited_fields': unchanged, 'retained_isolated_items': recovery.isolated,
            'accepted_canonical_sha256': digest(result) if result is not None else None,
            'failure': failure,
        })
        run.checkpoint()
        physical, inputs, outputs = run.budget.totals()
        calls = run.budget.calls
        archive.write(destination / 'settlement.json', {
            'run_id': run.run_dir.name, 'source_sha256': run.source_hash, 'logical_requests': len(calls),
            'physical_attempts': sum(len(call.transport_attempts) for call in calls),
            'settled_physical_upper': physical, 'settled_input_upper': inputs, 'settled_output_upper': outputs,
            'model_usage': [call.model_dump(mode='json') for call in calls],
            'transport_retries': run.budget.transport_retries,
            'status': ('failed' if result is None else 'partial' if recovery.isolated else 'accepted'),
            'preserved_all_unedited_fields': unchanged, 'radiation_plans_preserved': plans_unchanged,
            'clinical_correctness': 'REQUIRES CLINICAL REVIEW', 'failure': failure,
        })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--execute', action='store_true')
    args = parser.parse_args()
    os.umask(0o077)
    manifest, recovery, prompt, historical = repair_inputs(args.out)
    path = args.out / 'repair_preflight.json'
    if not args.execute:
        if path.exists():
            if archive.read(path) != manifest:
                raise ValueError('repair preflight differs from the frozen manifest')
        else:
            archive.write(path, manifest)
        print(manifest['repair_fields'], manifest['context_input_estimate'])
        return
    if archive.read(path) != manifest:
        raise ValueError('repair preflight differs from the frozen manifest')
    with (args.out / 'campaign.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        execute(args.out, manifest, recovery, prompt, historical)


if __name__ == '__main__':
    main()
