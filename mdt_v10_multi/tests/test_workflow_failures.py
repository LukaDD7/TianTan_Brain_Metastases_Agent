"""Faults injected in the production POST path of an entirely fictional MDT."""
import hashlib
import json

import httpx
import pytest

from mdt_v10_multi import transport
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.models import ClinicalRoles, MDTDraft, MDTReport, ReviewRecord
from mdt_v10_multi.pipeline import Run, digest
from mdt_v10_multi.render import ROLE_NAMES
from workflow_gateway import FIXTURES, OPINIONS, WorkflowGateway, envelope, run_fixture


def read(run, name):
    return json.loads((run.run_dir / name).read_bytes())


def chair_opinion(gateway, role):
    ctx = next(ctx for stage, _, ctx in gateway.bodies if stage == 'orchestrator')
    return next(row for row in ctx['upstream_opinions'] if row['role'] == role)


@pytest.mark.parametrize('failed', ['imaging', 'oncology_pharmacy', 'orchestrator', 'evidence_auditor', 'revise'])
def test_terminal_stage_loss_reaches_report(tmp_path, monkeypatch, failed):
    def stop(stage, *_):
        if stage == failed:
            return httpx.Response(401)

    gateway = WorkflowGateway(monkeypatch, stop)
    result = run_fixture(tmp_path)
    record = read(result, f'roles/{failed}/record.json')
    assert record['execution_status'] == 'failed' and record['transport_status'] == 'TRANSPORT_FAILED'
    assert gateway.counts[failed] == 1
    assert read(result, f'roles/{failed}/candidates.json') == []
    assert not (result.run_dir / f'roles/{failed}/output.json').exists()
    execution = read(result, 'execution.json')
    calls = execution['model_calls']
    assert len(gateway.bodies) == len(calls)
    assert execution['observed_usage']['field_repair'] == execution['observed_usage']['regenerate'] == 0
    report = result.report
    research = read(result, 'drafts/research_review.json')
    assert report.decision is None
    assert read(result, 'sources/patient.json') == [row.model_dump(mode='json') for row in report.patient_sources]
    assert len(research['specialists']) == 6
    if failed in ClinicalRoles:
        row = chair_opinion(gateway, failed)
        assert row['opinion'] is None and row['execution_status'] == 'failed'
        assert [item['record']['role'] for item in research['specialists'] if item['opinion'] is None] == [failed]
        assert report.status == 'incomplete' and any(ROLE_NAMES[failed] in msg for msg in report.limitations)
        assert all(f'specialists/{failed}/' not in item['target']
                   for item in read(result, 'drafts/initial.json')['specialist_dispositions'])
        if failed == 'oncology_pharmacy':
            ctx = next(c for s, _, c in gateway.bodies if s == 'orchestrator')
            assert ctx['pharmacy_targets'] and ctx['pharmacy_checks'] == []
            assert research['pharmacy_delta_checks'] == []
    elif failed == 'orchestrator':
        assert report.review_status == 'not_generated' and report.selected_draft_sha256 is None
        assert not (result.run_dir / 'drafts/initial.json').exists()
        assert research['decision'] is None and research['review_history'] == []
        assert gateway.counts['evidence_auditor'] == 0
        assert read(result, 'roles/evidence_auditor/record.json')['execution_status'] == 'not_attempted'
    else:
        initial = read(result, 'drafts/initial.json')
        assert report.selected_draft_sha256 == digest(initial)
        assert initial == research['decision']
        assert gateway.counts['re_review'] == 0
        if failed == 'evidence_auditor':
            assert gateway.counts['revise'] == 0
            assert report.review_status == 'unavailable' and report.selected_review_stage is None
            assert read(result, 'drafts/initial_review.json')['findings'] is research['audit_findings'] is None
            assert '问题数量未知' in (result.run_dir / 'report.md').read_text()
        else:
            assert report.review_status == 'major_findings' and report.selected_review_stage == 'evidence_auditor'
            assert not (result.run_dir / 'drafts/revision_edits.json').exists()
            assert research['revision_edits'] is None and research['audit_findings']
            assert initial['actions'][0]['action_id'] == initial['sequence'][0]['action_ids'][0]


