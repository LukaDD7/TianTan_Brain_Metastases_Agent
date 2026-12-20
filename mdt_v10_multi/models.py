from __future__ import annotations

import re
from datetime import date
from typing import Annotated, Generic, Literal, TypeVar

from pydantic import Field, StrictBool, StrictInt, field_validator, model_validator
from typing_extensions import TypeAliasType

from mdt_v10.models import (
    EvidenceItem, ModelCallRecord, MolecularQuery, PublicTerm, SourceSpan, StrictModel,
)
from .transport import TransportAttempt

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
CheckStatus = Literal['unreviewed', 'conditional', 'reviewed', 'unsafe']
PharmacyStatus = Literal['not_applicable', 'unreviewed', 'conditional', 'reviewed', 'unsafe']
ProcedureSafety = Literal['invasive', 'anesthesia', 'antithrombotic', 'antiangiogenic', 'contrast', 'other']
ClinicalSafetyDomain = Literal[
    'cns_acute_mass_effect',
    'cross_modality_toxicity',
    'reirradiation_dosimetry',
    'molecular_spatial_discordance',
    'missing_prerequisite_deferral',
    'trial_to_realworld_extrapolation',
    'general_integrity',
]
BM_CLINICAL_SAFETY_DOMAINS: tuple[str, ...] = (
    'cns_acute_mass_effect',
    'cross_modality_toxicity',
    'reirradiation_dosimetry',
    'molecular_spatial_discordance',
    'missing_prerequisite_deferral',
    'trial_to_realworld_extrapolation',
)
NonEmpty = Annotated[str, Field(min_length=1, pattern=r'\S')]
PRef = Annotated[str, Field(pattern=r'^P\d{4}$')]
ERef = Annotated[str, Field(pattern=r'^E\d{4}$')]
ActionID = Annotated[str, Field(pattern=r'^A[1-9][0-9]*$')]


class ObservationTiming(StrictModel):
    observation_date: str | None = None
    date_precision: DatePrecision = 'unknown'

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


class PatientFinding(ObservationTiming):
    statement: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)
    anatomical_compartment: str | None = None
    certainty: Literal['observed', 'reported', 'uncertain', 'conflicting'] = 'reported'
    comparison_target: str | None = None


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

    @field_validator('name')
    @classmethod
    def require_ingredient_name(cls, name):
        if not any(character.isalnum() for character in name):
            raise ValueError('drug component name must contain an identifying letter or number')
        return name


class MedicationUse(StrictModel):
    component: DrugComponent
    status: Literal['current', 'recent', 'held', 'stopped', 'historical', 'unknown'] = Field(
        description='Use current only with documented use at the assessment time. A dated administration or plan to continue can leave current use unknown.')
    actual_use: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)
    event_date: str | None = Field(default=None, description='Documented date of this medication event, at known YYYY, YYYY-MM or YYYY-MM-DD precision.')
    historical_relevance: NonEmpty | None = Field(default=None, description='Why a stopped or historical exposure affects the current decision, if applicable.')

    @field_validator('event_date')
    @classmethod
    def check_event_date(cls, value):
        if value is not None:
            suffix = {4: '-01-01', 7: '-01', 10: ''}.get(len(value))
            if suffix is None or not re.fullmatch(r'\d{4}(?:-\d{2}(?:-\d{2})?)?', value):
                raise ValueError('event_date must use known YYYY, YYYY-MM or YYYY-MM-DD precision')
            date.fromisoformat(value + suffix)
        return value


class EvidenceParameter(StrictModel):
    name: NonEmpty = Field(description='Clinical measurement or execution quantity. Use a complete, specific name.')
    value: NonEmpty = Field(description='Number, bound or range as supported by the cited passage. Put its unit separately.')
    unit: str | None = Field(default=None, description='Exact supported unit or scale, such as ratio, mm, Gy or fractions.')
    e_refs: list[ERef] = Field(min_length=1, description='Cite the passage giving this exact quantity in the applicable setting.')
    conditions: list[NonEmpty] = Field(default_factory=list, description='Only context needed to apply this quantity. General clinical conditions belong in prerequisites.')


