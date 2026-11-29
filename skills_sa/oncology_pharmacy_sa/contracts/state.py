"""State additions use append-only receipt lists and latest validation snapshot."""
from typing import TypedDict


class PharmacyState(TypedDict, total=False):
    evidence_receipts: list[dict]
    pharmacy_context_sha256: str
    workflow_validation: dict
