"""Run the fixed synthetic V10.1 closure campaign through the production stages."""
from __future__ import annotations

import argparse
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from mdt_v10.llm import ReceiptWriteError
from mdt_v10_multi.budget import GlobalBudget, MultiConfig, StageBoyue
from mdt_v10_multi.content import specialist_content_problems
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import Foundation, IsolatedItem, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun
from mdt_v10_multi.pipeline import Run, digest
from mdt_v10_multi.pharmacy import collect_targets
from mdt_v10_multi.safety import assess_chair_readiness
from mdt_v10_multi.transport import fingerprint
from mdt_v10_multi.validation import validate_refs
from scripts import v10_1_chair_interface_model_matrix as archive

MODEL = 'deepseek-v4.1-flash'
ENDPOINT = f'https://{archive.HOST}/v1/chat/completions'
TOKEN_LIMIT = 600_000
POST_LIMIT = 40
WINDOWS = {
    'radiation': (84_000, 24_000, 2, 1, 16_000, 12_000, 1300),
    'handoff': (225_000, 64_000, 8, 3, 22_000, 12_000, 2100),
    'e2e': (314_000, 120_000, 18, 3, 18_000, 10_000, 3600),
}
HANDOFF_WINDOW = (330_000, 65_536, 8, 5, 22_000, 8_192, 3000)
QUALIFIED_HANDOFF_WINDOW = (279_800, 57_344, 7, 4, 25_500, 8_192, 3000)
LIVE_TRANSCRIPTS = (*WINDOWS, 'repair', 'handoff_qualified', 'audit_qualified', 'oncology_prompt')


def handoff_request_signature(body, execution_id):
    normalized = deepcopy(body)
    function = normalized['tools'][0]['function']
    choice = normalized['tool_choice']['function']
    suffix = '_' + execution_id
    if function['name'] != choice['name'] or not function['name'].endswith(suffix):
        raise ValueError('first handoff request did not bind the forced function to its execution')
    function['name'] = choice['name'] = function['name'][:-len(suffix)]
    return digest(normalized)


class ClosureRun(Run):
    def __init__(self, *args, component, first_request_signature=None,
                 first_request_stage='oncology_pharmacy', **kwargs):
        super().__init__(*args, **kwargs)
        self.component = component
        self.first_request_signature = first_request_signature
        self.first_request_stage = first_request_stage
        self.provider.synthetic_response_capture = self.capture_response
        self.provider.synthetic_error_capture = self.capture_response

    def reserve_after(self, stage):
        if self.component == 'radiation':
            return ()
        if self.component in ('handoff', 'handoff_qualified') and stage == 'oncology_pharmacy':
            return ('orchestrator', 'evidence_auditor')
        return super().reserve_after(stage)

    def record_provider_request(self, stage, logical_request_id, body):
        if (self.first_request_signature is not None and not self.provider_requests
                and (stage != self.first_request_stage
                     or handoff_request_signature(body, logical_request_id) != self.first_request_signature)):
            raise ReceiptWriteError('first provider request does not match the preflight')
        super().record_provider_request(stage, logical_request_id, body)

    def capture_response(self, status, body, *, truncated):
        call = self.budget.pending
        attempt = call.transport_attempts[-1] if call and call.transport_attempts else None
        receipts = self.provider_requests.get(call.stage, []) if call else []
        if (attempt is None or not receipts or self.provider.api_key.encode() in body
                or receipts[-1]['logical_request_id'] != call.logical_request_id
                or fingerprint(receipts[-1]['body']) != call.request_fingerprint):
            raise ReceiptWriteError('raw response cannot be bound to its request')
        folder = self.run_dir / 'raw' / attempt.attempt_id
        try:
            folder.mkdir(parents=True, mode=0o700)
            with (folder / 'provider_response.body').open('xb') as handle:
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            archive.write(folder / 'provider_response.json', {
                'http_status': status, 'truncated': truncated,
                'bytes': len(body), 'response_sha256': hashlib.sha256(body).hexdigest(),
                'stage': call.stage, 'operation': call.operation,
                'logical_request_id': call.logical_request_id, 'attempt_id': attempt.attempt_id,
                'request_sha256': call.request_fingerprint,
            })
        except OSError as exc:
            raise ReceiptWriteError('raw response receipt failed') from exc


