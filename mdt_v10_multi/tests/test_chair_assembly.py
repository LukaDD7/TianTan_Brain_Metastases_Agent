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
from mdt_v10_multi.decision import validate_dispositions
from mdt_v10_multi.models import MDTDraft, RadiationAssessment, RoleExecutionRecord, SpecialistRun
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.projection import project_chair_context
from mdt_v10_multi.safety import validate_draft_structure


def payload():
    return {
        "independent_judgments": [
            {"judgment_key": "imaging_judgment", "source_ref": "S002", "role": "imaging"},
            {"judgment_key": "radiation_judgment", "source_ref": "S004", "role": "radiation"},
            {"judgment_key": "radiation_proposal", "source_ref": "S005", "role": "radiation"},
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
        "overall_assessment": {"statement": "The team should review the synthetic imaging and treatment history."},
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
                "rationale": "The proposed treatment needs confirmation of the synthetic history",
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
            },
            {
                "action_key": "review",
                "adopt_judgment_key": "radiation_proposal",
                "dependency": {"after": ["collect"], "condition": "Review after the source record is available"},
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
    overview = result.draft.current_status[0]
    assert overview.statement == original_synthesis["overall_assessment"]["statement"]
    assert overview.p_refs == overview.e_refs == []
    assert overview.source_status == "unresolved"
    assert result.draft.timeline == [] and result.draft.uncertainties == []
    assert [action.action_id for action in result.draft.actions] == ["A1", "A2"]
    review = result.draft.actions[1]
    proposal = original_payload["upstream_opinions"][1]["opinion"]["proposed_actions"][0]
    assert (review.action, review.rationale, review.kind, review.intent) == (
        proposal["action"], proposal["rationale"], proposal["kind"], proposal["intent"],
    )
    assert review.p_refs == proposal["p_refs"]
    assert review.e_refs == proposal["e_refs"]
    assert review.parameters[0].model_dump() == {
        key: value for key, value in proposal["parameters"][0].items() if key != "source_id"
    }
    assert review.source_status is None
    assert result.adopted_from == {"A2": "specialists/radiation/proposed_actions/0"}
    assert result.draft.sequence[0].statement == "Review after the source record is available"
    assert result.draft.sequence[0].action_ids == ["A2", "A1"]
    assert result.draft.sequence[0].directed
    assert result.draft.sequence[0].p_refs == result.draft.sequence[0].e_refs == []
    assert result.draft.decision_gaps[0].action_ids == ["A2"]
    assert result.draft.specialist_dispositions[0].target == "specialists/imaging/assessment/0"
    assert result.draft.specialist_dispositions[1].target == "specialists/radiation/assessment/0"
    assert result.draft.specialist_differences[0].roles == ["imaging", "radiation"]
    assert result.provenance["current_status/0"] == "unresolved"
    assert result.provenance["specialist_dispositions/0"] == "unresolved"
    assert result.provenance["specialist_dispositions/1"] == "unresolved"
    assert result.provenance["actions/0"] == "unresolved"
    assert result.provenance["actions/1"] == "inherited"
    assert result.provenance["sequence/0"] == "unresolved"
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


def test_new_cross_specialty_assessment_does_not_infer_references():
    raw = synthesis()
    raw["overall_assessment"] = {
        "statement": "New synthetic cross-specialty assessment",
    }
    raw["actions"] = []
    raw["unresolved_issues"] = []
    raw["no_action_reason"] = "No action is justified in this synthetic branch"

    result = assemble_chair_draft(raw, payload())

    status = result.draft.current_status[0]
    assert status.statement == "New synthetic cross-specialty assessment"
    assert status.p_refs == status.e_refs == []
    assert status.source_status == "unresolved"
    assert result.provenance["current_status/0"] == "unresolved"
    assert result.draft.no_action_reason == raw["no_action_reason"]


def test_adoption_blocks_unknown_upstream_source_in_frozen_registry():
    source = payload()
    source["independent_judgments"][2]["source_ref"] = "S999"
    with pytest.raises(ValueError, match="unknown S reference"):
        assemble_chair_draft(synthesis(), source)


@pytest.mark.parametrize("reference", ["radiation_judgment", "stale_judgment"])
def test_adoption_rejects_an_assessment_or_stale_key(reference):
    raw = synthesis()
    raw["actions"][1]["adopt_judgment_key"] = reference
    with pytest.raises(ValueError, match="unknown adoptable judgment_key"):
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


@pytest.mark.parametrize("disposition", ["adopt", "conditional", "correct", "decline", "no_effect"])
def test_authored_disposition_rationale_has_no_automatic_evidence_inheritance(disposition):
    raw = synthesis()
    raw["specialist_dispositions"][1]["disposition"] = disposition
    result = assemble_chair_draft(raw, payload())
    row = result.draft.specialist_dispositions[1]
    assert row.disposition == disposition
    assert row.target == "specialists/radiation/assessment/0"
    assert row.p_refs == row.e_refs == []
    assert row.source_status == "unresolved"


@pytest.mark.parametrize("depends_on,error", [
    (["missing"], "unknown action_key"),
    (["collect", "collect"], "duplicate dependency"),
    (["collect"], "self dependency"),
])
def test_invalid_dag_edges_are_rejected(depends_on, error):
    raw = synthesis()
    raw["actions"] = [raw["actions"][0]]
    raw["actions"][0]["dependency"] = {"after": depends_on}
    raw["unresolved_issues"] = []
    with pytest.raises(ValueError, match=error):
        assemble_chair_draft(raw, payload())


def test_dependency_cycle_is_rejected():
    raw = synthesis()
    raw["actions"][0]["dependency"] = {"after": ["review"]}
    with pytest.raises(ValueError, match="cycle"):
        assemble_chair_draft(raw, payload())


def test_dependency_retains_link_and_adopted_conditions_without_repeated_prose():
    raw = synthesis()
    raw["actions"][1]["dependency"] = {"after": ["collect"]}
    binding = payload()
    source = binding["upstream_opinions"][1]["opinion"]["proposed_actions"][0]
    source["prerequisites"] = ["Verify the original synthetic record before choosing treatment."]
    raw["actions"][1]["dependency"]["p_refs"] = ["P0001"]
    draft = assemble_chair_draft(raw, binding).draft
    assert draft.actions[1].prerequisites == source["prerequisites"]
    assert draft.actions[1].rationale == source["rationale"]
    assert draft.sequence[0].action_ids == ["A2", "A1"]
    assert draft.sequence[0].statement == "依据前置结果及各项实施条件，决定后续行动的启动或转向。"
    assert draft.sequence[0].directed
    assert draft.sequence[0].p_refs == ["P0001"]


def test_revision_cannot_create_a_cycle_between_directed_steps():
    from mdt_v10_multi.decision import apply_revision
    from mdt_v10_multi.models import DraftRevision
    from mdt_v10_multi.validation import LocalError

    draft = assemble_chair_draft(synthesis(), payload()).draft
    step = draft.sequence[0].model_copy(update={'action_ids': ['A1', 'A2']})
    revision = DraftRevision(sequence=[{'index': None, 'reason': 'Change timing', 'replacement': step}])
    with pytest.raises(LocalError, match='dependency cycle'):
        validate_draft_structure(apply_revision(draft, revision))

    step = step.model_copy(update={'directed': False, 'action_ids': ['A2']})
    edit = DraftRevision(sequence=[{'index': 0, 'reason': 'Remove the dependency', 'replacement': step}])
    restored = DraftRevision.model_validate_json(edit.model_dump_json())
    revised = apply_revision(draft, restored)
    assert revised.sequence[0].directed is False
    validate_draft_structure(revised)


@pytest.mark.parametrize('prior_direction', [None, True])
def test_re_review_requires_substantive_change_to_verify_direction_edit(prior_direction):
    from mdt_v10_multi.decision import apply_revision, unresolved_findings
    from mdt_v10_multi.models import AuditFinding, DraftRevision, ReReviewOutput

    draft = assemble_chair_draft(synthesis(), payload()).draft
    step = draft.sequence[0].model_copy(update={'directed': prior_direction})
    draft = draft.model_copy(update={'sequence': [step]})
    finding = AuditFinding(target='sequence/0', category='clinical_safety', severity='major',
                           description='Timing does not match the documented synthetic plan.',
                           required_change='Reassess the timing and its prerequisites.',
                           repairable_with_current_sources=True)
    edits = DraftRevision(sequence=[{'index': 0, 'reason': 'Clarify timing', 'finding_indices': [0],
                                    'replacement': step.model_copy(update={'directed': False})}])
    verified = set()
    pending = unresolved_findings(draft, apply_revision(draft, edits), [finding],
                                  ReReviewOutput(findings=[], resolved_prior_findings=[0]),
                                  edits, verified=verified)
    assert (not pending, verified) == ((True, {0}) if prior_direction is True else (False, set()))


def test_dependency_isolation_closure_keeps_independent_siblings_and_never_implies_no_action():
    raw = synthesis()
    third = {
        "action_key": "downstream",
        "action": "Perform the downstream synthetic review",
        "rationale": "This depends on the synthetic review",
        "kind": "followup",
        "intent": "conditional",
        "dependency": {"after": ["review"], "condition": "After the synthetic review"},
    }
    sibling = {
        "action_key": "sibling",
        "action": "Preserve the independent synthetic sibling",
        "rationale": "This sibling has no rejected dependency",
        "kind": "supportive",
        "intent": "consider",
    }
    raw["actions"].extend([third, sibling])
    actions = ChairSynthesis.model_validate(raw).actions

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
    actions = ChairSynthesis.model_validate(synthesis()).actions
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
    with pytest.raises(ValueError, match="invalid independent judgment registry binding"):
        assemble_chair_draft(synthesis(), incomplete)


def test_same_proposal_cannot_be_adopted_twice():
    raw = synthesis()
    raw["actions"].append({"action_key": "duplicate", "adopt_judgment_key": "radiation_proposal"})
    with pytest.raises(ValueError, match="duplicate adopted judgment_key"):
        assemble_chair_draft(raw, payload())


@pytest.mark.parametrize("field", [
    "basis_refs", "action_id", "pharmacy_match", "pharmacy_review_status",
    "pharmacy_procedure", "pharmacy_conditions", "pharmacy_change", "parameters", "source_status",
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


@pytest.mark.parametrize("section", ["overall_assessment", "specialist_dispositions", "actions"])
def test_chair_cannot_submit_basis_on_assessment_dispositions_or_adoptions(section):
    raw = synthesis()
    target = raw[section][-1] if isinstance(raw[section], list) else raw[section]
    target["basis_refs"] = ["S002"]
    with pytest.raises(ValidationError):
        ChairSynthesis.model_validate(raw)


def test_new_schema_has_exact_top_level_fields():
    assert set(ChairSynthesis.model_fields) == {
        "overall_assessment", "specialist_dispositions", "actions", "unresolved_issues", "no_action_reason",
    }


def test_authored_action_preserves_clinical_intent_and_runtime_marks_pharmacy_delta():
    raw = synthesis()
    raw["actions"][0].update(
        kind="surgery",
        components=[{"name": "SyntheticIngredient"}],
        procedure="Synthetic procedure",
        prerequisites=["Confirm the synthetic prerequisite"],
    )
    result = assemble_chair_draft(raw, payload())
    action = result.draft.actions[0]
    assert action.components[0].name == "SyntheticIngredient"
    assert action.components[0].route is None
    assert action.components[0].formulation is None
    assert action.procedure == "Synthetic procedure"
    assert action.prerequisites == raw["actions"][0]["prerequisites"]
    assert action.pharmacy_procedure == "invasive"
    assert action.pharmacy_change
    assert action.pharmacy_conditions == action.parameters == []
    assert action.p_refs == action.e_refs == []
    assert action.source_status == "unresolved"


def test_specialist_proposal_inherits_its_parameter_evidence_without_disposition_on_each_item():
    opinion = RadiationAssessment.model_validate({
        'role': 'radiation', 'execution_status': 'completed',
        'assessment': [{'statement': 'Synthetic radiation judgment', 'p_refs': ['P0001']}],
        'specialty_details': {},
        'proposed_actions': [{
            'action': 'Review the synthetic radiation plan',
            'rationale': 'Synthetic clinical rationale', 'kind': 'radiation', 'intent': 'conditional',
            'p_refs': ['P0001'], 'e_refs': ['E0002'],
            'parameters': [{'name': 'Total dose', 'value': '30', 'unit': 'Gy',
                            'conditions': ['Synthetic condition'], 'e_refs': ['E0001']}],
        }],
    })
    run = SpecialistRun(record=RoleExecutionRecord(
        role='radiation', stage='radiation', execution_status='completed',
        elapsed_seconds=0, candidate_integrity='full'), opinion=opinion)
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    parameter = view[0]['opinion']['proposed_actions'][0]['parameters'][0]
    assert parameter['source_id'] in refs.by_id
    projected = project_chair_context({
        'patient_spans': [{'id': 'P0001'}], 'evidence': [{'id': 'E0001'}, {'id': 'E0002'}],
        'upstream_opinions': view,
    })['context']
    assessment, proposal = projected['independent_judgments']
    candidate = {
        'overall_assessment': {'statement': 'Synthetic overall assessment'},
        'specialist_dispositions': [{
            'judgment_key': assessment['judgment_key'], 'disposition': 'adopt',
            'rationale': 'Adopt this synthetic independent judgment',
        }],
        'actions': [{'action_key': 'review', 'adopt_judgment_key': proposal['judgment_key']}],
        'unresolved_issues': [], 'no_action_reason': None,
    }
    result = assemble_chair_draft(candidate, projected)
    validate_dispositions(result.draft, [run])
    assert len(result.draft.specialist_dispositions) == 1
    assert result.draft.actions[0].e_refs == ['E0002']
    assert result.draft.actions[0].parameters[0].e_refs == ['E0001']

def test_chair_records_explicit_sources_for_separate_clinical_judgments():
    raw = synthesis()
    raw["actions"][0].update(p_refs=["P0001"], e_refs=["E0001"])
    raw["actions"][1]["dependency"]["p_refs"] = ["P0001"]
    raw["specialist_dispositions"][0]["e_refs"] = ["E0001"]
    result = assemble_chair_draft(raw, payload())
    assert result.provenance["actions/0"] == "direct"
    assert result.draft.actions[0].e_refs == ["E0001"]
    assert result.provenance["sequence/0"] == "direct"
    assert result.draft.sequence[0].p_refs == ["P0001"]
    assert result.provenance["specialist_dispositions/0"] == "direct"
    assert result.draft.specialist_dispositions[0].e_refs == ["E0001"]
