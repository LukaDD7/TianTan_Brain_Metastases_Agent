from __future__ import annotations

import json
from copy import deepcopy

from .models import (
    EvidenceCandidate,
    PreparationDraft,
    ProviderResponse,
    ReportDraft,
    RetrievalQuery,
    RetrievalBatch,
    RetrievalFailure,
    ReviewerOutput,
    TokenUsage,
)
from .review import SECTION_KEYS
from .llm import BudgetExhausted


def _payload(prompt: str):
    return json.JSONDecoder().raw_decode(prompt.rsplit("\n\n输入：\n", 1)[1])[0]


def _generation_fields(value):
    result = deepcopy(value)
    result.pop("warning_signals", None)
    for item in [*result.get("actions", []), *result.get("facts", [])]:
        item.pop("id", None)
    return result


class FakeLLMProvider:
    test_only = True
    """Deterministic engineering double; not a clinical model or provider."""

    def __init__(self):
        self.overrides: dict[str, list[object | Exception]] = {}

    def queue(self, stage: str, *responses: object | Exception):
        self.overrides.setdefault(stage, []).extend(responses)

    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        if self.overrides.get(stage):
            response = self.overrides[stage].pop(0)
            if isinstance(response, Exception):
                raise response
            return ProviderResponse(value=response, usage=TokenUsage(input_tokens=100, output_tokens=20))

        payload = _payload(prompt)
        if stage == "prepare":
            spans = payload["patient_spans"]
            first = spans[0]
            value = PreparationDraft(
                case_summary="合成病例工程测试准备结果",
                primary_cancer="合成原发肿瘤",
                disease_course=[first["text"]],
                intracranial_status="合成资料中的颅内情况，仅供链路测试",
                clinical_questions=["合成病例的局部治疗评估路径"],
                facts=[
                    {
                        "statement": first["text"],
                        "source_ids": [first["id"]],
                        "status": "observed",
                    }
                ],
                queries=[
                    {
                        "query": "synthetic brain metastases local therapy guidance",
                        "intent": "验证证据登记和引用链路",
                        "source_types": ["guideline"],
                    }
                ],
            )
        elif stage == "synthesize":
            prepared = payload["prepared"]
            evidence = payload["evidence"]
            source_ids = [item["id"] for item in payload["patient_spans"][:1]]
            evidence_ids = [item["id"] for item in evidence[:1]]
            actions = []
            if source_ids:
                actions.append(
                    {
                        "domain": "testing",
                        "intent": "defer",
                        "intervention": "由临床团队核对合成资料并决定后续评估",
                        "rationale": "该合成行动仅验证结构链路，不构成临床建议",
                        "urgency": "undetermined",
                        "patient_source_ids": source_ids,
                        "evidence_ids": evidence_ids,
                        "prerequisites": ["真实医生审阅"],
                        "parameters": [],
                        "limitations": ["仅用于合成病例工程测试"],
                    }
                )
            sections = []
            for key in SECTION_KEYS:
                sections.append(
                    {
                        "key": key,
                        "status": "assessed" if key == "patient_course" else "not_assessed",
                        "content": "合成病例工程占位内容，不代表临床评估或真实医生共识。",
                        "patient_source_ids": source_ids if key == "patient_course" else [],
                        "evidence_ids": evidence_ids if key == "evidence_limitations" else [],
                    }
                )
            value = ReportDraft(
                facts=[{"statement": payload["patient_spans"][0]["text"], "source_ids": source_ids, "status": "observed"}],
                actions=actions,
                gaps=[],
                sections=sections,
                limitations=["仅用于 M0 合成链路测试"],
            )
        elif stage == "revise":
            revised = _generation_fields(payload["draft_to_revise"])
            targets = {
                finding["target"]
                for finding in payload["findings"]
                if finding["severity"] in {"critical", "major"}
            }
            revised["actions"] = [
                action
                for index, action in enumerate(revised["actions"], start=1)
                if f"A{index:04d}" not in targets
            ]
            for section in revised["sections"]:
                if section["key"] in targets:
                    section["content"] = "合成目标章节已修订，原内容撤回。"
                    section["patient_source_ids"] = []
                    section["evidence_ids"] = []
            if "decision_gap" in targets:
                revised["gaps"] = []
            value = ReportDraft.model_validate(revised)
        elif stage in {"review", "re_review"}:
            value = ReviewerOutput(findings=[])
        else:
            raise ValueError(f"unsupported fake stage: {stage}")
        return ProviderResponse(value=value, usage=TokenUsage(input_tokens=100, output_tokens=20))


class FakeEvidenceProvider:
    test_only = True
    """Returns synthetic excerpts that stand in for actually read passages in M0."""

    def __init__(self, *, empty: bool = False):
        self.empty = empty
        self.queries: list[str] = []

    def retrieve(self, query: RetrievalQuery, *, budget, clinical_as_of=None, knowledge_cutoff=None):
        try:
            candidates = budget.run_tool(
                "synthetic_retrieve", lambda timeout: self._retrieve(query, timeout_seconds=timeout)
            )
            return RetrievalBatch(candidates=candidates)
        except Exception as exc:
            kind = "budget_exhausted" if isinstance(exc, BudgetExhausted) else "timeout" if isinstance(exc, TimeoutError) else "source_error"
            return RetrievalBatch(failures=[RetrievalFailure(query=query.query, error=str(exc), kind=kind)])

    def _retrieve(self, query: RetrievalQuery, *, timeout_seconds: float):
        self.queries.append(query.query)
        if self.empty:
            return []
        return [EvidenceCandidate(
            source_type="guideline", title="Synthetic M0 evidence passage",
            locator="synthetic://guideline/m0#passage-1",
            excerpt="SYNTHETIC PASSAGE: engineering fixture only; not medical guidance.",
            publication_date="2026-01-01",
        )]
