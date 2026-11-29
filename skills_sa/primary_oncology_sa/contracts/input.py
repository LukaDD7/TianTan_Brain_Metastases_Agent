"""
contracts/input.py — Input contract for the Primary Oncology SA.

The orchestrator passes the patient record as a plain string via HumanMessage.
This dataclass formalises the expected structure so callers and tests can
reference it by name instead of passing raw strings.

Usage (orchestrator side):
    from skills_sa.primary_oncology_sa.contracts.input import PatientInput
    msg = HumanMessage(content=PatientInput(
        patient_text=state["patient_input"],
        primary_tumor_type=state.get("triage_flags", {}).get("primary_tumor_type"),
    ).to_prompt())
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class PatientInput:
    """Input to the Primary Oncology SubAgent.

    Attributes:
        patient_text:
            Full clinical record text as received from MDTState["patient_input"].
            This is the raw string the orchestrator injects as a HumanMessage.
            It must contain at minimum: chief complaint, prior treatment history,
            and any available pathology / molecular results.

        primary_tumor_type:
            Optional pre-inferred primary tumor type from the triage resolver.
            If provided, the SA should use this as a starting hint but must
            independently confirm or override it based on the clinical record.
            If None, the SA must infer the tumor type from patient_text and, if
            it cannot be determined, set primary_tumor_type="Unknown" in the
            output — this will trigger the MDT's biopsy/CUP pathway.
    """

    patient_text: str
    primary_tumor_type: Optional[str] = field(default=None)

    def to_prompt(self) -> str:
        """Format as a HumanMessage string for the deep-agent invocation."""
        hint = (
            f"\n\n[Triage hint] Pre-identified primary tumor type: {self.primary_tumor_type}"
            if self.primary_tumor_type
            else ""
        )
        return f"Please analyze this patient record:\n{self.patient_text}{hint}"
