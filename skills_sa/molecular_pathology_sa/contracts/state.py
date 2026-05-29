"""
contracts/state.py — Molecular Pathology SA State Contract

Defines which MDTState fields the molecular_pathology_sa's orchestrator node
reads and writes. This is documentation; the actual state class is
MDTState in core/v9_state.py.
"""

from typing import List, Optional
from pydantic import BaseModel, Field


class MolecularPathologyStateReads(BaseModel):
    """MDTState fields that the molecular_pathology_sa node reads."""

    patient_input: str = Field(
        description=(
            "Raw patient record text (authoritative source). "
            "Used to extract molecular findings (NGS/IHC/FISH/PCR results) "
            "and determine whether explicit biomarkers are present."
        )
    )
    sa_outputs: List[dict] = Field(
        description=(
            "Stage 1 SA outputs already in state. "
            "The molecular pathology node may read the imaging-specialist entry "
            "for tumor type context, but does NOT depend on it for biomarker interpretation."
        )
    )


class MolecularPathologyStateWrites(BaseModel):
    """MDTState fields that the molecular_pathology_sa node writes."""

    sa_outputs: List[dict] = Field(
        description=(
            "Appended via operator.add reducer. Entry format: "
            '{"agent": "molecular-pathology-specialist", "output": <MolecularOutput dict>}. '
            "Contains oncokb_evidence_level, variant_details, further_testing_required, "
            "testing_priority, molecular_citations, kdp_votes, and decision_confidence."
        )
    )
    messages: List[object] = Field(
        description=(
            "Appended via add_messages reducer. The SA writes one AIMessage "
            "containing the serialised MolecularOutput JSON. "
            'name="molecular-pathology-specialist".'
        )
    )
