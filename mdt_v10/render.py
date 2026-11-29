from __future__ import annotations

import html
import re

from .models import Action, Report


SECTION_TITLES = {
    "executive_summary": "01 执行摘要",
    "patient_course": "02 患者与病程",
    "intracranial_imaging": "03 颅内影像与局部病情",
    "primary_molecular": "04 原发肿瘤与分子评估",
    "local_therapy": "05 局部治疗",
    "systemic_therapy": "06 系统治疗",
    "supportive_perioperative": "07 支持治疗与围操作期",
    "mdt_decision": "08 MDT 综合决策",
    "followup_testing": "09 随访及补充信息",
    "evidence_limitations": "10 证据与限制",
}
STATUS_LABELS = {
    "assessed": "已评估",
    "unknown": "信息未知",
    "not_applicable": "不适用",
    "not_assessed": "未评估",
}


def _labels(report: Report) -> dict[str, str]:
    labels = {
        item.id: f"[P{int(item.id[1:])}]" for item in report.patient_sources
    }
    labels.update({item.id: f"[{index}]" for index, item in enumerate(report.evidence, 1)})
    labels.update({item.id: f"[A{int(item.id[1:])}]" for item in report.actions})
    labels.update({item.id: f"[F{int(item.id[1:])}]" for item in report.facts})
    return labels


def _replace_ids(text: str, labels: dict[str, str]) -> str:
    return re.sub(
        r"(?<![A-Z0-9])([PEFA]\d{4})(?![A-Z0-9])",
        lambda match: labels.get(match.group(1), match.group(1)),
        text,
    )


def _action_lines(action: Action, labels: dict[str, str]) -> list[str]:
    lines = [
        f"#### {labels[action.id]} {_replace_ids(action.intervention, labels)}",
        "",
        f"- 领域/意图/紧急度：{action.domain} / {action.intent} / {action.urgency}",
        f"- 理由：{_replace_ids(action.rationale, labels)}",
        f"- 患者事实：{', '.join(labels.get(item, item) for item in action.patient_fact_ids) or '无'}",
        f"- 外部证据：{', '.join(labels.get(item, item) for item in action.evidence_ids) or '无'}",
    ]
    for parameter in action.parameters:
        unit = f" {_replace_ids(parameter.unit, labels)}" if parameter.unit else ""
        lines.append(
            f"- 参数：{_replace_ids(parameter.name, labels)}={_replace_ids(parameter.value, labels)}{unit}；"
            f"条件：{_replace_ids('；'.join(parameter.conditions), labels) or '见行动前提/限制'}；"
            f"证据：{', '.join(labels.get(item, item) for item in parameter.evidence_ids) or '无'}"
        )
    if action.evidence_time_context:
        lines.append(
            f"- 证据时间适用性：{_replace_ids(action.evidence_time_context, labels)}"
        )
    if action.prerequisites:
        lines.append(
            f"- 执行前提：{_replace_ids('；'.join(action.prerequisites), labels)}"
        )
    if action.limitations:
        lines.append(f"- 限制：{_replace_ids('；'.join(action.limitations), labels)}")
    return lines


