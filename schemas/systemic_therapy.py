"""Systemic therapy contract types; clinical conclusions are authored by SAs."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field, model_validator


_EVIDENCE_IDS_DESCRIPTION = (
    "Only claim_id values declared in this Output's citation list; never use finding_id, "
    "obligation_id, condition_id, receipt_id or evidence_handle.")


class SourceProvenanceV2(BaseModel):
    provenance_version: Literal["2.0.0"] = "2.0.0"
    document_id: str
    source_sha256: str
    source_version: str | None = None
    published_at: str | None = None
    text_sha256: str | None = None
    quality_flags: list[str] = Field(default_factory=list)
    pdf_pages: list[int] = Field(default_factory=list)
    block_id: str | None = None
    extraction_version: str | None = None
    quality_status: str
    corpus_id: str | None = None
    line_range: list[int] = Field(default_factory=list)


class PatientFact(BaseModel):
    statement: str
    value: str | None = None
    observed_at: str | None = None
    fact_ref: str | None = None


class RegimenComponent(BaseModel):
    drug_name: str
    component_kind: Literal["drug", "non_drug_placeholder"] = Field(
        default="drug",
        description="Use non_drug_placeholder only for a hold/supportive planning placeholder that names no actual medication; unknown or unregistered drugs remain drug.")
    raw_drug_name: str | None = None
    route: str | None = None
    status: Literal["current", "recent", "held", "stopped", "historical", "unknown"]
    observed_at: str | None = None
    fact_ref: str | None = None
    dose_value: float | None = None
    dose_basis: Literal["patient_record", "proposed_standard"] | None = None
    dose_unit: str | None = None
    administration_days: str | None = None
    cycle: str | None = None
    evidence_ids: list[str] = Field(default_factory=list, description=_EVIDENCE_IDS_DESCRIPTION)

    @model_validator(mode="after")
    def supported_dose(self):
        if self.dose_value is not None and (not self.dose_unit or not (self.evidence_ids or self.fact_ref)):
            raise ValueError("A dose needs units and evidence or a patient-record fact reference")
        if self.dose_value is not None:
            if self.dose_basis is None:
                raise ValueError("Recorded and proposed doses must have an explicit dose_basis")
            if self.dose_basis == "patient_record" and not self.fact_ref:
                raise ValueError("Recorded dose needs a patient fact reference")
            if self.dose_basis == "proposed_standard" and not self.evidence_ids:
                raise ValueError("Proposed standard dose needs evidence")
        return self


def validate_evidence_links(assessment: dict, exposure: dict, citations: list[dict]) -> None:
    """Check stable claim IDs only; this does not judge clinical support."""
    ids = [c.get("claim_id") for c in citations if c.get("claim_id")]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate claim_id")
    allowed = set(ids)

    def walk(value):
        if isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, dict):
            for key, child in value.items():
                if key in {"evidence_ids", "rule_evidence_ids"}:
                    if not set(child).issubset(allowed):
                        raise ValueError(f"Unknown evidence claim_id in systemic bundle: {sorted(set(child) - allowed)}; available IDs: {sorted(allowed)}")
                elif key == "claim_id" and child not in allowed:
                    raise ValueError("Unknown alignment claim_id")
                else:
                    walk(child)
    walk(assessment)
    walk(exposure)


class TreatmentEpisode(BaseModel):
    episode_id: str
    start_date: str | None = None
    start_date_basis: Literal["observed", "inferred", "unknown"] = "unknown"
    start_date_fact_ref: str | None = None
    end_date: str | None = None
    end_date_basis: Literal["observed", "inferred", "last_recorded_administration", "unknown"] = "unknown"
    end_date_fact_ref: str | None = None
    end_date_is_confirmed_permanent_stop: bool | None = Field(
        default=None,
        description="False only for last_recorded_administration; true only for an observed confirmed permanent stop; otherwise null.")
    line_number: int | None = None
    line_certainty: Literal["exact", "approximate", "ambiguous", "unknown"]
    components: list[RegimenComponent]
    response_by_compartment: str = Field(
        description="Narrative compartment response; the structured end-date fields are authoritative for stop status.")
    change_reason: str | None = None
    toxicities: list[PatientFact] = Field(default_factory=list)

    @model_validator(mode="after")
    def supported_dates(self):
        for name in ("start", "end"):
            value = getattr(self, name + "_date")
            basis = getattr(self, name + "_date_basis")
            reference = getattr(self, name + "_date_fact_ref")
            if value is None and basis != "unknown":
                raise ValueError(f"Missing {name} date must have unknown provenance")
            if value is not None and (basis == "unknown" or not reference):
                raise ValueError(f"A {name} date needs an observed/inferred basis and fact reference")
            if name == "start" and basis == "last_recorded_administration":
                raise ValueError("last_recorded_administration is an end-date provenance only")
            if basis == "last_recorded_administration" and "last_recorded_administration:" not in (reference or ""):
                raise ValueError("Last-administration date must have an explicit provenance marker and supporting quote")
            if "last_recorded_administration:" in (reference or "") and basis != "last_recorded_administration":
                raise ValueError("last_recorded_administration marker must match its explicit basis")
        if self.end_date_basis == "last_recorded_administration":
            if self.end_date_is_confirmed_permanent_stop is not False:
                raise ValueError(
                    "Last-recorded administration requires end_date_is_confirmed_permanent_stop=false"
                )
        elif self.end_date_is_confirmed_permanent_stop is False:
            raise ValueError(
                "end_date_is_confirmed_permanent_stop=false is only valid for last_recorded_administration"
            )
        elif self.end_date_is_confirmed_permanent_stop is True and self.end_date_basis != "observed":
            raise ValueError("A confirmed permanent stop requires an observed end-date basis")
        return self


class CurrentRegimen(BaseModel):
    components: list[RegimenComponent]
    identity_uncertainty: str | None = None


class DecisionContext(BaseModel):
    clinical_question: str
    treatment_goal: str
    clinical_as_of: str | None = None
    performance_status: PatientFact
    patient_preferences: PatientFact
    access_constraints: str | None = None


class DiseaseCompartment(BaseModel):
    compartment: Literal["extracranial", "parenchymal_bm", "linear_lm_csf", "nodular_or_intramedullary", "unknown"]
    assessment: str
    fact_refs: list[str] = Field(default_factory=list)


class SystemicOption(BaseModel):
    option_id: str
    action: Literal["continue", "hold", "modify", "switch", "supportive", "contingent"]
    title: str
    components: list[RegimenComponent] = Field(default_factory=list)
    target_compartments: list[str]
    rationale: str
    when_to_choose: str
    limitations: str
    alternatives_and_rejections: str
    evidence_ids: list[str] = Field(default_factory=list)


class SafetyCondition(BaseModel):
    condition_id: str
    option_ids: list[str]
    parameter: str
    rule_statement: str | None = None
    rule_evidence_ids: list[str] = Field(default_factory=list, description=_EVIDENCE_IDS_DESCRIPTION)
    patient_fact: PatientFact
    prerequisite_action: str
    toxicity_adjustment_or_support: str


class Reassessment(BaseModel):
    option_ids: list[str]
    monitoring: str
    timing: str | None = None
    evidence_ids: list[str] = Field(default_factory=list, description=_EVIDENCE_IDS_DESCRIPTION)
    continue_condition: str
    hold_or_switch_trigger: str


class EvidenceAlignment(BaseModel):
    claim_id: str
    evidence_ids: list[str]
    physical_replay_status: Literal["not_checked", "replayable", "failed", "blocked_by_policy"]
    semantic_support_status: Literal["direct", "partial", "unsupported", "uncertain"]
    patient_applicability: Literal["applicable", "extrapolated", "not_applicable", "uncertain"]
    population_and_setting: str
    route_and_combination: str
    cns_state_and_endpoint: str
    evidence_type: Literal["clinical_cns_outcome", "systemic_outcome", "pharmacokinetic", "patient_prior_response", "safety_label", "guideline"]
    limitations_or_extrapolation: str


class DecisionGap(BaseModel):
    gap_id: str
    gap_type: Literal["patient_value_missing", "current_regimen_unclear", "source_content_missing", "applicability_uncertain", "temporal_conflict", "patient_preference_unclear"]
    option_ids: list[str] = Field(default_factory=list)
    known_information: str
    decision_impact: str
    next_action: str
    responsible_party: str
    limitation_until_resolved: str
    branches_after_resolution: str


class CoverageItem(BaseModel):
    slot: Literal["current_regimen", "prior_failure", "option_comparison", "safety_and_support", "monitoring_and_exit", "patient_preferences", "evidence_applicability"]
    status: Literal["answered", "conditional", "unresolved", "not_applicable"]
    rationale: str
    gap_ids: list[str] = Field(default_factory=list)


class SystemicAssessmentV1(BaseModel):
    assessment_version: Literal["1.0.0"] = "1.0.0"
    decision_context: DecisionContext
    treatment_history: list[TreatmentEpisode]
    current_regimen: CurrentRegimen
    disease_compartments: list[DiseaseCompartment]
    systemic_options: list[SystemicOption]
    eligibility_and_safety: list[SafetyCondition]
    monitoring_and_reassessment: list[Reassessment]
    evidence_alignment: list[EvidenceAlignment]
    decision_gaps: list[DecisionGap]
    coverage_review: list[CoverageItem]
    source_sa_output_id: str | None = None
    source_revision: int | None = None

    @model_validator(mode="after")
    def check_references(self):
        ids = [o.option_id for o in self.systemic_options]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate systemic option_id")
        options, gaps = set(ids), {g.gap_id for g in self.decision_gaps}
        if len(gaps) != len(self.decision_gaps):
            raise ValueError("Duplicate gap_id")
        for field in ("eligibility_and_safety", "monitoring_and_reassessment", "decision_gaps"):
            for index, item in enumerate(getattr(self, field)):
                unknown = sorted(set(item.option_ids) - options)
                if unknown:
                    raise ValueError(
                        f"Unknown option reference(s) {unknown} at {field}[{index}].option_ids; "
                        f"declared option_ids: {sorted(options)}"
                    )
        for item in self.coverage_review:
            if not set(item.gap_ids).issubset(gaps):
                raise ValueError("Unknown gap reference")
            if item.status in {"unresolved", "conditional"} and not item.gap_ids:
                raise ValueError("Conditional/unresolved coverage needs actionable gaps")
        slots = [item.slot for item in self.coverage_review]
        if len(slots) != len(set(slots)):
            raise ValueError("Duplicate coverage slot")
        return self


class CnsExposureAssessmentV1(BaseModel):
    assessment_version: Literal["1.0.0"] = "1.0.0"
    evidence_status: Literal["not_assessed", "insufficient_evidence", "supported"]
    penetrance_category: Literal["high", "medium", "low", "none"] | None = None
    category_basis: Literal["source_explicit", "agent_interpretation"] | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    limitations: str

    @model_validator(mode="after")
    def unknown_is_not_none(self):
        if self.evidence_status != "supported" and self.penetrance_category is not None:
            raise ValueError("Unknown CNS exposure must not be mapped to none")
        if self.penetrance_category is not None and (not self.evidence_ids or self.category_basis is None):
            raise ValueError("A CNS exposure category needs evidence and its basis")
        return self


def systemic_gaps(output: dict) -> list[str]:
    """Structural signals for the chair, not a clinical sufficiency decision."""
    assessment = output.get("systemic_assessment")
    if not isinstance(assessment, dict):
        return ["systemic_assessment missing; ask primary oncology for the V2 decision bundle"]
    try:
        model = SystemicAssessmentV1.model_validate(assessment)
    except ValueError as exc:
        return [f"Invalid systemic assessment references/structure: {exc}"]
    expected = {"current_regimen", "prior_failure", "option_comparison", "safety_and_support", "monitoring_and_exit", "patient_preferences", "evidence_applicability"}
    found = {c.slot for c in model.coverage_review}
    result = [f"coverage slot not reviewed: {x}" for x in sorted(expected - found)]
    for gap in model.decision_gaps:
        result.append(f"{gap.gap_id}: {gap.decision_impact}; ask {gap.responsible_party}: {gap.next_action}; until resolved: {gap.limitation_until_resolved}")
    return result
