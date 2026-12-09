"""Run the four atomic and two paired structural probes on frozen B.1 inputs."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import ssl

import httpx

from mdt_clean_core import Environment
from mdt_clean_core.imaging_provider import Boyue, wire_json
from mdt_clean_core.mdt import replay_role
from mdt_clean_core.runner import chat_body, private_file, run_session
from mdt_clean_core.sources import sha256
from mdt_clean_core.specialist import (
    HEADINGS_PHRASE, Inference, READ_TOOLS, SECTIONS, SOURCE_GUIDANCE, delivery, run_specialist,
)

ATOMIC = {
    "development-primary_oncology": (
        "STARWEB 对既往用药、照射及排除人群的条款分别如何影响这位患者的获益判断？"
        "结合现在的记录，哪些发现直接影响经口用药执行？"
    ),
    "holdout-neurosurgery": (
        "病历直接记录了哪些神经表现和检查？这些记录对当前占位风险与神外评估时效分别能支持怎样的判断？"
    ),
    "holdout-radiation": (
        "对照 ASTRO 原句，解释本例哪里满足、哪里不满足、哪里尚无法判断是否满足多学科讨论条件。"
        "若另有独立的转诊或评估依据，请按来源说明。"
    ),
    "holdout-oncology_pharmacy": (
        "上游给开颅或活检提出了哪些定量条件？逐项核对 P/E，并说明它们对这项操作与其他操作各有什么效力。"
    ),
}

ATOMIC_SECTIONS = {"judgment": "判断与依据"}

STRUCTURE = {
    "primary_oncology": (
        "在「治疗候选路径」中，为每种药物、途径及继续、重启或新启分别写一个完整临床条目。"
        "在同一条目权衡治疗目的、获益及研究人群适用性、患者当前暴露与毒性、实际执行限制和待核结果如何改变选择。"
        "「实施条件与协作」只交接跨路径的协作与责任人；「关键不确定性」只交接尚未在路径条目解决的病例级问题。"
    ),
    "oncology_pharmacy": (
        "在「方案安全与给药条件」中，以确切药物与给药动作组织完整药学条目，将医嘱、暴露、安全信号、"
        "规则、证据适用性及核对责任留在同一条目。各候选操作在「操作风险与协作」独立成条，"
        "明确哪项暴露、原文规则或待核结果改变该操作或用药的时序。"
    ),
}


class FrozenProbe:
    def __init__(self, provider, expected_user):
        self.provider = provider
        self.expected_user = expected_user

    def complete(self, body, record, *, turn):
        if body["messages"][1]["content"] != self.expected_user:
            raise ValueError("Probe input differs from the frozen comparison")
        return self.provider.complete(body, record, turn=turn)


def prepare(b1, archive, case_id):
    source = b1 / "mdt_clean_core_track_b1_roles_22" / case_id
    comparison = json.loads((source / "comparison.json").read_text("utf-8"))
    user = (source / "frozen_user.json").read_text("utf-8").removesuffix("\n")
    if comparison["id"] != case_id or comparison["role"] != case_id.split("-", 1)[1]:
        raise ValueError("Probe case or role differs from its registered comparison")
    settings = Inference(**comparison["inference"])
    system = (source / "candidate_system.md").read_text("utf-8").removesuffix("\n")
    body = chat_body(settings.model, [{"role": "system", "content": system}, {"role": "user", "content": user}],
                     thinking=settings.thinking, max_tokens=settings.max_tokens)
    body.update(tools=READ_TOOLS, tool_choice="auto")
    if sha256(wire_json(body).encode("utf-8")) != comparison["first_request_sha256"]["candidate"]:
        raise ValueError("Probe comparison fingerprint differs")
    manifest = archive / f'enriched-{comparison["case"]}' / "manifest.json"
    return manifest, user, comparison


def run(out, b1, archive, model, mode, provider, case_id):
    manifest, frozen_user, comparison = prepare(b1, archive, case_id)
    role = comparison["role"]
    env = Environment(manifest)
    settings = replace(Inference(**comparison["inference"]), model=model)
    titles = comparison["evidence_titles"]
    frozen = json.loads(frozen_user)
    clinical_context = {"question": ATOMIC[case_id]} if mode == "atomic" else None
    expected_user = wire_json({**frozen, "clinical_context": clinical_context}) if clinical_context else frozen_user
    provider = FrozenProbe(provider, expected_user)
    opinions = frozen["specialist_opinions"]
    target = out / f"{mode}-{case_id}"
    if mode == "sectioned":
        result = run_specialist(env, target, role, provider=provider, inference=settings,
                                opinions=opinions, evidence_titles=titles)
    else:
        if mode == "atomic":
            prompt = (
                "你是脑转移 MDT 的专科医师。本轮只回答 clinical_context 中的具体问题。"
                "按原文说明判断及理由，并指出哪项现有资料会改变判断。\n\n" + SOURCE_GUIDANCE
            )
            sections = ATOMIC_SECTIONS
        else:
            # Keep the role and clinical method while replacing directions to repeat each action across sections.
            original = Path("mdt_clean_core", f"{role}_prompt.md").read_text("utf-8")
            content = original.splitlines()
            sections = SECTIONS[role]
            repeated = (
                ("- **治疗候选路径**", "- **实施条件与协作**", "- **关键不确定性**",
                 "药物安全交接以") if role == "primary_oncology" else
                ("给药安全段", "操作段保留")
            )
            prompt = "\n".join(line for line in content if not line.startswith(repeated))
            prompt += "\n\n" + STRUCTURE[role] + "\n\n" + SOURCE_GUIDANCE
        result = run_session(
            env, target, group="C", prompt=prompt, sections=sections, headings_phrase=HEADINGS_PHRASE,
            provider=provider, model=model, thinking=settings.thinking, max_tokens=settings.max_tokens,
            max_turns=settings.max_turns, archived_snapshot=False, evidence_tools=READ_TOOLS,
            opinions=opinions, evidence_titles=titles, annotated_citations=True,
            clinical_context=clinical_context,
        )
    return {"case": case_id, "mode": mode, "model": model, "status": result["status"],
            "delivery": delivery(result), "source_check_passed": result["source_check_passed"]}


def verify(out, b1, archive, mode, case_id):
    manifest, frozen_user, comparison = prepare(b1, archive, case_id)
    directory = out / f"{mode}-{case_id}"
    result = json.loads((directory / "result.json").read_text("utf-8"))
    if result.get("preloaded_evidence_titles") != comparison["evidence_titles"]:
        raise ValueError("Probe evidence differs from the frozen comparison")
    frozen = json.loads(frozen_user)
    replay_role(
        manifest, directory, comparison["role"], result, frozen["specialist_opinions"],
        sections=ATOMIC_SECTIONS if mode == "atomic" else None,
        clinical_context={"question": ATOMIC[case_id]} if mode == "atomic" else None,
    )
    return {"case": case_id, "mode": mode, "model": result["model"], "status": result["status"],
            "delivery": delivery(result), "source_check_passed": result["source_check_passed"],
            "replay_verified": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("b1", type=Path)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--model", default="kimi-k3.1-pro")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--send-to-boyue", action="store_true")
    action.add_argument("--verify", action="store_true", help="replay the saved probes without a network request")
    jobs = [("atomic", key) for key in ATOMIC]
    jobs += [(mode, key) for key in ("development-primary_oncology", "holdout-oncology_pharmacy")
             for mode in ("sectioned", "object")]
    parser.add_argument("--job", action="append", choices=[f"{mode}:{case}" for mode, case in jobs])
    args = parser.parse_args()
    if args.job:
        jobs = [(mode, case) for mode, case in jobs if f"{mode}:{case}" in args.job]
    if args.verify:
        for mode, case in jobs:
            print(wire_json(verify(args.output, args.b1, args.archive, mode, case)), flush=True)
        return
    args.output.mkdir(mode=0o700)
    tls = ssl.create_default_context()
    tls.maximum_version = ssl.TLSVersion.TLSv1_2
    with (httpx.Client(timeout=httpx.Timeout(600, connect=18), trust_env=False, verify=tls) as client,
          ThreadPoolExecutor(max_workers=2) as pool,
          private_file(args.output / "results.jsonl") as results):
        provider = Boyue(client)
        def execute(job):
            mode, case_id = job
            try:
                return run(args.output, args.b1, args.archive, args.model, mode, provider, case_id)
            except Exception as exc:
                return {"case": case_id, "mode": mode, "model": args.model,
                        "status": "runtime_error", "error": type(exc).__name__}

        for result in pool.map(execute, jobs):
            results.write(wire_json(result) + "\n")
            print(wire_json(result), flush=True)


if __name__ == "__main__":
    main()
