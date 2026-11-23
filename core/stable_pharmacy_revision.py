"""Task-scoped pharmacy revisions merged deterministically into the prior Output."""
from copy import deepcopy
from functools import lru_cache
import json
from typing import Literal, Optional, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from schemas.pharmacy import (
    EvidenceObligationDraft,
    EvidenceSupportRowDraft,
    PharmacyAssessment,
    PharmacyFactCheck,
    PharmacyOptionReview,
    PharmacySafetyCondition,
    ReviewFinding,
)
from schemas.systemic_therapy import Reassessment, RegimenComponent
from schemas.v6_expert_schemas import (
    CitedClaim, OncologyPharmacyOutput, pharmacy_output_draft_schema,
)


def validate_stable_pharmacy_prior_output(prior_output):
    try:
        return OncologyPharmacyOutput.model_validate(prior_output), False
    except (TypeError, ValueError):
        return pharmacy_output_draft_schema().model_validate(prior_output), True


class PharmacyRecoveryAssessment(BaseModel):
    review_version: Literal["1.0.0"] = "1.0.0"
    source_context_sha256: Optional[str] = None
    evidence_support_matrix: Optional[list[EvidenceSupportRowDraft]] = None
    medication_reconciliation: Optional[list[RegimenComponent]] = None
    option_reviews: Optional[list[PharmacyOptionReview]] = None
    eligibility_and_safety: Optional[list[PharmacySafetyCondition]] = None
    monitoring_and_reassessment: Optional[list[Reassessment]] = None
    fact_checks: Optional[list[PharmacyFactCheck]] = None
    evidence_obligations: Optional[list[EvidenceObligationDraft]] = None
    findings: Optional[list[ReviewFinding]] = None
    limitations: Optional[str] = None
    source_sa_output_id: Optional[str] = None
    source_revision: Optional[int] = None


class OncologyPharmacyRecoveryOutput(BaseModel):
    payload_version: Literal["1.0.0"] = "1.0.0"
    contract_id: Literal["TTBM-MDT-PHARMACY"] = "TTBM-MDT-PHARMACY"
    contract_version: Literal["1.0.0-rc.1"] = "1.0.0-rc.1"
    pharmacy_assessment: PharmacyRecoveryAssessment
    pharmacy_citations: list[CitedClaim] = Field(default_factory=list)


def pharmacy_recovery_output_schema(tasks, prior_output=None):
    scope = revision_scope(tasks, prior_output)
    required = {
        name: (PharmacyRecoveryAssessment.model_fields[name].annotation, Field(...))
        for name in sorted(_ASSESSMENT_FIELDS)
        if name in scope
    }
    assessment_schema = create_model(
        "TaskScopedPharmacyRecoveryAssessment",
        __base__=PharmacyRecoveryAssessment,
        **required,
    )
    return create_model(
        "OncologyPharmacyRecoveryOutput",
        __base__=OncologyPharmacyRecoveryOutput,
        pharmacy_assessment=(assessment_schema, Field(...)),
    )


def _require_unique_obligation_ids(self):
    ids = [row.obligation_id for row in self.evidence_obligations or []]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate stable pharmacy evidence obligation IDs are not allowed")
    return self


def _require_stable_clinical_change(self):
    metadata_fields = {"revision_note", "withdraw_claim_ids", "withdrawal_disclosure"}
    if not self.withdraw_claim_ids and all(
            getattr(self, name) is None
            for name in type(self).model_fields if name not in metadata_fields):
        raise ValueError(
            "Stable pharmacy revision requires a clinical field update or claim withdrawal")
    return self


