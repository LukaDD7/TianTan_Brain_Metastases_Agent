"""Governed campaign accounting; all provider traffic is synthetic."""
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import httpx
import pytest

from mdt_v10 import http
from mdt_v10.llm import BudgetExhausted
from mdt_v10.models import ProviderResponse, TokenUsage
from mdt_v10_multi import transport
from mdt_v10_multi.budget import CampaignBudget, GlobalBudget, MultiConfig, StageBoyue
from mdt_v10_multi.models import ImagingAssessment
from mdt_v10_multi.pipeline import Run, run_mdt
from test_execution import PATIENT, ScriptedProvider, config as legacy_config
from test_transport import Gateway, caused, fixture_run, imaging, returned


def governed(**changes):
    values = {'budget_mode': 'governed', 'api_base': 'https://synthetic.invalid/v1',
              'max_output_tokens': 512, 'request_timeout_seconds': 4,
              'max_input_tokens': 1_500_000, 'max_total_output_tokens': 500_000,
              'max_total_tokens': 1_700_000, 'max_recovery_requests': 2,
              'wall_time_seconds': 3_600, 'finalize_reserve_seconds': 0}
    values.update(changes)
    return MultiConfig(**values)


def governed_run(tmp_path, **changes):
    settings = governed(**changes)
    return Run(settings, tmp_path, StageBoyue(settings, api_key='synthetic-key'),
               input_bytes=b'SYNTHETIC_TEST_ONLY Synthetic Patient A.', clinical_as_of=None, knowledge_cutoff=None)


def test_governed_preserves_production_output_and_preflights_minimum_workflow(tmp_path):
    settings = MultiConfig(budget_mode='governed')
    assert settings.output_limit('prepare') == settings.output_limit('orchestrator') == 32_768
    run = governed_run(tmp_path)
    report = run.budget.preflight(('imaging', 'primary_oncology', 'molecular_pathology', 'neurosurgery',
                                   'radiation', 'oncology_pharmacy', 'orchestrator', 'evidence_auditor'))
    assert report['feasible'] and report['mandatory_stages'][-1] == 'evidence_auditor'
    assert report['conditional_stages'] == ['pharmacy_delta', 'revise', 're_review']
    assert report['maximum_permitted_physical_requests'] == settings.max_physical_requests
    assert report['recovery_reserve']['requests'] == run.config.max_recovery_requests
    assert not any('budget' in field for field in ImagingAssessment.model_fields)


def test_infeasible_preflight_blocks_before_any_post(tmp_path, monkeypatch):
    settings = governed(max_total_output_tokens=511)
    adapter = StageBoyue(settings, api_key='synthetic-key')
    monkeypatch.setattr(http, 'request', lambda *args, **kwargs: pytest.fail('budget bypass'))
    with pytest.raises(BudgetExhausted, match='output'):
        run_mdt(PATIENT, settings, output_root=tmp_path, provider=adapter)
    ledger = json.loads(next(tmp_path.iterdir()).joinpath('execution.json').read_text())
    assert ledger['status'] == 'failed' and ledger['model_calls'] == []
    preflight = json.loads(next(tmp_path.iterdir()).joinpath('budget_preflight.json').read_text())
    assert not preflight['feasible'] and preflight['shortfalls']['output_tokens'] > 0


def test_missing_usage_retains_uncertain_upper_bound(tmp_path, monkeypatch):
    run = governed_run(tmp_path)
    def handle(req, body, n):
        response = returned(body).json()
        response.pop('usage')
        return httpx.Response(200, json=response)
    Gateway(monkeypatch, handle)
    assert imaging(run)[0]
    call, = run.budget.calls
    assert call.input_tokens is call.output_tokens is None
    assert run.budget.totals() == (1, call.estimated_input_tokens, 512)
    usage = run.budget.accounting()
    assert usage['confirmed']['output_tokens'] == 0
    assert usage['uncertain']['output_tokens'] == 512
    assert usage['estimated_upper_bound']['output_tokens'] == 512
    assert not run.budget.reservations
    requests = json.loads((run.run_dir / 'roles/imaging/provider_requests.json').read_text())
    assert requests[0]['logical_request_id'] == call.logical_request_id
    assert requests[0]['body']['max_tokens'] == 512
    assert 'synthetic-key' not in json.dumps(requests) and 'Authorization' not in json.dumps(requests)


