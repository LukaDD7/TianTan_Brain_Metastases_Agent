"""Run one independent Primary Oncology consultation against an R0 snapshot."""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import httpx

from .imaging_provider import Boyue, wire_json
from .runner import EVIDENCE_TOOLS, run_consultation


PROMPT = Path(__file__).with_name("primary_oncology_prompt.md")
DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_MAX_TOKENS = 6144
DEFAULT_MAX_TURNS = 10
READ_TOOLS = [tool for tool in EVIDENCE_TOOLS if tool["function"]["name"] == "read_evidence"]
SECTIONS = {
    "treatment_exposure": "治疗史与实际暴露",
    "disease_response": "疾病状态与疗效",
    "therapeutic_options": "治疗候选路径",
    "clinical_conditions": "实施条件与协作",
    "uncertainty": "关键不确定性",
}


def run_primary_oncology(manifest, output: Path, *, group: str, prompt: str, provider,
                         model=DEFAULT_MODEL, thinking="disabled", max_tokens=DEFAULT_MAX_TOKENS,
                         max_turns=DEFAULT_MAX_TURNS, archived_snapshot=False, allow_evidence_search=False):
    if group not in tuple("ABCD"):
        raise ValueError("内科实验组须为 A、B、C 或 D")
    if type(allow_evidence_search) is not bool:
        raise ValueError("证据检索选项须显式使用布尔值")
    if (thinking not in ("enabled", "disabled")
            or type(max_tokens) is not int or max_tokens < 1
            or type(max_turns) is not int or max_turns < 1):
        raise ValueError("请核对推理配置、输出上限和请求轮次")
    return run_consultation(
        manifest, output, group=group, prompt=prompt, sections=SECTIONS, headings_phrase="五个 Markdown 标题",
        model=model, thinking=thinking, max_tokens=max_tokens, max_turns=max_turns, provider=provider,
        archived_snapshot=archived_snapshot, evidence_tools=EVIDENCE_TOOLS if allow_evidence_search else READ_TOOLS,
    )


def main():
    parser = argparse.ArgumentParser(description="在许可快照内运行一次原发肿瘤内科研究分析")
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--out", required=True, type=Path, help="授权本地目录下的新目录")
    parser.add_argument("--group", choices=tuple("ABCD"), default="D")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--thinking", choices=("enabled", "disabled"), default="disabled")
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--max-turns", type=int, default=DEFAULT_MAX_TURNS)
    parser.add_argument("--timeout", type=float, default=150, help="单次网络等待秒数")
    parser.add_argument("--prompt", type=Path, default=PROMPT)
    parser.add_argument("--allow-evidence-search", action="store_true", help="复验同时开放关键词检索的组别")
    parser.add_argument("--send-to-boyue", action="store_true", required=True,
                        help="确认当前清单范围获准发给项目 Boyue 端点")
    parser.add_argument("--archived-snapshot", action="store_true", help="使用获准的历史原样快照，保留未知时点")
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--timeout 须为有限正数")
    try:
        with httpx.Client(timeout=args.timeout, follow_redirects=False, trust_env=False) as client:
            result = run_primary_oncology(
                args.manifest, args.out, group=args.group, prompt=args.prompt.read_text("utf-8"),
                model=args.model, thinking=args.thinking, max_tokens=args.max_tokens, max_turns=args.max_turns,
                provider=Boyue(client), archived_snapshot=args.archived_snapshot,
                allow_evidence_search=args.allow_evidence_search,
            )
    except (OSError, ValueError, UnicodeError):
        parser.exit(2, "无法启动内科会诊。请核对本地清单、输出目录、推理参数和 Boyue 配置。\n")
    print(wire_json({"status": result["status"], "has_five_sections": result["sections"] is not None,
                     "source_check_passed": result["source_check_passed"],
                     "elapsed_s": round(result["elapsed_s"], 2)}))
    return int(result["status"] != "returned" or result["sections"] is None or not result["source_check_passed"])


if __name__ == "__main__":
    raise SystemExit(main())
