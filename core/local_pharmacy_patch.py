"""Narrow evidence-identity repairs without rewriting a whole pharmacy review.

Only execution-owned evidence handles and exact patient-record substrings are
patched. Clinical wording, options and recommendations remain the SA's Output;
independent exact-generation review is still required before clinical closure.
"""
from copy import deepcopy
import json
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core.clinical_output_admission import valid_clinical_output
from core.evidence_receipts import bind_claim_receipts, _fetch_v1
from skills.evidence_reliability.scripts.handoff import receipt_handle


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


def require_complete_withdrawal_disclosure(output, claim_id):
    """Mechanical visibility of withdrawal rationale, never automatic approval."""
    assessment = (output or {}).get("pharmacy_assessment") or {}
    disclosure = json.dumps({
        "findings": assessment.get("findings") or [],
        "limitations": assessment.get("limitations") or "",
    }, ensure_ascii=False)
    if claim_id not in disclosure:
        return {"complete": False, "reason": "withdrawal_disclosure_required"}
    lowered = disclosure.casefold()
    if not any(marker in lowered for marker in (
            "withdraw", "撤回", "lack", "unsupported", "not support", "不支持", "缺乏")):
        return {"complete": False, "reason": "withdrawal_disclosure_required"}
    if not any(marker in lowered for marker in (
            "limitation", "remaining", "next", "reassess", "re-evaluate",
            "限制", "后续", "重新评估", "待", "未能", "不能")):
        return {"complete": False, "reason": "withdrawal_disclosure_required"}
    return {"complete": True, "reason": None}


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
    finding = str(task.get("finding_id") or "")
    target = str(task.get("target_field") or "")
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
        if quote is not None and (not isinstance(quote, str) or quote not in patient_input):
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
