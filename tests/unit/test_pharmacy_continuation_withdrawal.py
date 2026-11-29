"""Pharmacy continuation and withdrawn-submission execution boundaries."""
from copy import deepcopy

from core.evidence_receipts import ReceiptStore, _fetch_v1, bind_claim_receipts
from core.local_pharmacy_patch import (
    complete_label_section_reads, eligible_pharmacy_patch_task,
    pharmacy_patch_prompt, require_complete_withdrawal_disclosure,
)
from skills.evidence_reliability.scripts.handoff import receipt_handle


def _partial_label_context():
    context = {"evidence_handoff_version": "1.0.0", "evidence_policy": "standard",
               "pharmacy_review_v1": True, "receipt_run_id": "synthetic"}
    store = ReceiptStore(context, "synthetic/oncology-pharmacy-specialist")
    source = store.record("pharmacy_label_lookup", {"drug_name": "synthetic"}, {
        "status": "partial", "retrieval_status": "partial_content",
        "safety_sections": {"dosage_administration": "0123456789" * 1400},
    })
    result = _fetch_v1(store, context,
                       receipt_handle(source) + ":section:dosage_administration",
                       0, 6000, "")
    first = next(row for row in store.rows()
                 if row["tool_name"] == "fetch_evidence_receipt")
    claim = {"claim_id": "ph_1", "claim": "synthetic dose rule",
             "citation": "synthetic label", "evidence_level": "Drug label",
             "source_core_summary": "synthetic", "evidence_handle": receipt_handle(first)}
    record = {"agent": "oncology-pharmacy-specialist", "output_id": "synthetic/oncology-pharmacy-specialist/0",
              "source_revision": 0, "status": "success", "extraction_method": "tool_calls",
              "output": {"pharmacy_assessment": {}, "pharmacy_citations": [claim]}}
    return context, store, record


def test_partial_label_window_binds_without_buying_completion_reads():
    context, store, record = _partial_label_context()
    claim = record["output"]["pharmacy_citations"][0]
    assert not bind_claim_receipts([claim], store.rows(), context)
    assert claim["source_core_summary"] == "0123456789" * 600
    added = complete_label_section_reads(store, context, [claim])
    assert added == []
    assert not bind_claim_receipts([claim], store.rows(), context)
    task = {"finding_id": "binding_ph_1", "target_field": "ph_1", "acceptance_checks": []}
    assert eligible_pharmacy_patch_task(task, record) == "evidence_handle"
    kind, prompt = pharmacy_patch_prompt(task, record, "synthetic", store.rows())
    assert len(prompt) < 25000


def test_withdrawn_claim_cannot_be_silently_deleted_from_review():
    disclosure = require_complete_withdrawal_disclosure(
        {"pharmacy_assessment": {"limitations": ""}}, "ph_17")
    assert disclosure["complete"] is False
    assert disclosure["reason"] == "withdrawal_disclosure_required"
    disclosure = require_complete_withdrawal_disclosure({
        "pharmacy_assessment": {"limitations": (
            "Withdraw ph_17: the prior source did not support the recommendation. "
            "The claim remains unsupported; re-evaluate only with direct evidence.")},
    }, "ph_17")
    assert disclosure["complete"] is True


def test_withdrawal_requires_claim_scoped_action_reason_and_limitation():
    reasonless = {"pharmacy_assessment": {"limitations": (
        "ph_17 withdrawn; remaining limitation: reassess later.")}}
    assert require_complete_withdrawal_disclosure(reasonless, "ph_17")["complete"] is False
    no_limitation = {"pharmacy_assessment": {"limitations": (
        "ph_17 withdrawn because the prior source did not support it.")}}
    assert require_complete_withdrawal_disclosure(no_limitation, "ph_17")["complete"] is False
    other_claim_reason = {"pharmacy_assessment": {"limitations": (
        "ph_17 withdrawn; ph_18 unsupported; remaining limitation: reassess later.")}}
    assert require_complete_withdrawal_disclosure(other_claim_reason, "ph_17")["complete"] is False
    other_element_reason = {"local_rejected_alternatives": [
        "ph_17 withdrawn; remaining limitation: reassess later.",
        "ph_18 withdrawn because unsupported; remaining limitation: reassess later.",
    ]}
    assert require_complete_withdrawal_disclosure(other_element_reason, "ph_17")["complete"] is False
    valid = {"local_rejected_alternatives": [
        "ph_17 withdrawn because the prior source did not support it; "
        "remaining limitation: reassess only with direct evidence.",
    ]}
    assert require_complete_withdrawal_disclosure(valid, "ph_17")["complete"] is True
    chinese = {"local_rejected_alternatives": [
        "ph_17 已撤回，因为没有证据支持；后续重新评估。",
    ]}
    assert require_complete_withdrawal_disclosure(chinese, "ph_17")["complete"] is True
    embedded_label = {"pharmacy_assessment": {"limitations": (
        "【local_rejected_alternatives 口径单列】ph_17：已撤回（withdrawn）；"
        "缺乏支持；剩余限制：直接证据未取得；下一步：取得证据后重新评估。"
    )}}
    assert require_complete_withdrawal_disclosure(embedded_label, "ph_17")["complete"] is True
    negated_limit = {"local_rejected_alternatives": [
        "ph_17 withdrawn because unsupported; no remaining limitation or next step.",
    ]}
    assert require_complete_withdrawal_disclosure(negated_limit, "ph_17")["complete"] is False
    negated_reason = {"local_rejected_alternatives": [
        "ph_17 withdrawn, not without direct evidence; remaining limitation: reassess later.",
    ]}
    assert require_complete_withdrawal_disclosure(negated_reason, "ph_17")["complete"] is False
    for statement in (
            "ph_17 已撤回，并非没有直接证据；后续重新评估。",
            "ph_17 已撤回，并非无直接证据；后续重新评估。"):
        assert require_complete_withdrawal_disclosure(
            {"local_rejected_alternatives": [statement]}, "ph_17")["complete"] is False
    for statement in (
            "ph_17 withdrawn because unsupported; no reassessment is needed.",
            "ph_17 已撤回，因为没有证据支持；无需重新评估。"):
        assert require_complete_withdrawal_disclosure(
            {"local_rejected_alternatives": [statement]}, "ph_17")["complete"] is False
    nested_other_option = {"systemic_assessment": {"systemic_options": [
        {"option_id": "opt0", "rationale": "ph_17 withdrawn; remaining limitation: reassess later."},
        {"option_id": "opt1", "rationale": "unsupported; remaining limitation: reassess later."},
    ]}}
    assert require_complete_withdrawal_disclosure(nested_other_option, "ph_17")["complete"] is False


