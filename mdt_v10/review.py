from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .llm import LLMCallError, StructuredLLM
from .dates import latest_date
from .models import (
    Action,
    ClinicalDraft,
    CitationNormalization,
    EvidenceItem,
    PatientFact,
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


class DraftValidationError(ValueError):
    pass


def _require_ids(values: list[str], known: set[str], label: str):
    unknown = sorted(set(values) - known)
    if unknown:
        raise DraftValidationError(f"unknown {label}: {', '.join(unknown)}")


def hydrate_draft(
    draft: ReportDraft,
    patient_spans: list[SourceSpan],
    evidence: list[EvidenceItem],
    *,
    warning_signals=None,
) -> ClinicalDraft:
    evidence_ids = {item.id for item in evidence}
    if len(evidence_ids) != len(evidence):
        raise DraftValidationError("evidence IDs are not unique")
    valid_patient_sources = {span.id for span in patient_spans}
    warnings = warning_signals or []
    for warning in warnings:
        _require_ids(warning.source_ids, valid_patient_sources, "warning source IDs")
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
        warning_signals=warnings,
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


def _text_scopes(draft: ClinicalDraft):
    """Text fields and their explicit structural references; never infer links."""
    facts = {fact.id: fact for fact in draft.facts}
    for fact in draft.facts:
        yield fact.id, fact, "statement", set(fact.source_ids) | {fact.id}
    for warning in draft.warning_signals:
        yield "executive_summary", warning, "statement", set(warning.source_ids)
    for section in draft.sections:
        sources = {sid for fid in section.fact_ids for sid in facts[fid].source_ids}
        allowed = set(section.fact_ids + section.action_ids + section.evidence_ids) | sources
        for field in ("content", "evidence_time_context"):
            yield section.key, section, field, allowed
    for action in draft.actions:
        sources = {sid for fid in action.patient_fact_ids for sid in facts[fid].source_ids}
        allowed = set(action.patient_fact_ids + action.evidence_ids) | sources | {action.id}
        allowed.update(eid for parameter in action.parameters for eid in parameter.evidence_ids)
        for field in ("intervention", "rationale", "prerequisites", "limitations", "evidence_time_context"):
            yield action.id, action, field, allowed
        for parameter in action.parameters:
            for field in ("name", "value", "unit", "conditions"):
                yield action.id, parameter, field, set(parameter.evidence_ids) | sources
    yield "evidence_limitations", draft, "limitations", set()
    for gap in draft.gaps:
        for field in ("missing", "responsible_role", "decision_affected", "if_available"):
            yield "followup_testing", gap, field, set()


# Only standalone citation markers already duplicated in structured fields are
# removed. Bare IDs embedded in clinical prose retain their meaning and are not
# used to add an evidence association.
_MARKER_CONTENT = r"[PEFA]\d{4}(?:\s*[,，、;；/]\s*[PEFA]\d{4})*"
INLINE_MARKER = re.compile(
    r"\[\s*" + _MARKER_CONTENT + r"\s*\]|\(\s*" + _MARKER_CONTENT + r"\s*\)|（\s*" + _MARKER_CONTENT + r"\s*）"
)


def normalize_citations(draft: ClinicalDraft, *, stage: str):
    normalized = draft.model_copy(deep=True)
    changes = []
    for target, owner, field, allowed in _text_scopes(normalized):
        value = getattr(owner, field)
        values = value if isinstance(value, list) else [value]
        updated = []
        for index, text in enumerate(values):
            removed = []
            def remove(match):
                ids = INLINE_ID.findall(match.group())
                if ids and set(ids) <= allowed:
                    removed.extend(ids)
                    return ""
                return match.group()
            cleaned = INLINE_MARKER.sub(remove, text) if text else text
            if removed and cleaned.strip():
                changes.append(CitationNormalization(stage=stage, target=target,
                    field=f"{field}[{index}]" if isinstance(value, list) else field,
                    removed_ids=list(dict.fromkeys(removed))))
                updated.append(cleaned)
            else:
                updated.append(text)
        setattr(owner, field, updated if isinstance(value, list) else updated[0])
    return normalized, changes


def deterministic_findings(
    draft: ClinicalDraft,
    evidence: list[EvidenceItem],
    clinical_as_of: str | None = None,
    patient_spans: list[SourceSpan] | None = None,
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
    patient_ids.update(span.id for span in patient_spans or [])
    all_known_ids = fact_ids | set(evidence_by_id) | action_ids | patient_ids
    as_of_date = latest_date(clinical_as_of)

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
                if (published := latest_date(evidence_by_id[evidence_id].publication_date))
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
                if (published := latest_date(evidence_by_id[evidence_id].publication_date))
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

    for target, owner, field, allowed in _text_scopes(draft):
        value = getattr(owner, field)
        for text in value if isinstance(value, list) else [value or ""]:
            cited = set(INLINE_ID.findall(text))
            unknown = sorted(cited - all_known_ids)
            unbound = sorted((cited - allowed) & all_known_ids)
            if unknown:
                findings.append(_finding(
                    severity="major", category="evidence", target=target,
                    description=f"正文包含未登记 ID：{', '.join(unknown)}",
                    required_change="删除不存在的引用；不得将其显示为真实来源", repairable=False,
                    supporting_ids=unknown,
                ))
            if unbound:
                findings.append(_finding(
                    severity="minor", category="representation", target=target,
                    description=f"正文提到已登记 ID，但未在对应结构字段关联：{', '.join(unbound)}",
                    required_change="引用由结构字段与 Renderer 展示；如需关联，应由模型依据证据语义填写结构字段，不按词面自动补挂",
                    repairable=True, supporting_ids=unbound,
                ))

    return findings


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
    knowledge_cutoff: str | None = None,
    prior_material_findings: list[ReviewFinding] | None = None,
) -> ReviewAssessment:
    deterministic = deterministic_findings(draft, evidence, clinical_as_of, spans)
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
            "knowledge_cutoff": knowledge_cutoff,
            "prior_material_findings": [
                item.model_dump(mode="json") for item in prior_material_findings or []
            ],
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
