from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from core import v9_orchestrator_graph as graph
from core.evidence_policy import validate_context, evidence_context, bind_evidence_tool
from core.evidence_receipts import ReceiptStore, validate_receipt, fetch_evidence_receipt
from core.sa_configs import get_sa_config
from schemas.v6_expert_schemas import OncologyPharmacyOutput
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    source_context, source_context_json, current_review, validate_review, fact_candidates,
)
from skills_sa.oncology_pharmacy_sa.tests.fixtures import clinical_outputs, records, pharmacy_output, final_report
from nodes.node_citation_verify.scripts.verify_citations import verify_citations, compute_egr
from skills.universal_bm_mdt_skill.scripts.format_report import _render_pharmacy_contract


def context():
    return validate_context({"pharmacy_review_v1": True, "receipt_run_id": "test"})


def test_version_semantics_and_explicit_readers():
    ctx = context()
    assert ctx["systemic_contract_v2"] and ctx["payload_version"] == "3.0.0"
    payload = final_report()
    assert graph.read_final_report(payload).payload_version == "3.0.0"
    for cls in (graph.MDTFinalReport, graph.MDTFinalReportV2):
        with pytest.raises(ValueError, match="unsupported_contract_version"):
            cls.model_validate(payload)
    with pytest.raises(ValueError, match="unsupported_contract_version"):
        graph.read_final_report({**payload, "payload_version": "99.0.0"})


def test_pharmacy_registry_tools_policy_and_legacy_isolation():
    with evidence_context(context()):
        c = get_sa_config("oncology-pharmacy-specialist")
        assert "source_context_sha256" in c["system_prompt"]
        tools = {t.name: t for t in c["tools"]}
        assert {"pharmacy_label_lookup", "fetch_evidence_receipt", "drug_interaction_skill"} <= tools.keys()
        props = tools["pharmacy_label_lookup"].args_schema.model_json_schema()["properties"]
        assert props["required_sections"]["type"] == "string"
    assert "fetch_evidence_receipt" not in {t.name for t in get_sa_config("primary-oncology-specialist")["tools"]}


def test_pharmacy_projection_preserves_decision_identity_but_not_replay_payload():
    rows = clinical_outputs()
    option = rows[0]["output"]["systemic_assessment"]["systemic_options"][0]
    option.update({
        "when_to_choose": "synthetic condition",
        "limitations": "synthetic limitation",
        "components": [{"drug_name": "synthetic-drug", "route": "IV", "status": "current", "fact_ref": "synthetic fact"}],
        "evidence_ids": ["po_source"],
    })
    rows[0]["output"]["oncology_citations"] = [{
        "claim_id": "po_source", "evidence_handle": "actual-handle",
        "claim": "synthetic semantic statement", "citation": "synthetic citation",
        "source_core_summary": "synthetic source text",
        "tool_args": {"query": "large replay payload " * 1000},
        "tool_args_json": "large replay payload" * 1000,
        "verification_evidence": "large audit payload" * 1000,
    }]
    rows.append({"agent": "neurosurgery-specialist", "output_id": "test/surgery/0",
                 "source_revision": 0, "status": "success",
                 "extraction_method": "structured_response",
                 "output": {"surgical_urgency": "elective", "medication_holding": ["synthetic anticoagulant"],
                            "surgical_rationale": [{"claim": "synthetic plan", "citation": "synthetic citation",
                                                     "tool_args": {"large": "x" * 10000}}]}})
    full = source_context(rows)
    projected = full["latest_clinical_outputs"]
    primary = next(row for row in projected if row["agent"] == "primary-oncology-specialist")
    assert primary["output"]["systemic_assessment"]["systemic_options"] == [option]
    assert primary["output"]["oncology_citations"][0]["evidence_handle"] == "actual-handle"
    assert "large replay payload" not in json.dumps(projected)
    assert "large audit payload" not in json.dumps(projected)
    surgery = next(row for row in projected if row["agent"] == "neurosurgery-specialist")
    assert surgery["output"]["medication_holding"] == ["synthetic anticoagulant"]
    assert surgery["output"]["surgical_rationale"][0]["claim"] == "synthetic plan"
    assert "tool_args" not in surgery["output"]["surgical_rationale"][0]
    # Full content still binds the cache/version hash even when only its digest
    # is visible. An opaque replay argument change must invalidate the review.
    rows[0]["output"]["oncology_citations"][0]["tool_args_json"] = "changed"
    assert source_context(rows)["source_context_sha256"] != full["source_context_sha256"]


def test_large_pharmacy_context_is_recoverable_through_real_line_paged_reads():
    rows = clinical_outputs()
    options = [{
        "option_id": f"PO-{index:02d}",
        "when_to_choose": f"condition-{index}",
        "limitations": f"limitation-{index}",
        "components": [{
            "drug_name": f"drug-{index}", "dose": f"{index} mg", "route": "IV",
            "fact_ref": f"fact-{index}",
        }],
    } for index in range(1, 7)]
    rows[0]["output"]["systemic_assessment"]["systemic_options"] = options
    rows.append({
        "agent": "imaging-specialist", "output_id": "test/imaging/0",
        "source_revision": 0, "status": "success", "extraction_method": "structured_response",
        "output": {"imaging_citations": [{
            "claim_id": f"padding-{index}", "claim": f"{index}-" + "x" * 1000,
        } for index in range(100)]},
    })
    rows[-1]["output"]["imaging_citations"].extend([{
        "claim_id": "single-long-string", "claim": "start-" + "x" * 90_000 + "-end",
    }, {
        "claim_id": "second-long-string",
        "claim": "second-" + "\u2028\u0001" * 45_000 + "-end",
    }, {
        "claim_id": "unicode-line-separators",
        "claim": "before\u2028middle\u2029after\u0085end",
    }])
    context = source_context(rows)
    text = source_context_json(context)

    def restore(value):
        if isinstance(value, list):
            return [restore(item) for item in value]
        if not isinstance(value, dict):
            return value
        if set(value) == {"_source_context_long_string"}:
            encoded = value["_source_context_long_string"]
            restored = "".join(encoded["chunks"])
            assert len(restored) == encoded["original_chars"]
            return restored
        return {key: restore(item) for key, item in value.items()}

    assert len(text) > 100_000
    assert max(map(len, text.splitlines())) < 80_000
    assert restore(json.loads(text)) == context

    from deepagents.backends import StateBackend
    from deepagents.middleware import FilesystemMiddleware
    path = "/conversation_history/pharmacy.md"
    backend = StateBackend()
    backend._read_files = lambda: {path: {"content": text, "encoding": "utf-8"}}
    middleware = FilesystemMiddleware(backend=backend)
    reader = next(tool for tool in middleware.tools if tool.name == "read_file")
    recovered = []
    for offset in range(0, len(text.splitlines()), 40):
        page = reader.func(path, SimpleNamespace(tool_call_id=f"read-{offset}"), offset=offset, limit=40)
        returned = page.splitlines()
        assert len(returned) == min(40, len(text.splitlines()) - offset)
        recovered.extend(line.split("\t", 1)[1] for line in returned)
    restored = restore(json.loads("\n".join(recovered)))
    primary = next(row for row in restored["latest_clinical_outputs"]
                   if row["agent"] == "primary-oncology-specialist")
    assert primary["output"]["systemic_assessment"]["systemic_options"] == options


def test_pharmacy_projection_preserves_citation_identity_for_cross_specialty_findings():
    rows = clinical_outputs()
    rows[0]["output"]["oncology_citations"] = [{
        "claim_id": "po_source", "claim": "synthetic statement",
        "source_core_summary": "large source text " * 1000,
        "evidence_handle": "actual-handle",
    }]
    claim = source_context(rows)["latest_clinical_outputs"][0]["output"]["oncology_citations"][0]
    assert claim["claim"] == "synthetic statement"
    assert claim["evidence_handle"] == "actual-handle"
    assert "large source text" not in json.dumps(claim)


def test_pharmacy_projection_has_no_source_missing_placeholder():
    rows = source_context(clinical_outputs())["latest_clinical_outputs"]
    primary = next(row for row in rows if row["agent"] == "primary-oncology-specialist")
    assert primary["status"] == "success"
    assert primary["output"]["systemic_assessment"]["systemic_options"][0]["option_id"] == "o1"


