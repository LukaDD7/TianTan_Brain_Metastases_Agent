from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .evidence import EvidenceProvider, retrieve_once
from .llm import LLMCallError, LLMProvider, StructuredLLM
from .models import (
    ClinicalDraft,
    DecisionGap,
    PatientFact,
    PreparationDraft,
    PreparedCase,
    Report,
    ReportDraft,
    ReportSection,
    RetrievalResult,
    ReviewAssessment,
    RunConfig,
    RunMetadata,
    RunResult,
    SourceSpan,
    StageRecord,
    WarningSignal,
)
from .render import render_html, render_markdown
from .review import (
    DraftValidationError,
    SECTION_KEYS,
    assess,
    draft_digest,
    hydrate_draft,
    normalize_citations,
    review_status,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _current_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(__file__).resolve().parent.parent,
            text=True,
            timeout=2,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _source_fingerprint() -> str:
    root = Path(__file__).parent
    paths = [p for p in root.rglob("*.py") if "tests" not in p.relative_to(root).parts]
    paths += list((root / "prompts").glob("*.md")) + [root / "guidelines.json"]
    digest = hashlib.sha256()
    for path in sorted(paths):
        digest.update(str(path.relative_to(root)).encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def parse_source_spans(text: str) -> list[SourceSpan]:
    if not text.strip():
        raise ValueError("patient input is empty")
    spans: list[SourceSpan] = []
    cursor = 0
    for raw_line in text.splitlines(keepends=True):
        line = raw_line.rstrip("\r\n")
        if line.strip():
            if len(spans) >= 9999:
                raise ValueError("patient input exceeds 9999 source spans")
            spans.append(
                SourceSpan(
                    id=f"P{len(spans) + 1:04d}",
                    text=line,
                    start=cursor,
                    end=cursor + len(line),
                )
            )
        cursor += len(raw_line)
    if not spans:
        raise ValueError("patient input contains no source spans")
    return spans


def source_mirror_preparation(
    spans: list[SourceSpan], *, error: str | None = None
) -> PreparedCase:
    gaps: list[DecisionGap] = []
    if error:
        gaps.append(
            DecisionGap(
                missing=f"自动病例准备不可用：{error}",
                responsible_role="MDT 临床团队",
                decision_affected="全部临床解释与诊疗决策",
                if_available="由临床人员直接阅读原病例并完成准备",
            )
        )
    return PreparedCase(
        case_summary="自动语义准备不可用；以下事实仅为患者原文段落镜像。",
        facts=[
            PatientFact(
                id=f"F{index:04d}",
                statement=span.text,
                source_ids=[span.id],
                status="observed",
            )
            for index, span in enumerate(spans, start=1)
        ],
        gaps=gaps,
        degraded=True,
        preparation_error=error,
    )


def _prepare(
    spans: list[SourceSpan], llm: StructuredLLM, *, clinical_as_of=None, knowledge_cutoff=None, available_guidelines=None
) -> tuple[PreparedCase, StageRecord]:
    try:
        instruction = (Path(__file__).parent / "prompts" / "prepare.md").read_text(
            encoding="utf-8"
        )
        payload = {
            "available_guidelines": available_guidelines or [],
            "patient_spans": [item.model_dump(mode="json") for item in spans],
            "clinical_as_of": clinical_as_of,
            "knowledge_cutoff": knowledge_cutoff,
        }
        prompt = f"{instruction}\n\n输入：\n{json.dumps(payload, ensure_ascii=False)}"
        valid_sources = {item.id for item in spans}
        def validate_sources(output):
            for item in [*output.facts, *output.warning_signals]:
                unknown = set(item.source_ids) - valid_sources
                if unknown:
                    raise DraftValidationError(f"prepare returned unknown source IDs: {sorted(unknown)}")
            known_corpora = {item["corpus_id"] for item in available_guidelines or []}
            unknown_corpora = {cid for query in output.queries for cid in query.corpus_ids} - known_corpora
            if unknown_corpora:
                raise DraftValidationError(
                    f"prepare returned unknown corpus IDs: {sorted(unknown_corpora)}; "
                    "use exact corpus_id values from available_guidelines, or omit corpus_ids"
                )
            return output
        output = llm.generate(
            stage="prepare", response_model=PreparationDraft, prompt=prompt, validate_output=validate_sources
        )
        facts: list[PatientFact] = []
        warnings: list[WarningSignal] = []
        for index, fact in enumerate(output.facts, start=1):
            facts.append(PatientFact(id=f"F{index:04d}", **fact.model_dump()))
        for index, warning in enumerate(output.warning_signals, start=1):
            warnings.append(WarningSignal(id=f"W{index:04d}", **warning.model_dump()))
        prepared = PreparedCase(
            **output.model_dump(exclude={"facts", "warning_signals"}),
            facts=facts,
            warning_signals=warnings,
        )
        return prepared, StageRecord(name="prepare", status="completed")
    except (LLMCallError, DraftValidationError, ValueError, OSError) as exc:
        return source_mirror_preparation(spans, error=str(exc)), StageRecord(
            name="prepare", status="partial", detail=str(exc)
        )


def _synthesis_prompt(
    spans: list[SourceSpan],
    prepared: PreparedCase,
    retrieval: RetrievalResult,
    prompt_name: str,
    revision: ClinicalDraft | None = None,
    findings=None,
    *,
    clinical_as_of=None,
    knowledge_cutoff=None,
) -> str:
    instruction = (Path(__file__).parent / "prompts" / prompt_name).read_text(
        encoding="utf-8"
    )
    payload = {
        "clinical_as_of": clinical_as_of,
        "knowledge_cutoff": knowledge_cutoff,
        "patient_spans": [item.model_dump(mode="json") for item in spans],
        "prepared": prepared.model_dump(mode="json", exclude={"facts", "disease_course", "warning_signals", "queries"}),
        "evidence": [item.model_dump(mode="json") for item in retrieval.evidence],
        "retrieval_gaps": [item.model_dump(mode="json") for item in retrieval.gaps],
    }
    if revision is not None:
        payload["draft_to_revise"] = revision.model_dump(mode="json")
        payload["findings"] = [item.model_dump(mode="json") for item in findings or []]
    return f"{instruction}\n\n输入：\n{json.dumps(payload, ensure_ascii=False)}"


def _synthesize(
    spans: list[SourceSpan],
    prepared: PreparedCase,
    retrieval: RetrievalResult,
    llm: StructuredLLM,
    *,
    clinical_as_of=None,
    knowledge_cutoff=None,
) -> tuple[ClinicalDraft | None, StageRecord]:
    try:
        prompt = _synthesis_prompt(
            spans, prepared, retrieval, "synthesize.md",
            clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff,
        )
        draft = llm.generate(stage="synthesize", response_model=ReportDraft, prompt=prompt,
                             validate_output=lambda output: hydrate_draft(output, spans, retrieval.evidence, warning_signals=prepared.warning_signals))
        return draft, StageRecord(name="synthesize", status="completed")
    except (LLMCallError, DraftValidationError, ValueError, OSError) as exc:
        return None, StageRecord(name="synthesize", status="failed", detail=str(exc))


def _revise(
    draft: ClinicalDraft,
    assessment: ReviewAssessment,
    spans: list[SourceSpan],
    prepared: PreparedCase,
    retrieval: RetrievalResult,
    llm: StructuredLLM,
    *,
    clinical_as_of=None,
    knowledge_cutoff=None,
) -> tuple[ClinicalDraft | None, StageRecord]:
    try:
        prompt = _synthesis_prompt(
            spans,
            prepared,
            retrieval,
            "revise.md",
            revision=draft,
            findings=assessment.findings,
            clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff,
        )
        candidate = llm.generate(stage="revise", response_model=ReportDraft, prompt=prompt,
                                 validate_output=lambda output: hydrate_draft(output, spans, retrieval.evidence, warning_signals=prepared.warning_signals))
        return candidate, StageRecord(name="revise", status="completed")
    except (LLMCallError, DraftValidationError, ValueError, OSError) as exc:
        return None, StageRecord(name="revise", status="failed", detail=str(exc))


def _combined_gaps(
    prepared: PreparedCase, retrieval: RetrievalResult, draft: ClinicalDraft | None
) -> list[DecisionGap]:
    result: list[DecisionGap] = []
    seen: set[tuple[str, str, str, str]] = set()
    for gap in [
        *retrieval.gaps,
        *(draft.gaps if draft else []),
    ]:
        key = (gap.missing, gap.responsible_role, gap.decision_affected, gap.if_available)
        if key not in seen:
            seen.add(key)
            result.append(gap)
    return result


def _attach_run_context(
    draft: ClinicalDraft,
    prepared: PreparedCase,
    retrieval: RetrievalResult,
) -> ClinicalDraft:
    source_limitations = [
        *draft.limitations,
        *(
            [f"自动病例准备降级：{prepared.preparation_error}"]
            if prepared.preparation_error
            else []
        ),
        *[
            f"检索未完成：{item.query}（{item.error}）"
            for item in retrieval.failures if item.kind != "no_results"
        ],
    ]
    return ClinicalDraft(
        facts=draft.facts,
        warning_signals=draft.warning_signals,
        actions=draft.actions,
        gaps=_combined_gaps(prepared, retrieval, draft),
        sections=draft.sections,
        limitations=list(dict.fromkeys(source_limitations)),
    )


def _operational_errors(
    prepared: PreparedCase,
    retrieval: RetrievalResult,
    stages: list[StageRecord],
    assessment: ReviewAssessment | None,
) -> list[str]:
    errors: list[str] = []
    if prepared.preparation_error:
        errors.append(f"prepare: {prepared.preparation_error}")
    errors.extend(f"retrieve: {item.query}: {item.error}" for item in retrieval.failures if item.kind != "no_results")
    errors.extend(
        f"{stage.name}: {stage.detail}"
        for stage in stages
        if stage.status == "failed" and stage.detail
    )
    if assessment and not assessment.reviewer_available and assessment.error:
        errors.append(f"review: {assessment.error}")
    return list(dict.fromkeys(errors))


def _used_evidence(draft: ClinicalDraft, retrieval: RetrievalResult):
    used = {
        evidence_id
        for action in draft.actions
        for evidence_id in [
            *action.evidence_ids,
            *(eid for parameter in action.parameters for eid in parameter.evidence_ids),
        ]
    }
    used.update(eid for section in draft.sections for eid in section.evidence_ids)
    return [item for item in retrieval.evidence if item.id in used]


def _full_report(
    *,
    run_id: str,
    clinical_as_of: str | None,
    knowledge_cutoff: str | None,
    draft: ClinicalDraft,
    prepared: PreparedCase,
    retrieval: RetrievalResult,
    assessment: ReviewAssessment,
    spans: list[SourceSpan],
    errors: list[str],
) -> Report:
    status = review_status(assessment)
    execution_status = "partial" if errors else "completed"
    source_ids = {
        source
        for item in [*draft.facts, *draft.warning_signals]
        for source in item.source_ids
    }
    source_ids.update(sid for action in draft.actions for sid in action.patient_source_ids)
    source_ids.update(sid for section in draft.sections for sid in section.patient_source_ids)
    return Report(
        run_id=run_id,
        title="天坛脑转移 MDT AI 辅助研究报告",
        generation_mode="full",
        clinical_as_of=clinical_as_of,
        knowledge_cutoff=knowledge_cutoff,
        source_draft_sha256=draft_digest(draft),
        execution_status=execution_status,
        review_status=status,
        decision_report_available=status
        in {"reviewed_no_material_findings", "reviewed_with_minor_findings"},
        facts=draft.facts,
        warning_signals=draft.warning_signals,
        actions=draft.actions,
        gaps=draft.gaps,
        sections=draft.sections,
        limitations=[
            *draft.limitations,
            "自动审核不等同于真实医生审批，也不证明临床安全或医学正确。",
        ],
        patient_sources=[item for item in spans if item.id in source_ids],
        evidence=_used_evidence(draft, retrieval),
    )


def _research_draft_report(draft: ClinicalDraft, report: Report, spans, evidence) -> Report:
    """Local evaluation view of the selected draft, independent of publication."""
    return Report(
        run_id=report.run_id, title="AI 研究草稿（本地授权科研评价）",
        generation_mode="research_draft",
        clinical_as_of=report.clinical_as_of, knowledge_cutoff=report.knowledge_cutoff,
        execution_status=report.execution_status, review_status=report.review_status,
        decision_report_available=False,
        default_decision_report_available=report.decision_report_available,
        research_notice="AI 研究草稿，仅供本地授权科研评价。未获临床批准，不可直接执行；自动审核 findings 单独保存在 review.json。",
        source_draft_sha256=draft_digest(draft),
        facts=draft.facts, warning_signals=draft.warning_signals,
        actions=draft.actions, gaps=draft.gaps, sections=draft.sections,
        limitations=draft.limitations, patient_sources=spans, evidence=evidence,
    )


def _restricted_report(
    *,
    run_id: str,
    clinical_as_of: str | None,
    knowledge_cutoff: str | None,
    spans: list[SourceSpan],
    prepared: PreparedCase,
    retrieval: RetrievalResult,
    draft: ClinicalDraft | None,
    assessment: ReviewAssessment | None,
    reason: str,
    errors: list[str],
) -> Report:
    mirror = source_mirror_preparation(spans)
    status = review_status(assessment) if assessment else "not_generated"
    findings = assessment.findings if assessment else []
    safety_notes = [
        f"内部审核存在第 {index} 项 {item.severity}/{item.category} 未闭合问题；"
        "完整描述保存在内部 review.json，须由临床人员核查。"
        for index, item in enumerate(
            (item for item in findings if item.severity in {"critical", "major"}), start=1
        )
    ]
    # A warning flag only selects raw source text. No unaudited clinical instruction is copied.
    warning_source_ids = {sid for item in prepared.warning_signals for sid in item.source_ids}
    facts_by_id = {fact.id: fact for fact in draft.facts} if draft else {}
    for finding in findings:
        if finding.category == "clinical_safety" and finding.severity in {"critical", "major"}:
            for sid in finding.supporting_ids:
                if sid.startswith("P"):
                    warning_source_ids.add(sid)
                elif sid in facts_by_id:
                    warning_source_ids.update(facts_by_id[sid].source_ids)
    grounded_warnings = [
        WarningSignal(
            id=f"W{index:04d}",
            statement="待人工核实的风险原文，请及时由临床团队评估：\n" + span.text,
            source_ids=[span.id],
        )
        for index, span in enumerate(
            (span for span in spans if span.id in warning_source_ids), start=1
        )
    ]
    sections = [
        ReportSection(
            key="executive_summary",
            status="not_assessed",
            content=(
                "默认决策报告不可用。本版仅保留患者原文镜像、待人工核实的危险提示与未闭合问题，"
                "所有诊疗决策须由临床人员重新评估。"
            ),
        ),
        ReportSection(
            key="patient_course",
            status="assessed",
            content="以下患者事实逐段镜像原始输入；这不表示自动语义审核已通过。",
        ),
    ]
    for key in SECTION_KEYS[2:-1]:
        sections.append(
            ReportSection(
                key=key,
                status="not_assessed",
                content="该决策部分不可用；未展示未经安全核查或被否决的治疗指令。",
            )
        )
    sections.append(
        ReportSection(
            key="evidence_limitations",
            status="assessed",
            content="审阅未闭合；请核对患者原文及内部审阅记录后，由临床团队重新作出决策。",
        )
    )
    limitations = [
        reason,
        *safety_notes,
        "自动审阅不能替代真实医生独立审批。",
    ]
    return Report(
        run_id=run_id,
        title="天坛脑转移 MDT 受限事实报告（决策不可用）",
        generation_mode="facts_only" if assessment is None else "restricted",
        restricted_reason=reason,
        clinical_as_of=clinical_as_of,
        knowledge_cutoff=knowledge_cutoff,
        execution_status="partial",
        review_status=status,
        decision_report_available=False,
        facts=mirror.facts,
        warning_signals=grounded_warnings,
        actions=[],
        gaps=[],
        sections=sections,
        limitations=list(dict.fromkeys(limitations)),
        patient_sources=spans,
        evidence=[],
    )


def atomic_write_text(path: Path, content: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _write_json(path: Path, value):
    if isinstance(value, list):
        content = json.dumps(
            [item.model_dump(mode="json") for item in value],
            ensure_ascii=False,
            indent=2,
        )
    else:
        content = value.model_dump_json(indent=2)
    atomic_write_text(path, content + "\n")


def _report_digest(report: Report) -> str:
    canonical = json.dumps(
        report.model_dump(mode="json"), ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _exit_code(metadata: RunMetadata) -> int:
    if metadata.execution_status == "failed":
        return 1
    if (
        metadata.execution_status == "completed"
        and metadata.decision_report_available
        and metadata.review_status
        in {"reviewed_no_material_findings", "reviewed_with_minor_findings"}
    ):
        return 0
    return 2


def run_mdt(
    case_input: str,
    config: RunConfig,
    *,
    output_root: Path,
    llm_provider: LLMProvider,
    evidence_provider: EvidenceProvider,
    clinical_as_of: str | None = None,
    knowledge_cutoff: str | None = None,
) -> RunResult:
    if config.provider != "fake" and any(
        getattr(provider, "test_only", False) for provider in (llm_provider, evidence_provider)
    ):
        raise ValueError("fake providers require explicit provider='fake' test configuration")
    started_at = _utc_now()
    started_clock = time.monotonic()
    fingerprint = _source_fingerprint()
    run_id = f"{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}_{uuid.uuid4().hex[:12]}"
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False, mode=0o700)
    input_hash = hashlib.sha256(case_input.encode("utf-8")).hexdigest()
    llm = StructuredLLM(llm_provider, config)
    stages: list[StageRecord] = []
    prepared = PreparedCase(case_summary="未准备")
    retrieval = RetrievalResult()
    draft: ClinicalDraft | None = None
    assessment: ReviewAssessment | None = None
    initial_draft: ClinicalDraft | None = None
    initial_assessment: ReviewAssessment | None = None
    revision_candidate: ClinicalDraft | None = None
    revision_assessment: ReviewAssessment | None = None
    revision_attempted = False
    normalizations = []
    errors: list[str] = []

    try:
        for value in (clinical_as_of, knowledge_cutoff):
            if value is not None:
                from datetime import date
                date.fromisoformat(value)
        spans = parse_source_spans(case_input)
    except ValueError as exc:
        metadata = RunMetadata(
            run_id=run_id,
            input_sha256=input_hash,
            commit=_current_commit(),
            started_at=started_at,
            finished_at=_utc_now(),
            execution_status="failed",
            review_status="not_generated",
            decision_report_available=False,
            config=config,
            errors=[str(exc)],
        )
        _write_json(run_dir / "run.json", metadata)
        return RunResult(run_dir=run_dir, metadata=metadata, report=None, exit_code=1)

    catalog = []
    catalog_reader = getattr(evidence_provider, "catalog", None)
    if catalog_reader:
        try:
            catalog = llm.budget.run_tool("local_guideline_catalog", lambda timeout: catalog_reader(timeout_seconds=timeout))
        except Exception as exc:
            errors.append(f"guideline_catalog: {type(exc).__name__}: {exc}")
    prepared, stage = _prepare(spans, llm, clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff, available_guidelines=catalog)
    stages.append(stage)
    retrieval = retrieve_once(
        prepared.queries, evidence_provider, config, request_budget=llm.budget,
        clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff
    )
    stages.append(
        StageRecord(
            name="retrieve",
            status="partial" if any(f.kind != "no_results" for f in retrieval.failures) else "completed",
            detail=f"{retrieval.tool_calls} tool calls; {len(retrieval.evidence)} evidence items",
        )
    )
    draft, stage = _synthesize(spans, prepared, retrieval, llm, clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff)
    stages.append(stage)
    if draft is not None:
        draft = _attach_run_context(draft, prepared, retrieval)
        draft, changes = normalize_citations(draft, stage="synthesize")
        normalizations.extend(changes)

    if draft is not None:
        initial_draft = draft
        assessment = assess(
            draft, spans, retrieval.evidence, llm, clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff
        )
        initial_assessment = assessment
        stages.append(
            StageRecord(
                name="review",
                status="completed" if assessment.reviewer_available else "partial",
                detail=assessment.error,
            )
        )
        if (
            assessment.has_material_issue
            and assessment.can_revise
            and assessment.reviewer_available
            and config.allow_revision
            and llm.budget.can_afford_calls(2)
        ):
            revision_attempted = True
            candidate, revision_stage = _revise(
                draft, assessment, spans, prepared, retrieval, llm,
                clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff,
            )
            stages.append(revision_stage)
            if candidate is not None:
                candidate = _attach_run_context(candidate, prepared, retrieval)
                candidate, changes = normalize_citations(candidate, stage="revise")
                normalizations.extend(changes)
                revision_candidate = candidate
                if draft_digest(candidate) == draft_digest(draft):
                    stages.append(
                        StageRecord(
                            name="re_review",
                            status="skipped",
                            detail="unchanged revision rejected; original findings retained",
                        )
                    )
                    errors.append(
                        "revise: candidate was unchanged; original material findings retained"
                    )
                else:
                    candidate_assessment = assess(
                        candidate,
                        spans,
                        retrieval.evidence,
                        llm,
                        stage="re_review",
                        clinical_as_of=clinical_as_of,
                        knowledge_cutoff=knowledge_cutoff,
                        prior_material_findings=[f for f in assessment.findings if f.severity in {"critical", "major"}],
                    )
                    revision_assessment = candidate_assessment
                    stages.append(
                        StageRecord(
                            name="re_review",
                            status=(
                                "completed"
                                if candidate_assessment.reviewer_available
                                else "partial"
                            ),
                            detail=candidate_assessment.error,
                        )
                    )
                    if candidate_assessment.reviewer_available:
                        draft = candidate
                        assessment = candidate_assessment
                    else:
                        errors.append(
                            "re_review: revised draft was not reviewed and was rejected"
                        )

    errors.extend(_operational_errors(prepared, retrieval, stages, assessment))
    if draft is not None and assessment is not None:
        if assessment.draft_sha256 != draft_digest(draft):
            raise RuntimeError("selected report does not match its reviewed draft hash")
        report = _full_report(
            run_id=run_id,
            clinical_as_of=clinical_as_of,
            knowledge_cutoff=knowledge_cutoff,
            draft=draft,
            prepared=prepared,
            retrieval=retrieval,
            assessment=assessment,
            spans=spans,
            errors=errors,
        )
        if not report.decision_report_available:
            report = _restricted_report(
                run_id=run_id,
                clinical_as_of=clinical_as_of,
                knowledge_cutoff=knowledge_cutoff,
                spans=spans,
                prepared=prepared,
                retrieval=retrieval,
                draft=draft,
                assessment=assessment,
                reason="存在未解决的重大/严重问题，或修订后审阅仍未闭合",
                errors=errors,
            )
    else:
        report = _restricted_report(
            run_id=run_id,
            clinical_as_of=clinical_as_of,
            knowledge_cutoff=knowledge_cutoff,
            spans=spans,
            prepared=prepared,
            retrieval=retrieval,
            draft=None,
            assessment=None,
            reason="草稿生成失败或结构/来源校验失败",
            errors=errors,
        )

    metadata = RunMetadata(
        run_id=run_id,
        input_sha256=input_hash,
        commit=_current_commit(),
        started_at=started_at,
        finished_at=_utc_now(),
        execution_status=report.execution_status,
        review_status=report.review_status,
        decision_report_available=report.decision_report_available,
        config=config,
        stages=stages,
        model_calls=llm.budget.calls,
        tool_calls=retrieval.tool_calls,
        tool_operations=llm.budget.tool_operations,
        clinical_as_of=clinical_as_of,
        knowledge_cutoff=knowledge_cutoff,
        source_sha256=fingerprint,
        wall_time_seconds=time.monotonic() - started_clock,
        revision_attempted=revision_attempted,
        errors=list(dict.fromkeys(errors)),
        report_sha256=_report_digest(report),
        draft_evaluable=draft is not None,
        selected_draft_sha256=draft_digest(draft) if draft is not None else None,
        citation_normalizations=normalizations,
    )

    try:
        if hasattr(llm_provider, "responses"):
            atomic_write_text(run_dir / "provider_responses.internal.json", json.dumps(llm_provider.responses, ensure_ascii=False, indent=2))
        atomic_write_text(run_dir / "generation_candidates.internal.json", json.dumps(llm.candidates, ensure_ascii=False, indent=2))
        _write_json(run_dir / "preparation.json", prepared)
        _write_json(run_dir / "retrieval.json", retrieval)
        _write_json(run_dir / "facts.json", report.facts)
        evidence_dump = json.dumps(
            [item.model_dump(mode="json") for item in retrieval.evidence],
            ensure_ascii=False,
            indent=2,
        )
        atomic_write_text(run_dir / "evidence.json", evidence_dump + "\n")
        if draft is not None:
            _write_json(run_dir / "draft.json", draft)
        if initial_draft is not None and revision_attempted:
            _write_json(run_dir / "draft.initial.json", initial_draft)
        if revision_candidate is not None:
            _write_json(run_dir / "draft.revision.json", revision_candidate)
        if assessment is not None:
            _write_json(run_dir / "review.json", assessment)
        if initial_assessment is not None and revision_attempted:
            _write_json(run_dir / "review.initial.json", initial_assessment)
        if revision_assessment is not None:
            _write_json(run_dir / "review.revision.json", revision_assessment)
        atomic_write_text(run_dir / "report.md", render_markdown(report))
        atomic_write_text(run_dir / "report.html", render_html(report))
        _write_json(run_dir / "report.json", report)
        if draft is not None:
            evaluation_html = render_html(_research_draft_report(draft, report, spans, retrieval.evidence))
            atomic_write_text(run_dir / "draft_review.html", evaluation_html)
            metadata.draft_review_available = True
            metadata.draft_review_sha256 = hashlib.sha256(evaluation_html.encode("utf-8")).hexdigest()
        metadata.finished_at = _utc_now()
        metadata.wall_time_seconds = time.monotonic() - started_clock
        _write_json(run_dir / "run.json", metadata)
    except OSError as exc:
        metadata.execution_status = "failed"
        metadata.decision_report_available = False
        metadata.report_sha256 = None
        metadata.draft_review_available = False
        metadata.draft_review_sha256 = None
        metadata.errors.append(f"write: {type(exc).__name__}: {exc}")
        metadata.finished_at = _utc_now()
        for name in ("run.json", "report.json", "report.md", "report.html", "draft_review.html"):
            try:
                (run_dir / name).unlink(missing_ok=True)
            except OSError:
                pass
        try:
            _write_json(run_dir / "run.json", metadata)
        except OSError:
            pass
        return RunResult(run_dir=run_dir, metadata=metadata, report=None, exit_code=1)

    return RunResult(
        run_dir=run_dir,
        metadata=metadata,
        report=report,
        exit_code=_exit_code(metadata),
    )
