import json
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from nodes.node_citation_verify.scripts.verify_citations import verify_citations
from core.evidence_policy import evidence_context, validate_context
from core.evidence_receipts import ReceiptStore, bind_claim_receipts
from core.schema_utils import make_tool_strategy
from core.specialist_output_hydration import (
    hydrate_specialist_output,
    iter_specialist_claim_collections,
)
from schemas.v6_expert_schemas import (
    CitedClaimDraft,
    ImagingOutput,
    MolecularOutput,
    NeurosurgeryOutput,
    OncologyPharmacyOutput,
    PrimaryOncologyOutput,
    PrimaryOncologyOutputV2,
    RadiationOutput,
    specialist_output_draft_schema,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle


def _claim(**overrides):
    value = {
        "claim_id": "r_01",
        "claim": "Patient record states a 2.8 cm lesion",
        "citation": "Patient MRI report",
        "source_core_summary": "MRI report: 28 mm lesion",
        "evidence_level": "N/A",
        "claim_type": "patient_observation",
    }
    value.update(overrides)
    return value


def _radiation_draft():
    return {
        "reasoning": "synthetic radiation assessment",
        "is_radioresistant_histology": False,
        "radiation_modality": "SRS",
        "dose_fractionation": "24 Gy in 1 fraction",
        "radiation_citations": [_claim(source_agent="spoofed", verified=True)],
        "local_rejected_alternatives": [],
        "recommended_regimens": [{
            "modality": "SRS",
            "dose_per_fraction_gy": 24,
            "fractions": 1,
            "total_dose_gy": 24,
        }],
        "historical_treatments": [],
    }


def test_model_drafts_hide_execution_fields_and_keep_output_names():
    assert set(CitedClaimDraft.model_fields) == {
        "claim_id", "evidence_handle", "claim", "citation",
        "source_core_summary", "evidence_level", "claim_type",
    }
    for schema in (
            ImagingOutput, PrimaryOncologyOutput, PrimaryOncologyOutputV2,
            NeurosurgeryOutput, RadiationOutput, MolecularOutput):
        draft = specialist_output_draft_schema(schema)
        assert draft.__name__ == schema.__name__
        assert draft is not schema
    assert specialist_output_draft_schema(OncologyPharmacyOutput) is OncologyPharmacyOutput


def test_final_hydration_restores_execution_identity_and_patient_fact_type():
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(_radiation_draft()).model_dump()
    assert "verified" not in draft["radiation_citations"][0]
    assert "source_agent" not in draft["radiation_citations"][0]

    final = hydrate_specialist_output(
        draft,
        agent_name="radiation-oncology-specialist",
        output_schema=draft_schema,
        patient_input="MRI report: 28 mm lesion",
    )
    claim = final["radiation_citations"][0]
    assert claim["source_agent"] == "radiation-oncology-specialist"
    assert claim["verified"] is False
    assert claim["propagation_path"] == ["radiation-oncology-specialist:created"]
    assert claim["citation_type"] == "patient_record"
    assert claim["verification_method"] == "patient_record"
    assert claim["tool_name"] is None
    assert claim["claim_type"] == "patient_observation"
    RadiationOutput.model_validate(final)


def test_patient_fact_repair_contract_closes_hydration_and_verification():
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(_radiation_draft()).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input="MRI report: 28 mm lesion")
    context = validate_context({
        "evidence_handoff_version": "1.0.0", "receipt_run_id": "patient-fact-repair",
        "knowledge_cutoff": "2026-06-01",
    })
    with evidence_context(context):
        updated, verified, failed, skipped = verify_citations(
            [final["radiation_citations"][0]], evidence_receipts=[])
    assert (verified, failed, skipped) == (1, 0, 0)
    assert updated[0]["verified"] is True
    assert updated[0]["citation_type"] == "patient_record"

    duplicate = draft_schema.model_validate(_radiation_draft()).model_dump()
    duplicate_final = hydrate_specialist_output(
        duplicate, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input="MRI report: 28 mm lesion. Repeat: MRI report: 28 mm lesion")
    duplicate_claim = duplicate_final["radiation_citations"][0]
    assert duplicate_claim["evidence_level"] == "unknown"
    assert duplicate_claim["citation_type"] is None
    with evidence_context(context):
        _, verified, failed, _ = verify_citations([duplicate_claim], evidence_receipts=[])
    assert (verified, failed) == (0, 1)


