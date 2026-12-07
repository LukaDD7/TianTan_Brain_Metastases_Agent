"""One frozen Boyue POST, with separately metered attempts and content-free diagnostics."""
from __future__ import annotations

import errno
import hashlib
import json
import math
import random
import re
import socket
import ssl
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from itertools import count
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from pydantic import Field

from mdt_v10 import http
from mdt_v10.llm import BudgetExhausted, LLMCallError, ReceiptWriteError
from mdt_v10.models import StrictModel


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def decode_json(value):
    """Reject ambiguous JSON before object-form tool arguments can lose duplicate keys."""
    def unique_object(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError('duplicate key in Provider JSON')
        return result

    def invalid_constant(_value):
        raise ValueError('non-finite number in Provider JSON')

    return json.loads(value, object_pairs_hook=unique_object, parse_constant=invalid_constant)


def safe_id(value, credential=None):
    if not isinstance(value, str) or credential and credential in value:
        return None
    return value if re.fullmatch(r'[A-Za-z0-9._:-]{1,160}', value) else None


def tool_reply_fields(envelope):
    """Read the same completion and function fields during intake and archive verification."""
    choices = envelope.get('choices')
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    message = first.get('message')
    if not isinstance(message, dict):
        message = {}
    calls = message.get('tool_calls')
    tool = calls[0] if isinstance(calls, list) and len(calls) == 1 and isinstance(calls[0], dict) else {}
    function = tool.get('function')
    if not isinstance(function, dict):
        function = {}
    ambiguous = (
        (isinstance(choices, list) and len(choices) > 1)
        or message.get('function_call') is not None
        or message.get('role') not in (None, 'assistant')
        or message.get('refusal') not in (None, '')
    )
    finish = first.get('finish_reason')
    if finish not in (None, 'stop', 'tool_calls', 'length', 'content_filter', 'function_call'):
        finish = 'other'
    return message, function, ambiguous, finish


def has_tool_name_markup(expected, returned):
    return (isinstance(returned, str) and returned.startswith(expected)
            and re.fullmatch(r'</[A-Za-z_][A-Za-z0-9_-]*>', returned[len(expected):]) is not None)


class TransportAttempt(StrictModel):
    attempt_id: str = Field(default_factory=lambda: uuid4().hex)
    number: int
    started_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    elapsed_ms: float = 0
    timeouts: dict[str, float | None]
    phase: str = 'REQUEST_PREPARED'
    phases: list[str] = Field(default_factory=lambda: ['REQUEST_PREPARED'])
    exception_type: str | None = None
    cause_chain: list[str] = Field(default_factory=list)
    errnos: list[int] = Field(default_factory=list)
    failure_kind: str | None = None
    http_status: int | None = None
    http_version: str | None = None
    response_headers: dict[str, str] = Field(default_factory=dict)
    provider_request_id: str | None = None
    completion_id: str | None = None
    response_received: bool = False  # complete body, even when the envelope is unusable
    usage_received: bool = False
    finish_reason: str | None = None
    retry_decision: str = 'none'
    retry_delay: float = 0
    duplicate_possible: bool = False
    outcome_unknown: bool = True  # conservative if the process disappears during I/O
    status: str = 'IN_PROGRESS'

    @property
    def post_observed_or_uncertain(self):
        return (self.outcome_unknown or self.response_received or self.http_status is not None
                or 'REQUEST_WRITING' in self.phases or 'REQUEST_SENT' in self.phases)

    def mark(self, phase):
        if phase != self.phase:
            self.phases.append(phase)
            self.phase = phase
            if progress := http.inactivity.get():
                progress.reached(phase)

    async def trace(self, event, _info):
        # Trace info includes sockets, raw headers and request objects. Never serialize it.
        phase = TRACE_PHASES.get(event)
        if phase:
            self.mark(phase)

    def headers(self, response, credential):
        self.http_status = response.status_code
        version = response.extensions.get('http_version')
        if version in (b'HTTP/1.0', b'HTTP/1.1', b'HTTP/2'):
            self.http_version = version.decode('ascii')
        for key in ('x-request-id', 'request-id', 'x-b3-traceid', 'cf-ray'):
            value = safe_id(response.headers.get(key), credential)
            if value:
                self.response_headers[key] = value
        self.provider_request_id = self.response_headers.get('x-request-id') or self.response_headers.get('request-id')
        raw = response.headers.get('retry-after')
        if raw and not (credential and credential in raw) and retry_after(raw) is not None:
            self.response_headers['retry-after'] = raw
        self.mark('RESPONSE_HEADERS_RECEIVED')


TRACE_PHASES = {
    'connection.connect_tcp.started': 'CONNECTING',
    'connection.connect_tcp.complete': 'CONNECTED',
    'http11.send_request_headers.started': 'REQUEST_WRITING',
    'http11.send_request_body.complete': 'REQUEST_SENT',
    'http2.send_request_headers.started': 'REQUEST_WRITING',
    'http2.send_request_body.complete': 'REQUEST_SENT',
}
PROGRESS_PHASES = {phase: rank for rank, phase in enumerate((
    'CONNECTING', 'CONNECTED', 'REQUEST_WRITING', 'REQUEST_SENT',
    'RESPONSE_HEADERS_RECEIVED', 'RESPONSE_BODY_RECEIVED',
))}


class RetryProgress:
    def __init__(self):
        self.phase = -1
        self.response_bytes = 0
        self.last_progress = time.monotonic()
        self.start_attempt()

    def start_attempt(self):
        self.attempt_phase = -1
        self.last_attempt_activity = None

    def reached(self, phase):
        rank = PROGRESS_PHASES.get(phase, -1)
        now = time.monotonic()
        if rank > self.attempt_phase:
            self.attempt_phase, self.last_attempt_activity = rank, now
        if rank > self.phase:
            self.phase, self.last_progress = rank, now

    def received(self, size):
        now = time.monotonic()
        self.last_attempt_activity = now
        if size > self.response_bytes:
            self.response_bytes, self.last_progress = size, now

    def remaining(self, *, active=False):
        # Keep the active send alive while it advances through its own phases.
        # Only progress beyond past attempts extends the window for retrying.
        last = self.last_progress
        if active and self.last_attempt_activity is not None:
            last = max(last, self.last_attempt_activity)
        return http.IDLE_TIMEOUT_SECONDS - (time.monotonic() - last)

    def pause(self, attempt):
        delay = backoff(attempt.number, attempt.response_headers.get('retry-after'))
        return delay if delay < self.remaining() else None


@dataclass(frozen=True)
class Failure:
    kind: str
    retries: int = 0
    unknown: bool = False


class TransportFailure(LLMCallError):
    """Safe summary. Exception objects and their messages stay out of receipts."""


def transition(call, state):
    call.transport_status = state
    if not call.transport_states or call.transport_states[-1] != state:
        call.transport_states.append(state)


def exception_chain(exc):
    queue, result, seen = [exc], [], set()
    while queue:
        error = queue.pop(0)
        if id(error) in seen:
            continue
        seen.add(id(error))
        result.append(error)
        cause = error.__cause__ or error.__context__
        if cause:
            queue.append(cause)
        if isinstance(error, BaseExceptionGroup):
            queue.extend(error.exceptions)
    return result


def classify(exc, attempt):
    chain = exception_chain(exc)
    attempt.exception_type = type(exc).__name__
    attempt.cause_chain = [type(item).__name__ for item in chain]
    attempt.errnos = list(dict.fromkeys(e.errno for e in chain if isinstance(e, OSError) and e.errno is not None))
    def has(types):
        return any(isinstance(e, types) for e in chain)

    code = attempt.http_status
    if code is None:
        code = next((e.status_code for e in chain if isinstance(e, http.HTTPRequestError) and e.status_code), None)
        attempt.http_status = code
    if code is not None and not 200 <= code < 300:
        temporary = code in (408, 429, 500, 502, 503, 504)
        return Failure(f'http_{code}', 2 if temporary else 0, code == 408 or 500 <= code < 600)
    if has(http.HTTPInactivityError):
        return Failure('transport_inactivity', unknown=attempt.phase not in ('CONNECTING', 'CONNECTED'))
    # Nonblocking TLS reads and writes appear in the exception context when an
    # already-sent HTTP request times out. They do not identify a TLS failure.
    certificate_error = (has(ssl.SSLCertVerificationError)
                         or any('certificate_verify_failed' in str(e).lower() for e in chain))
    tls_eof = has(ssl.SSLEOFError) and not certificate_error
    tls_error = certificate_error or any(isinstance(e, ssl.SSLError)
        and not isinstance(e, (ssl.SSLWantReadError, ssl.SSLWantWriteError)) for e in chain)
    if has((httpx.ReadError, httpx.ReadTimeout, httpx.WriteError, httpx.WriteTimeout, httpx.RemoteProtocolError)):
        fault = next(e for e in chain if isinstance(e, (httpx.ReadError, httpx.ReadTimeout, httpx.WriteError,
                                                        httpx.WriteTimeout, httpx.RemoteProtocolError)))
        return Failure(type(fault).__name__, 0 if tls_error and not tls_eof else 1, True)
    if tls_error:
        sent = any(phase in attempt.phases for phase in ('REQUEST_WRITING', 'REQUEST_SENT'))
        if tls_eof and not sent and attempt.phase in ('CONNECTING', 'CONNECTED'):
            return Failure('tls_handshake_eof', 1)
        if tls_eof and sent:
            return Failure('tls_response_eof', 1, True)
        return Failure('tls', unknown=sent)
    if has(socket.gaierror):
        return Failure('dns', 2 if all(e.errno == socket.EAI_AGAIN for e in chain if isinstance(e, socket.gaierror)) else 0)
    if has(httpx.ConnectTimeout):
        return Failure('connect_timeout', 2)
    if has(httpx.ProxyError):
        return Failure('proxy_error')
    if has(httpx.PoolTimeout):
        return Failure('pool_timeout', 1)
    if has(httpx.ConnectError) or has(ConnectionRefusedError):
        writing = 'REQUEST_WRITING' in attempt.phases or 'REQUEST_SENT' in attempt.phases
        if has(PermissionError):
            return Failure('connection_denied', unknown=writing)
        return Failure('connection_refused' if errno.ECONNREFUSED in attempt.errnos else 'connect_error', 2, writing)
    if has((ConnectionResetError, BrokenPipeError)):
        return Failure('connection_reset', 1, True)
    if has(TimeoutError):
        # An outer deadline does not identify a DNS, socket or TLS failure.
        return Failure('total_timeout', 0, attempt.phase not in ('CONNECTING', 'CONNECTED'))
    return Failure('transport_error', 0, attempt.phase not in ('CONNECTING', 'CONNECTED'))


def retry_after(raw):
    if not isinstance(raw, str) or len(raw) > 64:
        return None
    if re.fullmatch(r'[0-9]+', raw):
        return float(raw)
    # Only store the standard HTTP date, never arbitrary text accepted by a lenient parser.
    if not re.fullmatch(r'[A-Z][a-z]{2}, \d{2} [A-Z][a-z]{2} \d{4} \d{2}:\d{2}:\d{2} GMT', raw):
        return None
    try:
        return max(0.0, parsedate_to_datetime(raw).timestamp() - time.time())
    except (ValueError, OverflowError, OSError):
        return None


def backoff(number, raw):
    base = min(60, 0.25 * 2 ** min(number - 1, 8))
    return max(retry_after(raw) or 0, base + random.uniform(0, base))


def send(ledger, body, endpoint, api_key, execution_id, timeout, *, error_capture=None, response_capture=None):
    call = ledger.pending
    if (call is None or call.stage != ledger.stage or call.logical_request_id != execution_id
            or not execution_id or call.transport_attempts):
        raise RuntimeError('transport requires a fresh reserved logical request')
    call.endpoint_hostname = urlsplit(endpoint).hostname
    call.provider = 'boyue'
    call.requested_model = body['model']
    call.request_fingerprint = fingerprint(body)
    if body.get('tools'):
        parameters = body['tools'][0]['function']['parameters']
        call.schema_sha256 = hashlib.sha256(json.dumps(parameters, sort_keys=True).encode()).hexdigest()
    observe = ledger.config.budget_mode == 'observe'
    deadline = min(time.monotonic() + timeout, ledger.stage_deadline)
    attempts = call.transport_attempts
    progress = RetryProgress() if observe else None

    def dispatch_window(number):
        remaining = ledger.dispatch_timeout(timeout)
        if observe:
            return remaining
        remaining = min(deadline - time.monotonic(), remaining)
        return min(remaining, ledger.retry_seconds()) if number > 1 else remaining

    def checkpoint():
        try:
            ledger.checkpoint()
        except OSError as exc:
            raise ReceiptWriteError('transport receipt could not be persisted') from exc

    def stop(reason):
        attempts[-1].retry_decision = reason
        status = 'OUTCOME_UNKNOWN' if any(a.outcome_unknown for a in attempts) else 'TRANSPORT_FAILED'
        transition(call, status)
        checkpoint()
        raise TransportFailure(f'{attempts[-1].failure_kind}: {status} ({reason})') from None

    for number in count(1):
        if attempts:
            reason = ledger.retry_block(call)
            if reason:
                stop(reason)
            if progress and progress.remaining() <= 0:
                stop('no_transport_progress')
        remaining = dispatch_window(number)
        if remaining <= 0:
            if attempts:
                stop('deadline')
            transition(call, 'TRANSPORT_FAILED')
            raise BudgetExhausted('stage deadline before first HTTP attempt')
        wire_timeout = remaining if math.isfinite(remaining) else None
        attempt = TransportAttempt(number=number, timeouts=http.timeout_settings(wire_timeout),
                                   duplicate_possible=bool(attempts))
        attempts.append(attempt)
        transition(call, 'IN_PROGRESS')
        try:
            ledger.reserve_physical(call, attempt)
            checkpoint()  # write-ahead, before the POST
        except BudgetExhausted:
            attempts.pop()
            ledger.release_unsent(call, attempt.attempt_id)
            if attempts:
                stop('model_or_token_budget')
            transition(call, 'TRANSPORT_FAILED')
            raise
        except BaseException:
            attempts.pop()  # no dispatch without a durable reservation
            ledger.release_unsent(call, attempt.attempt_id)
            transition(call, 'OUTCOME_UNKNOWN' if any(a.outcome_unknown for a in attempts) else 'TRANSPORT_FAILED')
            raise
        started = time.monotonic()
        remaining = min(remaining, dispatch_window(number))
        if remaining <= 0:
            attempts.pop()  # positively unsent
            ledger.release_unsent(call, attempt.attempt_id)
            if attempts:
                stop('deadline')
            transition(call, 'TRANSPORT_FAILED')
            raise BudgetExhausted('stage deadline before HTTP dispatch')
        if progress and progress.remaining() <= 0:
            attempts.pop()
            ledger.release_unsent(call, attempt.attempt_id)
            if attempts:
                stop('no_transport_progress')
            transition(call, 'TRANSPORT_FAILED')
            raise TransportFailure('no transport progress before HTTP dispatch')
        wire_timeout = remaining if math.isfinite(remaining) else None
        attempt.timeouts = http.timeout_settings(wire_timeout)
        token = http.observation.set((attempt, error_capture, api_key, response_capture))
        idle_token = http.inactivity.set(progress)
        try:
            response = http.request('POST', endpoint, timeout_seconds=wire_timeout, headers={'Authorization': f'Bearer {api_key}'},
                                    json=body)
            if attempt.http_status is None:
                attempt.headers(response, api_key)
            attempt.response_received = True
            attempt.mark('RESPONSE_BODY_RECEIVED')
            if not 200 <= response.status_code < 300:
                raise http.HTTPRequestError('HTTP status failure', status_code=response.status_code)
        except ReceiptWriteError as exc:
            attempt.exception_type = type(exc).__name__
            attempt.cause_chain = [type(error).__name__ for error in exception_chain(exc)]
            attempt.failure_kind = 'receipt_integrity'
            attempt.outcome_unknown = not attempt.response_received
            attempt.status = 'OUTCOME_UNKNOWN' if attempt.outcome_unknown else 'TRANSPORT_FAILED'
            attempt.retry_decision = 'non_retryable'
            transition(call, attempt.status)
            raise
        except (http.HTTPRequestError, httpx.RequestError, OSError) as exc:
            if attempt.phase == 'REQUEST_PREPARED':
                attempt.mark('UNKNOWN')
            failure = classify(exc, attempt)
            attempt.failure_kind, attempt.outcome_unknown = failure.kind, failure.unknown
            attempt.status = 'OUTCOME_UNKNOWN' if failure.unknown else 'TRANSPORT_FAILED'
        except BaseException:
            attempt.status = 'OUTCOME_UNKNOWN'
            transition(call, 'OUTCOME_UNKNOWN')
            attempt.retry_decision = 'interrupted'
            raise
        else:
            attempt.outcome_unknown = False
            attempt.status = 'COMPLETED'
            transition(call, 'COMPLETED')
            return response
        finally:
            http.inactivity.reset(idle_token)
            http.observation.reset(token)
            attempt.elapsed_ms = round((time.monotonic() - started) * 1000, 3)
            checkpoint()

        if failure.kind == 'transport_inactivity':
            stop('no_transport_progress')
        if not failure.retries and not (observe and failure.kind == 'total_timeout'):
            stop('non_retryable')
        if not observe and number > failure.retries:
            stop('attempt_limit')
        reason = ledger.retry_block(call)
        if reason:
            stop(reason)
        if observe:
            delay = progress.pause(attempt)
            if delay is None:
                stop('no_transport_progress')
        else:
            delay = backoff(number, attempt.response_headers.get('retry-after'))
            if not math.isfinite(delay) or delay >= dispatch_window(number + 1):
                stop('deadline')
        attempt.retry_decision, attempt.retry_delay = 'retry', delay
        transition(call, 'RETRYING')
        checkpoint()
        try:
            time.sleep(delay)
        except BaseException:
            attempt.retry_decision = 'backoff_interrupted'
            transition(call, 'OUTCOME_UNKNOWN' if any(a.outcome_unknown for a in attempts) else 'TRANSPORT_FAILED')
            checkpoint()
            raise