StablePharmacyRevisionOutput = create_model(
    "StablePharmacyRevisionOutput",
    __config__=ConfigDict(extra="ignore"),
    __validators__={
        "require_unique_obligation_ids": model_validator(mode="after")(
            _require_unique_obligation_ids),
        "require_clinical_change": model_validator(mode="after")(
            _require_stable_clinical_change),
    },
    revision_note=(str, Field(min_length=1)),
    pharmacy_citations=(Optional[list[CitedClaim]], None),
    withdraw_claim_ids=(list[str], Field(default_factory=list)),
    withdrawal_disclosure=(Optional[str], None),
    evidence_support_matrix=(Optional[list[EvidenceSupportRowDraft]], None),
    medication_reconciliation=(Optional[list[RegimenComponent]], None),
    option_reviews=(Optional[list[PharmacyOptionReview]], None),
    eligibility_and_safety=(Optional[list[PharmacySafetyCondition]], None),
    monitoring_and_reassessment=(Optional[list[Reassessment]], None),
    fact_checks=(Optional[list[PharmacyFactCheck]], None),
    evidence_obligations=(Optional[list[EvidenceObligationDraft]], None),
    findings=(Optional[list[ReviewFinding]], None),
    limitations=(Optional[str], None),
)


def stable_pharmacy_revision_schema(tasks, prior_output=None):
    scope = revision_scope(tasks, prior_output)
    required = {}
    for name in sorted(scope):
        if name not in StablePharmacyRevisionOutput.model_fields:
            continue
        annotation = StablePharmacyRevisionOutput.model_fields[name].annotation
        if get_origin(annotation) is Union:
            annotation = next(arg for arg in get_args(annotation) if arg is not type(None))
        required[name] = (annotation, Field(...))
    return create_model(
        "StablePharmacyRevisionOutput",
        __base__=StablePharmacyRevisionOutput,
        **required,
    )


_ASSESSMENT_FIELDS = {
    "evidence_support_matrix",
    "medication_reconciliation",
    "option_reviews",
    "eligibility_and_safety",
    "monitoring_and_reassessment",
    "fact_checks",
    "evidence_obligations",
    "findings",
    "limitations",
}
_UPSERT_IDENTITIES = {
    "pharmacy_citations": "claim_id",
    "option_reviews": "source_option_id",
    "eligibility_and_safety": "condition_id",
    "fact_checks": "parameter",
    "evidence_obligations": "obligation_id",
    "findings": "finding_id",
}
_REPLACE_FIELDS = {
    "evidence_support_matrix",
    "medication_reconciliation",
    "monitoring_and_reassessment",
    "limitations",
}
_EVIDENCE_LINK_FIELDS = _ASSESSMENT_FIELDS - {"limitations"}
_NEW_CLAIM = "<new_claim_id>"


def _scope_all():
    return {"pharmacy_citations": "*", **{field: "*" for field in _ASSESSMENT_FIELDS}}


def revision_scope(tasks, prior_output=None):
    scope = {}
    for task in tasks or []:
        target = str(task.get("target_field") or "").removeprefix("pharmacy_assessment.")
        if target in {"", "pharmacy_assessment", "source_context_sha256"}:
            if target in {"pharmacy_assessment", "source_context_sha256"}:
                scope.update(_scope_all())
            continue
        if target == "pharmacy_citations":
            scope["pharmacy_citations"] = "*"
            continue
        if target.startswith("pharmacy_citations."):
            target = target.split(".", 1)[1]
        if target.startswith("ph_"):
            scope.setdefault("pharmacy_citations", set())
            if scope["pharmacy_citations"] != "*":
                scope["pharmacy_citations"].add(target)
            continue
        field, separator, identity = target.partition(".")
        if field not in _ASSESSMENT_FIELDS:
            continue
        if (field == "eligibility_and_safety"
                and "fact_checks/findings/limitations" in str(task.get("required_action") or "")):
            scope["limitations"] = "*"
            scope["findings"] = "*"
            if prior_output is None:
                scope["fact_checks"] = "*"
            elif scope.get("fact_checks") != "*":
                assessment = (prior_output or {}).get("pharmacy_assessment") or {}
                scope["fact_checks"] = {
                    row["parameter"] for row in assessment.get("fact_checks") or []
                    if isinstance(row, dict) and row.get("parameter")
                }
        if field in _EVIDENCE_LINK_FIELDS:
            scope.setdefault("pharmacy_citations", set())
            if scope["pharmacy_citations"] != "*":
                scope["pharmacy_citations"].add(_NEW_CLAIM)
        if not separator or field in _REPLACE_FIELDS:
            scope[field] = "*"
            continue
        scope.setdefault(field, set())
        if scope[field] != "*":
            scope[field].add(identity)
    claim_scope = scope.get("pharmacy_citations")
    if prior_output is not None and isinstance(claim_scope, set):
        withdrawable = claim_scope - {_NEW_CLAIM}
        assessment = (prior_output or {}).get("pharmacy_assessment") or {}
        for field in _EVIDENCE_LINK_FIELDS:
            rows = assessment.get(field) or []
            if not isinstance(rows, list):
                continue
            affected = [row for row in rows
                        if isinstance(row, dict) and _evidence_references(row) & withdrawable]
            if not affected:
                continue
            identity_key = _UPSERT_IDENTITIES.get(field)
            if identity_key is None:
                scope[field] = "*"
                continue
            scope.setdefault(field, set())
            if scope[field] != "*":
                scope[field].update(row[identity_key] for row in affected if row.get(identity_key))
    if scope.get("evidence_obligations") == "*":
        scope["limitations"] = "*"
    return scope


