"""Task-scoped pharmacy revisions merged deterministically into the prior Output."""
from copy import deepcopy
import json
import re
from typing import Literal, Optional, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, create_model, model_validator

from schemas.pharmacy import (
    EvidenceObligationRevisionDraft,
    EvidenceSupportRowDraft,
    PharmacyAssessment,
    PharmacyAssessmentDraft,
    PharmacyFactCheck,
    PharmacyOptionReview,
    PharmacySafetyCondition,
    ReviewFinding,
)
from schemas.systemic_therapy import Reassessment, RegimenComponent
from schemas.v6_expert_schemas import (
    CitedClaim, OncologyPharmacyOutput, pharmacy_output_draft_schema,
)


class StablePharmacyIdentityError(ValueError):
    pass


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
    evidence_obligations: Optional[list[EvidenceObligationRevisionDraft]] = None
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
    withdraw_claim_ids: list[str] = Field(default_factory=list)
    withdrawal_disclosure: Optional[str] = None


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
    evidence_obligations=(Optional[list[EvidenceObligationRevisionDraft]], None),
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


def _reject_duplicate_patch_identities(patch):
    assessment = patch.get("pharmacy_assessment")
    for field, identity_key in _UPSERT_IDENTITIES.items():
        if field == "pharmacy_citations":
            continue
        rows = patch.get(field)
        if rows is None and isinstance(assessment, dict):
            rows = assessment.get(field)
        if not isinstance(rows, list):
            continue
        identities = [row.get(identity_key) for row in rows if isinstance(row, dict)]
        if field == "evidence_obligations":
            identities = [identity for identity in identities if identity not in {"P", "NEW"}]
        duplicates = sorted({identity for identity in identities
                             if identity and identities.count(identity) > 1})
        if duplicates:
            raise ValueError(
                f"Duplicate stable pharmacy revision identity: {field}.{duplicates[0]}")


def _linked_existing_claim_ids(patch, prior_output, tasks):
    """Existing claims become writable only through the exact rows that link them."""
    prior_ids = {
        row.get("claim_id") for row in (prior_output or {}).get("pharmacy_citations") or []
        if isinstance(row, dict) and row.get("claim_id")
    }
    linked = set()
    for task in tasks or []:
        if "链接本输出ph_ claim" not in str(task.get("required_action") or ""):
            continue
        target = str(task.get("target_field") or "").removeprefix("pharmacy_assessment.")
        field, separator, identity = target.partition(".")
        if field not in _EVIDENCE_LINK_FIELDS:
            continue
        rows = patch.get(field)
        if rows is None and isinstance(patch.get("pharmacy_assessment"), dict):
            rows = patch["pharmacy_assessment"].get(field)
        if not isinstance(rows, list):
            continue
        identity_key = _UPSERT_IDENTITIES.get(field)
        for row in rows:
            if not isinstance(row, dict):
                continue
            if (separator and field not in _REPLACE_FIELDS
                    and row.get(identity_key) != identity):
                continue
            linked.update(_evidence_references(row) & prior_ids)
    return linked


def _public_scope(scope):
    return {
        field: "*" if identities == "*" else sorted(identities)
        for field, identities in sorted(scope.items())
    }


