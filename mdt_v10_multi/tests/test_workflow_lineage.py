import asyncio
import json

import httpx
import pytest

from mdt_v10 import http
from mdt_v10.models import EvidenceItem
from mdt_v10_multi import transport
from mdt_v10_multi.fields import evidence_handoff
from mdt_v10_multi.models import AuditFinding, ClinicalRoles, MDTDraft
from mdt_v10_multi.pipeline import _new_material_review_findings, _unchanged_action_for_finding, digest
from workflow_gateway import FIXTURES, LESION, WorkflowGateway, add_chair_target, run_fixture


def read(run, name):
    return json.loads((run.run_dir / name).read_bytes())


@pytest.mark.parametrize(('locator', 'shown'), [
    ('/sealed/corpus.txt#L3-L5;matched_chars=10:26;excerpt_chars=5:35/100',
     'E0001#L3-L5;matched_chars=10:26;excerpt_chars=5:35/100'),
    ('/sealed/corpus.txt#L3-L5;chars=10:30;pdf_page=6;excerpt_chars=5:20/20',
     'E0001#L3-L5;chars=10:30;pdf_page=6;excerpt_chars=5:20/20'),
    (r'C:\sealed\corpus.txt#L3-L5;chars=1:11', 'E0001#L3-L5;chars=1:11'),
    (r'\\fileserver\share\corpus.txt#L3-L5;private=/sealed/', 'E0001'),
    ('/sealed/corpus.txt', 'E0001'),
    ('registered-document#L3-L5', 'registered-document#L3-L5'),
])
def test_guideline_locator_projection_preserves_original(locator, shown):
    item = EvidenceItem(id='E0001', source_type='guideline', title='Synthetic exercise', locator=locator,
                        excerpt='Fictional passage.', retrieved_at='2031-01-01', content_sha256='1' * 64)
    snapshot = item.model_dump()
    view = evidence_handoff(item)
    assert view['locator'] == shown and view['excerpt'] == item.excerpt
    assert item.model_dump() == snapshot


@pytest.fixture
def complete_run(tmp_path, monkeypatch):
    gateway = WorkflowGateway(monkeypatch)
    return run_fixture(tmp_path), gateway


@pytest.mark.parametrize('stage_at_risk', ['imaging', 'orchestrator'])
def test_sent_post_inactivity_recovers_within_the_original_workflow(tmp_path, monkeypatch, stage_at_risk):
    def minor_fact(stage, _number, _body, _context, value):
        if stage == 'evidence_auditor':
            value['findings'][0].update(severity='minor', category='patient_fact')
        return value

    gateway = WorkflowGateway(monkeypatch, minor_fact)
    stalled = []

    async def handle(request):
        body = json.loads(request.content)
        instruction = body['messages'][0]['content']
        if not stalled and any(
                stage == stage_at_risk and prompt in instruction for prompt, stage in gateway.prompts.items()):
            stalled.append(body)
            await request.extensions['trace']('http11.send_request_body.complete', {})
            await asyncio.sleep(2)
            pytest.fail('The request should have been cancelled by the inactivity watchdog')
        return await gateway.handle(request)

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    monkeypatch.setattr(http, 'IDLE_TIMEOUT_SECONDS', 0.15)
    monkeypatch.setattr(transport, 'backoff', lambda *args: 0.01)
    result = run_fixture(tmp_path)
    ledger = read(result, 'execution.json')
    call, = [row for row in ledger['model_calls'] if row['stage'] == stage_at_risk]
    body, = [body for stage, body, _ in gateway.bodies if stage == stage_at_risk]
    assert stalled == [body] and transport.fingerprint(body) == call['request_fingerprint']
    first, second = call['transport_attempts']
    assert (first['phase'], first['failure_kind'], first['status'], first['retry_decision']) == (
        'REQUEST_SENT', 'transport_inactivity', 'OUTCOME_UNKNOWN', 'retry')
    assert first['outcome_unknown'] and not first['usage_received']
    assert first['attempt_id'] != second['attempt_id'] and second['duplicate_possible']
    assert second['status'] == call['transport_status'] == 'COMPLETED'
    assert all(gateway.counts[stage] == 1 for stage in ('prepare', *ClinicalRoles, 'orchestrator',
                                                        'evidence_auditor', 'revise', 're_review'))
    assert all(row.opinion for row in result.report.specialists)
    assert ledger['observed_usage']['provider_usage_unknown_posts'] == 1
    original = read(result, 'drafts/initial.json')
    revised = read(result, 'drafts/revision.json')
    review = read(result, 'drafts/revision_review.json')
    assert original['current_status'] != revised['current_status']
    assert original['timeline'] == revised['timeline']
    assert review['resolved_prior_findings'] == [0]
    assert review['draft_sha256'] == digest(revised) == result.report.selected_draft_sha256
    assert result.report.status == 'complete' and result.report.selected_review_stage == 're_review'


def test_local_evidence_path_remains_only_in_canonical_provenance(complete_run):
    run, gateway = complete_run
    raw = read(run, 'sources/evidence.json')
    assert raw and all(str(FIXTURES) in row['locator'] for row in raw)
    for stage, body, ctx in gateway.bodies:
        if stage != 'prepare':
            assert ctx['evidence']
        for item in ctx['evidence']:
            original = next(row for row in raw if row['id'] == item['id'])
            assert item['excerpt'] == original['excerpt']
            assert item['locator'].endswith(original['locator'].rsplit('#', 1)[1])
        assert str(FIXTURES) not in json.dumps(body)


def test_pharmacist_new_and_conflicting_events_reach_chair_and_audit(complete_run):
    run, gateway = complete_run
    recon = read(run, 'roles/oncology_pharmacy/reconciliation.json')
    assert not recon['upstream_missing']
    assert [row['context'] for row in recon['targets']] == ['Cloudsail', 'Paperfold']
    assert [r['role'] for r in recon['targets'][0]['medication_reports']] == [
        'prepare', 'primary_oncology', 'oncology_pharmacy']
    assert [row['status'] for row in recon['checks']] == ['conditional', 'unreviewed']
    assert read(run, 'roles/oncology_pharmacy/output.json')['specialty_details']['checks'] == recon['checks']
    for stage, _, ctx in gateway.bodies:
        if stage in ('orchestrator', 'evidence_auditor', 'revise', 're_review'):
            assert [(row['id'], row['p_refs']) for row in ctx['pharmacy_targets']] == [
                ('RX001', ['P0003']), ('RX002', ['P0007'])]
            assert [(row['target'], row['status']) for row in ctx['pharmacy_checks']] == [
                ('RX001', 'conditional'), ('RX002', 'unreviewed')]
            opinion = next(row['opinion'] for row in ctx['upstream_opinions'] if row['role'] == 'oncology_pharmacy')
            source_checks = opinion['specialty_details']['checks']
            if stage == 'orchestrator':
                assert all(set(row) == {'source_id', 'target', 'status'} for row in ctx['pharmacy_checks'])
                assert [row['source_id'] for row in ctx['pharmacy_checks']] == [row['source_id'] for row in source_checks]
            else:
                assert [{k: v for k, v in check.items() if k != 'source_id'} for check in source_checks] == ctx['pharmacy_checks']


def test_render_retains_imaging_statement_certainty_and_selected_review(complete_run):
    run, _ = complete_run
    assert run.report.status == 'complete'
    for name in ('report.md', 'drafts/research_review.md'):
        lines = (run.run_dir / name).read_text().splitlines()
        assert any(LESION in line and '不确定' in line and 'P0005' in line for line in lines)
    assert run.report.selected_review_stage == 're_review'
    assert '重审' in (run.run_dir / 'report.md').read_text()


def test_failed_second_review_preserves_attempt_but_excludes_unselected_edits(tmp_path, monkeypatch):
    def fault(stage, *_):
        if stage == 're_review':
            return httpx.Response(401)
    WorkflowGateway(monkeypatch, fault)
    run = run_fixture(tmp_path)
    initial = read(run, 'drafts/initial.json')
    attempted = read(run, 'drafts/revision.json')
    private = read(run, 'drafts/research_review.json')
    assert private['selected_draft_sha256'] == digest(initial) != digest(attempted)
    assert read(run, 'drafts/revision_edits.json')['current_status']
    assert read(run, 'drafts/revision_review.json')['findings'] is None
    assert private['revision_edits'] is None
    assert '## 主席修订记录' not in (run.run_dir / 'drafts/research_review.md').read_text()
    assert run.report.review_status == 'major_findings' and run.report.decision is not None
    assert run.report.selected_review_stage == 'evidence_auditor'
    assert '初审' in (run.run_dir / 'report.md').read_text()


def test_whitespace_change_does_not_close_an_open_major_finding(tmp_path, monkeypatch):
    def inject(stage, _, _body, context, value):
        if stage == 'revise':
            original, = context['draft_to_revise']['current_status']
            value['current_status'][0]['replacement'] = {
                'statement': original['statement'] + '\u3000\n',
                'p_refs': original['p_refs'],
            }
        return value

    gateway = WorkflowGateway(monkeypatch, inject)
    run = run_fixture(tmp_path)
    assert gateway.counts['re_review'] == 1
    review = read(run, 'drafts/revisions/round_001/review.json')
    assert review['resolved_prior_findings'] == []
    assert [row['target'] for row in review['unresolved_prior_findings']] == ['current_status/0']
    assert run.report.status == 'complete' and run.report.decision is not None