@pytest.mark.parametrize('defect', ['length', 'wrong_function', 'broken_json', 'length_twice'])
def test_unfinished_function_is_never_a_handoff(tmp_path, monkeypatch, defect):
    def interrupt(stage, number, body, ctx, value):
        if stage == 'imaging' and (number == 1 or defect == 'length_twice'):
            return envelope(body, value, number, finish='length' if defect.startswith('length') else 'tool_calls',
                            raw='{"assessment":[{"statement":"CUT_OFF_SENTINEL', wrong_function=defect == 'wrong_function')

    gateway = WorkflowGateway(monkeypatch, interrupt)
    result = run_fixture(tmp_path)
    calls = [c for c in read(result, 'execution.json')['model_calls'] if c['stage'] == 'imaging']
    assert [c['operation'] for c in calls] == ['initial', 'regenerate']
    assert [len(c['transport_attempts']) for c in calls] == [1, 1]
    assert calls[0]['logical_request_id'] != calls[1]['logical_request_id']
    assert read(result, 'roles/imaging/provider_outputs.json')[0]['wire_arguments'].endswith('CUT_OFF_SENTINEL')
    assert all('CUT_OFF_SENTINEL' not in json.dumps(body) for stage, body, _ in gateway.bodies if stage != 'imaging')
    candidates = read(result, 'roles/imaging/candidates.json')
    assert candidates[0]['value'] is None and candidates[0]['status'] == 'rejected'
    if defect == 'length_twice':
        assert candidates[1]['value'] is None and chair_opinion(gateway, 'imaging')['opinion'] is None
        assert result.report.status == 'incomplete' and result.report.decision is None
    else:
        assert candidates[1]['status'] == 'accepted' and chair_opinion(gateway, 'imaging')['opinion']
        assert result.report.status == 'complete'


@pytest.mark.parametrize('patch_outcome', ['truncated', 'malformed', 'unauthorized', 'response_lost'])
def test_unavailable_local_patch_preserves_independent_validated_content(tmp_path, monkeypatch, patch_outcome):
    def interrupt(stage, number, body, ctx, value):
        if stage != 'imaging':
            return
        if number == 1:
            value['proposed_actions'] = [{'action': 'Unverified procedure', 'rationale': 'Synthetic correction.',
                'kind': 'testing', 'intent': 'consider', 'procedure': {'name': 'Sim', 'pharmacy_risk': 'BAD'},
                'p_refs': ['P0005']}]
            return value
        assert 'FieldCorrections' in body['tool_choice']['function']['name']
        if patch_outcome == 'unauthorized':
            return httpx.Response(401)
        if patch_outcome == 'response_lost':
            raise httpx.RemoteProtocolError('synthetic response loss')
        return envelope(body, value, number, finish='length' if patch_outcome == 'truncated' else 'tool_calls',
                        raw='{"edit_1":"CUT_PATCH')

    monkeypatch.setattr(transport, 'backoff', lambda *_: 0)
    gateway = WorkflowGateway(monkeypatch, interrupt)
    result = run_fixture(tmp_path)
    record = read(result, 'roles/imaging/record.json')
    assert record['candidate_integrity'] == 'partial'
    assert [i['location'] for i in record['isolated_items']] == ['proposed_actions/0']
    row = chair_opinion(gateway, 'imaging')
    assert row['opinion']['assessment'][0]['statement'] == OPINIONS['imaging'][0]
    assert not row['opinion'].get('proposed_actions') and row['candidate_integrity'] == 'partial'
    assert all('CUT_PATCH' not in json.dumps(ctx) and 'Unverified procedure' not in json.dumps(ctx)
               for stage, _, ctx in gateway.bodies if stage != 'imaging')
    first, repair = [c for c in read(result, 'execution.json')['model_calls'] if c['stage'] == 'imaging']
    assert (first['operation'], repair['operation']) == ('initial', 'field_repair')
    if patch_outcome == 'response_lost':
        assert gateway.counts['imaging'] == 3
        first_send, resend = repair['transport_attempts']
        assert first_send['outcome_unknown'] and not first_send['duplicate_possible']
        assert resend['outcome_unknown'] and resend['duplicate_possible']
    else:
        assert gateway.counts['imaging'] == 2
    assert result.report.status == 'incomplete' and result.report.decision is None
    assert result.report.synthesis_mode == 'provisional'
    candidates = read(result, 'roles/imaging/candidates.json')
    assert candidates[0]['status'] == 'partial'
    if patch_outcome in ('truncated', 'malformed'):
        assert len(candidates) == 2 and candidates[1]['status'] == 'rejected' and candidates[1]['value'] is None
    else:
        expected = 'OUTCOME_UNKNOWN' if patch_outcome == 'response_lost' else 'TRANSPORT_FAILED'
        assert record['transport_status'] == repair['transport_status'] == expected
        assert repair['output_tokens'] is None and repair['finish_reason'] is None
        assert len(candidates) == len(read(result, 'roles/imaging/provider_outputs.json')) == 1
        assert candidates[0]['accepted_after'] == 'unavailable_patch'


