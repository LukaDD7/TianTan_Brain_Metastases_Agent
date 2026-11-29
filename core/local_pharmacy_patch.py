"""Narrow evidence-identity repairs without rewriting a whole pharmacy review.

Only execution-owned evidence handles and exact patient-record substrings are
patched. Clinical wording, options and recommendations remain the SA's Output;
independent exact-generation review is still required before clinical closure.
"""
from copy import deepcopy
import json
import re
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.clinical_output_admission import valid_clinical_output
from core.evidence_receipts import bind_claim_receipts, _fetch_v1
from skills.evidence_reliability.scripts.handoff import receipt_handle
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import resolve_patient_record_quote


class PharmacyEvidencePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["evidence_handle", "source_quote"]
    evidence_handle: str = Field(
        description="Required for kind=evidence_handle: copy the selected candidate's full evidence_handle exactly; do not omit. Use an empty string only for kind=source_quote.")
    evidence_receipt_id: str = Field(
        description="Required for kind=evidence_handle: copy the matching candidate receipt_id exactly; do not omit. Use an empty string only for kind=source_quote.")
    source_quote: Optional[str] = Field(
        default=None,
        description="For kind=source_quote, copy one verbatim patient-record substring or null if unavailable; otherwise null.")

    @model_validator(mode="after")
    def required_identity(self):
        if self.kind == "evidence_handle" and not self.evidence_handle:
            raise ValueError("evidence_handle is required for an evidence-handle patch")
        return self


PATCH_KINDS = {"evidence_handle", "source_quote"}
MAX_LOCAL_CONTINUATION_READS = 12
MAX_LOCAL_PHARMACY_PATCH_ATTEMPTS = 2


WITHDRAWAL_ACTION_MARKERS = ("withdraw", "撤回", "删除", "移除")
WITHDRAWAL_REASON_MARKERS = (
    "lack", "unsupported", "not support", "no support", "insufficient evidence",
    "no evidence", "without direct evidence", "unverified", "no readable", "no usable",
    "缺乏", "不支持", "无支持", "证据不足", "无证据", "没有证据", "无直接证据",
    "没有直接证据", "无正文", "未能支持", "无法支持")
LIMITATION_MARKERS = (
    "limitation", "remaining", "next", "reassess", "re-evaluate",
    "限制", "后续", "重新评估", "待", "未能", "不能")
EXPLICIT_LIMITATION_MARKERS = ("limitation", "remaining", "限制", "剩余")
NEXT_STEP_MARKERS = ("next", "reassess", "re-evaluate", "后续", "下一步", "重新评估", "再评估", "待")
RETENTION_MARKERS = (
    "not withdraw", "retain", "keep", "continue", "不撤回", "未撤回", "并非撤回",
    "保留", "维持", "继续", "仍")
WITHDRAWAL_REJECTION_MARKERS = (
    "rejected", "rejection", "denied", "deny", "refused", "unsuccessful",
    "驳回", "否决", "拒绝", "未生效", "无效")
ORIGIN_MARKERS = ("previous", "prior", "上一版")
COLLECTIVE_MARKERS = ("all", "both", "these", "全部", "均", "这两条", "这些")
COLLECTIVE_EXCLUSION_MARKERS = ("other", "except", "其他", "其它", "除外", "排除")


def _claim_id_mentioned(disclosure, claim_id):
    if re.search(r"(?<![A-Za-z0-9_/])" + re.escape(claim_id) + r"(?![A-Za-z0-9_/])", disclosure):
        return True
    prefix, separator, number = claim_id.rpartition("_")
    if not separator or not number.isalnum():
        return False
    pattern = (r"(?<![A-Za-z0-9_/])([A-Za-z]+_)([A-Za-z0-9]+"
               r"(?:/(?:[A-Za-z]+_)?[A-Za-z0-9]+)+)(?![A-Za-z0-9_/])")
    for match in re.finditer(pattern, disclosure):
        members = match.group(2).split("/")
        if (match.group(1) == prefix + separator
                and any(number == member or claim_id == member for member in members)):
            return True
    return False


def _withdrawal_negated(clause):
    return bool(
        re.search(r"(?:没有|并非|不|未|没|非|无)(?:(?!撤回|删除|移除).){0,8}(?:撤回|删除|移除)", clause)
        or re.search(r"(?:not|no|never|n't)(?:(?!withdraw).){0,40}withdraw",
                     clause, flags=re.IGNORECASE)
        or re.search(r"\bwithdraw\w*\s+(?:(?:is|was|are|were)\s+)?(?:not|never)\b",
                     clause, flags=re.IGNORECASE)
        or re.search(r"\bwithdraw\w*\s*(?:status\s*)?[:=—–-]\s*(?:not|no|never)\b",
                     clause, flags=re.IGNORECASE))


