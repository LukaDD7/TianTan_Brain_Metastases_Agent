"""Replay a fingerprinted synthetic Chair response and optionally send one production field repair."""
from __future__ import annotations

import argparse
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
import time
from types import SimpleNamespace
from uuid import uuid4

from pydantic import ValidationError

from mdt_v10.llm import BudgetExhausted, LLMCallError, OutputValidationError
from mdt_v10_multi.budget import INPUT_SEPARATOR, StageBoyue
from mdt_v10_multi.safety import assess_chair_readiness
from mdt_v10_multi.transport import decode_json
from mdt_v10_multi.validation import LocalError
from scripts import v10_1_chair_real_validation as campaign


archive = campaign.archive
HISTORY = archive.ROOT / 'workspace/traces/v10_1_chair_real_validation_20261204/campaign'
SLOT = 'flash-c1'


def _historical_input(history):
    plan = archive.read(history / 'experiment_plan.json')
    if plan['fixture'] != 'SYNTHETIC_MDT_CASE_001' or plan['provider_endpoint'] != campaign.ENDPOINT:
        raise ValueError('recovery requires the authorized synthetic campaign')
    row = plan['invocations'][SLOT]
    archived = history / 'invocations' / SLOT
    result = archive.read(archived / 'result.json')
    run_dir = history / result['run_dir']
    if not run_dir.resolve().is_relative_to(archived.resolve()):
        raise ValueError('historical result references a different invocation')
    requests = archive.read(run_dir / 'roles/orchestrator/provider_requests.json')
    expected_body = row['body']
    if (len(requests) != 1 or requests[0]['body'] != expected_body
            or requests[0]['logical_request_id'] != row['logical_request_id']
            or requests[0]['request_sha256'] != row['body_sha256']
            or archive.sha(expected_body) != row['body_sha256']):
        raise ValueError('historical POST does not match the execution receipt')
    meta, envelope = campaign._read_raw(archived, row)
    if meta['http_status'] != 200 or meta['truncated'] or envelope['model'] != campaign.FLASH:
        raise ValueError('historical response is not a complete synthetic Flash completion')
    choice, = envelope['choices']
    call, = choice['message']['tool_calls']
    expected_name = expected_body['tool_choice']['function']['name']
    if (choice['finish_reason'] != 'tool_calls' or call['function']['name'] != expected_name
            or expected_body['model'] != campaign.FLASH or not isinstance(call['function']['arguments'], str)):
        raise ValueError('historical response does not correspond to the frozen function request')
    messages = expected_body['messages']
    if [message['role'] for message in messages] != ['system', 'user']:
        raise ValueError('unexpected historical prompt layout')
    instruction, user = (message['content'] for message in messages)
    context = decode_json(user)
    for key, actual in (
        ('system_prompt_sha256', sha256(instruction.encode()).hexdigest()),
        ('input_sha256', sha256(user.encode()).hexdigest()),
        ('schema_sha256', archive.sha(expected_body['tools'][0]['function']['parameters'])),
    ):
        if actual != row[key]:
            raise ValueError(f'historical {key} mismatch')
    candidate = decode_json(call['function']['arguments'])
    recovery = archive.read(run_dir / 'roles/orchestrator/recovery.json')
    if candidate != recovery['original_candidate']:
        raise ValueError('historical recovery did not retain the same candidate')
    return row, meta, envelope, context, instruction + INPUT_SEPARATOR + user, candidate


def _paths_outside_scope(before, after, scope, path=()):
    allow_append = False
    for problem in scope:
        if path in problem.fields:
            if not problem.append_only:
                return []
            allow_append = True
    if type(before) is not type(after):
        return [list(path)]
    if isinstance(before, dict):
        missing = object()
        return [changed for key in sorted(before.keys() | after.keys())
                for changed in _paths_outside_scope(before.get(key, missing), after.get(key, missing),
                                                    scope, (*path, key))]
    if isinstance(before, list):
        if len(before) > len(after) or len(before) < len(after) and not allow_append:
            return [list(path)]
        return [changed for index, (old, new) in enumerate(zip(before, after))
                for changed in _paths_outside_scope(old, new, scope, (*path, index))]
    return [] if before == after else [list(path)]


