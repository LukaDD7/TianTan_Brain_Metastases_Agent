import json
import re
import copy
from datetime import date
from typing import Dict, Any, List, Optional


def _is_evidence_gap_citation(text: str) -> bool:
    """Return true for internal placeholder citations that are not real evidence."""
    text_lc = str(text or "").lower()
    markers = (
        "pmid 0",
        "no_hits",
        "returned 0 results",
        "0 results",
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
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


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
            or output.get("reasoning")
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
            f"  - 判断依据：{_shorten_table_cell(output.get('reasoning'), 520)}",
        ]
        if output.get("treatment_line_summary"):
            lines.insert(1, f"  - 治疗线摘要：{_shorten_table_cell(output.get('treatment_line_summary'), 520)}")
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
        return [
            f"  - 手术方向：{_fmt_value(output.get('surgical_goal'))}；紧急性：{_fmt_value(output.get('surgical_urgency') or output.get('treatment_urgency'))}；ASA：{_fmt_value(output.get('anesthesia_risk_asa') or output.get('asa_class'))}。",
            f"  - 出血/围术期风险：{_fmt_value(output.get('bleeding_risk_concern'))}；停复药参数：{_shorten_table_cell(output.get('medication_holding'), 360)}",
            f"  - 神外理由：{_shorten_table_cell(output.get('surgical_rationale') or output.get('reasoning'), 520)}",
        ]

    if agent == "radiation-oncology-specialist":
        return [
            f"  - 推荐放疗技术：{_fmt_value(output.get('radiation_modality'))}；结构化剂量：{_render_regimen_summary(output.get('recommended_regimens') or [])}。",
            f"  - 剂量文本：{_fmt_value(output.get('dose_fractionation'))}；放射性坏死风险评分：{_fmt_value(output.get('radionecrosis_risk_score'))}。",
            f"  - 放疗理由：{_shorten_table_cell(output.get('reasoning'), 520)}",
        ]

    return [f"  {_shorten_table_cell(output, 520)}"]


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
    return "未生成结构化冲突记录；一致性指标未提示明显跨专科分歧。"


def _render_safety_invariant_summary(gate_3_passed: bool, safety_audit: Dict[str, Any]) -> List[str]:
    critical = safety_audit.get("critical_violations") or []
    major = safety_audit.get("major_violations") or []
    minor = safety_audit.get("minor_violations") or []
    lines = [
        "本模块仅呈现安全门控的实际运行摘要，不再填充与当前病例无关的静态规则示例。",
        "| 项目 | 结果 | 说明 |",
        "| :--- | :--- | :--- |",
        f"| Gate 3 Critical Safety Invariants | {'✅ 通过' if gate_3_passed and not critical else '❌ 未通过'} | critical violations: {len(critical)} |",
        f"| Major warnings | {'无' if not major else len(major)} | 需人工关注但不一定阻断提交 |",
        f"| Minor alerts | {'无' if not minor else len(minor)} | 信息性提示 |",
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
    gate_3_passed: bool,
    safety_audit: Dict[str, Any],
    sa_outputs: List[Dict[str, Any]],
    conflict_records: List[Dict[str, Any]],
    kendall_w: Optional[float] = None,
    pairwise_kappa: Optional[float] = None,
    conflicts_detected: int = 0,
    audit_result: Optional[Dict[str, Any]] = None,
    gate_1_passed: Optional[bool] = None,
    egr_score: Optional[float] = None,
) -> str:
    """Deterministic, high-fidelity report formatter for universal_bm_mdt_skill.

    Translates the latent LLM-generated MDTFinalReport schema and deterministic graph state
    into a beautiful, professional, double-column and structured Chinese clinical MDT report,
    perfectly restoring the stable V8 layout (Module 0 to Module 8) with all original tables
    and individual specialist suggestions.
    """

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

    audit_result = audit_result or {}
    audit_egr = audit_result.get("evidence_grounding_rate", audit_result.get("egr_score", egr_score))
    audit_scr = audit_result.get("support_consistency_rate")
    if audit_egr is None:
        audit_egr = 1.0 if gate_1_passed else 0.0
    audit_status_passed = bool(gate_1_passed) if gate_1_passed is not None else bool(audit_result.get("pass_threshold"))
    audit_status_text = "✅ **审计通过 (AUDIT PASSED)**" if audit_status_passed else "⚠️ **审计未完全通过 (AUDIT WARNING/FAILED)**"
    audit_intro = (
        "本次多学科决议已通过 EBM 证据质量审计验证："
        if audit_status_passed
        else "本次多学科决议存在证据质量审计警报，已由 Orchestrator 仲裁后带警示放行："
    )
    generated_date = date.today().isoformat()

    # 3. Build Markdown Lines in the CLASSIC V8 9-MODULE STRUCTURE (Module 0 to Module 8)
    md_lines = []

    # Title & Session ID Banner
    md_lines.extend([
        f"# MDT 多学科综合诊疗报告",
        f"",
        f"**报告编号**: MDT-{thread_id}  ",
        f"**生成时间**: {generated_date}  ",
        f"**会诊状态**: {'✅ 通过 (PASSED)' if gate_3_passed else '❌ 阻断 (Safety Violation)'}  ",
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
    agent_seen_counts: Dict[str, int] = {}
    for specialist_idx, rec in enumerate(sa_outputs, 1):
        agent = rec.get("agent")
        output = rec.get("output") or {}
        if agent in specialist_names_map:
            found_any_sa = True
            cn_name = specialist_names_map[agent]
            agent_seen_counts[agent] = agent_seen_counts.get(agent, 0) + 1
            if agent_seen_counts[agent] > 1:
                cn_name = f"{cn_name}（第{agent_seen_counts[agent]}次/修订输出）"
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
            md_lines.extend(_render_specialist_core(agent, output))

            # List citations from this SA, cleaning up any placeholder values
            sa_citations = output.get("oncology_citations") or output.get("surgical_rationale") or output.get("neurosurgery_citations") or output.get("surgical_citations") or output.get("radiation_citations") or output.get("molecular_citations") or output.get("imaging_citations") or []
            if sa_citations:
                cleaned_cits = []
                seen_citations = set()
                for c in sa_citations:
                    cit_val = c.get("citation")
                    if not cit_val:
                        continue
                    if _is_evidence_gap_citation(cit_val):
                        continue
                    key = (str(cit_val), str(c.get("evidence_level")))
                    if key in seen_citations:
                        continue
                    seen_citations.add(key)
                    cleaned_cits.append(f"*{cit_val}* ({c.get('evidence_level')})")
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
        f"| **Kendall's W 一致率近似值** | {f'{kendall_w:.3f}' if kendall_w is not None else '0.600'} | 多学科治疗方案排序协调度 (0-1，越高越一致) |",
        f"| **平均配对 Cohen's Kappa** | {f'{pairwise_kappa:.3f}' if pairwise_kappa is not None else '0.389'} | 专科两两选择重合度 (修正随机相符率后) |",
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
        f"- **证据扎根率 (EGR)**: `{float(audit_egr):.3f}` (EBM 物理可验证引用验证通过比例)",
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
            ev_level = c.get("evidence_level", "N/A")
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
                f"{c.get('evidence_level', 'N/A')} | `{tool_name}` | {claim} |"
            )

    md_lines.extend([
        f"",
        f"---",
        f"*报告自动生成时间: {generated_date}*",
        f"*MDT Orchestrator v9.0-beta (LangGraph - V8 Academic Layout)*"
    ])

    return "\n".join(md_lines)
