"""Chair contract regressions using only invented clinical content."""
from copy import deepcopy
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import (
    AssessmentItem, ChairDraft, ImagingAssessment, MDTDraft, PatientFinding, RoleExecutionRecord, SpecialistRun,
)
from mdt_v10_multi.recovery import CandidateRecovery, LocalError
from mdt_v10_multi.safety import validate_draft_structure


def source_run():
    opinion = ImagingAssessment.model_validate({
        'role': 'imaging', 'execution_status': 'completed',
        'assessment': [{'statement': 'Synthetic integrated assessment', 'p_refs': ['P0001']}],
        'patient_findings': [{'statement': 'Synthetic dated finding', 'p_refs': ['P0001'],
                              'observation_date': '2031-04-02', 'date_precision': 'day',
                              'anatomical_compartment': 'intracranial', 'comparison_target': 'prior synthetic image'}],
        'specialty_details': {},
    })
    record = RoleExecutionRecord(role='imaging', stage='imaging', execution_status='completed',
                                 elapsed_seconds=0, candidate_integrity='full')
    return SpecialistRun(record=record, opinion=opinion)


def recovery():
    run = source_run()
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    payload = {'patient_spans': [{'id': f'P{i:04d}'} for i in range(1, 9)], 'evidence': [],
               'upstream_opinions': view}
    rec = CandidateRecovery('orchestrator', ChairDraft, refs, payload)
    return rec, view