@pytest.mark.parametrize('defect', ['optional_action', 'core_observation', 'foreign_source', 'unfinished'])
def test_budget_rejected_patch_preserves_only_independent_items(tmp_path, monkeypatch, defect):
    def interrupt(stage, number, body, ctx, value):
        if stage != 'imaging':
            return
        assert number == 1
        if defect == 'unfinished':
            return envelope(body, value, number, finish='length', raw='{"assessment":[')
        value['proposed_actions'] = [{'action': 'Isolated synthetic procedure',
            'rationale': 'Synthetic correction.', 'kind': 'testing', 'intent': 'consider',
            'procedure': {'name': 'Sim', 'pharmacy_risk': 'BAD'}, 'p_refs': ['P0005']}]
        if defect == 'core_observation':
            value['specialty_details']['lesions'][0]['certainty'] = 'BAD'
        if defect == 'foreign_source':
            value['proposed_actions'][0]['p_refs'] = ['P9999']
        return value

    settings = MultiConfig(budget_mode='governed', api_base='https://workflow.invalid/v1', reasoning_effort='low',
                           external_tools=[], guideline_manifest=str(FIXTURES / 'manifest.json'),
                           chair_interface='legacy', max_recovery_requests=0, max_transport_retries=0)
    gateway = WorkflowGateway(monkeypatch, interrupt)
    result = run_fixture(tmp_path, settings=settings)
    record = read(result, 'roles/imaging/record.json')
    assert gateway.counts['imaging'] == len(record['call_indices']) == 1
    assert result.report.status == 'incomplete' and result.report.decision is None
    opinion = chair_opinion(gateway, 'imaging')['opinion']
    if defect != 'optional_action':
        assert record['execution_status'] == 'failed' and opinion is None
        assert not (result.run_dir / 'roles/imaging/output.json').exists()
        return

    assert record['execution_status'] == 'completed' and record['candidate_integrity'] == 'partial'
    assert [item['location'] for item in record['isolated_items']] == ['proposed_actions/0']
    assert opinion['assessment'][0]['statement'] == OPINIONS['imaging'][0]
    assert opinion['specialty_details']['lesions'] and 'proposed_actions' not in opinion
    assert all('Isolated synthetic procedure' not in json.dumps(ctx) for stage, _, ctx in gateway.bodies
               if stage != 'imaging')
    first, = read(result, 'roles/imaging/candidates.json')
    assert first['status'] == 'partial' and first['accepted_after'] == 'undispatched_patch'
    assert first['value']['proposed_actions'][0]['action'] == 'Isolated synthetic procedure'
    recovery = read(result, 'roles/imaging/recovery.json')
    assert recovery['validation_attempts'][-1]['mode'] == 'local_revalidation_after_undispatched_patch'
    assert 'recovery request budget exhausted' in recovery['patch_admission_denial']


@pytest.mark.parametrize('defect', ['wrong_repair_identity', 'truncated_wrong_identity', 'truncated_multiple_calls',
                                    'legacy_foreign_function', 'extra_choice', 'foreign_run', 'foreign_source',
                                    'partial_foreign_run', 'partial_foreign_source', 'partial_extra_field',
                                    'malformed_nonobject_identity', 'malformed_nonobject_source',
                                    'required_observation'])