def test_grouped_withdrawal_disclosure_expands_only_explicit_claim_ids():
    output = {"pharmacy_assessment": {
        "findings": [
            {"finding_id": "f02", "description": (
                "原ph_17/19/20/21/22等失败检索引用因缺乏直接证据支持予以撤回；"
                "保留ph_18；后续需重新评估，在取得直接证据前不能恢复这些建议。"),
             "evidence_ids": ["ph_23"]},
            {"finding_id": "f10", "description": "保留 ph_18 的外推限制。",
             "repair_instruction": "后续需重新评估。"},
        ],
        "limitations": "",
    }}
    for claim_id in ("ph_17", "ph_19", "ph_20", "ph_21", "ph_22"):
        assert require_complete_withdrawal_disclosure(output, claim_id)["complete"] is True
    for claim_id in ("ph_1", "ph_16", "ph_18", "ph_23", "ph_170", "px_19"):
        disclosure = require_complete_withdrawal_disclosure(output, claim_id)
        assert disclosure == {"complete": False, "reason": "withdrawal_disclosure_required"}


def test_removed_claim_disclosure_accepts_actual_pharmacy_wording():
    output = {"pharmacy_assessment": {"limitations": (
        "相应内容已从 pharmacy_citations 移除（原 ph_c17/ph_c18/ph_c19），"
        "仅作为 obligations 与 findings 披露；后续需重新评估，不能恢复无正文声明。"
    )}}
    for claim_id in ("ph_c17", "ph_c18", "ph_c19"):
        assert require_complete_withdrawal_disclosure(output, claim_id)["complete"] is True


def test_withdrawal_disclosure_does_not_match_longer_or_negated_claim_ids():
    longer_id = {"pharmacy_assessment": {"limitations": (
        "撤回 ph_170：缺乏支持；后续重新评估。")}}
    assert require_complete_withdrawal_disclosure(longer_id, "ph_17")["complete"] is False
    negated = {"pharmacy_assessment": {"limitations": (
        "ph_18 不撤回，证据并非缺乏支持；后续维持原建议。")}}
    assert require_complete_withdrawal_disclosure(negated, "ph_18")["complete"] is False
    for statement in (
            "并非缺乏支持", "并非不支持原结论", "没有撤回", "并非已经撤回",
            "will not be withdrawn", "撤回请求被驳回", "withdrawal was rejected",
            "待撤回", "拟撤回", "建议撤回", "未删除", "建议删除", "待移除",
            "删除计划已记录", "的删除将在下一版执行", "withdrawal is pending",
            "撤回待执行", "撤回尚未完成", "withdrawal is not recommended; retain the claim",
            "withdrawal: not recommended", "withdrawal — not recommended",
            "withdrawal:not recommended", "withdrawn: no", "withdrawn = no",
            "withdrawn=no", "withdrawal status: no", "withdrawal status:no",
            "withdrawn? no, keep it"):
        negated = {"pharmacy_assessment": {"limitations": (
            f"ph_18 {statement}；后续重新评估。")}}
        assert require_complete_withdrawal_disclosure(negated, "ph_18")["complete"] is False


