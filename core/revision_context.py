"""Bounded, role-labelled inputs for a resumed specialist repair.

The full clinical outputs remain in MDTState and execution receipts. A revision
needs other specialists' clinical observations, not another copy of their
reasoning, physical citation replay metadata, or failed placeholder outputs.
"""
import json
from copy import deepcopy

from core.clinical_output_admission import valid_clinical_output


MAX_REVISION_CONTEXT_CHARS = 200_000
MAX_REVISION_OBSERVATION_CHARS = 1_000
MAX_REVISION_CLAIM_CHARS = 800
MAX_REVISION_REVIEW_FEEDBACK_CHARS = 4_000
MAX_SUBMITTED_OBSERVATION_CHARS = 4_000
MAX_SUBMITTED_REVIEW_OUTPUT_CHARS = 80_000
MAX_SUBMITTED_REVIEW_BATCH_CHARS = 120_000

CLAIM_WITHDRAWAL_DISCLOSURE_INSTRUCTION = (
    "When correcting, qualifying or re-finding an existing claim, keep its exact claim_id; "
    "do not rename it or replace it with multiple new IDs. If withdrawing, remove the old "
    "claim and every evidence/reference link to its ID, and add a separate "
    "local_rejected_alternatives entry for each withdrawn ID, with the exact claim ID in "
    "the entry, stating: withdrawn; why the prior wording lacked support; the remaining "
    "limitation; and the next action. An old ID that disappears through renaming or "
    "splitting is also withdrawn and needs its own disclosure. A newly independent claim "
    "does not inherit the old claim's review or closure. Do not put this disclosure only "
    "in reasoning, which the independent reviewer cannot see."
)

# Source-owned clinical facts/options; free-text reasoning and transport
# diagnostics are deliberately excluded. Every schema's citations are handled
# separately because their claims carry decision-relevant provenance handles.
from schemas.v6_expert_schemas import (
    ImagingOutput, MolecularOutput, NeurosurgeryOutput, OncologyPharmacyOutput,
    PrimaryOncologyOutput, PrimaryOncologyOutputV2, RadiationOutput,
)

_SOURCE_OUTPUT_SCHEMAS = (
    ImagingOutput, PrimaryOncologyOutput, PrimaryOncologyOutputV2,
    NeurosurgeryOutput, RadiationOutput, MolecularOutput, OncologyPharmacyOutput,
)
_EXCLUDED_OBSERVATION_FIELDS = {
    "reasoning", "payload_version", "contract_id", "contract_version",
}
_OBSERVATION_FIELDS = {
    field for schema in _SOURCE_OUTPUT_SCHEMAS for field in schema.model_fields
} - _EXCLUDED_OBSERVATION_FIELDS

_CLAIM_PROJECTION_FIELDS = (
    "claim_id", "claim", "citation", "evidence_level",
    "evidence_handle", "evidence_receipt_id", "confidence", "uncertainty_type",
    "verified", "dual_track_verified", "verification_method",
    "source_provenance", "claim_type", "citation_type",
)


def iter_claim_collections(output):
    for name, value in (output or {}).items():
        if (name.endswith("_citations") or name == "surgical_rationale") and isinstance(value, list):
            yield name, value


def _bounded_text(value, limit=MAX_REVISION_OBSERVATION_CHARS):
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    text = str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + f"…[TRUNCATED {len(text) - limit} chars; full source in checkpoint]"


def _bounded_observation_value(value):
    """Retain the full field structure while bounding verbose clinical prose."""
    if isinstance(value, str):
        return _bounded_text(value)
    if isinstance(value, list):
        return [_bounded_observation_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _bounded_observation_value(item) for key, item in value.items()}
    return deepcopy(value)


def _claim_projection(claim):
    projected = {
        key: _bounded_text(claim.get(key), MAX_REVISION_CLAIM_CHARS)
        for key in _CLAIM_PROJECTION_FIELDS if claim.get(key) is not None
    }
    if isinstance(claim.get("source_provenance"), dict):
        # Compact identity/citation anchors, not raw replay payloads.
        projected["source_provenance"] = _bounded_observation_value({
            key: value for key, value in claim["source_provenance"].items()
            if key not in {"text", "raw_text", "tool_args", "tool_args_json"}
        })
    return projected


def _clinical_observation(output):
    """Project a current source for a resumed SA revision, not for final review."""
    claim_fields = {name for name, _ in iter_claim_collections(output)}
    projected = {
        key: _bounded_observation_value(value) for key, value in (output or {}).items()
        if key in _OBSERVATION_FIELDS and key not in claim_fields
    }
    for name, claims in iter_claim_collections(output):
        projected[name] = [_claim_projection(claim) for claim in claims
                           if isinstance(claim, dict)]
    return projected


def _looks_like_cited_claim(value):
    return bool({"claim", "citation"} <= value.keys()) and any(field in value for field in (
        "claim_id", "evidence_handle", "evidence_receipt_id",
        "source_core_summary", "source_provenance", "tool_args", "tool_args_json",
    ))


def _bounded_clinical_value(value, limit=MAX_SUBMITTED_OBSERVATION_CHARS):
    """Do not truncate a submitted clinical statement or drop list elements."""
    if isinstance(value, str):
        if limit is not None and len(value) > limit:
            raise ValueError(
                f"Submitted clinical observation exceeds {limit} chars; "
                "the full Output remains in the checkpoint, but it cannot be clinically reviewed losslessly."
            )
        return value
    if isinstance(value, list):
        return [_bounded_clinical_value(item, limit) for item in value]
    if isinstance(value, dict):
        if _looks_like_cited_claim(value):
            return review_citation_projection(value, max_chars=limit)
        return {key: _bounded_clinical_value(item, limit) for key, item in value.items()}
    return deepcopy(value)


