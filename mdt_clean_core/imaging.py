"""Run one independent Imaging consultation against an R0 snapshot."""

from __future__ import annotations

import argparse
from pathlib import Path

import httpx

from . import runner
from .imaging_provider import Boyue, wire_json
# Kept available for the existing R1a local measurement and replay scripts.
from .runner import chat_body, citation_checks, input_view, private_file, visible_sources


PROMPT = Path(__file__).with_name("imaging_prompt.md")
DEFAULT_MODEL = "deepseek-v4.1-flash"
MAX_TURNS = 8
SECTIONS = {
    "observation": "影像观察",
    "interpretation": "影像解释",
    "clinical_implication": "临床影响",
    "uncertainty": "关键不确定性",
}


def messages_for(view, prompt, structured):
    return runner.messages_for(view, prompt, structured, SECTIONS, headings_phrase="四个 Markdown 标题")


def run_imaging(manifest, output: Path, *, group: str, prompt: str, model: str, provider, archived_snapshot=False):
    if group not in tuple("ABCD"):
        raise ValueError("影像实验组须为 A、B、C 或 D")
    return runner.run_consultation(
        manifest, output, group=group, prompt=prompt, sections=SECTIONS, headings_phrase="四个 Markdown 标题",
        model=model, thinking="disabled", max_tokens=4096, max_turns=MAX_TURNS, provider=provider,
        archived_snapshot=archived_snapshot,
    )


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
