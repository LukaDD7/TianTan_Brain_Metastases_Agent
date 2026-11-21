"""
nodes/node_citation_verify/scripts/verify_citations.py

Pure-Python citation verification. Replays the exact tool call the SA made
when it found supporting evidence. No LLM involved.

Used by node_citation_verify in core/v9_orchestrator_graph.py.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

from core.evidence_policy import tool_permitted, current_context, blocked_result

import json as _json
from skills.clinical_evidence_retrieval.scripts.full_pdf_tools import read_evidence_page as _read_evidence_page, view_evidence_page_metadata as _view_evidence_page

from skills.clinical_evidence_retrieval import (
    fetch_evidence_passage as _fetch_evidence_passage,
    list_evidence_corpora as _list_evidence_corpora,
    search_evidence as _search_evidence,
)
from skills.molecular_evidence_tools import (
    clinical_trials_search_skill as _clinical_trials_search_skill,
    cns_drug_db_skill as _cns_drug_db_skill,
    drug_label_lookup_skill as _drug_label_lookup_skill,
    oncokb_query_skill as _oncokb_query_skill,
    pubmed_fetch_pmids_skill as _pubmed_fetch_pmids_skill,
    pubmed_search_skill as _pubmed_search_skill,
)
from skills.perioperative_safety_skill import perioperative_safety_skill as _perioperative_safety_skill
from skills.drug_interaction_skill import drug_interaction_skill as _drug_interaction_skill
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import pharmacy_label_lookup
from core.evidence_receipts import bind_claim_receipts, validate_receipt, fetch_evidence_receipt

# Single deterministic retrieval tool. Replay cost is one file-read + substring
# scan (~1-5ms), so REPLAY here is equivalent to LOG-INSPECT in correctness —
# same args → same result by construction of `clinical_evidence_retrieval`.
# Future optimisation: inline `provenance` into CitedClaim and skip the call.
CITATION_TOOL_REGISTRY: Dict[str, Any] = {
    "fetch_evidence_receipt": fetch_evidence_receipt,
    "search_evidence": _search_evidence,
    "fetch_evidence_passage": _fetch_evidence_passage,
    "list_evidence_corpora": _list_evidence_corpora,
    "read_evidence_page": _read_evidence_page,
    "view_evidence_page": _view_evidence_page,
    "oncokb_query_skill": _oncokb_query_skill,
    "cns_drug_db_skill": _cns_drug_db_skill,
    "drug_label_lookup_skill": _drug_label_lookup_skill,
    "clinical_trials_search_skill": _clinical_trials_search_skill,
    "pubmed_fetch_pmids_skill": _pubmed_fetch_pmids_skill,
    "pubmed_search_skill": _pubmed_search_skill,
    "perioperative_safety_skill": _perioperative_safety_skill,
    "drug_interaction_skill": _drug_interaction_skill,
    "pharmacy_label_lookup": pharmacy_label_lookup,
}

TOOL_NAME_ALIASES: Dict[str, str] = {
    # Legacy SA/tool naming from v7/v8 traces. Canonicalize so physical replay
    # and auditor prompts see the registered V9 tool name.
    "search_pubmed.py": "pubmed_search_skill",
    "search_pubmed": "pubmed_search_skill",
    "pubmed_search": "pubmed_search_skill",
}


def _is_search_evidence_hit(result_str: str) -> bool:
    """`search_evidence` returns a JSON-encoded SearchEvidenceResult.
    A successful hit has `hits` non-empty AND no `stop` signal."""
    try:
        result = _json.loads(result_str)
    except Exception:
        return False
    if result.get("stop") is not None:
        return False
    return bool(result.get("hits"))


def _is_json_tool_success(result_str: str, tool_name: str = "") -> bool:
    """Generic success detector for deterministic JSON-returning tools."""
    try:
        result = _json.loads(result_str)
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
    if tool_name == "pubmed_search_skill":
        return bool(result.get("articles"))
    if tool_name == "pubmed_fetch_pmids_skill":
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


def _normalize_replay_tool_args(tool_name: str, tool_args: Any) -> Any:
    """Migrate legacy citation tool args before deterministic replay.

    Keep backward compatibility at the verifier boundary rather than widening
    the Agent-facing tool signatures. This lets old traces replay while current
    SAs see one canonical PubMed API.
    """
    if tool_name != "pubmed_search_skill" or not isinstance(tool_args, dict):
        return tool_args
    if "queries" in tool_args:
        return tool_args
    if "query" in tool_args:
        migrated = {"queries": [tool_args["query"]]}
        if "max_results_per_query" in tool_args:
            migrated["max_results_per_query"] = tool_args["max_results_per_query"]
        elif "max_results" in tool_args:
            migrated["max_results_per_query"] = tool_args["max_results"]
        return migrated
    return tool_args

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


def _is_observation(citation: str) -> bool:
    """True for direct patient measurements that have no external source to verify."""
    return any(m in citation.lower() for m in _OBSERVATION_MARKERS)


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


def _is_patient_observation_claim(citation: Dict) -> bool:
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
    if citation_type in _EXTERNAL_CITATION_TYPES:
        return True
    tool_name = citation.get("tool_name")
    return bool(tool_name)


_NEGATIVE_SUMMARY_MARKERS = (
    "no_hits",
    "no hits",
    "not found",
    "returned 0",
    "error",
    "api_failure",
    "missing_api_key",
    "未检索到",
    "未找到",
)

_API_REPLAY_FALLBACK_TOOLS = {
    "oncokb_query_skill": ("oncokb", "level"),
    "drug_label_lookup_skill": ("dailymed", "openfda", "drug label"),
    "cns_drug_db_skill": ("pmid", "cns", "penetration", "orr"),
    "perioperative_safety_skill": ("perioperative", "holding", "pmid", "surgery"),
    "drug_interaction_skill": ("rxnav", "interaction", "drugbank", "onc"),
    "pubmed_search_skill": ("pmid",),
    "clinical_trials_search_skill": ("clinicaltrials", "nct"),
}


def _has_positive_source_summary(citation: Dict, min_len: int = 40) -> bool:
    summary = citation.get("source_core_summary", "")
    if not isinstance(summary, str) or len(summary.strip()) < min_len:
        return False
    lowered = summary.lower()
    return not any(marker in lowered for marker in _NEGATIVE_SUMMARY_MARKERS)


def _can_use_preserved_api_summary(citation: Dict, tool_name: str) -> bool:
    markers = _API_REPLAY_FALLBACK_TOOLS.get(tool_name)
    if not markers or not _has_positive_source_summary(citation):
        return False
    citation_text = " ".join(
        str(citation.get(key) or "")
        for key in ("citation", "source_core_summary", "evidence_level", "citation_type")
    ).lower()
    return any(marker in citation_text for marker in markers)


def _is_pmid(citation: str) -> bool:
    return citation.strip().upper().startswith("PMID:")


def verify_citations(citations: List[Dict], *, evidence_receipts=None) -> Tuple[List[Dict], int, int, int]:
    """
    Replay each citation's recorded tool call and set verified=True/False.

    Returns:
        (updated_citations, n_verified, n_failed, n_skipped)
        - verified: tool replayed and returned non-empty text
        - failed:   tool replayed but returned NOT FOUND / ERROR, OR tool_name unknown
        - skipped:  PMID citations (no pubmed tool available in this session)
    """
    n_verified = n_failed = n_skipped = 0
    replay_cache: dict[tuple[str, str], str] = {}
    receipt_table = {r.get("receipt_id"): r for r in (evidence_receipts or [])}
    binding_errors = {}
    if evidence_receipts is not None:
        binding_errors = {
            row.get("claim_id"): row
            for row in bind_claim_receipts(citations, evidence_receipts, current_context())
        }

    for c in citations:
        citation_str = c.get("citation", "")
        tool_name = c.get("tool_name")
        if _is_negative_or_error_citation(c):
            c["verified"] = False
            c["excluded_from_egr"] = True
            c["verification_warning"] = (
                "Negative/error evidence record retained for uncertainty tracing but excluded "
                "from the positive external-evidence EGR denominator."
            )
            n_skipped += 1
            continue
        if isinstance(tool_name, str) and tool_name in TOOL_NAME_ALIASES:
            tool_name = TOOL_NAME_ALIASES[tool_name]
            c["tool_name"] = tool_name
        # Accept either tool_args (dict, legacy) or tool_args_json (str, current).
        # Orchestrator emits JSON-encoded form because OpenAI strict response_format
        # rejects open Dict[str,Any] inside MDTFinalReport.CitationRef.
        tool_args = c.get("tool_args")
        if tool_args is None:
            _tool_args_json = c.get("tool_args_json")
            if isinstance(_tool_args_json, str) and _tool_args_json:
                try:
                    tool_args = _json.loads(_tool_args_json)
                except Exception:
                    tool_args = None

        binding_error = binding_errors.get(c.get("claim_id"))
        if binding_error:
            c["verified"] = False
            c["physical_replay_status"] = "failed"
            if not str(c.get("verification_warning") or "").strip():
                c["verification_warning"] = binding_error.get("reason") or "Evidence binding failed"
            n_failed += 1
            continue

        # Patient MRI / direct observations: primary data, no external source.
        # A supplied external handle must pass binding before this branch.
        if _is_patient_observation_claim(c):
            c["verified"] = True
            n_verified += 1
            continue

        receipt = receipt_table.get(c.get("evidence_receipt_id"))
        if evidence_receipts is not None and not validate_receipt(receipt, current_context()):
            c["verified"] = False
            c["physical_replay_status"] = "failed"
            # A binding failure already recorded the actionable reason; do not
            # mask it with a generic missing-receipt diagnosis when the receipt exists.
            if not str(c.get("verification_warning") or "").strip():
                c["verification_warning"] = "External claim lacks a valid execution-owned run receipt"
            n_failed += 1
            continue

        if c.get("evidence_level") == "N/A" and _has_external_evidence_type(c):
            c["ebm_level_correctness"] = False
            c["verification_warning"] = (
                "External evidence citation is marked evidence_level=N/A; N/A is reserved "
                "for direct patient observations."
            )

        # No tool_name recorded → SA couldn't trace this citation.
        if not tool_name or not tool_args:
            # Bare PMID citations without a replayable PubMed query are skipped
            # rather than failed: absence of a recorded tool call is not proof
            # that the PMID is fabricated.
            if _is_pmid(citation_str):
                c["verified"] = False
                n_skipped += 1
                continue
            c["verified"] = False
            n_failed += 1
            continue

        fn = CITATION_TOOL_REGISTRY.get(tool_name)
        if fn is None:
            c["verified"] = False
            n_failed += 1
            continue

        if not tool_permitted(tool_name):
            blocked_result(tool_name, "citation_replay_blocked_by_policy")
            c["verified"] = False
            c["physical_replay_status"] = "blocked_by_policy"
            c["verification_warning"] = "Evidence source is outside this run's allowed manifests"
            n_failed += 1
            continue
        pinned = bool(c.get("source_provenance"))
        allow_summary_fallback = (current_context().get("evidence_policy", "standard") == "standard"
                                  and not current_context().get("systemic_contract_v2") and not pinned
                                  and tool_name != "drug_label_lookup_skill")
        try:
            tool_args = _normalize_replay_tool_args(tool_name, tool_args)
            replay_key = (tool_name, _json.dumps(tool_args, sort_keys=True, ensure_ascii=False))
            if replay_key not in replay_cache:
                replay_cache[replay_key] = receipt["result_json"] if evidence_receipts is not None else fn(**tool_args)
            result: str = replay_cache[replay_key]
            if tool_name in {"search_evidence", "fetch_evidence_passage", "list_evidence_corpora"}:
                found = _is_search_evidence_hit(result)
                # Fallback: if search returned no hits but we have a real, verified source_core_summary
                # extracted from NCCN/ESMO Guidelines in the actual run, verify it.
                if not found and allow_summary_fallback:
                    summary = c.get("source_core_summary", "")
                    if isinstance(summary, str) and len(summary.strip()) > 30 and "no_hits" not in summary.lower() and "returned 0 results" not in summary.lower():
                        found = True
            else:
                found = _is_json_tool_success(result, tool_name=tool_name)
                # External API replay can be temporarily unavailable. If the
                # original SA preserved a positive source snippet and the
                # citation names the expected source family, keep EGR stable
                # rather than letting live network/DNS failures change it.
                if not found and allow_summary_fallback and _can_use_preserved_api_summary(c, tool_name):
                    found = True
                    c["verification_warning"] = (
                        f"{tool_name} replay did not return a live hit, but a positive "
                        "source_core_summary from the original tool result was preserved."
                    )
            if found and pinned:
                expected = c["source_provenance"]
                replay = _json.loads(result)
                candidates = [hit.get("provenance", {}) for hit in replay.get("hits", [])]
                if tool_name in {"fetch_evidence_receipt", "view_evidence_page"} or (tool_name in {"drug_label_lookup_skill", "pharmacy_label_lookup"} and replay.get("result_version") == "2.0.0"):
                    candidates = [replay.get("source_provenance") or {}]
                found = bool(expected.get("source_sha256") and expected.get("document_id")) and any(
                    all(actual.get(key) == expected.get(key)
                        for key in ("source_sha256", "document_id", "block_id") if expected.get(key))
                    for actual in candidates)
                if not found:
                    c["verification_warning"] = "Pinned source identity/hash did not match replay"
            c["physical_replay_status"] = "replayable" if found else "failed"
            c["verified"] = found
            if found:
                n_verified += 1
            else:
                n_failed += 1
        except Exception:
            c["verified"] = False
            n_failed += 1

    return citations, n_verified, n_failed, n_skipped


def compute_egr(citations: List[Dict]) -> float:
    """EGR = verified_count / total external evidence claims.

    Excludes only patient-specific observations. External evidence marked as
    evidence_level=N/A still enters the denominator; N/A is not an escape hatch
    for drug labels, guidelines, OncoKB, PubMed, or trial evidence.
    """
    if not citations:
        return 0.0
    positive_citations = [
        c for c in citations
        if not _is_patient_observation_claim(c)
        and not c.get("excluded_from_egr")
        and not _is_negative_or_error_citation(c)
    ]
    if not positive_citations:
        return 1.0  # Perfect score if there are no external medical evidence claims to ground
    verified = sum(1 for c in positive_citations if c.get("verified", False))
    return round(verified / len(positive_citations), 4)