def review_citation_projection(
        claim, *, include_source_summary=False, max_chars=MAX_SUBMITTED_OBSERVATION_CHARS):
    """Keep exact clinical text and evidence identity; never truncate a handle."""
    projected = {
        field: deepcopy(claim.get(field)) for field in (
            "claim_id", "claim", "citation", "evidence_level",
            "evidence_handle", "evidence_receipt_id", "uncertainty_type",
            "verified", "verification_method",
        ) if claim.get(field) is not None
    }
    if include_source_summary and claim.get("source_core_summary") is not None:
        projected["source_core_summary"] = deepcopy(claim["source_core_summary"])
    for field in ("claim_id", "claim", "citation", "evidence_handle", "evidence_receipt_id",
                  *(("source_core_summary",) if include_source_summary else ())):
        value = projected.get(field)
        if max_chars is not None and isinstance(value, str) and len(value) > max_chars:
            raise ValueError(
                f"Submitted citation field {field} exceeds {max_chars} chars; "
                "exact clinical text and evidence handles cannot be truncated for review."
            )
    return projected


def submitted_clinical_observation(output, *, enforce_limits=True):
    """Bound one submitted Output without inferring SA fields from report labels.

    Citation provenance stays in the checkpoint: claim/citation text, levels and
    execution handles are enough for this clinical review.  A bound-claim repair
    has its own narrow evidence projection in ``core.audit_identity``.
    """
    projected = {}
    limit = MAX_SUBMITTED_OBSERVATION_CHARS if enforce_limits else None
    claim_fields = {name for name, _ in iter_claim_collections(output)}
    for key, value in (output or {}).items():
        if key in _OBSERVATION_FIELDS and key not in claim_fields:
            projected[key] = _bounded_clinical_value(value, limit)
    for key, value in iter_claim_collections(output):
        projected[key] = [review_citation_projection(claim, max_chars=limit) for claim in value
                          if isinstance(claim, dict)]
    serialized = json.dumps(projected, ensure_ascii=False, separators=(",", ":"))
    if enforce_limits and len(serialized) > MAX_SUBMITTED_REVIEW_OUTPUT_CHARS:
        raise ValueError(
            f"Submitted clinical observation exceeds {MAX_SUBMITTED_REVIEW_OUTPUT_CHARS} chars; "
            "refine the source output before clinical review instead of silently dropping evidence."
        )
    return projected


def revision_source_context(records, owner):
    """Bound every other current source; never manufacture clinical content."""
    parts = []
    for record in records or []:
        agent = record.get("agent")
        output = record.get("output") or {}
        if (not agent or agent == owner or not isinstance(output, dict)
                or not output or not valid_clinical_output(record)):
            continue
        status = record.get("status") or "unknown"
        header = {"agent": agent, "output_id": record.get("output_id"),
                  "source_revision": record.get("source_revision"), "status": status}
        body = _clinical_observation(output)
        rendered = json.dumps({"source": header, "clinical_output": body},
                              ensure_ascii=False, indent=2)
        parts.append("\n".join(line.lstrip(" ") for line in rendered.splitlines()))
    text = "\n\n".join(parts)
    if len(text) <= MAX_REVISION_CONTEXT_CHARS:
        return text
    raise ValueError(
        f"Revision source context exceeds {MAX_REVISION_CONTEXT_CHARS} chars; "
        "refine the observation projection instead of silently dropping evidence."
    )


def _review_feedback(review):
    """Project the auditor's clinical verdict for the SA that must repair it.

    The rationale is the only new clinical information in the ledger entry: it
    names exactly which part of the prior submission still fails the repair.
    ``status`` distinguishes a partial repair (unresolved) from a genuinely
    impossible one (blocked). Transport/receipt bookkeeping fields never reach
    the specialist prompt; oversized rationale text is bounded, never dropped.
    """
    if not isinstance(review, dict):
        return None
    rationale = review.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        return None
    review = {
        key: review.get(key)
        for key in ("status", "rationale", "checked_output_id", "checked_revision")
        if review.get(key) is not None
    }
    if len(rationale) > MAX_REVISION_REVIEW_FEEDBACK_CHARS:
        review["rationale"] = (
            rationale[:MAX_REVISION_REVIEW_FEEDBACK_CHARS]
            + f"…[TRUNCATED {len(rationale) - MAX_REVISION_REVIEW_FEEDBACK_CHARS} chars; full review in ledger]")
    return review


def revision_task_instructions(tasks):
    """Avoid repeating a large finding instruction in two request sections."""
    rows = []
    for task in tasks or []:
        row = {
            key: task.get(key) for key in (
                "finding_id", "owner", "target_field", "required_action", "description",
                "acceptance_checks", "status", "baseline_output_id", "baseline_revision",
                "checked_output_id", "checked_revision", "withdrawn_claim_ids",
                "mechanical_failures", "attempts",
            ) if task.get(key) not in (None, [], {})
        }
        if any(isinstance(check, dict) and check.get("kind") == "bound_claims"
               for check in task.get("acceptance_checks") or []):
            row["withdrawal_disclosure_contract"] = CLAIM_WITHDRAWAL_DISCLOSURE_INSTRUCTION
        feedback = _review_feedback(task.get("clinical_review"))
        if feedback is not None:
            row["prior_clinical_review"] = feedback
        rows.append(row)
    return json.dumps(rows, ensure_ascii=False, indent=2)
