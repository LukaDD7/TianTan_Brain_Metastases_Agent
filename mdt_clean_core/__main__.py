"""Run, inspect and replay R0 without an LLM or the previous MDT runtime."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .environment import Environment, TOOLS
from .sources import read_json


def write_private(path, value):
    path = Path(path)
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--call", action="append", nargs=2, metavar=("TOOL", "QUERY_OR_SOURCE"), default=[])
    parser.add_argument("--replay", type=Path)
    parser.add_argument("--output", type=Path, help="new private JSON receipt")
    args = parser.parse_args()
    if args.replay and args.call:
        parser.error("--replay and --call are mutually exclusive")
    try:
        env = Environment(args.manifest)
        if args.replay:
            receipt = env.replay(read_json(args.replay.read_bytes()))
        else:
            env.model_input()
            for name, value in args.call:
                if name not in TOOLS:
                    parser.error("unknown tool")
                env.call_tool(name, {TOOLS[name][0]: value})
            receipt = env.receipt()
        if args.output:
            write_private(args.output, receipt)
        summary = {
            "replay_verified": bool(args.replay),
            "patient_parts": sum(source["type"] == "patient" for source in receipt["sources"]),
            "evidence_parts": sum(source["type"] != "patient" for source in receipt["sources"]),
            "held_sources": len(receipt["held_sources"]),
            "calls": len(receipt["calls"]),
            "tool_errors": sum("error" in call["result"] for call in receipt["calls"]),
        }
        print(json.dumps(summary, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"R0: {error}\n")


if __name__ == "__main__":
    main()
