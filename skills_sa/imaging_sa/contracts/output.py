"""
skills_sa/imaging_sa/contracts/output.py

Output contract for the imaging_sa skill.
Re-exports ImagingOutput from the canonical schema location so that other
modules can import from here without a direct dependency on v6_expert_schemas.
"""

# ImagingOutput is defined in schemas/v6_expert_schemas.py (lines 151-186).
# We import and re-export it here so the skill's contract is self-contained.
from schemas.v6_expert_schemas import ImagingOutput  # noqa: F401

__all__ = ["ImagingOutput"]