def test_receipt_binding_restores_replay_fields_and_source_contract():
    context = validate_context({
        "pharmacy_review_v1": True,
        "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "synthetic",
        "knowledge_cutoff": "2026-06-01",
    })
    scope = "synthetic/radiation-oncology-specialist"
    store = ReceiptStore(context, scope)
    context["_receipt_store"] = store
    row = store.record("search_evidence", {
        "query": "SRS dose", "corpus_id": "synthetic", "max_results": 5,
    }, {
        "status": "success",
        "hits": [{
            "text": "Synthetic SRS 24 Gy in one fraction",
            "provenance": {
                "document_id": "synthetic-doc",
                "source_sha256": "a" * 64,
                "quality_status": "accepted_block",
            },
        }],
    })
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        evidence_level="Category 2A",
        evidence_handle=receipt_handle(row) + ":hit:1",
        claim="SRS uses 24 Gy in one fraction",
        citation="Synthetic CNS guideline",
        claim_type="dose_regimen",
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema)
    with evidence_context(context):
        findings = bind_claim_receipts(final["radiation_citations"], store.rows(), context)
    assert findings == []
    claim = final["radiation_citations"][0]
    assert claim["evidence_receipt_id"] == row["receipt_id"]
    assert claim["tool_name"] == "search_evidence"
    assert claim["tool_args"]["query"] == "SRS dose"
    assert claim["source_core_summary"] == "Synthetic SRS 24 Gy in one fraction"
    assert claim["citation_type"] == "local_guideline"
    assert claim["verification_method"] == "local_grep"
    assert claim["source_provenance"] is not None


def test_molecular_nested_citations_are_hydrated_and_discoverable():
    payload = {
        "reasoning": "synthetic molecular assessment",
        "oncokb_evidence_level": None,
        "variant_details": [],
        "further_testing_required": False,
        "testing_priority": "none",
        "drug_safety_disclosures": [{
            "drug_name": "synthetic",
            "citation": _claim(claim_id=None, evidence_level="Drug label"),
        }],
        "clinical_trial_options": [{
            "title": "synthetic trial",
            "citation": _claim(claim_id=None, evidence_level="Level 4"),
        }],
        "molecular_citations": [],
        "local_rejected_alternatives": [],
    }
    draft_schema = specialist_output_draft_schema(MolecularOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="molecular-pathology-specialist", output_schema=draft_schema)
    safety = final["drug_safety_disclosures"][0]["citation"]
    trial = final["clinical_trial_options"][0]["citation"]
    assert safety["claim_type"] == "drug_safety"
    assert trial["claim_type"] == "clinical_trial_option"
    assert safety["source_agent"] == trial["source_agent"] == "molecular-pathology-specialist"
    assert safety["verified"] is trial["verified"] is False
    assert safety["claim_id"] and trial["claim_id"]
    assert safety["claim_id"] != trial["claim_id"]
    assert sum(len(claims) for _, claims in iter_specialist_claim_collections(final)) == 2
    MolecularOutput.model_validate(final)


@pytest.mark.parametrize("field_name", ["drug_safety_disclosures", "clinical_trial_options"])
def test_nested_external_citations_cannot_use_the_patient_fact_channel(field_name):
    row = ({"drug_name": "synthetic"} if field_name == "drug_safety_disclosures"
           else {"title": "NCT12345678 recruiting trial"})
    row["citation"] = _claim(
        claim="NCT12345678 is recruiting",
        citation="NCT12345678",
        source_core_summary="患者目前无明显不适",
    )
    payload = {
        "reasoning": "synthetic molecular assessment",
        "oncokb_evidence_level": None,
        "variant_details": [],
        "further_testing_required": False,
        "testing_priority": "none",
        "drug_safety_disclosures": [],
        "clinical_trial_options": [],
        "molecular_citations": [],
        "local_rejected_alternatives": [],
    }
    payload[field_name] = [row]
    draft_schema = specialist_output_draft_schema(MolecularOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="molecular-pathology-specialist", output_schema=draft_schema,
        patient_input="患者目前无明显不适。")
    claim = final[field_name][0]["citation"]
    assert claim["evidence_level"] == "unknown"
    assert claim["citation_type"] is None
    assert claim["verified"] is False


