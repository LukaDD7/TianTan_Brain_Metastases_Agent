"""Offline Chair semantic-schema and canonical-assembly invariants."""
from copy import deepcopy

import pytest
from pydantic import ValidationError

from mdt_v10_multi.chair_assembly import (
    assemble_chair_draft,
    dependency_isolation_closure,
    isolate_actions,
)
from mdt_v10_multi.chair_schema import ChairAction, ChairSynthesis
from mdt_v10_multi.models import MDTDraft, RadiationAssessment, RoleExecutionRecord, SpecialistRun
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.projection import project_chair_context
from mdt_v10_multi.safety import validate_draft_structure


def payload():
    return {
        "independent_judgments": [
            {"judgment_key": "imaging_judgment", "source_ref": "S002", "role": "imaging"},
            {"judgment_key": "radiation_judgment", "source_ref": "S004", "role": "radiation"},
        ],
        "upstream_opinions": [
            {
                "role": "imaging",
                "execution_status": "completed",
                "source_id": "S001",
                "opinion": {
                    "assessment": [{
                        "source_id": "S002",
                        "statement": "Synthetic imaging assessment",
                        "p_refs": ["P0001", "P0002"],
                        "e_refs": ["E0001"],
                    }],
                    "proposed_actions": [],
                    "specialty_details": {},
                },
            },
            {
                "role": "radiation",
                "execution_status": "completed",
                "source_id": "S003",
                "opinion": {
                    "assessment": [{
                        "source_id": "S004",
                        "statement": "Synthetic radiation assessment",
                        "p_refs": ["P0002", "P0003"],
                        "e_refs": ["E0001", "E0002"],
                    }],
                    "proposed_actions": [{
                        "source_id": "S005",
                        "action": "Review the synthetic plan",
                        "rationale": "Synthetic rationale",
                        "kind": "radiation",
                        "intent": "consider",
                        "p_refs": ["P0003"],
                        "e_refs": ["E0002"],
                        "parameters": [{
                            "source_id": "S006",
                            "name": "Synthetic dose",
                            "value": "30",
                            "unit": "Gy",
                            "e_refs": ["E0002"],
                            "conditions": ["Synthetic condition"],
                        }],
                    }],
                    "specialty_details": {},
                },
            },
        ],
    }


def synthesis():
    return {
        "overall_assessment": {"statement": None, "basis_refs": ["S002"]},
        "specialist_dispositions": [
            {
                "judgment_key": "imaging_judgment",
                "disposition": "adopt",
                "rationale": "Adopt the sourced synthetic imaging judgment",
                "difference": "The synthetic modalities differ on timing",
                "related_judgment_keys": ["radiation_judgment"],
            },
            {
                "judgment_key": "radiation_judgment",
                "disposition": "correct",
                "rationale": "Use the explicitly supported synthetic correction",
                "basis_refs": ["S005"],
            },
        ],
        "actions": [
            {
                "action_key": "collect",
                "action": "Collect the synthetic source record",
                "rationale": "The record is needed for the synthetic decision",
                "kind": "testing",
                "intent": "consider",
                "priority": "preferred",
                "basis_refs": ["S002"],
            },
            {
                "action_key": "review",
                "action": "Review the synthetic treatment plan",
                "rationale": "Review follows collection of the source record",
                "kind": "radiation",
                "intent": "conditional",
                "priority": "alternative",
                "basis_refs": ["S005"],
                "depends_on": ["collect"],
                "coordination": "Review after the source record is available",
                "components": [{"name": "SyntheticIngredient", "route": "oral"}],
                "procedure": {"name": "Synthetic procedure", "pharmacy_risk": "invasive"},
                "pharmacy_conditions": ["Check the synthetic medication condition"],
                "parameters": [{
                    "name": "Synthetic dose",
                    "value": "30",
                    "unit": "Gy",
                    "conditions": ["Use only for the synthetic fixture"],
                    "basis_refs": ["S006"],
                }],
                "pharmacy_change": "New synthetic procedural safety condition",
            },
        ],
        "unresolved_issues": [{
            "missing_information": "The synthetic comparison is missing",
            "why_it_matters": "It determines the synthetic review branch",
            "how_to_obtain": "Retrieve the synthetic comparison",
            "responsible_specialty": "Imaging",
            "decision_branch": "Review after retrieving the comparison",
            "action_keys": ["review"],
        }],
        "no_action_reason": None,
    }


