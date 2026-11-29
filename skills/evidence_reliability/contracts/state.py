from typing import TypedDict

class ReliabilityContext(TypedDict, total=False):
    evidence_handoff_version: str
    receipt_run_id: str
    contract_version: str
    payload_version: str