def _withdrawal_pending(clause):
    return bool(
        re.search(r"(?:待|拟|建议|计划|将|准备|考虑)(?:(?!撤回|删除|移除).){0,8}(?:撤回|删除|移除)", clause)
        or re.search(r"(?:撤回|删除|移除)(?:待|尚未|未|进行中|计划|安排|将在|后将|后再)", clause)
        or re.search(r"\b(?:pending|proposed|planned)\b", clause, flags=re.IGNORECASE)
        or re.search(r"\b(?:will|would|shall|plan|propose)\b(?:(?!withdraw).){0,40}withdraw",
                     clause, flags=re.IGNORECASE))


def _without_disclosure_container_labels(clause):
    return re.sub(r"\blocal_rejected_alternatives\b", "", clause, flags=re.IGNORECASE)


def _claim_id_withdrawn(disclosure, claim_id):
    clauses = [clause for clause in re.split(r"[,，。；;！？!?\n]+|但", disclosure) if clause]
    target_clauses = [clause for clause in clauses if _claim_id_mentioned(clause, claim_id)]
    question_negated = any(re.search(
        re.escape(clause.rstrip()) + r"\s*\?\s*(?:no|not|never)\b",
        disclosure, flags=re.IGNORECASE) for clause in target_clauses)
    if question_negated or any(any(marker in clause.casefold()
               for marker in RETENTION_MARKERS)
           or any(marker in _without_disclosure_container_labels(clause).casefold()
                  for marker in WITHDRAWAL_REJECTION_MARKERS)
           or _withdrawal_negated(clause) or _withdrawal_pending(clause)
           for clause in target_clauses):
        return False
    if any(any(marker in clause.casefold() for marker in WITHDRAWAL_ACTION_MARKERS)
           for clause in target_clauses):
        return True
    if not any(
            any(marker in clause.casefold() for marker in ORIGIN_MARKERS)
            or re.search(r"原(?=\s*[A-Za-z]+_\d)", clause)
            for clause in target_clauses):
        return False
    any_claim_id = (r"(?<![A-Za-z0-9_/])[A-Za-z]+_[A-Za-z0-9]+"
                    r"(?:/(?:[A-Za-z]+_)?[A-Za-z0-9]+)*(?![A-Za-z0-9_/])")
    return any(
        any(marker in clause.casefold() for marker in WITHDRAWAL_ACTION_MARKERS)
        and any(marker in clause.casefold() for marker in COLLECTIVE_MARKERS)
        and not any(marker in clause.casefold() for marker in COLLECTIVE_EXCLUSION_MARKERS)
        and not any(marker in _without_disclosure_container_labels(clause).casefold()
                    for marker in WITHDRAWAL_REJECTION_MARKERS)
        and not _withdrawal_negated(clause)
        and not _withdrawal_pending(clause)
        and not re.search(any_claim_id, clause)
        for clause in clauses if clause not in target_clauses)


def disclosed_withdrawal_ids(disclosure):
    tokens = re.findall(
        r"(?<![A-Za-z0-9_/])(?:[A-Za-z]+_[A-Za-z0-9]+(?:/[A-Za-z0-9_]+)*|"
        r"[A-Za-z]+-[0-9]+)(?![A-Za-z0-9_/])", str(disclosure or ""))
    identities = set()
    for token in tokens:
        if "/" not in token:
            identities.add(token)
            continue
        prefix = token.split("_", 1)[0] + "_"
        for member in token.split("/"):
            identities.add(member if "_" in member else prefix + member)
    return sorted(value for value in identities if _claim_id_withdrawn(disclosure, value))


def _without_reference_lists(value):
    if isinstance(value, dict):
        return {key: _without_reference_lists(item) for key, item in value.items()
                if key not in {"evidence_ids", "option_ids"}}
    if isinstance(value, list):
        return [_without_reference_lists(item) for item in value]
    return value


def _disclosure_clauses(disclosure):
    return [clause for clause in re.split(r"[,，。；;！？!?\n]+|但", disclosure) if clause]


def _contains_any_claim_id(clause):
    return bool(re.search(
        r"(?<![A-Za-z0-9_/])[A-Za-z]+(?:_[A-Za-z0-9]+|-[0-9]+)"
        r"(?:/(?:[A-Za-z]+_)?[A-Za-z0-9]+)*(?![A-Za-z0-9_/])", clause))