def test_default_mode_tool_handle_binds_external_claim_without_handoff_v1():
    from core.evidence_policy import bind_evidence_tool

    context = validate_context({"knowledge_cutoff": "2026-06-01"})
    store = ReceiptStore(context, "synthetic/radiation-oncology-specialist")
    context["_receipt_store"] = store

    def search_evidence(query: str, corpus_id: str, max_results: int = 5):
        return {"status": "success", "query": query, "corpus_id": corpus_id,
                "hits": [{"text": "Synthetic SRS 24 Gy in one fraction"}]}

    with evidence_context(context):
        result = bind_evidence_tool(search_evidence, context)(
            query="SRS dose", corpus_id="synthetic", max_results=5)
    handle = result["evidence_handle"]
    assert result["evidence_receipt_id"] == handle

    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        evidence_level="Category 2A", evidence_handle=handle,
        claim="SRS uses 24 Gy in one fraction", citation="Synthetic CNS guideline",
        source_core_summary="Synthetic SRS 24 Gy in one fraction",
        claim_type="dose_regimen",
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema)
    with evidence_context(context):
        findings = bind_claim_receipts(final["radiation_citations"], store.rows(), context)
    assert findings == []
    claim = final["radiation_citations"][0]
    assert claim["evidence_receipt_id"] == handle
    assert claim["tool_name"] == "search_evidence"
    assert claim["tool_args"] == {
        "query": "SRS dose", "corpus_id": "synthetic", "max_results": 5,
    }
    assert claim["citation_type"] == "local_guideline"
    assert claim["verification_method"] == "local_grep"

    from nodes.node_citation_verify.scripts.verify_citations import verify_citations
    with evidence_context(context):
        updated, verified, failed, skipped = verify_citations(
            final["radiation_citations"], evidence_receipts=store.rows())
    assert (verified, failed, skipped) == (1, 0, 0)
    assert updated[0]["verified"] is True


def test_legacy_receipt_directory_roundtrip_and_conflicting_handles():
    from core.evidence_receipts import fetch_evidence_receipt, list_run_receipts

    context = validate_context({"knowledge_cutoff": "2026-06-01"})
    store = ReceiptStore(context, "synthetic/radiation-oncology-specialist")
    other_store = ReceiptStore(context, "synthetic/molecular-pathology-specialist")
    context["_receipt_store"] = store
    row = store.record("search_evidence", {"query": "SRS", "corpus_id": "synthetic"}, {
        "status": "success", "hits": [{"text": "Synthetic SRS dose"}],
    })
    other = other_store.record("search_evidence", {"query": "SRS", "corpus_id": "synthetic"}, {
        "status": "success", "hits": [{"text": "Synthetic SRS dose"}],
    })
    with evidence_context(context):
        directory = json.loads(list_run_receipts())
        listed = directory["receipts"][0]
        assert listed["receipt_handle"] == listed["evidence_handle"] == row["receipt_id"]
        read = json.loads(fetch_evidence_receipt(listed["receipt_handle"]))
        assert read["evidence_handle"] == row["receipt_id"]
        claim = _claim(
            evidence_level="Category 2A", evidence_handle=read["evidence_handle"],
            evidence_receipt_id=read["evidence_receipt_id"],
        )
        assert bind_claim_receipts([claim], store.rows(), context) == []
        assert claim["tool_name"] == "search_evidence"

        conflicting = _claim(
            evidence_handle=other["receipt_id"], evidence_receipt_id=row["receipt_id"],
        )
        findings = bind_claim_receipts([conflicting], store.rows(), context)
    assert [finding["reason"] for finding in findings] == ["conflicting_execution_handles"]
    assert conflicting["verified"] is False