def test_normal_assembly_binds_sources_identity_coordination_and_provenance():
    original_payload = payload()
    original_synthesis = synthesis()
    submitted_payload = deepcopy(original_payload)
    submitted_synthesis = deepcopy(original_synthesis)

    result = assemble_chair_draft(submitted_synthesis, submitted_payload)

    assert isinstance(result.draft, MDTDraft)
    validate_draft_structure(result.draft)
    assert result.action_mapping == {"collect": "A1", "review": "A2"}
    assert result.draft.current_status[0].statement == "Synthetic imaging assessment"
    assert result.draft.current_status[0].p_refs == ["P0001", "P0002"]
    assert result.draft.current_status[0].e_refs == ["E0001"]
    assert result.draft.timeline == [] and result.draft.uncertainties == []
    assert [action.action_id for action in result.draft.actions] == ["A1", "A2"]
    review = result.draft.actions[1]
    assert review.p_refs == ["P0003"] and review.e_refs == ["E0002"]
    assert review.components[0].name == "SyntheticIngredient"
    assert review.procedure == "Synthetic procedure"
    assert review.pharmacy_procedure == "invasive"
    assert review.parameters[0].e_refs == ["E0002"]
    assert review.pharmacy_change == "New synthetic procedural safety condition"
    assert result.draft.sequence[0].statement == "Review after the source record is available"
    assert result.draft.sequence[0].action_ids == ["A2", "A1"]
    assert result.draft.sequence[0].p_refs == ["P0003", "P0001", "P0002"]
    assert result.draft.decision_gaps[0].action_ids == ["A2"]
    assert result.draft.specialist_dispositions[0].target == "specialists/imaging/assessment/0"
    assert result.draft.specialist_dispositions[1].target == "specialists/radiation/assessment/0"
    assert result.draft.specialist_differences[0].roles == ["imaging", "radiation"]
    assert result.provenance["current_status/0"] == "inherited"
    assert result.provenance["specialist_dispositions/0"] == "unresolved"
    assert result.provenance["specialist_dispositions/1"] == "unresolved"
    assert result.provenance["actions/0"] == "unresolved"
    assert result.provenance["specialist_differences/0"] == "unresolved"
    assert submitted_payload == original_payload
    assert submitted_synthesis == original_synthesis


def test_timeline_is_inherited_with_temporal_fields_and_merged_exact_duplicates():
    source = payload()
    finding = {
        'statement': 'Synthetic imaging comparison',
        'observation_date': '2031-04-02',
        'date_precision': 'day',
        'comparison_target': 'Synthetic prior MRI',
        'anatomical_compartment': 'brain',
        'certainty': 'observed',
    }
    source['upstream_opinions'][0]['opinion']['patient_findings'] = [{
        **finding, 'source_id': 'S010', 'p_refs': ['P0001'],
    }]
    source['upstream_opinions'][1]['opinion']['patient_findings'] = [{
        **finding, 'source_id': 'S011', 'p_refs': ['P0002'],
    }]

    result = assemble_chair_draft(synthesis(), source)

    assert len(result.draft.timeline) == 1
    retained = result.draft.timeline[0]
    assert retained.observation_date == '2031-04-02'
    assert retained.date_precision == 'day'
    assert retained.comparison_target == 'Synthetic prior MRI'
    assert retained.anatomical_compartment == 'brain'
    assert retained.certainty == 'observed'
    assert retained.p_refs == ['P0001', 'P0002']
    assert result.provenance['timeline/0'] == 'inherited'
    validate_draft_structure(result.draft)


