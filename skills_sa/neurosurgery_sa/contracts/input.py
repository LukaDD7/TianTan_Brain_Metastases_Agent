"""
contracts/input.py — Neurosurgery SA Input Contract

Defines what neurosurgery_sa receives from the MDT orchestrator
after Stage 1 diagnostic agents have completed.
"""

from typing import Optional
from pydantic import BaseModel, Field


class NeurosurgeryInput(BaseModel):
    """Input contract for the neurosurgery SA.

    The orchestrator provides both the raw patient record and the
    structured imaging-specialist output so the SA does not need to
    re-read stale sandbox files.
    """

    patient_input: str = Field(
        description=(
            "Raw unstructured patient medical record text. "
            "This is the authoritative source — it overrides any stale "
            "workspace/sandbox intermediate files."
        )
    )
    imaging_summary: Optional[str] = Field(
        default=None,
        description=(
            "JSON-serialised summary of the imaging-specialist Stage 1 output. "
            "Includes at minimum: midline_shift (bool), max_lesion_diameter_cm (float|null), "
            "lesion_count (int|null), and lesion_locations (list of str)."
        ),
    )
    current_medications: Optional[str] = Field(
        default=None,
        description=(
            "Comma-separated list of current patient medications relevant to "
            "perioperative management (e.g., 'aspirin, erlotinib, dexamethasone'). "
            "Extracted from patient_input by the orchestrator if available."
        ),
    )