def _reason_negated(clause):
    return bool(
        re.search(r"(?:并非|并不是|不是)(?:(?!缺乏|不支持|证据不足|无直接证据|没有直接证据|无证据|没有证据).){0,12}"
                  r"(?:缺乏|不支持|证据不足|无直接证据|没有直接证据|无证据|没有证据)", clause)
        or "证据充分" in clause
        or re.search(r"\b(?:not|no|never)\b(?:(?!unsupported|lacking|lack|insufficient).){0,30}"
                     r"(?:unsupported|lacking|lack|insufficient)", clause, flags=re.IGNORECASE)
        or re.search(r"\b(?:not|never)\s+(?:without\s+(?:direct\s+)?evidence|"
                     r"no\s+(?:evidence|support)|unverified|no\s+(?:readable|usable))\b",
                     clause, flags=re.IGNORECASE))


def _limitation_negated(clause):
    return bool(
        re.search(r"\b(?:no|not|without)\b(?:(?!remaining|limitation|next|reassess|re-evaluat).){0,40}"
                  r"(?:remaining|limitation|next|reassess|re-evaluat)", clause, flags=re.IGNORECASE)
        or re.search(r"\b(?:reassess\w*|re-evaluat\w*)\s+is\s+not\s+(?:needed|required)",
                     clause, flags=re.IGNORECASE)
        or re.search(r"(?:无|没有|无需|无须|不需要|不必)(?:剩余)?(?:限制|后续|下一步|重新评估|再评估)",
                     clause)
        or re.search(r"(?:remaining\s+)?limitation[^.;\n]*\b(?:unrelated|not related)\b",
                     clause, flags=re.IGNORECASE)
        or re.search(r"next\s+step[^.;\n]*\b(?:unrelated|not related)\b",
                     clause, flags=re.IGNORECASE)
        or re.search(r"(?:剩余)?限制[^。；\n]*无关|下一步[^。；\n]*无关", clause))


def _claim_scoped_marker(disclosure, claim_id, markers, negated=None):
    for clause in _disclosure_clauses(disclosure):
        lowered = clause.casefold()
        if not any(marker in lowered for marker in markers):
            continue
        if negated and negated(clause):
            continue
        if _claim_id_mentioned(clause, claim_id) or not _contains_any_claim_id(clause):
            return True
    return False


def _contains_list(value):
    if isinstance(value, list):
        return True
    return isinstance(value, dict) and any(_contains_list(item) for item in value.values())


def _disclosure_elements(value):
    value = _without_reference_lists(value)
    if isinstance(value, list):
        return [element for item in value for element in _disclosure_elements(item)]
    if isinstance(value, dict) and _contains_list(value):
        elements = []
        scalar_context = {key: item for key, item in value.items() if not _contains_list(item)}
        if scalar_context:
            elements.append(scalar_context)
        for item in value.values():
            if _contains_list(item):
                elements.extend(_disclosure_elements(item))
        return elements
    return [value]


def _withdrawal_disclosure_elements(output):
    from core.revision_context import iter_claim_collections, submitted_clinical_observation
    projection = submitted_clinical_observation(output, enforce_limits=False)
    claim_fields = {name for name, _ in iter_claim_collections(projection)}
    assessment = projection.get("pharmacy_assessment") or {}
    disclosures = []
    for finding in assessment.get("findings") or []:
        disclosures.extend(_disclosure_elements(finding))
    disclosures.append(str(assessment.get("limitations") or ""))
    for name, value in projection.items():
        if name == "pharmacy_assessment" or name in claim_fields:
            continue
        disclosures.extend(_disclosure_elements(value))
    return disclosures


def withdrawal_disclosure_visible(output, claim_id, *, elements=None):
    """Check exact-ID visibility only; clinical adequacy remains review-owned."""
    elements = _withdrawal_disclosure_elements(output) if elements is None else elements
    return any(_claim_id_withdrawn(
        element if isinstance(element, str) else json.dumps(element, ensure_ascii=False), claim_id)
        for element in elements)


def require_complete_withdrawal_disclosure(
        output, claim_id, *, require_explicit_next_step=False, require_reason=True):
    """Mechanical visibility of withdrawal rationale, never automatic approval."""
    for element in _withdrawal_disclosure_elements(output):
        disclosure = element if isinstance(element, str) else json.dumps(element, ensure_ascii=False)
        if not _claim_id_withdrawn(disclosure, claim_id):
            continue
        if require_reason and not _claim_scoped_marker(
                disclosure, claim_id, WITHDRAWAL_REASON_MARKERS, _reason_negated):
            continue
        if not _claim_scoped_marker(
                disclosure, claim_id, LIMITATION_MARKERS, _limitation_negated):
            continue
        if require_explicit_next_step and not _claim_scoped_marker(
                disclosure, claim_id, EXPLICIT_LIMITATION_MARKERS, _limitation_negated):
            continue
        if require_explicit_next_step and not _claim_scoped_marker(
                disclosure, claim_id, NEXT_STEP_MARKERS, _limitation_negated):
            continue
        return {"complete": True, "reason": None}
    return {"complete": False, "reason": "withdrawal_disclosure_required"}


