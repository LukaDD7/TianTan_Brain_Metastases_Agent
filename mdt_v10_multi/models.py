from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator

from mdt_v10.models import (
    EvidenceItem, ModelCallRecord, MolecularQuery, PublicTerm, SourceSpan, StrictModel,
)

ClinicalRole = Literal[
    'imaging', 'primary_oncology', 'molecular_pathology', 'neurosurgery',
    'radiation', 'oncology_pharmacy',
]
Role = Literal[
    'prepare', 'imaging', 'primary_oncology', 'molecular_pathology', 'neurosurgery',
    'radiation', 'oncology_pharmacy', 'orchestrator', 'evidence_auditor',
]
Foundation: tuple[ClinicalRole, ...] = ('imaging', 'primary_oncology', 'molecular_pathology')
Local: tuple[ClinicalRole, ...] = ('neurosurgery', 'radiation')
ClinicalRoles: tuple[ClinicalRole, ...] = (*Foundation, *Local, 'oncology_pharmacy')
ExecutionStatus = Literal['completed', 'not_applicable', 'failed', 'not_attempted']
DatePrecision = Literal['day', 'month', 'year', 'unknown']
PharmacyStatus = Literal['not_applicable', 'unreviewed', 'conditional', 'reviewed']
NonEmpty = Annotated[str, Field(min_length=1)]
PRef = Annotated[str, Field(pattern=r'^P\d{4}$')]
ERef = Annotated[str, Field(pattern=r'^E\d{4}$')]


class PatientFinding(StrictModel):
    statement: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)
    observation_date: str | None = None
    date_precision: DatePrecision = 'unknown'
    anatomical_compartment: str | None = None
    certainty: Literal['observed', 'reported', 'uncertain', 'conflicting'] = 'reported'
    comparison_target: str | None = None

    @model_validator(mode='after')
    def check_date(self):
        if self.observation_date is None and self.date_precision == 'unknown':
            return self
        patterns = {'year': r'\d{4}', 'month': r'\d{4}-\d{2}', 'day': r'\d{4}-\d{2}-\d{2}'}
        if not re.fullmatch(patterns.get(self.date_precision, r'(?!)'), self.observation_date or ''):
            raise ValueError('observation_date must match date_precision')
        suffix = {'year': '-01-01', 'month': '-01', 'day': ''}[self.date_precision]
        date.fromisoformat(self.observation_date + suffix)
        return self


class EvidenceUse(StrictModel):
    claim: NonEmpty
    e_refs: list[ERef] = Field(min_length=1)
    population_match: NonEmpty
    disease_compartment: str | None = None
    treatment_line: str | None = None
    endpoint: str | None = None
    limitations: list[str] = Field(default_factory=list)


class AssessmentItem(StrictModel):
    statement: NonEmpty
    p_refs: list[PRef] = Field(default_factory=list)
    e_refs: list[ERef] = Field(default_factory=list)

    @model_validator(mode='after')
    def require_source(self):
        if not (self.p_refs or self.e_refs):
            raise ValueError('assessment requires a P or E reference')
        return self


class DrugComponent(StrictModel):
    name: NonEmpty = Field(description='Use one confirmed English generic ingredient and retain any exact product suffix. Preserve the documented wording in the patient observation; keep an uncertain name verbatim.')
    route: str | None = Field(default=None, description='Known administration route, such as oral or intravenous; otherwise null.')
    formulation: str | None = Field(default=None, description='Known dosage form, such as tablet, capsule or solution for injection; otherwise null.')


class MedicationUse(StrictModel):
    component: DrugComponent
    status: Literal['current', 'recent', 'held', 'stopped', 'historical', 'unknown']
    actual_use: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)


class EvidenceParameter(StrictModel):
    name: NonEmpty
    value: NonEmpty
    unit: str | None = None
    e_refs: list[ERef] = Field(min_length=1)
    conditions: list[NonEmpty] = Field(min_length=1)