def test_deadline_before_first_attempt_is_known_unsent_not_uncertain_usage(tmp_path, monkeypatch):
    run = governed_run(tmp_path)
    start_stage = run.budget.start_stage
    def expire_after_stage_start(*args, **kwargs):
        start_stage(*args, **kwargs)
        run.budget.stage_deadline = time.monotonic() - 1
    monkeypatch.setattr(run.budget, 'start_stage', expire_after_stage_start)
    monkeypatch.setattr(http, 'request', lambda *args, **kwargs: pytest.fail('must not dispatch'))
    result, _ = imaging(run)
    assert result is None
    call, = run.budget.calls
    assert call.provider == 'boyue' and not call.transport_attempts
    assert call.transport_status == 'TRANSPORT_FAILED'
    assert run.budget.totals() == (0, 0, 0)
    accounting = run.budget.accounting()
    assert all(not any(accounting[key].values()) for key in ('confirmed', 'uncertain', 'active_reservations'))
    assert any(row['event'] == 'released_unsent' for row in run.budget.budget_trace)


@pytest.mark.parametrize('status_code', [None, 429])
def test_sent_failure_and_retry_have_independent_reservations(tmp_path, monkeypatch, status_code):
    run = governed_run(tmp_path)
    def handle(req, body, n):
        if n == 1:
            if status_code is not None:
                return httpx.Response(status_code)
            raise httpx.ReadTimeout('synthetic')
        response = returned(body).json()
        response['usage']['prompt_tokens'] = run.budget.pending.estimated_input_tokens + 1
        return httpx.Response(200, json=response)
    Gateway(monkeypatch, handle)
    assert imaging(run)[0]
    call, = run.budget.calls
    assert [a.outcome_unknown for a in call.transport_attempts] == [status_code is None, False]
    assert call.transport_attempts[0].http_status == status_code
    assert run.budget.totals() == (2, 2 * call.estimated_input_tokens + 1, 512 + 15)
    accounting = run.budget.accounting()
    assert accounting['uncertain']['physical_requests'] == 1
    assert accounting['uncertain']['output_tokens'] == 512
    assert accounting['confirmed']['output_tokens'] == 15
    usage = run.budget.observed_usage()
    assert usage['physical_posts'] == 2 and usage['provider_usage_unknown_posts'] == 1
    assert len({r['attempt_id'] for r in run.budget.budget_trace if r['event'] == 'reserved'}) == 2
    classified = [r for r in run.budget.budget_trace if r['event'] == 'usage_classified']
    assert [r['usage_classification']['reservation_overrun'] for r in classified] == [{}, {'input_tokens': 1}]
    assert all(r['usage_classification']['call_reservation_overrun'] == {'input_tokens': 1} for r in classified)


def test_settlement_is_single_assignment_and_releases_only_unused_known_usage(tmp_path, monkeypatch):
    run = governed_run(tmp_path)
    Gateway(monkeypatch, lambda req, body, n: returned(body))
    assert imaging(run)[0]
    call, = run.budget.calls
    before = run.budget.totals()
    with pytest.raises(RuntimeError, match='already settled'):
        run.budget.settle(call)
    assert run.budget.totals() == before == (1, 80, 15)
    assert [r['event'] for r in run.budget.budget_trace].count('settled') == 1


def test_concurrent_physical_reservations_cannot_exceed_cap(tmp_path):
    run = governed_run(tmp_path, max_total_output_tokens=512, max_recovery_requests=0)
    run.budget.start_stage('imaging', {}, ())
    run.budget.next_request_id = 'logical-a'
    run.budget.before_request('synthetic', 100)
    call = run.budget.pending
    run.budget.pending = None
    barrier = Barrier(2)
    def reserve(number):
        attempt = transport.TransportAttempt(number=number, timeouts={'total': 1})
        barrier.wait(timeout=2)
        try:
            run.budget.reserve_physical(call, attempt)
            return True
        except BudgetExhausted:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(reserve, [1, 2]))
    assert sorted(outcomes) == [False, True]
    assert run.budget.totals()[2] == 512


def test_campaign_allocations_are_isolated_and_cannot_exceed_outer_cap(tmp_path):
    campaign = CampaignBudget(max_runs=2, max_physical_requests=2, max_input_tokens=200,
                              max_total_output_tokens=1024, wall_time_seconds=120)
    settings = governed(max_physical_requests=1, max_input_tokens=100, max_total_output_tokens=512,
                        max_total_tokens=612, wall_time_seconds=60)
    first = Run(settings, tmp_path, StageBoyue(settings, api_key='a'), input_bytes=b'SYNTHETIC A',
                clinical_as_of=None, knowledge_cutoff=None, campaign=campaign)
    second = Run(settings, tmp_path, first.provider, input_bytes=b'SYNTHETIC B',
                 clinical_as_of=None, knowledge_cutoff=None, campaign=campaign)
    assert first.budget is not second.budget and first.budget.campaign is second.budget.campaign
    with pytest.raises(BudgetExhausted, match='campaign'):
        Run(settings, tmp_path, first.provider, input_bytes=b'SYNTHETIC C',
            clinical_as_of=None, knowledge_cutoff=None, campaign=campaign)