def restore_stable_revision_obligation_identities(patch, prior_output, tasks):
    restored = deepcopy(patch)
    prior_assessment = (prior_output or {}).get("pharmacy_assessment") or {}
    prior = prior_assessment.get("evidence_obligations") or []
    prior_ids = [row.get("obligation_id") for row in prior]
    if any(not isinstance(identity, str) or not identity.strip() or identity == "NEW"
           for identity in prior_ids):
        raise StablePharmacyIdentityError("invalid_pharmacy_obligation_id:prior")
    if len(prior_ids) != len(set(prior_ids)):
        duplicate = next(identity for identity in prior_ids if prior_ids.count(identity) > 1)
        raise StablePharmacyIdentityError(
            f"duplicate_pharmacy_obligation_id:prior:{duplicate}")

    def invalid():
        raise StablePharmacyIdentityError(
            "Unresolved stable pharmacy evidence obligation identities; copy each retained row's "
            "exact prior obligation_id or use NEW only in an authorized full-list replacement")

    rows = restored.get("evidence_obligations")
    allowed = revision_scope(tasks, prior_output).get("evidence_obligations")
    if allowed == "*" and rows is not None and not isinstance(rows, list):
        invalid()
    if allowed is not None and allowed != "*" and not rows:
        invalid()
    if not isinstance(rows, list) or not rows:
        return restored
    if allowed is not None and allowed != "*":
        assigned = {
            row.get("obligation_id") for row in rows
            if isinstance(row, dict) and row.get("obligation_id") in allowed
        }
        for row in rows:
            if not isinstance(row, dict) or row.get("obligation_id") != "P":
                continue
            candidates = [prior_row for prior_row in prior
                          if prior_row.get("obligation_id") in allowed
                          and prior_row.get("obligation_id") not in assigned
                          and all(row.get(field) == prior_row.get(field)
                                  for field in ("drug_or_regimen", "purpose", "option_ids"))]
            if len(candidates) == 1:
                identity = candidates[0]["obligation_id"]
                row["obligation_id"] = identity
                assigned.add(identity)
        for row in rows:
            if not isinstance(row, dict) or row.get("obligation_id") != "P":
                continue
            exact_candidates = [prior_row for prior_row in prior
                                if prior_row.get("obligation_id") in allowed
                                and all(row.get(field) == prior_row.get(field)
                                        for field in ("drug_or_regimen", "purpose", "option_ids"))]
            if exact_candidates:
                invalid()
            candidates = [prior_row for prior_row in prior
                          if prior_row.get("obligation_id") in allowed
                          and prior_row.get("obligation_id") not in assigned
                          and all(row.get(field) == prior_row.get(field)
                                  for field in ("drug_or_regimen", "option_ids"))]
            if len(candidates) == 1:
                identity = candidates[0]["obligation_id"]
                row["obligation_id"] = identity
                assigned.add(identity)
        placeholders = [row for row in rows
                        if isinstance(row, dict) and row.get("obligation_id") == "P"]
        remaining = set(allowed) - assigned
        if (not assigned and len(rows) == len(allowed) == 1
                and len(placeholders) == len(remaining) == 1):
            remaining_prior = [row for row in prior if row.get("obligation_id") in remaining]
            if (len(remaining_prior) == 1 and placeholders[0].get("drug_or_regimen")
                    == remaining_prior[0].get("drug_or_regimen")):
                placeholders[0]["obligation_id"] = remaining_prior[0]["obligation_id"]
                assigned.add(remaining_prior[0]["obligation_id"])
        if len(rows) == len(allowed) and assigned and len(placeholders) == len(remaining) == 1:
            remaining_prior = [row for row in prior if row.get("obligation_id") in remaining]
            if len(remaining_prior) != 1:
                invalid()
            prior_row = remaining_prior[0]
            placeholder = placeholders[0]
            prior_options = prior_row.get("option_ids")
            revised_options = placeholder.get("option_ids")
            option_extension = (
                placeholder.get("drug_or_regimen") == prior_row.get("drug_or_regimen")
                and placeholder.get("purpose") == prior_row.get("purpose")
                and isinstance(prior_options, list) and isinstance(revised_options, list)
                and bool(prior_options)
                and all(isinstance(option, str) for option in prior_options + revised_options)
                and len(set(prior_options)) == len(prior_options)
                and len(set(revised_options)) == len(revised_options)
                and set(revised_options) > set(prior_options))
            if (all(placeholder.get(field) == prior_row.get(field)
                    for field in ("purpose", "option_ids")) or option_extension):
                placeholder["obligation_id"] = prior_row["obligation_id"]
                assigned.add(prior_row["obligation_id"])
    seen = set()
    new_rows = []

    for index, row in enumerate(rows):
        identity = row.get("obligation_id") if isinstance(row, dict) else None
        if identity == "NEW":
            if allowed != "*":
                invalid()
            new_rows.append(index)
            continue
        if (not isinstance(identity, str) or not identity.strip()
                or identity != identity.strip() or identity in seen
                or identity not in prior_ids
                or allowed is None
                or (allowed != "*" and identity not in allowed)):
            invalid()
        seen.add(identity)

    from core.local_pharmacy_patch import disclosed_withdrawal_ids

    reserved = set(prior_ids) | set(disclosed_withdrawal_ids(
        prior_assessment.get("limitations") or ""))
    next_id = 1
    for index in new_rows:
        while f"P-{next_id:02d}" in reserved:
            next_id += 1
        identity = f"P-{next_id:02d}"
        restored["evidence_obligations"][index]["obligation_id"] = identity
        reserved.add(identity)
        next_id += 1
    return restored


