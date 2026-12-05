from __future__ import annotations

import hashlib
import json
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
    RetrievalStep,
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

    def _next_id(self) -> str:
        return f"E{len(self._items) + 1:04d}"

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
            id=self._next_id(),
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
        key = query.model_dump(exclude={"intent"})
        key["query"] = " ".join(query.query.casefold().split())
        normalized = json.dumps(key, sort_keys=True)
        if normalized in seen_queries:
            duplicated_queries += 1
            continue
        seen_queries.add(normalized)
        unique.append(query)

    def batches():
        scheduled = getattr(provider, "retrieve_scheduled", None)
        if scheduled:
            yield from scheduled(unique, budget=request_budget, clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff)
            return
        # Synthetic/simple providers retain their single counted-operation contract.
        for query in unique:
            start = len(request_budget.tool_operations)
            try:
                batch = provider.retrieve(
                    query, budget=request_budget,
                    clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff,
                )
            except Exception as exc:
                kind = "budget_exhausted" if isinstance(exc, BudgetExhausted) else "source_error"
                batch = RetrievalBatch(failures=[RetrievalFailure(query=query.query, kind=kind, error=f"{type(exc).__name__}: {exc}")])
            yield RetrievalStep(
                query=query.query, source_type=query.source_types[0], phase="baseline" if "guideline" in query.source_types else "external",
                planned_tool_calls=1, status="failed" if batch.failures else "completed" if batch.candidates else "no_results",
                reason="; ".join(f.error for f in batch.failures) or None,
                tool_operation_indices=list(range(start, len(request_budget.tool_operations))),
            ), batch

    plan = []
    for step, batch in batches():
        for failure in batch.failures:
            gaps.append(_gap_for_query(step.query, failure.error))
            failures.append(failure)
        if not batch.candidates and not batch.failures and step.status != "skipped":
            gaps.append(_gap_for_query(step.query, "未读取到可登记原文"))
        for candidate in batch.candidates:
            if knowledge_cutoff:
                from .dates import latest_date
                published = latest_date(candidate.publication_date)
                if published is None or published > latest_date(knowledge_cutoff):
                    failure = RetrievalFailure(
                        query=step.query, kind="time_boundary",
                        error="source excluded: publication date unknown or beyond knowledge_cutoff",
                    )
                    failures.append(failure)
                    gaps.append(_gap_for_query(step.query, failure.error))
                    step.status, step.reason = "partial", failure.error
                    continue
            item = registry.register(candidate)
            if item.id not in step.evidence_ids:
                step.evidence_ids.append(item.id)
        plan.append(step)

    return RetrievalResult(
        evidence=registry.items, gaps=gaps, failures=failures,
        tool_calls=len(request_budget.tool_operations),
        deduplicated_queries=duplicated_queries,
        deduplicated_sources=registry.duplicated_sources,
        deduplicated_reads=getattr(provider, "deduplicated_reads", 0),
        plan=plan,
    )