@pytest.mark.parametrize('remove_preceding_row', [False, True])
def test_unresolved_assessment_does_not_move_to_an_unrelated_sibling(tmp_path, monkeypatch, remove_preceding_row):
    def item(statement, reference):
        return {'statement': statement, 'p_refs': [reference]}

    def finding(target, name, reference):
        return {'severity': 'major', 'category': 'patient_fact', 'target': target,
                'description': f'Correct the synthetic assessment for {name}.',
                'required_change': f'Correct only assessment {name}.',
                'p_refs': [reference], 'repairable_with_current_sources': True}

    def edit(target, statement, reference, finding_id):
        return {'target_id': target, 'finding_ids': [finding_id], 'reason': 'Update synthetic assessment.',
                'replacement': item(statement, reference)}

    def inject(stage, number, _body, context, value):
        if stage == 'orchestrator':
            value['current_status'] = [item('Assessment A before.', 'P0005'),
                                       item('Assessment B before.', 'P0006'),
                                       item('Assessment C before.', 'P0007')]
            if remove_preceding_row:
                value['current_status'].insert(0, item('Redundant observation.', 'P0008'))
        elif stage == 'evidence_auditor':
            first, _, third = context['draft']['current_status'][-3:]
            return {'findings': [finding(first['target_id'], 'A', 'P0005'),
                                 finding(third['target_id'], 'C', 'P0007')]}
        elif stage == 'revise':
            rows = context['draft_to_revise']['current_status']
            first, second, third = rows[-3:]
            ids = [row['finding_id'] for row in context['findings']]
            if number == 1:
                edits = [edit(first['target_id'], 'Assessment A remains erroneous.', 'P0005', ids[0]),
                         edit(third['target_id'], 'Assessment C corrected.', 'P0007', ids[1])]
                if remove_preceding_row:
                    edits.insert(0, {'target_id': rows[0]['target_id'], 'replacement': None,
                                     'reason': 'Withdraw the redundant observation.'})
                return {'current_status': edits}
            return {'current_status': [edit(second['target_id'], 'Only assessment B changes.', 'P0006', ids[0])]}
        elif stage == 're_review':
            prior = context['prior_findings'][1 if number == 1 else 0]
            repeated = [] if number == 1 else [finding(context['draft']['current_status'][0]['target_id'], 'A', 'P0005')]
            return {'findings': repeated, 'resolved_finding_ids': [prior['finding_id']]}
        return value

    gateway = WorkflowGateway(monkeypatch, inject)
    result = run_fixture(tmp_path)
    assert gateway.counts['revise'] == gateway.counts['re_review'] == 2
    for index in (1, 2):
        review = read(result, f'drafts/revisions/round_{index:03d}/review.json')
        assert [row['target'] for row in [*review['findings'], *review['unresolved_prior_findings']]] == ['current_status/0']
        assert review['resolved_prior_findings'] == ([1] if index == 1 else [])
    assert result.report.status == 'complete' and result.report.decision is not None


def test_unresolved_finding_tracks_retained_action_into_the_next_revision(tmp_path, monkeypatch):
    from scripts.v10_1_freeze_candidates import entries
    from scripts.v10_1_replay_interface import load_run, replays

    def independent_review(stage, number, body, context, value):
        if stage == 'orchestrator':
            value['actions'].append({'action_key': 'record', 'action': '调阅既往记录',
                                     'rationale': '核对合成记录。', 'kind': 'testing',
                                     'intent': 'consider', 'p_refs': ['P0006']})
        if stage == 'evidence_auditor':
            target = context['draft']['actions'][1]['target_id']
            assert target == 'A2'
            return {'findings': [
                {'target': target, 'severity': 'major', 'category': 'evidence',
                 'description': '核对理由缺少病例事实。', 'required_change': '纳入已记录的手功能观察。',
                 'p_refs': ['P0006'], 'repairable_with_current_sources': True},
                {'target': target, 'severity': 'major', 'category': 'clinical_safety',
                 'description': '未写明复核前提。', 'required_change': '写明行动前核对原始记录。',
                 'p_refs': ['P0006'], 'repairable_with_current_sources': True},
            ]}
        if stage == 'revise':
            draft = context['draft_to_revise']
            if number == 1:
                removed, action = draft['actions']
                additional_actions = [{'target_id': removed['target_id'], 'replacement': None,
                                       'reason': '不再单列该核对。'}]
                sequence = [{'target_id': draft['sequence'][0]['target_id'], 'replacement': None,
                             'reason': '移除撤回行动的时序条目。'}]
                changes = {'rationale': '右手功能变化需要与既往记录核对。'}
            else:
                action, = draft['actions']
                additional_actions, sequence = [], []
                changes = {'prerequisites': ['先核对原始手功能记录。']}
            target = action['target_id']
            assert target.endswith('.A2')
            finding = context['findings'][0]
            assert finding['target'] == target
            replacement = {key: action[key] for key in ('action', 'rationale', 'kind', 'intent', 'p_refs')}
            return {'actions': [*additional_actions,
                                {'target_id': target, 'reason': '补足审阅问题。',
                                 'finding_ids': [finding['finding_id']], 'replacement': replacement | changes}],
                    'sequence': sequence}
        return value

    gateway = WorkflowGateway(monkeypatch, independent_review)
    run = run_fixture(tmp_path)
    assert gateway.counts['revise'] == gateway.counts['re_review'] == 2
    first_review = read(run, 'drafts/revisions/round_001/review.json')
    finding, = first_review['unresolved_prior_findings']
    assert finding['category'] == 'clinical_safety' and finding['target'] == 'actions/0'
    final = read(run, 'drafts/revision.json')
    action, = final['actions']
    assert action['action_id'] == 'A2' and action['prerequisites'] == ['先核对原始手功能记录。']
    assert action['rationale'] == '右手功能变化需要与既往记录核对。'
    assert run.report.status == 'complete' and run.report.selected_draft_sha256 == digest(final)

    frozen = list(entries(run.run_dir, {'re_review'}))
    assert [row['attempt'] for row in frozen] == [1, 1]
    assert frozen[0]['call_number'] != frozen[1]['call_number']
    assert frozen[0]['call']['draft_sha256'] != frozen[1]['call']['draft_sha256']
    restored, prepared = load_run(run.run_dir, FIXTURES / 'patient.txt', tmp_path / 'replay', live=False)
    replays(restored, prepared, run.run_dir, frozen)
    replayed = read(restored, 'replay.private.json')
    assert replayed['provider_requests'] == 0
    assert [(row['call_number'], row['result']) for row in replayed['candidates']] == [
        (row['call_number'], 'accepted') for row in frozen
    ]
    prior = run.run_dir / 'drafts/revisions/round_002/prior_review.json'
    prior.write_text((run.run_dir / 'drafts/initial_review.json').read_text())
    with pytest.raises(ValueError, match='round'):
        replays(restored, prepared, run.run_dir, frozen)


def test_revision_progress_tracks_distinct_rows_and_stops_a_recurring_issue(tmp_path, monkeypatch):
    def note(statement, ref):
        return {'statement': statement, 'p_refs': [ref]}

    def omission(target):
        return {'severity': 'major', 'category': 'omission', 'target': target,
                'description': '合成观察缺少时间背景。', 'required_change': '补充本条观察的来源。',
                'repairable_with_current_sources': True}

    def reply(stage, number, _body, context, value):
        if stage == 'orchestrator':
            value['current_status'] = [note('合成记录中重复列出的观察。', 'P0008'),
                                       note('合成记录的影像观察。', 'P0005'),
                                       note('合成记录的手功能观察。', 'P0006')]
        elif stage == 'evidence_auditor':
            return {'findings': [omission(context['draft']['current_status'][1]['target_id'])]}
        elif stage == 'revise':
            rows = context['draft_to_revise']['current_status']
            finding, = context['findings']
            assert finding['target'] == rows[1]['target_id']
            value['current_status'] = [{'target_id': rows[1]['target_id'], 'reason': '核对合成观察。',
                'finding_ids': [finding['finding_id']],
                'replacement': note('补充合成观察的时间背景。', 'P0005' if number == 1 else 'P0006')}]
            if number == 1:
                value['current_status'].append({'target_id': rows[0]['target_id'], 'replacement': None,
                                                'reason': '移除重复观察。'})
        elif stage == 're_review':
            rows = context['draft']['current_status']
            value['findings'] = [omission(rows[1 if number == 1 else 0]['target_id'])]
        return value

    gateway = WorkflowGateway(monkeypatch, reply)
    run = run_fixture(tmp_path)
    assert gateway.counts['revise'] == gateway.counts['re_review'] == 2
    rounds = read(run, 'drafts/revision_rounds.json')
    assert [row['status'] for row in rounds] == ['reviewed', 'reviewed_without_progress']
    assert rounds[-1]['draft_sha256'] == run.report.selected_draft_sha256
    assert run.report.status == 'complete' and run.report.decision is not None