def _public_scope(scope):
    return {
        field: "*" if identities == "*" else sorted(identities)
        for field, identities in sorted(scope.items())
    }


def restore_recovery_obligation_identities(output, prior_output):
    restored = deepcopy(output)
    assessment = restored.get("pharmacy_assessment") or {}
    candidate = assessment.get("evidence_obligations")
    prior = ((prior_output or {}).get("pharmacy_assessment") or {}).get(
        "evidence_obligations") or []
    if not isinstance(candidate, list) or not candidate or len(candidate) > len(prior):
        return restored
    ids = [row.get("obligation_id") for row in candidate]
    if len(ids) == len(set(ids)):
        return restored

    def signature(row):
        return tuple(json.dumps(row.get(field), ensure_ascii=False, sort_keys=True)
                     for field in ("option_ids", "drug_or_regimen", "purpose"))

    prior_signatures = [signature(row) for row in prior]
    candidate_signatures = [signature(row) for row in candidate]

    @lru_cache(maxsize=None)
    def alignments(candidate_index, prior_start):
        if candidate_index == len(candidate):
            return ((),)
        matches = []
        for prior_index in range(prior_start, len(prior)):
            if candidate_signatures[candidate_index] != prior_signatures[prior_index]:
                continue
            for suffix in alignments(candidate_index + 1, prior_index + 1):
                matches.append((prior_index, *suffix))
                if len(matches) == 2:
                    return tuple(matches)
        return tuple(matches)

    aligned = alignments(0, 0)
    if len(aligned) != 1:
        return restored
    for row, prior_index in zip(candidate, aligned[0]):
        row["obligation_id"] = prior[prior_index]["obligation_id"]
    return restored


def project_full_pharmacy_revision(output, prior_output, tasks):
    """Project a complete recovery Output onto the authorized StablePatch fields."""
    if not isinstance(output, dict) or not isinstance(output.get("pharmacy_assessment"), dict):
        raise ValueError("Full pharmacy recovery requires a valid pharmacy_assessment")
    scope = revision_scope(tasks, prior_output)
    assessment = output["pharmacy_assessment"]
    patch = {
        "revision_note": "Bounded full-output recovery projected to task-authorized fields.",
        "withdraw_claim_ids": [],
    }
    citation_scope = scope.get("pharmacy_citations")
    if citation_scope is not None:
        prior_claim_ids = {
            row.get("claim_id") for row in (prior_output or {}).get("pharmacy_citations") or []
        }
        claims = []
        for row in output.get("pharmacy_citations") or []:
            claim_id = row.get("claim_id")
            if (citation_scope == "*" or claim_id in citation_scope
                    or (_NEW_CLAIM in citation_scope and claim_id not in prior_claim_ids)):
                claims.append(deepcopy(row))
        if citation_scope == "*" or claims:
            patch["pharmacy_citations"] = claims
    for field in _ASSESSMENT_FIELDS:
        allowed = scope.get(field)
        if allowed is None:
            continue
        value = assessment.get(field)
        if allowed == "*":
            patch[field] = deepcopy(value)
            continue
        identity_key = _UPSERT_IDENTITIES[field]
        rows = [deepcopy(row) for row in value or [] if row.get(identity_key) in allowed]
        if rows:
            patch[field] = rows
    return patch


