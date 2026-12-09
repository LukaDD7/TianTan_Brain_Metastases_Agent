"""Assemble a research report from the received clinical sections and local receipts."""

from .runner import NOTICE, section_markdown
from .specialist import ROLE_NAMES, SECTIONS, delivery


AUDIT_STATUS = "尚未完成正式 Evidence Auditor 审核"
DELIVERY_TEXT = {"complete": "正文齐全", "partial": "部分交付", "missing": "未交付可分节正文"}


def status_text(role, result):
    text = DELIVERY_TEXT[delivery(result)]
    missing = [SECTIONS[role][key] for key in result["missing_sections"]]
    if missing:
        text += "。缺少" + "、".join(missing)
    if result.get("sections") and not result["source_check_passed"]:
        text += "。来源待核"
    return text + "。"


def render_mdt(metadata, results, *, role_paths=None, audit_status=AUDIT_STATUS):
    role_paths = role_paths or {role: role for role in results}
    affected = [role for role, result in results.items()
                if delivery(result) != "complete" or not result["source_check_passed"]]
    lines = ["# 脑转移多专科 MDT 授权研究稿", "", f"**{NOTICE}**", ""]
    if affected:
        lines.extend(["**报告不完整或引用标识待核**", "",
                      "受影响的角色包括" + "、".join(ROLE_NAMES[role] for role in affected) + "。"])
        if any(role != "chair" for role in affected):
            lines.append("综合意见仅反映当时收到的资料。涉及缺失或来源待核的专科判断须由团队复查。")
    else:
        lines.append("**七个角色的正文均已交付，已按实发资料核对正文中的引用标识。**")
    lines.append("")
    for key, label in (("clinical_as_of", "临床时点"), ("knowledge_cutoff", "知识截止")):
        lines.append(f"- {label} {metadata[key] or '归档未记录'}")

    def section(heading, role, key):
        body = results[role]["sections"].get(key)
        lines.extend(["", heading, "", section_markdown(body) if body else "本节尚待交付。"])

    chair = results["chair"]
    section("## 患者当前状态及关键时间线", "chair", "timeline")
    lines.extend(["", "## MDT 综合决策", "", status_text("chair", chair)])
    if "metrics" in chair:
        lines.append(f"[主席运行回执]({role_paths['chair']}/trace.jsonl)")
    section("### 综合判断与管理策略", "chair", "decision")
    section("### 行动时序及实施条件", "chair", "sequence")
    section("### 专科意见差异及条件分支", "chair", "differences")
    section("## 未解决问题和安全限制", "chair", "limitations")

    for role, result in results.items():
        if role == "chair":
            continue
        path = role_paths[role]
        lines.extend(["", f"## {ROLE_NAMES[role]}独立评估", "", status_text(role, result)])
        if result.get("sections"):
            lines.append(f"[本科正文]({path}/analysis.md) · [运行回执]({path}/trace.jsonl)")
        elif "metrics" in result:
            lines.append(f"[运行回执]({path}/trace.jsonl)")
        for key, label in SECTIONS[role].items():
            if key in result["sections"]:
                section(f"### {label}", role, key)

    lines.extend(["", "## 独立审核状态", "", audit_status + "。医生审核待完成。",
                  "", "## 重要证据及来源", "",
                  "下方列出角色正文中出现且可定位至该角色实际收到的原文标识。"
                  "同一标识在另一角色中仍须独立核对。证据支持程度、覆盖和临床含义待独立审核。"])
    used = {}
    unavailable = []
    for role, result in results.items():
        if not result["sections"]:
            continue
        for check in result["citations"]:
            if check["status"] == "bound":
                binding, roles = used.setdefault(check["source"], (check["binding"], []))
                roles.append(role)
            else:
                unavailable.append((role, check["source"]))
    for label, patient in (("医学证据", False), ("病历来源", True)):
        lines.extend(["", f"### {label}", ""])
        sources = [(source, binding, roles) for source, (binding, roles) in used.items()
                   if source.startswith("P") == patient]
        if not sources:
            lines.append("当前正文无可绑定的本类引证。")
        for source, binding, roles in sorted(sources, key=lambda row: row[1]["start"]):
            title = section_markdown(" ".join(binding["title"].split()))
            location = f"原文字符 {binding['start']}–{binding['end']}"
            ref = section_markdown(" ".join(binding.get("citation", "").split()))
            date = binding.get("published_at") or binding.get("available_at")
            description = " · ".join(filter(None, (title, ref, date, location)))
            receipts = "、".join(f"[{ROLE_NAMES[role]}]({role_paths[role]}/result.json)" for role in roles)
            lines.append(f"- `{source}` · {description} · {receipts}")
    if unavailable:
        lines.extend(["", "### 尚未绑定的引用", ""])
        for role, source in unavailable:
            lines.append(f"- {ROLE_NAMES[role]} · {section_markdown(source)}")
    return "\n".join(lines) + "\n"
