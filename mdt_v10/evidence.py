from __future__ import annotations

import hashlib
import time
from datetime import datetime, timezone
from typing import Protocol

from .llm import RequestBudget
from .models import (
    DecisionGap,
    EvidenceCandidate,
    EvidenceItem,
    RetrievalFailure,
    RetrievalQuery,
    RetrievalResult,
    RunConfig,
)


class EvidenceProvider(Protocol):
    def retrieve(
        self, query: RetrievalQuery, *, timeout_seconds: float
    ) -> list[EvidenceCandidate]: ...


class EvidenceRegistry:
    def __init__(self):
        self._items: list[EvidenceItem] = []
        self._keys: set[tuple[str, str, str]] = set()
        self.duplicated_sources = 0

    @property
    def items(self) -> list[EvidenceItem]:
        return list(self._items)

    def register(self, candidate: EvidenceCandidate) -> EvidenceItem:
        digest = hashlib.sha256(candidate.excerpt.encode("utf-8")).hexdigest()
        key = (candidate.source_type, candidate.locator.strip(), digest)
        if key in self._keys:
            self.duplicated_sources += 1
            return next(
                item
                for item in self._items
                if (item.source_type, item.locator.strip(), item.content_sha256) == key
            )
        item = EvidenceItem(
            id=f"E{len(self._items) + 1:04d}",
            **candidate.model_dump(),
            retrieved_at=datetime.now(timezone.utc).isoformat(),
            content_sha256=digest,
        )
        self._items.append(item)
        self._keys.add(key)
        return item


def _gap_for_query(query: str, outcome: str) -> DecisionGap:
    return DecisionGap(
        missing=f"检索问题“{query}”：{outcome}",
        responsible_role="MDT 临床团队",
        decision_affected="依赖该来源的诊疗判断需人工补充证据",
        if_available="取得真实原文后重新评估相应条件、疗效与风险，不将空结果解释为无治疗证据",
    )


def retrieve_once(
    queries: list[RetrievalQuery],
    provider: EvidenceProvider,
    config: RunConfig,
    request_budget: RequestBudget | None = None,
) -> RetrievalResult:
    request_budget = request_budget or RequestBudget(config)
    registry = EvidenceRegistry()
    gaps: list[DecisionGap] = []
    failures: list[RetrievalFailure] = []
    seen_queries: set[str] = set()
    duplicated_queries = 0
    tool_calls = 0

    for query in queries[:5]:
        normalized = " ".join(query.query.casefold().split())
        if normalized in seen_queries:
            duplicated_queries += 1
            continue
        seen_queries.add(normalized)
        if tool_calls >= config.max_tool_calls:
            failures.append(
                RetrievalFailure(query=query.query, error="tool call budget exhausted")
            )
            gaps.append(_gap_for_query(query.query, "检索预算已耗尽，未执行"))
            continue
        timeout = request_budget.remaining_seconds()
        if timeout <= 0:
            failures.append(
                RetrievalFailure(query=query.query, error="wall clock budget exhausted")
            )
            gaps.append(_gap_for_query(query.query, "运行时间预算已耗尽，未执行"))
            continue
        tool_calls += 1
        try:
            started = time.monotonic()
            candidates = provider.retrieve(query, timeout_seconds=timeout)
            if time.monotonic() - started > timeout:
                raise TimeoutError("evidence provider returned after its deadline")
            if not candidates:
                gaps.append(_gap_for_query(query.query, "未读取到可登记原文"))
                continue
            for candidate in candidates:
                registry.register(candidate)
        except Exception as exc:
            failures.append(RetrievalFailure(query=query.query, error=str(exc)))
            gaps.append(_gap_for_query(query.query, f"读取失败：{type(exc).__name__}"))

    return RetrievalResult(
        evidence=registry.items,
        gaps=gaps,
        failures=failures,
        tool_calls=tool_calls,
        deduplicated_queries=duplicated_queries,
        deduplicated_sources=registry.duplicated_sources,
    )