def render_markdown(report: Report) -> str:
    labels = _labels(report)
    lines = [
        f"# {report.title}",
        "",
        f"> {report.research_notice}",
        "",
        f"- 执行状态：{report.execution_status}",
        f"- 审阅状态：{report.review_status}",
        f"- 决策报告可用：{'是' if report.decision_report_available else '否'}",
        f"- 临床批准：{'是' if report.clinical_approval else '否'}",
        f"- 资料时点：{report.clinical_as_of or '未提供；仅基于所输入资料'}",
        f"- 知识检索截止：{report.knowledge_cutoff or '未指定'}",
    ]
    if report.restricted_reason:
        lines.append(f"- 受限原因：{report.restricted_reason}")
    lines.append("")

    for section in sorted(
        report.sections, key=lambda item: list(SECTION_TITLES).index(item.key)
    ):
        lines.extend(
            [
                f"## {SECTION_TITLES[section.key]}",
                "",
                f"**章节状态：{STATUS_LABELS[section.status]}**",
                "",
                _replace_ids(section.content, labels),
                "",
            ]
        )
        if section.evidence_time_context:
            lines.extend(
                [
                    f"证据时间适用性：{_replace_ids(section.evidence_time_context, labels)}",
                    "",
                ]
            )
        if section.action_ids:
            lines.extend(
                [
                    f"关联行动：{', '.join(labels.get(item, item) for item in section.action_ids)}",
                    "",
                ]
            )
        if section.key == "executive_summary" and report.warning_signals:
            lines.extend(["### 待人工核实的危险提示", ""])
            for warning in report.warning_signals:
                sources = ", ".join(labels.get(item, item) for item in warning.source_ids)
                lines.append(f"- {_replace_ids(warning.statement, labels)}（{sources}）")
            lines.append("")
        if section.key == "patient_course" and report.facts:
            lines.append("### 患者事实索引")
            lines.append("")
            for fact in report.facts:
                sources = ", ".join(labels.get(item, item) for item in fact.source_ids)
                lines.append(f"- {_replace_ids(fact.statement, labels)}（{fact.status}；{sources}）")
            lines.append("")
        if section.key == "mdt_decision" and report.actions:
            lines.append("### 结构化诊疗行动")
            lines.append("")
            for action in report.actions:
                lines.extend(_action_lines(action, labels))
                lines.append("")
        if section.key == "followup_testing" and report.gaps:
            lines.append("### 决策缺口")
            lines.append("")
            for gap in report.gaps:
                lines.extend(
                    [
                        f"- 缺失：{gap.missing}",
                        f"  - 负责人：{gap.responsible_role}",
                        f"  - 影响：{gap.decision_affected}",
                        f"  - 补齐后：{gap.if_available}",
                    ]
                )
            lines.append("")
        if section.key == "evidence_limitations":
            if report.limitations:
                lines.extend(["### 限制", ""])
                lines.extend(f"- {item}" for item in report.limitations)
                lines.append("")
            if report.evidence:
                lines.extend(["### 实际使用的外部证据", ""])
                for item in report.evidence:
                    lines.extend(
                        [
                            f"- {labels[item.id]} {item.title}（{item.source_type}；{item.locator}）",
                            f"  - 原文：{item.excerpt}",
                            f"  - 发表日期：{item.publication_date or '未提供'}；SHA-256：{item.content_sha256}",
                        ]
                    )
                lines.append("")
            if report.patient_sources:
                lines.extend(["### 实际使用的患者原文", ""])
                for span in report.patient_sources:
                    lines.append(f"- {labels[span.id]} {span.text}")
                lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_html(report: Report) -> str:
    labels = _labels(report)
    parts = [
        "<!doctype html>",
        '<html lang="zh-CN"><head><meta charset="utf-8">',
        f"<title>{html.escape(report.title)}</title>",
        "<style>body{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;"
        "max-width:1080px;margin:2rem auto;padding:0 1rem;line-height:1.65;color:#182230}"
        ".notice{background:#fff4ce;padding:1rem;border-left:4px solid #b54708}"
        "section{border-top:1px solid #d0d5dd;margin-top:2rem;padding-top:1rem}"
        ".action{background:#f8fafc;padding:1rem;margin:1rem 0}li{margin:.35rem 0}"
        "code{overflow-wrap:anywhere}</style></head><body>",
        f"<h1>{html.escape(report.title)}</h1>",
        f'<p class="notice">{html.escape(report.research_notice)}</p>',
        f"<p>执行状态：{report.execution_status}；审阅状态：{report.review_status}；"
        f"决策报告可用：{'是' if report.decision_report_available else '否'}；临床批准：否</p>",
        f"<p>资料时点：{html.escape(report.clinical_as_of or '未提供；仅基于所输入资料')}；知识检索截止：{html.escape(report.knowledge_cutoff or '未指定')}</p>",
    ]
    if report.restricted_reason:
        parts.append(f"<p><strong>受限原因：</strong>{html.escape(report.restricted_reason)}</p>")

    for section in sorted(
        report.sections, key=lambda item: list(SECTION_TITLES).index(item.key)
    ):
        parts.extend(
            [
                "<section>",
                f"<h2>{SECTION_TITLES[section.key]}</h2>",
                f"<p><strong>章节状态：{STATUS_LABELS[section.status]}</strong></p>",
                f"<p>{html.escape(_replace_ids(section.content, labels)).replace(chr(10), '<br>')}</p>",
            ]
        )
        if section.evidence_time_context:
            parts.append(
                f"<p>证据时间适用性：{html.escape(_replace_ids(section.evidence_time_context, labels))}</p>"
            )
        if section.key == "executive_summary" and report.warning_signals:
            parts.append("<h3>待人工核实的危险提示</h3><ul>")
            for warning in report.warning_signals:
                sources = ", ".join(labels.get(item, item) for item in warning.source_ids)
                parts.append(
                    f"<li>{html.escape(_replace_ids(warning.statement, labels))}（{html.escape(sources)}）</li>"
                )
            parts.append("</ul>")
        if section.key == "patient_course" and report.facts:
            parts.append("<h3>患者事实索引</h3><ul>")
            for fact in report.facts:
                sources = ", ".join(labels.get(item, item) for item in fact.source_ids)
                parts.append(
                    f"<li>{html.escape(_replace_ids(fact.statement, labels))}（{fact.status}；{html.escape(sources)}）</li>"
                )
            parts.append("</ul>")
        if section.key == "mdt_decision" and report.actions:
            parts.append("<h3>结构化诊疗行动</h3>")
            for action in report.actions:
                parts.append('<div class="action">')
                parts.append(
                    f"<h4>{labels[action.id]} {html.escape(_replace_ids(action.intervention, labels))}</h4>"
                )
                parts.extend(
                    f"<p>{html.escape(line)}</p>"
                    for line in _action_lines(action, labels)
                    if line and not line.startswith("#")
                )
                parts.append("</div>")
        if section.key == "followup_testing" and report.gaps:
            parts.append("<h3>决策缺口</h3><ul>")
            for gap in report.gaps:
                parts.append(
                    "<li>"
                    f"缺失：{html.escape(gap.missing)}；负责人：{html.escape(gap.responsible_role)}；"
                    f"影响：{html.escape(gap.decision_affected)}；补齐后：{html.escape(gap.if_available)}"
                    "</li>"
                )
            parts.append("</ul>")
        if section.key == "evidence_limitations":
            if report.limitations:
                parts.append("<h3>限制</h3><ul>")
                parts.extend(f"<li>{html.escape(item)}</li>" for item in report.limitations)
                parts.append("</ul>")
            if report.evidence:
                parts.append("<h3>实际使用的外部证据</h3><ul>")
                for item in report.evidence:
                    parts.append(
                        f"<li>{labels[item.id]} {html.escape(item.title)}；{html.escape(item.locator)}"
                        f"；发表日期：{html.escape(item.publication_date or '未提供')}"
                        f"<blockquote>{html.escape(item.excerpt)}</blockquote>"
                        f"<code>{item.content_sha256}</code></li>"
                    )
                parts.append("</ul>")
            if report.patient_sources:
                parts.append("<h3>实际使用的患者原文</h3><ul>")
                parts.extend(
                    f"<li>{labels[span.id]} {html.escape(span.text)}</li>"
                    for span in report.patient_sources
                )
                parts.append("</ul>")
        parts.append("</section>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"