def test_pharmacy_receipt_index_keeps_relevant_discovery_without_read_text():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_receipt_index
    context = validate_context({"pharmacy_review_v1": True, "receipt_run_id": "test",
                                "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(context, "test/oncology-pharmacy-specialist")
    parent = store.record("pharmacy_label_lookup", {"drug_name": "synthetic-drug"}, {
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "synthetic-drug", "route": "oral"},
        "safety_sections": {"warnings_precautions": "private source text"},
    })
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    # Use the public read tool with its actual execution context. No source text
    # may be copied into the task's discovery directory.
    with evidence_context({**context, "_receipt_store": store}):
        json.loads(fetch_evidence_receipt(
            receipt_handle(parent) + ":section:warnings_precautions", max_chars=6000))
    rows = pharmacy_receipt_index(store.rows(), task_drugs=["synthetic-drug"])
    assert len(rows) == 2
    directory = json.dumps(rows)
    assert "private source text" not in directory
    assert "receipt_handle" in directory and "section_handles" in directory
    assert rows[1]["source_selector"] == "section:warnings_precautions"
    assert pharmacy_receipt_index(store.rows(), task_drugs=["another-drug"]) == []


def test_pharmacy_receipt_index_preserves_identity_without_source_bodies():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_receipt_index
    rows = [{"receipt_id": "er_test", "tool_name": "pharmacy_label_lookup",
             "tool_args_json": json.dumps({"drug_name": "synthetic", "required_sections": "warnings_precautions"}),
             "result_json": json.dumps({"status": "success", "retrieval_status": "content_available",
                                        "identity": {"canonical_name": "synthetic", "route": "IV"},
                                        "available_sections": ["warnings_precautions"],
                                        "safety_sections": {"warnings_precautions": "large evidence body " * 1000}})}]
    row = pharmacy_receipt_index(rows)[0]
    assert row["identity"]["canonical_name"] == "synthetic"
    assert row["available_sections"] == ["warnings_precautions"]
    assert "large evidence body" not in json.dumps(row)


def test_pharmacy_receipt_index_preserves_failed_label_attempt_errors():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_receipt_index
    rows = [{"receipt_id": "er_failed_label", "tool_name": "pharmacy_label_lookup",
             "tool_args_json": json.dumps({"drug_name": "synthetic"}),
             "result_json": json.dumps({
                 "status": "error", "retrieval_status": "error", "safety_sections": {},
                 "attempts": [{"source": "DailyMed", "request_ok": False,
                               "error": "fixture network outage"} for _ in range(100)]})}]
    row = pharmacy_receipt_index(rows)[0]
    assert row["attempts"][0]["error"] == "fixture network outage"
    assert len(row["attempts"]) == 24 and row["attempts_omitted"] == 76


def test_receipt_revision_scope_uses_structured_drug_links_not_prose():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_receipt_index
    context = validate_context({"pharmacy_review_v1": True, "receipt_run_id": "test",
                                "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(context, "test/oncology-pharmacy-specialist")
    relevant = store.record("pharmacy_label_lookup", {"drug_name": "synthetic-drug"}, {
        "status": "success", "identity": {"canonical_name": "synthetic-drug"}})
    store.record("pharmacy_label_lookup", {"drug_name": "unrelated-drug"}, {
        "status": "success", "identity": {"canonical_name": "unrelated-drug"}})
    primary = {"agent": "primary-oncology-specialist", "output": {
        "systemic_assessment": {"systemic_options": [{"option_id": "o1", "components": [
            {"drug_name": "synthetic-drug"}]}]}}}
    pharmacy = {"agent": "oncology-pharmacy-specialist", "output": {"pharmacy_assessment": {
        "evidence_obligations": [{"obligation_id": "e1", "canonical_drug": "synthetic-drug"}]},
        "pharmacy_citations": [{"claim_id": "ph_1", "claim": "synthetic-drug is being reviewed"}]}}
    tasks = [{"target_field": "evidence_obligations.e1"},
             {"target_field": "ph_1"}, {"target_field": "fact_checks.neutrophils"}]
    rows = pharmacy_receipt_index(store.rows(), tasks, outputs=[primary, pharmacy])
    assert [row["receipt_id"] for row in rows] == [relevant["receipt_id"]]
    rows = pharmacy_receipt_index(store.rows(), tasks[:1], outputs=[primary, pharmacy])
    assert [row["receipt_id"] for row in rows] == [relevant["receipt_id"]]
    # The unrelated patient-fact finding must not enlarge a binding-only patch.
    rows = pharmacy_receipt_index(store.rows(), tasks[2:], outputs=[primary, pharmacy])
    assert rows == []


@pytest.mark.parametrize("mutation", ["revision", "content", "local_plan"])
def test_upstream_changes_invalidate_pharmacy(mutation):
    rows = records()
    assert current_review(rows) is not None
    if mutation == "revision": rows[0]["source_revision"] = 1
    if mutation == "content": rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["title"] = "changed"
    if mutation == "local_plan": rows.insert(0, {"agent": "neurosurgery-specialist",
        "status": "success", "extraction_method": "structured_response",
        "output_id": "test/surgery/0", "source_revision": 0,
        "output": {"operation": "changed"}})
    assert current_review(rows) is None
    result = validate_review("synthetic", rows, [], context())
    assert any(x["kind"] == "stale_review" for x in result["findings"])


def test_review_is_copied_and_does_not_mutate_primary():
    rows = records(); original = deepcopy(rows[0])
    review = current_review(rows)
    review["limitations"] = "edited copy"
    assert rows[0] == original
    assert rows[-1]["output"]["pharmacy_assessment"]["limitations"] != "edited copy"


def test_changed_raw_patient_record_also_invalidates_a_prior_review():
    # An updated patient record must not inherit a review merely because all
    # specialist outputs/revisions accidentally stayed unchanged.
    assert current_review(records(), patient_input="new raw patient fact") is None


@pytest.mark.parametrize("mutation", ["duplicate", "wrong_reference", "claim_namespace"])
def test_pharmacy_schema_rejects_dangling_or_duplicate_references(mutation):
    p = pharmacy_output()
    if mutation == "duplicate": p["pharmacy_assessment"]["option_reviews"] *= 2
    if mutation == "wrong_reference":
        p["pharmacy_assessment"]["evidence_obligations"] = [{"obligation_id": "e", "option_ids": ["unknown"],
            "drug_or_regimen": "test", "purpose": "safety", "status": "not_attempted", "explanation": "not checked"}]
    if mutation == "claim_namespace":
        p["pharmacy_citations"] = [{"claim_id": "po_wrong", "claim": "test", "citation": "test",
                                    "source_core_summary": "test", "evidence_level": "Drug label"}]
    with pytest.raises(ValidationError): OncologyPharmacyOutput.model_validate(p)


@pytest.mark.parametrize("invalid_id", [
    "ph? — 无可用标签claim，见 evidence_obligations.ph_ob_apatinib",
    "ph_ob_apatinib",
])
def test_observed_non_claim_evidence_ids_are_rejected_without_autocleaning(invalid_id):
    p = pharmacy_output()
    p["pharmacy_assessment"]["option_reviews"][0]["evidence_ids"] = [invalid_id]
    with pytest.raises(ValidationError, match="Unknown evidence claim_id") as captured:
        OncologyPharmacyOutput.model_validate(p)
    assert invalid_id in str(captured.value)


def test_empty_fact_placeholder_is_not_a_structured_review():
    p = pharmacy_output(); p["pharmacy_assessment"]["fact_checks"] = []
    with pytest.raises(ValidationError, match="fact_checks must cover"):
        OncologyPharmacyOutput.model_validate(p)


def test_cross_specialty_finding_can_reference_a_real_upstream_claim():
    p = pharmacy_output()
    p["pharmacy_assessment"]["findings"] = [{"finding_id": "f1", "kind": "source_plan", "owner": "primary-oncology-specialist",
        "location": "o1", "description": "review source applicability", "repair_instruction": "check original population",
        "option_ids": ["o1"], "evidence_ids": ["po_source"]}]
    OncologyPharmacyOutput.model_validate(p)
    rows = records(); rows[-1]["output"] = p
    assert any("跨专科claim" in x["description"] for x in validate_review("", rows, [], context())["findings"])
    rows[0]["output"]["oncology_citations"] = [{"claim_id": "po_source"}]
    assert not any("跨专科claim" in x["description"] for x in validate_review("", rows, [], context())["findings"])


def test_pharmacy_external_claim_cannot_pose_as_a_patient_observation():
    patient = "患者目前无明显不适。"
    rows = records(patient)
    claim = {
        "claim_id": "ph_01", "claim": "Cochrane supports dexamethasone",
        "citation": "Patient record", "source_core_summary": "患者目前无明显不适",
        "evidence_level": "N/A", "claim_type": "guideline_recommendation",
        "tool_name": None, "evidence_handle": None,
    }
    rows[-1]["output"]["pharmacy_citations"] = [claim]
    OncologyPharmacyOutput.model_validate(rows[-1]["output"])
    findings = validate_review(patient, rows, [], context())["findings"]
    assert any(row["location"] == "pharmacy_citations.ph_01" for row in findings)

    with evidence_context(context()):
        normalized = graph._normalise_citation("oncology-pharmacy-specialist", claim)
        assert normalized["verified"] is False
        result = graph.node_citation_verify({
            "run_contract_context": context(),
            "final_report": json.dumps({"claim_citations": [normalized]}),
            "evidence_receipts": [],
        })
    verified = json.loads(result["final_report"])["claim_citations"][0]
    assert verified["verified"] is False


@pytest.mark.parametrize("external_claim", [
    "NCT12345678 is recruiting",
    "PMC1234567 supports osimertinib",
    "DOI:10.1056/NEJMoa1913662 supports osimertinib",
])
@pytest.mark.parametrize("mode", ["v1", "legacy"])
@pytest.mark.parametrize("receipt_kind", ["absent", "missing", "failed"])
def test_external_identifier_cannot_use_patient_label_to_bypass_receipts(
        external_claim, mode, receipt_kind):
    patient = "患者目前无明显不适。"
    rows = records(patient)
    ctx = (context() if mode == "v1"
           else validate_context({"receipt_run_id": "test"}))
    receipts = []
    receipt_id = "er_missing"
    if receipt_kind == "failed":
        store = ReceiptStore(ctx, "test/pharmacy")
        row = store.record(
            "clinical_trials_search_skill", {"query": "NCT12345678"},
            {"status": "error", "reason": "api_failure"})
        receipts = store.rows()
        receipt_id = row["receipt_id"]
    claim = {
        "claim_id": "ph_01", "claim": external_claim,
        "citation": "Patient record", "source_core_summary": "患者目前无明显不适",
        "evidence_level": "N/A", "claim_type": "patient_observation",
        "tool_name": None, "evidence_handle": None,
        "evidence_receipt_id": None if receipt_kind == "absent" else receipt_id,
        "verified": False,
    }
    rows[-1]["output"]["pharmacy_citations"] = [claim]
    OncologyPharmacyOutput.model_validate(rows[-1]["output"])
    with evidence_context(ctx):
        findings = validate_review(patient, rows, receipts, ctx)["findings"]
        if receipt_kind in {"absent", "missing"}:
            assert any(row["location"] == "pharmacy_citations.ph_01" for row in findings)
        normalized = graph._normalise_citation("oncology-pharmacy-specialist", claim)
        assert normalized["verified"] is False
        result = graph.node_citation_verify({
            "run_contract_context": ctx,
            "final_report": json.dumps({"claim_citations": [normalized]}),
            "evidence_receipts": receipts,
        })
    verified = json.loads(result["final_report"])["claim_citations"][0]
    assert verified["verified"] is False
    assert compute_egr([verified]) == 0.0


def test_pharmacy_accepts_a_typed_verbatim_patient_observation():
    patient = "患者目前无明显不适。"
    rows = records(patient)
    rows[-1]["output"]["pharmacy_citations"] = [{
        "claim_id": "ph_01", "claim": "患者目前无明显不适",
        "citation": "Patient record", "source_core_summary": "患者目前无明显不适",
        "evidence_level": "N/A", "claim_type": "patient_observation",
        "tool_name": None, "evidence_handle": None,
    }]
    OncologyPharmacyOutput.model_validate(rows[-1]["output"])
    findings = validate_review(patient, rows, [], context())["findings"]
    assert not any(row["location"] == "pharmacy_citations.ph_01" for row in findings)


def test_safety_rule_can_link_a_real_upstream_claim_without_duplicate_retrieval():
    rows = records()
    rows[0]["output"]["oncology_citations"] = [{"claim_id": "cl_7bbd3c0dabd383b1"}]
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "phc09_gbrca", "option_ids": ["o1"], "parameter": "gBRCA",
        "rule_statement": "拟用PARP抑制剂者须提供BRCA1/2检测。",
        "rule_evidence_ids": ["cl_7bbd3c0dabd383b1"],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "discuss testing", "toxicity_adjustment_or_support": "monitor",
    }]
    OncologyPharmacyOutput.model_validate(p)
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    result = validate_review("", rows, [], context())
    assert not any(x["location"] == "eligibility_and_safety.phc09_gbrca" for x in result["findings"])
    p["pharmacy_assessment"]["eligibility_and_safety"][0]["rule_evidence_ids"] = ["cl_missing"]
    OncologyPharmacyOutput.model_validate(p)
    rows[-1]["output"] = p
    assert any("不存在的claim" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])


@pytest.mark.parametrize("field_name", ["drug_safety_disclosures", "clinical_trial_options"])
def test_safety_rule_can_link_a_nested_upstream_claim(field_name):
    rows = records()
    rows[0]["output"][field_name] = [{"citation": {"claim_id": "cl_nested"}}]
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "c1", "option_ids": ["o1"], "parameter": "synthetic",
        "rule_statement": "synthetic", "rule_evidence_ids": ["cl_nested"],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "check", "toxicity_adjustment_or_support": "monitor",
    }]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    assert not any(x["location"] == "eligibility_and_safety.c1"
                   for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows) is not None
    rows[0]["output"]["oncology_citations"] = [{"claim_id": "cl_nested"}]
    assert any("无法确定来源" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows) is None