def test_worse_revision_keeps_prior_draft_review_and_pharmacy_scope(tmp_path, monkeypatch):
    def reply(stage, number, body, context, value):
        if stage == 'imaging':
            disputed = value['assessment'][0]
            disputed.pop('e_refs', None)
            value['patient_findings'] = [disputed.copy()]
            value['specialty_details']['lesions'].append({**disputed, 'location': '右额叶',
                                                          'imaging_appearance': '微小强化'})
            value['assessment'].append({'statement': '保留同科另一独立观察。', 'p_refs': ['P0005']})
        if stage == 'evidence_auditor':
            value['findings'].append({'severity': 'major', 'category': 'omission',
                                      'target': context['draft']['actions'][0]['target_id'],
                                      'description': '缺少检查前沟通。', 'required_change': '补充沟通条件。',
                                      'p_refs': ['P0004'], 'repairable_with_current_sources': True})
        if stage == 'revise' and number == 2:
            action, = context['draft_to_revise']['actions']
            finding, = context['findings']
            replacement = {key: action[key] for key in ('action', 'rationale', 'kind', 'intent', 'p_refs')}
            replacement.update(prerequisites=['先核对合成组分的使用条件。'],
                               components=[{'name': 'Inkwing', 'route': 'oral', 'formulation': 'tablet'}])
            return {'actions': [{'target_id': action['target_id'], 'reason': '补充合成检查的沟通条件。',
                                 'finding_ids': [finding['finding_id']], 'replacement': replacement}]}
        if stage == 're_review' and number == 2:
            imaging = next(row['opinion'] for row in context['upstream_opinions'] if row['role'] == 'imaging')
            value['findings'] = [{'severity': 'critical', 'category': 'clinical_safety',
                                  'target': context['draft']['actions'][0]['target_id'],
                                  'description': '新增组分缺少适用依据。', 'required_change': '撤回新增组分。',
                                  'p_refs': ['P0004'], 'repairable_with_current_sources': True},
                                 {'severity': 'major', 'category': 'patient_fact',
                                  'target': imaging['assessment'][0]['source_id'],
                                  'description': '原专科首条观察缺少病历支持。',
                                  'required_change': '暂缓使用这条原始观察。', 'p_refs': ['P0005'],
                                  'repairable_with_current_sources': False}]
        return value

    gateway = WorkflowGateway(monkeypatch, reply)
    run = run_fixture(tmp_path)
    assert gateway.counts['revise'] == gateway.counts['re_review'] == 2
    assert gateway.counts['pharmacy_delta'] == 1
    first = 'drafts/revisions/round_001'
    second = 'drafts/revisions/round_002'
    selected_draft, selected_review = read(run, f'{first}/draft.json'), read(run, f'{first}/review.json')
    worse_review = read(run, f'{second}/review.json')
    assert worse_review['findings'][0]['severity'] == 'critical'
    assert run.report.selected_draft_sha256 == digest(selected_draft) == selected_review['draft_sha256']
    assert read(run, 'drafts/revision.json') == selected_draft
    assert read(run, 'drafts/revision_review.json') == selected_review
    assert read(run, 'drafts/revision_edits.json') == read(run, f'{first}/edits.json')
    assert read(run, 'execution.json')['review_sha256']['re_review'] == digest(selected_review)
    research = read(run, 'drafts/research_review.json')
    assert research['review_history'][-1] == worse_review
    assert research['pharmacy_delta_checks'] == []
    assert research['decision']['actions'][0]['components'] == []
    imaging = next(section.opinion for section in run.report.specialists if section.record.role == 'imaging')
    assert [item.statement for item in imaging.assessment] == ['原照射区域图缺失。', '保留同科另一独立观察。']
    private_imaging = next(section['opinion'] for section in research['specialists']
                           if section['record']['role'] == 'imaging')
    assert len(private_imaging['assessment']) == 2
    withheld_statement = private_imaging['assessment'][0]['statement']
    assert any(item['statement'] == withheld_statement for item in private_imaging['patient_findings'])
    assert any(item.statement == withheld_statement for item in imaging.patient_findings)
    rendered = (run.run_dir / 'report.md').read_text()
    assert '独审提示事实待核 · ' + withheld_statement in rendered
    assert [item.statement for item in imaging.specialty_details.lesions] == [LESION, withheld_statement]
    assert '独审提示事实待核 · ' + LESION not in rendered
    assert run.report.status == 'complete' and run.report.decision is not None


def test_re_review_finding_on_unchanged_action_is_carried_to_another_revision(tmp_path, monkeypatch):
    def copy_action(action):
        allowed = ('action', 'rationale', 'kind', 'intent', 'priority', 'prerequisites', 'risks',
                   'alternatives', 'p_refs', 'e_refs', 'components', 'procedure',
                   'pharmacy_conditions', 'parameters')
        return {field: action[field] for field in allowed if field in action}

    def inject(stage, number, _body, context, value):
        if stage == 'orchestrator':
            value['actions'][0]['e_refs'] = [context['evidence'][0]['id']]
            value['actions'].append({
                'action_key': 'second_step', 'action': '核对合成用药资料',
                'rationale': '确认已有记录。', 'kind': 'testing', 'intent': 'consider',
                'p_refs': ['P0006'],
            })
        elif stage == 'evidence_auditor':
            target = context['draft']['actions'][1]['target_id']
            return {'findings': [{
                'severity': 'minor', 'category': 'evidence', 'target': target,
                'description': '合成次要行动缺少外部依据。',
                'required_change': '为该行动补充可见的适用外部依据。',
                'p_refs': ['P0006'], 'repairable_with_current_sources': True,
            }]}
        elif stage == 'revise' and number == 1:
            action = context['draft_to_revise']['actions'][1]
            replacement = copy_action(action)
            replacement['e_refs'] = [context['evidence'][0]['id']]
            return {'actions': [{
                'target_id': action['target_id'], 'replacement': replacement,
                'reason': '补入已提供的外部依据。',
                'finding_ids': [context['findings'][0]['finding_id']],
            }]}
        elif stage == 're_review' and number == 1:
            target = context['draft']['actions'][0]['target_id']
            return {
                'findings': [{
                    'severity': 'major', 'category': 'clinical_safety', 'target': target,
                    'description': '合成首要行动缺少实施前提。',
                    'required_change': '补充行动开始前需要核实的条件。',
                    'p_refs': ['P0004', 'P0005'], 'e_refs': [context['evidence'][0]['id']],
                    'repairable_with_current_sources': True,
                }],
                'resolved_finding_ids': [context['prior_findings'][0]['finding_id']],
            }
        elif stage == 'revise' and number == 2:
            action = context['draft_to_revise']['actions'][0]
            finding, = context['findings']
            replacement = copy_action(action)
            replacement['prerequisites'] = [*replacement.get('prerequisites', []),
                                            '先核实合成的实施条件。']
            return {'actions': [{
                'target_id': action['target_id'], 'replacement': replacement,
                'reason': '核实新提出的行动条件。', 'finding_ids': [finding['finding_id']],
            }]}
        elif stage == 're_review' and number == 2:
            return {'findings': [], 'resolved_finding_ids': [context['prior_findings'][0]['finding_id']]}
        return value

    gateway = WorkflowGateway(monkeypatch, inject)
    run = run_fixture(tmp_path)

    assert gateway.counts['revise'] == gateway.counts['re_review'] == 2
    rounds = read(run, 'drafts/revision_rounds.json')
    assert rounds[0]['new_findings_on_unchanged_actions'][0]['target'] == 'actions/0'
    assert [row['status'] for row in rounds] == ['reviewed', 'reviewed']
    selected = read(run, 'drafts/revision.json')
    assert selected['actions'][0]['action_id'] == 'A1'
    assert selected['actions'][0]['prerequisites'] == ['先核实合成的实施条件。']
    assert run.report.selected_draft_sha256 == digest(selected)
    assert run.report.selected_review_stage == 're_review'
    assert run.report.review_status == 'reviewed'


