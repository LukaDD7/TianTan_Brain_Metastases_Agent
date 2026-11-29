"""Versioned pharmacy review, independent findings and validation contracts."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, field_validator, model_validator
from schemas.systemic_therapy import RegimenComponent, SafetyCondition, Reassessment


class ReviewFinding(BaseModel):
    finding_id: str
    kind: Literal["patient_fact", "missing_evidence", "source_plan", "report_expression", "citation_display", "execution", "stale_review"]
    owner: Literal["primary-oncology-specialist", "oncology-pharmacy-specialist", "molecular-pathology-specialist", "imaging-specialist", "neurosurgery-specialist", "radiation-oncology-specialist", "orchestrator", "python", "patient_data"]
    severity: Literal["major", "minor"] = "major"
    location: str
    description: str
    repair_instruction: str
    option_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list, description=(
        "Existing claim_id values only; upstream specialist claim IDs are allowed here. "
        "Never use finding_id, obligation_id, condition_id, receipt_id or evidence_handle."))

    @field_validator("finding_id", "location", "description", "repair_instruction")
    @classmethod
    def actionable_nonempty_fields(cls, value):
        if not value.strip():
            raise ValueError("Clinical finding identity, location and repair text must not be blank")
        return value


class WorkflowReviewFinding(ReviewFinding):
    closure_policy: Literal["mechanical_absence", "clinical_review"] = "mechanical_absence"


class PharmacyOptionReview(BaseModel):
    source_option_id: str
    status: Literal["reviewed", "conditional", "unresolved", "not_applicable"]
    assessment: str
    limitations: str
    evidence_ids: list[str] = Field(default_factory=list, description=(
        "Only claim_id values declared in this Output's pharmacy_citations (normally ph_*); "
        "not finding, obligation, condition or receipt IDs."))


class PharmacyFactCheck(BaseModel):
    parameter: Literal["current_medications", "neutrophils", "platelets", "renal_function", "hepatic_function", "prior_toxicity", "patient_preferences"]
    status: Literal["present", "missing", "needs_recent_value", "conflicting", "uncertain"]
    source_quote: str | None = None
    observed_at: str | None = None
    assessment: str


class EvidenceObligation(BaseModel):
    obligation_id: str = Field(min_length=1, pattern=r"\S")
    option_ids: list[str]
    drug_or_regimen: str
    purpose: Literal["implementation", "safety", "interaction", "support", "monitoring"]
    status: Literal["fulfilled", "not_attempted", "attempted_failed", "partial_content", "blocked_by_policy", "not_applicable"]
    canonical_drug: str | None = None
    expected_route: str | None = None
    jurisdiction: str | None = None
    regimen_components: list[str] = Field(default_factory=list)
    required_sections: list[str] = Field(default_factory=list)
    receipt_ids: list[str] = Field(default_factory=list, description=(
        "Exact evidence_handle values returned by executed reads in handoff v1; "
        "do not manually copy, truncate or alter long er_ receipt hashes."))
    explanation: str


class EvidenceSupportRow(BaseModel):
    clinical_question: str
    option_ids: list[str]
    component_names: list[str] = Field(default_factory=list, description="Exact drug_name values from the source options covered by this question, including parenthetical qualifiers; list each combination component explicitly without abbreviation or rewriting.")
    evidence_ids: list[str] = Field(description=(
        "Only claim_id values declared in this Output's pharmacy_citations (normally ph_*); "
        "not finding, obligation, condition or receipt IDs."))
    support: Literal['direct','partial','unsupported','uncertain','not_applicable']
    patient_applicability: str
    limitations_and_next_step: str


class EvidenceObligationDraft(BaseModel):
    obligation_id: str = Field(min_length=1, pattern=r"\S")
    option_ids: list[str]
    drug_or_regimen: str
    purpose: Literal["implementation", "safety", "interaction", "support", "monitoring"]
    explanation: str


class EvidenceObligationInitialDraft(EvidenceObligationDraft):
    obligation_id: str | None = Field(default=None, description=(
        "Execution-owned identity assigned deterministically by Python; omit from the initial draft."))


class EvidenceObligationRevisionDraft(BaseModel):
    obligation_id: str = Field(min_length=1, pattern=r"\S", description=(
        "Copy the exact prior obligation_id for a retained or revised row. Use NEW for a genuinely "
        "new obligation; Python assigns its final ID. Never infer or exchange existing identities."))
    option_ids: list[str]
    drug_or_regimen: str
    purpose: Literal["implementation", "safety", "interaction", "support", "monitoring"]
    explanation: str


class EvidenceSupportRowDraft(BaseModel):
    clinical_question: str
    option_ids: list[str]
    evidence_ids: list[str] = Field(description=(
        "Only claim_id values declared in this Output's pharmacy_citations (normally ph_*); "
        "not finding, obligation, condition or receipt IDs."))
    support: Literal['direct','partial','unsupported','uncertain','not_applicable']
    patient_applicability: str
    limitations_and_next_step: str


class PharmacyObligationSourceRepair(BaseModel):
    obligation_id: str = Field(min_length=1, pattern=r"\S")
    option_ids: list[str]


class PharmacyPatientFactQuoteRepair(BaseModel):
    claim_id: str = Field(min_length=1, pattern=r"\S")
    source_core_summary: str = Field(min_length=1)


class PharmacyHydrationRepairOutput(BaseModel):
    evidence_obligations: list[PharmacyObligationSourceRepair] = Field(default_factory=list)
    withdraw_obligation_ids: list[str] = Field(default_factory=list)
    patient_fact_quotes: list[PharmacyPatientFactQuoteRepair] = Field(default_factory=list)
    withdrawal_disclosure: str | None = None

    @model_validator(mode="after")
    def require_targeted_change(self):
        if not (self.evidence_obligations or self.withdraw_obligation_ids
                or self.patient_fact_quotes):
            raise ValueError("Pharmacy hydration repair requires a targeted change")
        return self


class PharmacySafetyCondition(SafetyCondition):
    rule_evidence_ids: list[str] = Field(default_factory=list, description=(
        "Claim IDs declared in this Output's pharmacy_citations, or unique claim IDs from current "
        "upstream specialist Outputs. Never use finding, obligation, condition, receipt or handle IDs."))


class PharmacyAssessment(BaseModel):
    review_version: Literal["1.0.0"] = "1.0.0"
    source_context_sha256: str | None = Field(default=None, min_length=64, max_length=64,
        description="Execution-owned hash of actual review inputs. The runtime attaches this; it is not a clinical judgment.")
    evidence_support_matrix: list[EvidenceSupportRow] = Field(default_factory=list)
    medication_reconciliation: list[RegimenComponent] = Field(description=(
        "Patient-record medications only: current, recent, held, stopped, historical, "
        "or uncertain actual exposure. Do not copy proposed source-option components "
        "or proposed_standard doses here; review those in option_reviews and "
        "eligibility_and_safety with their supporting evidence."))
    option_reviews: list[PharmacyOptionReview]
    eligibility_and_safety: list[PharmacySafetyCondition]
    monitoring_and_reassessment: list[Reassessment]
    fact_checks: list[PharmacyFactCheck]
    evidence_obligations: list[EvidenceObligation]
    findings: list[ReviewFinding]
    limitations: str
    source_sa_output_id: str | None = None
    source_revision: int | None = None

    @model_validator(mode="after")
    def unique_references(self):
        options = [r.source_option_id for r in self.option_reviews]
        if len(options) != len(set(options)):
            raise ValueError("Duplicate pharmacy option review")
        params = [r.parameter for r in self.fact_checks]
        if len(params) != len(set(params)):
            raise ValueError("Duplicate pharmacy fact check")
        expected = {"current_medications", "neutrophils", "platelets", "renal_function",
                    "hepatic_function", "prior_toxicity", "patient_preferences"}
        if set(params) != expected:
            raise ValueError("Pharmacy fact_checks must cover: " + ", ".join(sorted(expected)))
        findings = [r.finding_id for r in self.findings]
        if len(findings) != len(set(findings)):
            raise ValueError("Duplicate pharmacy finding")
        obligations = [r.obligation_id for r in self.evidence_obligations]
        if len(obligations) != len(set(obligations)):
            raise ValueError("Duplicate pharmacy evidence obligation")
        ids = set(options)
        for row in [*self.eligibility_and_safety, *self.monitoring_and_reassessment, *self.findings, *self.evidence_obligations]:
            if not set(row.option_ids).issubset(ids):
                raise ValueError("Unknown pharmacy option reference")
        return self


class PharmacyAssessmentDraft(PharmacyAssessment):
    evidence_support_matrix: list[EvidenceSupportRowDraft] = Field(default_factory=list)
    evidence_obligations: list[EvidenceObligationInitialDraft]

    @model_validator(mode="before")
    @classmethod
    def assign_obligation_ids(cls, value):
        if not isinstance(value, dict) or not isinstance(value.get("evidence_obligations"), list):
            return value
        rows = value["evidence_obligations"]
        identities = [row.get("obligation_id") if isinstance(row, dict) else None for row in rows]
        if any(isinstance(identity, str) and identity.strip()
               and identity != identity.strip() for identity in identities):
            raise ValueError("Pharmacy obligation IDs must not contain surrounding whitespace")
        valid = [identity.strip() for identity in identities
                 if isinstance(identity, str) and identity.strip()]
        if len(valid) == len(rows) and len(set(valid)) == len(valid):
            return value
        duplicated = {identity for identity in valid if valid.count(identity) > 1}
        for finding in value.get("findings") or []:
            if not isinstance(finding, dict):
                continue
            location = finding.get("location")
            if isinstance(location, str):
                location = location.removeprefix("pharmacy_assessment.")
            if isinstance(location, str) and any(
                    location == f"evidence_obligations.{identity}"
                    or location.startswith(f"evidence_obligations.{identity}.")
                    for identity in duplicated):
                raise ValueError("Ambiguous pharmacy obligation reference: " + location)
        reserved = {identity for identity in valid if identity not in duplicated}
        rows_with_ids = []
        next_id = 1
        for row, identity in zip(rows, identities):
            if not isinstance(row, dict):
                rows_with_ids.append(row)
                continue
            if isinstance(identity, str) and identity.strip() in reserved:
                rows_with_ids.append(row)
                continue
            while f"P-{next_id:02d}" in reserved:
                next_id += 1
            assigned = f"P-{next_id:02d}"
            next_id += 1
            rows_with_ids.append({**row, "obligation_id": assigned})
        return {**value, "evidence_obligations": rows_with_ids}


class WorkflowValidation(BaseModel):
    validation_version: Literal["1.0.0"] = "1.0.0"
    status: Literal["clear", "issues"]
    scope: Literal["structure_receipts_and_identified_fact_candidates"] = "structure_receipts_and_identified_fact_candidates"
    findings: list[WorkflowReviewFinding]
    clinical_approval: Literal[False] = False


class ClinicalAuditFinding(ReviewFinding):
    semantic_support: Literal["direct", "partial", "unsupported", "uncertain"]
    patient_applicability: Literal["applicable", "extrapolated", "not_applicable", "uncertain"]


class RevisionResolution(BaseModel):
    finding_id: str
    owner: str
    status: Literal["resolved", "unresolved", "blocked"]
    rationale: str = Field(min_length=1, description="Explain how the latest output addresses the exact task or why it remains open.")
