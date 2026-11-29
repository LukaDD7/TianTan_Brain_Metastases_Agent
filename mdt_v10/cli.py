from __future__ import annotations

import argparse
from pathlib import Path

from .fakes import FakeEvidenceProvider, FakeLLMProvider
from .models import RunConfig
from .pipeline import run_mdt


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="V10 minimal MDT M0 runner (synthetic fake provider only)"
    )
    parser.add_argument("-f", "--file", required=True, type=Path, help="UTF-8 case input")
    parser.add_argument("--out", required=True, type=Path, help="new-run output root")
    parser.add_argument("--model", default="m0-fake-model")
    parser.add_argument("--no-revision", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        case_input = args.file.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(f"无法读取输入：{exc}")
        return 1
    config = RunConfig(model_name=args.model, allow_revision=not args.no_revision)
    result = run_mdt(
        case_input,
        config,
        output_root=args.out,
        llm_provider=FakeLLMProvider(),
        evidence_provider=FakeEvidenceProvider(),
    )
    print(f"run_dir: {result.run_dir}")
    print(f"execution_status: {result.metadata.execution_status}")
    print(f"review_status: {result.metadata.review_status}")
    print(f"decision_report_available: {result.metadata.decision_report_available}")
    print("clinical_approval: false")
    if result.report is not None:
        print(f"report: {result.run_dir / 'report.md'}")
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