class ActionProposal(StrictModel):
    action: NonEmpty
    rationale: NonEmpty
    kind: Literal['testing', 'followup', 'surgery', 'radiation', 'systemic', 'supportive', 'perioperative', 'urgent']
    intent: Literal['consider', 'conditional', 'defer', 'avoid']
    priority: Literal['preferred', 'alternative', 'supporting'] = 'supporting'
    prerequisites: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    alternatives: list[str] = Field(default_factory=list)
    p_refs: list[PRef] = Field(min_length=1)
    e_refs: list[ERef] = Field(default_factory=list)
    components: list[DrugComponent] = Field(default_factory=list)
    procedure: str | None = None
    parameters: list[EvidenceParameter] = Field(default_factory=list)
    pharmacy_review_status: PharmacyStatus = 'unreviewed'


class DecisionGap(StrictModel):
    missing_information: NonEmpty
    why_it_matters: NonEmpty
    how_to_obtain: NonEmpty
    responsible_specialty: NonEmpty
    decision_branch: NonEmpty


class ImagingLesion(PatientFinding):
    location: NonEmpty
    size_as_reported: str | None = None
    imaging_appearance: NonEmpty


class ImagingDetails(StrictModel):
    lesions: list[ImagingLesion] = Field(default_factory=list)


class TreatmentEpisode(StrictModel):
    treatment_line: str | None = None
    components: list[DrugComponent] = Field(default_factory=list)
    administration_dates_as_reported: list[str] = Field(default_factory=list)
    responses: list[PatientFinding] = Field(default_factory=list)
    stop_reason: str | None = None
    p_refs: list[PRef] = Field(min_length=1)


class OncologyDetails(StrictModel):
    cancer_type: PatientFinding | None = None
    episodes: list[TreatmentEpisode] = Field(default_factory=list)
    actual_medications: list[MedicationUse] = Field(default_factory=list)


class MolecularResult(PatientFinding):
    alteration: str | None = None
    specimen: str | None = None
    assay: str | None = None
    result_status: Literal['positive', 'negative', 'pending', 'not_tested', 'uncertain', 'unavailable']


class MolecularDetails(StrictModel):
    results: list[MolecularResult] = Field(default_factory=list)


class NeurosurgeryDetails(StrictModel):
    procedure_goals: list[AssessmentItem] = Field(default_factory=list)
    urgency: AssessmentItem | None = None
    operative_conditions_and_risks: list[AssessmentItem] = Field(default_factory=list)


class RadiationPlan(StrictModel):
    technique: NonEmpty
    target: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)
    e_refs: list[ERef] = Field(default_factory=list)
    total_dose: EvidenceParameter | None = None
    dose_per_fraction: EvidenceParameter | None = None
    fractions: EvidenceParameter | None = None


class RadiationDetails(StrictModel):
    prior_irradiation: list[PatientFinding] = Field(default_factory=list)
    plans: list[RadiationPlan] = Field(default_factory=list)


class PharmacyCheck(StrictModel):
    target: NonEmpty
    status: Literal['unreviewed', 'conditional', 'reviewed']
    assessment: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)
    e_refs: list[ERef] = Field(default_factory=list)

    @model_validator(mode='after')
    def require_evidence_for_review(self):
        if self.status in {'conditional', 'reviewed'} and not self.e_refs:
            raise ValueError('a sourced pharmacy conclusion requires evidence')
        return self


class PharmacyDetails(StrictModel):
    reconciled_medications: list[MedicationUse] = Field(default_factory=list)
    checks: list[PharmacyCheck] = Field(default_factory=list)
    interactions: list[AssessmentItem] = Field(default_factory=list)
    perioperative_conditions: list[AssessmentItem] = Field(default_factory=list)
    monitoring: list[AssessmentItem] = Field(default_factory=list)