def test_finding_can_link_a_nested_upstream_claim_without_hiding_duplicates():
    rows = records()
    rows[0]["output"]["drug_safety_disclosures"] = [{
        "citation": {"claim_id": "cl_nested"}}]
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["findings"] = [{
        "finding_id": "f_nested", "kind": "source_plan", "owner": "primary-oncology-specialist",
        "location": "o1", "description": "synthetic source finding",
        "repair_instruction": "resolve the synthetic source",
        "option_ids": ["o1"], "evidence_ids": ["cl_nested"],
    }]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    assert not any(x["location"] == "findings.f_nested"
                   for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows) is not None
    rows[0]["output"]["oncology_citations"] = [{"claim_id": "cl_nested"}]
    assert any(x["location"] == "findings.f_nested" and "无法确定来源" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows) is None


def test_explicit_upstream_citation_marker_is_projected_without_inferring_evidence():
    rows = records()
    rows[0]["output"]["oncology_citations"] = [
        {"claim_id": "cl_7bbd3c0dabd383b1"}, {"claim_id": "cl_d63685da0772a180"}]
    p = pharmacy_output(rows)
    condition = {
        "condition_id": "phc09_gbrca", "option_ids": ["o1"], "parameter": "gBRCA",
        "rule_statement": "拟用药者须检测（见 cl_7bbd3c0dabd383b1）。",
        "rule_evidence_ids": [], "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "discuss testing", "toxicity_adjustment_or_support": "monitor",
    }
    p["pharmacy_assessment"]["eligibility_and_safety"] = [condition]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    result = validate_review("", rows, [], context())
    assert not any(x["location"] == "eligibility_and_safety.phc09_gbrca" for x in result["findings"])
    projected = current_review(rows)["eligibility_and_safety"][0]
    assert projected["rule_evidence_ids"] == ["cl_7bbd3c0dabd383b1"]
    assert p["pharmacy_assessment"]["eligibility_and_safety"][0]["rule_evidence_ids"] == []
    condition["rule_statement"] = "现有材料不足，未见 cl_7bbd3c0dabd383b1 所述推荐正文。"
    assert any("未关联来源claim" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])
    condition["toxicity_adjustment_or_support"] = "MDS/AML风险见 cl_d63685da0772a180；监测血象。"
    assert not any("未关联来源claim" in x["description"]
                   for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows)["eligibility_and_safety"][0]["rule_evidence_ids"] == [
        "cl_d63685da0772a180"]


def test_safety_rule_still_rejects_an_undeclared_local_pharmacy_claim():
    p = pharmacy_output()
    p["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "c1", "option_ids": ["o1"], "parameter": "synthetic",
        "rule_statement": "synthetic", "rule_evidence_ids": ["ph_missing"],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "check", "toxicity_adjustment_or_support": "monitor",
    }]
    with pytest.raises(ValidationError, match="Unknown pharmacy evidence claim_id"):
        OncologyPharmacyOutput.model_validate(p)
    rows = records()
    rows[0]["output"]["oncology_citations"] = [{"claim_id": "ph_missing"}]
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "c1", "option_ids": ["o1"], "parameter": "synthetic",
        "rule_statement": "synthetic", "rule_evidence_ids": ["ph_missing"],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "check", "toxicity_adjustment_or_support": "monitor",
    }]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    assert any("Unknown pharmacy evidence claim_id" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows) is None


@pytest.mark.parametrize("statement", [
    "Do not see cl_real in the submitted evidence.",
    "Cannot see cl_real in the submitted evidence.",
    "I don't see cl_real in the submitted evidence.",
    "I don’t see cl_real in the submitted evidence.",
    "I don‘t see cl_real in the submitted evidence.",
    "Cannot really see cl_real in the submitted evidence.",
    "Do not\nsee cl_real in the submitted evidence.",
    "现有材料不足，没有\n见 cl_real 所述正文。",
    "现有材料不足，没有见 cl_real 所述正文。",
    "现有材料不足，未 见 cl_real 所述正文。",
])
def test_negated_citation_marker_never_becomes_structured_support(statement):
    rows = records()
    rows[0]["output"]["oncology_citations"] = [{"claim_id": "cl_real"}]
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "c1", "option_ids": ["o1"], "parameter": "synthetic",
        "rule_statement": statement, "rule_evidence_ids": [],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "check", "toxicity_adjustment_or_support": "monitor",
    }]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    assert any("未关联来源claim" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows)["eligibility_and_safety"][0]["rule_evidence_ids"] == []


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "container"])
def test_invalid_upstream_option_identity_fails_instead_of_crashing_or_reusing(mutation):
    rows = records()
    option = rows[0]["output"]["systemic_assessment"]["systemic_options"][0]
    if mutation == "missing":
        del option["option_id"]
    elif mutation == "duplicate":
        rows[0]["output"]["systemic_assessment"]["systemic_options"].append(deepcopy(option))
    else:
        rows[0]["output"]["systemic_assessment"]["systemic_options"] = {"o1": option}
    p = pharmacy_output(rows)
    if mutation == "duplicate":
        p["pharmacy_assessment"]["option_reviews"] = p["pharmacy_assessment"]["option_reviews"][:1]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    result = validate_review("", rows, [], context())
    assert any(x["owner"] == "primary-oncology-specialist"
               and any(reason in x["description"] for reason in (
                   "missing_or_invalid_option_id", "duplicate_option_id", "invalid_options_container"))
               for x in result["findings"])
    assert current_review(rows) is None


def test_duplicate_upstream_claim_id_is_not_a_unique_citation_target():
    rows = records()
    rows[0]["output"]["oncology_citations"] = [{"claim_id": "cl_same", "claim": "first"}]
    rows.insert(1, {"agent": "imaging-specialist", "output_id": "test/imaging/0",
                    "source_revision": 0, "status": "success", "extraction_method": "structured_response",
                    "output": {"imaging_citations": [{"claim_id": "cl_same", "claim": "different"}]}})
    p = pharmacy_output(rows)
    p["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "c1", "option_ids": ["o1"], "parameter": "synthetic",
        "rule_statement": "synthetic", "rule_evidence_ids": ["cl_same"],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "check", "toxicity_adjustment_or_support": "monitor",
    }]
    rows[-1]["output"] = p
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    assert any("无法确定来源" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows) is None
    p["pharmacy_assessment"]["eligibility_and_safety"] = []
    p["pharmacy_assessment"]["findings"] = [{
        "finding_id": "f1", "kind": "source_plan", "owner": "primary-oncology-specialist",
        "location": "o1", "description": "ambiguous source", "repair_instruction": "resolve source",
        "option_ids": ["o1"], "evidence_ids": ["cl_same"],
    }]
    rows[-1]["output"] = p
    assert any(x["location"] == "findings.f1" and "无法确定来源" in x["description"]
               for x in validate_review("", rows, [], context())["findings"])
    assert current_review(rows) is None


def test_pharmacy_coverage_cannot_skip_a_current_option():
    rows = records(); rows[-1]["output"]["pharmacy_assessment"]["option_reviews"] = []
    v = validate_review("synthetic", rows, [], context())
    assert any(x["location"] == "option_reviews" for x in v["findings"])


@pytest.mark.parametrize("text,expect", [("NEUT 1.31×10E9/L", True), ("NEUT 40%", False), ("NEUT unknown", False)])
def test_identified_absolute_candidate_conflicts_with_total_missing(text, expect):
    rows = records(); result = validate_review(text, rows, [], context())
    assert any("绝对单位" in x["description"] for x in result["findings"]) is expect
    assert result["clinical_approval"] is False


def test_old_fact_is_not_automatically_a_current_value():
    rows = records(); f = next(x for x in rows[-1]["output"]["pharmacy_assessment"]["fact_checks"] if x["parameter"] == "neutrophils")
    f.update(status="needs_recent_value", source_quote="NEUT 1.31/L", observed_at="2020-01-01")
    result = validate_review("2020-01-01 NEUT 1.31/L", rows, [], context())
    assert not any("完全缺失" in x["description"] for x in result["findings"])
    f["source_quote"] = "fabricated quote"
    assert any("原始病历子串" in x["description"] for x in validate_review("NEUT 1.31/L", rows, [], context())["findings"])


def test_patient_quote_ignores_unicode_whitespace_but_not_clinical_changes():
    rows = records()
    check = next(x for x in rows[-1]["output"]["pharmacy_assessment"]["fact_checks"]
                 if x["parameter"] == "current_medications")
    check["source_quote"] = "替莫唑胺 240mg d1-5 q4w"
    patient = "替莫唑胺\u00a0240mg\u00a0d1-5 q4w"
    result = validate_review(patient, rows, [], context())
    assert not any(x["location"] == "fact_checks.current_medications"
                   and "原始病历子串" in x["description"] for x in result["findings"])
    check["source_quote"] = "替莫唑胺 250mg d1-5 q4w"
    result = validate_review(patient, rows, [], context())
    assert any(x["location"] == "fact_checks.current_medications"
               and "原始病历子串" in x["description"] for x in result["findings"])
    check["status"] = "present"
    check["source_quote"] = "\u00a0"
    result = validate_review(patient, rows, [], context())
    targeted = [x for x in result["findings"] if x["location"] == "fact_checks.current_medications"]
    assert len(targeted) == 1
    assert "缺少原始引句" in targeted[0]["description"]


def test_r23_drug_alias_restores_original_record_spelling_without_revising_claim():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
        canonicalize_pharmacy_fact_quotes,
    )

    original = "阿帕替尼250mg/日+卡瑞丽珠单抗200mg d1+白紫300mg d1 q3w"
    normalized = "阿帕替尼250mg/日+卡瑞利珠单抗200mg d1+白紫300mg d1 q3w"
    output = {
        "pharmacy_assessment": {"fact_checks": []},
        "pharmacy_citations": [{
            "claim_id": "ph_pt_line5",
            "claim": "五线第1周期为阿帕替尼+卡瑞利珠单抗+白蛋白紫杉醇。",
            "citation": "现病史2022-10-31五线段",
            "source_core_summary": normalized,
            "evidence_level": "N/A",
            "claim_type": "patient_observation",
            "citation_type": "patient_record",
            "verification_method": "patient_record",
            "tool_name": None,
        }],
    }
    canonicalized = canonicalize_pharmacy_fact_quotes(
        output, "于2022-10-31行五线第一周期治疗，具体方案为" + original + "。过程顺利。")
    assert canonicalized["pharmacy_citations"][0]["source_core_summary"] == original
    assert canonicalized["pharmacy_citations"][0]["claim"] == output["pharmacy_citations"][0]["claim"]
    assert output["pharmacy_citations"][0]["source_core_summary"] == normalized


