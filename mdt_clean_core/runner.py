"""Execute a single specialty consultation with a private R0 session and trace."""

from __future__ import annotations

from base64 import b64encode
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
JSON_FENCE = re.compile(r"[ \t\r\n]*```(?:json)?[ \t]*\r?\n(.*?)\r?\n```[ \t\r\n]*",
                        re.DOTALL | re.IGNORECASE)


def input_view(env, preloaded, *, evidence_titles=None):
    if preloaded and evidence_titles is not None:
        raise ValueError("按标题预载证据须保留目录读取能力")
    view = env.model_input()
    if not preloaded and evidence_titles is None:
        return view
    catalog = view["medical_evidence"]
    selected = {item["title"] for item in catalog}
    if evidence_titles is not None:
        if set(evidence_titles) - selected:
            raise ValueError("预载证据标题须来自本次许可目录")
        selected = set(evidence_titles)
    evidence = []
    for item in catalog:
        if item["title"] not in selected:
            evidence.append(item)
            continue
        source = item["source"]
        while source:
            passage = env.read_evidence(source)
            evidence.append(passage)
            source = passage.get("next_source")
    view["medical_evidence"] = evidence
    return view


def specialist_view(env, preloaded, *, evidence_titles=None):
    view = input_view(env, preloaded, evidence_titles=evidence_titles)
    if not preloaded:
        return view, {}
    parts = view["patient_sources"] + view["medical_evidence"]
    aliases = {}
    for part in parts:
        source = part["source"]
        number, suffix = source.split("-", 1)
        # Preserve all R0 scope bits while shortening the label transcribed in prose.
        compact = b64encode(bytes.fromhex(suffix)).decode("ascii").rstrip("=")
        aliases[source] = f"{number}-{compact}"
    for part in parts:
        for key in ("source", "previous_source", "next_source"):
            if key in part:
                part[key] = aliases[part[key]]
    return view, {alias: source for source, alias in aliases.items()}


def messages_for(view, prompt, structured, sections, *, headings_phrase):
    if structured:
        fields = "、".join(f'`{key}`（{label}）' for key, label in sections.items())
        format_instruction = f"提交一个 JSON 对象，依序包含 {fields}。每项填中文正文字符串。直接输出 JSON。"
    else:
        headings = "、".join(f"`## {label}`" for label in sections.values())
        format_instruction = f"用 {headings} 作为{headings_phrase}，每节写中文正文。"
    return [{"role": "system", "content": prompt.rstrip() + "\n\n" + format_instruction},
            {"role": "user", "content": wire_json(view)}]


def chat_body(model, messages, *, thinking="disabled", max_tokens=4096, temperature=None):
    if temperature is None:
        temperature = 1 if model in {"kimi-k3.1-pro", "kimi-k3.1-pro-highspeed"} else 0
    return {"model": model, "thinking": {"type": thinking}, "temperature": temperature, "max_tokens": max_tokens,
            "stream": False, "messages": messages}


def visible_sources(messages):
    """Use the actual final request. Directory and search previews do not confer citation rights."""
    initial = json.loads(messages[1]["content"])
    sources = initial["patient_sources"] + initial["medical_evidence"]
    sources += [json.loads(msg["content"]) for msg in messages if msg["role"] == "tool"]
    return {row["source"] for row in sources if isinstance(row.get("text"), str) and row["text"]}


def citation_checks(env, text, visible, aliases=None, *, annotated=False):
    aliases = aliases or {}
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
    sources = {}
    for match in CITATION.finditer("\n".join(prose)):
        marker = next(value for value in match.groups() if value is not None).strip()
        if annotated:
            handle = re.split("[:：]", marker, maxsplit=1)[0].rstrip()
            if handle in visible:
                marker = handle
        sources[marker] = None
    for source in sources:
        if source in visible:
            checks.append({"source": source, "status": "bound", "binding": env.binding(aliases.get(source, source))})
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


def section_markdown(text):
    """Embed model prose under a program-owned heading without loading external images."""
    text = markdown_text(text)
    tokens = MARKDOWN.parse(text)
    lines = text.splitlines()
    for index in reversed(range(len(tokens))):
        token = tokens[index]
        if token.type == "heading_open" and token.level == 0:
            start, end = token.map
            lines[start:end] = [f"**{tokens[index + 1].content}**", ""]
    return re.sub(r"(?<!\\)((?:\\\\)*)!\[", r"\1\\![", "\n".join(lines))


