"""
contracts/input.py — Triage Skill Input Contract

Defines what the triage skill receives from the orchestrator.
"""

from pydantic import BaseModel, Field


class TriageInput(BaseModel):
    """Input contract for the triage skill.

    The orchestrator provides raw patient text; the skill extracts flags.
    """
    patient_input: str = Field(
        description="Raw unstructured patient medical record text."
    )
