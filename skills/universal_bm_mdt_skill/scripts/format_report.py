import re
import copy
import html
from datetime import date
from typing import Dict, Any, List, Optional

from core.clinical_output_admission import valid_clinical_output


def _is_evidence_gap_citation(text: str) -> bool:
    """Return true for internal placeholder citations that are not real evidence."""
    text_lc = str(text or "").lower()
    markers = (
        "pmid 0",
        "no_hits",
        "returned 0 results",
        "0 results",
        "404",
        "not found",
        "lookup error",
        "lookup failed",
        "failed lookup",
        "evidence gap",
        "no successful",
        "insufficient evidence",
        "insufficiently supported",
        "reference needed",
        "no citation",
        "需在本会话进一步执行",
        "当前未调用工具检索",
        "证据缺口占位",
        "证据缺口",
        "证据不足",
        "未返回",
        "未获得",
        "无可审计",
        "未能",
        "不应视为已验证",
        "需临床医师补充",
        "补充关键文献",
    )
    return any(marker in text_lc for marker in markers)


def _display_tool_name(citation: Dict[str, Any]) -> str:
    raw_tool = citation.get("tool_name")
    tool = str(raw_tool or "").strip()
    if tool.lower() in {"", "none", "null"}:
        combined = " ".join(
            str(citation.get(key) or "")
            for key in ("citation", "claim", "source_core_summary")
        )
        if _is_evidence_gap_citation(combined) or citation.get("verified") is False:
            return "evidence_gap"
        return "patient_record"
    return tool


def _display_evidence_level(citation: Dict[str, Any]) -> str:
    ev = str(citation.get("evidence_level") or "").strip()
    tool = _display_tool_name(citation)
    citation_type = str(citation.get("citation_type") or "").strip().lower()
    citation_text = str(citation.get("citation") or "").strip().lower()
    if (
        tool == "drug_label_lookup_skill"
        or citation_type == "drug_label"
        or "dailymed" in citation_text
        or "openfda" in citation_text
    ):
        return "Drug label"
    return ev or "N/A"


_EMPTY_PLACEHOLDER_FALLBACK = "具体剂量/参数未在检索证据中明确，需临床医师基于患者个体情况决定"


def _collapse_adjacent_duplicate_inline_citations(text: str) -> str:
    """Collapse exact adjacent bracket citations without changing citation content."""
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"(\[[^\[\]]+\])(?:\s*\1)+", r"\1", text)
    return text