def test_unavailable_patch_cannot_clear_identity_or_core_fact_failure(tmp_path, monkeypatch, defect):
    def interrupt(stage, number, body, ctx, value):
        if stage != 'imaging':
            return
        if number == 1:
            if defect == 'required_observation':
                value['specialty_details']['lesions'][0]['certainty'] = 'BAD'
            else:
                value['proposed_actions'] = [{'action': '未核提议', 'rationale': '合成', 'kind': 'testing',
                    'intent': 'consider', 'procedure': {'name': 'Sim', 'pharmacy_risk': 'BAD'}, 'p_refs': ['P0005']}]
            return value
        assert 'FieldCorrections' in body['tool_choice']['function']['name']
        if defect == 'required_observation':
            return httpx.Response(401)
        unusable_arguments = {
            'partial_foreign_run': '{"run_id":"other-run","edit_1":',
            'partial_foreign_source': '{"edit_1":{"p_refs":["P9999"]},"next":',
            'partial_extra_field': '{"extra_slot":1,"edit_1":',
            'malformed_nonobject_identity': '[{"run_id":"other-run"}]',
            'malformed_nonobject_source': '[{"p_refs":["P9999"]}]',
        }
        if defect in unusable_arguments:
            return envelope(body, value, number, raw=unusable_arguments[defect],
                            finish='length' if defect.startswith('partial') else 'tool_calls')
        if defect in ('legacy_foreign_function', 'extra_choice', 'foreign_run', 'foreign_source'):
            args = {'foreign_run': {'edit_1': 'none', 'run_id': 'other-run'},
                    'foreign_source': {'edit_1': {'p_refs': ['P9999']}}}.get(defect, {})
            response = envelope(body, args, number, finish='length').json()
            foreign = {'function': {'name': 'other_request', 'arguments': '{}'}}
            if defect == 'legacy_foreign_function':
                response['choices'][0]['message'] = {'function_call': foreign['function']}
            if defect == 'extra_choice':
                response['choices'].append({'message': {'tool_calls': [foreign]}, 'finish_reason': 'tool_calls'})
            return httpx.Response(200, json=response)
        if defect == 'truncated_multiple_calls':
            response = envelope(body, value, number, finish='length').json()
            response['choices'][0]['message']['tool_calls'].append(
                {'function': {'name': 'another_request', 'arguments': '{}'}})
            return httpx.Response(200, json=response)
        return envelope(body, value, number, finish='length' if defect == 'truncated_wrong_identity' else 'tool_calls',
                        wrong_function=True)

    gateway = WorkflowGateway(monkeypatch, interrupt)
    run = run_fixture(tmp_path)
    assert gateway.counts['imaging'] == 2
    assert chair_opinion(gateway, 'imaging')['opinion'] is None
    assert run.report.status == 'incomplete' and run.report.decision is None
    assert not (run.run_dir / 'roles/imaging/output.json').exists()


def test_retried_revision_executes_one_edit_and_one_review(tmp_path, monkeypatch):
    def lose_response(stage, number, *_):
        if stage == 'revise' and number == 1:
            raise httpx.RemoteProtocolError('synthetic read interruption')

    monkeypatch.setattr(transport, 'backoff', lambda *_: 0)
    gateway = WorkflowGateway(monkeypatch, lose_response)
    result = run_fixture(tmp_path)
    e = read(result, 'execution.json')
    call, = (c for c in e['model_calls'] if c['stage'] == 'revise')
    first, second = call['transport_attempts']
    assert first['outcome_unknown'] and second['duplicate_possible']
    assert first['attempt_id'] != second['attempt_id'] and call['transport_states'] == [
        'PENDING', 'IN_PROGRESS', 'RETRYING', 'IN_PROGRESS', 'COMPLETED']
    drafts = [body for stage, body, _ in gateway.bodies if stage == 'revise']
    assert drafts[0] == drafts[1] and transport.fingerprint(drafts[0]) == call['request_fingerprint']
    assert e['observed_usage']['semantic_revision'] == e['observed_usage']['transport_retries'] == 1
    assert e['observed_usage']['regenerate'] == e['observed_usage']['field_repair'] == 0
    assert (len(gateway.bodies), len(e['model_calls']), len(e['tool_operations'])) == (12, 11, 10)
    assert len(read(result, 'roles/revise/candidates.json')) == gateway.counts['re_review'] == 1
    assert len(read(result, 'drafts/revision_edits.json')['current_status']) == 1
    assert result.report.selected_draft_sha256 == read(result, 'drafts/revision_review.json')['draft_sha256']
    assert result.report.status == 'complete'