def test_multiple_judgment_basis_is_an_ordered_union_and_new_overall_is_unresolved():
    raw = synthesis()
    raw["overall_assessment"] = {
        "statement": "New synthetic cross-specialty assessment",
        "basis_refs": ["S004", "S002", "S004"],
    }
    raw["actions"] = []
    raw["unresolved_issues"] = []
    raw["no_action_reason"] = "No action is justified in this synthetic branch"

    result = assemble_chair_draft(raw, payload())

    status = result.draft.current_status[0]
    assert status.statement == "New synthetic cross-specialty assessment"
    assert status.p_refs == ["P0002", "P0003", "P0001"]
    assert status.e_refs == ["E0001", "E0002"]
    assert result.provenance["current_status/0"] == "unresolved"
    assert result.draft.no_action_reason == raw["no_action_reason"]


@pytest.mark.parametrize("section,reference", [
    ("overall_assessment", "S999"),
    ("actions", "S999"),
    ("specialist_dispositions", "S999"),
])
def test_unknown_s_reference_is_rejected(section, reference):
    raw = synthesis()
    if section == "overall_assessment":
        raw[section]["basis_refs"] = [reference]
    elif section == "actions":
        raw[section][0]["basis_refs"] = [reference]
    else:
        raw[section][0]["basis_refs"] = [reference]
    with pytest.raises(ValueError, match="unknown S reference"):
        assemble_chair_draft(raw, payload())


def test_unknown_judgment_and_action_references_are_rejected():
    raw = synthesis()
    raw["specialist_dispositions"][0]["judgment_key"] = "stale_judgment"
    with pytest.raises(ValueError, match="unknown judgment_key"):
        assemble_chair_draft(raw, payload())
    raw = synthesis()
    raw["specialist_dispositions"][0]["related_judgment_keys"] = ["stale_judgment"]
    with pytest.raises(ValueError, match="unknown related judgment_key"):
        assemble_chair_draft(raw, payload())
    raw = synthesis()
    raw["unresolved_issues"][0]["action_keys"] = ["stale_action"]
    with pytest.raises(ValueError, match="unknown action_key"):
        assemble_chair_draft(raw, payload())


def test_correct_uses_only_explicit_basis_while_plain_adoption_inherits_target():
    raw = synthesis()
    result = assemble_chair_draft(raw, payload())
    corrected = result.draft.specialist_dispositions[1]
    assert corrected.p_refs == ["P0003"] and corrected.e_refs == ["E0002"]

    raw["specialist_dispositions"][1] = {
        "judgment_key": "radiation_judgment",
        "disposition": "conditional",
        "rationale": "Conditionally inherit the target and add explicit support",
        "basis_refs": ["S005"],
    }
    conditional = assemble_chair_draft(raw, payload()).draft.specialist_dispositions[1]
    assert conditional.p_refs == ["P0002", "P0003"]
    assert conditional.e_refs == ["E0001", "E0002"]

    with pytest.raises(ValidationError, match="correct requires"):
        ChairSynthesis.model_validate({
            **synthesis(),
            "specialist_dispositions": [{
                "judgment_key": "radiation_judgment",
                "disposition": "correct",
                "rationale": "A correction without its required basis",
            }],
        })


@pytest.mark.parametrize("depends_on,error", [
    (["missing"], "unknown action_key"),
    (["collect", "collect"], "duplicate dependency"),
    (["collect"], "self dependency"),
])
def test_invalid_dag_edges_are_rejected(depends_on, error):
    raw = synthesis()
    raw["actions"] = [raw["actions"][0]]
    raw["actions"][0]["depends_on"] = depends_on
    raw["actions"][0]["coordination"] = "Synthetic coordination"
    raw["unresolved_issues"] = []
    with pytest.raises(ValueError, match=error):
        assemble_chair_draft(raw, payload())


