"""
contracts/state.py — Neurosurgery SA State Contract

Defines which MDTState fields the neurosurgery SA's orchestrator node
reads and writes. This is documentation; the actual state class is
MDTState in core/v9_state.py.
"""

from typing import List, Optional
from pydantic import BaseModel, Field


class NeurosurgeryStateReads(BaseModel):
    """MDTState fields that the neurosurgery SA node reads."""

    patient_input: str = Field(description="Raw patient record text (authoritative source).")
    sa_outputs: List[dict] = Field(
        description=(
            "Stage 1 SA outputs already in state. The neurosurgery node reads "
            "the imaging-specialist entry to extract midline_shift, "
            "max_lesion_diameter_cm, and lesion_count."
        )
    )
    stage_2_agents: List[str] = Field(
        description="List of Stage 2 therapeutic agents dispatched via dispatch_stage_2()."
    )


class NeurosurgeryStateWrites(BaseModel):
    """MDTState fields that the neurosurgery SA node writes."""

    sa_outputs: List[dict] = Field(
        description=(
            "Appended via operator.add reducer. Entry format: "
            '{"agent": "neurosurgery-specialist", "output": <NeurosurgeryOutput dict>}.'
        )
    )
    messages: List[object] = Field(
        description=(
            "Appended via add_messages reducer. The SA writes one AIMessage "
            "containing the serialised NeurosurgeryOutput JSON. "
            'name="neurosurgery-specialist".'
        )
    )