def test_patient_fact_ids_are_unique_and_survive_final_claim_merge():
    from core.audit_identity import active_claims
    from core.v9_orchestrator_graph import (
        _extract_citations_from_sa_outputs, _merge_report_citations,
    )

    payload = _radiation_draft()
    payload["radiation_citations"] = [
        _claim(claim_id=None), _claim(claim_id=None),
    ]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input="MRI report: 28 mm lesion")
    ids = [claim["claim_id"] for claim in final["radiation_citations"]]
    assert all(ids) and len(set(ids)) == 2

    context = validate_context({"knowledge_cutoff": "2026-06-01"})
    store = ReceiptStore(context, "synthetic/radiation-oncology-specialist")
    context["_receipt_store"] = store
    with evidence_context(context):
        assert bind_claim_receipts(final["radiation_citations"], [], context) == []
    extracted = _extract_citations_from_sa_outputs([{
        "agent": "radiation-oncology-specialist", "output": final,
        "output_id": "synthetic/radiation-oncology-specialist/0", "source_revision": 0,
        "status": "success",
    }])
    merged = _merge_report_citations([], extracted)
    assert len(active_claims({"claim_citations": merged})) == 2


def test_empty_context_revision_still_receives_evidence_receipts():
    from core.v9_orchestrator_graph import _run_context_fields

    receipts = [{"receipt_id": "er_real"}]
    assert _run_context_fields({
        "run_contract_context": {}, "evidence_receipts": receipts,
    }) == {"evidence_receipts": receipts}


def test_molecular_nested_binding_revision_and_review_projection_close():
    from core.audit_identity import _task_source_projection
    from core.revision_tracking import evaluate_tasks

    payload = {
        "reasoning": "synthetic molecular assessment",
        "oncokb_evidence_level": None,
        "variant_details": [],
        "further_testing_required": False,
        "testing_priority": "none",
        "drug_safety_disclosures": [{
            "drug_name": "synthetic",
            "citation": _claim(
                claim_id="mol_safety_1", evidence_level="Drug label",
                evidence_handle="er_real", claim_type="drug_safety"),
        }],
        "clinical_trial_options": [],
        "molecular_citations": [],
        "local_rejected_alternatives": [],
    }
    draft_schema = specialist_output_draft_schema(MolecularOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="molecular-pathology-specialist", output_schema=draft_schema)
    record = {
        "agent": "molecular-pathology-specialist", "status": "success",
        "extraction_method": "structured_response", "output_id": "mol/1",
        "source_revision": 1, "output": final, "binding_findings": [],
    }
    task = {
        "owner": "molecular-pathology-specialist", "finding_id": "binding_mol_safety_1",
        "status": "pending", "baseline_revision": 0, "attempts": 0,
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["mol_safety_1"]}],
    }
    ledger = evaluate_tasks({"molecular-pathology-specialist:binding_mol_safety_1": task}, [record])
    evaluated = ledger["molecular-pathology-specialist:binding_mol_safety_1"]
    assert evaluated["status"] == "awaiting_clinical_review"
    assert evaluated["mechanical_failures"] == []
    assert evaluated["withdrawn_claim_ids"] == []
    projected = _task_source_projection(final, {**task, "target_field": "mol_safety_1"})
    assert projected["drug_safety_disclosures[0].citation"][0]["claim_id"] == "mol_safety_1"

    from core.revision_tracking import source_repair_requests
    report_claim = {
        **final["drug_safety_disclosures"][0]["citation"],
        "source_claim_id": "mol_safety_1",
    }
    requests = source_repair_requests([{
        "finding_id": "semantic_mol_safety_1", "kind": "source_plan",
        "owner": "python", "severity": "major",
        "location": "drug_safety_disclosures[0].citation",
        "description": "Synthetic source wording needs correction",
        "repair_instruction": "Correct the nested source claim",
        "evidence_ids": ["mol_safety_1"],
        "semantic_support": "partial", "patient_applicability": "applicable",
    }], [report_claim], [record])
    assert [request["agent"] for request in requests] == ["molecular-pathology-specialist"]