def test_drug_alias_quote_recovery_rejects_unlisted_changes_and_ambiguity():
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import resolve_patient_record_quote

    original = "阿帕替尼250mg/日+卡瑞丽珠单抗200mg d1+白紫300mg d1 q3w"
    normalized = "阿帕替尼250mg/日+卡瑞利珠单抗200mg d1+白紫300mg d1 q3w"
    assert resolve_patient_record_quote(
        normalized.replace("白紫", "白蛋白紫杉醇"), original) is None
    assert resolve_patient_record_quote(
        normalized.replace("300mg", "301mg"), original) is None
    assert resolve_patient_record_quote(normalized, original + "。" + original) is None
    assert resolve_patient_record_quote(
        "camrelizumab 200mg",
        "2020：卡瑞利珠单抗200mg；2024：卡瑞丽珠单抗200mg") is None


@pytest.mark.parametrize("wrong_drug,patient", [
    ("trastuzumab", "既往使用德曲妥珠单抗治疗。"),
    ("Herceptin", "既往使用德曲妥珠单抗治疗。"),
    ("trastuzumab", "Prior trastuzumab deruxtecan treatment."),
    ("trastuzumab 200mg", "Prior trastuzumab deruxtecan 200mg treatment."),
    ("曲妥珠单抗", "既往使用德曲妥珠单抗治疗。"),
    ("曲妥珠单抗200mg", "既往使用德曲妥珠单抗200mg治疗。"),
    ("使用德曲妥珠", "既往使用德曲妥珠单抗治疗。"),
    ("原文：“曲妥珠单抗200mg”", "既往使用德曲妥珠单抗200mg治疗。"),
])
def test_quote_alias_recovery_cannot_bind_a_different_drug(wrong_drug, patient):
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
        canonicalize_pharmacy_fact_quotes,
    )

    rows = records(patient)
    rows[-1]["output"]["pharmacy_citations"].append({
        "claim_id": "ph_wrong_drug",
        "claim": "Patient received a prior antibody treatment.",
        "citation": "patient record",
        "source_core_summary": wrong_drug,
        "evidence_level": "N/A",
        "claim_type": "patient_observation",
        "citation_type": "patient_record",
        "verification_method": "patient_record",
        "tool_name": None,
    })
    fact = next(row for row in rows[-1]["output"]["pharmacy_assessment"]["fact_checks"]
                if row["parameter"] == "current_medications")
    fact.update(status="present", source_quote=wrong_drug)
    rows[-1]["output"] = canonicalize_pharmacy_fact_quotes(
        rows[-1]["output"], patient)
    claim = next(row for row in rows[-1]["output"]["pharmacy_citations"]
                 if row["claim_id"] == "ph_wrong_drug")
    assert claim["source_core_summary"] == wrong_drug
    canonicalized_fact = next(
        row for row in rows[-1]["output"]["pharmacy_assessment"]["fact_checks"]
        if row["parameter"] == "current_medications")
    assert canonicalized_fact["source_quote"] == wrong_drug
    result = validate_review(patient, rows, [], context())
    assert any(row["location"] == "pharmacy_citations.ph_wrong_drug"
               for row in result["findings"])
    assert any(row["location"] == "fact_checks.current_medications"
               for row in result["findings"])


def test_actual_tool_receipt_roundtrip_and_no_network_replay(monkeypatch):
    ctx = context(); store = ReceiptStore(ctx, "test/primary")
    def fetch_evidence_passage(corpus_id: str, start_line: int = 1, end_line: int = 2):
        return json.dumps({"status": "success", "hits": [{"text": "synthetic source"}]})
    ctx["_receipt_store"] = store
    with evidence_context(ctx):
        result = json.loads(bind_evidence_tool(fetch_evidence_passage, ctx)("doc"))
        rid = result["evidence_receipt_id"]
        assert validate_receipt(store.get(rid), ctx)
        assert json.loads(fetch_evidence_receipt(rid, 0, 10))["continuation_offset"] == 10
        claim = {"claim_id": "ph_1", "evidence_receipt_id": rid, "claim": "source", "citation": "Local guideline synthetic", "tool_name": "invented", "tool_args_json": "{}"}
        checked, ok, failed, _ = verify_citations([claim], evidence_receipts=store.new_rows())
        assert ok == 1 and failed == 0
        assert checked[0]["tool_name"] == "fetch_evidence_passage"
        assert json.loads(checked[0]["tool_args_json"])["end_line"] == 2


def test_label_receipt_section_view_preserves_original_quality_and_hash():
    ctx = context(); store = ReceiptStore(ctx, "test/pharmacy"); ctx["_receipt_store"] = store
    row = store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, json.dumps({"status": "partial",
        "retrieval_status": "partial_content", "safety_sections": {"dosage_administration": "dose body", "adverse_reactions": "a" * 20000}}))
    with evidence_context(ctx):
        result = json.loads(fetch_evidence_receipt(row["receipt_id"], section="dosage_administration"))
        assert result["text"] == "dose body"
        assert result["original_retrieval_status"] == "partial_content"
        assert result["result_sha256"] == row["result_sha256"]
        bad = json.loads(fetch_evidence_receipt(row["receipt_id"], section="../.env"))
        assert bad["reason"] == "section_not_in_receipt"


def test_matching_executed_arguments_never_replace_a_missing_handle():
    from core.evidence_receipts import bind_claim_receipts
    ctx = context(); store = ReceiptStore(ctx, "test/pharmacy"); ctx["_receipt_store"] = store
    args = {"drug_name": "synthetic", "expected_route": "", "required_sections": "dosage_administration,warnings_precautions"}
    store.record("pharmacy_label_lookup", args, '{"status":"error"}')
    claims = [
        {"tool_name": "pharmacy_label_lookup", "tool_args": {"drug_name": "synthetic"}},
        {"tool_name": "pharmacy_label_lookup", "tool_args": {"drug_name": "different"}},
    ]
    store.record("pharmacy_label_lookup", args, '{"status":"error","reason":"different actual result"}')
    claims.append({"tool_name": "pharmacy_label_lookup", "tool_args": {"drug_name": "synthetic"}})
    findings = bind_claim_receipts(claims, store.new_rows(), ctx)
    assert [finding["reason"] for finding in findings] == ["missing_execution_handle"] * 3
    assert all(not claim.get("evidence_receipt_id") for claim in claims)


@pytest.mark.parametrize("mutation", ["hash", "body", "scope", "unknown"])
def test_forged_or_cross_run_receipt_fails(mutation):
    ctx = context(); row = ReceiptStore(ctx, "test/pharmacy").record("fetch_evidence_passage", {"corpus_id": "doc"}, '{"hits":[{"text":"source"}]}')
    if mutation == "hash": row["result_sha256"] = "0" * 64
    if mutation == "body": row["result_json"] = "changed"
    if mutation == "scope": ctx["receipt_run_id"] = "different-run"
    if mutation == "unknown": row["receipt_id"] = "er_unknown"
    assert not validate_receipt(row, ctx)


def test_unperformed_lookup_cannot_be_declared_complete():
    rows = records(); a = rows[-1]["output"]["pharmacy_assessment"]
    a["evidence_obligations"] = [{"obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "synthetic",
        "purpose": "safety", "status": "fulfilled", "receipt_ids": [], "explanation": "self reported"}]
    result = validate_review("synthetic", rows, [], context())
    assert any("自报取证完成" in x["description"] for x in result["findings"])


def test_declared_but_unattempted_evidence_work_is_an_independent_finding():
    rows = records(); a = rows[-1]["output"]["pharmacy_assessment"]
    a["evidence_obligations"] = [{"obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "synthetic",
        "purpose": "safety", "status": "not_attempted", "receipt_ids": [], "explanation": "deferred"}]
    result = validate_review("", rows, [], context())
    assert any("尚未执行" in x["description"] for x in result["findings"])
    assert next(x for x in result["findings"] if "尚未执行" in x["description"])[
        "closure_policy"] == "clinical_review"


def test_unaliased_source_identity_and_read_sections_do_not_create_cascade_tasks():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    parent = store.record("pharmacy_label_lookup", {"drug_name": "sacituzumab govitecan"}, json.dumps({
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "sacituzumab govitecan",
                     "active_ingredients": ["SACITUZUMAB GOVITECAN"], "route": "intravenous"},
        "safety_sections": {"dosage_administration": "dose", "warnings_precautions": "warnings"}}))
    with evidence_context({**ctx, "_receipt_store": store}):
        for section in ("dosage_administration", "warnings_precautions"):
            fetch_evidence_receipt(receipt_handle(parent) + ":section:" + section)
    reads = store.rows()[-2:]
    receipts = [parent, *reads]
    rows = records(); rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "sacituzumab govitecan",
        "canonical_drug": "sacituzumab govitecan", "expected_route": "iv",
        "required_sections": ["dosage_administration", "warnings_precautions"],
        "purpose": "safety", "status": "fulfilled",
        "receipt_ids": [row["receipt_id"] for row in reads], "explanation": "read source sections"}]
    result = validate_review("", rows, receipts, ctx)
    assert not any("身份不匹配" in x["description"] or "必需标签章节" in x["description"]
                   for x in result["findings"])


def test_real_pemetrexed_title_and_short_read_handles_satisfy_obligation():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    sections = {name: name + " body" for name in (
        "dosage_administration", "warnings_precautions", "contraindications",
        "drug_interactions", "special_populations")}
    parent = store.record("pharmacy_label_lookup", {
        "drug_name": "pemetrexed", "expected_route": "intravenous", "jurisdiction": "US",
        "required_sections": "dosage_administration,special_populations,drug_interactions,warnings_precautions",
    }, json.dumps({
        "status": "success", "retrieval_status": "content_available", "missing_sections": [],
        "identity": {"canonical_name": "pemetrexed", "active_ingredients": [],
                     "route": "intravenous", "jurisdiction": "US",
                     "product": "PEMETREXED (PEMETREXED DISODIUM) INJECTION, POWDER, "
                                "LYOPHILIZED, FOR SOLUTION [SAGENT PHARMACEUTICALS]"},
        "safety_sections": sections}))
    with evidence_context({**ctx, "_receipt_store": store}):
        for section in sections:
            fetch_evidence_receipt(receipt_handle(parent) + ":section:" + section)
    reads = [row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt"]
    rows = records()
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
        "drug_name": "pemetrexed", "route": "IV", "status": "current"}]
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "label implementation and safety", "option_ids": ["o1"],
        "component_names": ["pemetrexed"], "evidence_ids": [], "support": "not_applicable",
        "patient_applicability": "synthetic", "limitations_and_next_step": "synthetic"}]
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
        "canonical_drug": "pemetrexed", "regimen_components": ["pemetrexed"],
        "expected_route": "iv", "jurisdiction": "US", "required_sections": list(sections),
        "purpose": "safety", "status": "fulfilled",
        "receipt_ids": [receipt_handle(row) for row in reads],
        "explanation": "read every required section"}]
    result = validate_review("", rows, store.rows(), ctx)
    assert result["status"] == "clear"
    from core.run_artifacts import stable_pharmacy_admission
    admission = stable_pharmacy_admission({
        "run_contract_context": {**ctx, "pharmacy_execution_mode": "stable_v1"},
        "patient_input": "", "sa_outputs": rows, "evidence_receipts": store.rows()})
    assert admission["current"] is True


