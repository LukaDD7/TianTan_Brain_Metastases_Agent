"""Synthetic gateway faults. These tests never contact a provider or clinical service."""
import asyncio
import errno
import json
import socket
import ssl
from datetime import datetime, timezone
from email.utils import format_datetime
from types import SimpleNamespace

import pytest

import httpx

from mdt_v10 import http
from mdt_v10_multi import transport
from mdt_v10_multi.budget import KIMI_TOOL_INSTRUCTION, MultiConfig, StageBoyue
from mdt_v10_multi.evidence import HTTPBudget
from mdt_v10_multi.pipeline import Run
from mdt_v10_multi.models import ImagingAssessment, Preparation


def fixture_run(tmp_path, **changes):
    settings = MultiConfig(**{'api_base': 'https://synthetic.invalid/v1', 'budget_mode': 'bounded',
                              'max_output_tokens': 512, 'request_timeout_seconds': 4,
                              'chair_interface': 'legacy', **changes})
    return Run(settings, tmp_path, StageBoyue(settings, api_key='synthetic-key'),
               input_bytes=b'SYNTHETIC_TEST_ONLY Synthetic Patient A.', clinical_as_of=None, knowledge_cutoff=None)


def imaging(run):
    return run.generate('imaging', 'imaging', ImagingAssessment, 'roles/imaging.md', run.context())


def returned(body, arguments=None):
    if arguments is None:
        arguments = {'assessment': [{'statement': 'Synthetic observation.', 'p_refs': ['P0001']}],
                     'specialty_details': {}}
    return httpx.Response(200, headers={'x-request-id':'gateway-synthetic'}, json={
        'id':'completion-synthetic', 'model':'synthetic', 'usage':{'prompt_tokens':80, 'completion_tokens':15},
        'choices':[{'finish_reason':'tool_calls', 'message':{'tool_calls':[{'function':{
            'name':body['tools'][0]['function']['name'], 'arguments':json.dumps(arguments)}}]}}]})


def test_connect_retry_preserves_wire_identity(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    sent = []
    def post(method, url, **kwargs):
        sent.append(kwargs['json'])
        if len(sent) == 1:
            raise httpx.ConnectError('synthetic')
        return returned(sent[-1])
    monkeypatch.setattr(http, 'request', post)
    result, record = imaging(run)
    assert result and record.execution_status == 'completed'
    assert len(sent) == 2 and sent[0] == sent[1]
    call, = run.budget.calls
    assert len(call.transport_attempts) == 2
    assert run.budget.totals() == (2, call.estimated_input_tokens + 80, 512 + 15)
    assert len(run.llm.candidates) == 1


class Gateway:
    """Replace only the network backend. Client, streaming, trace hook and budget are real."""
    def __init__(self, monkeypatch, handler):
        self.requests = []
        self.delays = []
        self.handler = handler
        monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(self.handle))
        monkeypatch.setattr(transport.time, 'sleep', self.delays.append)

    async def handle(self, request):
        body = json.loads(request.content)
        self.requests.append(body)
        return self.handler(request, body, len(self.requests))


def caused(outer, inner):
    outer.__cause__ = inner
    return outer


@pytest.mark.parametrize('fault,kind,unknown', [
    (httpx.ConnectTimeout('redacted'), 'connect_timeout', False),
    (httpx.ConnectError('redacted'), 'connect_error', False),
    (caused(httpx.ConnectError('redacted'), ConnectionRefusedError(errno.ECONNREFUSED, 'redacted')), 'connection_refused', False),
    (caused(httpx.ConnectError('redacted'), socket.gaierror(socket.EAI_AGAIN, 'redacted')), 'dns', False),
    (httpx.ReadTimeout('redacted'), 'ReadTimeout', True),
    (httpx.ReadError('redacted'), 'ReadError', True),
    (httpx.WriteError('redacted'), 'WriteError', True),
    (httpx.WriteTimeout('redacted'), 'WriteTimeout', True),
    (httpx.RemoteProtocolError('redacted'), 'RemoteProtocolError', True),
    (ConnectionResetError(errno.ECONNRESET, 'redacted'), 'connection_reset', True),
])
def test_transient_fault_then_one_candidate(tmp_path, monkeypatch, fault, kind, unknown):
    run = fixture_run(tmp_path)
    def handle(req, body, n):
        if n == 1:
            raise fault
        return returned(body)
    gateway = Gateway(monkeypatch, handle)
    result, record = imaging(run)
    call, = run.budget.calls
    a, b = call.transport_attempts
    assert record.execution_status == 'completed' and result.assessment
    assert a.failure_kind == kind and a.outcome_unknown is unknown and a.phase == 'UNKNOWN'
    assert type(fault).__name__ in a.cause_chain
    assert a.attempt_id != b.attempt_id and [a.number, b.number] == [1, 2]
    assert gateway.requests == [gateway.requests[0]] * 2
    assert call.request_fingerprint == transport.fingerprint(gateway.requests[0])
    assert gateway.requests[0]['tools'][0]['function']['name'] == 'ImagingAssessment'
    assert call.transport_states == ['PENDING','IN_PROGRESS','RETRYING','IN_PROGRESS','COMPLETED']
    assert a.retry_decision == 'retry' and gateway.delays == [a.retry_delay]
    assert 0.25 <= a.retry_delay <= 0.5
    assert b.duplicate_possible is unknown and b.phase == 'VALIDATED'
    assert b.response_received and b.usage_received and b.provider_request_id == 'gateway-synthetic'
    assert b.completion_id == 'completion-synthetic' and b.finish_reason == 'tool_calls'
    usage = run.budget.observed_usage()
    assert usage['transport_retries'] == 1
    assert usage['transport_http_attempts'] == 2
    assert usage['physical_posts'] == 1 + int(unknown)
    assert usage['provider_usage_unknown_posts'] == int(unknown)
    assert usage['field_repair'] == usage['regenerate'] == 0
    assert len(run.llm.candidates) == len(run.provider.responses) == 1
    saved = json.loads((run.run_dir / 'execution.json').read_text())['model_calls'][0]
    assert saved['transport_attempts'] == [a.model_dump(), b.model_dump()]


