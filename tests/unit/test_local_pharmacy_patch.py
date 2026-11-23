"""Local evidence repair preserves clinical output and exact review boundaries."""
from copy import deepcopy
import json

import pytest

from core.evidence_receipts import ReceiptStore, _fetch_v1
from core.local_pharmacy_patch import (
    apply_pharmacy_evidence_patch, eligible_pharmacy_patch_task, pharmacy_patch_prompt,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    _contains_patient_quote, canonicalize_pharmacy_fact_quotes,
    resolve_patient_record_quote,
)


def fixture():
    context = {"evidence_handoff_version": "1.0.0", "evidence_policy": "standard",
               "pharmacy_review_v1": True, "receipt_run_id": "synthetic"}
    store = ReceiptStore(context, "synthetic/oncology-pharmacy-specialist")
    source = store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {
        "status": "success", "retrieval_status": "content_available",
        "safety_sections": {"warnings_precautions": "synthetic warning text"},
    })
    result = _fetch_v1(store, context, receipt_handle(source) + ":section:warnings_precautions", 0, 6000, "")
    read = next(row for row in store.rows() if row["tool_name"] == "fetch_evidence_receipt")
    record = {
        "agent": "oncology-pharmacy-specialist", "output_id": "synthetic/oncology-pharmacy-specialist/3",
        "source_revision": 3, "status": "success", "extraction_method": "tool_calls",
        "output": {
            "reasoning": "synthetic execution fixture",
            "pharmacy_assessment": {"fact_checks": [{"parameter": parameter,
                "status": "missing", "source_quote": None,
                "assessment": "No synthetic fact supplied."}
                for parameter in ("hepatic_function", "neutrophils", "patient_preferences",
                                  "platelets", "prior_toxicity", "renal_function")] + [{
                "parameter": "current_medications", "status": "uncertain",
                "source_quote": "prefixed field label",
                "assessment": "No actual current medication list is supplied."}],
            "medication_reconciliation": [], "option_reviews": [],
            "eligibility_and_safety": [], "monitoring_and_reassessment": [],
            "evidence_obligations": [], "findings": [], "limitations": "synthetic only"},
            "pharmacy_citations": [{"claim_id": "ph_1", "claim": "synthetic warning",
                "citation": "synthetic label", "evidence_level": "Drug label",
                "source_core_summary": "synthetic warning text", "evidence_handle": "Eunknown"}],
        },
    }
    return context, store, read, record


def test_handle_patch_preserves_other_output_and_requires_exact_review():
    context, store, read, record = fixture()
    context["_receipt_store"] = store
    task = {"finding_id": "binding_ph_1", "target_field": "ph_1", "acceptance_checks": []}
    assert eligible_pharmacy_patch_task(task, record) == "evidence_handle"
    kind, prompt = pharmacy_patch_prompt(task, record, "synthetic record", store.rows())
    assert kind == "evidence_handle"
    assert len(prompt) < 2000
    updated = apply_pharmacy_evidence_patch(
        record, task, {"evidence_handle": receipt_handle(read),
                       "evidence_receipt_id": read["receipt_id"]},
        "synthetic record", store.rows(), context)
    assert updated["source_revision"] == 4
    for key in ("medication_reconciliation", "option_reviews", "eligibility_and_safety",
                "monitoring_and_reassessment", "evidence_obligations", "findings", "limitations"):
        assert updated["output"]["pharmacy_assessment"][key] == record["output"]["pharmacy_assessment"][key]
    assert updated["output"]["pharmacy_assessment"]["fact_checks"][-1]["assessment"] == record["output"]["pharmacy_assessment"]["fact_checks"][-1]["assessment"]
    assert updated["output"]["pharmacy_citations"][0]["claim"] == "synthetic warning"
    assert updated["binding_findings"] == []
    assert record["output"]["pharmacy_citations"][0]["evidence_handle"] == "Eunknown"


def test_quote_patch_is_verbatim_and_does_not_rewrite_assessment():
    context, store, _, record = fixture()
    task = {"finding_id": "wv_quote", "target_field": "fact_checks.current_medications",
            "acceptance_checks": []}
    kind, prompt = pharmacy_patch_prompt(task, record, "actual patient medication text", [])
    assert kind == "source_quote"
    assert len(prompt) < 2000
    updated = apply_pharmacy_evidence_patch(
        record, task, {"source_quote": "actual patient medication"},
        "actual patient medication text", store.rows(), context)
    fact = updated["output"]["pharmacy_assessment"]["fact_checks"][-1]
    assert fact["source_quote"] == "actual patient medication"
    assert fact["status"] == "uncertain"
    with pytest.raises(ValueError, match="verbatim"):
        apply_pharmacy_evidence_patch(record, task, {"source_quote": "invented"},
                                      "actual patient medication text", store.rows(), context)