def has_section_body(text):
    tokens = MARKDOWN.parse(SOURCE_LINK_DEFINITION.sub("", without_comments(text)))
    for index, token in enumerate(tokens):
        if token.type in ("fence", "code_block"):
            body = token.content
        elif token.type == "inline" and tokens[index - 1].type == "paragraph_open":
            body = "".join(child.content for child in token.children if child.type in ("text", "code_inline"))
        else:
            continue
        prose = "".join(character for character in CITATION.sub("", body) if character.isalnum())
        if prose and prose.upper() not in {"TBD", "TODO", "待补", "待补充", "待填写"}:
            return True
    return False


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


def section_delivery(text, structured, labels):
    """Keep independently identifiable sections and account for the rest of the reply."""
    candidates = {}
    issues = []
    if structured and text:
        wrapper = JSON_FENCE.fullmatch(text)
        try:
            pairs = json.loads(wrapper[1] if wrapper else text, object_pairs_hook=tuple)
            # Keep object pairs to isolate duplicate fields. Validate the decoded
            # text as UTF-8 JSON before allowing any field into the report.
            wire_json(pairs).encode("utf-8")
        except (ValueError, RecursionError):
            pairs = None
        if isinstance(pairs, tuple):
            if wrapper:
                issues.append("outer_json_fence_removed")
            for key, value in pairs:
                if key in candidates:
                    candidates[key] = None
                    issues.append("ambiguous_json_field")
                else:
                    candidates[key] = value
            if candidates.keys() - labels.keys():
                issues.append("unexpected_json_fields")
        else:
            issues.append("unparsed_json")
    elif text:
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        tokens = MARKDOWN.parse(text)
        headings = [(token, tokens[index + 1].content.strip()) for index, token in enumerate(tokens)
                    if token.type == "heading_open" and token.level == 0 and token.tag in ("h1", "h2")]
        keys = {label: key for key, label in labels.items()}
        duplicates = set()
        if headings and any(line.strip() for line in lines[:headings[0][0].map[0]]):
            issues.append("preamble_outside_sections")
        for index, (token, label) in enumerate(headings):
            end = token.map[1]
            key = keys.get(label) if token.tag == "h2" else None
            if not key:
                issues.append("unexpected_markdown_heading")
                continue
            if key in candidates:
                duplicates.add(key)
                issues.append("ambiguous_markdown_section")
            stop = headings[index + 1][0].map[0] if index + 1 < len(headings) else len(lines)
            candidates[key] = "\n".join(lines[end:stop]).strip()
        for key in duplicates:
            del candidates[key]
    delivered = {key: candidates[key] for key in labels
                 if isinstance(candidates.get(key), str) and has_section_body(candidates[key])}
    return delivered, list(dict.fromkeys(issues))


USAGE_FIELDS = {
    "input_tokens": ("prompt_tokens",),
    "output_tokens": ("completion_tokens",),
    "cached_input_tokens": ("prompt_cache_hit_tokens", "prompt_tokens_details.cached_tokens"),
    "uncached_input_tokens": ("prompt_cache_miss_tokens",),
    "reasoning_tokens": ("completion_tokens_details.reasoning_tokens",),
}


def reported_tokens(usage, paths):
    for path in paths:
        value = usage
        for key in path.split("."):
            value = value.get(key) if isinstance(value, dict) else None
        if type(value) is int and value >= 0:
            return value
    return None


def trace_metrics(path):
    metrics = {"requests": 0, "logical_requests": 0, "first_request_bytes": None,
               "first_user_bytes": None, "first_input_tokens": None}
    totals = {field: {"tokens": None, "reported_attempts": 0} for field in USAGE_FIELDS}
    with path.open(encoding="utf-8") as trace:
        for line in trace:
            row = json.loads(line)
            if row["event"] == "request":
                if metrics["requests"] == 0:
                    metrics["first_request_bytes"] = len(row["body"].encode("utf-8"))
                    user = json.loads(row["body"])["messages"][1]["content"]
                    metrics["first_user_bytes"] = len(user.encode("utf-8"))
                metrics["requests"] += 1
                metrics["logical_requests"] = row["turn"]
            elif row["event"] == "response":
                for field, paths in USAGE_FIELDS.items():
                    value = reported_tokens(row.get("usage"), paths)
                    if value is not None:
                        totals[field]["tokens"] = (totals[field]["tokens"] or 0) + value
                        totals[field]["reported_attempts"] += 1
                        if field == "input_tokens" and row["turn"] == row["attempt"] == 1:
                            metrics["first_input_tokens"] = value
    return {**metrics, **totals}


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