def test_governed_complete_workflow_covers_conditional_recovery_and_review(tmp_path, monkeypatch):
    from workflow_gateway import FIXTURES, WorkflowGateway, add_chair_target, run_fixture
    settings = MultiConfig(api_base='https://workflow.invalid/v1', budget_mode='governed', reasoning_effort='low',
                           external_tools=[], guideline_manifest=str(FIXTURES / 'manifest.json'),
                           chair_interface='legacy')
    gateway = WorkflowGateway(monkeypatch, add_chair_target)
    result = run_fixture(tmp_path, settings=settings)
    assert result.report.status == 'restricted'
    assert [call['stage'] for call in json.loads((result.run_dir / 'execution.json').read_text())['model_calls']] == [
        'prepare', 'imaging', 'primary_oncology', 'molecular_pathology', 'neurosurgery', 'radiation',
        'oncology_pharmacy', 'orchestrator', 'pharmacy_delta', 'evidence_auditor', 'revise', 're_review']
    assert len(gateway.bodies) == result.model_requests == 12
    trace = json.loads((result.run_dir / 'budget_trace.json').read_text())
    assert all(row['budget_before'] is not None for row in trace)
    assert not json.loads((result.run_dir / 'execution.json').read_text())['stop_reason']
    manifest = json.loads((result.run_dir / 'run_manifest.json').read_text())
    assert manifest['source_files']['mdt_v10_multi/pipeline.py']
    assert all(not path.startswith('/') and len(value) == 64
               for path, value in manifest['source_files'].items())


def test_governed_rejects_unregistered_provider_before_any_post(tmp_path, monkeypatch):
    class UnregisteredProvider:
        def complete(self, **kwargs):
            raise AssertionError('must be rejected before complete')
    settings = governed()
    monkeypatch.setattr(http, 'request', lambda *args, **kwargs: pytest.fail('budget bypass'))
    with pytest.raises(ValueError, match='StageBoyue'):
        run_mdt(PATIENT, settings, output_root=tmp_path, provider=UnregisteredProvider())
    with pytest.raises(ValueError, match='StageBoyue'):
        Run(settings, tmp_path, UnregisteredProvider(), input_bytes=PATIENT,
            clinical_as_of=None, knowledge_cutoff=None)


def test_released_unsent_reservation_cannot_be_resurrected_by_settlement(tmp_path, monkeypatch):
    import errno
    from mdt_v10.llm import ReceiptWriteError
    run = governed_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda *_: pytest.fail('no durable reservation'))
    original = run.budget.checkpoint
    def fail():
        if run.budget.pending and run.budget.pending.transport_attempts:
            raise OSError(errno.ENOSPC, 'synthetic')
        original()
    monkeypatch.setattr(run.budget, 'checkpoint', fail)
    with pytest.raises(ReceiptWriteError):
        imaging(run)
    assert not gateway.requests and run.budget.totals() == (0, 0, 0)
    assert [row['settlement'] for row in run.budget.budget_trace if row['event'] == 'released_unsent'] == ['released']
    assert not [row for row in run.budget.budget_trace if row['event'] == 'settled']


def test_logical_recovery_cannot_displace_mandatory_downstream_requests(tmp_path):
    provider = ScriptedProvider({'prepare': [None]})
    settings = legacy_config(budget_mode='governed', max_output_tokens=512, max_model_requests=9,
                             wall_time_seconds=3600, finalize_reserve_seconds=0)
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=provider)
    assert result.model_requests == 9
    assert result.stages[-1].stage == 'evidence_auditor' and result.stages[-1].execution_status == 'completed'
    assert [call['status'] for call in json.loads((result.run_dir / 'execution.json').read_text())['model_calls']
            if call['stage'] == 'prepare'] == ['failed']


def test_governed_tool_and_conditional_recovery_limits_are_enforced(tmp_path):
    run = governed_run(tmp_path, max_tool_calls=0, max_http_calls=0)
    with pytest.raises(BudgetExhausted, match='tool operation'):
        run.budget.tool('prepare', 'synthetic', lambda timeout: pytest.fail('tool bypass'), network=True)
    run = governed_run(tmp_path / 'second', max_recovery_requests=0)
    run.budget.start_stage('revise', {}, ('re_review',))
    with pytest.raises(BudgetExhausted, match='recovery'):
        run.budget.before_request('synthetic', 100)


