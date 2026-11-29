from pydantic import BaseModel, Field

class BindingFinding(BaseModel):
    claim_id: str
    reason: str
    owner: str
    recovery: str

class ReceiptEnvelope(BaseModel):
    handoff_version: str = '1.0.0'
    receipt_handle: str
    evidence_receipt_id: str
    status: str
    available_sections: list[str] = Field(default_factory=list)
    clinical_approval: bool = False