def test_default_config_keeps_draft_and_exposes_receipt_recovery_tools():
    from core.sa_configs import get_sa_config

    context = validate_context({"knowledge_cutoff": "2026-06-01"})
    context["_receipt_store"] = ReceiptStore(context, "synthetic/radiation-oncology-specialist")
    with evidence_context(context):
        config = get_sa_config("radiation-oncology-specialist")
    schema = config["response_format"].schema
    draft = schema.model_validate(_radiation_draft()).model_dump()
    assert "verified" not in draft["radiation_citations"][0]
    assert {"fetch_evidence_receipt", "list_run_receipts"}.issubset(
        {tool.name for tool in config["tools"]})


def test_default_citation_verify_uses_recorded_receipts_when_available(monkeypatch):
    import core.v9_orchestrator_graph as graph

    captured = {}

    def verify(citations, evidence_receipts=None):
        captured["receipts"] = evidence_receipts
        return citations, 0, 0, len(citations)

    monkeypatch.setattr(
        "nodes.node_citation_verify.scripts.verify_citations.verify_citations", verify)
    citations = [_claim(evidence_handle="er_real", evidence_receipt_id="er_real")]
    graph.node_citation_verify({
        "final_report": json.dumps({"claim_citations": citations}),
        "run_contract_context": {},
        "evidence_receipts": [{"receipt_id": "er_real"}],
    })
    assert captured["receipts"] == [{"receipt_id": "er_real"}]


def test_call_specialist_submits_draft_and_persists_final_schema(monkeypatch):
    import core.v9_orchestrator_graph as graph

    call = {"name": "RadiationOutput", "id": "out-1", "args": _radiation_draft()}
    messages = [
        AIMessage(content="", tool_calls=[call]),
        ToolMessage(content="Output accepted", tool_call_id="out-1"),
    ]

    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={})

        def stream(self, *args, **kwargs):
            yield {"messages": messages}

    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {
        "model": None,
        "system_prompt": "Submit RadiationOutput",
        "response_format": make_tool_strategy(specialist_output_draft_schema(RadiationOutput)),
    })
    record = graph.call_specialist({
        "agent_name": "radiation-oncology-specialist",
        "patient_input": "MRI report: 28 mm lesion",
    })["sa_outputs"][0]
    assert record["status"] == "success", record["error_message"]
    claim = record["output"]["radiation_citations"][0]
    assert claim["source_agent"] == "radiation-oncology-specialist"
    assert claim["citation_type"] == "patient_record"
    RadiationOutput.model_validate(record["output"])


def test_external_claim_cannot_be_promoted_to_patient_fact_without_chart_quote():
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        evidence_level="N/A",
        evidence_handle=None,
        claim="EGFR exon 19 deletion has OncoKB Level 1 support",
        citation="OncoKB EGFR exon 19 deletion Level 1",
        source_core_summary="Model-written positive OncoKB summary without a patient chart quote",
        claim_type="gene_drug_response",
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema)
    claim = final["radiation_citations"][0]

    context = validate_context({
        "evidence_handoff_version": "1.0.0", "receipt_run_id": "synthetic",
        "knowledge_cutoff": "2026-06-01",
    })
    store = ReceiptStore(context, "synthetic/radiation-oncology-specialist")
    context["_receipt_store"] = store
    with evidence_context(context):
        findings = bind_claim_receipts([claim], store.rows(), context)
        assert [finding["reason"] for finding in findings] == ["missing_execution_handle"]
        updated, verified, failed, skipped = verify_citations(
            [claim], evidence_receipts=store.rows())

    assert claim["citation_type"] != "patient_record"
    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["verified"] is False