def settings(component, *, live_handoff=True):
    inp, out, requests, recovery, context, output, wall_time = (
        QUALIFIED_HANDOFF_WINDOW if component == 'handoff_qualified'
        else HANDOFF_WINDOW if component == 'handoff' and live_handoff else WINDOWS[component])
    return MultiConfig(budget_mode='governed', model_name=MODEL, reasoning_effort='low', temperature=0,
        max_input_tokens=inp, max_total_output_tokens=out, max_total_tokens=inp + out,
        max_model_requests=requests, max_physical_requests=requests, max_recovery_requests=recovery,
        max_request_input_tokens=context, max_output_tokens=output, max_transport_retries=0,
        request_timeout_seconds=480, wall_time_seconds=wall_time, finalize_reserve_seconds=60,
        external_tools=[], max_http_calls=0, max_tool_calls=40 if component == 'e2e' else 0)


def revalidate_historical(role, record):
    original = archive.read(archive.RUN2 / 'roles' / role / 'output.json')
    if digest(original) != record.output_sha256:
        raise ValueError(f'{role} archive output does not match the admitted digest')
    archived_sha = record.output_sha256
    isolated = []
    if role == 'primary_oncology':
        episodes = original['specialty_details']['episodes']
        retained = []
        for index, episode in enumerate(episodes):
            fields = (episode['treatment_line'], episode['stop_reason'], *episode['administration_dates_as_reported'])
            if any(value and value.strip() for value in fields) or episode['components'] or episode['responses']:
                retained.append(episode)
            else:
                isolated.append(IsolatedItem(
                    stage=role, location=f'specialty_details/episodes/{index}',
                    reason='Archived treatment episode carries only patient source references.',
                    submitted_json=json.dumps(episode, ensure_ascii=False),
                ))
        original['specialty_details']['episodes'] = retained
    opinion = SPECIALTY_MODELS[role].model_validate(original)
    if specialist_content_problems(opinion, role):
        raise ValueError(f'{role} historical opinion fails the current content validator')
    if isolated:
        record = record.model_copy(update={'candidate_integrity': 'partial', 'output_sha256': digest(opinion),
                                           'isolated_items': [*record.isolated_items, *isolated]})
    return SpecialistRun(record=record, opinion=opinion), {
        'role': role, 'archived_output_sha256': archived_sha, 'retained_output_sha256': record.output_sha256,
        'isolated_items': isolated,
    }


def snapshot(run, out, revalidated):
    historical, prepared = archive.restore(archive.RUN2, archive.FIXTURE.read_bytes(), out / 'snapshot')
    run.evidence = historical.evidence
    run.retrieval.registry = SimpleNamespace(items=run.evidence)
    run.retrieval.records = historical.retrieval.records
    historical_roles = {row.record.role: row for row in historical.specialists}
    allowed = Foundation if run.component == 'radiation' else (*Foundation, 'neurosurgery')
    run.specialists = []
    if not revalidated:
        raise ValueError('an upstream eligibility receipt is required for the historical component')
    limitations = []
    eligibility = []
    for role in allowed:
        item = historical_roles[role]
        if item.opinion is None:
            if role in revalidated or item.record.output_sha256 is not None:
                raise ValueError(f'{role} eligibility conflicts with the archived absence')
            limitations.append(f'{role} 专科意见未取得（{item.record.execution_status}）。')
        elif (item.record.output_sha256 != revalidated.get(role)
              or item.record.execution_status != 'completed' or item.record.candidate_integrity != 'full'):
            raise ValueError(f'{role} historical opinion is ineligible for the live handoff')
        else:
            item, receipt = revalidate_historical(role, item.record)
            eligibility.append(receipt)
        run.specialists.append(item)
    consumer = 'radiation' if run.component == 'radiation' else 'oncology_pharmacy'
    validate_upstream(run, consumer, settled=True)
    run.write('sources/patient.json', run.spans)
    run.write('sources/evidence.json', run.evidence)
    run.write('sources/retrieval.json', run.retrieval.records)
    run.write('sources/historical_snapshot_validation.json', eligibility)
    return prepared.model_copy(update={'limitations': [*prepared.limitations, *limitations]})


def validate_upstream(run, consumer, *, settled=False):
    evidence = run.retrieval.view(consumer, run.specialists)
    refs = LocalReferences(run.specialists)
    view = refs.specialist_view(run.specialists)
    validate_refs(view, {span.id for span in run.spans}, {item.id for item in evidence})
    if settled:
        run.write('sources/upstream_eligibility.json', {
            'consumer': consumer, 'visible_view_sha256': digest(view),
            'p_refs': [span.id for span in run.spans], 'e_refs': [item.id for item in evidence],
            's_refs': refs.by_id, 'roles': [item.record for item in run.specialists],
        })


