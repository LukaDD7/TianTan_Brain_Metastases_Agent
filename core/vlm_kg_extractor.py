"""
core/vlm_kg_extractor.py — VLM-to-KG extraction adapter (stub for WP-7)

Extracts guideline decision paths from images/PDFs via VLM,
converts raw text into KGTriple objects for GuidelineKG storage.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any

from core.guideline_kg import KGNode, KGEdge, KGTriple

__all__ = ["VLMExtractionResult", "VLMKGExtractor"]


@dataclass
class VLMExtractionResult:
    triples: list[KGTriple]
    raw_response: str
    confidence: float
    source_doc: str
    source_page: int | None
    query_hash: str
    warnings: list[str] = field(default_factory=list)


def _node_id(label: str, source_doc: str, page: int | None) -> str:
    key = f"{source_doc}:{page}:{label}"
    return hashlib.sha256(key.encode()).hexdigest()[:16]


class VLMKGExtractor:
    """
    Wraps a VLM call to extract KG triples from a guideline image/page.

    In production, `vlm_client` is the AzureOpenAI / DashScope client from
    `utils.llm_factory.get_vlm_client()`. The stub implementation returns
    an empty extraction so the KG-miss path falls through correctly.
    """

    def __init__(self, vlm_client: Any | None = None) -> None:
        self._client = vlm_client

    def extract(
        self,
        *,
        image_ref: str,
        query: str,
        source_doc: str = "",
        source_page: int | None = None,
        confidence_floor: float = 0.6,
    ) -> VLMExtractionResult:
        """
        Call VLM to extract decision-path triples relevant to `query`.

        Args:
            image_ref  : URL or local path to the guideline image/page
            query      : clinical question driving the extraction
            source_doc : guideline document identifier (e.g. "NCCN_CNS_2024")
            source_page: page number within the document
            confidence_floor: minimum confidence to include a triple

        Returns:
            VLMExtractionResult with extracted triples and provenance.
        """
        qhash = hashlib.sha256(query.encode()).hexdigest()[:16]

        if self._client is None:
            return VLMExtractionResult(
                triples=[],
                raw_response="[VLM client not configured]",
                confidence=0.0,
                source_doc=source_doc,
                source_page=source_page,
                query_hash=qhash,
                warnings=["vlm_client is None — extraction skipped"],
            )

        try:
            raw = self._call_vlm(image_ref, query)
            triples = self._parse_response(raw, source_doc, source_page, confidence_floor)
            avg_conf = (
                sum(t.node.confidence for t in triples) / len(triples)
                if triples else 0.0
            )
            return VLMExtractionResult(
                triples=triples,
                raw_response=raw,
                confidence=avg_conf,
                source_doc=source_doc,
                source_page=source_page,
                query_hash=qhash,
            )
        except Exception as exc:
            return VLMExtractionResult(
                triples=[],
                raw_response="",
                confidence=0.0,
                source_doc=source_doc,
                source_page=source_page,
                query_hash=qhash,
                warnings=[f"VLM extraction error: {exc}"],
            )

    def _call_vlm(self, image_ref: str, query: str) -> str:
        """Invoke the underlying VLM client (OpenAI-compatible vision API)."""
        messages = [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": image_ref}},
                    {
                        "type": "text",
                        "text": (
                            f"Extract clinical decision-path triples relevant to: {query}\n"
                            "Format each triple as: [node_type] label | [edge_type] | [node_type] target_label\n"
                            "Assign confidence 0.0-1.0 to each triple."
                        ),
                    },
                ],
            }
        ]
        response = self._client.chat.completions.create(
            model="gpt-4o-mini",
            messages=messages,
            max_tokens=1024,
        )
        return response.choices[0].message.content or ""

    def _parse_response(
        self,
        raw: str,
        source_doc: str,
        source_page: int | None,
        confidence_floor: float,
    ) -> list[KGTriple]:
        """
        Parse VLM free-text response into KGTriple objects.
        Format: [NodeType] label | [EdgeType] | [NodeType] target  (confidence: X.X)
        """
        triples: list[KGTriple] = []
        for line in raw.splitlines():
            line = line.strip()
            if "|" not in line:
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 3:
                continue
            try:
                src_label = parts[0].split("]")[-1].strip() if "]" in parts[0] else parts[0]
                edge_type = parts[1].split("]")[-1].strip() if "]" in parts[1] else "LEADS_TO"
                tgt_label = parts[2].split("]")[-1].strip() if "]" in parts[2] else parts[2]
                conf_str = line.split("confidence:")[-1].strip() if "confidence:" in line else "0.7"
                try:
                    conf = float(conf_str.split()[0])
                except ValueError:
                    conf = 0.7
                if conf < confidence_floor:
                    continue
                src_node = KGNode(
                    node_id=_node_id(src_label, source_doc, source_page),
                    node_type="Decision",
                    label=src_label,
                    confidence=conf,
                    source_doc=source_doc,
                    source_page=source_page,
                )
                tgt_node = KGNode(
                    node_id=_node_id(tgt_label, source_doc, source_page),
                    node_type="Treatment",
                    label=tgt_label,
                    confidence=conf,
                    source_doc=source_doc,
                    source_page=source_page,
                )
                edge = KGEdge(
                    edge_type=edge_type if edge_type in {
                        "LEADS_TO", "REQUIRES", "CONTRAINDICATES", "SUPPORTED_BY",
                        "HAS_FOOTNOTE", "FOLLOWS", "UPDATES", "CONFLICTS_WITH",
                    } else "LEADS_TO",
                    source_id=src_node.node_id,
                    target_id=tgt_node.node_id,
                )
                triples.append(KGTriple(node=src_node, edges=[edge]))
            except Exception:
                continue
        return triples