def _clean_empty_placeholder_text(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    text = value
    text = _collapse_adjacent_duplicate_inline_citations(text)
    empty_slot_patterns = [
        r"故统一说明为\s*[:：]\s*。",
        r"统一说明为\s*[:：]\s*。",
        r"具体为\s*[:：]\s*。",
        r"说明为\s*[:：]\s*。",
    ]
    for pattern in empty_slot_patterns:
        text = re.sub(pattern, f"故统一说明为：{_EMPTY_PLACEHOLDER_FALLBACK}。", text)
    return text


def _audit_display_metrics(
    audit_result: Optional[Dict[str, Any]],
    gate_1_passed: Optional[bool],
    gate_1_metrics: Optional[Dict[str, Any]],
    egr_score: Optional[float],
) -> tuple[Any, Any, Any, bool]:
    audit_result = audit_result or {}
    gate_1_metrics = gate_1_metrics or {}

    if gate_1_metrics:
        audit_egr = gate_1_metrics.get("egr", gate_1_metrics.get("evidence_grounding_rate"))
        audit_scr = gate_1_metrics.get("support_consistency_rate")
        audit_status_passed = bool(gate_1_metrics.get("passed"))
    else:
        audit_egr = audit_result.get("evidence_grounding_rate", audit_result.get("egr_score", egr_score))
        audit_scr = audit_result.get("support_consistency_rate")
        audit_status_passed = (
            bool(gate_1_passed)
            if gate_1_passed is not None
            else bool(audit_result.get("pass_threshold"))
        )

    patient_fact_traceability = (
        gate_1_metrics.get("patient_fact_traceability_rate") if gate_1_metrics
        else audit_result.get("patient_fact_traceability_rate")
    )

    # A failed gate is not an evidence score. If the audit did not supply a
    # metric, its result is unavailable rather than zero successful claims.
    return audit_egr, audit_scr, patient_fact_traceability, audit_status_passed


def _html_workflow_status_banner(report: Dict[str, Any]) -> str:
    metadata = report.get("report_metadata") or {}
    if not isinstance(metadata, dict):
        return ""

    completion_status = str(metadata.get("completion_status") or "unknown")
    status_labels = {
        "gates_passed": "全流程质量门通过",
        "completed_with_warnings": "已生成报告，含研究审阅警告",
        "research_report_saved_with_unresolved_gates": "已生成研究报告，质量门未全通过",
        "citation_audit_budget_exhausted_saved": "已生成研究报告，引用修订预算耗尽",
        "saved_no_completion_banner": "已保存报告，完成状态需复核",
    }
    status_label = status_labels.get(completion_status, completion_status)
    severity = "ok" if completion_status == "gates_passed" else "warn"
    warning_items = []
    for item in metadata.get("warning_reasons") or []:
        warning_items.append(str(item))
    for item in metadata.get("gate_1_soft_warnings") or []:
        warning_items.append(str(item))
    for item in metadata.get("actionability_warnings") or []:
        warning_items.append(str(item))
    for item in metadata.get("inline_citation_audit_errors") or []:
        warning_items.append(str(item))
    if metadata.get("failure_arbitration_warning"):
        warning_items.append(str(metadata.get("failure_arbitration_warning")))
    warning_items = [item for item in warning_items if item][:8]

    gates = [
        ("Gate 1", metadata.get("gate_1_passed")),
        ("Gate 2", metadata.get("gate_2_passed")),
        ("Gate 3", metadata.get("gate_3_passed")),
        ("Inline citation", metadata.get("inline_citation_audit_passed")),
    ]
    gate_text = " | ".join(
        f"{name}: {'PASS' if value is True else 'FAIL' if value is False else 'N/A'}"
        for name, value in gates
    )
    warnings_html = (
        _html_list(warning_items, empty="")
        if warning_items
        else '<p class="muted">无额外质量警告。</p>'
    )
    return (
        f'<section class="status-banner status-{severity}">'
        f'<h2>研究运行状态</h2>'
        f'<p><strong>{_h(status_label)}</strong></p>'
        f'<p class="muted">{_h(gate_text)}</p>'
        f'{warnings_html}'
        f'</section>'
    )


def _radionecrosis_score_is_cited(citations: List[Dict[str, Any]], score: Any) -> bool:
    if score in (None, "", [], {}):
        return False
    score_text = str(score)
    for citation in citations or []:
        if not isinstance(citation, dict):
            continue
        blob = " ".join(
            str(citation.get(key) or "")
            for key in ("claim", "citation", "source_core_summary", "verification_evidence")
        ).lower()
        if score_text in blob and ("radionecrosis" in blob or "放射性坏死" in blob or "坏死风险" in blob):
            return True
    return False


def academic_format_report(report_dict: Dict[str, Any]) -> tuple[Dict[str, Any], List[str]]:
    """Helper to parse, clean, and number all in-text citations in the clinical paragraphs.

    Replaces bracketed citations like [PubMed: PMID XXXXX] or [Patient MRI observation]
    with standard academic numbered tags [1], [2], etc., and compiles a beautiful bibliography.
    Additionally, cleans up mock placeholders like [PubMed: PMID 0].
    """
    processed_dict = copy.deepcopy(report_dict)
    unique_citations = []
    citation_to_idx = {}

    # 1. Clean up fake citation placeholders in any string value
    def clean_fake_citations(val: str) -> str:
        if not isinstance(val, str):
            return val
        # Replace PMID 0 placeholders with a professional clinical note
        val = re.sub(
            r'\[PubMed:\s*PMID\s*0\]|\[PubMed:PMID\s*0\]|\[PMID\s*0\]|\[PubMed:\s*0\]',
            '[未检索到支撑文献，以临床经验为准]',
            val,
            flags=re.IGNORECASE
        )
        return val

    # 2. Identify clinical in-text citations
    def is_citation_text(text: str) -> bool:
        text_lower = text.lower()
        keywords = [
            "pubmed", "pmid", "nccn", "esmo", "asco", "sno", "oncokb",
            "mri", "observation", "local:", "search_evidence", "no_hits",
            "openfda", "dailymed", "cns drug", "local_cns", "cns_penetration",
            "rxnav", "perioperative",
            "未检索到", "临床评估", "文献未明", "支撑文献"
        ]
        return any(kw in text_lower for kw in keywords)

    # 3. Clean and polish citation descriptions for the bibliography
    def clean_citation_details(text: str) -> str:
        if "patient mri" in text.lower() or "mri observation" in text.lower():
            return "患者头部脑转移/术后局部复发 MRI 影像学实际客观观测数据 (病例客观事实)"
        if "oncokb" in text.lower():
            return f"OncoKB 精准医学知识库临床指导分级证据 — {text}"
        if "nccn" in text.lower():
            cleaned = text.replace("practice tier:", "实践指南建议:").replace("(corpus_id=nccn_cns_full)", "").strip()
            return f"NCCN 临床实践指南：中枢神经系统肿瘤 (NCCN Guidelines for Central Nervous System Cancers) — {cleaned}"
        if "esmo" in text.lower():
            return f"ESMO 临床实践指南 (ESMO Clinical Practice Guidelines) — {text}"
        if "openfda" in text.lower() or "dailymed" in text.lower():
            return f"药品说明书/标签数据库证据 — {text}"
        if "cns drug" in text.lower() or "local_cns" in text.lower() or "cns_penetration" in text.lower():
            return f"本地 CNS 药物穿透数据库证据 — {text}"
        if "rxnav" in text.lower():
            return f"NLM RxNav 药物相互作用数据库证据 — {text}"
        if "perioperative" in text.lower() or "围手术期" in text:
            return f"本地围手术期用药管理数据库证据 — {text}"
        if _is_evidence_gap_citation(text) or "未检索到" in text or "支撑文献" in text:
            return "提示：该治疗推荐当前未检索到特定物理文献支持，需由临床医师依据临床指南与经验评估决策"
        if "pmid" in text.lower():
            # Format bare PMIDs beautifully
            pmid_match = re.search(r'\d+', text)
            pmid_str = pmid_match.group(0) if pmid_match else text
            return f"PubMed 文献索引及摘要检索库 (PMID: {pmid_str}) — 脑转移相关临床研究证据"
        return text

    def replace_citation_match(match):
        cit_text = match.group(1).strip()
        if _is_evidence_gap_citation(cit_text):
            return "（证据缺口：本会话未检索到可审计物理证据）"
        if not is_citation_text(cit_text):
            # Not a clinical citation, return matched brackets unchanged
            return match.group(0)

        cleaned = clean_citation_details(cit_text)
        if cleaned in citation_to_idx:
            idx = citation_to_idx[cleaned]
        else:
            unique_citations.append(cleaned)
            idx = len(unique_citations)
            citation_to_idx[cleaned] = idx
        return f"[{idx}]"

    def collapse_duplicate_numeric_citations(val: str) -> str:
        """Collapse adjacent duplicate rendered citations, e.g. [5][5] -> [5]."""
        previous = None
        while previous != val:
            previous = val
            val = re.sub(r'(\[\d+\])\]+', r'\1', val)
            val = re.sub(r'(\[(\d+)\])(?:\s*\[\2\])+', r'\1', val)
        return val

    def process_string(val: str) -> str:
        if not isinstance(val, str):
            return val
        val = _clean_empty_placeholder_text(val)
        val = clean_fake_citations(val)
        # Regex to match content inside brackets
        val = re.sub(r'\[([^\]]+)\]', replace_citation_match, val)
        val = collapse_duplicate_numeric_citations(val)
        return val

    # Recursively traverse dict/list structures
    def process_node(node: Any) -> Any:
        if isinstance(node, dict):
            return {k: process_node(v) for k, v in node.items()}
        elif isinstance(node, list):
            return [process_node(v) for v in node]
        elif isinstance(node, str):
            return process_string(node)
        return node

    # Only process the specific clinical narrative text modules in processed_dict
    text_modules = [
        "primary_tumor_assessment", "molecular_profile", "surgical_assessment",
        "radiation_plan", "systemic_therapy_recommendation", "follow_up_protocol",
        "mdt_consensus", "overall_confidence", "prognostic_assessment", "treatment_options"
    ]
    for key in text_modules:
        if key in processed_dict:
            processed_dict[key] = process_node(processed_dict[key])

    if "patient_summary" in processed_dict:
        processed_dict["patient_summary"] = process_node(processed_dict["patient_summary"])
    if "imaging_assessment" in processed_dict:
        processed_dict["imaging_assessment"] = process_node(processed_dict["imaging_assessment"])

    return processed_dict, unique_citations


def _shorten_table_cell(value: Any, max_len: int = 180) -> str:
    text = str(value or "N/A").replace("\n", " ").replace("|", "\\|").strip()
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _latest_sa_outputs(sa_outputs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Return one output per specialist, keeping the newest revision."""
    latest: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    for rec in sa_outputs or []:
        if not isinstance(rec, dict):
            continue
        agent = rec.get("agent")
        if not agent:
            continue
        if agent not in latest:
            order.append(agent)
        latest[agent] = rec
    return [latest[agent] for agent in order if agent in latest]


def _is_internal_reasoning_text(value: Any) -> bool:
    text = str(value or "").strip().lower()
    if not text:
        return False
    markers = (
        "step1", "step 1", "step2", "step 2", "step3", "step 3",
        "latent extraction", "revision focus", "tool_call_loop",
        "orchestrator revision request",
    )
    return any(marker in text for marker in markers)


def _render_plain_list(items: Any, max_items: int = 5, max_len: int = 360) -> str:
    if not items:
        return "未提供"
    if isinstance(items, str):
        return _shorten_table_cell(items, max_len)
    if isinstance(items, dict):
        parts = []
        for key, value in list(items.items())[:max_items]:
            if value in (None, "", [], {}):
                continue
            parts.append(f"{key}: {_fmt_value(value)}")
        return _shorten_table_cell("；".join(parts) if parts else "未提供", max_len)
    if isinstance(items, list):
        parts = []
        for item in items[:max_items]:
            if isinstance(item, dict):
                claim = item.get("claim") or item.get("summary") or item.get("rationale") or item.get("citation")
                parts.append(_fmt_value(claim))
            else:
                parts.append(_fmt_value(item))
        return _shorten_table_cell("；".join(p for p in parts if p), max_len)
    return _shorten_table_cell(items, max_len)


def _render_medication_holding(items: Any, max_items: int = 6) -> str:
    if not items:
        return "未提供"
    if not isinstance(items, list):
        return _render_plain_list(items, max_items=max_items, max_len=420)

    rendered = []
    for item in items[:max_items]:
        text = str(item or "").strip()
        if not text:
            continue
        drug = text.split(":", 1)[0].strip()
        if "no local periop db hit" in text.lower():
            rendered.append(f"{drug}: 停复药窗口未获本地围术期证据")
        else:
            rendered.append(_shorten_table_cell(text, 120))
    remaining = len(items) - len(items[:max_items])
    if remaining > 0:
        rendered.append(f"另有 {remaining} 项需药学/麻醉复核")
    return "；".join(rendered) if rendered else "未提供"


def _render_systemic_contract(report: Dict[str, Any]) -> List[str]:
    assessment = report.get("systemic_assessment")
    if not isinstance(assessment, dict):
        return []
    pharmacy_reviewed = (
        report.get("payload_version") == "3.0.0"
        or report.get("contract_id") == "TTBM-MDT-PHARMACY"
        or isinstance(report.get("pharmacy_assessment"), dict)
    )
    heading = "肿瘤内科方案草稿与条件（药学另审）" if pharmacy_reviewed else "系统治疗方案与实施条件（结构化）"
    lines = [f"### {heading}", ""]
    citations = {c.get("claim_id"): c.get("citation", "") for c in report.get("claim_citations", []) if c.get("claim_id")}
    def evidence(ids):
        return "；".join(f"{ref}: {citations.get(ref) or '引用未回填'}" for ref in ids)
    context = assessment.get("decision_context") or {}
    source_revision = assessment.get('source_revision')
    lines += [f"- 来源：{assessment.get('source_sa_output_id') or '未提供'}；revision：{source_revision if source_revision is not None else '未提供'}",
              f"- 本次问题：{context.get('clinical_question', '')}；目标：{context.get('treatment_goal', '')}；临床时点：{context.get('clinical_as_of') or '未提供'}"]
    current = assessment.get("current_regimen") or {}
    for c in current.get("components", []):
        lines.append(f"- 当前处方记录：{c.get('raw_drug_name') or c.get('drug_name', '')}；{c.get('status', '')}；{c.get('route') or '途径未提供'}；{c.get('observed_at') or '日期未提供'}；{c.get('fact_ref') or '出处未提供'}")
    if current.get("identity_uncertainty"):
        lines.append(f"- 处方身份待确认：{current['identity_uncertainty']}")
    for episode in assessment.get("treatment_history", []):
        date_span = f"{episode.get('start_date') or ''}—{episode.get('end_date') or ''}"
        if (episode.get('end_date_basis') == 'last_recorded_administration'
                and episode.get('end_date_is_confirmed_permanent_stop') is False):
            date_span += "（后者为末次记录给药，非确证永久停药）"
        elif (episode.get('end_date_basis') == 'observed'
                and episode.get('end_date_is_confirmed_permanent_stop') is True):
            date_span += "（后者为已确证永久停药日期）"
        line_number = episode.get('line_number')
        line_certainty = episode.get('line_certainty') or 'unknown'
        line_text = (f"{line_number} 线" if line_certainty == 'exact' and line_number is not None
                     else f"约 {line_number} 线" if line_certainty == 'approximate' and line_number is not None
                     else "未能精确判定")
        lines.append(f"- 治疗史 {episode.get('episode_id', '')}：{date_span}；线次：{line_text}（{line_certainty}）；{', '.join(c.get('drug_name', '') for c in episode.get('components', []))}；反应：{episode.get('response_by_compartment', '')}；变更原因：{episode.get('change_reason') or '未提供'}")
    for compartment in assessment.get("disease_compartments", []):
        lines.append(f"- 疾病区室 {compartment.get('compartment', '')}：{compartment.get('assessment', '')}")
    exposure = report.get("cns_exposure_assessment") or {}
    if exposure:
        lines.append(f"- CNS暴露证据：{exposure.get('evidence_status', '')}；分类：{exposure.get('penetrance_category') or '未确定'}；{exposure.get('limitations', '')}")
    for option in assessment.get("systemic_options", []):
        lines += [f"**{option.get('option_id', '')} · {option.get('title', '')}**", "",
                  f"- 行动：{option.get('action', '')}", f"- 依据：{option.get('rationale', '')}",
                  f"- 选择条件：{option.get('when_to_choose', '')}", f"- 限制：{option.get('limitations', '')}",
                  f"- 备选与不选理由：{option.get('alternatives_and_rejections', '')}"]
        if option.get("evidence_ids"):
            lines.append(f"- 方案证据：{evidence(option['evidence_ids'])}")
        for c in option.get("components", []):
            dose = "" if c.get("dose_value") is None else f"{c['dose_value']} {c.get('dose_unit') or ''}"
            lines.append(f"- 组件：{c.get('drug_name', '')}；{c.get('route') or ''}；{c.get('status', '')}；{dose}；{c.get('dose_basis') or ''}；{c.get('administration_days') or ''}；{c.get('cycle') or ''}；{evidence(c.get('evidence_ids', []))}")
        lines.append("")
    for condition in assessment.get("eligibility_and_safety", []):
        fact = condition.get("patient_fact") or {}
        lines += [f"- 安全/支持：{condition.get('parameter', '')}；规则：{condition.get('rule_statement') or '未提供'}；患者值：{fact.get('value') or '未提供'}；日期：{fact.get('observed_at') or '未提供'}；下一步：{condition.get('prerequisite_action', '')}；{condition.get('toxicity_adjustment_or_support', '')}"]
        if condition.get("rule_evidence_ids"):
            lines.append(f"  规则证据：{evidence(condition['rule_evidence_ids'])}")
    for follow in assessment.get("monitoring_and_reassessment", []):
        lines += [f"- 复评：{follow.get('monitoring', '')}；{follow.get('timing') or '时间未提供'}；继续条件：{follow.get('continue_condition', '')}；停换触发：{follow.get('hold_or_switch_trigger', '')}"]
    for gap in assessment.get("decision_gaps", []):
        lines += [f"- 待补问题 {gap.get('gap_id', '')}：{gap.get('decision_impact', '')}；{gap.get('responsible_party', '')}：{gap.get('next_action', '')}；补齐前：{gap.get('limitation_until_resolved', '')}；补齐后：{gap.get('branches_after_resolution', '')}"]
    lines += [""]
    return lines


def _render_systemic_contract_warnings(report: Dict[str, Any]) -> List[str]:
    warnings = report.get("systemic_contract_warnings") or []
    if not warnings:
        return []
    return [*(f"- 系统治疗契约提示：{warning}" for warning in warnings), ""]


def _render_pharmacy_contract(report: Dict[str, Any]) -> List[str]:
    review = report.get("pharmacy_assessment")
    validation = report.get("workflow_validation")
    if not isinstance(review, dict) and not isinstance(validation, dict):
        return []
    lines = ["### 独立药学审查与程序验证", ""]
    citations = {c.get("claim_id"): c.get("citation", "") for c in report.get("claim_citations", []) if c.get("claim_id")}
    def evidence(ids):
        return "；".join(f"{ref}: {citations.get(ref) or '引用未回填'}" for ref in ids)
    if isinstance(review, dict):
        lines += [f"- 药学来源：{review.get('source_sa_output_id') or '未提供'}；revision：{review.get('source_revision')}",
                  f"- 上游版本hash：{review.get('source_context_sha256') or '未提供'}"]
        for row in review.get("option_reviews", []):
            lines.append(f"- 方案 {row.get('source_option_id')}：{row.get('status')}；{row.get('assessment')}；限制：{row.get('limitations')}；{evidence(row.get('evidence_ids', []))}")
        for row in review.get("eligibility_and_safety", []):
            fact = row.get("patient_fact") or {}
            lines.append(f"- 药学条件 {row.get('parameter')}：{row.get('rule_statement') or '规则待取证'}；患者记录：{fact.get('value') or '未提供'}；日期：{fact.get('observed_at') or '未提供'}；{row.get('prerequisite_action')}；{row.get('toxicity_adjustment_or_support')}；{evidence(row.get('rule_evidence_ids', []))}")
        for row in review.get("monitoring_and_reassessment", []):
            lines.append(f"- 药学复评：{row.get('monitoring')}；{row.get('timing') or '时间待明确'}；继续条件：{row.get('continue_condition')}；停换触发：{row.get('hold_or_switch_trigger')}；{evidence(row.get('evidence_ids', []))}")
        for row in review.get("fact_checks", []):
            lines.append(f"- 事实核对 {row.get('parameter')}：{row.get('status')}；{row.get('assessment')}；原句：{row.get('source_quote') or '未提供'}")
        for row in review.get("evidence_obligations", []):
            lines.append(f"- 取证任务 {row.get('drug_or_regimen')} / {row.get('purpose')}：{row.get('status')}；{row.get('explanation')}")
        for row in review.get("findings", []):
            lines.append(f"- 药学问题：{row.get('description')}；责任：{row.get('owner')}；下一步：{row.get('repair_instruction')}")
        lines.append(f"- 药学限制：{review.get('limitations', '')}")
    if isinstance(validation, dict):
        lines.append(f"- 程序验证：{validation.get('status')}；范围：{validation.get('scope')}；该状态不代表临床批准。")
        for row in validation.get("findings", []):
            lines.append(f"- 程序核对问题：{row.get('description')}；责任：{row.get('owner')}；下一步：{row.get('repair_instruction')}")
    lines.append("")
    return lines


def _render_treatment_options_table(processed_dict: Dict[str, Any]) -> List[str]:
    options = processed_dict.get("treatment_options") or []
    lines = [
        "### 4.1 Orchestrator 多方案综合路径 (Treatment Options)",
        "| 顺序 | 方案 ID | 领域 | 行动/方案 | 置信度 | 何时选择 | 主要风险/限制 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    if not isinstance(options, list) or not options:
        consensus = processed_dict.get("mdt_consensus", "N/A")
        lines.append(
            f"| 1 | consensus_only | 综合共识 | {_shorten_table_cell(consensus, 220)} | N/A | "
            "未提供结构化 treatment_options | 需回看 MDT 共识正文 |"
        )
        return lines

    for idx, option in enumerate(options, 1):
        if not isinstance(option, dict):
            lines.append(f"| {idx} | option_{idx} | N/A | {_shorten_table_cell(option)} | N/A | N/A | N/A |")
            continue
        confidence = option.get("confidence")
        confidence_text = f"{float(confidence):.2f}" if isinstance(confidence, (int, float)) else "N/A"
        lines.append(
            f"| {idx} | {_shorten_table_cell(option.get('option_id'), 48)} | "
            f"{_shorten_table_cell(option.get('domain'), 48)} | "
            f"{_shorten_table_cell(option.get('modality_or_action'), 120)} | "
            f"{confidence_text} | "
            f"{_shorten_table_cell(option.get('when_to_choose'), 180)} | "
            f"{_shorten_table_cell(option.get('risks_or_limitations'), 180)} |"
        )
    return lines


def _render_kdp_vote_summary(sa_outputs: List[Dict[str, Any]]) -> List[str]:
    rows: list[dict[str, Any]] = []
    for rec in sa_outputs or []:
        if not valid_clinical_output(rec):
            continue
        agent = rec.get("agent", "unknown")
        output = rec.get("output") or {}
        for vote in output.get("kdp_votes") or []:
            if not isinstance(vote, dict):
                continue
            rows.append({
                "agent": agent,
                "kdp_id": vote.get("kdp_id"),
                "chosen_option": vote.get("chosen_option"),
                "confidence": vote.get("confidence"),
                "evidence_level": vote.get("evidence_level"),
                "rationale_summary": vote.get("rationale_summary"),
            })

    lines = [
        "",
        "### 4.2 专科 KDP 投票摘要 (Observed SA Votes)",
        "| KDP | 专科 Agent | 选择 | 置信度 | 证据级别 | 理由摘要 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    if not rows:
        lines.append("| N/A | N/A | 未记录结构化 KDP 投票 | N/A | N/A | N/A |")
        return lines

    for row in rows:
        confidence = row.get("confidence")
        confidence_text = f"{float(confidence):.2f}" if isinstance(confidence, (int, float)) else "N/A"
        lines.append(
            f"| {_shorten_table_cell(row.get('kdp_id'), 60)} | "
            f"{_shorten_table_cell(row.get('agent'), 60)} | "
            f"{_shorten_table_cell(row.get('chosen_option'), 120)} | "
            f"{confidence_text} | "
            f"{_shorten_table_cell(row.get('evidence_level'), 60)} | "
            f"{_shorten_table_cell(row.get('rationale_summary'), 180)} |"
        )
    return lines


def _fmt_value(value: Any, default: str = "N/A") -> str:
    if value is None or value == "":
        return default
    if isinstance(value, list):
        rendered = [_fmt_value(v, default) for v in value if v not in (None, "", [], {})]
        return "；".join(rendered) if rendered else default
    if isinstance(value, dict):
        rendered = []
        for key, val in value.items():
            if val in (None, "", [], {}):
                continue
            rendered.append(f"{key}: {_fmt_value(val, default)}")
        return "；".join(rendered) if rendered else default
    return str(_clean_empty_placeholder_text(value))


def _fmt_measure(value: Any, unit: str, default: str = "未提供") -> str:
    text = _fmt_value(value, default)
    return text if text == default else f"{text} {unit}"


def _render_regimen_summary(regimens: List[Dict[str, Any]]) -> str:
    rendered = []
    for regimen in regimens or []:
        if not isinstance(regimen, dict):
            continue
        modality = regimen.get("modality", "N/A")
        total = regimen.get("total_dose_gy")
        fractions = regimen.get("fractions")
        intent = regimen.get("intent", "N/A")
        target = regimen.get("lesion_target", "")
        dose = f"{total:g} Gy/{fractions}次" if isinstance(total, (int, float)) and fractions else "剂量未结构化"
        rendered.append(f"{modality} {dose}（{intent}；{target or 'target N/A'}）")
    return "；".join(rendered) if rendered else "未提供结构化放疗剂量"


def _render_specialist_core(agent: str, output: Dict[str, Any]) -> List[str]:
    if agent == "imaging-specialist":
        mass_effect = output.get("mass_effect") or output.get("mass_effect_level")
        finding = (
            output.get("key_imaging_findings")
            or output.get("location_details")
            or "未提供结构化影像总结"
        )
        return [
            f"  - 病灶数量：{_fmt_measure(output.get('lesion_count'), '个')}；最大径：{_fmt_measure(output.get('max_diameter_cm'), 'cm')}；占位效应：{_fmt_value(mass_effect)}。",
            f"  - 关键影像判断：{_shorten_table_cell(finding, 520)}",
        ]

    if agent == "primary-oncology-specialist":
        drug = output.get("recommended_systemic_drug") or output.get("systemic_therapy_regimen")
        treatment_line = output.get("treatment_line")
        certainty = output.get("treatment_line_certainty") or "unknown"
        if certainty == "exact" and treatment_line is not None:
            treatment_line_text = f"{_fmt_value(treatment_line)} 线"
        elif certainty == "approximate" and treatment_line is not None:
            treatment_line_text = f"约 {_fmt_value(treatment_line)} 线"
        else:
            treatment_line_text = "未能精确判定"
        lines = [
            f"  - 原发/系统状态：{_fmt_value(output.get('systemic_control_status'))}；治疗线数：{treatment_line_text}（{certainty}）；KPS：{_fmt_value(output.get('kps_score'))}。",
            f"  - CNS活性/系统治疗：CNS penetrance={_fmt_value(output.get('cns_penetrance_level'))}；推荐/排除方向={_fmt_value(drug)}。",
        ]
        if output.get("treatment_line_summary"):
            lines.insert(1, f"  - 治疗线摘要：{_shorten_table_cell(output.get('treatment_line_summary'), 520)}")
        rejected = _render_plain_list(output.get("local_rejected_alternatives"), max_items=3, max_len=420)
        if rejected != "未提供":
            lines.append(f"  - 明确排除/保留不确定性：{rejected}")
        return lines

    if agent == "molecular-pathology-specialist":
        lines = []
        variant_details = output.get("variant_details") or []
        if variant_details:
            lines.append("  - 分子结果与解释：")
            for item in variant_details[:6]:
                lines.append(f"    - {_shorten_table_cell(item, 420)}")
        else:
            lines.append("  - 分子结果与解释：未提供明确驱动基因/变异谱。")

        testing = output.get("testing_priority") or output.get("further_testing_priority")
        lines.append(
            f"  - 是否需补充分子检测：{'是' if output.get('further_testing_required') else '否'}；"
            f"优先补测：{_shorten_table_cell(testing, 420)}"
        )
        therapy_options = output.get("therapy_options") or []
        if therapy_options:
            lines.append("  - 条件性治疗选项/排除点：")
            for opt in therapy_options[:4]:
                if isinstance(opt, dict):
                    lines.append(
                        f"    - {_fmt_value(opt.get('drug_name'))}: "
                        f"{_shorten_table_cell(opt.get('rationale') or opt.get('indication'), 360)}"
                    )
                else:
                    lines.append(f"    - {_shorten_table_cell(opt, 360)}")
        else:
            lines.append("  - 条件性治疗选项/排除点：未匹配到可直接执行的靶向治疗选项。")
        return lines

    if agent == "neurosurgery-specialist":
        rationale = _render_plain_list(output.get("surgical_rationale"), max_items=3, max_len=520)
        if rationale == "未提供" and not _is_internal_reasoning_text(output.get("reasoning")):
            rationale = _render_plain_list(output.get("reasoning"), max_items=1, max_len=520)
        return [
            f"  - 手术方向：{_fmt_value(output.get('surgical_goal'))}；紧急性：{_fmt_value(output.get('surgical_urgency') or output.get('treatment_urgency'))}；ASA：{_fmt_value(output.get('anesthesia_risk_asa') or output.get('asa_class'))}。",
            f"  - 出血/围术期风险：{_fmt_value(output.get('bleeding_risk_concern'))}；停复药参数：{_render_medication_holding(output.get('medication_holding'))}",
            f"  - 神外理由：{rationale}",
        ]

    if agent == "radiation-oncology-specialist":
        rn_score = output.get("radionecrosis_risk_score")
        rn_text = (
            _fmt_value(rn_score)
            if _radionecrosis_score_is_cited(output.get("radiation_citations") or [], rn_score)
            else "需结合既往剂量分布、病灶体积和随访影像综合评估"
        )
        lines = [
            f"  - 推荐放疗技术：{_fmt_value(output.get('radiation_modality'))}；结构化剂量：{_render_regimen_summary(output.get('recommended_regimens') or [])}。",
            f"  - 剂量文本：{_fmt_value(output.get('dose_fractionation'))}；放射性坏死风险：{rn_text}。",
        ]
        alternatives = _render_plain_list(output.get("local_rejected_alternatives"), max_items=3, max_len=420)
        if alternatives != "未提供":
            lines.append(f"  - 备选/限制说明：{alternatives}")
        return lines

    return [f"  {_shorten_table_cell(_fmt_value(output), 520)}"]


def _specialist_citations(output: Dict[str, Any]) -> List[Dict[str, Any]]:
    citations: List[Dict[str, Any]] = []
    for key in (
        "oncology_citations", "surgical_rationale", "neurosurgery_citations",
        "surgical_citations", "radiation_citations", "molecular_citations",
        "imaging_citations",
    ):
        values = output.get(key) or []
        if isinstance(values, dict):
            values = [values]
        if isinstance(values, list):
            citations.extend(c for c in values if isinstance(c, dict))
    return citations


def _is_displayable_specialist_output(output: Dict[str, Any]) -> bool:
    if not isinstance(output, dict):
        return False
    if output.get("_note") == "structured extraction failed":
        return False
    if output.get("_loop_diagnostics"):
        return False
    return True


def _extract_age_from_summary(processed_dict: Dict[str, Any]) -> str:
    demographics = str((processed_dict.get("patient_summary") or {}).get("patient_demographics") or "")
    match = re.search(r"(\d{1,3})\s*岁", demographics)
    return match.group(1) if match else "N/A"


def _extracranial_status_text(processed_dict: Dict[str, Any]) -> str:
    text = " ".join(
        str(processed_dict.get(k) or "")
        for k in ("patient_summary", "primary_tumor_assessment", "systemic_therapy_recommendation", "overall_confidence")
    )
    has_extra = any(term in text for term in ("肺", "肝", "颅外", "全身", "M1", "IV期", "转移"))
    has_progress = any(term in text for term in ("进展", "PD", "多线", "四线", "五线", "无可操作", "unknown"))
    if has_extra and has_progress:
        return "存在颅外转移/多线治疗背景；最新系统控制状态未能可靠确认为稳定。"
    if has_extra:
        return "存在颅外转移记录；当前控制状态需结合最新胸腹盆影像确认。"
    return "未从结构化报告中确认颅外转移状态。"


def _render_prognostic_module(processed_dict: Dict[str, Any]) -> List[str]:
    assessment = processed_dict.get("prognostic_assessment")
    lines = [
        "## Module 7: 预后评估 (Prognostic Assessment)",
        "",
    ]
    if assessment:
        lines.append(str(assessment))
    else:
        lines.append(
            "Orchestrator 未提供结构化 prognostic_assessment；展示层不生成 DS-GPA 分值、"
            "中位生存期、颅外控制状态或治疗意图判断。"
        )
    return lines


def _agreement_warning(kendall_w: Optional[float], pairwise_kappa: Optional[float], conflict_records: List[Dict[str, Any]]) -> str:
    low_w = kendall_w is not None and kendall_w < 0.5
    low_kappa = pairwise_kappa is not None and pairwise_kappa < 0.2
    if conflict_records:
        return "已生成结构化冲突记录，见下表。"
    if low_w or low_kappa:
        return (
            "未生成结构化冲突记录，但一致性统计偏低；这通常提示 KDP 选项命名不一致、专科侧重点不同，"
            "或存在未被 conflict_records 捕获的临床分歧。请重点回看 Module 4.2 的专科投票。"
        )
    if kendall_w is None or pairwise_kappa is None:
        return "未生成结构化冲突记录；一致性统计未提供，不能据此推断专科意见一致。"
    return "未生成结构化冲突记录；一致性指标未提示明显跨专科分歧。"


def _render_safety_invariant_summary(
    gate_3_passed: Optional[bool], safety_audit: Optional[Dict[str, Any]],
) -> List[str]:
    safety_audit = safety_audit or {}
    critical = safety_audit.get("critical_violations") or []
    major = safety_audit.get("major_violations") or []
    minor = safety_audit.get("minor_violations") or []
    executed = gate_3_passed is not None
    gate_text = (
        "⚠️ 未执行" if not executed
        else "✅ 通过" if gate_3_passed and not critical
        else "❌ 未通过"
    )
    warning_text = lambda items: (
        "未评估" if not executed else "无" if not items else len(items)
    )
    lines = [
        "本模块仅呈现安全门控的实际运行摘要，不再填充与当前病例无关的静态规则示例。",
        "| 项目 | 结果 | 说明 |",
        "| :--- | :--- | :--- |",
        f"| Gate 3 Critical Safety Invariants | {gate_text} | "
        f"{'未运行 Gate 3，不作安全通过/失败判断' if not executed else f'critical violations: {len(critical)}'} |",
        f"| Major warnings | {warning_text(major)} | 需人工关注但不一定阻断提交 |",
        f"| Minor alerts | {warning_text(minor)} | 信息性提示 |",
    ]
    for label, items in (("Critical", critical), ("Major", major), ("Minor", minor)):
        for item in items[:8]:
            if isinstance(item, dict):
                lines.append(
                    f"- **{label}** `{item.get('rule_id', 'N/A')}` {item.get('rule_name', '')}: "
                    f"{item.get('description') or item.get('message') or item}"
                )
            else:
                lines.append(f"- **{label}** {item}")
    return lines

def generate_markdown_report(
    report_dict: Dict[str, Any],
    thread_id: str,
    gate_3_passed: Optional[bool],
    safety_audit: Optional[Dict[str, Any]],
    sa_outputs: List[Dict[str, Any]],
    conflict_records: List[Dict[str, Any]],
    kendall_w: Optional[float] = None,
    pairwise_kappa: Optional[float] = None,
    conflicts_detected: int = 0,
    audit_result: Optional[Dict[str, Any]] = None,
    gate_1_passed: Optional[bool] = None,
    gate_1_metrics: Optional[Dict[str, Any]] = None,
    egr_score: Optional[float] = None,
) -> str:
    """Deterministic, high-fidelity report formatter for universal_bm_mdt_skill.

    Translates the latent LLM-generated MDTFinalReport schema and deterministic graph state
    into a beautiful, professional, double-column and structured Chinese clinical MDT report,
    perfectly restoring the stable V8 layout (Module 0 to Module 8) with all original tables
    and individual specialist suggestions.
    """

    sa_outputs = _latest_sa_outputs(sa_outputs)
    audit_result = audit_result or {}

    # 1. Weave citations into individual modules if the LLM forgot to insert inline tags
    claim_citations = report_dict.get("claim_citations", [])

    # Map each module key to its source specialist names
    module_sa_map = {
        "imaging_assessment": ["imaging-specialist", "imaging_specialist"],
        "primary_tumor_assessment": ["primary-oncology-specialist", "primary_oncology_specialist"],
        "molecular_profile": ["molecular-pathology-specialist", "molecular_pathology_specialist"],
        "surgical_assessment": ["neurosurgery-specialist", "neurosurgery_specialist"],
        "radiation_plan": ["radiation-oncology-specialist", "radiation_oncology_specialist"],
        "systemic_therapy_recommendation": ["primary-oncology-specialist", "primary_oncology_specialist"],
    }

    # Process each module's text to ensure inline citations are present
    for mod_key, sa_names in module_sa_map.items():
        if mod_key not in report_dict:
            continue

        # Get the citations associated with this module's SAs
        mod_citations = []
        for c in claim_citations:
            source = c.get("source_agent", "")
            if source in sa_names:
                mod_citations.append(c)

        if not mod_citations:
            continue

        # Extract text content
        val = report_dict[mod_key]
        if isinstance(val, dict):
            # For imaging assessment, we weave into key_imaging_findings
            findings = val.get("key_imaging_findings", "")
            if findings and "Not assessed" not in findings:
                if "[" not in findings:
                    cit_tags = []
                    for c in mod_citations:
                        cit_val = c.get("citation", "")
                        if "PMID" in cit_val or "PMID:" in cit_val:
                            pmid = cit_val.replace("PMID:", "").replace("PMID", "").strip()
                            cit_tags.append(f"[PubMed: PMID {pmid}]")
                        else:
                            cit_tags.append(f"[{cit_val}]")
                    if cit_tags:
                        val["key_imaging_findings"] = findings + " " + " ".join(list(set(cit_tags)))
        elif isinstance(val, str) and "Not assessed" not in val and val.strip():
            if "[" not in val:
                if _is_evidence_gap_citation(val):
                    continue
                cit_tags = []
                for c in mod_citations:
                    cit_val = c.get("citation", "")
                    if "PMID" in cit_val or "PMID:" in cit_val:
                        pmid = cit_val.replace("PMID:", "").replace("PMID", "").strip()
                        cit_tags.append(f"[PubMed: PMID {pmid}]")
                    else:
                        cit_tags.append(f"[{cit_val}]")
                if cit_tags:
                    report_dict[mod_key] = val + " " + " ".join(list(set(cit_tags)))

    # 2. Perform the academic formatting pass on a deep copy
    # This leaves the original report_dict mutated and intact for backwards unit test compatibility,
    # but builds the premium, academic, numbered report for clinicians!
    processed_dict, unique_citations = academic_format_report(report_dict)

    audit_egr, audit_scr, audit_patient_fact_traceability, audit_status_passed = _audit_display_metrics(
        audit_result,
        gate_1_passed,
        gate_1_metrics,
        egr_score,
    )
    audit_status_text = "✅ **审计通过 (AUDIT PASSED)**" if audit_status_passed else "⚠️ **审计未完全通过 (AUDIT WARNING/FAILED)**"
    metric_details = gate_1_metrics or audit_result.get("_python_metrics") or {}
    audit_complete = audit_result.get("audit_execution_status") == "complete"
    egr_na_text = ("无外部证据 claim，EGR 不适用" if audit_complete
                   and metric_details.get("external_count") == 0
                   else "逐 claim 审计未完成，不可临床解释")
    patient_na_text = ("无患者观察，患者记录溯源率不适用" if audit_complete
                       and metric_details.get("patient_fact_count") == 0
                       else "审计未完成或旧运行未保存该指标")
    generated_date = date.today().isoformat()
    metadata = report_dict.get("report_metadata") or {}
    completion_status = str(metadata.get("completion_status") or "")
    if audit_status_passed:
        audit_intro = "本次多学科决议已通过 EBM 证据质量审计验证："
    elif completion_status == "completed_with_warnings":
        audit_intro = "本次多学科决议存在证据质量审计警报，后续质量门已完成，相关警示仍需人工复核："
    else:
        audit_intro = "本次多学科决议存在证据质量审计警报，质量门未全部通过；报告仅供研究复核，未获临床批准："
    if completion_status == "gates_passed":
        consultation_status = "✅ 通过 (PASSED)"
    elif completion_status == "completed_with_warnings":
        consultation_status = "⚠️ 带警告完成 (REVIEW REQUIRED)"
    elif completion_status == "research_report_saved_with_unresolved_gates":
        consultation_status = "⚠️ 研究报告，质量门未全通过"
    else:
        consultation_status = "❌ 阻断或状态未明"

    # 3. Build Markdown Lines in the CLASSIC V8 9-MODULE STRUCTURE (Module 0 to Module 8)
    md_lines = []

    # Title & Session ID Banner
    md_lines.extend([
        f"# MDT 多学科综合诊疗报告",
        f"",
        f"**报告编号**: MDT-{thread_id}  ",
        f"**生成时间**: {generated_date}  ",
        f"**会诊状态**: {consultation_status}  ",
        f"**总体决策置信度**: {processed_dict.get('overall_confidence', 'High')}  ",
        f"",
        f"---",
        f"",
        f"## Module 0: 患者信息与病例摘要 (Executive Summary)",
        f"",
        f"### 0.1 结构化摘要表",
        f"| 项目 | 内容 |",
        f"| :--- | :--- |",
        f"| **患者ID / 住院号 (Patient ID)** | {processed_dict.get('patient_summary', {}).get('patient_id', 'N/A')} |",
        f"| **就诊序列 (Visit)** | {processed_dict.get('patient_summary', {}).get('patient_visit_label', 'N/A')} |",
        f"| **输入来源 (Source File)** | {processed_dict.get('patient_summary', {}).get('patient_source_file', 'N/A')} |",
        f"| **基本信息 (Demographics)** | {processed_dict.get('patient_summary', {}).get('patient_demographics', 'N/A')} |",
        f"| **原发肿瘤 (Primary Diagnosis)** | {processed_dict.get('patient_summary', {}).get('primary_diagnosis', 'N/A')} |",
        f"| **KPS 评分 (KPS Score)** | {_fmt_value(processed_dict.get('patient_summary', {}).get('kps_score'), '未提供')} |",
        f"| **核心推荐总结 (Core Plan)** | {processed_dict.get('mdt_consensus', 'N/A')} |",
        f"",
        f"---",
        f"",
        f"## Module 1: 既往治疗史与影像学演变 (Timeline & Imaging Evolution)",
        f"",
        f"### 1.1 神经影像评估特征",
        f"| 项目 | 影像学测量值 / 表现 |",
        f"| :--- | :--- |",
        f"| **活动性病灶数量 (Lesions)** | {_fmt_measure(processed_dict.get('imaging_assessment', {}).get('lesion_count'), '个')} |",
        f"| **最大径 (Max Diameter)** | {_fmt_measure(processed_dict.get('imaging_assessment', {}).get('max_diameter_cm'), 'cm')} |",
        f"| **占位效应 (Mass Effect)** | {processed_dict.get('imaging_assessment', {}).get('mass_effect', 'N/A')} |",
        f"| **影像科关键表现 (Findings)** | {processed_dict.get('imaging_assessment', {}).get('key_imaging_findings', 'N/A')} |",
        f"",
        f"### 1.2 系统性原发灶与全身状态",
        f"{processed_dict.get('primary_tumor_assessment', 'N/A')}",
        f"",
        f"---",
        f"",
        f"## Module 2: 各专科独立建议 (Specialist Independent Recommendations)",
        f"",
        f"以下为各专科 SubAgent 基于指南和物理检索在本次会诊中提出的独立决策与建议："
    ])

    # Dynamic rendering of each specialist SA's raw outputs (the V8 classic layout!)
    specialist_names_map = {
        "imaging-specialist": "影像专科 (Imaging Specialist)",
        "primary-oncology-specialist": "原发肿瘤专科 (Primary Oncology Specialist)",
        "molecular-pathology-specialist": "分子病理专科 (Molecular Pathology Specialist)",
        "neurosurgery-specialist": "神经外科专科 (Neurosurgery Specialist)",
        "radiation-oncology-specialist": "放射肿瘤专科 (Radiation Oncology Specialist)"
    }

    # We can extract the detailed findings and votes for each specialist from sa_outputs
    found_any_sa = False
    specialist_idx = 0
    for rec in sa_outputs:
        agent = rec.get("agent")
        output = rec.get("output") or {}
        if agent in specialist_names_map and valid_clinical_output(rec):
            specialist_idx += 1
            found_any_sa = True
            cn_name = specialist_names_map[agent]
            md_lines.extend([
                f"### 2.{specialist_idx} {cn_name}",
                f"- **KDP 专科投票 (Votes)**:"
            ])

            votes = output.get("kdp_votes") or []
            if votes:
                votes_str = ", ".join(f"`{v.get('kdp_id')}: {v.get('chosen_option')}`" for v in votes)
                md_lines.append(f"  {votes_str}")
            else:
                md_lines.append("  *未提供 KDP 投票记录*")

            # Render specialist core assessment based on their specific schemas
            md_lines.append(f"- **专科评估核心建议 (Core Recommendation)**:")
            if _is_displayable_specialist_output(output):
                md_lines.extend(_render_specialist_core(agent, output))
            else:
                md_lines.append(f"  *{_shorten_table_cell(output.get('_note') or '未获得可渲染的结构化专科输出', 180)}*")

            # List citations from this SA, cleaning up any placeholder values
            sa_citations = _specialist_citations(output)
            if sa_citations:
                cleaned_cits = []
                seen_citations = set()
                for c in sa_citations:
                    cit_val = c.get("citation")
                    if not cit_val:
                        continue
                    if _is_evidence_gap_citation(cit_val):
                        continue
                    ev_level = _display_evidence_level(c)
                    key = (str(cit_val), str(ev_level))
                    if key in seen_citations:
                        continue
                    seen_citations.add(key)
                    cleaned_cits.append(f"*{cit_val}* ({ev_level})")
                if cleaned_cits:
                    md_lines.append(f"- **物理证据引文 (EBM Citations)**: {'; '.join(cleaned_cits)}")
            md_lines.append("")

    if not found_any_sa:
        md_lines.append("*（本轮会诊尚无专科 Agent 的原始 Schema 输出记录，完全基于编排层合成）*")

    md_lines.extend([
        f"",
        f"---",
        f"",
        f"## Module 3: 冲突量化与辩论记录 (Conflict & Debate Logs)",
        f"",
        f"### 3.1 跨 Agent 临床一致性校验 (Consistency Check)",
        f"{_agreement_warning(kendall_w, pairwise_kappa, conflict_records)}",
        f"",
        f"### 3.2 关键决策点 (KDP) 冲突识别",
        f"| 冲突指标 (Metric) | 测量数值 | 临床定义 |",
        f"| :--- | :--- | :--- |",
        f"| **检测到冲突 KDP 点数** | {conflicts_detected} | 学科意见不一致并触发辩论的决策点数量 |",
        f"| **Kendall's W 一致率近似值** | {f'{kendall_w:.3f}' if kendall_w is not None else 'N/A'} | 多学科治疗方案排序协调度 (0-1，越高越一致) |",
        f"| **平均配对 Cohen's Kappa** | {f'{pairwise_kappa:.3f}' if pairwise_kappa is not None else 'N/A'} | 专科两两选择重合度 (修正随机相符率后) |",
        f""
    ])

    # Conflict Identification Details Table
    if conflict_records:
        md_lines.extend([
            f"### 3.3 冲突点详情表",
            f"| 决策点 (KDP) | 冲突专科 Agent | 多数派选项 | 少数派选项 | 是否升级辩论 |",
            f"| :--- | :--- | :--- | :--- | :--- |"
        ])
        for r in conflict_records:
            esc_str = "⚠️ 升级 Debating" if r.get("escalated") else "✅ 辩论内解决"
            md_lines.append(f"| {r.get('kdp_id')} | {r.get('agent_a')} vs {r.get('agent_b')} | {r.get('choice_a')} | {r.get('choice_b')} | {esc_str} |")
        md_lines.append("")
    else:
        md_lines.append(
            "### 3.3 冲突点详情表\n"
            f"*{_agreement_warning(kendall_w, pairwise_kappa, conflict_records)}*\n"
        )

    # Module 4: MDT consensus and KDP aggregated results
    md_lines.extend([
        f"## Module 4: 多学科评估与KDP投票（仲裁后结果） (Consensus & Arbitration)",
        f"",
    ])
    md_lines.extend(_render_treatment_options_table(processed_dict))
    md_lines.extend(_render_kdp_vote_summary(sa_outputs))
    md_lines.extend([
        f"",
        f"---",
        f"",
        f"## Module 5: 证据质量评估 (Evidence Grounding Audit)",
        f"",
        f"{audit_intro}",
        f"- **外部证据扎根率 (EGR)**: `{float(audit_egr):.3f}` (外部执行回执物理验证通过比例)" if audit_egr is not None else f"- **外部证据扎根率 (EGR)**: `N/A` ({egr_na_text})",
        f"- **患者记录溯源率**: `{float(audit_patient_fact_traceability):.3f}` (患者观察具有有效病历原文绑定的比例)" if audit_patient_fact_traceability is not None else f"- **患者记录溯源率**: `N/A` ({patient_na_text})",
        f"- **支持一致率 (SCR)**: `{float(audit_scr):.3f}` (引用文本真实支撑声明的比例)" if audit_scr is not None else f"- **支持一致率 (SCR)**: `N/A` (审计器未返回该指标)",
        f"- **核销状态**: {audit_status_text}",
        f"",
        f"### 5.1 物理核销通过的引文清单:"
    ])

    if claim_citations:
        md_lines.extend([
            f"| 序号 | 专科 Agent | 引用文献/指南信息 | 证据级别 | 物理验证状态 | 支撑声明 |",
            f"| :--- | :--- | :--- | :--- | :--- | :--- |"
        ])
        for i, c in enumerate(claim_citations):
            status_icon = "✅ 验证成功" if c.get("verified") else "❌ 验证失败"
            ev_level = _display_evidence_level(c)
            claim = c.get("claim", "")
            if len(claim) > 40:
                claim = claim[:37] + "..."
            md_lines.append(f"| {i+1} | **{c.get('source_agent')}** | {c.get('citation')} | {ev_level} | {status_icon} | {claim} |")
    else:
        md_lines.append("*本病例无外部文献/指南引用记录。*")

    md_lines.extend([
        f"",
        f"---",
        f"",
        f"## Module 6: 安全不变量检查 (Safety Invariant Checks)",
        f"",
        *_render_safety_invariant_summary(gate_3_passed, safety_audit),
        f"",
        f"---",
        f"",
        *_render_prognostic_module(processed_dict),
        f"",
        f"---",
        f"",
        f"## Module 8: 综合治疗推荐与随访计划 (Comprehensive Plan & Follow-up)",
        f"",
        f"### 8.1 精准治疗方案细则",
        f"1. **分子检测与证据补全**:",
        f"   - {processed_dict.get('molecular_profile', 'N/A')}",
        f"2. **局部放射治疗方案 (Local Radiation)**:",
        f"   - {processed_dict.get('radiation_plan', 'N/A')}",
        f"3. **系统性药物方案 (Systemic Therapy)**:",
        f"   - {processed_dict.get('systemic_therapy_recommendation', 'N/A')}",
        f"4. **外科手术备选参数 (Surgical Backup)**:",
        f"   - {processed_dict.get('surgical_assessment', 'N/A')}",
        f"",
        *_render_systemic_contract(processed_dict),
        *_render_systemic_contract_warnings(processed_dict),
        *_render_pharmacy_contract(processed_dict),
        f"### 8.2 随访监控协议 (Follow-up Protocol)",
        f"{processed_dict.get('follow_up_protocol', 'N/A')}",
    ])

    # 4. Append Module 9: 参考文献 (References) at the very bottom
    md_lines.extend([
        f"",
        f"---",
        f"",
        f"## Module 9: 参考文献 (References)",
        f"",
        f"本会诊报告所引用的循证科学证据及客观诊断依据清单如下，以供临床参考："
    ])

    if unique_citations:
        md_lines.append("### 9.1 正文编号索引")
        for idx, ref in enumerate(unique_citations):
            md_lines.append(f"[{idx+1}] {ref}")
    else:
        md_lines.append("*（本病例无特定的外部文献或影像学实际观测引用记录）*")

    if claim_citations:
        md_lines.extend([
            "",
            "### 9.2 完整物理可审计引用清单",
            "说明：下表 `REF-X` 是上游 SA 证据的物理审计编号，供工具回放和 provenance 核查使用；正文中的 `[1]...[n]` 是 Markdown 渲染后的阅读编号，二者不要求数字相同。",
            "| REF | 专科 Agent | 引用来源 | 证据级别 | 工具 | 支撑声明 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ])
        for idx, c in enumerate(claim_citations, 1):
            claim = str(c.get("claim", "")).replace("\n", " ")
            if len(claim) > 90:
                claim = claim[:87] + "..."
            citation = str(c.get("citation", "")).replace("\n", " ")
            tool_name = _display_tool_name(c)
            md_lines.append(
                f"| REF-{idx} | {c.get('source_agent', 'unknown')} | {citation} | "
                f"{_display_evidence_level(c)} | `{tool_name}` | {claim} |"
            )

    md_lines.extend([
        f"",
        f"---",
        f"*报告自动生成时间: {generated_date}*",
        f"*MDT Orchestrator v9.0-beta (LangGraph - V8 Academic Layout)*"
    ])

    return "\n".join(md_lines)


def _h(value: Any) -> str:
    return html.escape(str(_clean_empty_placeholder_text(value if value is not None else "N/A")), quote=True)


def _html_text(value: Any) -> str:
    text = str(_clean_empty_placeholder_text(value if value is not None else "N/A")).strip()
    if not text:
        return "<p class=\"muted\">未提供</p>"
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    return "".join(f"<p>{_h(p).replace(chr(10), '<br>')}</p>" for p in paragraphs)


def _html_kv_table(rows: List[tuple[str, Any]], class_name: str = "kv") -> str:
    body = "\n".join(
        f"<tr><th>{_h(label)}</th><td>{_h(value)}</td></tr>"
        for label, value in rows
    )
    return f"<table class=\"{class_name}\"><tbody>{body}</tbody></table>"


def _html_data_table(headers: List[str], rows: List[List[Any]], class_name: str = "data") -> str:
    thead = "".join(f"<th>{_h(h)}</th>" for h in headers)
    body_rows = []
    for row in rows:
        body_rows.append("<tr>" + "".join(f"<td>{_h(cell)}</td>" for cell in row) + "</tr>")
    return f"<table class=\"{class_name}\"><thead><tr>{thead}</tr></thead><tbody>{''.join(body_rows)}</tbody></table>"


def _html_list(items: Any, *, empty: str = "未提供") -> str:
    if not items:
        return f"<p class=\"muted\">{_h(empty)}</p>"
    if isinstance(items, str):
        return _html_text(items)
    if isinstance(items, dict):
        items = [f"{key}: {_fmt_value(value)}" for key, value in items.items()]
    if not isinstance(items, list):
        return _html_text(_fmt_value(items))
    lis = []
    for item in items:
        if isinstance(item, dict):
            text = item.get("claim") or item.get("summary") or item.get("rationale") or item.get("citation") or _fmt_value(item)
        else:
            text = _fmt_value(item)
        if text:
            lis.append(f"<li>{_h(text)}</li>")
    return "<ul>" + "".join(lis) + "</ul>" if lis else f"<p class=\"muted\">{_h(empty)}</p>"


def _html_specialist_section(agent: str, idx: int, title: str, output: Dict[str, Any]) -> str:
    votes = output.get("kdp_votes") or []
    vote_rows = [
        [
            v.get("kdp_id", "N/A"),
            v.get("chosen_option", "N/A"),
            v.get("confidence", "N/A"),
            v.get("evidence_level", "N/A"),
            v.get("rationale_summary") or v.get("rationale", "N/A"),
        ]
        for v in votes
        if isinstance(v, dict)
    ]

    body: List[str] = [f"<section class=\"subsection\"><h3>2.{idx} {_h(title)}</h3>"]
    body.append("<h4>KDP 专科投票</h4>")
    body.append(
        _html_data_table(["KDP", "选择", "置信度", "证据级别", "理由"], vote_rows)
        if vote_rows else "<p class=\"muted\">未提供 KDP 投票记录</p>"
    )
    body.append("<h4>专科评估核心建议</h4>")

    if agent == "molecular-pathology-specialist":
        body.append("<h5>分子结果与解释</h5>")
        body.append(_html_list(output.get("variant_details") or [], empty="未提供明确驱动基因/变异谱"))
        body.append(_html_kv_table([
            ("是否需补充分子检测", "是" if output.get("further_testing_required") else "否"),
            ("优先补测", output.get("testing_priority") or output.get("further_testing_priority") or "未提供"),
        ]))
        therapy_rows = []
        for opt in output.get("therapy_options") or []:
            if not isinstance(opt, dict):
                therapy_rows.append([opt, "", "", "", ""])
                continue
            therapy_rows.append([
                opt.get("drug_name"),
                opt.get("matched_biomarker"),
                opt.get("evidence_role", "patient_specific_option"),
                opt.get("indication") or opt.get("approval_status"),
                opt.get("rationale") or opt.get("applicability_notes"),
            ])
        body.append("<h5>条件性治疗选项/排除点</h5>")
        body.append(
            _html_data_table(["药物/组合", "匹配 biomarker", "证据角色", "适应证/状态", "依据"], therapy_rows)
            if therapy_rows else "<p class=\"muted\">未匹配到可直接执行的靶向治疗选项</p>"
        )
    elif agent == "primary-oncology-specialist":
        body.append(_html_kv_table([
            ("原发/系统状态", output.get("systemic_control_status")),
            ("治疗线数", output.get("treatment_line") if output.get("treatment_line_certainty") in {"exact", "approximate"} else "未能精确判定"),
            ("治疗线确定性", output.get("treatment_line_certainty", "unknown")),
            ("治疗线摘要", output.get("treatment_line_summary", "未提供")),
            ("CNS 活性/系统治疗", output.get("recommended_systemic_drug") or output.get("systemic_therapy_regimen") or "未提供"),
            ("排除/不确定性", "；".join(output.get("local_rejected_alternatives") or []) or "未提供"),
        ]))
    elif agent == "imaging-specialist":
        body.append(_html_kv_table([
            ("病灶数量", _fmt_measure(output.get("lesion_count"), "个")),
            ("最大径", _fmt_measure(output.get("max_diameter_cm"), "cm")),
            ("占位效应", output.get("mass_effect") or output.get("mass_effect_level") or "未提供"),
            ("关键影像判断", output.get("key_imaging_findings") or output.get("location_details") or "未提供"),
        ]))
    elif agent == "neurosurgery-specialist":
        body.append(_html_kv_table([
            ("手术方向", output.get("surgical_goal")),
            ("紧急性", output.get("surgical_urgency") or output.get("treatment_urgency")),
            ("ASA", output.get("anesthesia_risk_asa") or output.get("asa_class")),
            ("出血/围术期风险", output.get("bleeding_risk_concern")),
            ("停复药参数", _fmt_value(output.get("medication_holding"))),
        ]))
        body.append(_html_list(output.get("surgical_rationale") or output.get("reasoning")))
    elif agent == "radiation-oncology-specialist":
        rn_score = output.get("radionecrosis_risk_score")
        rn_text = (
            _fmt_value(rn_score)
            if _radionecrosis_score_is_cited(output.get("radiation_citations") or [], rn_score)
            else "需结合既往剂量分布、病灶体积和随访影像综合评估"
        )
        body.append(_html_kv_table([
            ("推荐放疗技术", output.get("radiation_modality")),
            ("结构化剂量", _render_regimen_summary(output.get("recommended_regimens") or [])),
            ("剂量文本", output.get("dose_fractionation")),
            ("放射性坏死风险", rn_text),
            ("备选/限制说明", "；".join(output.get("local_rejected_alternatives") or []) or "未提供"),
        ]))
    else:
        body.append(_html_text(_fmt_value(output)))

    sa_citations = _specialist_citations(output)
    if sa_citations:
        citation_rows = []
        seen = set()
        for c in sa_citations:
            citation = c.get("citation")
            if not citation or _is_evidence_gap_citation(citation):
                continue
            ev_level = _display_evidence_level(c)
            key = (str(citation), str(ev_level))
            if key in seen:
                continue
            seen.add(key)
            citation_rows.append([citation, ev_level, c.get("claim") or c.get("source_core_summary")])
        if citation_rows:
            body.append("<details><summary>物理证据引文</summary>")
            body.append(_html_data_table(["引用", "证据级别", "支撑声明"], citation_rows))
            body.append("</details>")

    body.append("</section>")
    return "\n".join(body)


def generate_html_report(
    report_dict: Dict[str, Any],
    thread_id: str = "unknown",
    gate_3_passed: Optional[bool] = None,
    safety_audit: Optional[Dict[str, Any]] = None,
    sa_outputs: Optional[List[Dict[str, Any]]] = None,
    conflict_records: Optional[List[Dict[str, Any]]] = None,
    kendall_w: Optional[float] = None,
    pairwise_kappa: Optional[float] = None,
    conflicts_detected: int = 0,
    audit_result: Optional[Dict[str, Any]] = None,
    gate_1_passed: Optional[bool] = None,
    gate_1_metrics: Optional[Dict[str, Any]] = None,
    egr_score: Optional[float] = None,
) -> str:
    """Render a clinician-readable HTML report from structured MDT JSON.

    HTML is generated deterministically from JSON and escaped at every text
    boundary. The model never writes raw HTML.
    """
    report = copy.deepcopy(report_dict or {})
    sa_outputs = _latest_sa_outputs(sa_outputs or [])
    conflict_records = conflict_records or []
    safety_audit = safety_audit or {}
    generated_date = date.today().isoformat()
    claim_citations = report.get("claim_citations") or []
    patient = report.get("patient_summary") or {}
    imaging = report.get("imaging_assessment") or {}
    workflow_banner = _html_workflow_status_banner(report)
    audit_egr, audit_scr, audit_patient_fact_traceability, audit_status_passed = _audit_display_metrics(
        audit_result,
        gate_1_passed,
        gate_1_metrics,
        egr_score,
    )

    specialist_names_map = {
        "imaging-specialist": "影像专科 (Imaging Specialist)",
        "primary-oncology-specialist": "原发肿瘤专科 (Primary Oncology Specialist)",
        "molecular-pathology-specialist": "分子病理专科 (Molecular Pathology Specialist)",
        "neurosurgery-specialist": "神经外科专科 (Neurosurgery Specialist)",
        "radiation-oncology-specialist": "放射肿瘤专科 (Radiation Oncology Specialist)",
    }

    specialist_sections = []
    specialist_idx = 0
    for rec in sa_outputs:
        agent = rec.get("agent")
        if agent not in specialist_names_map or not valid_clinical_output(rec):
            continue
        specialist_idx += 1
        specialist_sections.append(
            _html_specialist_section(agent, specialist_idx, specialist_names_map[agent], rec.get("output") or {})
        )

    treatment_rows = []
    for idx, opt in enumerate(report.get("treatment_options") or [], start=1):
        if not isinstance(opt, dict):
            continue
        treatment_rows.append([
            idx,
            opt.get("option_id"),
            opt.get("domain"),
            opt.get("modality_or_action") or opt.get("action"),
            opt.get("confidence"),
            opt.get("when_to_choose"),
            opt.get("risks_or_limitations") or opt.get("key_risks_or_limits"),
        ])

    kdp_rows = []
    for rec in sa_outputs:
        if not valid_clinical_output(rec):
            continue
        agent = rec.get("agent")
        for vote in (rec.get("output") or {}).get("kdp_votes") or []:
            if isinstance(vote, dict):
                kdp_rows.append([
                    vote.get("kdp_id"),
                    agent,
                    vote.get("chosen_option"),
                    vote.get("confidence"),
                    vote.get("evidence_level"),
                    vote.get("rationale_summary") or vote.get("rationale"),
                ])

    citation_rows = []
    for idx, c in enumerate(claim_citations, start=1):
        if not isinstance(c, dict):
            continue
        citation_rows.append([
            idx,
            c.get("source_agent"),
            c.get("citation"),
            _display_evidence_level(c),
            "验证成功" if c.get("verified") else "验证失败",
            c.get("claim"),
            c.get("tool_name") or _display_tool_name(c),
            c.get("tool_args_json") or "",
        ])

    safety_rows = []
    for line in _render_safety_invariant_summary(gate_3_passed, safety_audit):
        if not line.strip() or line.startswith("本模块"):
            continue
        if line.startswith("| Gate 3"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            safety_rows.append(f"{cells[0]} {cells[1]}：{cells[2]}")
        elif line.startswith("| Major") or line.startswith("| Minor"):
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            safety_rows.append(f"{cells[0]} {cells[1]}：{cells[2]}")
        elif not line.startswith("|"):
            safety_rows.append(line.replace("**", "").strip())

    completion_status = str((report.get("report_metadata") or {}).get("completion_status") or "")
    if completion_status == "gates_passed":
        gate_3_text = "通过 (PASSED)"
        consultation_class = "passed"
    elif completion_status == "completed_with_warnings":
        gate_3_text = "带警告完成 (REVIEW REQUIRED)"
        consultation_class = "unknown"
    elif completion_status == "research_report_saved_with_unresolved_gates":
        gate_3_text = "研究报告，质量门未全通过"
        consultation_class = "failed"
    elif completion_status:
        gate_3_text = "阻断或状态未明"
        consultation_class = "failed"
    else:
        gate_3_text = (
            "未执行 (NOT RUN)" if gate_3_passed is None
            else "通过 (PASSED)" if gate_3_passed
            else "阻断 (Safety Violation)"
        )
        consultation_class = "failed" if gate_3_passed is False else "passed" if gate_3_passed else "unknown"
    html_doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>MDT 多学科综合诊疗报告 - {_h(thread_id)}</title>
  <style>
    :root {{
      color-scheme: light;
      --ink: #202124;
      --muted: #5f6368;
      --line: #dadce0;
      --soft: #f6f8fa;
      --accent: #0b57d0;
      --warn: #b06000;
      --ok: #137333;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", Arial, sans-serif;
      color: var(--ink);
      background: #fff;
      line-height: 1.58;
    }}
    main {{ max-width: 1180px; margin: 0 auto; padding: 28px 24px 56px; }}
    header {{ border-bottom: 2px solid var(--line); padding-bottom: 18px; margin-bottom: 24px; }}
    h1 {{ font-size: 28px; margin: 0 0 12px; letter-spacing: 0; }}
    h2 {{ font-size: 22px; margin: 34px 0 12px; border-top: 1px solid var(--line); padding-top: 22px; }}
    h3 {{ font-size: 18px; margin: 22px 0 10px; }}
    h4, h5 {{ margin: 16px 0 8px; }}
    p {{ margin: 8px 0 12px; }}
    .meta {{ display: flex; flex-wrap: wrap; gap: 10px; color: var(--muted); }}
    .pill {{ border: 1px solid var(--line); border-radius: 999px; padding: 4px 10px; background: var(--soft); }}
    .passed {{ color: var(--ok); font-weight: 700; }}
    .failed {{ color: #a50e0e; font-weight: 700; }}
    .muted {{ color: var(--muted); }}
    .status-banner {{
      border: 1px solid var(--line);
      border-left: 5px solid var(--accent);
      border-radius: 6px;
      padding: 12px 16px;
      margin: 0 0 22px;
      background: #fff;
    }}
    .status-banner h2 {{
      border: 0;
      padding: 0;
      margin: 0 0 8px;
      font-size: 18px;
    }}
    .status-ok {{ border-left-color: var(--ok); background: #f3faf4; }}
    .status-warn {{ border-left-color: var(--warn); background: #fff8ef; }}
    table {{ width: 100%; border-collapse: collapse; table-layout: fixed; margin: 10px 0 16px; }}
    th, td {{ border: 1px solid var(--line); padding: 8px 10px; vertical-align: top; overflow-wrap: anywhere; word-break: break-word; }}
    th {{ background: var(--soft); text-align: left; font-weight: 650; }}
    table.kv th {{ width: 220px; }}
    details {{ border: 1px solid var(--line); border-radius: 6px; padding: 10px 12px; margin: 12px 0; background: #fff; }}
    summary {{ cursor: pointer; font-weight: 650; color: var(--accent); }}
    .subsection {{ padding: 8px 0 12px; }}
    .audit-note {{ color: var(--warn); }}
    @media print {{
      main {{ max-width: none; padding: 12mm; }}
      details {{ break-inside: avoid; }}
      table {{ break-inside: auto; }}
      tr {{ break-inside: avoid; }}
    }}
  </style>
</head>
<body>
<main>
  <header>
    <h1>MDT 多学科综合诊疗报告</h1>
    <div class="meta">
      <span class="pill">报告编号: MDT-{_h(thread_id)}</span>
      <span class="pill">生成时间: {_h(generated_date)}</span>
      <span class="pill">会诊状态: <span class="{consultation_class}">{gate_3_text}</span></span>
    </div>
    <h3>总体决策置信度</h3>
    {_html_text(report.get('overall_confidence', 'High'))}
  </header>
  {workflow_banner}

  <section>
    <h2>Module 0: 患者信息与病例摘要</h2>
    {_html_kv_table([
        ('患者ID / 住院号', patient.get('patient_id', 'N/A')),
        ('就诊序列', patient.get('patient_visit_label', 'N/A')),
        ('输入来源', patient.get('patient_source_file', 'N/A')),
        ('基本信息', patient.get('patient_demographics', 'N/A')),
        ('原发肿瘤', patient.get('primary_diagnosis', 'N/A')),
        ('KPS 评分', _fmt_value(patient.get('kps_score'), '未提供')),
        ('核心推荐总结', report.get('mdt_consensus', 'N/A')),
    ])}
  </section>

  <section>
    <h2>Module 1: 既往治疗史与影像学演变</h2>
    <h3>神经影像评估特征</h3>
    {_html_kv_table([
        ('活动性病灶数量', _fmt_measure(imaging.get('lesion_count'), '个')),
        ('最大径', _fmt_measure(imaging.get('max_diameter_cm'), 'cm')),
        ('占位效应', imaging.get('mass_effect', 'N/A')),
        ('影像科关键表现', imaging.get('key_imaging_findings', 'N/A')),
    ])}
    <h3>系统性原发灶与全身状态</h3>
    {_html_text(report.get('primary_tumor_assessment', 'N/A'))}
  </section>

  <section>
    <h2>Module 2: 各专科独立建议</h2>
    {''.join(specialist_sections) if specialist_sections else '<p class="muted">本轮会诊尚无专科 Agent 的原始 Schema 输出记录。</p>'}
  </section>

  <section>
    <h2>Module 3: 冲突量化与辩论记录</h2>
    <p>{_h(_agreement_warning(kendall_w, pairwise_kappa, conflict_records))}</p>
    {_html_kv_table([
        ('检测到冲突 KDP 点数', conflicts_detected),
        ("Kendall's W 一致率近似值", f'{kendall_w:.3f}' if kendall_w is not None else 'N/A'),
        ("平均配对 Cohen's Kappa", f'{pairwise_kappa:.3f}' if pairwise_kappa is not None else 'N/A'),
    ])}
  </section>

  <section>
    <h2>Module 4: 多学科评估与 KDP 投票</h2>
    <h3>Orchestrator 多方案综合路径</h3>
    {_html_data_table(['顺序', '方案 ID', '领域', '行动/方案', '置信度', '何时选择', '主要风险/限制'], treatment_rows) if treatment_rows else '<p class="muted">未提供结构化治疗方案。</p>'}
    <h3>专科 KDP 投票摘要</h3>
    {_html_data_table(['KDP', '专科 Agent', '选择', '置信度', '证据级别', '理由摘要'], kdp_rows) if kdp_rows else '<p class="muted">未提供 KDP 投票。</p>'}
  </section>

  <section>
    <h2>Module 5: 证据质量评估</h2>
    {_html_kv_table([
        ('证据扎根率 EGR', f'{float(audit_egr):.3f}' if audit_egr is not None else 'N/A'),
        ('患者记录溯源率', f'{float(audit_patient_fact_traceability):.3f}' if audit_patient_fact_traceability is not None else 'N/A'),
        ('支持一致率 SCR', f'{float(audit_scr):.3f}' if audit_scr is not None else 'N/A'),
        ('核销状态', '审计通过' if audit_status_passed else '审计警报/失败'),
    ])}
    <details open><summary>物理核销通过的引文清单</summary>
    {_html_data_table(['序号', '专科 Agent', '引用文献/指南信息', '证据级别', '物理验证状态', '支撑声明', '工具', '工具参数'], citation_rows) if citation_rows else '<p class="muted">本病例无外部文献/指南引用记录。</p>'}
    </details>
  </section>

  <section>
    <h2>Module 6: 安全不变量检查</h2>
    {_html_list(safety_rows, empty='无安全不变量警报')}
  </section>

  <section>
    <h2>Module 7: 预后评估</h2>
    {_html_text(report.get('prognostic_assessment', '未提供预后评估'))}
  </section>

  <section>
    <h2>Module 8: 综合治疗推荐与随访计划</h2>
    <h3>分子检测与证据补全</h3>
    {_html_text(report.get('molecular_profile', 'N/A'))}
    <h3>局部放射治疗方案</h3>
    {_html_text(report.get('radiation_plan', 'N/A'))}
    <h3>系统性药物方案</h3>
    {_html_text(report.get('systemic_therapy_recommendation', 'N/A'))}
    {_html_text(chr(10).join(_render_systemic_contract(report))) if report.get('systemic_assessment') else ''}
    {_html_text(chr(10).join(_render_systemic_contract_warnings(report)))}
    {_html_text(chr(10).join(_render_pharmacy_contract(report)))}
    <h3>外科手术备选参数</h3>
    {_html_text(report.get('surgical_assessment', 'N/A'))}
    <h3>随访监控协议</h3>
    {_html_text(report.get('follow_up_protocol', 'N/A'))}
  </section>

  <footer>
    <h2>Module 9: 参考文献与 Provenance</h2>
    <p class="muted">HTML 报告由结构化 JSON 确定性渲染；所有文本边界均已转义，方括号、管道符和药品标签不参与 Markdown 语法解析。</p>
  </footer>
</main>
</body>
</html>"""
    return html_doc
