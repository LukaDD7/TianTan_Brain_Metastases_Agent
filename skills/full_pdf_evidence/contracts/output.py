"""Machine-readable status, raw text and physical metadata, never clinical approval."""
from typing import TypedDict

class PageIdentity(TypedDict):
    corpus_id: str
    pdf_page: int
    source_sha256: str
    line_range: list[int]
    text_sha256: str

class RetrievalStatus(TypedDict):
    retrieval_mode: str
    semantic_status: str
    clinical_approval: bool