@pytest.mark.parametrize('second_revision', [
    'accepted', 'changed_unreaffirmed', 'unchanged_unreaffirmed', 'unavailable', 'fresh_review_worse',
])
def test_mixed_re_review_findings_keep_only_unchanged_action_knowledge(
        tmp_path, monkeypatch, second_revision):
    revision_contexts = []

    def copy_action(action):
        allowed = ('action', 'rationale', 'kind', 'intent', 'priority', 'prerequisites', 'risks',
                   'alternatives', 'p_refs', 'e_refs', 'components', 'procedure',
                   'pharmacy_conditions', 'parameters')
        return {field: action[field] for field in allowed if field in action}

    def inject(stage, number, _body, context, value):
        if stage == 'orchestrator':
            value['actions'][0]['e_refs'] = [context['evidence'][0]['id']]
            value['actions'].append({
                'action_key': 'second_step', 'action': '核对合成次要行动',
                'rationale': '确认已有记录。', 'kind': 'testing', 'intent': 'consider',
                'p_refs': ['P0006'],
            })
        elif stage == 'evidence_auditor':
            target = context['draft']['actions'][1]['target_id']
            return {'findings': [{
                'severity': 'minor', 'category': 'evidence', 'target': target,
                'description': '初稿次要行动缺少外部依据。',
                'required_change': '补充本次可见的适用外部依据。',
                'p_refs': ['P0006'], 'repairable_with_current_sources': True,
            }]}
        elif stage == 'revise' and number == 1:
            revision_contexts.append(context)
            action = context['draft_to_revise']['actions'][1]
            replacement = copy_action(action)
            replacement['e_refs'] = [context['evidence'][0]['id']]
            return {'actions': [{
                'target_id': action['target_id'], 'replacement': replacement,
                'reason': '补入已提供的外部依据。',
                'finding_ids': [context['findings'][0]['finding_id']],
            }]}
        elif stage == 're_review':
            first_action, changed_action = context['draft']['actions']
            if number > 1:
                carried, = context['carried_review_findings']
                assert carried['finding']['target'] == first_action['target_id'] == 'A1'
                assert 'source_review_sha256' not in carried and 'source_draft_sha256' not in carried
                if second_revision == 'fresh_review_worse':
                    if number > 2:
                        return {
                            'findings': [],
                                'resolved_finding_ids': [item['finding_id'] for item in context['prior_findings']],
                        }
                    return {
                        'findings': [
                            {'severity': 'major', 'category': 'clinical_safety',
                             'target': first_action['target_id'],
                             'description': '合成首要行动缺少实施前提。',
                             'required_change': '补充行动开始前需要核实的条件。',
                             'p_refs': ['P0004'], 'e_refs': [context['evidence'][0]['id']],
                             'repairable_with_current_sources': number == 1},
                            {'severity': 'major', 'category': 'omission',
                             'target': changed_action['target_id'],
                             'description': '重修稿次要行动存在新的合成问题。',
                             'required_change': '核对重修后次要行动的临床条件。',
                             'p_refs': ['P0006'], 'e_refs': [context['evidence'][0]['id']],
                             'repairable_with_current_sources': True},
                        ],
                        'resolved_finding_ids': [context['prior_findings'][0]['finding_id']],
                    }
                return {
                    'findings': [],
                    'resolved_finding_ids': [context['prior_findings'][0]['finding_id']],
                }
            return {
                'findings': [
                    {'severity': 'major', 'category': 'clinical_safety',
                     'target': first_action['target_id'],
                     'description': '合成首要行动缺少实施前提。',
                     'required_change': '补充行动开始前需要核实的条件。',
                     'p_refs': ['P0004'], 'e_refs': [context['evidence'][0]['id']],
                     'repairable_with_current_sources': True},
                    {'severity': 'major', 'category': 'omission',
                     'target': changed_action['target_id'],
                     'description': '新修订的次要行动存在另一项合成问题。',
                     'required_change': '核对修改后次要行动的实施条件。',
                     'p_refs': ['P0006'], 'e_refs': [context['evidence'][0]['id']],
                     'repairable_with_current_sources': True},
                ],
                'resolved_finding_ids': [context['prior_findings'][0]['finding_id']],
            }
        elif stage == 'revise' and number == 2:
            revision_contexts.append(context)
            if second_revision == 'unavailable':
                return httpx.Response(401)
            actions = context['draft_to_revise']['actions']
            findings = context['findings']
            assert any('合成首要行动缺少实施前提' in item['description'] for item in findings)
            assert not any('新修订的次要行动存在另一项合成问题' in item['description'] for item in findings)
            first_action, second_action = actions
            second_finding = next(item for item in findings if item['target'] == second_action['target_id'])
            first_replacement = copy_action(first_action)
            if second_revision == 'accepted':
                first_replacement['prerequisites'] = ['先核实合成的实施条件。']
            elif second_revision == 'changed_unreaffirmed':
                first_replacement['prerequisites'] = ['已按历史异议补充急症实施条件。']
            second_replacement = copy_action(second_action)
            second_replacement['e_refs'] = [context['evidence'][0]['id']]
            second_replacement['rationale'] += ' 第二轮核对后再确认。'
            actions_to_change = []
            if second_revision in {'accepted', 'changed_unreaffirmed'}:
                first_finding = next(item for item in findings if item['target'] == first_action['target_id'])
                actions_to_change.append(
                    {'target_id': first_action['target_id'], 'replacement': first_replacement,
                     'reason': '补充首要行动的核实条件。', 'finding_ids': [first_finding['finding_id']]})
            actions_to_change.append(
                {'target_id': second_action['target_id'], 'replacement': second_replacement,
                 'reason': '核对并保留次要行动的来源问题。',
                 'finding_ids': [second_finding['finding_id']]})
            return {'actions': actions_to_change}
        elif stage == 'revise' and number == 3 and second_revision == 'fresh_review_worse':
            revision_contexts.append(context)
            first_action, second_action = context['draft_to_revise']['actions']
            first_finding = next(item for item in context['findings']
                                 if item['target'] == first_action['target_id'])
            second_finding = next(item for item in context['findings']
                                  if item['target'] == second_action['target_id'])
            first_replacement = copy_action(first_action)
            first_replacement['prerequisites'] = ['先核实合成首要行动条件。']
            second_replacement = copy_action(second_action)
            second_replacement['e_refs'] = [context['evidence'][0]['id']]
            return {'actions': [
                {'target_id': first_action['target_id'], 'replacement': first_replacement,
                 'reason': '补充首要行动的临床前提。', 'finding_ids': [first_finding['finding_id']]},
                {'target_id': second_action['target_id'], 'replacement': second_replacement,
                 'reason': '补齐次要行动的外部来源。', 'finding_ids': [second_finding['finding_id']]},
            ]}
        return value

    gateway = WorkflowGateway(monkeypatch, inject)
    run = run_fixture(tmp_path)
    rounds = read(run, 'drafts/revision_rounds.json')
    first_review = read(run, 'drafts/revisions/round_001/review.json')
    assert '未选稿' in ' '.join(first_review['verification_notes'])
    assert rounds[0]['status'] == 'reviewed_with_carried_findings'
    assert '新修订的次要行动存在另一项合成问题' not in json.dumps(rounds[0]['unselected_review_findings'])

    if second_revision == 'accepted':
        selected = read(run, 'drafts/revision.json')
        final_review = read(run, 'drafts/revision_review.json')
        assert gateway.counts['revise'] == 2 and gateway.counts['re_review'] == 2
        assert gateway.counts['evidence_auditor'] == 1
        assert selected['actions'][0]['prerequisites'] == ['先核实合成的实施条件。']
        assert run.report.selected_draft_sha256 == digest(selected) == final_review['draft_sha256']
        assert run.report.review_followups == []
        assert final_review['execution']['stage'] == 're_review'
        execution = read(run, 'execution.json')
        assert execution['selected_review_sha256'] == digest(final_review)
        assert execution['review_sha256']['evidence_auditor'] == digest(read(run, 'drafts/initial_review.json'))
        assert any(key.startswith('re_review/') for key in execution['review_sha256'])
    elif second_revision == 'changed_unreaffirmed':
        selected = read(run, 'drafts/revision.json')
        final_review = read(run, 'drafts/revision_review.json')
        assert gateway.counts['revise'] == 2 and gateway.counts['re_review'] == 2
        assert selected['actions'][0]['prerequisites'] == ['已按历史异议补充急症实施条件。']
        assert final_review['findings'] == []
        assert run.report.review_followups == []
        assert run.report.selected_draft_sha256 == digest(selected) == final_review['draft_sha256']
    elif second_revision == 'unchanged_unreaffirmed':
        selected = read(run, 'drafts/revision.json')
        final_review = read(run, 'drafts/revision_review.json')
        followup, = run.report.review_followups
        assert gateway.counts['revise'] == 2 and gateway.counts['re_review'] == 2
        assert selected['actions'][0]['prerequisites'] == []
        assert final_review['draft_sha256'] == digest(selected)
        assert followup.status == 'not_reaffirmed_on_selected_draft'
        assert followup.selected_draft_sha256 == digest(selected)
        assert run.report.selected_review_stage == 're_review'
    elif second_revision == 'fresh_review_worse':
        selected = read(run, 'drafts/revision.json')
        final_review = read(run, 'drafts/revision_review.json')
        assert gateway.counts['revise'] == gateway.counts['re_review'] == 3
        assert revision_contexts[2]['findings']
        first_target = revision_contexts[2]['draft_to_revise']['actions'][0]['target_id']
        carried_a1 = next(item for item in revision_contexts[2]['findings']
                          if item['target'] == first_target)
        assert carried_a1['repairable_with_current_sources'] is False
        refreshed, = rounds[1]['unselected_review_findings']
        assert refreshed['finding']['repairable_with_current_sources'] is False
        assert refreshed['source_review_sha256'] == rounds[1]['review_sha256']
        assert refreshed['source_draft_sha256'] == rounds[1]['draft_sha256']
        assert refreshed['selected_draft_sha256'] == rounds[1]['original_sha256']
        round_review = read(run, 'drafts/revisions/round_002/review.json')
        assert round_review['draft_sha256'] == refreshed['source_draft_sha256']
        execution = read(run, 'execution.json')
        review_key = f"re_review/{round_review['execution']['call_indices'][0]}"
        assert execution['review_sha256'][review_key] == digest(round_review)
        assert selected['actions'][0]['prerequisites'] == ['先核实合成首要行动条件。']
        assert run.report.selected_draft_sha256 == digest(selected) == final_review['draft_sha256']
        assert run.report.review_followups == []
        assert final_review['findings'] == []
    else:
        initial = read(run, 'drafts/initial.json')
        assert run.report.selected_draft_sha256 == digest(initial)
        assert len(run.report.review_followups) == 1
        followup = run.report.review_followups[0]
        assert followup.target_action_id == initial['actions'][0]['action_id'] == 'A1'
        assert followup.finding.description == '合成首要行动缺少实施前提。'
        assert followup.selected_draft_sha256 == digest(initial)
        assert followup.source_draft_sha256 == rounds[0]['draft_sha256']
        assert followup.source_review_sha256 == digest(first_review)
        assert run.report.audit_findings[0].description == '初稿次要行动缺少外部依据。'
        selected_review = read(run, 'drafts/initial_review.json')
        execution = read(run, 'execution.json')
        assert run.report.selected_review_stage == 'evidence_auditor'
        assert execution['selected_review_sha256'] == digest(selected_review)
        assert execution['review_sha256']['evidence_auditor'] == digest(selected_review)
        selected_review_key = f"evidence_auditor/{selected_review['execution']['call_indices'][0]}"
        assert execution['review_sha256'][selected_review_key] == digest(selected_review)
        if second_revision == 'fresh_review_worse':
            assert gateway.counts['evidence_auditor'] == 1
            assert gateway.counts['re_review'] == 2
            assert len(run.report.review_followups) == 1
            assert run.report.review_followups[0].finding.description == '合成首要行动缺少实施前提。'
            assert any(row.startswith('re_review/') for row in execution['review_sha256'])
        for name in ('report.md', 'drafts/research_review.md'):
            rendered = (run.run_dir / name).read_text()
            assert '未选稿审核提示' in rendered
            assert '尚未由针对当前选稿的配对独审确认' in rendered
            assert '合成首要行动缺少实施前提' in rendered
            assert 'P0004' in rendered and 'E0001' in rendered


