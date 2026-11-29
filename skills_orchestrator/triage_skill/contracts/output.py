"""
contracts/output.py — Triage Skill Output Contract

Defines what the triage skill returns to the orchestrator.
"""

from typing import Dict, List
from pydantic import BaseModel, Field


class TriageOutput(BaseModel):
    """Output contract for the triage skill.

    Contains the extracted flags and the resolved agent lists.
    """
    triage_flags: Dict[str, bool] = Field(
        description="Extracted clinical flags from the patient record."
    )
    stage_1_agents: List[str] = Field(
        description="Diagnostic-phase agents (imaging, pathology, primary-oncology)."
    )
    stage_2_agents: List[str] = Field(
        description="Therapeutic-phase agents (neurosurgery, radiation-oncology)."
    )