class ActionProposal(StrictModel):
    action: NonEmpty = Field(description='A clinician-facing management proposal, including assessment, information gathering, a conditional option, or deferral.')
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
    pharmacy_procedure: ProcedureSafety | None = Field(default=None, description='Pharmaceutical safety scope of an actual procedure, if applicable.')
    pharmacy_conditions: list[NonEmpty] = Field(default_factory=list, description='Safety conditions specific to the ingredient, route, procedure or combination in this proposal.')
    parameters: list[EvidenceParameter] = Field(default_factory=list, description='Optional. Include only decision-relevant quantities directly supported by an E passage. Use prerequisites or decision gaps for other conditions.')
    pharmacy_review_status: PharmacyStatus = 'unreviewed'

    @model_validator(mode='before')
    @classmethod
    def legacy_surgical_scope(cls, data):
        if isinstance(data, dict) and isinstance(data.get('procedure'), dict):
            procedure = Procedure.model_validate(data['procedure'])
            if 'pharmacy_procedure' in data:
                raise ValueError('use one procedure object for its name and risk')
            return {**data, 'procedure': procedure.name, 'pharmacy_procedure': procedure.pharmacy_risk}
        if (isinstance(data, dict) and 'pharmacy_procedure' not in data
                and data.get('kind') == 'surgery' and data.get('procedure')):
            return {**data, 'pharmacy_procedure': 'invasive'}
        return data


class Procedure(StrictModel):
    name: NonEmpty | None = None
    pharmacy_risk: ProcedureSafety | None = None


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
    administration_dates_as_reported: list[str] = Field(default_factory=list, description='所引 P 明确属于本疗程的实给日期。保留原精度，优先沿用原文写法。未记录或归属不明确时用空列表。')
    responses: list[PatientFinding] = Field(default_factory=list)
    stop_reason: str | None = None
    p_refs: list[PRef] = Field(min_length=1)

    @model_validator(mode='after')
    def require_episode_content(self):
        texts = (self.treatment_line, self.stop_reason, *self.administration_dates_as_reported)
        if not (any(value and value.strip() for value in texts) or self.components or self.responses):
            raise ValueError('treatment episode requires clinical content beyond its source reference')
        return self


class OncologyDetails(StrictModel):
    cancer_type: PatientFinding | None = None
    episodes: list[TreatmentEpisode] = Field(default_factory=list)
    actual_medications: list[MedicationUse] = Field(default_factory=list)


class MolecularResult(PatientFinding):
    alteration: str | None = Field(default=None, description='Exact marker or variant name in the cited patient text. Keep interpretation in a separate assessment.')
    specimen: str | None = Field(default=None, description='Copy the full linked specimen label from the cited patient text, including its qualifiers. Use null if no specimen label can be linked to this result.')
    assay: str | None = Field(default=None, description='Assay explicitly named in the cited patient record. Use its documented wording or null.')
    result_status: Literal['positive', 'negative', 'pending', 'not_documented', 'not_performed',
                           'uncertain', 'unavailable', 'not_tested']
    status_excerpt: NonEmpty | None = Field(default=None, exclude_if=lambda value: value is None,
        description='Quote the reported result verbatim, including the same marker or assay and any named specimen. Required for negative and not_performed. Use null when documentation is absent.')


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
    target_note: NonEmpty | None = Field(default=None, exclude_if=lambda v: v is None)
    status: CheckStatus
    assessment: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)
    e_refs: list[ERef] = Field(default_factory=list)
    support_excerpt: NonEmpty | None = Field(default=None, description='Verbatim passage from a cited E supporting a procedural safety rule, or an external rule used during reconciliation.')

class ReconciledMedication(MedicationUse):
    entry_kind: Literal['medication', 'information_gap'] = Field(
        description='Classify this reconciliation entry as an actual medication exposure or a missing-information category.')


MedicationCoverage = Literal['extracted', 'no_relevant_exposure', 'insufficient_information']