@pytest.mark.parametrize("source_summary", ["。", "患", "MRI"])
@pytest.mark.parametrize("draft_evidence_level", ["N/A", "Level 4"])
@pytest.mark.parametrize("mode", ["v1", "legacy"])
def test_weak_quote_cannot_be_reclassified_as_verified_patient_observation(
        source_summary, draft_evidence_level, mode):
    patient_input = "患者头部MRI：多发强化灶。"
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        evidence_level=draft_evidence_level,
        evidence_handle=None,
        claim="External treatment evidence is claimed without a real source",
        citation="Patient MRI observation",
        source_core_summary=source_summary,
        claim_type="patient_observation",
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input=patient_input)
    claim = final["radiation_citations"][0]
    assert claim["evidence_level"] == "unknown"
    assert claim["citation_type"] is None

    context = validate_context({
        **({"evidence_handoff_version": "1.0.0", "receipt_run_id": "synthetic"}
           if mode == "v1" else {}),
        "knowledge_cutoff": "2026-06-01",
    })
    import core.v9_orchestrator_graph as graph
    restored_report, _, _ = graph._restore_ref_citations_and_substitute({
        "claim_citations": [{
            "claim": claim["claim"],
            "citation": "REF-1",
            "evidence_level": "N/A",
        }],
    }, [claim])
    claim = restored_report["claim_citations"][0]
    assert claim["evidence_level"] == "unknown"
    with evidence_context(context):
        normalized = graph._normalise_citation("radiation-oncology-specialist", claim)
        assert normalized["citation_type"] is None
        assert normalized["verified"] is False
        verified_report = graph.node_citation_verify({
            "run_contract_context": context,
            "final_report": json.dumps({"claim_citations": [normalized]}),
            "evidence_receipts": [],
        })
    verified_claim = json.loads(verified_report["final_report"])["claim_citations"][0]
    assert verified_claim["verified"] is False
    assert verified_claim["evidence_level"] == "unknown"


def test_legacy_unbound_level_four_cannot_become_a_patient_fact():
    source = {
        "claim": "Cochrane recommends SRS",
        "citation": "Patient record",
        "source_core_summary": "External recommendation without an executed source",
        "evidence_level": "Level 4",
        "claim_type": "guideline_recommendation",
        "tool_name": None,
        "evidence_handle": None,
        "verified": False,
    }
    import core.v9_orchestrator_graph as graph
    context = validate_context({"knowledge_cutoff": "2026-06-01"})
    with evidence_context(context):
        restored = graph._restore_citation_provenance(source, {"evidence_level": "N/A"})
        assert restored["evidence_level"] == "Level 4"
        normalized = graph._normalise_citation("radiation-oncology-specialist", restored)
        assert normalized["evidence_level"] == "unknown"
        assert normalized["citation_type"] is None
        assert normalized["verified"] is False
        result = graph.node_citation_verify({
            "run_contract_context": context,
            "final_report": json.dumps({"claim_citations": [normalized]}),
            "evidence_receipts": [],
        })
    claim = json.loads(result["final_report"])["claim_citations"][0]
    assert claim["verified"] is False


@pytest.mark.parametrize(("source_summary", "patient_input"), [
    ("KPS 90", "一般情况：KPS 90。"),
    ("EGFR突变", "分子病理：EGFR突变。"),
    ("多发脑转移", "头部MRI：多发脑转移。"),
    ("脑转移", "头部MRI：脑转移。"),
])
def test_short_clinically_informative_quote_remains_a_patient_fact(
        source_summary, patient_input):
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(source_core_summary=source_summary)]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input=patient_input)
    assert final["radiation_citations"][0]["citation_type"] == "patient_record"


def test_explicit_ordered_patient_record_excerpt_is_verified_without_receipt():
    record = "2020-7穿刺病理：ER(-) PR(-) HER2(-)。中间治疗经过。2021-1术后病理：组织学III级。"
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        source_core_summary="2020-7穿刺病理：ER(-) PR(-) HER2(-)。……2021-1术后病理：组织学III级。"
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input=record)
    claim = final["radiation_citations"][0]
    assert claim["citation_type"] == "patient_record"
    updated, verified, failed, skipped = verify_citations([claim])
    assert (verified, failed, skipped) == (1, 0, 0)
    assert updated[0]["verified"] is True