def retained_radiation(run, out):
    report = archive.read(out / 'radiation' / 'settlement.json')
    directory = out / 'radiation' / report['run_id']
    result = directory / 'roles/radiation/output.json'
    stage = archive.read(directory / 'roles/radiation/record.json')
    execution = archive.read(directory / 'execution.json')
    if (execution['run_id'] != report['run_id'] or stage not in execution['stages']
            or execution['input_sha256'] != hashlib.sha256(archive.FIXTURE.read_bytes()).hexdigest()
            or report['result'] != {'radiation': stage}):
        raise ValueError('targeted radiation does not match its original run receipt')
    if stage['execution_status'] != 'completed' or stage.get('candidate_integrity') != 'full':
        raise ValueError('targeted radiation requires a full accepted intake before handoff')
    raw = archive.read(result)
    if stage['output_sha256'] != digest(raw):
        raise ValueError('targeted radiation output fingerprint did not match')
    opinion = SPECIALTY_MODELS['radiation'].model_validate(raw)
    if specialist_content_problems(opinion, 'radiation'):
        raise ValueError('targeted radiation no longer passes the current content boundary')
    run.specialists.append(SpecialistRun(record=RoleExecutionRecord.model_validate(stage), opinion=opinion))
    run.write('sources/targeted_radiation.json', {
        'origin': 'Live targeted synthetic component with historical upstream opinions.',
        'run_id': report['run_id'], 'input_sha256': execution['input_sha256'],
        'record_sha256': digest(stage), 'output_sha256': stage['output_sha256'],
    })