class MedicationCoverageReview(StrictModel):
    status: MedicationCoverage
    statement: NonEmpty
    p_refs: list[PRef] = Field(min_length=1)


class PharmacyDetails(StrictModel):
    reconciled_medications: list[ReconciledMedication] = Field(default_factory=list)
    checks: list[PharmacyCheck] = Field(default_factory=list)
    medication_coverage: MedicationCoverageReview | None = Field(default=None, exclude_if=lambda value: value is None)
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
                  or self.proposed_actions or self.decision_gaps or self.limitations
                  or self.specialty_details.model_dump(exclude_defaults=True)):
            raise ValueError('completed requires an assessment, finding, action, gap, limitation or specialty detail')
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


PublicPaper = Literal[
    'PMID:37331369', 'PMID:37133585', 'PMID:37720667', 'PMID:38197815',
    'PMID:37973688', 'PMID:38377785', 'PMID:27959700', 'PMID:30059262',
]
SearchTerm = TypeAliasType('SearchTerm', PublicTerm | PublicPaper | Literal[
    'G12V', 'regorafenib', 'fruquintinib', 'trifluridine tipiracil', 'irinotecan', 'refractory',
    'repotrectinib', 'entrectinib', 'intracranial response', 'intrathecal', 'pemetrexed',
    'AURA3', 'TRIDENT-1', 'FRESCO-2', 'SUNLIGHT', 'temozolomide', 'ivonescimab',
    'radiation necrosis', 'repeat stereotactic radiosurgery', 'radionecrosis', 'perfusion MRI',
    'anticoagulation', 'intracranial hemorrhage', 'gadolinium', 'neurosurgery', 'wound healing',
    'leptomeningeal metastases', 'cerebrospinal fluid', 'BLOOM', 'BLOSSOM', 'osimertinib',
    'dexamethasone', 'bevacizumab', 'drug interactions', 'reirradiation',
])


class EvidenceQuery(StrictModel):
    query: NonEmpty
    provider: Literal['guideline', 'pubmed', 'oncokb']
    corpus_ids: list[str] = Field(default_factory=list, max_length=3)
    external_terms: list[SearchTerm] = Field(default_factory=list, max_length=6)
    fallback_terms: list[SearchTerm] = Field(default_factory=list, max_length=6)
    fallback_purpose: NonEmpty | None = None
    molecular: MolecularEvidenceQuery | None = None
    p_refs: list[PRef] = Field(default_factory=list)

    @model_validator(mode='before')
    @classmethod
    def applicable_arguments(cls, data):
        if not isinstance(data, dict) or not isinstance(data.get('provider'), str) or data['provider'] not in TOOL_ARGUMENTS:
            return data
        unused = set().union(*TOOL_ARGUMENTS.values()) - TOOL_ARGUMENTS[data['provider']]
        return {key: value for key, value in data.items() if key not in unused}


class EvidenceTask(EvidenceQuery):
    query: str = Field(min_length=1, max_length=350)
    role: ClinicalRole | Literal['shared']


class EvidencePlan(StrictModel):
    queries: list[EvidenceQuery] = Field(default_factory=list)


TOOL_ARGUMENTS = {
    'guideline': {'corpus_ids'},
    'pubmed': {'external_terms', 'fallback_terms', 'fallback_purpose'},
    'oncokb': {'molecular'},
}


class Preparation(StrictModel):
    patient_findings: list[PatientFinding] = Field(default_factory=list)
    actual_medications: list[MedicationUse] = Field(default_factory=list)
    decision_gaps: list[DecisionGap] = Field(default_factory=list)
    evidence_tasks: list[EvidenceTask] = Field(default_factory=list, max_length=12)
    limitations: list[str] = Field(default_factory=list)
    medication_coverage: MedicationCoverage | None = Field(
        default=None, exclude_if=lambda value: value is None)


SourceStatus = Literal['unresolved']


class DraftAssessment(AssessmentItem):
    source_status: SourceStatus | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode='after')
    def require_source(self):
        if self.source_status == 'unresolved':
            if self.p_refs or self.e_refs:
                raise ValueError('unresolved assessments cannot carry unverified references')
            return self
        return super().require_source()


