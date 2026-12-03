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
