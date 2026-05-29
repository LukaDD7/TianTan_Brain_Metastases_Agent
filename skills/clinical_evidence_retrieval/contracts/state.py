"""State contract for clinical_evidence_retrieval.

This skill is stateless from the LangGraph perspective: each call is a
pure function of its arguments plus on-disk corpora. The only
"state-shaped" object is the per-SA `ScopeBinding` snapshot created at
tool-registration time. It is recorded here so the auditor can prove
that the scope used during a call was the scope the SA was registered
with.
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from .input import ScopeSpec


class ScopeBinding(BaseModel):
    """Snapshot of a per-SA registration. Immutable after creation."""

    sa_name: str = Field(..., description="Subagent identifier, e.g. 'sa_radiation'.")
    scope: ScopeSpec = Field(..., description="The closed-over allowed scopes.")
    created_at_iso: str = Field(
        ...,
        description="ISO-8601 timestamp captured at registration. Audit-only.",
    )

    model_config = {"frozen": True}
