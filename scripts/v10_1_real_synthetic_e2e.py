"""Run one fixed synthetic V10.1 workflow against Boyue; never starts a second run."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

from mdt_v10.pipeline import atomic_write_text
from mdt_v10_multi.budget import CampaignBudget, MultiConfig
from mdt_v10_multi.pipeline import run_mdt

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / 'mdt_v10_multi/tests/fixtures/workflow'


def write(path, value):
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2) + '\n')


def acceptance_config(second=False):
    return MultiConfig(
        model_name='deepseek-v4.1-flash', reasoning_effort='low', budget_mode='governed',
        external_tools=[], guideline_manifest=str(FIXTURES / 'manifest.json'),
        max_output_tokens=32_768, max_model_requests=22, max_physical_requests=30,
        max_recovery_requests=11 if second else 6,
        max_input_tokens=1_420_000 if second else 1_200_000,
        max_total_output_tokens=690_000 if second else 500_000,
        max_total_tokens=2_100_000 if second else 1_700_000,
        max_transport_retries=4, wall_time_seconds=3_600,
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description='V10.1 fixed synthetic real-provider acceptance; one run only')
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--controlled-second-run', type=Path)
    parser.add_argument('--reason')
    args = parser.parse_args(argv)
    if bool(args.controlled_second_run) != bool(args.reason):
        parser.error('a controlled second run requires both the first run directory and a reason')
    patient = (FIXTURES / 'patient.txt').read_bytes()
    if not patient.startswith(b'SYNTHETIC_MDT_CASE_001'):
        raise ValueError('fixed synthetic fixture marker is missing')
    second = args.controlled_second_run is not None
    settings = acceptance_config(second)
    campaign_limits = dict(max_runs=2, max_physical_requests=80, max_input_tokens=1_500_000,
                           max_total_output_tokens=1_000_000, wall_time_seconds=7_200)
    prior_accounting = None
    if second:
        first = json.loads((args.controlled_second_run / 'execution.json').read_text())
        if not first.get('finished_at') or first.get('input_sha256') != sha256(patient).hexdigest():
            raise ValueError('controlled second run requires the finalized first execution of the same fixture')
        prior_accounting = first['observed_usage']['budget_accounting']['estimated_upper_bound']
        campaign_limits = dict(
            max_runs=1, max_physical_requests=80 - prior_accounting['physical_requests'],
            max_input_tokens=1_500_000 - prior_accounting['input_tokens'],
            max_total_output_tokens=1_000_000 - prior_accounting['output_tokens'],
            wall_time_seconds=7_200 - first['elapsed_seconds'],
        )
    campaign = CampaignBudget(**campaign_limits)
    args.out.mkdir(parents=True, exist_ok=True)
    write(args.out / 'campaign_authorization.json', {
        'fixture': 'SYNTHETIC_MDT_CASE_001',
        'fixture_sha256': {name: sha256((FIXTURES / name).read_bytes()).hexdigest()
                           for name in ('patient.txt', 'manifest.json', 'evidence.txt')},
        'online_authorization': {'runs': 2, 'physical_requests': 80, 'input_tokens': 1_500_000,
                                 'output_tokens': 1_000_000, 'wall_time_seconds': 7_200},
        'remaining_campaign_allocation': campaign.limits,
        'campaign_run_number': 2 if second else 1,
        'controlled_second_run_reason': args.reason,
        'first_run_id': args.controlled_second_run.name if second else None,
        'first_run_estimated_upper_bound': prior_accounting,
        'run_configuration': settings.model_dump(mode='json'),
        'external_clinical_retrieval': False,
        'runs_started_by_this_invocation': 1,
        'automatic_second_run': False,
        'monetary_price': 'UNKNOWN',
    })
    try:
        result = run_mdt(patient, settings, output_root=args.out, campaign=campaign,
                         clinical_as_of='2031-04-04', knowledge_cutoff='2031-04-04')
    except Exception as exc:
        executions = sorted(args.out.glob('*/execution.json'), key=lambda path: path.stat().st_mtime)
        if executions:
            print(executions[-1].parent)
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1
    print(result.run_dir)
    print(json.dumps({'status': result.report.status, 'review_status': result.report.review_status,
                      'model_requests': result.model_requests, 'tool_calls': result.tool_calls}, ensure_ascii=False))
    return result.exit_code


if __name__ == '__main__':
    raise SystemExit(main())
