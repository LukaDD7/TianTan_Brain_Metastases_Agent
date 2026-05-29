"""node_debate — state reads from MDTState."""
from typing import Any, Dict, List
from langchain_core.messages import BaseMessage


class DebateInput:
    """Fields read from MDTState by node_debate."""
    conflict_records: List[Dict[str, Any]]   # from node_cross_validate / node_conflict_calculate
    sa_outputs: List[Dict[str, Any]]          # original SA reports (read-only, for context)
    messages: List[BaseMessage]               # full MDT session history (read-only)
    conflicts_detected: int                   # guard: node only runs when > 0
