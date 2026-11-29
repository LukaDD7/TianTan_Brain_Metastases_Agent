from __future__ import annotations

import html
import hashlib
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
    labels.update({item.id: f"[{index}]" for index, item in enumerate(report.evidence, 1)
                   if hashlib.sha256(item.excerpt.encode("utf-8")).hexdigest() == item.content_sha256})
    labels.update({item.id: f"[A{int(item.id[1:])}]" for item in report.actions})
    labels.update({item.id: f"[F{int(item.id[1:])}]" for item in report.facts})
    return labels


def _reference(identifier: str, labels: dict[str, str]) -> str:
    return labels.get(identifier, f"【无效引用：{identifier}】")


def _references(identifiers, labels) -> str:
    return ", ".join(_reference(identifier, labels) for identifier in identifiers)


def _replace_ids(text: str, labels: dict[str, str], allowed=()) -> str:
    return re.sub(
        r"(?<![A-Z0-9])([PEFA]\d{4})(?![A-Z0-9])",
        lambda match: (_reference(match.group(1), labels) if match.group(1) not in labels or match.group(1) in allowed
                       else match.group(1) + "（未作结构化关联）"),
        text,
    )


def _section_bindings(section, labels):
    return [(label, _references(ids, labels)) for label, ids in (
        ("患者来源", section.patient_source_ids), ("外部证据", section.evidence_ids),
    ) if ids]


def _section_actions(report, key):
    domains = {"local_therapy": {"surgery", "radiation"}, "systemic_therapy": {"systemic"},
               "supportive_perioperative": {"urgent", "supportive", "perioperative"},
               "followup_testing": {"testing", "followup"}}
    return [action for action in report.actions if action.domain in domains.get(key, set())]