def complete_label_section_reads(store, context, claims):
    """Replay exact unread windows before asking a model for a handle patch."""
    added = []
    for claim in claims or []:
        if not bind_claim_receipts([claim], store.rows(), context):
            # Existing reads already cover the selected source; no new evidence
            # execution or patch generation should be purchased.
            continue
        handle = claim.get("evidence_handle") or claim.get("evidence_receipt_id")
        if not handle:
            continue
        offset = 0
        for _ in range(MAX_LOCAL_CONTINUATION_READS):
            current = json.loads(_fetch_v1(store, context, handle, offset, 6000, ""))
            if current.get("status") != "success":
                break
            row = store.get(current["evidence_receipt_id"])
            if not any(existing["receipt_id"] == row["receipt_id"] for existing in added):
                added.append(row)
            next_offset = current.get("continuation_offset")
            if next_offset is None:
                break
            offset = next_offset
            handle = current.get("continuation_handle") or handle
    return added


def eligible_pharmacy_patch_task(task, record):
    """Return a narrow repair kind only for an identity/quote execution defect."""
    if not isinstance(task, dict) or not valid_clinical_output(record):
        return None
    attempts = task.get("attempts", 0)
    if (not isinstance(attempts, int) or isinstance(attempts, bool) or attempts < 0
            or attempts >= MAX_LOCAL_PHARMACY_PATCH_ATTEMPTS):
        return None
    finding = str(task.get("finding_id") or "")
    target = str(task.get("target_field") or "")
    task_text = " ".join(str(task.get(key) or "") for key in (
        "description", "required_action", "mechanical_failures"))
    if ("normalization_metadata_is_not_clinical_evidence" in task_text
            or "Drug-name normalization is operational metadata" in task_text):
        return None
    if finding.startswith("binding_") and target.startswith("ph_"):
        return "evidence_handle"
    if target.startswith("fact_checks.") and task.get("acceptance_checks") == []:
        return "source_quote"
    return None


def _binding_target(output, claim_id):
    matches = [(field, index, claim) for field, claims in output.items()
               if field.endswith("_citations") and isinstance(claims, list)
               for index, claim in enumerate(claims)
               if isinstance(claim, dict) and claim.get("claim_id") == claim_id]
    if len(matches) != 1:
        raise ValueError("Local evidence patch requires one exact claim identity")
    return matches[0]


def _fact_target(output, parameter):
    assessment = output.get("pharmacy_assessment") or {}
    matches = [row for row in assessment.get("fact_checks") or []
               if isinstance(row, dict) and row.get("parameter") == parameter]
    if len(matches) != 1:
        raise ValueError("Local source-quote patch requires one exact fact_check")
    return matches[0]


def _candidate_receipts(receipts, claim):
    """Small discovery list; full text stays behind actual receipt reads."""
    candidates = []
    seen = set()
    for row in receipts or []:
        if row.get("receipt_id") in seen:
            continue
        seen.add(row.get("receipt_id"))
        if row.get("tool_name") != "fetch_evidence_receipt":
            continue
        body = json.loads(row.get("result_json") or "{}")
        handle = receipt_handle(row)
        if (body.get("status") != "success"
                or not isinstance(body.get("text"), str)):
            continue
        # Existing executed identities only, not semantic endorsements. Claim
        # terms order the directory; the model must still read the source.
        text = body.get("text", "").casefold()
        terms = [term for term in claim.get("claim", "").casefold().split()
                 if len(term) > 5]
        # Prefer complete, claim-relevant source windows over unrelated sections.
        # This is a discovery heuristic only, never semantic support approval.
        required_terms = []
        for phrase in ("100 mg", "75 mg", "50 mg", "once daily", "swallow", "missed", "vomiting"):
            if phrase in claim.get("claim", "").casefold():
                required_terms.append(phrase)
        score = sum(term in text for term in terms) + 5 * sum(term in text for term in required_terms)
        if required_terms and not all(term in text for term in required_terms):
            continue
        if required_terms and not all(term in text for term in required_terms):
            score -= 100
        if body.get("source_selector") == "section:dosage_administration":
            score += 10
        if body.get("offset") == 0:
            score += 5
        excerpt = body.get("text", "")
        if score < 0:
            continue
        candidates.append((score, {
            "receipt_id": row["receipt_id"], "evidence_handle": handle,
            "parent_receipt_id": body.get("parent_receipt_id"),
            "source_selector": body.get("source_selector"),
            "source_kind": body.get("source_kind"),
            "text_chars": len(excerpt),
            "evidence_excerpt": excerpt[:1200],
            "instruction": "Read this exact excerpt before selecting its returned evidence_handle; do not copy an unrelated handle.",
        }))
    return [row for _, row in sorted(candidates, key=lambda item: (-item[0], item[1]["receipt_id"]))[:5]]


