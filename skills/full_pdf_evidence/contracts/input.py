"""Scalar public arguments; builder configuration is not an Agent tool."""
from dataclasses import dataclass

@dataclass(frozen=True)
class PageRequest:
    corpus_id: str
    pdf_page: int

@dataclass(frozen=True)
class RetrievalRequest:
    query: str
    corpus_id: str = ''
    max_results: int = 5
