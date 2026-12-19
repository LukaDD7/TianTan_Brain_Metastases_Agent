from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SourceSpan(StrictModel):
    id: str = Field(pattern=r"^P\d{4}$")
    text: str = Field(min_length=1)
    start: int = Field(ge=0)
    end: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_offsets(self):
        if self.end != self.start + len(self.text):
            raise ValueError("source span end must equal start + len(text)")
        return self


class PatientFactDraft(StrictModel):
    statement: str = Field(min_length=1)
    source_ids: list[str] = Field(min_length=1)
    observed_at: str | None = None
    status: Literal["observed", "uncertain", "conflicting"]

    @field_validator("source_ids")
    @classmethod
    def validate_patient_sources(cls, value: list[str]):
        if any(not item.startswith("P") for item in value):
            raise ValueError("patient facts may only reference P source IDs")
        return value


class PatientFact(PatientFactDraft):
    id: str = Field(pattern=r"^F\d{4}$")


class WarningSignalDraft(StrictModel):
    statement: str = Field(min_length=1)
    source_ids: list[str] = Field(min_length=1)

    @field_validator("source_ids")
    @classmethod
    def validate_patient_sources(cls, value: list[str]):
        if any(not item.startswith("P") for item in value):
            raise ValueError("warning signals may only reference P source IDs")
        return value


class WarningSignal(WarningSignalDraft):
    id: str = Field(pattern=r"^W\d{4}$")


class DecisionGap(StrictModel):
    missing: str = Field(min_length=1)
    responsible_role: str = Field(min_length=1)
    decision_affected: str = Field(min_length=1)
    if_available: str = Field(min_length=1)


PublicTerm = Literal[
    "brain metastases", "symptomatic", "asymptomatic", "local therapy", "surgery",
    "stereotactic radiosurgery", "whole brain radiotherapy", "radiation necrosis",
    "edema", "seizures", "corticosteroids", "leptomeningeal metastases",
    "non-small cell lung cancer", "small cell lung cancer", "breast cancer",
    "melanoma", "colorectal cancer", "renal cell carcinoma", "EGFR", "ALK",
    "ROS1", "BRAF", "KRAS", "HER2", "MET", "RET", "NTRK", "L858R", "T790M",
    "exon 19 deletion", "V600E", "G12C", "CNS efficacy", "progression-free survival",
    "overall survival", "duration of response", "drug interactions", "perioperative",
    "osimertinib", "alectinib", "lorlatinib", "crizotinib", "gefitinib", "erlotinib", "afatinib",
    "tucatinib", "trastuzumab", "capecitabine", "trastuzumab deruxtecan",
    "dabrafenib", "trametinib", "nivolumab", "ipilimumab", "pembrolizumab",
    "dexamethasone", "levetiracetam", "bevacizumab", "memantine",
]
LabelDrug = Literal[
    "osimertinib", "alectinib", "lorlatinib", "crizotinib", "gefitinib", "erlotinib", "afatinib",
    "tucatinib", "trastuzumab", "capecitabine", "trastuzumab deruxtecan",
    "dabrafenib", "trametinib", "nivolumab", "ipilimumab", "pembrolizumab",
    "dexamethasone", "levetiracetam", "bevacizumab", "memantine",
]


class MolecularQuery(StrictModel):
    gene: Literal["EGFR", "ALK", "ROS1", "BRAF", "KRAS", "ERBB2", "MET", "RET", "NTRK1"]
    alteration: Literal["L858R", "T790M", "exon 19 deletion", "V600E", "G12C", "amplification", "fusion", "exon 14 skipping"]
    tumor_type: Literal["Non-Small Cell Lung Cancer", "Breast Cancer", "Melanoma", "Colorectal Cancer"]