def test_budget_failure_cannot_become_a_negative_clinical_review(tmp_path):
    provider = ScriptedProvider({'evidence_auditor': [BudgetExhausted('fixture budget')]})
    settings = legacy_config(budget_mode='governed', max_output_tokens=512,
                             wall_time_seconds=3600, finalize_reserve_seconds=0)
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=provider)
    auditor = next(row for row in result.stages if row.stage == 'evidence_auditor')
    assert auditor.execution_status in {'failed', 'not_attempted'}
    assert result.report.review_status == 'unavailable' and result.report.decision is None
    assert result.report.audit_findings is None and not result.report.clinical_approval


def test_recovery_request_consumes_instead_of_duplicating_its_pool_reservation(tmp_path, monkeypatch):
    run = governed_run(tmp_path, max_recovery_requests=1, max_total_output_tokens=1024)
    monkeypatch.setattr(run, 'reserve_after', lambda stage: ())
    Gateway(monkeypatch, lambda req, body, n: returned(body))
    assert imaging(run)[0]
    first = run.budget.calls[0]
    assert run.budget.totals() == (1, 80, 15)
    run.budget.start_stage('imaging', {}, ())
    run.budget.operation = 'regenerate'
    run.budget.before_request('synthetic recovery', first.estimated_input_tokens)
    assert run.budget.pending.attempt == 2
    assert run.budget.totals() == (2, first.input_tokens + first.estimated_input_tokens, 15 + 512)
    assert run.budget.observed_usage()['physical_posts'] == 1
    run.budget.release_unsent(run.budget.pending)


def test_confirmed_prewrite_tls_failure_releases_only_the_unsent_reservation(tmp_path, monkeypatch):
    import ssl
    run = governed_run(tmp_path)
    fault = caused(httpx.ConnectError('synthetic'), ssl.SSLEOFError(8, 'synthetic'))
    gateway = Gateway(monkeypatch, lambda *_: (_ for _ in ()).throw(fault))
    output, record = imaging(run)
    assert output is None and record.transport_status == 'TRANSPORT_FAILED'
    attempt = run.budget.calls[0].transport_attempts[0]
    assert attempt.failure_kind == 'tls' and not attempt.outcome_unknown
    assert 'REQUEST_WRITING' not in attempt.phases
    assert run.budget.totals() == (0, 0, 0)
    assert run.budget.accounting()['uncertain'] == {'physical_requests': 0, 'input_tokens': 0, 'output_tokens': 0}
    released = [row for row in run.budget.budget_trace if row['event'] == 'released_unsent']
    assert len(released) == 1 and released[0]['uncertain_usage'] == {'input_tokens': False, 'output_tokens': False}
    assert len(gateway.requests) == 1


def test_downstream_input_reservation_uses_the_dispatch_context_allowance(tmp_path):
    run = governed_run(tmp_path, max_input_tokens=50_000, max_recovery_requests=0)
    report = run.budget.preflight(('imaging',))
    assert not report['feasible']
    assert report['shortfalls']['input_tokens'] > 0
    assert report['conservative_reservation_requirement']['input_tokens'] == sum(
        run.config.input_limit(stage) for stage in ('prepare', 'imaging'))


def test_settled_upstreams_preserve_capacity_for_a_large_required_downstream_input(tmp_path):
    run = governed_run(tmp_path, max_input_tokens=600_000, max_total_output_tokens=10_000,
                       max_total_tokens=610_000, max_recovery_requests=0)
    for stage, reserve in [('prepare', ('primary_oncology', 'imaging')),
                           ('primary_oncology', ('imaging',)), ('imaging', ())]:
        run.budget.start_stage(stage, {}, reserve)
        run.budget.before_request('synthetic', 20_000 if stage != 'imaging' else 40_000)
        run.budget.record(stage=stage, estimated=20_000, started=run.budget.started,
                          usage=TokenUsage(input_tokens=6_000, output_tokens=10))
    assert run.budget.totals() == (3, 18_000, 30)


@pytest.mark.parametrize('output_cap', [1024, 1536])
def test_conditional_revision_preflight_consumes_shared_recovery_once(tmp_path, output_cap):
    run = governed_run(tmp_path, max_total_output_tokens=output_cap, max_recovery_requests=2)
    assert run.budget.can_reserve(('revise', 're_review'))
    for stage, reserve in [('revise', ('re_review',)), ('re_review', ())]:
        run.budget.start_stage(stage, {}, reserve)
        run.budget.before_request('synthetic', 100)
        run.budget.record(stage=stage, estimated=100, started=run.budget.started,
                          usage=TokenUsage(input_tokens=80, output_tokens=15))
    assert run.budget.totals() == (2, 160, 30)


