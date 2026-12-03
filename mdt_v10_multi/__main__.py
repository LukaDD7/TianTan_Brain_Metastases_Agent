from __future__ import annotations

import argparse
import logging
from pathlib import Path

from mdt_v10.llm import BudgetExhausted

from .budget import MultiConfig
from .models import ClinicalRoles
from .pipeline import run_mdt

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None):
    parser = argparse.ArgumentParser(description='TianTan V10.1 多专科 MDT 研究运行')
    parser.add_argument('-f', '--file', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--model', default='deepseek-v4.1-flash')
    parser.add_argument('--reasoning-effort', choices=('low', 'high', 'max'), default='low')
    parser.add_argument('--budget-mode', choices=('observe', 'bounded', 'governed'), default='observe')
    parser.add_argument('--max-output-tokens', type=int)
    parser.add_argument('--max-total-output-tokens', type=int)
    parser.add_argument('--max-input-tokens', type=int)
    parser.add_argument('--max-total-tokens', type=int)
    parser.add_argument('--max-model-requests', type=int)
    parser.add_argument('--max-physical-requests', type=int)
    parser.add_argument('--max-recovery-requests', type=int)
    parser.add_argument('--max-transport-retries', type=int)
    parser.add_argument('--wall-time-seconds', type=float)
    parser.add_argument('--context-window-tokens', type=int)
    parser.add_argument('--request-timeout-seconds', type=float)
    parser.add_argument('--clinical-as-of')
    parser.add_argument('--knowledge-cutoff')
    parser.add_argument('--guideline-manifest', type=Path, default=ROOT / 'mdt_v10/guidelines.json')
    parser.add_argument('--external-tools', nargs='*', choices=('pubmed', 'label', 'oncokb'), default=[])
    parser.add_argument('--no-revision', action='store_true')
    parser.add_argument('--authorize-not-applicable', nargs='*', choices=ClinicalRoles, default=[],
                        help='显式授权本次运行中可判为不适用的专科；药学仍只在无实际目标时自动允许。')
    parser.add_argument('--no-provisional-synthesis', action='store_true',
                        help='Final Readiness 未通过时不启动 Chair 或独立审核。')
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    option_names = ('max_output_tokens', 'max_total_output_tokens', 'max_input_tokens', 'max_total_tokens',
                    'max_model_requests', 'max_physical_requests', 'max_recovery_requests', 'max_transport_retries',
                    'wall_time_seconds', 'context_window_tokens', 'request_timeout_seconds')
    limits = {key: getattr(args, key) for key in option_names if getattr(args, key) is not None}
    try:
        result = run_mdt(args.file.read_bytes(), MultiConfig(
            model_name=args.model, reasoning_effort=args.reasoning_effort, guideline_manifest=str(args.guideline_manifest),
            external_tools=args.external_tools, allow_revision=not args.no_revision, budget_mode=args.budget_mode,
            authorized_not_applicable_roles=args.authorize_not_applicable,
            allow_provisional_synthesis=not args.no_provisional_synthesis, **limits,
        ), output_root=args.out, clinical_as_of=args.clinical_as_of, knowledge_cutoff=args.knowledge_cutoff)
    except KeyboardInterrupt:
        parser.exit(130, '运行由操作者取消，执行台账已保存到输出目录。\n')
    except BudgetExhausted as exc:
        parser.exit(1, f'预算预检或执行边界阻止了运行：{exc}\n')
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f'无法完成运行 ({type(exc).__name__})\n')
    print(f'{result.report.status}  model_requests={result.model_requests}  tool_calls={result.tool_calls}')
    print(result.run_dir)
    return result.exit_code


if __name__ == '__main__':
    raise SystemExit(main())
