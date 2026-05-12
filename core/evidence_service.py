"""
core/evidence_service.py — WP-7 · Evidence KG / VLM Service Boundary

KG-first, VLM-fallback evidence extraction.
Agents and harness tools call this instead of invoking VLM directly.

Public API:
    EvidenceService.query_decision_path(query, context) -> list[CitedClaimCandidate]
    EvidenceService.ingest(image_ref, query, context)   -> VLMExtractionResult

Idempotency key: case_id:agent_name:guideline_doc:page:query_hash
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.guideline_kg import GuidelineKG, KGHit, KGTriple
from core.vlm_kg_extractor import VLMKGExtractor, VLMExtractionResult

__all__ = [
    "CitedClaimCandidate",
    "EvidenceService",
]

# KG confidence threshold — hits below this fall through to VLM
_KG_HIT_THRESHOLD = 0.8


@dataclass
class CitedClaimCandidate:
    """A single evidence claim candidate returned by EvidenceService."""
    claim_text: str
    source: str                         # "kg_cache" | "vlm_extraction"
    guideline_doc: str
    page: int | None
    confidence: float
    provenance: dict[str, Any] = field(default_factory=dict)
    idempotency_key: str = ""
    warnings: list[str] = field(default_factory=list)


def _make_idempotency_key(
    case_id: str,
    agent_name: str,
    guideline_doc: str,
    page: int | None,
    query: str,
) -> str:
    query_hash = hashlib.sha256(query.encode()).hexdigest()[:8]
    return f"{case_id}:{agent_name}:{guideline_doc}:{page}:{query_hash}"


def _triples_to_claims(
    triples: list[KGTriple],
    source: str,
    guideline_doc: str,
    page: int | None,
    idempotency_key: str,
) -> list[CitedClaimCandidate]:
    claims: list[CitedClaimCandidate] = []
    for triple in triples:
        node = triple.node
        claim_text = node.label
        for edge in triple.edges:
            claim_text += f" [{edge.edge_type}] (see {guideline_doc} p.{page})"
        claims.append(
            CitedClaimCandidate(
                claim_text=claim_text,
                source=source,
                guideline_doc=guideline_doc,
                page=page,
                confidence=node.confidence,
                provenance={
                    "node_id": node.node_id,
                    "node_type": node.node_type,
                    "edges": [{"edge_type": e.edge_type, "target": e.target_id} for e in triple.edges],
                },
                idempotency_key=idempotency_key,
            )
        )
    return claims


class EvidenceService:
    """
    KG-first / VLM-fallback evidence extraction service.

    Args:
        kg           : GuidelineKG instance (shared across agents)
        vlm_extractor: VLMKGExtractor instance
        kg_threshold : minimum KG hit confidence to skip VLM (default 0.8)
    """

    def __init__(
        self,
        kg: GuidelineKG | None = None,
        vlm_extractor: VLMKGExtractor | None = None,
        kg_threshold: float = _KG_HIT_THRESHOLD,
    ) -> None:
        self._kg = kg or GuidelineKG()
        self._vlm = vlm_extractor or VLMKGExtractor()
        self._threshold = kg_threshold

    # ------------------------------------------------------------------
    # Primary query API
    # ------------------------------------------------------------------

    def query_decision_path(
        self,
        query: str,
        context: dict[str, Any],
    ) -> list[CitedClaimCandidate]:
        """
        Return CitedClaimCandidate list for the given clinical query.

        Algorithm:
          1. Build idempotency key
          2. Query KG — if hit ≥ threshold, return source="kg_cache"
          3. On miss, call VLM extraction
          4. Write extraction results into KG for future cache hits
          5. Return source="vlm_extraction"

        Context keys (optional):
            case_id      : str
            agent_name   : str
            guideline_doc: str  (e.g. "NCCN_CNS_2024")
            page         : int
            image_ref    : str  (URL or path for VLM call)
        """
        case_id = context.get("case_id", "unknown")
        agent_name = context.get("agent_name", "unknown")
        guideline_doc = context.get("guideline_doc", "")
        page = context.get("page")
        image_ref = context.get("image_ref", "")

        ikey = _make_idempotency_key(case_id, agent_name, guideline_doc, page, query)

        # 1. KG lookup
        hit: KGHit | None = self._kg.query(query, threshold=self._threshold)
        if hit and hit.triples:
            return _triples_to_claims(
                hit.triples,
                source="kg_cache",
                guideline_doc=guideline_doc,
                page=page,
                idempotency_key=ikey,
            )

        # 2. VLM extraction on miss
        if not image_ref:
            return [
                CitedClaimCandidate(
                    claim_text="[Evidence not available — no image_ref provided]",
                    source="not_available",
                    guideline_doc=guideline_doc,
                    page=page,
                    confidence=0.0,
                    idempotency_key=ikey,
                    warnings=["image_ref missing in context"],
                )
            ]

        extraction: VLMExtractionResult = self._vlm.extract(
            image_ref=image_ref,
            query=query,
            source_doc=guideline_doc,
            source_page=page,
        )

        # 3. Write into KG for future hits
        for triple in extraction.triples:
            self._kg.update(triple, query_text=query)

        if not extraction.triples:
            return [
                CitedClaimCandidate(
                    claim_text="[Evidence extraction returned no triples]",
                    source="vlm_extraction",
                    guideline_doc=guideline_doc,
                    page=page,
                    confidence=0.0,
                    idempotency_key=ikey,
                    warnings=extraction.warnings,
                )
            ]

        return _triples_to_claims(
            extraction.triples,
            source="vlm_extraction",
            guideline_doc=guideline_doc,
            page=page,
            idempotency_key=ikey,
        )

    # ------------------------------------------------------------------
    # Ingest API (explicit write path, e.g. after audit promotion)
    # ------------------------------------------------------------------

    def ingest(
        self,
        image_ref: str,
        query: str,
        context: dict[str, Any],
    ) -> VLMExtractionResult:
        """
        Force a VLM extraction and write results to KG regardless of cache state.
        Used by the offline promotion pipeline (WP-8) after clinical review.
        """
        guideline_doc = context.get("guideline_doc", "")
        page = context.get("page")

        result = self._vlm.extract(
            image_ref=image_ref,
            query=query,
            source_doc=guideline_doc,
            source_page=page,
        )
        for triple in result.triples:
            self._kg.update(triple, query_text=query)
        return result

    # ------------------------------------------------------------------
    # Observability helpers
    # ------------------------------------------------------------------

    @property
    def kg_node_count(self) -> int:
        return self._kg.node_count()

    @property
    def kg_edge_count(self) -> int:
        return self._kg.edge_count()