def test_two_runs_keep_evidence_opinions_and_audits_separate(tmp_path, monkeypatch):
    folder = tmp_path / 'corpus'
    folder.mkdir()
    manifest = json.loads((FIXTURES / 'manifest.json').read_bytes())
    def corpus(marker):
        raw = (FIXTURES / 'evidence.txt').read_bytes().replace(b'Orbit imaging comparison:', marker + b' Orbit imaging comparison:')
        (folder / 'evidence.txt').write_bytes(raw)
        manifest['corpora'][0]['text_sha256'] = hashlib.sha256(raw).hexdigest()
        (folder / 'manifest.json').write_text(json.dumps(manifest))

    settings = MultiConfig(api_base='https://workflow.invalid/v1', reasoning_effort='low',
                           external_tools=[], guideline_manifest=str(folder / 'manifest.json'),
                           chair_interface='legacy', upstream_interface='legacy')
    adapter = StageBoyue(settings, api_key='offline-placeholder')
    runs = []
    final = Run.finalize
    def capture(run, *args):
        runs.append(run)
        return final(run, *args)
    monkeypatch.setattr(Run, 'finalize', capture)
    gateway = WorkflowGateway(monkeypatch)
    corpus(b'RUN_A_EVIDENCE')
    a = run_fixture(tmp_path, settings=settings, provider=adapter)
    separator = len(gateway.bodies)
    old_body = next(body for stage, body, _ in gateway.bodies if stage == 'imaging')
    def replay(stage, number, body, ctx, value):
        if stage == 'imaging':
            return envelope(old_body, value, number)
    gateway.inject = replay
    corpus(b'RUN_B_EVIDENCE')
    source = (FIXTURES / 'patient.txt').read_bytes() + b'\nSynthetic visit B only.'
    b = run_fixture(tmp_path, settings=settings, provider=adapter, source=source)
    assert a.report.input_sha256 != b.report.input_sha256 and a.run_dir != b.run_dir
    assert a.report.status == 'complete' and b.report.status == 'incomplete' and b.report.decision is None
    later = gateway.bodies[separator:]
    assert 'RUN_A_EVIDENCE' not in str(later) and 'RUN_B_EVIDENCE' in str(later)
    b_chair = next(ctx for stage, _, ctx in later if stage == 'orchestrator')
    assert next(r['opinion'] for r in b_chair['upstream_opinions'] if r['role'] == 'imaging') is None
    assert read(b, 'roles/imaging/provider_outputs.json')[0]['returned_function'] == old_body['tool_choice']['function']['name']
    assert not (b.run_dir / 'roles/imaging/output.json').exists()
    old_review = ReviewRecord.model_validate(read(a, 'drafts/initial_review.json'))
    old_draft = MDTDraft.model_validate(read(a, 'drafts/initial.json'))
    assert runs[0].audit_matches(old_draft, old_review)
    assert not runs[1].audit_matches(old_draft, old_review)
    count = len(gateway.bodies)
    with pytest.raises(ValueError, match='this run'):
        runs[1].audit(old_draft, initial=old_draft, prior=old_review)
    assert len(gateway.bodies) == count