def _dependencies(candidate):
    return {row['action_key']: row.get('depends_on', []) for row in candidate['actions']
            if isinstance(row, dict) and isinstance(row.get('action_key'), str)}


def prepare(out, *, history=HISTORY):
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    historical, raw_meta, envelope, visible, prompt, candidate = _historical_input(history)
    restored, prepared = archive.restore(archive.RUN2, archive.FIXTURE.read_bytes(), out / 'restoration')
    restored.config = restored.config.model_copy(update={'chair_interface': 'semantic', 'chair_projection': True})
    context = archive.capture(restored, lambda: restored.chair(prepared, synthesis_mode='provisional'))
    if context['payload'] != visible:
        raise ValueError('reconstructed production source snapshot differs from the original visible context')
    recovery = context['recovery']
    try:
        recovery.submit(candidate)
    except LocalError:
        if recovery.repair is None:
            raise
    else:
        raise ValueError('historical candidate no longer requires a field repair')
    repair = recovery.repair
    repair_prompt = repair.prompt(prompt)
    logical_request_id = uuid4().hex
    provider = StageBoyue(campaign._config(campaign.FLASH, 1, 'C'), api_key='offline-preparation-only')
    provider.stage = 'orchestrator'
    provider.execution_id = logical_request_id
    body = provider._body(repair.schema, repair_prompt)
    reserved_input = archive.input_reservation(body)
    row = {
        'experiment_invocation_id': 'semantic-recovery',
        'logical_request_id': logical_request_id,
        'condition': 'C',
        'model_slot': 'flash',
        'repeat': 1,
        'model': campaign.FLASH,
        'body_sha256': archive.sha(body),
        'body': body,
        'input_reservation': reserved_input,
        'output_reservation': body['max_tokens'],
    }
    if body['messages'][0] != historical['body']['messages'][0] or not body['messages'][1]['content'].startswith(
            historical['body']['messages'][1]['content'] + '\n\n'):
        raise ValueError('repair changed the original prompt/source snapshot')
    archive.write(out / 'first_pass.json', {
        'status': 'VERIFIED',
        'historical_slot': SLOT,
        'accepted': False,
        'validation': recovery.attempts[-1],
        'source_snapshot_sha256': archive.sha(recovery.binding),
        'provider_request_sha256': historical['body_sha256'],
        'provider_response': raw_meta,
        'provider_usage': envelope['usage'],
        'provider_completion_id': envelope['id'],
        'dependencies': _dependencies(candidate),
        'preservation_control': ['actions', 0, 'alternatives', 0],
    })
    archive.write(out / 'repair_request.json', row)
    archive.write(out / 'preflight.json', {
        'maximum_physical_attempts': 1,
        'maximum_new_logical_requests': 1,
        'maximum_semantic_repairs': 1,
        'maximum_transport_retries': 0,
        'conservative_token_reservation': reserved_input + body['max_tokens'],
        'data': 'SYNTHETIC_MDT_CASE_001',
        'source_runtime_sha256': restored.source_hash,
        'clinical_review': 'REQUIRES CLINICAL REVIEW',
    })
    return row, repair_prompt, recovery, candidate, restored, prepared