def wire_tool_call(call):
    return {"id": call["id"], "type": "function", "function": {
        key: call["function"][key] for key in ("name", "arguments")}}


def evaluate_reply(provider, env, messages, *, model, tools, thinking, max_tokens, max_turns, record, temperature=None):
    allowed_tools = {tool["function"]["name"] for tool in tools}
    call_ids = set()
    visible = set()
    for turn in range(1, max_turns + 1):
        body = chat_body(model, list(messages), thinking=thinking, max_tokens=max_tokens, temperature=temperature)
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

        wire_calls = [wire_tool_call(call) for call in calls]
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


def run_consultation(manifest, output: Path, **options):
    return run_session(Environment(manifest), output, **options)


def render_delivery(text, delivered, structured, sections, *, specialist):
    render = section_markdown if specialist else markdown_text
    if delivered and (structured or specialist):
        return "".join(f"## {sections[key]}\n\n{render(body)}\n\n"
                       for key, body in delivered.items())
    return render(text or "") + "\n"


def run_session(env, output: Path, *, group, prompt, sections, headings_phrase,
                model, thinking, max_tokens, max_turns, provider, archived_snapshot,
                evidence_tools=EVIDENCE_TOOLS, opinions=None, evidence_titles=None, annotated_citations=False,
                clinical_context=None):
    if type(archived_snapshot) is not bool:
        raise ValueError("归档快照须显式使用布尔值")
    started = time.monotonic()
    preloaded = group in ("A", "B")
    structured = group in ("B", "D")
    if evidence_titles is not None:
        evidence_titles = tuple(evidence_titles)
    if opinions is None:
        view, aliases = input_view(env, preloaded, evidence_titles=evidence_titles), {}
    else:
        view, aliases = specialist_view(env, preloaded, evidence_titles=evidence_titles)
    if not archived_snapshot and (view["clinical_as_of"] is None or view["knowledge_cutoff"] is None):
        raise ValueError("空时点清单仅用于获准归档快照")
    if opinions is not None:
        view["specialist_opinions"] = opinions
    if clinical_context is not None:
        view["clinical_context"] = clinical_context
    output.mkdir(mode=0o700)
    with private_file(output / "trace.jsonl") as trace:
        def record(event, **data):
            trace.write(wire_json({"event": event, "at": datetime.now(timezone.utc).isoformat(), **data}) + "\n")

        messages = messages_for(view, prompt, structured, sections, headings_phrase=headings_phrase)
        status, text, visible = evaluate_reply(provider, env, messages, model=model,
                                               tools=[] if preloaded else evidence_tools,
                                               thinking=thinking, max_tokens=max_tokens, max_turns=max_turns,
                                               record=record)
        if opinions is None:
            delivered = analysis_sections(text, structured, sections) if text and text.strip() else None
            issues = []
        else:
            delivered, issues = section_delivery(text, structured, sections)
            if "outer_json_fence_removed" in issues:
                record("normalization", operation="outer_json_fence_removed")
    rendered = render_delivery(text, delivered, structured, sections, specialist=opinions is not None)
    receipt = env.receipt()
    citations = citation_checks(env, rendered, visible, aliases, annotated=annotated_citations)
    sources_checked = bool(citations) and all(cite["status"] == "bound" for cite in citations)
    sources_checked = sources_checked and any(cite["source"].startswith("P") for cite in citations)
    result = {
        "notice": NOTICE, "group": group, "model": model, "status": status,
        "snapshot_sha256": receipt["snapshot_sha256"], "elapsed_s": time.monotonic() - started,
        "archived_snapshot": archived_snapshot,
        "sections": delivered, "visible_sources": sorted(visible),
        "citations": citations, "source_check_passed": sources_checked,
    }
    if opinions is not None:
        result.update(
            max_turns=max_turns,
            missing_sections=[key for key in sections if key not in delivered],
            format_issues=issues,
            has_reply=bool(text and text.strip()),
            metrics=trace_metrics(output / "trace.jsonl"),
        )
    if evidence_titles is not None:
        result["preloaded_evidence_titles"] = list(evidence_titles)
    if annotated_citations:
        result["annotated_citations"] = True
    with private_file(output / "environment.json") as file:
        file.write(wire_json(receipt) + "\n")
    if text and text.strip():
        with private_file(output / "analysis.md") as file:
            file.write(f"**{NOTICE}**\n\n{rendered}")
    with private_file(output / "result.json") as file:
        file.write(wire_json(result) + "\n")
    return result
