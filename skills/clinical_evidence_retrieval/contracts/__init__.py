"""Contracts package for clinical_evidence_retrieval."""
from .input import Intent, ScopeSpec, SearchEvidenceInput, TumorContext
from .output import (
    EvidenceHit,
    Provenance,
    SearchEvidenceResult,
    StopSignal,
    Tier,
)
from .state import ScopeBinding

__all__ = [
    "Intent",
    "ScopeSpec",
    "SearchEvidenceInput",
    "TumorContext",
    "EvidenceHit",
    "Provenance",
    "SearchEvidenceResult",
    "StopSignal",
    "Tier",
    "ScopeBinding",
]