@pytest.mark.parametrize('reconcile', [True, False])
def test_pharmacist_cannot_close_na_with_a_new_recent_episode(tmp_path, monkeypatch, reconcile):
    from workflow_gateway import PAPERFOLD
    def with_new_medication(stage, number, body, ctx, value):
        if stage == 'prepare':
            value['actual_medications'] = []
        if stage == 'primary_oncology':
            value['specialty_details']['actual_medications'] = []
        if stage == 'oncology_pharmacy':
            assert ctx['pharmacy_targets'] == []
            value = {'applicability': 'applicable' if reconcile and number == 2 else 'not_applicable',
                     'limitations': ['合成核对意见'], 'specialty_details': {'reconciled_medications': [
                         {**PAPERFOLD, 'entry_kind': 'medication'}]}}
        return value

    gateway = WorkflowGateway(monkeypatch, with_new_medication)
    run = run_fixture(tmp_path)
    assert gateway.counts['oncology_pharmacy'] == 2
    assert read(run, 'roles/oncology_pharmacy/candidates.json')[0]['status'] == 'rejected'
    if reconcile:
        assert read(run, 'roles/oncology_pharmacy/reconciliation.json')['checks'][0]['status'] == 'unreviewed'
        ctx = next(c for s, _, c in gateway.bodies if s == 'orchestrator')
        assert ctx['pharmacy_targets'][0]['context'] == 'Paperfold' and ctx['pharmacy_checks'][0]['target'] == 'RX001'
    else:
        assert chair_opinion(gateway, 'oncology_pharmacy')['opinion'] is None
        assert run.report.status == 'incomplete' and run.report.decision is None


def test_pharmacy_information_gap_is_preserved_without_becoming_a_medication_target(tmp_path, monkeypatch):
    from workflow_gateway import PAPERFOLD
    gap = {'component': {'name': '未记录的合并用药（待补充用药史）'}, 'status': 'unknown',
           'actual_use': '病历未提供该类别明细。', 'p_refs': ['P0007'], 'entry_kind': 'information_gap'}
    def classify(stage, number, body, ctx, value):
        if stage == 'oncology_pharmacy':
            value['specialty_details']['reconciled_medications'] = [
                {**PAPERFOLD, 'entry_kind': 'medication'}, gap]
        return value
    gateway = WorkflowGateway(monkeypatch, classify)
    run = run_fixture(tmp_path)
    opinion = read(run, 'roles/oncology_pharmacy/output.json')
    assert opinion['specialty_details']['reconciled_medications'][1]['entry_kind'] == 'information_gap'
    assert any('未记录的合并用药' in row for row in opinion['limitations'])
    reconciliation = read(run, 'roles/oncology_pharmacy/reconciliation.json')
    assert all(target['context'] != gap['component']['name'] for target in reconciliation['targets'])
    chair = next(ctx for stage, _, ctx in gateway.bodies if stage == 'orchestrator')
    assert all(target['context'] != gap['component']['name'] for target in chair['pharmacy_targets'])
    assert gap['component']['name'] in str(chair['upstream_opinions'])


@pytest.mark.parametrize('change', ['same', 'change_component', 'withdraw_after_failure', 'remain_after_failure'])
def test_revision_uses_pharmacy_scope_of_selected_draft(tmp_path, monkeypatch, change):
    from workflow_gateway import add_chair_target
    def change_scope(stage, number, body, ctx, value):
        if stage == 'orchestrator':
            return add_chair_target(stage, number, body, ctx, value)
        if stage == 'pharmacy_delta' and change.endswith('_after_failure'):
            return httpx.Response(401)
        if stage == 'revise' and change in ('change_component', 'withdraw_after_failure'):
            target = ctx['draft_to_revise']['actions'][1]['target_id']
            replacement = {'action': '核对改后组分', 'rationale': '核对合成组分变更后的安全范围。', 'kind': 'supportive', 'intent': 'conditional',
                           'p_refs': ['P0007'], 'components': [{'name': 'Lakewing', 'route': 'oral', 'formulation': 'tablet'}]}
            value['actions'] = [{'target_id': target, 'reason': '核对变更', 'finding_ids': [],
                                 'replacement': replacement if change == 'change_component' else None}]
        return value
    gateway = WorkflowGateway(monkeypatch, change_scope)
    run = run_fixture(tmp_path)
    assert run.report.selected_review_stage == 're_review'
    ctx = next(c for s, _, c in gateway.bodies if s == 're_review')
    old = next(t for t in ctx['pharmacy_targets'] if t['id'] == 'RX003')
    assert old['components'][0]['name'] == 'Inkwing'
    if change in ('same', 'remain_after_failure'):
        assert old['action_ref'] == 'A2'
    else:
        assert 'action_ref' not in old
    if change == 'withdraw_after_failure':
        assert run.report.status == 'complete'
        assert [a.action_id for a in run.report.decision.actions] == ['A1']
        assert read(run, 'roles/pharmacy_delta/record.json')['transport_status'] == 'TRANSPORT_FAILED'
    elif change == 'change_component':
        assert ctx['draft']['actions'][1]['components'][0]['name'] == 'Lakewing'
        assert run.report.status == 'restricted'
    elif change == 'remain_after_failure':
        assert run.report.status == 'restricted' and run.report.decision is None


