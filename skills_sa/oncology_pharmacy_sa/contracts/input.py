"""Pharmacy receives raw patient text plus explicitly derived latest context."""
from typing import TypedDict


class PharmacyInput(TypedDict):
    patient_input: str
    clinical_context: str
    review_context_sha256: str
    review_option_ids: list[str]
    evidence_receipts: list[dict]
