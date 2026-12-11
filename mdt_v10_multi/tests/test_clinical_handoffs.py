import pytest

from mdt_v10.llm import BudgetExhausted
from mdt_v10_multi.budget import GlobalBudget
from mdt_v10_multi.models import ClinicalRoles, DrugComponent, PatientFinding
from mdt_v10_multi.pharmacy import action_statuses
from mdt_v10_multi.pipeline import run_mdt

from test_evidence import PlannedProvider, action, candidate, manifest
from test_execution import config, read


CASE = (
    'Synthetic case for engineering verification.\n'
    '2026-01-03: compared with December, lesion A increased while lesion B decreased.\n'
    '2025-08: fixture systemic treatment recorded; September benefit followed by January worsening.\n'
    '2026-01-03: report describes possible leptomeningeal involvement.\n'
    '2025-07: prior irradiation documented. Field archive is missing.\n'
    'Assay and molecular results unavailable.\n'
    'Current fixture medication use documented; possible procedure safety issue.\n'
).encode()


def finding(statement, reference, *, date=None, precision='unknown', site=None, comparison=None, certainty='reported'):
    return {'statement': statement, 'p_refs': [reference], 'observation_date': date, 'date_precision': precision,
            'anatomical_compartment': site, 'comparison_target': comparison, 'certainty': certainty}


class ComplexFixture(PlannedProvider):
    def reply(self, stage, context):
        result = super().reply(stage, context)
        mixed = finding('同次一处增大、一处缩小', 'P0002', date='2026-01-03', precision='day',
                        site='脑实质', comparison='2025-12 影像')
        sequence = finding('既往获益后恶化', 'P0003', date='2025-08', precision='month', site='系统治疗病程')
        uncertain = finding('疑似脑膜受累', 'P0004', date='2026-01-03', precision='day', site='脑膜', certainty='uncertain')
        prior = finding('有既往放疗，照射野档案缺失', 'P0005', date='2025-07', precision='month')
        missing = finding('未取得分子报告', 'P0006', certainty='uncertain')
        medication = {'component': candidate('levetiracetam', 'oral'), 'status': 'current',
                      'actual_use': '现用药需结合拟议操作核对', 'p_refs': ['P0007']}
        if stage == 'prepare':
            result['patient_findings'] = [mixed, sequence, uncertain, prior]
            result['actual_medications'] = [medication]
        if stage == 'imaging':
            result['specialty_details']['lesions'] = [{**mixed, 'location': '标记 A、B', 'size_as_reported': None,
                                                       'imaging_appearance': mixed['statement']}]
            result['patient_findings'] = [uncertain]
        if stage == 'primary_oncology':
            result['specialty_details']['episodes'] = [{'treatment_line': None, 'components': [],
                'administration_dates_as_reported': ['2025-08'], 'responses': [sequence], 'p_refs': ['P0003']}]
        if stage == 'molecular_pathology':
            result['specialty_details']['results'] = [{**missing, 'result_status': 'unavailable'}]
        if stage == 'neurosurgery':
            assert context['upstream_opinions'][0]['opinion']['specialty_details']['lesions'][0]['comparison_target'] == '2025-12 影像'
            result['specialty_details']['operative_conditions_and_risks'] = [{'statement': '取得操作范围及现用药', 'p_refs': ['P0007']}]
        if stage == 'radiation':
            result['specialty_details']['prior_irradiation'] = [prior]
        if stage == 'oncology_pharmacy':
            assert len(context['pharmacy_targets']) == 1
            result['specialty_details']['reconciled_medications'] = [{**medication, 'entry_kind': 'medication'}]
        if stage == 'orchestrator':
            result['timeline'] = [mixed, sequence, uncertain, prior]
            result['decision_gaps'] = [{'missing_information': '原始照射档案与分子报告', 'why_it_matters': '影响定位及策略',
                'how_to_obtain': '调阅既往放疗计划和实验室报告', 'responsible_specialty': '放疗及分子病理',
                'decision_branch': '获取前保留局部方案条件，获取后复核'}]
        if stage == 'evidence_auditor':
            assert all(row['opinion'] for row in context['upstream_opinions'])
            result['findings'] = [{'severity': 'minor', 'category': 'omission', 'target': 'report',
                                   'description': 'Original irradiation plan is unavailable.', 'p_refs': [], 'e_refs': [],
                                   'required_change': 'Obtain the plan.', 'repairable_with_current_sources': False}]
        return result


def test_complex_synthetic_handoffs_and_rendered_role_contents(tmp_path):
    provider = ComplexFixture()
    settings = config(guideline_manifest=str(manifest(tmp_path / 'corpora', 'complex')))
    result = run_mdt(CASE, settings, output_root=tmp_path, provider=provider)
    assert result.report.status == 'complete'
    assert result.model_requests == 11
    assert tuple(run.record.role for run in result.report.specialists) == ClinicalRoles
    markdown = (result.run_dir / 'report.md').read_text()
    for fragment in ('同次一处增大、一处缩小', '既往获益后恶化', '疑似脑膜受累', '未取得分子报告',
                     '既往放疗', '取得操作范围及现用药', '现用药需结合拟议操作核对', '调阅既往放疗计划和实验室报告'):
        assert fragment in markdown
    assert 'prompt_sha256' not in markdown
    assert 'input_sha256' not in read(result, 'report.json')['specialists'][0]['record']


def test_shared_40_total_and_16_http_limits():
    budget = GlobalBudget(config(), lambda: None)
    tool = lambda timeout: 'fixture result'
    for phase, total, network in [('prepare', 12, 4), ('imaging', 8, 4), ('neurosurgery', 8, 3), ('oncology_pharmacy', 12, 5)]:
        for _ in range(network):
            budget.tool(phase, 'fixture_http', tool, network=True)
        with pytest.raises(BudgetExhausted):
            budget.tool(phase, 'fixture_excess_http', tool, network=True)
        for _ in range(total - network):
            budget.tool(phase, 'fixture_local', tool)
        with pytest.raises(BudgetExhausted):
            budget.tool(phase, 'fixture_excess_local', tool)
    assert len(budget.tool_operations) == 40
    assert sum(row['http'] for row in budget.tool_details) == 16


def test_inconsistent_precision_is_rejected():
    with pytest.raises(ValueError, match='date_precision'):
        PatientFinding(statement='fixture', p_refs=['P0001'], observation_date='2026-01', date_precision='day')


def test_addition_or_route_change_cannot_inherit_single_drug_clearance():
    from mdt_v10_multi.models import ActionProposal, PharmacyCheck
    from mdt_v10_multi.pharmacy import action_targets

    original = ActionProposal.model_validate(action(candidate('pemetrexed', 'intravenous')))
    targets = action_targets([original], 'oncology')
    review = PharmacyCheck(target=targets[0].id, status='reviewed', assessment='Fixture only', p_refs=['P0001'], e_refs=['E0001'])
    modified = original.model_copy(update={'components': [DrugComponent(name='pemetrexed', route='intrathecal')]})
    pair = original.model_copy(update={'components': [*original.components, DrugComponent(name='carboplatin', route='intravenous')]})
    assert [row.pharmacy_review_status for row in action_statuses([original, modified, pair], targets, [review])] == [
        'reviewed', 'unreviewed', 'unreviewed']
