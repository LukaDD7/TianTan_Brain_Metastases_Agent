"""
contracts/state.py — Radiation SA State Contract

Defines which MDTState fields the radiation SA's orchestrator node
reads and writes. This is documentation; the actual state class is
MDTState in core/v9_state.py.
"""

from typing import List, Optional
from pydantic import BaseModel, Field


class RadiationStateReads(BaseModel):
    """MDTState fields that the radiation SA node reads."""

    patient_input: str = Field(description="Raw patient record text (authoritative source).")
    sa_outputs: List[dict] = Field(
        description=(
            "Stage 1 SA outputs already in state. The radiation node reads "
            "the imaging-specialist entry (lesion_count, max_lesion_diameter_cm, "
            "midline_shift) and the primary-oncology-specialist entry "
            "(primary_cancer_type, is_radioresistant, egfr_alk_status)."
        )
    )
    stage_2_agents: List[str] = Field(
        description="List of Stage 2 therapeutic agents dispatched via dispatch_stage_2()."
    )


class RadiationStateWrites(BaseModel):
    """MDTState fields that the radiation SA node writes."""

    sa_outputs: List[dict] = Field(
        description=(
            "Appended via operator.add reducer. Entry format: "
            '{"agent": "radiation-oncology-specialist", "output": <RadiationOutput dict>}.'
        )
    )
    messages: List[object] = Field(
        description=(
            "Appended via add_messages reducer. The SA writes one AIMessage "
            "containing the serialised RadiationOutput JSON. "
            'name="radiation-oncology-specialist".'
        )
    )