def repaired_radiation(run, out):
    folder = out / 'repair'
    settlement = archive.read(folder / 'settlement.json')
    directory = folder / settlement['run_id']
    execution = archive.read(directory / 'execution.json')
    stage = directory / 'roles' / 'radiation'
    recovery = archive.read(stage / 'recovery.json')
    [call] = execution['model_calls']
    [attempt] = call['transport_attempts']
    [request] = archive.read(stage / 'provider_requests.json')
    receipt_dir = directory / 'raw' / attempt['attempt_id']
    receipt = archive.read(receipt_dir / 'provider_response.json')
    body = (receipt_dir / 'provider_response.body').read_bytes()
    [first, repair] = recovery['validation_attempts']
    output = archive.read(stage / 'output.json')
    allowed_paths = {tuple(field) for field in repair['applied_fields']}
    original = recovery['archived_candidate']
    restored = deepcopy(repair['merged_candidate'])
    for field in allowed_paths:
        before, after = original, restored
        for key in field[:-1]:
            before, after = before[key], after[key]
        after[field[-1]] = before[field[-1]]
    historical_request = archive.read(folder.parent / 'repair_preflight.json')
    if (execution['run_id'] != settlement['run_id']
            or execution['source_sha256'] != settlement['source_sha256']
            or not execution['input_sha256'] == run.input_sha256 == historical_request['input_sha256']
            or settlement['status'] != 'accepted'
            or settlement['physical_attempts'] != 1 or settlement['transport_retries'] != 0
            or not settlement['preserved_all_unedited_fields'] or restored != original
            or first['status'] != 'rejected' or repair['mode'] != 'repair' or repair['status'] != 'accepted'
            or not allowed_paths or allowed_paths != {tuple(row['path']) for row in first['allowed_scope']}
            or recovery['retained_isolated_items']
            or digest(original) != historical_request['archived_candidate_sha256']
            or digest(output) != recovery['accepted_canonical_sha256']
            or call['stage'] != 'radiation' or call['operation'] != 'field_repair' or call['status'] != 'completed'
            or call['prompt_sha256'] != historical_request['repair_prompt_sha256']
            or not call['logical_request_id'] == request['logical_request_id'] == receipt['logical_request_id']
            or fingerprint(request['body']) != request['request_sha256']
            or not call['request_fingerprint'] == request['request_sha256'] == receipt['request_sha256']
            or receipt['attempt_id'] != attempt['attempt_id'] or attempt['outcome_unknown']
            or receipt['truncated'] or receipt['http_status'] != 200
            or receipt['response_sha256'] != hashlib.sha256(body).hexdigest()):
        raise ValueError('scoped Radiation repair does not match its archived input and live receipts')
    opinion = SPECIALTY_MODELS['radiation'].model_validate(output)
    if specialist_content_problems(opinion, 'radiation'):
        raise ValueError('repaired Radiation no longer passes the current content boundary')
    request_context, _ = json.JSONDecoder().raw_decode(request['body']['messages'][-1]['content'])
    patient_refs = {row['id']: row['text'] for row in request_context['patient_spans']}
    if patient_refs != {span.id: span.text for span in run.spans}:
        raise ValueError('repaired Radiation patient snapshot does not match the live handoff')
    visible_evidence = {row['id']: row for row in run.context()['evidence']}
    if any(visible_evidence.get(row['id']) != row for row in request_context['evidence']):
        raise ValueError('repaired Radiation evidence snapshot does not match the live handoff')
    [reply] = recovery['provider_outputs']
    raw_reply = json.loads(body)
    [raw_tool] = raw_reply['choices'][0]['message']['tool_calls']
    patch = json.loads(raw_tool['function']['arguments'])
    merged = repair['merged_candidate']
    submitted_patch = {}
    for index, issue in enumerate(first['allowed_scope'], 1):
        corrected = merged
        for part in issue['path']:
            corrected = corrected[part]
        submitted_patch[f'edit_{index}'] = corrected
    admission = archive.read(folder / 'admission.json')
    if (raw_reply != reply['provider_envelope']
            or reply['logical_request_id'] != call['logical_request_id']
            or not raw_tool['function']['name'] == reply['returned_function']
            == request['body']['tool_choice']['function']['name']
            or raw_tool['function']['arguments'] != reply['wire_arguments'] or patch != submitted_patch
            or digest(request['body']['tools'][0]['function']['parameters']) != historical_request['repair_schema_sha256']
            or digest(historical_request) != admission['preflight_sha256']):
        raise ValueError('the provider reply did not bind to the recorded Radiation repair')
    record = RoleExecutionRecord(
        role='radiation', stage='radiation', execution_status='completed',
        detail='交接复验使用经一次定点修复和复验的合成专科意见。',
        elapsed_seconds=call['elapsed_seconds'], input_sha256=call['prompt_sha256'],
        output_sha256=digest(output), output_chars=len(opinion.model_dump_json()),
        p_refs=list(patient_refs), e_refs=[row['id'] for row in request_context['evidence']],
        candidate_integrity='full', transport_status=call['transport_status'])
    run.specialists.append(SpecialistRun(record=record, opinion=opinion))
    run.write('sources/targeted_radiation.json', {
        'origin': 'Accepted single live field repair on the anchored archived synthetic Radiation response.',
        'run_id': settlement['run_id'], 'input_sha256': execution['input_sha256'], 'record': record,
        'request_sha256': call['request_fingerprint'], 'response_sha256': receipt['response_sha256'],
        'output_sha256': record.output_sha256, 'repaired_fields': sorted(allowed_paths),
    })


def load_radiation(run, out):
    if run.component == 'handoff_qualified':
        repaired_radiation(run, out)
    else:
        retained_radiation(run, out)


def run_component(run, out, revalidated):
    prepared = snapshot(run, out, revalidated)
    if run.component == 'radiation':
        run.specialist('radiation', prepared, tuple(run.specialists))
        run.checkpoint()
        return {'radiation': run.specialists[-1].record.model_dump(mode='json')}
    source_prepare = archive.read(archive.RUN2 / 'roles/prepare/record.json')
    if source_prepare['execution_status'] != 'failed' or source_prepare['output_sha256'] is not None:
        raise ValueError('historical Prepare fallback differs from the frozen snapshot')
    run.stages.append(RoleExecutionRecord(
        role='prepare', stage='prepare', execution_status='failed', elapsed_seconds=0,
        detail='恢复的合成病例使用历史 Prepare 缺席记录和本地回退。'))
    run.write('roles/prepare/record.json', run.stages[-1])
    run.write('roles/prepare/historical_source.json', {
        'archived_run_id': archive.RUN2.name, 'archived_record_sha256': digest(source_prepare),
    })
    load_radiation(run, out.parent)
    validate_upstream(run, 'oncology_pharmacy', settled=True)
    run.pharmacy_targets = collect_targets(prepared, run.specialists)
    run.specialist('oncology_pharmacy', prepared, tuple(run.specialists))
    targets, checks = run.pharmacy_coverage()
    run.write('roles/oncology_pharmacy/reconciliation.json', {'targets': targets, 'checks': checks})
    run.chair_readiness = assess_chair_readiness(run.specialists, targets, checks)
    run.write('chair_readiness.json', run.chair_readiness)
    run.synthesis_mode = 'final' if run.chair_readiness.final_ready else 'provisional'
    initial = run.review_changes(run.chair(prepared))
    if initial:
        run.write('drafts/initial.json', initial)
    initial_review = run.audit(initial)
    if initial_review:
        run.write('drafts/initial_review.json', initial_review)
    draft, review = run.revise_once(prepared, initial, initial_review)
    result = run.finalize(prepared, draft, review)
    return {'report_status': result.report.status, 'decision_published': result.report.decision is not None}


