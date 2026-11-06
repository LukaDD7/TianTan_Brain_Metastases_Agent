"""Bounded, role-labelled inputs for a resumed specialist repair.

The full clinical outputs remain in MDTState and execution receipts. A revision
needs other specialists' clinical observations, not another copy of their
reasoning, physical citation replay metadata, or failed placeholder outputs.
"""
import json
from copy import deepcopy


MAX_REVISION_CONTEXT_CHARS = 200_000
MAX_REVISION_OBSERVATION_CHARS = 1_000
MAX_REVISION_CLAIM_CHARS = 800

# Source-owned clinical facts/options; free-text reasoning and transport
# diagnostics are deliberately excluded. Every schema's citations are handled
# separately because their claims carry decision-relevant provenance handles.
_OBSERVATION_FIELDS = {
    "max_diameter_cm", "lesion_count", "midline_shift", "mass_effect_level",
    "hydrocephalus", "is_eloquent_area", "location_details", "edema_index",
    "hemorrhage_present", "local_rejected_alternatives",
    "oncokb_evidence_level", "variant_details", "further_testing_required",
    "testing_priority", "therapy_options", "drug_safety_disclosures", "clinical_trial_options",
    "primary_tumor_type", "histology", "systemic_control_status", "kps_score",
    "treatment_line", "treatment_line_certainty", "treatment_line_summary",
    "systemic_assessment", "cns_exposure_assessment", "pharmacy_assessment",
    "surgical_urgency", "surgical_goal", "surgical_rationale", "anesthesia_risk_asa",
    "bleeding_risk_concern", "medication_holding", "is_radioresistant_histology",
    "radiation_modality", "dose_fractionation", "dose_dual_track_verified",
    "radionecrosis_risk_score", "recommended_regimens", "historical_treatments",
    "has_targetable_mutation", "candidate_drug_list", "recommended_systemic_drug",
    "kdp_votes", "decision_confidence",
}

_CLAIM_PROJECTION_FIELDS = (
    "claim_id", "claim", "citation", "evidence_level",
    "evidence_handle", "evidence_receipt_id", "confidence", "uncertainty_type",
    "verified", "dual_track_verified", "verification_method",
    "source_provenance", "claim_type", "citation_type",
)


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
    """Project a current source without altering the source itself."""
    projected = {
        key: _bounded_observation_value(value) for key, value in (output or {}).items()
        if key in _OBSERVATION_FIELDS and not key.endswith("_citations")
    }
    surgical_claims = (output or {}).get("surgical_rationale")
    if isinstance(surgical_claims, list):
        projected["surgical_rationale"] = [
            _claim_projection(claim) for claim in surgical_claims if isinstance(claim, dict)
        ]
    for name, claims in (output or {}).items():
        if not name.endswith("_citations") or not isinstance(claims, list):
            continue
        projected[name] = [_claim_projection(claim) for claim in claims
                           if isinstance(claim, dict)]
    return projected


def revision_source_context(records, owner):
    """Bound every other current source; never manufacture clinical content."""
    parts = []
    for record in records or []:
        agent = record.get("agent")
        output = record.get("output") or {}
        if not agent or agent == owner or not isinstance(output, dict) or not output:
            continue
        status = record.get("status") or "unknown"
        header = {"agent": agent, "output_id": record.get("output_id"),
                  "source_revision": record.get("source_revision"), "status": status}
        if status != "success":
            # An _error/raw_text dict is an execution receipt, not a specialist
            # assessment. Do not feed it back as if it were clinical content.
            body = {"execution_status": "unavailable_for_clinical_revision",
                    "error_type": record.get("error_type")}
        else:
            body = _clinical_observation(output)
        parts.append(json.dumps({"source": header, "clinical_output": body},
                                ensure_ascii=False, separators=(",", ":")))
    text = "\n\n".join(parts)
    if len(text) <= MAX_REVISION_CONTEXT_CHARS:
        return text
    raise ValueError(
        f"Revision source context exceeds {MAX_REVISION_CONTEXT_CHARS} chars; "
        "refine the observation projection instead of silently dropping evidence."
    )


def revision_task_instructions(tasks):
    """Avoid repeating a large finding instruction in two request sections."""
    return json.dumps([{
        key: task.get(key) for key in (
            "finding_id", "owner", "target_field", "required_action", "description",
            "acceptance_checks", "status", "baseline_output_id", "baseline_revision",
            "checked_output_id", "checked_revision", "withdrawn_claim_ids",
            "mechanical_failures", "attempts",
        ) if task.get(key) not in (None, [], {})
    } for task in tasks or []], ensure_ascii=False, indent=2)
