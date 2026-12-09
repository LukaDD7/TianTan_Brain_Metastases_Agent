"""Independently review, revise once, and re-review an existing Clean Core report."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import os
from pathlib import Path
import ssl
import traceback

import httpx

from . import Environment
from .imaging_provider import Boyue, wire_json
from .mdt import read_mdt_archive, replay_role, role_artifacts, runtime_failure, specialist_opinions
from .report import render_mdt, status_text
from .runner import EVIDENCE_TOOLS, NOTICE, private_file, run_session, specialist_view
from .sources import json_digest, read_json, sha256
from .specialist import (
    HEADINGS_PHRASE, READ_TOOLS, ROLE_NAMES, SECTIONS, SOURCE_GUIDANCE, add_run_arguments,
    delivery, live_inference,
)


AUDIT_SECTIONS = {"findings": "临床发现", "coverage": "核查范围与剩余问题"}
REVISED_AUDIT_STATUS = "本修订稿的同稿独立复审状态及未决发现见 [研究审核索引](review.md)"
SPECIALTIES = tuple(role for role in ROLE_NAMES if role != "chair")


def read_record(path):
    return read_json(path.read_bytes())


def save(path, content):
    with private_file(path) as file:
        file.write(content)


def save_draft(path, draft):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(draft)


def original_reply(directory, result, expected_sha):
    if not result.get("has_reply"):
        return None
    trace = (directory / "trace.jsonl").read_bytes()
    if sha256(trace) != expected_sha:
        raise ValueError("原答轨迹与原稿回执不一致")
    for line in reversed(trace.splitlines()):
        event = read_json(line)
        if event["event"] == "response":
            return read_json(event["body"])["choices"][0]["message"]["content"]
    raise ValueError("报告声明有原答，但缺少 Provider 回执")


def review_sources(manifest, original, system, roles):
    env = Environment(manifest)
    if env.receipt()["snapshot_sha256"] != system["snapshot_sha256"]:
        raise ValueError("审核会话与原稿的授权快照不一致")
    context = {}
    if any(result.get("group") in {"A", "B"} for result in roles.values()):
        _, context["original_citations"] = specialist_view(env, True)
    opinions = [
        {"role": ROLE_NAMES[role], "delivery": status_text(role, result),
         "original_reply": original_reply(original / role, result,
                                          system["roles"][role]["artifacts"].get("trace.jsonl"))}
        for role, result in roles.items() if role in SPECIALTIES
    ]
    return context, opinions


def audit_context(draft, sources, verification, focus=None):
    context = {"report_under_review": draft.decode("utf-8"), **sources}
    if verification:
        context["specialist_verification"] = verification
    if focus:
        context["review_focus"] = focus
    return context


def verification_context(report, findings, sources):
    return {"chair_report": report.decode("utf-8"), "audit_findings": findings, **sources}


def revision_context(report, findings, sources, verification):
    return {"original_report": report.decode("utf-8"), "audit_findings": findings, **sources,
            "specialist_verification": verification}


def revised_report(system, specialists, revision, archive_path):
    metadata = {key: system[key] for key in ("clinical_as_of", "knowledge_cutoff")}
    paths = {role: f"{archive_path}/{role}" for role in SPECIALTIES} | {"chair": "chair"}
    return render_mdt(metadata, specialists | {"chair": revision},
                      role_paths=paths, audit_status=REVISED_AUDIT_STATUS)


def session(manifest, system, directory, *, role, prompt, sections, opinions, context, provider, inference):
    try:
        env = Environment(manifest)
        if env.receipt()["snapshot_sha256"] != system["snapshot_sha256"]:
            raise ValueError("审核会话与原稿的授权快照不一致")
        evidence_tools = EVIDENCE_TOOLS if role == "auditor" else READ_TOOLS
        titles = ([item["title"] for item in env.model_input()["medical_evidence"]]
                  if inference.evidence == "full" else None)
        result = run_session(
            env, directory, group="D" if inference.format == "json" else "C",
            prompt=prompt.rstrip() + "\n\n" + SOURCE_GUIDANCE,
            sections=sections, headings_phrase=HEADINGS_PHRASE, opinions=opinions, clinical_context=context,
            provider=provider, model=inference.model, thinking=inference.thinking,
            max_tokens=inference.max_tokens, max_turns=inference.max_turns,
            archived_snapshot=system["archived_snapshot"], evidence_tools=evidence_tools, annotated_citations=True,
            evidence_titles=titles,
        )
        replay_role(manifest, directory, role, result, opinions, sections=sections, clinical_context=context,
                    evidence_tools=evidence_tools)
        return {"status": result["status"], "delivery": delivery(result),
                "source_check_passed": result["source_check_passed"],
                "result_sha256": json_digest(result), "artifacts": role_artifacts(directory, result),
                "replay_verified": True}, result
    except Exception:
        saved = runtime_failure(role, directory, traceback.format_exc(), sections=sections)
        save(directory.parent / f"{directory.name}_error.txt", saved["diagnostic"])
        receipt = {key: saved[key] for key in ("status", "delivery", "source_check_passed", "artifacts",
                                              "unreadable_artifacts")}
        return {**receipt, "replay_verified": False,
                "diagnostic_sha256": sha256(saved["diagnostic"].encode("utf-8"))}, saved


def label_status(receipt):
    delivery_status = {"complete": "已交付研究审核", "partial": "部分交付，审核覆盖待核",
                       "missing": "未交付可用审核正文"}[receipt["delivery"]]
    if receipt["delivery"] == "missing" and "target_report_sha256" not in receipt:
        return delivery_status
    source_status = "引用标识已绑定" if receipt["source_check_passed"] else "引用标识待核"
    return f"{delivery_status}，{source_status}"


def review_index(state, audit_result, revision=None, reaudit_result=None):
    index = [f"# 研究审核索引\n\n**{NOTICE}**",
             f"- [原始会诊报告]({state['original_link']}/report.md)",
             f"- 原稿 {label_status(state['audit'])} · [审核回执](audit.json)"]
    if audit_result.get("has_reply"):
        index.append("- [原稿审核正文](audit/analysis.md)")
    if state.get("focus"):
        index.append(f"- 本轮问题 {state['focus']}")
    if reaudit_result is not None:
        index.append("- [修订会诊报告](report.md) · 主席修订交付状态 " + status_text("chair", revision))
        index.append(f"- 修订稿 {label_status(state['reaudit'])} · [同稿复审回执](reaudit.json)")
        if reaudit_result.get("has_reply"):
            index.append("- [同稿复审正文](reaudit/analysis.md)")
    elif revision is not None:
        index.append("- 主席修订未交付可分节正文，原稿和运行记录可查。")
    elif state["revision_requested"]:
        index.append("- 原稿审核尚无正常完成的发现正文，现有记录可查。")
    index.append("\n医生独立审核待完成。")
    return "\n".join(index) + "\n"


def run_review(manifest, original, output, *, provider, auditor, reviser=None, verify_roles=(), focus=None):
    """Keep the original and revised drafts immutable and bind each audit to one draft."""
    if set(verify_roles) - set(SPECIALTIES) or len(set(verify_roles)) != len(verify_roles):
        raise ValueError("请核对补查专科")
    if verify_roles and reviser is None:
        raise ValueError("补查须指定修订模型")
    system, roles, report, _ = read_mdt_archive(manifest, original)
    context_sources, raw_opinions = review_sources(manifest, original, system, roles)
    prompt_dir = Path(__file__).parent
    auditor_prompt = (prompt_dir / "auditor_prompt.md").read_text("utf-8")
    revision_prompts = {
        role: (prompt_dir / f"{role}_prompt.md").read_text("utf-8")
        for role in (*verify_roles, "chair") if reviser is not None
    }
    output.mkdir(mode=0o700)
    archive_path = "original"
    (output / archive_path).symlink_to(os.path.relpath(original.resolve(), output.resolve()),
                                      target_is_directory=True)
    specialists = {role: roles[role] for role in SPECIALTIES}

    def audit(name, draft, verification=()):
        receipt, result = session(
            manifest, system, output / name, role="auditor", prompt=auditor_prompt, sections=AUDIT_SECTIONS,
            opinions=raw_opinions, context=audit_context(draft, context_sources, verification, focus),
            provider=provider, inference=auditor,
        )
        receipt["target_report_sha256"] = sha256(draft)
        if receipt["delivery"] != "missing" and receipt["replay_verified"]:
            receipt["reviewed_report_sha256"] = receipt["target_report_sha256"]
        save(output / f"{name}.json", wire_json(receipt) + "\n")
        return receipt, result

    audit_record, audit_result = audit("audit", report)
    state = {"notice": NOTICE, "snapshot_sha256": system["snapshot_sha256"],
             "original_report_sha256": sha256(report), "audit": audit_record,
             "original_link": archive_path, "revision_requested": reviser is not None}
    if focus:
        state["focus"] = focus
    revision = re_result = None
    findings = audit_result["sections"].get("findings")
    if reviser is not None and findings and audit_result["status"] == "returned":
        def verify(role):
            prompt = revision_prompts[role]
            prompt += (
                "\n\n本轮围绕独立审核发现补查本专科负责的临床问题。结合患者原文与实际读取的医学证据，"
                "给出需要改动的完整临床判断或行动，并保留合理备选、可并行的工作和仍待医生裁决的事项。"
                "其他原结论若仍适用，说明其成立条件。查历史引用时，从目录中的原文首段沿 next_source 定位。"
            )
            return session(
                manifest, system, output / role, role=role, prompt=prompt, sections=SECTIONS[role],
                opinions=specialist_opinions(specialists),
                context=verification_context(report, findings, context_sources),
                provider=provider, inference=reviser,
            )

        with ThreadPoolExecutor(max_workers=min(3, max(1, len(verify_roles)))) as pool:
            checked = dict(zip(verify_roles, pool.map(verify, verify_roles)))
        state["verification"] = {role: result[0] for role, result in checked.items()}
        verification = specialist_opinions({role: result[1] for role, result in checked.items()})

        prompt = revision_prompts["chair"]
        prompt += (
            "\n\n你正在修订一份已交付的 MDT 研究稿。用 clinical_context 中的原稿、独立审核和本轮"
            "专科补查重评受影响的完整判断与行动。核对原文后决定采纳、修正或保留分歧。"
            "保留成立的各科贡献、备选路径和依赖关系。修订后交付完整主席正文，使每个受影响行动的"
            "获益、适用性、执行条件、并行工作和待核责任在各节一致。"
            "查历史引用时，从目录中的原文首段沿 next_source 定位。"
        )
        record, revision = session(
            manifest, system, output / "chair", role="chair", prompt=prompt, sections=SECTIONS["chair"],
            opinions=specialist_opinions(specialists),
            context=revision_context(report, findings, context_sources, verification),
            provider=provider, inference=reviser,
        )
        state["revision"] = record
        if revision["sections"]:
            draft = revised_report(system, specialists, revision, archive_path).encode("utf-8")
            save_draft(output / "report.md", draft)
            state["revised_report_sha256"] = sha256(draft)
            re_record, re_result = audit("reaudit", draft, verification)
            state["reaudit"] = re_record
    save(output / "review.md", review_index(state, audit_result, revision, re_result))
    save(output / "review.json", wire_json(state) + "\n")
    return state


def replay_session(manifest, system, directory, role, receipt, *, opinions, context, sections,
                   evidence_tools=READ_TOOLS):
    if not receipt["replay_verified"]:
        actual = runtime_failure(role, directory, "", sections=sections)
        if any(receipt[key] != actual[key] for key in
               ("status", "delivery", "source_check_passed", "artifacts", "unreadable_artifacts")):
            raise ValueError("失败会话的已留存材料发生变化")
        diagnostic = receipt.get("diagnostic_sha256")
        if diagnostic is not None and sha256(
                (directory.parent / f"{directory.name}_error.txt").read_bytes()) != diagnostic:
            raise ValueError("失败会话的诊断记录发生变化")
        return actual
    result = read_record(directory / "result.json")
    if (result["snapshot_sha256"] != system["snapshot_sha256"]
            or result["archived_snapshot"] is not system["archived_snapshot"] or result["notice"] != NOTICE
            or receipt["result_sha256"] != json_digest(result)
            or receipt["artifacts"] != role_artifacts(directory, result)
            or receipt["status"] != result["status"] or receipt["delivery"] != delivery(result)
            or receipt["source_check_passed"] != result["source_check_passed"]):
        raise ValueError("审核或修订回执与运行材料不一致")
    replay_role(manifest, directory, role, result, opinions, sections=sections, clinical_context=context,
                evidence_tools=evidence_tools)
    return result


def replay_review(manifest, original, output):
    system, roles, report, _ = read_mdt_archive(manifest, original)
    state = read_record(output / "review.json")
    if (state["notice"] != NOTICE or state["original_report_sha256"] != sha256(report)
            or state["snapshot_sha256"] != system["snapshot_sha256"]):
        raise ValueError("审核索引与原稿不一致")
    original_link = state.get("original_link", os.path.relpath(original, output))
    fixed_link = output / "original"
    current = ("original_link" in state or "revision_requested" in state
               or "review_index_sha256" in state or fixed_link.is_symlink())
    if current and (state.get("original_link") != "original" or not fixed_link.is_symlink()
                    or fixed_link.resolve() != original.resolve()):
        raise ValueError("审核索引或原稿链接不一致")
    stages = {"chair": "revision", "report.md": "revised_report_sha256",
              "reaudit": "reaudit", "reaudit.json": "reaudit", "reaudit_error.txt": "reaudit",
              "chair_error.txt": "revision"}
    for role in SPECIALTIES:
        if role not in state.get("verification", {}) and any(
                (output / name).exists() for name in (role, f"{role}_error.txt")):
            raise ValueError("专科补查材料缺少索引回执")
    if any((output / name).exists() and field not in state for name, field in stages.items()):
        raise ValueError("修订或复审材料缺少索引回执")
    sources, originals = review_sources(manifest, original, system, roles)
    specialists = {role: roles[role] for role in SPECIALTIES}
    opinions = specialist_opinions(specialists)

    def audit(name, draft, verification=()):
        receipt = state[name]
        target = sha256(draft)
        reviewed = target if receipt["replay_verified"] and receipt["delivery"] != "missing" else None
        legacy_missing = (not current and "target_report_sha256" not in receipt
                          and receipt["delivery"] == "missing"
                          and receipt.get("reviewed_report_sha256") == target)
        if (read_record(output / f"{name}.json") != receipt or not legacy_missing and
                (receipt.get("target_report_sha256") != target
                 or receipt.get("reviewed_report_sha256") != reviewed)):
            raise ValueError("独立审核回执与确切报告不一致")
        return replay_session(manifest, system, output / name, "auditor", receipt, opinions=originals,
                              context=audit_context(draft, sources, verification, state.get("focus")),
                              sections=AUDIT_SECTIONS,
                              evidence_tools=READ_TOOLS if legacy_missing else EVIDENCE_TOOLS)

    audit_result = audit("audit", report)
    revision = re_result = None
    if "revision" in state:
        findings = audit_result["sections"]["findings"]
        checked = {}
        for role, receipt in state["verification"].items():
            checked[role] = replay_session(manifest, system, output / role, role, receipt, opinions=opinions,
                                           context=verification_context(report, findings, sources),
                                           sections=SECTIONS[role])
        verification = specialist_opinions(checked)
        revision = replay_session(manifest, system, output / "chair", "chair", state["revision"], opinions=opinions,
                                  context=revision_context(report, findings, sources, verification),
                                  sections=SECTIONS["chair"])
        if revision["sections"]:
            expected = revised_report(system, specialists, revision, original_link).encode("utf-8")
            draft = (output / "report.md").read_bytes()
            if (state["revised_report_sha256"] != sha256(draft)
                    or draft != expected):
                raise ValueError("修订稿与主席交付正文不一致")
            re_result = audit("reaudit", draft, verification)
        elif "reaudit" in state or "revised_report_sha256" in state:
            raise ValueError("缺少对应的主席修订正文")
    elif "reaudit" in state or "revised_report_sha256" in state or "verification" in state:
        raise ValueError("缺少对应的主席修订回执")
    index = (output / "review.md").read_bytes()
    if "review_index_sha256" in state and sha256(index) != state["review_index_sha256"]:
        raise ValueError("审核索引与已保存摘要不一致")
    # Older exports did not record whether a revision was requested when no revision ran.
    requested = state.get("revision_requested", revision is not None or
                          "- 原稿审核尚无正常完成的发现正文，现有记录可查。".encode("utf-8") in index)
    index_state = {**state, "original_link": original_link, "revision_requested": requested}
    if (type(requested) is not bool or revision is not None and not requested
            or index != review_index(index_state, audit_result, revision, re_result).encode("utf-8")):
        raise ValueError("审核索引与已校验的阶段回执不一致")
    return {
        name: {key: state[name][key] for key in ("delivery", "replay_verified")}
        for name in ("audit", "revision", "reaudit") if name in state
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    add_run_arguments(parser)
    parser.add_argument("original", type=Path, help="原会诊的本地目录")
    parser.set_defaults(timeout=600, evidence="catalog")
    parser.add_argument("--replay", type=Path, help="审核与修订记录的本地目录")
    parser.add_argument("--revision-model", help="启用一轮临床修订和同稿重审")
    parser.add_argument("--verify-role", action="append", choices=SPECIALTIES, default=[])
    parser.add_argument("--focus", help="本轮重点核查的临床问题")
    args = parser.parse_args()
    if args.replay:
        if args.out or args.send_to_boyue or args.revision_model or args.verify_role or args.focus:
            parser.error("--replay 使用已保存的本地审核目录")
        try:
            print(wire_json(replay_review(args.manifest, args.original, args.replay)))
        except (OSError, ValueError, KeyError, TypeError):
            parser.exit(2, "审核回放失败，请核对授权快照、原稿和审核目录。\n")
        return 0
    inference = live_inference(parser, args)
    reviser = replace(inference, model=args.revision_model) if args.revision_model else None
    tls = ssl.create_default_context()
    tls.maximum_version = ssl.TLSVersion.TLSv1_2
    try:
        with httpx.Client(timeout=httpx.Timeout(args.timeout, connect=18), verify=tls, trust_env=False) as client:
            state = run_review(args.manifest, args.original, args.out, provider=Boyue(client), auditor=inference,
                               reviser=reviser, verify_roles=args.verify_role, focus=args.focus)
    except (OSError, ValueError, KeyError, TypeError):
        parser.exit(2, "无法运行研究审核，请核对授权快照、原稿、本地输出和 Boyue 配置。\n")
    print(wire_json({name: state[name] for name in ("audit", "revision", "reaudit") if name in state}))
    return int(any(state.get(name, {}).get("delivery") != "complete"
                   for name in (("audit", "revision", "reaudit") if reviser else ("audit",))))


if __name__ == "__main__":
    raise SystemExit(main())