def dispatch(out, plan, *, allocated_tokens):
    row, prompt, recovery, candidate, source, prepared = plan
    if row['input_reservation'] + row['output_reservation'] > allocated_tokens:
        raise BudgetExhausted('campaign allocation cannot cover the one-shot recovery reservation')
    config = campaign._config(row['model'], row['input_reservation'], row['condition'])
    # This process has only one live logical request, generated by the production recovery object.
    # The historical submission is evaluated locally and excluded from this run's transport budget.
    provider = archive.FrozenBodyProvider(config, row['body'], row['logical_request_id'])
    provider.validate_configuration()
    if provider.url != campaign.ENDPOINT:
        raise ValueError('only the authorized synthetic Provider endpoint may receive this diagnostic')
    run = archive.Run(config, out / 'dispatch', provider, input_bytes=archive.FIXTURE.read_bytes(),
                      clinical_as_of=source.clinical_as_of, knowledge_cutoff=source.knowledge_cutoff)
    if run.source_hash != source.source_hash:
        raise ValueError('runtime source changed after the recovery preflight')
    run.specialists = deepcopy(source.specialists)
    run.evidence = deepcopy(source.evidence)
    run.retrieval.registry = SimpleNamespace(items=run.evidence)
    run.retrieval.records = deepcopy(source.retrieval.records)
    run.pharmacy_targets = deepcopy(source.pharmacy_targets)
    run.reconciliation_checks = deepcopy(source.reconciliation_checks)
    run.chair_readiness = assess_chair_readiness(run.specialists, *run.pharmacy_coverage())
    run.synthesis_mode = 'provisional'
    run.active_stage = 'orchestrator'
    run._response_start = 0
    run.provider.stage = 'orchestrator'
    run.budget.start_stage('orchestrator', row['body']['tools'][0]['function']['parameters'], (),
                           role='orchestrator')
    run.budget.operation = 'field_repair'
    repair = recovery.repair
    run.provider.prepare_request_prompt(prompt)
    if StageBoyue._body(run.provider, repair.schema, prompt) != row['body']:
        raise ValueError('production repair dispatch differs from the frozen POST')
    capture_raw = campaign._raw_capture(out, run, row)
    run.provider.synthetic_response_capture = run.provider.synthetic_error_capture = capture_raw
    estimated, timeout = run.budget.before_request(prompt, row['input_reservation'])
    response = draft = error = None
    started = time.monotonic()
    try:
        response = run.provider.complete(stage='orchestrator', response_model=repair.schema,
                                         prompt=prompt, timeout_seconds=timeout)
        if response.invalid_reason:
            raise OutputValidationError(response.invalid_reason)
        if response.model_name != row['model']:
            raise OutputValidationError('recovery completion model differs from the frozen model')
        try:
            draft = recovery.submit(response.value, repair=repair, last=True)
        except RuntimeError as exc:
            # StructuredLLM converts a runtime validator failure to LLMCallError.
            raise LLMCallError(f'{type(exc).__name__}: {exc}') from exc
    except (LLMCallError, OutputValidationError, ValidationError) as exc:
        error = str(exc)
    finally:
        run.budget.record(stage='orchestrator', estimated=estimated, started=started, error=error or recovery.patch_error,
                          usage=response.usage if response else None, model_name=response.model_name if response else None,
                          finish_reason=response.finish_reason if response else None)
    call, = run.budget.calls
    meta, envelope = campaign._read_raw(out, row)
    transport = campaign._transport_result(row, call, meta, envelope)
    if transport['physical_attempts'] > 1:
        raise RuntimeError('one-shot recovery created multiple physical attempts')
    merged = recovery.merged if len(recovery.attempts) > 1 else None
    scope_errors = _paths_outside_scope(candidate, merged, repair.issues) if merged is not None else []
    if draft is not None and recovery.isolated:
        draft = draft.model_copy(update={'unresolved_items': [*draft.unresolved_items, *recovery.isolated]})
    if transport['failure_kind'] or scope_errors or run.budget.tripped:
        draft = None
    report = run.finalize(prepared, draft, None).report
    if report.status != 'incomplete' or report.decision is not None:
        raise RuntimeError('research-only recovery escaped the provisional readiness gate')
    results = {
        'transport': transport,
        'provider_usage': envelope.get('usage'),
        'first_pass_accepted': False,
        'field_repair_attempted': transport['physical_attempts'] == 1,
        'repair_validation_attempts': recovery.attempts[1:],
        'recovered_candidate_accepted': draft is not None and not recovery.isolated and not recovery.patch_error,
        'isolated_items': recovery.isolated if draft is not None else [],
        'rejection_reason': error or recovery.patch_error,
        'unauthorized_changes': scope_errors,
        'preservation_checked_on_merged_candidate': merged is not None,
        'dependencies_before': _dependencies(candidate),
        'dependencies_after': _dependencies(merged) if merged is not None else None,
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
        'final_report_status': report.status,
        'final_decision_published': report.decision is not None,
    }
    archive.write(out / 'recovery_result.json', results)
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--allocated-tokens', type=int, default=0)
    args = parser.parse_args(argv)
    plan = prepare(args.out)
    if args.execute:
        dispatch(args.out, plan, allocated_tokens=args.allocated_tokens)
    print(args.out)


if __name__ == '__main__':
    main()