def test_repeated_keytruda_formulations_satisfy_production_review():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    parent = store.record("pharmacy_label_lookup", {
        "drug_name": "pembrolizumab", "expected_route": "intravenous", "jurisdiction": "US",
        "required_sections": "warnings_precautions",
    }, json.dumps({
        "status": "success", "retrieval_status": "content_available", "missing_sections": [],
        "identity": {"canonical_name": "pembrolizumab", "active_ingredients": ["PEMBROLIZUMAB"],
                     "route": "intravenous", "jurisdiction": "US",
                     "product": "KEYTRUDA (PEMBROLIZUMAB) INJECTION, POWDER, LYOPHILIZED, "
                                "FOR SOLUTION KEYTRUDA (PEMBROLIZUMAB) INJECTION, SOLUTION "
                                "[MERCK SHARP & DOHME LLC]"},
        "safety_sections": {"warnings_precautions": "immune-mediated warnings"}}))
    with evidence_context({**ctx, "_receipt_store": store}):
        fetch_evidence_receipt(receipt_handle(parent) + ":section:warnings_precautions")
    read = store.rows()[-1]
    rows = records()
    component_name = "帕博利珠单抗 (pembrolizumab)（条件性组件）"
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
        "drug_name": component_name, "route": "IV", "status": "current"}]
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
        "clinical_question": "label safety", "option_ids": ["o1"],
        "component_names": [component_name], "evidence_ids": [], "support": "direct",
        "patient_applicability": "synthetic", "limitations_and_next_step": "synthetic"}]
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pembrolizumab",
        "canonical_drug": "pembrolizumab", "regimen_components": [component_name],
        "expected_route": "iv", "jurisdiction": "US", "required_sections": ["warnings_precautions"],
        "purpose": "safety", "status": "fulfilled", "receipt_ids": [receipt_handle(read)],
        "explanation": "read warnings"}]
    result = validate_review("", rows, store.rows(), ctx)
    assert result["status"] == "clear"
    from core.run_artifacts import stable_pharmacy_admission
    admission = stable_pharmacy_admission({
        "run_contract_context": {**ctx, "pharmacy_execution_mode": "stable_v1"},
        "patient_input": "", "sa_outputs": rows, "evidence_receipts": store.rows()})
    assert admission["current"] is True
    for qualifier in ("CISPLATIN INJECTION", "CISPLATIN 100 MG", "CISPLATIN100MG",
                      "顺铂100mg", "NIVOLUMAB100MG", "IRESSA TABLETS", "吉非替尼片"):
        component_name = f"pembrolizumab（{qualifier}）"
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
            "drug_name": component_name, "route": "IV", "status": "current"}]
        rows[-1]["output"] = pharmacy_output(rows)
        rows[-1]["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
            "clinical_question": "conflicting qualifier", "option_ids": ["o1"],
            "component_names": [component_name], "evidence_ids": [], "support": "direct",
            "patient_applicability": "synthetic", "limitations_and_next_step": "synthetic"}]
        rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": component_name,
            "canonical_drug": "pembrolizumab", "regimen_components": [component_name],
            "expected_route": "iv", "jurisdiction": "US", "required_sections": ["warnings_precautions"],
            "purpose": "safety", "status": "fulfilled", "receipt_ids": [receipt_handle(read)],
            "explanation": "conflicting qualifier must fail"}]
        result = validate_review("", rows, store.rows(), ctx)
        assert any("身份不匹配" in finding["description"] for finding in result["findings"])


def test_contradictory_label_identity_cannot_pass_production_review():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    identities = [
        {"generic_names": ["PEMETREXED"], "product": "PEMETREXED AND CISPLATIN"},
        {"generic_names": ["PEMETREXED"], "product": "NOT PEMETREXED"},
        {"active_ingredients": ["PEMETREXED"], "product": "PEMETREXED AND CISPLATIN"},
        {"active_ingredients": ["PEMETREXED"], "product": "NOT PEMETREXED"},
        {"product": "PEMETREXED [CISPLATIN PHARMACEUTICALS]"},
        {"active_ingredients": ["PEMETREXED"], "product": "PEMETREXED VINORELBINE INJECTION"},
        {"generic_names": ["PEMETREXED"], "product": "PEMETREXED VINORELBINE INJECTION"},
        {"active_ingredients": ["OSIMERTINIB"],
         "product": "TAGRISSO (OSIMERTINIB) GEFITINIB TABLET, FILM COATED "
                    "[ASTRAZENECA PHARMACEUTICALS LP]", "canonical_name": "osimertinib"},
        {"active_ingredients": ["OSIMERTINIB"],
         "product": "TAGRISSO-GEFITINIB (OSIMERTINIB) TABLET, FILM COATED "
                    "[ASTRAZENECA PHARMACEUTICALS LP]", "canonical_name": "osimertinib"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "KEYTRUDA (CISPLATIN) INJECTION [MERCK SHARP & DOHME LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "GEFITINIB (PEMBROLIZUMAB) INJECTION [MERCK SHARP & DOHME LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "KEYTRUDA (PEMBROLIZUMAB) INJECTION [GEFITINIB LLC]"},
        {"generic_names": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "CISPLATIN INJECTION [MERCK SHARP & DOHME LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "cisplatin",
         "target_name": "pembrolizumab",
         "product": "KEYTRUDA (PEMBROLIZUMAB) INJECTION [MERCK SHARP & DOHME LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "generic_names": ["CISPLATIN"],
         "canonical_name": "pembrolizumab", "target_name": "pembrolizumab",
         "product": "KEYTRUDA (PEMBROLIZUMAB) INJECTION [MERCK SHARP & DOHME LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "NIVOLUMAB INJECTION [MERCK SHARP & DOHME LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "KEYTRUDA (PEMBROLIZUMAB) INJECTION [NIVOLUMAB LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "KEYTRUDA (PEMBROLIZUMAB) INJECTION [NIVOLUMAB BIOTECH LLC]"},
        {"active_ingredients": ["PEMBROLIZUMAB"], "canonical_name": "pembrolizumab",
         "product": "KEYTRUDA (PEMBROLIZUMAB) INJECTION [NIVOLUMAB HEALTHCARE LLC]"},
    ]
    for identity_spec in identities:
        identity = dict(identity_spec)
        target = identity.pop("target_name", identity.get("canonical_name", "pemetrexed"))
        ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
        store = ReceiptStore(ctx, "test/pharmacy")
        parent = store.record("pharmacy_label_lookup", {"drug_name": "pemetrexed"}, json.dumps({
            "status": "success", "retrieval_status": "content_available",
            "identity": {"canonical_name": "pemetrexed", "route": "intravenous", **identity},
            "safety_sections": {"warnings_precautions": "warnings"}}))
        with evidence_context({**ctx, "_receipt_store": store}):
            fetch_evidence_receipt(receipt_handle(parent) + ":section:warnings_precautions")
        read = store.rows()[-1]
        rows = records()
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
            "drug_name": target, "route": "IV", "status": "current"}]
        rows[-1]["output"] = pharmacy_output(rows)
        rows[-1]["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
            "clinical_question": "identity consistency", "option_ids": ["o1"],
            "component_names": [target], "evidence_ids": [], "support": "not_applicable",
            "patient_applicability": "synthetic", "limitations_and_next_step": "synthetic"}]
        rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": target,
            "canonical_drug": target, "regimen_components": [target], "required_sections": ["warnings_precautions"],
            "purpose": "safety", "status": "fulfilled", "receipt_ids": [receipt_handle(read)],
            "explanation": "contradictory identity must fail"}]
        result = validate_review("", rows, store.rows(), ctx)
        assert any("身份不匹配" in row["description"] for row in result["findings"])
        from core.run_artifacts import stable_pharmacy_admission
        admission = stable_pharmacy_admission({
            "run_contract_context": {**ctx, "pharmacy_execution_mode": "stable_v1"},
            "patient_input": "", "sa_outputs": rows, "evidence_receipts": store.rows()})
        assert admission["current"] is False


@pytest.mark.parametrize("status,closure_policy", [
    ("partial_content", "clinical_review"),
    ("fulfilled", "mechanical_absence"),
])
def test_partial_identity_limitation_requires_clinical_review_not_fake_completion(
        status, closure_policy):
    from skills.evidence_reliability.scripts.handoff import receipt_handle

    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    parent = store.record("pharmacy_label_lookup", {"drug_name": "cisplatin"}, json.dumps({
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "cisplatin", "active_ingredients": ["CISPLATIN"],
                     "route": "intravenous"},
        "safety_sections": {"dosage_administration": "dose"}}))
    with evidence_context({**ctx, "_receipt_store": store}):
        fetch_evidence_receipt(receipt_handle(parent) + ":section:dosage_administration")
    read = store.rows()[-1]
    rows = records()
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
        "drug_name": "carboplatin", "route": "IV", "status": "current"}]
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
        "canonical_drug": "carboplatin", "regimen_components": ["carboplatin"],
        "expected_route": "iv", "required_sections": ["dosage_administration"],
        "purpose": "implementation", "status": status,
        "receipt_ids": [receipt_handle(read)],
        "explanation": "The wrong-drug limitation is explicitly disclosed; never self-fulfilled."}]
    result = validate_review("", rows, store.rows(), ctx)
    identity = next(row for row in result["findings"] if "身份不匹配" in row["description"])
    assert identity["closure_policy"] == closure_policy


def test_explicit_upstream_route_cannot_be_omitted_to_accept_another_route():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    parent = store.record("pharmacy_label_lookup", {"drug_name": "pemetrexed"}, json.dumps({
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "pemetrexed", "active_ingredients": ["PEMETREXED"],
                     "route": "oral"},
        "safety_sections": {"dosage_administration": "dose"}}))
    with evidence_context({**ctx, "_receipt_store": store}):
        fetch_evidence_receipt(receipt_handle(parent) + ":section:dosage_administration")
    read = store.rows()[-1]
    rows = records()
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
        "drug_name": "pemetrexed", "route": "IV", "status": "current"}]
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
        "canonical_drug": "pemetrexed", "expected_route": None,
        "required_sections": ["dosage_administration"], "purpose": "implementation",
        "status": "fulfilled", "receipt_ids": [receipt_handle(read)],
        "explanation": "upstream IV must constrain this task"}]
    result = validate_review("", rows, store.rows(), ctx)
    assert any("身份不匹配" in row["description"] for row in result["findings"])
    from core.run_artifacts import stable_pharmacy_admission
    admission = stable_pharmacy_admission({
        "run_contract_context": {**ctx, "pharmacy_execution_mode": "stable_v1"},
        "patient_input": "", "sa_outputs": rows, "evidence_receipts": store.rows()})
    assert admission["current"] is False


