"""Replay authorized synthetic Track B first inputs with two system prompts."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from dataclasses import asdict
import json
from pathlib import Path
import ssl
import subprocess
from tempfile import TemporaryDirectory

import httpx

from mdt_clean_core import Environment
from mdt_clean_core.imaging_provider import Boyue, wire_json
from mdt_clean_core.replay import RecordedProvider
from mdt_clean_core.runner import chat_body, messages_for, private_file, specialist_view
from mdt_clean_core.sources import sha256
from mdt_clean_core.specialist import (
    HEADINGS_PHRASE, Inference, READ_TOOLS, SECTIONS, SOURCE_GUIDANCE, delivery, run_specialist,
)


ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[2]
SUITE = json.loads((ROOT / "cases.json").read_text(encoding="utf-8"))
CONFIG = Inference(evidence="catalog")
RUNS = {"development": "mdt-development-2", "holdout": "mdt-holdout-1"}


def write_text(path, value):
    with private_file(path) as file:
        file.write(value)


def historical_request(archive, case):
    role = case["role"]
    previous = archive / RUNS[case["case"]] / role
    with (previous / "trace.jsonl").open(encoding="utf-8") as trace:
        for line in trace:
            event = json.loads(line)
            if event["event"] == "request":
                if sha256(event["body"].encode("utf-8")) != case["frozen_request_sha256"]:
                    raise ValueError(f'{case["id"]}: historical request fingerprint mismatch')
                return json.loads(event["body"]), previous
    raise ValueError(f'{case["id"]}: historical request missing')


def prepare(archive, case, output):
    role = case["role"]
    historical, previous = historical_request(archive, case)
    source_prompt = f"mdt_clean_core/{role}_prompt.md"
    baseline = subprocess.check_output(
        ["git", "show", f'{SUITE["baseline"]}:{source_prompt}'], cwd=REPO, text=True,
    )
    candidate = (REPO / source_prompt).read_text(encoding="utf-8")
    user_message = historical["messages"][1]["content"]
    opinions = json.loads(user_message)["specialist_opinions"]
    result = json.loads((previous / "result.json").read_text(encoding="utf-8"))
    titles = result["preloaded_evidence_titles"]
    manifest = archive / f'enriched-{case["case"]}' / "manifest.json"
    view, _ = specialist_view(Environment(manifest), False, evidence_titles=titles)
    view["specialist_opinions"] = opinions
    prompts = {"baseline": baseline, "candidate": candidate}
    expected = {}
    for arm, prompt in prompts.items():
        messages = messages_for(
            view, prompt.rstrip() + "\n\n" + SOURCE_GUIDANCE, False, SECTIONS[role],
            headings_phrase=HEADINGS_PHRASE,
        )
        expected[arm] = chat_body(CONFIG.model, messages, thinking=CONFIG.thinking, max_tokens=CONFIG.max_tokens)
        expected[arm].update(tools=READ_TOOLS, tool_choice="auto")
    if expected["baseline"] != historical or expected["baseline"] == expected["candidate"]:
        raise ValueError(f'{case["id"]}: request or system prompt differs from the registered comparison')
    comparison = deepcopy(expected["candidate"])
    comparison["messages"][0] = historical["messages"][0]
    if comparison != historical:
        raise ValueError(f'{case["id"]}: non-system input differs')

    output.mkdir(mode=0o700)
    write_text(output / "frozen_user.json", user_message + "\n")
    for arm, request in expected.items():
        write_text(output / f"{arm}_system.md", request["messages"][0]["content"] + "\n")
    write_text(output / "comparison.json", wire_json({
        **case, "notice": SUITE["notice"], "inference": asdict(CONFIG), "historical_role": str(previous),
        "evidence_titles": titles, "first_request_sha256": {
            arm: sha256(wire_json(request).encode("utf-8")) for arm, request in expected.items()
        },
    }) + "\n")
    return manifest, opinions, titles, prompts, expected


class FrozenFirstRequest:
    """Check the ordinary runner's first outbound body before sending."""

    def __init__(self, provider, expected):
        self.provider = provider
        self.expected = expected
        self.seen = False

    def complete(self, body, record, *, turn):
        if turn == 1:
            if self.seen or body != self.expected:
                raise ValueError("First outbound request differs from the saved comparison")
            self.seen = True
        return self.provider.complete(body, record, turn=turn)


