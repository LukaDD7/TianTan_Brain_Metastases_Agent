from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .llm import LLMCallError, OutputValidationError, StructuredLLM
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


class DraftValidationError(OutputValidationError):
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
    facts = []
    for fact in draft.facts:
        unknown_sources = set(fact.source_ids) - valid_patient_sources
        if unknown_sources:
            raise DraftValidationError(
                f"unknown source IDs: {', '.join(sorted(unknown_sources))}"
            )
        facts.append(PatientFact(id=f"F{len(facts)+1:04d}", **fact.model_dump()))

    actions: list[Action] = []
    for index, action in enumerate(draft.actions, start=1):
        _require_ids(action.patient_source_ids, valid_patient_sources, "patient source IDs")
        _require_ids(action.evidence_ids, evidence_ids, "evidence IDs")
        for parameter in action.parameters:
            _require_ids(parameter.evidence_ids, evidence_ids, "parameter evidence IDs")
        actions.append(Action(id=f"A{index:04d}", **action.model_dump()))

    keys = [section.key for section in draft.sections]
    if len(keys) != len(set(keys)) or set(keys) != set(SECTION_KEYS):
        raise DraftValidationError("report must contain each of the ten fixed sections once")
    for section in draft.sections:
        _require_ids(section.patient_source_ids, valid_patient_sources, "section patient source IDs")
        _require_ids(section.evidence_ids, evidence_ids, "section evidence IDs")

    return ClinicalDraft(
        facts=facts,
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
    for fact in draft.facts:
        yield fact.id, fact, "statement", set(fact.source_ids) | {fact.id}
    for warning in draft.warning_signals:
        yield "executive_summary", warning, "statement", set(warning.source_ids)
    for section in draft.sections:
        allowed = set(section.patient_source_ids + section.evidence_ids)
        for field in ("content", "evidence_time_context"):
            yield section.key, section, field, allowed
    for action in draft.actions:
        sources = set(action.patient_source_ids)
        allowed = sources | set(action.evidence_ids) | {action.id}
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
        if action.intent != "defer" and not action.patient_source_ids:
            findings.append(
                _finding(
                    severity="major",
                    category="applicability",
                    target=action.id,
                    description="患者相关行动没有绑定原始患者来源",
                    required_change="绑定现有患者 P 来源，或删除该行动",
                    repairable=bool(patient_ids),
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
        valid_ids = {item.id for item in [*spans, *evidence, *draft.facts, *draft.actions, *draft.warning_signals]}
        valid_targets = {item.id for item in draft.actions} | set(SECTION_KEYS)
        def validate_review(output):
            for finding in output.findings:
                _require_ids(finding.supporting_ids, valid_ids, "review supporting IDs")
                if finding.target not in valid_targets:
                    raise DraftValidationError(f"unknown review target: {finding.target}; use a current action ID or section key")
            return output
        output = llm.generate(stage=stage, response_model=ReviewerOutput, prompt=prompt,
                              validate_output=validate_review)
    except (LLMCallError, OSError) as exc:
        return ReviewAssessment(
            draft_sha256=digest,
            deterministic_findings=deterministic,
            reviewer_available=False,
            error=str(exc),
        )

    return ReviewAssessment(
        draft_sha256=digest,
        deterministic_findings=deterministic,
        reviewer_findings=output.findings,
        reviewer_available=True,
    )
