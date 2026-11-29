"""
Gate 3 — Output Contract
nodes/node_cross_validate/contracts/output.py

Describes the data that node_cross_validate writes back into MDTState.
"""

from typing import Any, Dict, List, TypedDict


class ViolationRecord(TypedDict):
    """
    A single failed CR rule record.
    Mirrors the structure returned by tools/cross_agent_validator.validate().
    """

    rule_id: str
    """CR rule identifier, e.g. "CR-002"."""

    rule_name: str
    """Snake-case rule name, e.g. "surgery_radiation_mutual_exclusion"."""

    description: str
    """Human-readable Chinese/English description of the rule."""

    passed: bool
    """Always False in a ViolationRecord (only failed checks are recorded here)."""

    message: str
    """
    Full violation message.  Format: "CR-00X VIOLATION: <detail>".
    Example:
      "CR-002 VIOLATION: neurosurgery-specialist recommends EMERGENCY surgery
       but radiation-oncology-specialist recommends WBRT. WBRT before
       emergency craniotomy contradicts clinical protocol."
    """


class NodeOutput(TypedDict):
    """Fields written to MDTState by node_cross_validate."""

    conflicts_detected: int
    """
    Count of CR rules that failed.  Range: 0–5.
    0 means all checks passed (no conflicts).
    > 0 triggers the debate path in route_after_phase_1_5.
    """

    conflict_records: List[ViolationRecord]
    """
    List of all failed CR rule records.
    Empty list ([]) when conflicts_detected == 0.
    Each record has: rule_id, rule_name, description, passed (False), message.
    Consumed by node_debate to understand what to arbitrate.
    """

    messages: List[Any]
    """
    A single SystemMessage is appended to state["messages"] describing the
    cross-validation summary.

    Format (pass):
      "Cross-validation complete: 0 violations in 5 checks. All consistent."

    Format (fail):
      "Cross-validation complete: 2 violations in 5 checks. [CR-002, CR-005]"

    Uses LangChain's operator.add reducer — the node returns only the NEW
    message(s) in this list; the reducer appends them to the full history.
    """
