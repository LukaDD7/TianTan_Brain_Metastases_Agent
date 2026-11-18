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
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import source_context, current_review, validate_review, fact_candidates
from skills_sa.oncology_pharmacy_sa.tests.fixtures import clinical_outputs, records, pharmacy_output, final_report
from nodes.node_citation_verify.scripts.verify_citations import verify_citations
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


def test_missing_handle_recovered_only_for_a_unique_actual_executed_call():
    from core.evidence_receipts import bind_claim_receipts
    ctx = context(); store = ReceiptStore(ctx, "test/pharmacy"); ctx["_receipt_store"] = store
    # Use the real tool's scalar/default signature, without executing it.
    args = {"drug_name": "synthetic", "expected_route": "", "required_sections": "dosage_administration,warnings_precautions"}
    store.record("pharmacy_label_lookup", args, '{"status":"error"}')
    claim = {"tool_name": "pharmacy_label_lookup", "tool_args": {"drug_name": "synthetic"}}
    bind_claim_receipts([claim], store.new_rows(), ctx)
    assert claim["evidence_receipt_id"]
    wrong = {"tool_name": "pharmacy_label_lookup", "tool_args": {"drug_name": "different"}}
    bind_claim_receipts([wrong], store.new_rows(), ctx)
    assert not wrong.get("evidence_receipt_id")
    store.record("pharmacy_label_lookup", args, '{"status":"error","reason":"different actual result"}')
    ambiguous = {"tool_name": "pharmacy_label_lookup", "tool_args": {"drug_name": "synthetic"}}
    bind_claim_receipts([ambiguous], store.new_rows(), ctx)
    assert not ambiguous.get("evidence_receipt_id")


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


def test_no_hits_is_not_policy_blocking_in_standard_mode():
    ctx = context(); rows = records()
    rows[-1]["output"]["pharmacy_assessment"]["evidence_obligations"] = [{
        "obligation_id": "e", "option_ids": ["o1"], "drug_or_regimen": "synthetic",
        "purpose": "safety", "status": "blocked_by_policy", "receipt_ids": [], "explanation": "no_hits"}]
    result = validate_review("", rows, [], ctx)
    assert any("策略阻断" in f["description"] for f in result["findings"])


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
