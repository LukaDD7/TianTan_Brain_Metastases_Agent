"""Source-stage narrative validation and repair before Chair handoff."""
from copy import deepcopy
import json

import pytest

from mdt_v10_multi.content import assess_content, specialist_content_problems
from mdt_v10_multi.fields import STAGES
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import NeurosurgeryAssessment
from mdt_v10_multi.recovery import CandidateRecovery
from mdt_v10_multi.validation import LocalError


LOOPED_FINDING = '既往合成记录载有局部照射。结束。完。以上。结束。完。以上。'
SOUND_FINDING = '既往照射'


@pytest.mark.parametrize('suffix', [
    '此段完成。到此为止。完毕。停止。EOF。本条完。留白保持。不再追加。确认结束。字数已够。此处终止。',
    '完。止。不再重复。已足。终。结束。留空。无附注。完毕。此段终止。',
])
def test_distinct_detached_output_markers_are_a_degenerate_terminal_loop(suffix):
    status, reason = assess_content(SOUND_FINDING + '。' + suffix)
    assert status == 'degenerate'
    assert reason == 'content contains a repetition loop'


@pytest.mark.parametrize('value', [
    '照射于模拟日期结束。激素已停止。原始靶区图尚未获取。',
    '随访记录缺失时不判定复发；停止既往药物须先完成对账。',
    '遇到严重不良反应停止。剂量不详，既往累积剂量评估不可行。',
    '既往治疗不改写为本次方案。保留不确定。',
    '既往疗程。完成。',
    '必要时请影像科与放疗科共同参与',
    '复核合成影像，判断疑似异常是否仍然存在。',
    '合成报告记录GENE1 c.11G>A（42.12%，提示功能受损）、GENE2 p.Q21*（18.12%，提示功能受损）。',
])
def test_medical_stop_and_uncertainty_language_is_retained(value):
    assert assess_content(value) == ('adequate', None)


def recovery(stage, *, refs=None, **context):
    payload = {'patient_spans': [{'id': 'P0001'}, {'id': 'P0005'}], 'evidence': [], **context}
    return CandidateRecovery(stage, STAGES[stage], refs or LocalReferences(), payload)


def test_observation_keeps_documented_site_and_comparison_date_through_narrative_repair():
    fact = {'statement': '影', 'p_refs': ['P0001'], 'anatomical_compartment': '肺',
            'observation_date': '2025-03-01', 'date_precision': 'day', 'comparison_target': '2025-02-01'}
    rec = recovery('prepare', patient_spans=[{
        'id': 'P0001', 'text': '合成肺部检查于2025-03-01进行，较2025-02-01病灶稳定。',
    }])
    with pytest.raises(LocalError) as rejected:
        rec.submit({'patient_findings': [fact]})
    assert [issue.path for issue in rejected.value.problems] == [('patient_findings', 0, 'statement')]
    statement = '合成检查显示肺部病灶较前稳定。'
    result = rec.submit({'edit_1': statement}, repair=rec.repair, last=True)
    assert result.patient_findings[0].model_dump(exclude={'certainty'}) == {**fact, 'statement': statement}
    assert not rec.isolated


def test_observation_labels_reject_placeholder_and_invalid_comparison_date():
    fact = {'statement': '合成检查显示肺部病灶较前稳定。', 'p_refs': ['P0001'],
            'anatomical_compartment': 'unknown', 'comparison_target': '2025-02-31'}
    rec = recovery('prepare')
    with pytest.raises(LocalError) as rejected:
        rec.submit({'patient_findings': [fact]})
    assert {issue.path for issue in rejected.value.problems} == {
        ('patient_findings', 0, 'anatomical_compartment'),
        ('patient_findings', 0, 'comparison_target'),
    }


def radiation_answer():
    return {
        'patient_findings': [
            {'statement': LOOPED_FINDING, 'p_refs': ['P0005']},
            {'statement': '左侧', 'p_refs': ['P0001']},
        ],
        'assessment': [{'statement': 'Review the earlier synthetic radiotherapy record.', 'p_refs': ['P0005']}],
        'specialty_details': {'prior_irradiation': [{'statement': SOUND_FINDING, 'p_refs': ['P0005']}]},
        'limitations': ['完', 'The synthetic record lacks the original image data.'],
    }


