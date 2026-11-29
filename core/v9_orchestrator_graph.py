"""
core/v9_orchestrator_graph.py — V9 LangGraph MDT Orchestrator

State-centric MDT workflow.  All agent communication flows through MDTState.
No imports from interactive_main.py.  No hardcoded mocks.

Architecture red-lines enforced (see CLAUDE.md §5):
  - node_cross_validate     = pure Python (tools/cross_agent_validator.py)
  - node_conflict_calculate = pure Python (tools/conflict_calculator.py)
  - node_orchestrator_review = single LLM call + with_structured_output
  - node_evidence_audit     = deepagents evidence-auditor SA
  - node_debate             = ≤2-round Round-Robin (nodes/node_debate/scripts/debate_engine.py)
  - All routing is deterministic Python, never LLM free-text

Phase flow:
  0  node_triage
  1  call_specialist (Stage 1 + Stage 2 via Send())
  1.5 node_cross_validate ║ node_conflict_calculate  (parallel)
  1.6 node_debate (conditional, deferred)
  2  node_evidence_audit
  3  node_gate_1 → node_gate_2 → node_gate_3
  END
"""

import json
import hashlib
import os
import re
import subprocess
import time
import uuid
from typing import Any, Dict, List, Literal, Optional, Union
from pathlib import Path
from copy import deepcopy
from core.evidence_policy import with_run_evidence, current_context, evidence_context, validate_context, build_fingerprint, temporal_context
from core.execution_resume import execution_compatible_resume_context
from core.harness_observability import observed_graph_node
from core.local_pharmacy_patch import (
    PharmacyEvidencePatch, apply_pharmacy_evidence_patch, complete_label_section_reads,
    eligible_pharmacy_patch_task, pharmacy_patch_prompt,
    require_complete_withdrawal_disclosure,
)
from core.stable_pharmacy_revision import (
    StablePharmacyIdentityError, StablePharmacyRevisionOutput, apply_stable_pharmacy_revision,
    pharmacy_recovery_output_schema, project_full_pharmacy_revision,
    restore_stable_revision_obligation_identities, revision_scope,
    stable_pharmacy_revision_schema, stable_revision_prior_context, stable_revision_prompt,
    validate_stable_pharmacy_prior_output,
)
from core.schema_utils import make_tool_strategy
from core.checkpoint_recovery import (
    PHARMACY_REVISION_RECOVERY, REPORT_RECOVERY, SUBMITTED_REVIEW_RECOVERY,
    consume_execution_recovery, execution_recovery_plan, recovery_sha256,
    physical_rebind_execution_recovery, reconcile_execution_recovery,
    rebase_current_output_review_tasks,
)
from core.revision_tracking import (
    _mechanical_observation,
    apply_audit_resolutions,
    duplicate_receipt_workflow_finding,
    evaluate_tasks,
    live_task_ledger,
    open_tasks,
    prepare_tasks,
    source_repair_requests,
    task_matches_output,
)
from schemas.systemic_therapy import SystemicAssessmentV1, CnsExposureAssessmentV1, SourceProvenanceV2, systemic_gaps, validate_evidence_links
from schemas.pharmacy import (
    PharmacyAssessment, PharmacyHydrationRepairOutput, WorkflowValidation,
)
from core.evidence_receipts import (
    DurableReceiptError, ReceiptStore, bind_claim_receipts, persistent_receipt_db_path)
from core.structured_revision import confirmed_structured_outputs, fresh_structured_output
from core.schema_repair import (
    PharmacyEvidenceSupportMatrixCompletion, PharmacyFactChecksCompletion,
    PharmacyOptionReviewsCompletion, SchemaContractValidationError, SchemaRepairEnvelope,
    rejected_output_attempts, rejected_output_validation_error,
    repair_specialist_output, schema_only_recovery_requested, clinical_completion_required,
    prune_rejected_unknown_evidence_references,
    schema_repair_checkpoint_context, schema_repair_output_context,
    serialized_schema_repair_context, validate_specialist_output,
)
from core.schema_recovery import (
    schema_repair_recovery_allows, schema_repair_recovery_plan,
    schema_repair_recovery_requests, schema_repair_task_identity,
)
from core.revision_context import (
    CLAIM_WITHDRAWAL_DISCLOSURE_INSTRUCTION, iter_claim_collections,
    revision_source_context, revision_task_instructions,
)
from core.clinical_sa_middleware import (
    SpecialistExecutionControlFlow,
    SpecialistExecutionGuardMiddleware,
    SpecialistToolVisibilityMiddleware,
    configure_clinical_model_profile,
    build_evidence_workset,
    project_clinical_history,
    project_stage1_output_for_downstream,
)
from skills_sa.oncology_pharmacy_sa.scripts.review_contract import (
    PHARMACY_AGENT, canonicalize_pharmacy_fact_quotes, pharmacy_candidate_findings,
    source_context as pharmacy_source_context, source_context_json as pharmacy_source_context_json,
    validate_review, current_review,
)

from langgraph.graph import StateGraph, START, END
from langgraph.types import Send, RunnableConfig
from langgraph.checkpoint.memory import MemorySaver
from core.trace_recorder import make_sqlite_checkpointer
from core.tool_dedup_guard import (
    advance_duplicate_only_round,
    enter_dedup_session,
    exit_dedup_session,
    is_receipt_body_recovery,
    normalized_tool_call_key,
    seed_dedup_history,
)
from langchain_core.messages import SystemMessage, HumanMessage, AIMessage, RemoveMessage

from utils.llm_factory import get_subagent_client_langchain, get_brain_client_langchain
from schemas.v9_triage_schema import TriageIndicators
from core.v9_state import MDTState, AgentCallState
from core.sa_configs import get_sa_config
from skills_orchestrator.triage_skill.scripts.triage_resolver import resolve_triage_agents
from tools.cross_agent_validator import validate as cross_validate_outputs
from tools.conflict_calculator import (
    cohens_kappa,
    compute_per_kdp_agreement,
    compute_kendall_w_approx,
)
from skills.prognostic_scoring_skill.scripts.calculate_ds_gpa import calculate_ds_gpa_structured

# Lazy import: deepagents may not be installed in all environments
try:
    from core.clinical_sa_middleware import create_clinical_agent as create_deep_agent
    _DEEPAGENTS_AVAILABLE = True
except ImportError:
    create_deep_agent = None  # type: ignore[assignment]
    _DEEPAGENTS_AVAILABLE = False


SA_MAX_STEPS = 40
AUDITOR_MAX_STEPS = 40
SA_RATE_LIMIT_RETRIES = 2
SA_RATE_LIMIT_BACKOFF_SECONDS = (2.0, 5.0)
LLM_NODE_RETRIES = 2
# The large structured-report request is especially vulnerable to short gateway
# disconnects.  Keep bounded retries inside this graph call so transport recovery
# does not consume a clinical/arbitration repair budget.  Authentication and
# schema/parse failures never use this channel.
REPORT_TRANSPORT_RETRIES = 3
REPORT_TRANSPORT_BACKOFF_SECONDS = (5.0, 15.0, 30.0)


def infer_patient_identity(patient_input: str = "", source_file: Optional[str] = None) -> Dict[str, str]:
    """Infer stable patient identity metadata from file naming or record text.

    Current evaluation mode treats every source case as an independent one-time
    encounter.  Repeated patient IDs are not interpreted as longitudinal visits
    unless a caller explicitly supplies a label.
    """
    patient_id = ""
    visit_label = "independent_case"
    source = str(source_file or "")

    text = patient_input or ""
    patterns = [
        r"(?:住院号|病案号|病例号|患者编号|患者ID|Patient\s*ID)\s*[:：]?\s*([A-Za-z0-9_-]{4,20})",
        r"patient_(\d{4,})(?:_(V\d+))?_input",
    ]
    for pattern in patterns:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            patient_id = m.group(1)
            break

    if source:
        name = Path(source).name
        m = re.search(r"case_[^/\\]+?_patient_([A-Za-z0-9_-]{4,})_input\.txt$", name, flags=re.IGNORECASE)
        if m and not patient_id:
            patient_id = m.group(1)
        else:
            m = re.search(r"patient_(\d{4,})(?:_(V\d+))?_input\.txt$", name, flags=re.IGNORECASE)
            if m and not patient_id:
                patient_id = m.group(1)

    return {
        "patient_id": patient_id or "unknown_patient",
        "patient_source_file": source,
        "patient_visit_label": visit_label,
    }


def _patient_identity_from_state(state: Dict[str, Any]) -> Dict[str, str]:
    identity = infer_patient_identity(
        patient_input=state.get("patient_input", ""),
        source_file=state.get("patient_source_file") or None,
    )
    for key in ("patient_id", "patient_source_file", "patient_visit_label"):
        if state.get(key):
            identity[key] = str(state[key])
    return identity


def _apply_patient_identity(report_dict: Dict[str, Any], state: Dict[str, Any]) -> None:
    identity = _patient_identity_from_state(state)
    summary = report_dict.setdefault("patient_summary", {})
    if isinstance(summary, dict):
        summary["patient_id"] = identity["patient_id"]
        summary["patient_visit_label"] = identity["patient_visit_label"]
        if identity.get("patient_source_file"):
            summary["patient_source_file"] = identity["patient_source_file"]


def _build_report_metadata(state: Dict[str, Any]) -> Dict[str, Any]:
    from core.run_artifacts import terminal_execution_reasons
    execution_reasons = (
        terminal_execution_reasons(state)
        if (state.get('run_contract_context') or {}).get('evidence_handoff_version') else [])
    gate_1 = state.get("gate_1_passed")
    gate_2 = state.get("gate_2_passed")
    gate_3 = state.get("gate_3_passed")
    inline_passed = state.get("inline_citation_audit_passed")
    warning_reasons: list[str] = []
    if state.get("failure_arbitration_warning"):
        warning_reasons.append("failure_arbitration_warning")
    if state.get("sa_preflight_warnings"):
        warning_reasons.append("sa_preflight_warnings")
    if state.get("gate_1_soft_warnings"):
        warning_reasons.append("gate_1_soft_warnings")
    if state.get("actionability_warnings"):
        warning_reasons.append("actionability_limited")
    if inline_passed is False:
        warning_reasons.append("inline_citation_audit_unresolved")
    execution = state.get("report_execution_receipt") or {}
    if execution and execution.get("status") != "complete":
        warning_reasons.append("report_execution_incomplete")
    if gate_1 is False:
        warning_reasons.append("gate_1_failed")
    if gate_2 is False:
        warning_reasons.append("gate_2_failed")
    if gate_3 is False:
        warning_reasons.append("gate_3_failed")

    all_gates_passed = (gate_1 is True and gate_2 is True and gate_3 is True
                        and not execution_reasons)
    if all_gates_passed and inline_passed is not False and not warning_reasons:
        completion_status = "gates_passed"
    elif gate_3 is True and not execution_reasons:
        completion_status = "completed_with_warnings"
    elif state.get("final_report") and execution_reasons:
        completion_status = "stale_pre_repair_draft"
    elif state.get("final_report"):
        completion_status = "research_report_saved_with_unresolved_gates"
    else:
        completion_status = "failed_or_incomplete"

    return {
        "completion_status": completion_status,
        "research_use_only": completion_status != "gates_passed",
        "gate_1_passed": gate_1,
        "gate_2_passed": gate_2,
        "gate_3_passed": gate_3,
        "inline_citation_audit_passed": inline_passed,
        "inline_citation_audit_status": state.get("inline_citation_audit_status"),
        "inline_citation_audit_errors": state.get("inline_citation_audit_errors") or [],
        "inline_citation_patch_count": state.get("inline_citation_patch_count", 0) or 0,
        "gate_1_soft_warnings": state.get("gate_1_soft_warnings") or [],
        "actionability_warnings": state.get("actionability_warnings") or [],
        "failure_arbitration_warning": state.get("failure_arbitration_warning") or "",
        "execution_reasons": execution_reasons,
        "warning_reasons": warning_reasons,
    }


def _apply_report_metadata(report_dict: Dict[str, Any], state: Dict[str, Any]) -> None:
    report_dict["report_metadata"] = _build_report_metadata(state)
    from datetime import datetime, timezone
    report_dict["report_metadata"]["report_generated_at"] = datetime.now(timezone.utc).isoformat()
    if state.get("run_contract_context"):
        report_dict["report_metadata"]["run_contract_context"] = state["run_contract_context"]


def update_patient_session_index(
    trace_dir: Union[str, Path],
    thread_id: str,
    report_dict: Dict[str, Any],
) -> Path:
    """Maintain a lightweight legacy session index keyed by patient_id.

    This helper is opt-in only. Current evaluation runs treat each source case as
    independent and do not use this index for longitudinal context retrieval.
    """
    trace_root = Path(trace_dir)
    index_path = trace_root / "patient_session_index.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8")) if index_path.exists() else {}
    except Exception:
        index = {}

    summary = report_dict.get("patient_summary") or {}
    patient_id = str(summary.get("patient_id") or "unknown_patient")
    entry = {
        "thread_id": thread_id,
        "patient_id": patient_id,
        "patient_visit_label": summary.get("patient_visit_label") or "unknown_visit",
        "patient_source_file": summary.get("patient_source_file") or "",
        "report_json": str(trace_root / thread_id / "report.json"),
        "report_md": str(trace_root / thread_id / "report.md"),
        "report_html": str(trace_root / thread_id / "report.html"),
    }

    sessions = [s for s in index.get(patient_id, []) if s.get("thread_id") != thread_id]
    sessions.append(entry)
    sessions.sort(key=lambda s: (str(s.get("patient_visit_label") or ""), str(s.get("thread_id") or "")))
    index[patient_id] = sessions
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(index, indent=2, ensure_ascii=False), encoding="utf-8")
    return index_path


# ============================================================
# V9 Structured Output Schema for Final Report
# ============================================================

from pydantic import BaseModel, Field, ValidationError, model_validator


class CitationRef(BaseModel):
    """A single evidence citation carried from SA outputs into the final report."""
    claim_id: Optional[str] = None
    source_claim_id: Optional[str] = None
    source_claim: Optional[str] = None
    source_evidence_level: Optional[str] = None
    source_output_id: Optional[str] = None
    source_revision: Optional[int] = None
    claim_origin: Optional[Literal["verbatim", "derived"]] = None
    derived_from_claim_ids: List[str] = Field(default_factory=list)
    report_claim_author: Optional[str] = None
    report_claim_revision_id: Optional[str] = None
    evidence_handle: Optional[str] = None
    evidence_receipt_id: Optional[str] = None
    source_provenance: Optional[SourceProvenanceV2] = None
    claim: str = Field(description="The clinical claim being cited.")
    citation: str = Field(description="Reference: PubMed PMID, guideline section, or OncoKB entry.")
    evidence_level: str = Field(
        description=(
            "Level 1 / Level 2 / Level 3 / Level 4 / OncoKB Level R1/R2 / "
            "Drug label / Regulatory label / N/A. N/A is only for direct patient observations."
        )
    )
    source_agent: str = Field(default="unknown", description="Source SA; Python restores it from REF-X.")
    verified: bool = Field(default=False, description="Whether the SA self-verified this citation.")
    # Provenance fields — REQUIRED for node_citation_verify to replay the tool call.
    # Must be copied verbatim from the SA's CitedClaim. Dropping these breaks EGR.
    tool_name: Optional[str] = Field(
        default=None,
        description="Tool that produced supporting evidence — typically 'search_evidence'. None for direct observations.",
    )
    tool_args_json: Optional[str] = Field(
        default=None,
        description=(
            "JSON-encoded kwargs of the LAST SUCCESSFUL tool call. "
            "Example for search_evidence: '{\"query\":\"SRS dose Gy fraction brain metastases\",\"corpus_id\":\"nccn_cns\",\"max_results\":5}'. "
            "node_citation_verify parses this and replays tool_name(**parsed). "
            "JSON string (not object) because OpenAI strict schema rejects open Dict[str,Any]."
        ),
    )
    source_core_summary: Optional[str] = Field(
        default=None,
        description="verbatim source snippet or OCR text from guideline/evidence search.",
    )
    claim_type: Optional[str] = Field(default=None, description="Structured CitedClaim claim_type when supplied by an SA.")
    citation_type: Optional[str] = Field(default=None, description="Structured CitedClaim citation_type when supplied by an SA.")
    verification_method: Optional[str] = Field(default=None, description="Structured CitedClaim verification_method when supplied by an SA.")


# ── 9-Module sub-schemas ────────────────────────────────────────────────────

class PatientSummaryModule(BaseModel):
    """Module 1 — Patient Summary (from patient_input / triage output)."""
    patient_id: Optional[str] = Field(
        default=None,
        description="Stable patient/hospitalization ID inferred from source metadata or record text."
    )
    patient_visit_label: Optional[str] = Field(
        default=None,
        description="Evaluation case label. Defaults to independent_case; do not infer V1/V2 sequencing from repeated patient IDs."
    )
    patient_source_file: Optional[str] = Field(
        default=None,
        description="Original patient input file path when provided."
    )
    patient_demographics: str = Field(
        description="Age, sex, and relevant comorbidities extracted from the patient record."
    )
    primary_diagnosis: str = Field(
        description="Primary tumour type and histology as stated in the record."
    )
    kps_score: Optional[int] = Field(
        default=None,
        description="Karnofsky Performance Status integer (0-100). Null if not stated — do NOT estimate."
    )


class ImagingModule(BaseModel):
    """Module 2 — Imaging Assessment (from imaging-specialist SA)."""
    lesion_count: Optional[int] = Field(
        default=None,
        description="Number of brain metastasis lesions. Null if imaging SA not invoked."
    )
    max_diameter_cm: Optional[float] = Field(
        default=None,
        description="Maximum lesion diameter in cm. Null if not reported by imaging SA."
    )
    mass_effect: str = Field(
        description=(
            "Mass effect severity as assessed by imaging SA: "
            "one of 'none', 'mild', 'moderate', 'severe', or 'not reported'."
        )
    )
    key_imaging_findings: str = Field(
        description="Verbatim summary of key findings from the imaging SA output."
    )


class TreatmentOptionModule(BaseModel):
    """Clinician-facing option, not an autonomous final decision."""

    option_id: str = Field(description="Stable option id, e.g. local_wbrt, local_srs, systemic_continue_current.")
    domain: str = Field(description="local_therapy / systemic_therapy / molecular_testing / supportive_care.")
    modality_or_action: str = Field(description="Treatment modality or clinical action.")
    rationale: str = Field(description="Why this option is reasonable for clinician review.")
    when_to_choose: str = Field(description="Patient/context features that would favor this option.")
    risks_or_limitations: str = Field(description="Key downside, uncertainty, or contraindication.")
    evidence_citation_ids: List[str] = Field(
        default_factory=list,
        description="Citation identifiers or source labels from claim_citations supporting this option.",
    )
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    source_option_ids: List[str] = Field(default_factory=list)


class SAEvidenceRevisionRequest(BaseModel):
    """Orchestrator-authored request to send one SA back for evidence repair."""

    agent: str = Field(description="Specialist agent name to revise.")
    reason: str = Field(description="Concise defect confirmed by the orchestrator.")
    instruction: str = Field(
        description=(
            "Specific revision direction for the SA: what to verify, what evidence to add, "
            "and what uncertainty to preserve if evidence is absent."
        )
    )
    finding_id: Optional[str] = Field(default=None, description="Stable issue ID; reuse an existing unresolved finding ID.")
    target_field: str = Field(default="", description="Exact output field requiring repair.")
    acceptance_checks: List["RevisionAcceptanceCheck"] = Field(default_factory=list)


class RevisionAcceptanceCheck(BaseModel):
    kind: Literal["nonempty_field", "matrix_option_coverage", "bound_claims"]
    path: str = Field(description="Dotted output field, e.g. pharmacy_assessment.evidence_support_matrix.")
    claim_ids: List[str] = Field(default_factory=list, description="Exact claim IDs for a bound_claims check; never invent IDs.")


class SAEvidenceReviewDecision(BaseModel):
    """Orchestrator review of scanner signals before any SA is re-delegated."""

    scanner_false_positive: bool = Field(
        default=False,
        description="True when the scanner signal is judged to be a system false positive requiring no SA revision.",
    )
    continue_pipeline: bool = Field(
        default=True,
        description=(
            "Whether the MDT graph should continue after this review if no SA revision is executed. "
            "Set false only when proceeding would create an unsafe or meaningless report."
        ),
    )
    rationale: str = Field(description="Brief explanation of why revision is or is not needed.")
    revision_requests: List[SAEvidenceRevisionRequest] = Field(
        default_factory=list,
        description="Targeted SA revisions approved by the orchestrator. Empty if no revision is needed.",
    )


class FailureArbitrationDecision(BaseModel):
    """Orchestrator arbitration when normal deterministic retry budgets are exhausted."""

    failure_stage: str = Field(description="Where the failure occurred, e.g. sa_completion, inline_citation, gate_1, gate_2.")
    action: Literal["continue_with_warnings", "revise_report", "revise_sa", "stop"] = Field(
        description=(
            "continue_with_warnings: proceed with explicit limitations; revise_report: spend one override "
            "report rewrite; revise_sa: spend one override SA revision; stop: end the workflow."
        )
    )
    rationale: str = Field(description="Why this action is the safest and most useful next step.")
    warning_disclosure: str = Field(
        default="",
        description="Clinician-facing limitation statement to carry into the next synthesis when continuing.",
    )
    report_revision_instruction: str = Field(
        default="",
        description="Specific instruction for an override orchestrator report revision, if action=revise_report.",
    )
    revision_requests: List[SAEvidenceRevisionRequest] = Field(
        default_factory=list,
        description="Targeted SA revision requests, if action=revise_sa.",
    )


class MDTFinalReport(BaseModel):
    """Structured 9-module output for the Orchestrator's final MDT report.

    SYNTHESIS ONLY — the Orchestrator must not introduce clinical facts,
    treatment recommendations, or citations that are not present in the SA
    outputs provided in the context. See skills/universal_bm_mdt_skill/SKILL.md.
    """

    @model_validator(mode="before")
    @classmethod
    def legacy_version_boundary(cls, data):
        if cls is MDTFinalReport and isinstance(data, dict) and data.get("payload_version", "1.0.0") != "1.0.0":
            raise ValueError("unsupported_contract_version: use the versioned reader")
        return data

    # Module 1
    patient_summary: PatientSummaryModule = Field(
        description="Module 1: Patient demographics, primary diagnosis, and KPS."
    )

    # Module 2
    imaging_assessment: ImagingModule = Field(
        description="Module 2: Lesion count, size, mass effect, and key imaging findings from imaging SA."
    )

    # Module 3
    primary_tumor_assessment: str = Field(
        description=(
            "Module 3: Primary tumour status synthesised from primary-oncology SA output. "
            "Includes systemic disease control, prior treatment lines, and CNS-penetrance assessment. "
            "Write 'Not assessed — primary-oncology SA not invoked at triage.' if SA was absent."
        )
    )

    # Module 4
    molecular_profile: str = Field(
        description=(
            "Module 4: Targetable mutations, OncoKB evidence levels, and supplementary testing "
            "recommendations from molecular-pathology SA. Do NOT infer biomarker status from "
            "treatment history. Write 'Not assessed — molecular-pathology SA not invoked at triage.' "
            "if SA was absent."
        )
    )

    # Module 5
    surgical_assessment: str = Field(
        description=(
            "Module 5: Surgical indication category (emergent/elective/not indicated), urgency, "
            "contraindications, and ASA class from neurosurgery SA. "
            "Write 'Not assessed — neurosurgery SA not invoked at triage.' if SA was absent."
        )
    )

    # Module 6
    radiation_plan: str = Field(
        description=(
            "Module 6: Radiation modality (SRS/fSRT/WBRT/HA-WBRT), dose, fractionation, and "
            "radiotoxicity risk flags from radiation-oncology SA. "
            "Write 'Not assessed — radiation-oncology SA not invoked at triage.' if SA was absent."
        )
    )

    # Module 7
    systemic_therapy_recommendation: str = Field(
        description=(
            "Module 7: Drug name, line of therapy, CNS penetrance classification, and perioperative "
            "holding parameters from primary-oncology SA. Must NOT recommend a drug not in SA output."
        )
    )

    # Module 8
    mdt_consensus: str = Field(
        description=(
            "Module 8a: Agreed treatment intent and primary plan reflecting majority KDP vote positions "
            "across all invoked SAs."
        )
    )
    dissenting_opinions: Optional[str] = Field(
        default=None,
        description=(
            "Module 8b: Required if any conflict_record has escalated=True. "
            "Must name the dissenting SA, KDP disputed, and alternative position. "
            "Null only if no escalated conflicts exist."
        )
    )

    # Module 9
    follow_up_protocol: str = Field(
        description=(
            "Module 9: Imaging re-assessment interval, response assessment standard (RANO-BM), "
            "and re-evaluation trigger criteria as reported by SAs."
        )
    )

    # Cross-cutting
    overall_confidence: str = Field(
        description=(
            "Overall confidence level and key uncertainty factors across all modules. "
            "Reference Kendall's W and EGR score if available in context."
        )
    )
    prognostic_assessment: Optional[str] = Field(
        default=None,
        description=(
            "Optional prognosis/treatment-intent calibration written by the Orchestrator only from SA outputs. "
            "Do not invent DS-GPA score, median survival, or treatment intent if not supported by SA evidence. "
            "Use null when no specialist supplied a prognosis calculation."
        ),
    )
    treatment_options: List[TreatmentOptionModule] = Field(
        default_factory=list,
        description=(
            "Clinician-facing option set. Must list multiple reasonable options when evidence is incomplete "
            "or specialties disagree; do not collapse everything into a single AI decision."
        ),
    )
    missing_data_that_changes_decision: List[str] = Field(
        default_factory=list,
        description="Missing clinical facts or evidence that could materially change treatment selection.",
    )
    claim_citations: List[CitationRef] = Field(
        default_factory=list,
        description=(
            "Cited clinical claims; correct audited claim/grade errors while preserving the REF source. "
            "The evidence auditor uses these to compute the EGR score. "
            "Do not fabricate physical sources or tool provenance."
        )
    )


class MDTFinalReportV2(MDTFinalReport):
    payload_version: Literal["2.0.0"] = "2.0.0"
    contract_id: Literal["TTBM-SYSTEMIC-THERAPY"] = "TTBM-SYSTEMIC-THERAPY"
    contract_version: Literal["1.0.0-rc.1"] = "1.0.0-rc.1"
    systemic_assessment: Optional[SystemicAssessmentV1] = None
    cns_exposure_assessment: Optional[CnsExposureAssessmentV1] = None

    @model_validator(mode="before")
    @classmethod
    def explicit_v2_reader(cls, data):
        if cls is MDTFinalReportV2 and isinstance(data, dict) and data.get("payload_version", "2.0.0") != "2.0.0":
            raise ValueError("unsupported_contract_version: use the versioned reader")
        return data


class MDTFinalReportV3(MDTFinalReportV2):
    payload_version: Literal["3.0.0"] = "3.0.0"
    contract_id: Literal["TTBM-MDT-PHARMACY"] = "TTBM-MDT-PHARMACY"
    pharmacy_assessment: Optional[PharmacyAssessment] = None
    workflow_validation: Optional[WorkflowValidation] = None


class ProposedAction(BaseModel):
    action: str
    domain: str
    intent: Literal['proposed','conditional','withhold','historical']
    conditions: str
    evidence_ids: list[str]
    source_option_ids: list[str]


class MDTFinalReportV31(MDTFinalReportV3):
    payload_version: Literal['3.1.0'] = '3.1.0'
    contract_id: Literal['TTBM-MDT-EVIDENCE', 'TTBM-MDT-PHARMACY'] = 'TTBM-MDT-EVIDENCE'
    contract_version: Literal['1.1.0-rc.1'] = '1.1.0-rc.1'
    proposed_actions: list[ProposedAction] = Field(default_factory=list)


class MDTFinalReportDraftV31(MDTFinalReportV31):
    cns_exposure_assessment: Optional[Dict[str, Any]] = Field(
        default=None,
        description="Optional draft only; Python replaces it with the validated primary-oncology bundle.",
    )


def read_final_report(payload: Dict[str, Any]):
    version = payload.get("payload_version", "1.0.0")
    if version == "3.1.0":
        return MDTFinalReportV31.model_validate(payload)
    if version == "3.0.0":
        return MDTFinalReportV3.model_validate(payload)
    if version == "2.0.0":
        return MDTFinalReportV2.model_validate(payload)
    if version == "1.0.0":
        return MDTFinalReport.model_validate(payload)
    raise ValueError("unsupported_contract_version")


def _reconcile_systemic_source(report: dict, outputs: list[dict]) -> list[str]:
    """Copy the latest SA's clinical bundle; never invent a component/dose.

    The chair authors ordering in treatment_options, linked by source_option_ids.
    This function validates identity/structure, not the clinical choice.
    """
    source = next((r for r in outputs if r.get("agent") == "primary-oncology-specialist"
                   and _valid_clinical_output(r)), None)
    if not source:
        # A rejected bundle cannot erase a valid source via a later latest-row
        # replacement, and cannot be imported into the chair's final report.
        report["systemic_assessment"] = None
        report["cns_exposure_assessment"] = None
        return ["No valid primary-oncology structured bundle; systemic options remain unreviewed."]
    output = source.get("output") or {}
    warnings = systemic_gaps(output)
    assessment = output.get("systemic_assessment")
    if not isinstance(assessment, dict):
        report["systemic_assessment"] = None
        report["cns_exposure_assessment"] = None
        return warnings
    try:
        clean = SystemicAssessmentV1.model_validate(assessment).model_dump()
        exposure = CnsExposureAssessmentV1.model_validate(output.get("cns_exposure_assessment")).model_dump()
        validate_evidence_links(clean, exposure, output.get("oncology_citations") or [])
    except ValueError as exc:
        report["systemic_assessment"] = None
        report["cns_exposure_assessment"] = None
        warnings.append(f"Invalid latest SA bundle: {exc}; requires primary oncology revision")
        return warnings
    clean["source_sa_output_id"] = source.get("output_id")
    clean["source_revision"] = source.get("source_revision", 0)
    proposed = report.get("systemic_assessment")
    if proposed and proposed.get("systemic_options") != clean["systemic_options"]:
        warnings.append("Chair systemic components differed from latest SA; authoritative SA bundle restored; chair must rank source_option_ids only.")
    report["systemic_assessment"] = deepcopy(clean)
    report["cns_exposure_assessment"] = deepcopy(exposure)
    ids = {o["option_id"] for o in clean["systemic_options"]}
    for option in report.get("treatment_options", []):
        links = option.get("source_option_ids") or []
        if not set(links).issubset(ids):
            warnings.append(f"Unknown systemic source_option_ids in {option.get('option_id')}; requires chair revision")
        if option.get("domain") == "systemic_therapy" and not links:
            warnings.append(f"Systemic treatment option {option.get('option_id')} lacks source_option_ids")
    return warnings


# ============================================================
# Nodes
# ============================================================

def get_triage_skill_prompt() -> str:
    skill_path = os.path.abspath(
        os.path.join(os.path.dirname(__file__), "../skills_orchestrator/triage_skill/SKILL.md")
    )
    with open(skill_path, "r", encoding="utf-8") as f:
        return f.read()


def _apply_triage_safety_overrides(flags: Dict[str, Any], patient_text: str) -> Dict[str, Any]:
    """Conservative deterministic triage guard for urgent neurosurgical review.

    The LLM still extracts latent flags, but symptomatic CNS disease with edema,
    posterior fossa/brainstem risk, or raised-ICP signs should not miss the
    neurosurgery SA solely because the record lacks the literal words "mass
    effect" or "hydrocephalus".
    """
    updated = dict(flags or {})
    text = str(patient_text or "")

    has_cns_context = bool(updated.get("has_cns_metastases")) or bool(
        re.search(r"脑转移|颅内|脑膜|脑实质|CNS|brain|intracranial|leptomeningeal", text, re.IGNORECASE)
    )
    if has_cns_context:
        updated["has_cns_metastases"] = True

    unknown_or_ambiguous_primary = re.search(
        r"原发不明|原发肿瘤(?:病种|类型)?未明|来源不明|待查|CUP|unknown primary|primary unknown|"
        r"疑似|可能|考虑.*(?:肺|乳腺|肾|胃|食管).*原发|既往.*肾癌.*肺|双原发|第二原发",
        text,
        re.IGNORECASE,
    )
    molecular_context = re.search(
        r"NGS|基因检测|突变|融合|扩增|靶向|靶向药|耐药|复检|补检|液体活检|ctDNA|cfDNA|"
        r"EGFR|ALK|ROS1|RET|NTRK|MET|ERBB2|HER2|BRAF|KRAS|NRAS|PIK3CA|BRCA|MSI|MSS|TMB|PD-L1",
        text,
        re.IGNORECASE,
    )
    if unknown_or_ambiguous_primary or molecular_context:
        updated["needs_molecular_testing"] = True
        updated["_deterministic_molecular_override"] = True

    if not has_cns_context:
        return updated

    direct_risk = re.search(
        r"脑积水|脑疝|中线(?:移位|偏移)|midline shift|hydrocephalus|herniation|mass effect",
        text,
        re.IGNORECASE,
    )
    symptom_risk = re.search(
        r"头痛|呕吐|恶心呕吐|喷射性呕吐|肢体无力|偏瘫|失语|癫痫|抽搐|意识障碍|颅压|颅内压|focal deficit|weakness|vomit|headache",
        text,
        re.IGNORECASE,
    )
    imaging_risk = re.search(
        r"水肿|脑水肿|edema|占位|压迫|脑室受压|脑干|小脑|幕下|后颅窝|多发(?:脑)?转移|多发(?:强化)?(?:结节|病灶)",
        text,
        re.IGNORECASE,
    )
    if direct_risk or (symptom_risk and imaging_risk):
        updated["has_mass_effect_or_hydrocephalus"] = True
        updated["_deterministic_neurosurgery_override"] = True
    return updated


def _apply_mandatory_brain_met_routing(agents: list[str], patient_text: str, flags: Dict[str, Any]) -> list[str]:
    """Deterministic floor for brain-met MDT review breadth."""
    routed = set(agents or [])
    text = str(patient_text or "")
    has_cns_context = bool(flags.get("has_cns_metastases")) or bool(
        re.search(r"脑转移|颅内|脑膜|脑实质|CNS|brain|intracranial|leptomeningeal", text, re.IGNORECASE)
    )
    if has_cns_context:
        routed.update({
            "imaging-specialist",
            "radiation-oncology-specialist",
            "primary-oncology-specialist",
        })
    if flags.get("needs_molecular_testing") or flags.get("has_known_actionable_biomarker"):
        routed.add("molecular-pathology-specialist")
    if flags.get("has_mass_effect_or_hydrocephalus") or flags.get("is_postoperative_recurrence"):
        routed.add("neurosurgery-specialist")
    return sorted(routed)


def node_triage(state: MDTState):
    """Phase 0: Triage — Latent Extraction & Deterministic Routing"""
    print(f"🏥 [Triage Node] Extracting clinical flags from patient input...")

    patient_text = state.get("patient_input", "")

    llm = get_subagent_client_langchain()
    structured_llm = llm.with_structured_output(TriageIndicators)

    messages = [
        SystemMessage(content=get_triage_skill_prompt()),
        HumanMessage(content=f"Extract the clinical flags from the following record:\n{patient_text}"),
    ]

    extracted_flags = _invoke_llm_with_retry(
        structured_llm.invoke,
        messages,
        node_label="node_triage",
    )
    flags_dict = extracted_flags.model_dump()
    print(f"   -> LLM Flags Extracted: {flags_dict}")
    flags_dict = _apply_triage_safety_overrides(flags_dict, patient_text)
    override_applied = bool(flags_dict.pop("_deterministic_neurosurgery_override", False))
    if override_applied:
        print("   -> Deterministic override: symptomatic/risk CNS disease requires neurosurgery review.")
    molecular_override = bool(flags_dict.pop("_deterministic_molecular_override", False))
    if molecular_override:
        print("   -> Deterministic override: molecular/unknown-primary context requires molecular review.")

    # Deterministic routing
    all_agents = resolve_triage_agents(flags_dict)
    all_agents = _apply_mandatory_brain_met_routing(all_agents, patient_text, flags_dict)

    stage_1 = [a for a in all_agents if "imaging" in a or "pathology" in a or "primary-oncology" in a]
    stage_2 = [a for a in all_agents if a not in stage_1]

    system_notice = SystemMessage(
        content=(
            f"[SYSTEM] Triage Resolver mapped flags to agents.\n"
            f"Stage 1 (Diagnostic): {stage_1}\n"
            f"Stage 2 (Therapeutic): {stage_2}."
        )
    )

    return {
        "triage_flags": flags_dict,
        "stage_1_agents": stage_1,
        "stage_2_agents": stage_2,
        "messages": [system_notice],
    }


def _specialist_contract_error_type(agent_name, state):
    context = (state.get("run_contract_context") or current_context())
    if context.get("systemic_contract_v2") and agent_name == "primary-oncology-specialist":
        return "SystemicContractValidationError"
    if agent_name == PHARMACY_AGENT:
        return "PharmacyContractValidationError"
    return "SchemaContractValidationError"


def _validate_direct_schema_repair(repaired, messages, schema, context, *,
                                   rejected_output=None, authoritative_projection=None,
                                   authoritative_keys=None, authoritative_paths=None,
                                   upstream_outputs=None):
    if rejected_output is None:
        attempts = rejected_output_attempts(messages, schema.__name__)
        if not attempts:
            raise SchemaContractValidationError("Rejected Output arguments are unavailable for repair reconciliation")
        rejected_output = attempts[-1]["arguments"]
    projected = bool(context.get("rejected_output_is_projection"))
    projection = (authoritative_projection if authoritative_projection is not None
                  else context.get("rejected_output") if projected else None)
    repairable_keys = (authoritative_keys if authoritative_keys is not None
                       else context.get("rejected_output_repairable_keys"))
    repairable_paths = (authoritative_paths if authoritative_paths is not None
                        else context.get("rejected_output_repairable_paths"))
    return repair_specialist_output(
        repaired, rejected_output, schema, projected=projected, projection=projection,
        repairable_keys=repairable_keys, repairable_paths=repairable_paths,
        upstream_outputs=upstream_outputs)


def _run_bounded_schema_repair(model, system_prompt, agent_name, messages, schema, recovery_error,
                               rejected_output=None, upstream_outputs=None):
    if rejected_output is None:
        context = schema_repair_checkpoint_context(
            messages, schema.__name__,
            validation_error=getattr(recovery_error, "validation_error", None))
    else:
        context = schema_repair_output_context(
            rejected_output, getattr(recovery_error, "validation_error", None), schema,
            tool_error=str(recovery_error),
            recovery_kind="bounded_completion_candidate_schema_repair")
    if context is None:
        raise SchemaContractValidationError("Rejected Output arguments are unavailable for repair reconciliation")
    recovery_kind = context["recovery_kind"]
    authoritative_projection = (context.get("rejected_output")
                                if context.get("rejected_output_is_projection") else None)
    authoritative_keys = context.get("rejected_output_repairable_keys")
    authoritative_paths = [
        tuple(path.split(".")) if isinstance(path, str) else tuple(path)
        for path in context.get("rejected_output_repairable_paths") or []] or None
    rejected_for_repair = (rejected_output if rejected_output is not None else
                           rejected_output_attempts(messages, schema.__name__)[-1]["arguments"])
    if upstream_outputs is not None:
        from core.schema_repair import dangling_evidence_references
        dangling = dangling_evidence_references(rejected_for_repair, upstream_outputs)
        context["dangling_evidence_references"] = dangling
        paths = {tuple(int(part) if part.isdigit() else part
                       for part in row["path"].split(".")) for row in dangling}
        if authoritative_paths is not None:
            paths.update(authoritative_paths)
        if paths:
            authoritative_paths = sorted(paths)
            context["rejected_output_repairable_paths"] = [
                ".".join(str(part) for part in path) for path in authoritative_paths]
    deterministic_repair = prune_rejected_unknown_evidence_references(
        rejected_for_repair, recovery_error, upstream_outputs=upstream_outputs)
    repair_limit = 1 if agent_name == PHARMACY_AGENT else 2
    for repair_index in range(repair_limit):
        if deterministic_repair is not None:
            repaired = deterministic_repair
            deterministic_repair = None
        else:
            prompt = serialized_schema_repair_context(context)
            repaired = _invoke_llm_with_retry(
                model.with_structured_output(SchemaRepairEnvelope).invoke,
                [SystemMessage(content=system_prompt),
                 HumanMessage(content=(
                     "Correct only the rejected Output's deterministic tool-contract "
                     "error. Preserve existing evidence, facts, IDs and unknowns. Do not "
                     "call tools or reconstruct omitted history.\n\n" + prompt))],
                node_label=f"{agent_name}:schema_repair",
                max_attempts=0, transport_retry=False)
        try:
            return _validate_direct_schema_repair(
                repaired, messages, schema, context,
                rejected_output=rejected_for_repair,
                authoritative_projection=authoritative_projection,
                authoritative_keys=authoritative_keys,
                authoritative_paths=authoritative_paths,
                upstream_outputs=upstream_outputs)
        except SchemaContractValidationError as exc:
            validation_error = getattr(exc, "validation_error", None)
            candidate = getattr(exc, "repair_candidate", None)
            if candidate is None:
                candidate = repaired.output if isinstance(repaired, SchemaRepairEnvelope) else repaired
                if isinstance(candidate, dict):
                    exc.repair_candidate = candidate
            if repair_index == repair_limit - 1 or validation_error is None or not isinstance(candidate, dict):
                raise
            rejected_for_repair = candidate
            context = schema_repair_output_context(
                candidate, validation_error, schema, tool_error=str(exc),
                recovery_kind=recovery_kind)
            authoritative_projection = (context.get("rejected_output")
                                        if context.get("rejected_output_is_projection") else None)
            next_keys = context.get("rejected_output_repairable_keys")
            if next_keys is None and authoritative_keys is not None:
                context["rejected_output_repairable_keys"] = authoritative_keys
            else:
                authoritative_keys = next_keys
            next_paths = context.get("rejected_output_repairable_paths")
            if next_paths is None and authoritative_paths is not None:
                authoritative_paths = sorted({(path[0],) for path in authoritative_paths if path})
                context["rejected_output_repairable_paths"] = [
                    ".".join(path) for path in authoritative_paths]
            else:
                authoritative_paths = [
                    tuple(path.split(".")) if isinstance(path, str) else tuple(path)
                    for path in next_paths or []] or None
            print(f"  ↻ [{agent_name}] Repair exposed a later contract error; one final bounded correction.")
    raise SchemaContractValidationError("Bounded schema repair exhausted without a valid Output")


def _canonicalize_pharmacy_revision_prior(prior_output):
    from schemas.pharmacy import PharmacyAssessmentDraft
    prior_assessment = (prior_output or {}).get("pharmacy_assessment") or {}
    if not isinstance(prior_assessment, dict):
        return prior_output
    return {**(prior_output or {}), "pharmacy_assessment": (
        PharmacyAssessmentDraft.assign_obligation_ids(prior_assessment))}


def _repair_completed_candidate(model, system_prompt, agent_name, messages, schema, completion_error,
                                upstream_outputs=None):
    candidate = getattr(completion_error, "repair_candidate", None)
    if (getattr(schema, "__name__", "") == "StablePharmacyRevisionOutput"
            or not isinstance(completion_error, SchemaContractValidationError)
            or not isinstance(candidate, dict)
            or clinical_completion_required(candidate, schema) is not None):
        return None
    try:
        completion_error.schema_repair_attempted = True
        return _run_bounded_schema_repair(
            model, system_prompt, agent_name, messages, schema, completion_error,
            rejected_output=candidate, upstream_outputs=upstream_outputs)
    except Exception as repair_error:
        repair_error.schema_repair_attempted = True
        if not isinstance(getattr(repair_error, "repair_candidate", None), dict):
            repair_error.repair_candidate = candidate
        raise


def _recover_completed_candidate(model, system_prompt, agent_name, messages, schema,
                                 completion_error, patient_input, state):
    if getattr(schema, "__name__", "") == "StablePharmacyRevisionOutput":
        return None
    candidate = getattr(completion_error, "repair_candidate", None)
    if not isinstance(completion_error, SchemaContractValidationError) or not isinstance(candidate, dict):
        return None
    try:
        if agent_name == PHARMACY_AGENT:
            candidate = _complete_targeted_pharmacy_fields(
                model, system_prompt, agent_name, schema, patient_input, state, candidate)
            if (candidate is None or clinical_completion_required(
                    candidate, schema, state.get("review_source_options")) is not None):
                return None
        elif clinical_completion_required(candidate, schema) is not None:
            return None
        try:
            validated = validate_specialist_output(candidate, schema)
        except SchemaContractValidationError as exc:
            exc.repair_candidate = candidate
            repaired = _repair_completed_candidate(
                model, system_prompt, agent_name, messages, schema, exc,
                upstream_outputs=state.get("review_upstream_outputs"))
            if repaired is not None and agent_name == PHARMACY_AGENT:
                try:
                    _validate_pharmacy_bounded_evidence(repaired, build_evidence_workset(messages))
                except SchemaContractValidationError as recovery_error:
                    recovery_error.repair_candidate = repaired
                    recovery_error.schema_repair_attempted = True
                    raise
            return (repaired, "schema_repair") if repaired is not None else None
        if agent_name == PHARMACY_AGENT:
            _validate_pharmacy_bounded_evidence(validated, build_evidence_workset(messages))
        return validated, "clinical_completion"
    except Exception as recovery_error:
        if isinstance(candidate, dict) and not isinstance(
                getattr(recovery_error, "repair_candidate", None), dict):
            recovery_error.repair_candidate = candidate
        raise


MAX_SPECIALIST_ERROR_CHARS = 6000


def _bounded_specialist_error_message(error):
    text = str(error)
    if len(text) <= MAX_SPECIALIST_ERROR_CHARS:
        return text
    head_chars = 1500
    tail_chars = 4000
    omitted = len(text) - head_chars - tail_chars
    return (
        text[:head_chars]
        + f"\n…[{omitted} chars omitted from execution diagnostic]…\n"
        + text[-tail_chars:]
    )


def _schema_repair_failure_diagnostic(exc):
    validation_error = getattr(exc, "validation_error", None)
    raw_errors = [row for row in getattr(validation_error, "errors", lambda: [])()
                  if isinstance(row, dict)]
    errors = [{"path": ".".join(str(part) for part in row.get("loc") or ())[:300] or "<root>",
               "message": str(row.get("msg") or "")[:300], "kind": str(row.get("type") or "")[:100]}
              for row in raw_errors[:32]]
    candidate = getattr(exc, "repair_candidate", None)
    diagnostic = {"error": _bounded_specialist_error_message(exc), "validation_errors": errors,
                  "validation_errors_omitted": max(0, len(raw_errors) - len(errors))}

    node_budget = [256]

    def shape(value, key=None, depth=0):
        if node_budget[0] <= 0:
            return {"omitted": "node_budget"}
        node_budget[0] -= 1
        if depth >= 8 and isinstance(value, (dict, list)):
            return {"omitted": "max_depth"}
        if isinstance(value, dict):
            projected = {str(name)[:160]: shape(child, str(name), depth + 1)
                         for name, child in list(value.items())[:64]}
            if len(value) > 64:
                projected["keys_omitted"] = len(value) - 64
            return projected
        if isinstance(value, list):
            if not value:
                return []
            return {"list_length": len(value),
                    "items": [shape(child, key, depth + 1) for child in value[:16]],
                    "items_omitted": max(0, len(value) - 16)}
        if isinstance(value, str):
            if key == "status" or key in {"parameter", "kind", "type"} or key.endswith("_id"):
                return value[:160]
            return {"string_chars": len(value)}
        return value if value is None or isinstance(value, (bool, int, float)) else type(value).__name__

    candidate_chars = None
    if isinstance(candidate, dict):
        try:
            serialized = json.dumps(candidate, ensure_ascii=False, default=str)
        except (TypeError, ValueError, RecursionError) as serialization_error:
            diagnostic["candidate_hash_omitted"] = serialization_error.__class__.__name__
        else:
            candidate_chars = len(serialized)
            diagnostic["candidate_sha256"] = hashlib.sha256(serialized.encode()).hexdigest()
        candidate_shape = shape(candidate)
        if len(json.dumps(candidate_shape, ensure_ascii=False)) <= 20000:
            diagnostic["candidate"] = candidate_shape
        else:
            diagnostic["candidate_omitted"] = {
                "reason": "bounded_diagnostic_limit", "chars": candidate_chars,
                "top_level_keys": [str(key)[:160] for key in sorted(candidate, key=str)[:32]],
                "top_level_keys_omitted": max(0, len(candidate) - 32),
            }
    if len(json.dumps(diagnostic, ensure_ascii=False)) > 24000:
        diagnostic.pop("candidate", None)
        diagnostic["candidate_omitted"] = {
            "reason": "overall_diagnostic_limit", "chars": candidate_chars,
        }
        diagnostic["error"] = diagnostic["error"][:2000]
        diagnostic["validation_errors"] = errors[:8]
        diagnostic["validation_errors_omitted"] = max(0, len(raw_errors) - 8)
    if len(json.dumps(diagnostic, ensure_ascii=False)) > 24000:
        return {"error": str(exc)[:2000], "validation_errors_omitted": len(raw_errors),
                "candidate_sha256": diagnostic.get("candidate_sha256"),
                "diagnostic_omitted": "overall_diagnostic_limit"}
    return diagnostic


def _bounded_completion_checkpoint(messages, recent_messages=None):
    projected = project_clinical_history(messages if recent_messages is None else recent_messages)
    recent = []
    for message in projected[-8:]:
        content = getattr(message, "content", "")
        if not isinstance(content, str):
            continue
        recent.append({
            "type": getattr(message, "type", message.__class__.__name__),
            "name": getattr(message, "name", None),
            "tool_call_id": getattr(message, "tool_call_id", None),
            "content": content[:12000],
        })
    return {
        "executed_evidence_workset": build_evidence_workset(messages),
        "recent_checkpoint_messages": recent,
    }


MAX_STRUCTURED_COMPLETION_CHARS = 180000


def _serialize_bounded_completion(payload, preserve_prior_output=False):
    text = json.dumps(payload, ensure_ascii=False)
    if len(text) <= MAX_STRUCTURED_COMPLETION_CHARS:
        return text
    compact = deepcopy(payload)
    omissions = []
    limits = {
        "patient_record": 24000,
        "derived_clinical_context": 24000,
        "targeted_additional_context": 24000,
        "prior_output_requiring_correction": 12000,
        "incomplete_agent_result": 8000,
    }
    if preserve_prior_output:
        limits.pop("prior_output_requiring_correction")
    for key, limit in limits.items():
        value = compact.get(key)
        size = len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))
        if size <= limit:
            continue
        omissions.append({"field": key, "original_chars": size})
        if isinstance(value, str):
            compact[key] = value[:limit] + f"…[OMITTED {size - limit} chars; full input remains in checkpoint]"
        else:
            compact[key] = {
                "omitted_for_bounded_completion": True,
                "original_chars": size,
                "recovery": "Do not infer omitted clinical content; disclose the limitation.",
            }
    recent = compact.get("recent_checkpoint_messages") or []
    for message in recent[-4:]:
        content = message.get("content")
        if isinstance(content, str) and len(content) > 4000:
            omissions.append({"field": "recent_checkpoint_messages.content", "original_chars": len(content)})
            message["content"] = content[:4000] + "…[OMITTED; full message remains in checkpoint]"
    compact["recent_checkpoint_messages"] = recent[-4:]
    compact["completion_context_omissions"] = omissions
    text = json.dumps(compact, ensure_ascii=False)
    workset = compact.get("executed_evidence_workset")
    sources = workset.get("sources") if isinstance(workset, dict) else None
    omitted_sources = 0
    while len(text) > MAX_STRUCTURED_COMPLETION_CHARS and sources:
        sources.pop(0)
        omitted_sources += 1
        workset["sources_omitted"] = workset.get("sources_omitted", 0) + 1
        text = json.dumps(compact, ensure_ascii=False)
    if omitted_sources:
        omissions.append({
            "field": "executed_evidence_workset.sources",
            "omitted_source_count": omitted_sources,
            "recovery": "Whole sources were omitted without truncating their handles; disclose missing evidence.",
        })
        text = json.dumps(compact, ensure_ascii=False)
    if len(text) > MAX_STRUCTURED_COMPLETION_CHARS and isinstance(workset, dict):
        compact["executed_evidence_workset"] = {
            "kind": "executed_evidence_workset",
            "sources": [],
            "sources_omitted": workset.get("sources_omitted", 0),
            "omitted_for_bounded_completion": True,
        }
        compact["recent_checkpoint_messages"] = []
        text = json.dumps(compact, ensure_ascii=False)
    if len(text) > MAX_STRUCTURED_COMPLETION_CHARS and preserve_prior_output:
        raise SchemaContractValidationError(
            "Targeted revision cannot omit the prior clinical Output; "
            "no model completion was attempted")
    if len(text) > MAX_STRUCTURED_COMPLETION_CHARS:
        raise SchemaContractValidationError(
            "Bounded structured completion context exceeds its total character limit")
    return text


def _invoke_structured_output_preserving_candidate(model, schema, messages, *, node_label,
                                                   stream_mode="auto", **retry_kwargs):
    request_chars = sum(len(str(getattr(message, "content", "") or ""))
                        if not isinstance(message, dict)
                        else len(str(message.get("content") or ""))
                        for message in messages)
    stream_payload = None
    if (stream_mode != "disabled"
            and all(hasattr(model, name) for name in (
                "bind_tools", "_get_request_payload", "root_client", "_request_lock"))
            and (stream_mode == "required" or request_chars > 60000)):
        bound = model.bind_tools([schema], tool_choice="any")
        payload = model._get_request_payload(messages, **bound.kwargs)
        responses_api = getattr(model, "_use_responses_api", lambda request: False)
        if not responses_api(payload):
            stream_payload = payload
    if stream_payload is not None:
        from utils.llm_factory import invoke_structured_output_stream
        retry_kwargs.setdefault("transport_retry", False)
        response = _invoke_llm_with_retry(
            lambda payload: invoke_structured_output_stream(
                model, schema, payload, request_payload=stream_payload),
            messages, node_label=node_label, **retry_kwargs)
    else:
        try:
            structured = model.with_structured_output(schema, include_raw=True)
        except TypeError as exc:
            if "include_raw" not in str(exc):
                raise
            structured = model.with_structured_output(schema)
        response = _invoke_llm_with_retry(
            structured.invoke, messages, node_label=node_label, **retry_kwargs)
    if not isinstance(response, dict) or not {"raw", "parsed", "parsing_error"} <= set(response):
        return response
    parsing_error = response.get("parsing_error")
    if parsing_error is None:
        return response.get("parsed")
    candidate = None
    calls = getattr(response.get("raw"), "tool_calls", None) or []
    first_call = calls[0] if calls else None
    if (isinstance(first_call, dict)
            and first_call.get("name") == getattr(schema, "__name__", None)
            and isinstance(first_call.get("args"), dict)):
        candidate = first_call["args"]
    error = SchemaContractValidationError(str(parsing_error))
    validation_error = parsing_error if isinstance(parsing_error, ValidationError) else getattr(
        parsing_error, "__cause__", None)
    if isinstance(validation_error, ValidationError):
        error.validation_error = validation_error
    if candidate is not None:
        error.repair_candidate = candidate
    raise error from parsing_error


def _run_bounded_pharmacy_fact_checks_completion(
        model, system_prompt, agent_name, schema, patient_input, incomplete_result, *,
        validate_result=True):
    assessment = incomplete_result.get("pharmacy_assessment") or {}
    context = json.dumps({
        "patient_record": patient_input,
        "incomplete_fact_checks": assessment.get("fact_checks") or [],
        "medication_reconciliation": assessment.get("medication_reconciliation") or [],
        "completion_contract": (
            "Return only fact_checks for current_medications, neutrophils, platelets, "
            "renal_function, hepatic_function, prior_toxicity and patient_preferences, exactly "
            "once each. Ground every present value in the supplied patient record; use missing, "
            "needs_recent_value, conflicting or uncertain rather than inventing values. Preserve "
            "valid existing assessments, but correct incomplete coverage. Do not return or alter "
            "any other pharmacy object, citation, treatment option or evidence claim."
        ),
    }, ensure_ascii=False)
    completed = _invoke_structured_output_preserving_candidate(
        model, PharmacyFactChecksCompletion, [
            SystemMessage(content=system_prompt),
            HumanMessage(content=(
                "Complete only the seven required pharmacy fact checks from the original patient "
                "record. Do not call tools or reconstruct the full pharmacy Output.\n\n" + context)),
        ], node_label=f"{agent_name}:fact_checks_completion")
    if completed is None:
        raise SchemaContractValidationError(
            "Bounded pharmacy fact_checks completion returned no structured Output")
    rows = completed.model_dump() if hasattr(completed, "model_dump") else dict(completed)
    candidate = deepcopy(incomplete_result)
    candidate["pharmacy_assessment"]["fact_checks"] = rows["fact_checks"]
    if not validate_result:
        return candidate
    try:
        return validate_specialist_output(candidate, schema)
    except SchemaContractValidationError as exc:
        exc.repair_candidate = candidate
        raise


def _run_bounded_pharmacy_option_reviews_completion(
        model, system_prompt, agent_name, patient_input, incomplete_result, source_options):
    expected_ids = [row.get("option_id") for row in source_options or []
                    if isinstance(row, dict) and isinstance(row.get("option_id"), str)]
    if not expected_ids or len(expected_ids) != len(set(expected_ids)):
        raise SchemaContractValidationError(
            "Pharmacy option completion requires unique execution-owned source option IDs")
    assessment = incomplete_result.get("pharmacy_assessment") or {}
    context = json.dumps({
        "patient_record": patient_input,
        "source_options": source_options,
        "incomplete_option_reviews": assessment.get("option_reviews") or [],
        "completion_contract": (
            "Review every supplied source option exactly once, preserving its exact option_id as "
            "source_option_id. Return only option_reviews with status, assessment, limitations "
            "and existing evidence_ids supported by the current candidate; do not invent citations "
            "or change any other clinical object. Use unresolved or conditional when evidence or "
            "patient prerequisites are incomplete."
        ),
    }, ensure_ascii=False)
    completed = _invoke_structured_output_preserving_candidate(
        model, PharmacyOptionReviewsCompletion, [
            SystemMessage(content=system_prompt),
            HumanMessage(content=(
                "Complete only the pharmacy review of the actual upstream source options. Do not "
                "call tools or reconstruct the full pharmacy Output.\n\n" + context)),
        ], node_label=f"{agent_name}:option_reviews_completion")
    if completed is None:
        raise SchemaContractValidationError(
            "Bounded pharmacy option_reviews completion returned no structured Output")
    rows = completed.model_dump() if hasattr(completed, "model_dump") else dict(completed)
    reviews = rows["option_reviews"]
    actual_ids = [row.get("source_option_id") for row in reviews]
    if len(actual_ids) != len(expected_ids) or set(actual_ids) != set(expected_ids):
        raise SchemaContractValidationError(
            "Pharmacy option_reviews completion did not preserve every execution-owned option ID")
    candidate = deepcopy(incomplete_result)
    candidate["pharmacy_assessment"]["option_reviews"] = reviews
    return candidate


def _run_bounded_pharmacy_support_matrix_completion(
        model, system_prompt, agent_name, patient_input, incomplete_result, source_options):
    expected_ids = [row.get("option_id") for row in source_options or []
                    if isinstance(row, dict) and isinstance(row.get("option_id"), str)]
    if not expected_ids or len(expected_ids) != len(set(expected_ids)):
        raise SchemaContractValidationError(
            "Pharmacy support-matrix completion requires unique execution-owned source option IDs")
    assessment = incomplete_result.get("pharmacy_assessment") or {}
    citations = [{
        key: citation.get(key)
        for key in ("claim_id", "claim", "source_core_summary", "evidence_level")
        if citation.get(key) is not None
    } for citation in incomplete_result.get("pharmacy_citations") or []
        if isinstance(citation, dict)]
    context = json.dumps({
        "patient_record": patient_input,
        "source_options": source_options,
        "incomplete_evidence_support_matrix": assessment.get("evidence_support_matrix") or [],
        "available_citations": citations,
        "completion_contract": (
            "Cover every supplied source option across evidence_support_matrix rows, using only "
            "exact supplied option_id values. Return only evidence_support_matrix. Use only "
            "claim_id values from available_citations as evidence_ids; do not create citations or "
            "change any other clinical object. Mark unsupported or uncertain support explicitly and "
            "state the limitation and next step rather than inventing evidence."
        ),
    }, ensure_ascii=False)
    completed = _invoke_structured_output_preserving_candidate(
        model, PharmacyEvidenceSupportMatrixCompletion, [
            SystemMessage(content=system_prompt),
            HumanMessage(content=(
                "Complete only the pharmacy evidence support matrix for the actual upstream source "
                "options. Do not call tools or reconstruct the full pharmacy Output.\n\n" + context)),
        ], node_label=f"{agent_name}:support_matrix_completion")
    if completed is None:
        raise SchemaContractValidationError(
            "Bounded pharmacy evidence_support_matrix completion returned no structured Output")
    rows = completed.model_dump() if hasattr(completed, "model_dump") else dict(completed)
    matrix = rows["evidence_support_matrix"]
    covered = {option_id for row in matrix for option_id in row["option_ids"]}
    if covered != set(expected_ids):
        raise SchemaContractValidationError(
            "Pharmacy evidence_support_matrix completion did not cover exactly the execution-owned option IDs")
    candidate = deepcopy(incomplete_result)
    candidate["pharmacy_assessment"]["evidence_support_matrix"] = matrix
    return candidate


def _run_bounded_pharmacy_targeted_completion(
        model, system_prompt, agent_name, schema, patient_input, state, incomplete_result, reason):
    if str(reason or "").startswith("Pharmacy fact_checks require"):
        return _run_bounded_pharmacy_fact_checks_completion(
            model, system_prompt, agent_name, schema,
            patient_input, incomplete_result, validate_result=False)
    if str(reason or "").startswith((
            "Pharmacy option_reviews require", "Pharmacy option identities require",
            "Pharmacy option references require")):
        if not state.get("review_source_options"):
            return None
        return _run_bounded_pharmacy_option_reviews_completion(
            model, system_prompt, agent_name, patient_input, incomplete_result,
            state.get("review_source_options"))
    if str(reason or "").startswith("Pharmacy evidence_support_matrix require"):
        if not state.get("review_source_options"):
            return None
        return _run_bounded_pharmacy_support_matrix_completion(
            model, system_prompt, agent_name, patient_input, incomplete_result,
            state.get("review_source_options"))
    return None


def _complete_targeted_pharmacy_fields(
        model, system_prompt, agent_name, schema, patient_input, state, incomplete_result):
    candidate = incomplete_result
    source_options = state.get("review_source_options")
    for _ in range(3):
        reason = clinical_completion_required(candidate, schema, source_options)
        if reason is None:
            return candidate
        try:
            updated = _run_bounded_pharmacy_targeted_completion(
                model, system_prompt, agent_name, schema, patient_input, state, candidate, reason)
        except Exception as exc:
            if not isinstance(getattr(exc, "repair_candidate", None), dict):
                exc.repair_candidate = candidate
            raise
        if updated is None:
            return None
        candidate = updated
    if clinical_completion_required(candidate, schema, source_options) is None:
        return candidate
    return None


def _validate_pharmacy_bounded_evidence(output, workset):
    if not isinstance(output, dict) or not isinstance(workset, dict):
        return
    read_handles = {
        read["evidence_handle"] for source in workset.get("sources") or []
        if isinstance(source, dict) for read in source.get("reads") or []
        if isinstance(read, dict) and read.get("evidence_handle")
    }
    assessment = output.get("pharmacy_assessment")
    if not read_handles or not isinstance(assessment, dict):
        return
    matrix_rows = [row for row in assessment.get("evidence_support_matrix") or []
                   if isinstance(row, dict)]
    supported = any(row.get("support") in {"direct", "partial"} for row in matrix_rows)
    matrix_linked = any(row.get("evidence_ids") for row in matrix_rows)
    if supported and not matrix_linked:
        raise SchemaContractValidationError(
            "Pharmacy completion marked evidence direct/partial without linking any actual read claim")
    linked_ids = {
        claim_id for field, key in (
            ("option_reviews", "evidence_ids"),
            ("evidence_support_matrix", "evidence_ids"),
            ("eligibility_and_safety", "rule_evidence_ids"),
            ("monitoring_and_reassessment", "evidence_ids"),
            ("findings", "evidence_ids"),
        ) for row in assessment.get(field) or [] if isinstance(row, dict)
        for claim_id in row.get(key) or [] if isinstance(claim_id, str) and claim_id
    }
    if linked_ids:
        return
    partial_read_accounted = any(
        isinstance(row, dict) and row.get("status") == "partial_content"
        and read_handles.intersection(row.get("receipt_ids") or [])
        for row in assessment.get("evidence_obligations") or [])
    if not partial_read_accounted:
        raise SchemaContractValidationError(
            "Pharmacy completion used no actual read claims; link a supported claim or account "
            "for the read as partial_content with its exact evidence_handle in receipt_ids")


_PHARMACY_SUBMISSION_IDENTITY_CONTRACT = (
    "For each evidence obligation, use only option_ids whose current components actually "
    "contain the stated drug_or_regimen, and copy that component's exact drug_name. Never "
    "guess an option mapping. If the drug belongs only to prior patient exposure, withdraw "
    "the inapplicable source-option obligation with a reason, remaining limitation and next "
    "step instead of assigning it to an unrelated option. Every patient_observation "
    "source_core_summary must be one clinically informative continuous verbatim substring "
    "of patient_record: no labels, explanations, ellipses or joined passages."
)


def _compact_pharmacy_source_options(state):
    return [{
        "option_id": option.get("option_id"),
        "components": [{
            key: component.get(key)
            for key in ("drug_name", "route", "component_kind")
            if component.get(key) is not None
        } for component in option.get("components") or []],
    } for option in state.get("review_source_options") or []]


def _run_bounded_clinical_structured_completion(
        model, system_prompt, agent_name, schema, patient_input, state, all_messages,
        prior_msgs, effective_revision, revision_reason, revision_context,
        incomplete_result, execution_stop):
    completion_reason = clinical_completion_required(
        incomplete_result, schema,
        state.get("review_source_options") if agent_name == PHARMACY_AGENT else None)
    stable_contract_completion = getattr(schema, "__name__", "") == "StablePharmacyRevisionOutput"
    if (agent_name == PHARMACY_AGENT and isinstance(incomplete_result, dict)
            and isinstance(incomplete_result.get("pharmacy_assessment"), dict)):
        candidate = _complete_targeted_pharmacy_fields(
            model, system_prompt, agent_name, schema, patient_input, state, incomplete_result)
        if candidate is not None:
            try:
                if not stable_contract_completion:
                    _validate_pharmacy_bounded_evidence(candidate, build_evidence_workset(all_messages))
                return validate_specialist_output(candidate, schema)
            except SchemaContractValidationError as exc:
                exc.repair_candidate = candidate
                raise
    prior_output = (state.get("prior_output") or {}) if state.get("is_revision") else {}
    stable_prior_context = (
        stable_revision_prior_context(prior_output, state.get("revision_tasks"))
        if stable_contract_completion and prior_output else ""
    )
    prior_output_projected = bool(
        prior_output and not stable_contract_completion
        and current_context().get("evidence_handoff_version"))
    if stable_prior_context:
        # Direct completion cannot execute read_request. Give it the same exact,
        # task-authorized prior objects as the stable revision instead of a
        # truncated downstream preview.
        prior_output = json.loads(stable_prior_context)
    elif stable_contract_completion:
        prior_output = {}
    elif prior_output_projected:
        # Preserve every clinical field while replacing replay payloads and long
        # source text with their executable read projections. Omitting the whole
        # prior Output forces a targeted repair to reconstruct unrelated fields.
        prior_output = project_stage1_output_for_downstream(prior_output)
    preserve_prior_output = bool(prior_output and (
        prior_output_projected or stable_prior_context))
    completion_schema = schema
    if stable_contract_completion:
        completion_schema = pharmacy_recovery_output_schema(
            state.get("revision_tasks"), state.get("prior_output") or {})
    checkpoint = _bounded_completion_checkpoint(
        all_messages,
        recent_messages=(all_messages[len(prior_msgs):] if effective_revision else None),
    )
    context = _serialize_bounded_completion({
        "patient_record": patient_input,
        "derived_clinical_context": state.get("clinical_context", ""),
        "revision_request": revision_reason if state.get("is_revision") else "",
        "targeted_additional_context": revision_context if state.get("is_revision") else "",
        "current_source_options": (
            _compact_pharmacy_source_options(state) if agent_name == PHARMACY_AGENT else []),
        "pharmacy_submission_identity_contract": (
            _PHARMACY_SUBMISSION_IDENTITY_CONTRACT
            if agent_name == PHARMACY_AGENT else ""),
        "revision_request_semantics": (
            "If any repair task in revision_request carries "
            "prior_clinical_review, that is the independent reviewer's verdict "
            "on the prior submission; its rationale names what still failed. "
            "Fix exactly those points, or preserve the disclosed limitation "
            "when the verdict is blocked. Preserve every unaffected clinical "
            "field and option/component row from the prior Output. Do not invent "
            "new not_attempted obligations merely to explain a limitation.") if state.get("is_revision") else "",
        "prior_output_requiring_correction": prior_output,
        "prior_output_projection_semantics": (
            "The prior Output is an exact task-scoped projection. Omitted objects "
            "remain preserved by Python. This direct completion cannot execute "
            "read_request or claim new reads; do not infer unavailable evidence."
            if stable_prior_context else
            "Long source summaries in the prior Output are previews of already "
            "executed receipts. Unchanged citations may reuse those receipts, but "
            "this direct completion cannot execute read_request or claim new reads. "
            "Do not infer omitted text; disclose limits on any new conclusion."
        ) if preserve_prior_output else "",
        "execution_limit": (
            "The agent exhausted its bounded execution without a valid Output. "
            "Do not claim unexecuted evidence retrieval. "
            + (json.dumps(execution_stop, ensure_ascii=False) if execution_stop else "")),
        "incomplete_agent_result": incomplete_result,
        "required_clinical_completion": completion_reason or "",
        "clinical_submission_limit": (
            "The rejected StablePharmacyRevisionOutput either only narrated intended changes in "
            "revision_note or violated a deterministic submission contract. For this recovery only, "
            "return a COMPLETE OncologyPharmacyOutput-shaped "
            "recovery envelope, overriding the earlier StablePatch shape instruction. Include every "
            "task-authorized assessment field; unrelated assessment fields may be omitted because Python "
            "will project only the task-authorized fields into the StablePatch and preserve every other prior object. "
            "The recovery schema has no reasoning field: do not narrate intended edits instead of "
            "submitting the corresponding structured objects. Link every useful new pharmacy_citations "
            "claim_id from evidence_ids or rule_evidence_ids in a submitted authorized field; omit unused "
            "claims because Python discards them. Use the executed evidence to complete actual clinical fields; if evidence is "
            "insufficient, disclose the clinical limitation and next step. Submitted support rows "
            "contain only their schema-visible clinical fields. Every retained or revised "
            "evidence_obligation row must copy its exact prior obligation_id; a genuinely new row in "
            "an authorized full-list replacement uses NEW. Python derives component names, execution "
            "statuses, sections and receipt_ids from actual "
            "execution receipts, including failed or policy-blocked attempts. Do not infer a claim "
            "withdrawal from omission: for an explicit task-authorized withdrawal, populate "
            "withdraw_claim_ids and withdrawal_disclosure with the unsupported wording, remaining "
            "limitation and next step."
            if stable_contract_completion else (
                "The executed_evidence_workset and recent_checkpoint_messages are the actual "
                "retrieval record. A non-empty sources list proves those sections were read; "
                "do not describe them as unavailable citations or claim that labels were not read. "
                "For every externally grounded rule you use, create a pharmacy_citations row with "
                "a ph_ claim_id, the exact successful evidence_handle, and a source_core_summary "
                "limited to the supplied preview or read text. Link those claim_ids in "
                "option_reviews.evidence_ids, evidence_support_matrix.evidence_ids, and "
                "eligibility_and_safety.rule_evidence_ids. If no supplied window supports a "
                "citable rule, keep the row unsupported/uncertain and add a partial_content "
                "evidence_obligations row carrying an actual read evidence_handle in receipt_ids; "
                "do not invent support or describe that read as not_attempted."
            ) if agent_name == PHARMACY_AGENT else ""),
        **checkpoint,
    }, preserve_prior_output=preserve_prior_output)
    if prior_output:
        projected_prior = json.loads(context).get("prior_output_requiring_correction") or {}
        if projected_prior.get("omitted_for_bounded_completion"):
            raise SchemaContractValidationError(
                "Targeted revision cannot omit the prior clinical Output; "
                "no model completion was attempted")
    fallback = _invoke_structured_output_preserving_candidate(
        model, completion_schema, [
            SystemMessage(content=system_prompt),
            HumanMessage(content=(
                "Complete the requested specialist structured Output now. "
                "Use only facts and evidence present below; explicitly disclose missing evidence. "
                "The required_clinical_completion and clinical_submission_limit fields are binding: "
                "submit actual clinical fields, not a narrative about intended changes. "
                "Do not call tools or reconstruct conversation-history artifacts.\n\n" + context)),
        ], node_label=f"{agent_name}:structured_completion",
        stream_mode="disabled" if stable_contract_completion else "required")
    if fallback is None:
        raise SchemaContractValidationError(
            "Bounded structured completion returned no structured Output")
    output = fallback.model_dump() if hasattr(fallback, "model_dump") else dict(fallback)
    if (agent_name == PHARMACY_AGENT and isinstance(output, dict)
            and isinstance(output.get("pharmacy_assessment"), dict)):
        completed = _complete_targeted_pharmacy_fields(
            model, system_prompt, agent_name, schema, patient_input, state, output)
        if completed is not None:
            output = completed
    try:
        if agent_name == PHARMACY_AGENT and not stable_contract_completion:
            _validate_pharmacy_bounded_evidence(output, checkpoint.get("executed_evidence_workset"))
        validated = validate_specialist_output(output, completion_schema)
        if (agent_name == PHARMACY_AGENT and clinical_completion_required(
                validated, completion_schema, state.get("review_source_options")) is not None):
            raise SchemaContractValidationError(
                "Pharmacy clinical completion left required fields or source-option coverage unresolved")
        if stable_contract_completion:
            _reject_unresolved_stable_obligation_identities(validated, state)
            projected = _project_stable_full_output(validated, state)
            return validate_specialist_output(projected, schema)
        return validated
    except SchemaContractValidationError as exc:
        exc.repair_candidate = output
        raise


def _stable_recovery_has_unresolved_authorized_obligations(candidate, state):
    if not isinstance(candidate, dict) or not isinstance(
            candidate.get("pharmacy_assessment"), dict):
        return False
    prior_output = state.get("prior_output") or {}
    allowed = revision_scope(
        state.get("revision_tasks"), prior_output).get("evidence_obligations")
    if allowed is None:
        return False
    rows = candidate["pharmacy_assessment"].get("evidence_obligations")
    if not isinstance(rows, list) or (allowed != "*" and not rows):
        return True
    prior = (prior_output.get("pharmacy_assessment") or {}).get(
        "evidence_obligations") or []
    prior_ids = {
        row.get("obligation_id") for row in prior if isinstance(row, dict)
    }
    seen = set()
    for row in rows:
        identity = row.get("obligation_id") if isinstance(row, dict) else None
        if identity == "NEW":
            if allowed != "*":
                return True
            continue
        if identity == "P" and allowed != "*":
            continue
        if (not isinstance(identity, str) or not identity.strip()
                or identity != identity.strip() or identity in seen
                or identity not in prior_ids
                or (allowed != "*" and identity not in allowed)):
            return True
        seen.add(identity)
    try:
        restore_stable_revision_obligation_identities(
            {"evidence_obligations": rows}, prior_output, state.get("revision_tasks"))
    except StablePharmacyIdentityError:
        return True
    return False


def _reject_unresolved_stable_obligation_identities(candidate, state):
    if not _stable_recovery_has_unresolved_authorized_obligations(candidate, state):
        return
    error = SchemaContractValidationError(
        "Unresolved authorized pharmacy evidence obligation identities")
    error.stable_obligation_identity_error = True
    error.repair_candidate = candidate
    raise error


def _project_stable_full_output(candidate, state):
    prior_output = state.get("prior_output") or {}
    tasks = state.get("revision_tasks")
    allowed = revision_scope(tasks, prior_output).get("evidence_obligations")
    if allowed is None or allowed == "*":
        return project_full_pharmacy_revision(candidate, prior_output, tasks)
    projected_input = deepcopy(candidate)
    assessment = projected_input["pharmacy_assessment"]
    restored = restore_stable_revision_obligation_identities(
        {"evidence_obligations": assessment.get("evidence_obligations")}, prior_output, tasks)
    assessment["evidence_obligations"] = restored["evidence_obligations"]
    return project_full_pharmacy_revision(projected_input, prior_output, tasks)


def _run_bounded_stable_contract_repair(model, system_prompt, agent_name, state,
                                        rejected_patch, contract_error):
    source_options = _compact_pharmacy_source_options(state)
    prior_obligation_ids = [
        row.get("obligation_id")
        for row in (state.get("prior_output") or {}).get(
            "pharmacy_assessment", {}).get("evidence_obligations") or []
    ]
    context = json.dumps({
        "rejected_stable_patch": rejected_patch,
        "original_obligation_ids": prior_obligation_ids,
        "authorized_obligation_ids": sorted(revision_scope(
            state.get("revision_tasks"), state.get("prior_output") or {}).get(
                "evidence_obligations") or []),
        "current_source_options": source_options,
        "exact_contract_error": str(contract_error),
        "repair_contract": (
            "Correct only the deterministic contract error. Copy the exact original obligation_id onto "
            "each retained or revised row, including when its drug, purpose, options or wording changes. "
            "Use NEW only for a genuinely new row in an authorized full-list replacement; an ID-scoped "
            "upsert cannot create one. Never infer, exchange, omit or duplicate an existing identity. "
            "Use each selected source component's exact drug_name for drug_or_regimen. Return one "
            "explicitly identified clinical row for each retained original obligation and omit duplicate rows. "
            "Return all task-authorized clinical fields in the "
            "complete recovery schema; Python will project them back to the StablePatch. Do not add "
            "evidence, claims, obligations, tools, retrieval or clinical authority. Preserve "
            "disclosed limitations."
        ),
    }, ensure_ascii=False)
    schema = pharmacy_recovery_output_schema(
        state.get("revision_tasks"), state.get("prior_output") or {})
    recovered = _invoke_structured_output_preserving_candidate(
        model, schema,
        [SystemMessage(content=system_prompt),
         HumanMessage(content=(
             "Repair this stable pharmacy submission's deterministic identity or hydration contract "
             "now. Use only the rejected patch and source identities below. Do not call tools or "
             "retrieve evidence.\n\n" + context))],
        node_label=f"{agent_name}:stable_contract_repair",
        max_attempts=0, transport_retry=False, stream_mode="disabled")
    if recovered is None:
        raise SchemaContractValidationError("Stable contract repair returned no structured Output")
    output = recovered.model_dump() if hasattr(recovered, "model_dump") else dict(recovered)
    validated = validate_specialist_output(output, schema)
    _reject_unresolved_stable_obligation_identities(validated, state)
    projected = _project_stable_full_output(validated, state)
    return validate_specialist_output(projected, StablePharmacyRevisionOutput)


def _full_output_hydration_repair_ids(contract_error):
    patterns = (
        r"obligation_has_no_selected_source_component:([^;\s]+)",
        r"obligation_component_belongs_to_unselected_option:([^;\s]+)",
        r"incomplete_combination_in_selected_options:([^;\s]+)",
        r"unknown_source_option:evidence_obligations\.([^:\s;]+):[^;\s]+",
    )
    identities = []
    for part in str(contract_error).split(";"):
        if re.fullmatch(r"obligation_not_attempted:[^;\s]+", part):
            continue
        match = next((matched for pattern in patterns
                      if (matched := re.fullmatch(pattern, part)) is not None), None)
        if match is None:
            return []
        identities.append(match.group(1))
    return list(dict.fromkeys(identities))


def _run_bounded_full_output_contract_repair(
        model, system_prompt, agent_name, state, patient_input,
        rejected_output, contract_error, patient_fact_findings):
    obligation_ids = _full_output_hydration_repair_ids(contract_error)
    if not obligation_ids:
        raise SchemaContractValidationError(
            "Full Output hydration error is not eligible for targeted contract repair")
    is_revision = bool(state.get("is_revision"))
    scope = revision_scope(
        state.get("revision_tasks"), state.get("prior_output") or {}) if is_revision else {}
    if is_revision:
        allowed_obligations = scope.get("evidence_obligations")
        if (allowed_obligations != "*"
                and not set(obligation_ids).issubset(set(allowed_obligations or ()))):
            raise SchemaContractValidationError(
                "Full Output repair obligation is outside the authorized revision scope")
    assessment = rejected_output.get("pharmacy_assessment") or {}
    obligations = assessment.get("evidence_obligations") or []
    obligation_index = {
        row.get("obligation_id"): row for row in obligations
        if isinstance(row, dict) and row.get("obligation_id")
    }
    if len(obligation_index) != len(obligations) or any(
            identity not in obligation_index for identity in obligation_ids):
        raise SchemaContractValidationError(
            "Full Output repair requires unique existing obligation identities")
    claim_index = {
        row.get("claim_id"): row for row in rejected_output.get("pharmacy_citations") or []
        if isinstance(row, dict) and row.get("claim_id")
    }
    quote_ids = list(dict.fromkeys(
        finding["location"].removeprefix("pharmacy_citations.")
        for finding in patient_fact_findings
        if finding.get("kind") == "patient_fact"
        and finding.get("location", "").startswith("pharmacy_citations.")
        and finding["location"].removeprefix("pharmacy_citations.") in claim_index
    ))
    if is_revision:
        allowed_claims = scope.get("pharmacy_citations")
        if (allowed_claims != "*"
                and not set(quote_ids).issubset(set(allowed_claims or ()))):
            raise SchemaContractValidationError(
                "Full Output repair patient quote is outside the authorized revision scope")
    context = json.dumps({
        "patient_record": patient_input,
        "rejected_obligations": [deepcopy(obligation_index[identity])
                                 for identity in obligation_ids],
        "rejected_patient_facts": [{
            "claim_id": identity,
            "claim": claim_index[identity].get("claim"),
            "source_core_summary": claim_index[identity].get("source_core_summary"),
        } for identity in quote_ids],
        "current_source_options": _compact_pharmacy_source_options(state),
        "exact_contract_error": str(contract_error),
        "patient_fact_findings": patient_fact_findings,
        "repair_contract": (
            "Return only the listed existing obligation corrections, explicit withdrawals, and "
            "patient quote corrections. For each retained obligation, copy its exact obligation_id "
            "and select only options containing its existing drug_or_regimen. Python preserves the "
            "drug text and all other clinical fields; do not rewrite a drug or alias in this repair. "
            "If no current source option contains that drug, withdraw "
            "that obligation ID and provide withdrawal_disclosure with its reason, remaining "
            "limitation and next step. "
            "Never exchange identities or invent a component mapping. For each listed patient fact, "
            "copy one clinically informative continuous verbatim substring from patient_record into "
            "source_core_summary; no labels, explanations, ellipses or joined passages. Do not add "
            "or change claims, evidence handles, receipts, retrieval, tasks or unrelated clinical text."
        ),
    }, ensure_ascii=False)
    recovered = _invoke_structured_output_preserving_candidate(
        model, PharmacyHydrationRepairOutput,
        [SystemMessage(content=system_prompt),
         HumanMessage(content=(
             "Repair only this full pharmacy Output's deterministic source-component and patient-quote "
             "contract errors. Do not call tools or retrieve evidence.\n\n" + context))],
        node_label=f"{agent_name}:full_output_contract_repair",
        max_attempts=0, transport_retry=False, stream_mode="disabled")
    if recovered is None:
        raise SchemaContractValidationError(
            "Full Output contract repair returned no structured Output")
    repair = validate_specialist_output(
        recovered.model_dump() if hasattr(recovered, "model_dump") else dict(recovered),
        PharmacyHydrationRepairOutput)
    updates = repair["evidence_obligations"]
    withdrawals = repair["withdraw_obligation_ids"]
    update_ids = [row["obligation_id"] for row in updates]
    if (len(update_ids) != len(set(update_ids))
            or len(withdrawals) != len(set(withdrawals))
            or set(update_ids) & set(withdrawals)
            or set(update_ids) | set(withdrawals) != set(obligation_ids)):
        raise SchemaContractValidationError(
            "Full Output repair must resolve each rejected obligation exactly once")
    quote_updates = repair["patient_fact_quotes"]
    quote_update_ids = [row["claim_id"] for row in quote_updates]
    if (len(quote_update_ids) != len(set(quote_update_ids))
            or set(quote_update_ids) != set(quote_ids)):
        raise SchemaContractValidationError(
            "Full Output repair must resolve each rejected patient quote exactly once")
    if withdrawals:
        if (not isinstance(repair.get("withdrawal_disclosure"), str)
                or not repair["withdrawal_disclosure"].strip()):
            raise SchemaContractValidationError(
                "Full Output obligation withdrawal requires disclosure")
        if is_revision and (scope.get("evidence_obligations") != "*"
                            or scope.get("limitations") != "*"):
            raise SchemaContractValidationError(
                "Full Output obligation withdrawal requires output-wide obligation and limitation scope")
    elif repair.get("withdrawal_disclosure") is not None:
        raise SchemaContractValidationError(
            "Full Output repair cannot add an unrelated withdrawal disclosure")

    corrected = deepcopy(rejected_output)
    corrected_assessment = corrected["pharmacy_assessment"]
    corrected_obligations = corrected_assessment["evidence_obligations"]
    by_id = {row["obligation_id"]: row for row in updates}
    withdrawn = set(withdrawals)
    retained = []
    for row in corrected_obligations:
        identity = row.get("obligation_id")
        if identity in withdrawn:
            continue
        if identity in by_id:
            row["option_ids"] = deepcopy(by_id[identity]["option_ids"])
        retained.append(row)
    corrected_assessment["evidence_obligations"] = retained
    if withdrawals:
        original_limitations = corrected_assessment.get("limitations") or ""
        corrected_assessment["limitations"] = (
            original_limitations + "\n" if original_limitations else ""
        ) + repair["withdrawal_disclosure"]
        for identity in withdrawals:
            disclosure = require_complete_withdrawal_disclosure(
                corrected, identity, require_explicit_next_step=True)
            if not disclosure["complete"]:
                raise SchemaContractValidationError(
                    "Full Output obligation withdrawal disclosure is incomplete: " + identity)
    quotes = {row["claim_id"]: row["source_core_summary"] for row in quote_updates}
    for claim in corrected.get("pharmacy_citations") or []:
        if claim.get("claim_id") in quotes:
            claim["source_core_summary"] = quotes[claim["claim_id"]]
    return corrected


def _stable_pharmacy_agent(state) -> bool:
    context = state.get("run_contract_context") or {}
    return (state.get("agent_name") == PHARMACY_AGENT
            and bool(context.get("pharmacy_review_v1"))
            and context.get("pharmacy_execution_mode") == PHARMACY_STABLE_EXECUTION)


def _valid_stable_pharmacy_prior_output(prior_output, revision_tasks=None) -> bool:
    try:
        _, requires_hydration = validate_stable_pharmacy_prior_output(prior_output)
    except (TypeError, ValueError):
        return False
    return (not requires_hydration
            or revision_scope(revision_tasks, prior_output).get("evidence_obligations") == "*")


def _stable_pharmacy_bounded_revision(state) -> bool:
    return (_stable_pharmacy_agent(state) and bool(state.get("is_revision"))
            and _valid_stable_pharmacy_prior_output(
                state.get("prior_output"), state.get("revision_tasks")))


def _pharmacy_submission_rule(state, prior_output, revision_tasks=None) -> str:
    tasks = revision_tasks
    if tasks is None:
        tasks = state.get("revision_tasks")
    if tasks is None:
        tasks = open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT)
    if (_stable_pharmacy_execution(state)
            and _valid_stable_pharmacy_prior_output(prior_output, tasks)):
        return ("Submit StablePharmacyRevisionOutput with only task-authorized updates; "
                "Python preserves all omitted clinical fields and objects. Do not reconstruct "
                "the complete prior Output.")
    return ("Submit the COMPLETE OncologyPharmacyOutput, retaining all required fact_checks, "
            "every option_review and every evidence_support_matrix option/component.")


@with_run_evidence
def call_specialist(state: AgentCallState, config: RunnableConfig = None):
    """SubGraph Wrapper — invokes a real DeepAgent with bounded structured recovery.

    Returns an enriched sa_record into MDTState.sa_outputs containing:
      - output: the structured JSON report from the SA, or a typed execution error
      - path: deepagent or a bounded completion/schema-repair combination
      - extraction_method: structured/tool confirmation, direct completion, or error
      - tool_calls_made: ordered list of intermediate tool invocations (not the final Output call)
      - internal_message_count: number of messages in the deepagents conversation
      - token_usage: prompt/completion token counts from the last LLM response
    """
    agent_name = state["agent_name"]
    patient_input = state.get("patient_input", "")
    is_revision = bool(state.get("is_revision"))
    revision_reason = state.get("revision_reason", "") or ""
    revision_context = state.get("revision_context", "") or ""
    mode_label = "revising" if is_revision else "reasoning"
    print(f"  🧑‍⚕️ [Specialist] {agent_name} is {mode_label}...")

    run_dir = (config or {}).get("configurable", {}).get("trace_run_dir")
    run_id = (config or {}).get("configurable", {}).get("thread_id", "unknown")
    receipt_store = None
    if current_context().get("pharmacy_review_v1") or agent_name in {
            "imaging-specialist", "primary-oncology-specialist",
            "neurosurgery-specialist", "radiation-oncology-specialist",
            "molecular-pathology-specialist"}:
        receipt_store = ReceiptStore(
            current_context(), f"{run_id}/{agent_name}", state.get("evidence_receipts", []),
            db_path=persistent_receipt_db_path(run_dir, run_id, patient_input),
        )
        current_context()["_receipt_store"] = receipt_store
    sa_checkpointer = None
    agent_instance = None
    if run_dir and _DEEPAGENTS_AVAILABLE:
        try:
            from core.trace_recorder import get_sa_checkpointer
            sa_checkpointer = get_sa_checkpointer(agent_name, run_dir)
        except Exception as e:
            print(f"  ⚠️ SA checkpointer init failed: {e}")

    final_output = None
    stable_revision_metadata = None
    path_taken = "none"
    extraction_method = "none"
    tool_calls_made: list = []
    internal_message_count = 0
    token_usage: dict = {}
    response_model_ids: list[str] = []
    error_type: str | None = None
    error_message: str | None = None
    schema_recovery_available = None
    rate_limit_retries = 0
    execution_stop = None
    candidate_findings = []

    # ── Path A: Real DeepAgent invocation ────────────────────────────────
    # Tracks whether the SA's checkpoint thread has already received any
    # events from a prior attempt in THIS call_specialist invocation. If a
    # rate-limit hits partway through, the second attempt must resume from
    # the checkpoint (input=None) instead of re-injecting the HumanMessage.
    _thread_has_progressed = False
    revision_input_sent = None
    prior_output_ids = None
    direct_recovery_attempted = False
    direct_schema_recovery = False
    direct_recovery_error = None
    direct_recovery_messages = None
    direct_recovery_schema = None
    direct_recovery_kind = None
    stable_contract_recovery_attempted = False
    schema_repair_diagnostic = None
    response_schema = None
    execution_counter = {"model_calls": 0}
    if _DEEPAGENTS_AVAILABLE and create_deep_agent is not None:
        for attempt in range(SA_RATE_LIMIT_RETRIES + 1):
            try:
                sa_config = {**get_sa_config(agent_name, resolve_model=True)}
                if _stable_pharmacy_bounded_revision(state):
                    sa_config["response_format"] = make_tool_strategy(
                        stable_pharmacy_revision_schema(
                            state.get("revision_tasks"), state.get("prior_output")))
                    sa_config["system_prompt"] += stable_revision_prompt(
                        state.get("revision_tasks"), state.get("prior_output"))
                elif _stable_pharmacy_agent(state):
                    from schemas.v6_expert_schemas import pharmacy_output_draft_schema
                    sa_config["response_format"] = make_tool_strategy(
                        pharmacy_output_draft_schema())
                configure_clinical_model_profile(sa_config["model"])
                agent_kwargs = {k: v for k, v in sa_config.items() if k in _DEEPAGENTS_PARAMS}
                tool_functions = {
                    getattr(tool, "name", getattr(tool, "__name__", "")): getattr(tool, "func", tool)
                    for tool in agent_kwargs.get("tools", [])
                }
                if sa_checkpointer is not None:
                    agent_kwargs["checkpointer"] = sa_checkpointer
                response_schema = getattr(sa_config.get("response_format"), "schema", None)
                shared_guard = SpecialistExecutionGuardMiddleware(
                    getattr(response_schema, "__name__", None),
                    max_model_calls=SA_MAX_STEPS, counter=execution_counter)
                agent_kwargs["middleware"] = [shared_guard, *agent_kwargs.get("middleware", [])]
                if _stable_pharmacy_bounded_revision(state):
                    agent_kwargs["middleware"].append(SpecialistToolVisibilityMiddleware(
                        agent_name, exclude_tools={"read_file"}))

                from deepagents.backends import StateBackend
                agent_kwargs["backend"] = agent_kwargs.get("backend") or StateBackend()
                agent_instance = create_deep_agent(**agent_kwargs)
                # Use stable, unique thread_id per SA during the entire run to allow context resume in revisions
                sa_thread_config = {
                    "configurable": {"thread_id": f"{run_id}/{agent_name}"},
                    "metadata": {"agent_name": agent_name},
                }

                # Read an already-progressed SA thread: a revision needs its
                # clinical context, while an interrupted initial execution must
                # not receive a duplicate patient prompt. Only the fresh-Output
                # boundary below distinguishes these cases during extraction.
                prior_tool_calls: list = []
                prior_msgs: list = []
                prior_thread_exists = False
                try:
                    prior_state = agent_instance.get_state(sa_thread_config)
                    prior_msgs = (prior_state.values or {}).get("messages") or []
                    if prior_msgs:
                        prior_thread_exists = True
                        if prior_output_ids is None:
                            prior_output_ids = {tc.get("id") for m in prior_msgs
                                                for tc in (getattr(m, "tool_calls", None) or [])
                                                if "Output" in tc.get("name", "")}
                        prior_tool_results = {
                            getattr(m, "tool_call_id", None): getattr(m, "content", None)
                            for m in prior_msgs if getattr(m, "tool_call_id", None)
                        }
                        for m in prior_msgs:
                            for tc in (getattr(m, "tool_calls", None) or []):
                                call = (tc.get("name", ""), tc.get("args", {}) or {})
                                if tc.get("id") in prior_tool_results:
                                    call = (*call, prior_tool_results[tc["id"]])
                                prior_tool_calls.append(call)
                        if is_revision:
                            print(
                                f"  ↩ [{agent_name}] Resuming checkpointed thread "
                                f"({len(prior_msgs)} prior msgs, {len(prior_tool_calls)} prior tool calls)."
                            )
                    elif is_revision:
                        print(
                            f"  ⚠️ [{agent_name}] Revision requested but no prior "
                            f"checkpoint found; treating as initial pass."
                        )
                except Exception as _e:
                    print(f"  ⚠️ [{agent_name}] Could not read prior SA state: {_e}; "
                          "treating as initial pass.")

                if (attempt == 0 and prior_msgs and not is_revision
                        and execution_counter["model_calls"] == 0):
                    execution_counter["model_calls"] = sum(
                        isinstance(message, AIMessage) for message in prior_msgs)
                effective_revision = is_revision and bool(prior_thread_exists or _thread_has_progressed)
                direct_schema_recovery = schema_only_recovery_requested(state)
                direct_recovery_attempted = direct_schema_recovery
                if not direct_schema_recovery and not is_revision:
                    candidate_schema = getattr(sa_config.get("response_format"), "schema", None)
                    candidate_error = rejected_output_validation_error(
                        prior_msgs, candidate_schema.__name__, candidate_schema)
                    direct_schema_recovery = candidate_error is not None
                    if direct_schema_recovery:
                        direct_recovery_attempted = True
                        direct_recovery_error = candidate_error
                        direct_recovery_messages = prior_msgs
                        direct_recovery_schema = candidate_schema
                        latest_rejected = rejected_output_attempts(prior_msgs, candidate_schema.__name__)[-1]
                        completion_reason = clinical_completion_required(
                            latest_rejected["arguments"], candidate_schema,
                            state.get("review_source_options") if agent_name == PHARMACY_AGENT else None)
                        direct_recovery_kind = "clinical_completion" if completion_reason else "schema_repair"
                        print(f"  🔧 [{agent_name}] Formal Output rejection detected; "
                              + (completion_reason if completion_reason else
                                 "repairing it directly before any clinical continuation."))
                if direct_schema_recovery:
                    # The rejected Output is already the clinical submission. Do
                    # not resume a 40-step DeepAgent merely to repair its contract.
                    direct_recovery_kind = direct_recovery_kind or "schema_repair"
                    path_taken = ("deepagent+direct_structured_completion"
                                  if direct_recovery_kind == "clinical_completion" else "direct_schema_repair")
                    all_messages = prior_msgs
                    internal_message_count = len(prior_msgs)
                    final_output = {
                        "_error": "No validated structured Output was produced by schema recovery."
                    }
                    extraction_method = "error"
                    try:
                        if not prior_thread_exists:
                            raise SchemaContractValidationError(
                                "Schema recovery requires the rejected Output checkpoint")
                        schema = direct_recovery_schema or getattr(
                            sa_config.get("response_format"), "schema", None)
                        print(f"  🔧 [{agent_name}] Bounded direct rejected-Output repair; "
                              "no DeepAgent continuation or retrieval retry.")
                        if direct_recovery_kind == "clinical_completion":
                            final_output = _run_bounded_clinical_structured_completion(
                                sa_config["model"], sa_config["system_prompt"], agent_name, schema,
                                patient_input, state, prior_msgs, prior_msgs, effective_revision,
                                revision_reason, revision_context,
                                latest_rejected["arguments"], execution_stop)
                        else:
                            final_output = _run_bounded_schema_repair(
                                sa_config["model"], sa_config["system_prompt"], agent_name,
                                direct_recovery_messages or prior_msgs, schema, direct_recovery_error,
                                upstream_outputs=state.get("review_upstream_outputs"))
                            if (agent_name == PHARMACY_AGENT and isinstance(final_output, dict)
                                    and isinstance(final_output.get("pharmacy_assessment"), dict)):
                                completed = _complete_targeted_pharmacy_fields(
                                    sa_config["model"], sa_config["system_prompt"], agent_name,
                                    schema, patient_input, state, final_output)
                                if completed is None:
                                    raise SchemaContractValidationError(
                                        "Pharmacy schema-only recovery left clinical source coverage unresolved")
                                try:
                                    final_output = validate_specialist_output(completed, schema)
                                except SchemaContractValidationError as exc:
                                    exc.repair_candidate = completed
                                    raise
                        extraction_method = "direct_structured_completion"
                        error_type = None
                        error_message = None
                    except Exception as exc:
                        repair_candidate = getattr(exc, "repair_candidate", None)
                        if direct_recovery_kind == "clinical_completion":
                            try:
                                recovered = _recover_completed_candidate(
                                    sa_config["model"], sa_config["system_prompt"], agent_name,
                                    direct_recovery_messages or prior_msgs, schema, exc,
                                    patient_input, state)
                            except Exception as repair_error:
                                exc = repair_error
                                repair_candidate = getattr(exc, "repair_candidate", None)
                                if getattr(exc, "schema_repair_attempted", False):
                                    direct_recovery_kind = "schema_repair"
                            else:
                                if recovered is not None:
                                    final_output, direct_recovery_kind = recovered
                                    extraction_method = "direct_structured_completion"
                                    path_taken = ("deepagent+direct_schema_repair"
                                                  if direct_recovery_kind == "schema_repair"
                                                  else "deepagent+direct_structured_completion")
                                    error_type = None
                                    error_message = None
                                    schema_repair_diagnostic = None
                        if error_type is not None or extraction_method != "direct_structured_completion":
                            if isinstance(repair_candidate, dict):
                                final_output = repair_candidate
                            schema_repair_diagnostic = _schema_repair_failure_diagnostic(exc)
                            error_type = (_specialist_contract_error_type(agent_name, state)
                                          if isinstance(exc, (SchemaContractValidationError, ValidationError))
                                          else exc.__class__.__name__)
                            error_message = str(exc)
                            print(f"  ⚠️ [{agent_name}] Direct schema recovery failed: "
                                  f"{_bounded_specialist_error_message(exc)}")
                    break

                # A process can stop after the graph has checkpointed a rejected
                # Output but before call_specialist returns an SA record. Resume
                # that unfinished initial execution from its own checkpoint; a
                # fresh HumanMessage would replay evidence retrieval and an old
                # structured_response would not be a newly validated generation.
                resumed_initial_checkpoint = bool(
                    prior_msgs or _thread_has_progressed) if not is_revision else False
                if resumed_initial_checkpoint:
                    print(
                        f"  ↩ [{agent_name}] Resuming unfinished initial checkpoint "
                        f"({len(prior_msgs)} prior msgs; cached Output is not a new admission)."
                    )

                # Build the stream input. Initial pass → full patient record.
                # Revision pass → a short task followed by supporting context;
                # the prior history comes back automatically via the checkpoint.
                revision_message_base = (
                    f"{run_id}/{agent_name}/revision/{state.get('source_revision', 0)}"
                )
                stable_prior_context = (
                    stable_revision_prior_context(
                        state.get("prior_output"), state.get("revision_tasks"))
                    if effective_revision and _stable_pharmacy_bounded_revision(state) else ""
                )
                revision_message_ids = (
                    {revision_message_base + "/task", revision_message_base + "/support"}
                    if is_revision else set()
                )
                if effective_revision:
                    # Keep supporting context last so filesystem eviction cannot
                    # hide the repair objective or its exact task-scoped prior.
                    revision_input = (
                        f"=== TARGETED REVISION REQUEST ===\n{revision_reason or 'unspecified quality issue'}\n\n"
                        "[ORCHESTRATOR REVISION REQUEST]\n"
                        "Your prior assessment in this thread was rejected.\n"
                        "This is a bounded continuation of your existing SA thread.\n"
                        "Do not restart retrieval or rebuild the full transcript. "
                        "Use existing tool results and the current inputs below, then submit a fresh, "
                        "corrected structured Output; do not start a new analysis from scratch. "
                        "Address the targeted tasks before exploring supporting context.\n\n"
                        "If a repair task above carries prior_clinical_review, that is the independent "
                        "clinical reviewer's verdict on your last submission for that exact task. "
                        "Its rationale names precisely what still failed; fix exactly those points. "
                        "A blocked verdict means the reviewer judged the repair impossible as "
                        "requested — preserve the disclosed limitation instead of repeating the "
                        "attempt unchanged."
                    )
                    supporting_input = (
                        "=== SUPPORTING CONTEXT FOR THE PRECEDING TARGETED REVISION REQUEST ===\n"
                        f"=== CURRENT PATIENT RECORD (facts only) ===\n{patient_input}"
                    )
                    if state.get("clinical_context"):
                        supporting_input += (
                            "\n\n=== CURRENT CLINICAL CONTEXT (not patient facts) ===\n"
                            + state["clinical_context"]
                        )
                    if revision_context.strip():
                        supporting_input += (
                            "\n\n=== OPEN REPAIR TASKS AND ADDITIONAL CONTEXT ===\n"
                            + revision_context.strip()
                        )
                    if stable_prior_context:
                        revision_input += (
                            "\n\n=== TASK-SCOPED PRIOR PHARMACY OUTPUT ===\n"
                            + stable_prior_context
                        )
                    revision_messages = [
                        HumanMessage(content=revision_input, id=revision_message_base + "/task"),
                        HumanMessage(content=supporting_input, id=revision_message_base + "/support"),
                    ]
                    stream_input = {"messages": revision_messages}
                    if (_stable_pharmacy_bounded_revision(state) and any(
                            getattr(message, "id", None) == revision_message_base + "/prior"
                            for message in prior_msgs)):
                        stream_input["messages"].append(RemoveMessage(
                            id=revision_message_base + "/prior"))
                else:
                    clinical_context = state.get("clinical_context", "")
                    suffix = f"\n\nDERIVED CLINICAL CONTEXT (not raw patient facts):\n{clinical_context}" if clinical_context else ""
                    if is_revision:
                        revision_input = (
                            f"=== TARGETED REVISION REQUEST (checkpoint unavailable) ===\n{revision_reason}\n\n"
                            "If a repair task above carries prior_clinical_review, that is the independent "
                            "reviewer's verdict on the prior submission; fix exactly what its rationale names, "
                            "or preserve the disclosed limitation when the verdict is blocked."
                        )
                        supporting_input = (
                            f"Please analyze this patient record:\n{patient_input}{suffix}"
                            f"\n\nAdditional context:\n{revision_context}"
                            "\nPrior structured output (historical, requires correction):\n"
                            + json.dumps(state.get("prior_output") or {}, ensure_ascii=False)
                        )
                        stream_input = {"messages": [
                            HumanMessage(content=revision_input, id=revision_message_base + "/task"),
                            HumanMessage(content=supporting_input, id=revision_message_base + "/support"),
                        ]}
                    else:
                        stream_input = {"messages": [HumanMessage(content=f"Please analyze this patient record:\n{patient_input}{suffix}")]}

                if is_revision:
                    task_chars = len(stream_input["messages"][0].content)
                    if task_chars > MAX_STRUCTURED_COMPLETION_CHARS:
                        raise SchemaContractValidationError(
                            f"Targeted revision request is {task_chars} chars; "
                            f"the complete task exceeds the {MAX_STRUCTURED_COMPLETION_CHARS}-char safety limit"
                        )

                # Stream with a hard step limit — replaces invoke() so we can force-stop
                # a looping SA regardless of what the model decides to do next.
                # Each step = one LLM turn (which may include one or more tool calls).
                #
                # Receipt reads replay their executed result only when projection
                # hid that body; these recoveries do not count as loop duplicates.
                # Visible repeats stay compact and bounded by the outer stream guard.
                # Seeded checkpoint calls supply only next_read without a body.
                _last_state: dict = {}
                _steps = 0
                _tool_call_seen: Dict[str, int] = {}
                _tool_call_preview: Dict[str, str] = {}
                _duplicate_tool_previews: list[str] = []
                _dup_calls = 0
                _receipt_body_recoveries = 0
                _duplicate_only_rounds = 0
                _dup_threshold = 3
                _loop_aborted = False
                _stopped_early = False
                _loop_stop_output_ids = None
                # Stable IDs recognize an input checkpointed immediately before a
                # transport error. Content comparison also upgrades older two-message
                # checkpoints in place, keeping support as the final HumanMessage.
                prior_messages_by_id = {
                    getattr(message, "id", None): message for message in prior_msgs
                }
                expected_revision_messages = [
                    message for message in (stream_input["messages"] if is_revision else [])
                    if not isinstance(message, RemoveMessage)
                ]
                stale_prior_checkpointed = any(
                    getattr(message, "id", None) == revision_message_base + "/prior"
                    for message in prior_msgs
                )
                checkpoint_candidates = [expected_revision_messages]
                if revision_input_sent is not None:
                    checkpoint_candidates.append(revision_input_sent)
                revision_input_checkpointed = (
                    bool(revision_message_ids) and not stale_prior_checkpointed and any(
                        candidate and all(
                            getattr(prior_messages_by_id.get(message.id), "content", None) == message.content
                            for message in candidate
                        ) for candidate in checkpoint_candidates
                    )
                )
                actual_input = (
                    None if (_thread_has_progressed or resumed_initial_checkpoint
                             or revision_input_checkpointed) else stream_input
                )

                _dedup_token = enter_dedup_session()
                try:
                    if prior_tool_calls:
                        seeded_n = seed_dedup_history(prior_tool_calls, tool_functions)
                        if seeded_n:
                            print(f"  🧠 [{agent_name}] Seeded dedup with {seeded_n} prior tool call(s).")
                    try:
                        if actual_input is not None and is_revision:
                            revision_input_sent = expected_revision_messages
                        events = agent_instance.stream(
                            actual_input,
                            config=sa_thread_config,
                            stream_mode=["values", "updates"],
                        )
                        for _stream_event in events:
                            if (isinstance(_stream_event, tuple) and len(_stream_event) == 2
                                    and _stream_event[0] in {"values", "updates"}):
                                _stream_mode, _event = _stream_event
                            else:
                                _stream_mode, _event = "values", _stream_event
                            _thread_has_progressed = True

                            if _stream_mode == "values":
                                _last_state = _event
                                _steps += 1
                                if _steps >= SA_MAX_STEPS * 4:
                                    # The model-call middleware owns the real 40-call
                                    # budget. This values/event ceiling is only a final
                                    # guard for a broken or bypassed agent factory.
                                    print(f"  ⚠️ [{agent_name}] Values-stream fallback limit reached.")
                                    _stopped_early = True
                                    break
                                if _loop_stop_output_ids:
                                    acknowledged_ids = {
                                        str(getattr(message, "tool_call_id", ""))
                                        for message in (_event.get("messages") or [])
                                    }
                                    if _loop_stop_output_ids <= acknowledged_ids:
                                        _stopped_early = True
                                        break
                                continue

                            if _loop_stop_output_ids:
                                if isinstance(_event, dict) and "model" in _event:
                                    _stopped_early = True
                                    break
                                continue

                            if not isinstance(_event, dict):
                                continue
                            model_update = _event.get("model")
                            if not isinstance(model_update, dict):
                                continue
                            latest_msgs = model_update.get("messages") or []

                            # Count completed model-node updates, not values snapshots.
                            if latest_msgs:
                                last_tool_msg = next((
                                    message for message in reversed(latest_msgs)
                                    if getattr(message, "tool_calls", None)
                                ), None)
                                tool_calls = getattr(last_tool_msg, "tool_calls", None) or []
                                batch_calls = []
                                for tc in tool_calls:
                                    name = tc.get("name", "")
                                    if "Output" in name:
                                        continue
                                    key = normalized_tool_call_key(
                                        name, tc.get("args", {}) or {}, tool_functions)
                                    preview = f"{name}({str(tc.get('args', {}))[:240]})"
                                    batch_calls.append((key, preview))
                                recovery_keys = {
                                    key for key, _ in batch_calls
                                    if _tool_call_seen.get(key, 0) > 0
                                    and is_receipt_body_recovery(key)
                                }
                                _duplicate_only_rounds = advance_duplicate_only_round(
                                    [key for key, _ in batch_calls],
                                    _tool_call_seen,
                                    _duplicate_only_rounds,
                                    recovery_keys=recovery_keys,
                                )
                                for key, preview in batch_calls:
                                    _tool_call_preview.setdefault(key, preview)
                                    prev = _tool_call_seen.get(key, 0)
                                    _tool_call_seen[key] = prev + 1
                                    if prev >= 1 and key in recovery_keys:
                                        _receipt_body_recoveries += 1
                                    elif prev >= 1:
                                        _dup_calls += 1
                                        if preview not in _duplicate_tool_previews:
                                            _duplicate_tool_previews.append(preview)

                            if _duplicate_only_rounds >= _dup_threshold:
                                output_call_ids = {
                                    str(tc["id"]) for tc in tool_calls
                                    if "Output" in tc.get("name", "") and tc.get("id")
                                }
                                print(
                                    f"  ⚠️ [{agent_name}] Tool-call loop detected "
                                    f"({_duplicate_only_rounds} consecutive duplicate-only rounds ≥ "
                                    f"{_dup_threshold}; {_dup_calls} total duplicates); "
                                    + ("waiting for Output tool confirmation." if output_call_ids
                                       else "aborting stream.")
                                )
                                _loop_aborted = True
                                execution_stop = {
                                    "kind": "ToolCallLoopDetected",
                                    "reason": (
                                        f"{_duplicate_only_rounds} consecutive duplicate-only model rounds "
                                        f"reached the bounded loop guard ({_dup_calls} total duplicates); "
                                        "complete from executed evidence without more retrieval."
                                    ),
                                }
                                if output_call_ids:
                                    _loop_stop_output_ids = output_call_ids
                                    continue
                                _stopped_early = True
                                break
                    except SpecialistExecutionControlFlow as exc:
                        execution_stop = {"kind": exc.__class__.__name__, "reason": str(exc)}
                        _stopped_early = True
                        print(f"  🛑 [{agent_name}] {execution_stop['kind']}; closing from checkpoint.")
                finally:
                    exit_dedup_session(_dedup_token)

                response = _last_state
                if _stopped_early:
                    try:
                        checkpoint = agent_instance.get_state(sa_thread_config)
                        response = checkpoint.values or response
                        print(f"  ↩ [{agent_name}] Read final SA checkpoint after bounded stream stop.")
                    except Exception as _e:
                        print(f"  ⚠️ [{agent_name}] Could not read final SA checkpoint: {_e}")
                all_messages = response.get("messages", [])
                internal_message_count = len(all_messages)
                path_taken = "deepagent"
                error_type = None
                error_message = None

                # Collect intermediate tool calls (exclude the final structured Output call)
                tool_calls_made = []
                for msg in all_messages:
                    if hasattr(msg, "tool_calls") and msg.tool_calls:
                        for tc in msg.tool_calls:
                            name = tc.get("name", "")
                            if "Output" not in name:
                                tool_calls_made.append({
                                    "tool": name,
                                    "args_summary": {
                                        k: (str(v)[:120] if isinstance(v, str) else v)
                                        for k, v in tc.get("args", {}).items()
                                    },
                                })

                # Collect token usage from the last AIMessage that carries response_metadata
                for msg in reversed(all_messages):
                    meta = getattr(msg, "response_metadata", None) or {}
                    model_id = meta.get("model_name") or meta.get("model") or meta.get("model_id")
                    if model_id and str(model_id) not in response_model_ids:
                        response_model_ids.append(str(model_id))
                    usage = meta.get("token_usage") or meta.get("usage")
                    if usage:
                        token_usage = dict(usage)
                        break

                # 1. Check structured_response first — deepagents sets this when response_format
                #    is configured and the model successfully called the Output schema tool.
                sr = response.get("structured_response")
                if effective_revision or resumed_initial_checkpoint:
                    fresh = (fresh_structured_output(all_messages, prior_output_ids)
                             if prior_output_ids is not None else None)
                    if fresh is not None:
                        final_output, extraction_method = fresh, "tool_calls"
                    else:
                        final_output = {
                            "_error": (
                                "Resumed execution produced no newly validated structured output; "
                                "cached checkpoint output is not a repair or a fresh admission. "
                                + ("The prior Output baseline is unavailable; fail closed rather than "
                                   "accepting an unverified cached generation."
                                   if prior_output_ids is None else "")
                            )
                        }
                        extraction_method = "error"
                elif sr is not None:
                    final_output = sr.model_dump() if hasattr(sr, "model_dump") else dict(sr)
                    extraction_method = "structured_response"

                # 2. Reverse-scan messages for the AIMessage carrying the *Output tool_call.
                #    messages[-1] is always a ToolMessage with no tool_calls attribute.
                if not final_output:
                    confirmed = confirmed_structured_outputs(all_messages)
                    if confirmed:
                        final_output = confirmed[-1][1]
                        extraction_method = "tool_calls"

                # 3. Preserve bounded execution diagnostics before the optional
                #    schema-aware completion attempt. A raw_text dict is not a
                #    clinical assessment and must not bypass fallback.
                response_schema = getattr(sa_config.get("response_format"), "schema", None)
                recovery_messages = (
                    all_messages if direct_schema_recovery or not effective_revision
                    else all_messages[len(prior_msgs):]
                )
                direct_recovery_error = rejected_output_validation_error(
                    recovery_messages, response_schema.__name__, response_schema)
                if direct_recovery_error is not None and not direct_recovery_attempted:
                    direct_recovery_attempted = True
                    direct_recovery_messages = all_messages
                    direct_recovery_schema = response_schema
                    latest_rejected = rejected_output_attempts(recovery_messages, response_schema.__name__)[-1]
                    completion_reason = clinical_completion_required(
                        latest_rejected["arguments"], response_schema,
                        state.get("review_source_options") if agent_name == PHARMACY_AGENT else None)
                    stable_contract_completion = (
                        getattr(response_schema, "__name__", "") == "StablePharmacyRevisionOutput")
                    requires_clinical_completion = bool(
                        completion_reason or stable_contract_completion)
                    direct_recovery_kind = ("clinical_completion" if requires_clinical_completion
                                            else "schema_repair")
                    path_taken = ("deepagent+direct_structured_completion"
                                  if requires_clinical_completion else "direct_schema_repair")
                    try:
                        if requires_clinical_completion:
                            final_output = _run_bounded_clinical_structured_completion(
                                sa_config["model"], sa_config["system_prompt"], agent_name,
                                response_schema, patient_input, state, all_messages, prior_msgs,
                                effective_revision, revision_reason, revision_context,
                                latest_rejected["arguments"], execution_stop)
                        else:
                            final_output = _run_bounded_schema_repair(
                                sa_config["model"], sa_config["system_prompt"], agent_name,
                                recovery_messages, response_schema, direct_recovery_error,
                                upstream_outputs=state.get("review_upstream_outputs"))
                        extraction_method = "direct_structured_completion"
                        error_type = None
                        error_message = None
                    except Exception as exc:
                        repair_candidate = getattr(exc, "repair_candidate", None)
                        if requires_clinical_completion and not stable_contract_completion:
                            try:
                                recovered = _recover_completed_candidate(
                                    sa_config["model"], sa_config["system_prompt"], agent_name,
                                    all_messages, response_schema, exc, patient_input, state)
                            except Exception as repair_error:
                                exc = repair_error
                                if getattr(exc, "schema_repair_attempted", False):
                                    direct_recovery_kind = "schema_repair"
                            else:
                                if recovered is not None:
                                    final_output, direct_recovery_kind = recovered
                                    extraction_method = "direct_structured_completion"
                                    path_taken = ("deepagent+direct_schema_repair"
                                                  if direct_recovery_kind == "schema_repair"
                                                  else "deepagent+direct_structured_completion")
                                    error_type = None
                                    error_message = None
                                    schema_repair_diagnostic = None
                                    break
                        repair_candidate = getattr(exc, "repair_candidate", None)
                        if isinstance(repair_candidate, dict):
                            final_output = repair_candidate
                        elif stable_contract_completion:
                            final_output = deepcopy(latest_rejected["arguments"])
                        else:
                            final_output = None
                        if stable_contract_completion:
                            extraction_method = "error"
                        schema_repair_diagnostic = _schema_repair_failure_diagnostic(exc)
                        error_type = (_specialist_contract_error_type(agent_name, state)
                                      if isinstance(exc, (SchemaContractValidationError, ValidationError))
                                      else exc.__class__.__name__)
                        error_message = str(exc)
                        print(f"  ⚠️ [{agent_name}] Direct schema recovery failed: "
                              f"{_bounded_specialist_error_message(exc)}")
                    break
                if not final_output:
                    last = next((message for message in reversed(all_messages)
                                 if isinstance(message, AIMessage) and message.content), None)
                    content = (last.content if last is not None else "") or ""
                    json_match = re.search(r'\{.*\}', content, re.DOTALL)
                    if json_match:
                        try:
                            final_output = json.loads(json_match.group())
                            extraction_method = "json_regex"
                        except json.JSONDecodeError:
                            pass
                    if not final_output:
                        final_output = {"raw_text": content, "_note": "structured extraction failed"}
                        extraction_method = "raw_text"
                        if _loop_aborted:
                            error_type = "tool_call_loop"
                            error_message = (
                                f"SA aborted: {_dup_calls} duplicate tool_call(s) detected "
                                f"(threshold={_dup_threshold}). The model re-issued identical "
                                f"(tool, args) pairs and never produced a structured output."
                            )
                            final_output["_loop_diagnostics"] = {
                                "duplicate_tool_call_count": _dup_calls,
                                "receipt_body_recovery_count": _receipt_body_recoveries,
                                "duplicate_threshold": _dup_threshold,
                                "duplicate_tool_calls": _duplicate_tool_previews[:5],
                            }
                if final_output and extraction_method in {"raw_text", "json_regex", "error"}:
                    rejected_context = None
                    try:
                        schema = getattr(sa_config.get("response_format"), "schema", None)
                        if schema is None:
                            raise ValueError("SA has no structured-output schema")
                        rejected_context = None
                        if direct_recovery_error is not None or not confirmed_structured_outputs(recovery_messages):
                            rejected_context = schema_repair_checkpoint_context(
                                recovery_messages, schema.__name__)
                        direct_recovery_attempted = True
                        direct_recovery_kind = direct_recovery_kind or "clinical_completion"
                        if getattr(schema, "__name__", "") == "StablePharmacyRevisionOutput":
                            direct_recovery_kind = "clinical_completion"
                        if rejected_context is not None:
                            fallback_context = serialized_schema_repair_context(rejected_context)
                            if agent_name == PHARMACY_AGENT:
                                fallback_payload = json.loads(fallback_context)
                                fallback_payload.update({
                                    "current_source_options": _compact_pharmacy_source_options(state),
                                    "pharmacy_submission_identity_contract": (
                                        _PHARMACY_SUBMISSION_IDENTITY_CONTRACT),
                                })
                                fallback_context = json.dumps(
                                    fallback_payload, ensure_ascii=False)
                            fallback = _invoke_structured_output_preserving_candidate(
                                sa_config["model"], schema, [
                                    SystemMessage(content=sa_config["system_prompt"]),
                                    HumanMessage(content=(
                                        "Complete the requested specialist structured Output now. "
                                        "Use only facts and evidence present below; explicitly disclose missing evidence. "
                                        "Do not call tools or reconstruct conversation-history artifacts.\n\n"
                                        + fallback_context
                                    )),
                                ], node_label=f"{agent_name}:structured_completion",
                                stream_mode=("disabled" if getattr(schema, "__name__", "") == "StablePharmacyRevisionOutput"
                                             else "required"))
                            final_output = fallback.model_dump() if hasattr(fallback, "model_dump") else dict(fallback)
                            if (agent_name == PHARMACY_AGENT and isinstance(final_output, dict)
                                    and isinstance(final_output.get("pharmacy_assessment"), dict)):
                                completed = _complete_targeted_pharmacy_fields(
                                    model=sa_config["model"], system_prompt=sa_config["system_prompt"],
                                    agent_name=agent_name, schema=schema, patient_input=patient_input,
                                    state=state, incomplete_result=final_output)
                                if completed is not None:
                                    final_output = completed
                            try:
                                final_output = validate_specialist_output(final_output, schema)
                                if (agent_name == PHARMACY_AGENT and clinical_completion_required(
                                        final_output, schema, state.get("review_source_options")) is not None):
                                    raise SchemaContractValidationError(
                                        "Pharmacy direct completion left required clinical coverage unresolved")
                            except SchemaContractValidationError as exc:
                                exc.repair_candidate = final_output
                                raise
                        else:
                            final_output = _run_bounded_clinical_structured_completion(
                                sa_config["model"], sa_config["system_prompt"], agent_name, schema,
                                patient_input, state, all_messages, prior_msgs, effective_revision,
                                revision_reason, revision_context, final_output, execution_stop)
                        extraction_method = "direct_structured_completion"
                        path_taken = "deepagent+direct_structured_completion"
                        error_type = None
                        error_message = None
                    except Exception as _e:
                        completion_candidate = getattr(_e, "repair_candidate", None)
                        if isinstance(completion_candidate, dict):
                            final_output = completion_candidate
                        schema_repair_diagnostic = _schema_repair_failure_diagnostic(_e)
                        if isinstance(_e, SchemaContractValidationError):
                            try:
                                recovered = _recover_completed_candidate(
                                    sa_config["model"], sa_config["system_prompt"], agent_name,
                                    all_messages, schema, _e, patient_input, state)
                            except Exception as repair_error:
                                _e = repair_error
                                repair_candidate = getattr(_e, "repair_candidate", None)
                                if isinstance(repair_candidate, dict):
                                    final_output = repair_candidate
                                if getattr(_e, "schema_repair_attempted", False):
                                    direct_recovery_attempted = True
                                    direct_recovery_kind = "schema_repair"
                                schema_repair_diagnostic = _schema_repair_failure_diagnostic(_e)
                            else:
                                if recovered is not None:
                                    final_output, direct_recovery_kind = recovered
                                    direct_recovery_attempted = (
                                        direct_recovery_attempted
                                        or direct_recovery_kind == "schema_repair")
                                    extraction_method = "direct_structured_completion"
                                    path_taken = ("deepagent+direct_schema_repair"
                                                  if direct_recovery_kind == "schema_repair"
                                                  else "deepagent+direct_structured_completion")
                                    error_type = None
                                    error_message = None
                                    schema_repair_diagnostic = None
                        if error_type is not None or extraction_method != "direct_structured_completion":
                            print(f"  ⚠️ [{agent_name}] Bounded structured completion failed: "
                                  f"{_bounded_specialist_error_message(_e)}")
                            if isinstance(_e, (SchemaContractValidationError, ValidationError)):
                                error_type = _specialist_contract_error_type(agent_name, state)
                                error_message = str(_e)
                                schema_recovery_available = rejected_context is not None
                            elif not error_type:
                                error_type = _e.__class__.__name__
                                error_message = str(_e)
                break

            except Exception as e:
                error_type = e.__class__.__name__
                error_message = _bounded_specialist_error_message(e)
                if direct_schema_recovery:
                    print(f"  ⚠️ [{agent_name}] Direct schema recovery stopped: {error_message}")
                    final_output = {"_error": error_message, "agent": agent_name}
                    extraction_method = "error"
                    break
                if _is_retryable_llm_error(e) and attempt < SA_RATE_LIMIT_RETRIES:
                    rate_limit_retries += 1
                    wait_s = _rate_limit_backoff(attempt)
                    print(f"  ⏳ [{agent_name}] transient DeepAgent error; retry {attempt + 1}/{SA_RATE_LIMIT_RETRIES} after {wait_s:.1f}s.")
                    time.sleep(wait_s)
                    continue
                print(f"  ⚠️ [{agent_name}] DeepAgent invocation failed: {error_message}")
                break

    if error_message is not None:
        error_message = _bounded_specialist_error_message(error_message)

    if final_output is None and direct_recovery_attempted:
        # One formal attempt is the total per call_specialist; no provider,
        # graph or structured recovery may silently repeat the same repair.
        final_output = {
            "_error": error_message or "Direct schema recovery did not produce a valid Output"
        }
        extraction_method = "error"
        path_taken = "direct_schema_repair"
    if final_output is None and _stable_pharmacy_agent(state):
        final_output = {"_error": error_message or "Stable pharmacy requires a validated structured Output"}
        extraction_method = "error"
        path_taken = "stable_structured_only"
    if final_output is None:
        # A tool-using SA prompt invoked without its tools produces raw tool-call
        # text, not a clinical Output. Preserve the execution failure so the
        # existing completion gate can resume the checkpoint with tools intact.
        path_taken = ("deepagent" if _DEEPAGENTS_AVAILABLE and create_deep_agent is not None
                      else "structured_agent_unavailable")
        final_output = {
            "_error": error_message or "Specialist execution did not produce a validated structured Output",
            "agent": agent_name,
        }
        extraction_method = "error"

    # Replay before a pharmacy context-reuse decision. The checkpointed
    # deepagent may have executed reads whose receipts never reached graph
    # state. Only exact immutable results with verified parents are admitted;
    # this restores physical provenance, never clinical approval or task closure.
    recovered_read_receipts = []
    if (receipt_store is not None and sa_checkpointer is not None
            and agent_instance is not None):
        try:
            checkpoint = agent_instance.get_state(sa_thread_config)
            recovered_read_receipts = _replay_checkpoint_read_receipts(
                receipt_store, current_context(),
                (checkpoint.values or {}).get("messages") or [])
        except DurableReceiptError:
            raise
        except Exception as exc:
            # Recovery is optional and read-only until an exact row is verified.
            # An unavailable SA checkpoint must not replace ordinary execution.
            print(f"  ⚠️ [{agent_name}] Exact receipt replay unavailable: "
                  f"{exc.__class__.__name__}")
    recovered_rows = {
        row["receipt_id"]: row for row in receipt_store.new_rows()
    } if receipt_store is not None else {}
    if recovered_read_receipts:
        print(f"  ↩ [{agent_name}] Recovered {len(recovered_read_receipts)} "
              "checkpointed read receipt(s) by exact deterministic replay.")

    total_tokens = token_usage.get("total_tokens", 0)
    print(
        f"  ✅ [{agent_name}] path={path_taken} extraction={extraction_method} "
        f"tools={len(tool_calls_made)} msgs={internal_message_count} tokens={total_tokens}"
    )
    status = "success" if extraction_method in {"structured_response", "tool_calls", "direct_structured_completion"} else "degraded"
    if error_type in {"SchemaContractValidationError", "SystemicContractValidationError", "PharmacyContractValidationError"}:
        status = "failed"
    if extraction_method == "error" or (isinstance(final_output, dict) and final_output.get("_error")):
        status = "failed"
    if status == "success":
        try:
            final_output = validate_specialist_output(final_output, response_schema)
        except SchemaContractValidationError as exc:
            status = "failed"
            error_type = _specialist_contract_error_type(agent_name, state)
            error_message = str(exc)
            schema_recovery_available = False

    receipt_rows = [
        *state.get("evidence_receipts", []),
        *_receipt_delta(receipt_store, recovered_rows.values()),
    ]
    if agent_name != PHARMACY_AGENT and status == "success":
        from core.specialist_output_hydration import hydrate_specialist_output
        try:
            final_output = hydrate_specialist_output(
                final_output, agent_name=agent_name, output_schema=response_schema,
                patient_input=patient_input)
        except SchemaContractValidationError as exc:
            status = "failed"
            error_type = _specialist_contract_error_type(agent_name, state)
            error_message = str(exc)
            schema_recovery_available = False

    hydration_context = None
    if _stable_pharmacy_agent(state) and status == "success":
        hydration_context = {
            "upstream_outputs": state.get("review_upstream_outputs") or [],
            "source_options": state.get("review_source_options") or [],
            "receipts": receipt_rows,
            "context": current_context(),
            "pharmacy_scope": f"{run_id}/{agent_name}",
        }

    if _stable_pharmacy_bounded_revision(state) and status == "success":
        revision = state.get("source_revision", 0)
        prior_record = {
            "output": state["prior_output"],
            "output_id": f"{run_id}/{agent_name}/{revision - 1}",
            "source_revision": revision - 1,
        }
        final_output = canonicalize_pharmacy_fact_quotes(final_output, patient_input)
        try:
            try:
                final_output, stable_revision_metadata = apply_stable_pharmacy_revision(
                    prior_record, final_output, state.get("revision_tasks"),
                    hydration_context=hydration_context)
            except (ValueError, TypeError, KeyError) as initial_error:
                if direct_recovery_attempted or isinstance(
                        initial_error, StablePharmacyIdentityError):
                    raise
                stable_contract_recovery_attempted = True
                corrected_patch = canonicalize_pharmacy_fact_quotes(
                    _run_bounded_stable_contract_repair(
                        sa_config["model"], sa_config["system_prompt"], agent_name, state,
                        final_output, initial_error), patient_input)
                final_output, stable_revision_metadata = apply_stable_pharmacy_revision(
                    prior_record, corrected_patch, state.get("revision_tasks"),
                    hydration_context=hydration_context)
                extraction_method = "direct_structured_completion"
                path_taken = "deepagent+direct_stable_contract_repair"
                error_type = None
                error_message = None
        except (ValueError, TypeError, KeyError) as exc:
            repair_candidate = getattr(exc, "repair_candidate", None)
            if (isinstance(repair_candidate, dict)
                    and isinstance(repair_candidate.get("pharmacy_assessment"), dict)):
                final_output = repair_candidate
            status = "failed"
            error_type = "PharmacyContractValidationError"
            error_message = str(exc)
            schema_recovery_available = False
        except Exception as exc:
            repair_candidate = getattr(exc, "repair_candidate", None)
            if (isinstance(repair_candidate, dict)
                    and isinstance(repair_candidate.get("pharmacy_assessment"), dict)):
                final_output = repair_candidate
            status = "failed"
            error_type = exc.__class__.__name__
            error_message = str(exc)
            schema_recovery_available = False
    elif hydration_context is not None:
        from core.pharmacy_output_hydration import (
            hydrate_pharmacy_output, reject_new_unattempted_obligations,
            validate_obligation_withdrawals,
        )

        def hydrate_and_validate(candidate):
            hydrated = hydrate_pharmacy_output(candidate, **hydration_context)
            if is_revision:
                revision_prior = _canonicalize_pharmacy_revision_prior(state.get("prior_output"))
                validate_obligation_withdrawals(
                    revision_prior, hydrated, authorized=True,
                    upstream_outputs=hydration_context["upstream_outputs"],
                    source_options=hydration_context["source_options"])
                reject_new_unattempted_obligations(revision_prior, hydrated)
            return hydrated

        final_output = canonicalize_pharmacy_fact_quotes(final_output, patient_input)
        try:
            try:
                final_output = hydrate_and_validate(final_output)
            except (ValueError, TypeError, KeyError) as initial_error:
                if (direct_recovery_attempted
                        or not _full_output_hydration_repair_ids(initial_error)):
                    raise
                repair_quote_findings = pharmacy_candidate_findings(
                    final_output, patient_input,
                    upstream_outputs=state.get("review_upstream_outputs") or [],
                    source_options=state.get("review_source_options") or [],
                    receipts=receipt_rows, context=current_context(),
                    pharmacy_scope=f"{run_id}/{agent_name}",
                    revision_tasks=state.get("revision_tasks") if is_revision else None,
                    prior_output=state.get("prior_output") if is_revision else None)
                stable_contract_recovery_attempted = True
                final_output = canonicalize_pharmacy_fact_quotes(
                    _run_bounded_full_output_contract_repair(
                        sa_config["model"], sa_config["system_prompt"], agent_name, state,
                        patient_input, final_output, initial_error, repair_quote_findings),
                    patient_input)
                final_output = hydrate_and_validate(final_output)
                remaining_quote_findings = [
                    row for row in pharmacy_candidate_findings(
                        final_output, patient_input,
                        upstream_outputs=state.get("review_upstream_outputs") or [],
                        source_options=state.get("review_source_options") or [],
                        receipts=receipt_rows, context=current_context(),
                        pharmacy_scope=f"{run_id}/{agent_name}",
                        revision_tasks=state.get("revision_tasks") if is_revision else None,
                        prior_output=state.get("prior_output") if is_revision else None)
                    if row.get("kind") == "patient_fact"
                    and row.get("location", "").startswith("pharmacy_citations.")
                ]
                if remaining_quote_findings:
                    raise ValueError("patient_fact_quote_unresolved:" + ",".join(
                        row["location"] for row in remaining_quote_findings))
                extraction_method = "direct_structured_completion"
                path_taken = "deepagent+direct_full_output_contract_repair"
                error_type = None
                error_message = None
        except (ValueError, TypeError, KeyError) as exc:
            status = "failed"
            error_type = "PharmacyContractValidationError"
            error_message = str(exc)
            schema_recovery_available = False
        except Exception as exc:
            status = "failed"
            error_type = exc.__class__.__name__
            error_message = str(exc)
            schema_recovery_available = False

    if (agent_name == PHARMACY_AGENT and status == "success"
            and isinstance(final_output, dict) and not _stable_pharmacy_bounded_revision(state)):
        final_output = canonicalize_pharmacy_fact_quotes(final_output, patient_input)

    if ((state.get("run_contract_context") or current_context()).get("systemic_contract_v2")
            and agent_name == "primary-oncology-specialist"
            and isinstance(final_output, dict) and final_output.get("payload_version") == "2.0.0"):
        from schemas.v6_expert_schemas import read_primary_oncology_output
        try:
            final_output = read_primary_oncology_output(final_output).model_dump()
        except (ValueError, TypeError) as exc:
            status = "failed"
            error_type = "SystemicContractValidationError"
            error_message = str(exc)
            schema_recovery_available = False
    binding_findings = []
    if current_context().get("pharmacy_review_v1"):
        if agent_name == PHARMACY_AGENT and status == "success" and error_type not in {
                "SchemaContractValidationError", "PharmacyContractValidationError"}:
            from schemas.v6_expert_schemas import OncologyPharmacyOutput
            try:
                if not state.get("review_context_sha256"):
                    raise ValueError("Missing execution-owned review input binding")
                if not isinstance(final_output, dict) or not isinstance(final_output.get("pharmacy_assessment"), dict):
                    raise ValueError("Missing structured pharmacy_assessment")
                final_output["pharmacy_assessment"]["source_context_sha256"] = state["review_context_sha256"]
                final_output = OncologyPharmacyOutput.model_validate(final_output).model_dump()
                expected_options = set(state.get("review_option_ids", []))
                actual_options = {r["source_option_id"] for r in final_output["pharmacy_assessment"]["option_reviews"]}
                if actual_options != expected_options:
                    raise ValueError(f"Pharmacy must cover current option IDs {sorted(expected_options)}, received {sorted(actual_options)}")
            except (ValueError, TypeError) as exc:
                status, error_type, error_message = "degraded", "PharmacyContractValidationError", str(exc)
                schema_recovery_available = False
    if (agent_name == PHARMACY_AGENT and status in {"failed", "degraded"}
            and _stable_pharmacy_agent(state) and isinstance(final_output, dict)
            and isinstance(final_output.get("pharmacy_assessment"), dict)):
        try:
            candidate_findings = pharmacy_candidate_findings(
                final_output, patient_input,
                upstream_outputs=state.get("review_upstream_outputs") or [],
                source_options=state.get("review_source_options") or [],
                receipts=receipt_rows, context=current_context(),
                pharmacy_scope=f"{run_id}/{agent_name}",
                revision_tasks=state.get("revision_tasks") if is_revision else None,
                prior_output=state.get("prior_output") if is_revision else None)
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            print(f"  ⚠️ [{agent_name}] Rejected-candidate preflight unavailable: {exc}")
    if isinstance(final_output, dict) and receipt_store is not None:
        if agent_name == PHARMACY_AGENT:
            claim_collections = iter_claim_collections(final_output)
        else:
            from core.specialist_output_hydration import iter_specialist_claim_collections
            claim_collections = iter_specialist_claim_collections(final_output)
        for _, claims in claim_collections:
            binding_findings.extend(bind_claim_receipts(
                claims, receipt_rows, current_context()))
    if (status != "success" and isinstance(final_output, dict)
            and isinstance(final_output.get("raw_text"), str)
            and len(final_output["raw_text"]) > MAX_SPECIALIST_ERROR_CHARS):
        raw_text = final_output["raw_text"]
        final_output = {
            **final_output,
            "raw_text": _bounded_specialist_error_message(raw_text),
            "raw_text_original_chars": len(raw_text),
            "raw_text_sha256": hashlib.sha256(raw_text.encode()).hexdigest(),
        }
    if error_message is not None:
        error_message = _bounded_specialist_error_message(error_message)
    # Exact Output provenance remains the existing run/agent/revision identity.
    output_id = f"{run_id}/{agent_name}/{state.get('source_revision', 0)}"
    serialized_output = json.dumps(final_output, ensure_ascii=False)
    if status == "success":
        message_content = f"Report from {agent_name}:\n{json.dumps(final_output, indent=2, ensure_ascii=False)}"
    else:
        message_content = json.dumps({
            "source_agent": agent_name,
            "clinical_output_status": "unavailable",
            "status": status,
            "error_type": error_type,
            "error_message": error_message,
            "output_chars": len(serialized_output),
            "output_sha256": hashlib.sha256(serialized_output.encode()).hexdigest(),
        }, ensure_ascii=False)
    sa_message = AIMessage(
        content=message_content,
        name=agent_name,
    )
    sa_record = {
        "replayed_read_receipt_ids": recovered_read_receipts,
        "binding_findings": binding_findings,
        "candidate_findings": candidate_findings,
        "output_id": output_id,
        "source_revision": state.get("source_revision", 0),
        **({"review_context_sha256": state.get("review_context_sha256")} if agent_name == PHARMACY_AGENT else {}),
        **({"stable_revision": stable_revision_metadata} if stable_revision_metadata else {}),
        "evidence_policy_events": deepcopy(current_context().get("policy_events", [])),
        "run_contract_context": {k: v for k, v in current_context().items() if k != "policy_events" and not k.startswith("_")},
        "agent": agent_name,
        "output": final_output,
        # ── provenance fields (flow into MDTState.sa_outputs) ──
        "path": path_taken,
        "extraction_method": extraction_method,
        "status": status,
        "structured_response_present": extraction_method in {"structured_response", "tool_calls", "direct_structured_completion"},
        "error_type": error_type,
        "error_message": error_message,
        "loop_diagnostics": (
            final_output.get("_loop_diagnostics")
            if isinstance(final_output, dict) else None
        ),
        "rate_limit_retries": rate_limit_retries,
        "formal_repair_attempted": (
            stable_contract_recovery_attempted
            or (direct_recovery_attempted and direct_recovery_kind != "clinical_completion")
        ),
        "schema_recovery_available": schema_recovery_available,
        "schema_repair_diagnostic": schema_repair_diagnostic,
        "execution_stop": execution_stop,
        "tool_calls_made": tool_calls_made,
        "internal_message_count": internal_message_count,
        "token_usage": token_usage,
        "response_model_ids": response_model_ids,
    }

    return {
        "sa_outputs": [sa_record],
        "messages": [sa_message],
        **({"evidence_receipts": _receipt_delta(receipt_store, recovered_rows.values())}
           if receipt_store is not None else {}),
    }


_DEEPAGENTS_PARAMS = {
    "model", "tools", "system_prompt", "middleware", "subagents",
    "skills", "memory", "permissions", "response_format",
    "context_schema", "checkpointer", "store", "backend",
    "interrupt_on", "debug", "name", "cache",
}

_STANDARD_KDPS = [
    "local_therapy_modality",
    "surgery_indication",
    "systemic_therapy_class",
    "treatment_urgency",
    "molecular_testing_need",
]

EGR_THRESHOLD = 0.85
SA_REVISION_BUDGET = 2
SA_PREFLIGHT_REVISION_BUDGET = 1
FAILURE_ARBITRATION_OVERRIDE_BUDGET = 1
# One extra bounded repair pass is reserved specifically for tasks that already
# carry a negative clinical review: the reviewer's rationale is only actionable
# feedback once it actually reaches the SA. Without this reserve the second
# repair dies at the generic budget and the feedback loop is severed.
SA_REVIEWED_REVISION_BUDGET = 1
PHARMACY_STABLE_EXECUTION = "stable_v1"


def _stable_pharmacy_execution(state: MDTState) -> bool:
    context = state.get("run_contract_context") or {}
    return (bool(context.get("pharmacy_review_v1"))
            and context.get("pharmacy_execution_mode") == PHARMACY_STABLE_EXECUTION)


def _latest_pharmacy_record(state: MDTState) -> Optional[Dict[str, Any]]:
    return next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                 if row.get("agent") == PHARMACY_AGENT), None)


def _stable_pharmacy_revision_exhausted(state: MDTState) -> bool:
    if not _stable_pharmacy_execution(state):
        return False
    prior = _latest_pharmacy_record(state)
    if prior is None:
        return False
    revision = prior.get("source_revision", 0)
    if not isinstance(revision, int) or isinstance(revision, bool) or revision < 1:
        return False
    recovery = state.get("pharmacy_execution_recovery") or {}
    recovery_open = (
        revision == 1
        and recovery.get("kind") == PHARMACY_REVISION_RECOVERY
        and recovery.get("attempt") == 1 and recovery.get("max_attempts") == 1
        and recovery.get("extra_revision_budget") == 1
        and recovery.get("clinical_approval") is False
        and bool(recovery.get("pending_task_identities"))
        and not recovery.get("physical_rebind_count")
        and (recovery.get("status") == "pending"
             or (recovery.get("status") == "consumed"
                 and recovery.get("consumed_by") == "node_prepare_sa_revisions"))
    )
    return not recovery_open


def _stable_pharmacy_stop_required(state: MDTState) -> bool:
    if not _stable_pharmacy_revision_exhausted(state):
        return False
    if open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT):
        return True
    prior = _latest_pharmacy_record(state)
    if prior is None or not _valid_clinical_output(prior):
        return True
    outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    if current_review(outputs, state.get("patient_input", "")) is None:
        return True
    from core.run_artifacts import stable_pharmacy_admission
    admission = stable_pharmacy_admission({**state, "final_report": None})
    return not admission["current"]


def _stable_schema_recovery_state(state: MDTState) -> MDTState:
    if not _stable_pharmacy_revision_exhausted(state):
        return state
    return {**state, "sa_revision_requests": []}


def _bounded_schema_recovery_allows(state: MDTState) -> bool:
    return schema_repair_recovery_allows(_stable_schema_recovery_state(state))


def _bounded_schema_recovery_plan(state: MDTState):
    return schema_repair_recovery_plan(_stable_schema_recovery_state(state))


def _arbitration_stage_counts(state: MDTState) -> Dict[str, int]:
    """Recover per-stage budgets for checkpoints written before stage-scoped counts."""
    counts = state.get("failure_arbitration_stage_counts")
    if isinstance(counts, dict):
        return {str(stage): int(count or 0) for stage, count in counts.items()}
    previous = state.get("failure_arbitration_decision") or {}
    stage = previous.get("failure_stage")
    total = state.get("failure_arbitration_count", 0) or 0
    return {str(stage): int(total)} if stage and total else {}


def _valid_clinical_output(record):
    from core.clinical_output_admission import valid_clinical_output
    return valid_clinical_output(record)


def _clinical_output_unavailability(record):
    from core.clinical_output_admission import clinical_output_unavailability
    return clinical_output_unavailability(record)


def _latest_sa_outputs(sa_outputs: list) -> list[Dict[str, Any]]:
    """Return one record per SA, preserving the newest appended revision."""
    latest: dict[str, Dict[str, Any]] = {}
    order: list[str] = []
    for entry in sa_outputs or []:
        if not isinstance(entry, dict):
            continue
        agent = entry.get("agent")
        if not agent:
            continue
        if agent not in latest:
            order.append(agent)
        latest[agent] = entry
    return [latest[a] for a in order if a in latest]


def _pharmacy_execution_review_fields(outputs):
    primary = next((row for row in outputs
                    if row.get("agent") == "primary-oncology-specialist"), {})
    options = ((primary.get("output") or {}).get("systemic_assessment") or {}).get(
        "systemic_options") or []
    return {
        "review_source_options": deepcopy(options),
        "review_upstream_outputs": deepcopy(outputs),
    }


def _unavailable_current_clinical_outputs(state):
    from core.run_artifacts import unavailable_clinical_outputs
    invoked = list(dict.fromkeys([
        *(state.get("stage_1_agents") or []), *(state.get("stage_2_agents") or []),
    ]))
    return unavailable_clinical_outputs(state.get("sa_outputs"), invoked)


_EXPLICIT_BIOMARKER_RE = re.compile(
    r"\b(?:KRAS|NRAS|BRAF|EGFR|ALK|ROS1|RET|NTRK[123]?|MET|ERBB2|HER2|PIK3CA)\b"
    r"[\s:：/-]{0,12}"
    r"(?:p\.)?(?:[A-Z]\d+[A-Z]|V600E|G12[ACDRV]|Q61[HKLR]|exon\s*14|融合|fusion|扩增|amplification)",
    re.IGNORECASE,
)


def _has_explicit_biomarker(patient_input: str) -> bool:
    return bool(_EXPLICIT_BIOMARKER_RE.search(patient_input or ""))


def _citation_count(output: Dict[str, Any], fields: list[str], *, positive_only: bool = False) -> int:
    count = 0
    for field in fields:
        claims = output.get(field, [])
        if not isinstance(claims, list):
            continue
        for claim in claims:
            if not isinstance(claim, dict):
                continue
            if positive_only and not _is_positive_evidence_citation(claim):
                continue
            count += 1
    return count


def _iter_output_citations(output: Dict[str, Any], fields: list[str]):
    for field in fields:
        claims = output.get(field, [])
        if not isinstance(claims, list):
            continue
        for claim in claims:
            if not isinstance(claim, dict):
                continue
            nested = claim.get("citation")
            if isinstance(nested, dict):
                yield nested
            else:
                yield claim


def _citation_text_blob(citation: Dict[str, Any]) -> str:
    return " ".join(
        str(citation.get(key) or "")
        for key in ("claim", "citation", "source_core_summary", "tool_name", "verification_evidence")
    ).lower()


def _tool_call_count(record: Dict[str, Any], tool_name: str | None = None) -> int:
    calls = record.get("tool_calls_made") or []
    if not isinstance(calls, list):
        return 0
    if tool_name is None:
        return len(calls)
    return sum(1 for c in calls if isinstance(c, dict) and c.get("tool") == tool_name)


_DRUG_SPECIFIC_TOOLS = {
    "cns_drug_db_skill": "drug_name",
    "drug_label_lookup_skill": "drug_name",
    "clinical_trials_search_skill": "drug",
}


def _normalise_drug_for_audit(value: Any) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(value or "").casefold())


def _candidate_drug_names(output: Dict[str, Any]) -> list[str]:
    candidates = output.get("candidate_drug_list") or []
    if not isinstance(candidates, list):
        return []
    names: list[str] = []
    for item in candidates:
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if not isinstance(item, dict):
            continue
        for key in ("drug_name", "normalized_drug_name", "canonical_drug_name"):
            name = str(item.get(key) or "").strip()
            if name and name not in names:
                names.append(name)
    return names


def _drug_matches_candidate(drug: str, candidate_names: list[str]) -> bool:
    drug_norm = _normalise_drug_for_audit(drug)
    if not drug_norm:
        return True
    for candidate in candidate_names:
        cand_norm = _normalise_drug_for_audit(candidate)
        if not cand_norm:
            continue
        if drug_norm == cand_norm or drug_norm in cand_norm or cand_norm in drug_norm:
            return True
    return False


def _drug_specific_tool_calls(record: Dict[str, Any]) -> list[Dict[str, str]]:
    calls = record.get("tool_calls_made") or []
    if not isinstance(calls, list):
        return []
    extracted: list[Dict[str, str]] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        tool = str(call.get("tool") or "")
        arg_name = _DRUG_SPECIFIC_TOOLS.get(tool)
        if not arg_name:
            continue
        args = call.get("args_summary") or {}
        if not isinstance(args, dict):
            continue
        drug = str(args.get(arg_name) or "").strip()
        if drug:
            extracted.append({"tool": tool, "drug": drug, "arg_name": arg_name})
    return extracted


_TUMOR_CONTEXT_ALIASES = {
    "colorectal": {
        "colorectal cancer", "colon cancer", "rectal cancer", "colon adenocarcinoma",
        "rectal adenocarcinoma", "crc", "coadread", "coad", "read",
    },
    "lung": {
        "non-small cell lung cancer", "nsclc", "lung adenocarcinoma",
        "lung cancer", "small cell lung cancer", "sclc",
    },
    "breast": {"breast cancer", "breast carcinoma"},
    "melanoma": {"melanoma", "cutaneous melanoma"},
    "rcc": {"renal cell carcinoma", "kidney renal cell carcinoma", "rcc"},
    "gi": {"gastric cancer", "stomach cancer", "esophageal cancer", "gastroesophageal cancer"},
}


def _normalise_tumor_context(value: Any) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", str(value or "").casefold()).strip()


def _infer_patient_tumor_context_keys(patient_input: str, outputs: Dict[str, Dict[str, Any]] | None = None) -> set[str]:
    """Infer broad patient tumor context for drift auditing.

    This intentionally stays coarse. It is only used to flag obvious cross-tumor
    tool calls for Orchestrator review, not to make a clinical diagnosis.
    """
    text = str(patient_input or "")
    outputs = outputs or {}
    for output in outputs.values():
        if not isinstance(output, dict):
            continue
        for key in ("primary_tumor_type", "primary_diagnosis", "histology"):
            val = output.get(key)
            if val:
                text += "\n" + str(val)

    lowered = text.casefold()
    keys: set[str] = set()
    if re.search(r"结肠|直肠|结直肠|colorectal|colon|rectal|crc", lowered):
        keys.add("colorectal")
    if re.search(r"乳腺|breast", lowered):
        keys.add("breast")
    if re.search(r"黑色素|melanoma", lowered):
        keys.add("melanoma")
    if re.search(r"肾细胞|肾癌|renal cell|rcc", lowered):
        keys.add("rcc")
    if re.search(r"胃癌|食管|gastric|stomach|esophageal|gastroesophageal", lowered):
        keys.add("gi")

    lung_primary = re.search(r"肺癌|肺腺癌|非小细胞肺癌|小细胞肺癌|nsclc|sclc|lung adenocarcinoma|lung cancer", lowered)
    lung_metastasis_only = re.search(r"肺[及和、, ]*(?:转移|多发转移|病灶)|lung metast", lowered)
    if lung_primary and not (keys and lung_metastasis_only and not re.search(r"肺原发|第二原发|双原发|独立原发", lowered)):
        keys.add("lung")
    return keys


def _allows_alternate_tumor_context(patient_input: str) -> bool:
    text = str(patient_input or "").casefold()
    return bool(re.search(r"原发不明|双原发|第二原发|独立原发|考虑.*原发|primary unknown|second primary|dual primary", text))


def _tumor_type_matches_patient_context(tumor_type: Any, patient_context_keys: set[str]) -> bool:
    if not patient_context_keys:
        return True
    norm = _normalise_tumor_context(tumor_type)
    if not norm:
        return True
    for key in patient_context_keys:
        aliases = _TUMOR_CONTEXT_ALIASES.get(key, set())
        for alias in aliases:
            alias_norm = _normalise_tumor_context(alias)
            if alias_norm and (alias_norm in norm or norm in alias_norm):
                return True
    return False


def _oncokb_tool_calls(record: Dict[str, Any]) -> list[Dict[str, str]]:
    calls = record.get("tool_calls_made") or []
    if not isinstance(calls, list):
        return []
    extracted: list[Dict[str, str]] = []
    for call in calls:
        if not isinstance(call, dict) or call.get("tool") != "oncokb_query_skill":
            continue
        args = call.get("args_summary") or {}
        if not isinstance(args, dict):
            continue
        extracted.append({
            "gene": str(args.get("gene") or args.get("hugoSymbol") or "").strip(),
            "alteration": str(args.get("alteration") or "").strip(),
            "tumor_type": str(args.get("tumor_type") or args.get("tumorType") or "").strip(),
        })
    return extracted


def _therapy_option_drug_names(output: Dict[str, Any]) -> list[str]:
    names: list[str] = []
    for option in output.get("therapy_options") or []:
        if hasattr(option, "model_dump"):
            option = option.model_dump()
        if not isinstance(option, dict):
            continue
        drug = str(option.get("drug_name") or "").strip()
        if drug:
            names.append(drug)
    for item in output.get("drug_safety_disclosures") or []:
        if hasattr(item, "model_dump"):
            item = item.model_dump()
        if not isinstance(item, dict):
            continue
        drug = str(item.get("drug_name") or "").strip()
        if drug:
            names.append(drug)
    for item in output.get("local_rejected_alternatives") or []:
        if item:
            names.append(str(item))
    return list(dict.fromkeys(names))


def _therapy_option_context_signals(output: Dict[str, Any], patient_context_keys: set[str]) -> list[str]:
    signals: list[str] = []
    if not patient_context_keys:
        return signals
    for option in output.get("therapy_options") or []:
        if hasattr(option, "model_dump"):
            option = option.model_dump()
        if not isinstance(option, dict):
            continue
        drug = str(option.get("drug_name") or "").strip() or "unknown drug"
        role = str(option.get("evidence_role") or "patient_specific_option")
        compatible = option.get("tumor_context_compatible")
        context = option.get("indication") or option.get("applicability_notes") or option.get("rationale") or ""
        context_text = str(context)
        explicit_mismatch = not _tumor_type_matches_patient_context(context_text, patient_context_keys) and any(
            alias in _normalise_tumor_context(context_text)
            for aliases in _TUMOR_CONTEXT_ALIASES.values()
            for alias in (_normalise_tumor_context(a) for a in aliases)
        )
        if compatible is False and role == "patient_specific_option":
            signals.append(
                f"therapy option {drug} is marked tumor_context_compatible=false but evidence_role remains patient_specific_option"
            )
        if explicit_mismatch and role not in {"comparator_not_applicable", "testing_contingent", "investigational", "rejected_resistance"}:
            signals.append(
                f"therapy option {drug} appears to use a non-patient tumor context but is not classified as comparator/testing-contingent/rejected"
            )
    return signals


def _is_rate_limit_error(exc: Exception) -> bool:
    text = f"{exc.__class__.__name__}: {exc}".lower()
    return "ratelimit" in text or "rate limit" in text or "too many requests" in text or "429" in text


def _is_retryable_llm_error(exc: Exception) -> bool:
    text = f"{exc.__class__.__name__}: {exc}".lower()
    retryable_markers = (
        "apiconnectionerror",
        "connection error",
        "connecterror",
        "unexpected_eof_while_reading",
        "ssl:",
        "temporarily unavailable",
        "connection reset",
        "connection aborted",
        "timeout",
        "timed out",
        "ratelimit",
        "rate limit",
        "too many requests",
        "429",
        "502",
        "503",
        "504",
    )
    fatal_markers = (
        "authenticationerror",
        "permissiondenied",
        "badrequesterror",
        "invalid_request_error",
        "pydantic validation",
        "typeerror:",
        "syntaxerror:",
        "modulenotfounderror:",
    )
    return any(marker in text for marker in retryable_markers) and not any(
        marker in text for marker in fatal_markers
    )


# Exception types that can only originate from a real transport-stage failure
# of an audit LLM call. ValueError/TypeError/KeyError are validation or
# contract failures (including Pydantic ValidationError, which subclasses
# ValueError) whose message text can embed model-generated content such as an
# invalid enum literal 'timeout' or '429'; matching that text against network
# markers would mislabel a contract failure as transport. Transport must be
# classified by exception type at the catch site, never by string-matching the
# caught exception text.
# The openai SDK request loop converts httpx transport errors into
# APIConnectionError/APITimeoutError (and HTTP 429/5xx into
# RateLimitError/InternalServerError), all subclasses of openai.APIError whose
# MRO does not include any builtin transport type. Production audit calls go
# through ChatOpenAI-family models, so the SDK family must be part of the
# whitelist or every real provider transport failure would be misfiled as a
# contract failure. The string classifier still gates the whitelist: SDK
# auth/bad-request subclasses (AuthenticationError, BadRequestError) carry
# non-retryable text and stay out of the transport channel.
_TRANSPORT_EXCEPTION_TYPES = [
    RuntimeError, ConnectionError, TimeoutError, OSError, InterruptedError,
]
try:
    from openai import APIError as _OpenAI_APIError
    _TRANSPORT_EXCEPTION_TYPES.append(_OpenAI_APIError)
except ImportError:
    pass
_HOLISTIC_TRANSPORT_EXCEPTIONS = tuple(_TRANSPORT_EXCEPTION_TYPES)


class _AuditContractError(ValueError):
    """Raised when an audit call returns a structurally invalid response.

    Subclasses ValueError so existing ``except (ValueError, TypeError,
    KeyError)`` identity-repair handlers still catch it, while the transport
    type whitelist can distinguish it from genuine transport exceptions.
    """


def _llm_backoff(attempt: int) -> float:
    return _rate_limit_backoff(attempt)


def _invoke_llm_with_retry(
    invoke_fn, payload: Any, *, node_label: str,
    max_attempts: int = LLM_NODE_RETRIES,
    backoff_seconds: tuple[float, ...] = SA_RATE_LIMIT_BACKOFF_SECONDS,
    transport_retry: bool = True,
) -> Any:
    """Retry transport failures and record numeric request metadata in state.

    ``max_attempts`` is the retry allowance *after* the first provider request.
    Bounds are per graph invocation, not clinical-revision allowances. Numeric
    request metadata never includes prompt/report text. When called inside a
    node, ``observed_graph_node`` aggregates these receipt deltas without
    changing this function's response or original exceptions. Outside a graph
    (read-only inspection/unit probes) emission is a no-op.
    """
    # Telemetry is enabled only by ``observed_graph_node`` through its scoped
    # context variable; no ambient global counter or default debug flag exists.
    from core.harness_observability import (
        request_observation_enabled, request_text_chars, response_token_usage,
        provider_observation_checkpoint, provider_observation_scope,
        note_provider_activity_observation, note_provider_terminal_observation,
    )
    in_graph = request_observation_enabled()
    def emit(request, checkpoint):
        if not in_graph:
            return
        current = provider_observation_checkpoint()
        if current[:2] == checkpoint[:2]:
            count = 1
        elif current[1] != checkpoint[1]:
            return
        elif current[0] != checkpoint[0] and current[2]:
            count = 0
            request = {key: value for key, value in request.items()
                       if key not in {"node_label", "request_text_chars"}}
        else:
            return
        request["request_id"] = current[2] or f"helper-{uuid.uuid4()}"
        from core.harness_observability import llm_observation_writer
        try:
            llm_observation_writer()({"harness_observability": {
                "llm_request_count": count, "llm_requests": [request],
            }})
        except Exception:
            return
        if current[:2] == checkpoint[:2]:
            note_provider_activity_observation(request["request_id"])
        note_provider_terminal_observation()
    last_exc: Exception | None = None
    for attempt in range(max_attempts + 1):
        with provider_observation_scope():
            checkpoint = provider_observation_checkpoint()
            try:
                started = time.perf_counter()
                response = invoke_fn(payload)
                emit({
                    "node_label": node_label, "request_text_chars": request_text_chars(payload),
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    "status": "complete", "token_usage": response_token_usage(response),
                }, checkpoint)
                return response
            except Exception as exc:
                emit({
                    "node_label": node_label, "request_text_chars": request_text_chars(payload),
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                    "status": "error", "error_type": type(exc).__name__,
                }, checkpoint)
                last_exc = exc
                if attempt >= max_attempts or not transport_retry or not _is_retryable_llm_error(exc):
                    raise
                wait_s = backoff_seconds[min(attempt, len(backoff_seconds) - 1)]
                print(
                    f"  ⏳ [{node_label}] transient LLM error "
                    f"({exc.__class__.__name__}); retry {attempt + 1}/{max_attempts} "
                    f"after {wait_s:.1f}s.", flush=True,
                )
        time.sleep(wait_s)
    assert last_exc is not None
    raise last_exc


def _rate_limit_backoff(attempt: int) -> float:
    idx = min(attempt, len(SA_RATE_LIMIT_BACKOFF_SECONDS) - 1)
    return SA_RATE_LIMIT_BACKOFF_SECONDS[idx]


# Legacy deepagent auditors emit free-form per-claim judgments whose flags are
# string spellings ("consistent"/"verified") rather than the AuditorOutput
# booleans. These tables are a vocabulary boundary only: unknown values stay
# unrecognized and are excluded from the recomputed metrics.
_SUPPORT_CONSISTENCY_ALIASES = {
    "consistent": True,
    "inconsistent": False,
    "partial": False,
    "unsupported": False,
}
_PHYSICAL_TRACEABILITY_ALIASES = {
    "verified": True,
    "satisfied": True,
    "replayable": True,
    "unsatisfied": False,
    "failed": False,
    "not_traceable": False,
}


def _coerce_finding_flag(value: Any, aliases: dict[str, bool]) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return aliases.get(value.strip().lower())
    return None


def _detected_violations_shape_valid(value):
    return value is None or isinstance(value, list)


def _audit_quality_metrics(audit_output: dict[str, Any]) -> dict[str, Any]:
    """Extract the deterministic Gate 1 metrics from AuditorOutput."""
    detected_violations = audit_output.get("detected_violations")
    violations_shape_valid = _detected_violations_shape_valid(detected_violations)
    execution_status = audit_output.get('audit_execution_status')
    execution_failed = execution_status is not None and execution_status != 'complete'
    has_material_clinical_findings = bool(audit_output.get("clinical_findings") or [])
    if audit_output.get('_python_metrics'):
        metrics = audit_output['_python_metrics']
        if (execution_failed or not violations_shape_valid or detected_violations
                or has_material_clinical_findings):
            return {
                **metrics,
                'detected_violations_shape_valid': violations_shape_valid,
                'has_detected_violations': bool(detected_violations) or not violations_shape_valid,
                'has_material_clinical_findings': has_material_clinical_findings,
                'audit_execution_status': execution_status,
                'audit_execution_passed': not execution_failed,
                'patient_fact_traceability_passed': (
                    False if execution_failed
                    else metrics.get('patient_fact_traceability_passed')),
                'auditor_passed': False,
                'passed': False,
            }
        return {**metrics, 'has_material_clinical_findings': False}
    _egr_raw = next(
        (audit_output[k] for k in ("evidence_grounding_rate", "egr_score")
         if k in audit_output and audit_output[k] is not None),
        None,
    )

    findings = audit_output.get("audit_findings")
    finding_rows = 0
    support_bool_values: list[bool] = []
    support_alias_values: list[bool] = []
    physical_grounded_rows = 0
    if isinstance(findings, list):
        for finding in findings:
            if hasattr(finding, "model_dump"):
                finding = finding.model_dump()
            finding_rows += 1
            if not isinstance(finding, dict):
                continue
            raw_support = finding.get("support_consistency")
            support = _coerce_finding_flag(raw_support, _SUPPORT_CONSISTENCY_ALIASES)
            if support is not None:
                (support_bool_values if isinstance(raw_support, bool)
                 else support_alias_values).append(support)
            if _coerce_finding_flag(finding.get("physical_traceability"),
                                    _PHYSICAL_TRACEABILITY_ALIASES) is True:
                physical_grounded_rows += 1

    # A missing scalar must never be read as "zero grounded claims" (EGR=0.0):
    # legacy auditors that skip the scalar still produce per-claim physical
    # traceability judgments, and those are the auditable basis for EGR. The
    # recompute is fail-closed on coverage: every finding row without a
    # recognized physical judgment counts against EGR, mirroring the handoff
    # path (which divides grounded claims by ALL external claims). A sparse
    # legacy audit that physically judged only 5 of 25 claims must not
    # publish with EGR=1.0. Only when the auditor produced neither a scalar
    # nor any finding rows does the metric fall back to fail-closed 0.0.
    if _egr_raw is not None:
        egr = float(_egr_raw)
        egr_basis = ("state_egr_score_injected"
                     if audit_output.get("_egr_injected_from_state")
                     else "reported_by_auditor")
    elif finding_rows:
        egr = physical_grounded_rows / finding_rows
        egr_basis = "recomputed_from_audit_findings"
    else:
        egr = 0.0
        egr_basis = "default_zero_no_auditor_metric_or_findings"

    # SCR keeps its established contract for real AuditorOutput booleans:
    # per-claim booleans override the reported scalar (the auditor can report
    # 1.0 while its own findings show unsupported claims). Legacy string
    # spellings are weaker evidence than booleans, so they only license SCR
    # when no scalar was reported — they never override a reported scalar,
    # which would flip a FAIL to PASS. Like EGR, the fallback mean counts
    # rows without a recognized judgment as unsupported.
    support_raw = audit_output.get("support_consistency_rate")
    recognized_support_values = support_bool_values + support_alias_values
    if support_bool_values:
        support_consistency_rate = sum(support_bool_values) / len(support_bool_values)
    elif support_raw is not None:
        support_consistency_rate = float(support_raw)
    elif finding_rows:
        support_consistency_rate = sum(support_alias_values) / finding_rows
    else:
        support_consistency_rate = None

    auditor_pass_threshold = audit_output.get("pass_threshold")
    has_detected_violations = (
        bool(detected_violations) if violations_shape_valid else True
    )
    egr_passed = egr >= EGR_THRESHOLD
    support_passed = (
        support_consistency_rate is None
        or support_consistency_rate >= EGR_THRESHOLD
    )
    # AuditorOutput is model-generated and can be internally inconsistent
    # (for example, pass_threshold=false while per-citation findings recompute
    # to a passing SCR and no safety violations exist). Explicit detected
    # violations and material structured findings remain vetoes; otherwise
    # deterministic metrics own Gate 1.
    auditor_passed = (
        not execution_failed
        and violations_shape_valid
        and not has_detected_violations
        and not has_material_clinical_findings
        and (auditor_pass_threshold is not False
             or (egr_passed and support_passed))
    )

    return {
        "egr": egr,
        "audit_execution_status": execution_status,
        "audit_execution_passed": not execution_failed,
        "egr_basis": egr_basis,
        "support_consistency_rate": support_consistency_rate,
        "auditor_pass_threshold": auditor_pass_threshold,
        "audit_findings_support_failures": sum(1 for v in recognized_support_values if not v)
        + max(0, finding_rows - len(recognized_support_values)),
        "audit_findings_count": finding_rows,
        "has_detected_violations": has_detected_violations,
        "has_material_clinical_findings": has_material_clinical_findings,
        "detected_violations_shape_valid": violations_shape_valid,
        "egr_passed": egr_passed,
        "support_passed": support_passed,
        "auditor_passed": auditor_passed,
        "passed": egr_passed and support_passed and auditor_passed,
    }


_AUDIT_SOFT_WARNING_MARKERS = (
    "partially supported",
    "partly supported",
    "weak support",
    "weakly supported",
    "not fully supported",
    "not sufficiently supported",
    "insufficiently supported",
    "unsupported",
    "needs revision",
    "recommend revision",
    "revise",
    "部分支持",
    "弱支持",
    "不完全支持",
    "未充分支持",
    "支撑不足",
    "需要修订",
    "建议修订",
    "需修订",
)
_AUDIT_SOFT_WARNING_NEGATIONS = (
    "no revision",
    "no revisions required",
    "no revision required",
    "all sampled claims verified",
    "无需修订",
    "不需要修订",
)


def _audit_soft_revision_warnings(audit_output: dict[str, Any], metrics: dict[str, Any]) -> list[str]:
    """Extract non-veto auditor weak-support signals for Orchestrator revision.

    These warnings deliberately do not fail Gate 1. They cover internally
    inconsistent auditor output where numeric/boolean fields pass, but free-text
    comments still flag partial support or ask for revision.
    """

    if not isinstance(audit_output, dict) or not metrics.get("passed"):
        return []
    warnings: list[str] = []

    def has_marker(text: Any) -> bool:
        lowered = str(text or "").casefold()
        if not lowered or any(neg in lowered for neg in _AUDIT_SOFT_WARNING_NEGATIONS):
            return False
        return any(marker in lowered for marker in _AUDIT_SOFT_WARNING_MARKERS)

    revision_suggestions = audit_output.get("revision_suggestions")
    if has_marker(revision_suggestions):
        warnings.append(f"revision_suggestions: {str(revision_suggestions)[:500]}")

    findings = audit_output.get("audit_findings") or []
    if isinstance(findings, list):
        for idx, finding in enumerate(findings, start=1):
            if hasattr(finding, "model_dump"):
                finding = finding.model_dump()
            if not isinstance(finding, dict):
                continue
            # Explicit support_consistency=false already feeds SCR and may hard-fail.
            if finding.get("support_consistency") is False:
                continue
            comments = finding.get("audit_comments") or finding.get("comment") or finding.get("rationale")
            if has_marker(comments):
                claim = str(finding.get("claim") or finding.get("claim_text") or "")[:180]
                warnings.append(
                    f"audit_findings[{idx}]: {str(comments)[:360]}"
                    + (f" | claim={claim}" if claim else "")
                )

    return warnings[:8]


def _final_report_applicability_warnings(state: MDTState) -> list[str]:
    """Detect evidence that replays physically but is clinically off-context.

    Gate 1's auditor can verify that an OncoKB/label citation exists and
    supports the cited sentence while still missing that the evidence belongs
    to a different cancer type. These warnings are soft revision signals.
    """
    final_report = state.get("final_report", "")
    try:
        report_dict = json.loads(final_report)
    except (json.JSONDecodeError, TypeError):
        return []

    records = {
        e.get("agent"): e
        for e in _latest_sa_outputs(state.get("sa_outputs", []))
        if isinstance(e, dict) and e.get("agent") and _valid_clinical_output(e)
    }
    outputs_by_agent = {
        agent: (record.get("output") or {})
        for agent, record in records.items()
        if isinstance(record, dict)
    }
    patient_context_keys = _infer_patient_tumor_context_keys(state.get("patient_input", ""), outputs_by_agent)
    if not patient_context_keys:
        return []

    warnings: list[str] = []
    for idx, citation in enumerate(report_dict.get("claim_citations") or [], start=1):
        if not isinstance(citation, dict):
            continue
        source_agent = str(citation.get("source_agent") or "")
        tool = str(citation.get("tool_name") or "")
        citation_text = str(citation.get("citation") or "")
        tool_args = citation.get("tool_args_json") or {}
        if isinstance(tool_args, str):
            try:
                tool_args = json.loads(tool_args)
            except json.JSONDecodeError:
                tool_args = {}
        if not isinstance(tool_args, dict):
            tool_args = {}
        tumor_type = tool_args.get("tumor_type") or tool_args.get("tumorType")
        if tool == "oncokb_query_skill" and tumor_type and not _tumor_type_matches_patient_context(tumor_type, patient_context_keys):
            warnings.append(
                f"claim_citations[{idx}]: OncoKB tumor_type '{tumor_type}' is not compatible with inferred patient tumor context; citation={citation_text[:220]}"
            )
            continue
        if source_agent == "molecular-pathology-specialist" and tool == "drug_label_lookup_skill":
            drug = tool_args.get("drug_name") or tool_args.get("drug")
            molecular = records.get("molecular-pathology-specialist") or {}
            molecular_output = molecular.get("output") or {}
            if drug and not _drug_matches_candidate(str(drug), _therapy_option_drug_names(molecular_output)):
                warnings.append(
                    f"claim_citations[{idx}]: molecular drug label '{drug}' is not tied to therapy_options/drug_safety_disclosures/local_rejected_alternatives"
                )
    return warnings[:8]


def node_cross_validate(state: MDTState):
    """Phase 1.5A: Consistency validation — PURE PYTHON, no LLM.

    Runs 5 CR rules (CR-001..CR-005) via tools/cross_agent_validator.py.
    Writes conflicts_detected and conflict_records.
    """
    sa_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    sa_outputs = [row for row in sa_outputs if _valid_clinical_output(row)]
    print(f"⚖️ [Cross Validate] Running {len(sa_outputs)} SA outputs through 5 CR rules...")

    outputs_by_agent = {
        e["agent"]: e["output"]
        for e in sa_outputs
        if isinstance(e, dict) and "agent" in e and "output" in e
    }

    result = cross_validate_outputs(outputs_by_agent)
    conflicts = result.get("violations_count", 0)

    msg = SystemMessage(content=(
        f"[Phase 1.5A - Cross Validator] {conflicts} conflict(s) detected. "
        f"Passed {result.get('passed_checks', 0)}/{result.get('total_checks', 0)} checks. "
        f"{result.get('summary', '')}"
    ))
    return {
        "conflicts_detected": conflicts,
        "conflict_records": result.get("violations", []),
        "messages": [msg],
    }


def node_conflict_calculate(state: MDTState):
    """Phase 1.5B: Statistical conflict quantification — PURE PYTHON, no LLM.

    Computes Cohen's κ (pairwise) + Kendall's W approximation (categorical)
    across the 5 standard KDPs using kdp_votes embedded in each SA output.
    Writes kendall_w_approx and pairwise_kappa.
    """
    sa_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    sa_outputs = [row for row in sa_outputs if _valid_clinical_output(row)]
    print(f"📐 [Conflict Calculator] Computing κ/W across {len(sa_outputs)} SA outputs...")

    # Extract KDP votes: {agent_name: {kdp_id: chosen_option}}
    votes: dict = {}
    for entry in sa_outputs:
        if not (isinstance(entry, dict) and "agent" in entry and "output" in entry):
            continue
        agent = entry["agent"]
        output = entry["output"]
        if not isinstance(output, dict):
            continue
        kdp_votes_raw = output.get("kdp_votes", [])
        agent_votes: dict = {}
        for vote in kdp_votes_raw:
            if isinstance(vote, dict):
                kdp_id = vote.get("kdp_id", "")
                chosen = vote.get("chosen_option", "Not_Applicable")
                if kdp_id:
                    agent_votes[kdp_id] = chosen
        if agent_votes:
            votes[agent] = agent_votes

    per_kdp: dict = {}
    kappa_pairs: dict = {}
    kendall_w = 1.0

    if votes:
        per_kdp, _ = compute_per_kdp_agreement(votes, _STANDARD_KDPS)
        kendall_w = compute_kendall_w_approx(per_kdp)

        agents = list(votes.keys())
        for i, a in enumerate(agents):
            for b in agents[i + 1:]:
                votes_a = [votes[a].get(k, "Not_Applicable") for k in _STANDARD_KDPS]
                votes_b = [votes[b].get(k, "Not_Applicable") for k in _STANDARD_KDPS]
                kappa_pairs[f"{a}_vs_{b}"] = cohens_kappa(votes_a, votes_b)

    mean_kappa = round(sum(kappa_pairs.values()) / len(kappa_pairs), 4) if kappa_pairs else 1.0

    msg = SystemMessage(content=(
        f"[Phase 1.5B - Conflict Calculator] Kendall's W ≈ {kendall_w:.3f}, "
        f"mean Cohen's κ = {mean_kappa:.3f}. "
        f"Per-KDP agreement: {per_kdp}"
    ))
    return {
        "kendall_w_approx": kendall_w,
        "pairwise_kappa": mean_kappa,
        "messages": [msg],
    }


def node_sa_completion_gate(state: MDTState):
    """Hard gate: every invoked specialist must produce a structured SA output.

    A failed or raw-text SA must not be treated as clinical evidence. This gate
    blocks synthesis before cross-validation/debate/final reporting can convert
    an execution failure into a plausible-looking recommendation.
    """
    invoked = list(dict.fromkeys(
        list(state.get("stage_1_agents", []) or []) + list(state.get("stage_2_agents", []) or [])
    ))
    records = {
        e.get("agent"): e
        for e in _latest_sa_outputs(state.get("sa_outputs", []))
        if isinstance(e, dict) and e.get("agent")
    }

    errors: list[str] = []
    revision_requests: list[Dict[str, Any]] = []
    for agent in invoked:
        record = records.get(agent)
        if record is None:
            err = f"{agent}: missing SA output"
            errors.append(err)
            revision_requests.append({"agent": agent, "reason": err})
            continue
        status = record.get("status")
        extraction = record.get("extraction_method")
        if not _valid_clinical_output(record):
            detail = record.get("error_message") or record.get("error_type") or extraction or status
            if (status == "success" and extraction in {
                    "structured_response", "tool_calls", "direct_structured_completion"}
                    and not record.get("output")):
                detail = "empty structured SA payload"
            err = f"{agent}: non-structured SA output ({detail})"
            errors.append(err)
            request: Dict[str, Any] = {"agent": agent, "reason": err, "severity": "hard"}
            if record.get("error_type") in {
                    "SystemicContractValidationError", "PharmacyContractValidationError",
                    "SchemaContractValidationError"}:
                request["instruction"] = (
                    "Your previous Output failed deterministic schema validation. Correct the exact "
                    f"validation error and resubmit the complete structured Output: {detail}. "
                    "Reuse already retrieved evidence; do not restart evidence searches just to repair "
                    "a schema/reference error. Check every cross-reference against the IDs declared "
                    "in the same Output. The invalid submission is not an accepted clinical revision."
                )
            if record.get("error_type") == "tool_call_loop":
                diag = record.get("loop_diagnostics") or {}
                repeated = diag.get("duplicate_tool_calls") or []
                repeated_text = "; ".join(str(x) for x in repeated[:5]) or "see prior tool calls in your thread"
                request["instruction"] = (
                    "Your prior run was stopped by the duplicate tool-call loop guard. "
                    "Do NOT repeat the same tool calls. Reuse the tool results already present "
                    "in your checkpointed conversation, stop querying once the source has been "
                    "retrieved, and emit the required structured Output schema tool. "
                    f"Repeated calls detected: {repeated_text}. "
                    "If a queried source returned empty or insufficient content, state that limitation "
                    "inside the structured output instead of querying the same arguments again."
                )
            revision_requests.append(request)

    passed = not errors
    scope = "Stage 1/2 structured outputs"
    print(f"🔒 [SA Completion — {scope}] {'PASS' if passed else 'FAIL'}")
    if errors:
        for err in errors:
            print(f"  - {err}")

    msg = SystemMessage(content=(
        "[SA Completion Gate — Stage 1/2 structured outputs] "
        + ("PASS — all invoked Stage 1/2 SAs returned structured outputs; "
           "pharmacy review, evidence audit and final gates are evaluated separately."
           if passed else "FAIL — " + "; ".join(errors))
    ))
    return {
        "sa_completion_passed": passed,
        "sa_completion_errors": errors,
        "sa_revision_tasks": evaluate_tasks(state.get("sa_revision_tasks"), list(records.values())),
        "sa_revision_requests": revision_requests,
        "messages": [msg],
    }


@with_run_evidence
def node_pharmacy_review(state: MDTState, config: RunnableConfig = None):
    """Review latest clinical plans, reusing only an unchanged upstream context."""
    outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    context = pharmacy_source_context(outputs, state.get("patient_input", ""))
    if context.get("source_option_errors"):
        validation = _current_pharmacy_findings(state)
        requests = _stable_upstream_revision_requests(
            state, _workflow_source_repair_requests(validation))
        refreshed = {**state, "workflow_validation": validation,
                     "sa_revision_requests": requests}
        tasks = evaluate_tasks(prepare_tasks(refreshed, outputs), outputs, validation)
        return {
            "pharmacy_context_sha256": context["source_context_sha256"],
            "workflow_validation": validation,
            "sa_revision_tasks": tasks,
            "sa_revision_requests": requests,
            "messages": [SystemMessage(content=(
                "[Pharmacy] Upstream option identity is invalid; route the source-owner "
                "repair without generating a new pharmacy review."))],
        }
    upstream_requests = [request for request in state.get("sa_revision_requests") or []
                         if isinstance(request, dict) and request.get("agent")
                         and request.get("agent") != PHARMACY_AGENT]
    if _stable_pharmacy_execution(state):
        upstream_requests = _stable_upstream_revision_requests(state)
    if _stable_pharmacy_execution(state) and upstream_requests:
        validation = _current_pharmacy_findings(state)
        refreshed = {**state, "workflow_validation": validation,
                     "sa_revision_requests": upstream_requests}
        tasks = evaluate_tasks(prepare_tasks(refreshed, outputs), outputs, validation)
        return {
            "pharmacy_context_sha256": context["source_context_sha256"],
            "workflow_validation": validation,
            "sa_revision_tasks": tasks,
            "sa_revision_requests": upstream_requests,
            "messages": [SystemMessage(content=(
                "[Pharmacy] Upstream repair runs first; pharmacy generation is deferred "
                "without consuming its stable revision."))],
        }
    if (current_review(outputs, state.get("patient_input", "")) is not None
            and _current_pharmacy_repair_request(state) is None):
        refreshed = {**state, "workflow_validation": _current_pharmacy_findings(state)}
        pending_tasks = evaluate_tasks(
            prepare_tasks(refreshed, outputs), outputs)
        awaiting_output_ids = {
            task.get("checked_output_id")
            for task in open_tasks(pending_tasks, PHARMACY_AGENT)
            if task.get("status") == "awaiting_clinical_review"
            and isinstance(task.get("checked_output_id"), str)
        }
        current_output_ids = {row.get("output_id") for row in outputs}
        awaiting = bool(awaiting_output_ids & current_output_ids)
        if not awaiting and _current_pharmacy_repair_request(refreshed, pending_request=True):
            # Do not let an old workflow snapshot hide a still-unresolved
            # mechanical check. Carry the refreshed observation and task ledger
            # into receipt recovery and bounded revision authorization.
            state = {**refreshed, "sa_revision_tasks": pending_tasks}
        else:
            return {"pharmacy_context_sha256": context["source_context_sha256"],
                    "workflow_validation": refreshed["workflow_validation"],
                    "sa_revision_tasks": pending_tasks,
                    "sa_revision_requests": upstream_requests,
                    "messages": [SystemMessage(content=(
                        "[Pharmacy] Unchanged upstream context; current mechanical checks "
                        + ("await exact-output clinical review." if awaiting else "are clear; current review reused.")
                    ))]}
    recovered = []
    recovered_receipts = []
    try:
        state, recovered_receipts, recovered = _recover_pharmacy_checkpoint_receipts(state, config)
        if recovered or recovered_receipts:
            print(f"  ↩ [Pharmacy] Recovered {len(recovered_receipts)} exact "
                  "receipt(s) before revision routing.")
    except DurableReceiptError:
        raise
    except Exception as exc:
        print(f"  ⚠️ [Pharmacy] Exact receipt replay unavailable: {exc.__class__.__name__}")
    if recovered or recovered_receipts:
        # Physical admission changed; the clinical submission remains unchanged.
        outputs = _latest_sa_outputs(state["sa_outputs"])
    prior = next((r for r in outputs if r.get("agent") == PHARMACY_AGENT), None)
    pending_request = state.get("sa_revision_requests") or []
    if (recovered or recovered_receipts) and current_review(outputs, state.get("patient_input", "")) is not None:
        # Recovered reads establish the current physical projection, whether
        # newly persisted or already present. Rebuild the destination projection
        # instead of carrying a stale routing request or replaying a repair
        # against the pre-recovery ledger. evaluate_tasks establishes the exact
        # current submission identity; awaiting review still blocks generation.
        refreshed = {**state, "sa_revision_requests": []}
        pending_tasks = evaluate_tasks(prepare_tasks(refreshed, outputs), outputs)
        if not pending_request and any(
                task.get("status") == "pending" and task.get("checked_revision") is None
                for task in pending_tasks.values()):
            # A prepared workflow finding was created for this exact current
            # Output. Its first mechanical verdict belongs in the destination
            # ledger now; otherwise replay leaves it pending forever and falls
            # into the exhausted-arbitration stop without an exact review.
            pharmacy_request = _current_pharmacy_repair_request(
                {**refreshed, "sa_revision_tasks": pending_tasks}, pending_request=True)
            if pharmacy_request:
                pending_tasks = evaluate_tasks(prepare_tasks({
                    **refreshed, "sa_revision_requests": [pharmacy_request]}, outputs), outputs)
        pharmacy_request = _current_pharmacy_repair_request(
            {**refreshed, "sa_revision_tasks": pending_tasks})
        awaiting = any(
            task.get("status") == "awaiting_clinical_review"
            and task.get("checked_output_id") == prior.get("output_id")
            for task in open_tasks(pending_tasks, PHARMACY_AGENT))
        if not pharmacy_request or awaiting:
            return {
                "pharmacy_context_sha256": context["source_context_sha256"],
                "workflow_validation": state["workflow_validation"],
                "sa_outputs": [prior] if prior is not None else [],
                "sa_revision_tasks": pending_tasks,
                "sa_revision_requests": [pharmacy_request] if pharmacy_request else [],
                "messages": [SystemMessage(content=(
                    "[Pharmacy] Recovered physical evidence was rebound before revision routing; "
                    + ("the exact current Output awaits independent clinical review."
                       if awaiting else "the current review is reused without another generation."
                       if not pharmacy_request else "remaining current findings require bounded repair."
                   )))],
                "evidence_receipts": recovered_receipts,
            }
    else:
        pending_tasks = prepare_tasks(state, outputs)
        pharmacy_request = _current_pharmacy_repair_request(state, pending_request=True)
    if not pharmacy_request and not pending_request and prior is not None:
        pending_tasks = evaluate_tasks(pending_tasks, outputs)
        awaiting = any(
            task.get("status") == "awaiting_clinical_review"
            and task.get("checked_output_id") == prior.get("output_id")
            for task in open_tasks(pending_tasks, PHARMACY_AGENT)
        )
        # Recovery may make the exact existing Output a valid mechanical
        # submission, or confirm that it was already independently reviewed.
        # Neither outcome licenses a new generation merely because no new
        # request was synthesized in this pass. Genuine current findings and
        # failed mechanical checks still return a repair request above.
        if awaiting or current_review(outputs, state.get("patient_input", "")) is not None:
            return {
                "pharmacy_context_sha256": context["source_context_sha256"],
                "workflow_validation": state["workflow_validation"],
                "sa_outputs": [prior] if prior is not None else [],
                "sa_revision_tasks": pending_tasks,
                "sa_revision_requests": [],
                "messages": [SystemMessage(content=(
                    "[Pharmacy] Recovered physical evidence is admitted; the exact "
                    "current Output awaits independent clinical review."
                    if awaiting else
                    "[Pharmacy] Recovered physical evidence admitted; the unchanged "
                    "current review is reused without another generation."
                ))],
                **({"evidence_receipts": recovered_receipts} if recovered_receipts else {}),
            }
    if pharmacy_request:
        pending_tasks = prepare_tasks({
            **state, "sa_revision_requests": [pharmacy_request, *pending_request],
        }, outputs)
    routed_requests = ([pharmacy_request] if pharmacy_request else list(pending_request)) + ([
        request for request in pending_request
        if isinstance(request, dict) and request.get("agent") != PHARMACY_AGENT]
        if pharmacy_request else [])
    direct_requests = [request for request in routed_requests
                       if request.get("agent") == PHARMACY_AGENT]
    direct_revision_categories = set()
    direct_revision_usage = None
    if prior:
        direct_revision_usage = _sa_revision_usage(state)
        if direct_requests:
            authorized, direct_revision_categories = _authorized_sa_revision_requests({
                **state, "sa_revision_requests": direct_requests})
            revision_allowed = bool(authorized)
        elif _stable_pharmacy_execution(state):
            revision_allowed = False
        else:
            extra = int((state.get("pharmacy_execution_recovery") or {}).get("extra_revision_budget", 0))
            revision_allowed = direct_revision_usage["base"] < SA_REVISION_BUDGET + extra
            direct_revision_categories = {"base"} if revision_allowed else set()
        if not revision_allowed or _stable_pharmacy_revision_exhausted(state):
            return {
                "pharmacy_context_sha256": context["source_context_sha256"],
                "workflow_validation": state.get("workflow_validation") or {"findings": []},
                "sa_revision_tasks": pending_tasks,
                "sa_revision_requests": routed_requests,
                "messages": [SystemMessage(content=(
                    "[Pharmacy] No current pharmacy generation was authorized; upstream "
                    "requests remain separate and the stable revision cap is unchanged."))],
            }
    if _stable_pharmacy_revision_exhausted(state):
        return {
            "pharmacy_context_sha256": context["source_context_sha256"],
            "workflow_validation": state.get("workflow_validation") or {"findings": []},
            "sa_revision_tasks": pending_tasks,
            "sa_revision_requests": routed_requests,
            "messages": [SystemMessage(content=(
                "[Pharmacy] Stable rev1 is exhausted; no direct pharmacy generation."))],
        }
    clinical_context = pharmacy_source_context_json(pharmacy_source_context(
        outputs, state.get("patient_input", ""),
        tasks=open_tasks(pending_tasks, PHARMACY_AGENT),
        receipts=state["evidence_receipts"]))
    revision_tasks = revision_task_instructions(open_tasks(pending_tasks, PHARMACY_AGENT))
    # Keep canonical tasks in the short revision request; clinical_context is
    # the only supporting projection and may be safely evicted to a preview.
    revision_context = ""
    result = call_specialist({
        "agent_name": PHARMACY_AGENT, "patient_input": state.get("patient_input", ""),
        "clinical_context": clinical_context, "evidence_receipts": state["evidence_receipts"],
        "review_context_sha256": context["source_context_sha256"],
        "review_option_ids": context["source_option_ids"],
        **_pharmacy_execution_review_fields(outputs),
        "run_contract_context": state.get("run_contract_context") or {},
        "is_revision": bool(prior), "source_revision": (prior.get("source_revision", 0) + 1) if prior else 0,
        # This direct call is a submission too: preserve its prior payload just
        # as dispatch_sa_revisions does, rather than making the SA reconstruct
        # the review it was asked to repair from truncated history.
        "prior_output": (prior.get("output") or {}) if prior else {},
        "revision_tasks": open_tasks(pending_tasks, PHARMACY_AGENT),
        "revision_reason": (
            "Submit StablePharmacyRevisionOutput with only the task-authorized field and identity updates. "
            "Python preserves every omitted field and object from the prior review and attaches the current "
            "context hash. Do not submit a complete OncologyPharmacyOutput or add unexecuted obligations."
            if _stable_pharmacy_execution(state) and _valid_stable_pharmacy_prior_output(
                    (prior.get("output") or {}) if prior else {},
                    open_tasks(pending_tasks, PHARMACY_AGENT)) else
            "Submit a fresh complete pharmacy review using the current context hash. Correct every unresolved repair task while preserving unaffected clinical fields and option/component rows from the prior review; do not add unexecuted obligations merely to explain a limitation.")
            + "\n\nUnclosed repair tasks:\n" + revision_tasks,
        "revision_context": revision_context,
    }, config)
    result["pharmacy_context_sha256"] = context["source_context_sha256"]
    if prior and direct_revision_usage is not None:
        result.update({
            "sa_revision_count": (state.get("sa_revision_count", 0) or 0) + 1,
            "sa_base_revision_count": direct_revision_usage["base"] + int(
                "base" in direct_revision_categories),
            "sa_reviewed_revision_count": direct_revision_usage["reviewed"] + int(
                "reviewed" in direct_revision_categories),
        })
    # Register the repair against the pre-submission Output before the SA runs.
    # Workflow validation can then evaluate the fresh Output as exactly one
    # awaiting clinical submission, including when this node was called directly.
    result["sa_revision_tasks"] = pending_tasks
    pharmacy_repair = _current_pharmacy_repair_request(state)
    if recovered or recovered_receipts:
        # Rebind the just-submitted Output against both the pre-dispatch recovery
        # and its own new receipts. The immutable SA history stays untouched;
        # workflow validation consumes these refreshed physical findings.
        submitted_outputs = result.get("sa_outputs") or []
        submitted_receipts = [*state["evidence_receipts"],
                              *(result.get("evidence_receipts") or [])]
        rebound_outputs = []
        for row in submitted_outputs:
            if row.get("agent") != PHARMACY_AGENT:
                rebound_outputs.append(row)
                continue
            output = deepcopy(row.get("output") or {})
            findings = []
            for _, claims in iter_claim_collections(output):
                findings.extend(bind_claim_receipts(
                    claims, submitted_receipts, current_context()))
            rebound_outputs.append({**row, "output": output,
                                    "binding_findings": findings})
        rebound_state = {**state, "sa_outputs": [
            *rebound_outputs,
            *(row for row in outputs if row.get("agent") != PHARMACY_AGENT),
        ]}
        result["workflow_validation"] = _current_pharmacy_findings(rebound_state)
        result["sa_revision_tasks"] = evaluate_tasks(
            pending_tasks, _latest_sa_outputs(rebound_state["sa_outputs"]))
        # A real revision may retrieve missing parents or additional sections.
        # Append the pre-dispatch recovery without discarding those new receipts
        # or writing an already-present receipt into the operator.add channel.
        result["evidence_receipts"] = list({
            row["receipt_id"]: row
            for row in [*recovered_receipts, *(result.get("evidence_receipts") or [])]
        }.values())
    result["sa_revision_requests"] = ([pharmacy_repair] if pharmacy_repair else []) + upstream_requests
    return result


def _submitted_review_recovery_update(update, baseline):
    return {
        **update,
        "sa_revision_tasks": baseline["sa_revision_tasks"],
        "workflow_validation": baseline["workflow_validation"],
    }


def route_after_workflow_validation(state: MDTState) -> str:
    """Review a current awaiting Output before source recovery or preflight."""
    awaiting_output_ids = {
        task.get("checked_output_id")
        for task in open_tasks(state.get("sa_revision_tasks"))
        if task.get("status") == "awaiting_clinical_review"
        and isinstance(task.get("checked_output_id"), str)
    }
    current_output_ids = {
        row.get("output_id") for row in _latest_sa_outputs(state.get("sa_outputs", []))
    }
    if awaiting_output_ids & current_output_ids:
        return "node_submitted_revision_review"
    if _unavailable_current_clinical_outputs(state):
        return "node_orchestrator_failure_arbitration"
    pharmacy_request = _current_pharmacy_repair_request(state, pending_request=True)
    if pharmacy_request and not _has_local_pharmacy_repair(state):
        if not _sa_revision_budget_allows({**state, "sa_revision_requests": [pharmacy_request]}):
            return "node_orchestrator_failure_arbitration"
    return "node_orchestrator_sa_preflight_review"


def _current_pharmacy_findings(state, receipts=None):
    """Validate the current pharmacy Output against exact current run receipts.

    Recovered reads are a local execution projection until the next SA revision
    commits them to the append-only channel. Immutable SA history is unchanged;
    only the independent mechanical findings are refreshed.
    """
    receipts = state.get("evidence_receipts", []) if receipts is None else receipts
    context = state.get("run_contract_context") or {}
    with evidence_context(context):
        return validate_review(
            state.get("patient_input", ""),
            _latest_sa_outputs(state.get("sa_outputs", [])),
            receipts, context,
        )


def _workflow_source_repair_requests(validation):
    return [{
        "agent": row["owner"], "finding_id": row["finding_id"],
        "reason": row["description"], "instruction": row["repair_instruction"],
        "target_field": row.get("location") or "structured_output",
        "severity": "hard", "acceptance_checks": [],
    } for row in (validation or {}).get("findings", [])
        if str(row.get("owner") or "").endswith("-specialist")
        and row.get("owner") != PHARMACY_AGENT]


def _stable_graph_revision_requests(state, requests):
    requests = deepcopy(list(requests))
    if _stable_pharmacy_execution(state):
        for request in requests:
            request["request_origin"] = "graph"
    return requests


def _fresh_current_mechanical_task(state, task):
    if (not isinstance(task, dict) or task.get("status") not in {"resolved", "blocked"}
            or task.get("closure_policy") != "mechanical_absence"):
        return False
    record = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                   if row.get("agent") == task.get("owner")), None)
    return (isinstance(record, dict) and task_matches_output(task, record)
            and _mechanical_observation(
                task, record, state.get("workflow_validation") or {}) is True)


def _closed_current_revision_request(state, request):
    if (not isinstance(request, dict) or not request.get("agent")
            or request.get("finding_id") == "pharmacy_current_findings"):
        return False
    task = (state.get("sa_revision_tasks") or {}).get(_sa_revision_request_task_key(request))
    if not isinstance(task, dict) or task.get("status") not in {"resolved", "blocked"}:
        return False
    record = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                   if row.get("agent") == request["agent"]), None)
    if not isinstance(record, dict) or not task_matches_output(task, record):
        return False
    return not _fresh_current_mechanical_task(state, task)


def _live_revision_requests(state, requests):
    return [request for request in requests
            if not _closed_current_revision_request(state, request)]


def _stable_upstream_revision_requests(state, source_repairs=()):
    if not _stable_pharmacy_execution(state):
        return deepcopy(list(source_repairs))
    existing = _live_revision_requests(state, [
        request for request in state.get("sa_revision_requests") or []
        if isinstance(request, dict) and request.get("agent")
        and request.get("agent") != PHARMACY_AGENT
    ])
    requests = _stable_graph_revision_requests(state, existing)
    identities = {
        (request["agent"], request["finding_id"]): index
        for index, request in enumerate(requests) if request.get("finding_id")
    }
    for request in _stable_graph_revision_requests(state, source_repairs):
        identity = ((request["agent"], request["finding_id"])
                    if request.get("finding_id") else None)
        if identity is not None and identity in identities:
            requests[identities[identity]] = request
            continue
        if identity is not None:
            identities[identity] = len(requests)
        requests.append(request)
    return requests


@with_run_evidence
def node_workflow_validation(state: MDTState):
    outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    result = _current_pharmacy_findings(state)
    findings = result.get("findings", [])
    pharmacy = next((r for r in outputs if r.get("agent") == PHARMACY_AGENT), {})
    if not _valid_clinical_output(pharmacy):
        known = {row.get("finding_id") for row in findings}
        for row in pharmacy.get("candidate_findings") or []:
            if row.get("finding_id") not in known:
                findings.append(row)
                known.add(row.get("finding_id"))
        result["findings"] = findings
    binding = pharmacy.get("binding_findings") or []
    obligations = []
    if _valid_clinical_output(pharmacy):
        obligations = ((pharmacy.get("output") or {}).get("pharmacy_assessment") or {}).get(
            "evidence_obligations") or []
        if not isinstance(obligations, list):
            obligations = []
    repair_kind = (
        "missing receipt" if any(row.get("location", "").startswith("pharmacy_citations") for row in findings)
        else "patient fact" if any(row.get("kind") == "patient_fact" for row in findings)
        else "evidence obligation" if any(row.get("status") == "not_attempted" for row in obligations)
        else "receipt linkage"
    )
    print(f"  [Pharmacy repair] {repair_kind}: {len(findings)} validation finding(s), "
          f"{len(binding)} binding finding(s); revision authorization remains graph-owned.")
    pharmacy_repair = _current_pharmacy_repair_request(state, pending_request=True)
    source_repairs = _workflow_source_repair_requests(result)
    upstream_repairs = _stable_upstream_revision_requests(state, source_repairs)
    return {"workflow_validation": result,
            "sa_revision_tasks": evaluate_tasks(
                state.get("sa_revision_tasks"), outputs, result),
            "sa_revision_requests": ([pharmacy_repair] if pharmacy_repair else []) + upstream_repairs,
            "messages": [SystemMessage(content="[Independent Workflow Validation] " + json.dumps(result, ensure_ascii=False))]}


def _replay_checkpoint_parent(replay_store, context, messages, calls,
                              actual, parent_tools):
    """Re-execute one uniquely identified parent call in the temporary store."""
    from core.evidence_receipts import validate_receipt
    from langchain_core.messages import ToolMessage

    parent_id = actual.get("parent_receipt_id")
    candidates = []
    for message in messages:
        if not isinstance(message, ToolMessage) or not isinstance(message.content, str):
            continue
        call = calls.get(message.tool_call_id) or {}
        if call.get("name") != actual.get("origin_tool_name"):
            continue
        try:
            envelope = json.loads(message.content)
        except json.JSONDecodeError:
            continue
        if envelope.get("evidence_receipt_id") == parent_id:
            candidates.append(call)
    if len(candidates) != 1 or not parent_id:
        raise ValueError("ambiguous_checkpoint_parent")
    call = candidates[0]
    with evidence_context({**context, "_receipt_store": replay_store}):
        if parent_tools is None:
            agent_name = replay_store.scope_id.rsplit("/", 1)[-1]
            parent_tools = {
                tool.name: tool for tool in get_sa_config(agent_name).get("tools", [])
            }
        tool = parent_tools[call["name"]]
        tool.func(**(call.get("args") or {}))
    parent = replay_store.get(parent_id)
    if not validate_receipt(parent, context) or parent.get("tool_name") != call["name"]:
        raise ValueError("checkpoint_parent_identity_changed")
    return parent


def _replay_checkpoint_read_receipts(store, context, messages, parent_tools=None):
    """Recover exact executed reads and, when absent, their exact parent calls.

    Both the replayed parent identity and the complete read result must match the
    checkpoint. Temporary mismatches are never admitted to the run store.
    """
    from core.evidence_receipts import _fetch_v1, validate_receipt
    from langchain_core.messages import ToolMessage
    from skills.evidence_reliability.scripts.handoff import receipt_handle

    calls = {
        call["id"]: call
        for message in messages
        for call in (getattr(message, "tool_calls", None) or [])
        if call.get("id")
    }
    replay_store = ReceiptStore(
        context, store.scope_id,
        (row for row in store.rows() if row.get("tool_name") != "fetch_evidence_receipt"),
    )
    recovered = []
    for message in messages:
        if (not isinstance(message, ToolMessage)
                or message.name != "fetch_evidence_receipt"
                or message.tool_call_id not in calls):
            continue
        try:
            actual = json.loads(message.content)
            if (not isinstance(actual, dict) or actual.get("status") != "success"
                    or not actual.get("evidence_receipt_id")
                    or not actual.get("evidence_handle")):
                continue
            existing = replay_store.get(actual["evidence_receipt_id"])
            if (validate_receipt(existing, context)
                    and receipt_handle(existing) == actual["evidence_handle"]
                    and json.loads(existing["result_json"])
                    == {key: value for key, value in actual.items()
                        if key not in {"evidence_handle", "receipt_handle", "evidence_receipt_id"}}):
                store._admit_replayed_read(existing, context)
                recovered.append(existing["receipt_id"])
                continue
            args = calls[message.tool_call_id].get("args") or {}
            recovered_parent = None
            parent = replay_store.get(actual.get("parent_receipt_id"))
            if not validate_receipt(parent, context):
                if parent is not None:
                    continue
                recovered_parent = _replay_checkpoint_parent(
                    replay_store, context, messages, calls, actual, parent_tools)
            replayed = json.loads(_fetch_v1(
                replay_store, context, args["receipt_id"], args.get("offset", 0),
                args.get("max_chars", 12000), args.get("section", "")))
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            continue
        if (isinstance(replayed, dict)
                and actual["evidence_receipt_id"] == replayed.get("evidence_receipt_id")
                and actual["evidence_handle"] == replayed.get("evidence_handle")
                and {key: value for key, value in actual.items()
                     if key not in {"evidence_handle", "receipt_handle", "evidence_receipt_id"}}
                == {key: value for key, value in replayed.items()
                    if key not in {"evidence_handle", "receipt_handle", "evidence_receipt_id"}}):
            if recovered_parent is not None:
                store._admit_replayed_source(recovered_parent, context)
            store._admit_replayed_read(replay_store.get(replayed["evidence_receipt_id"]), context)
            recovered.append(replayed["evidence_receipt_id"])
    return list(dict.fromkeys(recovered))


def _rebind_pharmacy_output_receipts(state, receipts, recovered=()):
    refreshed = []
    for row in state.get("sa_outputs", []):
        if row.get("agent") != PHARMACY_AGENT:
            refreshed.append(row)
            continue
        findings = []
        output = deepcopy(row.get("output") or {})
        for _, claims in iter_claim_collections(output):
            findings.extend(bind_claim_receipts(claims, receipts, current_context()))
        refreshed.append({**row, "output": output, "binding_findings": findings,
                          "replayed_read_receipt_ids": list(recovered)})
    rebound = {**state, "sa_outputs": refreshed}
    rebound["workflow_validation"] = _current_pharmacy_findings(rebound, receipts)
    return rebound


def _recover_pharmacy_checkpoint_receipts(state, config):
    receipts = state.get("evidence_receipts", [])
    run_dir = (config or {}).get("configurable", {}).get("trace_run_dir")
    if not run_dir:
        return state, [], []
    from core.trace_recorder import get_sa_checkpointer

    run_id = (config or {}).get("configurable", {}).get("thread_id", "unknown")
    store = ReceiptStore(
        current_context(), f"{run_id}/{PHARMACY_AGENT}", receipts,
        db_path=persistent_receipt_db_path(run_dir, run_id, state.get("patient_input", "")))
    current_context()["_receipt_store"] = store
    checkpoint = get_sa_checkpointer(PHARMACY_AGENT, run_dir).get_tuple({"configurable": {
        "thread_id": f"{run_id}/{PHARMACY_AGENT}"}})
    recovered = _replay_checkpoint_read_receipts(
        store, current_context(),
        checkpoint.checkpoint.get("channel_values", {}).get("messages", [])) if checkpoint else []
    delta = _receipt_delta(store, (store.get(receipt_id) for receipt_id in recovered))
    if not recovered and not delta:
        return state, [], []
    rebound = _rebind_pharmacy_output_receipts(
        {**state, "evidence_receipts": [*receipts, *delta]},
        [*receipts, *delta], recovered)
    current_context()["_receipt_store"] = ReceiptStore(
        current_context(), f"{run_id}/{PHARMACY_AGENT}", rebound["evidence_receipts"])
    return rebound, delta, recovered


def _receipt_delta(store, admitted):
    """Merge a replay with current execution rows without duplicate channel writes."""
    if store is None:
        return []
    rows = {row["receipt_id"]: row for row in store.new_rows()}
    rows.update({row["receipt_id"]: row for row in admitted
                 if row is not None and not store.is_persisted(row["receipt_id"])})
    return list(rows.values())


def _current_pharmacy_repair_request(state, *, pending_request=False):
    """Unresolved observed pharmacy checks authorize one targeted SA submission.

    Findings are existing structured observations, not a new clinical decision.
    Open tasks, including exact negative review feedback, remain canonical.
    """
    if not (state.get("run_contract_context") or {}).get("pharmacy_review_v1"):
        return None
    latest = _latest_sa_outputs(state.get("sa_outputs", []))
    record = next((row for row in latest if row.get("agent") == PHARMACY_AGENT), {})
    if not _valid_clinical_output(record):
        return None
    current_output_id = record.get("output_id")
    reviewed_current_ids = set()
    for task in live_task_ledger(state.get("sa_revision_tasks")).values():
        review = task.get("clinical_review") or {}
        if (task.get("status") == "resolved"
                and review.get("status") == "resolved"
                and task.get("checked_output_id") == record.get("output_id")
                and task.get("checked_revision") == record.get("source_revision")):
            reviewed_current_ids.add(task.get("checked_output_id"))
    if current_output_id and current_output_id in reviewed_current_ids:
        for row in (state.get("workflow_validation") or {}).get("findings") or []:
            if row.get("owner") != PHARMACY_AGENT:
                continue
            task = (state.get("sa_revision_tasks") or {}).get(
                PHARMACY_AGENT + ":" + str(row.get("finding_id"))) or {}
            if (task.get("status") == "resolved"
                    and row.get("closure_policy", task.get("closure_policy")) != "mechanical_absence"):
                # Only disclosed clinical limitations are idempotent while their
                # true-state finding remains. A persistent mechanical defect is actionable.
                continue
    if not pending_request and any(
            task.get("status") == "awaiting_clinical_review"
            for task in open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT)):
        # Mechanical admission is not clinical closure; review this exact Output
        # before authorizing another generation.
        return None
    candidates = {}
    binding_claims = {
        (PHARMACY_AGENT, str(row.get("claim_id")))
        for row in record.get("binding_findings") or []
        if isinstance(row, dict) and row.get("claim_id")
    }
    for task in open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT):
        if task.get("status") == "blocked" or duplicate_receipt_workflow_finding(task, binding_claims):
            continue
        candidates[task["finding_id"]] = {
            "agent": PHARMACY_AGENT, "finding_id": task["finding_id"],
            "reason": task.get("description") or "Unresolved pharmacy repair task",
            "instruction": task.get("required_action") or task.get("description"),
            "target_field": task.get("target_field", ""),
            "acceptance_checks": task.get("acceptance_checks") or [],
        }
    for row in record.get("binding_findings") or []:
        finding_id = "binding_" + str(row.get("claim_id"))
        # A current binding failure is physical evidence non-replayability. An
        # old same-generation verdict cannot make that observation idempotent.
        candidates.setdefault(finding_id, {
            "agent": PHARMACY_AGENT, "finding_id": finding_id,
            "reason": row.get("reason") or "Pharmacy evidence binding is incomplete",
            "instruction": row.get("recovery") or "Use a valid executed evidence handle",
            "target_field": row.get("claim_id") or "pharmacy_citations",
        })
    for row in (state.get("workflow_validation") or {}).get("findings") or []:
        if row.get("owner") != PHARMACY_AGENT or duplicate_receipt_workflow_finding(row, binding_claims):
            continue
        key = PHARMACY_AGENT + ":" + str(row.get("finding_id"))
        task = (state.get("sa_revision_tasks") or {}).get(key) or {}
        if ((task.get("status") == "resolved"
                or (task.get("clinical_review") or {}).get("status") == "resolved")
                and task_matches_output(task, record)
                and row.get("closure_policy", task.get("closure_policy")) != "mechanical_absence"):
            # A current true-state clinical limitation is idempotent. Persistent
            # mechanical defects and every newer Output remain actionable.
            continue
        candidates.setdefault(row["finding_id"], {
                "agent": PHARMACY_AGENT, "finding_id": row["finding_id"],
                "reason": row.get("description"),
                "instruction": row.get("repair_instruction"),
                "target_field": row.get("location") or "pharmacy_assessment",
            })
    if not candidates:
        return None
    submission_rule = _pharmacy_submission_rule(
        state, record.get("output") or {}, list(candidates.values()))
    return {
        "agent": PHARMACY_AGENT, "finding_id": "pharmacy_current_findings",
        "reason": (
            f"Current pharmacy Output has {len(candidates)} unresolved structural, "
            "receipt or patient-fact finding(s)."),
        "severity": "clinical_audit",
        "target_field": "pharmacy_assessment",
        "instruction": (
            "Repair every open task and validation/binding finding against the exact current "
            "patient record and current source options. Use list_run_receipts to discover actual "
            "successful sources and fetch_evidence_receipt to read only the windows needed for the "
            "current claim; cite the exact returned evidence_handle/evidence_receipt_id values. "
            "If a source parent is missing, re-execute its real retrieval before reading it. Never "
            "invent or shorten a handle. Exact read windows are citable without completing the section; "
            "continue only when the claim needs whole-section coverage, and preserve partial_content. "
            "Do not reread old windows to assemble citations. " + submission_rule + " " +
            "Use verbatim patient source_quote substrings "
            "(Unicode whitespace differences are accepted). Python derives "
            "fulfilled/not_attempted/attempted_failed/partial_content/blocked_by_policy states "
            "from actual execution receipts; do not write or overwrite those machine fields and "
            "never mark an obligation not_applicable to bypass it. An obligation genuinely outside "
            "the current source options may be removed only in an output-wide obligation replacement, "
            "with limitations naming its ID, explicit withdrawal, clinical reason and remaining "
            "limitation/next step; source-matched obligations must be retained. Do not convert an "
            "honest not_attempted disclosure into an invented retrieval status. Supplement, qualify or "
            "withdraw unsupported claims rather than claiming verification. A fresh Output is only "
            "a submission for exact independent clinical review, not self-approval."
        ),
        "acceptance_checks": [],
    }


def _scan_sa_evidence_coverage(state: MDTState) -> list[str]:
    """Return heuristic SA evidence-coverage signals for orchestrator review."""
    invoked = list(dict.fromkeys(
        list(state.get("stage_1_agents", []) or []) + list(state.get("stage_2_agents", []) or [])
    ))
    latest = _latest_sa_outputs(state.get("sa_outputs", []))
    all_records = {
        e.get("agent"): e
        for e in latest
        if isinstance(e, dict) and e.get("agent")
    }
    records = {
        agent: record for agent, record in all_records.items()
        if _valid_clinical_output(record)
    }

    signals: list[str] = []
    for record in all_records.values():
        for finding in record.get('binding_findings', []):
            if isinstance(finding, dict):
                signals.append(f"{record['agent']}: claim {finding['claim_id']} {finding['reason']}; {finding['recovery']}")
    if (state.get("run_contract_context") or {}).get("pharmacy_review_v1"):
        for row in (state.get("workflow_validation") or {}).get("findings", []):
            signals.append(f"{row['owner']}: {row['description']}; {row['repair_instruction']}")
        for record in all_records.values():
            if record.get("agent") == PHARMACY_AGENT and _valid_clinical_output(record):
                for row in ((record.get("output") or {}).get("pharmacy_assessment") or {}).get("findings", []):
                    signals.append(f"{row['owner']}: [Pharmacy clinical finding] {row['description']}; {row['repair_instruction']}")
    patient_input = state.get("patient_input", "")
    outputs_by_agent = {
        agent: (record.get("output") or {})
        for agent, record in records.items()
        if isinstance(record, dict)
    }
    patient_context_keys = _infer_patient_tumor_context_keys(patient_input, outputs_by_agent)
    alternate_context_allowed = _allows_alternate_tumor_context(patient_input)

    def add(agent: str, reason: str) -> None:
        signals.append(f"{agent}: {reason}")

    molecular_agent = "molecular-pathology-specialist"
    molecular = records.get(molecular_agent)
    if molecular_agent in invoked and molecular:
        output = molecular.get("output") or {}
        if not output.get("kdp_votes"):
            add(
                molecular_agent,
                "structured output is missing kdp_votes; MolecularOutput should vote on molecular_testing_need and systemic_therapy_class where applicable",
            )
        if _has_explicit_biomarker(patient_input):
            if _tool_call_count(molecular, "oncokb_query_skill") == 0:
                add(
                    molecular_agent,
                    "explicit biomarker detected in patient record but no OncoKB tool call was made",
                )
            if _citation_count(output, ["molecular_citations"]) == 0:
                add(
                    molecular_agent,
                    "explicit biomarker detected but molecular_citations is empty",
                )
        else:
            molecular_evidence_calls = (
                _tool_call_count(molecular, "search_evidence")
                + _tool_call_count(molecular, "fetch_evidence_passage")
                + _tool_call_count(molecular, "pubmed_search_skill")
            )
            if molecular_evidence_calls == 0:
                add(
                    molecular_agent,
                    "no explicit actionable biomarker detected but no guideline/PubMed testing-recommendation evidence was collected",
                )
            if output.get("further_testing_required") and _citation_count(output, ["molecular_citations"]) == 0:
                add(
                    molecular_agent,
                    "further molecular testing required but molecular_citations does not support testing priorities",
                )
        for call in _oncokb_tool_calls(molecular):
            tumor_type = call.get("tumor_type")
            if tumor_type and not _tumor_type_matches_patient_context(tumor_type, patient_context_keys):
                if not alternate_context_allowed:
                    add(
                        molecular_agent,
                        (
                            "oncokb_query_skill used a non-patient tumor_type "
                            f"'{tumor_type}' for {call.get('gene') or 'unknown gene'} {call.get('alteration') or ''}; "
                            "revise to the diagnosed/pathology-confirmed tumor context or classify it as "
                            "comparator_not_applicable outside patient-specific therapy evidence"
                        ),
                    )
        for reason in _therapy_option_context_signals(output, patient_context_keys):
            add(molecular_agent, reason)

        molecular_drug_calls = [
            call for call in _drug_specific_tool_calls(molecular)
            if call["tool"] == "drug_label_lookup_skill"
        ]
        molecular_drug_names = _therapy_option_drug_names(output)
        unmatched_molecular_drugs = [
            f"{call['tool']}({call['drug']})"
            for call in molecular_drug_calls
            if not _drug_matches_candidate(call["drug"], molecular_drug_names)
        ]
        if unmatched_molecular_drugs:
            add(
                molecular_agent,
                (
                    "drug_label_lookup_skill calls are not tied to therapy_options, "
                    "drug_safety_disclosures.query_basis, or local_rejected_alternatives: "
                    f"{'; '.join(unmatched_molecular_drugs[:5])}. Remove unrelated label evidence "
                    "or classify it as patient_specific_option/rejected_resistance/testing_contingent with a patient-specific basis"
                ),
            )

    if (state.get("run_contract_context") or {}).get("systemic_contract_v2"):
        record = records.get("primary-oncology-specialist")
        if record:
            for gap in systemic_gaps(record.get("output") or {}):
                add("primary-oncology-specialist", "[systemic decision contract] " + gap)

    minimum_citations = {
        "primary-oncology-specialist": 6,
        "radiation-oncology-specialist": 2,
        "neurosurgery-specialist": 2,
    }
    citation_fields = {
        "primary-oncology-specialist": ["oncology_citations", "drug_safety_disclosures", "clinical_trial_options"],
        "radiation-oncology-specialist": ["radiation_citations"],
        "neurosurgery-specialist": ["surgical_rationale", "neurosurgery_citations"],
    }
    for agent, minimum in minimum_citations.items():
        if agent not in invoked:
            continue
        record = records.get(agent)
        if not record:
            continue
        tool_count = _tool_call_count(record)
        output = record.get("output") or {}
        fields = citation_fields.get(agent, [])
        citation_count = _citation_count(output, fields)
        expected = min(minimum, tool_count)
        if tool_count >= 2 and citation_count < expected:
            add(
                agent,
                f"{tool_count} evidence tool calls but only {citation_count} structured citations; expected at least {expected}",
            )
        rejected = output.get("local_rejected_alternatives")
        if isinstance(rejected, list) and rejected:
            rejected_coverage_floor = min(len(rejected), 2)
            if citation_count < rejected_coverage_floor:
                add(
                    agent,
                    f"{len(rejected)} rejected alternatives but citations do not cover the rejected alternatives",
                )

        if agent == "radiation-oncology-specialist":
            regimens = output.get("recommended_regimens") or []
            has_wbrt_30_10 = any(
                isinstance(regimen, dict)
                and str(regimen.get("modality", "")).lower() == "wbrt"
                and float(regimen.get("total_dose_gy") or 0) == 30.0
                and int(regimen.get("fractions") or 0) == 10
                for regimen in regimens
            )
            has_wbrt_dose_citation = any(
                "wbrt" in (blob := _citation_text_blob(c))
                and "30" in blob
                and "10" in blob
                for c in _iter_output_citations(output, ["radiation_citations"])
            )
            if has_wbrt_30_10 and not has_wbrt_dose_citation:
                add(
                    agent,
                    "recommended_regimens includes WBRT 30 Gy/10 fractions but radiation_citations do not contain a WBRT dose citation",
                )

        if agent in {"primary-oncology-specialist", "molecular-pathology-specialist"}:
            label_calls = _tool_call_count(record, "drug_label_lookup_skill")
            citation_blob = "\n".join(_citation_text_blob(c) for c in _iter_output_citations(output, fields))
            label_citations = citation_blob.count("drug_label_lookup_skill")
            if label_calls >= 2 and label_citations < min(label_calls, 2):
                add(
                    agent,
                    f"{label_calls} drug_label_lookup_skill calls but only {label_citations} structured drug-label citation(s); safety/monitoring evidence may be under-carried",
                )

        if agent == "primary-oncology-specialist":
            drug_calls = _drug_specific_tool_calls(record)
            candidate_names = _candidate_drug_names(output)
            if drug_calls and not candidate_names:
                add(
                    agent,
                    (
                        "drug-specific evidence tools were called but output.candidate_drug_list is empty; "
                        "the SA should revise with patient-specific drug candidates and source_type/source_detail "
                        "instead of relying on hidden reasoning"
                    ),
                )
            elif drug_calls and candidate_names:
                unmatched = [
                    f"{call['tool']}({call['drug']})"
                    for call in drug_calls
                    if not _drug_matches_candidate(call["drug"], candidate_names)
                ]
                if unmatched:
                    add(
                        agent,
                        (
                            "drug-specific tool calls are not represented in candidate_drug_list: "
                            f"{'; '.join(unmatched[:5])}. Treat as a contract violation unless the "
                            "SA revises the candidate list with an auditable patient-specific source or "
                            "removes the irrelevant drug evidence"
                        ),
                    )

    return signals


def _merge_preflight_revision_requests(state: MDTState, proposed_requests=()):
    requests = []
    identities = set()
    stable = _stable_pharmacy_execution(state)
    for request in state.get("sa_revision_requests") or []:
        if not isinstance(request, dict) or not request.get("agent"):
            continue
        graph_owned = stable and request.get("request_origin") == "graph"
        if request.get("severity") != "hard" and not graph_owned:
            continue
        identity = ((request["agent"], request["finding_id"])
                    if request.get("finding_id") else None)
        if identity is not None:
            if identity in identities:
                continue
            identities.add(identity)
        requests.append(deepcopy(request))
    for request in proposed_requests:
        identity = ((request["agent"], request["finding_id"])
                    if request.get("finding_id") else None)
        if identity is not None:
            if identity in identities:
                continue
            identities.add(identity)
        requests.append(request)
    return requests


def node_orchestrator_sa_preflight_review(state: MDTState):
    """Orchestrator-owned preflight review of SA diligence before synthesis.

    Python only scans for suspicious evidence-coverage patterns. The
    orchestrator has authority to decide whether a signal is a false positive,
    whether a targeted SA revision is worth spending one of the remaining
    revision passes, or whether the workflow should continue with warnings.
    Current pharmacy findings are already observed defects, not scanner hunches.
    Incoming hard structural repairs and stable graph-owned upstream repairs remain
    graph-owned; the LLM can only add requests.
    """
    source_context = pharmacy_source_context(
        _latest_sa_outputs(state.get("sa_outputs", [])), state.get("patient_input", ""))
    if source_context.get("source_option_errors"):
        validation = state.get("workflow_validation") or {}
        source_requests = _workflow_source_repair_requests(validation)
        if not source_requests:
            source_requests = _workflow_source_repair_requests(_current_pharmacy_findings(state))
        source_requests = _stable_graph_revision_requests(state, source_requests)
        requests = _merge_preflight_revision_requests(state, source_requests)
        return {
            "sa_evidence_density_passed": True,
            "sa_evidence_density_errors": [],
            "sa_evidence_density_warnings": list(source_context["source_option_errors"]),
            "sa_preflight_warnings": list(source_context["source_option_errors"]),
            "sa_evidence_review_decision": {
                "scanner_false_positive": False, "continue_pipeline": True,
                "rationale": "Repair source option identity before any pharmacy generation.",
                "revision_requests": requests,
            },
            "sa_preflight_decision": {
                "scanner_false_positive": False, "continue_pipeline": True,
                "rationale": "Source identity repair must complete and rebuild pharmacy context first.",
                "revision_requests": requests,
            },
            "sa_revision_requests": requests,
            "messages": [SystemMessage(content=(
                "[Source Identity Repair] Defer pharmacy repair/generation until the source-owned "
                "option identity is fixed and its review context is rebuilt."))],
        }
    tasks = open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT)
    prior = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                  if row.get("agent") == PHARMACY_AGENT), None)
    if (not _stable_pharmacy_execution(state) and tasks
            and all(eligible_pharmacy_patch_task(task, prior) for task in tasks)):
        # Binding/verbatim repairs are local execution corrections, not a reason
        # to regenerate the entire clinical review. Other findings still block
        # this shortcut and retain the ordinary bounded SA repair path.
        return {
            "sa_evidence_density_passed": True,
            "sa_evidence_density_errors": [],
            "sa_evidence_density_warnings": [],
            "sa_preflight_warnings": [],
            "sa_revision_requests": _merge_preflight_revision_requests(state),
            "sa_evidence_review_decision": {
                "scanner_false_positive": False, "continue_pipeline": True,
                "rationale": "Only local evidence identity/verbatim findings; patch each and independently review.",
                "revision_requests": [],
            },
            "sa_preflight_decision": {
                "scanner_false_positive": False, "continue_pipeline": True,
                "rationale": "Local evidence patch path preserves all other findings.",
                "revision_requests": [],
            },
            "messages": [SystemMessage(content=(
                "[Pharmacy Local Patch] Evidence identity or verbatim repairs only; no whole clinical rewrite."))],
        }
    pharmacy_repair = _current_pharmacy_repair_request(state)
    if pharmacy_repair is not None:
        print("🔎 [SA Evidence Coverage Scan] Current pharmacy findings require a bounded submission.")
        return {
            "sa_evidence_density_passed": True,
            "sa_evidence_density_errors": [],
            "sa_evidence_density_warnings": [pharmacy_repair["reason"]],
            "sa_preflight_warnings": [pharmacy_repair["reason"]],
            "sa_evidence_review_decision": {
                "scanner_false_positive": False, "continue_pipeline": True,
                "rationale": pharmacy_repair["reason"],
                "revision_requests": [pharmacy_repair],
            },
            "sa_preflight_decision": {
                "scanner_false_positive": False, "continue_pipeline": True,
                "rationale": pharmacy_repair["reason"],
                "revision_requests": [pharmacy_repair],
            },
            "sa_revision_requests": _merge_preflight_revision_requests(state, [pharmacy_repair]),
            "messages": [SystemMessage(content=(
                "[Pharmacy Repair] Current observed findings routed to bounded SA submission; "
                "independent exact-generation clinical review remains required."))],
        }

    signals = _scan_sa_evidence_coverage(state)
    print(f"🔎 [SA Evidence Coverage Scan] {'CLEAR' if not signals else 'SIGNALS'}")
    if signals:
        for signal in signals:
            print(f"  ⚠️ {signal}")
    for task in open_tasks(state.get("sa_revision_tasks")):
        # Bound the reviewer rationale the same way the SA repair prompt does
        # (unbounded auditor prose can otherwise dominate this signal list).
        bounded = revision_task_instructions([task])
        signals.append(f"Unclosed repair {task['finding_id']} owner={task['owner']} status={task['status']}: "
                       + bounded)

    if not signals and not (state.get("run_contract_context") or {}).get("pharmacy_review_v1"):
        return {
            "sa_evidence_density_passed": True,
            "sa_evidence_density_errors": [],
            "sa_evidence_density_warnings": [],
            "sa_preflight_warnings": [],
            "sa_evidence_review_decision": {
                "scanner_false_positive": False,
                "continue_pipeline": True,
                "rationale": "No scanner signals.",
                "revision_requests": [],
            },
            "sa_preflight_decision": {
                "scanner_false_positive": False,
                "continue_pipeline": True,
                "rationale": "No scanner signals.",
                "revision_requests": [],
            },
            "sa_revision_requests": _merge_preflight_revision_requests(state),
            "messages": [SystemMessage(content="[Orchestrator SA Preflight Review] No scanner signals.")],
        }

    latest_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    compact_outputs = []
    for record in latest_outputs:
        output = (record.get("output") or {}) if _valid_clinical_output(record) else {}
        if output:
            output = project_stage1_output_for_downstream(output)
        compact_outputs.append({
            "agent": record.get("agent"),
            "status": record.get("status"),
            "tool_calls_made": record.get("tool_calls_made", []),
            "output": output if output else _clinical_output_unavailability(record),
        })

    skill_content = _required_skill_content(
        "skills_orchestrator/sa_preflight_review_skill/SKILL.md")

    llm = get_brain_client_langchain()
    structured_llm = llm.with_structured_output(SAEvidenceReviewDecision)
    revision_usage = _sa_revision_usage(state)
    prompt = (
        f"{skill_content}\n\n"
        "You are the MDT Orchestrator performing a preflight review of specialist-agent diligence "
        "before final MDT synthesis.\n"
        "The automated scanner signals below are only heuristics and may be wrong. You have highest "
        "clinical authority over whether those heuristic signals require revision or continue with warnings. "
        "You cannot withdraw an executor-confirmed hard structural repair or a stable graph-owned "
        "upstream repair; Python preserves those requests and merges any additional requests you make.\n\n"
        "You have at most 2 base targeted SA revision passes (plus one reserved pass Python grants "
        "only for tasks with a negative clinical review); pharmacy runs reserve one for formal audit. Spend a "
        "revision only when it materially improves clinical reliability. If a signal is a false "
        "positive or the SA already provides adequate reasoning, continue without revision.\n\n"
        "System boundary: code can detect suspicious patterns and prevent infinite consumption, but "
        "clinical adequacy and revision direction belong to you.\n\n"
        "Decide whether each signal is a real SA revision need or a system false positive.\n"
        "If revision is needed, write a precise, clinically actionable instruction for the named SA. "
        "Tell the SA what evidence path to revisit, what structured CitedClaim coverage to add, and "
        "what uncertainty to preserve if no evidence exists.\n"
        "If the SA output is already adequate, return no revision request and explain that the signal "
        "was a false positive.\n\n"
        "Do not request revision merely to increase citation count. Request revision only when the "
        "reportable clinical reasoning is materially under-supported or a required lookup appears missing.\n\n"
        "Do not stop the pipeline from this preflight review. Even severe SA defects should be "
        "handled by targeted revision while budget remains, or by continuing with explicit warnings "
        "when revision budget is exhausted. Use continue_pipeline=false only as a non-routing severity "
        "signal; Python will not terminate here.\n\n"
        f"Remaining base SA revision passes: {max(0, SA_REVISION_BUDGET - revision_usage['base'])} "
        f"of {SA_REVISION_BUDGET}. Remaining reviewed-task passes: "
        f"{max(0, SA_REVIEWED_REVISION_BUDGET - revision_usage['reviewed'])}; Python grants that one "
        f"only to the exact owner/finding with a negative clinical review.\n\n"
        f"Remaining preflight passes: {max(0, SA_PREFLIGHT_REVISION_BUDGET - (state.get('sa_preflight_revision_count', 0) or 0))}.\n"
        f"{temporal_context(state.get('run_contract_context'))}\n"
        f"Patient record:\n{state.get('patient_input', '')}\n\n"
        f"Scanner signals:\n{json.dumps(signals, ensure_ascii=False, indent=2)}\n\n"
        "Latest SA outputs (long source summaries are bounded previews; this direct review cannot "
        "execute read_request and must not treat preview truncation as missing evidence):\n"
        f"{json.dumps(compact_outputs, ensure_ascii=False, indent=2)}"
    )

    try:
        decision = _invoke_llm_with_retry(structured_llm.invoke, [
            SystemMessage(content=prompt),
            HumanMessage(content=(
                "Review SA diligence before MDT synthesis. Return targeted SA revision requests only if "
                "genuinely needed; otherwise mark scanner signals as false positives and continue."
            )),
        ], node_label="node_orchestrator_sa_preflight_review")
        decision_dict = decision.model_dump() if hasattr(decision, "model_dump") else dict(decision)
    except Exception as e:
        decision_dict = {
            "scanner_false_positive": False,
            "continue_pipeline": True,
            "rationale": (
                f"Orchestrator SA preflight review failed ({e.__class__.__name__}: {e}). "
                "Proceeding without preflight-triggered SA revision to avoid code-level shutdown."
            ),
            "revision_requests": [],
        }

    revision_requests = []
    for req in decision_dict.get("revision_requests") or []:
        if not isinstance(req, dict) or not req.get("agent"):
            continue
        revision_requests.append({
            **req,
            "agent": req.get("agent"),
            "reason": req.get("reason", "orchestrator evidence review requested revision"),
            "severity": "orchestrator_review",
            "instruction": req.get("instruction", ""),
        })

    revision_requests = _merge_preflight_revision_requests(state, revision_requests)
    print(
        "🧭 [Orchestrator SA Preflight Review] "
        f"{len(signals)} signal(s), {len(revision_requests)} revision request(s), "
        f"continue={decision_dict.get('continue_pipeline', True)}."
    )
    msg = SystemMessage(content=(
        "[Orchestrator SA Preflight Review] "
        f"rationale={decision_dict.get('rationale', '')}; "
        f"continue_pipeline={decision_dict.get('continue_pipeline', True)}; "
        f"revision_requests={json.dumps(revision_requests, ensure_ascii=False)}"
    ))
    return {
        "sa_evidence_density_passed": True,
        "sa_evidence_density_errors": [],
        "sa_evidence_density_warnings": signals,
        "sa_preflight_warnings": signals,
        "sa_evidence_review_decision": decision_dict,
        "sa_preflight_decision": decision_dict,
        "sa_revision_requests": revision_requests,
        "messages": [msg],
    }


def _report_execution_retryable(execution: Dict[str, Any]) -> bool:
    """Use the original failure classification, not a redacted error receipt.

    Transient transport failures, provider output-length truncation and
    schema-contract validation failures all have a deterministic one-shot
    recovery: resend or regenerate from current sources with concise wording or
    the exact field-level contract errors attached. Auth, JSON-shape and
    unknown failures stay non-retryable.

    `entry_retry_authorized` is the loop bound: a receipt stamped True was
    generated by a request that already ran under a retry authorization, so
    its failure consumed that lineage's only retry. A fresh failure after a
    completed request (flag False) can still earn its own single retry even
    when the cumulative transport_retry_attempt counter is nonzero.
    """
    if execution.get('retryable') is not True:
        return False
    if execution.get('entry_retry_authorized') is True:
        return False
    return execution.get('error_kind') in (
        'structured_report_transport_failure', 'structured_report_output_truncated',
        'structured_report_contract_failure')


def _report_execution_retry_authorized(
    state: MDTState, execution: Dict[str, Any],
) -> bool:
    """Accept one authorization bound to this exact incomplete request."""
    decision = state.get('failure_arbitration_decision') or {}
    return (
        execution.get('status') == 'incomplete'
        and decision.get('failure_stage') == 'report_execution'
        and decision.get('action') == 'revise_report'
        and isinstance(execution.get('request_id'), str)
        and bool(execution.get('request_id'))
        and decision.get('request_id') == execution.get('request_id')
        and decision.get('transport_retry_attempt')
            == int(execution.get('transport_retry_attempt') or 0) + 1
    )


def _report_execution_retry_pending(
    state: MDTState, execution: Dict[str, Any],
) -> bool:
    """Keep an authorization until its next report execution receipt."""
    decision = state.get('failure_arbitration_decision') or {}
    return (
        execution.get('status') == 'incomplete'
        and decision.get('failure_stage') == 'report_execution'
        and decision.get('action') == 'revise_report'
        and isinstance(execution.get('request_id'), str)
        and bool(execution.get('request_id'))
        and decision.get('request_id') == execution.get('request_id')
        and decision.get('transport_retry_attempt')
            == execution.get('transport_retry_attempt')
    )


def _bounded_schema_remediation(parsing_error: Any, *, max_chars: int = 1600) -> str:
    """Project a schema ValidationError into a model-facing fix list.

    Only Pydantic ValidationError (a contract failure on otherwise complete
    model output) is classified here. Its `errors()` entries carry loc/msg
    tuples that let the next request fix the exact fields — the Case21
    failure mode where a Gate-1 rewrite dropped `fact_ref` from four
    regimen components. Other parse failures (JSON shape, unknown tools,
    OutputParserException) return an empty string and stay
    non-retryable contract-unknown failures.

    Only `loc` and `msg` are projected (never `input_value` reprs), and both
    caps are enforced, but `msg` can echo model-authored content through
    repo validators — the same envelope as the existing remediation_block.
    """
    if not isinstance(parsing_error, ValidationError):
        return ''
    lines = []
    for entry in parsing_error.errors()[:12]:
        loc = '.'.join(str(part) for part in entry.get('loc') or [])
        msg = str(entry.get('msg') or '')
        lines.append(f"  - {loc}: {msg}" if loc else f"  - {msg}")
    body = '\n'.join(lines) or f"  - {parsing_error}"
    if len(body) > max_chars:
        body = body[:max_chars] + '\n  - …(additional schema errors truncated)'
    return body


def _report_execution_failure_receipt(
    report_request_receipt: Dict[str, Any], *, retryable: bool = False,
    transport_retry_attempt: int = 0,
    entry_retry_authorized: bool = False,
    revision_feedback: Dict[str, Any] | None = None,
    revision_baseline: Dict[str, Any] | None = None,
    previous_report_audit: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Keep routing classification separate from sensitive provider diagnostics.

    entry_retry_authorized records whether THIS request already ran under a
    retry authorization (one was pending for the previous request when the
    LLM call was made). A failing receipt with that flag has consumed its
    lineage's only retry and can never earn another one.
    """
    return {
        'status': 'incomplete', 'stage': 'node_orchestrator_review',
        'error_kind': report_request_receipt['error_kind'],
        'error_type': report_request_receipt.get('error_type'),
        'retryable': retryable,
        'request_id': report_request_receipt['request_id'],
        'transport_retry_attempt': transport_retry_attempt,
        'entry_retry_authorized': entry_retry_authorized,
        'request_receipt_batch_id': 'orchestrator_final_report',
        'schema_remediation': report_request_receipt.get('schema_remediation', ''),
        **({'claim_remediation': deepcopy(report_request_receipt['claim_remediation'])}
           if report_request_receipt.get('claim_remediation') is not None else {}),
        **({'unapplied_claim_revision_ids': list(
            report_request_receipt['unapplied_claim_revision_ids'])}
           if report_request_receipt.get('unapplied_claim_revision_ids') is not None else {}),
        **({'deterministic_claim_revision_ids': list(
            report_request_receipt['deterministic_claim_revision_ids'])}
           if report_request_receipt.get('deterministic_claim_revision_ids') is not None else {}),
        **({'revision_feedback': deepcopy(revision_feedback)}
           if revision_feedback is not None else {}),
        **({'revision_baseline': deepcopy(revision_baseline)}
           if revision_baseline is not None else {}),
        **({'previous_report_audit': deepcopy(previous_report_audit)}
           if previous_report_audit is not None else {}),
    }


def _infer_failure_stage(state: MDTState) -> str:
    """Identify the newest actionable failure, not an already admitted upstream one.

    Once Gate 1 has been admitted, an unchanged incomplete audit cannot demote
    a subsequent Gate 3 failure back to Gate 1. Its unresolved evidence status
    remains in state and final artifact checks; it is not silently cleared.
    """
    if _unavailable_current_clinical_outputs(state):
        # A previous report can remain in state while quality repairs run. Its
        # presence must never demote a newly failed source generation to a
        # report-rewrite decision or allow another paid report/audit cycle.
        return "sa_completion"
    execution = state.get("report_execution_receipt") or {}
    if not state.get("final_report") and execution.get("status") == "incomplete":
        # This is a transport/structured-output execution failure, not a
        # clinical Gate 1 judgment. Only a fresh transient receipt can retry.
        return "report_execution"
    if state.get("gate_3_passed") is False:
        return "gate_3"
    if _duration_handoff_requests(state) or _source_repair_requests(state):
        return "clinical_source_repair"
    if state.get("gate_2_passed") is False:
        return "gate_2"
    if state.get("inline_citation_audit_passed") is False:
        return "inline_citation_audit"
    if state.get("gate_1_passed") is False:
        return "gate_1"
    if not state.get("final_report") and state.get("sa_completion_passed") is False:
        return "sa_completion"
    return "unknown"


def _bounded_arbitration_value(value, *, max_chars=1600, max_items=30):
    """Project audit/gate context without replaying full prompts or reports.

    Full audit request receipts stay in their trace for physical replay. The
    arbitrator needs exact errors and task identities, not another copy of the
    patient record and report embedded in every per-claim prompt.
    """
    if isinstance(value, dict):
        return {str(key): _bounded_arbitration_value(item, max_chars=max_chars, max_items=max_items)
                for key, item in list(value.items())[:max_items]}
    if isinstance(value, (list, tuple)):
        return [_bounded_arbitration_value(item, max_chars=max_chars, max_items=max_items)
                for item in list(value)[:max_items]]
    if isinstance(value, str):
        return value if len(value) <= max_chars else value[:max_chars] + "…[truncated; full value remains in trace]"
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:max_chars]


def _failing_audit_findings(audit, report=None):
    """Per-claim findings that the deterministic SCR/EGR computation fails.

    Mirrors the authoritative supported() semantics in
    skills/evidence_reliability/scripts/report.py: a claim is supported only
    when support_consistency is True AND semantic_support_status == 'direct'
    AND patient_applicability is applicable/extrapolated. Anything else
    (uncertain semantics, not-applicable patients, string aliases that coerce
    to False) drives the SCR numerator down and must therefore be visible to
    the arbitrator first — an invisible failure row is exactly the Case21
    pathology, whatever enum produced it. Deterministic physical failures are also
    visible: external claims need valid execution receipts and patient observations
    need valid patient-record attribution. The model's physical opinion does not
    override either result; semantic-support judgments remain independent.
    """
    findings = audit.get('audit_findings') if isinstance(audit, dict) else None
    if not isinstance(findings, list):
        return []
    claims_by_id = {
        claim.get('claim_id'): claim
        for claim in (report.get('claim_citations') or [])
        if isinstance(claim, dict)
    } if isinstance(report, dict) else {}
    failing = []
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        support = _coerce_finding_flag(
            finding.get('support_consistency'), _SUPPORT_CONSISTENCY_ALIASES)
        semantic = finding.get('semantic_support_status')
        applicability = finding.get('patient_applicability')
        supported = (support is True and semantic == 'direct'
                     and applicability in {'applicable', 'extrapolated'})
        claim = claims_by_id.get(finding.get('claim_id'))
        physical = _coerce_finding_flag(
            finding.get('physical_traceability'), _PHYSICAL_TRACEABILITY_ALIASES)
        physical_failed = (
            not isinstance(claim, dict) or claim.get('verified') is not True
            if isinstance(report, dict)
            else physical is False
        )
        if not supported or physical_failed:
            failing.append(finding)
    return failing


def _bounded_arbitration_audit(audit, report=None):
    if not isinstance(audit, dict):
        return _bounded_arbitration_value(audit)
    projected = {key: _bounded_arbitration_value(value)
                 for key, value in audit.items()
                 if key != 'audit_request_receipts'}
    # Failing per-claim judgments drive the routing decision, so they are
    # projected first and never displaced by passing findings under the
    # item cap (Case21: 10 of 18 SCR-failing claims were invisible to the
    # arbitrator because the cap kept the first 30 rows in original order).
    # The failing rows are selected from the ORIGINAL findings (before the
    # generic list cap discards a tail) and re-projected individually.
    failing = [finding for finding in _failing_audit_findings(audit, report)
               if isinstance(finding, dict)]
    if failing:
        keys = ('claim_id', 'claim', 'citation', 'semantic_support_status',
                'patient_applicability', 'physical_replay_status', 'audit_comments',
                'support_consistency', 'physical_traceability', 'ebm_level_correctness')
        failing_rows = [{key: _bounded_arbitration_value(finding.get(key))
                         for key in keys if finding.get(key) is not None}
                        for finding in failing[:30]]
        passing_count = 30 - len(failing_rows)
        projected['audit_findings'] = (
            failing_rows + [row for row in (projected.get('audit_findings') or [])
                            if isinstance(row, dict)
                            and row.get('claim_id') not in
                            {row_.get('claim_id') for row_ in failing_rows}][:passing_count])
        projected['audit_findings_projection'] = (
            'Judged-failing claims are listed first (bounded to 30 failing rows); '
            'the remaining budget is filled with passing findings. Full findings '
            'remain in the audit trace.')
    receipts = audit.get('audit_request_receipts') or []
    projected['audit_request_receipts'] = [{
        key: _bounded_arbitration_value(receipt.get(key))
        for key in ('batch_id', 'status', 'error', 'claim_ids', 'repair_attempt',
                    'identity_repair_attempted', 'repair_scope', 'initial_identity_error',
                    'output_contract')
        if key in receipt
    } for receipt in receipts if isinstance(receipt, dict)]
    projected['audit_request_receipt_storage'] = 'Full role-separated prompts remain only in the audit trace.'
    return projected


def _required_skill_content(relative_path):
    skill_path = Path(__file__).resolve().parent.parent / relative_path
    content = skill_path.read_text(encoding="utf-8")
    if not content.strip():
        raise RuntimeError(f"Required skill is empty: {skill_path}")
    return content


def _bounded_report_for_arbitration(report_json):
    """Give the arbitrator report claims/structure, not full citation bodies."""
    try:
        report = json.loads(report_json or '{}')
    except (ValueError, TypeError):
        return {'available': False, 'parse_error': 'final_report is not valid JSON'}
    if not report:
        return {'available': False}
    summary = {key: _bounded_arbitration_value(value, max_chars=800, max_items=20)
               for key, value in report.items() if key != 'claim_citations'}
    summary['claim_citations'] = [{
        key: _bounded_arbitration_value(claim.get(key), max_chars=500)
        for key in ('claim_id', 'claim', 'citation', 'evidence_level', 'verified')
    } for claim in report.get('claim_citations') or [] if isinstance(claim, dict)]
    return summary


def node_orchestrator_failure_arbitration(state: MDTState):
    """Orchestrator arbitration after normal retry budgets are exhausted."""
    failure_stage = _infer_failure_stage(state)
    arbitration_count = (state.get("failure_arbitration_count", 0) or 0) + 1
    stage_counts = _arbitration_stage_counts(state)
    stage_count = stage_counts.get(failure_stage, 0) + 1
    stage_counts[failure_stage] = stage_count
    budget_metadata = {
        "failure_arbitration_stage_counts": stage_counts,
        "failure_arbitration_stage_count": stage_count,
    }

    if (failure_stage != 'report_execution'
            and (failure_stage == 'sa_completion' or not state.get("final_report"))
            and not (failure_stage in {'clinical_source_repair', 'sa_completion'}
                     and _stable_pharmacy_stop_required(state))):
        # A completed-but-unbound pharmacy revision belongs to the stable
        # source stop below. No report yet does not mean SA execution failed.
        # A formal source error already names its owner and executable repair.
        # Do not ask an arbitrator to rediscover that routing task or omit it.
        latest_records = {row.get("agent"): row
                          for row in _latest_sa_outputs(state.get("sa_outputs", []))}
        candidates = [{
            "agent": row["agent"],
            "reason": row.get("error_message") or row.get("error_type"),
            "error_type": row.get("error_type"),
        } for row in latest_records.values() if row.get("error_type") in {
            "SystemicContractValidationError", "PharmacyContractValidationError",
            "SchemaContractValidationError"}]
        requests, _ = _authorized_sa_revision_requests({
            **state, "sa_revision_requests": candidates})
        recovery_plan = (_bounded_schema_recovery_plan({
            **state, "sa_revision_requests": candidates,
            "failure_arbitration_decision": {"action": "revise_sa"}})
            if candidates and not requests else {"authorized": False, "requests": []})
        budget_open = _sa_revision_budget_allows(state)
        if requests:
            action = "revise_sa"
            rationale = ("The recorded formal Output error has an authorized targeted revision; "
                         "reuse existing evidence without restarting retrieval.")
        elif recovery_plan["authorized"]:
            requests = recovery_plan["requests"]
            action = "revise_sa"
            rationale = "One bounded execution-only schema repair is authorized for the recorded formal Output error."
        else:
            action = "stop"
            rationale = ("No executable formal source repair was identified." if budget_open else
                         "SA execution is incomplete and its bounded repair budget is exhausted.")
        if requests or not budget_open:
            print(f"🧭 [Failure Arbitration] stage={failure_stage}, action={action}, "
                  f"deterministic_execution_recovery={bool(requests)}.")
            return {
                "failure_arbitration_count": arbitration_count,
                **budget_metadata,
                "failure_arbitration_decision": {
                    "failure_stage": failure_stage, "action": action,
                    "rationale": rationale, "warning_disclosure": "",
                    "report_revision_instruction": "", "revision_requests": requests,
                },
                "failure_arbitration_warning": "",
                "sa_revision_requests": requests,
                "messages": [SystemMessage(content=(
                    f"[Failure Arbitration] Deterministic execution decision: {action}; {rationale}"))],
            }

    if _stable_pharmacy_stop_required(state):
        rationale = ("Stable pharmacy execution used its one revision and is no longer current "
                     "or has unresolved findings. Further pharmacy or upstream generation cannot "
                     "produce a current final report without another pharmacy revision; stop "
                     "without purchasing a revision that cannot close the source snapshot.")
        return {
            "failure_arbitration_count": arbitration_count,
            **budget_metadata,
            "failure_arbitration_decision": {
                "failure_stage": failure_stage, "action": "stop",
                "rationale": rationale, "warning_disclosure": "",
                "report_revision_instruction": "", "revision_requests": [],
            },
            "failure_arbitration_warning": "", "sa_revision_requests": [],
            "messages": [SystemMessage(content=(
                "[Failure Arbitration] Stable pharmacy path exhausted; bounded stop without SA generation."))],
        }

    execution = state.get('report_execution_receipt') or {}
    if (failure_stage == 'report_execution'
            and not state.get('final_report') and execution.get('status') == 'incomplete'):
        # A missing report is never a clinical quality decision. Retry only an
        # explicitly transient transport failure once; parser/auth/shape errors
        # stop deterministically without purchasing a clinical arbitration call.
        # The transport_retry_attempt bound in _report_execution_retryable is
        # the loop brake: each retry is authorized against a pre-retry failure
        # (attempt=0 for that request lineage), so a failure that survives its
        # own retry cannot mint a second authorization.
        transport_retry = (
            isinstance(execution.get('request_id'), str)
            and bool(execution.get('request_id'))
            and not _report_execution_retry_authorized(state, execution)
            and not _report_execution_retry_pending(state, execution)
            and _report_execution_retryable(execution))
        action = 'revise_report' if transport_retry else 'stop'
        if transport_retry and execution.get('error_kind') == 'structured_report_output_truncated':
            rationale = (
                'Rewrite the truncated structured report once, concisely, within the provider output limit.')
        elif transport_retry and execution.get('error_kind') == 'structured_report_contract_failure':
            rationale = (
                'Re-emit the schema-rejected structured report once with the exact field-level '
                'contract errors fixed; the clinical content was complete.')
        elif transport_retry:
            rationale = 'Retry structured report execution once after a transient transport failure.'
        else:
            rationale = (
                'Structured report execution is incomplete; no current report exists for clinical arbitration.')
        print(f"🧭 [Failure Arbitration] stage={failure_stage}, action={action}, sa_revisions=0.")
        return {
            'failure_arbitration_count': arbitration_count,
            **budget_metadata,
            'failure_arbitration_decision': {
                'failure_stage': 'report_execution', 'action': action,
                'request_id': execution.get('request_id'),
                'transport_retry_attempt': int(execution.get('transport_retry_attempt') or 0) + int(transport_retry),
                'rationale': rationale,
                'warning_disclosure': '', 'report_revision_instruction': '',
                'revision_requests': [],
            },
            'failure_arbitration_warning': '',
            'sa_revision_requests': [],
            'messages': [SystemMessage(content=(
                '[Failure Arbitration] Retry: truncated structured report; rewrite concisely.'
                if transport_retry and execution.get('error_kind') == 'structured_report_output_truncated'
                else '[Failure Arbitration] Retry: schema contract failure; fix the listed fields.'
                if transport_retry and execution.get('error_kind') == 'structured_report_contract_failure'
                else '[Failure Arbitration] Retry: transient structured report transport failure.'
                if transport_retry else
                '[Failure Arbitration] Stop: no current report; inspect the execution receipt.'))],
        }

    if stage_count > FAILURE_ARBITRATION_OVERRIDE_BUDGET:
        decision_dict = {
            "failure_stage": failure_stage,
            "action": "stop",
            "rationale": (
                "Failure arbitration override budget exhausted; stopping to prevent "
                "infinite repair loops and runaway cost."
            ),
            "warning_disclosure": "",
            "report_revision_instruction": "",
            "revision_requests": [],
        }
        print("🛑 [Failure Arbitration] Override budget exhausted.")
        return {
            "failure_arbitration_count": arbitration_count,
            **budget_metadata,
            "failure_arbitration_decision": decision_dict,
            "failure_arbitration_warning": "",
            "sa_revision_requests": [],
            "messages": [SystemMessage(content="[Failure Arbitration] Override budget exhausted; stop.")],
        }

    latest_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    compact_outputs = [
        {
            "agent": record.get("agent"),
            "status": record.get("status"),
            "extraction_method": record.get("extraction_method"),
            "error_type": record.get("error_type"),
            "error_message": record.get("error_message"),
            "tool_calls_made": record.get("tool_calls_made", []),
            "output": _bounded_arbitration_value(
                record.get("output", {}) if _valid_clinical_output(record)
                else _clinical_output_unavailability(record),
                max_chars=400, max_items=40,
            ),
        }
        for record in latest_outputs
        if isinstance(record, dict)
    ]

    try:
        arbitration_report = json.loads(state.get('final_report') or '{}')
    except (TypeError, ValueError):
        arbitration_report = None
    failure_context = {
        "failure_stage": failure_stage,
        "sa_completion_passed": state.get("sa_completion_passed"),
        "sa_completion_errors": state.get("sa_completion_errors"),
        "sa_revision_count": state.get("sa_revision_count"),
        "sa_revision_budget": SA_REVISION_BUDGET,
        "inline_citation_audit_passed": state.get("inline_citation_audit_passed"),
        "inline_citation_audit_status": state.get("inline_citation_audit_status"),
        "inline_citation_audit_errors": state.get("inline_citation_audit_errors"),
        "inline_citation_audit_structured_errors": state.get("inline_citation_audit_structured_errors"),
        "inline_citation_patch_count": state.get("inline_citation_patch_count"),
        "inline_citation_patch_requests": state.get("inline_citation_patch_requests"),
        "revision_count": state.get("revision_count"),
        "audit_result": _bounded_arbitration_audit(
            state.get("audit_result"), arbitration_report),
        "egr_score": state.get("egr_score"),
        "gate_1_passed": state.get("gate_1_passed"),
        "gate_2_passed": state.get("gate_2_passed"),
        "gate_3_passed": state.get("gate_3_passed"),
        "gate_3_critical_violations": state.get("gate_3_critical_violations"),
        "safety_audit_json": state.get("safety_audit_json"),
        "has_final_report": bool(state.get("final_report")),
    }

    skill_content = _required_skill_content(
        "skills_orchestrator/failure_arbitration_skill/SKILL.md")

    llm = get_brain_client_langchain()
    structured_llm = llm.with_structured_output(FailureArbitrationDecision)
    stable_revision_constraint = ""
    if _stable_pharmacy_revision_exhausted(state):
        stable_revision_constraint = (
            "\nSTABLE PHARMACY REV1 FREEZE: No SA generation is executable now. Pharmacy "
            "hashes every upstream Output revision, and another upstream generation would "
            "invalidate pharmacy rev1 while pharmacy rev2 is forbidden. Do NOT choose revise_sa. "
            "For report-wording, composite-claim, applicability or citation defects that can be "
            "repaired from existing evidence, choose revise_report and name the exact claim IDs "
            "and required narrowing in report_revision_instruction. If only new SA generation "
            "could repair the defect, choose stop. Persistent pending/unresolved source tasks are "
            "not warning-admissible because they would retrigger this exhausted stage; never "
            "purchase an unclosable revise_report or warning route.\n"
        )
    prompt = (
        f"{skill_content}\n{stable_revision_constraint}\n"
        "You are the MDT Orchestrator arbitrating a workflow failure after the normal "
        "retry budget has been exhausted. You have highest workflow authority, except "
        "the system will enforce one override action maximum per failure stage to prevent infinite loops.\n\n"
        "Choose the safest useful action. Do not stop merely because a deterministic "
        "checker failed if a useful report can continue with explicit limitations. Do "
        "stop if continuing would be clinically unsafe or meaningless.\n\n"
        f"Override arbitration attempt for {failure_stage}: {stage_count} of "
        f"{FAILURE_ARBITRATION_OVERRIDE_BUDGET}. Total arbitration calls: {arbitration_count}.\n\n"
        f"{temporal_context(state.get('run_contract_context'))}\n"
        f"Unclosed repair tasks: {revision_task_instructions(open_tasks(state.get('sa_revision_tasks')))}\n"
        f"Source repair candidates: {json.dumps(_source_repair_requests(state), ensure_ascii=False)}\n"
        f"Duration handoff repair candidates: {json.dumps(_duration_handoff_requests(state), ensure_ascii=False)}\n"
        f"Patient record:\n{state.get('patient_input', '')}\n\n"
        f"Failure context:\n{json.dumps(failure_context, ensure_ascii=False, indent=2, default=str)}\n\n"
        f"Latest SA outputs:\n{json.dumps(compact_outputs, ensure_ascii=False, indent=2, default=str)}\n\n"
        f"Current final report bounded summary (not full evidence prompts):\n{json.dumps(_bounded_report_for_arbitration(state.get('final_report', '')), ensure_ascii=False, indent=2)}"
    )

    try:
        decision = _invoke_llm_with_retry(structured_llm.invoke, [
            SystemMessage(content=prompt),
            HumanMessage(content=(
                "Arbitrate this exhausted failure. Return one structured action: "
                "continue_with_warnings, revise_report, revise_sa, or stop."
            )),
        ], node_label="node_orchestrator_failure_arbitration")
        decision_dict = decision.model_dump() if hasattr(decision, "model_dump") else dict(decision)
        decision_dict["failure_stage"] = failure_stage
    except Exception as e:
        fallback_action = "stop"
        decision_dict = {
            "failure_stage": failure_stage,
            "action": fallback_action,
            "rationale": (
                f"Failure arbitration LLM call failed ({e.__class__.__name__}: {e}). "
                "The clinical arbitration decision is unavailable; stop without "
                "manufacturing a warning-based clinical admission."
            ),
            "warning_disclosure": "",
            "report_revision_instruction": "",
            "revision_requests": [],
        }

    if (decision_dict.get("action") == "continue_with_warnings"
            and failure_stage == "clinical_source_repair" and _source_repair_requests(state)
            and not _source_repair_budget_allows(state)):
        decision_dict["action"] = "stop"
        decision_dict["rationale"] = (
            decision_dict.get("rationale", "")
            + " Persistent pending/unresolved source repairs are not warning-admissible: "
              "they would retrigger this exhausted stage without closing the task. Stop instead "
              "of purchasing another report cycle or discarding source-task history."
        ).strip()

    revision_requests = []
    if decision_dict.get("action") == "revise_sa":
        for req in decision_dict.get("revision_requests") or []:
            if not isinstance(req, dict) or not req.get("agent"):
                continue
            revision_requests.append({
                **req,
                "agent": req.get("agent"),
                "reason": req.get("reason", "orchestrator failure arbitration requested SA revision"),
                "severity": "failure_arbitration",
                "instruction": req.get("instruction", ""),
            })

    if decision_dict.get("action") == "revise_sa" and not revision_requests:
        decision_dict["action"] = "stop"
        decision_dict["rationale"] = (
            decision_dict.get("rationale", "")
            + " The arbitration returned no executable revision request; no SA routing was authorized."
        ).strip()

    print(
        "🧭 [Failure Arbitration] "
        f"stage={failure_stage}, action={decision_dict.get('action')}, "
        f"sa_revisions={len(revision_requests)}."
    )
    # Warnings are run metadata. Mutating the clinical report here would make
    # the already audited draft different from the saved draft without re-audit.
    warning = decision_dict.get("warning_disclosure", "") or ""
    msg = SystemMessage(content=(
        "[Failure Arbitration] "
        f"stage={failure_stage}; action={decision_dict.get('action')}; "
        f"rationale={decision_dict.get('rationale', '')}"
    ))
    result = {
        "failure_arbitration_count": arbitration_count,
        **budget_metadata,
        "failure_arbitration_decision": decision_dict,
        "failure_arbitration_warning": warning,
        "sa_revision_requests": revision_requests,
        "messages": [msg],
    }
    return result


def node_submitted_revision_review(state: MDTState):
    """Clinically review exact source submissions before pharmacy/preflight."""
    from core.revision_review import (
        review_message, review_submitted_revisions, submitted_review_audit_update,
        submitted_review_execution_recovery,
    )
    review = review_submitted_revisions(
        state,
        auditor_config=get_sa_config("evidence-auditor", resolve_model=True),
        invoke=_invoke_llm_with_retry,
        previous_receipts=(state.get("audit_result") or {}).get(
            "submitted_revision_request_receipts"),
        transport_classifier=lambda exc: (
            isinstance(exc, _HOLISTIC_TRANSPORT_EXCEPTIONS)
            and _is_retryable_llm_error(exc)),
    )
    audit_result = submitted_review_audit_update(state.get("audit_result"), review)
    recovery = submitted_review_execution_recovery({
        **state, "audit_result": audit_result})
    retry = recovery["action"] == "retry"
    attempt = recovery["attempt"]
    recovery = {**recovery,
                "status": "retry_scheduled" if retry else "exhausted" if (
                    review.get("status") == "incomplete"
                    and recovery.get("attempt", 0) > 0
                ) else "not_required",
                "attempt": attempt + int(retry)}
    if retry:
        print("  ⏳ [Submitted Revision Review] transient transport failure; "
              "scheduling one execution-only retry without consuming SA revision budget.")
    print(f"🔎 [Submitted Revision Review] {review['status']}: "
          f"{len(review['revision_resolutions'])}/{len(review['expected_task_identities'])}")
    return {
        **consume_execution_recovery(state, SUBMITTED_REVIEW_RECOVERY),
        # The audit update returns the exact reduced task delta. A complete
        # idempotent retry can carry only new verdicts; the reducer preserves
        # already-closed historical generations instead of reopening them from
        # the pre-retry ledger.
        "sa_revision_tasks": audit_result["sa_revision_tasks"],
        "audit_result": audit_result,
        **({"workflow_validation": review["workflow_validation"]}
           if isinstance(review.get("workflow_validation"), dict) else {}),
        "submitted_revision_review_retry_count": attempt + int(retry),
        "submitted_revision_review_recovery": recovery,
        "messages": [SystemMessage(content=review_message(review))],
    }


@with_run_evidence
def node_local_pharmacy_evidence_patch(state: MDTState, config: RunnableConfig = None):
    """One bounded local evidence repair, never a whole clinical rewrite."""
    if _stable_pharmacy_execution(state):
        return {"messages": [SystemMessage(content=(
            "[Pharmacy] Stable execution does not permit local patches; the existing "
            "open tasks remain canonical for bounded arbitration."))]}
    tasks = open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT)
    prior = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                  if row.get("agent") == PHARMACY_AGENT), None)
    eligible = [task for task in tasks if eligible_pharmacy_patch_task(task, prior)]
    if prior is None or not eligible:
        return node_prepare_sa_revisions(state)
    # Other unresolved findings remain canonical; selecting one local patch
    # never drops them from the ledger or authorizes a clinical shortcut.
    task = eligible[0]
    run_id = (config or {}).get("configurable", {}).get("thread_id", "unknown")
    current_context()["_receipt_store"] = ReceiptStore(
        current_context(), f"{run_id}/{PHARMACY_AGENT}", state.get("evidence_receipts", []))
    continuation_receipts = []
    receipt_delta = []
    kind = eligible_pharmacy_patch_task(task, prior) or "unknown"
    try:
        if kind == "evidence_handle":
            # Continue the existing source, not a new evidence query. This closes
            # the mechanical read gap before buying a small local model patch.
            continuation_receipts = complete_label_section_reads(
                current_context()["_receipt_store"], current_context(),
                [claim for claims in prior["output"].values() if isinstance(claims, list)
                 for claim in claims if isinstance(claim, dict)
                 and claim.get("claim_id") == task.get("target_field")])
        kind, prompt = pharmacy_patch_prompt(
            task, prior, state.get("patient_input", ""), state.get("evidence_receipts", []))
        model = get_subagent_client_langchain().with_structured_output(PharmacyEvidencePatch)
        patch = _invoke_llm_with_retry(model.invoke, [
            SystemMessage(content=(
                "You repair one execution-owned pharmacy evidence identity, not a treatment plan. "
                "Read actual supplied evidence only. Return exactly the requested local patch; "
                "never invent handles, evidence, patient values or clinical judgments.")),
            HumanMessage(content=prompt),
        ], node_label="node_local_pharmacy_evidence_patch")
        # Existing replayed reads become new physical receipts only after exact
        # validation; they do not alter the clinical claim or reviewer judgment.
        receipt_delta = [row for row in continuation_receipts
                         if row["receipt_id"] not in {r.get("receipt_id")
                                                     for r in state.get("evidence_receipts", [])}]
        updated = apply_pharmacy_evidence_patch(
            prior, task, patch.model_dump(), state.get("patient_input", ""),
            state.get("evidence_receipts", []), current_context())
        if receipt_delta:
            updated = apply_pharmacy_evidence_patch(
                updated, task, patch.model_dump(), state.get("patient_input", ""),
                [*state.get("evidence_receipts", []), *receipt_delta], current_context())
    except (ValueError, TypeError, KeyError) as exc:
        revision = prior["source_revision"] + 1
        updated = {
            **deepcopy(prior), "status": "failed", "extraction_method": "error",
            "source_revision": revision,
            "output_id": prior["output_id"].rsplit("/", 1)[0] + "/" + str(revision),
            "structured_response_present": False,
            "error_type": "LocalPharmacyPatchValidationError", "error_message": str(exc),
            "local_evidence_patch": {
                "finding_id": task["finding_id"], "kind": kind, "status": "failed",
                "source_output_id": prior["output_id"],
                "source_revision": prior["source_revision"],
            },
        }
        receipt_delta = []
    evaluated = evaluate_tasks(
        state.get("sa_revision_tasks"), [updated],
        attempt_keys={f"{task['owner']}:{task['finding_id']}"})
    refreshed = {**state, "sa_outputs": [updated], "workflow_validation": _current_pharmacy_findings(
        {**state, "sa_outputs": [updated]})}
    return {
        "sa_outputs": [updated],
        **({"evidence_receipts": receipt_delta} if receipt_delta else {}),
        "sa_revision_tasks": evaluated,
        "workflow_validation": refreshed["workflow_validation"],
        "sa_revision_requests": [],
        "messages": [SystemMessage(content=(
            f"[Local pharmacy evidence patch] {kind}; new exact Output submitted for independent review, not approval."
            if updated.get("status") == "success" else
            f"[Local pharmacy evidence patch] {kind}; invalid patch recorded as failed execution; no clinical submission."))],
    }


def _revision_request_already_submitted(task: Dict[str, Any], local_patch_output_ids=None) -> bool:
    if task.get("checked_output_id") in (local_patch_output_ids or set()):
        return False
    checked = task.get("checked_revision")
    baseline = task.get("baseline_revision", -1)
    return (isinstance(checked, int) and not isinstance(checked, bool)
            and isinstance(baseline, int) and not isinstance(baseline, bool)
            and checked > baseline)


def _is_rejected_upstream_revision_task(task: Dict[str, Any]) -> bool:
    return (
        task.get("owner") != PHARMACY_AGENT
        and task.get("status") == "unresolved"
        and isinstance(task.get("clinical_review"), dict)
        and task["clinical_review"].get("status") == "unresolved"
        and _revision_request_already_submitted(task)
    )


def _has_rejected_upstream_revision(state: MDTState) -> bool:
    return any(
        _is_rejected_upstream_revision_task(task)
        for task in (state.get("sa_revision_tasks") or {}).values()
        if isinstance(task, dict)
    )


def _rejected_upstream_revision_requests(state: MDTState) -> list[Dict[str, Any]]:
    requests = [{
        "agent": task["owner"], "finding_id": task["finding_id"],
        "reason": task.get("description"), "instruction": task.get("required_action"),
        "target_field": task.get("target_field") or "",
        "acceptance_checks": deepcopy(task.get("acceptance_checks") or []),
        "severity": "clinical_audit",
    } for task in open_tasks(state.get("sa_revision_tasks"))
        if _is_rejected_upstream_revision_task(task)]
    return _normalize_scr_revision_requests(requests)


def _sa_revision_request_task_key(request: Dict[str, Any]) -> str:
    from core.evidence_receipts import digest
    owner = request.get("agent")
    finding_id = request.get("finding_id") or "repair_" + digest([
        owner, request.get("reason"), request.get("instruction")])[:16]
    return owner + ":" + finding_id


def _resumable_sa_revision_requests(state: MDTState) -> list[Dict[str, Any]]:
    """Return the ungenerated remainder of a prepared pass interrupted by review.

    A prior generation with mechanical failures has not consumed the prepared
    pass that was authorized specifically to repair those failures.
    """
    from core.evidence_receipts import digest

    marker = state.get("sa_revision_dispatch")
    if not isinstance(marker, dict) or marker.get("authorized") is not True:
        return []
    if marker.get("request_sha256") != _sa_revision_requests_digest(
            marker.get("requests") or [], marker.get("target_source_revisions")):
        return []
    usage = _sa_revision_usage(state)
    if (marker.get("revision_count") != (state.get("sa_revision_count", 0) or 0)
            or marker.get("base_revision_count") != usage["base"]
            or marker.get("reviewed_revision_count") != usage["reviewed"]
            or marker.get("preflight_revision_count") != (state.get("sa_preflight_revision_count", 0) or 0)):
        return []
    ledger = state.get("sa_revision_tasks") or {}
    local_patch_output_ids = {
        row.get("output_id") for row in _latest_sa_outputs(state.get("sa_outputs", []))
        if row.get("agent") == PHARMACY_AGENT and row.get("output_id")
        and isinstance(row.get("local_evidence_patch"), dict)
    }
    requests = []
    pharmacy_exhausted = _stable_pharmacy_revision_exhausted(state)
    for request in marker.get("requests") or []:
        owner = request.get("agent")
        if pharmacy_exhausted and owner == PHARMACY_AGENT:
            continue
        finding_id = request.get("finding_id")
        if finding_id == "pharmacy_current_findings":
            candidates = [
                task for task in live_task_ledger(ledger).values()
                if isinstance(task, dict) and task.get("owner") == owner
                and (task.get("status") not in {"resolved", "blocked"}
                     or task.get("checked_output_id") in local_patch_output_ids
                     or _fresh_current_mechanical_task(state, task))
            ]
            if any(_fresh_current_mechanical_task(state, task)
                   or not _revision_request_already_submitted(task, local_patch_output_ids)
                   for task in candidates):
                requests.append(deepcopy(request))
            continue
        finding_id = finding_id or "repair_" + digest([
            owner, request.get("reason"), request.get("instruction")])[:16]
        task = ledger.get(owner + ":" + finding_id)
        target_revision = (marker.get("target_source_revisions") or {}).get(owner)
        mechanical_remainder = (
            owner != PHARMACY_AGENT
            and isinstance(task, dict)
            and task.get("status") in {"pending", "unresolved"}
            and bool(task.get("mechanical_failures"))
            and type(task.get("checked_revision")) is int
            and type(target_revision) is int
            and task["checked_revision"] < target_revision
        )
        if (not isinstance(task, dict)
                or mechanical_remainder
                or task.get("checked_output_id") in local_patch_output_ids
                or _fresh_current_mechanical_task(state, task)
                or (task.get("status") not in {"resolved", "blocked"}
                    and not _revision_request_already_submitted(task, local_patch_output_ids))):
            requests.append(deepcopy(request))
    return _normalize_scr_revision_requests(requests)


def node_prepare_sa_revisions(state: MDTState):
    dispatch = state.get("sa_revision_dispatch")
    if isinstance(dispatch, dict):
        dispatch = {
            **dispatch,
            **({"requests": _normalize_scr_revision_requests(dispatch.get("requests"))}
               if "requests" in dispatch else {}),
            **({"blocked_upstream_requests": _normalize_scr_revision_requests(
                dispatch.get("blocked_upstream_requests"))}
               if "blocked_upstream_requests" in dispatch else {}),
        }
    state = {
        **state,
        "sa_revision_requests": _normalize_scr_revision_requests(
            state.get("sa_revision_requests")),
        **({"sa_revision_dispatch": dispatch} if isinstance(dispatch, dict) else {}),
    }
    resumable = _resumable_sa_revision_requests(state)
    marker = state.get("sa_revision_dispatch") or {}
    blocked_upstream_requests = [
        request for request in marker.get("blocked_upstream_requests") or []
        if isinstance(request, dict) and request.get("agent")
        and request.get("agent") != PHARMACY_AGENT
    ]
    resume_or_blocked = bool(resumable or blocked_upstream_requests)
    repair_rejected_upstream = _has_rejected_upstream_revision(state)
    marker_keys = {
        _sa_revision_request_task_key(request)
        for request in marker.get("requests") or []
        if isinstance(request, dict) and request.get("agent")
    }
    outside_marker = []
    outside_marker_keys = set()
    for request in [
        *(state.get("sa_revision_requests") or []),
        *blocked_upstream_requests,
    ]:
        if not isinstance(request, dict) or not request.get("agent"):
            continue
        key = _sa_revision_request_task_key(request)
        if key in marker_keys or key in outside_marker_keys:
            continue
        outside_marker.append(request)
        outside_marker_keys.add(key)
    live_outside_marker = _live_revision_requests(state, outside_marker)
    new_upstream = resume_or_blocked and any(
        request.get("agent") != PHARMACY_AGENT
        for request in live_outside_marker)
    if resumable and not repair_rejected_upstream and not new_upstream:
        marker = {**state["sa_revision_dispatch"],
                  "requests": deepcopy(resumable),
                  "blocked_upstream_requests": [],
                  "request_sha256": _sa_revision_requests_digest(
                      resumable, marker.get("target_source_revisions"))}
        return {
            "sa_revision_requests": resumable,
            "sa_revision_dispatch": marker,
            "sa_revision_tasks": prepare_tasks(
                {**state, "sa_revision_requests": resumable},
                _latest_sa_outputs(state.get("sa_outputs", []))),
            "messages": [SystemMessage(content=(
                "[SA Revision] Resuming the already authorized pass after exact-output review; "
                "no additional revision budget consumed."))],
        }
    request_state = state
    if repair_rejected_upstream:
        deferred_keys = {_sa_revision_request_task_key(request) for request in resumable}
        rejected_requests = []
        rejected_keys = set()
        for request in [
            *(state.get("sa_revision_requests") or []),
            *blocked_upstream_requests,
            *(request for request in marker.get("requests") or []
              if isinstance(request, dict) and request.get("agent")
              and request.get("agent") != PHARMACY_AGENT),
            *_rejected_upstream_revision_requests(state),
        ]:
            if not isinstance(request, dict) or not request.get("agent"):
                continue
            key = _sa_revision_request_task_key(request)
            if key in deferred_keys or key in rejected_keys:
                continue
            rejected_requests.append(request)
            rejected_keys.add(key)
        request_state = {**state, "sa_revision_requests": rejected_requests}
    elif new_upstream:
        request_state = {**state, "sa_revision_requests": outside_marker}
    requests, categories = _authorized_sa_revision_requests(request_state)
    recovery_plan = _bounded_schema_recovery_plan(state)
    schema_recovery = (not requests
                       and (state.get("sa_schema_recovery_count", 0) or 0) == 0
                       and not (_has_local_pharmacy_repair(state)
                                and not state.get("sa_revision_requests"))
                       and recovery_plan["authorized"])
    if schema_recovery:
        requests = recovery_plan["requests"]
    new_requests = deepcopy(requests)
    unauthorized_upstream = []
    if repair_rejected_upstream or new_upstream:
        candidate_requests = _live_revision_requests(request_state, [
            request for request in request_state.get("sa_revision_requests") or []
            if isinstance(request, dict) and request.get("agent")
        ])
        authorized_keys = {
            _sa_revision_request_task_key(request) for request in new_requests
        }
        authorized_upstream = [
            request for request in new_requests
            if request.get("agent") != PHARMACY_AGENT
        ]
        unauthorized_upstream = [
            request for request in candidate_requests
            if request.get("agent") != PHARMACY_AGENT
            and _sa_revision_request_task_key(request) not in authorized_keys
        ]
        unauthorized_owners = {request["agent"] for request in unauthorized_upstream}
        same_owner_partial = any(
            request["agent"] in unauthorized_owners for request in authorized_upstream)
        if same_owner_partial:
            unauthorized_upstream = [
                request for request in candidate_requests
                if request.get("agent") != PHARMACY_AGENT
            ]
        if not authorized_upstream or same_owner_partial:
            return {
                "sa_revision_requests": [],
                "sa_revision_dispatch": {
                    **deepcopy(marker),
                    "blocked_upstream_requests": deepcopy(unauthorized_upstream),
                },
                "messages": [SystemMessage(content=(
                    "[SA Revision] A live upstream request is not authorized; deferred pharmacy "
                    "stays pending and cannot regenerate against the defective upstream context."))],
            }
        requests.extend(deepcopy(resumable))
    revision_count = (state.get("sa_revision_count", 0) or 0) + int(bool(new_requests))
    usage = _sa_revision_usage(state)
    base_count = usage["base"] + int("base" in categories)
    reviewed_count = usage["reviewed"] + int("reviewed" in categories)
    preflight_count = ((state.get("sa_preflight_revision_count", 0) or 0)
                       + int("preflight" in categories))
    if schema_recovery:
        # Replace the failed source execution's derived tasks, while retaining
        # every unrelated owner's canonical clinical ledger.
        state = {**state, "sa_revision_requests": requests,
                 "sa_revision_tasks": {
                     **recovery_plan["retained_tasks"],
                     **{key: task for owner_tasks in recovery_plan["owner_tasks"].values()
                        for key, task in owner_tasks.items()},
                 }}
    request_lines = "\n".join(
        f"  - {r.get('agent')} [{r.get('severity', 'hard')}]: {r.get('reason')}"
        for r in requests if isinstance(r, dict)
    )
    latest_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    target_source_revisions = {
        request["agent"]: 1 + max(
            (row.get("source_revision", 0) for row in latest_outputs
             if row.get("agent") == request["agent"]), default=0)
        for request in requests if isinstance(request, dict) and request.get("agent")
    }
    print(f"🔁 [SA Revision] Preparing targeted SA revision pass #{revision_count} for {len(requests)} request(s).")
    return {
        **(consume_execution_recovery(state, PHARMACY_REVISION_RECOVERY) if new_requests else {}),
        "sa_revision_count": revision_count,
        "sa_base_revision_count": base_count,
        "sa_reviewed_revision_count": reviewed_count,
        "sa_schema_recovery_count": (state.get("sa_schema_recovery_count", 0) or 0)
            + int(schema_recovery),
        "sa_revision_requests": requests,
        "sa_preflight_revision_count": preflight_count,
        "sa_revision_dispatch": {
            "authorized": bool(requests),
            "revision_count": revision_count,
            "base_revision_count": base_count,
            "reviewed_revision_count": reviewed_count,
            "preflight_revision_count": preflight_count,
            "request_sha256": _sa_revision_requests_digest(requests, target_source_revisions),
            "target_source_revisions": target_source_revisions,
            "requests": deepcopy(requests),
            "categories": sorted(categories),
            "schema_recovery": schema_recovery,
            **({"blocked_upstream_requests": deepcopy(unauthorized_upstream)}
               if unauthorized_upstream else {}),
        },
        "sa_revision_tasks": prepare_tasks({**state, "sa_revision_requests": requests},
                                           _latest_sa_outputs(state.get("sa_outputs", []))),
        "messages": [SystemMessage(content=(
            f"[SA Revision] Targeted re-delegation pass #{revision_count}:\n{request_lines}"
        ))],
    }


def aggregate_sa_revisions(state: MDTState):
    marker = state.get("sa_revision_dispatch") or {}
    resumable = _resumable_sa_revision_requests(state)
    blocked = _live_revision_requests(state, [
        request for request in marker.get("blocked_upstream_requests") or []
        if isinstance(request, dict) and request.get("agent")
    ])
    if resumable or blocked:
        updated = deepcopy(marker)
        if blocked or "blocked_upstream_requests" in updated:
            updated["blocked_upstream_requests"] = deepcopy(blocked)
        return {"sa_revision_dispatch": updated}
    return {"sa_revision_dispatch": None}


def node_debate(state: MDTState, config: RunnableConfig = None):
    """Phase 1.6: Structured Debate — ≤2 Round-Robin turns per KDP conflict.

    CLAUDE.md §5.3: no deepagents — each turn is a single bounded LLM call.
    Engine: nodes/node_debate/scripts/debate_engine.py::run_debate()
    """
    from nodes.node_debate.scripts.debate_engine import run_debate

    conflict_records = state.get("conflict_records", [])
    print(f"⚔️ [Debate] Running ≤2-round debate on {len(conflict_records)} conflict(s)...")

    if not conflict_records:
        return {"debate_logs": ["No conflicts to debate."], "messages": []}

    run_dir = (config or {}).get("configurable", {}).get("trace_run_dir")
    run_id = (config or {}).get("configurable", {}).get("thread_id", "unknown")

    llm = get_subagent_client_langchain()
    updated_records, log_entries = run_debate(conflict_records, llm, run_id=run_id, run_dir=run_dir)

    resolved = sum(1 for r in updated_records if r.get("resolved"))
    escalated = sum(1 for r in updated_records if r.get("escalated"))

    summary_lines = "\n".join(f"  {e}" for e in log_entries)
    msg = SystemMessage(content=(
        f"[Phase 1.6 - Structured Debate] "
        f"{resolved} resolved, {escalated} escalated after ≤{2} rounds.\n"
        f"{summary_lines}"
    ))
    print(f"  → {resolved} resolved, {escalated} escalated")
    return {
        "debate_logs": log_entries,
        "conflict_records": updated_records,
        "messages": [msg],
    }


_NEGATIVE_CITATION_MARKERS = (
    "no_hits",
    "no hits",
    "no hit",
    "not found",
    "0 results",
    "zero results",
    "returned 0",
    "evidence gap",
    "no successful",
    "insufficient evidence",
    "insufficiently supported",
    "reference needed",
    "no citation",
    "未检索到",
    "未找到",
    "未命中",
    "未返回",
    "未获得",
    "未能",
    "无可审计",
    "证据缺口",
    "证据不足",
    "unknown",
    "not provided",
    "not detected",
    "未提供",
    "未知",
    "暂缺",
    "野生型",
    "wildtype",
    "wild type",
    "invalid_alteration",
)


def _is_positive_evidence_citation(claim: Dict[str, Any]) -> bool:
    """Return True when a CitedClaim should enter final EGR accounting.

    SA outputs may also record failed searches as CitedClaim-like objects. Those
    are useful uncertainty logs, but they are not positive evidence citations and
    should not dilute the final report's evidence-grounding denominator.
    """
    if not isinstance(claim, dict) or not claim.get("citation"):
        return False
    if claim.get("evidence_handle") and claim.get("claim_id"):
        # A successfully read source can contain limitations or "not provided"
        # subgroup details. Those belong to the claim, not retrieval status.
        return True

    text = " ".join(
        str(claim.get(key, ""))
        for key in (
            "claim",
            "citation",
            "source_core_summary",
            "verification_evidence",
        )
    ).lower()
    return not any(marker in text for marker in _NEGATIVE_CITATION_MARKERS)


def _normalise_tool_name(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return None if text.lower() in {"", "none", "null"} else text


def _has_patient_observation_marker(claim: Dict[str, Any]) -> bool:
    text = " ".join(
        str(claim.get(key) or "")
        for key in (
            "claim", "citation", "source_core_summary", "verification_evidence",
            "tool_name", "citation_type",
        )
    ).lower()
    return any(
        marker in text
        for marker in (
            "patient mri observation", "patient record", "direct imaging measurements",
            "病例客观事实", "病历", "头部mri", "脑mri", "影像学实际",
        )
    )


def _is_patient_observation_citation(claim: Dict[str, Any]) -> bool:
    from core.specialist_output_hydration import has_external_source_marker
    if (claim.get("evidence_handle") or claim.get("evidence_receipt_id")
            or has_external_source_marker(claim)):
        return False
    evidence_level = str(claim.get("evidence_level") or "").strip().lower()
    if evidence_level == "unknown":
        return False
    explicitly_patient_owned = (
        claim.get("citation_type") == "patient_record"
        or claim.get("verification_method") == "patient_record"
    )
    if (evidence_level not in {"", "n/a", "na", "none", "null", "level n/a"}
            and not explicitly_patient_owned):
        return False
    return _has_patient_observation_marker(claim)


def _evidence_level_is_blank_or_na(value: Any) -> bool:
    return str(value or "").strip().lower() in {"", "n/a", "na", "none", "null", "level n/a"}


def _normalise_external_evidence_level(tool_name: Optional[str], claim: Dict[str, Any], current: Any) -> Any:
    """Use replayable tool provenance to prevent citation evidence-level drift."""
    tool = str(tool_name or "").strip()
    blob = " ".join(
        str(claim.get(key) or "")
        for key in (
            "claim",
            "citation",
            "source_core_summary",
            "verification_evidence",
            "evidence_level",
        )
    )

    if tool == "oncokb_query_skill":
        oncokb_patterns = [
            ("Level R1", r"\bLEVEL_R1\b|\bLevel\s*R1\b"),
            ("Level R2", r"\bLEVEL_R2\b|\bLevel\s*R2\b"),
            ("Level 1", r"\bLEVEL_1\b|\bLevel\s*1\b|highest_sensitive_level\s*[:=]\s*(?:LEVEL_)?1\b"),
            ("Level 2", r"\bLEVEL_2\b|\bLevel\s*2\b|highest_sensitive_level\s*[:=]\s*(?:LEVEL_)?2\b"),
            ("Level 3A", r"\bLEVEL_3A\b|\bLevel\s*3A\b|highest_sensitive_level\s*[:=]\s*(?:LEVEL_)?3A\b"),
            ("Level 3B", r"\bLEVEL_3B\b|\bLevel\s*3B\b|highest_sensitive_level\s*[:=]\s*(?:LEVEL_)?3B\b"),
            ("Level 4", r"\bLEVEL_4\b|\bLevel\s*4\b|highest_sensitive_level\s*[:=]\s*(?:LEVEL_)?4\b"),
        ]
        for label, pattern in oncokb_patterns:
            if re.search(pattern, blob, flags=re.IGNORECASE):
                return label

    if tool == "drug_label_lookup_skill":
        return "Drug label"
    if not _evidence_level_is_blank_or_na(current):
        return current
    if tool == "cns_drug_db_skill":
        return "Local CNS PK/efficacy evidence"
    if tool in {"pubmed_search_skill", "pubmed_fetch_pmids_skill"}:
        return "PubMed evidence"
    if tool in {"search_evidence", "fetch_evidence_passage"}:
        return "Local guideline/review evidence"
    return current


def _normalise_citation(agent: str, claim: Dict[str, Any]) -> Dict[str, Any]:
    normalised = {
        "claim": claim.get("claim", ""),
        "citation": claim.get("citation", ""),
        "evidence_level": claim.get("evidence_level", "Level 4"),
        "source_agent": agent,
        "verified": claim.get("verified", False),
        # Option B fields — preserved for node_citation_verify replay.
        # tool_args JSON-encoded because OpenAI strict mode rejects
        # Dict[str,Any] in MDTFinalReport schema (CitationRef.tool_args_json).
        "tool_name": _normalise_tool_name(claim.get("tool_name")),
        "tool_args_json": (
            json.dumps(claim["tool_args"], ensure_ascii=False)
            if isinstance(claim.get("tool_args"), dict) else None
        ),
        "source_core_summary": claim.get("source_core_summary", ""),
        "evidence_handle": claim.get("evidence_handle"),
        "claim_id": claim.get("claim_id"),
        "evidence_receipt_id": claim.get("evidence_receipt_id"),
        "source_provenance": deepcopy(claim.get("source_provenance")),
        "claim_type": claim.get("claim_type"),
        "citation_type": claim.get("citation_type"),
        "verification_method": claim.get("verification_method"),
    }
    patient_observation = _is_patient_observation_citation(claim)
    if (agent == PHARMACY_AGENT
            and str(claim.get("evidence_level") or "").strip().lower() == "n/a"
            and str(claim.get("claim_type") or "").strip() not in {"", "patient_observation"}
            and claim.get("citation_type") != "patient_record"
            and claim.get("verification_method") != "patient_record"):
        patient_observation = False
    if (patient_observation and (not current_context().get("evidence_handoff_version") or (not (claim.get("evidence_handle") or claim.get("evidence_receipt_id")) and claim.get("evidence_level") == "N/A" and claim.get("tool_name") in {None,"","patient_record"}))):
        normalised.update({
            "verified": True,
            "tool_name": "patient_record",
            "tool_args_json": None,
            "claim_type": "patient_observation",
            "citation_type": "patient_record",
            "verification_method": "patient_record",
        })
        if normalised.get("evidence_level") in {None, "", "Level 4"}:
            normalised["evidence_level"] = "N/A"
    else:
        normalised["evidence_level"] = _normalise_external_evidence_level(
            normalised.get("tool_name"),
            claim,
            normalised.get("evidence_level"),
        )
        if (not (claim.get("evidence_handle") or claim.get("evidence_receipt_id"))
                and normalised.get("tool_name") in {None, "patient_record"}
                and normalised.get("citation_type") != "patient_record"
                and normalised.get("verification_method") != "patient_record"
                and _has_patient_observation_marker(claim)):
            normalised["evidence_level"] = "unknown"
    return normalised


def _radionecrosis_score_has_structured_citation(report_dict: Dict[str, Any], score_text: str) -> bool:
    for citation in report_dict.get("claim_citations") or []:
        if not isinstance(citation, dict):
            continue
        blob = " ".join(
            str(citation.get(key) or "")
            for key in ("claim", "citation", "source_core_summary", "verification_evidence")
        ).lower()
        if score_text in blob and ("radionecrosis" in blob or "放射性坏死" in blob or "坏死风险" in blob):
            return True
    return False


def _remove_uncited_radionecrosis_score(report_dict: Dict[str, Any]) -> None:
    """Prevent unsupported deterministic/SA scalar scores from entering prose."""
    radiation_plan = report_dict.get("radiation_plan")
    if not isinstance(radiation_plan, str):
        return
    match = re.search(
        r"放射性坏死风险(?:评分|等级|分层)?[^。；;]*?"
        r"([0-9]+(?:\.[0-9]+)?|低风险|中等风险|中风险|高风险|低|中|高)",
        radiation_plan,
    )
    if not match:
        return
    score_text = match.group(1)
    if _radionecrosis_score_has_structured_citation(report_dict, score_text):
        return
    replacement = "放射性坏死风险需结合既往剂量分布、病灶体积和后续影像进一步核对"
    report_dict["radiation_plan"] = re.sub(
        r"[^。]*放射性坏死风险评分[^。]*。",
        replacement + "。",
        radiation_plan,
    )


def _citation_match_score(candidate: Dict[str, Any], source: Dict[str, Any]) -> int:
    score = 0
    if candidate.get("citation") and candidate.get("citation") == source.get("citation"):
        score += 4
    if candidate.get("claim") and candidate.get("claim") == source.get("claim"):
        score += 4
    if candidate.get("tool_name") and candidate.get("tool_name") == source.get("tool_name"):
        score += 1
    if candidate.get("tool_args_json") and candidate.get("tool_args_json") == source.get("tool_args_json"):
        score += 2
    if candidate.get("claim") and source.get("claim") and (
        candidate.get("claim") in source.get("claim") or source.get("claim") in candidate.get("claim")
    ):
        score += 1
    return score


_CITATION_CLAIM_STOPWORDS = {
    "the", "and", "for", "with", "from", "that", "this", "include", "includes",
    "患者", "建议", "治疗", "证据", "指南", "提示", "包括", "可以", "需要",
}


def _claim_tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-zA-Z0-9]+|[\u4e00-\u9fff]{2,}", str(value or "").lower())
        if len(token) >= 2 and token not in _CITATION_CLAIM_STOPWORDS
    }


def _citation_claim_compatible(candidate: Dict[str, Any], source: Dict[str, Any]) -> bool:
    """Prevent provenance grafting from one clinical claim onto another."""
    cand_claim = str(candidate.get("claim") or "")
    source_claim = str(source.get("claim") or "")
    if not cand_claim or not source_claim:
        return False
    if cand_claim == source_claim or cand_claim in source_claim or source_claim in cand_claim:
        return True

    cand_tokens = _claim_tokens(cand_claim)
    source_tokens = _claim_tokens(source_claim)
    if not cand_tokens or not source_tokens:
        return False
    overlap = len(cand_tokens & source_tokens)
    return overlap / max(1, min(len(cand_tokens), len(source_tokens))) >= 0.45


def _citation_source_generation_identity(citation: Dict[str, Any]) -> tuple:
    return (
        citation.get('source_agent'), citation.get('source_output_id'),
        citation.get('source_revision'),
        citation.get('source_claim_id') or citation.get('claim_id'),
    )


def _citation_source_generation_matches(citation: Dict[str, Any], expected: tuple) -> bool:
    current = _citation_source_generation_identity(citation)
    return all(
        expected_value is None or current_value == expected_value
        for current_value, expected_value in zip(current, expected)
    )


def _citation_identity(citation: Dict[str, Any]) -> tuple:
    if citation.get("claim_id"):
        return (
            "versioned_claim", str(citation.get("source_agent") or ""),
            str(citation.get("source_output_id") or ""), citation.get("source_revision"),
            citation["claim_id"], str(citation.get("claim") or ""),
            str(citation.get("citation") or ""),
        )
    if _is_patient_observation_citation(citation):
        return (
            "patient_record",
            str(citation.get("citation") or ""),
            str(citation.get("claim") or ""),
            str(citation.get("source_core_summary") or ""),
        )
    return (
        "external_source",
        str(citation.get("citation") or ""),
        str(citation.get("tool_name") or ""),
        str(citation.get("tool_args_json") or ""),
    )


def _restore_citation_provenance(source, draft):
    """Restore source metadata and derive report lineage without model input."""
    result = deepcopy(source)
    source_level_is_unknown = str(source.get("evidence_level") or "").strip().lower() == "unknown"
    source_execution_unbound = (
        not (source.get("evidence_handle") or source.get("evidence_receipt_id"))
        and _normalise_tool_name(source.get("tool_name")) in {None, "patient_record"}
    )
    for key in ("claim", "evidence_level"):
        if key == "evidence_level" and (
                source_level_is_unknown
                or (source_execution_unbound and _evidence_level_is_blank_or_na(draft.get(key)))):
            continue
        if isinstance(draft.get(key), str) and draft[key].strip():
            result[key] = draft[key]

    source_claim_id = source.get("source_claim_id") or source.get("claim_id")
    source_claim = source.get("source_claim", source.get("claim"))
    claim_text_changed = result.get("claim") != source.get("claim")
    evidence_level_changed = result.get("evidence_level") != source.get("evidence_level")
    if claim_text_changed:
        claim_origin = "derived"
        derived_from = [source_claim_id] if source_claim_id else []
    elif source.get("claim_origin") in {"verbatim", "derived"}:
        claim_origin = source["claim_origin"]
        derived_from = deepcopy(source.get("derived_from_claim_ids") or [])
    else:
        claim_origin = "verbatim"
        derived_from = []
    result.update(
        source_claim_id=source_claim_id,
        source_claim=source_claim,
        source_evidence_level=source.get("source_evidence_level", source.get("evidence_level")),
        source_output_id=source.get("source_output_id"),
        source_revision=source.get("source_revision"),
        claim_origin=claim_origin,
        derived_from_claim_ids=derived_from,
    )
    if claim_text_changed or evidence_level_changed:
        from core.evidence_receipts import digest
        revision_id = "report_" + digest([source.get("claim_id"), source.get("citation"),
                                         result.get("claim"), result.get("evidence_level")])[:20]
        result.update(report_claim_author="orchestrator", report_claim_revision_id=revision_id)
        if not result.get("claim_id"):
            result["claim_id"] = revision_id
    elif source.get("report_claim_author"):
        for key in ("report_claim_author", "report_claim_revision_id"):
            result[key] = source.get(key)
    return result


def _namespace_duplicate_report_claim_ids(citations):
    by_id = {}
    for claim in citations or []:
        if isinstance(claim, dict) and isinstance(claim.get('claim_id'), str):
            by_id.setdefault(claim['claim_id'], []).append(claim)
    from core.evidence_receipts import digest
    for claims in by_id.values():
        if len(claims) < 2:
            continue
        identities = {_citation_source_generation_identity(claim) for claim in claims}
        if len(identities) != len(claims) or any(
                not identity[0] or not identity[1]
                or type(identity[2]) is not int or not identity[3]
                for identity in identities):
            continue
        for claim in claims:
            identity = _citation_source_generation_identity(claim)
            claim['claim_id'] = 'report_' + digest(identity)[:20]


def _citation_lineage_errors(ref_id, source, citation, path):
    """Fail closed when a generated claim lacks its exact SA generation."""
    errors = []
    source_claim_id = source.get("source_claim_id") or source.get("claim_id")
    source_claim = source.get("source_claim", source.get("claim"))

    def require(condition, message):
        if not condition:
            errors.append(f"{path} ({ref_id}): {message}")

    require(isinstance(source_claim_id, str) and bool(source_claim_id.strip()),
            "missing source claim ID")
    require(isinstance(source_claim, str) and bool(source_claim.strip()),
            "missing source claim text")
    require(isinstance(source.get("source_output_id"), str)
            and bool(source.get("source_output_id").strip()),
            "missing source Output ID")
    require(type(source.get("source_revision")) is int and source.get("source_revision") >= 0,
            "missing or invalid source revision")
    require(citation.get("source_claim_id") == source_claim_id,
            "source claim ID does not match the REF source")
    require(citation.get("source_claim") == source_claim,
            "source claim text does not match the REF source")
    require(citation.get("source_output_id") == source.get("source_output_id")
            and citation.get("source_revision") == source.get("source_revision"),
            "source Output generation does not match the REF source")

    expected_origin = "derived" if citation.get("claim") != source.get("claim") else "verbatim"
    require(citation.get("claim_origin") == expected_origin,
            f"claim_origin must be {expected_origin}")
    expected_parents = [source_claim_id] if expected_origin == "derived" and source_claim_id else []
    require(citation.get("derived_from_claim_ids") == expected_parents,
            "derived claim parent IDs do not match its single REF source")
    return errors


def _merged_citation_lineage_errors(citations, sources):
    """Validate source-backed claims appended by the legacy merge path."""
    errors = []
    for index, citation in enumerate(citations):
        source_claim_id = citation.get("source_claim_id") or citation.get("claim_id")
        matches = [source for source in sources if (
            source.get("source_agent") == citation.get("source_agent")
            and (source.get("source_claim_id") or source.get("claim_id")) == source_claim_id
            and source.get("source_output_id") == citation.get("source_output_id")
            and source.get("source_revision") == citation.get("source_revision")
        )]
        path = f"claim_citations[{index}]"
        if len(matches) == 1:
            errors.extend(_citation_lineage_errors("MERGED", matches[0], citation, path))
        elif citation.get("source_claim_id") or citation.get("source_output_id"):
            errors.append(f"{path} (MERGED): source-backed claim has no unique SA generation")
    return errors


def _merge_report_citations(
    llm_citations: list[Dict[str, Any]],
    source_citations: list[Dict[str, Any]],
    excluded_source_identities: set[tuple] | None = None,
) -> list[Dict[str, Any]]:
    """Restore provenance and append source citations except explicit withdrawals."""
    merged: list[Dict[str, Any]] = []
    used_source_ids: set[tuple[str, str, str, str]] = set()
    source_ref_map = _build_citation_ref_map(source_citations)

    for lc in llm_citations or []:
        if not isinstance(lc, dict):
            continue
        if not _is_positive_evidence_citation(lc):
            continue
        ref_id = _ref_id_from_value(str(lc.get("citation") or ""))
        if ref_id:
            source = source_ref_map.get(ref_id)
            if source:
                merged.append(_restore_citation_provenance(source, lc))
                used_source_ids.add(_citation_identity(source))
            # Never allow unresolved REF-X placeholders into final citations.
            continue
        match = None
        best_score = 0
        for oc in source_citations:
            score = _citation_match_score(lc, oc)
            if score > best_score:
                match = oc
                best_score = score
        trusted_derivation = bool(match and lc.get("report_claim_author") == "orchestrator"
            and lc.get("source_claim_id") == match.get("claim_id")
            and lc.get("source_claim") == match.get("claim")
            and lc.get("source_evidence_level") == match.get("evidence_level")
            and lc.get("citation") == match.get("citation"))
        if match and best_score >= 4 and (_citation_claim_compatible(lc, match) or trusted_derivation):
            if _ref_id_from_value(str(lc.get("citation") or "")):
                lc["citation"] = match.get("citation", lc.get("citation"))
                lc["evidence_level"] = match.get("evidence_level", lc.get("evidence_level"))
            derived = {key: deepcopy(lc[key]) for key in (
                "claim_id", "source_claim_id", "source_claim", "source_evidence_level",
                "source_output_id", "source_revision", "claim_origin", "derived_from_claim_ids",
                "report_claim_author", "report_claim_revision_id",
            ) if key in lc} if lc.get("report_claim_author") else {}
            for key in (
                "evidence_handle", "source_core_summary", "tool_name", "tool_args_json", "verified",
                "source_agent", "claim_type", "citation_type", "verification_method",
                "claim_id", "source_provenance", "evidence_receipt_id",
            ):
                if match.get(key) is not None:
                    lc[key] = deepcopy(match.get(key))
            lc.update(derived)
            used_source_ids.add(_citation_identity(match))
            merged.append(lc)
        else:
            tool = lc.get("tool_name") or ""
            if not tool or tool == "patient_record":
                merged.append(lc)

    deduped: list[Dict[str, Any]] = []
    seen_merged_ids: set[tuple[str, str, str, str]] = set()
    for item in merged:
        ident = _citation_identity(item)
        if ident in seen_merged_ids:
            continue
        deduped.append(item)
        seen_merged_ids.add(ident)
    merged = deduped

    existing_ids = {_citation_identity(c) for c in merged}
    excluded_source_identities = excluded_source_identities or set()
    for source in source_citations:
        if _citation_source_generation_identity(source) in excluded_source_identities:
            continue
        ident = _citation_identity(source)
        if ident in existing_ids or ident in used_source_ids:
            continue
        merged.append(_restore_citation_provenance(source, {}))
        existing_ids.add(ident)
    return merged


def _citation_with_source_generation(entry: Dict[str, Any], claim: Dict[str, Any]) -> Dict[str, Any]:
    citation = _normalise_citation(entry.get("agent", "unknown"), claim)
    citation["source_output_id"] = entry.get("output_id")
    citation["source_revision"] = entry.get("source_revision")
    return citation


def _extract_citations_from_sa_outputs(sa_outputs: list) -> List[Dict[str, Any]]:
    """Collect positive CitedClaim dicts with replay and exact Output lineage."""
    citation_fields = [
        "imaging_citations", "oncology_citations", "radiation_citations",
        "pharmacy_citations",
        "molecular_citations", "surgical_rationale", "neurosurgery_citations",
        "surgical_citations", "audit_findings",
    ]
    nested_citation_fields = [
        "drug_safety_disclosures", "clinical_trial_options",
    ]
    all_citations = []
    for entry in sa_outputs:
        if not isinstance(entry, dict):
            continue
        agent = entry.get("agent", "unknown")
        output = entry.get("output", {})
        if not isinstance(output, dict):
            continue
        for field in citation_fields:
            claims = output.get(field, [])
            if not isinstance(claims, list):
                continue
            for c in claims:
                if _is_positive_evidence_citation(c):
                    all_citations.append(_citation_with_source_generation(entry, c))
        for field in nested_citation_fields:
            items = output.get(field, [])
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                nested = item.get("citation")
                if _is_positive_evidence_citation(nested):
                    all_citations.append(_citation_with_source_generation(entry, nested))
    return all_citations


def _extract_age(text: str) -> Optional[int]:
    match = re.search(r"(\d{1,3})\s*[岁Yy]|年龄\s*[:：]?\s*(\d{1,3})", text or "")
    if not match:
        return None
    age = int(next(group for group in match.groups() if group))
    return age if 0 < age < 120 else None


def _truthy_from_text(text: str, positive: list[str], negative: list[str]) -> Optional[bool]:
    lower = (text or "").lower()
    if any(marker.lower() in lower for marker in negative):
        return False
    if any(marker.lower() in lower for marker in positive):
        return True
    return None


def _extract_has_extracranial_metastases(text: str) -> Optional[bool]:
    lower = (text or "").lower()
    if re.search(r"无颅外转移|未见颅外转移|no extracranial metast", lower):
        return False
    patterns = (
        r"颅外转移",
        r"肺及颅内转移",
        r"肺部?[^。；\n]{0,12}转移",
        r"双肺[^。；\n]{0,12}转移",
        r"肝[^。；\n]{0,12}转移",
        r"骨[^。；\n]{0,12}转移",
        r"肾[^。；\n]{0,12}转移",
        r"淋巴结[^。；\n]{0,12}转移",
        r"纵隔[^。；\n]{0,12}转移",
        r"extracranial metast",
    )
    return True if any(re.search(pattern, lower) for pattern in patterns) else None


def _derive_prognostic_context(state: MDTState, sa_outputs: list[Dict[str, Any]]) -> Dict[str, Any]:
    """Build deterministic disease-specific prognosis context for Orchestrator synthesis.

    This node-level helper does not write clinical prose. It extracts candidate
    factors from SA structured outputs and the raw patient record, then delegates
    score applicability/calculation to prognostic_scoring_skill.
    """
    patient_text = state.get("patient_input", "") or ""
    combined_text = patient_text
    factors: Dict[str, Any] = {
        "tumor_type": None,
        "kps": None,
        "age": _extract_age(patient_text),
        "n_brain_mets": None,
        "has_ecm": None,
        "molecular_positive": None,
        "breast_subtype": None,
        "sources": [],
    }

    for entry in sa_outputs or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("output"), dict):
            continue
        agent = entry.get("agent", "unknown")
        output = entry["output"]
        combined_text += "\n" + json.dumps(output, ensure_ascii=False)
        if agent == "primary-oncology-specialist" or "oncology" in str(agent):
            factors["tumor_type"] = factors["tumor_type"] or output.get("primary_tumor_type")
            factors["kps"] = factors["kps"] if factors["kps"] is not None else output.get("kps_score")
            factors["sources"].append({"agent": agent, "fields": ["primary_tumor_type", "kps_score", "systemic_control_status"]})
        if agent == "imaging-specialist":
            factors["n_brain_mets"] = factors["n_brain_mets"] if factors["n_brain_mets"] is not None else output.get("lesion_count")
            factors["sources"].append({"agent": agent, "fields": ["lesion_count"]})
        if agent == "molecular-pathology-specialist":
            details = " ".join(str(x) for x in output.get("variant_details", []) or [])
            if factors["molecular_positive"] is None:
                factors["molecular_positive"] = _truthy_from_text(
                    details,
                    positive=["EGFR", "ALK", "exon 19", "L858R", "ALK fusion"],
                    negative=["EGFR阴性", "ALK阴性", "wild-type", "野生型"],
                )
            if factors["breast_subtype"] is None:
                factors["breast_subtype"] = output.get("breast_subtype")
            factors["sources"].append({"agent": agent, "fields": ["variant_details", "breast_subtype"]})

    if not factors["tumor_type"]:
        diagnosis_match = re.search(r"(非小细胞肺癌|肺腺癌|小细胞肺癌|乳腺癌|黑色素瘤|结直肠癌|胃癌|贲门癌|食管癌|肾细胞癌|NSCLC|SCLC|breast|melanoma|colorectal|gastric|renal)", combined_text, re.IGNORECASE)
        if diagnosis_match:
            factors["tumor_type"] = diagnosis_match.group(1)
    if factors["kps"] is None:
        kps_match = re.search(r"KPS\s*[:：]?\s*(\d{2,3})|KPS评分为\s*(\d{2,3})|KPS\s*(\d{2,3})\s*分", combined_text, re.IGNORECASE)
        if kps_match:
            factors["kps"] = next(int(g) for g in kps_match.groups() if g)
    if factors["has_ecm"] is None:
        factors["has_ecm"] = _extract_has_extracranial_metastases(combined_text)

    if not factors["tumor_type"]:
        return {
            "applicable": False,
            "can_calculate": False,
            "reason": "No primary tumor type available for disease-specific GPA selection.",
            "extracted_factors": factors,
        }

    scoring = calculate_ds_gpa_structured(
        tumor_type_raw=str(factors["tumor_type"]),
        kps=factors["kps"],
        age=factors["age"],
        n_brain_mets=factors["n_brain_mets"],
        has_ecm=factors["has_ecm"],
        molecular_positive=factors["molecular_positive"],
        breast_subtype=factors["breast_subtype"],
    )
    return {
        "extracted_factors": factors,
        "scoring_result": scoring,
        "orchestrator_instruction": (
            "Use this prognosis context in prognostic_assessment. If can_calculate=false, "
            "state why the disease-specific GPA cannot be reliably calculated and list missing factors. "
            "Do not invent DS-GPA points, median OS, or treatment intent beyond this context and SA evidence."
        ),
    }


@with_run_evidence
def node_citation_verify(state: MDTState):
    """Validate claim/receipt binding and saved source identity without tools or LLMs.

    verified=True is physical provenance only; semantic support and patient
    applicability remain separate audit decisions.
    """
    from nodes.node_citation_verify.scripts.verify_citations import verify_citations, compute_egr

    final_report = state.get("final_report", "")
    if not final_report:
        return {"messages": [SystemMessage(content="[Citation Verify] No final_report found — skipped.")]}

    try:
        report_dict = json.loads(final_report)
    except (json.JSONDecodeError, TypeError):
        return {"messages": [SystemMessage(content="[Citation Verify] final_report is not valid JSON — skipped.")]}

    citations = report_dict.get("claim_citations", [])
    if not citations:
        return {"messages": [SystemMessage(content="[Citation Verify] No claim_citations in report — skipped.")]}

    print(f"🔍 [Citation Verify] Validating saved receipts for {len(citations)} citations...")
    updated_citations, n_verified, n_failed, n_skipped = verify_citations(
        citations, evidence_receipts=state.get("evidence_receipts", []))
    egr = compute_egr(updated_citations)

    report_dict["claim_citations"] = updated_citations
    report_dict.setdefault("evidence_policy_events", []).extend(deepcopy(current_context().get("policy_events", [])))
    assessment = report_dict.get("systemic_assessment")
    if isinstance(assessment, dict):
        by_claim = {c["claim_id"]: c for c in updated_citations if c.get("claim_id")}
        for alignment in assessment.get("evidence_alignment", []):
            refs = alignment.get("evidence_ids") or [alignment.get("claim_id")]
            rows = [by_claim.get(ref, {}) for ref in refs]
            statuses = [row.get("physical_replay_status", "replayable" if row.get("verified") else "not_checked") for row in rows]
            alignment["physical_replay_status"] = ("blocked_by_policy" if "blocked_by_policy" in statuses
                else "failed" if "failed" in statuses
                else "replayable" if statuses and all(x == "replayable" for x in statuses) else "not_checked")
    updated_report = json.dumps(report_dict, ensure_ascii=False, indent=2)

    print(f"  → verified={n_verified}  failed={n_failed}  skipped(pmid)={n_skipped}  EGR={egr:.3f}")
    msg = SystemMessage(content=(
        f"[Citation Verify] verified={n_verified}/{len(citations)}  "
        f"failed={n_failed}  skipped(pmid)={n_skipped}  "
        f"pre-EGR={egr:.3f}"
    ))
    return {"final_report": updated_report, "messages": [msg]}


_INLINE_CITATION_RE = re.compile(r"\[([^\[\]]{3,220})\]")
_OPAQUE_INLINE_CITATION_RE = re.compile(r"\[[cC]\d+\]")
_REF_INLINE_CITATION_RE = re.compile(r"\[REF-(\d+)\]", re.IGNORECASE)
_REF_BARE_RE = re.compile(r"\bREF-(\d+)\b", re.IGNORECASE)
_INLINE_CITATION_MARKERS = (
    "pubmed", "pmid", "oncokb", "nccn", "esmo", "asco", "sno",
    "local:", "patient mri", "reference:", "dailymed", "openfda",
    "patient record", "patient observation", "local_cns", "cns drug",
    "local guideline", "local_guideline", "drug label", "review_",
)
_INLINE_EVIDENCE_GAP_MARKERS = (
    "需临床医师补充",
    "补充关键文献",
    "未检索到",
    "未找到",
    "未返回",
    "未获得",
    "无可审计",
    "证据缺口",
    "证据不足",
    "no citation",
    "no reference",
    "evidence gap",
    "no successful",
    "insufficient evidence",
    "insufficiently supported",
    "reference needed",
)
_HIGH_RISK_REPORT_FIELDS = (
    "primary_tumor_assessment", "radiation_plan", "systemic_therapy_recommendation",
    "molecular_profile", "surgical_assessment", "mdt_consensus", "dissenting_opinions",
)
_HIGH_RISK_CLAIM_RE = re.compile(
    r"(\d+(?:\.\d+)?\s*(?:gy|mg|μg|ug)|wbrt|srs|fsrt|ha-wbrt|"
    r"全脑放疗|立体定向|手术|切除|kras|egfr|oncokb|"
    r"西妥昔|帕尼|卡培他滨|替莫唑胺|贝伐)",
    re.IGNORECASE,
)


def _normalise_ref_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def _iter_report_strings(obj: Any, path: str = ""):
    if isinstance(obj, str):
        yield path, obj
    elif isinstance(obj, dict):
        for key, value in obj.items():
            if key == "claim_citations":
                continue
            child = f"{path}.{key}" if path else str(key)
            yield from _iter_report_strings(value, child)
    elif isinstance(obj, list):
        for idx, value in enumerate(obj):
            yield from _iter_report_strings(value, f"{path}[{idx}]")


def _json_pointer_escape(part: str) -> str:
    return str(part).replace("~", "~0").replace("/", "~1")


def _json_pointer_unescape(part: str) -> str:
    return str(part).replace("~1", "/").replace("~0", "~")


def _json_pointer_from_path(path: str) -> str:
    """Convert local dotted/list paths to RFC-6901-style JSON Pointers."""
    if not path:
        return ""
    parts: list[str] = []
    for segment in str(path).split("."):
        pos = 0
        name_match = re.match(r"^[^\[]+", segment)
        if name_match:
            parts.append(_json_pointer_escape(name_match.group(0)))
            pos = name_match.end()
        for idx_match in re.finditer(r"\[(\d+)\]", segment[pos:]):
            parts.append(idx_match.group(1))
    return "/" + "/".join(parts)


def _get_by_json_pointer(obj: Any, pointer: str) -> Any:
    if pointer == "":
        return obj
    current = obj
    for raw_part in str(pointer or "").lstrip("/").split("/"):
        part = _json_pointer_unescape(raw_part)
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current[part]
        else:
            raise KeyError(pointer)
    return current


def _replace_by_json_pointer(obj: Any, pointer: str, value: Any) -> None:
    if pointer == "":
        raise ValueError("refuse to replace root report object")
    parts = [_json_pointer_unescape(part) for part in str(pointer or "").lstrip("/").split("/")]
    current = obj
    for part in parts[:-1]:
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict):
            current = current[part]
        else:
            raise KeyError(pointer)
    leaf = parts[-1]
    if isinstance(current, list):
        current[int(leaf)] = value
    elif isinstance(current, dict):
        current[leaf] = value
    else:
        raise KeyError(pointer)


def _inline_ref_has_structured_match(ref: str, citations: list[Dict[str, Any]]) -> bool:
    ref_norm = _normalise_ref_text(ref)
    if not ref_norm:
        return False
    ref_lc = ref.lower()
    for citation in citations:
        display_label = _citation_display_label(citation)
        haystack = " ".join(
            [display_label]
            + [
                str(citation.get(key) or "")
                for key in (
                    "citation", "evidence_level", "source_agent", "tool_name",
                    "source_core_summary", "claim",
                )
            ]
        )
        hay_norm = _normalise_ref_text(haystack)
        citation_norms = {
            _normalise_ref_text(str(citation.get("citation") or "")),
            _normalise_ref_text(display_label),
        }
        citation_norms.discard("")
        if ref_norm in citation_norms:
            return True
        if ref_norm in hay_norm or hay_norm in ref_norm:
            return True
        stripped_ref_norm = _normalise_ref_text(
            re.sub(r"^\s*(drug label|dailymed|openfda)\s*:\s*", "", ref, flags=re.IGNORECASE)
        )
        if stripped_ref_norm and stripped_ref_norm in citation_norms:
            return True
        pmid_match = re.search(r"pmid\D*(\d+)", ref, re.IGNORECASE)
        if pmid_match and pmid_match.group(1) in hay_norm:
            return True
        if "oncokb" in ref_lc and "oncokb" in haystack.lower():
            return True
        if any(src in ref_lc for src in ("nccn", "esmo", "asco", "sno", "local:", "review_")) and any(
            src in haystack.lower() for src in ("nccn", "esmo", "asco", "sno")
        ):
            return True
        if any(src in ref_lc for src in ("patient mri", "patient record", "patient observation")) and (
            "patient" in haystack.lower() or citation.get("tool_name") == "patient_record"
        ):
            return True
    return False


def _citation_matches_inline_ref(ref: str, citation: Dict[str, Any]) -> bool:
    return _inline_ref_has_structured_match(ref, [citation])


def _is_patient_record_citation(citation: Dict[str, Any]) -> bool:
    tool = str(citation.get("tool_name") or "").strip().lower()
    citation_type = str(citation.get("citation_type") or "").strip().lower()
    blob = " ".join(
        str(citation.get(key) or "")
        for key in ("citation", "claim", "source_core_summary", "evidence_level")
    ).lower()
    if citation_type == "patient_record" or tool == "patient_record":
        return True
    return any(marker in blob for marker in ("patient record", "patient observation", "patient mri", "病历", "患者记录"))


def _is_context_only_citation(citation: Dict[str, Any]) -> bool:
    tool = str(citation.get("tool_name") or "").strip().lower()
    citation_type = str(citation.get("citation_type") or "").strip().lower()
    evidence_level = str(citation.get("evidence_level") or "").strip().lower()
    blob = " ".join(
        str(citation.get(key) or "")
        for key in ("citation", "claim", "source_core_summary")
    ).lower()
    if _is_patient_record_citation(citation):
        return True
    if tool in {"drug_label_lookup_skill", "cns_drug_db_skill"}:
        return True
    if citation_type in {"drug_label", "cns_penetration", "cns_drug"}:
        return True
    return "drug label" in evidence_level or "dailymed" in blob or "cns penetration" in blob


def _is_clinical_support_citation(citation: Dict[str, Any]) -> bool:
    tool = str(citation.get("tool_name") or "").strip().lower()
    citation_type = str(citation.get("citation_type") or "").strip().lower()
    blob = " ".join(
        str(citation.get(key) or "")
        for key in ("citation", "claim", "source_core_summary", "evidence_level")
    ).lower()
    if tool in {"pubmed_search_skill", "oncokb_query_skill", "search_evidence", "fetch_evidence_passage"}:
        return True
    if citation_type in {"pubmed", "oncokb", "guideline", "local_guideline"}:
        return True
    return any(marker in blob for marker in ("pmid", "oncokb", "nccn", "esmo", "asco", "sno", "guideline"))


def _high_risk_support_boundary_warnings(report_dict: Dict[str, Any]) -> list[str]:
    citations = report_dict.get("claim_citations") or []
    if not isinstance(citations, list):
        return []
    warnings: list[str] = []
    for field in _HIGH_RISK_REPORT_FIELDS:
        text = report_dict.get(field)
        if not isinstance(text, str) or not _HIGH_RISK_CLAIM_RE.search(text):
            continue
        refs = _valid_inline_refs(text, citations)
        if not refs:
            continue
        matched: list[Dict[str, Any]] = []
        for citation in citations:
            if not isinstance(citation, dict):
                continue
            if any(_citation_matches_inline_ref(ref, citation) for ref in refs):
                matched.append(citation)
        if not matched:
            continue
        if all(_is_patient_record_citation(citation) for citation in matched):
            warnings.append(
                f"{field}: high-risk recommendation is cited only to patient-record facts; "
                "semantic auditor should confirm whether guideline/literature support is also required."
            )
            continue
        if all(_is_context_only_citation(citation) for citation in matched) and not any(
            _is_clinical_support_citation(citation) for citation in matched
        ):
            warnings.append(
                f"{field}: high-risk recommendation is cited only to context/safety sources "
                "(patient record, drug label, or CNS penetration); semantic auditor should confirm efficacy/indication support."
            )
    return warnings[:8]


_INLINE_CITATION_SYNONYMS = {
    "卡培他滨": ("capecitabine",),
    "替莫唑胺": ("temozolomide",),
    "曲氟尿苷": ("trifluridine", "tas-102"),
    "维生素k": ("vitamin k",),
    "血小板": ("platelet", "platelets"),
    "肾": ("renal", "kidney"),
    "肝": ("hepatic", "liver"),
}


def _is_evidence_gap_statement(text: str) -> bool:
    text_lc = str(text or "").lower()
    return any(
        marker in text_lc
        for marker in (
            "evidence gap",
            "no auditable",
            "not verified",
            "未提供可审计",
            "未获得可审计",
            "无可审计",
            "证据缺口",
            "证据不足",
            "未检索到",
            "未能获得",
            "不能据此推断",
            "不能做出",
        )
    )


def _strip_non_gap_inline_refs_from_gap_sentences(text: str) -> str:
    parts = re.split(r"([。！？!?；;])", str(text or ""))
    cleaned_parts: list[str] = []
    for idx in range(0, len(parts), 2):
        sentence = parts[idx]
        punct = parts[idx + 1] if idx + 1 < len(parts) else ""
        if _is_evidence_gap_statement(sentence):
            sentence = _INLINE_CITATION_RE.sub(
                lambda m: (
                    m.group(0)
                    if any(marker in m.group(1).lower() for marker in _INLINE_EVIDENCE_GAP_MARKERS)
                    else ""
                ),
                sentence,
            )
        cleaned_parts.append(sentence + punct)
    return "".join(cleaned_parts)


def _citation_relevance_score(path: str, text: str, citation: Dict[str, Any]) -> int:
    haystack = " ".join(
        str(citation.get(key) or "")
        for key in ("claim", "citation", "source_core_summary", "tool_name", "source_agent")
    ).lower()
    text_lc = text.lower()
    score = 0

    for token in _claim_tokens(text):
        if token in haystack:
            score += 1

    for zh, aliases in _INLINE_CITATION_SYNONYMS.items():
        if zh in text_lc and any(alias in haystack for alias in aliases):
            score += 4

    if "systemic_therapy_recommendation" in path:
        if citation.get("source_agent") in {"primary-oncology-specialist", "molecular-pathology-specialist"}:
            score += 2
        if citation.get("tool_name") in {"drug_label_lookup_skill", "cns_drug_db_skill", "pubmed_search_skill", "oncokb_query_skill"}:
            score += 2
    elif "radiation_plan" in path or "mdt_consensus" in path or "dissenting_opinions" in path:
        if citation.get("source_agent") == "radiation-oncology-specialist":
            score += 2
        if citation.get("tool_name") in {"search_evidence", "fetch_evidence_passage"}:
            score += 1
    elif "surgical_assessment" in path:
        if citation.get("source_agent") == "neurosurgery-specialist":
            score += 3
    elif "molecular_profile" in path:
        if citation.get("source_agent") in {"molecular-pathology-specialist", "primary-oncology-specialist"}:
            score += 2
        if citation.get("tool_name") == "oncokb_query_skill":
            score += 2

    return score


def _best_inline_citation_for_text(path: str, text: str, citations: list[Dict[str, Any]]) -> str | None:
    candidates = [
        c for c in citations
        if isinstance(c, dict) and c.get("citation") and c.get("verified") is not False
    ]
    if not candidates:
        return None
    best = max(candidates, key=lambda c: _citation_relevance_score(path, text, c))
    if _citation_relevance_score(path, text, best) <= 0:
        return None
    return str(best.get("citation"))


def _valid_inline_refs(text: str, citations: list[Dict[str, Any]] | None = None) -> list[str]:
    refs: list[str] = []
    for ref in _INLINE_CITATION_RE.findall(text):
        cleaned = ref.strip()
        cleaned_lc = cleaned.lower()
        if any(gap_marker in cleaned_lc for gap_marker in _INLINE_EVIDENCE_GAP_MARKERS):
            continue
        if any(marker in cleaned_lc for marker in _INLINE_CITATION_MARKERS):
            refs.append(cleaned)
            continue
        if citations and _inline_ref_has_structured_match(cleaned, citations):
            refs.append(cleaned)
    return refs


def _strip_inline_evidence_gap_refs(text: str) -> str:
    return _INLINE_CITATION_RE.sub(
        lambda m: (
            ""
            if any(gap_marker in m.group(1).lower() for gap_marker in _INLINE_EVIDENCE_GAP_MARKERS)
            else m.group(0)
        ),
        str(text or ""),
    )


def _ensure_high_risk_inline_citations(report_dict: Dict[str, Any]) -> None:
    """Deterministically add a real inline citation when the LLM used only placeholders."""
    citations = report_dict.get("claim_citations", []) or []
    for field in _HIGH_RISK_REPORT_FIELDS:
        text = report_dict.get(field)
        if not isinstance(text, str):
            continue
        if not _HIGH_RISK_CLAIM_RE.search(text):
            continue
        stripped_text = _strip_inline_evidence_gap_refs(text)
        if stripped_text != text:
            report_dict[field] = stripped_text
            text = stripped_text
        if _is_evidence_gap_statement(text):
            cleaned = _strip_non_gap_inline_refs_from_gap_sentences(text)
            if cleaned != text:
                report_dict[field] = cleaned
                text = cleaned
        if _valid_inline_refs(text, citations):
            continue
        if _is_evidence_gap_statement(text):
            continue
        citation = _best_inline_citation_for_text(field, text, citations)
        if citation:
            report_dict[field] = text.rstrip() + f"[{citation}]"


def _is_missing_value(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip().lower()
    return text in {"", "none", "null", "n/a", "na", "unknown", "未提供", "不详", "未知", "无法评估"}


def _report_actionability_warnings(report_dict: Dict[str, Any]) -> list[str]:
    """Flag reports whose executable recommendations outrun core case facts."""
    if current_context().get('evidence_handoff_version'):
        from skills.evidence_reliability.scripts.report import actionability_warnings
        return actionability_warnings(report_dict)
    warnings: list[str] = []
    patient_summary = report_dict.get("patient_summary") or {}
    imaging = report_dict.get("imaging_assessment") or {}
    missing_items = report_dict.get("missing_data_that_changes_decision") or []
    missing_text = " ".join(str(x) for x in missing_items if x)

    kps_missing = _is_missing_value(patient_summary.get("kps_score")) or "KPS" in missing_text
    lesion_count_missing = _is_missing_value(imaging.get("lesion_count")) or (
        "病灶" in missing_text and "数量" in missing_text
    )
    max_diameter_missing = _is_missing_value(imaging.get("max_diameter_cm")) or "最大径" in missing_text
    primary_text = str(patient_summary.get("primary_diagnosis") or "")
    primary_unknown = bool(re.search(
        r"原发.*(?:未知|未明|不明|未确诊|未明确|不能.*确认|尚未.*证实)|"
        r"(?:病理|组织学).*(?:未确诊|未明确|缺失|需.*确认)|"
        r"疑(?:肺源性|NSCLC|非小细胞肺癌)|primary unknown|unknown primary|CUP",
        primary_text + " " + missing_text,
        flags=re.IGNORECASE,
    ))
    not_assessed_fields = [
        field for field in (
            "primary_tumor_assessment",
            "molecular_profile",
            "surgical_assessment",
            "radiation_plan",
            "systemic_therapy_recommendation",
        )
        if "Not assessed" in str(report_dict.get(field) or "")
    ]

    if kps_missing:
        warnings.append("KPS/PS缺失：局部治疗强度、系统治疗耐受性和DS-GPA均不得作为已定执行条件。")
    if lesion_count_missing or max_diameter_missing:
        warnings.append("当前脑转移病灶数或最大径缺失：SRS/fSRT/WBRT/手术排序只能作为条件性讨论。")
    if primary_unknown:
        warnings.append("原发肿瘤类型未明：系统治疗和疾病特异性预后模型不可执行化。")
    if not_assessed_fields:
        warnings.append("存在未调用专科模块：" + ", ".join(not_assessed_fields) + "；相关治疗域不可作为完整MDT结论。")

    high_risk_text = "\n".join(
        str(report_dict.get(field) or "")
        for field in (
            "mdt_consensus",
            "radiation_plan",
            "systemic_therapy_recommendation",
            "surgical_assessment",
        )
    )
    for option in report_dict.get("treatment_options") or []:
        if isinstance(option, dict):
            high_risk_text += "\n" + str(option.get("modality_or_action") or "")
    has_executable_language = bool(re.search(
        r"首选|优先|立即|尽快|推荐|建议|应当|实施|启动|continue|recommend|preferred",
        high_risk_text,
        flags=re.IGNORECASE,
    ))
    has_specific_dose_or_drug = bool(re.search(
        r"\b\d+(?:\.\d+)?\s*Gy\b|奥希替尼|伏美替尼|阿法替尼|贝伐|durvalumab|osimertinib|WBRT|SRS|fSRT",
        high_risk_text,
        flags=re.IGNORECASE,
    ))
    if warnings and has_executable_language and has_specific_dose_or_drug:
        warnings.append("报告含具体治疗/剂量/药物方向；在上述缺失项补齐前必须视为条件性MDT讨论，而非可直接执行医嘱。")
    return warnings[:8]


def _downgrade_actionable_language_for_missing_data(report_dict: Dict[str, Any], warnings: list[str]) -> None:
    if not warnings or current_context().get("evidence_handoff_version"):
        return
    disclaimer = (
        "【资料完整性限制】由于关键决策变量缺失，以下治疗路径仅为条件性MDT讨论，"
        "需补齐缺失资料并由临床团队复核后方可转化为可执行医嘱。"
    )
    for field in (
        "mdt_consensus",
        "radiation_plan",
        "systemic_therapy_recommendation",
        "surgical_assessment",
    ):
        text = report_dict.get(field)
        if isinstance(text, str) and disclaimer not in text:
            report_dict[field] = disclaimer + text
    for option in report_dict.get("treatment_options") or []:
        if not isinstance(option, dict):
            continue
        risks = str(option.get("risks_or_limitations") or "")
        if disclaimer not in risks:
            option["risks_or_limitations"] = (risks + " " + disclaimer).strip()


def _build_inline_citation_patch_requests(
    report_dict: Dict[str, Any],
    structured_errors: list[Dict[str, Any]],
) -> list[Dict[str, Any]]:
    """Build deterministic JSON Patch-style repairs for citation-only failures."""
    citations = report_dict.get("claim_citations", []) or []
    requests: list[Dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    for err in structured_errors:
        pointer = err.get("json_pointer")
        path = err.get("path") or ""
        reason = err.get("reason") or ""
        if not pointer or (pointer, reason) in seen:
            continue
        seen.add((pointer, reason))
        try:
            text = _get_by_json_pointer(report_dict, pointer)
        except Exception:
            continue
        if not isinstance(text, str) or _is_evidence_gap_statement(text):
            continue

        replacement: str | None = None
        citation = _best_inline_citation_for_text(path, text, citations)
        if reason == "high_risk_missing_inline" and citation:
            replacement = text.rstrip() + f"[{citation}]"
        elif reason == "inline_not_structured" and citation and err.get("ref"):
            replacement = text.replace(f"[{err['ref']}]", f"[{citation}]", 1)

        if replacement and replacement != text:
            requests.append({
                "op": "replace",
                "path": pointer,
                "from_value": text,
                "value": replacement,
                "reason": reason,
                "source_error": err.get("message") or "",
            })
    return requests[:12]


def _ref_id_from_value(value: str) -> str | None:
    text = str(value or "").strip()
    text = re.sub(r"^[\[]|[\]]$", "", text).strip().upper().replace("_", "-")
    match = re.fullmatch(r"REF-(\d+)", text)
    if not match:
        return None
    return f"REF-{int(match.group(1))}"


def _build_citation_ref_map(citations: list[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    return {f"REF-{idx + 1}": citation for idx, citation in enumerate(citations or [])}


def _citation_display_label(citation: Dict[str, Any]) -> str:
    raw = str(citation.get("citation") or "").strip()
    if not raw:
        return "Reference unavailable"
    if raw.upper().startswith("PMID:"):
        pmid = raw.split(":", 1)[1].strip()
        return f"PubMed: PMID {pmid}" if pmid else "PubMed: PMID unavailable"
    lowered = raw.lower()
    if "dailymed" in lowered or "openfda" in lowered or "label" in lowered:
        return raw if raw.lower().startswith(("dailymed", "openfda")) else f"Drug label: {raw}"
    return raw


def _restore_ref_citations_and_substitute(
    report_dict: Dict[str, Any],
    source_citations: list[Dict[str, Any]],
) -> tuple[Dict[str, Any], list[str], Dict[str, Dict[str, Any]]]:
    """Replace REF handles with display citations and rebuild claim_citations from source cache.

    The LLM may use REF ids in text, treatment_options.evidence_citation_ids,
    and/or temporary claim_citations. This deterministic pass resolves valid
    refs, records exact invalid locations, and deep-copies provenance from the
    upstream SA CitedClaims instead of trusting LLM-copied physical metadata.
    """
    ref_map = _build_citation_ref_map(source_citations)
    used_refs: set[str] = set()
    errors: list[str] = []

    def note_ref(ref_num: str, path: str) -> str:
        ref_id = f"REF-{int(ref_num)}"
        if ref_id not in ref_map:
            errors.append(f"{path}: unknown citation reference [{ref_id}] (available: REF-1..REF-{len(ref_map)})")
            return ref_id
        used_refs.add(ref_id)
        return ref_id

    def replace_bracket(match: re.Match[str], path: str) -> str:
        ref_id = note_ref(match.group(1), path)
        citation = ref_map.get(ref_id)
        if not citation:
            return f"[{ref_id}]"
        return f"[{_citation_display_label(citation)}]"

    def replace_bare(match: re.Match[str], path: str) -> str:
        ref_id = note_ref(match.group(1), path)
        citation = ref_map.get(ref_id)
        return _citation_display_label(citation) if citation else ref_id

    def walk(obj: Any, path: str = "") -> Any:
        if isinstance(obj, str):
            ref_id = _ref_id_from_value(obj)
            if ref_id:
                ref_num = ref_id.split("-", 1)[1]
                note_ref(ref_num, path or "<root>")
                citation = ref_map.get(ref_id)
                return citation.get("citation") if citation else obj
            text = _REF_INLINE_CITATION_RE.sub(lambda m: replace_bracket(m, path or "<root>"), obj)
            text = _REF_BARE_RE.sub(lambda m: replace_bare(m, path or "<root>"), text)
            return text
        if isinstance(obj, list):
            return [walk(value, f"{path}[{idx}]") for idx, value in enumerate(obj)]
        if isinstance(obj, dict):
            return {
                key: walk(value, f"{path}.{key}" if path else str(key))
                for key, value in obj.items()
                if key != "claim_citations"
            }
        return obj

    draft_by_ref = {}
    # First collect REF ids from temporary claim_citations; these entries may
    # not appear in prose if the model cited only the option-level field.
    for idx, temp_citation in enumerate(report_dict.get("claim_citations") or []):
        if not isinstance(temp_citation, dict):
            continue
        ref_id = _ref_id_from_value(str(temp_citation.get("citation") or ""))
        if ref_id:
            note_ref(ref_id.split("-", 1)[1], f"claim_citations[{idx}].citation")
            candidate_draft = {}
            for key in ("claim", "evidence_level"):
                value = temp_citation.get(key)
                path = f"claim_citations[{idx}].{key}"
                if isinstance(value, str) and _REF_BARE_RE.search(value):
                    if key == "claim":
                        errors.append(
                            f"{path}: atomic claim for {ref_id} must not contain another REF; "
                            "split claims so each has exactly one citation source"
                        )
                    else:
                        errors.append(f"{path}: evidence level must be a literal level, not a REF")
                    candidate_draft[key] = value
                else:
                    candidate_draft[key] = walk(value, path)
            if ref_id in draft_by_ref and any(candidate_draft.get(k) != draft_by_ref[ref_id].get(k) for k in ("claim", "evidence_level")):
                errors.append(f"claim_citations[{idx}]: conflicting revisions for {ref_id}; use one claim per REF")
            else:
                draft_by_ref[ref_id] = candidate_draft

    processed = walk(report_dict)
    processed["claim_citations"] = []
    ordered_refs = sorted(used_refs, key=lambda value: int(value.split("-", 1)[1]))
    for ref_id in ordered_refs:
        if ref_id not in ref_map:
            continue
        path = f"claim_citations[{len(processed['claim_citations'])}]"
        citation = _restore_citation_provenance(ref_map[ref_id], draft_by_ref.get(ref_id, {}))
        errors.extend(_citation_lineage_errors(ref_id, ref_map[ref_id], citation, path))
        processed["claim_citations"].append(citation)
    return processed, errors, ref_map


def node_inline_citation_audit(state: MDTState):
    """Ensure visible inline citations are backed by structured claim_citations."""
    final_report = state.get("final_report", "")
    try:
        report_dict = json.loads(final_report)
    except (json.JSONDecodeError, TypeError):
        return {
            "inline_citation_audit_passed": False,
            "inline_citation_audit_status": "fatal_structure_issue",
            "inline_citation_audit_errors": ["final_report is not valid JSON"],
            "inline_citation_audit_structured_errors": [{
                "path": "",
                "json_pointer": "",
                "reason": "invalid_json",
                "message": "final_report is not valid JSON",
            }],
            "inline_citation_patch_requests": [],
            "messages": [SystemMessage(content="[Inline Citation Audit] FAIL — final_report is not valid JSON.")],
        }

    citations = report_dict.get("claim_citations", []) or []
    postprocess_errors = list(state.get("citation_ref_postprocess_errors") or [])
    errors: list[str] = list(postprocess_errors)
    structured_errors: list[Dict[str, Any]] = []

    def add_error(path: str, reason: str, message: str, ref: str | None = None) -> None:
        errors.append(message)
        structured_errors.append({
            "path": path,
            "json_pointer": _json_pointer_from_path(path),
            "reason": reason,
            "message": message,
            "ref": ref,
        })

    claim_identity_errors = False
    seen_claim_ids = {}
    for index, citation in enumerate(citations):
        if not isinstance(citation, dict):
            continue
        claim_id = citation.get("claim_id")
        path = f"claim_citations[{index}].claim_id"
        if not isinstance(claim_id, str) or not claim_id.strip():
            claim_identity_errors = True
            add_error(path, "invalid_claim_id", f"{path}: active claim ID must be non-empty")
        elif claim_id in seen_claim_ids:
            claim_identity_errors = True
            add_error(
                path, "duplicate_claim_id",
                f"{path}: duplicate active claim ID {claim_id!r}; "
                f"first used at claim_citations[{seen_claim_ids[claim_id]}]",
            )
        else:
            seen_claim_ids[claim_id] = index

    for path, text in _iter_report_strings(report_dict):
        opaque_refs = _OPAQUE_INLINE_CITATION_RE.findall(text)
        for ref in opaque_refs:
            add_error(
                path,
                "opaque_inline_id",
                f"{path}: opaque inline citation id is not allowed: {ref}; "
                "use only a registered [REF-X] before post-processing or the exact source label after post-processing",
                ref=ref,
            )
        residual_refs = _REF_INLINE_CITATION_RE.findall(text)
        for ref_num in residual_refs:
            add_error(
                path,
                "unresolved_ref",
                f"{path}: unresolved [REF-{int(ref_num)}] remained after citation post-processing; "
                "use only REF ids present in the SA citation map",
                ref=f"REF-{int(ref_num)}",
            )

        inline_refs = _valid_inline_refs(text, citations)
        for ref in inline_refs:
            if "search_evidence" in ref.lower() or "fetch_evidence_passage" in ref.lower():
                if not any(c.get("tool_name") in {"search_evidence", "fetch_evidence_passage"} for c in citations):
                    add_error(
                        path,
                        "inline_tool_unstructured",
                        f"{path}: inline tool reference lacks replayable structured citation: [{ref}]",
                        ref=ref,
                    )
                    continue
            if not _inline_ref_has_structured_match(ref, citations):
                add_error(
                    path,
                    "inline_not_structured",
                    f"{path}: inline citation not represented in claim_citations: [{ref}]",
                    ref=ref,
                )

        if path in _HIGH_RISK_REPORT_FIELDS and _HIGH_RISK_CLAIM_RE.search(text) and not inline_refs:
            add_error(
                path,
                "high_risk_missing_inline",
                f"{path}: high-risk recommendation text has no inline citation",
            )

    patch_requests = _build_inline_citation_patch_requests(report_dict, structured_errors)

    passed = not errors
    if passed:
        audit_status = "pass"
    elif postprocess_errors or claim_identity_errors:
        audit_status = "fatal_structure_issue"
    elif patch_requests:
        audit_status = "patchable_format_issue"
    else:
        audit_status = "semantic_review_required"

    print(f"🔍 [Inline Citation Audit] {'PASS' if passed else 'FAIL'}")
    if errors:
        for err in errors[:10]:
            print(f"  - {err}")

    msg = SystemMessage(content=(
        "[Inline Citation Audit] "
        + ("PASS — inline citations are represented in claim_citations."
           if passed else "FAIL — " + "; ".join(errors[:10]))
    ))
    return {
        "inline_citation_audit_passed": passed,
        "inline_citation_audit_status": audit_status,
        "inline_citation_audit_errors": errors,
        "inline_citation_audit_structured_errors": structured_errors,
        "inline_citation_patch_requests": patch_requests,
        "messages": [msg],
    }


def node_inline_citation_patch(state: MDTState):
    """Apply deterministic JSON Patch-style repairs for citation-only audit failures."""
    final_report = state.get("final_report", "")
    requests = state.get("inline_citation_patch_requests") or []
    try:
        report_dict = json.loads(final_report)
    except (json.JSONDecodeError, TypeError):
        return {
            "messages": [SystemMessage(content="[Inline Citation Patch] skipped — final_report is not valid JSON.")],
        }

    applied: list[Dict[str, Any]] = []
    skipped: list[str] = []
    for request in requests:
        if request.get("op") != "replace":
            continue
        pointer = request.get("path")
        if not pointer:
            continue
        try:
            current = _get_by_json_pointer(report_dict, pointer)
            if request.get("from_value") is not None and current != request.get("from_value"):
                skipped.append(f"{pointer}: current value changed before patch")
                continue
            _replace_by_json_pointer(report_dict, pointer, request.get("value"))
            applied.append({
                "op": "replace",
                "path": pointer,
                "reason": request.get("reason"),
            })
        except Exception as exc:
            skipped.append(f"{pointer}: {exc}")

    count = (state.get("inline_citation_patch_count", 0) or 0) + 1
    msg = SystemMessage(content=(
        f"[Inline Citation Patch] applied={len(applied)} skipped={len(skipped)} "
        f"attempt={count}. Deterministic JSON-pointer field repairs only; clinical synthesis unchanged."
    ))
    return {
        "final_report": json.dumps(report_dict, indent=2, ensure_ascii=False),
        "inline_citation_patch_count": count,
        "inline_citation_patch_requests": [],
        "messages": [msg],
    }


def _synthesis_ref_lookup(citations):
    lookup = {}
    for index, citation in enumerate(citations or []):
        identity = (
            citation.get("source_agent"), citation.get("source_output_id"),
            citation.get("source_revision"),
        )
        ref_id = f"REF-{index + 1}"
        if citation.get("claim_id"):
            id_key = (identity, citation["claim_id"])
            if id_key in lookup and lookup[id_key] != ref_id:
                lookup[id_key] = None
            else:
                lookup[id_key] = ref_id
        text_key = (identity, citation.get("claim"), citation.get("citation"))
        if text_key in lookup and lookup[text_key] != ref_id:
            lookup[text_key] = None
        else:
            lookup[text_key] = ref_id
    return lookup


def _synthesis_value_projection(value, ref_lookup=None, source_identity=None):
    """Remove replay bodies and replace indexed claims with their REF handle."""
    if isinstance(value, list):
        return [_synthesis_value_projection(item, ref_lookup, source_identity) for item in value]
    if not isinstance(value, dict):
        return deepcopy(value)
    if "claim" in value and "citation" in value:
        if ref_lookup is not None:
            ref_id = None
            if value.get("claim_id"):
                ref_id = ref_lookup.get((source_identity, value["claim_id"]))
            if ref_id is None:
                ref_id = ref_lookup.get((source_identity, value.get("claim"), value.get("citation")))
            if ref_id:
                return {
                    **({"claim_id": value["claim_id"]} if value.get("claim_id") else {}),
                    "citation_ref": ref_id,
                }
        return {key: deepcopy(value.get(key)) for key in (
            "claim_id", "claim", "citation", "evidence_level", "evidence_handle",
            "evidence_receipt_id", "citation_type", "claim_type", "source_agent",
        )}
    return {
        key: _synthesis_value_projection(item, ref_lookup, source_identity)
        for key, item in value.items()
    }


_REPORT_VIOLATION_FEEDBACK_MAX_ROWS = 12
_REPORT_VIOLATION_FEEDBACK_MAX_FIELD_CHARS = 4000
_REPORT_VIOLATION_FEEDBACK_FIELDS = (
    'rule_id', 'rule_name', 'severity', 'description', 'remediation', 'clinical_reason')


def _holistic_violation_feedback(audit, report_raw=None):
    """Bound stale safety feedback without truncating away a required repair."""
    source_sha256 = (hashlib.sha256(report_raw.encode()).hexdigest()
                     if isinstance(report_raw, str) and report_raw else None)
    audited_sha256 = audit.get('audited_report_sha256') if isinstance(audit, dict) else None
    if (source_sha256 and isinstance(audited_sha256, str)
            and audited_sha256 != source_sha256):
        return {'status': 'incomplete', 'source_report_sha256': source_sha256,
                'violations': [], 'error': 'violation_source_report_hash_mismatch'}
    rows = audit.get('detected_violations') if isinstance(audit, dict) else []
    rows = rows or []
    if not isinstance(rows, list) or len(rows) > _REPORT_VIOLATION_FEEDBACK_MAX_ROWS:
        return {'status': 'incomplete', 'source_report_sha256': source_sha256,
                'violations': [], 'error': 'violation_count_or_shape_exceeds_bounded_delivery'}
    projected = []
    for row in rows:
        if not isinstance(row, dict):
            return {'status': 'incomplete', 'source_report_sha256': source_sha256,
                    'violations': [], 'error': 'violation_row_is_not_an_object'}
        values = {key: row.get(key) for key in _REPORT_VIOLATION_FEEDBACK_FIELDS}
        if any(not isinstance(value, str) or not value.strip()
               or len(value) > _REPORT_VIOLATION_FEEDBACK_MAX_FIELD_CHARS
               for value in values.values()):
            return {'status': 'incomplete', 'source_report_sha256': source_sha256,
                    'violations': [], 'error': 'violation_field_exceeds_bounded_delivery'}
        projected.append(values)
    return {'status': 'complete', 'source_report_sha256': source_sha256,
            'violations': projected}


def _validated_stored_violation_feedback(stored):
    """Revalidate checkpoint feedback at the consumer, not only at creation."""
    if not isinstance(stored, dict):
        return {'status': 'incomplete', 'source_report_sha256': None,
                'violations': [], 'error': 'invalid_stored_violation_feedback',
                'stale_revision_feedback': True}
    if stored.get('status') == 'incomplete':
        return {
            'status': 'incomplete', 'source_report_sha256': None, 'violations': [],
            'error': str(stored.get('error') or 'stored_violation_delivery_incomplete')[:300],
            'stale_revision_feedback': True,
        }
    source_sha256 = stored.get('source_report_sha256')
    if (stored.get('status') != 'complete'
            or not isinstance(source_sha256, str)
            or not re.fullmatch(r'[0-9a-f]{64}', source_sha256)
            or not isinstance(stored.get('violations'), list)):
        return {'status': 'incomplete', 'source_report_sha256': None,
                'violations': [], 'error': 'invalid_stored_violation_feedback',
                'stale_revision_feedback': True}
    feedback = _holistic_violation_feedback({
        'detected_violations': stored['violations'],
        'audited_report_sha256': source_sha256,
    })
    if feedback['status'] == 'incomplete':
        feedback['error'] = 'invalid_stored_violation_feedback'
    feedback['source_report_sha256'] = source_sha256
    feedback['stale_revision_feedback'] = True
    return feedback


def _report_revision_feedback(state, previous_execution=None):
    previous_execution = (previous_execution if isinstance(previous_execution, dict)
                          else state.get('report_execution_receipt') or {})
    current = _holistic_violation_feedback(
        state.get('audit_result'), state.get('final_report'))
    stored = previous_execution.get('revision_feedback')
    if current['status'] == 'complete' and not current['violations'] and stored is not None:
        stored_hash = stored.get('source_report_sha256') if isinstance(stored, dict) else None
        if (isinstance(stored, dict) and stored.get('status') == 'complete'
                and stored.get('violations') == []
                and (stored_hash is None
                     or isinstance(stored_hash, str)
                     and re.fullmatch(r'[0-9a-f]{64}', stored_hash))):
            return current
        validated = _validated_stored_violation_feedback(stored)
        current_hash = current.get('source_report_sha256')
        if (validated['status'] == 'complete' and current_hash
                and validated.get('source_report_sha256') != current_hash):
            return {
                'status': 'incomplete', 'source_report_sha256': current_hash,
                'violations': [], 'error': 'stored_violation_source_report_hash_mismatch',
                'stale_revision_feedback': True,
            }
        return validated
    return current


def _report_revision_snapshot(report_json, source_citations):
    try:
        report = json.loads(report_json or '{}')
    except (TypeError, ValueError):
        return None
    if not isinstance(report, dict) or not report.get('claim_citations'):
        return None

    ref_by_source = {
        id(source): f'REF-{index + 1}'
        for index, source in enumerate(source_citations or [])
    }
    ref_claims = []
    active_sources = []
    for claim in report.get('claim_citations') or []:
        if not isinstance(claim, dict):
            return None
        identity = _citation_source_generation_identity(claim)
        if (not identity[0] or not identity[1] or type(identity[2]) is not int
                or identity[2] < 0 or not identity[3]):
            return None
        matches = [
            source for source in source_citations or []
            if _citation_source_generation_matches(source, identity)
        ]
        if len(matches) != 1:
            return None
        active_sources.append(matches[0])
        ref_claims.append({
            'claim_id': claim.get('claim_id'),
            'claim': claim.get('claim'),
            'citation': ref_by_source[id(matches[0])],
            'evidence_level': claim.get('evidence_level'),
        })

    labels = {}
    for source in active_sources:
        ref_id = ref_by_source[id(source)]
        for label in {str(source.get('citation') or '').strip(),
                      _citation_display_label(source)}:
            if not label:
                continue
            if label in labels and labels[label] != ref_id:
                labels[label] = None
            else:
                labels[label] = ref_id

    def restore_refs(value):
        if isinstance(value, list):
            return [restore_refs(item) for item in value]
        if isinstance(value, dict):
            return {key: restore_refs(item) for key, item in value.items()}
        if not isinstance(value, str):
            return deepcopy(value)
        if value in labels and labels[value]:
            return labels[value]
        restored = value
        for label in sorted((label for label, ref in labels.items() if ref),
                            key=len, reverse=True):
            restored = restored.replace(f'[{label}]', f'[{labels[label]}]')
        return restored

    excluded = {
        'claim_citations', 'systemic_assessment', 'cns_exposure_assessment',
        'pharmacy_assessment', 'workflow_validation', 'systemic_contract_warnings',
        'evidence_policy_events', 'report_metadata',
    }
    snapshot = {
        key: restore_refs(value) for key, value in report.items() if key not in excluded
    }
    snapshot['claim_citations'] = ref_claims
    return snapshot


def _report_claim_revision_context(state, citations, previous_execution):
    audit = state.get('audit_result') or {}
    audited_sha256 = audit.get('audited_report_sha256')
    if audit.get('audit_execution_status') == 'complete' and audited_sha256 is not None:
        current_report = state.get('final_report')
        current_sha256 = (hashlib.sha256(current_report.encode()).hexdigest()
                          if isinstance(current_report, str) and current_report else None)
        if current_sha256 != audited_sha256:
            return {
                'rows': [], 'delivery_error': None,
                'fatal_error': 'Claim audit feedback belongs to a different report identity',
                'preserved': False,
            }
    stored = previous_execution.get('claim_remediation')
    preserved = audit.get('audit_execution_status') != 'complete' and bool(stored)
    feedback_audit = ({
        'audit_execution_status': 'complete', 'audit_findings': stored,
    } if preserved else audit)
    try:
        remediation_report = json.loads(state.get('final_report') or '{}')
    except (TypeError, ValueError):
        remediation_report = None
    if preserved:
        remediation_report = None
    elif not isinstance(remediation_report, dict) or not remediation_report.get('claim_citations'):
        baseline = previous_execution.get('revision_baseline')
        remediation_report = baseline if isinstance(baseline, dict) else None
    delivery_error = None
    try:
        rows = _audit_claim_remediation(feedback_audit, report=remediation_report)
    except ClaimRemediationDeliveryError as exc:
        return {
            'rows': [], 'delivery_error': None, 'fatal_error': str(exc),
            'preserved': preserved,
        }
    except ValueError as exc:
        delivery_error = str(exc)
        findings = feedback_audit.get('audit_findings') or []
        rows = _audit_claim_remediation(
            feedback_audit, max_findings=max(1, len(findings)), report=remediation_report)
    return {
        'rows': _claim_revision_feedback_with_lineage(
            rows, state.get('final_report'), citations),
        'delivery_error': delivery_error,
        'preserved': preserved,
    }


def _report_audit_reuse_snapshot(audit, report_raw):
    if not isinstance(audit, dict) or audit.get('audit_execution_status') != 'complete':
        return None
    if not isinstance(report_raw, str) or not report_raw:
        return None
    if audit.get('audited_report_sha256') != hashlib.sha256(report_raw.encode()).hexdigest():
        return None
    findings = audit.get('audit_findings')
    if not isinstance(findings, list):
        return None
    return {
        'audit_execution_status': 'complete',
        'audited_report_sha256': audit['audited_report_sha256'],
        'audit_findings': deepcopy(findings),
    }


def _invalidated_report_audit(state):
    """Drop stale report judgments, never source-submission review provenance."""
    previous = state.get("audit_result") or {}
    if not isinstance(previous, dict):
        previous = {}
    return {
        key: deepcopy(previous[key]) for key in (
            "submitted_revision_review", "submitted_revision_request_receipts")
        if key in previous
    }


def _synthesis_clinical_outputs(sa_outputs, citations=None):
    """Latest clinical source bundle, without replay bodies or duplicate claim text.

    Python restores the full citation from REF-X after the single structured
    call. Full outputs and reports remain in MDTState and the execution trace.
    Rejected or empty payloads remain execution metadata only: a completion-gate
    arbitration cannot turn them back into admitted clinical facts.
    """
    projected = []
    ref_lookup = _synthesis_ref_lookup(citations) if citations is not None else None
    for row in sa_outputs:
        if not _valid_clinical_output(row):
            if isinstance(row, dict) and row.get("agent"):
                projected.append(_clinical_output_unavailability(row))
            continue
        source_identity = (row.get("agent"), row.get("output_id"), row.get("source_revision", 0))
        projected.append({
            "agent": row.get("agent"),
            "output_id": row.get("output_id"),
            "source_revision": row.get("source_revision", 0),
            "status": row.get("status"),
            "output": _synthesis_value_projection(row["output"], ref_lookup, source_identity),
        })
    return projected


def _synthesis_context(messages, sa_outputs, citations=None):
    """Role-labelled current inputs, never historical report/tool message replay."""
    routing = [message.content for message in messages
               if getattr(message, "type", "") == "system"
               and str(message.content).startswith("[SYSTEM] Triage Resolver")]
    return "\n\n".join((
        "=== CONTEXT A: CURRENT TRIAGE ROUTING (execution metadata) ===\n"
        + ("\n".join(routing) if routing else "No routing marker recorded."),
        "=== CONTEXT B: LATEST CLINICAL SA OUTPUTS (validated current sources only; "
        "execution-unavailable records contain no clinical payload) ===\n"
        + json.dumps(_synthesis_clinical_outputs(sa_outputs, citations), ensure_ascii=False, indent=2),
        "Historical SA versions, draft report messages, tool calls and tool results are "
        "excluded from this model context; their full content remains in MDTState and traces. "
        "Indexed citation objects contain only claim_id/citation_ref; read their full claim, "
        "source and evidence level once from CONTEXT C.",
    ))


def _synthesis_citation_block(citations):
    if not citations:
        return ""
    citation_lines = "\n".join(
        f"  [REF-{i+1}] {c['source_agent']}: {c['claim']} — {c['citation']} ({c['evidence_level']})"
        for i, c in enumerate(citations)
    )
    return (
        "\n\n--- CONTEXT C: SA CITATION REFERENCE MAP (complete evidence index) ---\n"
        "Use only these REF-X IDs. This is the canonical copy of each source claim. "
        "Python restores the complete physical citation, source summary, read handle "
        "and replay metadata after structured output; do not hand-copy provenance.\n"
        f"{citation_lines}\n"
        "--- End SA Citation Reference Map ---\n"
    )


@with_run_evidence
def node_orchestrator_review(state: MDTState):
    """Draft MDT report — single LLM call + with_structured_output(MDTFinalReport).

    CLAUDE.md §5.3: must NOT be a deep agent.
    Extracts all SA citations and includes them in claim_citations so the
    evidence auditor has real PMIDs/guideline refs to verify (EGR pipeline).
    """
    from core.run_artifacts import source_output_identities as _source_output_identities
    sa_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    unavailable = _unavailable_current_clinical_outputs(state)
    if unavailable:
        previous_execution = state.get('report_execution_receipt') or {}
        current_audit = _report_audit_reuse_snapshot(
            state.get('audit_result'), state.get('final_report'))
        current_baseline = (
            _report_revision_snapshot(
                state.get('final_report'), state.get('source_evidence_pool') or [])
            if current_audit is not None else None)
        preserved_audit = current_audit or previous_execution.get('previous_report_audit')
        preserved_baseline = current_baseline or previous_execution.get('revision_baseline')
        preserved_claim_revision = _report_claim_revision_context(
            state, state.get('source_evidence_pool') or [], previous_execution)
        if (current_audit is None and not preserved_claim_revision.get('fatal_error')
                and previous_execution.get('claim_remediation_delivery_error')):
            preserved_claim_revision = {
                **preserved_claim_revision,
                'fatal_error': previous_execution['claim_remediation_delivery_error'],
            }
        preserved_revision_feedback = _report_revision_feedback(state, previous_execution)
        requests = [{
            "agent": row.get("agent"),
            "reason": row.get("error_message") or row.get("error_type")
                      or "current specialist Output is unavailable",
            "severity": "hard",
        } for row in unavailable if row.get("agent")]
        errors = [
            f"{row.get('agent') or 'unknown-specialist'}: "
            f"{row.get('error_message') or row.get('error_type') or 'Output unavailable'}"
            for row in unavailable
        ]
        return {
            "final_report": None,
            "sa_completion_passed": False,
            "sa_completion_errors": errors,
            "sa_revision_requests": requests,
            "report_execution_receipt": {
                "status": "incomplete", "stage": "node_orchestrator_review",
                "error_kind": "unavailable_clinical_source", "retryable": False,
                "request_receipt_batch_id": "orchestrator_final_report",
                **({'previous_report_audit': deepcopy(preserved_audit)}
                   if isinstance(preserved_audit, dict) else {}),
                **({'revision_baseline': deepcopy(preserved_baseline)}
                   if isinstance(preserved_baseline, dict) else {}),
                'revision_feedback': deepcopy(preserved_revision_feedback),
                **({'claim_remediation': deepcopy(preserved_claim_revision['rows'])}
                   if preserved_claim_revision['rows'] else {}),
                **({'claim_remediation_delivery_error': preserved_claim_revision['fatal_error']}
                   if preserved_claim_revision.get('fatal_error') else {}),
            },
            "audit_result": _invalidated_report_audit(state),
            "audit_recovery": {"status": "not_required", "attempt": 0},
            "egr_score": None,
            "audit_passed": None,
            "gate_1_passed": None, "gate_1_metrics": None,
            "gate_2_passed": None, "gate_3_passed": None,
            "gate_3_critical_violations": [], "safety_audit_json": None,
            "gate_1_soft_warnings": [], "actionability_warnings": [],
            "duration_handoff_gaps": [],
            "citation_ref_map": {}, "citation_ref_postprocess_errors": [],
            "inline_citation_audit_passed": None, "inline_citation_audit_status": None,
            "inline_citation_audit_errors": [], "inline_citation_audit_structured_errors": [],
            "inline_citation_patch_requests": [], "inline_citation_patch_count": 0,
            "failure_arbitration_decision": None, "failure_arbitration_warning": "",
            "messages": [SystemMessage(content=(
                "[Orchestrator Review] Blocked before model execution: a current "
                "specialist Output is unavailable; the previous report is stale."))],
        }
    recovery_update = consume_execution_recovery(state, REPORT_RECOVERY)
    context_messages = state.get("messages", [])
    clinical_outputs = [row for row in sa_outputs if _valid_clinical_output(row)]
    citations = _extract_citations_from_sa_outputs(clinical_outputs)
    prognostic_context = _derive_prognostic_context(state, clinical_outputs)
    print(f"📝 [Orchestrator Review] {len(context_messages)} messages, {len(citations)} SA citations to carry forward...")

    skill_content = _required_skill_content("skills/universal_bm_mdt_skill/SKILL.md")

    llm = get_brain_client_langchain()
    authoritative_cns_handoff = bool(
        current_context().get("evidence_handoff_version")
        and current_context().get("systemic_contract_v2"))
    report_schema = MDTFinalReportDraftV31 if authoritative_cns_handoff else MDTFinalReportV31 if current_context().get("evidence_handoff_version") else MDTFinalReportV3 if current_context().get("pharmacy_review_v1") else MDTFinalReportV2 if current_context().get("systemic_contract_v2") else MDTFinalReport
    structured_llm = llm.with_structured_output(report_schema, include_raw=True)

    if current_context().get("systemic_contract_v2"):
        skill_content += (
            "\nSYSTEMIC CONTRACT V2: Copy the latest primary-oncology systemic_assessment exactly; "
            "rank/link its option IDs in treatment_options.source_option_ids. Do not introduce new components, "
            "doses or safety rules. Read every decision_gap; request targeted SA repair or disclose the "
            "specific limitation and next action. Missing data is not a global stop. "
            "Source IDs/revision are attached by Python. Clinical choice remains yours. "
            "Python also replaces cns_exposure_assessment with the validated primary-oncology bundle; "
            "you may leave that draft field null instead of copying its mechanical evidence fields."
        )
    if current_context().get("pharmacy_review_v1"):
        skill_content += (
            "\nPHARMACY WORKFLOW V3: Clinical options belong to primary oncology; implementation review "
            "belongs to oncology pharmacy. Do not rewrite either source bundle. Reconcile disagreements "
            "with explicit conditional options; do not declare pharmacy or workflow validation a clinical approval. "
            "The runtime copies current pharmacy_assessment and workflow_validation. Use pharmacy claims for "
            "implementation rules and primary oncology claims for efficacy/strategy; do not substitute one for the other. "
            "Populate proposed_actions for every current or conditional recommendation using its actual intent, "
            "conditions and linked option/evidence IDs. These typed actions are the deterministic safety-audit "
            "scope; leaving them empty prevents a current recommendation from receiving that structured audit. "
            "Do not turn history, withheld therapy or excluded alternatives into proposed actions."
        )
    context_text = _synthesis_context(context_messages, sa_outputs, citations)
    citation_block = _synthesis_citation_block(citations)

    revision_count = state.get("revision_count", 0) or 0
    previous_execution = state.get('report_execution_receipt') or {}
    retry_authorized = bool(
        _report_execution_retry_authorized(state, previous_execution)
        or _report_execution_retry_pending(state, previous_execution))
    transport_retry_attempt = int(previous_execution.get('transport_retry_attempt') or 0) + int(
        retry_authorized)
    # A retry runs only while an authorization for the previous request is
    # live. A failure of the retried request itself is stamped with
    # entry_retry_authorized (see _report_execution_failure_receipt) and can
    # never earn a second authorization, so retries are bounded per lineage.
    # A fresh failure after a completed request may still earn its own single
    # retry even if the cumulative counter is nonzero, so the counter is not
    # carried forward through an unauthorized entry.
    if not retry_authorized and int(previous_execution.get('transport_retry_attempt') or 0) > 0:
        transport_retry_attempt = 0
    audit_result = state.get("audit_result") or {}
    has_report_audit = any(key in audit_result for key in (
        'audit_execution_status', 'audit_findings', 'clinical_findings',
        'detected_violations', 'support_consistency_rate',
        'evidence_grounding_rate', 'revision_suggestions',
    ))
    revision_snapshot = None
    previous_report_audit = _report_audit_reuse_snapshot(
        audit_result, state.get('final_report'))
    if previous_report_audit is not None and state.get('final_report'):
        revision_snapshot = _report_revision_snapshot(state.get('final_report'), citations)
    else:
        stored_baseline = previous_execution.get('revision_baseline')
        if isinstance(stored_baseline, dict):
            revision_snapshot = deepcopy(stored_baseline)
    if previous_report_audit is None:
        stored_audit = previous_execution.get('previous_report_audit')
        if isinstance(stored_audit, dict):
            previous_report_audit = deepcopy(stored_audit)
    claim_revision_context = _report_claim_revision_context(
        state, citations, previous_execution)
    if (not has_report_audit and previous_execution.get('claim_remediation_delivery_error')
            and not claim_revision_context.get('fatal_error')):
        claim_revision_context = {
            **claim_revision_context,
            'fatal_error': previous_execution['claim_remediation_delivery_error'],
        }
    if claim_revision_context.get('fatal_error'):
        report_request_receipt = {
            'receipt_version': '1.0.0',
            'request_id': f"orchestrator_final_report:{len(state.get('report_request_receipts') or []) + 1}",
            'batch_id': 'orchestrator_final_report',
            'output_contract': report_schema.__name__,
            'model_invoked': False,
            'status': 'incomplete',
            'error_kind': 'claim_revision_feedback_delivery_failure',
            'error_type': 'ClaimRemediationDeliveryError',
            'schema_remediation': claim_revision_context['fatal_error'],
        }
        return {
            **recovery_update,
            'final_report': None,
            'revision_count': revision_count,
            'report_execution_receipt': _report_execution_failure_receipt(
                report_request_receipt, retryable=False,
                transport_retry_attempt=transport_retry_attempt,
                entry_retry_authorized=retry_authorized,
                revision_feedback=_report_revision_feedback(state),
                revision_baseline=revision_snapshot,
                previous_report_audit=previous_report_audit),
            'report_request_receipts': [
                *(state.get('report_request_receipts') or []), report_request_receipt],
            'audit_result': _invalidated_report_audit(state),
            'audit_recovery': {'status': 'not_required', 'attempt': 0},
            'egr_score': None,
            'audit_passed': None,
            'failure_arbitration_decision': None,
            'failure_arbitration_warning': '',
            'gate_1_metrics': None,
            'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
            'gate_3_critical_violations': [], 'safety_audit_json': None,
            'inline_citation_audit_passed': None,
            'inline_citation_audit_status': None,
            'inline_citation_audit_errors': [],
            'inline_citation_audit_structured_errors': [],
            'inline_citation_patch_requests': [],
            'messages': [SystemMessage(content=(
                '[Final Report Execution] Incomplete: claim revision feedback cannot be '
                'delivered losslessly. No report synthesis was invoked.'))],
        }
    previous_contract_failure = (
        previous_execution.get('error_kind') == 'structured_report_contract_failure')
    previous_claim_revision_failure = (
        previous_execution.get('error_type') == 'ClaimRevisionContractError')
    schema_fix_instruction = ""
    if previous_claim_revision_failure:
        feedback_by_id = {
            row.get('claim_id'): row for row in claim_revision_context['rows']}
        claim_errors = '\n'.join(
            f"  - {claim_id}"
            + (f" ({feedback_by_id[claim_id].get('citation_ref')})"
               if feedback_by_id.get(claim_id, {}).get('citation_ref') else '')
            for claim_id in previous_execution.get('unapplied_claim_revision_ids') or []
        ) or previous_execution.get('schema_remediation') or 'contract errors unavailable'
        schema_fix_instruction = (
            "\n\n🚨 CLAIM REVISION CONTRACT ERRORS: Your previous draft was discarded "
            "because required claim revisions were not applied. The discarded draft is not "
            "replayed here. Follow each listed claim's auditor observation exactly: for "
            "revision_action=replace, retain that row's exact REF in temporary claim_citations "
            "and narrow the dependent prose; Python supplies the observed old-text handoff and "
            "applies the audited replacement without model-copied old or replacement text; for "
            "revision_action=withdraw, remove the claim and all dependent prose; for a legacy "
            "row without revision_action, derive a directly supported atomic claim or withdraw "
            "it. Do not substitute your own replacement text. Preserve other clinically "
            "necessary source content:\n"
            f"{claim_errors}\n"
        )
    elif previous_contract_failure:
        schema_fix_instruction = (
            "\n\n🚨 SCHEMA CONTRACT ERRORS (your previous draft was rejected by validation): "
            "The discarded draft is not replayed here. Regenerate the report from the current "
            "SA sources with every listed field fixed; preserve other clinically necessary "
            "source content without dropping options or safety conditions:\n"
            f"{previous_execution.get('schema_remediation') or 'contract errors unavailable'}\n"
        )
    # A length-truncated previous request is regenerated under an output-length
    # budget from the same current sources; the unseen draft is not replayed.
    previous_truncated = previous_execution.get('error_kind') == 'structured_report_output_truncated'
    concision_instruction = ""
    if previous_truncated:
        concision_instruction = (
            "\n\n⚠️ OUTPUT LENGTH LIMIT: Your previous report draft was truncated by the "
            "provider's output token limit before it could be parsed, so it was discarded. "
            "The discarded draft is not replayed here. Regenerate the report from the current "
            "SA sources far more concisely: tighten every module to its clinically essential "
            "statements, compress verbose rationales into short sentences, "
            "and keep all required inline [REF-X] citations. Do not drop modules, treatment "
            "options, safety conditions or citations to save space — compress the wording instead.\n"
        )
    remediation_block = ""
    claim_feedback = []
    claim_guard_feedback = []
    audit_result = state.get("audit_result") or {}
    stored_claim_feedback = previous_execution.get('claim_remediation')
    if (has_report_audit or revision_snapshot is not None
            or previous_execution.get('revision_feedback') or stored_claim_feedback):
        if has_report_audit:
            audit_label = "Previous audit failed" if state.get("gate_1_passed") is False else "Previous audit feedback"
            audit_egr = state.get('egr_score')
            audit_scr = audit_result.get('support_consistency_rate')
            audit_patient_traceability = audit_result.get('patient_fact_traceability_rate')
            metric_text = (
                'unavailable because active-claim audit execution was incomplete'
                if audit_result.get('audit_execution_status') == 'incomplete'
                else f"EGR={audit_egr if audit_egr is not None else 'N/A'}, "
                     f"patient-fact traceability={audit_patient_traceability if audit_patient_traceability is not None else 'N/A'}, "
                     f"SCR={audit_scr if audit_scr is not None else 'N/A'}"
            )
            remediation_block += (
                f"\n🚨 [AUDIT FEEDBACK] {audit_label}: {metric_text}.\n"
                f"Revision Suggestions: {audit_result.get('revision_suggestions', '')}\n"
            )
            if current_context().get("pharmacy_review_v1"):
                remediation_block += "Typed clinical findings:\n" + json.dumps(audit_result.get("clinical_findings", []), ensure_ascii=False) + "\n"
        if revision_snapshot is not None:
            remediation_block += (
                "\n[PREVIOUS REPORT REVISION BASELINE]\n"
                "This is the last complete audited report without replay payloads. Unambiguous "
                "display citations are converted back to current REF-X handles; an ambiguous "
                "pre-existing display label may remain and must be copied unchanged, never guessed "
                "or replaced with a new raw citation. That unchanged baseline label is the only "
                "exception to the REF-only rule. This is revision context, not new evidence or "
                "approval. Copy every clinical field, option, proposed action and active claim "
                "that is not implicated by the current audit/arbitration feedback exactly; do not "
                "regenerate, reorder, add or remove unaffected content. Change only the implicated "
                "wording and any directly dependent conditions/actions. Current SA outputs and "
                "safety findings override the baseline where they conflict. For unaffected claims, "
                "copy the baseline claim and its REF exactly rather than deriving a new version:\n"
                + json.dumps(revision_snapshot, ensure_ascii=False, separators=(',', ':')) + "\n"
            )
        violation_feedback = _report_revision_feedback(state, previous_execution)
        if violation_feedback.get('status') == 'incomplete':
            remediation_block += (
                "\n[HOLISTIC SAFETY FEEDBACK DELIVERY INCOMPLETE]\n"
                "The previous auditor reported safety violations, but their bounded "
                "remediation could not be delivered without truncation. Do not assume "
                "they were resolved or fabricate the missing clinical instruction. "
                f"Delivery error: {violation_feedback.get('error')}\n"
            )
        elif violation_feedback['violations']:
            remediation_block += (
                "\n[HOLISTIC SAFETY VIOLATIONS — GATE VETOES]\n"
                "The holistic auditor independently rejected the report being revised for "
                "these violations. They are separate from Gate 3 and were not necessarily "
                "shown in any earlier revision. Resolve every listed conflict in the report "
                "wording and all linked options/actions using only existing SA evidence; do "
                "not merely repeat the remediation or choose a shorter safety window for "
                "convenience. If stale_revision_feedback=true, this is preserved repair "
                "context after an execution failure, not a current audit or Gate pass:\n"
                f"{json.dumps(violation_feedback, ensure_ascii=False, indent=2)}\n"
            )
        if claim_revision_context['preserved']:
            remediation_block += (
                "\n[PRESERVED CLAIM REVISION FEEDBACK]\n"
                "The last generated report was discarded before a new audit. These are the "
                "original auditor observations, preserved for this bounded contract retry; "
                "they are not a new audit or approval.\n"
            )
        claim_feedback = claim_revision_context['rows']
        claim_guard_feedback = claim_feedback
        if claim_revision_context['delivery_error']:
            # The machine guard retains every row even when model delivery is bounded.
            claim_feedback = []
            remediation_block += (
                "\n[AUDIT FEEDBACK DELIVERY INCOMPLETE]\n"
                "The claim-level observations exceed the bounded delivery limit, so "
                "none were included. Do not assume any claim was supported or already "
                "corrected; keep the prior uncertainty wording until a bounded repair "
                "delivers them explicitly. "
                f"{claim_revision_context['delivery_error']}\n"
            )
        if claim_feedback:
            model_claim_feedback = []
            for row in claim_feedback:
                projected = {key: deepcopy(row[key]) for key in (
                    'claim_id', 'citation_ref', 'claim', 'semantic_support_status',
                    'patient_applicability', 'physical_replay_status', 'audit_comments',
                    'revision_action', 'required_revision', 'support_consistency',
                    'physical_traceability', 'ebm_level_correctness',
                ) if key in row}
                model_claim_feedback.append(projected)
            remediation_block += (
                "\n[CLAIM-LEVEL AUDITOR OBSERVATIONS]\n"
                "These are the auditor's observations on the previous report, not new "
                "clinical facts or mandatory Python-generated treatment decisions. Review "
                "every listed claim. Preserve supported observations and uncertainty; revise "
                "only the implicated wording, applicability limits or evidence linkage. "
                "When revision_action=replace, retain that row's exact REF in temporary "
                "claim_citations. Python deterministically supplies the observed old-text "
                "projection, including any truncation marker, verifies its full hash and source "
                "generation, and applies the audited replacement after structured output. Do not "
                "copy the old claim or invent replacement text for this mechanical handoff; "
                "omitting the required REF remains a contract failure. Narrow "
                "the corresponding visible prose according to audit_comments. When "
                "revision_action=withdraw, remove that REF's claim and all dependent prose. "
                "For other rows marked required_revision=derive_direct_atomic_claim_or_withdraw, "
                "the default verbatim-copy rule is explicitly overridden. If a legacy row has "
                "no revision_action, rewrite that exact temporary claim_citations entry as one "
                "bounded atomic claim containing only what the auditor explicitly says its "
                "single existing REF directly supports. "
                "DELETE every unsupported or unverifiable clause; do not retain it in parentheses, "
                "quotation marks, uncertainty labels, source-reading commentary or a disclaimer. "
                "Do not copy the old compound claim and append an explanation. Preserve the "
                "population, endpoint and treatment qualifiers of the supported text, and narrow "
                "the corresponding visible report prose and treatment options in the same way. "
                "If no clause is directly supported, withdraw that claim and the prose that depends "
                "on it instead of substituting another REF: remove its REF from temporary "
                "claim_citations, every visible report field and every treatment_options."
                "evidence_citation_ids list. Never withdraw a supported clause or "
                "clinical topic merely to reduce the SCR denominator; preserve every supported "
                "clause needed for the clinical discussion. A successful revision makes each "
                "retained claim directly supported, not merely better disclosed. "
                "Do not treat a population median as an individual treatment deadline.\n"
                f"{json.dumps(model_claim_feedback, ensure_ascii=False, indent=2)}\n"
            )

    gate_1_soft_warnings = state.get("gate_1_soft_warnings") or []
    if gate_1_soft_warnings:
        warnings_str = "\n".join(f"  - {w}" for w in gate_1_soft_warnings[:8])
        remediation_block += (
            "\n⚠️ [SOFT AUDIT WARNING] Gate 1 numeric thresholds passed, but the auditor's "
            "free-text comments flagged weak/partial support or requested revision. "
            "Treat this as an Orchestrator review signal, not an auditor veto. "
            "Revise only the affected claim if the warning is valid; otherwise preserve "
            "the SA-backed content and clarify uncertainty/citation wording:\n"
            f"{warnings_str}\n"
        )

    duration_gaps = state.get("duration_handoff_gaps") or []
    if duration_gaps:
        remediation_block += (
            "\n⏱ [DURATION EVIDENCE HANDOFF]\n"
            "The source SA supplied the following duration/outcome claims but the current "
            "report did not carry them into active citations. Review each source in the "
            "REF map; use it with its exact endpoint, value and applicability limits, or "
            "explicitly explain why it is not applicable. Do not invent a matched study "
            "when none exists, and do not turn a median into a personal deadline:\n"
            f"{json.dumps(duration_gaps, ensure_ascii=False, indent=2)}\n"
        )

    gate_3_violations = state.get("gate_3_critical_violations")
    if gate_3_violations:
        violations_str = "\n".join(f"  - {v}" for v in gate_3_violations)
        remediation_block += (
            f"\n🚨 [CRITICAL SAFETY VIOLATIONS] The previous report committed critical clinical safety violations:\n{violations_str}\n"
            "You MUST modify the report to strictly resolve these safety violations. For example:\n"
            "- If anti-EGFR was recommended for KRAS mutation, remove cetuximab/panitumumab and document KRAS resistance as the exclusion reason.\n"
            "- If mass effect was moderate/severe or midline shift was present, you MUST explicitly recommend immediate neurosurgical emergency evaluation.\n"
            "- If SRS dose exceeded 24 Gy, adjust it to <= 24 Gy.\n"
            "- If WBRT dose exceeded 40 Gy, adjust WBRT total dose to <= 40 Gy.\n"
        )

    inline_errors = state.get("inline_citation_audit_errors") or []
    if inline_errors:
        errors_str = "\n".join(f"  - {err}" for err in inline_errors[:12])
        remediation_block += (
            "\n🚨 [INLINE CITATION AUDIT FEEDBACK] Visible inline citations in the report "
            "must be backed by structured claim_citations with replayable provenance. "
            "Fix these issues by either removing unsupported inline citations or adding the "
            "matching structured claim_citations from SA evidence:\n"
            f"{errors_str}\n"
        )

    arbitration = state.get("failure_arbitration_decision") or {}
    if arbitration and arbitration.get('failure_stage') != 'report_execution':
        arbitration_text = json.dumps(arbitration, ensure_ascii=False, indent=2)
        remediation_block += (
            "\n🧭 [ORCHESTRATOR FAILURE ARBITRATION]\n"
            "A previous quality/safety route exhausted its normal retry budget. "
            "Apply this arbitration decision only within report/schema authority and "
            "the safety rules in the report skill. If action=revise_report, change only "
            "report prose, treatment options/actions and contract-permitted claim wording "
            "using existing SA evidence. Arbitration cannot authorize editing SA-owned "
            "source_core_summary, citation_type, claim_type, verified or replay metadata, "
            "converting source evidence_level unknown to N/A, manufacturing missing evidence "
            "or patient facts, or overriding urgent local-therapy safety requirements. "
            "Narrow or withdraw unsupported content and preserve explicit limitations when "
            "an instruction is not executable within those limits. Include warning_disclosure "
            "where clinically appropriate:\n"
            f"{arbitration_text}\n"
        )

    remediation_instruction = ""
    if remediation_block:
        remediation_instruction = (
            f"\n\n=========================================\n"
            f"⚠️⚠️ REMEDIATION AND REVISION REQUIRED (Attempt #{revision_count + 1}) ⚠️⚠️\n"
            f"The previous draft was BLOCKED due to quality/safety failures. "
            f"You MUST read the following audit feedback and rewrite the report to fix every issue:\n"
            f"{remediation_block}\n"
            f"=========================================\n"
        )

    synthesis_prompt = (
        temporal_context(state.get("run_contract_context")) + "\n"
        f"{skill_content}\n\n"
        "You are the MDT Orchestrator for brain metastases cases at Tiantan Hospital.\n"
        "Your role is SYNTHESIS ONLY.  You must NOT introduce clinical facts, treatment "
        "recommendations, or citations that are not present in the SA outputs below.\n\n"
        "The raw patient record is provided separately below. Use it to verify patient-specific "
        "facts from SA outputs, especially imaging measurements, lesion counts, dates, molecular "
        "results, prior treatments, adverse events, and current symptoms. If an SA value is an "
        "estimate or extrapolation rather than a direct patient-record fact, disclose that clearly "
        "instead of converting it into a definitive measurement.\n\n"
        "Fill all 9 modules of the MDTFinalReport schema using ONLY the SA outputs in the context.\n"
        "Do not prematurely collapse the case into one AI-decided plan. The final report must expose "
        "a clinician-facing treatment_options list with at least two reasonable options when evidence "
        "is incomplete, the case is refractory, or specialties disagree. The mdt_consensus field may "
        "state a conditional preferred direction, but it must not erase reasonable alternatives.\n\n"
        "ACTIONABILITY LIMITS:\n"
        "If KPS/PS, current active lesion count, current maximum lesion diameter, current mass-effect "
        "severity, primary tumor type, molecular actionability, prior cranial radiation dose history, "
        "or key organ-function labs are missing, do NOT write a directly executable treatment order. "
        "You may state a conditional MDT direction, but must explicitly say what must be verified before "
        "a dose, surgery, or systemic drug can be executed. Do not convert incomplete facts into a firm "
        "single preferred plan.\n\n"
        "PROGNOSTIC ASSESSMENT CLOSURE:\n"
        "You MUST populate prognostic_assessment from the deterministic Prognostic Context below. "
        "If scoring_result.can_calculate=true, write the disease-specific GPA system, factor points, "
        "score, prognostic category, median OS, and a cautious treatment-intent calibration. "
        "If scoring_result.can_calculate=false, write why the score cannot be reliably calculated, "
        "list missing factors, and summarize the available prognostic modifiers without inventing "
        "a numeric score, median OS, or curative/palliative intent.\n\n"
        "MANDATORY REPORT FORMATTING RULES:\n"
        "1. LANGUAGE: You MUST synthesize and write the text for all modules in CHINESE (中文), using standard clinical Chinese medical terminology (e.g. '全脑放疗', '立体定向放疗', '右侧额叶术腔周围', '基因检测', 'EGFR突变').\n"
        "2. IN-TEXT INLINE CITATIONS: You MUST insert explicit in-text inline citations using exactly `[REF-X]` (e.g. `[REF-1]`, `[REF-2]`) directly inside the synthesized clinical Chinese paragraphs of each module, linking each claim back to its corresponding available citation index.\n"
        "3. DO NOT write raw PMID numbers or guideline names in the text or JSON. Only use the `[REF-X]` tokens! Python will automatically merge, replace, and restore full physical provenance for you!\n"
        "4. SA INVOCATION: If an SA was not invoked, write exactly: 'Not assessed — <sa-name> SA not invoked at triage.' for that module.\n"
        "5. CLAIM HANDOFF: In `claim_citations`, use one atomic claim per REF-X. By default copy that REF's source `claim` verbatim; do not rewrite it merely to improve prose. Change it only when audit feedback or necessary clinical synthesis requires a bounded derived claim, and keep it supported by that single REF. Set `citation` to exactly `'REF-X'` and supply the evidence level. Python—not you—records the source agent, source Output/revision, verbatim/derived origin, parent claim, verification flag and physical replay metadata. Do NOT fill lineage fields, `source_agent`, `verified`, `tool_name` or `tool_args_json`.\n"
        "6. OPTION SET: Populate treatment_options with at least two clinician-facing options unless every invoked SA explicitly supports exactly one path and no key uncertainty remains. Each option must include when_to_choose, risks_or_limitations, and evidence_citation_ids containing the referenced `'REF-X'` strings.\n\n"
        "CONSENSUS/ACTION CONDITION CONSISTENCY:\n"
        "The mdt_consensus (Option A), each treatment_options entry's when_to_choose, and current_actions conditions must NOT be more permissive than the safety floors already stated in systemic_therapy_recommendation and the SA outputs. When the systemic-therapy module or an SA sets day-of-cycle execution gates (e.g., day-of-treatment ANC, platelet, INR, creatinine clearance, electrolyte minimums, or 'missing lab result = not executable'), the SAME gates must appear verbatim in mdt_consensus and in the corresponding treatment_options.when_to_choose / current_actions conditions. Do not state a hard gate only in the systemic-therapy module prose while the consensus option or action conditions omit it — that mismatch is a reportable consistency defect. Conversely, do not invent NEW gates in the consensus that no SA or module stated.\n\n"
        f"--- Patient Identity Metadata (preserve exactly in patient_summary) ---\n"
        f"{json.dumps(_patient_identity_from_state(state), ensure_ascii=False, indent=2)}\n"
        f"--- End Patient Identity Metadata ---\n\n"
        f"--- Raw Patient Record ---\n{state.get('patient_input', '')}\n--- End Raw Patient Record ---\n\n"
        f"--- Deterministic Prognostic Context ---\n{json.dumps(prognostic_context, ensure_ascii=False, indent=2)}\n--- End Prognostic Context ---\n\n"
        f"--- MDT Session Context ---\n{context_text}{citation_block}\n--- End Context ---"
    )

    synthesis_human = (
        "Generate the final 9-module MDT report in Chinese. "
        "Populate every module from the SA outputs above and include inline citations using exactly [REF-X]. "
        "Populate treatment_options and missing_data_that_changes_decision. "
        "Populate prognostic_assessment from Deterministic Prognostic Context; if numeric scoring is impossible, explain the missing factors instead of leaving it null. "
        "Populate claim_citations using REF-X, copying source claims verbatim by default. Only derive a claim when previous audit feedback or necessary clinical synthesis requires it; correct flagged EBM evidence levels or claims without rewriting unrelated claims."
        f"{remediation_instruction}"
        f"{concision_instruction}"
        f"{schema_fix_instruction}"
    )
    report_request_receipt = {
        'receipt_version': '1.0.0',
        'request_id': f"orchestrator_final_report:{len(state.get('report_request_receipts') or []) + 1}",
        'batch_id': 'orchestrator_final_report',
        'output_contract': report_schema.__name__,
        'messages': [
            {'role': 'system', 'content': synthesis_prompt,
             'content_sha256': hashlib.sha256(synthesis_prompt.encode()).hexdigest()},
            {'role': 'human', 'content': synthesis_human,
             'content_sha256': hashlib.sha256(synthesis_human.encode()).hexdigest()},
        ],
    }
    try:
        response = _invoke_llm_with_retry(structured_llm.invoke, [
            SystemMessage(content=synthesis_prompt),
            HumanMessage(content=synthesis_human),
        ], node_label="node_orchestrator_review", max_attempts=REPORT_TRANSPORT_RETRIES,
            backoff_seconds=REPORT_TRANSPORT_BACKOFF_SECONDS)
        transport_retryable = False
    except Exception as exc:
        response = None
        transport_retryable = _is_retryable_llm_error(exc)
        report_request_receipt.update(
            status='incomplete', error_kind='structured_report_transport_failure',
            error_type=type(exc).__name__, error=str(exc))
        if claim_revision_context['rows']:
            report_request_receipt['claim_remediation'] = deepcopy(
                claim_revision_context['rows'])
    raw_report = response.get('raw') if isinstance(response, dict) else None
    raw_metadata = getattr(raw_report, 'response_metadata', {}) or {}
    report_request_receipt['response_metadata'] = {
        'finish_reason': raw_metadata.get('finish_reason'),
        'model_name': raw_metadata.get('model_name'),
        'response_id': raw_metadata.get('id'),
        'token_usage': getattr(raw_report, 'usage_metadata', {}) or raw_metadata.get('token_usage', {}),
        'tool_call_count': len(getattr(raw_report, 'tool_calls', []) or []),
        'invalid_tool_call_count': len(getattr(raw_report, 'invalid_tool_calls', []) or []),
    }
    # Provider-side output-length truncation is recoverable by a concise
    # rewrite, unlike parse/auth/shape contract failures. Classify it here
    # (the only site that sees the raw finish reason): a length-cut draft is
    # discarded even when its surviving prefix parsed, because the tail was
    # never generated — fail closed rather than publish a silent partial.
    output_truncated = raw_metadata.get('finish_reason') == 'length'
    if output_truncated:
        report_request_receipt.update(
            status='incomplete', error_kind='structured_report_output_truncated',
            retryable=True)
        if claim_revision_context['rows']:
            report_request_receipt['claim_remediation'] = deepcopy(
                claim_revision_context['rows'])
        return {
            **recovery_update,
            'final_report': None,
            # Execution failures (truncation/parse/missing report) never
            # consumed clinical review capacity: no report was produced, so
            # no clinical revision happened. Counting them here inflated
            # revision_count past the routing thresholds and pushed every
            # later failure straight to arbitration (Case21: rc=4 before the
            # first clinically-driven repair decision). Execution retries are
            # already bounded per lineage by _report_execution_retryable.
            'revision_count': revision_count,
            'report_execution_receipt': _report_execution_failure_receipt(
                report_request_receipt, retryable=True,
                transport_retry_attempt=transport_retry_attempt,
                entry_retry_authorized=retry_authorized,
                revision_feedback=_report_revision_feedback(state),
                revision_baseline=revision_snapshot,
                previous_report_audit=previous_report_audit),
            'report_request_receipts': [
                *(state.get('report_request_receipts') or []), report_request_receipt],
            'audit_result': _invalidated_report_audit(state),
            'audit_recovery': {'status': 'not_required', 'attempt': 0},
            'egr_score': None,
            'audit_passed': None,
            'failure_arbitration_decision': None,
            'failure_arbitration_warning': '',
            'gate_1_metrics': None,
            'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
            'gate_3_critical_violations': [], 'safety_audit_json': None,
            'inline_citation_audit_passed': None,
            'inline_citation_audit_status': None,
            'inline_citation_audit_errors': [],
            'inline_citation_audit_structured_errors': [],
            'inline_citation_patch_requests': [],
            'messages': [SystemMessage(content=(
                '[Final Report Execution] Incomplete: the structured report was truncated '
                'at the provider output token limit before it could be fully generated. '
                'The previous draft and audit were invalidated; no new clinical report '
                'or approval was generated.'))],
        }
    if not isinstance(response, dict) or response.get('parsing_error') is not None:
        report_request_receipt['status'] = 'incomplete'
        if claim_revision_context['rows']:
            report_request_receipt['claim_remediation'] = deepcopy(
                claim_revision_context['rows'])
        parsing_error = response.get('parsing_error') if isinstance(response, dict) else response
        # A Pydantic ValidationError on a fully-emitted draft is a field-level
        # contract failure with a deterministic fix list (missing fact_ref,
        # wrong enum, bad literal): classify it as retryable so the rewrite
        # carries the exact errors. JSON-shape/unknown-tool parse failures and
        # non-dict response shapes keep the historical non-retryable
        # classification — a raw object (not the include_raw dict) is a
        # harness shape defect, not a model contract failure.
        schema_remediation = (
            _bounded_schema_remediation(parsing_error)
            if isinstance(response, dict) else '')
        if schema_remediation:
            report_request_receipt['error_kind'] = 'structured_report_contract_failure'
            report_request_receipt['schema_remediation'] = schema_remediation
            contract_retryable = True
        else:
            report_request_receipt['error_kind'] = (
                report_request_receipt.get('error_kind')
                or ('structured_report_parse_failure' if isinstance(response, dict)
                    else 'unexpected_structured_response_shape'))
            # A transport failure recorded by the except branch keeps its own
            # retry classification; only fresh parse/shape failures stay False.
            contract_retryable = (
                report_request_receipt['error_kind'] == 'structured_report_transport_failure'
                and transport_retryable)
        report_request_receipt.setdefault('error_type', type(parsing_error).__name__)
        if parsing_error is not None:
            report_request_receipt.setdefault('error', str(parsing_error))
        return {
            **recovery_update,
            'final_report': None,
            # Execution failure — see the truncation branch: not a clinical revision.
            'revision_count': revision_count,
            'report_execution_receipt': _report_execution_failure_receipt(
                report_request_receipt, retryable=contract_retryable,
                transport_retry_attempt=transport_retry_attempt,
                entry_retry_authorized=retry_authorized,
                revision_feedback=_report_revision_feedback(state),
                revision_baseline=revision_snapshot,
                previous_report_audit=previous_report_audit),
            'report_request_receipts': [
                *(state.get('report_request_receipts') or []), report_request_receipt],
            'audit_result': _invalidated_report_audit(state),
            'audit_recovery': {'status': 'not_required', 'attempt': 0},
            'egr_score': None,
            'audit_passed': None,
            'failure_arbitration_decision': None,
            'failure_arbitration_warning': '',
            'gate_1_metrics': None,
            'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
            'gate_3_critical_violations': [], 'safety_audit_json': None,
            'inline_citation_audit_passed': None,
            'inline_citation_audit_status': None,
            'inline_citation_audit_errors': [],
            'inline_citation_audit_structured_errors': [],
            'inline_citation_patch_requests': [],
            'messages': [SystemMessage(content=(
                '[Final Report Execution] Incomplete: structured report parsing failed. '
                'The previous draft and audit were invalidated; no new clinical report '
                'or approval was generated.'))],
        }
    report = response.get('parsed')
    report_dict = report.model_dump() if hasattr(report, 'model_dump') else None
    unapplied_claim_revision_ids = []
    deterministic_claim_revision_ids = []
    if report_dict is not None:
        if current_context().get('evidence_handoff_version'):
            report_dict['contract_id'] = (
                'TTBM-MDT-PHARMACY' if current_context().get('pharmacy_review_v1')
                else 'TTBM-MDT-EVIDENCE')
        claim_guard_feedback = _claim_revision_feedback_with_lineage(
            claim_guard_feedback, state.get('final_report'), citations)
        claim_revision_previous_json = state.get('final_report')
        if not isinstance(claim_revision_previous_json, str) or not claim_revision_previous_json:
            claim_revision_previous_json = (
                json.dumps(revision_snapshot, ensure_ascii=False)
                if isinstance(revision_snapshot, dict) else None)
        claim_revision_handoffs = _bind_audited_claim_replacement_handoffs(
            report_dict, claim_guard_feedback, claim_revision_previous_json)
        if claim_revision_handoffs:
            report_request_receipt['claim_revision_handoffs'] = claim_revision_handoffs
        deterministic_claim_revision_ids = _apply_audited_claim_replacements(
            report_dict, claim_guard_feedback, claim_revision_previous_json)
        if deterministic_claim_revision_ids:
            report_request_receipt['deterministic_claim_revision_ids'] = list(
                deterministic_claim_revision_ids)
        report_dict, ref_errors, ref_map = _restore_ref_citations_and_substitute(
            report_dict, citations)
        if not current_context().get('evidence_handoff_version'):
            excluded_source_identities = {
                _citation_source_generation_identity(row)
                for row in claim_guard_feedback
                if isinstance(row, dict)
                and row.get('required_revision') == 'derive_direct_atomic_claim_or_withdraw'
                and (row.get('source_claim_id') or row.get('claim_id'))
            }
            report_dict["claim_citations"] = _merge_report_citations(
                list(report_dict.get("claim_citations") or []), citations,
                excluded_source_identities=excluded_source_identities)
            ref_errors.extend(_merged_citation_lineage_errors(
                report_dict["claim_citations"], citations))
        _namespace_duplicate_report_claim_ids(report_dict.get('claim_citations'))
        unapplied_claim_revision_ids = _unapplied_required_claim_revision_ids(
            report_dict, claim_guard_feedback, claim_revision_previous_json)
    if report_dict is None:
        report_request_receipt['status'] = 'incomplete'
        if claim_revision_context['rows']:
            report_request_receipt.setdefault(
                'claim_remediation', deepcopy(claim_revision_context['rows']))
        report_request_receipt.setdefault('error_kind', 'missing_structured_report')
        return {
            **recovery_update,
            'final_report': None,
            # Execution failure — see the truncation branch: not a clinical revision.
            'revision_count': revision_count,
            'report_execution_receipt': _report_execution_failure_receipt(
                report_request_receipt, retryable=False,
                transport_retry_attempt=transport_retry_attempt,
                entry_retry_authorized=retry_authorized,
                revision_feedback=_report_revision_feedback(state),
                revision_baseline=revision_snapshot,
                previous_report_audit=previous_report_audit),
            'report_request_receipts': [
                *(state.get('report_request_receipts') or []), report_request_receipt],
            'audit_result': _invalidated_report_audit(state),
            'audit_recovery': {'status': 'not_required', 'attempt': 0},
            'egr_score': None,
            'audit_passed': None,
            'failure_arbitration_decision': None,
            'failure_arbitration_warning': '',
            'gate_1_metrics': None,
            'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
            'gate_3_critical_violations': [], 'safety_audit_json': None,
            'inline_citation_audit_passed': None,
            'inline_citation_audit_status': None,
            'inline_citation_audit_errors': [],
            'inline_citation_audit_structured_errors': [],
            'inline_citation_patch_requests': [],
            'messages': [SystemMessage(content=(
                '[Final Report Execution] Incomplete: no parsed report. '
                'The previous draft and audit were invalidated; no new clinical report '
                'or approval was generated.'))],
        }
    if unapplied_claim_revision_ids:
        report_request_receipt.update(
            status='incomplete',
            error_kind='structured_report_contract_failure',
            error_type='ClaimRevisionContractError',
            schema_remediation=(
                'Required claim revisions were not applied to: '
                + ', '.join(unapplied_claim_revision_ids)
                + '. Follow each auditor revision_action exactly: replace uses the deterministic '
                'old-text handoff, withdraw removes the claim and dependent prose, and a legacy '
                'row requires a directly supported atomic derivation or withdrawal.'),
            unapplied_claim_revision_ids=unapplied_claim_revision_ids,
            claim_remediation=deepcopy(claim_guard_feedback),
        )
        return {
            **recovery_update,
            'final_report': None,
            'revision_count': revision_count,
            'report_execution_receipt': _report_execution_failure_receipt(
                report_request_receipt, retryable=True,
                transport_retry_attempt=transport_retry_attempt,
                entry_retry_authorized=retry_authorized,
                revision_feedback=_report_revision_feedback(state),
                revision_baseline=revision_snapshot,
                previous_report_audit=previous_report_audit),
            'report_request_receipts': [
                *(state.get('report_request_receipts') or []), report_request_receipt],
            'audit_result': _invalidated_report_audit(state),
            'audit_recovery': {'status': 'not_required', 'attempt': 0},
            'egr_score': None,
            'audit_passed': None,
            'failure_arbitration_decision': None,
            'failure_arbitration_warning': '',
            'gate_1_metrics': None,
            'gate_1_passed': False, 'gate_2_passed': None, 'gate_3_passed': None,
            'gate_3_critical_violations': [], 'safety_audit_json': None,
            'inline_citation_audit_passed': None,
            'inline_citation_audit_status': None,
            'inline_citation_audit_errors': [],
            'inline_citation_audit_structured_errors': [],
            'inline_citation_patch_requests': [],
            'messages': [SystemMessage(content=(
                '[Final Report Execution] Incomplete: required claim revisions were not applied. '
                'The discarded report cannot enter clinical audit; change or withdraw every '
                'listed claim in the bounded retry.'))],
        }
    report_request_receipt['status'] = 'complete'
    evidence_pool = deepcopy(citations)
    _apply_patient_identity(report_dict, state)
    _remove_uncited_radionecrosis_score(report_dict)
    _ensure_high_risk_inline_citations(report_dict)
    systemic_warnings = []
    clinical_outputs = [row for row in sa_outputs if _valid_clinical_output(row)]
    for task in open_tasks(state.get("sa_revision_tasks")):
        systemic_warnings.append(f"Unclosed repair {task['finding_id']} ({task['owner']}, {task['status']}): {task['description']}")
    if current_context().get("systemic_contract_v2"):
        systemic_warnings += _reconcile_systemic_source(report_dict, clinical_outputs)
        report_dict["systemic_contract_warnings"] = systemic_warnings
    if current_context().get("pharmacy_review_v1"):
        from core.run_artifacts import stable_pharmacy_admission
        report_dict["pharmacy_assessment"] = current_review(clinical_outputs, state.get("patient_input", ""))
        admission = stable_pharmacy_admission(state)
        validation = ((admission or {}).get("validation")
                      or _current_pharmacy_findings(state))
        report_dict["workflow_validation"] = deepcopy(validation)
        if report_dict["pharmacy_assessment"] is None:
            systemic_warnings.append("No current valid pharmacy review; implementation conditions remain unreviewed.")
        for row in validation.get("findings", []):
            systemic_warnings.append(f"Independent validation: {row['description']}")
        systemic_warnings.extend((admission or {}).get("disclosures") or [])
        report_dict["systemic_contract_warnings"] = systemic_warnings
    actionability_warnings = _report_actionability_warnings(report_dict) + systemic_warnings
    _downgrade_actionable_language_for_missing_data(report_dict, actionability_warnings)
    if report_schema is MDTFinalReportDraftV31:
        MDTFinalReportV31.model_validate(report_dict)

    report_json = json.dumps(report_dict, indent=2, ensure_ascii=False)
    from core.duration_handoff import duration_handoff_gaps
    handoff_gaps = duration_handoff_gaps(report_dict, citations, state.get("audit_result")) if current_context().get("evidence_handoff_version") else []
    msg = AIMessage(content=f"# MDT Draft Report\n{report_json}", name="orchestrator")
    return {
        **recovery_update,
        "final_report": report_json,
        "messages": [msg],
        "revision_count": revision_count + 1,
        "source_evidence_pool": evidence_pool,
        "report_execution_receipt": {
            "status": "complete", "stage": "node_orchestrator_review",
            "request_id": report_request_receipt['request_id'],
            "transport_retry_attempt": transport_retry_attempt,
            "request_receipt_batch_id": "orchestrator_final_report",
            "source_output_identities": _source_output_identities(sa_outputs),
            "unapplied_claim_revision_ids": unapplied_claim_revision_ids,
            "deterministic_claim_revision_ids": deterministic_claim_revision_ids,
            **({'previous_report_audit': deepcopy(previous_report_audit)}
               if previous_report_audit is not None else {}),
            **({'revision_baseline': deepcopy(revision_snapshot)}
               if revision_snapshot is not None else {}),
        },
        "report_request_receipts": [
            *(state.get('report_request_receipts') or []), report_request_receipt],
        "citation_ref_map": ref_map,
        "citation_ref_postprocess_errors": ref_errors,
        "actionability_warnings": actionability_warnings,
        "prognostic_context": prognostic_context,
        "audit_result": {
            **(state.get("audit_result") or {}),
            "audit_execution_status": "incomplete",
            "clinical_findings": [],
            "detected_violations": [],
            "summary": "",
            "revision_resolutions": [],
            "audit_findings": [],
            "audit_coverage": {},
            "audit_request_receipts": [],
            "audited_report_sha256": None,
            "evidence_grounding_rate": None,
            "support_consistency_rate": None,
            "_python_metrics": {},
        },
        "egr_score": None,
        "audit_passed": None,
        "audit_recovery": {'status': 'not_required', 'attempt': 0},
        "failure_arbitration_warning": "",
        "duration_handoff_gaps": handoff_gaps,
        # This is a new report identity. Old downstream results cannot veto it.
        "gate_1_passed": None,
        "gate_1_metrics": None,
        "gate_2_passed": None,
        "gate_3_passed": None,
        "gate_3_critical_violations": [],
        "safety_audit_json": None,
        "gate_1_soft_warnings": [],
        "inline_citation_audit_passed": None,
        "inline_citation_audit_status": None,
        "inline_citation_audit_errors": [],
        "inline_citation_audit_structured_errors": [],
        "inline_citation_patch_requests": [],
        "inline_citation_patch_count": 0,
        "deterministic_skill_results": {"prognostic_context": prognostic_context},
    }


@with_run_evidence
def node_evidence_audit(state: MDTState):
    """Phase 2: three bounded audit paths for the current report and submissions.

    Direct structured calls separately produce holistic clinical/safety findings,
    ordered active-claim judgments, and exact submitted-revision resolutions.
    Python computes metrics and never closes a task after incomplete coverage.
    Legacy profiles retain their separate deep-agent compatibility path below.
    """
    if (state.get("inline_citation_audit_status") == "fatal_structure_issue"
            or state.get("citation_ref_postprocess_errors")):
        errors = list(state.get("citation_ref_postprocess_errors") or [])
        return {
            "audit_result": {
                **(state.get("audit_result") or {}),
                "audit_execution_status": "incomplete",
                "audit_execution_error": {
                    "kind": "fatal_citation_structure", "claim_ids": [],
                    "reason": "inline_citation_structure_not_admissible",
                },
                "clinical_findings": [], "detected_violations": [],
                "audit_findings": [], "audit_coverage": {"status": "incomplete"},
                "audit_request_receipts": [], "audited_report_sha256": None,
                "evidence_grounding_rate": None, "support_consistency_rate": None,
                "_python_metrics": {
                    "egr": None, "support_consistency_rate": None,
                    "patient_fact_traceability_rate": None,
                    "egr_passed": False, "support_passed": False,
                    "patient_fact_traceability_passed": False,
                    "auditor_passed": False, "passed": False,
                    "audit_execution_status": "incomplete",
                    "metric_validity": "not_clinically_interpretable",
                    "missing_audit_claim_ids": [], "duplicate_audit_claim_ids": [],
                },
                "inline_citation_audit_errors": errors,
            },
            "audit_recovery": {"status": "not_required", "attempt": 0},
            "egr_score": None, "audit_passed": False,
            "messages": [SystemMessage(content=(
                "[Evidence Audit] Blocked before model execution: fatal citation/claim "
                "structure is inadmissible for semantic audit."))],
        }
    print("🔬 [Evidence Audit] Auditing citations in draft MDT report...")
    final_report = state.get("final_report", "")
    patient_input = state.get("patient_input", "")
    if current_context().get("pharmacy_review_v1"):
        audit_scope = f"{current_context().get('receipt_run_id', 'unknown')}/evidence-auditor" if current_context().get('evidence_handoff_version') else "auditor/read-only"
        current_context()["_receipt_store"] = ReceiptStore(current_context(), audit_scope, state.get("evidence_receipts", []))

    if current_context().get('evidence_handoff_version') and not final_report:
        # No report identity exists after a failed structured synthesis. Never
        # run a report-wide model call on None or replay an invalidated draft.
        return {
            'audit_result': {
                **(state.get('audit_result') or {}),
                'audit_execution_status': 'incomplete',
                'clinical_findings': [], 'detected_violations': [],
                'audit_findings': [], 'audit_coverage': {},
                'audit_request_receipts': [], 'audited_report_sha256': None,
                'evidence_grounding_rate': None, 'support_consistency_rate': None,
                '_python_metrics': {}, 'holistic_audit_error': 'missing_current_final_report',
            },
            'audit_recovery': {'status': 'not_required', 'attempt': 0},
            'egr_score': None, 'audit_passed': False,
            'messages': [SystemMessage(content=(
                '[Evidence Audit] Incomplete: no current final report. '
                'No clinical findings, metrics or approvals were generated.'))],
        }

    # Extract structured citations from the report for the auditor
    report_citations: list = []
    try:
        report_dict = json.loads(final_report)
        report_citations = report_dict.get("claim_citations", [])
    except (json.JSONDecodeError, AttributeError, TypeError):
        pass

    legacy_citation_block = ""
    if report_citations and not current_context().get('evidence_handoff_version'):
        legacy_citation_block = (
            f"\n\nSTRUCTURED CITATIONS TO VERIFY ({len(report_citations)} total):\n"
            "Audit the claim_citations objects already included exactly once in the draft report; "
            "do not expect a duplicate source-text or replay-argument block.\n"
        )

    print(f"  Citations available for audit: {len(report_citations)}")

    support_boundary_context = ""
    support_boundary_warnings = _high_risk_support_boundary_warnings(report_dict) if report_citations else []
    if support_boundary_warnings:
        warnings_str = "\n".join(f"  - {warning}" for warning in support_boundary_warnings[:8])
        support_boundary_context = (
            "\n\nDETERMINISTIC SUPPORT-ROLE WARNINGS:\n"
            "These are not automatic failures. They mark places where deterministic code can see "
            "that a high-risk recommendation is only visibly tied to patient facts, safety labels, "
            "or CNS penetration context rather than clear efficacy/guideline/indication support. "
            "Use semantic judgment to decide whether the claim is acceptable, needs uncertainty wording, "
            "or needs revision/additional evidence.\n"
            f"{warnings_str}\n"
        )

    inline_context = ""
    inline_errors = state.get("inline_citation_audit_errors") or []
    inline_structured_errors = state.get("inline_citation_audit_structured_errors") or []
    if state.get("inline_citation_audit_passed") is False:
        inline_context = (
            "\n\nINLINE CITATION AUDIT CONTEXT:\n"
            "The deterministic inline citation audit did not fully pass before this semantic audit. "
            "Do NOT treat this as an automatic clinical failure. Your job is to decide whether each "
            "issue is merely citation-display/cosmetic, a real support-consistency gap, a misleading "
            "citation, a missing-SA-evidence problem, or a safety-relevant problem. If the report uses "
            "patient-record citations for treatment recommendations, judge whether patient facts alone "
            "are sufficient or whether guideline/literature support is also needed.\n"
            f"inline_citation_audit_status={state.get('inline_citation_audit_status')}\n"
            f"inline_citation_patch_count={state.get('inline_citation_patch_count', 0) or 0}\n"
            f"plain_errors={json.dumps(inline_errors[:12], ensure_ascii=False)}\n"
            f"structured_errors={json.dumps(inline_structured_errors[:12], ensure_ascii=False)}\n"
            "When writing audit_findings or revision_suggestions, explicitly distinguish cosmetic "
            "citation-label issues from clinically meaningful support gaps.\n"
        )

    if current_context().get('evidence_handoff_version'):
        from core.audit_identity import (
            HolisticAuditOutput, deterministic_holistic_summary, holistic_audit_input,
            holistic_audit_system_prompt, holistic_finding_contract_instruction,
            preserve_valid_holistic_semantics,
            validate_holistic_audit_output,
        )
        # Source revisions have independent review receipts. This report-level
        # call receives only current wording, patient facts and bounded warnings.
        submitted_tasks = []
        try:
            audit_input = holistic_audit_input(
                report_dict, patient_input, temporal_context(current_context()),
                supplemental_context=support_boundary_context + inline_context,
            )
        except ValueError as exc:
            return {
                'audit_result': {
                    'audit_execution_status': 'incomplete',
                    'audit_execution_error': {
                        'kind': 'audit_contract', 'claim_ids': [],
                        'reason': 'holistic_projection_invalid',
                    },
                    'clinical_findings': [], 'detected_violations': [],
                    'summary': deterministic_holistic_summary({
                        'audit_execution_status': 'incomplete',
                    }),
                    'revision_resolutions': [],
                    'audit_findings': [], 'audit_coverage': {
                        'status': 'incomplete', 'reason': 'holistic_projection_invalid',
                    },
                    'audit_request_receipts': [{
                        'receipt_version': '1.0.0',
                        'batch_id': 'holistic_final_report',
                        'output_contract': 'HolisticAuditOutput',
                        'status': 'not_invoked_for_invalid_projection',
                        'error': f'{type(exc).__name__}: {exc}',
                    }],
                    'audited_report_sha256': None,
                    'evidence_grounding_rate': None, 'support_consistency_rate': None,
                    '_python_metrics': {
                        'egr': None, 'support_consistency_rate': None,
                    'patient_fact_traceability_rate': None,
                        'egr_passed': False, 'support_passed': False,
                    'patient_fact_traceability_passed': False,
                        'auditor_passed': False, 'passed': False,
                        'audit_execution_status': 'incomplete',
                        'metric_validity': 'not_clinically_interpretable',
                        'missing_audit_claim_ids': [], 'duplicate_audit_claim_ids': [],
                    },
                    'holistic_audit_error': f'{type(exc).__name__}: {exc}',
                },
                'sa_revision_tasks': state.get('sa_revision_tasks'),
                'audit_recovery': {'status': 'not_required', 'attempt': 0},
                'egr_score': None, 'audit_passed': False,
                'messages': [SystemMessage(content=(
                    '[Evidence Audit] Incomplete: the current report cannot be projected '
                    'losslessly for clinical review. No model was called and no claim '
                    'or report approval was generated.'))],
            }
        # Direct structured output avoids aggregate deepagent responses that omit task identities.
        auditor_config = get_sa_config("evidence-auditor", resolve_model=True)
        holistic_llm = auditor_config["model"].with_structured_output(
            HolisticAuditOutput, include_raw=True)
        holistic_system = holistic_audit_system_prompt()
        audit_receipt = {
            'receipt_version': '1.0.0', 'batch_id': 'holistic_final_report',
            'output_contract': 'HolisticAuditOutput',
            'messages': [{'role': 'system', 'content': holistic_system,
                          'content_sha256': __import__('hashlib').sha256(holistic_system.encode()).hexdigest()},
                         {'role': 'human', 'content': audit_input,
                          'content_sha256': __import__('hashlib').sha256(audit_input.encode()).hexdigest()}],
        }

        def capture_holistic_receipt(result, receipt_key):
            raw = result.get('raw') if isinstance(result, dict) else None
            metadata = getattr(raw, 'response_metadata', {}) or {}
            usage = getattr(raw, 'usage_metadata', {}) or metadata.get('token_usage', {})
            audit_receipt[receipt_key] = {
                'finish_reason': metadata.get('finish_reason'),
                'model_name': metadata.get('model_name'),
                'response_id': metadata.get('id'),
                'token_usage': usage,
                'tool_call_count': len(getattr(raw, 'tool_calls', []) or []),
                'invalid_tool_call_count': len(getattr(raw, 'invalid_tool_calls', []) or []),
            }
            if not isinstance(result, dict) or result.get('parsing_error') is not None:
                raise _AuditContractError(
                    f"Structured holistic-audit parsing failed: {result.get('parsing_error')}")
            return result['parsed']
        try:
            if (invalid_recovery := _invalid_audit_recovery(
                    state, hashlib.sha256(final_report.encode()).hexdigest())):
                # Reject stale/malformed/consumed receipts before any LLM call.
                audit_receipt['status'] = 'not_invoked_for_invalid_claim_recovery'
                audit_receipt['batch_id'] = 'holistic_final_report_not_invoked_for_invalid_claim_recovery'
                audit_output = {
                    'clinical_findings': [], 'detected_violations': [],
                    'summary': '', 'revision_resolutions': [],
                    'audit_findings': [], 'audit_coverage': {},
                    'audit_execution_status': 'incomplete',
                    'audit_execution_error': {
                        'kind': 'invalid_recovery_identity',
                        'reason': 'invalid_audit_recovery_identity', 'claim_ids': [],
                    },
                }
            elif _audit_recovery_request(
                    state, hashlib.sha256(final_report.encode()).hexdigest()) is not None:
                # Do not create fresh holistic finding IDs or source tasks when
                # only the active-claim transport failed for this same report.
                audit_receipt['status'] = 'not_repeated_for_claim_transport_recovery'
                audit_receipt['batch_id'] = 'holistic_final_report_reused_for_claim_recovery'
                audit_receipt['recovery_reused'] = True
                audit_receipt['preserved_from_audited_report_sha256'] = (
                    state.get('audit_result') or {}).get('audited_report_sha256')
                audit_output = {
                    key: deepcopy((state.get('audit_result') or {}).get(key))
                    for key in ('clinical_findings', 'detected_violations', 'summary',
                                'revision_resolutions', 'holistic_audit_error')
                    if key in (state.get('audit_result') or {})
                }
            else:
                # Transport provenance is captured where the call actually
                # fails; later classification never string-matches the caught
                # exception text, which can embed model-generated content.
                audit_receipt['holistic_transport_failure'] = False
                try:
                    result = _invoke_llm_with_retry(holistic_llm.invoke, [
                        SystemMessage(content=holistic_system),
                        HumanMessage(content=audit_input),
                    ], node_label="node_evidence_audit:holistic")
                    raw_holistic = capture_holistic_receipt(result, 'response_metadata')
                    audit_output = validate_holistic_audit_output(
                        raw_holistic, submitted_tasks)
                except (ValueError, TypeError, KeyError) as exc:
                    # One identity-only repair; never upgrade clinical support or invent closure.
                    audit_receipt['initial_identity_error'] = str(exc)
                    repair_prompt = (
                        audit_input + "\n\nBOUNDED REVISION-IDENTITY REPAIR:\n"
                        "The previous holistic response failed its structured clinical-finding "
                        f"contract: {exc}. Re-audit the supplied current report and preserve every "
                        "clinically valid judgment in the new complete response; the previous tool "
                        "arguments are not available for Python to patch. "
                        "Return material clinical_findings and actual current-action detected_violations. "
                        "Do not return a summary or revision_resolutions: Python obtains "
                        "those from separate bounded exact-submission review calls. Every "
                        "clinical_finding must use kind=patient_fact|missing_evidence|source_plan|"
                        "report_expression|citation_display|execution|stale_review; "
                        "semantic_support=direct|partial|unsupported|uncertain; "
                        "patient_applicability=applicable|extrapolated|not_applicable|uncertain. "
                        + holistic_finding_contract_instruction()
                    )
                    audit_receipt['repair_messages'] = [{
                        'role': 'human', 'content': repair_prompt,
                        'content_sha256': __import__('hashlib').sha256(repair_prompt.encode()).hexdigest(),
                    }]
                    result = _invoke_llm_with_retry(holistic_llm.invoke, [
                        SystemMessage(content=holistic_system),
                        HumanMessage(content=repair_prompt),
                    ], node_label="node_evidence_audit:holistic_identity_repair")
                    audit_receipt['identity_repair_attempted'] = True
                    audit_receipt['repair_scope'] = 'complete_clinical_and_safety_contract'
                    raw_holistic = capture_holistic_receipt(result, 'repair_response_metadata')
                    audit_output = validate_holistic_audit_output(
                        raw_holistic, submitted_tasks)
                audit_receipt['status'] = 'complete'
        except Exception as exc:
            # A task-identity failure must not erase valid semantic safety
            # findings. Preserve them only when their independent schema is
            # valid, and leave all unreviewed tasks awaiting clinical review.
            audit_receipt['holistic_transport_failure'] = (
                isinstance(exc, _HOLISTIC_TRANSPORT_EXCEPTIONS)
                and _is_retryable_llm_error(exc))
            audit_receipt.update(status='incomplete', error=f'{type(exc).__name__}: {exc}')
            try:
                audit_output = getattr(exc, 'audit_output', None)
                if audit_output is None:
                    audit_output = preserve_valid_holistic_semantics(raw_holistic)
                else:
                    # Identity errors carry Python-validated semantics; validate them
                    # without trusting any model-authored report-level narrative.
                    audit_output = preserve_valid_holistic_semantics(audit_output)
                audit_receipt['preserved_semantic_findings_despite_identity_error'] = True
                audit_receipt['preserved_semantic_row_errors'] = audit_output.get(
                    'preserved_semantic_row_errors') or []
            except Exception as preserve_exc:
                audit_receipt['semantic_preservation_error'] = (
                    f'{type(preserve_exc).__name__}: {preserve_exc}')
                audit_output = {
                    'clinical_findings': [], 'detected_violations': [],
                    'revision_resolutions': [], 'summary': '',
                }
            audit_output.update(audit_execution_status='incomplete',
                                holistic_audit_error=f'{type(exc).__name__}: {exc}')
        audit_output['summary'] = deterministic_holistic_summary(audit_output)
        audit_output['audit_request_receipts'] = [audit_receipt]
        for key in ('submitted_revision_review', 'submitted_revision_request_receipts'):
            if key in (state.get('audit_result') or {}):
                # Source-submission receipts belong to their exact Output IDs,
                # not this draft; preserve them across subsequent report audits.
                audit_output[key] = deepcopy(state['audit_result'][key])
        if audit_receipt.get('status') == 'incomplete' and not audit_output.get('holistic_audit_error'):
            audit_output['audit_execution_status'] = 'incomplete'
            audit_output['holistic_audit_error'] = audit_receipt.get('error')
        # Only exact-generation resolutions from the independent submitted-
        # revision review may affect the ledger. Holistic LLM output and
        # unverified top-level state are never clinical closure authority.
        audit_output['revision_resolutions'] = []
        if submitted_tasks:
            # Unreachable in the compiled V9 graph: its independent node owns
            # source-review receipts before pharmacy/preflight. Keep an explicit
            # fail-closed error for a hand-built legacy state that bypasses it.
            audit_output['audit_execution_status'] = 'incomplete'
            audit_output['holistic_audit_error'] = (
                'Submitted source revisions require node_submitted_revision_review '
                'before final-report evidence audit; no clinical closure was inferred.')
    else:
        audit_output = {}
        audit_input = (
            temporal_context(state.get("run_contract_context")) + "\n"
            "UNCLOSED REVISION TASKS: Review each finding_id against the latest source output and actual evidence. "
            "Return revision_resolutions (owner, finding_id, status, rationale). Mechanical pass is not clinical closure.\n"
            + json.dumps(open_tasks(state.get("sa_revision_tasks")), ensure_ascii=False)
            + "\nLATEST SOURCE OUTPUTS (for source vs report responsibility):\n"
            + json.dumps([
                row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                if _valid_clinical_output(row)
            ], ensure_ascii=False)
            + "\n"
            f"PATIENT RECORD:\n{patient_input}\n\n"
            "SAVED RECEIPT CONTEXT:\n"
            "node_citation_verify has validated execution-owned receipts without rerunning tools. "
            "For external citations with verified=true and a non-empty source_core_summary, treat physical_traceability as satisfied unless the source text is internally negative/no-hit or the claim clearly overstates the preserved source. "
            "Your main job is support_consistency, EBM-level correctness, and safety semantic audit; do not fail physical traceability solely because you are not rerunning the upstream tool.\n\n"
            f"DRAFT MDT REPORT TO AUDIT:\n{final_report}"
            f"{legacy_citation_block}"
            f"{support_boundary_context}"
            f"{inline_context}"
        )

    if not current_context().get('evidence_handoff_version') and _DEEPAGENTS_AVAILABLE and create_deep_agent is not None:
        try:
            sa_config = get_sa_config("evidence-auditor", resolve_model=True)
            agent_kwargs = {k: v for k, v in sa_config.items() if k in _DEEPAGENTS_PARAMS}
            agent = create_deep_agent(**agent_kwargs)
            # Auditor has no tool calls (node_citation_verify handled physical traceability).
            # Keep the same SA hard-stop budget as specialists for consistency.
            _aud_last: dict = {}
            _aud_steps = 0
            for _aud_event in agent.stream(
                {"messages": [HumanMessage(content=audit_input)]},
                stream_mode="values",
            ):
                _aud_last = _aud_event
                _aud_steps += 1
                if _aud_steps >= AUDITOR_MAX_STEPS:
                    break
            response = _aud_last
            all_msgs = response.get("messages", [])

            # 1. structured_response — deepagents sets this when the SA called AuditorOutput
            sr = response.get("structured_response")
            if sr is not None:
                audit_output = sr.model_dump() if hasattr(sr, "model_dump") else dict(sr)

            # 2. Reverse-scan messages for the AIMessage with AuditorOutput tool_call
            if not audit_output:
                for msg in reversed(all_msgs):
                    if hasattr(msg, "tool_calls") and msg.tool_calls:
                        for tc in msg.tool_calls:
                            if "Output" in tc.get("name", ""):
                                audit_output = tc["args"]
                                break
                    if audit_output:
                        break

            # 3. JSON regex fallback on last message content
            if not audit_output:
                last = all_msgs[-1] if all_msgs else None
                content = (last.content if last and hasattr(last, "content") else "") or ""
                m = re.search(r'\{.*\}', content, re.DOTALL)
                if m:
                    try:
                        audit_output = json.loads(m.group())
                    except json.JSONDecodeError:
                        audit_output = {"raw_text": content, "_note": "parse failed"}
        except Exception as e:
            audit_output = {"_error": str(e)}

    if not current_context().get('evidence_handoff_version') and not audit_output:
        try:
            sa_config = get_sa_config("evidence-auditor", resolve_model=True)
            llm = sa_config["model"]
            resp = _invoke_llm_with_retry(llm.invoke, [
                SystemMessage(content=sa_config["system_prompt"]),
                HumanMessage(content=audit_input),
            ], node_label="node_evidence_audit:direct_llm")
            content = resp.content if hasattr(resp, "content") else str(resp)
            m = re.search(r'\{.*\}', content, re.DOTALL)
            audit_output = json.loads(m.group()) if m else {"raw_text": content}
        except Exception as e:
            audit_output = {"_error": str(e)}

    if (not current_context().get('evidence_handoff_version')
            and not isinstance(audit_output.get('audit_findings'), list)
            and audit_output.get('evidence_grounding_rate') is None
            and audit_output.get('egr_score') is None):
        audit_output.update({
            'audit_execution_status': 'incomplete',
            'audit_execution_error': {
                'kind': 'audit_contract', 'claim_ids': [],
                'reason': 'legacy_auditor_did_not_return_structured_audit',
            },
            'evidence_grounding_rate': None,
            'support_consistency_rate': None,
            '_python_metrics': {
                'egr': None, 'support_consistency_rate': None,
                    'patient_fact_traceability_rate': None,
                'egr_passed': False, 'support_passed': False,
                    'patient_fact_traceability_passed': False,
                'auditor_passed': False, 'passed': False,
                'audit_execution_status': 'incomplete',
                'metric_validity': 'not_clinically_interpretable',
            },
        })

    violations_shape_valid = _detected_violations_shape_valid(
        audit_output.get('detected_violations'))
    if not violations_shape_valid:
        audit_output.update({
            'audit_execution_status': 'incomplete',
            'audit_execution_error': {
                'kind': 'audit_contract', 'claim_ids': [],
                'reason': 'invalid_detected_violations_shape',
            },
        })

    if current_context().get('evidence_handoff_version'):
        report_sha256 = hashlib.sha256(final_report.encode()).hexdigest()
        from core.audit_identity import (
            AuditBatchOutput, active_claims, active_claim_batch_system_prompt,
            audit_active_claims, audit_claim_batch_prompt,
        )
        def request_claim_batch(targets, repair=False, batch_id=''):
            auditor_config = get_sa_config("evidence-auditor", resolve_model=True)
            batch_llm = auditor_config["model"].with_structured_output(AuditBatchOutput, include_raw=True)
            prompt = audit_claim_batch_prompt(
                report_dict, targets, patient_input,
                temporal_context(current_context()), repair=repair,
            )
            system_prompt = active_claim_batch_system_prompt()
            request_messages = [
                SystemMessage(content=system_prompt),
                HumanMessage(content=prompt),
            ]
            # Direct structured calls do not pass through the deepagent trace.
            # Preserve the actual role-separated payloads before transport so
            # both successful and failed batches can be reconstructed offline.
            import hashlib
            receipt = {
                'receipt_version': '1.0.0',
                'context_contract_version': '1.0.0',
                'batch_id': batch_id,
                'claim_ids': [claim['claim_id'] for claim in targets],
                'repair_attempt': repair,
                'output_contract': 'AuditBatchOutput',
                'messages': [{'role': 'system' if isinstance(message, SystemMessage) else 'human',
                              'content': message.content,
                              'content_sha256': hashlib.sha256(message.content.encode()).hexdigest()}
                             for message in request_messages],
            }
            audit_output.setdefault('audit_request_receipts', []).append(receipt)
            result = _invoke_llm_with_retry(batch_llm.invoke, request_messages,
                                            node_label="node_evidence_audit:active_claim_batch")
            raw = result.get('raw') if isinstance(result, dict) else None
            metadata = getattr(raw, 'response_metadata', {}) or {}
            usage = getattr(raw, 'usage_metadata', {}) or metadata.get('token_usage', {})
            receipt['response_metadata'] = {
                'finish_reason': metadata.get('finish_reason'),
                'model_name': metadata.get('model_name'),
                'response_id': metadata.get('id'),
                'token_usage': usage,
                'tool_call_count': len(getattr(raw, 'tool_calls', []) or []),
                'invalid_tool_call_count': len(getattr(raw, 'invalid_tool_calls', []) or []),
                'tool_argument_chars': sum(len(json.dumps(call.get('args'), ensure_ascii=False))
                                           for call in (getattr(raw, 'tool_calls', []) or [])),
            }
            if result.get('parsing_error') is not None:
                receipt['parsing_error'] = str(result['parsing_error'])
                raise _AuditContractError(
                    f"Structured claim-audit parsing failed: {result['parsing_error']}")
            return result['parsed']
        # A parsing/contract failure must never be classified by matching its
        # message text (which embeds model-generated enum literals like
        # 'timeout') against network-error markers. Only exception types that
        # originate from the transport stage are eligible.
        request_claim_batch.retryable_execution_error = (
            lambda exc: isinstance(exc, _HOLISTIC_TRANSPORT_EXCEPTIONS)
            and _is_retryable_llm_error(exc))

        if not active_claims(report_dict):
            # No clinically interpretable EGR/SCR exists without active claims.
            audit_output.update({
                'audit_execution_status': 'incomplete',
                'audit_execution_error': {
                    'kind': 'no_active_claims', 'claim_ids': [],
                    'reason': 'no_active_claims_for_egr_scr'},
                '_python_metrics': {
                    'egr': None, 'support_consistency_rate': None,
                    'patient_fact_traceability_rate': None,
                    'egr_passed': False, 'support_passed': False,
                    'patient_fact_traceability_passed': False,
                    'auditor_passed': False, 'passed': False,
                    'audit_execution_status': 'incomplete',
                    'metric_validity': 'not_clinically_interpretable',
                    'missing_audit_claim_ids': [], 'duplicate_audit_claim_ids': [],
                },
                'evidence_grounding_rate': None, 'support_consistency_rate': None,
            })
        else:
            # Transport recovery reruns only the failed claims from the exact
            # same audited report. Completed judgments are never re-audited or
            # replaced, and recovery cannot carry findings across report IDs.
            recovery = state.get('audit_recovery')
            previous_audit = state.get('audit_result')
            if not isinstance(previous_audit, dict):
                previous_audit = {}
            previous_ids = _audit_recovery_request(state, report_sha256)
            if (previous_ids is None
                    and previous_audit.get('audited_report_sha256') != report_sha256):
                preserved_audit = (state.get('report_execution_receipt') or {}).get(
                    'previous_report_audit')
                if isinstance(preserved_audit, dict):
                    previous_audit = preserved_audit
            if previous_ids is not None:
                from core.audit_reuse import audit_findings_match_current_policy
                if not audit_findings_match_current_policy(
                        report_dict, previous_audit.get('audit_findings') or [], patient_input):
                    # A same-report transport recovery may not preserve judgments
                    # produced under an older semantic policy. Fall back to the
                    # normal reuse plan, whose versioned fingerprint audits every
                    # legacy claim instead of failing with invalid recovery identity.
                    previous_ids = None
                    recovery = None
            invalid_recovery = (
                recovery is not None and previous_ids is None
                and not (isinstance(recovery, dict)
                         and recovery.get('status') == 'not_required'))
            if invalid_recovery:
                # The receipt was rejected before the holistic section. This
                # branch is a fail-closed guard for direct/legacy construction.
                # Keep the physical "not invoked" receipt installed by the
                # holistic guard; every model-call decision stays traceable.
                previous_coverage = previous_audit.get('audit_coverage')
                previous_findings = previous_audit.get('audit_findings')
                claim_audit = {
                    'audit_findings': (deepcopy(previous_findings)
                                       if isinstance(previous_findings, list) else []),
                    'audit_coverage': (deepcopy(previous_coverage)
                                       if isinstance(previous_coverage, dict) else {}),
                    'audit_request_receipts': [
                        *deepcopy(previous_audit.get('audit_request_receipts')
                                  if isinstance(
                                      previous_audit.get('audit_request_receipts'), list)
                                  else []),
                        *deepcopy(audit_output.get('audit_request_receipts') or []),
                    ],
                    'audit_execution_status': 'incomplete',
                    'audit_execution_error': {
                        'kind': 'audit_contract', 'claim_ids': [],
                        'reason': 'invalid_audit_recovery_identity',
                    },
                }
                claim_audit['audit_coverage']['recovery_attempt'] = 1
                claim_audit['audit_coverage']['retryable_claim_ids'] = []
                audit_output = {**audit_output, **claim_audit}
                audit_receipt['status'] = 'not_invoked_for_invalid_claim_recovery'
            elif previous_ids is not None:
                recovery_audit = audit_active_claims(
                    report_dict, patient_input, temporal_context(current_context()),
                    request_claim_batch, claim_ids=previous_ids,
                    batch_id_prefix='active_claims_recovery')
                # request_claim_batch stores physical request receipts in the
                # enclosing audit output, not in audit_active_claims' return.
                recovery_audit['audit_request_receipts'] = deepcopy(
                    audit_output.get('audit_request_receipts') or [])
                claim_audit = _merge_audit_recovery(
                    previous_audit, recovery_audit, report_dict, report_sha256)
                coverage = claim_audit['audit_coverage']
                coverage['recovered_from_claim_ids'] = previous_ids
                audit_output = {**audit_output, **claim_audit}
            else:
                # A completed prior audit can be reused only for claims whose
                # exact model-visible evidence and patient record are unchanged.
                # New/changed claims still go through independent active-claim
                # review; partial/transport recovery uses the exact-ID path.
                from core.audit_reuse import audit_reuse_plan, merge_reused_audit
                reuse_plan = audit_reuse_plan(previous_audit, report_dict, patient_input)
                if reuse_plan['pending']:
                    claim_audit = audit_active_claims(
                        report_dict, patient_input, temporal_context(current_context()),
                        request_claim_batch,
                        claim_ids=[claim['claim_id'] for claim in reuse_plan['pending']],
                        batch_id_prefix='active_claims')
                    claim_audit['audit_request_receipts'] = deepcopy(
                        audit_output.get('audit_request_receipts') or [])
                    claim_audit = merge_reused_audit(
                        previous_audit, reuse_plan, claim_audit, report_dict, report_sha256)
                else:
                    claim_audit = merge_reused_audit(
                        previous_audit, reuse_plan, {'audit_findings': [], 'audit_coverage': {}},
                        report_dict, report_sha256)
                    claim_audit['audit_request_receipts'] = [{
                        'batch_id': 'active_claims_reused',
                        'status': 'not_invoked_for_exact_unchanged_claims',
                        'claim_ids': claim_audit['audit_reuse']['reused_claim_ids'],
                    }]
                audit_output = {**audit_output, **claim_audit}
        audit_output['audited_report_sha256'] = hashlib.sha256(final_report.encode()).hexdigest()
        from skills.evidence_reliability.scripts.report import (
            audit_metrics as compute_audit_metrics,
            normalize_audit_finding_enums,
        )
        # The LLM occasionally uses human labels at the structured-tool boundary.
        # Normalize only explicitly mapped vocabulary; keep its support judgments.
        normalized_findings, enum_repairs = normalize_audit_finding_enums(
            audit_output.get('audit_findings') or [])
        audit_output['audit_findings'] = normalized_findings
        if audit_output.get('audit_reuse'):
            reused_ids = set(audit_output['audit_reuse'].get('reused_claim_ids') or [])
            old_by_id = {
                row.get('claim_id'): row
                for row in (previous_audit.get('audit_findings') or [])
                if isinstance(row, dict)
            }
            audit_output['audit_findings'] = [
                {**row,
                 'audit_context_fingerprint': audit_output['audit_reuse']['fingerprints'][row['claim_id']],
                 'audited_report_sha256': report_sha256,
                 **({'audit_reuse_status': 'exact_claim_and_context_reused'}
                    if row.get('claim_id') in reused_ids else {})}
                for row in normalized_findings
            ]
        audit_output['audit_enum_normalization'] = {
            'status': 'applied' if enum_repairs else 'not_needed',
            'changes': enum_repairs,
            'policy': 'vocabulary_only_no_support_relaxation',
        }
        audit_output['audited_report_sha256'] = report_sha256
        if active_claims(report_dict) and previous_ids is not None:
            from core.audit_reuse import audit_claim_fingerprint
            recovered_ids = set(previous_ids)
            previous_finding_ids = {
                row.get('claim_id') for row in (previous_audit.get('audit_findings') or [])
                if isinstance(row, dict) and row.get('claim_id')
            }
            audit_output['audit_findings'] = [{
                **finding,
                'audit_context_fingerprint': audit_claim_fingerprint(claim, patient_input),
                'audited_report_sha256': report_sha256,
                **({'audit_reuse_status': 'exact_claim_and_context_reused'}
                   if claim['claim_id'] not in recovered_ids
                   and (previous_audit.get('audit_reuse') or {}).get('reused_claim_ids')
                   and claim['claim_id'] in previous_audit['audit_reuse']['reused_claim_ids'] else {}),
            } for claim in active_claims(report_dict)
                for finding in audit_output.get('audit_findings') or []
                if finding.get('claim_id') == claim['claim_id']]
            merged_finding_ids = {
                row.get('claim_id') for row in (audit_output.get('audit_findings') or [])
                if isinstance(row, dict) and row.get('claim_id')
            }
            audit_output['audit_reuse'] = {
                'status': 'applied',
                'reused_claim_ids': [
                    claim['claim_id'] for claim in active_claims(report_dict)
                    if claim['claim_id'] not in recovered_ids
                    and claim['claim_id'] in previous_finding_ids
                    and claim['claim_id'] in merged_finding_ids
                ],
                'freshly_audited_claim_ids': previous_ids,
                'fingerprints': {
                    claim['claim_id']: audit_claim_fingerprint(claim, patient_input)
                    for claim in active_claims(report_dict)
                },
                'unchanged_claim_evidence_and_patient_only': True,
            }
        recovery_execution_error = audit_output.get('audit_execution_error')
        recovery_identity_error = (
            recovery_execution_error if isinstance(recovery_execution_error, dict)
            and recovery_execution_error.get('reason') == 'invalid_audit_recovery_identity'
            else None
        )
        audit_output['_python_metrics'] = compute_audit_metrics(report_dict, audit_output)
        coverage = audit_output.get('audit_coverage') or {}
        if not violations_shape_valid:
            audit_output['audit_execution_status'] = 'incomplete'
            audit_output['audit_execution_error'] = {
                'kind': 'audit_contract', 'claim_ids': [],
                'reason': 'invalid_detected_violations_shape',
            }
        elif recovery_identity_error:
            audit_output['audit_execution_status'] = 'incomplete'
            audit_output['audit_execution_error'] = {
                'kind': 'invalid_recovery_identity',
                'reason': 'invalid_audit_recovery_identity',
                'claim_ids': [],
                'recovery_receipt_status': (
                    recovery.get('status') if isinstance(recovery, dict) else None),
            }
        elif (coverage.get('status') != 'complete'
                or audit_output.get('audit_execution_status') == 'incomplete'
                or audit_output.get('holistic_audit_error')):
            holistic_transport_failure = bool(
                audit_output.get('holistic_audit_error')
                and audit_receipt.get('holistic_transport_failure'))
            if holistic_transport_failure:
                audit_output['audit_execution_status'] = 'incomplete'
                audit_output['audit_execution_error'] = {
                    'kind': 'retryable_transport', 'claim_ids': [],
                    'component': 'holistic_audit',
                }
            else:
                audit_output['audit_execution_status'] = 'incomplete'
                audit_output['audit_execution_error'] = {
                    'kind': ('no_active_claims'
                             if not active_claims(report_dict)
                             else 'retryable_transport' if coverage.get('retryable_claim_ids')
                             else 'audit_contract'),
                    'claim_ids': list(coverage.get('retryable_claim_ids') or []),
                }
                if audit_output.get('holistic_audit_error'):
                    audit_output['audit_execution_error']['holistic_incomplete'] = True
        if audit_output.get('audit_execution_status') == 'incomplete':
            audit_output['_python_metrics'].update({
                'audit_execution_status': 'incomplete',
                'metric_validity': 'not_clinically_interpretable',
                'egr': None, 'support_consistency_rate': None,
                    'patient_fact_traceability_rate': None,
                'egr_passed': False, 'support_passed': False,
                    'patient_fact_traceability_passed': False,
                'auditor_passed': False, 'passed': False,
                'incomplete_claim_ids': list(set(
                    audit_output['_python_metrics'].get('missing_audit_claim_ids') or []
                ) | set(audit_output['_python_metrics'].get('duplicate_audit_claim_ids') or [])),
            })
        else:
            audit_output['audit_execution_status'] = 'complete'
        audit_output['summary'] = deterministic_holistic_summary(audit_output)
        audit_output['evidence_grounding_rate'] = audit_output['_python_metrics']['egr']
        audit_output['support_consistency_rate'] = audit_output['_python_metrics']['support_consistency_rate']
        audit_output['patient_fact_traceability_rate'] = audit_output['_python_metrics'].get(
            'patient_fact_traceability_rate')
    audit_metrics = _audit_quality_metrics(audit_output)
    egr = audit_metrics["egr"]
    patient_traceability = audit_metrics.get('patient_fact_traceability_rate')
    passed = audit_metrics["passed"]

    msg = SystemMessage(content=(
        f"[Phase 2 - Evidence Audit] EGR = {egr if egr is not None else 'N/A (audit incomplete or no external claims)'} "
        f"patient-fact traceability = {patient_traceability if patient_traceability is not None else 'N/A'} "
        f"SCR = {audit_metrics['support_consistency_rate'] if audit_metrics['support_consistency_rate'] is not None else 'N/A'} "
        f"({'PASS' if passed else 'FAIL — audit quality threshold not met'}). "
        f"Audit summary: {audit_output.get('summary', 'N/A')}"
    ))
    return {
        **({'evidence_receipts':current_context()['_receipt_store'].new_rows()} if current_context().get('evidence_handoff_version') and current_context().get('_receipt_store') else {}),
        "audit_result": audit_output,
        # A failed report-wide/claim audit invalidates all review receipts from
        # this draft. Do not close source tasks on an otherwise incomplete audit.
        "sa_revision_tasks": (apply_audit_resolutions(state.get("sa_revision_tasks"), audit_output.get("revision_resolutions"))
                              if audit_output.get('audit_execution_status') != 'incomplete'
                              else state.get("sa_revision_tasks")),
        "egr_score": egr,
        "audit_passed": passed,
        "audit_recovery": _next_audit_recovery(audit_output),
        "messages": [msg],
    }


def _invalid_audit_recovery(state, report_sha256):
    recovery = state.get('audit_recovery')
    return (recovery is not None
            and _audit_recovery_request(state, report_sha256) is None
            and not (isinstance(recovery, dict)
                     and recovery.get('status') == 'not_required'))


def _audit_recovery_request(state, report_sha256):
    """Validate one same-report transport recovery without trusting raw state."""
    recovery = state.get('audit_recovery')
    previous = state.get('audit_result')
    if not isinstance(recovery, dict) or recovery.get('status') != 'pending':
        return None
    if (recovery.get('attempt') != 0 or type(recovery.get('attempt')) is not int
            or recovery.get('audited_report_sha256') != report_sha256):
        return None
    if not isinstance(previous, dict):
        return None
    coverage = previous.get('audit_coverage')
    previous_ids = coverage.get('retryable_claim_ids') if isinstance(coverage, dict) else None
    expected_ids = recovery.get('claim_ids')
    if not isinstance(previous_ids, list) or not isinstance(expected_ids, list):
        return None
    execution_error = previous.get('audit_execution_error')
    audit_receipt = previous.get('audit_receipt')
    if not isinstance(audit_receipt, dict):
        audit_receipt = {}
    request_receipts = previous.get('audit_request_receipts')
    if not isinstance(request_receipts, list):
        request_receipts = []
    if (previous.get('audited_report_sha256') != report_sha256
            or previous.get('audit_execution_status') != 'incomplete'
            or not isinstance(execution_error, dict)
            or execution_error.get('kind') != 'retryable_transport'
            or (not previous.get('holistic_audit_error')
                and audit_receipt.get('status') != 'complete'
                and not any(isinstance(receipt, dict)
                            and receipt.get('batch_id') == 'holistic_final_report'
                            and receipt.get('status') == 'complete'
                            for receipt in request_receipts))
            or expected_ids != previous_ids or not previous_ids
            or any(not isinstance(claim_id, str) or not claim_id for claim_id in previous_ids)
            or len(set(previous_ids)) != len(previous_ids)):
        return None
    from core.audit_identity import active_claims
    current_ids = {claim.get('claim_id') for claim in active_claims(json.loads(state['final_report']))}
    if set(previous_ids) - current_ids:
        return None
    return previous_ids


def _merge_audit_recovery(previous, recovery_audit, report, report_sha256):
    """Merge only authorized, exact-report judgments without mutating inputs."""
    from core.audit_identity import active_claims, validate_batch_judgments
    recovery_audit = deepcopy(recovery_audit)
    previous = previous if isinstance(previous, dict) else {}
    previous_findings = previous.get('audit_findings')
    report_claims = active_claims(report)
    claims_by_id = {claim['claim_id']: claim for claim in report_claims}
    expected_ids = [claim['claim_id'] for claim in report_claims]
    recovery_coverage = recovery_audit.get('audit_coverage')
    if not isinstance(recovery_coverage, dict):
        recovery_coverage = {}
    recovery_coverage['recovery_attempt'] = 1
    recovery_audit['audit_coverage'] = recovery_coverage
    previous_receipts = previous.get('audit_request_receipts')
    recovery_receipts = recovery_audit.get('audit_request_receipts')
    recovery_audit['audit_request_receipts'] = [
        *deepcopy(previous_receipts if isinstance(previous_receipts, list) else []),
        *deepcopy(recovery_receipts if isinstance(recovery_receipts, list) else []),
    ]

    def validated_current_report_findings(rows):
        """Validate both judgment schema and the original report-bound text."""
        if not isinstance(rows, list):
            return None
        if not rows:
            # Empty initial findings are valid only if the initial coverage
            # explicitly records that no claim completed. A recovery subset
            # must itself return at least one judgment.
            coverage = previous.get('audit_coverage')
            return [] if (isinstance(coverage, dict)
                          and coverage.get('completed_claim_ids') == []) else None
        try:
            claims = [claims_by_id[row['claim_id']] for row in rows]
            # Check the submitted text before Pydantic discards extra fields.
            if any(row.get('claim') != claims_by_id[row['claim_id']].get('claim', '')
                   or row.get('citation') != claims_by_id[row['claim_id']].get('citation', '')
                   for row in rows):
                raise ValueError('Judgment does not match the exact current report')
            return validate_batch_judgments(claims, {'audit_findings': rows})
        except (TypeError, ValueError, KeyError):
            return None

    validated_previous = validated_current_report_findings(previous_findings)
    malformed_previous_findings = validated_previous is None
    previous_findings = validated_previous or []
    previous_by_id = {row['claim_id']: row for row in previous_findings}
    recovered_findings = validated_current_report_findings(
        recovery_audit.get('audit_findings'))
    malformed_recovered_findings = not recovered_findings
    recovered_findings = recovered_findings or []
    recovered_ids = [row['claim_id'] for row in recovered_findings]
    overlap = set(previous_by_id) & set(recovered_ids)
    if (malformed_previous_findings or malformed_recovered_findings
            or len(previous_by_id) != len(previous_findings)
            or len(recovered_ids) != len(set(recovered_ids)) or overlap):
        recovery_coverage['status'] = 'incomplete'
        recovery_audit['audit_execution_status'] = 'incomplete'
        recovery_audit['audit_execution_error'] = {
            'kind': 'audit_contract', 'claim_ids': sorted(overlap | set(recovered_ids)),
            'reason': ('invalid_previous_judgments' if malformed_previous_findings
                       else 'invalid_recovered_judgments' if malformed_recovered_findings
                       else 'duplicate_or_overlapping_judgments'),
        }
        return recovery_audit
    findings_by_id = {**previous_by_id,
                      **{row['claim_id']: row for row in recovered_findings}}
    ordered_findings = [findings_by_id[claim_id] for claim_id in expected_ids
                        if claim_id in findings_by_id]
    complete = len(ordered_findings) == len(expected_ids)
    recovery_audit['audit_findings'] = ordered_findings
    previous_coverage = (previous.get('audit_coverage')
                         if isinstance(previous.get('audit_coverage'), dict) else {})
    previous_manifest = previous_coverage.get('manifest')
    recovery_manifest = recovery_coverage.get('manifest')
    merged_manifest = None
    if isinstance(previous_manifest, dict) or isinstance(recovery_manifest, dict):
        # The machine-readable manifest must describe the union of both
        # passes: one recovery-subset request alone understates the audited
        # scope for every downstream consumer of the coverage contract.
        merged_manifest = {
            **(previous_manifest if isinstance(previous_manifest, dict) else {}),
            **(recovery_manifest if isinstance(recovery_manifest, dict) else {}),
            'request_scope': 'recovered_active_claims',
            'requested_claim_ids': sorted({*expected_ids} & {
                claim_id for claim_id in [
                    *(previous_manifest.get('requested_claim_ids')
                      if isinstance(previous_manifest, dict) else []),
                    *(recovery_manifest.get('requested_claim_ids')
                      if isinstance(recovery_manifest, dict) else [])]
                if isinstance(claim_id, str)}),
        }
        merged_manifest['passes'] = [
            {'pass': 'initial', 'manifest': previous_manifest
                if isinstance(previous_manifest, dict) else None},
            {'pass': 'recovery', 'manifest': recovery_manifest
                if isinstance(recovery_manifest, dict) else None},
        ]
    recovery_coverage.update(
        status='complete' if complete else 'incomplete',
        completed_claim_ids=[row['claim_id'] for row in ordered_findings],
        recovery_attempt=1,
    )
    if merged_manifest is not None:
        recovery_coverage['manifest'] = merged_manifest
    if isinstance(previous_coverage.get('batches'), list):
        recovery_coverage['batches'] = [
            *deepcopy(previous_coverage['batches']),
            *(recovery_coverage.get('batches') or []),
        ]
    if complete:
        recovery_coverage['execution_failure_claim_ids'] = []
        recovery_coverage['retryable_claim_ids'] = []
    return recovery_audit


_AUDIT_TRUNCATION_SUFFIX = '…[truncated; full observation in audit_result]'


def _bounded_audit_text(value, max_chars):
    text = value if isinstance(value, str) else ''
    if len(text) <= max_chars:
        return text
    if max_chars <= len(_AUDIT_TRUNCATION_SUFFIX):
        return _AUDIT_TRUNCATION_SUFFIX[:max_chars]
    return text[:max_chars - len(_AUDIT_TRUNCATION_SUFFIX)] + _AUDIT_TRUNCATION_SUFFIX


class ClaimRemediationDeliveryError(ValueError):
    pass


def _audit_claim_remediation(audit, max_findings=30, max_chars=1600, report=None):
    """Return all actionable observations, bounded by rows and per-field text.

    A single bounded request cannot claim to review a silently discarded tail.
    The caller must either enlarge this explicit delivery bound or ask for a
    separate continuation; no subset is mislabeled as every finding.
    """
    if not isinstance(audit, dict) or audit.get('audit_execution_status') != 'complete':
        return []
    findings = audit.get('audit_findings')
    if not isinstance(findings, list):
        return []
    if (type(max_findings) is not int or max_findings < 1
            or type(max_chars) is not int or max_chars < 1):
        raise ValueError('Claim remediation bounds must be positive integers')
    rows = []
    failing_ids = {
        finding.get('claim_id') for finding in _failing_audit_findings(audit, report)
    } if isinstance(report, dict) else set()
    for finding in findings:
        if (not isinstance(finding, dict)
                or not isinstance(finding.get('claim_id'), str)
                or not finding.get('claim_id')):
            continue
        if isinstance(report, dict):
            if (finding['claim_id'] not in failing_ids
                    and finding.get('ebm_level_correctness') is not False):
                continue
        elif isinstance(finding.get('deterministic_verified'), bool):
            if (finding.get('support_consistency') is True
                    and finding.get('deterministic_verified') is True
                    and finding.get('ebm_level_correctness') is not False
                    and finding.get('semantic_support_status') == 'direct'
                    and finding.get('patient_applicability') in {'applicable', 'extrapolated'}):
                continue
        elif (finding.get('support_consistency') is True
                and finding.get('physical_traceability') is True
                and finding.get('ebm_level_correctness') is True
                and finding.get('physical_replay_status') in {'verified', 'not_applicable'}
                and finding.get('semantic_support_status') == 'direct'
                and finding.get('patient_applicability') in {'applicable', 'extrapolated'}):
            continue
        row = {}
        if isinstance(report, dict):
            claim = next((c for c in (report.get('claim_citations') or [])
                          if isinstance(c, dict) and c.get('claim_id') == finding['claim_id']), None)
            row['deterministic_verified'] = (
                claim.get('verified') is True if isinstance(claim, dict) else False)
        elif isinstance(finding.get('deterministic_verified'), bool):
            row['deterministic_verified'] = finding['deterministic_verified']
        if (finding.get('revision_action') == 'replace'
                and (not isinstance(finding.get('revision_claim'), str)
                     or not finding['revision_claim'].strip())):
            raise ClaimRemediationDeliveryError('Structured claim replacement is missing or blank')
        if (isinstance(finding.get('revision_claim'), str)
                and len(finding['revision_claim']) > max_chars):
            raise ClaimRemediationDeliveryError(
                f"Structured replacement for {finding['claim_id']} exceeds the bounded "
                f'delivery limit of {max_chars}; it cannot be truncated and applied verbatim')
        for key in ('claim_id', 'claim', 'citation', 'semantic_support_status',
                    'patient_applicability', 'physical_replay_status', 'audit_comments',
                    'revision_action'):
            if key in finding:
                row[key] = _bounded_audit_text(finding.get(key), max_chars)
        if 'revision_claim' in finding:
            row['revision_claim'] = finding['revision_claim']
        for key in ('source_claim_id', 'source_agent', 'source_output_id'):
            if isinstance(finding.get(key), str) and finding.get(key):
                row[key] = _bounded_audit_text(finding[key], max_chars)
        if type(finding.get('source_revision')) is int and finding['source_revision'] >= 0:
            row['source_revision'] = finding['source_revision']
        claim_text = finding.get('claim')
        claim_is_projection = (
            isinstance(claim_text, str) and claim_text.endswith(_AUDIT_TRUNCATION_SUFFIX))
        raw_hash_valid = (
            isinstance(finding.get('claim_sha256'), str)
            and re.fullmatch(r'[0-9a-f]{64}', finding['claim_sha256']))
        normalized_hash_valid = (
            isinstance(finding.get('claim_normalized_sha256'), str)
            and re.fullmatch(r'[0-9a-f]{64}', finding['claim_normalized_sha256']))
        if (raw_hash_valid and isinstance(claim_text, str) and not claim_is_projection
                and hashlib.sha256(claim_text.encode()).hexdigest()
                != finding['claim_sha256']):
            raise ClaimRemediationDeliveryError(
                f"Claim {finding['claim_id']} raw hash does not match its old claim text")
        if (normalized_hash_valid and isinstance(claim_text, str) and not claim_is_projection
                and hashlib.sha256(claim_text.strip().encode()).hexdigest()
                != finding['claim_normalized_sha256']):
            raise ClaimRemediationDeliveryError(
                f"Claim {finding['claim_id']} normalized hash does not match its old claim text")
        if raw_hash_valid:
            row['claim_sha256'] = finding['claim_sha256']
        elif isinstance(claim_text, str) and not claim_is_projection:
            row['claim_sha256'] = hashlib.sha256(claim_text.encode()).hexdigest()
        if normalized_hash_valid:
            row['claim_normalized_sha256'] = finding['claim_normalized_sha256']
        elif isinstance(claim_text, str) and not claim_is_projection:
            row['claim_normalized_sha256'] = hashlib.sha256(
                claim_text.strip().encode()).hexdigest()
        if claim_is_projection and not (raw_hash_valid and normalized_hash_valid):
            raise ClaimRemediationDeliveryError(
                f"Bounded claim projection for {finding['claim_id']} lacks the full "
                'old-claim hashes; replacement identity cannot be reconstructed')
        for key in ('support_consistency', 'physical_traceability', 'ebm_level_correctness'):
            row[key] = finding.get(key) if isinstance(finding.get(key), bool) else None
        if finding.get('semantic_support_status') != 'direct':
            row['required_revision'] = 'derive_direct_atomic_claim_or_withdraw'
        rows.append(row)
    if len(rows) > max_findings:
        raise ValueError(
            f'{len(rows)} actionable claim observations exceed the bounded delivery '
            f'limit of {max_findings}; no observations were silently omitted')
    return rows


def _claim_revision_feedback_with_lineage(
        claim_feedback, previous_report_json, source_citations=None):
    try:
        previous_report = json.loads(previous_report_json or '{}')
    except (TypeError, ValueError):
        previous_report = {}
    previous_by_id = {
        claim.get('claim_id'): claim
        for claim in (previous_report.get('claim_citations') or [])
        if isinstance(claim, dict) and isinstance(claim.get('claim_id'), str)
    } if isinstance(previous_report, dict) else {}
    preserved = deepcopy(claim_feedback or [])
    for row in preserved:
        if not isinstance(row, dict):
            continue
        row.pop('citation_ref', None)
        previous = previous_by_id.get(row.get('claim_id')) or {}
        source_claim_id = previous.get('source_claim_id') or previous.get('claim_id')
        if isinstance(source_claim_id, str) and source_claim_id:
            row['source_claim_id'] = source_claim_id
        for key in ('source_agent', 'source_output_id'):
            if isinstance(previous.get(key), str) and previous[key]:
                row[key] = previous[key]
        if type(previous.get('source_revision')) is int and previous['source_revision'] >= 0:
            row['source_revision'] = previous['source_revision']
        expected_identity = _citation_source_generation_identity(row)
        compatible_sources = [
            (index, source) for index, source in enumerate(source_citations or [])
            if isinstance(source, dict)
            and _citation_source_generation_matches(source, expected_identity)
        ]
        compatible_identities = {
            _citation_source_generation_identity(source)
            for _, source in compatible_sources
        }
        if len(compatible_identities) == 1:
            source_agent, source_output_id, source_revision, source_claim_id = next(
                iter(compatible_identities))
            row.update(
                source_agent=source_agent, source_output_id=source_output_id,
                source_revision=source_revision, source_claim_id=source_claim_id,
            )
            if len(compatible_sources) == 1:
                row['citation_ref'] = f"REF-{compatible_sources[0][0] + 1}"
        if isinstance(previous.get('claim'), str) and not _claim_revision_has_full_hash(row):
            row['claim_sha256'] = hashlib.sha256(previous['claim'].encode()).hexdigest()
            row['claim_normalized_sha256'] = hashlib.sha256(
                previous['claim'].strip().encode()).hexdigest()
    return preserved


def _claim_revision_has_full_hash(row):
    return any(
        isinstance(row.get(key), str) and re.fullmatch(r'[0-9a-f]{64}', row[key])
        for key in ('claim_sha256', 'claim_normalized_sha256'))


def _claim_revision_hash_matches(row, text):
    if not isinstance(text, str):
        return False
    matches = []
    expected_hash = row.get('claim_sha256')
    normalized_hash = row.get('claim_normalized_sha256')
    if isinstance(expected_hash, str) and re.fullmatch(r'[0-9a-f]{64}', expected_hash):
        matches.append(hashlib.sha256(text.encode()).hexdigest() == expected_hash)
    if isinstance(normalized_hash, str) and re.fullmatch(r'[0-9a-f]{64}', normalized_hash):
        matches.append(hashlib.sha256(text.strip().encode()).hexdigest() == normalized_hash)
    return bool(matches) and all(matches)


def _bind_audited_claim_replacement_handoffs(
        report, claim_feedback, previous_report_json=None):
    """Bind replace feedback to retained REFs without model-copied old claim text."""
    if not isinstance(report, dict) or not isinstance(report.get('claim_citations'), list):
        return []
    try:
        previous_report = json.loads(previous_report_json or '{}')
    except (TypeError, ValueError):
        previous_report = {}
    previous_by_id = {
        claim.get('claim_id'): claim
        for claim in (previous_report.get('claim_citations') or [])
        if isinstance(claim, dict) and isinstance(claim.get('claim_id'), str)
    } if isinstance(previous_report, dict) else {}
    temporary_claims = report['claim_citations']
    used_refs = set()

    def collect_refs(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if key != 'claim_citations':
                    collect_refs(item)
        elif isinstance(value, list):
            for item in value:
                collect_refs(item)
        elif isinstance(value, str):
            used_refs.update(f'REF-{int(match)}' for match in _REF_BARE_RE.findall(value))

    collect_refs(report)
    diagnostics = []
    for row in claim_feedback or []:
        if (not isinstance(row, dict)
                or row.get('required_revision') != 'derive_direct_atomic_claim_or_withdraw'
                or row.get('revision_action') != 'replace'):
            continue
        claim_id = row.get('claim_id')
        citation_ref = row.get('citation_ref')
        expected_ref = _ref_id_from_value(citation_ref) if isinstance(citation_ref, str) else None
        old_text = row.get('claim')
        diagnostic = {'claim_id': claim_id, 'citation_ref': citation_ref}
        matches = [
            claim for claim in temporary_claims
            if isinstance(claim, dict)
            and _ref_id_from_value(claim.get('citation')) == expected_ref
        ] if expected_ref is not None else []
        diagnostic['submitted_claim_forms'] = [
            ('old_text_projection' if claim.get('claim') == old_text
             else 'audited_replacement' if claim.get('claim') == row.get('revision_claim')
             else 'other_text')
            for claim in matches
        ]
        previous_text = (previous_by_id.get(claim_id) or {}).get('claim')
        if (isinstance(old_text, str) and not old_text.endswith(_AUDIT_TRUNCATION_SUFFIX)
                and _claim_revision_has_full_hash(row)
                and not _claim_revision_hash_matches(row, old_text)):
            diagnostic['handoff_status'] = 'invalid_feedback_claim_hash'
        elif (isinstance(old_text, str) and old_text.endswith(_AUDIT_TRUNCATION_SUFFIX)
                and not isinstance(previous_text, str)):
            diagnostic['handoff_status'] = 'unverifiable_truncated_feedback'
        elif (isinstance(previous_text, str) and _claim_revision_has_full_hash(row)
                and not _claim_revision_hash_matches(row, previous_text)):
            diagnostic['handoff_status'] = 'stale_previous_claim_hash'
        elif expected_ref is None or not isinstance(old_text, str) or not old_text:
            diagnostic['handoff_status'] = 'unresolved_feedback_identity'
        elif not matches and expected_ref not in used_refs:
            diagnostic['handoff_status'] = 'missing_retained_ref'
        else:
            if not matches:
                matches = [{'claim': old_text, 'citation': expected_ref}]
                temporary_claims.extend(matches)
                diagnostic['handoff_status'] = 'inserted_for_retained_ref'
            else:
                diagnostic['handoff_status'] = 'normalized_existing_ref'
            if len(matches) > 1:
                duplicate_identities = {id(claim) for claim in matches[1:]}
                temporary_claims[:] = [
                    claim for claim in temporary_claims
                    if id(claim) not in duplicate_identities
                ]
                matches = matches[:1]
                diagnostic['duplicate_temporary_claims_removed'] = True
            for claim in matches:
                claim['claim'] = old_text
                claim['citation'] = expected_ref
        diagnostics.append(diagnostic)
    return diagnostics


def _apply_audited_claim_replacements(report, claim_feedback, previous_report_json=None):
    """Apply audited replacements to an exact old claim or its bounded audit projection."""
    if not isinstance(report, dict):
        return []
    try:
        previous_report = json.loads(previous_report_json or '{}')
    except (TypeError, ValueError):
        previous_report = {}
    previous_by_id = {
        claim.get('claim_id'): claim
        for claim in (previous_report.get('claim_citations') or [])
        if isinstance(claim, dict) and isinstance(claim.get('claim_id'), str)
    } if isinstance(previous_report, dict) else {}
    current_claims = [
        claim for claim in (report.get('claim_citations') or [])
        if isinstance(claim, dict)
    ]
    applied = []
    for row in claim_feedback or []:
        if (not isinstance(row, dict)
                or row.get('required_revision') != 'derive_direct_atomic_claim_or_withdraw'
                or row.get('revision_action') != 'replace'):
            continue
        claim_id = row.get('claim_id')
        citation_ref = row.get('citation_ref')
        expected_ref = _ref_id_from_value(citation_ref) if isinstance(citation_ref, str) else None
        replacement = row.get('revision_claim')
        if (not isinstance(claim_id, str) or not claim_id or expected_ref is None
                or not isinstance(replacement, str) or not replacement.strip()):
            continue
        matches = [
            claim for claim in current_claims
            if _ref_id_from_value(claim.get('citation')) == expected_ref
        ]
        if len(matches) != 1:
            continue
        claim = matches[0]
        candidate = claim.get('claim')
        if not isinstance(candidate, str):
            continue
        previous_text = (previous_by_id.get(claim_id) or {}).get('claim')
        row_text = row.get('claim')
        if (isinstance(row_text, str) and row_text.endswith(_AUDIT_TRUNCATION_SUFFIX)
                and not isinstance(previous_text, str)):
            continue
        if _claim_revision_has_full_hash(row):
            if (isinstance(previous_text, str)
                    and not _claim_revision_hash_matches(row, previous_text)):
                continue
            old_text_matches = _claim_revision_hash_matches(row, candidate)
            old_text_matches = old_text_matches or (
                isinstance(row_text, str)
                and row_text.endswith(_AUDIT_TRUNCATION_SUFFIX)
                and candidate == row_text
            )
        else:
            old_text = previous_text if isinstance(previous_text, str) else row_text
            old_text_matches = (
                isinstance(old_text, str)
                and not old_text.endswith(_AUDIT_TRUNCATION_SUFFIX)
                and candidate.strip() == old_text.strip()
            )
        if not old_text_matches:
            continue
        claim['claim'] = replacement
        applied.append(claim_id)
    return applied


def _unapplied_required_claim_revision_ids(report, claim_feedback, previous_report_json=None):
    """Identify required claims whose text survived the revision unchanged."""
    if not isinstance(report, dict):
        return []
    try:
        previous_report = json.loads(previous_report_json or '{}')
    except (TypeError, ValueError):
        previous_report = {}
    previous_by_id = {
        claim.get('claim_id'): claim
        for claim in (previous_report.get('claim_citations') or [])
        if isinstance(claim, dict) and isinstance(claim.get('claim_id'), str)
    } if isinstance(previous_report, dict) else {}
    current_claims = [
        claim for claim in (report.get('claim_citations') or [])
        if isinstance(claim, dict)
    ]
    unapplied = []
    for row in claim_feedback or []:
        if (not isinstance(row, dict)
                or row.get('required_revision') != 'derive_direct_atomic_claim_or_withdraw'):
            continue
        claim_id = row.get('claim_id')
        if not isinstance(claim_id, str) or not claim_id:
            continue
        previous = previous_by_id.get(claim_id) or {}
        source_claim_id = (
            row.get('source_claim_id') or previous.get('source_claim_id')
            or previous.get('claim_id'))
        expected_identity = (
            row.get('source_agent') or previous.get('source_agent'),
            row.get('source_output_id') or previous.get('source_output_id'),
            row.get('source_revision') if row.get('source_revision') is not None
            else previous.get('source_revision'),
            source_claim_id,
        )

        def same_source_generation(claim):
            return _citation_source_generation_matches(claim, expected_identity)

        matches = [
            claim for claim in current_claims
            if (claim.get('claim_id') == claim_id
                or (source_claim_id is not None
                    and claim.get('source_claim_id') == source_claim_id))
            and same_source_generation(claim)
        ]
        expected_hash = row.get('claim_sha256')
        expected_hash_valid = (
            isinstance(expected_hash, str) and re.fullmatch(r'[0-9a-f]{64}', expected_hash))
        normalized_hash = row.get('claim_normalized_sha256')
        if not (isinstance(normalized_hash, str)
                and re.fullmatch(r'[0-9a-f]{64}', normalized_hash)):
            normalized_hash = None
        row_text = row.get('claim')
        if (normalized_hash is None and isinstance(row_text, str)
                and (not expected_hash_valid
                     or hashlib.sha256(row_text.encode()).hexdigest() == expected_hash)):
            normalized_hash = hashlib.sha256(row_text.strip().encode()).hexdigest()
        previous_text = previous.get('claim')

        def rejected_text(claim):
            text = claim.get('claim')
            if not isinstance(text, str):
                return False
            if isinstance(previous_text, str):
                return text.strip() == previous_text.strip()
            raw_hash = hashlib.sha256(text.encode()).hexdigest()
            stripped_hash = hashlib.sha256(text.strip().encode()).hexdigest()
            if expected_hash_valid and raw_hash == expected_hash:
                return True
            if normalized_hash and stripped_hash == normalized_hash:
                return True
            if not expected_hash_valid and not normalized_hash:
                return text.strip() == (row_text or '').strip()
            return False

        action = row.get('revision_action')
        if action == 'replace':
            feedback_hash_invalid = (
                isinstance(row_text, str) and not row_text.endswith(_AUDIT_TRUNCATION_SUFFIX)
                and _claim_revision_has_full_hash(row)
                and not _claim_revision_hash_matches(row, row_text))
            unverifiable_projection = (
                isinstance(row_text, str) and row_text.endswith(_AUDIT_TRUNCATION_SUFFIX)
                and not isinstance(previous_text, str))
            if (feedback_hash_invalid or unverifiable_projection
                    or isinstance(previous_text, str) and _claim_revision_has_full_hash(row)
                    and not _claim_revision_hash_matches(row, previous_text)):
                unapplied.append(claim_id)
                continue
            replacement = row.get('revision_claim')
            replacement_matches = [
                claim for claim in matches
                if isinstance(replacement, str) and claim.get('claim') == replacement
            ]
            if (not isinstance(replacement, str) or not replacement.strip()
                    or len(replacement_matches) != 1
                    or any(rejected_text(claim) for claim in matches)):
                unapplied.append(claim_id)
            continue
        if action == 'withdraw':
            if matches:
                unapplied.append(claim_id)
            continue
        if action is not None:
            unapplied.append(claim_id)
            continue
        if any(rejected_text(claim) for claim in matches):
            unapplied.append(claim_id)
    return unapplied


def _next_audit_recovery(audit):
    if not isinstance(audit, dict):
        return {'status': 'not_required', 'attempt': 0,
                'reason': 'invalid_audit_state'}
    coverage = audit.get('audit_coverage')
    if not isinstance(coverage, dict):
        coverage = {}
    claim_ids = coverage.get('retryable_claim_ids') or []
    recovery_attempt = coverage.get('recovery_attempt', 0)
    if (not isinstance(claim_ids, list)
            or any(not isinstance(claim_id, str) or not claim_id for claim_id in claim_ids)
            or len(set(claim_ids)) != len(claim_ids)
            or type(recovery_attempt) is not int or recovery_attempt < 0):
        return {'status': 'not_required', 'attempt': 0,
                'reason': 'invalid_recovery_state'}
    if audit.get('audit_execution_status') != 'incomplete':
        return {'status': 'not_required', 'attempt': 0}
    execution_error = audit.get('audit_execution_error')
    if isinstance(execution_error, dict) and execution_error.get('component') == 'holistic_audit':
        # The claim-ID recovery channel only re-audits claims. A holistic
        # transport failure needs the full holistic retry that this channel
        # cannot provide; keep it out of the claim channel instead of
        # silently re-running claims for a failed holistic component.
        return {'status': 'not_required', 'attempt': 0,
                'reason': 'holistic_transport_failure_outside_claim_recovery'}
    if not claim_ids:
        return {'status': 'not_required', 'attempt': 0}
    if not isinstance(execution_error, dict) or execution_error.get('kind') != 'retryable_transport':
        return {'status': 'not_required', 'attempt': 0,
                'reason': 'not_a_valid_transport_recovery'}
    if recovery_attempt >= 1:
        return {'status': 'exhausted', 'attempt': 1, 'claim_ids': claim_ids}
    return {
        'status': 'pending', 'attempt': 0,
        'audited_report_sha256': audit.get('audited_report_sha256'),
        'claim_ids': claim_ids,
    }


def node_gate_1(state: MDTState):
    """Phase 3 Gate 1: evidence audit quality gate.

    Gate 1 separately requires external evidence replay, patient-record
    attribution and direct semantic support at the existing 0.85 threshold.
    Holistic clinical findings and safety violations remain independent vetoes.
    """
    audit_result = state.get("audit_result") or {}
    if not isinstance(audit_result, dict):
        audit_result = {}
    if "evidence_grounding_rate" not in audit_result and "egr_score" not in audit_result:
        # This value was computed by Python in node_evidence_audit (possibly
        # recomputed from findings), not reported by the auditor. Mark it so
        # egr_basis does not claim auditor provenance for a Python-injected
        # metric.
        audit_result = {**audit_result, "egr_score": state.get("egr_score"),
                        "_egr_injected_from_state": True}

    metrics = _audit_quality_metrics(audit_result)
    egr = metrics["egr"]
    support = metrics["support_consistency_rate"]
    patient_traceability = metrics.get("patient_fact_traceability_rate")
    passed = metrics["passed"]
    soft_warnings = _audit_soft_revision_warnings(audit_result, metrics)
    soft_warnings.extend(_final_report_applicability_warnings(state))
    try:
        report_dict = json.loads(state.get("final_report", "") or "{}")
        if isinstance(report_dict, dict):
            soft_warnings.extend(_high_risk_support_boundary_warnings(report_dict))
    except (json.JSONDecodeError, TypeError):
        pass
    if state.get("inline_citation_audit_passed") is False:
        inline_status = state.get("inline_citation_audit_status") or "unknown"
        inline_errors = state.get("inline_citation_audit_errors") or []
        soft_warnings.append(
            f"inline_citation_audit_status={inline_status}; "
            f"semantic auditor reviewed report despite unresolved citation-format issue; "
            f"errors={json.dumps(inline_errors[:5], ensure_ascii=False)}"
        )
    soft_warnings = soft_warnings[:8]
    reasons: list[str] = []
    if not metrics["egr_passed"]:
        reasons.append("EGR unavailable (audit incomplete)" if egr is None else f"EGR<{EGR_THRESHOLD:.2f}")
    if metrics.get("patient_fact_traceability_passed") is False:
        patient_traceability = metrics.get("patient_fact_traceability_rate")
        reasons.append(
            "patient-fact traceability unavailable (audit incomplete)"
            if patient_traceability is None
            else f"patient-fact traceability<{EGR_THRESHOLD:.2f}")
    if not metrics["support_passed"]:
        reasons.append("SCR unavailable (audit incomplete)" if support is None else f"SCR<{EGR_THRESHOLD:.2f}")
    if metrics.get("detected_violations_shape_valid") is False:
        reasons.append("invalid detected_violations shape")
    if metrics.get("audit_execution_passed") is False:
        reasons.append(f"audit execution status={metrics.get('audit_execution_status')}")
    elif not metrics["auditor_passed"]:
        reasons.append("auditor pass_threshold=false")
    reason_text = f" ({'; '.join(reasons)})" if reasons else ""

    print(
        f"🔒 [Gate 1] EGR = {egr if egr is not None else 'N/A'}, "
        f"patient-fact traceability = {patient_traceability if patient_traceability is not None else 'N/A'}, "
        f"SCR = {support if support is not None else 'N/A'} → "
        f"{'PASS' if passed else 'FAIL'}{reason_text}"
    )
    if passed and soft_warnings:
        print(f"  ⚠️ [Gate 1 Soft Audit] {len(soft_warnings)} weak-support warning(s) for Orchestrator revision.")
    msg = SystemMessage(content=(
        f"[Gate 1 - Audit Marker] EGR={egr if egr is not None else 'N/A'}, "
        f"patient-fact traceability={patient_traceability if patient_traceability is not None else 'N/A'}, "
        f"SCR={support if support is not None else 'N/A'} "
        f"{'✅ PASS' if passed else '❌ FAIL'}{reason_text}"
        + (f"; soft_warnings={json.dumps(soft_warnings, ensure_ascii=False)}" if soft_warnings else "")
    ))
    return {
        "gate_1_passed": passed,
        "gate_1_metrics": metrics,
        "gate_1_soft_warnings": soft_warnings,
        "messages": [msg],
    }


def node_gate_2(state: MDTState):
    """Phase 3 Gate 2: 9-module structure completeness check.

    Verifies the final_report JSON contains all required top-level sections.
    """
    final_report = state.get("final_report", "")
    required_keys = {
        "patient_summary",
        "imaging_assessment",
        "primary_tumor_assessment",
        "molecular_profile",
        "surgical_assessment",
        "radiation_plan",
        "systemic_therapy_recommendation",
        "mdt_consensus",
        "follow_up_protocol",
        "overall_confidence",
        "treatment_options",
    }
    passed = False
    missing: list = []
    try:
        report_dict = json.loads(final_report)
        missing = [k for k in required_keys if not report_dict.get(k)]
        if isinstance(report_dict.get("treatment_options"), list) and len(report_dict.get("treatment_options", [])) < 2:
            missing.append("treatment_options>=2")
        passed = len(missing) == 0
    except (json.JSONDecodeError, TypeError):
        missing = list(required_keys)

    print(f"🔒 [Gate 2] Structure {'PASS' if passed else f'FAIL — missing: {missing}'}")
    msg = SystemMessage(content=(
        f"[Gate 2 - Structure] {'✅ PASS' if passed else f'❌ FAIL — missing sections: {missing}'}"
    ))
    return {"gate_2_passed": passed, "messages": [msg]}


def node_gate_3(state: MDTState):
    """Phase 3 Gate 3: 15 safety invariants (6 Critical = one-veto).

    Always runs core/safety_invariants.py::run_safety_check(), then merges
    independently authored semantic violations, retaining strongest severity.
    Critical violations block submission.
    """
    from core.safety_invariants import run_safety_check

    final_report = state.get("final_report", "")
    sa_outputs_list = _latest_sa_outputs(state.get("sa_outputs", []))
    sa_outputs_dict = {
        e["agent"]: e["output"] for e in sa_outputs_list
        if isinstance(e, dict) and "agent" in e and _valid_clinical_output(e)
    }

    # Retrieve auditor's structured output from graph state
    audit_result = state.get("audit_result") or {}
    detected_violations = audit_result.get("detected_violations")
    # Check the same structured action scope used by the independent final
    # artifact audit. Full-report history must not become a proposed regimen.
    # Reports without typed actions retain the conservative full-text fallback.
    report_for_rules = final_report
    safety_action_scope = 'unavailable_no_typed_actions_conservative_full_report_fallback'
    try:
        report_dict = json.loads(final_report)
        actions = report_dict.get('proposed_actions') or []
        scoped_actions = [a for a in actions if a.get('intent') in {'proposed', 'conditional'}]
        if scoped_actions:
            report_for_rules = json.dumps(scoped_actions, ensure_ascii=False)
            safety_action_scope = 'typed_proposed_and_conditional_actions'
    except (ValueError, TypeError):
        pass
    rule_result = run_safety_check(report_for_rules, sa_outputs_dict)
    rule_result['action_scope'] = safety_action_scope

    print("🔒 [Gate 3] Running 15 safety invariants...")

    if not _detected_violations_shape_valid(detected_violations):
        contract_violation = {
            'rule_id': 'AUDIT_CONTRACT_DETECTED_VIOLATIONS_SHAPE',
            'severity': 'critical',
            'description': (
                'Evidence audit returned detected_violations as '
                f'{type(detected_violations).__name__}, not a list or null.'),
            'remediation': 'Repeat the audit with the required structured output contract.',
        }
        critical = [contract_violation, *(rule_result.get('critical_violations') or [])]
        major = list(rule_result.get('major_violations') or [])
        minor = list(rule_result.get('minor_violations') or [])
        result = {
            **rule_result,
            'passed': False,
            'critical_violations': critical,
            'major_violations': major,
            'minor_violations': minor,
            'total_violations': len(critical) + len(major) + len(minor),
            'summary': '🚨 CRITICAL: malformed semantic safety audit — SUBMISSION BLOCKED',
            'semantic_audit_status': 'invalid_detected_violations_shape',
            'action_scope': safety_action_scope,
        }
    elif isinstance(detected_violations, list):
        print(f"  Consuming semantic safety audit output from evidence-auditor ({len(detected_violations)} violation(s) detected)...")
        # Standardize violation dictionaries (in case they are Pydantic models)
        violations = []
        for v in detected_violations:
            if hasattr(v, "model_dump"):
                violations.append(v.model_dump())
            elif isinstance(v, dict):
                violations.append(v)
            else:
                violations.append(dict(v))

        # Semantic findings supplement rather than replace deterministic rules.
        # Retain the strongest severity for each rule when both identify it.
        severity_rank = {"critical": 0, "major": 1, "minor": 2}
        merged = {}
        deterministic = [*rule_result.get("critical_violations", []),
                         *rule_result.get("major_violations", []), *rule_result.get("minor_violations", [])]
        for v in [*violations, *deterministic]:
            key = v.get("rule_id") or json.dumps(v, sort_keys=True, ensure_ascii=False)
            prior = merged.get(key)
            if prior is None or severity_rank.get(v.get("severity"), 3) < severity_rank.get(prior.get("severity"), 3):
                merged[key] = v
        violations = list(merged.values())

        critical = [v for v in violations if v.get("severity") == "critical"]
        major = [v for v in violations if v.get("severity") == "major"]
        minor = [v for v in violations if v.get("severity") == "minor"]

        passed = len(critical) == 0

        summary_parts = []
        if critical:
            summary_parts.append(f"🚨 CRITICAL: {len(critical)} violation(s) — SUBMISSION BLOCKED")
        if major:
            summary_parts.append(f"⚠️  MAJOR: {len(major)} violation(s) — Requires clinician review")
        if minor:
            summary_parts.append(f"ℹ️  MINOR: {len(minor)} warning(s) — Recommended to address")
        if not summary_parts:
            summary_parts = ["✅ All safety invariants passed."]

        result = {
            "passed": passed,
            "critical_violations": critical,
            "major_violations": major,
            "minor_violations": minor,
            "total_violations": len(violations),
            "summary": " | ".join(summary_parts),
        }
        result['action_scope'] = safety_action_scope
        result['semantic_audit_status'] = audit_result.get('audit_execution_status', 'unavailable')
    else:
        print("  detected_violations not found in audit_result. Falling back to rule-based run_safety_check...")
        result = rule_result

    critical = result.get("critical_violations", [])
    passed = result.get("passed", len(critical) == 0)
    safety_json = json.dumps(result, indent=2, ensure_ascii=False)

    status = "✅ PASS" if passed else f"❌ SUBMISSION BLOCKED — {len(critical)} critical violation(s)"
    msg = SystemMessage(content=f"[Gate 3 - Safety Invariants] {status}: {result.get('summary', '')}")
    return {
        "gate_3_passed": passed,
        "gate_3_critical_violations": [v.get("rule_id", "") for v in critical],
        "safety_audit_json": safety_json,
        "messages": [msg],
    }



# ============================================================
# Edges (Routing) — all deterministic Python
# ============================================================

def _run_context_fields(state):
    fields = {}
    if state.get("run_contract_context"):
        fields["run_contract_context"] = state["run_contract_context"]
    if "evidence_receipts" in state:
        fields["evidence_receipts"] = state.get("evidence_receipts", [])
    return fields


def dispatch_stage_1(state: MDTState) -> List[Send]:
    return [
        Send("call_specialist_stage_1", {"agent_name": a, "patient_input": state["patient_input"], **_run_context_fields(state)})
        for a in state.get("stage_1_agents", [])
    ]


def dispatch_stage_2(state: MDTState) -> Union[List[Send], str]:
    stage_2_agents = state.get("stage_2_agents", [])
    if not stage_2_agents:
        return "aggregate_stage_2"

    # Compile Stage 1 outputs to break context isolation
    sa_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    stage_1_summary = ""
    if sa_outputs:
        summary_parts = []
        for record in sa_outputs:
            agent = record.get("agent")
            output = record.get("output") or {}
            accepted = _valid_clinical_output(record)
            if not agent:
                continue
            if accepted:
                # Only a validated Stage 1 assessment can become another SA's
                # clinical input. A later completion gate cannot undo contamination
                # of a fresh Stage 2 output by a rejected schema-shaped payload.
                if (state.get("run_contract_context") or {}).get("pharmacy_review_v1"):
                    output = project_stage1_output_for_downstream(output)
                summary_parts.append(
                    f"--- Stage 1 Diagnostic Assessment from [{agent}] ---\n"
                    f"{json.dumps(output, ensure_ascii=False, indent=2)}"
                )
            else:
                error_type = _clinical_output_unavailability(record).get(
                    "error_type", "unavailable_structured_output")
                summary_parts.append(
                    f"--- Stage 1 execution unavailable from [{agent}] ---\n"
                    "No validated structured assessment is available. Do not infer or "
                    f"reconstruct its clinical findings. Error type: {error_type}."
                )
        if summary_parts:
            stage_1_summary = "\n\n" + "\n\n".join(summary_parts)
            if (state.get("run_contract_context") or {}).get("pharmacy_review_v1"):
                stage_1_summary += (
                    "\n\nLong source_core_summary values above are previews, not complete passages. "
                    "Execute each source_core_summary_projection.read_request before relying on "
                    "omitted text; it preserves the original source window."
                )

    return [
        Send("call_specialist_stage_2", {
            "agent_name": a,
            "patient_input": state["patient_input"],
            "clinical_context": stage_1_summary,
            **_run_context_fields(state),
        })
        for a in stage_2_agents
    ]


def _gate_failure_summary(state: MDTState) -> str:
    """Compact, deterministic gate-rule context for a specialist repair request.

    Deterministic Python only: which gate failed, the exact thresholds, and the
    veto reasons, so the SA knows which rule its repair must satisfy without
    Python writing any clinical instruction of its own.
    """
    parts: list[str] = []
    metrics = state.get("gate_1_metrics")
    if state.get("gate_1_passed") is False or isinstance(metrics, dict):
        if state.get("gate_1_passed") is False:
            reasons = []
            if isinstance(metrics, dict):
                if metrics.get("egr_passed") is False:
                    egr = metrics.get("egr")
                    reasons.append(
                        f"EGR={egr if egr is not None else 'N/A'} < {EGR_THRESHOLD:.2f} (evidence grounding rate too low; cite executable/read evidence for more claims)")
                if metrics.get("patient_fact_traceability_passed") is False:
                    patient_traceability = metrics.get("patient_fact_traceability_rate")
                    reasons.append(
                        f"patient-fact traceability={patient_traceability if patient_traceability is not None else 'N/A'} < {EGR_THRESHOLD:.2f} "
                        "(patient observations need an exact, informative patient-record excerpt)")
                if metrics.get("support_passed") is False:
                    scr = metrics.get("support_consistency_rate")
                    reasons.append(
                        f"SCR={scr if scr is not None else 'N/A'} < {EGR_THRESHOLD:.2f} (citations must actually support the claims)")
                if metrics.get("auditor_passed") is False:
                    reasons.append("auditor pass_threshold=false (independent clinical auditor veto)")
                if metrics.get("has_detected_violations"):
                    reasons.append("detected safety violations present")
            parts.append("Gate 1 (evidence audit) FAILED" + (f": {'; '.join(reasons)}" if reasons else ""))
        elif isinstance(metrics, dict):
            egr = metrics.get("egr")
            if egr is None:
                # An incomplete audit leaves egr=None; never tell the SA the
                # evidence gate "passed" when it was never interpretable.
                parts.append(
                    "Gate 1 (evidence audit) metrics unavailable for this draft "
                    "(audit incomplete or not yet run; EGR/SCR not computed)")
            else:
                parts.append(
                    f"Gate 1 (evidence audit) passed: EGR={egr}, "
                    f"SCR={metrics.get('support_consistency_rate')}")
    if state.get("gate_2_passed") is False:
        parts.append("Gate 2 (report structure) FAILED: required top-level report sections missing")
    if state.get("gate_3_passed") is False:
        parts.append("Gate 3 (safety invariants) FAILED: see gate_3_critical_violations")
    if not parts:
        return "gates not yet evaluated for this draft"
    return "; ".join(parts)


def dispatch_sa_revisions(state: MDTState) -> Union[List[Send], str]:
    requests = _live_revision_requests(state, [
        r for r in (state.get("sa_revision_requests") or [])
        if isinstance(r, dict) and r.get("agent")
    ])
    awaiting_output_ids = {
        task.get("checked_output_id")
        for task in open_tasks(state.get("sa_revision_tasks"))
        if task.get("status") == "awaiting_clinical_review"
        and isinstance(task.get("checked_output_id"), str)
    }
    current_output_ids = {
        row.get("output_id") for row in _latest_sa_outputs(state.get("sa_outputs", []))
    }
    if awaiting_output_ids & current_output_ids:
        # The routed request may have been copied through preflight after this
        # exact Output was submitted. Review it; do not buy another generation.
        print("🔎 [SA Revision] Awaiting exact-generation clinical review; "
              "routing to independent review instead of another generation.")
        return "node_submitted_revision_review"
    if _stable_pharmacy_revision_exhausted(state):
        requests = [request for request in requests
                    if request["agent"] != PHARMACY_AGENT]
    pharmacy_tasks = open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT)
    pharmacy_prior = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                           if row.get("agent") == PHARMACY_AGENT), None)
    local_available = (not _stable_pharmacy_execution(state) and any(
        eligible_pharmacy_patch_task(task, pharmacy_prior) for task in pharmacy_tasks))
    rejected_upstream = _has_rejected_upstream_revision(state)
    pharmacy_only = bool(requests) and all(
        request["agent"] == PHARMACY_AGENT for request in requests)
    upstream_requested = any(request["agent"] != PHARMACY_AGENT for request in requests)
    if (not upstream_requested and local_available
            and (not requests or (rejected_upstream and pharmacy_only)
                 or (not _resumable_sa_revision_requests(state)
                     and not _sa_revision_budget_allows(state)))):
        return "node_local_pharmacy_evidence_patch"
    if rejected_upstream and pharmacy_only:
        print("🛑 [SA Revision] Pharmacy cannot regenerate against a rejected upstream Output.")
        return END
    authorized = _sa_revision_dispatch_allows({**state, "sa_revision_requests": requests})
    if not authorized:
        print("🛑 [SA Revision] No prepared revision authorization remains; no new generation.")
        return END
    if not requests:
        print("🛑 [SA Revision] No authorized clinical revision remains; local-only paths do not regenerate.")
        return END
    grouped = {}
    for request in requests:
        agent = request["agent"]
        grouped.setdefault(agent, []).append(deepcopy(request))
    requests = list(grouped.values())
    if any(owner_requests[0]["agent"] != PHARMACY_AGENT for owner_requests in requests):
        # Pharmacy hashes every upstream generation. Keep its request in the
        # authorized dispatch marker and resume it after these source revisions
        # join, rather than buying a generation against soon-stale context.
        requests = [owner_requests for owner_requests in requests
                    if owner_requests[0]["agent"] != PHARMACY_AGENT]

    # Build cross-SA context that the SA being revised did NOT see in its own
    # prior thread: every OTHER SA's latest structured output. The SA's own
    # prior output and tool history are recovered via stable-thread checkpoint
    # resume in call_specialist — do NOT re-inject them here.
    latest_outputs = _latest_sa_outputs(state.get("sa_outputs", []))
    outputs_by_agent: Dict[str, Dict[str, Any]] = {}
    for record in latest_outputs:
        a = record.get("agent")
        o = record.get("output") or {}
        if a and o and (_valid_clinical_output(record) or a == PHARMACY_AGENT):
            outputs_by_agent[a] = o

    sends: list[Send] = []
    for owner_requests in requests:
        agent = owner_requests[0]["agent"]
        severities = sorted({r.get("severity", "hard") for r in owner_requests})
        # prepare_tasks already puts every request into the canonical ledger.
        # Keep its identities/checks authoritative, without repeating merged
        # request strings or silently reducing severities to the first item.
        owner_state = {
            **state, "sa_revision_requests": owner_requests,
            # A partial ledger may not contain a newly requested task. Complete
            # it deterministically before building the single canonical prompt.
            "sa_revision_tasks": {
                key: task for key, task in live_task_ledger(state.get("sa_revision_tasks")).items()
                if task.get("owner") == agent
            },
        }
        tasks = open_tasks(prepare_tasks(owner_state, latest_outputs), agent)
        if all(schema_repair_task_identity(request)
               for request in owner_requests):
            tasks = [task for task in tasks if schema_repair_task_identity(task)]
        reason = ""
        instruction = revision_task_instructions(tasks)

        # Pharmacy already receives its task-scoped source projection in
        # clinical_context. A second general projection only buries its tasks.
        revision_context = (
            "" if agent == PHARMACY_AGENT
            else revision_source_context(latest_outputs, agent)
        )

        pharmacy_fields = {}
        submission_rule = ""
        if agent == PHARMACY_AGENT:
            submission_rule = _pharmacy_submission_rule(
                state, outputs_by_agent.get(agent, {}), tasks)
            pharmacy_context = pharmacy_source_context(
                latest_outputs, state.get("patient_input", ""),
                tasks=tasks, receipts=state.get("evidence_receipts", []))
            pharmacy_fields = {"review_context_sha256": pharmacy_context["source_context_sha256"],
                               "review_option_ids": pharmacy_context["source_option_ids"],
                               **_pharmacy_execution_review_fields(latest_outputs),
                               "clinical_context": pharmacy_source_context_json(pharmacy_context)}

        sends.append(Send("call_specialist_revision", {
            "agent_name": agent,
            "patient_input": state["patient_input"],
            "is_revision": True,
            "revision_reason": (
                (f"{reason}\n" if reason else "")
                + f"Severities: {', '.join(severities)}\n"
                + f"Gate context: {_gate_failure_summary(state)}\n"
                + (submission_rule + "\n" if submission_rule else "")
                + f"Revision direction: {instruction}"
            ),
            "revision_context": revision_context,
            "revision_tasks": tasks,
            "prior_output": outputs_by_agent.get(agent, {}),
            "source_revision": 1 + max((r.get("source_revision", 0) for r in latest_outputs if r.get("agent") == agent), default=0),
            **_run_context_fields(state),
            **pharmacy_fields,
        }))
    return sends


def route_after_phase_1_5(state: MDTState) -> str:
    if state.get("conflicts_detected", 0) > 0:
        return "node_debate"
    return "node_orchestrator_review"


def _has_local_pharmacy_repair(state):
    if _stable_pharmacy_execution(state):
        return False
    prior = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                  if row.get("agent") == PHARMACY_AGENT), None)
    return any(eligible_pharmacy_patch_task(task, prior)
               for task in open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT))


def _can_redelegate_sa(state: MDTState) -> bool:
    return bool(state.get("sa_revision_requests")) and (
        _sa_revision_budget_allows(state) or _bounded_schema_recovery_allows(state)
        or _has_local_pharmacy_repair(state))


def _sa_revision_usage(state: MDTState) -> Dict[str, int]:
    count = state.get("sa_revision_count", 0) or 0
    preflight = state.get("sa_preflight_revision_count", 0) or 0
    extra = int((state.get("pharmacy_execution_recovery") or {}).get("extra_revision_budget", 0))
    base_value = state.get("sa_base_revision_count")
    base = (min(SA_REVISION_BUDGET + extra, max(0, count - preflight))
            if base_value is None else int(base_value))
    reviewed_value = state.get("sa_reviewed_revision_count")
    reviewed = (max(0, count - preflight - base)
                if reviewed_value is None else int(reviewed_value))
    return {"base": base, "reviewed": reviewed}


def _is_reviewed_task(task: Dict[str, Any]) -> bool:
    return (task.get("status") == "unresolved"
            and isinstance(task.get("clinical_review"), dict)
            and task["clinical_review"].get("status") == "unresolved")


def _reviewed_request_matches(state: MDTState, request: Dict[str, Any]) -> bool:
    owner = request.get("agent")
    finding_id = request.get("finding_id")
    tasks = [task for task in (state.get("sa_revision_tasks") or {}).values()
             if isinstance(task, dict) and task.get("owner") == owner and _is_reviewed_task(task)]
    if finding_id == "pharmacy_current_findings":
        return bool(tasks)
    if finding_id is None:
        return len(tasks) == 1
    return any(task.get("finding_id") == finding_id for task in tasks)


def _authorized_sa_revision_requests(state: MDTState) -> tuple[list[Dict[str, Any]], set[str]]:
    requests = _live_revision_requests(state, [
        request for request in state.get("sa_revision_requests") or []
        if isinstance(request, dict) and request.get("agent")
    ])
    usage = _sa_revision_usage(state)
    extra = int((state.get("pharmacy_execution_recovery") or {}).get("extra_revision_budget", 0))
    base_open = usage["base"] < SA_REVISION_BUDGET + extra
    reviewed_open = usage["reviewed"] < SA_REVIEWED_REVISION_BUDGET
    preflight_open = ((state.get("sa_preflight_revision_count", 0) or 0)
                      < SA_PREFLIGHT_REVISION_BUDGET)
    authorized = []
    categories = set()
    pharmacy_exhausted = _stable_pharmacy_revision_exhausted(state)
    if pharmacy_exhausted:
        return [], set()
    for request in requests:
        if request.get("severity") == "orchestrator_review":
            if preflight_open:
                authorized.append(request)
                categories.add("preflight")
        elif base_open or (
                request.get("agent") == PHARMACY_AGENT
                and _stable_pharmacy_execution(state)
                and not any(row.get("agent") != PHARMACY_AGENT for row in requests)):
            authorized.append(request)
            categories.add("base")
        elif reviewed_open and _reviewed_request_matches(state, request):
            authorized.append(request)
            categories.add("reviewed")
    return authorized, categories


def _sa_revision_budget_allows(state: MDTState) -> bool:
    """Authorize current requests against independent base/reviewed/preflight budgets."""
    if _stable_pharmacy_revision_exhausted(state):
        return False
    if state.get("sa_revision_requests"):
        authorized, _ = _authorized_sa_revision_requests(state)
        return bool(authorized)
    usage = _sa_revision_usage(state)
    extra = int((state.get("pharmacy_execution_recovery") or {}).get("extra_revision_budget", 0))
    return (usage["base"] < SA_REVISION_BUDGET + extra
            or (usage["reviewed"] < SA_REVIEWED_REVISION_BUDGET and any(
                _is_reviewed_task(task) for task in (state.get("sa_revision_tasks") or {}).values()
                if isinstance(task, dict))))


def _source_repair_budget_allows(state: MDTState) -> bool:
    if not state.get("sa_revision_requests"):
        return _sa_revision_budget_allows(state)
    requests = _source_repair_requests(state)
    return bool(requests) and _sa_revision_budget_allows({
        **state, "sa_revision_requests": requests,
    })


def _sa_revision_requests_digest(
        requests: list[Dict[str, Any]],
        target_source_revisions: Dict[str, int] | None = None,
) -> str:
    authorized = requests if target_source_revisions is None else {
        "requests": requests,
        "target_source_revisions": target_source_revisions,
    }
    payload = json.dumps(authorized, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _sa_revision_dispatch_allows(state: MDTState) -> bool:
    """Execute only the exact request batch authorized by the latest prepare node."""
    if _stable_pharmacy_revision_exhausted(state):
        return False
    marker = state.get("sa_revision_dispatch")
    if not isinstance(marker, dict):
        return _sa_revision_budget_allows(state)
    requests = [request for request in state.get("sa_revision_requests") or []
                if isinstance(request, dict) and request.get("agent")]
    usage = _sa_revision_usage(state)
    request_matches = marker.get("request_sha256") == _sa_revision_requests_digest(
        requests, marker.get("target_source_revisions"))
    return (marker.get("authorized") is True
            and marker.get("revision_count") == (state.get("sa_revision_count", 0) or 0)
            and marker.get("base_revision_count") == usage["base"]
            and marker.get("reviewed_revision_count") == usage["reviewed"]
            and marker.get("preflight_revision_count") == (state.get("sa_preflight_revision_count", 0) or 0)
            and request_matches)


def route_after_sa_completion(state: MDTState) -> Union[List[str], str]:
    if state.get("sa_completion_passed"):
        from core.revision_review import submitted_tasks
        context = state.get("run_contract_context") or {}
        if context.get("pharmacy_review_v1") or context.get("evidence_handoff_version"):
            if submitted_tasks(state):
                return "node_submitted_revision_review"
        if context.get("pharmacy_review_v1"):
            return "node_pharmacy_review"
        return "node_orchestrator_sa_preflight_review"
    if _can_redelegate_sa(state):
        print("🔄 [SA Completion FAIL] Routing to targeted SA revision.")
        return "node_prepare_sa_revisions"
    print("🧭 [SA Completion FAIL] Revision budget exhausted; routing to orchestrator failure arbitration.")
    return "node_orchestrator_failure_arbitration"


def route_after_orchestrator_sa_preflight_review(state: MDTState) -> Union[List[str], str]:
    tasks = open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT)
    prior = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                  if row.get("agent") == PHARMACY_AGENT), None)
    if (not _stable_pharmacy_execution(state)
            and not state.get("sa_revision_requests")
            and any(eligible_pharmacy_patch_task(task, prior) for task in tasks)
            and all(eligible_pharmacy_patch_task(task, prior) for task in tasks)):
        return "node_local_pharmacy_evidence_patch"
    if _can_redelegate_sa(state):
        print("🔄 [Orchestrator SA Preflight Review] Routing to targeted SA revision.")
        return "node_prepare_sa_revisions"
    if _stable_pharmacy_stop_required(state):
        return "node_orchestrator_failure_arbitration"
    if state.get("sa_revision_requests"):
        print("⚠️ [Orchestrator SA Preflight Review] SA revision budget exhausted; proceeding under orchestrator warning state.")
    decision = state.get("sa_preflight_decision") or state.get("sa_evidence_review_decision") or {}
    if decision.get("continue_pipeline") is False:
        print("⚠️ [Orchestrator SA Preflight Review] continue_pipeline=false recorded as warning; proceeding to avoid preflight shutdown.")
    return ["node_cross_validate", "node_conflict_calculate"]


def route_after_inline_citation_audit(state: MDTState) -> str:
    if state.get("inline_citation_audit_passed"):
        return "node_evidence_audit"
    if not state.get("final_report"):
        # Citation patches and fresh evidence audits need an actual new report.
        return "node_orchestrator_failure_arbitration"
    audit_status = state.get("inline_citation_audit_status")
    patch_requests = state.get("inline_citation_patch_requests") or []
    patch_count = state.get("inline_citation_patch_count", 0) or 0
    if patch_requests and patch_count < 2:
        print(
            f"🧩 [Inline Citation Audit FAIL] Applying deterministic citation patch "
            f"(patch_count={patch_count}, requests={len(patch_requests)})..."
        )
        return "node_inline_citation_patch"
    if audit_status == "fatal_structure_issue":
        revision_count = state.get("revision_count", 0) or 0
        if revision_count <= 2:
            print(
                f"🔄 [Inline Citation Audit FATAL] Routing back to node_orchestrator_review "
                f"(revision_count={revision_count})..."
            )
            return "node_orchestrator_review"
        print("🧭 [Inline Citation Audit FATAL] Revision budget exhausted; routing to arbitration.")
        return "node_orchestrator_failure_arbitration"

    print(
        "⚠️ [Inline Citation Audit FAIL] Non-fatal citation issue; continuing to evidence-auditor "
        "for semantic support review."
    )
    return "node_evidence_audit"


def route_after_submitted_revision_review(state: MDTState) -> str:
    from core.revision_review import submitted_review_is_current
    review = (state.get("audit_result") or {}).get("submitted_revision_review") or {}
    if review.get("status") == "complete" and _has_rejected_upstream_revision(state):
        if _source_repair_requests(state) and _sa_revision_budget_allows(state):
            return "node_prepare_quality_repair"
        return "node_orchestrator_failure_arbitration"
    if review.get("status") in {"complete", "not_required"} and _resumable_sa_revision_requests(state):
        return "node_prepare_sa_revisions"
    if submitted_review_is_current(state, allow_stable_pharmacy_blocked=True):
        context = state.get("run_contract_context") or {}
        if context.get("pharmacy_review_v1"):
            return "node_pharmacy_review"
        return "node_orchestrator_sa_preflight_review"
    if review.get("status") == "not_required":
        # No task was awaiting clinical review. A task that failed a mechanical
        # acceptance check (evaluate_tasks -> unresolved) is exactly such a
        # case: the reviewer has no verdict on it, but it still names concrete
        # mechanical failures the SA can act on. Route it back through the same
        # bounded repair/arbitration path instead of silently ending with
        # budget unspent.
        if _has_local_pharmacy_repair(state):
            return "node_prepare_quality_repair"
        if _source_repair_requests(state):
            if _sa_revision_budget_allows(state):
                return "node_prepare_quality_repair"
            return "node_orchestrator_failure_arbitration"
        return END
    if review.get("status") != "complete":
        recovery = state.get("submitted_revision_review_recovery") or {}
        if (recovery.get("status") == "retry_scheduled"
                and recovery.get("attempt") == state.get(
                    "submitted_revision_review_retry_count")
                and recovery.get("attempt") == 1):
            # One execution-only resume after the already bounded per-request
            # retries. No SA generation, clinical revision or arbitration
            # budget is consumed. Any schema/identity/conflict failure stops.
            return "node_submitted_revision_review"
        # Awaited/partial reviews cannot authorize another paid repair generation.
        return END
    # A complete negative clinical review is actionable source feedback. Reuse
    # the existing bounded repair/arbitration path instead of dropping it.
    if _has_local_pharmacy_repair(state):
        return "node_prepare_quality_repair"
    if _source_repair_requests(state):
        if _source_repair_requests(state) and _sa_revision_budget_allows(state):
            return "node_prepare_quality_repair"
        return "node_orchestrator_failure_arbitration"
    # Blocked/admitted limitations are not automatically retried or closed.
    return END


_SCR_WITHDRAWAL_DISCLOSURE_INSTRUCTION = CLAIM_WITHDRAWAL_DISCLOSURE_INSTRUCTION


def _with_scr_withdrawal_disclosure(instruction):
    if _SCR_WITHDRAWAL_DISCLOSURE_INSTRUCTION in instruction:
        return instruction
    return instruction.rstrip() + " " + _SCR_WITHDRAWAL_DISCLOSURE_INSTRUCTION


def _normalize_scr_revision_request(request):
    if (not isinstance(request, dict)
            or not str(request.get("finding_id") or "").startswith("scr_")
            or not isinstance(request.get("instruction"), str)
            or not request["instruction"].strip()):
        return request
    updated = deepcopy(request)
    updated["instruction"] = _with_scr_withdrawal_disclosure(request["instruction"])
    return updated


def _normalize_scr_revision_requests(requests):
    return [_normalize_scr_revision_request(request) for request in requests or []]


def _scr_repair_requests(state):
    """Deterministic D-direction: SCR-failing per-claim findings become SA repairs.

    Per-claim ``audit_findings`` are invisible to ``source_repair_requests``
    (they are not ClinicalAuditFinding rows), so a Gate 1 SCR failure had no
    deterministic repair path once the report revision budget was spent: the
    failing rows only reached the next synthesis prompt (soft, rc-budgeted)
    and the arbitration LLM, whose single stage override is consumed by the
    first failure (Case21 mdt_session_94830a79: 17 SCR-failing claims
    intersected zero of 30 resolved repair tasks while one persistent
    duration gap exhausted the clinical_source_repair stage budget).

    Only rows the source owner can actually repair are routed: semantic or
    support failures on a claim carried by the current report. A row that
    fails SCR purely on patient_applicability (support True, semantic
    'direct') is an honest contingency judgment — the auditor's own comments
    endorse it — and stays visible to arbitration instead of pressuring the
    SA to distort the applicability wording.
    """
    if not (state.get("run_contract_context") or {}).get("evidence_handoff_version"):
        return []
    audit = state.get("audit_result") or {}
    if not isinstance(audit, dict) or audit.get("audit_execution_status") != "complete":
        return []
    report_raw = state.get("final_report")
    if not report_raw:
        return []
    audited_sha = audit.get("audited_report_sha256")
    if not isinstance(audited_sha, str) or audited_sha != hashlib.sha256(
            report_raw.encode()).hexdigest():
        # The judgments describe a historical draft, not the current report.
        return []
    try:
        report_dict = json.loads(report_raw)
        citations = report_dict.get("claim_citations") or []
    except (ValueError, TypeError, AttributeError):
        return []
    if not isinstance(citations, list):
        return []
    existing = {(task.get("owner"), task.get("finding_id"))
                for task in open_tasks(state.get("sa_revision_tasks"))
                if isinstance(task, dict)}
    # Group per source claim AND owner: two report claims can share one source
    # claim (e.g. a split rewording), and the same source_claim_id string from
    # two different specialists must stay two separate tasks. Every failing
    # finding of the group contributes its auditor observation so none is
    # silently discarded.
    grouped = {}
    order = []
    for finding in _failing_audit_findings(audit, report_dict):
        if not isinstance(finding, dict):
            continue
        support = _coerce_finding_flag(
            finding.get("support_consistency"), _SUPPORT_CONSISTENCY_ALIASES)
        semantic = finding.get("semantic_support_status")
        claim_id = finding.get("claim_id")
        citation = next((c for c in citations
                         if isinstance(c, dict) and c.get("claim_id") == claim_id), None)
        if not citation:
            # The report already withdrew or never carried this claim.
            continue
        physical_failed = citation.get("verified") is not True
        if support is True and semantic == "direct" and not physical_failed:
            continue
        owner = citation.get("source_agent")
        if not isinstance(owner, str) or not owner.endswith("-specialist"):
            continue
        source_claim_id = citation.get("source_claim_id") or claim_id
        # Keyed by (owner, SA-side claim id) so a reworded report claim maps to
        # one stable task identity per owning agent across rewrites (attempts
        # accumulate instead of minting a fresh task per revision id).
        finding_id = "scr_" + str(source_claim_id)
        key = (owner, finding_id)
        if key in existing:
            continue
        if key not in grouped:
            grouped[key] = []
            order.append(key)
        grouped[key].append((claim_id, finding))
    requests = []
    for key in order:
        owner, finding_id = key
        findings = grouped[key]
        first_claim_id, first = findings[0]
        support = _coerce_finding_flag(
            first.get("support_consistency"), _SUPPORT_CONSISTENCY_ALIASES)
        first_citation = next(c for c in citations if c.get("claim_id") == first_claim_id)
        from skills.evidence_reliability.scripts.report import claim_evidence_domain
        patient_record_failure = claim_evidence_domain(first_citation) == "patient_record"
        if support is True and first.get("semantic_support_status") == "direct":
            failure_legs = ("patient-record attribution unverified" if patient_record_failure
                            else "physical traceability unverified")
        else:
            failure_legs = f"semantic support {first.get('semantic_support_status')}"
        observations = " ".join(
            f"[Report claim {cid}] "
            f"{_bounded_audit_text(f.get('audit_comments'), 900)} "
            f"Report wording: {_bounded_audit_text(f.get('claim'), 600)}"
            for cid, f in findings)
        if patient_record_failure:
            repair_instruction = (
                f"For patient observation {finding_id[4:]}, copy one clinically informative, "
                "continuous verbatim substring from the current patient_record into "
                "source_core_summary and keep claim_type=patient_observation. Set "
                "evidence_level=N/A for a valid direct patient-record observation. The excerpt "
                "must occur exactly once in the current patient_record after whitespace normalization. "
                "Do not attach an external evidence_handle or perform external retrieval for this record fact. "
                "Narrow the observation to the quoted record or withdraw it if no such excerpt exists."
            )
        else:
            repair_instruction = (
                f"Re-read the complete underlying source for claim {finding_id[4:]} "
                "(every window of the same section, not only the cited one), then re-emit "
                "the claim so every element is verbatim supported by the read evidence with "
                "its active evidence_handle, or withdraw the claim if the source does not "
                "support it. Do not broaden the population, endpoint or dose wording to "
                "force support; keep applicability limits explicit."
            )
        requests.append({
            "agent": owner,
            "finding_id": finding_id,
            "reason": (f"Gate 1 {'patient-record traceability' if patient_record_failure and support is True and first.get('semantic_support_status') == 'direct' else 'SCR'} "
                       f"failure on report claim {first_claim_id} ({failure_legs})"),
            "severity": "clinical_audit",
            "target_field": str(finding_id[4:]),
            "description": (
                "The patient observation lacks a valid patient-record attribution."
                if patient_record_failure and support is True
                and first.get("semantic_support_status") == "direct" else
                "The independent auditor judged the report's wording of this source claim "
                "as not fully supported by the cited evidence."),
            "instruction": _with_scr_withdrawal_disclosure(
                f"Per-claim auditor observations ({len(findings)} report claim(s)): "
                f"{observations} {repair_instruction}"
            ),
            "acceptance_checks": [
                {"kind": "bound_claims", "path": "", "claim_ids": [str(finding_id[4:])]}],
        })
    return requests


# Backward-compatible name for node-level schema recovery tests/callers.
_schema_repair_recovery_requests = schema_repair_recovery_requests


def _source_repair_requests(state):
    """Return actionable source defects, excluding admitted review states.
    Awaiting review and blocked limitations remain visible in report warnings.
    They are not silently marked resolved and cannot force repeated SA calls.
    """
    context = state.get("run_contract_context") or {}
    if not (context.get("pharmacy_review_v1") or context.get("evidence_handoff_version")):
        return []
    pharmacy_repair = _current_pharmacy_repair_request(state, pending_request=True)
    if pharmacy_repair:
        # A report-audit transport/contract failure does not erase independent
        # pharmacy execution observations. Repair that exact source first; an
        # awaiting submission must still go to clinical review, not regenerate.
        return [pharmacy_repair]
    if (state.get("run_contract_context") or {}).get("evidence_handoff_version"):
        audit = state.get("audit_result") or {}
        if state.get("final_report") and audit.get("audit_execution_status") != "complete":
            # Do not promote stale/partial report-audit findings into a clinical
            # repair. Only the independent pharmacy observations above bypass
            # this gate; other source findings require a complete current audit.
            return []
    try:
        citations = json.loads(state.get("final_report") or "{}").get("claim_citations", [])
    except (ValueError, TypeError):
        citations = []
    requests = source_repair_requests((state.get("audit_result") or {}).get("clinical_findings", []),
                                    citations, _latest_sa_outputs(state.get("sa_outputs", [])))
    # D-direction: SCR-failing per-claim judgments are deterministic repair
    # candidates too, not only LLM-visible feedback. They share the same
    # bounded budget and task ledger as every other source repair.
    requests.extend(_scr_repair_requests(state))
    # A clinical finding may be a persistent limitation rather than a new repair.
    # The auditor must explicitly resolve each task against the submitted Output;
    # the presence of a finding alone cannot recreate an already reviewed task.
    existing = {(task["owner"], task["finding_id"])
                for task in open_tasks(state.get("sa_revision_tasks"))}
    requests = [request for request in requests
                if (request["agent"], request["finding_id"]) not in existing]
    for task in open_tasks(state.get("sa_revision_tasks")):
        if task["status"] in {"pending", "unresolved"} and task["owner"].endswith("-specialist"):
            # Skip tasks already judged impossible-as-requested: a blocked
            # verdict is an admitted limitation, not an SA failure to repair.
            review = task.get("clinical_review") or {}
            if isinstance(review, dict) and review.get("status") == "blocked":
                continue
            instruction = task["required_action"]
            if str(task["finding_id"]).startswith("scr_"):
                instruction = _with_scr_withdrawal_disclosure(instruction)
            requests.append({"agent":task["owner"], "finding_id":task["finding_id"], "reason":task["description"],
                             "instruction":instruction, "target_field":task["target_field"],
                             "acceptance_checks":task["acceptance_checks"], "severity":"clinical_audit"})
    return requests


def node_prepare_quality_repair(state: MDTState):
    requests = _source_repair_requests(state)
    existing = {_sa_revision_request_task_key(request) for request in requests}
    requests.extend(request for request in _rejected_upstream_revision_requests(state)
                    if _sa_revision_request_task_key(request) not in existing)
    tasks = open_tasks(state.get("sa_revision_tasks"), PHARMACY_AGENT)
    prior = next((row for row in _latest_sa_outputs(state.get("sa_outputs", []))
                  if row.get("agent") == PHARMACY_AGENT), None)
    local = [task for task in tasks if eligible_pharmacy_patch_task(task, prior)]
    if prior is not None and local and not _stable_pharmacy_execution(state):
        # A locally repairable finding goes to the patch node. Other owners or
        # genuinely clinical findings retain the ordinary bounded revision path.
        if all(eligible_pharmacy_patch_task(task, prior) for task in tasks):
            return {
                "sa_revision_requests": [],
                "messages": [SystemMessage(content=(
                    "[Pharmacy Local Patch] Reviewed local evidence findings routed without whole-SA regeneration."))],
            }
        return {
            "sa_revision_requests": requests,
            "messages": [SystemMessage(content=(
                "[Clinical Audit] Repair source SA; local evidence patch remains available for eligible pharmacy findings."))],
        }
    return {"sa_revision_requests": requests,
            "messages": [SystemMessage(content="[Clinical Audit] Repair source SA before rewriting report.")]}


def _duration_handoff_requests(state):
    return [{"agent": "orchestrator", "finding_id": gap["finding_id"],
             "reason": f"Source duration/outcome claim {gap['claim_id']} needs active citation and exact endpoint/value handoff.",
             "instruction": gap["instruction"], "target_field": "treatment_options",
             "severity": "evidence_handoff"}
            for gap in state.get("duration_handoff_gaps") or []]


def route_after_gate_1(state: MDTState) -> str:
    audit = state.get("audit_result") or {}
    if (state.get("run_contract_context") or {}).get("evidence_handoff_version"):
        if audit.get("audit_execution_status") != "complete":
            # Pharmacy receipt/patient-fact findings have their own exact source
            # output and are independent of this report-audit execution failure.
            if _current_pharmacy_repair_request(state, pending_request=True):
                if _sa_revision_budget_allows(state):
                    print("🔧 [Gate 1] Audit incomplete, but exact pharmacy execution "
                          "findings require bounded source repair before report arbitration.")
                    return "node_prepare_quality_repair"
                return "node_orchestrator_failure_arbitration"
            # Retry only an exact, unconsumed transport recovery. Contract
            # failures and exhausted attempts remain execution-incomplete.
            report = state.get('final_report') or ''
            try:
                recoverable = _audit_recovery_request(
                    state, hashlib.sha256(report.encode()).hexdigest()) is not None
            except (ValueError, TypeError, KeyError, json.JSONDecodeError):
                recoverable = False
            if recoverable:
                return "node_evidence_audit"
            return "node_orchestrator_failure_arbitration"
    elif (audit.get("audit_execution_status") is not None
          and audit.get("audit_execution_status") != "complete"):
        return "node_orchestrator_failure_arbitration"
    handoff_requests = _duration_handoff_requests(state)
    if handoff_requests:
        if (state.get("revision_count", 0) or 0) <= 2:
            return "node_orchestrator_review"
        # Report budget exhausted: a persistent duration gap must not spend the
        # arbitration stage override while deterministic source repairs (SCR
        # per-claim findings included) still have SA revision budget left.
        # Case21 mdt_session_94830a79: one ph_06 gap exhausted the
        # clinical_source_repair stage budget while 17 SCR-failing claims
        # generated zero repair tasks.
        if _source_repair_budget_allows(state):
            return "node_prepare_quality_repair"
        return "node_orchestrator_failure_arbitration"
    if _source_repair_requests(state):
        if _source_repair_budget_allows(state):
            return "node_prepare_quality_repair"
        return "node_orchestrator_failure_arbitration"
    if (state.get("run_contract_context") or {}).get("pharmacy_review_v1"):
        report_defects = [r for r in (state.get("audit_result") or {}).get("clinical_findings", [])
                          if r.get("severity", "major") == "major" and r.get("owner") in {"orchestrator", "python"}]
        if report_defects:
            return "node_orchestrator_review" if (state.get("revision_count", 0) or 0) <= 2 else "node_orchestrator_failure_arbitration"
    if state.get("gate_1_passed"):
        if state.get("gate_1_soft_warnings"):
            revision_count = state.get("revision_count", 0) or 0
            if revision_count <= 2:
                print(
                    f"🔄 [Gate 1 SOFT] Routing back to node_orchestrator_review for weak-support review "
                    f"(revision_count={revision_count})..."
                )
                return "node_orchestrator_review"
            print("⚠️ [Gate 1 SOFT] Report revision budget exhausted; continuing with soft audit warnings.")
        return "node_gate_2"
    revision_count = state.get("revision_count", 0) or 0
    if revision_count <= 2:
        print(f"🔄 [Gate 1 FAIL] Routing back to node_orchestrator_review for revision (revision_count={revision_count})...")
        return "node_orchestrator_review"
    print("🧭 [Gate 1 FAIL] Report revision budget exhausted; routing to orchestrator failure arbitration.")
    return "node_orchestrator_failure_arbitration"


def route_after_gate_2(state: MDTState) -> str:
    if state.get("gate_2_passed"):
        return "node_gate_3"
    revision_count = state.get("revision_count", 0) or 0
    if revision_count <= 2:
        print(f"🔄 [Gate 2 FAIL] Routing back to node_orchestrator_review for revision (revision_count={revision_count})...")
        return "node_orchestrator_review"
    print("🧭 [Gate 2 FAIL] Report revision budget exhausted; routing to orchestrator failure arbitration.")
    return "node_orchestrator_failure_arbitration"


def route_after_gate_3(state: MDTState) -> str:
    if state.get("gate_3_passed"):
        return END
    revision_count = state.get("revision_count", 0) or 0
    if revision_count <= 2:
        print(f"🔄 [Gate 3 FAIL] Routing back to node_orchestrator_review for revision (revision_count={revision_count})...")
        return "node_orchestrator_review"
    print("🧭 [Gate 3 FAIL] Report revision budget exhausted; routing to orchestrator failure arbitration.")
    return "node_orchestrator_failure_arbitration"


def route_after_failure_arbitration(state: MDTState) -> Union[List[str], str]:
    decision = state.get("failure_arbitration_decision") or {}
    action = decision.get("action", "stop")
    if _unavailable_current_clinical_outputs(state):
        # Arbitration cannot admit or rewrite a report whose current clinical
        # source failed execution. Only the exact bounded source repair may run.
        if (action == "revise_sa" and state.get("sa_revision_requests")
                and (_sa_revision_budget_allows(state) or _bounded_schema_recovery_allows(state)
                     or _has_local_pharmacy_repair(state))):
            return "node_prepare_sa_revisions"
        return END
    if _stable_pharmacy_stop_required(state):
        return END
    stage = decision.get("failure_stage") or _infer_failure_stage(state)
    arbitration_count = _arbitration_stage_counts(state).get(stage, 0)
    execution = state.get('report_execution_receipt') or {}

    if (not state.get('final_report') or execution.get('status') != 'complete') \
            and not (action == "revise_sa" and state.get("sa_revision_requests")):
        # A source schema repair has no report execution to retry; route only
        # the exact formal defect through its bounded execution-only recovery.
        # Each incomplete request has at most one extra synthesis, including a
        # new failure after a successful recovery. Clinical budgets stay intact.
        if (not state.get('final_report')
                and execution.get('status') == 'incomplete'
                and stage == 'report_execution' and action == 'revise_report'
                and _report_execution_retry_authorized(state, execution)
                and _report_execution_retryable(execution)):
            return "node_orchestrator_review"
        return END
    if action in {"revise_report", "revise_sa"} and arbitration_count > FAILURE_ARBITRATION_OVERRIDE_BUDGET:
        return END
    if action == "revise_report":
        # A transport recovery authorization is consumed by its next execution
        # receipt; it cannot rewrite a report after that request succeeds.
        if stage != 'report_execution':
            return "node_orchestrator_review"
        return END
    if action == "revise_sa" and state.get("sa_revision_requests"):
        if (_sa_revision_budget_allows(state) or _bounded_schema_recovery_allows(state)
                or _has_local_pharmacy_repair(state)):
            return "node_prepare_sa_revisions"
        return END
    if action == "stop":
        return END
    if (action == "continue_with_warnings" and stage == "clinical_source_repair"
            and _source_repair_requests(state) and not _source_repair_budget_allows(state)):
        # A warning cannot close persistent source work; the next audit would
        # recreate the same stage and spend its final override before stopping.
        return END
    if (action == "continue_with_warnings"
            and (state.get("inline_citation_audit_status") == "fatal_structure_issue"
                 or state.get("citation_ref_postprocess_errors"))):
        return END

    if state.get("duration_handoff_gaps"):
        # Any admitted clinical rewrite must re-enter citation and evidence audit.
        return "node_orchestrator_review"

    if stage == "sa_completion":
        return ["node_cross_validate", "node_conflict_calculate"]
    if stage == "clinical_source_repair":
        # Admission does not silently discard open clinical source tasks.
        return "node_orchestrator_review"
    if stage == "inline_citation_audit":
        if (state.get("inline_citation_audit_status") == "fatal_structure_issue"
                or state.get("citation_ref_postprocess_errors")):
            return END
        return "node_evidence_audit"
    if stage == "gate_1":
        audit = state.get("audit_result") or {}
        if audit.get("detected_violations"):
            # Gate 1 treats every holistic safety violation as a veto. Warning
            # admission cannot reclassify that same judgment as a warning here.
            return END
        execution_complete = (
            (state.get("report_execution_receipt") or {}).get("status") == "complete")
        if (state.get("final_report") and execution_complete
                and audit.get("audit_execution_status") == "complete"
                and audit.get("audited_report_sha256") == hashlib.sha256(
                    (state.get("final_report") or "").encode()).hexdigest()):
            return "node_gate_2"
        if arbitration_count > 0:
            # Admission cannot clear an incomplete audit. Do not spend another
            # full audit cycle after the stage's only override is exhausted.
            return END
        # Before the override budget is spent, retry the same exact draft once.
        return "node_evidence_audit"
    if stage == "gate_2":
        return "node_gate_3"
    if stage == "gate_3":
        # Admission never clears the failed safety audit or unfinished evidence audit.
        return END
    return END


# ============================================================
# Graph Assembly
# ============================================================

def build_v9_mdt_graph(db_path: Optional[str] = None):
    """
    Build and compile the V9 MDT LangGraph.

    Args:
        db_path: Path to SQLite file for persistent checkpoints.
                 Defaults to MemorySaver (in-process, non-persistent).
                 Use 'workspace/traces/mdt_sessions.db' for production.
    """
    builder = StateGraph(MDTState)
    # Register every executing graph node with concurrency-local counters.
    # Aggregate joins remain zero-LLM nodes and are intentionally not timed.
    _install_observed_graph_nodes(builder)
    for name in ("aggregate_stage_1", "aggregate_stage_2", "aggregate_phase_1_5"):
        builder.add_node(name, lambda state: None)
    builder.add_node("aggregate_sa_revisions", aggregate_sa_revisions)

    # ── Edges ──────────────────────────────────────────────
    builder.add_edge(START, "node_triage")

    # Phase 1
    builder.add_conditional_edges("node_triage", dispatch_stage_1, ["call_specialist_stage_1"])
    builder.add_edge("call_specialist_stage_1", "aggregate_stage_1")
    builder.add_conditional_edges(
        "aggregate_stage_1", dispatch_stage_2,
        ["call_specialist_stage_2", "aggregate_stage_2"],
    )
    builder.add_edge("call_specialist_stage_2", "aggregate_stage_2")

    # Phase 1.5 fan-out (parallel)
    builder.add_edge("aggregate_stage_2", "node_sa_completion_gate")
    builder.add_conditional_edges(
        "node_sa_completion_gate",
        route_after_sa_completion,
        ["node_orchestrator_sa_preflight_review", "node_pharmacy_review", "node_prepare_sa_revisions", "node_orchestrator_failure_arbitration", "node_submitted_revision_review"],
    )
    builder.add_conditional_edges(
        "node_submitted_revision_review", route_after_submitted_revision_review,
        ["node_pharmacy_review", "node_orchestrator_sa_preflight_review",
         "node_prepare_quality_repair", "node_prepare_sa_revisions",
         "node_orchestrator_failure_arbitration", "node_submitted_revision_review", END],
    )
    builder.add_edge("node_pharmacy_review", "node_workflow_validation")
    builder.add_conditional_edges(
        "node_workflow_validation", route_after_workflow_validation,
        ["node_orchestrator_sa_preflight_review", "node_submitted_revision_review",
         "node_orchestrator_failure_arbitration"],
    )
    builder.add_edge("node_prepare_quality_repair", "node_prepare_sa_revisions")
    builder.add_conditional_edges(
        "node_orchestrator_sa_preflight_review",
        route_after_orchestrator_sa_preflight_review,
        ["node_local_pharmacy_evidence_patch", "node_cross_validate", "node_conflict_calculate", "node_prepare_sa_revisions", "node_orchestrator_failure_arbitration", END],
    )
    builder.add_conditional_edges(
        "node_prepare_sa_revisions",
        dispatch_sa_revisions,
        ["call_specialist_revision", "node_submitted_revision_review",
         "node_local_pharmacy_evidence_patch", END],
    )
    builder.add_conditional_edges(
        "node_orchestrator_failure_arbitration",
        route_after_failure_arbitration,
        [
            "node_cross_validate",
            "node_conflict_calculate",
            "node_evidence_audit",
            "node_gate_2",
            "node_gate_3",
            "node_orchestrator_review",
            "node_prepare_sa_revisions",
            "node_pharmacy_review",
            END,
        ],
    )
    builder.add_edge("node_local_pharmacy_evidence_patch", "node_workflow_validation")
    builder.add_edge("call_specialist_revision", "aggregate_sa_revisions")
    builder.add_edge("aggregate_sa_revisions", "node_sa_completion_gate")
    builder.add_edge("node_cross_validate", "aggregate_phase_1_5")
    builder.add_edge("node_conflict_calculate", "aggregate_phase_1_5")

    # Phase 1.6 conditional — specify targets so visualiser can draw them
    builder.add_conditional_edges(
        "aggregate_phase_1_5", route_after_phase_1_5,
        ["node_debate", "node_orchestrator_review"],
    )
    builder.add_edge("node_debate", "node_orchestrator_review")

    # Draft report → Phase 2 → Phase 3 gates (sequential, fail-fast)
    builder.add_edge("node_orchestrator_review", "node_citation_verify")
    builder.add_edge("node_citation_verify", "node_inline_citation_audit")
    builder.add_conditional_edges(
        "node_inline_citation_audit", route_after_inline_citation_audit,
        [
            "node_evidence_audit",
            "node_inline_citation_patch",
            "node_orchestrator_review",
            "node_orchestrator_failure_arbitration",
        ]
    )
    builder.add_edge("node_inline_citation_patch", "node_inline_citation_audit")
    builder.add_edge("node_evidence_audit", "node_gate_1")
    builder.add_conditional_edges(
        "node_gate_1", route_after_gate_1,
        ["node_gate_2", "node_evidence_audit", "node_orchestrator_review", "node_orchestrator_failure_arbitration", "node_prepare_quality_repair"]
    )
    builder.add_conditional_edges(
        "node_gate_2", route_after_gate_2,
        ["node_gate_3", "node_orchestrator_review", "node_orchestrator_failure_arbitration"]
    )
    builder.add_conditional_edges(
        "node_gate_3", route_after_gate_3,
        ["node_orchestrator_review", "node_orchestrator_failure_arbitration", END]
    )

    if db_path:
        checkpointer = make_sqlite_checkpointer(db_path)
    else:
        checkpointer = MemorySaver()
    return builder.compile(checkpointer=checkpointer)


# Each node is registered once, with its concurrency-local execution telemetry.
_OBSERVED_NODE_SPECS = [
    ("node_triage", node_triage),
    ("call_specialist_stage_1", call_specialist),
    ("call_specialist_stage_2", call_specialist),
    ("node_sa_completion_gate", node_sa_completion_gate),
    ("node_pharmacy_review", node_pharmacy_review),
    ("node_workflow_validation", node_workflow_validation),
    ("node_prepare_quality_repair", node_prepare_quality_repair),
    ("node_orchestrator_sa_preflight_review", node_orchestrator_sa_preflight_review),
    ("node_orchestrator_failure_arbitration", node_orchestrator_failure_arbitration),
    ("node_submitted_revision_review", node_submitted_revision_review),
    ("node_local_pharmacy_evidence_patch", node_local_pharmacy_evidence_patch),
    ("node_prepare_sa_revisions", node_prepare_sa_revisions),
    ("call_specialist_revision", call_specialist),
    ("node_cross_validate", node_cross_validate),
    ("node_conflict_calculate", node_conflict_calculate),
    ("node_debate", node_debate),
    ("node_orchestrator_review", node_orchestrator_review),
    ("node_citation_verify", node_citation_verify),
    ("node_inline_citation_audit", node_inline_citation_audit),
    ("node_inline_citation_patch", node_inline_citation_patch),
    ("node_evidence_audit", node_evidence_audit),
    ("node_gate_1", node_gate_1),
    ("node_gate_2", node_gate_2),
    ("node_gate_3", node_gate_3),
]


def _install_observed_graph_nodes(builder):
    """Keep registration declarative instead of repeating wrapper calls."""
    for name, node in _OBSERVED_NODE_SPECS:
        builder.add_node(name, observed_graph_node(name, node))


def _evidence_reliability_run_context(mode):
    return {"evidence_handoff_version": "1.0.0"} if mode == "v1" else {}


def _physical_rebind_required(recovery, *, is_terminal, terminal_recovery_requested):
    if not is_terminal or terminal_recovery_requested or recovery.get("physical_rebind_count"):
        return False
    return not recovery or (
        recovery.get("status") == "consumed"
        and recovery.get("kind") == PHARMACY_REVISION_RECOVERY)


def _pending_nonpharmacy_recovery_required(recovery):
    return (recovery.get("status") == "pending"
            and recovery.get("kind") in {SUBMITTED_REVIEW_RECOVERY, REPORT_RECOVERY})


def _revalidate_pending_nonpharmacy_recovery(state, repair_commit):
    recovery = state.values.get("pharmacy_execution_recovery") or {}
    kind = recovery.get("kind")
    destinations = {
        SUBMITTED_REVIEW_RECOVERY: "node_submitted_revision_review",
        REPORT_RECOVERY: "node_orchestrator_review",
    }
    if kind not in destinations:
        raise ValueError("Recovery replay requires a review or report authorization")
    if state.next != (destinations[kind],):
        raise ValueError("Recovery replay requires its exact next graph destination")
    return reconcile_execution_recovery(
        dict(state.values), kind, repair_commit=repair_commit,
        repair_sha256=recovery_sha256(repair_commit), baseline_values=dict(state.values))


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="Tiantan Brain Metastases MDT Agent - V9 LangGraph CLI Runner",
        formatter_class=argparse.RawTextHelpFormatter,
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--file", "-f",
        type=str,
        help="Path to patient input file (e.g. patient_input/demo_set_a_field_packets/case_Case6_patient_demo_003_input.txt)",
    )
    group.add_argument(
        "--text", "-t",
        type=str,
        help="Direct patient record text content",
    )
    parser.add_argument(
        "--db",
        type=str,
        default="workspace/traces/mdt_sessions.db",
        help="SQLite checkpointer database path. Use 'none' to run completely in-memory.",
    )
    parser.add_argument(
        "--thread", "-id",
        type=str,
        help="LangGraph session thread ID (defaults to auto-generated UUID)",
    )
    parser.add_argument(
        "--patient-id",
        type=str,
        help="Stable patient/hospitalization ID. Defaults to inference from --file name or record text.",
    )
    parser.add_argument(
        "--visit-label",
        type=str,
        help="Optional case label override. Default evaluation mode uses 'independent_case', not V1/V2 sequencing.",
    )
    parser.add_argument(
        "--write-patient-session-index",
        action="store_true",
        help="Opt-in legacy session index writer. Disabled by default because evaluation treats every case independently.",
    )
    parser.add_argument(
        "--resume-execution-repair-commit",
        help="Reviewed full commit SHA containing only bounded execution recovery changes; all clinical fingerprints must still match",
    )
    parser.add_argument(
        "--recover-terminal-checkpoint",
        choices=[SUBMITTED_REVIEW_RECOVERY, PHARMACY_REVISION_RECOVERY, REPORT_RECOVERY],
        help=("Authorize one explicit terminal-checkpoint recovery from the reviewed repair commit. "
              "Requires the matching --resume-execution-repair-commit and a terminal graph; "
              "clinical findings and gate thresholds are unchanged."),
    )
    parser.add_argument(
        "--trace-dir",
        type=str,
        default="workspace/traces",
        help="Directory to save deepagents specialist trace checkpoints",
    )
    parser.add_argument(
        "--verbose", "-v",
        action="store_true",
        help="Print verbose node execution events and full final report content",
    )

    # config.py reads these early; accept them here as well for a usable CLI override.
    parser.add_argument("--brain-model", help="Chair provider/deployment (overrides local default)")
    parser.add_argument("--sa-model", help="Specialist provider/deployment (overrides local default)")
    parser.add_argument("--vlm-model", help="Vision provider/deployment (overrides local default)")
    parser.add_argument("--systemic-contract-v2", action="store_true", help="Opt in to systemic payload 2.0.0 (contract rc.1)")
    parser.add_argument("--pharmacy-review-v1", action="store_true", help="Opt in to independent pharmacy review and final payload 3.0.0; implies systemic V2")
    parser.add_argument("--pharmacy-execution-mode", choices=[PHARMACY_STABLE_EXECUTION, "legacy"], default=None,
                        help="Pharmacy generation budget; new pharmacy runs default to stable_v1, resume inherits the saved mode")
    parser.add_argument("--evidence-policy", choices=["standard", "offline_fixed", "doctor_collection_only"], default="standard")
    parser.add_argument("--evidence-manifest", action="append", default=[], help="Path to a fixed 1.0.0 evidence manifest; repeatable")
    parser.add_argument('--evidence-reliability', choices=['v1'], default='v1', help='Saved-receipt handoff and active-claim protocol')
    parser.add_argument('--evidence-profile',choices=['auto','legacy','doctor-full-v1'],default='auto',help='Shared full PDF profile when installed; explicit manifests take priority; legacy preserves prior default catalog')
    parser.add_argument("--clinical-as-of", default=None)
    parser.add_argument("--knowledge-cutoff", default=None)
    args = parser.parse_args()
    try:
        from utils.llm_factory import brain_transport_settings, model_route_snapshot
        from skills.full_pdf_evidence.scripts.runtime import resolve_profile
        evidence_manifests, evidence_profile = resolve_profile(args.evidence_profile,args.evidence_manifest)
        evidence_manifest_versions = {path: json.loads(Path(path).read_text())['manifest_version'] for path in evidence_manifests}
        print('📚 Evidence profile: '+evidence_profile['profile'])
        run_contract_context = validate_context({
            **_evidence_reliability_run_context(args.evidence_reliability),
            "brain_transport": brain_transport_settings(),
            "model_routes": model_route_snapshot(),
            **({"pharmacy_review_v1": True} if args.pharmacy_review_v1 else {}),
            **({"pharmacy_execution_mode": args.pharmacy_execution_mode}
               if args.pharmacy_execution_mode else {}),
            "systemic_contract_v2": args.systemic_contract_v2 or args.pharmacy_review_v1,
            "contract_version": "1.0.0-rc.1" if args.systemic_contract_v2 else None,
            "payload_version": "2.0.0" if args.systemic_contract_v2 else "1.0.0",
            "evidence_policy": args.evidence_policy, "manifest_paths": evidence_manifests,
            'evidence_profile': evidence_profile,
            'evidence_manifest_versions': evidence_manifest_versions,
            "clinical_as_of": args.clinical_as_of, "knowledge_cutoff": args.knowledge_cutoff,
            "source_hashes": build_fingerprint(Path(__file__).resolve().parents[1]),
            **({"contract_id": "TTBM-SYSTEMIC-THERAPY", "provenance_version": "2.0.0",
                "label_result_version": "2.0.0", "manifest_version": "2.0.0" if '2.0.0' in evidence_manifest_versions.values() else "1.0.0"} if args.systemic_contract_v2 or args.pharmacy_review_v1 else {}),
        })
    except (ValueError, OSError, KeyError) as exc:
        parser.error(str(exc))

    # Determine patient input
    patient_input = ""
    if args.file:
        file_path = Path(args.file)
        if not file_path.exists():
            parser.error(f"Patient file not found: {args.file}")
        patient_input = file_path.read_text(encoding="utf-8").strip()
        print(f"📖 Loaded patient record from {args.file} ({len(patient_input)} chars)")
    elif args.text:
        patient_input = args.text.strip()
        print(f"📝 Using direct patient text input ({len(patient_input)} chars)")
    else:
        # Classic fallback mock record
        patient_input = "Patient has NSCLC with 2 brain metastases and mild midline shift."
        print("⚠️ Warning: No patient input file or text provided. Running with DEFAULT MOCK NSCLC case.")

    patient_identity = infer_patient_identity(
        patient_input=patient_input,
        source_file=args.file if args.file else None,
    )
    if args.patient_id:
        patient_identity["patient_id"] = args.patient_id
    if args.visit_label:
        patient_identity["patient_visit_label"] = args.visit_label
    print(
        "🧾 Patient Identity: "
        f"patient_id={patient_identity['patient_id']}, "
        f"visit={patient_identity['patient_visit_label']}"
    )

    # Determine thread ID
    thread_id = args.thread or f"mdt_session_{uuid.uuid4().hex[:8]}"
    if run_contract_context.get("evidence_handoff_version"):
        run_contract_context["receipt_run_id"] = thread_id
    print(f"🔑 LangGraph Session Thread ID: {thread_id}")

    # Set up DB path
    db_path = None
    if args.db.lower() != "none":
        db_path = args.db
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        print(f"💾 Using SQLite Checkpointer: {db_path}")
    else:
        print("🧠 Using In-Memory Checkpointer (MemorySaver)")

    # Set up trace dir
    if args.trace_dir:
        Path(args.trace_dir).mkdir(parents=True, exist_ok=True)
        print(f"📂 SA Trace Directory: {args.trace_dir}")

    # Compile the graph
    app = build_v9_mdt_graph(db_path=db_path)

    # Initial state
    initial_state = {
        "run_contract_context": run_contract_context,
        "messages": [HumanMessage(content="Start MDT process for new patient.")],
        "patient_input": patient_input,
        **patient_identity,
        "sa_outputs": [],
        "evidence_receipts": [],
        "workflow_validation": None,
        "sa_revision_requests": [],
        "sa_revision_count": 0,
        "sa_schema_recovery_count": 0,
        "sa_evidence_review_decision": None,
        "sa_preflight_warnings": [],
        "sa_preflight_decision": None,
        "pharmacy_execution_recovery": None,
        "failure_arbitration_decision": None,
        "failure_arbitration_count": 0,
        "failure_arbitration_stage_counts": {},
        "failure_arbitration_warning": "",
        "gate_1_metrics": None,
        "audit_recovery": {'status': 'not_required', 'attempt': 0},
        "gate_1_soft_warnings": [],
        "actionability_warnings": [],
    }

    config = {
        "configurable": {
            "thread_id": thread_id,
            "trace_run_dir": args.trace_dir if args.trace_dir else None,
        }
    }

    # Check if thread has prior state to support session resume
    has_prior_state = False
    if db_path:
        try:
            state = app.get_state(config)
            if state.values:
                has_prior_state = True
        except Exception:
            pass

    if has_prior_state:
        print(f"↩️ Resuming existing session '{thread_id}' from checkpoint...")
        existing_context = state.values.get("run_contract_context") or {}
        if (args.pharmacy_execution_mode is None
                and existing_context.get("pharmacy_review_v1")):
            saved_mode = existing_context.get("pharmacy_execution_mode", "legacy")
            run_contract_context["pharmacy_execution_mode"] = saved_mode
            print(f"↩️ Pharmacy execution mode inherited from checkpoint: {saved_mode}")
        baseline_context = existing_context or validate_context({"systemic_contract_v2": False, "contract_version": None, "payload_version": "1.0.0", "clinical_as_of": None, "knowledge_cutoff": None})
        if execution_compatible_resume_context(
                baseline_context, run_contract_context,
                args.resume_execution_repair_commit) is None:
            parser.error("Checkpoint evidence/schema context differs; use its original options or a new --thread. An execution repair must be committed and explicitly named with --resume-execution-repair-commit.")
        stream_input = None
        recovery = state.values.get("pharmacy_execution_recovery") or {}
        if _physical_rebind_required(
                recovery, is_terminal=not state.next,
                terminal_recovery_requested=bool(args.recover_terminal_checkpoint)):
            if not args.resume_execution_repair_commit:
                parser.error("Physical replay requires --resume-execution-repair-commit with a full reviewed commit SHA.")
            saved = dict(state.values)
            try:
                with evidence_context(run_contract_context):
                    saved, recovered_receipts, recovered = _recover_pharmacy_checkpoint_receipts(
                        saved, config)
                    if not recovered and not recovered_receipts:
                        raise ValueError("No exact checkpoint receipts were recovered")
                    latest = _latest_sa_outputs(saved.get("sa_outputs") or [])
                    refreshed = {**saved, "workflow_validation": _current_pharmacy_findings(saved)}
                    pending_tasks = prepare_tasks(refreshed, latest)
                    baseline = {**refreshed,
                                "sa_revision_tasks": evaluate_tasks(pending_tasks, latest)}
                update = physical_rebind_execution_recovery(
                    saved, repair_commit=args.resume_execution_repair_commit,
                    repair_sha256=recovery_sha256(args.resume_execution_repair_commit),
                    baseline_values=baseline, prepared_tasks=pending_tasks)
                pharmacy = next((row for row in latest if row.get("agent") == PHARMACY_AGENT), None)
                if pharmacy is not None:
                    update["sa_outputs"] = [pharmacy]
                if recovered_receipts:
                    update["evidence_receipts"] = recovered_receipts
                app.update_state(config, update, as_node="node_workflow_validation")
                print(f"↪ Rebound {len(recovered)} exact saved pharmacy read(s); no additional generation was authorized.")
            except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                parser.error(f"Physical pharmacy replay refused: {exc}")
        if recovery.get("physical_rebind_count"):
            if not args.resume_execution_repair_commit:
                parser.error("A completed physical replay requires --resume-execution-repair-commit with a full reviewed commit SHA.")
            print("↩ Resuming the existing physical replay; no additional generation was authorized.")
        if _pending_nonpharmacy_recovery_required(recovery):
            if not args.resume_execution_repair_commit:
                parser.error("An existing recovery requires --resume-execution-repair-commit with a full reviewed commit SHA.")
            try:
                _revalidate_pending_nonpharmacy_recovery(
                    state, args.resume_execution_repair_commit)
                print("↪ Revalidated the existing one-use review/report recovery; no additional generation was authorized.")
            except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                parser.error(f"Existing recovery revalidation refused: {exc}")
        if (recovery and recovery.get("status") == "pending"
                and not recovery.get("physical_rebind_count")
                and not _pending_nonpharmacy_recovery_required(recovery)):
            if not args.resume_execution_repair_commit:
                parser.error("An existing recovery requires --resume-execution-repair-commit with a full reviewed commit SHA.")
            if recovery.get("kind") == PHARMACY_REVISION_RECOVERY:
                if state.next != ("node_pharmacy_review",):
                    parser.error("Pharmacy physical replay requires its exact next graph destination.")
                request = next((row for row in state.values.get("sa_revision_requests") or []
                                if row.get("finding_id") == "pharmacy_current_findings"), None)
                if not request:
                    parser.error("No current pharmacy repair request authorizes this replay.")
                saved = dict(state.values)
                try:
                    with evidence_context(run_contract_context):
                        latest = _latest_sa_outputs(saved.get("sa_outputs") or [])
                        refreshed = {**saved, "workflow_validation": _current_pharmacy_findings(saved)}
                        pending_tasks = prepare_tasks({
                            **refreshed, "sa_revision_requests": [request]}, latest)
                        baseline = {**refreshed,
                                    "sa_revision_tasks": evaluate_tasks(pending_tasks, latest)}
                        source_repairs = _source_repair_requests(baseline)
                    update = reconcile_execution_recovery(
                        saved, PHARMACY_REVISION_RECOVERY,
                        repair_commit=args.resume_execution_repair_commit,
                        repair_sha256=recovery_sha256(args.resume_execution_repair_commit),
                        baseline_values=baseline, source_repair_requests=source_repairs,
                        prepared_tasks=pending_tasks)
                    app.update_state(config, update, as_node="node_submitted_revision_review")
                    print("↪ Revalidated the existing one-use pharmacy recovery; no additional generation was authorized.")
                except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                    parser.error(f"Existing recovery revalidation refused: {exc}")
            else:
                parser.error("Unknown pending recovery authorization.")
        if args.recover_terminal_checkpoint:
            if not args.resume_execution_repair_commit:
                parser.error("Terminal recovery requires --resume-execution-repair-commit with a full reviewed commit SHA.")
            if state.next:
                parser.error("Terminal recovery requires a terminal checkpoint; do not interrupt or replay an active graph.")
            saved = dict(state.values)
            try:
                with evidence_context(run_contract_context):
                    latest = _latest_sa_outputs(saved.get("sa_outputs") or [])
                    # Use a fresh workflow projection. A saved pre-review snapshot
                    # cannot reopen a resolved finding or conceal a current defect.
                    refreshed = {
                        **saved, "workflow_validation": _current_pharmacy_findings(saved),
                    }
                    request = _current_pharmacy_repair_request(refreshed, pending_request=True)
                    review_only = args.recover_terminal_checkpoint == SUBMITTED_REVIEW_RECOVERY
                    pending_tasks = prepare_tasks({
                        **refreshed,
                        "sa_revision_requests": [] if review_only else ([request] if request else []),
                    }, latest)
                    if review_only:
                        pending_tasks = rebase_current_output_review_tasks(pending_tasks, latest)
                    baseline = {
                        **refreshed,
                        "sa_revision_tasks": evaluate_tasks(pending_tasks, latest),
                    }
                    source_repairs = _source_repair_requests(baseline)
                recovery_args = {
                    "repair_commit": args.resume_execution_repair_commit,
                    "repair_sha256": recovery_sha256(args.resume_execution_repair_commit),
                    "baseline_values": baseline,
                    "source_repair_requests": source_repairs,
                }
                if args.recover_terminal_checkpoint == SUBMITTED_REVIEW_RECOVERY:
                    # Admission can be replayed on the exact baseline; the live
                    # pharmacy node may then recover persisted read receipts.
                    # Only the actual independent review supplies a verdict.
                    update = execution_recovery_plan(
                        baseline, kind=SUBMITTED_REVIEW_RECOVERY, **recovery_args,
                    )
                    app.update_state(
                        config, _submitted_review_recovery_update(update, baseline),
                        as_node="node_workflow_validation",
                    )
                elif args.recover_terminal_checkpoint == PHARMACY_REVISION_RECOVERY:
                    if not request:
                        raise ValueError("No current unresolved pharmacy finding authorizes a revision recovery.")
                    update = execution_recovery_plan(
                        {**baseline, "sa_revision_tasks": pending_tasks},
                        kind=PHARMACY_REVISION_RECOVERY,
                        # Compare against the actual pending projection handed
                        # to pharmacy; current binding findings must not vanish.
                        prepared_tasks=pending_tasks, **recovery_args,
                    )
                    # Enter pharmacy before the ordinary preflight/repair path.
                    # It refreshes exact receipts and may route the existing
                    # awaiting submission to review instead of generating again.
                    app.update_state(config, {
                        **update, "sa_revision_requests": [request],
                        "sa_revision_tasks": pending_tasks,
                        "workflow_validation": refreshed["workflow_validation"],
                    }, as_node="node_submitted_revision_review")
                else:
                    update = execution_recovery_plan(
                        baseline, kind=REPORT_RECOVERY, **recovery_args,
                    )
                    app.update_state(config, {
                        **update,
                        "failure_arbitration_decision": {
                            "failure_stage": "clinical_source_repair", "action": "admit_limitations",
                            "rationale": "Reviewed execution recovery requires one current report synthesis and complete downstream audit.",
                            "warning_disclosure": update["failure_arbitration_warning"],
                            "report_revision_instruction": "", "revision_requests": [],
                        },
                        "sa_revision_requests": [],
                    }, as_node="node_orchestrator_failure_arbitration")
                print(f"↪ Authorized one terminal recovery: {args.recover_terminal_checkpoint}; no clinical task was auto-resolved.")
            except (ValueError, OSError, subprocess.CalledProcessError) as exc:
                parser.error(f"Terminal checkpoint recovery refused: {exc}")
    else:
        print(f"🆕 Initializing new session '{thread_id}'...")
        stream_input = initial_state

    print("\n🚀 Starting MDT State Machine...")
    for event in app.stream(stream_input, config=config):
        node_name = list(event.keys())[0]
        print(f"  ▶ {node_name} completed successfully")

    final_state = app.get_state(config)
    vals = dict(final_state.values) if final_state else {}
    from core.run_artifacts import terminal_exit_code, write_terminal_artifacts
    terminal_artifacts = write_terminal_artifacts(
        args.trace_dir, thread_id, vals,
        latest_checkpoint_id=((final_state.config or {}).get('configurable', {}) or {}).get('checkpoint_id'),
        write_patient_session_index=args.write_patient_session_index)
    checks_path = terminal_artifacts['checks_path']
    if checks_path:
        print(f"📂 Saved bounded terminal execution checks to: {checks_path}")
    gate_3 = vals.get("gate_3_passed")
    final_report_raw = vals.get("final_report", "")
    safety_audit_json = vals.get("safety_audit_json", "")
    completion_status = terminal_artifacts['completion_status']
    preflight_decision = final_state.values.get("sa_preflight_decision") or {}
    unresolved_preflight_warning = bool(
        final_state.values.get("sa_preflight_warnings")
        and not preflight_decision.get("scanner_false_positive")
    )
    warning_state = (
        final_state.values.get("failure_arbitration_warning")
        or unresolved_preflight_warning
        or final_state.values.get("gate_1_soft_warnings")
        or final_state.values.get("actionability_warnings")
    )
    quality_gate_warning = (
        final_state.values.get("inline_citation_audit_passed") is False
        or final_state.values.get("gate_1_passed") is False
        or final_state.values.get("gate_2_passed") is False
        or bool(final_state.values.get("gate_1_soft_warnings"))
        or bool(final_state.values.get("actionability_warnings"))
    )

    # Parse safety audit details
    safety_audit = {}
    if safety_audit_json and final_report_raw:
        try:
            safety_audit = json.loads(safety_audit_json)
        except Exception:
            pass

    print("\n" + "="*60)
    if completion_status == "gates_passed":
        print("✅ MDT SESSION COMPLETE: ALL SAFETY GATES PASSED")
    elif completion_status == "completed_with_warnings":
        print("⚠️ MDT SESSION COMPLETE WITH ORCHESTRATOR WARNINGS")
        if final_state.values.get("failure_arbitration_warning"):
            print(f"⚠️ {final_state.values.get('failure_arbitration_warning')}")
    elif completion_status == "stale_pre_repair_draft":
        print("⚠️ MDT ENDED WITH A STALE PRE-REPAIR DRAFT; NO CURRENT FINAL REPORT")
        print(f"Terminal reasons: {terminal_artifacts['execution_reasons']}")
    elif final_report_raw:
        print("⚠️ MDT RESEARCH REPORT SAVED: QUALITY GATES NOT FULLY RESOLVED")
    else:
        if gate_3 is False:
            print("❌ MDT SESSION BLOCKED: CRITICAL SAFETY VIOLATION")
        else:
            print("❌ MDT SESSION ENDED WITHOUT A FINAL REPORT")
            print(f"Failure stage: {_infer_failure_stage(final_state.values)}")
            for error in final_state.values.get('sa_completion_errors') or []:
                print(f"  • SA completion: {error}")
            arbitration = final_state.values.get('failure_arbitration_decision') or {}
            if arbitration:
                print(f"  • Arbitration: {arbitration.get('action')}; {arbitration.get('rationale')}")
            print("Gate 3 did not execute; this is not a demonstrated safety-rule violation.")
        if safety_audit.get("critical_violations"):
            print("\n🚨 CRITICAL VIOLATIONS BLOCKING SUBMISSION:")
            for v in safety_audit["critical_violations"]:
                print(f"  • [{v.get('rule_id')}] {v.get('rule_name')}: {v.get('description')}")
                print(f"    👉 Remediation: {v.get('remediation')}")
    print("="*60)

    if safety_audit.get("major_violations"):
        print("\n⚠️ MAJOR WARNINGS (Requires Attention):")
        for v in safety_audit["major_violations"]:
            print(f"  • [{v.get('rule_id')}] {v.get('rule_name')}: {v.get('description')}")
            print(f"    👉 Remediation: {v.get('remediation')}")

    if safety_audit.get("minor_violations"):
        print("\nℹ️ MINOR ALERTS (Informational):")
        for v in safety_audit["minor_violations"]:
            print(f"  • [{v.get('rule_id')}] {v.get('rule_name')}: {v.get('description')}")

    # Publish only a report whose synthesis still matches the latest SA inputs.
    if terminal_artifacts['published']:
        report_dir = Path(f"{args.trace_dir}/{thread_id}")
        report_dir.mkdir(parents=True, exist_ok=True)

        # Save JSON Report
        json_path = terminal_artifacts['report_json_path']
        report_dict = json.loads(json_path.read_text(encoding='utf-8'))

        # Print screen summary/JSON
        try:
            report_dict = json.loads(final_report_raw)
            if args.verbose or not gate_3:
                print("\n📄 Structured MDT Final Report (JSON Console Output):")
                print(json.dumps(report_dict, indent=2, ensure_ascii=False))
            else:
                # Print a beautiful summary of the modules
                print("\n📋 Executive Summary of MDT Consensus:")
                patient = report_dict.get("patient_summary", {})
                print(f"  • Patient: {patient.get('patient_demographics', 'N/A')}")
                print(f"  • Primary Diagnosis: {patient.get('primary_diagnosis', 'N/A')}")

                imaging = report_dict.get("imaging_assessment", {})
                print(f"  • Brain Lesions: {imaging.get('lesion_count', 'N/A')} (Max diameter: {imaging.get('max_diameter_cm', 'N/A')} cm, Edema/Mass Effect: {imaging.get('mass_effect', 'N/A')})")

                print(f"  • MDT Consensus Recommendation:\n    {report_dict.get('mdt_consensus', 'N/A')}")

                if report_dict.get("dissenting_opinions"):
                    print(f"  • Dissenting Opinions:\n    {report_dict.get('dissenting_opinions')}")

                print(f"\n💡 Overall Confidence: {report_dict.get('overall_confidence', 'N/A')}")
                print("\nUse -v or --verbose to view the complete 9-module JSON report.")
        except Exception as e:
            print(f"⚠️ Failed to parse final report JSON: {e}")
            print(final_report_raw)
    else:
        if final_report_raw:
            print("⚠️ Retained the pre-repair synthesis only in the checkpoint; no report.json/report.md/report.html was published.")
        else:
            print("⚠️ No final report was generated. The graph might have exited early at a safety gate.")
    raise SystemExit(terminal_exit_code(terminal_artifacts))
