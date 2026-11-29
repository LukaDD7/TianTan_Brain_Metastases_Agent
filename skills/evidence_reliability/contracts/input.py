from pydantic import BaseModel

class ReceiptQuery(BaseModel):
    tool_name: str = ''
    drug_name: str = ''
    status: str = ''
    max_results: int = 20