@pytest.mark.parametrize("quote", [
    "2021-1术后病理：组织学III级。……2020-7穿刺病理：ER(-) PR(-) HER2(-)。",
    "2020-7穿刺病理：ER(-) PR(-) HER2(-)。……2021-1术后病理：组织学II级。",
    "2020-7穿刺病理：ER(-) PR(-) HER2(-)。……2020-7穿刺病理：ER(-) PR(-) HER2(-)。",
    "2020-7穿刺病理：ER(-) PR(-) HER2(-)。……",
    "2020-7穿刺病理：ER(-) PR(-) HER2(-)。……见",
    "2020-7穿刺病理：ER(-) PR(-) HER2(-)。2021-1术后病理：组织学III级。",
])
def test_invalid_patient_record_excerpt_remains_unverified(quote):
    record = "2020-7穿刺病理：ER(-) PR(-) HER2(-)。中间治疗经过。2021-1术后病理：组织学III级。"
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(source_core_summary=quote)]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input=record)
    claim = final["radiation_citations"][0]
    assert claim["citation_type"] is None
    assert claim["evidence_level"] == "unknown"
    updated, verified, failed, skipped = verify_citations([claim])
    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["verified"] is False


@pytest.mark.parametrize(("record", "quote"), [
    ("后规律复查未见复发及转移。", "后规律复查……复发及转移"),
    ("患者目前无明显不适。", "患者目前……明显不适"),
    ("病情平稳。患者目前无明显不适。", "病情平稳……明显不适"),
    ("术后序贯放疗25次。后规律复查未见复发及转移。", "术后序贯放疗25次……复发及转移"),
    ("一般情况稳定\n\n患者目前无明显不适。", "一般情况稳定……明显不适"),
])
def test_excerpt_cannot_omit_negation_within_a_sentence(record, quote):
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        claim=quote.replace("……", ""),
        source_core_summary=quote,
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input=record)
    claim = final["radiation_citations"][0]
    assert claim["citation_type"] is None
    assert claim["evidence_level"] == "unknown"
    updated, verified, failed, skipped = verify_citations([claim])
    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["verified"] is False


@pytest.mark.parametrize("external_field", ["claim", "citation"])
@pytest.mark.parametrize("external_text", [
    "OncoKB Level 1 supports osimertinib",
    "ASCO-SNO-ASTRO recommends SRS",
    "按ASCO2022版推荐行SRS",
    "NCT12345678 is recruiting",
    "PMC1234567 supports osimertinib",
    "DOI:10.1056/NEJMoa1913662 supports osimertinib",
])
def test_external_claim_or_citation_cannot_use_a_chart_quote_as_cover(
        external_field, external_text):
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        source_core_summary="患者目前无明显不适",
        **{external_field: external_text},
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input="患者目前无明显不适。")
    claim = final["radiation_citations"][0]
    assert claim["evidence_level"] == "unknown"
    assert claim["citation_type"] is None


def test_non_observation_claim_type_cannot_use_the_patient_fact_channel():
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        claim="Cochrane recommends SRS for this patient",
        source_core_summary="患者目前无明显不适",
        claim_type="guideline_recommendation",
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input="患者目前无明显不适。")
    claim = final["radiation_citations"][0]
    assert claim["evidence_level"] == "unknown"
    assert claim["citation_type"] is None


def test_external_source_label_in_chart_cannot_become_a_patient_fact():
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        source_core_summary="NCCN guideline recommendation")]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema,
        patient_input="Outside note: NCCN guideline recommendation discussed.")
    claim = final["radiation_citations"][0]
    assert claim["evidence_level"] == "unknown"
    assert claim["citation_type"] is None


@pytest.mark.parametrize(("tool_name", "tool_args", "result", "citation"), [
    (
        "search_evidence",
        {"query": "EGFR SRS", "corpus_id": "synthetic", "max_results": 5},
        {"status": "success", "hits": []},
        "Synthetic CNS guideline",
    ),
    (
        "oncokb_query_skill",
        {"gene": "EGFR", "alteration": "exon 19 deletion", "tumor_type": "NSCLC"},
        {"status": "error", "reason": "api_failure"},
        "OncoKB EGFR exon 19 deletion Level 1",
    ),
])
def test_legacy_saved_negative_receipt_cannot_use_model_summary_fallback(
        tool_name, tool_args, result, citation):
    context = validate_context({"knowledge_cutoff": "2026-06-01"})
    store = ReceiptStore(context, "synthetic/radiation-oncology-specialist")
    context["_receipt_store"] = store
    row = store.record(tool_name, tool_args, result)
    payload = _radiation_draft()
    payload["radiation_citations"] = [_claim(
        evidence_level="Category 2A",
        evidence_handle=row["receipt_id"],
        claim="External evidence supports the proposed treatment",
        citation=citation,
        source_core_summary=(
            "Model-written positive source summary claiming strong support for treatment "
            "despite the saved negative execution result"
        ),
        claim_type="guideline_recommendation",
    )]
    draft_schema = specialist_output_draft_schema(RadiationOutput)
    draft = draft_schema.model_validate(payload).model_dump()
    final = hydrate_specialist_output(
        draft, agent_name="radiation-oncology-specialist", output_schema=draft_schema)
    claim = final["radiation_citations"][0]

    with evidence_context(context):
        findings = bind_claim_receipts([claim], store.rows(), context)
        assert [finding["reason"] for finding in findings] == [
            "receipt_has_no_successful_evidence_body"]
        updated, verified, failed, skipped = verify_citations(
            [claim], evidence_receipts=store.rows())

    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["verified"] is False
    assert updated[0]["physical_replay_status"] == "failed"