def test_independent_source_faults_are_repaired_in_place_and_revalidated():
    candidate = radiation_answer()
    rec = recovery('radiation')
    with pytest.raises(LocalError) as rejected:
        rec.submit(candidate)
    expected = {('patient_findings', 0, 'statement'), ('limitations', 0)}
    assert {problem.path for problem in rejected.value.problems} == expected
    assert {problem.isolate for problem in rejected.value.problems} == {
        ('patient_findings', 0), ('limitations', 0),
    }
    prompt = json.loads(rec.repair.prompt('frozen prompt').splitlines()[-1])
    keys = {problem.path: f'edit_{i}' for i, problem in enumerate(rec.repair.issues, start=1)}
    assert prompt['previous_candidate']['limitations'][0] == {
        'value': '完', '_repair': {keys[('limitations', 0)]: ['entire_item']},
    }
    assert prompt['previous_candidate']['patient_findings'][1] == candidate['patient_findings'][1]
    corrected_limit = 'Synthetic source precision remains limited.'
    result = rec.submit({
        keys[('patient_findings', 0, 'statement')]: SOUND_FINDING,
        keys[('limitations', 0)]: corrected_limit,
    }, repair=rec.repair, last=True)
    assert result.patient_findings[0].statement == SOUND_FINDING
    assert result.patient_findings[0].p_refs == ['P0005']
    assert result.patient_findings[1].statement == '左侧'
    assert result.limitations == [corrected_limit, candidate['limitations'][1]]
    assert rec.submitted == candidate
    assert not rec.isolated


def test_unusable_finding_is_quarantined_without_editing_retained_rows():
    candidate = radiation_answer()
    rec = recovery('radiation')
    result = rec.submit(candidate, last=True)
    assert [(row.statement, row.p_refs) for row in result.patient_findings] == [('左侧', ['P0001'])]
    assert result.specialty_details.prior_irradiation[0].statement == SOUND_FINDING
    assert result.assessment[0].p_refs == ['P0005']
    assert rec.submitted == candidate
    isolated = {row.location: json.loads(row.submitted_json) for row in rec.isolated}
    assert isolated == {'patient_findings/0': candidate['patient_findings'][0], 'limitations/0': '完'}


@pytest.mark.parametrize(('stage', 'row', 'expected'), [
    ('imaging', {'lesions': [{'statement': '左侧', 'p_refs': ['P0001'], 'location': '额叶', 'imaging_appearance': '影'}]},
     ('specialty_details', 'lesions', 0, 'imaging_appearance')),
    ('primary_oncology', {'episodes': [{'p_refs': ['P0001'], 'responses': [{'statement': '?', 'p_refs': ['P0001']}]}]},
     ('specialty_details', 'episodes', 0, 'responses', 0, 'statement')),
    ('molecular_pathology', {'results': [{'statement': 'statement', 'p_refs': ['P0001'], 'result_status': 'pending'}]},
     ('specialty_details', 'results', 0, 'statement')),
    ('oncology_pharmacy', {'reconciled_medications': [
        {'component': {'name': 'SyntheticIngredient'}, 'status': 'unknown', 'actual_use': '待定', 'p_refs': ['P0001'],
         'entry_kind': 'medication'}]},
     ('specialty_details', 'reconciled_medications', 0, 'actual_use')),
])
def test_nested_source_text_reports_its_wire_path(stage, row, expected):
    rec = recovery(stage)
    with pytest.raises(LocalError) as rejected:
        rec.submit({'specialty_details': row})
    problem, = rejected.value.problems
    assert problem.path == expected
    assert problem.isolate == expected[:3]


def test_restored_canonical_procedure_is_checked_as_well_as_wire_procedure():
    candidate = {'role': 'neurosurgery', 'execution_status': 'completed', 'specialty_details': {},
                 'proposed_actions': [{'kind': 'surgery', 'intent': 'consider', 'procedure': '切',
                                       'action': 'Evaluate the synthetic operation request.',
                                       'rationale': 'The fixture documents an operative planning question.',
                                       'p_refs': ['P0001']}]}
    saved = NeurosurgeryAssessment.model_validate(candidate)
    [problem] = specialist_content_problems(saved, 'neurosurgery')
    assert problem.path == ('proposed_actions', 0, 'procedure')
    with pytest.raises(LocalError) as rejected:
        recovery('neurosurgery').submit(candidate)
    assert {problem.path for problem in rejected.value.problems} == {
        ('proposed_actions', 0, 'procedure', 'name'),
    }


@pytest.mark.parametrize('stage', ['evidence_auditor', 're_review'])
def test_malformed_audit_narrative_cannot_become_an_empty_clean_review(stage):
    refs = LocalReferences()
    refs.add('draft/current_status/0', 'T001')
    rec = recovery(stage, refs=refs)
    candidate = {'findings': [{
        'severity': 'major',
        'category': 'patient_fact',
        'target': 'T001',
        'description': '患',
        'required_change': 'required_change',
        'repairable_with_current_sources': True,
    }]}
    with pytest.raises(LocalError) as rejected:
        rec.submit(candidate, last=True)
    assert {issue.path for issue in rejected.value.problems} == {
        ('findings', 0, 'description'), ('findings', 0, 'required_change'),
    }
    assert all(problem.isolate is None for problem in rejected.value.problems)
    assert rec.accepted_input is None and not rec.isolated
    candidate = deepcopy(candidate)
    candidate['findings'][0].update(
        description='The synthetic source was not checked.',
        required_change='Verify the source excerpt.',
    )
    assert len(rec.submit(candidate, last=True).findings) == 1
