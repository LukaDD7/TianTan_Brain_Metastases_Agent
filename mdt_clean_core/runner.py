"""Execute a single specialty consultation with a private R0 session and trace."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

from markdown_it import MarkdownIt

from . import Environment, tool_definitions
from .imaging_provider import ChatFailure, wire_json, wire_value


NOTICE = "REQUIRES CLINICAL REVIEW"
EVIDENCE_TOOLS = [tool for tool in tool_definitions() if tool["function"]["name"].endswith("_evidence")]
CITATION = re.compile("|".join(
    re.escape(pair[0]) + rf"[ \t]*([PE](?:[0-9]|-)[^\[\]【】［］{excluded}\r\n]{{0,100}})" + re.escape(pair[1])
    for pair, excluded in (("[]", ""), ("【】", ""), ("［］", ""), ("〔〕", "〔〕"))
))
SOURCE_LINK_DEFINITION = re.compile(
    r"^[ \t]*(?:(?:>|[-+*](?=[ \t])|[0-9]{1,9}[.)](?=[ \t]))[ \t]*)*"
    r"\[[ \t]*[PE][0-9-][^\[\]\r\n]{0,100}\]:[^\r\n]*(?:\r?\n|$)",
    re.MULTILINE,
)
RAW_HTML_START = re.compile(r"(?<!\\)((?:\\\\)*)<(?=/?[a-zA-Z][a-zA-Z0-9-]*(?:\s|/?>)|[!?])")
MARKDOWN = MarkdownIt("commonmark")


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


def messages_for(view, prompt, structured, sections, *, headings_phrase):
    if structured:
        fields = "、".join(f'`{key}`（{label}）' for key, label in sections.items())
        format_instruction = f"提交一个 JSON 对象，依序包含 {fields}。每项填中文正文字符串。直接输出 JSON。"
    else:
        headings = "、".join(f"`## {label}`" for label in sections.values())
        format_instruction = f"用 {headings} 作为{headings_phrase}，每节写中文正文。"
    return [{"role": "system", "content": prompt.rstrip() + "\n\n" + format_instruction},
            {"role": "user", "content": wire_json(view)}]


def chat_body(model, messages, *, thinking="disabled", max_tokens=4096):
    return {"model": model, "thinking": {"type": thinking}, "temperature": 0, "max_tokens": max_tokens,
            "stream": False, "messages": messages}


def visible_sources(messages):
    """Use the actual final request. Directory and search previews do not confer citation rights."""
    initial = json.loads(messages[1]["content"])
    sources = initial["patient_sources"] + initial["medical_evidence"]
    sources += [json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"]
    return {row["source"] for row in sources if isinstance(row.get("text"), str) and row["text"]}


def citation_checks(env, text, visible):
    checks = []
    # A handle in a Markdown link target or image metadata is not a displayed citation.
    prose = []
    for token in MARKDOWN.parse(text):
        if token.type in ("fence", "code_block"):
            prose.append(token.content)
        elif token.type == "inline" and all(child.type != "html_inline" for child in token.children):
            prose.append("".join(
                child.content if child.type in ("text", "code_inline")
                else "\n" if child.type in ("softbreak", "hardbreak", "image") else ""
                for child in token.children
            ))
    markers = (next(value for value in match.groups() if value is not None).strip()
               for match in CITATION.finditer("\n".join(prose)))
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
    text = RAW_HTML_START.sub(r"\1&lt;", text)
    # Display fences as literal text so a section cannot swallow the next one.
    return re.sub(r"^([ \t]*)(?=`{3}|~{3})", r"\1\\", text, flags=re.MULTILINE)


def analysis_sections(text, structured, section_labels):
    if structured:
        try:
            sections = wire_value(text)
        except (ValueError, RecursionError):
            return None
        if (isinstance(sections, dict) and sections.keys() == section_labels.keys()
                and all(isinstance(value, str) and markdown_text(value).strip() for value in sections.values())):
            return {key: sections[key] for key in section_labels}
        return None
    text = markdown_text(text)
    labels = "|".join(re.escape(label) for label in section_labels.values())
    headings = list(re.finditer(rf"^##[ \t]+({labels})[ \t]*\r?$", text, re.MULTILINE))
    if [heading[1] for heading in headings] != list(section_labels.values()):
        return None
    limits = [heading.start() for heading in headings[1:]] + [len(text)]
    sections = {key: text[heading.end():end].strip()
                for key, heading, end in zip(section_labels, headings, limits)}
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


def tool_result(env, call, allowed_tools):
    function = call["function"]
    if function["name"] not in allowed_tools:
        return {"error": "tool_not_available"}
    try:
        arguments = wire_value(function["arguments"])
    except (ValueError, RecursionError):
        arguments = None
    return env.call_tool(function["name"], arguments)


def evaluate_reply(provider, env, messages, *, model, tools, thinking, max_tokens, max_turns, record):
    allowed_tools = {tool["function"]["name"] for tool in tools}
    call_ids = set()
    visible = set()
    for turn in range(1, max_turns + 1):
        body = chat_body(model, list(messages), thinking=thinking, max_tokens=max_tokens)
        if tools:
            body.update(tools=tools, tool_choice="auto")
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
        if finish != "tool_calls" or not tools or not safe_tool_calls(calls, call_ids):
            return "invalid_tool_calls", None, visible
        if turn == max_turns:
            return "tool_turn_limit", None, visible

        wire_calls = [{"id": call["id"], "type": "function", "function": {
            key: call["function"][key] for key in ("name", "arguments")}} for call in calls]
        assistant = {"role": "assistant", "content": text, "tool_calls": wire_calls}
        if isinstance(message.get("reasoning_content"), str):
            assistant["reasoning_content"] = message["reasoning_content"]
        messages.append(assistant)
        for call in calls:
            result = tool_result(env, call, allowed_tools)
            call_ids.add(call["id"])
            record("tool", turn=turn, call=call, result=result)
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": wire_json(result)})


def private_file(path):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8", buffering=1)


def run_consultation(manifest, output: Path, *, group, prompt, sections, headings_phrase,
                     model, thinking, max_tokens, max_turns, provider, archived_snapshot,
                     evidence_tools=EVIDENCE_TOOLS):
    if type(archived_snapshot) is not bool:
        raise ValueError("归档快照须显式使用布尔值")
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

        messages = messages_for(view, prompt, structured, sections, headings_phrase=headings_phrase)
        status, text, visible = evaluate_reply(provider, env, messages, model=model,
                                               tools=[] if preloaded else evidence_tools,
                                               thinking=thinking, max_tokens=max_tokens, max_turns=max_turns,
                                               record=record)

    delivered = analysis_sections(text, structured, sections) if text and text.strip() else None
    if structured and delivered:
        rendered = "".join(f"## {sections[key]}\n\n{markdown_text(section)}\n\n"
                           for key, section in delivered.items())
    else:
        rendered = markdown_text(text or "") + "\n"
    receipt = env.receipt()
    citations = citation_checks(env, rendered, visible)
    sources_checked = bool(citations) and all(cite["status"] == "bound" for cite in citations)
    sources_checked = sources_checked and any(cite["source"].startswith("P") for cite in citations)
    result = {
        "notice": NOTICE, "group": group, "model": model, "status": status,
        "snapshot_sha256": receipt["snapshot_sha256"], "elapsed_s": time.monotonic() - started,
        "archived_snapshot": archived_snapshot,
        "sections": delivered, "visible_sources": sorted(visible),
        "citations": citations, "source_check_passed": sources_checked,
    }
    with private_file(output / "environment.json") as file:
        file.write(wire_json(receipt) + "\n")
    if text and text.strip():
        with private_file(output / "analysis.md") as file:
            file.write(f"**{NOTICE}**\n\n{rendered}")
    with private_file(output / "result.json") as file:
        file.write(wire_json(result) + "\n")
    return result
