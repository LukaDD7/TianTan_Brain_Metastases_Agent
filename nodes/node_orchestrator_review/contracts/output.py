"""node_orchestrator_review — output contract (fields written to MDTState)."""
from typing import List
from langchain_core.messages import BaseMessage


class OrchestratorReviewOutput:
    """Fields written to MDTState by node_orchestrator_review.

    Both fields use append-only reducers on MDTState.
    """

    final_report: str
    """JSON-serialised MDTFinalReport produced by the single LLM call.

    Guaranteed properties:
    - Valid JSON (json.dumps with indent=2, ensure_ascii=False).
    - Conforms to the MDTFinalReport Pydantic schema (9 modules + claim_citations).
    - ``claim_citations`` is never empty when positive SA citations exist.
      Deterministic reinsertion ensures the EGR auditor receives the audit-eligible
      evidence set, while failed/no-hit search logs stay out of the EGR denominator.

    Shape:
        {
          "patient_summary": { "patient_demographics": ..., "primary_diagnosis": ..., "kps_score": ... },
          "imaging_assessment": { "lesion_count": ..., "max_diameter_cm": ..., "mass_effect": ..., "key_imaging_findings": ... },
          "primary_tumor_assessment": str,
          "molecular_profile": str,
          "surgical_assessment": str,
          "radiation_plan": str,
          "systemic_therapy_recommendation": str,
          "mdt_consensus": str,
          "dissenting_opinions": str | null,
          "follow_up_protocol": str,
          "overall_confidence": str,
          "claim_citations": [{ "claim": ..., "citation": ..., "evidence_level": ..., "source_agent": ..., "verified": bool }, ...]
        }
    """

    messages: List[BaseMessage]
    """Single-element list containing the AIMessage with the formatted report.

    Shape of the appended message:
        AIMessage(
            content="# MDT Draft Report\\n<report_json>",
            name="orchestrator"
        )

    Reducer: add_messages (append-only with deduplication).
    This message is consumed by node_evidence_audit which reads the full
    messages list for context.
    """