def test_obligation_drug_must_belong_to_selected_source_option():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    parent = store.record("pharmacy_label_lookup", {"drug_name": "pemetrexed"}, json.dumps({
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "pemetrexed", "active_ingredients": ["PEMETREXED"],
                     "route": "oral"},
        "safety_sections": {"dosage_administration": "dose"}}))
    with evidence_context({**ctx, "_receipt_store": store}):
        fetch_evidence_receipt(receipt_handle(parent) + ":section:dosage_administration")
    read = store.rows()[-1]
    rows = records()
    options = rows[0]["output"]["systemic_assessment"]["systemic_options"]
    options[0]["components"] = [{"drug_name": "cisplatin", "route": "IV", "status": "current"}]
    second = deepcopy(options[0]); second["option_id"] = "o2"
    second["components"] = [{"drug_name": "pemetrexed", "route": "oral", "status": "current"}]
    options.append(second)
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [
        {"clinical_question": "component ownership", "option_ids": [option["option_id"]],
         "component_names": [option["components"][0]["drug_name"]], "evidence_ids": [],
         "support": "not_applicable", "patient_applicability": "synthetic",
         "limitations_and_next_step": "synthetic"} for option in options]
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
        "canonical_drug": "pemetrexed", "regimen_components": ["pemetrexed"],
        "expected_route": None, "required_sections": ["dosage_administration"],
        "purpose": "implementation", "status": "fulfilled", "receipt_ids": [receipt_handle(read)],
        "explanation": "pemetrexed belongs to o2, not selected o1"}]
    result = validate_review("", rows, store.rows(), ctx)
    assert any("方案组件归属" in row["description"] for row in result["findings"])
    from core.run_artifacts import stable_pharmacy_admission
    admission = stable_pharmacy_admission({
        "run_contract_context": {**ctx, "pharmacy_execution_mode": "stable_v1"},
        "patient_input": "", "sa_outputs": rows, "evidence_receipts": store.rows()})
    assert admission["current"] is False
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"][0]["option_ids"] = ["o1", "o2"]
    result = validate_review("", rows, store.rows(), ctx)
    assert any("方案组件归属" in row["description"] for row in result["findings"])
    admission = stable_pharmacy_admission({
        "run_contract_context": {**ctx, "pharmacy_execution_mode": "stable_v1"},
        "patient_input": "", "sa_outputs": rows, "evidence_receipts": store.rows()})
    assert admission["current"] is False


def test_unknown_source_route_does_not_reject_matching_label():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    for source_route in (None, "unknown", "未知"):
        ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
        store = ReceiptStore(ctx, "test/pharmacy")
        parent = store.record("pharmacy_label_lookup", {"drug_name": "pemetrexed"}, json.dumps({
            "status": "success", "retrieval_status": "content_available",
            "identity": {"canonical_name": "pemetrexed", "active_ingredients": ["PEMETREXED"],
                         "route": "intravenous"},
            "safety_sections": {"dosage_administration": "dose"}}))
        with evidence_context({**ctx, "_receipt_store": store}):
            fetch_evidence_receipt(receipt_handle(parent) + ":section:dosage_administration")
        read = store.rows()[-1]
        rows = records()
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
            "drug_name": "pemetrexed", "route": source_route, "status": "current"}]
        rows[-1]["output"] = pharmacy_output(rows)
        rows[-1]["output"]["pharmacy_assessment"]["evidence_support_matrix"] = [{
            "clinical_question": "route disclosure", "option_ids": ["o1"],
            "component_names": ["pemetrexed"], "evidence_ids": [], "support": "not_applicable",
            "patient_applicability": "synthetic", "limitations_and_next_step": "synthetic"}]
        rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
            "canonical_drug": "pemetrexed", "regimen_components": ["pemetrexed"],
            "expected_route": None, "required_sections": ["dosage_administration"],
            "purpose": "implementation", "status": "fulfilled", "receipt_ids": [receipt_handle(read)],
            "explanation": "unknown source route is not a conflicting route"}]
        result = validate_review("", rows, store.rows(), ctx)
        assert not any(row["location"] == "evidence_obligations.e" for row in result["findings"])


def test_unsourced_rule_cannot_move_into_toxicity_field():
    rows = records()
    rows[-1]["output"]["pharmacy_assessment"]["eligibility_and_safety"] = [{
        "condition_id": "c1", "option_ids": ["o1"], "parameter": "ANC",
        "rule_statement": None, "rule_evidence_ids": [],
        "patient_fact": {"statement": "unknown", "value": "unknown"},
        "prerequisite_action": "Start treatment now.",
        "toxicity_adjustment_or_support": "Hold treatment when ANC is below 1.5 × 10^9/L."}]
    result = validate_review("", rows, [], context())
    assert any(row["location"] == "eligibility_and_safety.c1"
               and "未关联来源claim" in row["description"] for row in result["findings"])
    from core.run_artifacts import stable_pharmacy_admission
    admission = stable_pharmacy_admission({
        "run_contract_context": {**context(), "pharmacy_execution_mode": "stable_v1"},
        "patient_input": "", "sa_outputs": rows, "evidence_receipts": []})
    assert admission["current"] is False
    condition = rows[-1]["output"]["pharmacy_assessment"]["eligibility_and_safety"][0]
    condition["toxicity_adjustment_or_support"] = ""
    result = validate_review("", rows, [], context())
    assert any(row["location"] == "eligibility_and_safety.c1"
               and "未关联来源claim" in row["description"] for row in result["findings"])


def test_unresolved_identity_does_not_cascade_into_a_section_read_finding():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    parent = store.record("pharmacy_label_lookup", {"drug_name": "unregistered"}, json.dumps({
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "unregistered", "route": "intravenous"},
        "safety_sections": {"warnings_precautions": "warnings"}}))
    with evidence_context({**ctx, "_receipt_store": store}):
        fetch_evidence_receipt(receipt_handle(parent) + ":section:warnings_precautions")
    read = store.rows()[-1]
    rows = records(); rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "unregistered",
        "expected_route": "iv", "required_sections": ["warnings_precautions"],
        "purpose": "safety", "status": "fulfilled", "receipt_ids": [read["receipt_id"]],
        "explanation": "query echo is not source identity"}]
    result = validate_review("", rows, [parent, *store.rows()[-1:]], ctx)
    assert sum("身份不匹配" in x["description"] for x in result["findings"]) == 1
    assert not any("必需标签章节" in x["description"] for x in result["findings"])


def test_normalization_metadata_does_not_fulfill_a_safety_obligation():
    ctx = context(); row = ReceiptStore(ctx, "test/pharmacy").record("normalize_drug_name_skill",
        {"drug_name": "synthetic"}, '{"status":"success","canonical_name":"synthetic"}')
    rows = records(); a = rows[-1]["output"]["pharmacy_assessment"]
    a["evidence_obligations"] = [{"obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "synthetic",
        "purpose": "safety", "status": "fulfilled", "receipt_ids": [row["receipt_id"]], "explanation": "metadata only"}]
    result = validate_review("", rows, [row], ctx)
    assert any("证据正文" in x["description"] for x in result["findings"])


def test_policy_block_has_an_execution_receipt_and_never_calls_the_tool():
    ctx = {**context(), "evidence_policy": "doctor_collection_only"}
    store = ReceiptStore(ctx, "test/pharmacy"); ctx["_receipt_store"] = store
    def pharmacy_label_lookup(drug_name: str):
        pytest.fail("policy-blocked network tool must not execute")
    with evidence_context(ctx):
        result = json.loads(bind_evidence_tool(pharmacy_label_lookup, ctx)("synthetic"))
    assert result["status"] == "blocked_by_policy"
    assert validate_receipt(store.get(result["evidence_receipt_id"]), ctx)


def test_another_drugs_label_cannot_fulfil_a_named_drug_obligation():
    ctx = context(); store = ReceiptStore(ctx, "test/pharmacy")
    row = store.record("pharmacy_label_lookup", {"drug_name": "carboplatin"},
                       '{"status":"success","retrieval_status":"content_available"}')
    rows = records(); rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
        "purpose": "safety", "status": "fulfilled", "receipt_ids": [row["receipt_id"]], "explanation": "wrong label"}]
    result = validate_review("", rows, [row], ctx)
    assert any("药物不匹配" in f["description"] for f in result["findings"])


def test_non_drug_hold_monitoring_does_not_require_a_label_identity():
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    row = ReceiptStore(ctx, "test/pharmacy").record(
        "fetch_evidence_passage", {"corpus_id": "synthetic"},
        '{"status":"success","retrieval_status":"content_available","hits":[{"text":"recovery threshold"}]}')
    rows = records()
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0].update(
        action="hold", components=[{
            "drug_name": "暂缓系统治疗（o1）", "component_kind": "non_drug_placeholder",
            "route": None, "status": "held",
        }])
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "phob_hold", "option_ids": ["o1"],
        "drug_or_regimen": "暂缓系统治疗（o1）执行阈值", "purpose": "monitoring",
        "status": "fulfilled", "canonical_drug": None, "expected_route": None,
        "regimen_components": [], "required_sections": [],
        "receipt_ids": [row["receipt_id"]], "explanation": "read monitoring source"}]
    result = validate_review("", rows, [row], ctx)
    assert not any(x["location"] == "evidence_obligations.phob_hold"
                   and "身份不匹配" in x["description"] for x in result["findings"])


def test_monitoring_purpose_does_not_bypass_identity_for_a_drug_option():
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    row = ReceiptStore(ctx, "test/pharmacy").record(
        "pharmacy_label_lookup", {"drug_name": "carboplatin"}, json.dumps({
            "status": "success", "retrieval_status": "content_available",
            "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"]}}))
    rows = records()
    rows[0]["output"]["systemic_assessment"]["systemic_options"][0].update(
        action="contingent", components=[{"drug_name": "pemetrexed"}])
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
        "canonical_drug": "pemetrexed", "purpose": "monitoring", "status": "fulfilled",
        "receipt_ids": [row["receipt_id"]], "explanation": "wrong label"}]
    result = validate_review("", rows, [row], ctx)
    assert any("身份不匹配" in f["description"] for f in result["findings"])
    option = rows[0]["output"]["systemic_assessment"]["systemic_options"][0]
    option.update(action="hold", components=[{
            "drug_name": "暂缓系统治疗（o1）", "component_kind": "non_drug_placeholder",
            "route": None, "status": "held",
        }])
    rows[-1]["output"] = pharmacy_output(rows)
    rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "pemetrexed",
        "purpose": "monitoring", "status": "fulfilled",
        "receipt_ids": [row["receipt_id"]], "explanation": "drug name is not a non-drug hold label"}]
    result = validate_review("", rows, [row], ctx)
    assert any("身份不匹配" in f["description"] for f in result["findings"])


def test_no_hits_is_not_policy_blocking_in_standard_mode():
    ctx = context(); rows = records()
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "synthetic",
        "purpose": "safety", "status": "blocked_by_policy", "receipt_ids": [], "explanation": "no_hits"}]
    result = validate_review("", rows, [], ctx)
    assert any("策略阻断" in f["description"] for f in result["findings"])


def test_cutoff_policy_block_still_requires_its_execution_receipt():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0",
                            "knowledge_cutoff": "2026-10-20"})
    row = ReceiptStore(ctx, "test/pharmacy").record(
        "pharmacy_label_lookup", {"drug_name": "carboplatin"}, json.dumps({
            "status": "blocked_by_policy", "retrieval_status": "error",
            "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
            "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"],
                         "route": "intravenous", "source_version": "20261109"},
            "safety_sections": {}}))
    rows = records()
    obligation = {
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
        "purpose": "implementation", "status": "blocked_by_policy",
        "receipt_ids": [receipt_handle(row)], "explanation": "label version is after cutoff"}
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [obligation]
    result = validate_review("", rows, [row], ctx)
    assert not any(f["location"] == "evidence_obligations.e"
                   and "策略阻断" in f["description"] for f in result["findings"])
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        **obligation, "receipt_ids": []}]
    result = validate_review("", rows, [row], ctx)
    assert any(f["location"] == "evidence_obligations.e"
               and "策略阻断" in f["description"] for f in result["findings"])