@pytest.mark.parametrize('fault,possible_post', [(httpx.ConnectError, False), (httpx.ReadTimeout, True)])
def test_observe_uncapped_retry_counts_usage_only_for_possible_posts(tmp_path, monkeypatch, fault, possible_post):
    run = fixture_run(tmp_path, budget_mode='observe', max_output_tokens=None)

    def handle(req, body, n):
        if n == 1:
            raise fault('synthetic fault')
        return returned(body)

    gateway = Gateway(monkeypatch, handle)
    result, _ = imaging(run)
    call, = run.budget.calls
    assert result and len(gateway.requests) == 2
    assert run.budget.totals() == (2, 80 + possible_post * call.estimated_input_tokens,
                                   None if possible_post else 15)
    usage = run.budget.observed_usage()
    assert usage['physical_posts'] == 1 + possible_post
    assert usage['provider_usage_unknown_posts'] == int(possible_post)


def test_observe_recovers_after_repeated_total_deadlines(tmp_path, monkeypatch):
    run = fixture_run(tmp_path, budget_mode='observe', max_output_tokens=None, request_timeout_seconds=0.05)
    bodies, delays = [], []

    async def handle(request):
        bodies.append(json.loads(request.content))
        if len(bodies) <= 4:
            await asyncio.sleep(10)  # The real HTTP adapter cancels the individual request.
        return returned(bodies[-1])

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    monkeypatch.setattr(transport.time, 'sleep', delays.append)
    output, record = imaging(run)
    call, = run.budget.calls
    assert output and record.transport_status == 'COMPLETED'
    assert len(bodies) == 5 and bodies == [bodies[0]] * 5 and len(delays) == 4
    failed = call.transport_attempts[:-1]
    assert all(row.failure_kind == 'total_timeout' and row.outcome_unknown for row in failed)
    assert all(row.retry_decision == 'retry' and row.timeouts['total'] == 0.05 for row in failed)
    assert call.transport_attempts[-1].duplicate_possible
    assert len({row.attempt_id for row in call.transport_attempts}) == 5
    assert len(run.llm.candidates) == len(run.provider.responses) == 1