class SpecialistDifference(DraftAssessment):
    roles: list[ClinicalRole] = Field(min_length=2)


class SpecialistDisposition(DraftAssessment):
    target: NonEmpty = Field(description='S identifier attached to the original specialist item.')
    disposition: Literal['adopt', 'conditional', 'correct', 'decline', 'no_effect']


class PharmacyMatch(StrictModel):
    check_targets: list[str] = Field(min_length=1)
    status: CheckStatus


class MDTAction(ActionProposal):
    p_refs: list[PRef]
    source_status: SourceStatus | None = Field(default=None, exclude_if=lambda value: value is None)
    action_id: ActionID | None = Field(default=None, description='Unique report-local identifier such as A1. Preserve it when replacing an action.')
    pharmacy_change: NonEmpty | None = Field(default=None, description='A substantive new pharmacy safety condition that needs fresh review. Leave null for wording, ordering or source changes.')
    pharmacy_match: PharmacyMatch | None = Field(default=None, description='Filled by runtime. Omit from model submissions.')

    @model_validator(mode='after')
    def require_source(self):
        if self.source_status == 'unresolved':
            if self.p_refs or self.e_refs:
                raise ValueError('unresolved actions cannot carry unverified references')
        elif not self.p_refs:
            raise ValueError('an action requires at least one P reference')
        return self


class SequenceStep(DraftAssessment):
    action_ids: list[ActionID] = Field(default_factory=list, description='Existing actions organized by this timing, dependency, parallelism or trigger.')
    directed: StrictBool | None = Field(
        default=None, exclude_if=lambda value: value is None,
        description='有向依赖。关联列表的首项为受影响行动，其余各项提供前置结果。')


class MDTDecisionGap(DecisionGap):
    action_ids: list[ActionID] = Field(default_factory=list, description='Affected existing actions, if any.')


class IsolatedItem(StrictModel):
    stage: NonEmpty
    location: NonEmpty
    reason: NonEmpty
    submitted_json: NonEmpty
    original_json: NonEmpty | None = Field(default=None, exclude_if=lambda v: v is None)

    def notice(self):
        return {'stage': self.stage, 'section': self.location.split('/')[0],
                'status': 'unverified', 'reason': self.reason}


class MDTDraft(StrictModel):
    current_status: list[AssessmentItem | DraftAssessment] = Field(min_length=1)
    timeline: list[PatientFinding] = Field(default_factory=list)
    actions: list[MDTAction] = Field(default_factory=list)
    sequence: list[SequenceStep] = Field(default_factory=list)
    specialist_differences: list[SpecialistDifference] = Field(default_factory=list)
    specialist_dispositions: list[SpecialistDisposition] = Field(default_factory=list)
    decision_gaps: list[MDTDecisionGap] = Field(default_factory=list)
    uncertainties: list[str] = Field(default_factory=list)
    no_action_reason: NonEmpty | None = None
    unresolved_items: list[IsolatedItem] = Field(default_factory=list, exclude_if=lambda items: not items)


class ChairStatus(AssessmentItem):
    p_refs: list[PRef] = Field(min_length=1)


class ChairStatusAdoption(StrictModel):
    source_ref: NonEmpty = Field(description='S reference for an existing assessment or patient finding to adopt verbatim.')


class ChairTimelineAdoption(StrictModel):
    source_ref: NonEmpty = Field(description='S reference for an existing dated patient finding to adopt verbatim.')


class ChairSequenceStep(SequenceStep):
    action_ids: list[ActionID] = Field(min_length=1, description='Existing actions organized by this timing or trigger.')


class ChairDraft(MDTDraft):
    current_status: list[ChairStatus | ChairStatusAdoption] = Field(min_length=1)
    timeline: list[PatientFinding | ChairTimelineAdoption] = Field(default_factory=list)
    actions: list[MDTAction]
    sequence: list[ChairSequenceStep] = Field(default_factory=list)
    no_action_reason: NonEmpty | None