def test_withdrawal_disclosure_binds_collective_reference_and_current_action():
    unrelated = {"pharmacy_assessment": {"limitations": (
        "原 ph_18 证据充分；ph_17 因缺乏支持已全部撤回；后续重新评估。")}}
    assert require_complete_withdrawal_disclosure(unrelated, "ph_17")["complete"] is True
    assert require_complete_withdrawal_disclosure(unrelated, "ph_18")["complete"] is False
    unrelated_alphanumeric = {"pharmacy_assessment": {"limitations": (
        "上一版 ph_c17 证据充分；ph_c18 已全部删除；缺乏支持；后续重新评估。")}}
    assert require_complete_withdrawal_disclosure(
        unrelated_alphanumeric, "ph_c17")["complete"] is False
    assert require_complete_withdrawal_disclosure(
        unrelated_alphanumeric, "ph_c18")["complete"] is True
    origin_word = {"pharmacy_assessment": {"limitations": (
        "ph_18 原因已核实；ph_17 因缺乏支持已全部撤回；后续重新评估。")}}
    assert require_complete_withdrawal_disclosure(origin_word, "ph_18")["complete"] is False
    contrast = {"pharmacy_assessment": {"limitations": (
        "撤回ph_17但保留ph_18，缺乏支持；后续重新评估。")}}
    assert require_complete_withdrawal_disclosure(contrast, "ph_17")["complete"] is True
    assert require_complete_withdrawal_disclosure(contrast, "ph_18")["complete"] is False
    current = {"pharmacy_assessment": {"limitations": (
        "本版不撤回ph_18；上一版曾撤回ph_18；后续重新评估。")}}
    assert require_complete_withdrawal_disclosure(current, "ph_18")["complete"] is False
    continued = {"pharmacy_assessment": {"limitations": (
        "本版继续适用ph_18；上一版曾撤回ph_18；后续重新评估。")}}
    assert require_complete_withdrawal_disclosure(continued, "ph_18")["complete"] is False
    for collective in ("仅其他项已全部撤回", "仅其它项已全部撤回", "这些并非全部撤回",
                       "这些待全部撤回", "这些全部撤回待执行"):
        excluded = {"pharmacy_assessment": {"limitations": (
            f"原 ph_18 证据充分；{collective}；后续重新评估。")}}
        assert require_complete_withdrawal_disclosure(excluded, "ph_18")["complete"] is False


def test_withdrawn_task_review_does_not_require_duplicate_nlp_gate():
    from core.revision_review import review_submitted_revisions
    task = {
        "owner": "oncology-pharmacy-specialist", "finding_id": "binding_ph_17",
        "target_field": "ph_17", "status": "awaiting_clinical_review",
        "checked_output_id": "synthetic/oncology-pharmacy-specialist/2",
        "checked_revision": 2, "withdrawn_claim_ids": ["ph_17"],
        "required_action": "Read support or withdraw with disclosure",
        "acceptance_checks": [{"kind": "bound_claims", "claim_ids": ["ph_17"]}],
    }
    parameters = (
        "current_medications", "neutrophils", "platelets", "renal_function",
        "hepatic_function", "prior_toxicity", "patient_preferences",
    )
    limitations = (
        "ph_17 withdrawn because the prior source was unsupported; "
        "remaining limitation: no direct evidence; next action: reassess after a direct read."
    )
    record = {"agent": "oncology-pharmacy-specialist", "output_id": task["checked_output_id"],
              "source_revision": 2, "status": "success", "extraction_method": "tool_calls",
              "output": {
                  "reasoning": "Synthetic pharmacy review",
                  "pharmacy_assessment": {
                      "medication_reconciliation": [], "option_reviews": [],
                      "eligibility_and_safety": [], "monitoring_and_reassessment": [],
                      "fact_checks": [{"parameter": parameter, "status": "missing",
                                       "assessment": "Not supplied"} for parameter in parameters],
                      "evidence_obligations": [], "findings": [], "limitations": limitations,
                  },
                  "pharmacy_citations": [],
              }}
    key = task["owner"] + ":" + task["finding_id"]
    from langchain_core.messages import AIMessage
    parsed = {"revision_resolutions": [{
        "owner": task["owner"], "finding_id": task["finding_id"], "status": "resolved",
        "rationale": "The unsupported claim is absent and no dangling reference remains.",
    }]}
    raw = AIMessage(content="", tool_calls=[{
        "name": "RevisionResolutionBatchOutput", "args": parsed, "id": "synthetic",
    }])
    raw.response_metadata = {"finish_reason": "tool_calls", "model_name": "test"}
    raw.usage_metadata = {"input_tokens": 10, "output_tokens": 20}

    class Call:
        def invoke(self, messages):
            return {"raw": raw, "parsed": parsed, "parsing_error": None}

    class Auditor:
        def with_structured_output(self, schema, include_raw=False):
            return Call()

    review = review_submitted_revisions(
        {"sa_outputs": [record], "sa_revision_tasks": {key: task}},
        auditor_config={"model": Auditor()},
        invoke=lambda call, messages, **kwargs: call(messages))
    assert review["status"] == "complete"
    assert review["errors"] == []
    assert review["sa_revision_tasks"][key]["status"] == "resolved"
