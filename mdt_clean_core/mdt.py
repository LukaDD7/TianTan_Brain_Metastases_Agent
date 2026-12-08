"""Run or locally replay a six-specialty Clean Core research consultation."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import time
import traceback

import httpx

from . import Environment
from .imaging_provider import Boyue, wire_json
from .report import AUDIT_STATUS, render_mdt, status_text
from .runner import (
    NOTICE, citation_checks, messages_for, private_file, section_markdown, specialist_view,
    tool_result, visible_sources, wire_tool_call,
)
from .sources import json_digest, read_json, sha256
from .specialist import (
    HEADINGS_PHRASE, READ_TOOLS, ROLE_NAMES, SECTIONS, add_run_arguments, delivery, live_inference,
    run_specialist,
)


STAGES = (
    ("imaging", "primary_oncology", "molecular_pathology"),
    ("neurosurgery", "radiation"),
    ("oncology_pharmacy",),
    ("chair",),
)


def specialist_opinions(results):
    return [
        {"role": ROLE_NAMES[role], "delivery": status_text(role, result),
         "sections": {SECTIONS[role][key]: section_markdown(body) for key, body in result["sections"].items()}}
        for role, result in results.items()
    ]


def runtime_failure(role, directory, diagnostic):
    artifacts = {}
    unreadable = []
    for name in ("trace.jsonl", "environment.json", "analysis.md", "result.json"):
        try:
            artifacts[name] = sha256((directory / name).read_bytes())
        except FileNotFoundError:
            continue
        except OSError:
            unreadable.append(name)
    return {"status": "runtime_error", "delivery": "missing", "sections": {},
            "missing_sections": list(SECTIONS[role]), "format_issues": [],
            "source_check_passed": False, "diagnostic": diagnostic,
            "artifacts": artifacts, "unreadable_artifacts": unreadable}


def role_artifacts(directory, result):
    names = ["trace.jsonl", "environment.json"]
    if result["has_reply"]:
        names.append("analysis.md")
    return {name: sha256((directory / name).read_bytes()) for name in names}


def run_mdt(manifest, output: Path, *, provider, inference, chair_inference=None, archived_snapshot=False):
    if type(archived_snapshot) is not bool:
        raise ValueError("归档快照须显式使用布尔值")
    started = time.monotonic()
    environments = {role: Environment(manifest) for role in ROLE_NAMES}
    snapshot = environments["imaging"].receipt()
    # Finish admission for every session before the first model request.
    if any(env.receipt() != snapshot for env in environments.values()):
        raise ValueError("各专科必须使用同一授权快照")
    initial = environments["imaging"].model_input()
    metadata = {key: initial[key] for key in ("clinical_as_of", "knowledge_cutoff")}
    if not archived_snapshot and None in metadata.values():
        raise ValueError("空时点清单仅用于获准归档快照")
    prompts = {role: Path(__file__).with_name(f"{role}_prompt.md").read_text("utf-8") for role in ROLE_NAMES}
    output.mkdir(mode=0o700)
    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for stage in STAGES:
            opinions = specialist_opinions(results)
            pending = {role: pool.submit(
                run_specialist, environments[role], output / role, role, provider=provider,
                inference=(chair_inference or inference) if role == "chair" else inference,
                archived_snapshot=archived_snapshot, opinions=opinions, prompt=prompts[role],
            ) for role in stage}
            for role, future in pending.items():
                try:
                    results[role] = future.result()
                except Exception:
                    results[role] = runtime_failure(role, output / role, traceback.format_exc())

    report = render_mdt(metadata, results)
    summary = {
        "notice": NOTICE, "snapshot_sha256": snapshot["snapshot_sha256"],
        "archived_snapshot": archived_snapshot, **metadata, "independent_audit": AUDIT_STATUS,
        "elapsed_s": time.monotonic() - started,
        "roles": {
            role: ({"status": result["status"], "delivery": delivery(result),
                    "source_check_passed": result["source_check_passed"],
                    "result_sha256": json_digest(result),
                    "artifacts": role_artifacts(output / role, result)} if "diagnostic" not in result else result)
            for role, result in results.items()
        },
    }
    with private_file(output / "system.json") as file:
        file.write(wire_json(summary) + "\n")
    with private_file(output / "report.md") as file:
        file.write(report)
    return summary


def replay_role(manifest, directory, role, result, opinions):
    env = Environment(manifest)
    preloaded = result["group"] in ("A", "B")
    expected, aliases = specialist_view(env, preloaded)
    expected["specialist_opinions"] = opinions
    system, user = messages_for(expected, "", result["group"] in ("B", "D"), SECTIONS[role],
                                headings_phrase=HEADINGS_PHRASE)
    tools = [] if preloaded else READ_TOOLS
    allowed = {tool["function"]["name"] for tool in tools}
    tool_calls = []
    tool_messages = []
    first_system = None
    last_messages = None
    awaiting_response = None
    last_response = None
    executed_in_turn = 0
    with (directory / "trace.jsonl").open(encoding="utf-8") as trace:
        for line in trace:
            event = read_json(line)
            if event["event"] == "tool":
                call = event["call"]
                if last_response is None or last_response["turn"] != event["turn"]:
                    raise ValueError("工具执行缺少同轮模型回执")
                returned = read_json(last_response["body"])["choices"][0]["message"]["tool_calls"]
                if executed_in_turn >= len(returned) or returned[executed_in_turn] != call:
                    raise ValueError("工具执行与同轮模型回执不一致")
                executed_in_turn += 1
                actual = tool_result(env, call, allowed)
                if actual != event["result"]:
                    raise ValueError("工具返回与 R0 原文不一致")
                tool_calls.append(wire_tool_call(call))
                tool_messages.append({"role": "tool", "tool_call_id": call["id"], "content": wire_json(actual)})
            elif event["event"] == "request":
                if awaiting_response is not None:
                    raise ValueError("缺少已派发请求的传输回执")
                awaiting_response = event["turn"], event["attempt"]
                body = read_json(event["body"])
                sent = body["messages"]
                if first_system is None:
                    if (event["turn"] != 1 or event["attempt"] != 1 or sent[0]["role"] != "system"
                            or not sent[0]["content"].endswith(system["content"])):
                        raise ValueError("首发角色或交付格式与专科不一致")
                    first_system = sent[0]
                if sent[:2] != [first_system, user] or body.get("tools", []) != tools:
                    raise ValueError("专科首发资料或意见交接与本次报告不一致")
                if [call for message in sent if message["role"] == "assistant"
                        for call in message.get("tool_calls", ())] != tool_calls:
                    raise ValueError("模型实发工具调用与执行记录不一致")
                if [message for message in sent if message["role"] == "tool"] != tool_messages:
                    raise ValueError("实发工具正文与 R0 回执不一致")
                last_messages = sent
            elif event["event"] == "response":
                if awaiting_response != (event["turn"], event["attempt"]):
                    raise ValueError("实发请求与传输回执无法配对")
                awaiting_response = None
                last_response = event
                executed_in_turn = 0
    receipt = read_json((directory / "environment.json").read_bytes())
    if last_messages is None or awaiting_response is not None or env.receipt() != receipt:
        raise ValueError("专科实发记录与 R0 回执不一致")
    if result["has_reply"]:
        rendered = (directory / "analysis.md").read_text("utf-8")
        visible = visible_sources(last_messages)
        if (visible != set(result["visible_sources"])
                or citation_checks(env, rendered, visible, aliases) != result["citations"]):
            raise ValueError("专科引用与实际送达资料不一致")


def replay_mdt(manifest, output):
    """Verify stored artifacts and requests, replay R0, and reproduce the report."""
    summary = read_json((output / "system.json").read_bytes())
    env = Environment(manifest)
    initial = env.model_input()
    metadata = {key: initial[key] for key in ("clinical_as_of", "knowledge_cutoff")}
    if (env.receipt()["snapshot_sha256"] != summary["snapshot_sha256"]
            or any(summary[key] != value for key, value in metadata.items())
            or summary["roles"].keys() != ROLE_NAMES.keys()):
        raise ValueError("系统回执与授权快照不一致")
    results = {}
    replayed = 0
    unreplayed = []
    for stage in STAGES:
        opinions = specialist_opinions(results)
        for role in stage:
            record = summary["roles"][role]
            if record["status"] == "runtime_error":
                expected = runtime_failure(role, output / role, record["diagnostic"])
                if record != expected:
                    raise ValueError("异常角色的已留存材料发生变化")
                results[role] = record
                unreplayed.append(role)
                continue
            directory = output / role
            result = read_json((directory / "result.json").read_bytes())
            if (result["snapshot_sha256"] != summary["snapshot_sha256"]
                    or result["archived_snapshot"] != summary["archived_snapshot"]
                    or result["status"] != record["status"]
                    or delivery(result) != record["delivery"]
                    or result["source_check_passed"] != record["source_check_passed"]
                    or json_digest(result) != record["result_sha256"]
                    or role_artifacts(directory, result) != record["artifacts"]):
                raise ValueError("专科回执与本次报告不一致")
            replay_role(manifest, directory, role, result, opinions)
            results[role] = result
            replayed += 1
    if render_mdt(metadata, results) != (output / "report.md").read_text("utf-8"):
        raise ValueError("报告正文与专科回执不一致")
    return {"report_replay_verified": True, "environment_replays": replayed,
            "roles": len(results), "unreplayed_roles": unreplayed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_run_arguments(parser)
    parser.add_argument("--chair-model")
    parser.add_argument("--chair-thinking", choices=("enabled", "disabled"))
    parser.add_argument("--chair-format", choices=("markdown", "json"))
    parser.add_argument("--chair-max-tokens", type=int)
    parser.add_argument("--replay", type=Path, help="重放本地报告与 R0 回执")
    args = parser.parse_args()
    try:
        if args.replay:
            if args.out or args.send_to_boyue:
                parser.error("--replay 使用既有目录")
            print(wire_json(replay_mdt(args.manifest, args.replay)))
            return 0
        inference = live_inference(parser, args)
        chair_options = {key: value for key in ("model", "thinking", "format", "max_tokens")
                         if (value := getattr(args, f"chair_{key}")) is not None}
        chair = replace(inference, **chair_options)
        with httpx.Client(timeout=args.timeout, follow_redirects=False, trust_env=False) as client:
            summary = run_mdt(args.manifest, args.out, provider=Boyue(client), inference=inference,
                              chair_inference=chair, archived_snapshot=args.archived_snapshot)
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(2, "无法运行或回放本次会诊。请核对本地快照、运行目录和 Boyue 配置。\n")
    roles = {role: {key: record.get(key) for key in ("status", "delivery", "source_check_passed")}
             for role, record in summary["roles"].items()}
    print(wire_json({"roles": roles, "elapsed_s": round(summary["elapsed_s"], 2)}))
    return int(any(record["delivery"] != "complete" or not record["source_check_passed"]
                   for record in roles.values()))


if __name__ == "__main__":
    raise SystemExit(main())