class SpecialistAssessment(StrictModel):
    role: ClinicalRole
    execution_status: Literal['completed', 'not_applicable']
    assessment: list[AssessmentItem] = Field(default_factory=list)
    patient_findings: list[PatientFinding] = Field(default_factory=list)
    evidence_uses: list[EvidenceUse] = Field(default_factory=list)
    proposed_actions: list[ActionProposal] = Field(default_factory=list)
    decision_gaps: list[DecisionGap] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    specialty_details: ImagingDetails | OncologyDetails | MolecularDetails | NeurosurgeryDetails | RadiationDetails | PharmacyDetails

    @model_validator(mode='after')
    def check_applicability(self):
        if self.execution_status == 'not_applicable':
            if (not self.limitations or self.proposed_actions or getattr(self.specialty_details, 'plans', [])
                    or getattr(self.specialty_details, 'checks', [])):
                raise ValueError('not_applicable requires a reason and no proposed plans or actions')
        elif not (self.assessment or self.patient_findings or self.evidence_uses
                  or self.proposed_actions or self.decision_gaps or self.limitations):
            raise ValueError('completed requires an assessment, finding, action, gap or limitation')
        return self


class ImagingAssessment(SpecialistAssessment):
    role: Literal['imaging']
    specialty_details: ImagingDetails


class OncologyAssessment(SpecialistAssessment):
    role: Literal['primary_oncology']
    specialty_details: OncologyDetails


class MolecularAssessment(SpecialistAssessment):
    role: Literal['molecular_pathology']
    specialty_details: MolecularDetails


class NeurosurgeryAssessment(SpecialistAssessment):
    role: Literal['neurosurgery']
    specialty_details: NeurosurgeryDetails


class RadiationAssessment(SpecialistAssessment):
    role: Literal['radiation']
    specialty_details: RadiationDetails


class PharmacyAssessment(SpecialistAssessment):
    role: Literal['oncology_pharmacy']
    specialty_details: PharmacyDetails


SpecialtyOpinion = Annotated[
    ImagingAssessment | OncologyAssessment | MolecularAssessment | NeurosurgeryAssessment | RadiationAssessment | PharmacyAssessment,
    Field(discriminator='role'),
]
SPECIALTY_MODELS = {
    'imaging': ImagingAssessment, 'primary_oncology': OncologyAssessment,
    'molecular_pathology': MolecularAssessment, 'neurosurgery': NeurosurgeryAssessment,
    'radiation': RadiationAssessment, 'oncology_pharmacy': PharmacyAssessment,
}


class MolecularEvidenceQuery(MolecularQuery):
    alteration: Literal['L858R', 'T790M', 'exon 19 deletion', 'V600E', 'G12C', 'G12V',
                        'amplification', 'fusion', 'exon 14 skipping']
    partner: Literal['EML4', 'KIF5B', 'STRN', 'CD74', 'EZR', 'SDC4', 'SLC34A2',
                     'CCDC6', 'TPM3', 'ETV6', 'GOPC'] | None = None


class EvidenceTask(StrictModel):
    role: ClinicalRole | Literal['shared']
    query: str = Field(min_length=1, max_length=350)
    provider: Literal['guideline', 'pubmed', 'oncokb']
    corpus_ids: list[str] = Field(default_factory=list, max_length=3)
    external_terms: list[PublicTerm | Literal['G12V']] = Field(default_factory=list, max_length=6)
    molecular: MolecularEvidenceQuery | None = None
    p_refs: list[PRef] = Field(default_factory=list)


class Preparation(StrictModel):
    patient_findings: list[PatientFinding] = Field(default_factory=list)
    actual_medications: list[MedicationUse] = Field(default_factory=list)
    decision_gaps: list[DecisionGap] = Field(default_factory=list)
    evidence_tasks: list[EvidenceTask] = Field(default_factory=list, max_length=12)
    limitations: list[str] = Field(default_factory=list)


class SpecialistDifference(AssessmentItem):
    roles: list[ClinicalRole] = Field(min_length=2)


