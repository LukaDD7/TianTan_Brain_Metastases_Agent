"""node_debate — Pydantic schemas for debate turn output."""
from typing import List, Optional
from pydantic import BaseModel, Field


class DebateTurn(BaseModel):
    """One SA's response during a single debate round."""
    agent: str = Field(description="The SA that is responding.")
    kdp_id: str = Field(description="The KDP under dispute.")
    round_num: int = Field(description="Debate round number (1 or 2).")
    original_option: str = Field(description="The minority option this SA originally held.")
    revised_option: str = Field(
        description=(
            "The SA's position after reconsidering. "
            "Set to the same value as original_option if the SA maintains its position."
        )
    )
    justification: str = Field(description="Clinical justification for the revised or maintained position.")
    position_changed: bool = Field(
        description="True if revised_option differs from original_option."
    )
