"""node_orchestrator_review — input contract (fields read from MDTState)."""
from typing import Any, Dict, List
from langchain_core.messages import BaseMessage


class OrchestratorReviewInput:
    """Fields read from MDTState by node_orchestrator_review.

    All fields are read-only within this node.
    """

    messages: List[BaseMessage]
    """Full MDT session message history.

    Includes:
    - AIMessages from each SA (the specialist reports).
    - SystemMessage from node_debate (if debate ran) with outcome summary.
    - HumanMessage with the original patient record from node_triage.

    The orchestrator uses the full history as context for the synthesis prompt.
    """

    sa_outputs: List[Dict[str, Any]]
    """List of SA output records collected by parallel call_specialist nodes.

    Each entry has the shape:
        {
            "agent": str,       # e.g. "imaging-specialist", "primary-oncology"
            "output": dict,     # The SA's structured output (varies by SA schema)
        }

    The node calls ``_extract_citations_from_sa_outputs(sa_outputs)`` to collect
    positive evidence CitedClaim dicts (from imaging_citations, oncology_citations,
    nested molecular drug-safety citations, etc.) before the LLM call. Failed
    searches/no-hit logs remain in SA output reasoning but are not inserted into
    ``claim_citations`` or the final EGR denominator. The citation list is then
    reinjected deterministically after the LLM call.
    """

    conflict_records: List[Dict[str, Any]]
    """KDP and cross-rule conflict records from node_conflict_calculate and node_debate.

    Each record shape (post-debate):
        {
            "kdp_id": str,
            "conflicting_agents": List[str],
            "majority_option": str,
            "minority_options": Dict[str, str],
            "resolved": bool,    # True if debate resolved the conflict
            "escalated": bool,   # True if conflict persisted after max debate rounds
            "message": str,
        }

    Used by the synthesis prompt to detect ``escalated=True`` records and instruct
    the LLM to populate ``dissenting_opinions`` for Module 8b.
    """