def stable_revision_prompt(tasks, prior_output=None):
    scope = _public_scope(revision_scope(tasks, prior_output))
    return (
        "\n=== STABLE PHARMACY BOUNDED REVISION ===\n"
        "Return StablePharmacyRevisionOutput, not a complete OncologyPharmacyOutput. "
        "Write only fields and object identities required by the open tasks; Python preserves "
        "every omitted field and object from the prior Output. pharmacy_citations are always upserts "
        "by claim_id. For option_reviews, eligibility_and_safety, fact_checks, evidence_obligations "
        "and findings, an ID-scoped task is an upsert; a task authorizing the whole list replaces "
        "that list when submitted, so stale list membership can be removed. Omitting an object never "
        "withdraws it. Use withdraw_claim_ids only for an explicit, task-authorized claim withdrawal "
        "and remove its references through the affected fields/identities authorized from the prior "
        "Output. Every withdrawal requires withdrawal_disclosure naming each claim ID, why its prior "
        "wording lacked support, and the remaining limitation/next step; Python appends that disclosure "
        "to limitations without replacing existing limitations. An ID-scoped evidence_obligations "
        "upsert cannot delete an obligation. Only an output-wide evidence_obligations replacement may "
        "remove an obligation, and only when that prior obligation has no matching component in the "
        "current source options. Every such removal requires limitations to name the obligation ID, "
        "withdraw it explicitly, explain the clinical reason, and state the remaining limitation and "
        "next step. Valid source-matched obligations and undisclosed deletions are rejected; never use "
        "not_applicable to bypass an execution obligation. evidence_support_matrix, "
        "medication_reconciliation, monitoring_and_reassessment and limitations replace that whole "
        "field only when authorized. Do not rewrite reasoning or execution hashes. A source-context "
        "repair requires an actual clinical-field submission after reviewing the current sources; "
        "a revision_note alone is not a clinical revision. Preserve each existing obligation_id "
        "exactly once; never replace several distinct IDs with a shared prefix. Set drug_or_regimen "
        "to the exact current source component drug_name, without translating or normalizing it. "
        "For evidence_support_matrix and evidence_obligations, submit only the clinical draft "
        "fields in the schema. After schema "
        "repair, Python derives component names, execution status, drug identity, regimen components, "
        "required sections, jurisdiction and receipt_ids from source options and actual execution "
        "receipts; do not copy or invent those mechanical fields. New clinical claims require newly "
        "executed evidence; a revision note is not evidence.\n"
        "Authorized field and identity scope:\n" + json.dumps(scope, ensure_ascii=False)
    )


def _check_identity(scope, field, identity, existing):
    allowed = scope.get(field)
    if allowed is None:
        raise ValueError(f"Unauthorized stable pharmacy revision field: {field}")
    if allowed == "*":
        return
    if identity in allowed:
        if identity not in existing:
            raise ValueError(f"Stable pharmacy revision target does not exist: {field}.{identity}")
        return
    if field == "pharmacy_citations" and _NEW_CLAIM in allowed and identity not in existing:
        return
    raise ValueError(f"Unauthorized stable pharmacy revision identity: {field}.{identity}")


def _upsert(output, field, rows, allowed):
    identity_key = _UPSERT_IDENTITIES[field]
    existing_rows = output.get(field) or []
    positions = {row.get(identity_key): index for index, row in enumerate(existing_rows)}
    for row in rows:
        identity = row.get(identity_key)
        if not identity:
            raise ValueError(f"Stable pharmacy revision requires {field}.{identity_key}")
        _check_identity(allowed, field, identity, positions)
        if identity in positions:
            existing_rows[positions[identity]] = row
        else:
            positions[identity] = len(existing_rows)
            existing_rows.append(row)
    output[field] = existing_rows


