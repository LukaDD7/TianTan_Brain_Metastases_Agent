"""
core/guideline_kg.py — Guideline Knowledge Graph (stub for WP-7)

Stores verified guideline decision paths as nodes/edges.
In production this will be backed by a graph database or SQLite.
The EvidenceService calls this as the KG-first lookup layer.

Node types : Decision, Treatment, Condition, Evidence, Footnote
Edge types  : LEADS_TO, REQUIRES, CONTRAINDICATES, SUPPORTED_BY,
              HAS_FOOTNOTE, FOLLOWS, UPDATES, CONFLICTS_WITH
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

__all__ = [
    "KGNode",
    "KGEdge",
    "KGTriple",
    "KGHit",
    "GuidelineKG",
]

_NODE_TYPES = frozenset(
    {"Decision", "Treatment", "Condition", "Evidence", "Footnote"}
)
_EDGE_TYPES = frozenset(
    {
        "LEADS_TO", "REQUIRES", "CONTRAINDICATES", "SUPPORTED_BY",
        "HAS_FOOTNOTE", "FOLLOWS", "UPDATES", "CONFLICTS_WITH",
    }
)


@dataclass
class KGNode:
    node_id: str
    node_type: str          # one of _NODE_TYPES
    label: str
    attributes: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    source_doc: str = ""
    source_page: int | None = None


@dataclass
class KGEdge:
    edge_type: str          # one of _EDGE_TYPES
    source_id: str
    target_id: str
    attributes: dict[str, Any] = field(default_factory=dict)


@dataclass
class KGTriple:
    node: KGNode
    edges: list[KGEdge] = field(default_factory=list)


@dataclass
class KGHit:
    triples: list[KGTriple]
    query_hash: str
    source: str = "kg_cache"
    confidence: float = 1.0


def _query_hash(query_text: str) -> str:
    return hashlib.sha256(query_text.encode()).hexdigest()[:16]


class GuidelineKG:
    """
    In-memory KG store with optional JSON persistence.
    Production backend can replace this with a graph DB adapter.
    """

    def __init__(self, store_path: Path | None = None) -> None:
        self._nodes: dict[str, KGNode] = {}
        self._edges: list[KGEdge] = []
        self._query_cache: dict[str, list[KGTriple]] = {}
        self._store_path = store_path
        if store_path and store_path.exists():
            self._load(store_path)

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def query(
        self,
        query_text: str,
        threshold: float = 0.8,
    ) -> KGHit | None:
        """
        Look up cached decision path for query_text.
        Returns KGHit if cached confidence ≥ threshold, else None.
        """
        qh = _query_hash(query_text)
        triples = self._query_cache.get(qh)
        if not triples:
            return None
        avg_confidence = (
            sum(t.node.confidence for t in triples) / len(triples)
            if triples else 0.0
        )
        if avg_confidence < threshold:
            return None
        return KGHit(triples=triples, query_hash=qh, confidence=avg_confidence)

    # ------------------------------------------------------------------
    # Update
    # ------------------------------------------------------------------

    def update(self, triple: KGTriple, query_text: str | None = None) -> None:
        """
        Store a triple (node + edges) into the KG.
        Optionally associate it with a query_text for future cache hits.
        """
        self._nodes[triple.node.node_id] = triple.node
        self._edges.extend(triple.edges)
        if query_text:
            qh = _query_hash(query_text)
            existing = self._query_cache.setdefault(qh, [])
            existing.append(triple)
        if self._store_path:
            self._persist(self._store_path)

    def node_count(self) -> int:
        return len(self._nodes)

    def edge_count(self) -> int:
        return len(self._edges)

    # ------------------------------------------------------------------
    # Persistence (simple JSON — replace with DB adapter in production)
    # ------------------------------------------------------------------

    def _persist(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "nodes": [
                {
                    "node_id": n.node_id,
                    "node_type": n.node_type,
                    "label": n.label,
                    "attributes": n.attributes,
                    "confidence": n.confidence,
                    "source_doc": n.source_doc,
                    "source_page": n.source_page,
                }
                for n in self._nodes.values()
            ],
            "edges": [
                {
                    "edge_type": e.edge_type,
                    "source_id": e.source_id,
                    "target_id": e.target_id,
                    "attributes": e.attributes,
                }
                for e in self._edges
            ],
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def _load(self, path: Path) -> None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for n in data.get("nodes", []):
                self._nodes[n["node_id"]] = KGNode(**n)
            for e in data.get("edges", []):
                self._edges.append(KGEdge(**e))
        except Exception:
            pass  # corrupt store — start fresh