class RetrievalQuery(StrictModel):
    query: str = Field(min_length=1, max_length=500)
    intent: str = Field(min_length=1)
    corpus_ids: list[str] = Field(default_factory=list, max_length=4)
    external_terms: list[PublicTerm] = Field(default_factory=list, max_length=10)
    label_drug: LabelDrug | None = None
    molecular: MolecularQuery | None = None
    source_types: list[Literal["guideline", "paper", "label", "database"]] = Field(
        min_length=1
    )


class PreparationDraft(StrictModel):
    case_summary: str = Field(min_length=1)
    primary_cancer: str | None = None
    disease_course: list[str] = Field(default_factory=list)
    intracranial_status: str | None = None
    extracranial_status: str | None = None
    warning_signals: list[WarningSignalDraft] = Field(default_factory=list)
    clinical_questions: list[str] = Field(default_factory=list, max_length=5)
    facts: list[PatientFactDraft] = Field(default_factory=list)
    gaps: list[DecisionGap] = Field(default_factory=list)
    queries: list[RetrievalQuery] = Field(default_factory=list, max_length=5)


class PreparedCase(StrictModel):
    case_summary: str
    primary_cancer: str | None = None
    disease_course: list[str] = Field(default_factory=list)
    intracranial_status: str | None = None
    extracranial_status: str | None = None
    warning_signals: list[WarningSignal] = Field(default_factory=list)
    clinical_questions: list[str] = Field(default_factory=list, max_length=5)
    facts: list[PatientFact] = Field(default_factory=list)
    gaps: list[DecisionGap] = Field(default_factory=list)
    queries: list[RetrievalQuery] = Field(default_factory=list, max_length=5)
    degraded: bool = False
    preparation_error: str | None = None


class EvidenceCandidate(StrictModel):
    source_type: Literal["guideline", "paper", "label", "database"]
    title: str = Field(min_length=1)
    locator: str = Field(min_length=1)
    excerpt: str = Field(min_length=1)
    publication_date: str | None = None


class EvidenceItem(EvidenceCandidate):
    id: str = Field(pattern=r"^E\d{4}$")
    retrieved_at: str
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class RetrievalFailure(StrictModel):
    query: str
    error: str
    kind: Literal["network_error", "budget_exhausted", "timeout", "no_results", "privacy_denied", "source_error", "unavailable", "time_boundary"] = "source_error"


class RetrievalBatch(StrictModel):
    candidates: list[EvidenceCandidate] = Field(default_factory=list)
    failures: list[RetrievalFailure] = Field(default_factory=list)


class ToolCallRecord(StrictModel):
    operation: str
    status: Literal["completed", "failed"]
    elapsed_seconds: float = Field(ge=0)
    error: str | None = None


class RetrievalStep(StrictModel):
    query: str
    source_type: Literal["guideline", "paper", "label", "database"]
    phase: Literal["baseline", "external", "supplement"]
    planned_tool_calls: int = Field(ge=0)
    status: Literal["completed", "partial", "reused", "no_results", "failed", "skipped"]
    reason: str | None = None
    tool_operation_indices: list[int] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class RetrievalResult(StrictModel):
    evidence: list[EvidenceItem] = Field(default_factory=list)
    gaps: list[DecisionGap] = Field(default_factory=list)
    failures: list[RetrievalFailure] = Field(default_factory=list)
    tool_calls: int = 0
    deduplicated_queries: int = 0
    deduplicated_sources: int = 0
    deduplicated_reads: int = 0
    plan: list[RetrievalStep] = Field(default_factory=list)


class ParameterDraft(StrictModel):
    name: str = Field(min_length=1)
    value: str = Field(min_length=1)
    unit: str | None = None
    evidence_ids: list[str] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)


class Parameter(ParameterDraft):
    pass


class ActionDraft(StrictModel):
    domain: Literal[
        "urgent",
        "surgery",
        "radiation",
        "systemic",
        "supportive",
        "testing",
        "followup",
        "perioperative",
    ]
    intent: Literal["recommend", "conditional", "avoid", "defer"]
    intervention: str = Field(min_length=1)
    rationale: str = Field(min_length=1)
    urgency: Literal["urgent", "routine", "undetermined"]
    patient_source_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    prerequisites: list[str] = Field(default_factory=list)
    parameters: list[ParameterDraft] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    evidence_time_context: str | None = None