def _action_lines(action: Action, labels: dict[str, str]) -> list[str]:
    allowed = set(action.patient_source_ids + action.evidence_ids) | {action.id}
    allowed.update(eid for parameter in action.parameters for eid in parameter.evidence_ids)
    lines = [
        f"#### {_reference(action.id, labels)} {_replace_ids(action.intervention, labels, allowed)}",
        "",
        f"- 领域/意图/紧急度：{action.domain} / {action.intent} / {action.urgency}",
        f"- 理由：{_replace_ids(action.rationale, labels, allowed)}",
        f"- 患者来源：{_references(action.patient_source_ids, labels) or '无'}",
        f"- 外部证据：{_references(action.evidence_ids, labels) or '无'}",
    ]
    for parameter in action.parameters:
        scope = set(parameter.evidence_ids) | set(action.patient_source_ids)
        unit = f" {_replace_ids(parameter.unit, labels, scope)}" if parameter.unit else ""
        lines.append(
            f"- 参数：{_replace_ids(parameter.name, labels, scope)}={_replace_ids(parameter.value, labels, scope)}{unit}；"
            f"条件：{_replace_ids('；'.join(parameter.conditions), labels, scope) or '见行动前提/限制'}；"
            f"证据：{_references(parameter.evidence_ids, labels) or '无'}"
        )
    if action.evidence_time_context:
        lines.append(
            f"- 证据时间适用性：{_replace_ids(action.evidence_time_context, labels, allowed)}"
        )
    if action.prerequisites:
        lines.append(
            f"- 执行前提：{_replace_ids('；'.join(action.prerequisites), labels, allowed)}"
        )
    if action.limitations:
        lines.append(f"- 限制：{_replace_ids('；'.join(action.limitations), labels, allowed)}")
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
    if report.generation_mode == "research_draft":
        lines.append("- 草稿可评价性：结构有效，供本地授权科研评价；不表示临床可用")
        lines.append(f"- 默认决策报告可用：{'是' if report.default_decision_report_available else '否'}；本科研稿不可直接执行")
    lines.append("")

    for section in sorted(
        report.sections, key=lambda item: list(SECTION_TITLES).index(item.key)
    ):
        allowed = set(section.patient_source_ids + section.evidence_ids)
        lines.extend(
            [
                f"## {SECTION_TITLES[section.key]}",
                "",
                f"**章节状态：{STATUS_LABELS[section.status]}**",
                "",
                _replace_ids(section.content, labels, allowed),
                "",
            ]
        )
        if section.evidence_time_context:
            lines.extend(
                [
                    f"证据时间适用性：{_replace_ids(section.evidence_time_context, labels, allowed)}",
                    "",
                ]
            )
        for label, references in _section_bindings(section, labels):
            lines.extend([f"{label}：{references}", ""])
        if section.key == "executive_summary" and report.warning_signals:
            lines.extend(["### 待人工核实的危险提示", ""])
            for warning in report.warning_signals:
                sources = _references(warning.source_ids, labels)
                lines.append(f"- {_replace_ids(warning.statement, labels, warning.source_ids)}（{sources}）")
            lines.append("")
        if section.key == "patient_course" and report.facts:
            lines.append("### 患者事实索引")
            lines.append("")
            for fact in report.facts:
                sources = _references(fact.source_ids, labels)
                lines.append(f"- {_reference(fact.id, labels)} {_replace_ids(fact.statement, labels, [fact.id, *fact.source_ids])}（{fact.status}；{sources}）")
            lines.append("")
        if _section_actions(report, section.key):
            lines.append("### 结构化诊疗行动")
            lines.append("")
            for action in _section_actions(report, section.key):
                lines.extend(_action_lines(action, labels))
                lines.append("")
        if section.key == "followup_testing" and report.gaps:
            lines.append("### 决策缺口")
            lines.append("")
            for gap in report.gaps:
                lines.extend(
                    [
                        f"- 缺失：{_replace_ids(gap.missing, labels)}",
                        f"  - 负责人：{_replace_ids(gap.responsible_role, labels)}",
                        f"  - 影响：{_replace_ids(gap.decision_affected, labels)}",
                        f"  - 补齐后：{_replace_ids(gap.if_available, labels)}",
                    ]
                )
            lines.append("")
        if section.key == "evidence_limitations":
            if report.limitations:
                lines.extend(["### 限制", ""])
                lines.extend(f"- {_replace_ids(item, labels)}" for item in report.limitations)
                lines.append("")
            lines.extend(["### 来源与研究记录附录", ""])
            if report.source_draft_sha256:
                lines.extend([f"对应草稿 SHA-256：{report.source_draft_sha256}", ""])
            if report.evidence:
                lines.extend(["### 外部证据原文", ""])
                for item in report.evidence:
                    lines.extend(
                        [
                            f"- {_reference(item.id, labels)} {item.title}（{item.source_type}；{item.locator}）",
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
    if report.generation_mode == "research_draft":
        parts.append('<p class="notice"><strong>草稿可评价性：结构有效，仅供本地授权科研评价；不表示临床可用。</strong></p>')
        parts.append(f"<p>默认决策报告可用：{'是' if report.default_decision_report_available else '否'}；本科研稿不可直接执行。</p>")

    for section in sorted(
        report.sections, key=lambda item: list(SECTION_TITLES).index(item.key)
    ):
        allowed = set(section.patient_source_ids + section.evidence_ids)
        parts.extend(
            [
                "<section>",
                f"<h2>{SECTION_TITLES[section.key]}</h2>",
                f"<p><strong>章节状态：{STATUS_LABELS[section.status]}</strong></p>",
                f"<p>{html.escape(_replace_ids(section.content, labels, allowed)).replace(chr(10), '<br>')}</p>",
            ]
        )
        if section.evidence_time_context:
            parts.append(
                f"<p>证据时间适用性：{html.escape(_replace_ids(section.evidence_time_context, labels, allowed))}</p>"
            )
        for label, references in _section_bindings(section, labels):
            parts.append(f"<p>{label}：{html.escape(references)}</p>")
        if section.key == "executive_summary" and report.warning_signals:
            parts.append("<h3>待人工核实的危险提示</h3><ul>")
            for warning in report.warning_signals:
                sources = _references(warning.source_ids, labels)
                parts.append(
                    f"<li>{html.escape(_replace_ids(warning.statement, labels, warning.source_ids))}（{html.escape(sources)}）</li>"
                )
            parts.append("</ul>")
        if section.key == "patient_course" and report.facts:
            parts.append("<h3>患者事实索引</h3><ul>")
            for fact in report.facts:
                sources = _references(fact.source_ids, labels)
                parts.append(
                    f"<li>{_reference(fact.id, labels)} {html.escape(_replace_ids(fact.statement, labels, [fact.id, *fact.source_ids]))}（{fact.status}；{html.escape(sources)}）</li>"
                )
            parts.append("</ul>")
        if _section_actions(report, section.key):
            parts.append("<h3>结构化诊疗行动</h3>")
            for action in _section_actions(report, section.key):
                action_lines = _action_lines(action, labels)
                parts.append('<div class="action">')
                parts.append(
                    f"<h4>{html.escape(action_lines[0].removeprefix('#### '))}</h4>"
                )
                parts.extend(
                    f"<p>{html.escape(line)}</p>"
                    for line in action_lines
                    if line and not line.startswith("#")
                )
                parts.append("</div>")
        if section.key == "followup_testing" and report.gaps:
            parts.append("<h3>决策缺口</h3><ul>")
            for gap in report.gaps:
                parts.append(
                    "<li>"
                    f"缺失：{html.escape(_replace_ids(gap.missing, labels))}；负责人：{html.escape(_replace_ids(gap.responsible_role, labels))}；"
                    f"影响：{html.escape(_replace_ids(gap.decision_affected, labels))}；补齐后：{html.escape(_replace_ids(gap.if_available, labels))}"
                    "</li>"
                )
            parts.append("</ul>")
        if section.key == "evidence_limitations":
            if report.limitations:
                parts.append("<h3>限制</h3><ul>")
                parts.extend(f"<li>{html.escape(_replace_ids(item, labels))}</li>" for item in report.limitations)
                parts.append("</ul>")
            parts.append("<details><summary>来源与研究记录附录</summary>")
            if report.source_draft_sha256:
                parts.append(f"<p>对应草稿 SHA-256：<code>{html.escape(report.source_draft_sha256)}</code></p>")
            if report.evidence:
                parts.append("<h3>外部证据原文</h3><ul>")
                for item in report.evidence:
                    parts.append(
                        f"<li>{_reference(item.id, labels)} {html.escape(item.title)}；{html.escape(item.locator)}"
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
            parts.append("</details>")
        parts.append("</section>")
    parts.append("</body></html>")
    return "\n".join(parts) + "\n"
