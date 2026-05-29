"""Input contract for clinical_evidence_retrieval."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

TumorContext = Literal[
    "nsclc_oncogene",
    "nsclc_non_og",
    "melanoma",
    "breast",
    "colorectal",
    "ovarian",
    "gastric",
    "cns_general",
]

Intent = Literal[
    "recommendation",
    "dose",
    "diagnostic",
    "pk_data",
    "trial_efficacy",
    "gene_variant",
]


class SearchEvidenceInput(BaseModel):
    """Flat, scalar-only LLM-facing input (develop-skill Rule 2)."""

    query: str = Field(..., description="Clinical query string. Must be non-empty after strip.")
    tumor_context: TumorContext = Field(..., description="One of the eight fixed scope keys.")
    intent: Intent = Field(..., description="What kind of evidence is being sought.")
    max_results: int = Field(5, ge=1, le=25, description="Cap on returned hits.")

    @field_validator("query")
    @classmethod
    def _non_empty_query(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("query must not be empty or whitespace-only")
        return v


class ScopeSpec(BaseModel):
    """Per-SA scope, closed over at tool-registration time.

    Maps each `TumorContext` the SA is allowed to ask about to a boolean.
    A scope of {"melanoma": True} means the SA cannot retrieve anything
    when `tumor_context != "melanoma"`.
    """

    allowed: dict[str, bool] = Field(
        default_factory=dict,
        description="Mapping from TumorContext value to allowance flag.",
    )

    def permits(self, tumor_context: str) -> bool:
        return bool(self.allowed.get(tumor_context, False))