class Action(ActionDraft):
    id: str = Field(pattern=r"^A\d{4}$")
    parameters: list[Parameter] = Field(default_factory=list)


SectionKey = Literal[
    "executive_summary",
    "patient_course",
    "intracranial_imaging",
    "primary_molecular",
    "local_therapy",
    "systemic_therapy",
    "supportive_perioperative",
    "mdt_decision",
    "followup_testing",
    "evidence_limitations",
]


class ReportSection(StrictModel):
    key: SectionKey
    status: Literal["assessed", "unknown", "not_applicable", "not_assessed"]
    content: str = Field(min_length=1)
    evidence_time_context: str | None = None
    patient_source_ids: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class ReportDraft(StrictModel):
    facts: list[PatientFactDraft] = Field(default_factory=list)
    actions: list[ActionDraft] = Field(default_factory=list)
    gaps: list[DecisionGap] = Field(default_factory=list)
    sections: list[ReportSection]
    limitations: list[str] = Field(default_factory=list)


class ClinicalDraft(StrictModel):
    facts: list[PatientFact] = Field(default_factory=list)
    warning_signals: list[WarningSignal] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    gaps: list[DecisionGap] = Field(default_factory=list)
    sections: list[ReportSection]
    limitations: list[str] = Field(default_factory=list)


ExecutionStatus = Literal["completed", "partial", "failed"]
ReviewStatus = Literal[
    "reviewed_no_material_findings",
    "reviewed_with_minor_findings",
    "unresolved_material_findings",
    "review_unavailable",
    "not_generated",
]


class Report(StrictModel):
    run_id: str
    title: str
    generation_mode: Literal["full", "facts_only", "restricted", "research_draft"]
    restricted_reason: str | None = None
    clinical_as_of: str | None = None
    knowledge_cutoff: str | None = None
    execution_status: ExecutionStatus
    review_status: ReviewStatus
    decision_report_available: bool
    clinical_approval: Literal[False] = False
    research_notice: str = "AI 辅助研究报告，仅供医生审阅；不构成自动医嘱或临床批准。"
    source_draft_sha256: str | None = None
    default_decision_report_available: bool | None = None
    facts: list[PatientFact] = Field(default_factory=list)
    warning_signals: list[WarningSignal] = Field(default_factory=list)
    actions: list[Action] = Field(default_factory=list)
    gaps: list[DecisionGap] = Field(default_factory=list)
    sections: list[ReportSection]
    limitations: list[str] = Field(default_factory=list)
    patient_sources: list[SourceSpan] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)


class ReviewFinding(StrictModel):
    severity: Literal["critical", "major", "minor"]
    category: Literal[
        "patient_fact",
        "evidence",
        "applicability",
        "clinical_safety",
        "omission",
        "contradiction",
        "representation",
    ]
    target: str = Field(min_length=1)
    description: str = Field(min_length=1)
    supporting_ids: list[str] = Field(default_factory=list)
    repairable_with_current_sources: bool
    required_change: str = Field(min_length=1)


class ReviewerOutput(StrictModel):
    findings: list[ReviewFinding]


class ReviewAssessment(StrictModel):
    draft_sha256: str
    deterministic_findings: list[ReviewFinding] = Field(default_factory=list)
    reviewer_findings: list[ReviewFinding] = Field(default_factory=list)
    reviewer_available: bool
    context_complete: bool = True
    error: str | None = None

    @property
    def findings(self) -> list[ReviewFinding]:
        return [*self.deterministic_findings, *self.reviewer_findings]

    @property
    def has_material_issue(self) -> bool:
        return any(item.severity in {"critical", "major"} for item in self.findings)

    @property
    def can_revise(self) -> bool:
        return self.has_material_issue and not any(
            item.severity in {"critical", "major"} and not item.repairable_with_current_sources
            for item in self.deterministic_findings
        )


