"""
contracts/state.py — Triage Skill State Contract

Defines which MDTState fields the triage skill reads and writes.
"""

from typing import Dict, List
from pydantic import BaseModel, Field


class TriageStateReads(BaseModel):
    """MDTState fields that node_triage reads."""
    patient_input: str = Field(description="Raw patient record text.")


class TriageStateWrites(BaseModel):
    """MDTState fields that node_triage writes."""
    triage_flags: Dict[str, bool] = Field(description="Extracted boolean clinical flags.")
    stage_1_agents: List[str] = Field(description="Diagnostic-phase agent names.")
    stage_2_agents: List[str] = Field(description="Therapeutic-phase agent names.")
    # messages: appended via add_messages reducer (SystemMessage with routing info)