@pytest.mark.parametrize("source_quote", [
    "替莫唑胺240mg",
    "替莫唑胺 240mg",
])
def test_quote_patch_restores_only_unique_whitespace_identity(source_quote):
    context, store, _, record = fixture()
    task = {"finding_id": "wv_quote", "target_field": "fact_checks.current_medications",
            "acceptance_checks": []}
    patient = "卡瑞利珠单抗200mg d1 q3w+替莫唑胺\u00a0240mg d1-5 q4w。"
    updated = apply_pharmacy_evidence_patch(
        record, task, {"source_quote": source_quote}, patient, store.rows(), context)
    fact = updated["output"]["pharmacy_assessment"]["fact_checks"][-1]
    assert fact["source_quote"] == "替莫唑胺\u00a0240mg"
    assert fact["assessment"] == record["output"]["pharmacy_assessment"][
        "fact_checks"][-1]["assessment"]


@pytest.mark.parametrize("patient,source_quote", [
    ("替莫唑胺 240mg；替莫唑胺\u00a0240mg", "替莫唑胺240mg"),
    ("替莫唑胺\u00a0240mg", "替莫唑胺300mg"),
    ("替莫唑胺\u00a0240mg", "   "),
    ("actual patient medication text", ""),
    ("actual patient medication text", " "),
])
def test_quote_patch_rejects_ambiguous_empty_or_semantic_changes(patient, source_quote):
    context, store, _, record = fixture()
    task = {"finding_id": "wv_quote", "target_field": "fact_checks.current_medications",
            "acceptance_checks": []}
    assert resolve_patient_record_quote(source_quote, patient) is None
    with pytest.raises(ValueError, match="verbatim"):
        apply_pharmacy_evidence_patch(
            record, task, {"source_quote": source_quote}, patient, store.rows(), context)


def test_case17_quote_canonicalization_preserves_source_and_clinical_fields():
    original = {
        "pharmacy_assessment": {
            "fact_checks": [{
                "parameter": "current_medications",
                "source_quote": "卡瑞利珠单抗200mg d1 q3w+替莫唑胺240mg d1-5 q4w。",
                "assessment": "Do not rewrite this clinical assessment.",
            }],
            "limitations": "Unchanged limitation.",
        },
    }
    patient = "预处理。卡瑞利珠单抗200mg d1 q3w+替莫唑胺\u00a0240mg d1-5 q4w。后续。"
    canonicalized = canonicalize_pharmacy_fact_quotes(original, patient)
    fact = canonicalized["pharmacy_assessment"]["fact_checks"][0]
    assert fact["source_quote"] == "卡瑞利珠单抗200mg d1 q3w+替莫唑胺\u00a0240mg d1-5 q4w。"
    assert _contains_patient_quote(fact["source_quote"], patient)
    assert "".join(fact["source_quote"].split()) == "".join(
        original["pharmacy_assessment"]["fact_checks"][0]["source_quote"].split())
    assert canonicalized["pharmacy_assessment"]["limitations"] == original[
        "pharmacy_assessment"]["limitations"]
    assert original["pharmacy_assessment"]["fact_checks"][0]["source_quote"].endswith(
        "替莫唑胺240mg d1-5 q4w。")


