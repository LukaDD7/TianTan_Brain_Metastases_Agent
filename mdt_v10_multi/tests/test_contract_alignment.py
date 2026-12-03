"""Minimal wire-versus-runtime counterexamples found in the stability audit."""
import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import AuditorOutput, ChairDraft, MDTDraft, OncologyAssessment
from mdt_v10_multi.recovery import CandidateRecovery, LocalError


def payload():
    return {'patient_spans': [{'id': 'P0001'}], 'evidence': [{'id': 'E0001'}]}


def test_assessment_wire_schema_requires_structured_p_or_e_source():
    rec = CandidateRecovery('orchestrator', ChairDraft, LocalReferences(), payload())
    schema = rec.contract.schema.model_json_schema()
    validator = Draft202012Validator(schema)
    def candidate(status):
        return {'current_status': [status], 'actions': [], 'no_action_reason': 'Synthetic no-action reason'}
    assert validator.is_valid(candidate({'statement': 'Synthetic', 'p_refs': ['P0001']}))
    assert not validator.is_valid(candidate({'statement': 'Synthetic', 'e_refs': ['E0001']}))
    assert not validator.is_valid(candidate({'statement': 'Synthetic', 'p_refs': [], 'e_refs': []}))
    assert not validator.is_valid(candidate({'statement': 'Synthetic'}))


@pytest.mark.parametrize('episode', [
    {'p_refs': ['P0001']},
    {'p_refs': ['P0001'], 'treatment_line': '  '},
    {'p_refs': ['P0001'], 'stop_reason': None, 'administration_dates_as_reported': ['']},
])
def test_treatment_episode_wire_schema_rejects_reference_only_or_blank_content(episode):
    rec = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(), payload())
    schema = rec.contract.schema.model_json_schema()
    validator = Draft202012Validator(schema)
    def candidate(item):
        return {'applicability': 'applicable', 'specialty_details': {'episodes': [item]}}
    assert not validator.is_valid(candidate(episode))
    assert validator.is_valid(candidate({'p_refs': ['P0001'], 'treatment_line': 'Synthetic line'}))
    assert validator.is_valid(candidate({'p_refs': ['P0001'], 'components': [{'name': 'Synthetic drug'}]}))


def test_reference_only_episode_gets_one_item_repair_and_preserves_valid_assessment():
    rec = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(), payload())
    raw = {'applicability': 'applicable',
           'assessment': [{'statement': 'Preserve valid synthetic assessment', 'p_refs': ['P0001']}],
           'specialty_details': {'episodes': [{'p_refs': ['P0001']}]}}
    with pytest.raises(LocalError):
        rec.submit(raw)
    assert [problem.path for problem in rec.repair.issues] == [('specialty_details', 'episodes', 0)]
    out = rec.submit({'edit_1': {'treatment_line': 'Synthetic first line', 'p_refs': ['P0001']}},
                     repair=rec.repair, last=True)
    assert out.assessment[0].statement == 'Preserve valid synthetic assessment'
    assert out.specialty_details.episodes[0].treatment_line == 'Synthetic first line'
    assert rec.submitted == raw


def test_auditor_action_vocabulary_is_the_eligible_set_not_all_actions():
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic', 'p_refs': ['P0001']}],
        'actions': [
            {'action_id': 'A1', 'action': 'First', 'rationale': 'Synthetic clinical rationale', 'kind': 'testing',
             'intent': 'consider', 'p_refs': ['P0001']},
            {'action_id': 'A2', 'action': 'Second', 'rationale': 'Synthetic clinical rationale', 'kind': 'testing',
             'intent': 'consider', 'p_refs': ['P0001']},
        ],
    })
    refs = LocalReferences(draft=draft)
    view = refs.draft_view(draft)
    rec = CandidateRecovery('evidence_auditor', AuditorOutput, refs,
                            {**payload(), 'draft': view, 'eligible_pharmacy_action_ids': ['A2']})
    assert rec.contract.schema.model_validate({'findings': [], 'confirmed_pharmacy_actions': ['A2']})
    with pytest.raises(ValidationError):
        rec.contract.schema.model_validate({'findings': [], 'confirmed_pharmacy_actions': ['A1']})