def test_dependency_cycle_is_rejected():
    raw = synthesis()
    raw["actions"][0].update(depends_on=["review"], coordination="Synthetic cycle")
    with pytest.raises(ValueError, match="cycle"):
        assemble_chair_draft(raw, payload())


def test_dependency_requires_coordination():
    raw = synthesis()
    raw["actions"][1]["coordination"] = None
    with pytest.raises(ValidationError, match="depends_on requires coordination"):
        ChairSynthesis.model_validate(raw)


def test_dependency_isolation_closure_keeps_independent_siblings_and_never_implies_no_action():
    raw = synthesis()
    third = {
        "action_key": "downstream",
        "action": "Perform the downstream synthetic review",
        "rationale": "This depends on the synthetic review",
        "kind": "followup",
        "intent": "conditional",
        "basis_refs": ["S002"],
        "depends_on": ["review"],
        "coordination": "After the synthetic review",
    }
    sibling = {
        "action_key": "sibling",
        "action": "Preserve the independent synthetic sibling",
        "rationale": "This sibling has no rejected dependency",
        "kind": "supportive",
        "intent": "consider",
        "basis_refs": ["S002"],
    }
    raw["actions"].extend([third, sibling])
    actions = [ChairAction.model_validate(row) for row in raw["actions"]]

    closure = dependency_isolation_closure(actions, {"collect"})
    assert closure == {"collect", "review", "downstream"}
    retained = isolate_actions(actions, {"collect"})
    assert [action.action_key for action in retained] == ["sibling"]
    assert retained[0] == ChairAction.model_validate(sibling)

    with pytest.raises(ValueError, match="explicit Chair decision"):
        isolate_actions(actions, {"collect", "sibling"})
    with pytest.raises(ValidationError):
        ChairSynthesis.model_validate({**raw, "actions": [], "no_action_reason": None})


def test_non_target_action_and_inputs_survive_isolation_unchanged():
    actions = [ChairAction.model_validate(row) for row in synthesis()["actions"]]
    original = deepcopy(actions)
    retained = isolate_actions(actions, {"review"})
    assert retained == [original[0]]
    assert actions == original


def test_difference_requires_distinct_completed_roles():
    raw = synthesis()
    raw["specialist_dispositions"][0]["related_judgment_keys"] = ["imaging_judgment"]
    with pytest.raises(ValueError, match="distinct completed roles"):
        assemble_chair_draft(raw, payload())

    incomplete = payload()
    incomplete["upstream_opinions"][1]["execution_status"] = "failed"
    with pytest.raises(ValueError, match="completed roles"):
        assemble_chair_draft(synthesis(), incomplete)


def test_exact_adoption_requires_one_source_and_overall_and_actions_require_patient_support():
    raw = synthesis()
    raw["overall_assessment"]["basis_refs"] = ["S002", "S004"]
    with pytest.raises(ValidationError, match="exact adoption"):
        ChairSynthesis.model_validate(raw)

    no_patient = payload()
    for row in no_patient["upstream_opinions"]:
        for assessment in row["opinion"]["assessment"]:
            assessment["p_refs"] = []
        for action in row["opinion"]["proposed_actions"]:
            action["p_refs"] = []
    with pytest.raises(ValueError, match="at least one P"):
        assemble_chair_draft(synthesis(), no_patient)


@pytest.mark.parametrize("field", [
    "p_refs", "e_refs", "action_id", "pharmacy_match", "pharmacy_review_status",
])
def test_action_forbids_legacy_execution_and_source_fields(field):
    raw = synthesis()["actions"][0]
    raw[field] = None if field in {"action_id", "pharmacy_match"} else []
    with pytest.raises(ValidationError):
        ChairAction.model_validate(raw)


@pytest.mark.parametrize("field", ["timeline", "sequence", "uncertainties"])
def test_synthesis_forbids_legacy_parallel_ledgers(field):
    with pytest.raises(ValidationError):
        ChairSynthesis.model_validate({**synthesis(), field: []})