EditValue = TypeVar('EditValue')


class DraftEdit(StrictModel, Generic[EditValue]):
    index: Annotated[StrictInt, Field(ge=0)] | None = Field(description='Original section index, null to append.')
    replacement: EditValue | None = Field(description='Complete replacement or appended item, explicit null to withdraw.')
    reason: NonEmpty
    finding_indices: list[Annotated[StrictInt, Field(ge=0)]] = Field(default_factory=list, description='Zero-based initial findings addressed by this edit.')


class DraftRevision(StrictModel):
    current_status: list[DraftEdit[AssessmentItem]] = Field(default_factory=list)
    timeline: list[DraftEdit[PatientFinding]] = Field(default_factory=list)
    actions: list[DraftEdit[MDTAction]] = Field(default_factory=list)
    sequence: list[DraftEdit[SequenceStep]] = Field(default_factory=list)
    specialist_differences: list[DraftEdit[SpecialistDifference]] = Field(default_factory=list)
    specialist_dispositions: list[DraftEdit[SpecialistDisposition]] = Field(default_factory=list)
    decision_gaps: list[DraftEdit[MDTDecisionGap]] = Field(default_factory=list)
    uncertainties: list[DraftEdit[NonEmpty]] = Field(default_factory=list)
    no_action_reason: NonEmpty | None = None
    no_action_reason_finding_indices: list[Annotated[StrictInt, Field(ge=0)]] = Field(default_factory=list)


class AuditFinding(StrictModel):
    severity: Literal['critical', 'major', 'minor']
    category: Literal['patient_fact', 'evidence', 'applicability', 'contradiction', 'omission', 'clinical_safety', 'pharmacy', 'specialist_coverage']
    clinical_safety_domain: ClinicalSafetyDomain = 'general_integrity'
    target: NonEmpty
    description: NonEmpty
    p_refs: list[PRef] = Field(default_factory=list)
    e_refs: list[ERef] = Field(default_factory=list)
    required_change: NonEmpty
    repairable_with_current_sources: StrictBool
    scope: Literal['decision', 'source_opinion'] = 'decision'


class AuditorOutput(StrictModel):
    findings: list[AuditFinding]
    confirmed_pharmacy_actions: list[ActionID] = Field(default_factory=list)


class ReReviewOutput(AuditorOutput):
    resolved_prior_findings: list[StrictInt] = Field(default_factory=list)


class MemoryAuditorOutput(AuditorOutput):
    memory_overtriggered_ids: list[str]


class MemoryReReviewOutput(ReReviewOutput):
    memory_overtriggered_ids: list[str]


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
    isolated_items: list[IsolatedItem] = Field(default_factory=list, exclude_if=lambda items: not items)
    candidate_integrity: Literal['full', 'partial'] | None = None
    transport_status: str | None = Field(default=None, exclude_if=lambda v: v is None)

    memory_mode: str | None = Field(default=None, exclude_if=lambda value: value is None)
    memory_pack_sha256: str | None = Field(default=None, exclude_if=lambda value: value is None)
    injected_memory_ids: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    accepted_revision_sha256: str | None = Field(default=None, exclude_if=lambda value: value is None)

    def handoff(self):
        view = self.model_dump(include={'role', 'execution_status', 'detail', 'candidate_integrity'}, mode='json')
        if self.isolated_items:
            view['isolated_items'] = [item.notice() for item in self.isolated_items]
        return view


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
    run_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    draft_sha256: str
    execution: RoleExecutionRecord
    findings: list[AuditFinding] | None = None
    unresolved_prior_findings: list[AuditFinding] = Field(default_factory=list)
    verification_notes: list[str] = Field(default_factory=list)
    resolved_prior_findings: list[StrictInt] = Field(default_factory=list)
    confirmed_pharmacy_actions: list[ActionID] = Field(default_factory=list)

    memory_overtriggered_ids: list[str] | None = Field(default=None, exclude_if=lambda value: value is None)
    pharmacy_scope_sha256: str | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def material_findings(self):
        if self.execution.execution_status != 'completed' or self.findings is None:
            raise ValueError('independent review unavailable')
        return [finding for finding in [*self.findings, *self.unresolved_prior_findings]
                if finding.scope == 'decision' and finding.severity in {'critical', 'major'}]