@pytest.mark.parametrize('second', [False, True])
def test_real_acceptance_script_configuration_remains_preflight_feasible(second):
    from scripts.v10_1_real_synthetic_e2e import acceptance_config
    from mdt_v10_multi.budget import INITIAL_STAGES
    settings = acceptance_config(second)
    campaign = None
    if second:
        campaign = CampaignBudget(max_runs=1, max_physical_requests=80 - 14,
                                  max_input_tokens=1_500_000 - 79_065,
                                  max_total_output_tokens=1_000_000 - 145_974,
                                  wall_time_seconds=7_200 - 714.733)
    budget = GlobalBudget(settings, lambda: None, campaign=campaign, run_id='controlled-second')
    report = budget.preflight(INITIAL_STAGES[1:])
    assert settings.max_output_tokens == 32_768
    assert settings.max_request_input_tokens == 131_072
    assert report['feasible'], report['shortfalls']
    assert report['conservative_reservation_requirement']['input_tokens'] == (
        1_412_736 if second else 1_172_736)


def settle_input(run, actual, *, estimated=1_000, point_estimate=100, reserve=()):
    run.budget.start_stage('imaging', {}, reserve)
    run.budget.before_request('synthetic', estimated)
    call = run.budget.pending
    call.context_input_estimate = point_estimate
    run.budget.record(stage='imaging', estimated=estimated, started=run.budget.started,
                      usage=TokenUsage(input_tokens=actual, output_tokens=10))
    return call


def test_point_estimate_deviation_is_a_warning_not_a_hard_failure(tmp_path):
    run = governed_run(tmp_path, max_input_tokens=5_000, max_recovery_requests=0)
    call = settle_input(run, 178)
    assert call.estimate_deviation == 78
    assert call.calibration_warnings == ['input usage exceeded the point estimate by 78 tokens']
    assert call.reservation_overrun == {}
    assert call.global_budget_overrun == {}
    assert call.remaining_capacity_insufficient == {}
    assert call.status == 'completed' and call.error is None
    assert run.budget.tripped is None
    assert run.budget.accounting()['remaining_capacity']['input_tokens'] == 4_822


def test_usage_below_estimate_settles_and_releases_unused_reservation(tmp_path):
    run = governed_run(tmp_path, max_input_tokens=5_000, max_recovery_requests=0)
    call = settle_input(run, 50)
    assert call.estimate_deviation == -50
    assert call.reservation_overrun == {}
    assert run.budget.tripped is None
    assert run.budget.totals() == (1, 50, 10)
    assert run.budget.accounting()['active_reservations']['input_tokens'] == 0


def test_reservation_overrun_resettles_actual_usage_when_global_capacity_suffices(tmp_path):
    run = governed_run(tmp_path, max_input_tokens=5_000, max_recovery_requests=0)
    call = settle_input(run, 1_001)
    assert call.estimate_deviation == 901
    assert call.reservation_overrun == {'input_tokens': 1}
    assert call.global_budget_overrun == {}
    assert call.remaining_capacity_insufficient == {}
    assert call.status == 'completed' and run.budget.tripped is None
    assert run.budget.totals() == (1, 1_001, 10)


def test_global_budget_overrun_is_distinct_and_blocks_the_next_dispatch(tmp_path):
    run = governed_run(tmp_path, max_input_tokens=1_000, max_recovery_requests=0)
    call = settle_input(run, 1_001)
    assert call.reservation_overrun == {'input_tokens': 1}
    assert call.global_budget_overrun == {'input_tokens': 1}
    assert call.remaining_capacity_insufficient == {}
    assert call.status == 'completed' and call.error is None
    assert 'global_budget_overrun' in run.budget.tripped
    with pytest.raises(BudgetExhausted, match='global_budget_overrun'):
        run.budget.before_request('synthetic', 1)


def test_actual_usage_can_leave_insufficient_required_downstream_capacity(tmp_path):
    run = governed_run(tmp_path, max_input_tokens=4_000, max_request_input_tokens=3_000,
                       max_total_tokens=10_000, max_recovery_requests=0)
    call = settle_input(run, 1_500, reserve=('orchestrator',))
    assert call.global_budget_overrun == {}
    assert call.reservation_overrun == {'input_tokens': 500}
    assert call.remaining_capacity_insufficient == {'input_tokens': 500}
    assert call.status == 'completed' and call.error is None
    assert 'remaining_capacity_insufficient' in run.budget.tripped
    with pytest.raises(BudgetExhausted, match='remaining_capacity_insufficient'):
        run.budget.before_request('synthetic', 1)