def test_execution_status_receipts_are_relevant_complete_and_current_specialist_owned():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0",
                            "knowledge_cutoff": "2026-10-20"})
    store = ReceiptStore(ctx, "test/pharmacy")

    def blocked(drug, target_store=store, tool="pharmacy_label_lookup"):
        args = {"drug_name": drug} if tool == "pharmacy_label_lookup" else {"query": drug}
        return target_store.record(tool, args, json.dumps({
            "status": "blocked_by_policy", "retrieval_status": "error",
            "reason": "label_date_outside_or_unknown_at_knowledge_cutoff",
            "identity": {"canonical_name": drug, "active_ingredients": [drug.upper()],
                         "route": "intravenous"},
            "safety_sections": {}}))

    carboplatin = blocked("carboplatin")
    cisplatin = blocked("cisplatin")
    unrelated = blocked("carboplatin", tool="pubmed_search_skill")
    foreign = blocked("carboplatin", ReceiptStore(ctx, "test/other"))

    def findings_for(receipt_ids, receipt_rows, status="blocked_by_policy"):
        rows = records()
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [{
            "drug_name": "carboplatin", "route": "intravenous", "status": "current"}]
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
            "canonical_drug": "carboplatin", "purpose": "implementation", "status": status,
            "receipt_ids": receipt_ids, "explanation": "synthetic execution state"}]
        return validate_review("", rows, receipt_rows, ctx)["findings"]

    good_handle = receipt_handle(carboplatin)
    assert not any(f["location"] == "evidence_obligations.e"
                   for f in findings_for([good_handle], [carboplatin]))
    for receipt_ids, receipt_rows in (
            ([receipt_handle(cisplatin)], [cisplatin]),
            ([receipt_handle(unrelated)], [unrelated]),
            ([receipt_handle(foreign)], [foreign]),
            ([good_handle, "er_forged"], [carboplatin]),
            ([good_handle + ":section:dosage_administration"], [carboplatin])):
        assert any(f["location"] == "evidence_obligations.e"
                   for f in findings_for(receipt_ids, receipt_rows))

    for status in ("attempted_failed", "partial_content"):
        assert any(f["location"] == "evidence_obligations.e"
                   for f in findings_for([], [], status))
        assert any(f["location"] == "evidence_obligations.e"
                   for f in findings_for([good_handle], [carboplatin], status))

    partial = store.record("pharmacy_label_lookup", {"drug_name": "carboplatin"}, json.dumps({
        "status": "partial", "retrieval_status": "partial_content",
        "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"],
                     "route": "intravenous"},
        "safety_sections": {"dosage_administration": "synthetic partial body"}}))
    assert not any(f["location"] == "evidence_obligations.e"
                   for f in findings_for([receipt_handle(partial)], [partial], "partial_content"))

    error = store.record("pharmacy_label_lookup", {"drug_name": "carboplatin"}, json.dumps({
        "status": "error", "retrieval_status": "error", "reason": "timeout",
        "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"],
                     "route": "intravenous"},
        "safety_sections": {}}))
    assert not any(f["location"] == "evidence_obligations.e"
                   for f in findings_for([receipt_handle(error)], [error], "attempted_failed"))


def test_execution_matching_supports_alternative_drugs_and_interaction_pairs():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")

    def obligation(drug_or_regimen, components, purpose, status, receipts, route=None):
        rows = records()
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"],
            "drug_or_regimen": drug_or_regimen, "canonical_drug": None,
            "regimen_components": components, "expected_route": route,
            "purpose": purpose, "status": status,
            "receipt_ids": [receipt_handle(row) for row in receipts],
            "explanation": "synthetic execution state"}]
        return validate_review("", rows, store.rows(), ctx)["findings"]

    platinum = [store.record("pharmacy_label_lookup", {
        "drug_name": drug, "expected_route": "intravenous"}, json.dumps({
            "status": "blocked_by_policy", "retrieval_status": "error",
            "identity": {"canonical_name": drug, "active_ingredients": [drug.upper()],
                         "route": "intravenous", "product": product},
            "safety_sections": {}})) for drug, product in (
                ("carboplatin", "KYXATA (CARBOPLATIN) INJECTION [NEW PHARMA, LLC]"),
                ("cisplatin", "AXYCIS (CISPLATIN) INJECTION [NEW PHARMA, LLC]"))]
    assert not any(f["location"] == "evidence_obligations.e" for f in obligation(
        "卡铂或顺铂（含铂骨架，择一）", ["卡铂或顺铂（含铂骨架，择一）"],
        "implementation", "blocked_by_policy", platinum, "intravenous"))

    interaction = store.record("drug_interaction_skill", {
        "drug_a": "osimertinib", "drug_b": "dexamethasone"}, json.dumps({
            "status": "error", "interaction_status": "unknown", "source_text": "network failure"}))
    assert not any(f["location"] == "evidence_obligations.e" for f in obligation(
        "osimertinib + dexamethasone", ["奥希替尼 (osimertinib)", "地塞米松（预处理）"],
        "interaction", "attempted_failed", [interaction], "oral"))
    assert any(f["location"] == "evidence_obligations.e" for f in obligation(
        "osimertinib + dexamethasone", ["奥希替尼 (osimertinib)", "地塞米松（预处理）"],
        "safety", "attempted_failed", [interaction], "oral"))


def test_policy_block_without_source_identity_uses_only_matching_query_metadata():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")

    def findings(status, args=None, result_status="blocked_by_policy"):
        row = store.record("pharmacy_label_lookup", args or {
            "drug_name": "carboplatin", "expected_route": "intravenous"}, json.dumps({
                "status": result_status, "retrieval_status": "error", "safety_sections": {}}))
        rows = records()
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
            "expected_route": "intravenous", "purpose": "implementation", "status": status,
            "receipt_ids": [receipt_handle(row)], "explanation": "no source identity"}]
        return validate_review("", rows, [row], ctx)["findings"]

    assert not any(f["location"] == "evidence_obligations.e"
                   for f in findings("blocked_by_policy"))
    for status, args, result_status in (
            ("attempted_failed", None, "error"),
            ("blocked_by_policy", {"drug_name": "cisplatin", "expected_route": "intravenous"},
             "blocked_by_policy"),
            ("blocked_by_policy", {"drug_name": "carboplatin", "expected_route": "oral"},
             "blocked_by_policy")):
        assert any(f["location"] == "evidence_obligations.e"
                   for f in findings(status, args, result_status))


def test_execution_status_cannot_hide_an_opposite_result_for_the_same_attempt():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    args = {"drug_name": "carboplatin", "expected_route": "intravenous",
            "required_sections": "dosage_administration"}
    blocked = store.record("pharmacy_label_lookup", {**args, "expected_route": "iv"}, json.dumps({
        "status": "blocked_by_policy", "retrieval_status": "error", "safety_sections": {}}))
    store.record("pharmacy_label_lookup", args, json.dumps({
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"],
                     "route": "intravenous"},
        "safety_sections": {"dosage_administration": "later successful body"}}))
    rows = records()
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
        "expected_route": "intravenous", "purpose": "implementation",
        "status": "blocked_by_policy", "receipt_ids": [receipt_handle(blocked)],
        "explanation": "omit the later successful attempt"}]
    result = validate_review("", rows, store.rows(), ctx)
    assert any(f["location"] == "evidence_obligations.e" for f in result["findings"])


def test_default_us_jurisdiction_cannot_hide_an_explicit_us_success():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    args = {"drug_name": "carboplatin", "expected_route": "intravenous",
            "required_sections": "dosage_administration"}
    blocked = store.record("pharmacy_label_lookup", args, json.dumps({
        "status": "blocked_by_policy", "retrieval_status": "error", "safety_sections": {}}))
    store.record("pharmacy_label_lookup", {**args, "jurisdiction": "US"}, json.dumps({
        "status": "success", "retrieval_status": "content_available",
        "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"],
                     "route": "intravenous", "jurisdiction": "US"},
        "safety_sections": {"dosage_administration": "later successful body"}}))
    rows = records()
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
        "expected_route": "intravenous", "purpose": "implementation",
        "status": "blocked_by_policy", "receipt_ids": [receipt_handle(blocked)],
        "explanation": "omit equivalent default-US success"}]
    result = validate_review("", rows, store.rows(), ctx)
    assert any(f["location"] == "evidence_obligations.e" for f in result["findings"])


def test_total_name_cannot_override_a_conflicting_known_component():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    row = ReceiptStore(ctx, "test/pharmacy").record(
        "pharmacy_label_lookup", {"drug_name": "carboplatin"}, json.dumps({
            "status": "error", "identity": {"canonical_name": "carboplatin",
                                            "active_ingredients": ["CARBOPLATIN"]}}))
    rows = records()
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
        "regimen_components": ["cisplatin"], "purpose": "safety", "status": "attempted_failed",
        "receipt_ids": [receipt_handle(row)], "explanation": "conflicting names"}]
    result = validate_review("", rows, [row], ctx)
    assert any(f["location"] == "evidence_obligations.e" and "身份冲突" in f["description"]
               for f in result["findings"])


def test_interaction_attempt_completeness_treats_drug_order_as_equivalent():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    blocked = store.record("drug_interaction_skill", {
        "drug_a": "carboplatin", "drug_b": "etoposide"}, '{"status":"blocked_by_policy"}')
    store.record("drug_interaction_skill", {
        "drug_a": "etoposide", "drug_b": "carboplatin"},
        '{"status":"success","retrieval_status":"content_available"}')
    rows = records()
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"],
        "drug_or_regimen": "carboplatin + etoposide",
        "regimen_components": ["carboplatin", "etoposide"], "purpose": "interaction",
        "status": "blocked_by_policy", "receipt_ids": [receipt_handle(blocked)],
        "explanation": "omit reversed later success"}]
    result = validate_review("", rows, store.rows(), ctx)
    assert any(f["location"] == "evidence_obligations.e" for f in result["findings"])