def preflight(out):
    e2e = settings('e2e')
    labels = Run.reserve_after(SimpleNamespace(config=e2e), 'prepare')
    check = GlobalBudget(e2e, lambda: None).preflight(labels)
    if not check['feasible']:
        raise ValueError(f'E2E budget not feasible: {check["shortfalls"]}')
    allocations = {}
    for mode in WINDOWS:
        config = settings(mode, live_handoff=False)
        allocations[mode] = config.model_dump(mode='json')
    manifest = {'patient_fixture_sha256': hashlib.sha256(archive.FIXTURE.read_bytes()).hexdigest(),
                'model': MODEL, 'endpoint': ENDPOINT, 'discovery_file_sha256': hashlib.sha256(
                    (out / 'provider_models.json').read_bytes()).hexdigest(),
                'max_campaign_tokens': TOKEN_LIMIT, 'max_campaign_physical_requests': POST_LIMIT,
                'campaign_allocation_policy': 'Serialized run envelopes reduced by prior settled upper-bound consumption',
                'configurations': allocations, 'e2e_governed_preflight': check,
                'historical_snapshot_sha256': archive.input_snapshot()['snapshot_sha256']}
    path = out / 'campaign_preflight_v2.json'
    if path.exists() and archive.read(path) != manifest:
        raise ValueError('frozen preflight differs')
    if not path.exists():
        archive.write(path, manifest)
    return manifest


