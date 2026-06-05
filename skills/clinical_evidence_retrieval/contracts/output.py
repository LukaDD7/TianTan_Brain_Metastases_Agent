"""Output contract for clinical_evidence_retrieval."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Tier = Literal["practice", "review"]
StopReason = Literal[
    "out_of_scope",
    "no_hits",
    "too_many_hits",
    "empty_query",
]


class Provenance(BaseModel):
    """Where a hit came from. Auditor uses these for log-inspection."""

    corpus_id: str = Field(..., description="Stable corpus key from CORPUS catalog.")
    path: str = Field(..., description="Absolute path of the .md file read.")
    line_range: tuple[int, int] = Field(
        ...,
        description="1-indexed inclusive (start, end) line numbers of the hit window.",
    )
    tier_hit: Tier = Field(..., description="Which tier the hit was found in.")


class EvidenceHit(BaseModel):
    """A single substring hit with its provenance."""

    text: str = Field(..., description="Raw text window around the substring match.")
    provenance: Provenance


class StopSignal(BaseModel):
    """Typed retrieval stop: refine query, choose another source, or hand off."""

    reason: StopReason
    message: str
    route_to: str | None = Field(
        None,
        description="Name of sibling skill the caller should invoke instead.",
    )


class SearchEvidenceResult(BaseModel):
    """Structured result; serialised to JSON string for the LLM."""

    hits: list[EvidenceHit] = Field(default_factory=list)
    stop: StopSignal | None = None
    tier_searched: list[Tier] = Field(default_factory=list)
    corpora_searched: list[str] = Field(default_factory=list)
