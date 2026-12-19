from __future__ import annotations

import argparse
import logging
from pathlib import Path

from mdt_v10.boyue import DEFAULT_LIVE_PROVIDER, load_local_env
from mdt_v10.llm import BudgetExhausted

from .budget import INITIAL_STAGES, KIMI_PRO, MINIMAX_M4, MultiConfig
from .development import RunArchive, run_target
from .models import ClinicalRoles
from .pipeline import REVISION_NOT_NEEDED, run_mdt

ROOT = Path(__file__).resolve().parent.parent


def main(argv=None):
    parser = argparse.ArgumentParser(description='TianTan V10.2 多专科 MDT 开发与研究运行')
    parser.add_argument('-f', '--file', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    execution = parser.add_mutually_exclusive_group()
    execution.add_argument('--stage', choices=(*INITIAL_STAGES, 'revise'), help='只执行指定阶段')
    execution.add_argument('--from-stage', choices=INITIAL_STAGES, help='从指定阶段继续执行主流程')
    archive = parser.add_mutually_exclusive_group()
    archive.add_argument('--reuse', type=Path, help='使用已有执行目录中的前序材料')
    archive.add_argument('--replay', type=Path, help='离线回放执行目录中指定阶段的完整提交')
    parser.add_argument('--replay-attempt', type=int, help='离线回放的逻辑提交序号，默认 1，支持完整重生成')
    parser.add_argument('--provider', choices=('azure', 'boyu', 'boyue', 'keystar'),
                        help='选择 API 渠道。新运行默认使用 azure（OpenAI Responses API），续跑沿用归档渠道。')
    parser.add_argument('--api-base', help='可选：覆盖当前渠道的 API Base URL。')
    parser.add_argument('--model', help='覆盖模型。新运行默认使用 kimi-k3.1-pro，续跑沿用归档模型。')
    parser.add_argument('--auditor-model', help='仅覆盖 Evidence Auditor 和重审模型。')
    parser.add_argument('--memory-mode', choices=('none', 'audit_memory', 'naive_case_rag'))
    parser.add_argument('--memory-pack', type=Path)
    parser.add_argument('--case-rag-index', type=Path)
    parser.add_argument('--disable-auditor', action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument('--memory-top-k', type=int)
    parser.add_argument('--allow-dev-case', action='store_true', help='允许授权 DEV 病例的开发重跑。')
    parser.add_argument('--reasoning-effort', choices=('low', 'high', 'max'))
    parser.add_argument('--budget-mode', choices=('observe', 'bounded', 'governed'), default='observe')
    parser.add_argument('--upstream-interface', choices=('focused', 'legacy'))
    parser.add_argument('--revision-interface', choices=('local', 'replacement'))
    parser.add_argument('--max-output-tokens', type=int, help='显式设置单次输出上限。观察模式默认使用 Provider 设置。')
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
    parser.add_argument('--guideline-manifest', type=Path)
    parser.add_argument('--external-tools', nargs='*', choices=('pubmed', 'label', 'oncokb'))
    parser.add_argument('--active-evidence', action=argparse.BooleanOptionalAction,
                        help='启用或关闭角色定向补证。续跑默认沿用归档设置。')
    parser.add_argument('--no-revision', action='store_true')
    parser.add_argument('--review-followup', action='append', type=Path,
                        help='导入历史审核，仅跟进来源仍可核验且行动内容未变的重大异议。')
    parser.add_argument('--authorize-not-applicable', nargs='*', choices=ClinicalRoles, default=[],
                        help='显式授权本次运行中可判为不适用的专科；药学仍只在无实际目标时自动允许。')
    parser.add_argument('--no-provisional-synthesis', action='store_true',
                        help='Final Readiness 未通过时不启动 Chair 或独立审核。')
    args = parser.parse_args(argv)
    stage = args.stage or args.from_stage
    if args.replay and not args.stage:
        parser.error('--replay 需要 --stage')
    if args.replay_attempt is not None and (not args.replay or args.replay_attempt < 1):
        parser.error('--replay-attempt 需要 --replay 和正整数序号')
    if args.reuse and (not stage or stage == 'prepare'):
        parser.error('--reuse 需要一个 Prepare 之后的阶段')
    if args.review_followup and (not args.reuse or not args.from_stage or args.from_stage != 'evidence_auditor'):
        parser.error('--review-followup 需要 --reuse 与 --from-stage evidence_auditor')
    if (args.from_stage and args.from_stage != 'prepare' or stage in {'evidence_auditor', 'revise'}) and not (args.reuse or args.replay):
        parser.error('该阶段需要 --reuse 指定前序材料')
    if stage and args.budget_mode != 'observe':
        parser.error('定点开发和续跑使用默认观察模式')
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)
    option_names = ('max_output_tokens', 'max_total_output_tokens', 'max_input_tokens', 'max_total_tokens',
                    'max_model_requests', 'max_physical_requests', 'max_recovery_requests', 'max_transport_retries',
                    'wall_time_seconds', 'context_window_tokens', 'request_timeout_seconds', 'revision_interface')
    limits = {key: getattr(args, key) for key in option_names if getattr(args, key) is not None}
    if args.upstream_interface is not None:
        limits['upstream_interface'] = args.upstream_interface
    if not args.replay:
        load_local_env()
    try:
        archived = RunArchive(args.reuse or args.replay) if args.reuse or args.replay else None
        archived_settings = archived.execution['configuration'] if archived else {}
        if args.replay:
            limits.setdefault('upstream_interface', archived_settings.get('upstream_interface', 'legacy'))
            limits['chair_interface'] = archived_settings.get('chair_interface', 'semantic')
            limits['chair_projection'] = archived_settings.get('chair_projection', True)
            limits.setdefault('revision_interface', archived_settings.get('revision_interface', 'replacement'))
        if args.api_base is not None:
            limits['api_base'] = args.api_base
        model_name = args.model or archived_settings.get('model_name') or KIMI_PRO
        config = MultiConfig(
            provider=args.provider or archived_settings.get('provider') or DEFAULT_LIVE_PROVIDER,
            model_name=model_name,
            auditor_model_name=args.auditor_model or archived_settings.get('auditor_model_name'),
            reasoning_effort=args.reasoning_effort or archived_settings.get(
                'reasoning_effort', 'high' if model_name == KIMI_PRO else 'low'),
            memory_mode=args.memory_mode or archived_settings.get('memory_mode', 'none'),
            memory_pack=args.memory_pack or archived_settings.get('memory_pack'),
            case_rag_index=args.case_rag_index or archived_settings.get('case_rag_index'),
            disable_auditor=(args.disable_auditor if args.disable_auditor is not None
                             else archived_settings.get('disable_auditor', False)),
            memory_top_k=args.memory_top_k if args.memory_top_k is not None else archived_settings.get('memory_top_k', 5),
            allow_dev_case=args.allow_dev_case,
            guideline_manifest=str(args.guideline_manifest or archived_settings.get('guideline_manifest')
                                   or ROOT / 'mdt_v10/guidelines.json'),
            external_tools=args.external_tools if args.external_tools is not None else (
                archived_settings.get('external_tools', []) if archived else ['pubmed', 'label']),
            active_evidence=not args.replay and (args.active_evidence if args.active_evidence is not None
                                                else archived_settings.get('active_evidence', not archived)),
            allow_revision=not args.no_revision, budget_mode=args.budget_mode,
            authorized_not_applicable_roles=args.authorize_not_applicable,
            allow_provisional_synthesis=not args.no_provisional_synthesis, **limits,
        )
        input_bytes = args.file.read_bytes()
        boundaries = dict(clinical_as_of=args.clinical_as_of, knowledge_cutoff=args.knowledge_cutoff)
        if stage and (args.stage or args.from_stage != 'prepare'):
            directory, result = run_target(input_bytes, config, out=args.out, stage=stage, archive=archived,
                                           continuation=bool(args.from_stage), replay=bool(args.replay),
                                           replay_attempt=args.replay_attempt or 1,
                                           review_followup_paths=args.review_followup or (), **boundaries)
            if args.stage:
                print(f'{stage}  {result.execution_status}  {result.candidate_integrity or "no_candidate"}')
                print(directory)
                skipped_revision = (args.stage == 'revise' and result.execution_status == 'not_attempted'
                                    and result.detail == REVISION_NOT_NEEDED)
                return 0 if result.candidate_integrity == 'full' or skipped_revision else 2
        else:
            result = run_mdt(input_bytes, config, output_root=args.out, **boundaries)
    except KeyboardInterrupt:
        parser.exit(130, '运行由操作者取消，执行台账已保存到输出目录。\n')
    except BudgetExhausted as exc:
        parser.exit(1, f'预算预检或执行边界阻止了运行：{exc}\n')
    except (OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f'无法完成运行 ({type(exc).__name__})。详情见输出目录中的执行记录。\n')
    print(f'{result.report.status}  model_requests={result.model_requests}  tool_calls={result.tool_calls}')
    print(result.run_dir)
    return result.exit_code


if __name__ == '__main__':
    raise SystemExit(main())