ProviderName = Literal["azure", "boyu", "boyue", "keystar", "fake"]


class RunConfig(StrictModel):
    provider: ProviderName = "boyue"
    model_name: str = "deepseek-v4-pro"
    reasoning_effort: Literal["low", "high", "max"] | None = None
    api_base: str | None = Field(default=None, exclude=True)
    max_output_tokens: int = Field(default=16_000, ge=256)
    context_window_tokens: int = Field(default=131_072, ge=1024)
    max_request_input_tokens: int = Field(default=110_000, ge=1)
    guideline_manifest: str = "mdt_v10/guidelines.json"
    external_tools: list[Literal["pubmed", "label", "oncokb"]] = Field(default_factory=list)
    tool_timeout_seconds: float = Field(default=20.0, gt=0)
    temperature: float = 0.7
    request_timeout_seconds: float = Field(default=150.0, gt=0)
    wall_time_seconds: float = Field(default=600.0, gt=0)
    finalize_reserve_seconds: float = Field(default=5.0, ge=0)
    max_model_requests: int = Field(default=8, ge=1, le=8)
    max_tool_calls: int = Field(default=20, ge=0, le=20)
    max_input_tokens: int = Field(default=250_000, ge=1, le=250_000)
    max_prompt_chars: int = Field(default=160_000, ge=1000)
    allow_revision: bool = True


class TokenUsage(StrictModel):
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    text_tokens: int | None = Field(default=None, ge=0)


class ModelCallRecord(StrictModel):
    stage: str
    status: Literal["completed", "failed"]
    estimated_input_tokens: int = Field(ge=0)
    input_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    cached_tokens: int | None = Field(default=None, ge=0)
    reasoning_tokens: int | None = Field(default=None, ge=0)
    text_tokens: int | None = Field(default=None, ge=0)
    finish_reason: str | None = None
    elapsed_seconds: float = Field(ge=0)
    error: str | None = None
    model_name: str | None = None
    token_count_method: str = "utf8_upper_bound"


class StageRecord(StrictModel):
    name: str
    status: Literal["completed", "partial", "failed", "skipped"]
    detail: str | None = None


class CitationNormalization(StrictModel):
    stage: Literal["synthesize", "revise"]
    target: str
    field: str
    removed_ids: list[str]
    operation: Literal["remove_redundant_inline_marker"] = "remove_redundant_inline_marker"


class RunMetadata(StrictModel):
    run_id: str
    input_sha256: str
    commit: str
    started_at: str
    finished_at: str
    execution_status: ExecutionStatus
    review_status: ReviewStatus
    decision_report_available: bool
    clinical_approval: Literal[False] = False
    config: RunConfig
    stages: list[StageRecord] = Field(default_factory=list)
    model_calls: list[ModelCallRecord] = Field(default_factory=list)
    tool_calls: int = Field(default=0, ge=0)
    tool_operations: list[ToolCallRecord] = Field(default_factory=list)
    clinical_as_of: str | None = None
    knowledge_cutoff: str | None = None
    wall_time_seconds: float = Field(default=0, ge=0)
    source_sha256: str = ""
    revision_attempted: bool = False
    errors: list[str] = Field(default_factory=list)
    report_sha256: str | None = None
    draft_evaluable: bool = False
    selected_draft_sha256: str | None = None
    draft_review_available: bool = False
    draft_review_sha256: str | None = None
    citation_normalizations: list[CitationNormalization] = Field(default_factory=list)


class RunResult(StrictModel):
    run_dir: Path
    metadata: RunMetadata
    report: Report | None
    exit_code: Literal[0, 1, 2]


class ProviderResponse(StrictModel):
    value: object
    finish_reason: str | None = None
    usage: TokenUsage | None = None
    model_name: str | None = None
    invalid_reason: str | None = None
    invalid_kind: str | None = None
    stop_recovery: bool = False
    malformed_tool_name: bool = False
    unusable_patch_arguments: object | None = None