def test_not_reaffirmed_followup_tracks_later_selected_drafts(tmp_path, monkeypatch):
    def copy_action(action):
        fields = ('action', 'rationale', 'kind', 'intent', 'priority', 'prerequisites', 'risks',
                  'alternatives', 'p_refs', 'e_refs', 'components', 'procedure',
                  'pharmacy_conditions', 'parameters')
        return {field: action[field] for field in fields if field in action}

    def inject(stage, number, _body, context, value):
        if stage == 'orchestrator':
            value['actions'][0]['e_refs'] = [context['evidence'][0]['id']]
            value['actions'].extend([
                {'action_key': 'second_step', 'action': '核对合成次要行动',
                 'rationale': '确认已有记录。', 'kind': 'testing', 'intent': 'consider',
                 'p_refs': ['P0006']},
                {'action_key': 'third_step', 'action': '核对合成第三行动',
                 'rationale': '检查后续临床条件。', 'kind': 'testing', 'intent': 'consider',
                 'p_refs': ['P0007']},
            ])
            value['actions'][2]['e_refs'] = [context['evidence'][0]['id']]
        elif stage == 'evidence_auditor':
            return {'findings': [{
                'severity': 'minor', 'category': 'evidence',
                'target': context['draft']['actions'][1]['target_id'],
                'description': '初稿次要行动缺少外部依据。',
                'required_change': '补充本次可见的适用外部依据。',
                'p_refs': ['P0006'], 'repairable_with_current_sources': True,
            }]}
        elif stage == 'revise' and number == 1:
            action = context['draft_to_revise']['actions'][1]
            replacement = copy_action(action)
            replacement['e_refs'] = [context['evidence'][0]['id']]
            return {'actions': [{'target_id': action['target_id'], 'replacement': replacement,
                                 'reason': '补入来源。', 'finding_ids': [context['findings'][0]['finding_id']]}]}
        elif stage == 're_review' and number == 1:
            first, second, _ = context['draft']['actions']
            return {
                'findings': [
                    {'severity': 'major', 'category': 'clinical_safety', 'target': first['target_id'],
                     'description': '合成首要行动缺少实施前提。',
                     'required_change': '补充行动开始前需要核实的条件。',
                     'p_refs': ['P0004'], 'e_refs': [context['evidence'][0]['id']],
                     'repairable_with_current_sources': True},
                    {'severity': 'major', 'category': 'omission', 'target': second['target_id'],
                     'description': '首次修订后的次要行动仍有问题。',
                     'required_change': '核对次要行动的实施条件。',
                     'p_refs': ['P0006'], 'e_refs': [context['evidence'][0]['id']],
                     'repairable_with_current_sources': True},
                ],
                'resolved_finding_ids': [context['prior_findings'][0]['finding_id']],
            }
        elif stage == 'revise' and number == 2:
            assert any('合成首要行动缺少实施前提' in finding['description'] for finding in context['findings'])
            action = context['draft_to_revise']['actions'][1]
            replacement = copy_action(action)
            replacement['e_refs'] = [context['evidence'][0]['id']]
            replacement['rationale'] += ' 第二轮再次核对。'
            second_finding = next(item for item in context['findings'] if item['target'] == action['target_id'])
            return {'actions': [{'target_id': action['target_id'], 'replacement': replacement,
                                 'reason': '再次核对次要行动。',
                                 'finding_ids': [second_finding['finding_id']]}]}
        elif stage == 're_review' and number == 2:
            carried, = context['carried_review_findings']
            assert carried['finding']['target'] == context['draft']['actions'][0]['target_id'] == 'A1'
            third = context['draft']['actions'][2]
            return {
                'findings': [{'severity': 'major', 'category': 'omission', 'target': third['target_id'],
                              'description': '第三行动仍有待核实施条件。',
                              'required_change': '补充第三行动开始前需要核实的条件。',
                              'p_refs': ['P0007'], 'e_refs': [context['evidence'][0]['id']],
                              'repairable_with_current_sources': True}],
                'resolved_finding_ids': [context['prior_findings'][0]['finding_id']],
            }
        elif stage == 'revise' and number == 3:
            carried = [finding for finding in context['findings']
                       if finding['target'] == context['draft_to_revise']['actions'][0]['target_id']]
            assert any('合成首要行动缺少实施前提' in finding['description'] for finding in carried)
            assert any('第三行动仍有待核实施条件' in finding['description'] for finding in context['findings'])
            action = context['draft_to_revise']['actions'][2]
            replacement = copy_action(action)
            replacement['prerequisites'] = ['先核实第三行动条件。']
            third_finding = next(item for item in context['findings'] if item['target'] == action['target_id'])
            return {'actions': [{'target_id': action['target_id'], 'replacement': replacement,
                                 'reason': '补充第三行动的实施前提。',
                                 'finding_ids': [third_finding['finding_id']]}]}
        elif stage == 're_review' and number == 3:
            carried, = context['carried_review_findings']
            assert carried['finding']['target'] == context['draft']['actions'][0]['target_id'] == 'A1'
            return {'findings': [],
                    'resolved_finding_ids': [item['finding_id'] for item in context['prior_findings']]}
        return value

    gateway = WorkflowGateway(monkeypatch, inject)
    run = run_fixture(tmp_path)

    assert gateway.counts['revise'] == gateway.counts['re_review'] == 3
    selected = read(run, 'drafts/revision.json')
    final_review = read(run, 'drafts/revision_review.json')
    followup, = run.report.review_followups
    assert selected['actions'][2]['prerequisites'] == ['先核实第三行动条件。']
    assert run.report.selected_draft_sha256 == digest(selected) == final_review['draft_sha256']
    assert followup.target_action_id == 'A1'
    assert followup.status == 'not_reaffirmed_on_selected_draft'
    assert followup.selected_draft_sha256 == digest(selected)


def test_review_finding_signature_ignores_description_and_reference_order():
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']}],
        'actions': [{
            'action_id': 'A1', 'action': 'Review a synthetic plan.', 'rationale': 'Check its source.',
            'kind': 'testing', 'intent': 'conditional', 'p_refs': ['P0001', 'P0002'],
        }],
    })
    previous = AuditFinding(
        severity='major', category='clinical_safety', target='actions/0',
        description='The plan needs a condition.', required_change='Add the clinical prerequisite.',
        p_refs=['P0001', 'P0002'], e_refs=['E0001'], repairable_with_current_sources=True,
    )
    restated = previous.model_copy(update={
        'description': 'A paraphrase of the same concern.', 'p_refs': ['P0002', 'P0001'],
        'e_refs': ['E0001'],
    })

    new_findings, carried = _new_material_review_findings([previous], [restated], draft, draft)

    assert new_findings == []
    assert carried == []


def test_review_finding_signature_keeps_different_source_bindings_distinct():
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']}],
        'actions': [{
            'action_id': 'A1', 'action': 'Review a synthetic plan.', 'rationale': 'Check its source.',
            'kind': 'testing', 'intent': 'conditional', 'p_refs': ['P0001', 'P0002'],
        }],
    })
    previous = AuditFinding(
        severity='major', category='clinical_safety', target='actions/0',
        description='The plan needs a neurological condition.', required_change='Add the clinical prerequisite.',
        p_refs=['P0001'], e_refs=['E0001'], repairable_with_current_sources=True,
    )
    different_source = previous.model_copy(update={
        'description': 'The plan needs a renal condition.', 'p_refs': ['P0003'], 'e_refs': ['E0002'],
    })

    new_findings, carried = _new_material_review_findings([previous], [different_source], draft, draft)

    assert new_findings == [different_source]
    assert carried == []


def test_one_unchanged_action_finding_does_not_carry_another_changed_action_finding():
    previous = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']}],
        'actions': [
            {'action_id': 'A1', 'action': 'Review one synthetic plan.', 'rationale': 'Check its source.',
             'kind': 'testing', 'intent': 'conditional', 'p_refs': ['P0001']},
            {'action_id': 'A2', 'action': 'Review another synthetic plan.', 'rationale': 'Check its source.',
             'kind': 'testing', 'intent': 'conditional', 'p_refs': ['P0002']},
        ],
    })
    candidate = previous.model_copy(update={'actions': [
        previous.actions[0],
        previous.actions[1].model_copy(update={'rationale': 'The revised synthetic rationale.'}),
    ]})
    old = AuditFinding(
        severity='major', category='clinical_safety', target='actions/1',
        description='The second plan needs review.', required_change='Add a condition to the second plan.',
        p_refs=['P0002'], repairable_with_current_sources=True,
    )
    on_unchanged = AuditFinding(
        severity='major', category='clinical_safety', target='actions/0',
        description='The first plan needs review.', required_change='Add a condition to the first plan.',
        p_refs=['P0001'], e_refs=['E0002'], repairable_with_current_sources=True,
    )
    on_changed = AuditFinding(
        severity='major', category='clinical_safety', target='actions/1',
        description='The revised second plan has a new defect.', required_change='Correct the changed second plan.',
        p_refs=['P0002'], repairable_with_current_sources=True,
    )

    new_findings, carried = _new_material_review_findings([old], [on_unchanged, on_changed], previous, candidate)

    assert new_findings == [on_unchanged, on_changed]
    assert carried == [on_unchanged]
    assert len(carried) != len(new_findings)


def test_action_index_finding_maps_by_source_action_id_after_reordering():
    previous = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']}],
        'actions': [
            {'action_id': 'A1', 'action': 'Assess synthetic urgent change.', 'rationale': 'Review the trigger.',
             'kind': 'urgent', 'intent': 'conditional', 'p_refs': ['P0001']},
            {'action_id': 'A2', 'action': 'Review synthetic follow-up.', 'rationale': 'Check its timing.',
             'kind': 'followup', 'intent': 'consider', 'p_refs': ['P0001']},
        ],
    })
    candidate = previous.model_copy(update={'actions': list(reversed(previous.actions))})
    finding = AuditFinding(
        severity='major', category='clinical_safety', target='actions/0',
        description='The urgent action needs a prerequisite.',
        required_change='State the urgent action can proceed without waiting for routine checks.',
        p_refs=['P0001'], e_refs=['E0001'], repairable_with_current_sources=True,
    )

    mapped = _unchanged_action_for_finding(finding, previous, candidate, finding_draft='previous')

    assert mapped is not None
    assert mapped.action_id == 'A1'

    current_order_finding = finding.model_copy(update={'target': 'actions/1'})
    mapped_current = _unchanged_action_for_finding(current_order_finding, previous, candidate)
    assert mapped_current is not None
    assert mapped_current.action_id == 'A1'