@pytest.mark.parametrize('branch', ['active', 'withdrawn', 'abandoned_revision', 'separate_target',
                                    'annotated_separate_target', 'ambiguous_separate_target'])
def test_delta_quarantine_follows_selected_scope(tmp_path, monkeypatch, branch):
    from workflow_gateway import add_chair_target
    from scripts.v10_1_replay_interface import load_run, review_snapshot

    separate = branch.endswith('separate_target')

    def fault(stage, number, body, ctx, value):
        if stage == 'orchestrator' and branch != 'abandoned_revision':
            add_chair_target(stage, number, body, ctx, value)
            if separate:
                value['actions'].append(dict(value['actions'][-1], action_key='other',
                                             components=[{'name': 'Second-Object'}]))
        if stage == 'pharmacy_delta':
            if number == 2:
                return httpx.Response(401)
            value['checks'].reverse()  # submission order does not designate the affected target
            for row in value['checks']:
                if row['target'] == ctx['pharmacy_targets'][0]['id']:
                    row.update(status='BAD', assessment='DELTA_QUARANTINE_SENTINEL')
                    if branch == 'annotated_separate_target':
                        row['target'] += ' 附注记录'
                    if branch == 'ambiguous_separate_target':
                        row['target'] += ' 或 ' + ctx['pharmacy_targets'][1]['id']
        if stage == 'revise':
            if branch == 'abandoned_revision':
                added = add_chair_target('orchestrator', 1, body, ctx, {'actions': []})['actions'][0]
                value['actions'] = [{'target_id': None, 'reason': '合成修稿新增组分。', 'replacement': added}]
            elif branch == 'withdrawn' or separate:
                value['actions'] = [{'target_id': ctx['draft_to_revise']['actions'][1]['target_id'],
                                     'reason': '合成修订撤回该组分。', 'replacement': None}]
        if stage == 're_review' and branch == 'abandoned_revision':
            return httpx.Response(401)
        return value

    gateway = WorkflowGateway(monkeypatch, fault)
    run = run_fixture(tmp_path)
    record = read(run, 'roles/pharmacy_delta/record.json')
    assert record['candidate_integrity'] == 'partial'
    assert 'DELTA_QUARANTINE_SENTINEL' in record['isolated_items'][0]['submitted_json']
    assert gateway.counts['pharmacy_delta'] == 2
    research = read(run, 'drafts/research_review.json')
    selected_isolation = branch in ('active', 'ambiguous_separate_target')
    assert bool(MDTReport.model_validate(research).isolated_items) == selected_isolation
    assert any('隔离条目' in m for m in run.report.limitations) == selected_isolation
    ctx = next(ctx for s, _, ctx in gateway.bodies if s == 're_review')
    assert bool(ctx['upstream_isolated_items']) == (selected_isolation or branch == 'abandoned_revision')
    restored, _ = load_run(run.run_dir, FIXTURES / 'patient.txt', tmp_path / 'replay', live=False)
    stages = read(run, 'execution.json')['stages']
    archived = review_snapshot(restored, run.run_dir, stages[:next(i for i, r in enumerate(stages) if r['stage'] == 're_review')])
    revision = MDTDraft.model_validate(read(run, 'drafts/revision.json'))
    assert [item.notice() for item in archived.non_specialist_isolations(revision)] == ctx['upstream_isolated_items']
    assert run.report.selected_review_stage == ('evidence_auditor' if branch == 'abandoned_revision' else 're_review')
    if branch == 'withdrawn':
        assert run.report.status == 'complete' and [a.action_id for a in run.report.decision.actions] == ['A1']
    elif separate and not selected_isolation:
        assert run.report.status == 'restricted' and [a.action_id for a in run.report.decision.actions] == ['A1']
    else:
        assert run.report.status == 'restricted' and run.report.decision is None
