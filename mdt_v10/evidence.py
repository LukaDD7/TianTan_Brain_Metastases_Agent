from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from typing import Protocol

from .llm import RequestBudget, BudgetExhausted
from .models import (
    DecisionGap,
    EvidenceCandidate,
    RetrievalBatch,
    EvidenceItem,
    RetrievalFailure,
    RetrievalQuery,
    RetrievalResult,
    RunConfig,
)


class EvidenceProvider(Protocol):
    def retrieve(
        self, query: RetrievalQuery, *, budget: RequestBudget,
        clinical_as_of: str | None, knowledge_cutoff: str | None,
    ) -> RetrievalBatch: ...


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
    *,
    clinical_as_of: str | None = None,
    knowledge_cutoff: str | None = None,
) -> RetrievalResult:
    request_budget = request_budget or RequestBudget(config)
    registry = EvidenceRegistry()
    gaps: list[DecisionGap] = []
    failures: list[RetrievalFailure] = []
    seen_queries: set[str] = set()
    unique = []
    duplicated_queries = 0
    for query in queries[:5]:
        normalized = " ".join(query.query.casefold().split())
        if normalized in seen_queries:
            duplicated_queries += 1
            continue
        seen_queries.add(normalized)
        unique.append(query)

    # All local questions run first so an external timeout cannot consume their budget.
    for local_pass in (True, False):
        for query in unique:
            source_types = [kind for kind in query.source_types if (kind == "guideline") == local_pass]
            if not source_types:
                continue
            planned = query.model_copy(update={"source_types": source_types})
            try:
                batch = provider.retrieve(
                    planned, budget=request_budget,
                    clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff,
                )
            except Exception as exc:
                kind = "budget_exhausted" if isinstance(exc, BudgetExhausted) else "source_error"
                batch = RetrievalBatch(failures=[RetrievalFailure(query=query.query, kind=kind, error=f"{type(exc).__name__}: {exc}")])
            for failure in batch.failures:
                gaps.append(_gap_for_query(query.query, failure.error))
                failures.append(failure)
            if not batch.candidates and not batch.failures:
                gaps.append(_gap_for_query(query.query, "未读取到可登记原文"))
            for candidate in batch.candidates:
                if knowledge_cutoff:
                    from .dates import latest_date
                    published = latest_date(candidate.publication_date)
                    if published is None or published > latest_date(knowledge_cutoff):
                        failure = RetrievalFailure(
                            query=query.query, kind="time_boundary",
                            error="source excluded: publication date unknown or beyond knowledge_cutoff",
                        )
                        failures.append(failure)
                        gaps.append(_gap_for_query(query.query, failure.error))
                        continue
                registry.register(candidate)

    return RetrievalResult(
        evidence=registry.items, gaps=gaps, failures=failures,
        tool_calls=len(request_budget.tool_operations),
        deduplicated_queries=duplicated_queries,
        deduplicated_sources=registry.duplicated_sources,
    )