def campaign_source_manifest():
    files = archive.source_manifest()
    for path in Path(__file__).resolve().parent.glob('v10_1_closure*.py'):
        files[str(path.relative_to(archive.ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return files


def handoff_preflight(out, component, eligibility, config):
    patient = archive.FIXTURE.read_bytes()
    upstream = archive.read(archive.RUN2 / 'execution.json')
    provider = StageBoyue(config, api_key='offline-preflight')
    with TemporaryDirectory(prefix='ttbm-handoff-preflight-') as directory:
        root = Path(directory)
        run = ClosureRun(config, root, provider, component=component, input_bytes=patient,
                         clinical_as_of=upstream['clinical_as_of'], knowledge_cutoff=upstream['knowledge_cutoff'])
        prepared = snapshot(run, root, eligibility)
        load_radiation(run, out)
        validate_upstream(run, 'oncology_pharmacy', settled=True)
        run.pharmacy_targets = collect_targets(prepared, run.specialists)
        request = archive.capture(run, lambda: run.specialist('oncology_pharmacy', prepared, tuple(run.specialists)))
        provider.stage = 'oncology_pharmacy'
        provider.execution_id = '0' * 32
        schema = request['recovery'].contract.schema
        body = provider._body(schema, request['prompt'])
        estimated = provider.estimate_input_tokens(response_model=schema, prompt=request['prompt'])
        context = run.budget.context_input_estimate(estimated)
        downstream = run.reserve_after('oncology_pharmacy')
        radiation_signature = digest(archive.read(run.run_dir / 'sources/targeted_radiation.json'))
        shortfalls = run.budget._governed_capacity_shortfalls(
            (1, estimated, config.output_limit('oncology_pharmacy')), downstream)
        if shortfalls or context > config.input_limit('oncology_pharmacy'):
            raise ValueError(f'handoff first dispatch preflight failed: {shortfalls}, context={context}')
    return {
        'model': MODEL, 'endpoint': ENDPOINT, 'configuration': config.model_dump(mode='json'),
        'historical_snapshot_sha256': archive.input_snapshot()['snapshot_sha256'],
        'eligible_historical_roles': eligibility,
        'targeted_radiation_sha256': radiation_signature,
        'first_prompt_sha256': hashlib.sha256(request['prompt'].encode()).hexdigest(),
        'first_schema_sha256': digest(body['tools'][0]['function']['parameters']),
        'first_request_sha256_excluding_execution_identity': handoff_request_signature(body, provider.execution_id),
        'first_dispatch_input_estimate': estimated, 'first_context_input_estimate': context,
        'mandatory_downstream_stages': downstream,
        'source_files': campaign_source_manifest(),
    }


def dispatch(out, component, eligibility):
    config = settings(component)
    handoff = component in ('handoff', 'handoff_qualified')
    manifest = handoff_preflight(out, component, eligibility, config) if handoff else preflight(out)
    directory = out / component
    spent, attempted = 0, 0
    for folder in (out / name for name in LIVE_TRANSCRIPTS if name != component):
        if folder.exists():
            previous = archive.read(folder / 'settlement.json')
            spent += previous['settled_input_upper'] + previous['settled_output_upper']
            attempted += previous['settled_physical_upper']
    if spent + config.max_total_tokens > TOKEN_LIMIT or attempted + config.max_physical_requests > POST_LIMIT:
        raise RuntimeError('shared campaign cannot reserve this complete run envelope')
    discovery = archive.read(out / 'provider_models.json')
    if discovery['status'] != 'VERIFIED' or MODEL not in discovery['available_ids']:
        raise RuntimeError('exact configured model does not match provider discovery')
    provider = StageBoyue(config)
    provider.validate_configuration()
    if provider.url != ENDPOINT:
        raise RuntimeError('credential configuration differs from the frozen endpoint')
    patient = archive.FIXTURE.read_bytes()
    if not patient.startswith(b'SYNTHETIC_MDT_CASE_001'):
        raise RuntimeError('closure campaign requires the authorized fixture')
    upstream_execution = archive.read(archive.RUN2 / 'execution.json')
    directory.mkdir(mode=0o700)
    if handoff:
        archive.write(directory / 'preflight.json', manifest)
    archive.write(directory / 'admission.json', {
        'manifest_sha256': archive.sha(manifest), 'before_tokens_upper': spent,
        'before_physical_attempts': attempted, 'retained_request_cap': config.max_physical_requests,
        'reserved_tokens': config.max_total_tokens,
        'source_commit': archive.source_commit(), 'source_files': campaign_source_manifest()})
    run = ClosureRun(config, directory, provider, component=component, input_bytes=patient,
                     first_request_signature=manifest.get('first_request_sha256_excluding_execution_identity'),
                     clinical_as_of=upstream_execution['clinical_as_of'],
                     knowledge_cutoff=upstream_execution['knowledge_cutoff'])
    result = None
    try:
        if component == 'e2e':
            execution = run.execute()
            result = {'report_status': execution.report.status,
                      'decision_published': execution.report.decision is not None}
        else:
            result = run_component(run, directory, eligibility)
    except Exception as exc:
        run.abort('failed', f'{type(exc).__name__}: {exc}')
        raise
    finally:
        physical, input_upper, output_upper = run.budget.totals()
        calls = run.budget.calls
        archive.write(directory / 'settlement.json', {
            'run_id': run.run_dir.name, 'source_sha256': run.source_hash,
            'logical_requests': len(calls), 'physical_attempts': sum(len(call.transport_attempts) for call in calls),
            'settled_physical_upper': physical, 'settled_input_upper': input_upper, 'settled_output_upper': output_upper,
            'reported_input_tokens': sum(call.input_tokens or 0 for call in calls),
            'reported_output_tokens': sum(call.output_tokens or 0 for call in calls),
            'outcome_unknown': sum(attempt.outcome_unknown for call in calls for attempt in call.transport_attempts),
            'transport_retries': run.budget.transport_retries, 'result': result,
            'stages': [stage.model_dump(mode='json') for stage in run.stages]})
    print(component, run.run_dir, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('out', type=Path)
    parser.add_argument('--run', choices=(*WINDOWS, 'handoff_qualified'))
    parser.add_argument('--eligibility', type=Path, help='JSON mapping of revalidated upstream role to original digest')
    args = parser.parse_args()
    os.umask(0o077)
    if args.run is None:
        preflight(args.out)
    else:
        eligibility = archive.read(args.eligibility) if args.eligibility else None
        with (args.out / 'campaign.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            dispatch(args.out, args.run, eligibility)


if __name__ == '__main__':
    main()