def _canonical_recovery_claim_identities(output):
    restored = deepcopy(output)
    claims = restored.get("pharmacy_citations") or []
    renames = {}
    for row in claims:
        claim_id = row.get("claim_id")
        if isinstance(claim_id, str) and re.match(r"^ph\d", claim_id):
            renames[claim_id] = re.sub(r"^ph(?=\d)", "ph_", claim_id, count=1)
    original_ids = {row.get("claim_id") for row in claims}
    collisions = sorted(new for old, new in renames.items()
                        if new != old and new in original_ids)
    if collisions:
        raise ValueError(
            "Pharmacy claim ID collision after recovery identity normalization: "
            + ",".join(collisions))
    for row in claims:
        claim_id = row.get("claim_id")
        if claim_id in renames:
            row["claim_id"] = renames[claim_id]

    def replace_references(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"evidence_ids", "rule_evidence_ids"} and isinstance(child, list):
                    value[key] = [renames.get(item, item) for item in child]
                else:
                    replace_references(child)
        elif isinstance(value, list):
            for child in value:
                replace_references(child)

    replace_references(restored.get("pharmacy_assessment") or {})
    return restored


def project_full_pharmacy_revision(output, prior_output, tasks):
    """Project a complete recovery Output onto the authorized StablePatch fields."""
    if not isinstance(output, dict) or not isinstance(output.get("pharmacy_assessment"), dict):
        raise ValueError("Full pharmacy recovery requires a valid pharmacy_assessment")
    output = _canonical_recovery_claim_identities(output)
    _reject_duplicate_patch_identities(output)
    scope = revision_scope(tasks, prior_output)
    assessment = output["pharmacy_assessment"]
    patch = {
        "revision_note": "Bounded full-output recovery projected to task-authorized fields.",
        "withdraw_claim_ids": list(output.get("withdraw_claim_ids") or []),
    }
    if output.get("withdrawal_disclosure") is not None:
        patch["withdrawal_disclosure"] = output["withdrawal_disclosure"]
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
    linked_existing = _linked_existing_claim_ids(patch, prior_output, tasks)
    if linked_existing:
        selected = {row.get("claim_id") for row in patch.get("pharmacy_citations") or []}
        patch["pharmacy_citations"] = [
            *(patch.get("pharmacy_citations") or []),
            *[deepcopy(row) for row in output.get("pharmacy_citations") or []
              if row.get("claim_id") in linked_existing
              and row.get("claim_id") not in selected],
        ]
    return patch


def stable_revision_prior_context(prior_output, tasks):
    """Expose exact task-authorized prior objects without replaying the SA transcript."""
    if not isinstance(prior_output, dict) or not isinstance(
            prior_output.get("pharmacy_assessment"), dict):
        return ""
    scope = revision_scope(tasks, prior_output)
    projected = {
        "projection_contract": (
            "Exact prior objects in the authorized revision scope. Omitted objects remain "
            "preserved by Python; this projection replaces conversation-history reconstruction."
        ),
    }
    claim_scope = scope.get("pharmacy_citations")
    if claim_scope is not None:
        claims = prior_output.get("pharmacy_citations") or []
        readable_existing = any(
            "链接本输出ph_ claim" in str(task.get("required_action") or "")
            for task in tasks or [])
        projected["pharmacy_citations"] = [
            deepcopy(row) for row in claims
            if isinstance(row, dict) and (
                claim_scope == "*" or row.get("claim_id") in claim_scope
                or (readable_existing and row.get("claim_id")))
        ]
        if readable_existing:
            projected["claim_usage_contract"] = (
                "Existing claims are readable for linking. An existing claim becomes writable only "
                "when an authorized submitted clinical row references its ID; this never authorizes "
                "withdrawal or unrelated clinical rows."
            )
    assessment = {}
    prior_assessment = prior_output["pharmacy_assessment"]
    for field in sorted(_ASSESSMENT_FIELDS):
        allowed = scope.get(field)
        if allowed is None:
            continue
        value = deepcopy(prior_assessment.get(field))
        if allowed == "*" or field not in _UPSERT_IDENTITIES:
            assessment[field] = value
            continue
        identity_key = _UPSERT_IDENTITIES[field]
        assessment[field] = [
            row for row in value or []
            if isinstance(row, dict) and row.get(identity_key) in allowed
        ]
    if assessment:
        projected["pharmacy_assessment"] = assessment
    if set(projected) == {"projection_contract"}:
        return ""
    return json.dumps(projected, ensure_ascii=False, separators=(",", ":"))