@pytest.mark.parametrize('kind', ['new_issue', 'same_correction', 'same_observation', 'restated_issue'])
def test_revision_distinguishes_findings_in_the_same_row_and_category(tmp_path, monkeypatch, kind):
    recurs = kind in ('same_correction', 'same_observation')

    def finding(target, issue):
        return {'severity': 'minor' if kind == 'restated_issue' else 'major', 'category': 'patient_fact', 'target': target,
                'description': f'合成记录的{issue}有误。', 'required_change': f'核对{issue}。',
                'p_refs': ['P0005'], 'repairable_with_current_sources': True}

    def reply(stage, number, _body, context, value):
        if stage == 'evidence_auditor':
            target = context['draft']['current_status'][0]['target_id']
            return {'findings': [finding(target, '症状日期')]}
        if stage == 'revise':
            target = context['draft_to_revise']['current_status'][0]['target_id']
            label = context['findings'][0]['finding_id']
            statement = '已核对合成症状日期。' if number == 1 else '已核对合成症状与扫描日期。'
            return {'current_status': [{'target_id': target, 'finding_ids': [label],
                                        'reason': '核对日期来源。',
                                        'replacement': {'statement': statement, 'p_refs': ['P0005']}}]}
        if stage == 're_review' and (number == 1 or kind == 'restated_issue'):
            target = context['draft']['current_status'][0]['target_id']
            issue = finding(target, '症状日期' if recurs else '扫描日期')
            if kind == 'same_correction':
                issue['description'] = '合成记录仍缺准确的症状日期。'
                issue['p_refs'] = ['P0005', 'P0006']
            if kind == 'same_observation':
                issue['required_change'] = '查对病历中的症状日期。'
            if kind == 'restated_issue':
                assert number <= 2
                issue.update(description=f'第{number}轮仍需核对症状日期。',
                             required_change=f'第{number}轮请以原记录的症状日期为准。')
            value['findings'] = [issue]
        return value

    gateway = WorkflowGateway(monkeypatch, reply)
    run = run_fixture(tmp_path)
    review = read(run, 'drafts/revisions/round_001/review.json')
    assert review['resolved_prior_findings'] == ([] if recurs else [0])
    assert gateway.counts['re_review'] == (1 if recurs else 2)
    if kind == 'restated_issue':
        assert read(run, 'drafts/revision_rounds.json')[-1]['status'] == 'reviewed_without_progress'
    assert run.report.status == 'complete'


def test_later_action_with_same_id_cannot_close_withdrawn_safety_finding(tmp_path, monkeypatch):
    def finding(kind, target):
        return {'severity': 'major', 'category': kind, 'target': target, 'description': '核对合成病例的安全前提。',
                'required_change': '补回相应条目的前提条件。', 'repairable_with_current_sources': True}

    def reply(stage, number, _body, context, value):
        if stage == 'orchestrator':
            value['actions'].append({'action_key': 'schedule', 'action': '安排合成病例检查',
                                     'rationale': '核对检查前提。', 'kind': 'testing', 'intent': 'consider',
                                     'p_refs': ['P0006']})
        elif stage == 'evidence_auditor':
            value['findings'].append(finding('clinical_safety', context['draft']['actions'][1]['target_id']))
        elif stage == 'revise' and number == 1:
            value['actions'] = [{'target_id': context['draft_to_revise']['actions'][1]['target_id'], 'replacement': None,
                                 'reason': '撤回这个合成行动。', 'finding_ids': [context['findings'][1]['finding_id']]}]
        elif stage == 'revise':
            timeline, = context['draft_to_revise']['timeline']
            timeline_finding, withdrawn = context['findings']
            assert withdrawn['repairable_with_current_sources'] is False
            return {'timeline': [{'target_id': timeline['target_id'], 'reason': '补齐合成时间线。',
                                  'finding_ids': [timeline_finding['finding_id']], 'replacement': {
                                      'statement': '已核对合成病例记录中的手功能变化。', 'p_refs': ['P0006']}}],
                    'actions': [{'target_id': None, 'reason': '另列独立的合成行动。', 'finding_ids': [withdrawn['finding_id']],
                                 'replacement': {'action_key': 'separate', 'action': '归档合成资料',
                                                 'rationale': '归档审核所用的资料。', 'kind': 'testing',
                                                 'intent': 'consider', 'p_refs': ['P0006']}}]}
        elif stage == 're_review':
            value['resolved_finding_ids'] = [row['finding_id'] for row in context['prior_findings']]
            if number == 1:
                value['findings'] = [finding('omission', context['draft']['timeline'][0]['target_id'])]
            else:
                assert context['draft']['actions'][1]['target_id'] == 'A2'
        return value

    gateway = WorkflowGateway(monkeypatch, reply)
    run = run_fixture(tmp_path)
    assert gateway.counts['revise'] == gateway.counts['re_review'] == 2
    review = read(run, 'drafts/revisions/round_002/review.json')
    assert review['resolved_prior_findings'] == [0]
    assert [item['target'] for item in review['unresolved_prior_findings']] == ['withdrawn/actions/A2']
    assert run.report.selected_draft_sha256 == review['draft_sha256']
    assert run.report.status == 'complete' and run.report.decision is not None


def test_delta_context_resolves_prior_rx_without_accepting_them_as_new_targets(tmp_path, monkeypatch):
    from jsonschema import Draft202012Validator
    gateway = WorkflowGateway(monkeypatch, add_chair_target)
    run = run_fixture(tmp_path)
    _, body, ctx = next(row for row in gateway.bodies if row[0] == 'pharmacy_delta')
    pharm = next(row['opinion'] for row in ctx['upstream_opinions'] if row['role'] == 'oncology_pharmacy')
    previous = {row['target'] for row in pharm['specialty_details']['checks']}
    active = {row['id'] for row in ctx['pharmacy_targets']}
    assert previous and active and previous.isdisjoint(active)
    assert previous == {row['id'] for row in ctx.get('prior_pharmacy_targets', [])}
    wire = Draft202012Validator(body['tools'][0]['function']['parameters'])
    original = read(run, 'roles/pharmacy_delta/provider_outputs.json')[0]
    arguments = json.loads(original['wire_arguments'])
    assert wire.is_valid(arguments)
    arguments['checks'][0]['target'] = next(iter(previous))
    assert not wire.is_valid(arguments)


@pytest.mark.parametrize('correction', ['unavailable', 'target_only', 'new_check', 'canonical_collision'])
def test_revised_delta_checks_cannot_be_rebound_by_editing_the_target(tmp_path, monkeypatch, correction):
    from jsonschema import Draft202012Validator

    old_checks = {}
    current_check = {}
    fresh_assessment = '已按本稿核对；安全前提仍缺原始依据。'

    def reply_with_stale_target(stage, number, body, context, value):
        if stage == 'orchestrator':
            add_chair_target(stage, number, body, context, value)
            value['actions'][-1]['prerequisites'] = ['既有安全前提。']
        elif stage == 'pharmacy_delta' and number == 1:
            old_checks.update(value)
        elif stage == 'pharmacy_delta' and number == 2:
            schema = body['tools'][0]['function']['parameters']
            assert not Draft202012Validator(schema).is_valid(old_checks)
            assert context['pharmacy_targets'][0]['prerequisites'] == ['修订后不同的安全前提。']
            current_check.update(value['checks'][0], assessment=fresh_assessment)
            if correction == 'canonical_collision':
                stale = {**old_checks['checks'][0], 'target': 'chair_delta/actions/A2/components/0'}
                return {'checks': [stale, current_check]}
            return old_checks
        elif stage == 'pharmacy_delta':
            parameters = body['tools'][0]['function']['parameters']
            repair = Draft202012Validator(parameters)
            field, = parameters['properties']
            assert repair.is_valid({field: current_check})
            assert not repair.is_valid({field: current_check['target']})
            if correction == 'new_check':
                return {field: current_check}
            if correction == 'target_only':
                return {field: current_check['target']}
            return httpx.Response(401)
        elif stage == 'revise':
            action = context['draft_to_revise']['actions'][1]
            replacement = {key: action[key] for key in ('action', 'rationale', 'kind', 'intent', 'p_refs', 'components')}
            value['actions'] = [{'target_id': action['target_id'], 'reason': '修正合成条件。',
                'replacement': {**replacement, 'prerequisites': ['修订后不同的安全前提。']}}]
        elif stage == 're_review':
            assert 'A2' not in context['eligible_pharmacy_action_ids']
        return value

    gateway = WorkflowGateway(monkeypatch, reply_with_stale_target)
    run = run_fixture(tmp_path)
    assert gateway.counts['pharmacy_delta'] == 3
    receipt = read(run, 'roles/pharmacy_delta/round_002/record.json')
    assert (receipt['candidate_integrity'] == 'full') == (correction == 'new_check')
    if correction != 'new_check':
        assert [row['location'] for row in receipt['isolated_items']] == ['checks/0']
    assert run.report.selected_review_stage == 're_review'
    research = read(run, 'drafts/research_review.json')
    assert run.report.selected_draft_sha256 == read(run, 'drafts/revision_review.json')['draft_sha256']
    assert research['decision']['actions'][1]['pharmacy_review_status'] == 'unreviewed'
    assert [row['assessment'] for row in research['pharmacy_delta_checks']] == (
        [fresh_assessment] if correction in {'new_check', 'canonical_collision'} else [])


def test_tool_receipts_order_work_on_both_sides_of_prepare(complete_run):
    run, _ = complete_run
    execution = read(run, 'execution.json')
    tools = execution['tool_operations']
    prepare, imaging = execution['model_calls'][:2]
    assert tools[0]['call']['operation'] == 'local_guideline_catalog'
    assert tools[0]['started_at'] < prepare['started_at']
    assert any(prepare['started_at'] < row['started_at'] < imaging['started_at']
               for row in tools if row['call']['operation'] == 'local_guideline_read')


@pytest.mark.parametrize('edit', ['unchanged', 'replace_component', 'reword', 'new_action', 'unconfirmed_new',
                                  'unsafe_new'])
