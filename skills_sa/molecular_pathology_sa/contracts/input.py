"""
contracts/input.py — Molecular Pathology SA Input Contract

Defines what molecular_pathology_sa receives from the MDT orchestrator
when dispatched via dispatch_stage_1 (needs_molecular_testing == True).
"""

from typing import Optional
from pydantic import BaseModel, Field


class PatientInput(BaseModel):
    """Input contract for the molecular_pathology_sa.

    The orchestrator provides both the raw patient record and an optional
    pre-extracted NGS/IHC report text so the SA does not need to re-read
    stale sandbox files.
    """

    patient_text: str = Field(
        description=(
            "Raw unstructured patient medical record text. "
            "Authoritative source — overrides any stale workspace/sandbox files. "
            "Must contain explicit molecular results (NGS/IHC/FISH/PCR findings or "
            "specific gene+alteration/fusion/amplification/deletion) to justify "
            "OncoKB queries. Absence of explicit results → output uncertainty fields."
        )
    )
    ngs_report_text: Optional[str] = Field(
        default=None,
        description=(
            "Structured or free-text NGS/IHC/FISH/PCR report, if separately supplied "
            "by the ordering clinician or pre-processing pipeline. "
            "When present, takes precedence over extracting molecular results from "
            "patient_text alone. Expected format: plain text or JSON string."
        ),
    )
