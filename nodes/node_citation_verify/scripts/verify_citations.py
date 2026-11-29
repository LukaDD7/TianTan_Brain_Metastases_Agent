"""Validate claims against execution-owned evidence receipts without tool calls."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Dict, List, Tuple

from core.evidence_policy import tool_permitted, current_context, blocked_result
from core.evidence_receipts import bind_claim_receipts, validate_receipt


def _is_search_evidence_hit(result_str: str) -> bool:
    try:
        result = json.loads(result_str)
    except Exception:
        return False
    if result.get("stop") is not None:
        return False
    return bool(result.get("hits"))


def _is_json_tool_success(result_str: str, tool_name: str = "") -> bool:
    try:
        result = json.loads(result_str)
    except Exception:
        return (
            bool(result_str)
            and "NOT FOUND" not in result_str
            and "ERROR" not in result_str
            and "STOP —" not in result_str
        )
    status = str(result.get("status", "")).lower()
    if status in {"error", "no_hits", "partial", "blocked_by_policy"}:
        return False
    if tool_name in {"drug_label_lookup_skill", "pharmacy_label_lookup"} and result.get("result_version") == "2.0.0":
        return result.get("retrieval_status") == "content_available" and bool(result.get("safety_sections"))
    if status in {"metadata_only", "partial_content"}:
        return False
    if result.get("stop") is not None:
        return False
    if result.get("reason") in {"missing_api_key", "api_failure", "db_missing", "db_parse_error"}:
        return False
    if tool_name in {"pubmed_search_skill", "pubmed_fetch_pmids_skill"}:
        return bool(result.get("articles"))
    if tool_name == "clinical_trials_search_skill":
        return bool(result.get("trials") or result.get("studies"))
    if tool_name == "oncokb_query_skill":
        result_class = str(result.get("result_class") or "").lower()
        if result_class == "no_oncokb_annotation":
            return False
        return bool(
            result.get("therapy_options")
            or result.get("highest_sensitive_level")
            or result.get("highest_resistance_level")
            or result_class == "biological_annotation_only"
            or str(result.get("oncogenic", "")).lower() not in {"", "unknown", "none", "null"}
        )
    if tool_name == "drug_label_lookup_skill":
        return bool(result.get("label_source") or result.get("safety_sections"))
    if tool_name == "cns_drug_db_skill":
        return status == "success"
    if tool_name in {"perioperative_safety_skill", "drug_interaction_skill"}:
        return status == "success"
    return bool(result)


_OBSERVATION_MARKERS = (
    "patient mri observation",
    "patient mri",
    "direct imaging",
    "in-session observation",
    "primary data",
    "patient observation",
    "patient record",
    "patient history",
    "clinical history",
    "patient input",
    "demographics",
    "clinical record",
    "病历",
    "影像学表现",
    "影像表现",
    "临床表现",
    "患者病历",
)

_PATIENT_OBSERVATION_TYPES = {
    "patient_observation",
    "patient_record",
    "imaging_observation",
    "direct_observation",
}

_EXTERNAL_CITATION_TYPES = {
    "drug_label",
    "oncokb",
    "pubmed",
    "local_guideline",
    "clinical_trials_gov",
    "guideline",
}

_NEGATIVE_OR_ERROR_MARKERS = (
    "oncokb api error",
    "401 unauthorized",
    "client error",
    "tool not executed",
    "not executed in this session",
    "unverified conditional option",
    "clinical reasoning based on",
    "missing midline shift",
    "missing quantification",
    "not measurable",
    "no hit",
    "no hits",
    "not found",
    "0 results",
    "zero results",
    "returned 0",
    "evidence gap",
    "insufficient evidence",
    "insufficiently supported",
    "no successful",
    "未检索到",
    "未找到",
    "未命中",
    "未返回",
    "未获得",
    "未能",
    "无可审计",
    "证据缺口",
    "证据不足",
)


def _is_observation(citation: str) -> bool:
    return any(marker in citation.lower() for marker in _OBSERVATION_MARKERS)


def _is_patient_observation_claim(citation: Dict) -> bool:
    from core.specialist_output_hydration import has_external_source_marker
    if (citation.get("evidence_handle") or citation.get("evidence_receipt_id")
            or has_external_source_marker(citation)):
        return False
    evidence_level = str(citation.get("evidence_level") or "").strip().lower()
    if evidence_level == "unknown":
        return False
    explicitly_patient_owned = (
        citation.get("citation_type") == "patient_record"
        or citation.get("verification_method") == "patient_record"
    )
    claim_type = str(citation.get("claim_type") or "").strip()
    if (evidence_level not in {"", "n/a", "na", "none", "null", "level n/a"}
            and claim_type and not explicitly_patient_owned):
        return False
    if (evidence_level == "n/a"
            and claim_type not in {"", "patient_observation"}
            and citation.get("citation_type") != "patient_record"
            and citation.get("verification_method") != "patient_record"):
        return False
    citation_type = str(citation.get("citation_type") or "").lower()
    return citation_type in _PATIENT_OBSERVATION_TYPES or _is_observation(citation.get("citation", ""))


def _is_negative_or_error_citation(citation: Dict) -> bool:
    if _is_patient_observation_claim(citation):
        return False
    blob = " ".join(
        str(citation.get(key) or "")
        for key in (
            "claim",
            "citation",
            "source_core_summary",
            "verification_evidence",
            "verification_warning",
        )
    ).lower()
    return any(marker in blob for marker in _NEGATIVE_OR_ERROR_MARKERS)


def _has_external_evidence_type(citation: Dict) -> bool:
    citation_type = str(citation.get("citation_type") or "").lower()
    return citation_type in _EXTERNAL_CITATION_TYPES or bool(citation.get("tool_name"))


def _pinned_source_matches(expected: Dict, selected: Dict) -> bool:
    if not isinstance(expected, dict) or not isinstance(selected, dict):
        return False
    return bool(expected.get("source_sha256") and expected.get("document_id")) and all(
        selected.get(key) == expected.get(key)
        for key in ("source_sha256", "document_id", "block_id") if expected.get(key)
    )


def verify_citations(citations: List[Dict], *, evidence_receipts=None) -> Tuple[List[Dict], int, int, int]:
    """Validate receipt binding and saved positive results; never execute a tool.

    ``verified`` means physical provenance only. Semantic support and patient
    applicability belong to the separate claim auditor.
    """
    n_verified = n_failed = n_skipped = 0
    receipt_table = {row.get("receipt_id"): row for row in (evidence_receipts or [])}
    claimed_provenance = {
        id(citation): deepcopy(citation.get("source_provenance")) for citation in citations
    }
    binding_errors = {
        row.get("claim_id"): row
        for row in bind_claim_receipts(citations, evidence_receipts or [], current_context())
    } if evidence_receipts is not None else {}

    for citation in citations:
        if _is_negative_or_error_citation(citation):
            citation["verified"] = False
            citation["excluded_from_egr"] = True
            citation["verification_warning"] = (
                "Negative/error evidence record retained for uncertainty tracing but excluded "
                "from the positive external-evidence EGR denominator."
            )
            n_skipped += 1
            continue

        binding_error = binding_errors.get(citation.get("claim_id"))
        if binding_error:
            citation["verified"] = False
            citation["physical_replay_status"] = "failed"
            if not str(citation.get("verification_warning") or "").strip():
                citation["verification_warning"] = binding_error.get("reason") or "Evidence binding failed"
            n_failed += 1
            continue

        if _is_patient_observation_claim(citation):
            citation["verified"] = True
            n_verified += 1
            continue

        receipt = receipt_table.get(citation.get("evidence_receipt_id"))
        if not validate_receipt(receipt, current_context()):
            citation["verified"] = False
            citation["physical_replay_status"] = "failed"
            if not str(citation.get("verification_warning") or "").strip():
                citation["verification_warning"] = "External claim lacks a valid execution-owned run receipt"
            n_failed += 1
            continue

        selected_provenance = deepcopy(citation.get("source_provenance"))
        if claimed_provenance.get(id(citation)):
            citation["source_provenance"] = claimed_provenance[id(citation)]
        tool_name = citation.get("tool_name")
        tool_args = citation.get("tool_args")
        if tool_args is None:
            tool_args_json = citation.get("tool_args_json")
            if isinstance(tool_args_json, str) and tool_args_json:
                try:
                    tool_args = json.loads(tool_args_json)
                except Exception:
                    tool_args = None
        if not tool_name or not tool_args:
            citation["verified"] = False
            citation["physical_replay_status"] = "failed"
            n_failed += 1
            continue

        if not tool_permitted(tool_name):
            blocked_result(tool_name, "citation_receipt_blocked_by_policy")
            citation["verified"] = False
            citation["physical_replay_status"] = "blocked_by_policy"
            citation["verification_warning"] = "Evidence source is outside this run's allowed manifests"
            n_failed += 1
            continue

        if citation.get("evidence_level") == "N/A" and _has_external_evidence_type(citation):
            citation["ebm_level_correctness"] = False
            citation["verification_warning"] = (
                "External evidence citation is marked evidence_level=N/A; N/A is reserved "
                "for direct patient observations."
            )

        try:
            result = receipt["result_json"]
            if tool_name in {"search_evidence", "fetch_evidence_passage", "list_evidence_corpora"}:
                found = _is_search_evidence_hit(result)
            else:
                found = _is_json_tool_success(result, tool_name=tool_name)
            if found and claimed_provenance.get(id(citation)):
                found = _pinned_source_matches(
                    claimed_provenance[id(citation)], selected_provenance)
                if not found:
                    citation["verification_warning"] = (
                        "Pinned source identity/hash did not match the receipt's selected source")
            citation["physical_replay_status"] = "replayable" if found else "failed"
            citation["verified"] = found
            if found:
                n_verified += 1
            else:
                n_failed += 1
        except Exception:
            citation["verified"] = False
            citation["physical_replay_status"] = "failed"
            n_failed += 1

    return citations, n_verified, n_failed, n_skipped


def compute_egr(citations: List[Dict]) -> float:
    """Physical receipt-valid proportion, excluding direct observations/gaps."""
    if not citations:
        return 0.0
    positive_citations = [
        citation for citation in citations
        if not _is_patient_observation_claim(citation)
        and not citation.get("excluded_from_egr")
        and not _is_negative_or_error_citation(citation)
    ]
    if not positive_citations:
        return 1.0
    verified = sum(1 for citation in positive_citations if citation.get("verified", False))
    return round(verified / len(positive_citations), 4)
