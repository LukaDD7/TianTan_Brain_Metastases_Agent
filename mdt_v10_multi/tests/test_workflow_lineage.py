import json

import httpx
import pytest

from mdt_v10.models import EvidenceItem
from mdt_v10_multi.fields import evidence_handoff
from mdt_v10_multi.pipeline import digest
from workflow_gateway import FIXTURES, LESION, WorkflowGateway, add_chair_target, run_fixture


def read(run, name):
    return json.loads((run.run_dir / name).read_bytes())


@pytest.mark.parametrize(('locator', 'shown'), [
    ('/sealed/corpus.txt#L3-L5;matched_chars=10:26;excerpt_chars=5:35/100',
     'E0001#L3-L5;matched_chars=10:26;excerpt_chars=5:35/100'),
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
    assert run.report.review_status == 'major_findings' and run.report.decision is None
    assert run.report.selected_review_stage == 'evidence_auditor'
    assert '初审' in (run.run_dir / 'report.md').read_text()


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
                                      assessment='核对本次作用范围。', e_refs=[source['id']])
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
    WorkflowGateway(monkeypatch, change)
    result = run_fixture(tmp_path)
    checks = read(result, 'roles/pharmacy_delta/output.json')['checks']
    assert [item['status'] for item in checks] == ['unsafe' if edit == 'unsafe_new' else 'reviewed']
    research = read(result, 'drafts/research_review.json')
    assert research['selected_review_stage'] == 're_review'
    action = research['decision']['actions'][1]
    expected_id = 'A3' if edit in ('new_action', 'unconfirmed_new', 'unsafe_new') else 'A2'
    assert action['action_id'] == expected_id
    assert action['components'][0]['name'] == ('Lakewing' if edit == 'replace_component' else 'Paperfold')
    include_check = edit in ('unchanged', 'reword', 'new_action', 'unsafe_new')
    assert research['pharmacy_delta_checks'] == (checks if include_check else [])
    rendered = (result.run_dir / 'drafts/research_review.md').read_text()
    assert ('### 药学变更复核' in rendered) == include_check
    if edit in ('reword', 'new_action'):
        assert result.report.status == 'complete' and action['pharmacy_review_status'] == 'reviewed'
        assert checks[0]['target'] in action['pharmacy_match']['check_targets']
        assert f'本稿行动 {expected_id}（已核对）' in rendered
    if edit == 'unsafe_new':
        assert result.report.status == 'restricted'
        assert [a.action_id for a in result.report.decision.actions] == ['A1']
        assert action['pharmacy_review_status'] == 'unsafe'
        assert '本稿行动 A3（发现安全或适用性问题）' in rendered
