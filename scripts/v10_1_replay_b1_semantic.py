"""Replay historical synthetic B1 locally; never dispatch a Provider request."""
import argparse
import json
import os
from pathlib import Path

import httpx

from mdt_v10_multi.budget import CampaignBudget
from scripts import v10_1_chair_interface_model_matrix as matrix
from scripts.v10_1_replay_interface import capture, read


HISTORICAL_B1 = (Path(__file__).resolve().parent.parent /
                 'workspace/traces/v10_1_chair_semantic_reliability_20261204/baseline_b1_replay')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    os.umask(0o077)
    baseline = args.baseline.resolve()
    require(baseline == HISTORICAL_B1.resolve(), 'B1 replay is pinned to the original historical experiment')
    out = args.out.resolve()
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    plan = read(baseline / 'experiment_plan.json')
    body = plan['conditions']['B']['body']
    component = read(baseline / 'baseline_replay_result.json')['component_result']
    replies = read(baseline / 'invocations' / component['run_id'] / 'provider_outputs.json')
    envelope = replies[-1]['provider_envelope']
    arguments = envelope['choices'][0]['message']['tool_calls'][0]['function']['arguments']
    parsed = json.loads(arguments)
    require(parsed['actions'][0]['action'] == '调', 'historical B1 action differs from the frozen original')
    require(parsed['actions'][0]['rationale'] == '左', 'historical B1 rationale differs from the frozen original')

    run, prepared = matrix.restore(matrix.RUN2, matrix.FIXTURE.read_bytes(), out / 'restored_input')
    context = capture(run, lambda: run.chair(prepared, synthesis_mode='provisional'))
    context['specialists'] = run.specialists
    sent = []

    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=envelope)

    original_transport = matrix.http.httpx.AsyncHTTPTransport
    matrix.http.httpx.AsyncHTTPTransport = lambda *, retries: httpx.MockTransport(handle)
    try:
        estimated = matrix.input_reservation(body)
        campaign = CampaignBudget(max_runs=1, max_physical_requests=1, max_input_tokens=100_000,
                                  max_total_output_tokens=matrix.OUTPUT_LIMIT, wall_time_seconds=480)
        result = matrix.execute_one('B', 1, plan['conditions']['B'], context, {},
                                    matrix.FIXTURE.read_bytes(), out, campaign)
    finally:
        matrix.http.httpx.AsyncHTTPTransport = original_transport
    require(sent == [body], 'offline replay did not use the frozen historical B request body')
    require(result['budget_tripped'] is None, 'the corrected budget still blocked the historical response')
    require(not result['evaluation']['runtime_accepted_without_isolation'],
            'degenerate B1 content unexpectedly passed current Runtime validation')
    require(not result['evaluation']['content_adequate'], 'degenerate B1 content was marked adequate')
    require({(row['path'][0], row['path'][-1]) for row in result['evaluation']['semantic_content_warnings']} == {
        ('actions', 'action'), ('actions', 'rationale')}, 'B1 degeneration was not localized to action and rationale')
    matrix.write(out / 'post_fix_replay_result.json', {
        'status': 'OFFLINE_FIXED_RESPONSE_REPLAY',
        'dispatch_mode': 'offline_mock',
        'provider_model_posts': 0,
        'local_mock_exchanges': len(sent),
        'source_response_id': envelope['id'],
        'source_baseline_sha256': matrix.hashlib.sha256(
            (baseline / 'baseline_replay_result.json').read_bytes()).hexdigest(),
        'request_matches_frozen_body': sent == [body],
        'component_result': result,
        'historical_receipt_modified': False,
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
    })
    print(json.dumps({'status': 'VERIFIED_OFFLINE_REPLAY', 'provider_model_posts': 0,
                      'runtime_accepted': result['evaluation']['runtime_accepted_without_isolation'],
                      'budget_tripped': result['budget_tripped'],
                      'content_adequate': result['evaluation']['content_adequate']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
