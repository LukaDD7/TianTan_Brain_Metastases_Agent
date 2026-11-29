"""
Gate 3 — Input Contract
nodes/node_cross_validate/contracts/input.py

Describes the data that node_cross_validate reads from MDTState.
"""

from typing import Any, Dict, List, TypedDict


class SAEntry(TypedDict):
    """A single SubAgent output record as stored in state["sa_outputs"]."""

    agent: str
    """
    Canonical agent name. Must be one of:
      - "imaging-specialist"
      - "primary-oncology-specialist"
      - "neurosurgery-specialist"
      - "radiation-oncology-specialist"
      - "molecular-pathology-specialist"
    """

    output: Dict[str, Any]
    """
    The structured output dict produced by the SubAgent.
    node_cross_validate reads the following fields (by rule):

    CR-001 (lesion_count_consistency):
      imaging-specialist.lesion_count: int | None

    CR-002 (surgery_radiation_mutual_exclusion):
      neurosurgery-specialist.surgical_urgency: str  ("emergency" | "elective" | "watchful_wait" | ...)
      radiation-oncology-specialist.radiation_modality: str  ("SRS" | "WBRT" | "Hippocampal-sparing WBRT" | ...)

    CR-003 (treatment_line_consistency):
      primary-oncology-specialist.treatment_line: int
      neurosurgery-specialist.surgical_rationale: List[str | Dict]
      neurosurgery-specialist.kdp_votes: List[Dict]   # {kdp_id, chosen_option}
      radiation-oncology-specialist.kdp_votes: List[Dict]
      primary-oncology-specialist.kdp_votes: List[Dict]
      imaging-specialist.midline_shift: bool
      imaging-specialist.mass_effect_level: str  ("none" | "mild" | "moderate" | "severe")

    CR-004 (mutation_drug_alignment):
      molecular-pathology-specialist.oncokb_evidence_level: str  ("LEVEL_R1" | "LEVEL_R2" | "R1" | "R2" | ...)
      molecular-pathology-specialist.variant_details: List[str]
      primary-oncology-specialist.recommended_systemic_drug: str

    CR-005 (emergency_response):
      imaging-specialist.midline_shift: bool
      imaging-specialist.mass_effect_level: str
      neurosurgery-specialist.surgical_urgency: str
    """


# The actual field read from state
NodeInput = List[SAEntry]
"""
state["sa_outputs"] is a List[SAEntry].

Missing entries: if an agent is absent from the list, the corresponding CR
rules return (True, "No data to validate") — fail-open behaviour.

Empty list: safe — all 5 rules pass with "No data" messages, conflicts_detected == 0.
"""
