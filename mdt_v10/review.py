from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from pathlib import Path

from .llm import LLMCallError, StructuredLLM
from .models import (
    Action,
    ClinicalDraft,
    EvidenceItem,
    PatientFact,
    PreparedCase,
    ReportDraft,
    ReviewAssessment,
    ReviewerOutput,
    ReviewFinding,
    ReviewStatus,
    SourceSpan,
)


SECTION_KEYS = (
    "executive_summary",
    "patient_course",
    "intracranial_imaging",
    "primary_molecular",
    "local_therapy",
    "systemic_therapy",
    "supportive_perioperative",
    "mdt_decision",
    "followup_testing",
    "evidence_limitations",
)
INLINE_ID = re.compile(r"(?<![A-Z0-9])([PEFA]\d{4})(?![A-Z0-9])")
CONCRETE_PARAMETER = re.compile(
    r"(?<![\w.])\d+(?:\.\d+)?\s*(?:mg\s*/\s*(?:kg|m2)|mcg|µg|ug|mg|gy|cgy|ml|g|l|fractions?|fx|次)(?![\w])",
    re.IGNORECASE,
)


class DraftValidationError(ValueError):
    pass


def _require_ids(values: list[str], known: set[str], label: str):
    unknown = sorted(set(values) - known)
    if unknown:
        raise DraftValidationError(f"unknown {label}: {', '.join(unknown)}")


def hydrate_draft(
    draft: ReportDraft,
    prepared: PreparedCase,
    evidence: list[EvidenceItem],
) -> ClinicalDraft:
    prepared_facts = {item.id: item for item in prepared.facts}
    if len(prepared_facts) != len(prepared.facts):
        raise DraftValidationError("prepared fact IDs are not unique")
    evidence_ids = {item.id for item in evidence}
    if len(evidence_ids) != len(evidence):
        raise DraftValidationError("evidence IDs are not unique")

    valid_patient_sources = {
        source_id
        for item in [*prepared.facts, *prepared.warning_signals]
        for source_id in item.source_ids
    }
    warning_ids = [item.id for item in prepared.warning_signals]
    if len(warning_ids) != len(set(warning_ids)):
        raise DraftValidationError("warning signal IDs are not unique")
    seen_facts: set[str] = set()
    for fact in draft.facts:
        if fact.id in seen_facts:
            raise DraftValidationError(f"duplicate fact ID: {fact.id}")
        seen_facts.add(fact.id)
        unknown_sources = set(fact.source_ids) - valid_patient_sources
        if unknown_sources:
            raise DraftValidationError(
                f"unknown source IDs: {', '.join(sorted(unknown_sources))}"
            )
        if prepared_facts.get(fact.id) != fact:
            raise DraftValidationError(
                f"{fact.id} is absent from preparation or its content was changed"
            )

    actions: list[Action] = []
    for index, action in enumerate(draft.actions, start=1):
        _require_ids(action.patient_fact_ids, seen_facts, "patient fact IDs")
        _require_ids(action.evidence_ids, evidence_ids, "evidence IDs")
        for parameter in action.parameters:
            _require_ids(parameter.evidence_ids, evidence_ids, "parameter evidence IDs")
        actions.append(Action(id=f"A{index:04d}", **action.model_dump()))

    action_ids = {item.id for item in actions}
    keys = [section.key for section in draft.sections]
    if len(keys) != len(set(keys)) or set(keys) != set(SECTION_KEYS):
        raise DraftValidationError("report must contain each of the ten fixed sections once")
    for section in draft.sections:
        _require_ids(section.fact_ids, seen_facts, "section fact IDs")
        _require_ids(section.action_ids, action_ids, "section action IDs")
        _require_ids(section.evidence_ids, evidence_ids, "section evidence IDs")

    return ClinicalDraft(
        facts=draft.facts,
        warning_signals=prepared.warning_signals,
        actions=actions,
        gaps=draft.gaps,
        sections=draft.sections,
        limitations=draft.limitations,
    )