class MDTDraft(StrictModel):
    current_status: list[AssessmentItem] = Field(min_length=1)
    timeline: list[PatientFinding] = Field(default_factory=list)
    actions: list[ActionProposal] = Field(default_factory=list)
    sequence: list[AssessmentItem] = Field(default_factory=list)
    specialist_differences: list[SpecialistDifference] = Field(default_factory=list)
    decision_gaps: list[DecisionGap] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)


class AuditFinding(StrictModel):
    severity: Literal['critical', 'major', 'minor']
    category: Literal['patient_fact', 'evidence', 'applicability', 'contradiction', 'omission', 'clinical_safety', 'pharmacy', 'specialist_coverage']
    target: NonEmpty
    description: NonEmpty
    p_refs: list[PRef] = Field(default_factory=list)
    e_refs: list[ERef] = Field(default_factory=list)
    required_change: NonEmpty
    repairable_with_current_sources: bool


class AuditorOutput(StrictModel):
    findings: list[AuditFinding]


class ReReviewOutput(AuditorOutput):
    resolved_prior_findings: list[StrictInt] = Field(default_factory=list)


class RoleExecutionRecord(StrictModel):
    role: Role
    stage: NonEmpty
    execution_status: ExecutionStatus
    detail: str | None = None
    call_indices: list[int] = Field(default_factory=list)
    elapsed_seconds: float = Field(ge=0)
    input_sha256: str | None = None
    output_sha256: str | None = None
    output_chars: int | None = None
    draft_sha256: str | None = None
    p_refs: list[PRef] = Field(default_factory=list)
    e_refs: list[ERef] = Field(default_factory=list)

    def handoff(self):
        return self.model_dump(include={'role', 'execution_status', 'detail'}, mode='json')


class SpecialistRun(StrictModel):
    record: RoleExecutionRecord
    opinion: SpecialtyOpinion | None


class SpecialistStatus(StrictModel):
    role: ClinicalRole
    execution_status: ExecutionStatus


class SpecialistSection(StrictModel):
    record: SpecialistStatus
    opinion: SpecialtyOpinion | None


class PharmacyDeltaOutput(StrictModel):
    checks: list[PharmacyCheck]


class ReviewRecord(StrictModel):
    draft_sha256: str
    execution: RoleExecutionRecord
    findings: list[AuditFinding] = Field(default_factory=list)
    unresolved_prior_findings: list[AuditFinding] = Field(default_factory=list)

    @property
    def material_findings(self):
        return [finding for finding in [*self.findings, *self.unresolved_prior_findings]
                if finding.severity in {'critical', 'major'}]


class ModelRequest(ModelCallRecord):
    attempt: int = Field(ge=1, le=2)
    prompt_sha256: str
    schema_sha256: str
    draft_sha256: str | None = None
    max_output_tokens: int
    started_at: str | None = None
    retry_reason: str | None = None
    wire_output_chars: int | None = None
    provider_request_id: str | None = None
    provider_cost: float | None = None
    provider_cost_currency: str | None = None


class MDTReport(StrictModel):
    status: Literal['complete', 'restricted', 'incomplete']
    clinical_approval: Literal[False] = False
    research_notice: str = 'AI 辅助研究材料，仅供授权医生独立审阅，未经临床批准，不得作为医嘱或直接用于诊疗。'
    input_sha256: str
    clinical_as_of: str | None
    knowledge_cutoff: str | None
    last_observation_date: str | None = None
    patient_sources: list[SourceSpan]
    timeline: list[PatientFinding] = Field(default_factory=list)
    evidence: list[EvidenceItem]
    specialists: list[SpecialistSection]
    review_status: Literal['reviewed', 'major_findings', 'unavailable', 'not_generated']
    selected_draft_sha256: str | None = None
    decision: MDTDraft | None = None
    limitations: list[str] = Field(default_factory=list)
