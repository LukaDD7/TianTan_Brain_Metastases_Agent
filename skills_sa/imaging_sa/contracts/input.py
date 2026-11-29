"""
skills_sa/imaging_sa/contracts/input.py

Input contract for the imaging_sa skill.
Populated from MDTState["patient_input"] before dispatch_stage_1 fires.
"""

from typing import Optional
from pydantic import BaseModel, Field


class PatientInput(BaseModel):
    """Input to the Neuroradiology Specialist SA.

    Both fields are sourced from MDTState["patient_input"] which is set by the
    orchestrator from user-supplied data before the triage node runs.
    """

    patient_text: str = Field(
        description=(
            "Raw clinical text, pasted imaging report, or free-form description of "
            "the patient's brain imaging findings. May be in Chinese or English. "
            "The imaging SA reads this as its primary evidence source."
        )
    )

    pdf_path: Optional[str] = Field(
        default=None,
        description=(
            "Absolute or project-relative path to an MRI/CT report PDF. "
            "When provided, the imaging SA MAY invoke pdf-inspector to extract "
            "parameters that are absent or ambiguous in patient_text. "
            "If None, the SA relies solely on patient_text."
        )
    )