def action():
    return {'action_key': 'review', 'action': 'Review synthetic source', 'rationale': 'Synthetic rationale',
            'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}


def test_actual_provider_schema_requires_explicit_decision_and_source_constraints():
    rec, _ = recovery()
    schema = StageBoyue(MultiConfig(api_base='https://example.invalid/v1'),
                        api_key='synthetic')._parameters(rec.contract.schema)
    Draft202012Validator.check_schema(schema)
    assert {'current_status', 'actions', 'no_action_reason'} <= set(schema['required'])
    status = schema['$defs']['ChairStatus']
    assert status['properties']['p_refs']['minItems'] == 1
    sequence = schema['$defs']['ChairSequenceStep']
    assert sequence['properties']['action_refs']['minItems'] == 1
    validator = Draft202012Validator(schema)
    assert not validator.is_valid({'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}]})
    assert validator.is_valid({'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
                               'actions': [], 'no_action_reason': 'No justified synthetic action'})
    assert not validator.is_valid({'current_status': [{'statement': 'Synthetic', 'p_refs': []}],
                                   'actions': [], 'no_action_reason': 'No justified synthetic action'})
    empty_sequence = {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
                      'actions': [action()], 'no_action_reason': None,
                      'sequence': [{'statement': 'Later', 'p_refs': ['P0001'], 'action_refs': []}]}
    assert not validator.is_valid(empty_sequence)


def test_chair_adopts_existing_status_and_timeline_without_copying():
    rec, view = recovery()
    opinion = view[0]['opinion']
    raw = {'current_status': [{'source_ref': opinion['assessment'][0]['source_id']}],
           'timeline': [{'source_ref': opinion['patient_findings'][0]['source_id']}],
           'actions': [], 'no_action_reason': 'No further synthetic action'}
    out = rec.submit(raw, last=True)
    assert isinstance(out, MDTDraft)
    assert out.current_status[0].statement == 'Synthetic integrated assessment'
    assert out.current_status[0].p_refs == ['P0001']
    finding = out.timeline[0]
    assert finding.statement == 'Synthetic dated finding'
    assert finding.observation_date == '2031-04-02' and finding.date_precision == 'day'
    assert finding.comparison_target == 'prior synthetic image'
    validate_draft_structure(out)


def test_chair_still_supports_new_synthesis_and_rejects_wrong_type_or_duplicate_adoption():
    rec, view = recovery()
    opinion = view[0]['opinion']
    assessment = opinion['assessment'][0]['source_id']
    finding = opinion['patient_findings'][0]['source_id']
    raw = {'current_status': [{'statement': 'New cross-source synthesis', 'p_refs': ['P0001']}],
           'timeline': [{'statement': 'New sourced event', 'p_refs': ['P0001']}],
           'actions': [], 'no_action_reason': 'No justified synthetic action'}
    assert rec.submit(raw, last=True).current_status[0].statement == 'New cross-source synthesis'
    for section, target in [('timeline', assessment), ('current_status', 'S999')]:
        candidate = deepcopy(raw)
        candidate[section] = [{'source_ref': target}]
        with pytest.raises((ValidationError, OutputValidationError)):
            CandidateRecovery(rec.stage, ChairDraft, rec.refs, rec.payload).submit(candidate, last=True)
    duplicate = dict(raw, current_status=[{'source_ref': assessment}, {'source_ref': assessment}])
    duplicate_rec = CandidateRecovery(rec.stage, ChairDraft, rec.refs, rec.payload)
    with pytest.raises(LocalError):
        duplicate_rec.submit(duplicate)
    assert [p.path for p in duplicate_rec.repair.issues] == [('current_status', 1, 'source_ref')]


def test_e_only_assessment_is_not_offered_as_a_current_status_adoption():
    run = source_run()
    run.opinion.assessment.append(AssessmentItem(statement='Synthetic E-only assessment', e_refs=['E0001']))
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    payload = {'patient_spans': [{'id': 'P0001'}], 'evidence': [{'id': 'E0001'}], 'upstream_opinions': view}
    rec = CandidateRecovery('orchestrator', ChairDraft, refs, payload)
    e_only = view[0]['opinion']['assessment'][1]['source_id']
    schema = StageBoyue(MultiConfig(api_base='https://example.invalid/v1'),
                        api_key='synthetic')._parameters(rec.contract.schema)
    assert e_only not in rec.contract.adoptions['current_status']
    assert e_only in rec.contract.specialist
    raw = {'current_status': [{'source_ref': e_only}], 'actions': [],
           'no_action_reason': 'No justified synthetic action'}
    assert not Draft202012Validator(schema).is_valid(raw)
    with pytest.raises((ValidationError, OutputValidationError)):
        rec.submit(raw, last=True)


def test_historical_timeline_adoption_accepts_a_targeted_timing_correction():
    run = source_run()
    run.opinion.patient_findings = [PatientFinding.model_construct(
        statement='Historical synthetic finding', p_refs=['P0001'], observation_date='2031-04-02',
        date_precision='unknown', anatomical_compartment='intracranial', comparison_target='prior synthetic image')]
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    payload = {'patient_spans': [{'id': 'P0001'}], 'evidence': [], 'upstream_opinions': view}
    rec = CandidateRecovery('orchestrator', ChairDraft, refs, payload)
    finding = view[0]['opinion']['patient_findings'][0]['source_id']
    raw = {'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
           'timeline': [{'source_ref': finding}], 'actions': [], 'no_action_reason': 'No synthetic action'}
    with pytest.raises(LocalError):
        rec.submit(raw)
    assert [problem.path for problem in rec.repair.issues] == [('timeline', 0)]
    out = rec.submit({'edit_1': {'observation_date': '2031-04-02', 'date_precision': 'day'}},
                     repair=rec.repair, last=True)
    assert out.timeline[0].observation_date == '2031-04-02'
    assert out.timeline[0].date_precision == 'day'
    assert rec.submitted['timeline'] == [{'source_ref': finding}]


def test_duplicate_status_adoption_patch_survives_selective_timing_hydration():
    run = source_run()
    run.opinion.assessment.append(AssessmentItem(statement='Second synthetic assessment', p_refs=['P0001']))
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    payload = {'patient_spans': [{'id': 'P0001'}], 'evidence': [], 'upstream_opinions': view}
    rec = CandidateRecovery('orchestrator', ChairDraft, refs, payload)
    first, second = [row['source_id'] for row in view[0]['opinion']['assessment']]
    raw = {'current_status': [{'source_ref': first}, {'source_ref': first}],
           'actions': [], 'no_action_reason': 'No synthetic action'}
    with pytest.raises(LocalError):
        rec.submit(raw)
    out = rec.submit({'edit_1': second}, repair=rec.repair, last=True)
    assert [item.statement for item in out.current_status] == [
        'Synthetic integrated assessment', 'Second synthetic assessment']
    assert rec.submitted == raw


@pytest.mark.parametrize('bad_refs', [['missing'], ['review', 'review'], []])
def test_invalid_action_reference_uses_one_local_patch_and_preserves_non_targets(bad_refs):
    rec, _ = recovery()
    raw = {'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
           'timeline': [{'statement': 'Preserve timeline', 'p_refs': ['P0001']}],
           'uncertainties': ['Preserve uncertainty'], 'actions': [action()], 'no_action_reason': None,
           'sequence': [{'statement': 'Preserve sequence statement', 'p_refs': ['P0001'],
                         'action_refs': bad_refs}]}
    original = deepcopy(raw)
    with pytest.raises(LocalError):
        rec.submit(raw)
    assert [p.path for p in rec.repair.issues] == [('sequence', 0, 'action_refs')]
    out = rec.submit({'edit_1': ['review']}, repair=rec.repair, last=True)
    validate_draft_structure(out)
    assert rec.merged['current_status'] == original['current_status']
    assert rec.merged['timeline'] == original['timeline']
    assert rec.merged['uncertainties'] == original['uncertainties']
    assert rec.merged['actions'] == original['actions']
    assert rec.submitted == original == raw


def test_run2_second_chair_reply_gets_targeted_decision_repairs():
    rec, _ = recovery()
    fixture = (Path(__file__).parent / 'fixtures' / 'chair_run2_second_response.json')
    raw = json.loads(fixture.read_text())
    # Keep the fixed response's first valid status; isolate decision omission from unrelated legacy dates.
    status = raw['current_status'][0]['statement'].split('；')[0]
    minimal = {'current_status': [{'statement': status, 'p_refs': ['P0001', 'P0002']}]}
    with pytest.raises(LocalError):
        rec.submit(minimal)
    assert {p.path for p in rec.repair.issues} == {('actions',), ('no_action_reason',)}


@pytest.mark.parametrize('raw', [
    {'current_status': [{'statement': ' \n', 'p_refs': ['P0001']}],
     'actions': [], 'no_action_reason': 'No action'},
    {'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
     'actions': [], 'no_action_reason': '  '},
])
def test_blank_clinical_decision_text_is_not_formally_valid(raw):
    rec, _ = recovery()
    with pytest.raises(OutputValidationError):
        rec.submit(raw, last=True)


def decision_with_actions(first, second=None, sequence_refs=None):
    actions = [first] + ([second] if second is not None else [])
    return {'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
            'timeline': [{'statement': 'Preserve this timeline', 'p_refs': ['P0001']}],
            'uncertainties': ['Preserve this uncertainty'], 'actions': actions, 'no_action_reason': None,
            'sequence': [{'statement': 'Preserve sequenced action', 'p_refs': ['P0001'],
                          'action_refs': sequence_refs if sequence_refs is not None else [row['action_key'] for row in actions]}]}


def test_degenerate_action_gets_a_typed_local_repair_and_preserves_valid_content():
    rec, _ = recovery()
    bad = dict(action(), action_key='bad', action='调', rationale='左')
    good = dict(action(), action_key='good', action='Obtain synthetic MRI', rationale='Synthetic clinical rationale')
    raw = decision_with_actions(bad, good)
    with pytest.raises(LocalError):
        rec.submit(raw)
    assert [p.path for p in rec.repair.issues] == [('actions', 0, 'action'), ('actions', 0, 'rationale')]
    out = rec.submit({'edit_1': '复查合成病例的脑部增强MRI', 'edit_2': '明确当前颅内病灶变化后再决定局部治疗'},
                     repair=rec.repair, last=True)
    assert [row.action for row in out.actions] == ['复查合成病例的脑部增强MRI', 'Obtain synthetic MRI']
    assert out.sequence[0].action_ids == ['A1', 'A2']
    assert out.timeline[0].statement == 'Preserve this timeline'
    assert out.uncertainties == ['Preserve this uncertainty']
    assert rec.submitted['actions'][0]['action'] == '调'


def test_failed_action_patch_isolates_only_bad_action_and_its_dependent_sequence():
    rec, _ = recovery()
    bad = dict(action(), action_key='bad', action='调', rationale='左')
    good = dict(action(), action_key='good', action='Obtain synthetic MRI', rationale='Synthetic clinical rationale')
    raw = decision_with_actions(bad, good, sequence_refs=['bad'])
    with pytest.raises(LocalError):
        rec.submit(raw)
    out = rec.submit({}, repair=rec.repair, last=True)
    assert [row.action_id for row in out.actions] == ['A1']
    assert out.actions[0].action == 'Obtain synthetic MRI'
    assert out.sequence == []
    assert out.timeline[0].statement == 'Preserve this timeline'
    assert {row.location for row in rec.isolated} == {'actions/0', 'sequence/0'}
    assert rec.submitted == raw


def test_mixed_sequence_retains_links_to_valid_actions_when_bad_action_is_isolated():
    rec, _ = recovery()
    bad = dict(action(), action_key='bad', action='调', rationale='Left')
    good = dict(action(), action_key='good', action='Obtain synthetic MRI', rationale='Synthetic clinical rationale')
    raw = decision_with_actions(bad, good, sequence_refs=['bad', 'good'])
    out = rec.submit(raw, last=True)
    assert len(out.actions) == 1 and out.sequence[0].action_ids == ['A1']
    assert [row.location for row in rec.isolated] == ['actions/0']


@pytest.mark.parametrize('text,expected', [
    ('复查脑部增强MRI', 'adequate'),
    ('Review the synthetic MRI', 'adequate'),
    ('调', 'degenerate'),
    ('Review', 'needs_review'),
    ('TBD', 'degenerate'),
    ('TBD。', 'degenerate'),
    ('Review.', 'needs_review'),
    ('1', 'degenerate'),
    ('继续观察', 'needs_review'),
    ('继续观察，', 'degenerate'),
    ('Review the MRI and.', 'degenerate'),
    ('The MRI changed. The MRI changed.', 'degenerate'),
    ('...', 'degenerate'),
    ('建议复查脑部增强MRI并比较既往影像。' * 12, 'degenerate'),
])
def test_content_adequacy_distinguishes_structure_degeneration_and_review(text, expected):
    from mdt_v10_multi.content import assess_content
    status, _ = assess_content(text)
    assert status == expected


@pytest.mark.parametrize('text', ['观察', '禁食', '停药', '转诊', '左侧'])
def test_reasonable_short_chinese_action_is_needs_review_not_degenerate(text):
    rec, _ = recovery()
    short = dict(action(), action_key='short', action=text, rationale='Synthetic clinical rationale')
    good = dict(action(), action_key='good', action='Obtain synthetic MRI', rationale='Synthetic clinical rationale')
    out = rec.submit(decision_with_actions(short, good), last=True)
    assert len(out.actions) == 1 and out.actions[0].action == 'Obtain synthetic MRI'
    isolated = next(row for row in rec.isolated if row.location == 'actions/0')
    assert 'NEEDS_REVIEW' in isolated.reason and 'DEGENERATE' not in isolated.reason


@pytest.mark.parametrize('reason', ['调', 'TBD。', '具体原因待定', 'N/A（待补）',
                                   '具体原因：待定', '原因: 待定', 'N/A - 待补'])
def test_degenerate_no_action_reason_cannot_be_silently_removed(reason):
    rec, _ = recovery()
    raw = {'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
           'actions': [], 'no_action_reason': reason}
    with pytest.raises(LocalError) as caught:
        rec.submit(raw, last=True)
    assert caught.value.problems[0].path == ('no_action_reason',)
    assert caught.value.problems[0].isolate is None


def test_repeated_action_content_is_degenerate_even_without_length_finish():
    rec, _ = recovery()
    bad = dict(action(), action='建议复查脑部增强MRI并比较既往影像。' * 12,
               rationale='Synthetic clinical rationale')
    good = dict(action(), action_key='good', action='Obtain synthetic MRI', rationale='Synthetic clinical rationale')
    out = rec.submit(decision_with_actions(bad, good), last=True)
    assert len(out.actions) == 1 and out.actions[0].action == 'Obtain synthetic MRI'
    assert 'repetition loop' in rec.isolated[0].reason


def test_single_character_current_status_is_not_a_valid_chair_candidate():
    rec, _ = recovery()
    with pytest.raises(LocalError) as caught:
        rec.submit({'current_status': [{'statement': '调', 'p_refs': ['P0001']}],
                    'actions': [], 'no_action_reason': 'No further synthetic action is justified.'}, last=True)
    assert caught.value.problems[0].path == ('current_status', 0, 'statement')
    assert caught.value.problems[0].isolate is None


@pytest.mark.parametrize('statement', ['继续观察。继续观察。', '观察；观察；观察'])
def test_short_repeated_current_status_is_rejected_as_a_repetition_loop(statement):
    rec, _ = recovery()
    with pytest.raises(LocalError) as caught:
        rec.submit({'current_status': [{'statement': statement, 'p_refs': ['P0001']}],
                    'actions': [], 'no_action_reason': 'No further synthetic action is justified.'}, last=True)
    assert caught.value.problems[0].path == ('current_status', 0, 'statement')
    assert 'repetition loop' in caught.value.problems[0].reason


@pytest.mark.parametrize('statement', ['继续观察，继续观察', '观察,观察,观察'])
def test_comma_separated_short_action_repetition_is_isolated(statement):
    rec, _ = recovery()
    bad = dict(action(), action_key='bad', action=statement, rationale='Synthetic clinical rationale')
    good = dict(action(), action_key='good', action='Obtain synthetic MRI', rationale='Synthetic clinical rationale')
    out = rec.submit(decision_with_actions(bad, good), last=True)
    assert [row.action for row in out.actions] == ['Obtain synthetic MRI']
    assert rec.isolated[0].location == 'actions/0' and 'repetition loop' in rec.isolated[0].reason


def test_two_sequence_rows_and_mixed_gap_keep_valid_siblings_during_isolation():
    rec, _ = recovery()
    bad = dict(action(), action_key='bad', action='调', rationale='左')
    good = dict(action(), action_key='good', action='Obtain synthetic MRI', rationale='Synthetic clinical rationale')
    raw = decision_with_actions(bad, good, sequence_refs=['bad'])
    raw['sequence'].append({'statement': 'Retain the valid sibling sequence', 'p_refs': ['P0001'],
                            'action_refs': ['bad', 'good']})
    raw['decision_gaps'] = [{'missing_information': 'Synthetic missing report details',
                             'why_it_matters': 'It changes the synthetic decision branch',
                             'how_to_obtain': 'Retrieve the complete synthetic report',
                             'responsible_specialty': 'Imaging',
                             'decision_branch': 'Review the retained action after retrieval',
                             'action_refs': ['bad', 'good']}]
    out = rec.submit(raw, last=True)
    assert [row.action for row in out.actions] == ['Obtain synthetic MRI']
    assert len(out.sequence) == 1 and out.sequence[0].action_ids == ['A1']
    assert len(out.decision_gaps) == 1 and out.decision_gaps[0].action_ids == ['A1']
    assert {row.location for row in rec.isolated} == {'actions/0', 'sequence/0'}


@pytest.mark.parametrize('specialty,valid', [('放', False), ('Imaging', True), ('放疗及分子病理', True)])
def test_decision_gap_responsible_specialty_rejects_degeneration_without_rejecting_role_names(specialty, valid):
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic current status', 'p_refs': ['P0001']}],
        'actions': [], 'no_action_reason': 'No further synthetic action is justified by the frozen record.',
        'decision_gaps': [{'missing_information': 'Synthetic missing report details',
                           'why_it_matters': 'It changes the synthetic decision branch',
                           'how_to_obtain': 'Retrieve the complete synthetic report',
                           'responsible_specialty': specialty,
                           'decision_branch': 'Review the retained decision after retrieval'}]})
    if valid:
        validate_draft_structure(draft)
    else:
        with pytest.raises(OutputValidationError, match='decision_gaps/0/responsible_specialty'):
            validate_draft_structure(draft)


def test_no_effect_disposition_is_explicit_and_covers_an_independent_opinion():
    from mdt_v10_multi.content import chair_task_adequacy
    run = source_run()
    raw = {'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
           'actions': [], 'no_action_reason': 'No further synthetic action is justified by the frozen record.'}
    draft = MDTDraft.model_validate(raw)
    assert chair_task_adequacy(draft, [run])['missing_independent_specialties'] == ['imaging']
    draft = MDTDraft.model_validate({**raw, 'specialist_dispositions': [
        {'target': 'specialists/imaging/assessment/0', 'disposition': 'no_effect',
         'statement': '该意见不改变当前合成病例的既有决策分支。', 'p_refs': ['P0001']}]})
    adequacy = chair_task_adequacy(draft, [run])
    assert adequacy['specialist_integration_complete'] and adequacy['content_adequate']
    rec, view = recovery()
    target = view[0]['opinion']['assessment'][0]['source_id']
    wire = dict(raw, specialist_dispositions=[{'target': target, 'disposition': 'no_effect',
                                               'statement': '该意见不影响当前合成决策。', 'p_refs': ['P0001']}])
    assert rec.submit(wire, last=True).specialist_dispositions[0].disposition == 'no_effect'


def test_verbatim_timeline_is_checked_as_patient_text_even_if_the_report_repeats_labels():
    from mdt_v10_multi.content import chair_task_adequacy, stage_content_problems
    from mdt_v10_multi.validation import validate_refs

    statement = 'Original specimen E1234. Marker one is reported. Marker one is reported.'
    patient = {'P0001': statement}
    draft = MDTDraft.model_validate({'current_status': [{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
                                   'no_action_reason': 'The record gives no reason to change care.',
                                   'timeline': [{'statement': statement, 'p_refs': ['P0001']}]})
    validate_refs(draft, set(patient), set(), patient_text=patient)
    validate_draft_structure(draft, patient_text=patient)
    assert chair_task_adequacy(draft, [], patient_text=patient)['content_adequate']

    edit = {'timeline': [{'replacement': draft.timeline[0].model_dump(),
                          'reason': 'Preserve the complete report with the corrected timing.'}]}
    assert not stage_content_problems(edit, 'revise', patient_text=patient)
    edit['timeline'][0]['replacement']['statement'] += ' Added text.'
    assert {problem.path for problem in stage_content_problems(edit, 'revise', patient_text=patient)} == {
        ('timeline', 0, 'replacement', 'statement')}
    for change in ({'statement': statement + ' Added text.'}, {'p_refs': ['P9999']}):
        invalid = draft.model_copy(update={'timeline': [draft.timeline[0].model_copy(update=change)]})
        with pytest.raises(LocalError, match='timeline/0/statement.*repetition loop'):
            validate_draft_structure(invalid, patient_text=patient)
        with pytest.raises(OutputValidationError, match='outside the visible source view'):
            validate_refs(invalid, set(patient), set(), patient_text=patient)


def test_only_completed_independent_judgments_require_chair_dispositions():
    from mdt_v10_multi.decision import independent_judgment_targets

    observation = source_run()
    observation.opinion.assessment = []
    limitation = source_run()
    limitation.opinion.assessment = []
    limitation.opinion.patient_findings = []
    limitation.opinion.limitations = ['Synthetic limitation without an independent recommendation']
    not_applicable = source_run()
    not_applicable.opinion = ImagingAssessment.model_validate({
        'role': 'imaging', 'execution_status': 'not_applicable',
        'limitations': ['Synthetic authorized not-applicable reason'], 'specialty_details': {}})
    not_applicable.record.execution_status = 'not_applicable'
    judgment = source_run()
    assert independent_judgment_targets([observation, limitation, not_applicable]) == {}
    assert set(independent_judgment_targets([judgment])) == {'imaging'}
    raw = {'current_status': [{'statement': 'Synthetic current status', 'p_refs': ['P0001']}],
           'actions': [], 'no_action_reason': 'No further synthetic action is justified.'}
    from mdt_v10_multi.content import chair_task_adequacy
    assert not chair_task_adequacy(MDTDraft.model_validate(raw), [])['specialist_integration_complete']


def test_short_source_adoptions_survive_hydration_and_production_disposition_validation():
    from mdt_v10_multi.decision import validate_dispositions

    run = source_run()
    run.opinion.assessment[0].statement = '病情稳定'
    run.opinion.patient_findings[0].statement = '好转'
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    payload = {'patient_spans': [{'id': 'P0001'}], 'evidence': [], 'upstream_opinions': view}
    rec = CandidateRecovery('orchestrator', ChairDraft, refs, payload)

    def production_validate(draft):
        validate_dispositions(draft, [run])
        return draft

    rec.validate = production_validate
    target = view[0]['opinion']['assessment'][0]['source_id']
    finding = view[0]['opinion']['patient_findings'][0]['source_id']
    out = rec.submit({'current_status': [{'source_ref': target}], 'timeline': [{'source_ref': finding}],
                      'actions': [], 'no_action_reason': '当前合成记录不需要新增行动。',
                      'specialist_dispositions': [{'target': target, 'disposition': 'adopt',
                                                   'statement': '采纳该影像判断作为当前状态依据。', 'p_refs': ['P0001']}]},
                     last=True)
    assert out.current_status[0].statement == '病情稳定' and out.timeline[0].statement == '好转'
    assert not rec.isolated


def test_production_disposition_coverage_uses_one_section_repair_without_internal_paths():
    from mdt_v10_multi.decision import validate_dispositions

    rec, view = recovery()
    run = source_run()

    def production_validate(draft):
        validate_dispositions(draft, [run])
        return draft

    rec.validate = production_validate
    raw = {'current_status': [{'statement': 'Synthetic current status', 'p_refs': ['P0001']}],
           'actions': [], 'no_action_reason': 'No further synthetic action is justified.'}
    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    assert [problem.path for problem in caught.value.problems] == [('specialist_dispositions',)]
    assert 'specialists/' not in str(caught.value)
    target = view[0]['opinion']['assessment'][0]['source_id']
    patch = {'edit_1': [{'target': target, 'disposition': 'no_effect',
                         'statement': '该意见不改变当前合成病例的决策分支。', 'p_refs': ['P0001']}]}
    out = rec.submit(patch, repair=rec.repair, last=True)
    assert out.specialist_dispositions[0].disposition == 'no_effect'


def test_production_disposition_coverage_ignores_observations_limitations_and_not_applicable():
    from mdt_v10_multi.decision import validate_dispositions

    observation = source_run()
    observation.opinion.assessment = []
    limitation = source_run()
    limitation.opinion.assessment = []
    limitation.opinion.patient_findings = []
    limitation.opinion.limitations = ['Synthetic limitation without an independent recommendation']
    not_applicable = source_run()
    not_applicable.opinion = ImagingAssessment.model_validate({
        'role': 'imaging', 'execution_status': 'not_applicable',
        'limitations': ['Synthetic authorized not-applicable reason'], 'specialty_details': {}})
    not_applicable.record.execution_status = 'not_applicable'
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic current status', 'p_refs': ['P0001']}],
        'actions': [], 'no_action_reason': 'No further synthetic action is justified.'})
    validate_dispositions(draft, [observation, limitation, not_applicable])