def test_parameter_forbids_direct_external_references():
    raw = synthesis()
    raw["actions"][1]["parameters"][0]["e_refs"] = ["E0002"]
    with pytest.raises(ValidationError):
        ChairSynthesis.model_validate(raw)


def test_new_schema_has_exact_top_level_fields():
    assert set(ChairSynthesis.model_fields) == {
        "overall_assessment", "specialist_dispositions", "actions", "unresolved_issues", "no_action_reason",
    }


def test_parameter_uses_only_its_own_basis_and_whole_opinion_is_not_atomic_basis():
    raw = synthesis()
    raw["actions"][1]["basis_refs"] = ["S002"]
    raw["actions"][1]["parameters"][0]["basis_refs"] = ["S006"]
    result = assemble_chair_draft(raw, payload())
    assert result.draft.actions[1].e_refs == ["E0001"]
    assert result.draft.actions[1].parameters[0].e_refs == ["E0002"]

    raw = synthesis()
    raw["actions"][1]["parameters"][0]["basis_refs"] = ["S005"]
    with pytest.raises(ValueError, match="parameter-level S basis"):
        assemble_chair_draft(raw, payload())

    raw = synthesis()
    raw["actions"][0]["basis_refs"] = ["S001"]
    with pytest.raises(ValueError, match="whole specialist opinion"):
        assemble_chair_draft(raw, payload())


def test_every_independent_judgment_requires_exactly_one_disposition():
    raw = synthesis()
    raw["specialist_dispositions"] = []
    with pytest.raises(ValueError, match="missing dispositions"):
        assemble_chair_draft(raw, payload())


def test_real_reference_view_exposes_parameter_level_basis_for_assembly():
    opinion = RadiationAssessment.model_validate({
        'role': 'radiation', 'execution_status': 'completed',
        'assessment': [{'statement': 'Synthetic radiation judgment', 'p_refs': ['P0001']}],
        'specialty_details': {'plans': [{
            'technique': 'Synthetic SRS', 'target': 'Synthetic lesion', 'p_refs': ['P0001'],
            'total_dose': {'name': 'Total dose', 'value': '30', 'unit': 'Gy',
                           'e_refs': ['E0001'], 'conditions': ['Synthetic condition']},
        }]},
    })
    run = SpecialistRun(record=RoleExecutionRecord(
        role='radiation', stage='radiation', execution_status='completed',
        elapsed_seconds=0, candidate_integrity='full'), opinion=opinion)
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    parameter = view[0]['opinion']['specialty_details']['plans'][0]['total_dose']
    assert parameter['source_id'] in refs.by_id
    projected = project_chair_context({
        'patient_spans': [{'id': 'P0001'}], 'evidence': [{'id': 'E0001'}],
        'upstream_opinions': view,
    })['context']
    judgments = projected['independent_judgments']
    candidate = {
        'overall_assessment': {'statement': 'Synthetic overall assessment',
                               'basis_refs': [judgments[0]['source_ref']]},
        'specialist_dispositions': [
            {'judgment_key': row['judgment_key'], 'disposition': 'adopt',
             'rationale': 'Adopt this synthetic independent judgment'}
            for row in judgments
        ],
        'actions': [{
            'action_key': 'review', 'action': 'Review the synthetic radiation plan',
            'rationale': 'Synthetic clinical rationale', 'kind': 'radiation', 'intent': 'conditional',
            'basis_refs': [judgments[0]['source_ref']],
            'parameters': [{'name': 'Total dose', 'value': '30', 'unit': 'Gy',
                            'conditions': ['Synthetic condition'], 'basis_refs': [parameter['source_id']]}],
        }],
        'unresolved_issues': [], 'no_action_reason': None,
    }
    result = assemble_chair_draft(candidate, projected)
    assert result.draft.actions[0].parameters[0].e_refs == ['E0001']
