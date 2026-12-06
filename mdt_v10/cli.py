from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

from .models import RunConfig
from .pipeline import run_mdt


ROOT = Path(__file__).resolve().parent.parent


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="V10 minimal MDT: Boyue + local guidelines")
    parser.add_argument("-f", "--file", required=True, type=Path, help="UTF-8 authorized case input")
    parser.add_argument("--out", required=True, type=Path, help="private new-run output root")
    parser.add_argument("--test-mode", action="store_true", help="explicit synthetic fake providers; engineering tests only")
    parser.add_argument("--model", default="deepseek-v4-pro-0813")
    parser.add_argument("--reasoning-effort", choices=["low", "high", "max"], help="explicit provider thinking effort; omitted preserves provider default")
    parser.add_argument("--api-base", default=os.environ.get("BOYU_API_BASE"))
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--request-timeout", type=float, default=150)
    parser.add_argument("--wall-time", type=float, default=600)
    parser.add_argument("--max-output-tokens", type=int, default=16000)
    parser.add_argument("--guideline-manifest", type=Path, default=ROOT / "mdt_v10/guidelines.json")
    parser.add_argument("--external-tools", nargs="*", choices=["pubmed", "label", "oncokb"], default=[])
    parser.add_argument("--clinical-as-of", help="patient decision date, YYYY-MM-DD")
    parser.add_argument("--knowledge-cutoff", help="knowledge retrieval upper date, YYYY-MM-DD")
    parser.add_argument("--no-revision", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        case_input = args.file.read_text(encoding="utf-8")
        config = RunConfig(
            provider="fake" if args.test_mode else "boyue",
            model_name="m0-fake-model" if args.test_mode else args.model,
            reasoning_effort=args.reasoning_effort,
            api_base=None if args.test_mode else args.api_base,
            temperature=args.temperature, request_timeout_seconds=args.request_timeout,
            wall_time_seconds=args.wall_time, max_output_tokens=args.max_output_tokens,
            guideline_manifest=str(args.guideline_manifest), external_tools=args.external_tools,
            allow_revision=not args.no_revision,
        )
        if args.test_mode:
            from .fakes import FakeEvidenceProvider, FakeLLMProvider
            llm_provider, evidence_provider = FakeLLMProvider(), FakeEvidenceProvider()
            print("SYNTHETIC TEST MODE: fake providers, no clinical validation", flush=True)
        else:
            from .boyue import BoyueProvider
            from .retrieval import LiveEvidenceProvider
            llm_provider = BoyueProvider(config)
            evidence_provider = LiveEvidenceProvider(args.guideline_manifest, external_tools=args.external_tools)
        result = run_mdt(
            case_input, config, output_root=args.out,
            llm_provider=llm_provider, evidence_provider=evidence_provider,
            clinical_as_of=args.clinical_as_of, knowledge_cutoff=args.knowledge_cutoff,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"无法启动运行：{exc}")
        return 1
    print(f"run_dir: {result.run_dir}")
    print(f"execution_status: {result.metadata.execution_status}")
    print(f"review_status: {result.metadata.review_status}")
    print(f"decision_report_available: {result.metadata.decision_report_available}")
    print("clinical_approval: false")
    print(f"draft_evaluable: {result.metadata.draft_evaluable}; draft_review_available: {result.metadata.draft_review_available}")
    print(f"model_requests: {len(result.metadata.model_calls)}; tool_calls: {result.metadata.tool_calls}")
    if result.report is not None:
        print(f"report: {result.run_dir / 'report.md'}")
    if result.metadata.draft_review_available:
        print(f"research draft: {result.run_dir / 'draft_review.html'}")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