def _evidence_references(value):
    references = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"evidence_ids", "rule_evidence_ids"} and isinstance(child, list):
                references.update(str(item) for item in child)
            else:
                references.update(_evidence_references(child))
    elif isinstance(value, list):
        for child in value:
            references.update(_evidence_references(child))
    return references


_EXECUTION_OWNED_FIELDS = {
    "evidence_support_matrix": {"component_names"},
    "evidence_obligations": {
        "status", "canonical_drug", "expected_route", "jurisdiction",
        "regimen_components", "required_sections", "receipt_ids",
    },
}


def _hydrate_submitted_execution_fields(output, patch, hydration_context):
    submitted = [field for field in _EXECUTION_OWNED_FIELDS if patch.get(field) is not None]
    if not submitted:
        return
    if hydration_context is None:
        for field in submitted:
            rows = patch[field]
            if not isinstance(rows, list):
                continue
            for index, row in enumerate(rows):
                if not isinstance(row, dict):
                    continue
                missing = sorted(_EXECUTION_OWNED_FIELDS[field] - set(row))
                if missing:
                    raise ValueError(
                        "Stable pharmacy revision draft requires hydration_context for "
                        f"execution-owned fields: {field}[{index}].{', '.join(missing)}")
        return
    candidate = deepcopy(output)
    citation_updates = patch.get("pharmacy_citations") or []
    if citation_updates:
        citations = deepcopy(candidate.get("pharmacy_citations") or [])
        positions = {row.get("claim_id"): index for index, row in enumerate(citations)}
        for row in citation_updates:
            claim_id = row.get("claim_id")
            if claim_id in positions:
                citations[positions[claim_id]] = deepcopy(row)
            else:
                positions[claim_id] = len(citations)
                citations.append(deepcopy(row))
        candidate["pharmacy_citations"] = citations
    for field in submitted:
        candidate["pharmacy_assessment"][field] = deepcopy(patch[field])
    from core.pharmacy_output_hydration import hydrate_pharmacy_output
    hydrated = hydrate_pharmacy_output(
        candidate, **hydration_context,
        require_complete_matrix="evidence_support_matrix" in submitted)
    for field in submitted:
        patch[field] = deepcopy(hydrated["pharmacy_assessment"][field])