def stable_revision_prompt(tasks, prior_output=None):
    scope = _public_scope(revision_scope(tasks, prior_output))
    return (
        "\n=== STABLE PHARMACY BOUNDED REVISION ===\n"
        "Return StablePharmacyRevisionOutput, not a complete OncologyPharmacyOutput. "
        "The current request's TASK-SCOPED PRIOR PHARMACY OUTPUT contains the exact authorized "
        "prior claims and clinical objects. Use it with the executed receipt directory instead of "
        "reading /conversation_history/ to reconstruct omitted fields or prior wording. "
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
        "a revision_note alone is not a clinical revision. For every retained or revised evidence "
        "obligation, copy its exact obligation_id from TASK-SCOPED PRIOR PHARMACY OUTPUT; changing "
        "its drug, purpose, options or wording never changes that identity. Use obligation_id=NEW only "
        "for a genuinely new row in an authorized full-list replacement; Python deterministically "
        "assigns its final unused P-xx ID. Missing, duplicate, unknown, out-of-scope or whitespace-padded "
        "existing IDs fail closed; an ID-scoped upsert cannot use NEW. Set drug_or_regimen to the exact "
        "current source component drug_name, without translating or normalizing it. "
        "For evidence_support_matrix and evidence_obligations, submit only the clinical draft "
        "fields in the schema. After schema "
        "repair, Python derives component names, execution status, drug identity, regimen components, "
        "required sections, jurisdiction and receipt_ids from source options and actual execution "
        "receipts; do not copy or invent those mechanical fields. A link task may read every prior "
        "claim, but an existing claim is writable only when an authorized submitted clinical row "
        "references its ID; this never authorizes withdrawal or unrelated rows. Unrelated claim edits "
        "fail closed. New clinical claims require newly executed evidence; omit claims that no "
        "authorized evidence_ids or rule_evidence_ids field "
        "can link. Python discards unused new claims; a revision note is not evidence.\n"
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
    withdrawal_scope = deepcopy(scope)
    linked_existing = _linked_existing_claim_ids(patch, output, tasks)
    if linked_existing and scope.get("pharmacy_citations") != "*":
        scope["pharmacy_citations"].update(linked_existing)
    prior_claim_ids = {row.get("claim_id") for row in output.get("pharmacy_citations") or []}
    if not output.get("pharmacy_assessment"):
        raise ValueError("Stable pharmacy revision requires a valid prior Output")
    patch = restore_stable_revision_obligation_identities(patch, output, tasks)
    _reject_duplicate_patch_identities(patch)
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
            _check_identity(withdrawal_scope, "pharmacy_citations", claim_id, positions)
            citation_output["pharmacy_citations"].pop(positions[claim_id])
        output["pharmacy_citations"] = citation_output["pharmacy_citations"]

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
    if citation_updates or withdrawals:
        current_claim_ids = {row.get("claim_id") for row in output.get("pharmacy_citations") or []}
        unlinked = (current_claim_ids - prior_claim_ids) - _evidence_references(assessment)
        if unlinked:
            output["pharmacy_citations"] = [
                row for row in output["pharmacy_citations"]
                if row.get("claim_id") not in unlinked]
        normalized_citations = [
            CitedClaim.model_validate(row).model_dump()
            for row in output["pharmacy_citations"]]
        citation_changed = normalized_citations != normalized_prior["pharmacy_citations"]
        if citation_changed:
            changed.append("pharmacy_citations")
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