def test_retry_phases_refresh_active_send_without_extending_retry_window(monkeypatch):
    now = 0
    monkeypatch.setattr(transport, 'time', SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(http, 'IDLE_TIMEOUT_SECONDS', 10)
    progress = transport.RetryProgress()
    progress.reached('REQUEST_SENT')
    now = 8
    progress.start_attempt()
    progress.reached('CONNECTING')
    now = 9
    progress.reached('REQUEST_SENT')
    assert progress.remaining(active=True) == 10
    assert progress.remaining() == 1
    progress.reached('RESPONSE_HEADERS_RECEIVED')
    assert progress.remaining() == 10


@pytest.mark.parametrize('remaining_invalid_value', ['1234', '调'])
def test_observe_stops_repair_when_the_same_fields_remain_invalid(tmp_path, monkeypatch, remaining_invalid_value):
    run = fixture_run(tmp_path, budget_mode='observe', max_output_tokens=None, request_timeout_seconds=None)

    def handle(_request, body, number):
        if number == 1:
            candidate = {'assessment': [{'statement': 'TBD', 'p_refs': ['P0001']} for _ in range(2)],
                         'specialty_details': {}}
        elif number == 2:
            candidate = {'edit_1': remaining_invalid_value, 'edit_2': 'TBD'}
        else:
            pytest.fail('The same invalid fields should stop structured recovery')
        return returned(body, candidate)

    gateway = Gateway(monkeypatch, handle)
    output, record = imaging(run)
    recovery = json.loads((run.run_dir / 'roles/imaging/recovery.json').read_bytes())
    original, repair = [row for row in recovery['validation_attempts'] if row['mode'] in {'submission', 'repair'}]
    assert output is None and record.execution_status == 'failed' and len(gateway.requests) == 2
    assert original['detected_problems'][0]['reason'] != repair['detected_problems'][0]['reason']
    assert repair['applied_fields'] == [['assessment', 0, 'statement']]
    assert all({tuple(p['path']) for p in attempt['detected_problems']}
               == {('assessment', i, 'statement') for i in range(2)}
               for attempt in (original, repair))


@pytest.mark.parametrize('operation', ['model', 'evidence'])
def test_observe_stops_after_repeated_post_inactivity(tmp_path, monkeypatch, operation):
    run = fixture_run(tmp_path, budget_mode='observe', request_timeout_seconds=None)
    sent = []

    async def handle(request):
        sent.append(request.method)
        trace = request.extensions['trace']
        for event in ('connection.connect_tcp.complete', 'http11.send_request_body.complete'):
            await trace(event, {})
        await asyncio.sleep(2)
        raise AssertionError('The inactive HTTP request should have been cancelled')

    monkeypatch.setattr(http, 'IDLE_TIMEOUT_SECONDS', 0.1)
    monkeypatch.setattr(transport, 'backoff', lambda *args: 0.01)
    monkeypatch.setattr(transport.time, 'sleep', lambda _: None)
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    if operation == 'model':
        output, record = imaging(run)
        assert output is None and record.transport_status == 'OUTCOME_UNKNOWN'
        first, attempt = run.budget.calls[0].transport_attempts
        assert sent == ['POST', 'POST']
        assert first.status == 'OUTCOME_UNKNOWN' and first.retry_decision == 'retry'
        assert attempt.duplicate_possible
    else:
        with pytest.raises(http.HTTPInactivityError):
            HTTPBudget(run.budget, 'prepare').run_tool('synthetic_read', lambda timeout: http.request(
                'GET', 'https://synthetic.invalid/evidence', timeout_seconds=timeout))
        attempt = run.budget.tool_details[0]['transport']
        assert sent == ['GET']
    assert attempt.failure_kind == 'transport_inactivity' and attempt.retry_decision == 'no_transport_progress'
    assert attempt.phase == 'REQUEST_SENT' and attempt.outcome_unknown
    assert attempt.timeouts['total'] is None


def test_observe_active_reply_can_exceed_the_idle_window(tmp_path, monkeypatch):
    run = fixture_run(tmp_path, budget_mode='observe', request_timeout_seconds=None)
    idle = 0.25

    class ActiveResponse(httpx.AsyncByteStream):
        def __init__(self, payload):
            self.payload = payload

        async def __aiter__(self):
            for i in range(0, len(self.payload), 80):
                await asyncio.sleep(0.08)
                yield self.payload[i:i + 80]

    def handle(_request, body, _number):
        return httpx.Response(200, stream=ActiveResponse(returned(body).content))

    monkeypatch.setattr(http, 'IDLE_TIMEOUT_SECONDS', idle)
    gateway = Gateway(monkeypatch, handle)
    output, record = imaging(run)
    attempt, = run.budget.calls[0].transport_attempts
    assert output and record.transport_status == 'COMPLETED'
    assert attempt.elapsed_ms > idle * 1000 and attempt.response_received
    assert len(gateway.requests) == 1 and not gateway.delays


@pytest.mark.parametrize('operation', ['model', 'evidence'])
def test_retry_can_finish_with_a_shorter_active_response(tmp_path, monkeypatch, operation):
    run = fixture_run(tmp_path, budget_mode='observe', request_timeout_seconds=None)
    attempts, delays = [], []
    idle = 0.4

    class Interrupted(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b' ' * 10000
            raise httpx.ReadError('synthetic interruption')

    class RetryResponse(httpx.AsyncByteStream):
        def __init__(self, content):
            self.content = content

        async def __aiter__(self):
            for byte in self.content[:5]:
                await asyncio.sleep(0.1)
                yield bytes([byte])
            yield self.content[5:]

    def handle(request):
        attempts.append(request.method)
        if len(attempts) == 1:
            return httpx.Response(200, stream=Interrupted())
        content = returned(json.loads(request.content)).content if operation == 'model' else b'{"ok":true}'
        return httpx.Response(200, stream=RetryResponse(content))

    monkeypatch.setattr(http, 'IDLE_TIMEOUT_SECONDS', idle)
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    monkeypatch.setattr(transport, 'backoff', lambda *_: 0.0)
    monkeypatch.setattr(transport.time, 'sleep', delays.append)
    if operation == 'model':
        output, record = imaging(run)
        assert output and record.transport_status == 'COMPLETED'
        first, second = run.budget.calls[0].transport_attempts
        assert attempts == ['POST', 'POST'] and first.retry_decision == 'retry'
        assert second.elapsed_ms > idle * 1000 and second.response_received
    else:
        response = HTTPBudget(run.budget, 'prepare').run_tool('synthetic_read', lambda timeout: http.request(
            'GET', 'https://synthetic.invalid/evidence', timeout_seconds=timeout))
        first, second = [row['transport'] for row in run.budget.tool_details]
        assert response.json() == {'ok': True} and attempts == ['GET', 'GET']
        assert first.retry_decision == 'retry' and second.elapsed_ms > idle * 1000 and second.response_received
    assert delays == [0.0]


@pytest.mark.parametrize('code,expected', [(408, 2), (429, 2), (500, 2), (502, 2), (503, 2),
                                          (504, 2), (401, 1), (403, 1), (422, 1), (501, 1), (307, 1)])
def test_status_policy_and_diagnostic_allowlist(tmp_path, monkeypatch, code, expected):
    run = fixture_run(tmp_path)
    def handle(req, body, n):
        if n == 1:
            return httpx.Response(code, headers={'Retry-After': '1', 'x-request-id': 'gateway-1',
                        'set-cookie': 'secret-cookie', 'x-secret': 'secret-header',
                        'Location': 'https://private.invalid/?private=query'}, json={'message': 'secret-error'})
        return returned(body)
    gateway = Gateway(monkeypatch, handle)
    result, record = imaging(run)
    call, = run.budget.calls
    assert len(gateway.requests) == run.budget.totals()[0] == expected
    a = call.transport_attempts[0]
    assert a.http_status == code and a.response_headers == {'retry-after': '1', 'x-request-id': 'gateway-1'}
    assert a.phase == 'RESPONSE_HEADERS_RECEIVED' and not a.response_received
    assert all(x not in call.model_dump_json() for x in ('secret-', 'private=query', 'synthetic-key', 'Patient A'))
    assert (result is not None) == (expected == 2)
    if expected == 2:
        assert gateway.delays == [1] and record.transport_status == 'COMPLETED'
    else:
        assert gateway.delays == [] and record.execution_status == 'failed'
        assert not run.llm.candidates and call.input_tokens is None


@pytest.mark.parametrize('fault,kind', [
    (caused(httpx.ConnectError('redacted'), ssl.SSLCertVerificationError(1, 'redacted')), 'tls'),
    (caused(httpx.ConnectError('CERTIFICATE_VERIFY_FAILED'), ssl.SSLEOFError(1, 'redacted')), 'tls'),
    (caused(httpx.ConnectError('redacted'), socket.gaierror(socket.EAI_NONAME, 'redacted')), 'dns'),
    (caused(httpx.ConnectError('redacted'), PermissionError(errno.EACCES, 'redacted')), 'connection_denied'),
    (httpx.ProxyError('redacted'), 'proxy_error'),
])
def test_permanent_connect_failure_stops(tmp_path, monkeypatch, fault, kind):
    def fail(*args):
        raise fault
    gateway = Gateway(monkeypatch, fail)
    run = fixture_run(tmp_path)
    output, record = imaging(run)
    attempt, = run.budget.calls[0].transport_attempts
    assert attempt.failure_kind == kind and attempt.retry_decision == 'non_retryable'
    assert attempt.errnos == ([fault.__cause__.errno] if fault.__cause__ else [])
    assert not output and record.transport_status == 'TRANSPORT_FAILED'
    assert len(gateway.requests) == 1 and gateway.delays == [] and run.provider.responses == []


@pytest.mark.parametrize('options,reason,count', [
    ({'max_transport_retries': 0}, 'transport_retry_budget', 1),
    ({'max_transport_retries': 1}, 'transport_retry_budget', 2),
    ({'max_model_requests': 1}, 'model_or_token_budget', 1),
    ({'max_total_output_tokens': 512}, 'model_or_token_budget', 1),
    ({'max_input_tokens': 13_000}, 'model_or_token_budget', 1),
    ({}, 'attempt_limit', 3),
])
def test_continuous_failure_charges_reserved_capacity(tmp_path, monkeypatch, options, reason, count):
    run = fixture_run(tmp_path, **options)
    monkeypatch.setattr(run, 'reserve_after', lambda stage: ())
    def fail(*_):
        raise httpx.ConnectError('private context')
    gateway = Gateway(monkeypatch, fail)
    out, record = imaging(run)
    call, = run.budget.calls
    assert len(gateway.requests) == count and len(gateway.delays) == count - 1
    assert call.transport_attempts[-1].retry_decision == reason and record.transport_status == 'TRANSPORT_FAILED'
    assert out is None and call.input_tokens is call.output_tokens is None
    assert run.budget.totals() == (count, count * call.estimated_input_tokens, count * 512)
    if count == 3:
        assert 0.5 <= gateway.delays[1] <= 1


def test_retry_after_date_exceeding_deadline_is_never_shortened(tmp_path, monkeypatch):
    after = format_datetime(datetime.fromtimestamp(transport.time.time() + 60, timezone.utc), usegmt=True)
    gateway = Gateway(monkeypatch, lambda *_: httpx.Response(429, headers={'Retry-After': after}))
    run = fixture_run(tmp_path)
    out, _ = imaging(run)
    attempt, = run.budget.calls[0].transport_attempts
    assert not out and not gateway.delays and attempt.retry_decision == 'deadline'
    assert attempt.response_headers['retry-after'] == after


def test_mid_body_disconnect_preserves_confirmed_phase_and_unknown_outcome(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"partial":'
            raise httpx.ReadError('synthetic-secret')
    connected = []
    async def stream(request):
        trace = request.extensions['trace']
        for event in transport.TRACE_PHASES:
            if not event.startswith('http2'):
                await trace(event, {'sensitive': 'do not serialize'})
        connected.append(1)
        return httpx.Response(200, headers={'request-id': 'trace-fixture'}, stream=Broken())
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda **kwargs: httpx.MockTransport(stream))
    monkeypatch.setattr(transport.time, 'sleep', lambda _: None)
    out, record = imaging(run)
    call, = run.budget.calls
    assert len(connected) == 2 and not out and record.transport_status == 'OUTCOME_UNKNOWN'
    assert run.provider.responses == run.llm.candidates == []
    for a in call.transport_attempts:
        assert a.phases == ['REQUEST_PREPARED','CONNECTING','CONNECTED','REQUEST_WRITING','REQUEST_SENT','RESPONSE_HEADERS_RECEIVED']
        assert a.outcome_unknown and a.http_status == 200 and a.provider_request_id == 'trace-fixture'
        assert not a.response_received and not a.usage_received
        assert 'serialize' not in a.model_dump_json()


@pytest.mark.parametrize('bad,mode', [('length','regenerate'), ('broken_json','regenerate'), ('bad_date','field_repair')])
def test_nontransport_errors_use_structural_budget(tmp_path, monkeypatch, bad, mode):
    run = fixture_run(tmp_path)
    def handle(req, body, n):
        if n == 1:
            raise httpx.ConnectError('temporary')
        answer = returned(body).json()
        choice = answer['choices'][0]
        if n == 2:
            if bad == 'length':
                choice['finish_reason'] = 'length'
            elif bad == 'broken_json':
                choice['message']['tool_calls'][0]['function']['arguments'] = '{'
            else:
                raw = {'patient_findings':[{'statement':'same text', 'p_refs':['P0001'],
                                           'observation_date':'2000-04','date_precision':'day'}], 'specialty_details':{}}
                choice['message']['tool_calls'][0]['function']['arguments'] = json.dumps(raw)
        elif bad == 'bad_date':
            return returned(body, {'edit_1': {'observation_date':'2000-04', 'date_precision':'month'}})
        return httpx.Response(200, json=answer)
    gateway = Gateway(monkeypatch, handle)
    result, _ = imaging(run)
    a, b = run.budget.calls
    assert result and b.operation == mode and a.transport_status == b.transport_status == 'COMPLETED'
    assert [len(c.transport_attempts) for c in (a,b)] == [2,1] and len(gateway.requests) == 3
    assert a.logical_request_id != b.logical_request_id and a.request_fingerprint != b.request_fingerprint
    assert [c['status'] for c in run.llm.candidates] == ['rejected','accepted']
    assert run.budget.observed_usage()[mode] == 1 and run.budget.transport_retries == 1
    if bad == 'bad_date':
        assert result.patient_findings[0].statement == 'same text' and b.schema_sha256 != a.schema_sha256


@pytest.mark.parametrize('defect', ['plain_text', 'stale_name', 'multiple_calls', 'empty_refusal'])
def test_kimi_auto_rejects_unbound_field_repair(tmp_path, monkeypatch, defect):
    run = fixture_run(tmp_path, model_name='kimi-k3.1-pro', temperature=0)

    def handle(_request, body, number):
        assert (body['temperature'], body['tool_choice']) == (1, 'auto')
        if number == 1:
            return returned(body, {'patient_findings': [{'statement': 'Synthetic observation.', 'p_refs': ['P0001'],
                             'observation_date': '2000-04', 'date_precision': 'day'}], 'specialty_details': {}})
        choice, = returned(body, {'edit_1': {'observation_date': '2000-04', 'date_precision': 'month'}}).json()['choices']
        if defect == 'plain_text':
            choice.update(finish_reason='stop', message={'content': 'Not a submission.'})
        elif defect == 'stale_name':
            choice['message']['tool_calls'][0]['function']['name'] = gateway.requests[0]['tools'][0]['function']['name']
        elif defect == 'multiple_calls':
            choice['message']['tool_calls'] *= 2
        else:
            choice['message'].update(role='assistant', refusal='')
        return httpx.Response(200, json={'id': 'synthetic', 'choices': [choice]})

    gateway = Gateway(monkeypatch, handle)
    result, record = imaging(run)
    assert [call.operation for call in run.budget.calls] == ['initial', 'field_repair']
    if defect == 'empty_refusal':
        assert result.patient_findings[0].date_precision == 'month'
        assert record.candidate_integrity == 'full'
    else:
        assert result is None and record.execution_status == 'failed'
        assert all(row['status'] == 'rejected' for row in run.llm.candidates)


@pytest.mark.parametrize('reply_kind', ['content', 'plain_text', 'stale_name', 'function_call', 'multiple_calls',
                                        'mixed', 'tool_with_prose', 'non_assistant', 'refusal'])
def test_observe_binds_structured_patches_to_the_current_request(tmp_path, monkeypatch, reply_kind):
    run = fixture_run(tmp_path, model_name='kimi-k3.1-pro', budget_mode='observe')
    assessment = {'statement': 'Synthetic source observation.', 'p_refs': ['P0001']}

    def handle(_request, body, number):
        assert body['messages'][0]['content'].startswith(KIMI_TOOL_INSTRUCTION)
        assert body['tool_choice'] == 'auto' and len(body['tools']) == 1
        if number == 1:
            action = {'action': '安排虚构影像复查。',
                      'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}
            return returned(body, {'assessment': [assessment], 'proposed_actions': [action], 'specialty_details': {}})
        patch = {'edit_1': '根据临床变化决定复查时机。'}
        answer = returned(body, patch).json()
        choice, = answer['choices']
        choice['finish_reason'] = 'stop'
        if reply_kind == 'content':
            choice['message'] = {'content': json.dumps(patch, ensure_ascii=False)}
        elif reply_kind == 'plain_text':
            choice['message'] = {'content': 'Unstructured reply.'}
        elif reply_kind == 'stale_name':
            choice['message']['tool_calls'][0]['function']['name'] = gateway.requests[0]['tools'][0]['function']['name']
        elif reply_kind == 'function_call':
            choice['message']['function_call'] = choice['message'].pop('tool_calls')[0]['function']
            choice['finish_reason'] = 'function_call'
        elif reply_kind == 'mixed':
            choice['message']['content'] = json.dumps(patch)
        elif reply_kind == 'tool_with_prose':
            choice['message']['content'] = '[note] Synthetic context for the tool call.'
        elif reply_kind == 'multiple_calls':
            choice['message']['tool_calls'] *= 2
        elif reply_kind == 'non_assistant':
            choice['message'] = {'role': 'user', 'content': 'Synthetic content.'}
        else:
            choice['message'] = {'role': 'assistant', 'content': 'Synthetic refusal.', 'refusal': 'Synthetic refusal.'}
        return httpx.Response(200, json=answer)

    gateway = Gateway(monkeypatch, handle)
    output, record = imaging(run)
    assert len(gateway.requests) == 2
    if reply_kind in ('content', 'function_call', 'tool_with_prose'):
        expected_format = 'tool_calls' if reply_kind == 'tool_with_prose' else reply_kind
        assert run.provider.responses[-1]['structured_format'] == expected_format
        assert run.budget.calls[-1].status == 'completed'
        assert run.llm.candidates[-1]['status'] == 'accepted'
        assert record.candidate_integrity == 'full'
        assert output.assessment[0].statement == assessment['statement']
        assert output.proposed_actions[0].rationale == '根据临床变化决定复查时机。'
        return
    assert run.budget.calls[-1].status == 'failed'
    assert run.llm.candidates[-1]['status'] == 'rejected'
    if reply_kind == 'plain_text':
        assert output.assessment[0].statement == assessment['statement']
        assert output.proposed_actions == []
        assert record.candidate_integrity == 'partial'
        assert [item.location for item in record.isolated_items] == ['proposed_actions/0']
        assert run.llm.candidates[0]['accepted_after'] == 'missing_tool_patch'
    else:
        assert output is None
        assert record.execution_status == 'failed'


@pytest.mark.parametrize('fault_stage', ['imaging', 'orchestrator', 'evidence_auditor'])
def test_scheduler_retries_only_post_and_preserves_independent_results(tmp_path, monkeypatch, fault_stage):
    from test_execution import ScriptedProvider
    run = fixture_run(tmp_path)
    visits = []
    monkeypatch.setattr(run.retrieval, 'load_catalog', lambda: [])
    monkeypatch.setattr(run.retrieval, 'retrieve', lambda phase, *_: visits.append(phase))
    monkeypatch.setattr(run.retrieval, 'labels', lambda _: visits.append('labels'))
    script = ScriptedProvider()
    hit = []
    def handle(req, body, n):
        if run.provider.stage == fault_stage:
            hit.append(n)
            if fault_stage != 'imaging' or len(hit) == 1:
                raise httpx.RemoteProtocolError('synthetic')
        context = json.JSONDecoder().raw_decode(body['messages'][1]['content'])[0]
        return returned(body, script.reply(run.provider.stage, context))
    gateway = Gateway(monkeypatch, handle)
    result = run.execute()
    assert len(hit) == 2 and visits == ['prepare','imaging','neurosurgery','labels','oncology_pharmacy']
    assert len(result.report.specialists) == 6 and all(row.opinion for row in run.specialists)
    assert len(gateway.requests) == run.budget.observed_usage()['transport_http_attempts']
    read = lambda name: json.loads((run.run_dir / name).read_text())
    if fault_stage == 'evidence_auditor':
        assert result.report.review_status == 'unavailable' and result.report.decision is not None
        assert read('drafts/initial_review.json')['findings'] is None
        assert read('drafts/research_review.json')['decision'] == read('drafts/initial.json')
        assert '问题数量未知' in (run.run_dir / 'drafts/research_review.md').read_text()
    elif fault_stage == 'orchestrator':
        assert result.report.decision is None and result.report.review_status == 'not_generated'
        assert not [c for c in run.budget.calls if c.stage == 'evidence_auditor']
        assert read('drafts/research_review.json')['decision'] is None
    else:
        assert result.report.review_status == 'reviewed'
        assert len(read('roles/imaging/candidates.json')) == 1


def test_shared_adapter_cannot_reuse_previous_candidate_on_failed_run(tmp_path, monkeypatch):
    old = fixture_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda req, body, n: returned(body) if n == 1 else httpx.Response(503))
    assert imaging(old)[0]
    fresh = Run(old.config, tmp_path, old.provider, input_bytes=b'SYNTHETIC_TEST_ONLY B', clinical_as_of=None, knowledge_cutoff=None)
    assert fresh.provider is not old.provider and not fresh.provider.responses
    assert imaging(fresh)[0] is None and fresh.last_submission is None
    assert len(old.provider.responses) == 1 and fresh.provider.responses == fresh.llm.candidates == []
    assert len(gateway.requests) == 4 and old.run_dir != fresh.run_dir
    assert old.budget.calls[0].logical_request_id != fresh.budget.calls[0].logical_request_id


def test_observe_retry_uses_the_current_stage_deadline(tmp_path, monkeypatch):
    run = fixture_run(tmp_path, budget_mode='observe', wall_time_seconds=5, finalize_reserve_seconds=0)
    def handle(req, body, n):
        if n == 1:
            raise httpx.ConnectError('synthetic refusal')
        return returned(body)
    gateway = Gateway(monkeypatch, handle)
    result, record = imaging(run)
    assert result is not None and record.transport_status == 'COMPLETED'
    assert len(gateway.requests) == 2 and len(gateway.delays) == 1


@pytest.mark.parametrize('currency,expected', [('USD', {'amount': 0.5, 'currency': 'USD'}), (None, 'unknown')])
def test_observe_sums_costs_with_a_reported_currency(tmp_path, monkeypatch, currency, expected):
    run = fixture_run(tmp_path, budget_mode='observe')

    def handle(req, body, n):
        response = returned(body).json()
        response['usage']['cost'] = 0.25
        if currency is not None:
            response['usage']['currency'] = currency
        return httpx.Response(200, json=response)

    Gateway(monkeypatch, handle)
    assert imaging(run)[0]
    assert imaging(run)[0]
    assert [call.provider_cost for call in run.budget.calls] == [0.25, 0.25]
    assert run.budget.observed_usage()['provider_cost'] == expected


def test_elapsed_during_write_ahead_releases_unsent_budget(tmp_path, monkeypatch):
    from time import monotonic
    run = fixture_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda *args: pytest.fail('POST after deadline'))
    checkpoint = run.budget.checkpoint
    def expire():
        if run.budget.pending and run.budget.pending.transport_attempts:
            run.budget.deadline = monotonic() - 1
        checkpoint()
    monkeypatch.setattr(run.budget, 'checkpoint', expire)
    result, record = imaging(run)
    assert result is None and record.execution_status == 'not_attempted'
    assert run.budget.totals() == (0, 0, 0) and not gateway.requests
    call, = run.budget.calls
    assert call.transport_attempts == [] and call.transport_status == 'TRANSPORT_FAILED'
    assert call.input_tokens is call.output_tokens is None


def test_logical_row_distinguishes_gateway_and_completion_id(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    Gateway(monkeypatch, lambda req, body, n: returned(body))
    assert imaging(run)[0]
    call, = run.budget.calls
    assert call.provider_request_id == 'gateway-synthetic'
    assert call.completion_id == 'completion-synthetic'


def test_research_history_uses_reviews_produced_in_this_run(tmp_path, monkeypatch):
    from test_execution import ScriptedProvider, config
    from mdt_v10_multi.models import ReviewRecord
    run = Run(config(), tmp_path, ScriptedProvider(), input_bytes=b'SYNTHETIC_TEST_ONLY card',
              clinical_as_of=None, knowledge_cutoff=None)
    finalize = run.finalize
    def substitute(prepared, draft, review, **kwargs):
        stale = review.model_dump(mode='json')
        stale['run_id'] = 'old-test-run'
        run.write('drafts/initial_review.json', stale)
        result = finalize(prepared, draft, review, **kwargs)
        assert not run.audit_matches(draft, ReviewRecord.model_validate(stale))
        return result
    monkeypatch.setattr(run, 'finalize', substitute)
    run.execute()
    history = json.loads((run.run_dir / 'drafts/research_review.json').read_bytes())['review_history']
    assert [r['run_id'] for r in history] == [run.run_dir.name]
    history[0].pop('findings')
    assert ReviewRecord.model_validate(history[0]).findings is None


def test_write_ahead_disk_failure_aborts_before_post(tmp_path, monkeypatch):
    from mdt_v10.llm import ReceiptWriteError
    run = fixture_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda *_: pytest.fail('no durable reservation'))
    original = run.budget.checkpoint
    def fail():
        if run.budget.pending and run.budget.pending.transport_attempts:
            raise OSError(errno.ENOSPC, 'fixture')
        original()
    monkeypatch.setattr(run.budget, 'checkpoint', fail)
    with pytest.raises(ReceiptWriteError):
        imaging(run)
    assert not gateway.requests and not run.llm.candidates and not run.stages
    assert run.budget.totals() == (0, 0, 0)


def test_mixed_failures_preserve_uncertainty_even_if_last_was_unsent(tmp_path, monkeypatch):
    run = fixture_run(tmp_path, max_transport_retries=1)
    def fail(req, body, n):
        if n == 1:
            raise httpx.ReadTimeout('synthetic')
        raise httpx.ConnectTimeout('synthetic')
    Gateway(monkeypatch, fail)
    result, record = imaging(run)
    assert result is None and record.transport_status == 'OUTCOME_UNKNOWN'
    assert [a.outcome_unknown for a in run.budget.calls[0].transport_attempts] == [True, False]
    assert run.budget.observed_usage()['output_tokens'] is None


def test_cancelled_backoff_does_not_create_a_phantom_attempt(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    def fail(*_):
        raise httpx.RemoteProtocolError('synthetic')
    gateway = Gateway(monkeypatch, fail)
    def cancel(seconds):
        raise KeyboardInterrupt()
    monkeypatch.setattr(transport.time, 'sleep', cancel)
    with pytest.raises(KeyboardInterrupt):
        imaging(run)
    call, = run.budget.calls
    assert call.transport_status == 'OUTCOME_UNKNOWN' and len(gateway.requests) == 1
    assert run.budget.transport_retries == 0
    assert call.transport_attempts[0].retry_decision == 'backoff_interrupted'


def test_diagnostic_ids_cannot_echo_credential(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    def handle(req, body, n):
        key = req.headers['authorization'].split()[1]
        raw = returned(body).json()
        raw.update(id=key, model='gateway-' + key)
        return httpx.Response(200, json=raw, headers={'x-request-id':key,'cf-ray':'prefix-' + key})
    Gateway(monkeypatch, handle)
    assert imaging(run)[0]
    call, = run.budget.calls
    assert call.model_name is call.completion_id is call.provider_request_id is None
    assert not call.transport_attempts[0].response_headers
    assert run.provider.api_key not in (run.run_dir / 'execution.json').read_text()


def test_http_observation_omits_echoed_form_api_key(monkeypatch):
    def respond(_request):
        return httpx.Response(200, headers={'x-request-id': 'synthetic-form-secret', 'cf-ray': 'trace-fixture'})

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(respond))
    attempt = transport.TransportAttempt(number=1, timeouts=http.timeout_settings(None))
    token = http.observation.set((attempt, None, None, None))
    try:
        http.request('POST', 'https://synthetic.invalid', timeout_seconds=None, data={'api_key': 'synthetic-form-secret'})
    finally:
        http.observation.reset(token)
    assert attempt.response_headers == {'cf-ray': 'trace-fixture'}
    assert attempt.provider_request_id is None


def test_freeze_keeps_answered_roles_next_to_failed_requests(tmp_path, monkeypatch):
    from scripts.v10_1_freeze_candidates import entries, matches_completion
    run = fixture_run(tmp_path)
    Gateway(monkeypatch, lambda req, body, n: returned(body) if n == 1 else httpx.Response(401))
    assert imaging(run)[0]
    assert run.chair(Preparation(), synthesis_mode='provisional') is None
    rows = list(entries(run.run_dir))
    assert len(rows) == 1 and rows[0]['stage'] == 'imaging'
    wire = {'response':{'id':'completion-synthetic'}}
    assert matches_completion({'provider_request_id':'completion-synthetic'}, wire)
    assert not matches_completion({'provider_request_id':'completion-synthetic', 'completion_id':None}, wire)
    assert not matches_completion({'provider_request_id':'completion-synthetic', 'completion_id':'other'}, wire)


def test_freeze_pairs_legacy_transport_receipts_by_function_name(tmp_path, monkeypatch):
    from scripts.v10_1_freeze_candidates import matches_completion

    run = fixture_run(tmp_path)
    Gateway(monkeypatch, lambda _request, body, _number: returned(body))
    assert imaging(run)[0]
    call = json.loads((run.run_dir / 'execution.json').read_text())['model_calls'][0]
    wire, = run.provider.responses
    assert matches_completion(call, wire)

    old_wire = {key: value for key, value in wire.items()
                if key not in {'logical_request_id', 'physical_attempt_id', 'structured_format', 'structured_error'}}
    assert not matches_completion(call, old_wire)
    assert not matches_completion(call, wire | {'physical_attempt_id': 'other'})
    assert not matches_completion(call, wire | {'structured_format': 'content'})
    assert not matches_completion(call, wire | {'response': wire['response'] | {'usage': {}}})

    old_call = {key: value for key, value in call.items()
                if key not in {'provider_envelope_sha256', 'provider_receipt_sha256'}}
    assert matches_completion(old_call, old_wire)
    assert not matches_completion(old_call, old_wire | {'expected_function': 'wrong_dispatch'})
    assert not matches_completion(old_call, old_wire | {'logical_request_id': 'wrong_dispatch'})
    assert not matches_completion(old_call, old_wire | {
        'provider_envelope': old_wire['provider_envelope'] | {'id': 'wrong_completion'}})
    old_call['transport_attempts'][-1]['finish_reason'] = 'length'
    assert not matches_completion(old_call, old_wire)


def test_concurrent_runs_with_shared_initial_adapter_are_isolated(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    sync = Barrier(2)
    first = fixture_run(tmp_path)
    second = Run(first.config, tmp_path, first.provider, input_bytes=b'SYNTHETIC_TEST_ONLY mint', clinical_as_of=None,
                 knowledge_cutoff=None)
    def handle(req, body, n):
        text = json.loads(body['messages'][1]['content'])['patient_spans'][0]['text']
        sync.wait(timeout=3)
        return returned(body, {'assessment':[{'statement':text,'p_refs':['P0001']}], 'specialty_details':{}})
    Gateway(monkeypatch, handle)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outputs = list(pool.map(imaging, [first, second]))
    for (value, record), run in zip(outputs, (first, second), strict=True):
        assert value.assessment[0].statement == run.spans[0].text and record.execution_status == 'completed'
        assert run.provider.responses[0]['expected_function'] == 'ImagingAssessment'
        assert run.provider.responses[0]['logical_request_id'] == run.budget.calls[0].logical_request_id
    assert first.provider is not second.provider
    assert first.budget.calls[0].logical_request_id != second.budget.calls[0].logical_request_id


def test_new_run_never_inherits_an_active_synthetic_error_collector(tmp_path, monkeypatch):
    first = fixture_run(tmp_path)
    captured = []
    first.provider.synthetic_error_capture = lambda *_args, **_kwargs: captured.append('response body')
    second = Run(first.config, tmp_path, first.provider, input_bytes=b'SYNTHETIC_TEST_ONLY B',
                 clinical_as_of=None, knowledge_cutoff=None)
    Gateway(monkeypatch, lambda *_: httpx.Response(401, json={'error':'belongs to its run'}))
    assert imaging(second)[0] is None
    assert captured == []
    assert imaging(first)[0] is None and captured == ['response body']


def test_observe_http_429_enforces_60s_cooldown_and_recovers(tmp_path, monkeypatch):
    run = fixture_run(tmp_path, budget_mode='observe', max_output_tokens=None,
                      request_timeout_seconds=None, max_transport_retries=6)

    def handle(_req, body, n):
        if n == 1:
            return httpx.Response(429)
        if n == 2:
            return httpx.Response(429, headers={'Retry-After': '10'})
        if n == 3:
            return httpx.Response(429, headers={'Retry-After': '75'})
        return returned(body)

    gateway = Gateway(monkeypatch, handle)
    result, record = imaging(run)
    assert result and record.transport_status == 'COMPLETED'
    assert len(gateway.requests) == 4
    assert gateway.delays == [60.0, 60.0, 75.0]