def test_live_local_patch_node_uses_single_small_prompt_and_exact_submission(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.revision_tracking import evaluate_tasks
    from core.local_pharmacy_patch import PharmacyEvidencePatch
    from langchain_core.messages import HumanMessage
    context, store, read, record = fixture()
    task = {"owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
            "target_field": "ph_1", "status": "unresolved", "baseline_revision": 2,
            "baseline_output_id": "old", "acceptance_checks": [
                {"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}]}
    record["binding_findings"] = [{"claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
                                  "source_handle": "Eunknown", "recovery": "read exact receipt"}]
    ledger = {"oncology-pharmacy-specialist:binding_ph_1": task}
    prompts = []

    class Model:
        def with_structured_output(self, schema):
            assert schema is PharmacyEvidencePatch
            return self

        def invoke(self, messages):
            prompts.append(messages[-1].content)
            return PharmacyEvidencePatch(kind="evidence_handle",
                                         evidence_handle=receipt_handle(read),
                                         evidence_receipt_id=read["receipt_id"])

    monkeypatch.setattr(graph, "get_subagent_client_langchain", lambda: Model())
    with evidence_context(context):
        result = graph.node_local_pharmacy_evidence_patch({
            "patient_input": "synthetic", "run_contract_context": context,
            "sa_outputs": [record], "sa_revision_tasks": ledger,
            "evidence_receipts": store.rows(), "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})
    assert len(prompts) == 1 and len(prompts[0]) < 2000
    updated = result["sa_outputs"][0]
    task = result["sa_revision_tasks"]["oncology-pharmacy-specialist:binding_ph_1"]
    assert updated["source_revision"] == 4
    assert updated["binding_findings"] == []
    assert task["status"] == "awaiting_clinical_review"
    assert task["checked_revision"] == 4
    assert result["sa_revision_requests"] == []


def test_invalid_local_patch_is_failed_execution_not_graph_exception(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.local_pharmacy_patch import PharmacyEvidencePatch
    from core.run_artifacts import terminal_execution_reasons

    context, store, _, record = fixture()
    key = "oncology-pharmacy-specialist:wv_quote"
    task = {"owner": "oncology-pharmacy-specialist", "finding_id": "wv_quote",
            "target_field": "fact_checks.current_medications", "status": "unresolved",
            "baseline_revision": 2, "attempts": 0, "acceptance_checks": []}

    class Model:
        def with_structured_output(self, schema):
            assert schema is PharmacyEvidencePatch
            return self

        def invoke(self, messages):
            return PharmacyEvidencePatch(
                kind="source_quote", evidence_handle="", evidence_receipt_id="",
                source_quote="This sentence is absent from the patient record")

    monkeypatch.setattr(graph, "get_subagent_client_langchain", lambda: Model())
    state = {"patient_input": "actual patient medication text", "run_contract_context": context,
             "sa_outputs": [record], "sa_revision_tasks": {key: task},
             "evidence_receipts": store.rows(), "workflow_validation": {"findings": []}}
    with evidence_context(context):
        result = graph.node_local_pharmacy_evidence_patch(
            state, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})
    failed = result["sa_outputs"][0]
    assert failed["status"] == "failed"
    assert failed["error_type"] == "LocalPharmacyPatchValidationError"
    assert failed["source_revision"] == 4
    assert result["sa_revision_tasks"][key]["status"] == "unresolved"
    terminal_state = {**state, **result}
    assert graph.route_after_workflow_validation(terminal_state) == "node_orchestrator_failure_arbitration"
    assert "missing_clinical_execution_provenance" in terminal_execution_reasons(terminal_state)


def test_mixed_pharmacy_findings_stay_on_bounded_clinical_revision_path():
    import core.v9_orchestrator_graph as graph
    context, _, _, record = fixture()
    record["review_context_sha256"] = "a" * 64
    ledger = {"oncology-pharmacy-specialist:binding_ph_1": {
        "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
        "target_field": "ph_1", "status": "pending",
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
    }, "oncology-pharmacy-specialist:wv_matrix": {
        "owner": "oncology-pharmacy-specialist", "finding_id": "wv_matrix",
        "target_field": "pharmacy_assessment.evidence_support_matrix",
        "status": "unresolved", "description": "Clinical review is incomplete",
    }}
    state = {"patient_input": "synthetic", "run_contract_context": context,
             "sa_outputs": [record], "sa_revision_tasks": ledger,
             "workflow_validation": {"findings": []}}
    state["sa_revision_tasks"] = graph.prepare_tasks(state, [record])
    state.update(graph.node_orchestrator_sa_preflight_review(state))
    assert state["sa_revision_requests"]
    assert graph.route_after_orchestrator_sa_preflight_review(state) == "node_prepare_sa_revisions"
    send = graph.dispatch_sa_revisions(state)[0]
    context_payload = json.loads(send.arg["clinical_context"])
    assert "available_evidence_receipts" in context_payload
    assert len(send.arg["revision_tasks"]) == 2


def test_local_patch_full_graph_admits_then_reviews_exact_generation(monkeypatch):
    """Local patch -> mechanical admission -> exact independent clinical review."""
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.local_pharmacy_patch import PharmacyEvidencePatch
    from langgraph.graph import END, START, StateGraph
    from core.v9_state import MDTState

    context, store, read, record = fixture()
    assessment = record["output"]["pharmacy_assessment"]
    assessment.update(source_context_sha256="a" * 64, option_reviews=[{
        "source_option_id": "option-1", "status": "unresolved",
        "assessment": "Synthetic routing fixture", "limitations": "No clinical conclusion",
    }], evidence_support_matrix=[{
        "clinical_question": "Synthetic coverage", "option_ids": ["option-1"],
        "component_names": [], "evidence_ids": ["ph_1"], "support": "uncertain",
        "patient_applicability": "Not assessed", "limitations_and_next_step": "No conclusion",
    }])
    for fact in assessment["fact_checks"]:
        if fact["parameter"] == "current_medications":
            fact["source_quote"] = "synthetic"
        elif fact["parameter"] in {"neutrophils", "platelets"}:
            fact["status"] = "needs_recent_value"
    primary = {"agent": "primary-oncology-specialist", "output_id": "test/primary/0",
               "source_revision": 0, "status": "success", "extraction_method": "structured_response",
               "output": {"systemic_assessment": {"systemic_options": [{
                   "option_id": "option-1", "components": []}]}}}
    source_hash = graph.pharmacy_source_context([primary, record], "synthetic")["source_context_sha256"]
    record["review_context_sha256"] = source_hash
    assessment["source_context_sha256"] = source_hash
    record["binding_findings"] = [{
        "claim_id": "ph_1", "reason": "unknown_or_ambiguous_run_handle",
        "source_handle": "Eunknown", "recovery": "read exact receipt",
    }]
    ledger = {"oncology-pharmacy-specialist:binding_ph_1": {
        "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
        "target_field": "ph_1", "status": "pending",
        "baseline_revision": 3, "baseline_output_id": record["output_id"],
        "acceptance_checks": [{"kind": "bound_claims", "path": "", "claim_ids": ["ph_1"]}],
    }}
    generations = []
    reviews = []

    class Model:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            generations.append(messages)
            return PharmacyEvidencePatch(
                kind="evidence_handle", evidence_handle=receipt_handle(read),
                evidence_receipt_id=read["receipt_id"])

    def review(state):
        from core.revision_review import submitted_tasks
        tasks = submitted_tasks(state)
        reviews.append([task["checked_output_id"] for task in tasks])
        resolutions = [{
            "owner": task["owner"], "finding_id": task["finding_id"],
            "status": "resolved", "rationale": "Synthetic independent exact-output review",
        } for task in tasks]
        from core.revision_tracking import apply_audit_resolutions
        return {"sa_revision_tasks": apply_audit_resolutions(
            state["sa_revision_tasks"], resolutions)}

    monkeypatch.setattr(graph, "get_subagent_client_langchain", lambda: Model())
    monkeypatch.setattr(graph, "call_specialist", lambda state, config=None: (_ for _ in ()).throw(
        AssertionError("A valid local patch must not regenerate the whole clinical review: "
                       + json.dumps(state.get("revision_tasks"), ensure_ascii=False))))
    builder = StateGraph(MDTState)
    builder.add_node("workflow", graph.node_workflow_validation)
    builder.add_node("preflight", graph.node_orchestrator_sa_preflight_review)
    builder.add_node("patch", graph.node_local_pharmacy_evidence_patch)
    builder.add_node("review", review)
    builder.add_node("pharmacy", graph.node_pharmacy_review)
    builder.add_node("finish", lambda state: {"messages": []})
    builder.add_edge(START, "workflow")
    builder.add_conditional_edges("workflow", graph.route_after_workflow_validation,
                                  {"node_orchestrator_sa_preflight_review": "preflight",
                                   "node_submitted_revision_review": "review"})
    builder.add_conditional_edges("preflight", graph.route_after_orchestrator_sa_preflight_review,
                                  {"node_local_pharmacy_evidence_patch": "patch",
                                   "node_cross_validate": "finish",
                                   "node_conflict_calculate": "finish",
                                   "node_prepare_sa_revisions": END})
    builder.add_edge("patch", "workflow")
    builder.add_edge("finish", END)
    builder.add_edge("review", "pharmacy")
    builder.add_edge("pharmacy", "workflow")
    app = builder.compile()
    config = {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}}
    with evidence_context(context):
        result = app.invoke({
            "patient_input": "synthetic", "run_contract_context": context,
            "sa_outputs": [primary, record], "sa_revision_tasks": ledger,
            "evidence_receipts": store.rows(), "workflow_validation": {"findings": []},
        }, {**config, "recursion_limit": 12})
    assert len(generations) == 1 and len(reviews) == 1
    assert reviews == [["synthetic/oncology-pharmacy-specialist/4"]]
    assert result["sa_revision_tasks"]["oncology-pharmacy-specialist:binding_ph_1"]["status"] == "resolved"
    latest = graph._latest_sa_outputs(result["sa_outputs"])[0]
    assert latest["agent"] == "primary-oncology-specialist"
    patched = next(row for row in graph._latest_sa_outputs(result["sa_outputs"])
                   if row["agent"] == graph.PHARMACY_AGENT)
    assert patched["binding_findings"] == []
    assert patched["output"]["pharmacy_assessment"]["fact_checks"] == [
        {**row, "observed_at": None} for row in record["output"]["pharmacy_assessment"]["fact_checks"]]


def test_bad_handle_and_clinical_rewrite_are_rejected():
    context, store, _, record = fixture()
    task = {"finding_id": "binding_ph_1", "target_field": "ph_1", "acceptance_checks": []}
    with pytest.raises(ValueError, match="actual evidence_handle"):
        apply_pharmacy_evidence_patch(record, task, {}, "record", store.rows(), context)
    updated = apply_pharmacy_evidence_patch(
        record, task, {"evidence_handle": "Eunknown"}, "record", store.rows(), context)
    assert updated["binding_findings"][0]["reason"] == "unknown_or_ambiguous_run_handle"


def test_missing_patch_target_is_failed_execution_before_model_call(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    context, store, _, record = fixture()
    key = "oncology-pharmacy-specialist:binding_missing"
    task = {"owner": "oncology-pharmacy-specialist", "finding_id": "binding_missing",
            "target_field": "ph_missing", "status": "unresolved", "attempts": 0,
            "baseline_revision": 2, "acceptance_checks": []}
    monkeypatch.setattr(graph, "get_subagent_client_langchain", lambda: pytest.fail(
        "A missing exact claim identity must fail before purchasing a model patch"))
    with evidence_context(context):
        result = graph.node_local_pharmacy_evidence_patch({
            "patient_input": "synthetic", "run_contract_context": context,
            "sa_outputs": [record], "sa_revision_tasks": {key: task},
            "evidence_receipts": store.rows(), "workflow_validation": {"findings": []},
        }, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})
    assert result["sa_outputs"][0]["status"] == "failed"
    assert result["sa_outputs"][0]["error_type"] == "LocalPharmacyPatchValidationError"
    assert result["sa_revision_tasks"][key]["status"] == "unresolved"
    assert result["sa_revision_tasks"][key]["attempts"] == 1
    assert "evidence_receipts" not in result


def test_local_patch_attempts_are_charged_only_to_the_selected_task(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import evidence_context
    from core.local_pharmacy_patch import PharmacyEvidencePatch
    context, store, read, record = fixture()
    claim_key = "oncology-pharmacy-specialist:binding_ph_1"
    fact_key = "oncology-pharmacy-specialist:wv_quote"
    ledger = {
        claim_key: {"owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_1",
                    "target_field": "ph_1", "status": "unresolved", "attempts": 0,
                    "baseline_revision": 2, "acceptance_checks": []},
        fact_key: {"owner": "oncology-pharmacy-specialist", "finding_id": "wv_quote",
                   "target_field": "fact_checks.current_medications", "status": "unresolved",
                   "attempts": 0, "baseline_revision": 2, "acceptance_checks": []},
    }

    class Model:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            return PharmacyEvidencePatch(
                kind="evidence_handle", evidence_handle=receipt_handle(read),
                evidence_receipt_id=read["receipt_id"])

    monkeypatch.setattr(graph, "get_subagent_client_langchain", lambda: Model())
    state = {"patient_input": "synthetic", "run_contract_context": context,
             "sa_outputs": [record], "sa_revision_tasks": ledger,
             "evidence_receipts": store.rows(), "workflow_validation": {"findings": []}}
    with evidence_context(context):
        for expected in (1, 2):
            result = graph.node_local_pharmacy_evidence_patch(
                state, {"configurable": {"thread_id": "synthetic", "trace_run_dir": "synthetic"}})
            state = {**state, **result}
            assert state["sa_revision_tasks"][claim_key]["attempts"] == expected
            assert state["sa_revision_tasks"][fact_key]["attempts"] == 0
    assert eligible_pharmacy_patch_task(state["sa_revision_tasks"][fact_key],
                                        state["sa_outputs"][0]) == "source_quote"
