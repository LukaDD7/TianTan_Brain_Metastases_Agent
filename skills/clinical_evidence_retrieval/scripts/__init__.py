"""Public surface for clinical_evidence_retrieval."""
from .corpus_catalog import CORPUS, CorpusEntry, by_scope, by_tier
from .search_evidence import (
    fetch_evidence_passage,
    list_evidence_corpora,
    make_fetch_evidence_passage_tool,
    make_list_evidence_corpora_tool,
    make_search_evidence_tool,
    search_evidence,
)

__all__ = [
    "CORPUS",
    "CorpusEntry",
    "by_scope",
    "by_tier",
    "fetch_evidence_passage",
    "list_evidence_corpora",
    "make_fetch_evidence_passage_tool",
    "make_list_evidence_corpora_tool",
    "make_search_evidence_tool",
    "search_evidence",
]