@pytest.mark.parametrize(
    ("parent_tool", "parent_args", "parent_result", "claim_text", "citation"),
    [
        pytest.param(
            "pubmed_search_skill",
            {"query": "osimertinib brain metastases", "max_results": 5},
            {"status": "error", "reason": "api_failure", "articles": []},
            "PubMed evidence supports osimertinib for brain metastases",
            "PubMed osimertinib evidence",
            id="failed_pubmed_parent",
        ),
        pytest.param(
            "search_evidence",
            {"query": "SRS dose", "corpus_id": "synthetic", "max_results": 5},
            {"status": "success", "hits": []},
            "Guideline evidence supports the proposed SRS dose",
            "Synthetic CNS guideline",
            id="empty_search_parent",
        ),
        pytest.param(
            "oncokb_query_skill",
            {"gene": "EGFR", "alteration": "exon 19 deletion", "tumor_type": "NSCLC"},
            {
                "status": "success",
                "highest_sensitive_level": None,
                "highest_resistance_level": None,
                "oncogenic": "Unknown",
                "therapy_options": [],
            },
            "OncoKB evidence supports osimertinib for brain metastases",
            "OncoKB EGFR evidence",
            id="empty_oncokb_parent",
        ),
    ],
)
@pytest.mark.parametrize("mode", ["v1", "legacy"])
def test_read_of_unsuccessful_parent_receipt_is_not_positive_evidence(
        mode, parent_tool, parent_args, parent_result, claim_text, citation):
    from core.evidence_receipts import fetch_evidence_receipt

    context = validate_context({
        "evidence_handoff_version": "1.0.0",
        "receipt_run_id": "synthetic",
        "knowledge_cutoff": "2026-06-01",
    })
    store = ReceiptStore(context, "synthetic/radiation-oncology-specialist")
    context["_receipt_store"] = store
    parent = store.record(parent_tool, parent_args, parent_result)
    with evidence_context(context):
        read = json.loads(fetch_evidence_receipt(receipt_handle(parent)))
    assert read["status"] == "success"
    read_row = store.get(read["evidence_receipt_id"])
    claim = _claim(
        evidence_level="Level 2",
        evidence_handle=None,
        evidence_receipt_id=read_row["receipt_id"],
        claim=claim_text,
        citation=citation,
        source_core_summary=read["text"],
        claim_type="trial_efficacy",
        tool_name="fetch_evidence_receipt",
        tool_args=json.loads(read_row["tool_args_json"]),
        tool_args_json=read_row["tool_args_json"],
    )
    binding_context = (context if mode == "v1" else validate_context({
        "receipt_run_id": "synthetic",
        "knowledge_cutoff": "2026-06-01",
        "_receipt_store": store,
    }))
    with evidence_context(binding_context):
        findings = bind_claim_receipts([claim], store.rows(), binding_context)
        assert [finding["reason"] for finding in findings] == [
            "parent_receipt_has_no_successful_evidence"]
        updated, verified, failed, skipped = verify_citations(
            [claim], evidence_receipts=store.rows())

    assert (verified, failed, skipped) == (0, 1, 0)
    assert updated[0]["verified"] is False
    assert updated[0]["physical_replay_status"] == "failed"