def pharmacy_patch_prompt(task, record, patient_input, receipts):
    """Project only the local repair and read discovery, not a clinical rewrite."""
    kind = eligible_pharmacy_patch_task(task, record)
    if kind is None:
        raise ValueError("This finding is not eligible for a local evidence patch")
    output = record.get("output") or {}
    if kind == "evidence_handle":
        claim_id = task["target_field"]
        _, _, claim = _binding_target(output, claim_id)
        return kind, json.dumps({
            "task": "Read an actual receipt and repair only this claim's evidence_handle/evidence_receipt_id. Do not rewrite its clinical claim or any other field.",
            "finding_id": task.get("finding_id"), "claim": claim,
            "mechanical_failure": task.get("mechanical_failures") or task.get("description"),
            "candidate_read_receipts": _candidate_receipts(receipts, claim),
            "return": {"kind": "evidence_handle", "evidence_handle": "actual returned evidence_handle", "evidence_receipt_id": "matching actual receipt_id", "source_quote": None},
        }, ensure_ascii=False)
    parameter = task["target_field"].split(".", 1)[1]
    fact = _fact_target(output, parameter)
    quote = fact.get("source_quote")
    start = patient_input.find(quote) if quote else -1
    context = patient_input[max(0, start - 150):start + len(quote) + 150] if start >= 0 else patient_input[:4000]
    return kind, json.dumps({
        "task": "Return only an exact continuous source_quote substring from the original patient record. Do not change clinical assessment or invent a lab value.",
        "finding_id": task.get("finding_id"), "fact_check": fact,
        "mechanical_failure": task.get("mechanical_failures") or task.get("description"),
        "patient_record_excerpt": context,
        "return": {"kind": "source_quote", "source_quote": "exact substring or null when no verbatim fact is available", "evidence_handle": None, "evidence_receipt_id": None},
    }, ensure_ascii=False)


def apply_pharmacy_evidence_patch(record, task, patch, patient_input, receipts, context):
    """Append no history here; return one new exact Output record for graph review."""
    kind = eligible_pharmacy_patch_task(task, record)
    if kind is None or not isinstance(patch, dict):
        raise ValueError("Invalid local evidence patch")
    output = deepcopy(record.get("output") or {})
    if kind == "evidence_handle":
        _, _, claim = _binding_target(output, task["target_field"])
        handle = patch.get("evidence_handle")
        if not isinstance(handle, str) or not handle:
            raise ValueError("Local evidence patch must return an actual evidence_handle")
        claim["evidence_handle"] = handle
        claim["evidence_receipt_id"] = patch.get("evidence_receipt_id")
    else:
        fact = _fact_target(output, task["target_field"].split(".", 1)[1])
        quote = patch.get("source_quote")
        if quote is not None:
            quote = resolve_patient_record_quote(quote, patient_input)
            if quote is None:
                raise ValueError("Source quote must be a verbatim continuous patient-record substring")
        fact["source_quote"] = quote
    findings = []
    for field, claims in output.items():
        if field.endswith("_citations") and isinstance(claims, list):
            findings.extend(bind_claim_receipts(claims, receipts, context))
    from schemas.v6_expert_schemas import OncologyPharmacyOutput
    output = OncologyPharmacyOutput.model_validate(output).model_dump()
    updated = {
        **deepcopy(record), "output": output, "binding_findings": findings,
        "status": "success",
        "source_revision": record["source_revision"] + 1,
        "output_id": record["output_id"].rsplit("/", 1)[0] + "/" + str(record["source_revision"] + 1),
        "extraction_method": "direct_structured_completion",
        "local_evidence_patch": {
            "finding_id": task["finding_id"], "kind": kind,
            "source_output_id": record["output_id"],
            "source_revision": record["source_revision"],
        },
    }
    return updated
