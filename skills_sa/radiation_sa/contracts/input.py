"""
contracts/input.py — Radiation SA Input Contract

Defines what radiation_sa receives from the MDT orchestrator after
Stage 1 diagnostic agents (imaging-specialist, primary-oncology-specialist)
have completed.
"""

from typing import Optional
from pydantic import BaseModel, Field


class RadiationInput(BaseModel):
    """Input contract for the radiation SA.

    The orchestrator provides the raw patient record, imaging summary,
    and primary-oncology histology output so the SA can make radiobiology
    assessments without re-reading stale sandbox files.
    """

    patient_input: str = Field(
        description=(
            "Raw unstructured patient medical record text. "
            "Authoritative source — overrides any stale workspace/sandbox files."
        )
    )
    imaging_summary: Optional[str] = Field(
        default=None,
        description=(
            "JSON-serialised summary from imaging-specialist Stage 1 output. "
            "Must include: lesion_count (int), max_lesion_diameter_cm (float), "
            "midline_shift (bool), lesion_locations (list of str)."
        ),
    )
    histology_summary: Optional[str] = Field(
        default=None,
        description=(
            "JSON-serialised summary from primary-oncology-specialist Stage 1 output. "
            "Must include: primary_cancer_type (str), is_radioresistant (bool, if known), "
            "egfr_alk_status (str), braf_status (str if melanoma)."
        ),
    )
    nccn_cns_path: Optional[str] = Field(
        default="workspace/sandbox/NCCN_CNS.md",
        description=(
            "Path to the pre-parsed NCCN CNS guideline file for grep-based "
            "dose lookup. Defaults to the standard sandbox location."
        ),
    )