def test_research_delta_checks_identify_selected_component(tmp_path, monkeypatch, edit):
    def change(stage, number, body, ctx, value):
        if stage == 'prepare':
            value['evidence_tasks'].append({'role': 'oncology_pharmacy', 'provider': 'guideline',
                'corpus_ids': ['synthetic_orbit'], 'query': 'Orbit reconciliation rehearsal', 'p_refs': ['P0007']})
        elif stage == 'orchestrator':
            add_chair_target(stage, number, body, ctx, value)
            value['actions'][-1]['components'][0]['name'] = 'Paperfold'
        elif stage == 'pharmacy_delta':
            source = next(e for e in ctx['evidence'] if 'Paperfold' in e['excerpt'])
            value['checks'][0].update(status='unsafe' if edit == 'unsafe_new' else 'reviewed',
                                      assessment=f'核对第 {number} 份稿件的作用范围。', e_refs=[source['id']])
        elif stage == 'revise' and edit != 'unchanged':
            original = ctx['draft_to_revise']['actions'][1]
            replacement = {'action': '核对改后组分', 'rationale': '核对合成组分变更后的安全范围。', 'kind': 'supportive',
                           'intent': 'conditional', 'p_refs': ['P0007'], 'components': [{
                               'name': 'Lakewing' if edit == 'replace_component' else 'Paperfold',
                               'route': 'oral', 'formulation': 'tablet'}]}
            value['actions'] = [{'target_id': original['target_id'], 'reason': '合成组分更改。', 'finding_ids': [],
                                 'replacement': replacement}]
            if edit in ('new_action', 'unconfirmed_new', 'unsafe_new'):
                value['actions'][0]['replacement'] = None
                value['actions'].append({'target_id': None, 'reason': '另列合成行动。',
                                         'replacement': dict(replacement, action_key='new_entry')})
        elif stage == 're_review' and edit in ('reword', 'new_action'):
            value['confirmed_pharmacy_actions'] = ctx['eligible_pharmacy_action_ids']
        return value
    gateway = WorkflowGateway(monkeypatch, change)
    result = run_fixture(tmp_path)
    research = read(result, 'drafts/research_review.json')
    assert research['selected_review_stage'] == 're_review'
    action = research['decision']['actions'][1]
    expected_id = 'A3' if edit in ('new_action', 'unconfirmed_new', 'unsafe_new') else 'A2'
    assert action['action_id'] == expected_id
    assert action['components'][0]['name'] == ('Lakewing' if edit == 'replace_component' else 'Paperfold')
    revised = read(result, 'drafts/revision.json')
    assert digest(revised) == result.report.selected_draft_sha256
    assert read(result, 'drafts/revision_review.json')['draft_sha256'] == digest(revised)

    delta_contexts = [context for stage, _, context in gateway.bodies if stage == 'pharmacy_delta']
    assert len(delta_contexts) == (1 if edit == 'unchanged' else 2)
    checks_by_review = []
    for number, context in enumerate(delta_contexts, 1):
        directory = 'roles/pharmacy_delta' if number == 1 else 'roles/pharmacy_delta/round_002'
        draft_action = read(result, 'drafts/initial.json')['actions'][1] if number == 1 else revised['actions'][1]
        target, = context['pharmacy_targets']
        assert target['action_ref'] == draft_action['action_id']
        assert target['components'] == target['regimen'] == draft_action['components']
        assert target['context'] == draft_action['action'] and target['p_refs'] == draft_action['p_refs']
        assert [row['kind'] for row in context['prior_pharmacy_targets']] == ['actual_medication'] * 2
        binding = read(result, f'{directory}/references.json')
        record = read(result, f'{directory}/record.json')
        assert binding['draft_sha256'] == record['draft_sha256']
        check, = read(result, f'{directory}/output.json')['checks']
        assert check['target'] == binding['targets'][target['id']]
        assert check['target'] == f'chair_delta/actions/{draft_action["action_id"]}/components/0'
        checks_by_review.append(check)

    check = checks_by_review[-1]
    assert research['pharmacy_delta_checks'] == [check]
    second_review = next(context for stage, _, context in gateway.bodies if stage == 're_review')
    previous_action = second_review['prior_draft']['actions'][1]
    previous_ref, = previous_action['pharmacy_match']['check_targets']
    previous_target, = [row for row in second_review['prior_pharmacy_targets'] if row['id'] == previous_ref]
    previous_check, = [row for row in second_review['prior_pharmacy_checks'] if row['target'] == previous_ref]
    assert previous_ref.startswith('prior.RX') and previous_target['action_ref'] == previous_action['target_id']
    assert previous_target['components'][0]['name'] == 'Paperfold'
    assert previous_check['assessment'] == checks_by_review[0]['assessment']
    assert previous_ref not in {row['id'] for row in second_review['pharmacy_targets']}
    targets = read(result, 'roles/re_review/references.json')['targets']
    observed, = [row for row in second_review['pharmacy_checks'] if targets[row['target']] == check['target']]
    assert observed['assessment'] == check['assessment'] and observed['status'] == check['status']
    if edit != 'unchanged':
        assert observed['assessment'] != checks_by_review[0]['assessment']
    expected_status = {'replace_component': 'unreviewed', 'unsafe_new': 'unsafe'}.get(edit, 'reviewed')
    assert check['status'] == expected_status
    rendered = (result.run_dir / 'drafts/research_review.md').read_text()
    assert '### 药学变更复核' in rendered
    if edit in ('reword', 'new_action'):
        assert result.report.status == 'complete' and action['pharmacy_review_status'] == 'reviewed'
        assert check['target'] in action['pharmacy_match']['check_targets']
        assert f'本稿行动 {expected_id}（已核对）' in rendered
    if edit in ('replace_component', 'unconfirmed_new'):
        assert result.report.status == 'complete'
        assert [a.action_id for a in result.report.decision.actions] == [a['action_id'] for a in research['decision']['actions']]
        assert action['pharmacy_review_status'] == 'unreviewed'
    if edit == 'unsafe_new':
        assert result.report.status == 'complete'
        assert [a.action_id for a in result.report.decision.actions] == [a['action_id'] for a in research['decision']['actions']]
        assert action['pharmacy_review_status'] == 'unsafe'
        assert '本稿行动 A3（发现安全或适用性问题）' in rendered


@pytest.mark.parametrize('change_alternative', [False, True])
@pytest.mark.parametrize('first_status', ['unreviewed', 'unsafe'])
def test_unconfirmed_delta_checks_follow_the_selected_action(tmp_path, monkeypatch, change_alternative, first_status):
    def change(stage, number, body, context, value):
        if stage == 'orchestrator':
            add_chair_target(stage, number, body, context, value)
            value['actions'][-1].update(alternatives=['Consider a corticosteroid as an alternative.'],
                                        procedure={'name': 'Contrast-enhanced MRI', 'pharmacy_risk': 'contrast'})
        if stage == 'revise' and change_alternative:
            action = context['draft_to_revise']['actions'][1]
            replacement = {key: action[key] for key in ('action', 'rationale', 'kind', 'intent', 'p_refs',
                                                         'components', 'procedure')}
            replacement['alternatives'] = ['Consider an anticonvulsant as an alternative.']
            value['actions'] = [{'target_id': action['target_id'], 'reason': 'Update the fixture alternative.',
                                 'replacement': replacement}]
        if stage == 'pharmacy_delta':
            for check in value['checks']:
                check['assessment'] = f'待核合成药学范围 {number}'
            value['checks'][0]['status'] = first_status
        if stage in ('evidence_auditor', 're_review'):
            action = context['draft']['actions'][1]
            bound = {row['target'] for row in context['pharmacy_checks'] if row['status'] in ('unreviewed', first_status)}
            assert set(action['pharmacy_match']['check_targets']) <= bound
            assert action['pharmacy_match']['status'] == first_status
            assert 'A2' not in context['eligible_pharmacy_action_ids']
        return value

    gateway = WorkflowGateway(monkeypatch, change)
    run = run_fixture(tmp_path)
    revised = read(run, 'drafts/revision.json')
    research = read(run, 'drafts/research_review.json')
    action = revised['actions'][1]
    targets = ['chair_delta/actions/A2/components/0', 'chair_delta/actions/A2/procedure']
    assert action['pharmacy_match'] == {'check_targets': targets, 'status': first_status}
    assert research['decision']['actions'][1] == action
    assert [(row['target'], row['status']) for row in research['pharmacy_delta_checks']] == [
        (targets[0], first_status), (targets[1], 'unreviewed')]
    rounds = 2 if change_alternative else 1
    assert gateway.counts['pharmacy_delta'] == rounds
    assert {row['assessment'] for row in research['pharmacy_delta_checks']} == {f'待核合成药学范围 {rounds}'}
    assert digest(revised) == research['selected_draft_sha256'] == read(run, 'drafts/revision_review.json')['draft_sha256']
    assert run.report.status == 'complete' and [a.action_id for a in run.report.decision.actions] == ['A1', 'A2']
    rendered = (run.run_dir / 'drafts/research_review.md').read_text()
    status = '来源或适用性待核实' if first_status == 'unreviewed' else '发现安全或适用性问题'
    assert rendered.count(f'本稿行动 A2（{status}）') == 2