class ReviewFollowup(StrictModel):
    """A finding from another draft that maps to an unchanged selected action."""

    source_run_id: str
    source_review_sha256: str
    source_draft_sha256: str
    selected_draft_sha256: str
    target_action_id: ActionID
    finding: AuditFinding
    status: Literal['awaiting_selected_draft_review', 'not_reaffirmed_on_selected_draft'] = (
        'awaiting_selected_draft_review')


class ModelRequest(ModelCallRecord):
    attempt: int = Field(ge=1)
    prompt_sha256: str
    schema_sha256: str
    draft_sha256: str | None = None
    max_output_tokens: int | None
    context_input_estimate: int | None = None
    estimate_deviation: int | None = None
    reservation_overrun: dict[str, int] = Field(default_factory=dict)
    global_budget_overrun: dict[str, int] = Field(default_factory=dict)
    remaining_capacity_insufficient: dict[str, int] = Field(default_factory=dict)
    calibration_warnings: list[str] = Field(default_factory=list)
    started_at: str | None = None
    retry_reason: str | None = None
    wire_output_chars: int | None = None
    provider_request_id: str | None = None
    completion_id: str | None = None
    provider_envelope_sha256: str | None = None
    provider_receipt_sha256: str | None = Field(default=None, exclude_if=lambda value: value is None)
    provider_cost: float | None = None
    provider_cost_currency: str | None = None
    logical_request_id: str | None = None
    operation: Literal['initial', 'field_repair', 'regenerate', 'semantic_revision'] = 'initial'
    role: str | None = None
    provider: str | None = None
    requested_model: str | None = None
    endpoint_hostname: str | None = None
    request_fingerprint: str | None = None
    transport_status: str | None = None
    transport_states: list[str] = Field(default_factory=list)
    transport_attempts: list[TransportAttempt] = Field(default_factory=list)


class ReadinessBlocker(StrictModel):
    role: Role
    code: Literal['missing_record', 'duplicate_record', 'unavailable', 'unauthorized_not_applicable',
                  'partial_handoff', 'inconsistent_record', 'pharmacy_coverage_missing', 'medication_exposure_unverified']
    detail: NonEmpty


class ChairReadiness(StrictModel):
    final_ready: StrictBool
    blockers: list[ReadinessBlocker] = Field(default_factory=list)
    pharmacy_target_count: Annotated[StrictInt, Field(ge=0)] = 0
    authorized_not_applicable_roles: list[ClinicalRole] = Field(default_factory=list)


class MDTReport(StrictModel):
    status: Literal['complete', 'restricted', 'incomplete']
    clinical_approval: Literal[False] = False
    research_notice: str = 'REQUIRES CLINICAL REVIEW · AI 辅助研究材料，仅供授权医生独立审阅，未经临床批准，不得作为医嘱或直接用于诊疗。'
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
    specialist_dispositions: list[SpecialistDisposition] = Field(default_factory=list)
    pharmacy_delta_checks: list[PharmacyCheck] = Field(default_factory=list)
    audit_findings: list[AuditFinding] | None = None
    review_followups: list[ReviewFollowup] = Field(default_factory=list)
    audit_verification_notes: list[str] = Field(default_factory=list, exclude_if=lambda notes: not notes)
    review_history: list[ReviewRecord] = Field(default_factory=list)
    isolated_items: list[IsolatedItem] = Field(default_factory=list, exclude_if=lambda items: not items)
    selected_review_stage: Literal['evidence_auditor', 're_review'] | None = None
    revision_edits: DraftRevision | None = None
    chair_readiness: ChairReadiness | None = None
    synthesis_mode: Literal['final', 'provisional', 'not_run'] | None = None
    initial_input_limitations: list[str] = Field(default_factory=list, exclude_if=lambda items: not items)
    limitations: list[str] = Field(default_factory=list)