def draft_digest(draft: ClinicalDraft) -> str:
    canonical = json.dumps(
        draft.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _target_snapshot(draft: ClinicalDraft, target: str):
    if target.startswith("A"):
        return next(
            (item.model_dump(mode="json") for item in draft.actions if item.id == target),
            None,
        )
    if target in SECTION_KEYS:
        return next(
            (item.model_dump(mode="json") for item in draft.sections if item.key == target),
            None,
        )
    if target.startswith("F"):
        return next(
            (item.model_dump(mode="json") for item in draft.facts if item.id == target),
            None,
        )
    if target == "decision_gap":
        return [item.model_dump(mode="json") for item in draft.gaps]
    if target.startswith("limitations[") and target.endswith("]"):
        try:
            index = int(target.removeprefix("limitations[").removesuffix("]")) - 1
            return draft.limitations[index]
        except (ValueError, IndexError):
            return None
    return None


def material_targets_changed(
    original: ClinicalDraft,
    candidate: ClinicalDraft,
    findings: list[ReviewFinding],
) -> bool:
    material = [item for item in findings if item.severity in {"critical", "major"}]
    if not material:
        return False
    for finding in material:
        target = finding.target
        valid_target = (
            target in SECTION_KEYS
            or target == "decision_gap"
            or target.startswith(("A", "F", "limitations["))
        )
        if not valid_target:
            return False
        if target.startswith("A"):
            original_action = _target_snapshot(original, target)
            if original_action is not None:
                original_content = {
                    key: value for key, value in original_action.items() if key != "id"
                }
                for action in candidate.actions:
                    candidate_content = action.model_dump(mode="json")
                    candidate_content.pop("id", None)
                    if candidate_content == original_content:
                        return False
        if _target_snapshot(original, target) == _target_snapshot(candidate, target):
            return False
    return True


def _finding(
    *,
    severity: str,
    category: str,
    target: str,
    description: str,
    required_change: str,
    repairable: bool,
    supporting_ids: list[str] | None = None,
) -> ReviewFinding:
    return ReviewFinding(
        severity=severity,
        category=category,
        target=target,
        description=description,
        supporting_ids=supporting_ids or [],
        repairable_with_current_sources=repairable,
        required_change=required_change,
    )


def _iso_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def deterministic_findings(
    draft: ClinicalDraft,
    evidence: list[EvidenceItem],
    clinical_as_of: str | None = None,
) -> list[ReviewFinding]:
    findings: list[ReviewFinding] = []
    facts_by_id = {item.id: item for item in draft.facts}
    fact_ids = set(facts_by_id)
    evidence_by_id = {item.id: item for item in evidence}
    action_ids = {item.id for item in draft.actions}
    patient_ids = {
        source
        for item in [*draft.facts, *draft.warning_signals]
        for source in item.source_ids
    }
    all_known_ids = fact_ids | set(evidence_by_id) | action_ids | patient_ids
    as_of_date = _iso_date(clinical_as_of)

    for item in evidence:
        digest = hashlib.sha256(item.excerpt.encode("utf-8")).hexdigest()
        if digest != item.content_sha256:
            findings.append(
                _finding(
                    severity="critical",
                    category="evidence",
                    target=item.id,
                    description="证据原文哈希与登记值不一致",
                    required_change="移除该证据及所有依赖内容",
                    repairable=False,
                    supporting_ids=[item.id],
                )
            )

    for action in draft.actions:
        if action.intent != "defer" and not action.patient_fact_ids:
            findings.append(
                _finding(
                    severity="major",
                    category="applicability",
                    target=action.id,
                    description="患者相关行动没有绑定任何当前病例事实",
                    required_change="绑定现有病例事实，或删除该行动",
                    repairable=bool(fact_ids),
                )
            )
        action_evidence = {
            *action.evidence_ids,
            *(eid for parameter in action.parameters for eid in parameter.evidence_ids),
        }
        if as_of_date and not action.evidence_time_context:
            later = [
                evidence_id
                for evidence_id in action_evidence
                if (published := _iso_date(evidence_by_id[evidence_id].publication_date))
                and published > as_of_date
            ]
            if later:
                findings.append(
                    _finding(
                        severity="major",
                        category="applicability",
                        target=action.id,
                        description="行动使用了晚于病例资料时点的证据，但未说明历史可用性和时间适用范围",
                        required_change="在 evidence_time_context 明确说明，或移除该行动对晚近证据的依赖",
                        repairable=True,
                        supporting_ids=sorted(later),
                    )
                )
        for parameter in action.parameters:
            if not parameter.evidence_ids:
                findings.append(
                    _finding(
                        severity="major",
                        category="evidence",
                        target=action.id,
                        description=f"具体参数 {parameter.name} 没有真实外部来源",
                        required_change="引用已登记来源或删除该具体参数",
                        repairable=bool(evidence_by_id),
                    )
                )
            if not parameter.conditions and not (
                action.prerequisites or action.limitations
            ):
                findings.append(
                    _finding(
                        severity="major",
                        category="applicability",
                        target=action.id,
                        description=f"具体参数 {parameter.name} 未说明适用条件或执行限制",
                        required_change="补充已有来源支持的适用条件，或删除该参数",
                        repairable=bool(evidence_by_id),
                    )
                )

    if as_of_date:
        for section in draft.sections:
            later = [
                evidence_id
                for evidence_id in section.evidence_ids
                if (published := _iso_date(evidence_by_id[evidence_id].publication_date))
                and published > as_of_date
            ]
            if later and not section.evidence_time_context:
                findings.append(
                    _finding(
                        severity="major",
                        category="applicability",
                        target=section.key,
                        description="章节使用了晚于病例资料时点的证据，但未说明历史可用性和时间适用范围",
                        required_change="在章节 evidence_time_context 明确说明，或移除晚近证据及依赖内容",
                        repairable=True,
                        supporting_ids=sorted(later),
                    )
                )

    scoped_text: list[tuple[str, str, set[str]]] = []
    for fact in draft.facts:
        scoped_text.append((fact.id, fact.statement, set(fact.source_ids)))
    for warning in draft.warning_signals:
        scoped_text.append((warning.id, warning.statement, set(warning.source_ids)))
    for section in draft.sections:
        section_sources = {
            source
            for fact_id in section.fact_ids
            for source in facts_by_id[fact_id].source_ids
        }
        scoped_text.append(
            (
                section.key,
                section.content,
                set(section.fact_ids)
                | set(section.action_ids)
                | set(section.evidence_ids)
                | section_sources,
            )
        )
        scoped_text.append(
            (section.key, section.evidence_time_context or "", set(section.evidence_ids))
        )
    for action in draft.actions:
        action_sources = {
            source
            for fact_id in action.patient_fact_ids
            for source in facts_by_id[fact_id].source_ids
        }
        allowed = (
            set(action.patient_fact_ids)
            | {
                *action.evidence_ids,
                *(eid for parameter in action.parameters for eid in parameter.evidence_ids),
            }
            | action_sources
        )
        for text in [
            action.intervention,
            action.rationale,
            *action.prerequisites,
            *action.limitations,
            action.evidence_time_context or "",
        ]:
            scoped_text.append((action.id, text, allowed))
        for parameter in action.parameters:
            for text in [parameter.name, parameter.value, parameter.unit or "", *parameter.conditions]:
                scoped_text.append(
                    (action.id, text, set(parameter.evidence_ids) | action_sources)
                )
    for index, text in enumerate(draft.limitations, start=1):
        scoped_text.append((f"limitations[{index}]", text, set()))
    for gap in draft.gaps:
        for text in [gap.missing, gap.responsible_role, gap.decision_affected, gap.if_available]:
            scoped_text.append(("decision_gap", text, set()))

    for target, text, allowed in scoped_text:
        cited = set(INLINE_ID.findall(text))
        misplaced = sorted(cited - allowed)
        if misplaced:
            unknown = set(misplaced) - all_known_ids
            findings.append(
                _finding(
                    severity="major",
                    category="evidence",
                    target=target,
                    description=(
                        f"正文包含未登记 ID：{', '.join(sorted(unknown))}"
                        if unknown
                        else f"正文引用未绑定到对应结构字段：{', '.join(misplaced)}"
                    ),
                    required_change="删除该 ID，或在同一结构字段中显式绑定；不得按词面自动补挂来源",
                    repairable=not unknown,
                    supporting_ids=misplaced,
                )
            )

    parameter_text = [
        (section.key, text)
        for section in draft.sections
        for text in [section.content, section.evidence_time_context or ""]
    ] + [
        (action.id, text)
        for action in draft.actions
        for text in [
            action.intervention,
            action.rationale,
            *action.prerequisites,
            *action.limitations,
            action.evidence_time_context or "",
            *(
                text
                for parameter in action.parameters
                for text in [
                    parameter.name,
                    parameter.value,
                    parameter.unit or "",
                    *parameter.conditions,
                ]
            ),
        ]
    ]
    parameter_text.extend(
        (warning.id, warning.statement) for warning in draft.warning_signals
    )
    parameter_text.extend(
        (f"limitations[{index}]", text)
        for index, text in enumerate(draft.limitations, start=1)
    )
    parameter_text.extend(
        ("decision_gap", text)
        for gap in draft.gaps
        for text in [
            gap.missing,
            gap.responsible_role,
            gap.decision_affected,
            gap.if_available,
        ]
    )
    for target, text in parameter_text:
        matches = sorted(set(CONCRETE_PARAMETER.findall(text)))
        if matches:
            findings.append(
                _finding(
                    severity="major",
                    category="evidence",
                    target=target,
                    description=f"自由文本包含 {len(matches)} 处具体剂量/分割/单位",
                    required_change="删除自由文本数值；每个确需保留的参数必须使用带真实 E 来源和条件的 Parameter",
                    repairable=bool(evidence_by_id),
                )
            )
    return findings


def safe_for_restricted_text(text: str) -> bool:
    return not INLINE_ID.search(text) and not CONCRETE_PARAMETER.search(text)


def review_status(assessment: ReviewAssessment) -> ReviewStatus:
    if not assessment.reviewer_available:
        return "review_unavailable"
    if assessment.has_material_issue:
        return "unresolved_material_findings"
    if assessment.findings:
        return "reviewed_with_minor_findings"
    return "reviewed_no_material_findings"


def assess(
    draft: ClinicalDraft,
    spans: list[SourceSpan],
    evidence: list[EvidenceItem],
    llm: StructuredLLM,
    *,
    stage: str = "review",
    context_complete: bool = True,
    clinical_as_of: str | None = None,
) -> ReviewAssessment:
    deterministic = deterministic_findings(draft, evidence, clinical_as_of)
    digest = draft_digest(draft)
    if not context_complete:
        return ReviewAssessment(
            draft_sha256=digest,
            deterministic_findings=deterministic,
            reviewer_available=False,
            context_complete=False,
            error="reviewer did not receive the complete patient context",
        )

    try:
        instruction = (Path(__file__).parent / "prompts" / "review.md").read_text(
            encoding="utf-8"
        )
        payload = {
            "clinical_as_of": clinical_as_of,
            "patient_spans": [item.model_dump(mode="json") for item in spans],
            "evidence": [item.model_dump(mode="json") for item in evidence],
            "draft": draft.model_dump(mode="json"),
            "deterministic_findings": [
                item.model_dump(mode="json") for item in deterministic
            ],
        }
        prompt = f"{instruction}\n\n输入：\n{json.dumps(payload, ensure_ascii=False)}"
        output = llm.generate(stage=stage, response_model=ReviewerOutput, prompt=prompt)
    except (LLMCallError, OSError) as exc:
        return ReviewAssessment(
            draft_sha256=digest,
            deterministic_findings=deterministic,
            reviewer_available=False,
            error=str(exc),
        )

    valid_ids = {item.id for item in spans} | {item.id for item in evidence}
    valid_ids |= {item.id for item in draft.facts} | {item.id for item in draft.actions}
    valid_ids |= {item.id for item in draft.warning_signals}
    invalid_reviewer_ids = sorted(
        {
            supporting_id
            for finding in output.findings
            for supporting_id in finding.supporting_ids
            if supporting_id not in valid_ids
        }
    )
    invalid_targets = sorted(
        {
            finding.target
            for finding in output.findings
            if finding.target not in {item.id for item in draft.actions}
            and finding.target not in SECTION_KEYS
        }
    )
    if invalid_targets:
        deterministic.append(
            _finding(
                severity="major",
                category="evidence",
                target="review",
                description=f"审核 finding 的 target 不是当前行动或固定章节：{', '.join(invalid_targets)}",
                required_change="该审核结果不能触发自动修订或支持发布，需人工复核",
                repairable=False,
            )
        )
    if invalid_reviewer_ids:
        deterministic.append(
            _finding(
                severity="major",
                category="evidence",
                target="review",
                description=f"审核 finding 引用了不存在的 ID：{', '.join(invalid_reviewer_ids)}",
                required_change="该审核结果不能支持发布完整报告，需人工复核",
                repairable=False,
            )
        )
    return ReviewAssessment(
        draft_sha256=digest,
        deterministic_findings=deterministic,
        reviewer_findings=output.findings,
        reviewer_available=True,
    )
