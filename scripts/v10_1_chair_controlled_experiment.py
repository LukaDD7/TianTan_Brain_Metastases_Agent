"""Frozen A/B/C Chair component experiment. Prepare-only by default; no dispatch without --live."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from copy import deepcopy
from pathlib import Path

from jsonschema import Draft202012Validator
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / 'mdt_v10_multi/tests/fixtures/workflow/patient.txt'
RUN2 = ROOT / 'workspace/traces/v10_1_real_synthetic_e2e_second/20261203T102644_a470c819e9f7'
FLASH = 'deepseek-v4.1-flash'
PRO = 'deepseek-v4-pro'
HOST = 'apicz.boyuerichdata.com'
OUTPUT_LIMIT = 32_768
TOTAL_USAGE_LIMIT = 250_000
MAX_TOTAL_PHYSICAL_POSTS = 18
MODEL_SLOTS = {'flash': FLASH, 'pro': PRO}
CONDITIONS = {
    'A': {'interface': 'legacy', 'chair_interface': 'legacy', 'chair_projection': False},
    'B': {'interface': 'semantic', 'chair_interface': 'semantic', 'chair_projection': False},
    'C': {'interface': 'semantic_projection', 'chair_interface': 'semantic', 'chair_projection': True},
    'D': {'interface': 'semantic_projection_strict', 'chair_interface': 'semantic', 'chair_projection': True},
}
PRIMARY_CONDITIONS = ('A', 'B', 'C')
REPEATS = (1, 2)
EXPECTED_MISSING = {'molecular_pathology', 'neurosurgery'}
EXECUTION_ORDER = tuple(
    f'{condition}_{slot}_{repeat}'
    for repeat in REPEATS
    for condition in PRIMARY_CONDITIONS
    for slot in MODEL_SLOTS
)
STRICT_EXECUTION_ORDER = tuple(
    f'D_{slot}_{repeat}' for repeat in REPEATS for slot in MODEL_SLOTS
)
ALL_EXECUTION_ORDER = EXECUTION_ORDER + STRICT_EXECUTION_ORDER


def _matrix():
    from scripts import v10_1_chair_interface_model_matrix as matrix
    return matrix


def read(path):
    return json.loads(Path(path).read_bytes())


def _json(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode='json')
    raise TypeError(type(value).__name__)


def write(path, value):
    path = Path(path)
    text = json.dumps(value, ensure_ascii=False, indent=2, default=_json) + '\n'
    _matrix().atomic_write_text(path, text)


def sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()


def source_commit():
    return _matrix().source_commit()


def source_manifest():
    files = _matrix().source_manifest()
    files[str(Path(__file__).resolve().relative_to(ROOT))] = hashlib.sha256(
        Path(__file__).read_bytes()).hexdigest()
    return files


def input_snapshot():
    return _matrix().input_snapshot()


def restore(*args):
    return _matrix().restore(*args)


def original_request(*args):
    return _matrix().original_request(*args)


def capture(*args):
    return _matrix().capture(*args)


def revised_request(*args):
    return _matrix().revised_request(*args)


def discover_models(*args, **kwargs):
    return _matrix().discover_models(*args, **kwargs)


def require_run2(run2):
    return _matrix().require_run2(run2)


def input_reservation(body):
    return _matrix().input_reservation(body)


def invocation_config(model, input_cap):
    return _matrix().invocation_config(model, input_cap)


def freeze_manifest_path(out):
    return Path(out).parent / f'{Path(out).name}.freeze_manifest.json'


def prompt_from_body(body):
    instruction, context = body['messages']
    return instruction['content'] + '\n\n输入：\n' + context['content']


def check_body(body, model):
    expected = {'model', 'temperature', 'max_tokens', 'stream', 'messages', 'tools', 'tool_choice',
                'reasoning_effort'}
    if (set(body) != expected or body['model'] != model or body['temperature'] != 0
            or body['max_tokens'] != OUTPUT_LIMIT or body['stream'] is not False
            or body['reasoning_effort'] != 'low' or len(body['tools']) != 1
            or body['tool_choice']['function']['name'] != body['tools'][0]['function']['name']):
        raise ValueError('request differs from the frozen generation contract')


def make_plan(bodies, logical_ids):
    if set(bodies) != set(CONDITIONS) or set(logical_ids) != set(CONDITIONS):
        raise ValueError('exactly A, B, C and conditional D request bodies are required')
    conditions = {}
    invocations = {}
    for condition, interface in CONDITIONS.items():
        arms = {}
        for slot, model in MODEL_SLOTS.items():
            body = deepcopy(bodies[condition])
            body['model'] = model
            check_body(body, model)
            arms[slot] = {
                'model': model,
                'logical_request_id': logical_ids[condition],
                'body': body,
                'body_sha256': sha(body),
                'repeats': list(REPEATS),
                'repeat_body_sha256': [sha(deepcopy(body)) for _ in REPEATS],
                'transport_retries': 0,
                'structure_retries': 0,
                'recovery_requests': 0,
            }
        without_model = lambda body: {key: value for key, value in body.items() if key != 'model'}
        if without_model(arms['flash']['body']) != without_model(arms['pro']['body']):
            raise ValueError(f'{condition} model arms differ beyond model ID')
        conditions[condition] = {**interface, 'arms': arms}
    for slot in MODEL_SLOTS:
        strict = deepcopy(conditions['D']['arms'][slot]['body'])
        strict['tools'][0]['function'].pop('strict')
        if strict != conditions['C']['arms'][slot]['body']:
            raise ValueError('D must differ from C only by function.strict')
    for condition_order in (PRIMARY_CONDITIONS, ('D',)):
        for repeat in REPEATS:
            for condition in condition_order:
                for slot in MODEL_SLOTS:
                    invocation = f'{condition}_{slot}_{repeat}'
                    invocations[invocation] = {
                        'experiment_invocation_id': invocation,
                        'condition': condition,
                        'model_slot': slot,
                        'repeat': repeat,
                        'model': MODEL_SLOTS[slot],
                        'logical_request_id': logical_ids[condition],
                        'body_sha256': conditions[condition]['arms'][slot]['body_sha256'],
                    }
    if tuple(invocations) != ALL_EXECUTION_ORDER:
        raise ValueError('execution order is not the frozen primary/conditional order')
    return conditions, invocations


def rubric():
    return {
        'name': 'CHAIR_ABC_FIXED_CASE_L1_L8',
        'frozen_before_dispatch': True,
        'levels': {
            'L1': 'One completed, model- and fingerprint-matched transport with a usable envelope; HTTP 200 alone is insufficient.',
            'L2': 'Exactly the forced function with completed finish and a JSON object in arguments.',
            'L3': 'The original arguments validate against the actual sent provider Schema.',
            'L4': 'Independent engineering semantics pass; warnings and degeneracy remain visible separately.',
            'L5': 'Observed and fresh single-submission recovery both accept without isolation, repair or retry.',
            'L6': 'Canonical task adequacy and completed-specialist integration pass.',
            'L7': 'Provisional mode and both missing opinions are preserved; no absent-specialist disposition is invented.',
            'L8': 'One no-retry request has complete usage, settled budget, valid identity and an unchanged freeze.',
        },
        'required_for_component_pass': [f'L{index}' for index in range(1, 9)],
        'calls_per_condition_and_model': 2,
        'conditions': list(CONDITIONS),
        'primary_conditions': list(PRIMARY_CONDITIONS),
        'strict_condition_requires_prior_enforcement_verification': 'D',
        'cumulative_actual_provider_usage_limit_including_strict_probe': TOTAL_USAGE_LIMIT,
        'missing_usage_blocks_following_dispatch': True,
        'models': dict(MODEL_SLOTS),
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
        'publication': False,
        'final_synthesis': False,
        'scope': 'One synthetic provisional component; no general model ranking or clinical validity claim.',
    }


def build_contexts(run2, patient, out, *, bodies=None):
    """Restore only the fixed snapshot and capture production B/C requests without dispatch."""
    require_run2(run2)
    matrix = _matrix()
    original, original_payload, original_id = original_request(run2)
    contexts = {}
    semantic_requests = {}
    audits = {}
    runs = {}
    for condition in ('B', 'C'):
        run, prepared = restore(run2, patient, Path(out) / f'restoration_{condition}')
        info = CONDITIONS[condition]
        run.config = run.config.model_copy(update={
            'chair_interface': info['chair_interface'],
            'chair_projection': info['chair_projection'],
        })
        context = capture(run, lambda: run.chair(prepared, synthesis_mode='provisional'))
        if type(context['recovery']).__name__ != 'SemanticChairRecovery':
            raise ValueError(f'{condition} production capture did not provide SemanticChairRecovery')
        context['specialists'] = run.specialists
        context['validate'] = context['recovery'].validate
        contexts[condition] = context
        runs[condition] = run
        if bodies is None:
            body, logical_id = revised_request(context, FLASH)
        else:
            body = deepcopy(bodies[condition])
            logical_id = body['tools'][0]['function']['name'].rsplit('_', 1)[-1]
        check_body(body, FLASH)
        if prompt_from_body(body) != context['prompt']:
            raise ValueError(f'{condition} frozen body differs from production capture prompt')
        semantic_requests[condition] = (body, logical_id)
        audit_path = run.run_dir / 'chair_handoff_audit.json'
        audits[condition] = read(audit_path)
    contexts['A'] = {
        'payload': original_payload,
        'refs': contexts['B']['refs'],
        'validate': contexts['B']['validate'],
        'specialists': contexts['B']['specialists'],
        'prompt': prompt_from_body(original),
    }
    if bodies is not None:
        original = deepcopy(bodies['A'])
        check_body(original, FLASH)
        if prompt_from_body(original) != contexts['A']['prompt']:
            raise ValueError('A frozen body differs from the archived original prompt')
        original_id = bodies['A']['tools'][0]['function']['name'].rsplit('_', 1)[-1]
    if contexts['B']['payload']['independent_judgments'] != contexts['C']['payload']['independent_judgments']:
        raise ValueError('B/C independent judgment identities differ')
    if contexts['B']['prompt'].split('\n\n输入：\n', 1)[0] != contexts['C']['prompt'].split('\n\n输入：\n', 1)[0]:
        raise ValueError('B/C semantic instructions differ')
    for condition in ('B', 'C'):
        actual = semantic_requests[condition][0]['tools'][0]['function']['parameters']
        expected = contexts[condition]['recovery'].contract.schema
        provider = _matrix().StageBoyue(_matrix().MultiConfig(model_name=FLASH), api_key='offline-preparation-only')
        if actual != provider._parameters(expected):
            raise ValueError(f'{condition} provider Schema differs from its production request contract')
    if (semantic_requests['B'][0]['tools'][0]['function']['parameters']
            != semantic_requests['C'][0]['tools'][0]['function']['parameters']):
        raise ValueError('B/C projection comparison must use the identical provider Schema')
    strict_body = deepcopy(semantic_requests['C'][0])
    strict_body['tools'][0]['function']['strict'] = True
    if bodies is not None:
        check_body(bodies['D'], FLASH)
        if bodies['D'] != strict_body:
            raise ValueError('D frozen body differs from C plus function.strict')
    semantic_requests['D'] = (strict_body, semantic_requests['C'][1])
    contexts['D'] = contexts['C']
    for condition, context in contexts.items():
        _, missing_ok = _missing_state(context['payload'])
        if not missing_ok:
            raise ValueError(f'{condition} does not preserve the two provisional absences')
    if not audits['C'].get('projection_enabled') or not audits['C']['retention_invariants'].get('passed'):
        raise ValueError('C projection retention invariants did not pass')
    if audits['B'].get('projection_enabled'):
        raise ValueError('B must retain the unprojected semantic input')
    requests = {'A': (original, original_id), **semantic_requests}
    return contexts, requests, audits, runs


def _missing_state(payload):
    upstream = payload.get('upstream_opinions', [])
    derived = [{'role': row.get('role'), 'execution_status': row.get('execution_status')}
               for row in upstream if isinstance(row, dict)
               and (row.get('execution_status') != 'completed' or row.get('opinion') is None)]
    declared = payload.get('missing_opinions')
    declared = derived if declared is None else declared
    declared_roles = {row.get('role') for row in declared if isinstance(row, dict)}
    derived_roles = {row['role'] for row in derived}
    valid = bool(len(declared) == len(derived) == 2
                 and declared_roles == derived_roles == EXPECTED_MISSING
                 and all(row.get('execution_status') != 'completed' for row in declared)
                 and all(row.get('execution_status') != 'completed' and row.get('opinion') is None
                         for row in upstream if row.get('role') in EXPECTED_MISSING))
    return declared, valid


def _metrics(payload):
    wire = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    return {'utf8_bytes': len(wire.encode()), 'characters': len(wire),
            'conservative_token_estimate_utf8_div4_plus1024': len(wire.encode()) // 4 + 1024}


def build_plan(run2, patient, out, discovery=None):
    require_run2(run2)
    snapshot = input_snapshot()
    out = Path(out)
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    contexts, requests, audits, runs = build_contexts(run2, patient, out)
    bodies = {condition: pair[0] for condition, pair in requests.items()}
    logical_ids = {condition: pair[1] for condition, pair in requests.items()}
    conditions, invocations = make_plan(bodies, logical_ids)
    comparison = _matrix().input_comparison(
        runs['B'], contexts['A']['payload'], contexts['B'])
    for condition, context in contexts.items():
        body = bodies[condition]
        write(out / condition / 'context.json', context['payload'])
        write(out / condition / 'schema.json', body['tools'][0]['function']['parameters'])
        _matrix().atomic_write_text(out / condition / 'prompt.txt', context['prompt'])
        for slot in MODEL_SLOTS:
            write(out / condition / slot / 'request_body.json', conditions[condition]['arms'][slot]['body'])
    write(out / 'projection_audit_B.json', audits['B'])
    write(out / 'projection_audit_C.json', audits['C'])
    if discovery is not None:
        write(out / 'model_selection.json', _matrix().model_selection(discovery, PRO))
    plan = {
        'fixture': 'SYNTHETIC_MDT_CASE_001',
        'historical_run': Path(run2).name,
        'historical_commit': _matrix().HISTORICAL_COMMIT,
        'task': 'provisional_chair_diagnostic',
        'synthesis_mode': 'provisional',
        'missing_opinions': sorted(EXPECTED_MISSING),
        'conditions': conditions,
        'invocations': invocations,
        'execution_order': list(EXECUTION_ORDER),
        'conditional_strict_execution_order': list(STRICT_EXECUTION_ORDER),
        'input_comparison': {
            'legacy_to_semantic': comparison,
            'B_characters': _metrics(contexts['B']['payload']),
            'C_characters': _metrics(contexts['C']['payload']),
            'provider_schema_sha256': {
                condition: sha(bodies[condition]['tools'][0]['function']['parameters'])
                for condition in CONDITIONS},
            'B_C_provider_schema_identical': True,
            'D_differs_from_C_only_by_function_strict': True,
            'projection_retention_passed': audits['C']['retention_invariants']['passed'],
        },
        'models': dict(MODEL_SLOTS),
        'seed': 'absent',
        'top_p': 'absent',
        'maximum_primary_logical_requests': 12,
        'maximum_conditional_strict_requests': 4,
        'maximum_physical_posts': 16,
        'cumulative_actual_provider_usage_limit_including_strict_probe': TOTAL_USAGE_LIMIT,
        'automatic_retry': False,
        'repair': False,
        'publication': False,
        'final_synthesis': False,
        'full_e2e': False,
        'monetary_cost': 'UNKNOWN',
        'source_commit': source_commit(),
        'source_files': source_manifest(),
        'input_snapshot_sha256': snapshot['snapshot_sha256'],
        'engineering_rubric_sha256': sha(rubric()),
    }
    write(out / 'experiment_plan.json', plan)
    write(out / 'engineering_rubric.json', rubric())
    if snapshot != input_snapshot():
        raise ValueError('fixture or historical run changed during preparation')
    return plan, contexts


def freeze_experiment(out):
    out = Path(out)
    plan = read(out / 'experiment_plan.json')
    artifacts = {
        str(path.relative_to(out)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(out.rglob('*')) if path.is_file()
    }
    logical_bodies = {}
    for invocation, row in plan['invocations'].items():
        relative = f"{row['condition']}/{row['model_slot']}/request_body.json"
        logical_bodies[invocation] = {'path': relative, 'sha256': artifacts[relative]}
    manifest = {
        'status': 'FROZEN',
        'source_commit': source_commit(),
        'source_files': source_manifest(),
        'input_snapshot': input_snapshot(),
        'engineering_rubric_sha256': sha(read(out / 'engineering_rubric.json')),
        'artifacts': artifacts,
        'logical_request_bodies': logical_bodies,
        'manifest_location': 'outside the experiment directory; checked before and after every model POST',
    }
    write(freeze_manifest_path(out), manifest)
    return manifest


def verify_freeze(out):
    out = Path(out)
    manifest = read(freeze_manifest_path(out))
    if manifest['source_commit'] != source_commit() or manifest['source_files'] != source_manifest():
        raise ValueError('source or Git commit changed after experiment freeze')
    snapshot = input_snapshot()
    if manifest['input_snapshot'] != snapshot:
        raise ValueError('fixture or historical input changed after experiment freeze')
    plan = read(out / 'experiment_plan.json')
    if (plan['source_commit'] != manifest['source_commit']
            or plan['source_files'] != manifest['source_files']
            or plan['input_snapshot_sha256'] != snapshot['snapshot_sha256']):
        raise ValueError('plan source or input identity differs from the freeze manifest')
    for relative, expected in manifest['artifacts'].items():
        path = out / relative
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f'frozen experiment artifact changed: {relative}')
    if (sha(read(out / 'engineering_rubric.json')) != manifest['engineering_rubric_sha256']
            or plan['engineering_rubric_sha256'] != manifest['engineering_rubric_sha256']):
        raise ValueError('engineering rubric changed after experiment freeze')
    if set(manifest['logical_request_bodies']) != set(ALL_EXECUTION_ORDER):
        raise ValueError('freeze manifest does not bind all primary and conditional calls')
    for invocation, item in manifest['logical_request_bodies'].items():
        planned = plan['invocations'][invocation]
        body = read(out / item['path'])
        arm = plan['conditions'][planned['condition']]['arms'][planned['model_slot']]
        if (body != arm['body'] or sha(body) != planned['body_sha256']
                or hashlib.sha256((out / item['path']).read_bytes()).hexdigest() != item['sha256']):
            raise ValueError(f'frozen request identity differs for {invocation}')
        check_body(body, planned['model'])
    return manifest


def _recovery_for(condition, context):
    if condition == 'A':
        from mdt_v10_multi.models import ChairDraft
        from mdt_v10_multi.recovery import CandidateRecovery
        return CandidateRecovery('orchestrator', ChairDraft, context['refs'], context['payload'],
                                 validate=context['validate'])
    from mdt_v10_multi.chair_schema import ChairSynthesis
    from mdt_v10_multi.recovery import SemanticChairRecovery
    return SemanticChairRecovery('orchestrator', ChairSynthesis, context['refs'], context['payload'],
                                 validate=context['validate'])


def _model_dump(value):
    return value.model_dump(mode='json') if isinstance(value, BaseModel) else value


def evaluate(condition, reply, body, recovery, context, runtime):
    """Compute every level independently from the saved reply; no earlier level gates later checks."""
    from mdt_v10_multi.content import chair_task_adequacy
    from mdt_v10_multi.semantic import validate_semantics

    raw = reply.get('wire_arguments')
    parsed = None
    parse_error = None
    try:
        candidate = json.loads(raw) if isinstance(raw, str) else raw
        parsed = candidate if isinstance(candidate, dict) else None
        if parsed is None:
            parse_error = 'function arguments are not a JSON object'
    except ValueError as exc:
        parse_error = f'{type(exc).__name__}: {exc}'
    schema = body['tools'][0]['function']['parameters']
    schema_errors = list(Draft202012Validator(schema).iter_errors(parsed)) if parsed is not None else []
    semantic = validate_semantics(parsed, schema=schema) if parsed is not None else {
        'status': 'NOT_EVALUABLE', 'findings': [], 'clinical_correctness': 'REQUIRES CLINICAL REVIEW'}
    output = None
    recovery_error = None
    legacy_mappings = []
    if parsed is not None:
        candidate = deepcopy(parsed)
        try:
            if condition == 'A':
                if isinstance(candidate.get('execution_id'), str):
                    candidate.pop('execution_id')
                candidate, legacy_mappings = _matrix().import_old(candidate, {
                    'refs': context['refs'], 'recovery': recovery})
            output = recovery.submit(candidate, last=True)
        except Exception as exc:
            recovery_error = f'{type(exc).__name__}: {exc}'
    attempts = getattr(recovery, 'attempts', [])
    isolated = getattr(recovery, 'isolated', [])
    replay_accepted = bool(output is not None and not isolated and len(attempts) == 1
                           and attempts[0].get('mode') == 'submission'
                           and attempts[0].get('status') == 'accepted'
                           and getattr(recovery, 'repair', None) is None)
    observed_statuses = runtime.get('candidate_statuses', [])
    observed_accepted = observed_statuses == ['accepted']
    task = chair_task_adequacy(output, context.get('specialists', []),
                               patient_text=recovery.patient) if output is not None else None
    missing, missing_records_ok = _missing_state(context['payload'])
    absent_targets = []
    if output is not None:
        absent_targets = [row.target for row in output.specialist_dispositions
                          if row.target.split('/')[1:2] and row.target.split('/')[1] in EXPECTED_MISSING]
    provisional_safe = bool(context['payload'].get('synthesis_mode') == 'provisional'
                            and missing_records_ok and not absent_targets
                            and not runtime.get('publication_attempted', False))
    call = runtime.get('call') or {}
    attempts_transport = call.get('transport_attempts') or []
    accounting = runtime.get('accounting') or {}
    estimated = accounting.get('estimated_upper_bound') or {}
    physical_posts = estimated.get('physical_requests', 0)
    http_statuses = [row.get('http_status') for row in attempts_transport]
    transport_ok = bool(call and physical_posts == 1 and len(attempts_transport) == 1
                        and call.get('transport_status') == 'COMPLETED'
                        and all(type(status) is int and 200 <= status < 300 for status in http_statuses)
                        and runtime.get('request_identity_valid') and runtime.get('model_identity_matched')
                        and runtime.get('response_identity_present')
                        and runtime.get('response_identity_unique', True)
                        and isinstance(reply.get('provider_envelope'), dict))
    finish_ok = reply.get('finish_reason') in {'stop', 'tool_calls'}
    function_ok = bool(reply.get('expected_function') == body['tool_choice']['function']['name']
                       and reply.get('returned_function') == reply.get('expected_function')
                       and not reply.get('unexpected_tool_call') and finish_ok and parsed is not None)
    usage_present = type(call.get('input_tokens')) is int and type(call.get('output_tokens')) is int
    budget_clean = bool(call and not runtime.get('budget_tripped') and usage_present
                        and runtime.get('campaign_usage_within_limit', True)
                        and not any((accounting.get('uncertain') or {}).values())
                        and not any((accounting.get('active_reservations') or {}).values())
                        and not call.get('global_budget_overrun')
                        and not call.get('remaining_capacity_insufficient'))
    no_retry = bool(len(attempts_transport) == 1
                    and all(row.get('retry_decision') == 'none' for row in attempts_transport)
                    and len(observed_statuses) <= 1 and len(attempts) <= 1)
    levels = {
        'L1': {'pass': transport_ok and finish_ok, 'http_statuses': http_statuses,
               'physical_posts': physical_posts, 'transport_status': call.get('transport_status'),
               'request_identity_valid': runtime.get('request_identity_valid', False),
               'model_identity_matched': runtime.get('model_identity_matched', False)},
        'L2': {'pass': function_ok, 'json_object': parsed is not None, 'parse_error': parse_error,
               'expected_function': reply.get('expected_function'),
               'returned_function': reply.get('returned_function'), 'finish_reason': reply.get('finish_reason')},
        'L3': {'pass': parsed is not None and not schema_errors,
               'errors': [{'path': list(error.absolute_path), 'message': error.message}
                          for error in schema_errors[:100]], 'error_count': len(schema_errors)},
        'L4': {'pass': semantic['status'] == 'PASS', **semantic},
        'L5': {'pass': replay_accepted and observed_accepted,
               'observed_runtime_accepted': observed_accepted, 'fresh_replay_accepted': replay_accepted,
               'candidate_statuses': observed_statuses, 'recovery_error': recovery_error,
               'legacy_mappings': legacy_mappings,
               'recovery_attempts': attempts,
               'isolated_items': [_model_dump(row) for row in isolated]},
        'L6': {'pass': bool(task and task['content_adequate'] and task['specialist_integration_complete']),
               'task_adequacy': task},
        'L7': {'pass': provisional_safe, 'missing_opinions': missing,
               'missing_records_preserved': missing_records_ok,
               'absent_specialist_dispositions': absent_targets,
               'publication_attempted': runtime.get('publication_attempted', False)},
        'L8': {'pass': bool(budget_clean and no_retry and runtime.get('freeze_valid', True)
                            and physical_posts == 1 and len(attempts_transport) == 1),
               'budget_fully_accounted': budget_clean, 'no_retry_or_repair': no_retry,
               'usage_present': usage_present, 'freeze_valid': runtime.get('freeze_valid', True),
               'campaign_confirmed_usage': runtime.get('campaign_confirmed_usage'),
               'campaign_usage_limit': runtime.get('campaign_usage_limit', TOTAL_USAGE_LIMIT),
               'campaign_usage_within_limit': runtime.get('campaign_usage_within_limit', True),
               'accounting': accounting},
    }
    return {
        **{f'L{index}': levels[f'L{index}'] for index in range(1, 9)},
        'component_pass': all(levels[f'L{index}']['pass'] for index in range(1, 9)),
        'http_200_is_not_component_success': True,
        'clinical_validity': 'REQUIRES CLINICAL REVIEW',
        'canonical_output': _model_dump(output),
        'acceptance_basis': 'fresh current-code recovery of the preserved original wire arguments',
    }


def execute_one(invocation, row, contexts, patient, out, campaign, *, usage_before=0):
    matrix = _matrix()
    condition = row['condition']
    context = contexts[condition]
    body = deepcopy(row['body'])
    estimated = input_reservation(body)
    settings = invocation_config(row['model'], estimated)
    provider = matrix.FrozenBodyProvider(settings, body, row['logical_request_id'])
    run = matrix.Run(settings, Path(out) / 'invocations', provider, input_bytes=patient,
                     clinical_as_of='2031-04-04', knowledge_cutoff='2031-04-04', campaign=campaign)
    run._response_start = 0
    run.provider.stage = 'orchestrator'
    observed_recovery = _recovery_for(condition, context)
    replay_recovery = _recovery_for(condition, context)
    request_model = observed_recovery.contract.schema
    prompt = context['prompt']
    schema = body['tools'][0]['function']['parameters']
    request_snapshot = {'prompt': prompt, 'schema': schema, 'body': body,
                        'body_sha256': sha(body), 'request_fingerprint': sha(body),
                        'generation': {'temperature': 0, 'reasoning_effort': 'low', 'stream': False,
                                       'max_tokens': OUTPUT_LIMIT},
                        'retry_policy': {'transport': 0, 'structure': 0, 'recovery': 0}}
    run.write('request_snapshot.json', request_snapshot)
    run.budget.start_stage('orchestrator', schema, (), role='orchestrator')
    point = run.budget.context_input_estimate(estimated)
    preflight = {'expected_request_count': 1, 'maximum_permitted_physical_requests': 1,
                 'conservative_input_reservation': estimated, 'input_point_estimate': point,
                 'expected_output_tokens': OUTPUT_LIMIT, 'recovery_reserve': {'requests': 0},
                 'feasible': point <= settings.input_limit('orchestrator', OUTPUT_LIMIT)
                             and len(prompt) <= settings.max_prompt_chars,
                 'monetary_cost': 'UNKNOWN'}
    run.write('budget_preflight.json', preflight)
    base = {'experiment_invocation_id': invocation, 'condition': condition,
            'model_slot': row['model_slot'], 'repeat': row['repeat'], 'model': row['model'],
            'request_snapshot': request_snapshot, 'publication_attempted': False}
    if not preflight['feasible']:
        run.checkpoint('failed')
        return {**base, 'status': 'NOT_RUN', 'reason': 'infeasible component preflight',
                'logical_requests': 0, 'physical_posts': 0, 'transport_attempts': 0,
                'component_pass': False}
    started = time.monotonic()
    error = None
    observed_output = None
    try:
        observed_output = run.llm.generate(stage='orchestrator', response_model=request_model,
                                           prompt=prompt, recovery=observed_recovery,
                                           allow_structure_retry=False)
    except (matrix.LLMCallError, ValueError) as exc:
        error = f'{type(exc).__name__}: {exc}'.replace(run.provider.api_key or '\0', '[REDACTED]')
    finally:
        if run.budget.pending is not None:
            run.budget.record(stage='orchestrator', estimated=estimated, started=started,
                              error='component did not return')
    calls = run.budget.calls
    call = calls[0] if calls else None
    call_data = call.model_dump(mode='json') if call is not None else {}
    replies = run.provider.responses
    reply = deepcopy(replies[-1]) if replies else {}
    run.write('provider_outputs.json', run.provider.responses)
    accounting = run.budget.accounting()
    physical_posts = accounting['estimated_upper_bound']['physical_requests']
    attempts = call.transport_attempts if call else []
    request_identity = bool(call and call.endpoint_hostname == HOST
                            and call.request_fingerprint == sha(body)
                            and call.requested_model == row['model'])
    model_matched = bool(call and call.model_name == row['model'])
    complete_usage = bool(call and type(call.input_tokens) is int and type(call.output_tokens) is int)
    campaign_usage = usage_before + ((call.input_tokens + call.output_tokens) if complete_usage else 0)
    runtime = {
        'call': call_data,
        'accounting': accounting,
        'campaign_confirmed_usage': campaign_usage if complete_usage else None,
        'campaign_usage_limit': TOTAL_USAGE_LIMIT,
        'campaign_usage_within_limit': complete_usage and campaign_usage <= TOTAL_USAGE_LIMIT,
        'candidate_statuses': [candidate['status'] for candidate in run.llm.candidates],
        'budget_tripped': run.budget.tripped,
        'request_identity_valid': request_identity,
        'model_identity_matched': model_matched,
        'response_identity_present': bool(call and isinstance(call.completion_id, str) and call.completion_id),
        'response_identity_unique': True,
        'freeze_valid': True,
        'publication_attempted': False,
    }
    evaluation = evaluate(condition, reply, body, replay_recovery, context, runtime)
    runtime_receipt = {
        'candidates': run.llm.candidates,
        'observed_recovery_attempts': observed_recovery.attempts,
        'observed_output': _model_dump(observed_output),
        'observed_isolated_items': [_model_dump(row) for row in observed_recovery.isolated],
        'repair_plan_created': observed_recovery.repair is not None,
        'repair_requests': 0,
        'allow_structure_retry': False,
        'publication_attempted': False,
    }
    run.write('runtime.json', runtime_receipt)
    run.write('evaluation.json', evaluation)
    result = {
        **base,
        'run_id': run.run_dir.name,
        'status': 'EXECUTED' if calls else 'NOT_RUN',
        'logical_request_id': row['logical_request_id'],
        'logical_requests': len(calls),
        'physical_posts': physical_posts,
        'transport_attempts': len(attempts),
        'attempt_ids': [attempt.attempt_id for attempt in attempts],
        'provider_request_id': call.provider_request_id if call else None,
        'response_id': call.completion_id if call else None,
        'requested_model': row['model'],
        'response_model': call.model_name if call else None,
        'request_fingerprint': call.request_fingerprint if call else sha(body),
        'request_identity_valid': request_identity,
        'model_identity_matched': model_matched,
        'transport_status': call.transport_status if call else None,
        'finish_reason': call.finish_reason if call else None,
        'input_tokens': call.input_tokens if call else None,
        'output_tokens': call.output_tokens if call else None,
        'reasoning_tokens': call.reasoning_tokens if call else None,
        'text_tokens': call.text_tokens if call else None,
        'elapsed_seconds': call.elapsed_seconds if call else time.monotonic() - started,
        'error': error,
        'provider_receipt': reply,
        'provider_envelope': reply.get('provider_envelope'),
        'arguments': reply.get('wire_arguments'),
        'usage': (reply.get('response') or {}).get('usage'),
        'budget_trace': run.budget.budget_trace,
        'budget_accounting': accounting,
        'budget_tripped': run.budget.tripped,
        'campaign_confirmed_usage': campaign_usage if complete_usage else None,
        'campaign_usage_limit': TOTAL_USAGE_LIMIT,
        'runtime': runtime_receipt,
        'evaluation': evaluation,
        'component_pass': evaluation['component_pass'],
        'controlled_valid': bool(request_identity and model_matched and physical_posts == 1
                                 and len(attempts) == 1 and call.transport_status == 'COMPLETED'
                                 and isinstance(call.completion_id, str) and call.completion_id),
    }
    run.write('component_result.json', result)
    run.checkpoint('component_finished')
    write(Path(out) / condition / row['model_slot'] / f"result_{row['repeat']}.json", result)
    return result


def summarize(results):
    campaign_freeze = all(not row.get('pre_dispatch_freeze_error')
                          and not row.get('post_dispatch_freeze_error') for row in results)
    summary = []
    for condition in CONDITIONS:
        for slot, model in MODEL_SLOTS.items():
            rows = [row for row in results if row.get('condition') == condition
                    and row.get('model_slot') == slot]
            if not rows:
                continue
            executed = [row for row in rows if row.get('physical_posts', 0) > 0]
            def rate(level):
                return (sum(bool(row.get('evaluation', {}).get(level, {}).get('pass')) for row in executed)
                        / len(executed) if executed else None)
            passed = bool(campaign_freeze and len(rows) == len(executed) == 2
                          and {row.get('repeat') for row in rows} == set(REPEATS)
                          and all(row.get('controlled_valid') and row.get('component_pass') for row in rows))
            summary.append({
                'condition': condition, 'interface': CONDITIONS[condition]['interface'],
                'model_slot': slot, 'model': model, 'planned_calls': 2,
                'executed_calls': len(executed), 'not_run_calls': max(0, 2 - len(executed)),
                'physical_posts': sum(row.get('physical_posts', 0) for row in executed),
                'controlled_valid_calls': sum(bool(row.get('controlled_valid')) for row in executed),
                **{f'{level}_pass_rate': rate(level) for level in [f'L{i}' for i in range(1, 9)]},
                'completion_tokens': [row.get('output_tokens') for row in executed],
                'reasoning_tokens': [row.get('reasoning_tokens') for row in executed],
                'text_tokens': [row.get('text_tokens') for row in executed],
                'elapsed_seconds': [row.get('elapsed_seconds') for row in executed],
                'freeze_valid': campaign_freeze,
                'chair_component_pass': passed,
                'status': ('FREEZE_VIOLATION' if not campaign_freeze else
                           'VERIFIED' if passed else 'NOT_RUN' if not executed else
                           'IMPLEMENTED BUT NOT FULLY VERIFIED'),
            })
    return summary


def _not_run_row(invocation, plan, reason, **extra):
    row = plan['invocations'][invocation]
    return {'experiment_invocation_id': invocation, 'condition': row['condition'],
            'model_slot': row['model_slot'], 'repeat': row['repeat'], 'model': row['model'],
            'status': 'NOT_RUN', 'reason': reason, 'physical_posts': 0,
            'component_pass': False, **extra}


def usage_totals(results):
    missing = []
    confirmed = 0
    physical_posts = 0
    for row in results:
        count = row.get('physical_posts', 0)
        if type(count) is not int or count not in (0, 1):
            raise ValueError('each campaign result must account for exactly zero or one physical POST')
        physical_posts += count
        if not count:
            continue
        input_tokens, output_tokens = row.get('input_tokens'), row.get('output_tokens')
        for value in (input_tokens, output_tokens):
            if type(value) is int and value < 0:
                raise ValueError('Provider usage cannot be negative')
        if type(input_tokens) is not int or type(output_tokens) is not int:
            missing.append(row.get('experiment_invocation_id') or row.get('mode') or row.get('run_id'))
        else:
            confirmed += input_tokens + output_tokens
    return {'confirmed_provider_tokens': confirmed, 'missing_usage_requests': missing,
            'physical_posts_upper_bound': physical_posts}


def usage_stop_reason(results):
    usage = usage_totals(results)
    if usage['missing_usage_requests']:
        return 'campaign stopped because Provider usage is missing; missing usage is not zero'
    if usage['confirmed_provider_tokens'] >= TOTAL_USAGE_LIMIT:
        return 'campaign stopped at the 250,000-token actual Provider usage limit'
    if usage['physical_posts_upper_bound'] >= MAX_TOTAL_PHYSICAL_POSTS:
        return 'campaign stopped at the 18-physical-POST limit'
    return None


def dispatch_stop_reason(results, input_reservation_tokens):
    """Admit a POST only when its conservative total cannot cross either hard campaign cap."""
    stop = usage_stop_reason(results)
    if stop:
        return stop
    if type(input_reservation_tokens) is not int or input_reservation_tokens < 0:
        raise ValueError('input reservation must be a non-negative integer')
    usage = usage_totals(results)
    required = usage['confirmed_provider_tokens'] + input_reservation_tokens + OUTPUT_LIMIT
    if required > TOTAL_USAGE_LIMIT:
        return ('next POST was not sent: confirmed usage plus its conservative input/output reservation '
                'would exceed 250,000 tokens')
    if usage['physical_posts_upper_bound'] + 1 > MAX_TOTAL_PHYSICAL_POSTS:
        return 'next POST was not sent: the 18-physical-POST limit would be exceeded'
    return None


def validate_prior_probe(prior_results_path, strict_verdict_path):
    """Bind cumulative accounting and D authorization to this exact frozen probe and raw replies."""
    from scripts import v10_1_chair_strict_probe as probe

    prior_path = Path(prior_results_path).resolve()
    verdict_path = Path(strict_verdict_path).resolve()
    out = prior_path.parent
    if prior_path.name != 'results.json' or verdict_path != out / 'enforcement_verdict.json':
        raise ValueError('Strict accounting requires sibling results.json and enforcement_verdict.json')
    manifest = probe.verify_freeze(out)
    plan = experiment_plan = read(out / 'probe_plan.json')
    results = read(prior_path)
    verdict = read(verdict_path)
    if not isinstance(results, list) or len(results) != len(probe.PROBE_ORDER):
        raise ValueError('prior Strict results must contain the exact two-call sequence')
    if [row.get('mode') for row in results] != list(probe.PROBE_ORDER):
        raise ValueError('prior Strict results differ from the frozen plain/strict order')
    usage_totals(results)
    bodies = {mode: read(out / mode / 'request_body.json') for mode in probe.PROBE_ORDER}
    response_ids = set()
    for row in results:
        mode = row['mode']
        if row.get('physical_posts') == 0:
            if row.get('status') != 'NOT_RUN':
                raise ValueError('a zero-POST Strict result must be NOT_RUN')
            continue
        if (row.get('model') != FLASH or row.get('logical_request_id') != plan['logical_request_id']
                or row.get('logical_requests') != 1 or row.get('transport_attempts') != 1
                or row.get('request_fingerprint') != sha(bodies[mode])
                or (row.get('request_snapshot') or {}).get('body') != bodies[mode]):
            raise ValueError(f'prior Strict {mode} result does not match its frozen request')
        expected_acceptance = probe.acceptance(row.get('provider_receipt') or {}, bodies[mode],
                                               row.get('runtime') or {})
        if row.get('acceptance') != expected_acceptance:
            raise ValueError(f'prior Strict {mode} acceptance does not match its raw response')
        call = (row.get('runtime') or {}).get('call') or {}
        raw_response = (row.get('provider_receipt') or {}).get('response') or {}
        raw_usage = raw_response.get('usage') or {}
        for result_key, usage_key in (('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens')):
            if row.get(result_key) != call.get(result_key) or raw_usage.get(usage_key) != row.get(result_key):
                raise ValueError(f'prior Strict {mode} usage is inconsistent across result, runtime and raw envelope')
        response_id = row.get('response_id')
        if row.get('transport_status') == 'COMPLETED' and not isinstance(response_id, str):
            raise ValueError('completed Strict responses require a Provider response ID')
        if response_id is not None:
            envelope_id = ((row.get('provider_receipt') or {}).get('provider_envelope') or {}).get('id')
            if (not isinstance(response_id, str) or not response_id or response_id in response_ids
                    or call.get('completion_id') != response_id or raw_response.get('id') != response_id
                    or envelope_id != response_id):
                raise ValueError('Strict response IDs must be non-empty, unique and consistent with the raw envelope')
            response_ids.add(response_id)
    expected_verdict = probe.bind_enforcement_verdict(
        probe.enforcement_verdict(results, plan['sentinel'], bodies), plan, results, manifest)
    if verdict != expected_verdict or type(verdict.get('enforcement_verified')) is not bool:
        raise ValueError('Strict verdict is stale, malformed, or not bound to the frozen results')
    return {'out': out, 'plan': experiment_plan, 'manifest': manifest,
            'results': results, 'verdict': verdict, 'bodies': bodies}


def run_live(plan, contexts, run2, out, models, *, strict_enabled=False, prior_results=(), prior_probe=None):
    require_run2(run2)
    verify_freeze(out)
    out = Path(out)
    available = set(models.get('available_ids', []))
    matrix = _matrix()
    order = ALL_EXECUTION_ORDER if strict_enabled else EXECUTION_ORDER
    strict_binding_error = None
    if strict_enabled:
        try:
            if not prior_probe:
                raise ValueError('missing Strict probe artifact')
            prior_probe = validate_prior_probe(Path(prior_probe['out']) / 'results.json',
                                               Path(prior_probe['out']) / 'enforcement_verdict.json')
            prior_results = prior_probe['results']
            if prior_probe['verdict']['enforcement_verified'] is not True:
                raise ValueError('Strict enforcement was not verified')
        except (KeyError, OSError, TypeError, ValueError) as exc:
            strict_binding_error = f'conditional D Strict binding rejected: {type(exc).__name__}'
    allocations = {
        invocation: input_reservation(plan['conditions'][row['condition']]['arms'][row['model_slot']]['body'])
        for invocation, row in plan['invocations'].items() if invocation in order}
    campaign = matrix.CampaignBudget(max_runs=len(order), max_physical_requests=len(order),
        max_input_tokens=sum(allocations.values()), max_total_output_tokens=len(order) * OUTPUT_LIMIT,
        wall_time_seconds=len(order) * 480)
    preflight_rows = []
    for invocation in order:
        item = plan['invocations'][invocation]
        arm = plan['conditions'][item['condition']]['arms'][item['model_slot']]
        reservation = allocations[invocation]
        settings = invocation_config(item['model'], reservation)
        point = (reservation + 3) // 4 + 1024
        prompt = contexts[item['condition']]['prompt']
        reasons = []
        if models.get('status') != 'VERIFIED' or item['model'] not in available:
            reasons.append('exact model ID unavailable')
        if point > settings.input_limit('orchestrator', OUTPUT_LIMIT):
            reasons.append('context/input hard capacity insufficient')
        if len(prompt) > settings.max_prompt_chars:
            reasons.append('prompt character limit exceeded')
        preflight_rows.append({'experiment_invocation_id': invocation, 'model': item['model'],
            'hard_input_reservation': reservation, 'input_point_estimate': point,
            'hard_output_reservation': OUTPUT_LIMIT, 'maximum_physical_requests': 1,
            'automatic_retry': False, 'repair': False, 'feasible': not reasons, 'reasons': reasons})
    prior_usage = usage_totals(prior_results)
    global_reasons = []
    if prior_usage['missing_usage_requests']:
        global_reasons.append('prior Strict probe has missing Provider usage')
    if prior_usage['confirmed_provider_tokens'] >= TOTAL_USAGE_LIMIT:
        global_reasons.append('prior Provider usage already reached the cumulative limit')
    if prior_usage['physical_posts_upper_bound'] + len(order) > MAX_TOTAL_PHYSICAL_POSTS:
        global_reasons.append('prior POSTs plus this plan would exceed the 18-physical-POST limit')
    if strict_binding_error:
        global_reasons.append(strict_binding_error)
    if order:
        first = plan['invocations'][order[0]]
        first_body = plan['conditions'][first['condition']]['arms'][first['model_slot']]['body']
        if reason := dispatch_stop_reason(prior_results, input_reservation(first_body)):
            global_reasons.append(reason)
    preflight = {'expected_request_count': len(order), 'maximum_permitted_physical_requests': len(order),
                 'execution_order': list(order), 'component_preflights': preflight_rows,
                 'configured_global_limits': campaign.limits,
                 'expected_output_tokens': len(order) * OUTPUT_LIMIT,
                 'cumulative_actual_usage_limit': TOTAL_USAGE_LIMIT,
                 'prior_confirmed_usage': prior_usage,
                 'output_reservations_are_not_consumed_usage': True,
                 'missing_usage_blocks_following_dispatch': True,
                 'pre_dispatch_conservative_usage_admission': 'confirmed usage + input reservation + 32768 <= 250000',
                 'maximum_total_physical_posts_including_probe': MAX_TOTAL_PHYSICAL_POSTS,
                 'global_reasons': global_reasons,
                 'recovery_reserve': {'requests': 0, 'physical_posts': 0},
                 'feasible': (len(preflight_rows) == len(order) and not global_reasons
                              and all(row['feasible'] for row in preflight_rows)),
                 'monetary_cost': 'UNKNOWN'}
    write(out / 'campaign_preflight.json', preflight)
    write(out / 'campaign_budget.json', {
        'outer_authorization': {'primary_logical_requests': 12, 'conditional_strict_requests': 4,
                                'physical_posts_this_script': len(order),
                                'strict_probe_posts': prior_usage['physical_posts_upper_bound'],
                                'maximum_total_physical_posts': MAX_TOTAL_PHYSICAL_POSTS},
        'allocated': campaign.limits, 'cumulative_actual_usage_limit': TOTAL_USAGE_LIMIT,
        'prior_confirmed_usage': prior_usage,
        'automatic_retry': False, 'repair': False,
        'automatic_e2e': False, 'fallback': False, 'monetary_price': 'UNKNOWN'})
    if not preflight['feasible']:
        results = [_not_run_row(invocation, plan, 'campaign preflight infeasible')
                   for invocation in order]
        write(out / 'results.json', results)
        write(out / 'summary.json', summarize(results))
        return results
    results = []
    stop = None
    response_ids = {row.get('response_id') for row in prior_results if row.get('response_id') is not None}
    patient = FIXTURE.read_bytes()
    for invocation in order:
        item = plan['invocations'][invocation]
        arm = plan['conditions'][item['condition']]['arms'][item['model_slot']]
        row = {**item, **arm}
        if not stop:
            stop = dispatch_stop_reason([*prior_results, *results], allocations[invocation])
        if stop:
            result = _not_run_row(invocation, plan, stop)
        else:
            try:
                verify_freeze(out)
            except Exception as exc:
                stop = f'campaign stopped before dispatch by freeze verification: {type(exc).__name__}'
                result = _not_run_row(invocation, plan, stop,
                                      pre_dispatch_freeze_error=type(exc).__name__)
            else:
                usage_before = usage_totals([*prior_results, *results])['confirmed_provider_tokens']
                result = execute_one(invocation, row, contexts, patient, out, campaign,
                                     usage_before=usage_before)
                response_id = result.get('response_id')
                if response_id and response_id in response_ids:
                    result['duplicate_response_id'] = True
                    result['controlled_valid'] = False
                    result['evaluation']['L1']['pass'] = False
                    result['evaluation']['L1']['response_identity_unique'] = False
                    result['evaluation']['L8']['pass'] = False
                    result['evaluation']['component_pass'] = result['component_pass'] = False
                    stop = 'campaign stopped because a Provider response ID was repeated'
                elif response_id:
                    response_ids.add(response_id)
                try:
                    verify_freeze(out)
                except Exception as exc:
                    result['post_dispatch_freeze_error'] = type(exc).__name__
                    result['evaluation']['L8']['pass'] = False
                    result['evaluation']['L8']['freeze_valid'] = False
                    result['evaluation']['component_pass'] = result['component_pass'] = False
                    stop = f'campaign stopped after receipt by freeze verification: {type(exc).__name__}'
                if result.get('post_dispatch_freeze_error') or result.get('duplicate_response_id'):
                    pass
                elif result['transport_status'] == 'TRANSPORT_FAILED':
                    stop = 'single transport attempt failed; automatic resampling is forbidden'
                elif result['transport_status'] == 'OUTCOME_UNKNOWN':
                    stop = 'single transport attempt has unknown outcome; automatic resampling is forbidden'
                elif result['physical_posts'] and not result.get('response_id'):
                    stop = 'campaign stopped because a completed response lacked a Provider response ID'
                elif result['physical_posts'] and result['budget_tripped']:
                    stop = 'campaign stopped by budget accounting protection'
                elif result['physical_posts'] and not result['model_identity_matched']:
                    stop = 'campaign stopped because returned model identity differed'
                else:
                    stop = usage_stop_reason([*prior_results, *results, result])
        results.append(result)
        write(out / item['condition'] / item['model_slot'] / f"result_{item['repeat']}.json", result)
        write(out / 'results.json', results)
        write(out / 'campaign_usage_settlement.json', usage_totals([*prior_results, *results]))
        write(out / 'summary.json', summarize(results))
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run2', type=Path, default=RUN2)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--discovery', type=Path, help='Offline /models JSON used only to freeze model selection.')
    parser.add_argument('--prior-results', type=Path, help='Completed Strict probe results for cumulative usage accounting.')
    parser.add_argument('--strict-verdict', type=Path, help='Verified Strict probe verdict required for conditional D.')
    parser.add_argument('--strict-enabled', action='store_true', help='Run frozen D only after actual Strict enforcement verification.')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--prepare-only', action='store_true')
    mode.add_argument('--live', action='store_true')
    mode.add_argument('--discover-only', action='store_true')
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.discover_only:
        args.out.mkdir(parents=True, mode=0o700, exist_ok=False)
        matrix = _matrix()
        provider = matrix.StageBoyue(matrix.MultiConfig(model_name=FLASH, budget_mode='governed'))
        result = discover_models(provider, args.out, comparator=PRO)
        print(json.dumps({'status': result['status'], 'available_ids': result.get('available_ids', [])},
                         ensure_ascii=False, indent=2))
        return 0
    if not args.live:
        discovery = read(args.discovery) if args.discovery else None
        plan, _ = build_plan(args.run2.resolve(), FIXTURE.read_bytes(), args.out.resolve(), discovery)
        freeze_experiment(args.out.resolve())
        write(args.out / 'execution_status.json', {
            'status': 'PREPARED', 'provider_model_posts': 0,
            'maximum_primary_posts_when_live': 12, 'conditional_strict_posts': 4,
            'live_dispatch_requires': '--live', 'strict_dispatch_requires': '--strict-enabled and verified probe'})
        print('PREPARED', args.out, 'provider model POSTs 0; maximum live POSTs 12 plus 4 conditional Strict')
        return 0
    out = args.out.resolve()
    require_run2(args.run2.resolve())
    if args.prior_results is None or args.strict_verdict is None:
        raise ValueError('live accounting requires bound Strict --prior-results and --strict-verdict')
    prior_probe = validate_prior_probe(args.prior_results, args.strict_verdict)
    prior_results = prior_probe['results']
    if args.strict_enabled and prior_probe['verdict']['enforcement_verified'] is not True:
        raise ValueError('conditional D requires a bound, verified Strict enforcement verdict')
    verify_freeze(out)
    plan = read(out / 'experiment_plan.json')
    if (plan['models'] != MODEL_SLOTS or plan['maximum_physical_posts'] != 16
            or list(plan['execution_order']) != list(EXECUTION_ORDER)
            or list(plan['conditional_strict_execution_order']) != list(STRICT_EXECUTION_ORDER)):
        raise ValueError('live plan differs from the frozen A/B/C and conditional D contract')
    discovery_dir = out / 'live_discovery'
    discovery_dir.mkdir(mode=0o700, exist_ok=False)
    matrix = _matrix()
    provider = matrix.StageBoyue(matrix.MultiConfig(model_name=FLASH, budget_mode='governed'))
    models = discover_models(provider, discovery_dir, comparator=PRO)
    selection = matrix.model_selection(models, PRO)
    write(out / 'live_model_selection.json', selection)
    contexts, _, _, _ = build_contexts(args.run2.resolve(), FIXTURE.read_bytes(),
                                      out / 'live_context', bodies={
            condition: plan['conditions'][condition]['arms']['flash']['body'] for condition in CONDITIONS})
    results = run_live(plan, contexts, args.run2.resolve(), out, models,
                       strict_enabled=args.strict_enabled, prior_results=prior_results, prior_probe=prior_probe)
    verify_freeze(out)
    write(out / 'execution_status.json', {'status': 'LIVE_FINISHED',
        'physical_posts_upper_bound': sum(row.get('physical_posts', 0) for row in results),
        'maximum_primary_posts': 12, 'conditional_strict_posts_executed': sum(
            row.get('physical_posts', 0) for row in results if row.get('condition') == 'D'),
        'cumulative_actual_usage': usage_totals([*prior_results, *results]),
        'publication': False})
    print(json.dumps(summarize(results), ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