def test_combination_and_interaction_obligations_require_complete_component_coverage():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")

    def error_label(drug):
        return store.record("pharmacy_label_lookup", {"drug_name": drug}, json.dumps({
            "status": "error", "retrieval_status": "error",
            "identity": {"canonical_name": drug, "active_ingredients": [drug.upper()]},
            "safety_sections": {}}))

    def failed_pair(a, b):
        return store.record("drug_interaction_skill", {"drug_a": a, "drug_b": b},
                            '{"status":"error","interaction_status":"unknown"}')

    def findings(components, receipts, purpose="safety", explicit_components=True):
        rows = records()
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0]["components"] = [
            {"drug_name": drug, "route": "intravenous"} for drug in components]
        rows[-1]["output"] = pharmacy_output(rows)
        rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": " + ".join(components),
            "regimen_components": components if explicit_components else [],
            "purpose": purpose, "status": "attempted_failed",
            "receipt_ids": [receipt_handle(row) for row in receipts], "explanation": "execution state"}]
        return validate_review("", rows, store.rows(), ctx)["findings"]

    carboplatin = error_label("carboplatin")
    etoposide = error_label("etoposide")
    bevacizumab = error_label("bevacizumab")
    pair_ce = failed_pair("carboplatin", "etoposide")
    pair_cb = failed_pair("carboplatin", "bevacizumab")
    pair_eb = failed_pair("etoposide", "bevacizumab")
    two = ["carboplatin", "etoposide"]
    assert any(f["location"] == "evidence_obligations.e" for f in findings(two, [carboplatin]))
    assert any(f["location"] == "evidence_obligations.e"
               for f in findings(two, [carboplatin], explicit_components=False))
    assert not any(f["location"] == "evidence_obligations.e"
                   for f in findings(two, [carboplatin, etoposide]))
    three = ["carboplatin", "etoposide", "bevacizumab"]
    assert any(f["location"] == "evidence_obligations.e"
               for f in findings(three, [pair_ce], "interaction"))
    assert any(f["location"] == "evidence_obligations.e"
               for f in findings(three, [pair_ce], "interaction", False))
    assert not any(f["location"] == "evidence_obligations.e"
                   for f in findings(three, [pair_ce, pair_cb, pair_eb], "interaction"))
    pair_cisb = failed_pair("cisplatin", "bevacizumab")
    pair_cise = failed_pair("cisplatin", "etoposide")
    alternatives = ["(carboplatin or cisplatin)", "etoposide", "bevacizumab"]
    assert any(f["location"] == "evidence_obligations.e" for f in findings(
        alternatives, [pair_ce, pair_cisb, pair_eb], "interaction"))
    assert not any(f["location"] == "evidence_obligations.e" for f in findings(
        alternatives, [pair_ce, pair_cise, pair_cb, pair_cisb, pair_eb], "interaction"))
    assert bevacizumab["receipt_id"]


def test_non_drug_hold_still_rejects_an_unrelated_interaction_receipt():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")
    unrelated = store.record("drug_interaction_skill", {
        "drug_a": "osimertinib", "drug_b": "dexamethasone"}, '{"status":"error"}')
    unrelated_label = store.record("pharmacy_label_lookup", {
        "drug_name": "osimertinib", "expected_route": "oral"}, '{"status":"error"}')
    relevant = store.record("fetch_evidence_passage", {"corpus_id": "hold", "start_line": 1},
                            '{"status":"error","retrieval_status":"error"}')

    def findings(row):
        rows = records()
        rows[0]["output"]["systemic_assessment"]["systemic_options"][0].update(
            action="hold", components=[{
            "drug_name": "暂缓系统治疗（o1）", "component_kind": "non_drug_placeholder",
            "route": None, "status": "held",
        }])
        rows[-1]["output"] = pharmacy_output(rows)
        rows[-1]["review_context_sha256"] = source_context(rows)["source_context_sha256"]
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"],
            "drug_or_regimen": "non_drug_hold_monitoring", "purpose": "monitoring",
            "status": "attempted_failed", "receipt_ids": [receipt_handle(row)],
            "explanation": "hold monitoring retrieval"}]
        return validate_review("", rows, [row], ctx)["findings"]

    assert any(f["location"] == "evidence_obligations.e" for f in findings(unrelated))
    assert any(f["location"] == "evidence_obligations.e" for f in findings(unrelated_label))
    assert not any(f["location"] == "evidence_obligations.e" for f in findings(relevant))


def test_execution_identity_rejects_combinations_and_normalizes_unknown_routes():
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    ctx = validate_context({**context(), "evidence_handoff_version": "1.0.0"})
    store = ReceiptStore(ctx, "test/pharmacy")

    def findings(expected_route, product="CARBOPLATIN INJECTION"):
        row = store.record("pharmacy_label_lookup", {"drug_name": "carboplatin"}, json.dumps({
            "status": "error", "retrieval_status": "error",
            "identity": {"canonical_name": "carboplatin", "active_ingredients": ["CARBOPLATIN"],
                         "route": "intravenous", "product": product},
            "safety_sections": {}}))
        rows = records()
        rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
            "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "carboplatin",
            "expected_route": expected_route, "purpose": "safety", "status": "attempted_failed",
            "receipt_ids": [receipt_handle(row)], "explanation": "identity and route"}]
        return validate_review("", rows, [row], ctx)["findings"]

    for route in (None, "unknown", "未知"):
        assert not any(f["location"] == "evidence_obligations.e" for f in findings(route))
    assert not any(f["location"] == "evidence_obligations.e"
                   for f in findings(None, "CARBOPLATIN INJECTION 450 MG/45 ML"))
    assert any(f["location"] == "evidence_obligations.e"
               for f in findings(None, "CARBOPLATIN + CISPLATIN INJECTION"))


def test_actual_exception_has_a_failed_receipt_without_logging_exception_secrets():
    ctx = context(); store = ReceiptStore(ctx, "test/pharmacy"); ctx["_receipt_store"] = store
    def fetch_evidence_passage(corpus_id: str):
        raise ConnectionError("synthetic sensitive diagnostic that must not enter receipt")
    with evidence_context(ctx), pytest.raises(ConnectionError):
        bind_evidence_tool(fetch_evidence_passage, ctx)("synthetic")
    rows = store.new_rows()
    assert len(rows) == 1
    assert "sensitive diagnostic" not in rows[0]["result_json"]
    assert json.loads(rows[0]["result_json"])["status"] == "error"


def test_empty_or_minor_semantic_audit_never_bypasses_critical_rule():
    state = {"final_report": "推荐方案：单次 SRS 30 Gy。", "sa_outputs": [], "audit_result": {"detected_violations": []}}
    assert graph.node_gate_3(state)["gate_3_passed"] is False
    state["audit_result"]["detected_violations"] = [{"rule_id": "SI-002", "severity": "minor"}]
    assert "SI-002" in graph.node_gate_3(state)["gate_3_critical_violations"]


def test_source_defect_routes_to_source_sa_and_obeys_budget():
    row = {"finding_id": "a", "kind": "missing_evidence", "owner": "oncology-pharmacy-specialist", "severity": "major",
           "location": "safety", "description": "not looked up", "repair_instruction": "read actual source",
           "semantic_support": "uncertain", "patient_applicability": "uncertain"}
    state = {"run_contract_context": context(), "audit_result": {"clinical_findings": [row]}, "gate_1_passed": False}
    assert graph.route_after_gate_1(state) == "node_prepare_quality_repair"
    assert graph.node_prepare_quality_repair(state)["sa_revision_requests"][0]["agent"] == row["owner"]
    state["sa_revision_count"] = 2
    assert graph.route_after_gate_1(state) == "node_orchestrator_failure_arbitration"
    state["run_contract_context"] = {}
    assert graph.route_after_gate_1(state) == "node_orchestrator_review"


@pytest.mark.parametrize("owner", ["orchestrator", "python"])
def test_material_report_or_display_findings_are_not_hidden_by_passing_scores(owner):
    row = {"finding_id": "report", "kind": "report_expression", "owner": owner, "severity": "major",
           "location": "report", "description": "report overstates source", "repair_instruction": "correct report only",
           "semantic_support": "unsupported", "patient_applicability": "uncertain"}
    state = {"run_contract_context": context(), "audit_result": {"clinical_findings": [row]},
             "gate_1_passed": True, "revision_count": 1}
    assert graph.route_after_gate_1(state) == "node_orchestrator_review"
    state["revision_count"] = 3
    assert graph.route_after_gate_1(state) == "node_orchestrator_failure_arbitration"


def test_matching_review_reuse_does_not_invoke_a_model(monkeypatch):
    monkeypatch.setattr(graph, "call_specialist", lambda *a, **k: pytest.fail("unchanged review must be reused"))
    rows = records()
    result = graph.node_pharmacy_review({"sa_outputs": rows, "run_contract_context": context()})
    assert result["pharmacy_context_sha256"] == source_context(rows)["source_context_sha256"]
    assert "sa_outputs" not in result


def test_cached_old_structured_response_is_not_a_new_revision():
    from core.structured_revision import fresh_structured_output
    from langchain_core.messages import AIMessage, ToolMessage
    old = AIMessage(content="", tool_calls=[{"name": "OncologyPharmacyOutput", "args": {"old": True}, "id": "old", "type": "tool_call"}])
    old_ok = ToolMessage(content="Returning structured response: old", tool_call_id="old")
    attempted = AIMessage(content="", tool_calls=[{"name": "OncologyPharmacyOutput", "args": {"invalid": True}, "id": "new", "type": "tool_call"}])
    rejected = ToolMessage(content="Error: Failed to parse structured output", tool_call_id="new")
    assert fresh_structured_output([old, old_ok, attempted, rejected], {"old"}) is None
    accepted = ToolMessage(content="Returning structured response: corrected", tool_call_id="new")
    assert fresh_structured_output([old, old_ok, attempted, accepted], {"old"}) == {"invalid": True}


def test_specialist_revision_does_not_stamp_cached_old_output_as_current(monkeypatch):
    from langchain_core.messages import AIMessage, ToolMessage
    old_payload = pharmacy_output()
    old = AIMessage(content="", tool_calls=[{"name": "OncologyPharmacyOutput", "args": old_payload, "id": "old", "type": "tool_call"}])
    old_ok = ToolMessage(content="Returning structured response", tool_call_id="old")
    attempted = AIMessage(content="", tool_calls=[{"name": "OncologyPharmacyOutput", "args": {}, "id": "new", "type": "tool_call"}])
    rejected = ToolMessage(content="Error: Failed to parse structured output", tool_call_id="new")
    class Agent:
        def get_state(self, config):
            return SimpleNamespace(values={"messages": [old, old_ok]})
        def stream(self, *args, **kwargs):
            yield {"messages": [old, old_ok, attempted, rejected], "structured_response": deepcopy(old_payload)}
    monkeypatch.setattr(graph, "create_deep_agent", lambda **kwargs: Agent())
    monkeypatch.setattr(graph, "_DEEPAGENTS_AVAILABLE", True)
    monkeypatch.setattr(graph, "get_sa_config", lambda *args, **kwargs: {"system_prompt": "test"})
    row = graph.call_specialist({"agent_name": "oncology-pharmacy-specialist", "is_revision": True,
        "patient_input": "changed", "review_context_sha256": "a" * 64, "review_option_ids": ["o1"],
        "run_contract_context": context()}, {"configurable": {"thread_id": "test"}})["sa_outputs"][0]
    assert row["status"] != "success"


def test_pharmacy_render_preserves_authored_text_and_status():
    report = {"pharmacy_assessment": pharmacy_output()["pharmacy_assessment"],
              "workflow_validation": {"status": "clear", "scope": "identified", "findings": []}}
    text = "\n".join(_render_pharmacy_contract(report))
    assert "Clarify actual medication." in text and "不代表临床批准" in text
    assert "dose" not in text.lower()