def test_indexed_replay_uses_each_delta_scope_and_the_re_review_snapshot(tmp_path, monkeypatch):
    from scripts.v10_1_freeze_candidates import entries
    from scripts.v10_1_replay_interface import load_run, replays

    def change_component(stage, number, body, context, value):
        if stage == 'orchestrator':
            return add_chair_target(stage, number, body, context, value)
        if stage == 'revise':
            action = context['draft_to_revise']['actions'][1]
            original = {key: action[key] for key in ('action', 'rationale', 'kind', 'intent', 'p_refs')}
            value['actions'] = [{'target_id': action['target_id'], 'reason': '改核对本稿所列组分。',
                                 'replacement': {**original, 'components': [{'name': 'Lakewing'}]}}]
        if stage == 'pharmacy_delta':
            target, = context['pharmacy_targets']
            value['checks'][0]['assessment'] = '核对合成组分 ' + target['components'][0]['name']
        return value

    gateway = WorkflowGateway(monkeypatch, change_component)
    result = run_fixture(tmp_path)
    folder = result.run_dir
    frozen = list(entries(folder, {'pharmacy_delta', 're_review'}))
    assert [row['stage'] for row in frozen] == ['pharmacy_delta', 'pharmacy_delta', 're_review']
    restored, prepared = load_run(folder, FIXTURES / 'patient.txt', tmp_path / 'replay', live=False)
    replays(restored, prepared, folder, frozen)
    replayed = read(restored, 'replay.private.json')
    assert replayed['provider_requests'] == 0
    assert [row['result'] for row in replayed['candidates']] == ['accepted'] * 3
    assert len(gateway.bodies) == result.model_requests
    changed = folder / 'roles/pharmacy_delta/round_002/output.json'
    changed.write_bytes((folder / 'roles/pharmacy_delta/output.json').read_bytes())
    assert read(result, 'roles/pharmacy_delta/round_002/record.json')['draft_sha256'] == frozen[1]['call']['draft_sha256']
    with pytest.raises(ValueError, match='pharmacy_delta output'):
        replays(restored, prepared, folder, frozen)


def test_supplemental_evidence_follows_dispatch_snapshots(tmp_path, monkeypatch):
    from mdt_v10_multi.budget import KIMI_TOOL_INSTRUCTION, MultiConfig, StageBoyue
    from mdt_v10_multi.development import RunArchive, run_target
    from mdt_v10_multi.pipeline import PROMPTS
    from scripts.v10_1_freeze_candidates import entries
    from scripts.v10_1_replay_interface import load_run, replays
    from workflow_gateway import envelope

    queries = {
        'primary_oncology': 'Orbit local decision rehearsal',
        'radiation': 'Orbit local decision rehearsal',
        're_review': 'Orbit reconciliation rehearsal',
    }
    planner = (PROMPTS / 'supplement_evidence.md').read_text().rstrip()

    class RetrievalGateway(WorkflowGateway):
        def __init__(self):
            self.plans = []
            super().__init__(monkeypatch, add_chair_target)

        async def handle(self, request):
            body = json.loads(request.content)
            instruction = body['messages'][0]['content'].removeprefix(KIMI_TOOL_INSTRUCTION)
            if instruction.rstrip() != planner:
                return await super().handle(request)
            context = json.JSONDecoder().raw_decode(body['messages'][1]['content'])[0]
            self.plans.append(context)
            query = queries.get(context['role_task'])
            return envelope(body, {'queries': [
                {'provider': 'guideline', 'corpus_ids': ['synthetic_orbit'], 'query': query, 'p_refs': ['P0003']}
            ] if query else []}, len(self.bodies) + len(self.plans))

    gateway = RetrievalGateway()
    settings = MultiConfig(api_base='https://workflow.invalid/v1', external_tools=[], active_evidence=True,
                           guideline_manifest=str(FIXTURES / 'manifest.json'), chair_interface='legacy',
                           upstream_interface='legacy')
    original = run_fixture(tmp_path / 'original', settings=settings)
    folder = original.run_dir
    original_plans = {plan['role_task']: plan for plan in gateway.plans}
    sent_contexts = {stage: context for stage, _, context in gateway.bodies}
    chair_plan = original_plans['orchestrator']
    assert chair_plan['patient_spans'] == sent_contexts['orchestrator']['patient_spans']
    assert chair_plan['evidence'] == [
        {key: value for key, value in row.items() if key != 'excerpt'}
        for row in sent_contexts['orchestrator']['evidence']
    ]
    assert any(row['excerpt'] for row in sent_contexts['orchestrator']['evidence'])
    for row in chair_plan['upstream_opinions']:
        assert not row['opinion'] or set(row['opinion']) == {'proposed_actions', 'decision_gaps'}
    delta_plan = original_plans['pharmacy_delta']
    assert delta_plan['draft']['actions'][0]['action'] == sent_contexts['pharmacy_delta']['draft_actions'][0]['action']
    assert 'rationale' not in delta_plan['draft']['actions'][0]
    assert delta_plan['pharmacy_targets'][0]['components'] == sent_contexts['pharmacy_delta']['pharmacy_targets'][0]['components']
    receipt, = [row for row in read(original, 'sources/retrieval.json') if row['phase'] == 're_review']
    late_evidence, = receipt['e_refs']
    original_views = {stage: {row['id'] for row in context['evidence']} for stage, _, context in gateway.bodies
                      if stage in {'orchestrator', 'pharmacy_delta', 'evidence_auditor', 're_review'}}
    assert late_evidence in original_views['re_review']
    assert all(late_evidence not in view for stage, view in original_views.items() if stage != 're_review')
    frozen = list(entries(folder, set(original_views)))
    restored, prepared = load_run(folder, FIXTURES / 'patient.txt', tmp_path / 'replay', live=False)
    replays(restored, prepared, folder, frozen)
    replayed = read(restored, 'replay.private.json')
    assert replayed['provider_requests'] == 0
    assert len(frozen) == 4
    assert [row['result'] for row in replayed['candidates']] == ['accepted'] * len(frozen)

    # Restore the radiation planner's first view without its own later retrieval.
    # It reruns that retrieval after it receives the restored view.
    monkeypatch.setattr('mdt_v10_multi.development.StageBoyue',
                        lambda config: StageBoyue(config, api_key='offline-placeholder'))
    original_plan = original_plans['radiation']
    assert not any(row['query'] == queries['radiation'] for row in original_plan['retrieval_coverage'])
    _, record = run_target((FIXTURES / 'patient.txt').read_bytes(), settings, out=tmp_path / 'target',
                           stage='radiation', archive=RunArchive(folder))
    assert record.execution_status == 'completed'
    rerun_plan = gateway.plans[-1]
    assert rerun_plan['role_task'] == 'radiation'
    assert rerun_plan['retrieval_coverage'] == original_plan['retrieval_coverage']

    case = (FIXTURES / 'patient.txt').read_bytes()
    start = len(gateway.plans)
    run_target(case, settings, out=tmp_path / 'continued_foundation', stage='imaging',
               archive=RunArchive(folder), continuation=True)
    continued_plans = {plan['role_task']: plan for plan in gateway.plans[start:]}
    primary = original_plans['primary_oncology']
    assert not any(row['query'] == queries['primary_oncology'] for row in primary['retrieval_coverage'])
    assert continued_plans['primary_oncology']['retrieval_coverage'] == primary['retrieval_coverage']
    assert continued_plans['primary_oncology']['evidence'] == primary['evidence']

    continued, _ = run_target(case, settings, out=tmp_path / 'continued_chair', stage='orchestrator',
                              archive=RunArchive(folder), continuation=True)
    continued_archive = RunArchive(continued)
    _, record = run_target(case, settings, out=tmp_path / 'continued_target', stage='radiation',
                           archive=continued_archive)
    assert record.execution_status == 'completed'
    rerun_plan = gateway.plans[-1]
    assert rerun_plan['role_task'] == 'radiation'
    assert rerun_plan['retrieval_coverage'] == original_plan['retrieval_coverage']
    assert rerun_plan['evidence'] == original_plan['evidence']

    continued_archive.execution['origin']['reused_outputs']['radiation'] = 'wrong-output'
    with pytest.raises(ValueError, match='reused specialist record differs'):
        run_target(case, settings, out=tmp_path / 'mismatched_origin', stage='radiation', archive=continued_archive)


@pytest.mark.parametrize('regenerate', [False, True])
def test_indexed_replay_preserves_each_progressing_field_repair(tmp_path, monkeypatch, regenerate):
    from scripts.v10_1_freeze_candidates import entries
    from scripts.v10_1_replay_interface import load_run, replays

    def reply_with_errors(stage, number, body, context, value):
        if stage != 'prepare':
            return value
        if regenerate and number == 1:
            return {**value, 'unexpected_field': 'force regeneration'}

        submission = number - int(regenerate)
        if submission == 1:
            task, = value['evidence_tasks']
            value['evidence_tasks'].extend([
                dict(task, query='Orbit anatomy comparison', corpus_ids=['unavailable_first']),
                dict(task, query='Orbit clinical comparison', corpus_ids=['unavailable_second']),
            ])
            return value

        parameters = body['tools'][0]['function']['parameters']['properties']
        if submission == 2:
            assert set(parameters) == {'edit_1', 'edit_2'}
            return {'edit_1': ['synthetic_orbit'], 'edit_2': ['unavailable_second']}
        assert submission == 3 and set(parameters) == {'edit_1'}
        return {'edit_1': ['synthetic_orbit']}

    gateway = WorkflowGateway(monkeypatch, reply_with_errors)
    original = run_fixture(tmp_path)
    folder = original.run_dir
    archived = list(entries(folder, {'prepare'}))
    modes = ['initial', 'regenerate'] if regenerate else ['initial']
    assert [row['call']['operation'] for row in archived] == [*modes, 'field_repair', 'field_repair']
    assert [row['original_status'] for row in archived] == ['rejected'] * (len(modes) + 1) + ['accepted']
    approved = read(original, 'roles/prepare/output.json')
    assert [task['corpus_ids'] for task in approved['evidence_tasks']] == [['synthetic_orbit']] * 3
    requests = len(gateway.bodies)

    restored, prepared = load_run(folder, FIXTURES / 'patient.txt', tmp_path / 'replay', live=False)
    replays(restored, prepared, folder, archived)
    replayed = read(restored, 'replay.private.json')
    assert replayed['provider_requests'] == 0 and len(gateway.bodies) == requests
    assert [row['result'] for row in replayed['candidates']] == [row['original_status'] for row in archived]
    assert replayed['candidates'][-1]['output'] == digest(approved)
    with pytest.raises(ValueError, match='no paired preceding attempt'):
        replays(restored, prepared, folder, [*archived[:-2], archived[-1]])