def run_arm(provider, case, output, parameters, arm):
    manifest, opinions, titles, prompts, expected = parameters
    role = case["role"]
    result = run_specialist(
        Environment(manifest), output / arm, role,
        provider=FrozenFirstRequest(provider, expected[arm]), inference=CONFIG,
        opinions=opinions, prompt=prompts[arm], evidence_titles=titles,
    )
    return {
        "id": case["id"], "arm": arm, "status": result["status"],
        "delivery": delivery(result), "source_check_passed": result["source_check_passed"],
    }


def read_trace(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def without_timestamps(events):
    return [{key: value for key, value in event.items() if key != "at"} for event in events]


def verify_arm(archive, case, output, arm, *, require_current_prompt=False):
    """Check the historical comparison and independently rebuild the trial's artifacts."""
    role = case["role"]
    directory = output / arm
    trace = directory / "trace.jsonl"
    row = {"id": case["id"], "arm": arm}
    if not (directory / "result.json").is_file():
        return {**row, "status": "pending_or_missing_result"}

    historical, previous = historical_request(archive, case)
    user_message = historical["messages"][1]["content"]
    if (output / "frozen_user.json").read_text(encoding="utf-8") != user_message + "\n":
        raise ValueError(f'{case["id"]}: frozen user snapshot mismatch')
    comparison = json.loads((output / "comparison.json").read_text(encoding="utf-8"))
    titles = json.loads((previous / "result.json").read_text(encoding="utf-8"))["preloaded_evidence_titles"]
    saved_inference = Inference(**comparison["inference"])
    # The first batch saved the default "full"; explicit titles select catalog in both runs.
    if not isinstance(titles, list) or {**asdict(saved_inference), "evidence": "catalog"} != asdict(CONFIG):
        raise ValueError(f'{case["id"]}: effective inference mismatch')
    for key, value in {"id": case["id"], "role": role, "case": case["case"], "evidence_titles": titles}.items():
        if comparison[key] != value:
            raise ValueError(f'{case["id"]}: frozen comparison mismatch for {key}')

    expected = deepcopy(historical)
    system = (output / f"{arm}_system.md").read_text(encoding="utf-8").removesuffix("\n")
    expected["messages"][0]["content"] = system
    expected_hash = sha256(wire_json(expected).encode("utf-8"))
    if (expected_hash != comparison["first_request_sha256"][arm]
            or (arm == "baseline" and expected != historical)
            or (arm == "candidate" and expected == historical)):
        raise ValueError(f'{case["id"]}/{arm}: first request mismatch')

    prefix = "PROMPT"
    suffix = messages_for({}, prefix + "\n\n" + SOURCE_GUIDANCE, False, SECTIONS[role],
                          headings_phrase=HEADINGS_PHRASE)[0]["content"].removeprefix(prefix)
    if not system.endswith(suffix):
        raise ValueError(f'{case["id"]}/{arm}: system guidance mismatch')
    prompt = system.removesuffix(suffix)
    if require_current_prompt and arm == "candidate":
        current = (REPO / f"mdt_clean_core/{role}_prompt.md").read_text(encoding="utf-8")
        if prompt != current.rstrip():
            raise ValueError(f'{case["id"]}: recorded candidate differs from the current Prompt')

    events = read_trace(trace)
    requests = [event for event in events if event["event"] == "request"]
    if not requests or requests[0]["body"] != wire_json(expected):
        raise ValueError(f'{case["id"]}/{arm}: first recorded outbound body differs from frozen request')
    provider = RecordedProvider(events)
    manifest = archive / f'enriched-{case["case"]}' / "manifest.json"
    user = json.loads(user_message)
    result = json.loads((directory / "result.json").read_text(encoding="utf-8"))
    with TemporaryDirectory(prefix="replay-", dir=output) as temporary:
        replay = Path(temporary) / arm
        rebuilt = run_specialist(
            Environment(manifest), replay, role, provider=provider, inference=CONFIG,
            opinions=user["specialist_opinions"], prompt=prompt, evidence_titles=titles,
        )
        provider.check_exhausted()
        if without_timestamps(read_trace(replay / "trace.jsonl")) != without_timestamps(events):
            raise ValueError(f'{case["id"]}/{arm}: replayed trace differs')
        for name in ("analysis.md", "environment.json"):
            saved = directory / name
            generated = replay / name
            if saved.exists() != generated.exists() or (saved.exists() and saved.read_bytes() != generated.read_bytes()):
                raise ValueError(f'{case["id"]}/{arm}: replayed {name} differs')
        transient = {"elapsed_s"}
        if "max_turns" not in result:
            transient.add("max_turns")
        if {key: value for key, value in result.items() if key not in transient} != {
                key: value for key, value in rebuilt.items() if key not in transient}:
            raise ValueError(f'{case["id"]}/{arm}: replayed result differs')

    responses = [event for event in events if event["event"] == "response"]
    available = rebuilt["visible_sources"]
    citations = rebuilt["citations"]
    return {
        **row, "status": rebuilt["status"], "delivery": delivery(rebuilt), "replay_verified": True,
        "first_request_sha256": expected_hash, "system_sha256": sha256(system.encode("utf-8")),
        "source_check_passed": rebuilt["source_check_passed"],
        "delivered_evidence_count": sum(source.startswith("E") for source in available),
        "bound_citation_count": sum(citation["status"] == "bound" for citation in citations),
        "unavailable_citation_count": sum(citation["status"] == "unavailable" for citation in citations),
        "provider_models": sorted({response["model"] for response in responses if response.get("model")}),
        "response_http_statuses": [response.get("http_status") for response in responses],
        "elapsed_s": round(result["elapsed_s"], 2),
        "metrics": rebuilt["metrics"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("out", type=Path, help="new directory within the private trace tree")
    parser.add_argument("cases", nargs="+", choices=[case["id"] for case in SUITE["cases"]])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--send-to-boyue", action="store_true")
    mode.add_argument("--verify", action="store_true", help="read existing private output and print replay receipts")
    parser.add_argument("--require-current-prompt", action="store_true",
                        help="during verification, require the saved candidate to match the checkout")
    args = parser.parse_args()
    if args.require_current_prompt and not args.verify:
        parser.error("--require-current-prompt requires --verify")
    if not args.out.resolve().is_relative_to(REPO / "workspace/traces"):
        parser.error("out must be within workspace/traces")
    selected = set(args.cases)
    if args.verify:
        for case in SUITE["cases"]:
            if case["id"] in selected:
                for arm in ("baseline", "candidate"):
                    print(wire_json(verify_arm(
                        args.archive.resolve(), case, args.out / case["id"], arm,
                        require_current_prompt=args.require_current_prompt,
                    )))
        return
    args.out.mkdir(mode=0o700)
    jobs = []
    for case in SUITE["cases"]:
        if case["id"] not in selected:
            continue
        output = args.out / case["id"]
        parameters = prepare(args.archive.resolve(), case, output)
        jobs.extend((case, output, parameters, arm) for arm in ("baseline", "candidate"))
    if not args.send_to_boyue:
        return
    tls = ssl.create_default_context()
    tls.maximum_version = ssl.TLSVersion.TLSv1_2
    with (
        httpx.Client(timeout=httpx.Timeout(420, connect=18), trust_env=False, verify=tls) as client,
        ThreadPoolExecutor(max_workers=3) as pool,
        private_file(args.out / "results.jsonl") as receipt,
    ):
        provider = Boyue(client)
        pending = {pool.submit(run_arm, provider, *job): (job[0]["id"], job[-1]) for job in jobs}
        for future in as_completed(pending):
            ident, arm = pending[future]
            try:
                row = future.result()
            except Exception as exc:
                row = {"id": ident, "arm": arm, "status": "runtime_error", "error": type(exc).__name__}
            receipt.write(wire_json(row) + "\n")
            receipt.flush()
            print(wire_json(row), flush=True)


if __name__ == "__main__":
    main()
