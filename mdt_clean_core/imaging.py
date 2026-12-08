"""Run one independent Imaging consultation against an R0 snapshot."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

import httpx

from . import Environment, tool_definitions
from .imaging_provider import Boyue, ChatFailure, wire_json, wire_value


NOTICE = "REQUIRES CLINICAL REVIEW"
PROMPT = Path(__file__).with_name("imaging_prompt.md")
DEFAULT_MODEL = "deepseek-v4.1-flash"
MAX_TURNS = 8
SECTIONS = {
    "observation": "影像观察",
    "interpretation": "影像解释",
    "clinical_implication": "临床影响",
    "uncertainty": "关键不确定性",
}
EVIDENCE_TOOLS = [tool for tool in tool_definitions() if tool["function"]["name"].endswith("_evidence")]
EVIDENCE_TOOL_NAMES = {tool["function"]["name"] for tool in EVIDENCE_TOOLS}
CITATION = re.compile("|".join(
    re.escape(left) + r"[ \t]*([PE](?:[0-9]|-)[^\[\]【】［］\r\n]{0,100})" + re.escape(right)
    for left, right in ("[]", "【】", "［］")
))
SOURCE_LINK_DEFINITION = re.compile(
    r"^[ \t]*(?:(?:>|[-+*](?=[ \t])|[0-9]{1,9}[.)](?=[ \t]))[ \t]*)*"
    r"\[[ \t]*[PE][0-9-][^\[\]\r\n]{0,100}\]:[^\r\n]*(?:\r?\n|$)",
    re.MULTILINE,
)


def input_view(env, preloaded):
    view = env.model_input()
    if preloaded:
        full = []
        for item in view["medical_evidence"]:
            source = item["source"]
            while source:
                passage = env.read_evidence(source)
                full.append(passage)
                source = passage.get("next_source")
        view["medical_evidence"] = full
    return view


def messages_for(view, prompt, structured):
    if structured:
        fields = "、".join(f'`{key}`（{label}）' for key, label in SECTIONS.items())
        format_instruction = f"提交一个 JSON 对象，依序包含 {fields}。每项填中文正文字符串。直接输出 JSON。"
    else:
        headings = "、".join(f"`## {label}`" for label in SECTIONS.values())
        format_instruction = f"用 {headings} 作为四个 Markdown 标题，每节写中文正文。"
    return [{"role": "system", "content": prompt.rstrip() + "\n\n" + format_instruction},
            {"role": "user", "content": wire_json(view)}]


def chat_body(model, messages):
    return {"model": model, "thinking": {"type": "disabled"}, "temperature": 0, "max_tokens": 4096,
            "stream": False, "messages": messages}


def visible_sources(messages):
    """Use the actual final request. Directory and search previews do not confer citation rights."""
    initial = json.loads(messages[1]["content"])
    sources = initial["patient_sources"] + initial["medical_evidence"]
    sources += [json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"]
    return {row["source"] for row in sources if isinstance(row.get("text"), str) and row["text"]}


def citation_checks(env, text, visible):
    checks = []
    markers = (next(value for value in match.groups() if value is not None).strip()
               for match in CITATION.finditer(text))
    for source in dict.fromkeys(markers):
        if source in visible:
            checks.append({"source": source, "status": "bound", "binding": env.binding(source)})
        else:
            checks.append({"source": source, "status": "unavailable"})
    return checks


def without_comments(text):
    return re.sub(r"<!--.*?(?:-->|$)", "", text, flags=re.DOTALL)


def markdown_text(text):
    # Link definitions disappear in Markdown and do not count as citations.
    text = SOURCE_LINK_DEFINITION.sub("", without_comments(text))
    # Display fences as literal text so a section cannot swallow the next one.
    return re.sub(r"^([ \t]*)(?=`{3}|~{3})", r"\1\\", text, flags=re.MULTILINE)


def analysis_sections(text, structured):
    if structured:
        try:
            sections = wire_value(text)
        except (ValueError, RecursionError):
            return None
        if (isinstance(sections, dict) and sections.keys() == SECTIONS.keys()
                and all(isinstance(value, str) and markdown_text(value).strip() for value in sections.values())):
            return {key: sections[key] for key in SECTIONS}
        return None
    text = markdown_text(text)
    headings = list(re.finditer(r"^##[ \t]+(影像观察|影像解释|临床影响|关键不确定性)[ \t]*\r?$",
                                text, re.MULTILINE))
    if [heading[1] for heading in headings] != list(SECTIONS.values()):
        return None
    limits = [heading.start() for heading in headings[1:]] + [len(text)]
    sections = {key: text[heading.end():end].strip()
                for key, heading, end in zip(SECTIONS, headings, limits)}
    return sections if all(sections.values()) else None


def safe_tool_calls(calls, previous_ids):
    if not isinstance(calls, list) or not calls:
        return False
    ids = set(previous_ids)
    for call in calls:
        if not isinstance(call, dict) or call.get("type") != "function":
            return False
        identifier, function = call.get("id"), call.get("function")
        if (not isinstance(identifier, str) or not identifier or identifier in ids
                or not isinstance(function, dict) or not isinstance(function.get("name"), str)
                or not isinstance(function.get("arguments"), str)):
            return False
        ids.add(identifier)
    return True


def tool_result(env, call):
    function = call["function"]
    if function["name"] not in EVIDENCE_TOOL_NAMES:
        return {"error": "tool_not_available"}
    try:
        arguments = wire_value(function["arguments"])
    except (ValueError, RecursionError):
        arguments = None
    return env.call_tool(function["name"], arguments)


def evaluate_reply(provider, env, messages, *, model, use_tools, record):
    call_ids = set()
    visible = set()
    for turn in range(1, MAX_TURNS + 1):
        body = chat_body(model, list(messages))
        if use_tools:
            body.update(tools=EVIDENCE_TOOLS, tool_choice="auto")
        try:
            reply = provider.complete(body, record, turn=turn)
        except ChatFailure as exc:
            return str(exc), None, visible
        if reply.get("model") != model:
            return "model_mismatch", None, visible
        visible = visible_sources(body["messages"])
        choices = reply.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            return "invalid_reply", None, visible
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role", "assistant") != "assistant":
            return "invalid_reply", None, visible
        text = message.get("content")
        if text is not None and not isinstance(text, str):
            return "invalid_reply", None, visible
        finish = choice.get("finish_reason")
        calls = message.get("tool_calls")
        if finish not in ("stop", "tool_calls"):
            return "incomplete_reply", text, visible
        if finish == "stop" and (calls is None or calls == []):
            status = "returned" if text and text.strip() else "empty_reply"
            return status, text, visible
        if finish != "tool_calls" or not use_tools or not safe_tool_calls(calls, call_ids):
            return "invalid_tool_calls", None, visible
        if turn == MAX_TURNS:
            return "tool_turn_limit", None, visible

        wire_calls = [{"id": call["id"], "type": "function", "function": {
            key: call["function"][key] for key in ("name", "arguments")}} for call in calls]
        assistant = {"role": "assistant", "content": text, "tool_calls": wire_calls}
        if isinstance(message.get("reasoning_content"), str):
            assistant["reasoning_content"] = message["reasoning_content"]
        messages.append(assistant)
        for call in calls:
            result = tool_result(env, call)
            call_ids.add(call["id"])
            record("tool", turn=turn, call=call, result=result)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": wire_json(result)})


def private_file(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8", buffering=1)


def run_imaging(manifest, output: Path, *, group: str, prompt: str, model: str, provider, archived_snapshot=False):
    if group not in tuple("ABCD"):
        raise ValueError("影像实验组须为 A、B、C 或 D")
    started = time.monotonic()
    env = Environment(manifest)
    preloaded = group in ("A", "B")
    structured = group in ("B", "D")
    view = input_view(env, preloaded)
    if not archived_snapshot and (view["clinical_as_of"] is None or view["knowledge_cutoff"] is None):
        raise ValueError("空时点清单仅用于获准归档快照")
    output.mkdir(mode=0o700)
    with private_file(output / "trace.jsonl") as trace:
        def record(event, **data):
            trace.write(wire_json({"event": event, "at": datetime.now(timezone.utc).isoformat(), **data}) + "\n")

        status, text, visible = evaluate_reply(provider, env, messages_for(view, prompt, structured),
                                               model=model, use_tools=not preloaded, record=record)

    sections = analysis_sections(text, structured) if text and text.strip() else None
    citation_text = ("\n".join(markdown_text(section) for section in sections.values())
                     if structured and sections else markdown_text(text or ""))
    receipt = env.receipt()
    citations = citation_checks(env, citation_text, visible)
    sources_checked = bool(citations) and all(cite["status"] == "bound" for cite in citations)
    sources_checked = sources_checked and any(cite["source"].startswith("P") for cite in citations)
    result = {
        "notice": NOTICE, "group": group, "model": model, "status": status,
        "snapshot_sha256": receipt["snapshot_sha256"], "elapsed_s": time.monotonic() - started,
        "archived_snapshot": archived_snapshot,
        "sections": sections, "visible_sources": sorted(visible),
        "citations": citations, "source_check_passed": sources_checked,
    }
    with private_file(output / "environment.json") as file:
        file.write(wire_json(receipt) + "\n")
    if text and text.strip():
        with private_file(output / "analysis.md") as file:
            file.write(f"**{NOTICE}**\n\n")
            if structured and sections:
                for key, section in sections.items():
                    file.write(f"## {SECTIONS[key]}\n\n{markdown_text(section)}\n\n")
            else:
                file.write((text if structured else markdown_text(text)) + "\n")
    with private_file(output / "result.json") as file:
        file.write(wire_json(result) + "\n")
    return result


def main():
    parser = argparse.ArgumentParser(description="在许可快照内运行一次影像科研究分析")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="授权本地目录下的新目录")
    parser.add_argument("--group", choices=tuple("ABCD"), default="D")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--prompt", type=Path, default=PROMPT)
    parser.add_argument("--send-to-boyue", action="store_true", required=True,
                        help="确认当前清单范围获准发给项目 Boyue 端点")
    parser.add_argument("--archived-snapshot", action="store_true", help="使用获准的历史原样快照，保留未知时点")
    args = parser.parse_args()
    try:
        with httpx.Client(timeout=90, follow_redirects=False, trust_env=False) as client:
            result = run_imaging(args.manifest, args.out, group=args.group, prompt=args.prompt.read_text("utf-8"),
                                 model=args.model, provider=Boyue(client), archived_snapshot=args.archived_snapshot)
    except (OSError, ValueError, UnicodeError):
        parser.exit(2, "无法启动影像会诊。请核对本地清单、输出目录和 Boyue 配置。\n")
    print(wire_json({"status": result["status"], "has_four_sections": result["sections"] is not None,
                     "source_check_passed": result["source_check_passed"],
                     "elapsed_s": round(result["elapsed_s"], 2)}))
    return int(result["status"] != "returned" or result["sections"] is None or not result["source_check_passed"])


if __name__ == "__main__":
    raise SystemExit(main())