def apply_stable_pharmacy_revision(record, patch, tasks, *, hydration_context=None):
    if not isinstance(patch, dict):
        raise ValueError("Stable pharmacy revision requires a structured patch")
    patch = deepcopy(patch)
    output = deepcopy(record.get("output") or {})
    scope = revision_scope(tasks, output)
    prior_claim_ids = {row.get("claim_id") for row in output.get("pharmacy_citations") or []}
    if not output.get("pharmacy_assessment"):
        raise ValueError("Stable pharmacy revision requires a valid prior Output")
    prior, prior_requires_hydration = validate_stable_pharmacy_prior_output(output)
    normalized_prior = prior.model_dump()
    if prior_requires_hydration and (
            patch.get("evidence_obligations") is None or hydration_context is None):
        raise ValueError(
            "Draft pharmacy prior requires authorized evidence_obligations and hydration_context")
    _hydrate_submitted_execution_fields(output, patch, hydration_context)
    clinical_revalidation = any(
        str(task.get("target_field") or "").removeprefix("pharmacy_assessment.")
        in {"pharmacy_assessment", "source_context_sha256"}
        for task in tasks or [])
    assessment = output["pharmacy_assessment"]
    changed = []

    citation_updates = patch.get("pharmacy_citations")
    withdrawals = patch.get("withdraw_claim_ids") or []
    disclosure = str(patch.get("withdrawal_disclosure") or "").strip()
    if len(set(withdrawals)) != len(withdrawals):
        raise ValueError("Stable pharmacy withdrawal claim IDs must be unique")
    if disclosure and not withdrawals:
        raise ValueError("withdrawal_disclosure requires an authorized claim withdrawal")
    if citation_updates or withdrawals:
        citation_output = {"pharmacy_citations": deepcopy(output.get("pharmacy_citations") or [])}
        _upsert(citation_output, "pharmacy_citations", citation_updates or [], scope)
        for claim_id in withdrawals:
            positions = {row.get("claim_id"): index for index, row in enumerate(
                citation_output["pharmacy_citations"])}
            _check_identity(scope, "pharmacy_citations", claim_id, positions)
            citation_output["pharmacy_citations"].pop(positions[claim_id])
        output["pharmacy_citations"] = citation_output["pharmacy_citations"]
        normalized_citations = [
            CitedClaim.model_validate(row).model_dump()
            for row in citation_output["pharmacy_citations"]]
        citation_changed = (
            bool(clinical_revalidation and citation_updates)
            or normalized_citations != normalized_prior["pharmacy_citations"])
        if citation_changed:
            changed.append("pharmacy_citations")

    submitted_fields = []
    for field in sorted(_ASSESSMENT_FIELDS):
        value = patch.get(field)
        if value is None:
            continue
        if field not in scope:
            raise ValueError(f"Unauthorized stable pharmacy revision field: {field}")
        replace_list = field in _UPSERT_IDENTITIES and scope.get(field) == "*"
        if field in _REPLACE_FIELDS or (replace_list and field != "pharmacy_citations"):
            assessment[field] = deepcopy(value)
        else:
            _upsert(assessment, field, value, scope)
        submitted_fields.append(field)

    from core.pharmacy_output_hydration import (
        hydrate_pharmacy_output, reject_new_unattempted_obligations,
        validate_obligation_withdrawals,
    )
    validate_obligation_withdrawals(
        record.get("output"), output,
        authorized=scope.get("evidence_obligations") == "*",
        upstream_outputs=(hydration_context or {}).get("upstream_outputs"),
        source_options=(hydration_context or {}).get("source_options"))
    reject_new_unattempted_obligations(record.get("output"), output)
    if prior_requires_hydration:
        output = hydrate_pharmacy_output(output, **hydration_context)
        assessment = output["pharmacy_assessment"]
    normalized_assessment = PharmacyAssessment.model_validate(assessment).model_dump()
    for field in submitted_fields:
        if (clinical_revalidation
                or normalized_assessment[field] != normalized_prior["pharmacy_assessment"].get(field)):
            changed.append(field)

    if withdrawals:
        from core.local_pharmacy_patch import require_complete_withdrawal_disclosure
        prior_limitations = str(assessment.get("limitations") or "").strip()
        assessment["limitations"] = "\n".join(
            value for value in (prior_limitations, disclosure) if value)
        changed.append("limitations")
        dangling = _evidence_references(assessment) & set(withdrawals)
        if dangling:
            raise ValueError(
                "Withdrawn pharmacy claims remain referenced: " + str(sorted(dangling)))
        for claim_id in withdrawals:
            disclosure_check = require_complete_withdrawal_disclosure(output, claim_id)
            if not disclosure_check["complete"]:
                raise ValueError(
                    f"Complete withdrawal disclosure required for {claim_id}: "
                    "name the claim, its unsupported prior wording, and remaining limitation/next step")

    if not changed:
        raise ValueError("Stable pharmacy revision contains no authorized clinical changes")
    current_claim_ids = {row.get("claim_id") for row in output.get("pharmacy_citations") or []}
    unlinked = (current_claim_ids - prior_claim_ids) - _evidence_references(assessment)
    if unlinked:
        raise ValueError("New pharmacy claims must be linked from an authorized field: " + str(sorted(unlinked)))
    note = str(patch.get("revision_note") or "").strip()
    if not note:
        raise ValueError("Stable pharmacy revision requires a revision_note")
    output["reasoning"] = str(output.get("reasoning") or "") + "\n\n[Bounded stable revision]\n" + note
    validated = OncologyPharmacyOutput.model_validate(output).model_dump()
    return validated, {
        "mode": "task_scoped_upsert_v1",
        "changed_fields": changed,
        "authorized_scope": _public_scope(scope),
        "source_output_id": record.get("output_id"),
        "source_revision": record.get("source_revision"),
    }
