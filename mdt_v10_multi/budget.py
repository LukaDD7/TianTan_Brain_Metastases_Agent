from __future__ import annotations

import hashlib
import json
import logging
import time
from copy import copy
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from threading import Lock
from uuid import uuid4

from pydantic import Field, model_validator

from mdt_v10.boyue import BoyueProvider
from mdt_v10.llm import BudgetExhausted, RequestBudget
from mdt_v10.models import ProviderResponse, RunConfig, TokenUsage, ToolCallRecord

from .models import ModelRequest
from . import transport
from .fields import WireModel

LOGGER = logging.getLogger(__name__)
FLASH_OUTPUT_SETTING = 32_768
INPUT_SEPARATOR = '\n\n输入：\n'

@dataclass(frozen=True)
class Limits:
    input: int
    output: int
    tools: int = 0
    http: int = 0


LIMITS = {
    'prepare': Limits(16_000, 3_000, 12, 4),
    **dict.fromkeys(('imaging', 'primary_oncology', 'molecular_pathology'), Limits(24_000, 5_000, 8, 4)),
    **dict.fromkeys(('neurosurgery', 'radiation'), Limits(32_000, 5_000, 8, 3)),
    'oncology_pharmacy': Limits(36_000, 6_000, 12, 5),
    'orchestrator': Limits(48_000, 9_000),
    'evidence_auditor': Limits(48_000, 6_000),
    'revise': Limits(48_000, 9_000),
    're_review': Limits(48_000, 6_000),
    'pharmacy_delta': Limits(36_000, 6_000),
}
INITIAL_STAGES = (
    'prepare', 'imaging', 'primary_oncology', 'molecular_pathology', 'neurosurgery',
    'radiation', 'oncology_pharmacy', 'orchestrator', 'evidence_auditor',
)


class MultiConfig(RunConfig):
    budget_mode: Literal['observe', 'bounded'] = 'observe'
    max_model_requests: int = Field(default=22, ge=1, le=22)
    max_tool_calls: int = Field(default=40, ge=0, le=40)
    max_http_calls: int = Field(default=16, ge=0, le=16)
    max_input_tokens: int = Field(default=760_000, ge=1, le=760_000)
    max_total_output_tokens: int = Field(default=128_000, ge=1, le=128_000)
    max_output_tokens: int = Field(default=FLASH_OUTPUT_SETTING, ge=256, le=FLASH_OUTPUT_SETTING)
    max_request_input_tokens: int = Field(default=48_000, ge=1, le=48_000)
    tool_timeout_seconds: float = Field(default=12, gt=0, le=12)
    request_timeout_seconds: float = Field(default=480, gt=0)
    wall_time_seconds: float = Field(default=3840, gt=0)
    finalize_reserve_seconds: float = Field(default=60, ge=0)
    allow_pharmacy_delta: bool = True
    max_transport_retries: int = Field(default=4, ge=0, le=22)

    @model_validator(mode='before')
    @classmethod
    def bounded_defaults(cls, data):
        if isinstance(data, dict) and data.get('budget_mode') == 'bounded':
            return {'max_output_tokens': 12_000, 'request_timeout_seconds': 150, **data}
        return data

    @model_validator(mode='after')
    def check_time(self):
        if self.bounded:
            if self.wall_time_seconds <= self.finalize_reserve_seconds:
                raise ValueError('wall time must leave time before the finalization reserve')
            if self.max_output_tokens > 16_000:
                raise ValueError('bounded output limit must be at most 16000')
        elif self.max_output_tokens >= self.context_window_tokens:
            raise ValueError('output setting must leave space in the configured context window')
        return self

    @property
    def bounded(self):
        return self.budget_mode == 'bounded'

    def input_limit(self, stage, output_tokens=None):
        output_tokens = self.output_limit(stage) if output_tokens is None else output_tokens
        return min(LIMITS[stage].input, self.max_request_input_tokens, self.context_window_tokens - output_tokens)

    def output_limit(self, stage):
        return min(LIMITS[stage].output, self.max_output_tokens) if self.bounded else self.max_output_tokens


class StageBoyue(BoyueProvider):
    """Use Boyue function calling with stage-specific limits and run-bound replies."""

    stage = 'prepare'
    enforces_transport_deadline = True  # HTTP wait_for bounds the wire, excluding local validation and receipt I/O.
    execution_id = None
    ledger = None
    _binding_lock = Lock()

    def for_run(self, ledger):
        # Direct callers may supply the same configured adapter to two runs.
        # Only the immutable configuration/credential is reusable across those runs.
        with self._binding_lock:
            adapter = self if self.ledger is None else copy(self)
            adapter.ledger = ledger
            adapter.responses = []
            adapter.stage = 'prepare'
            adapter.execution_id = None
            adapter.synthetic_error_capture = None
            return adapter

    def prepare_request_prompt(self, prompt):
        self.execution_id = uuid4().hex
        if self.ledger is not None:
            self.ledger.next_request_id = self.execution_id
        return prompt

    def _parameters(self, response_model):
        schema = response_model.model_json_schema()
        _compact_schema(schema)
        return schema

    def _body(self, response_model, prompt):
        body = super()._body(response_model, prompt)
        body['max_tokens'] = self.ledger.output_for_request(self.stage) if self.ledger else self.config.output_limit(self.stage)
        if self.execution_id:
            # The forced function name binds the response to this dispatch without a clinical output field.
            name = f'{response_model.__name__[:30]}_{self.execution_id}'
            body['tools'][0]['function']['name'] = name
            body['tool_choice']['function']['name'] = name
        instruction, separator, context = prompt.partition(INPUT_SEPARATOR)
        if separator:
            body['messages'] = [{'role': 'system', 'content': instruction}, {'role': 'user', 'content': context}]
        return body

    def estimate_input_tokens(self, *, response_model, prompt):
        body = self._body(response_model, prompt)
        return len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 512

    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        self.validate_configuration()
        if self.ledger is None or self.ledger.stage != stage or self.stage != stage:
            raise RuntimeError('Boyue dispatch must belong to the active stage budget')
        if not issubclass(response_model, WireModel):
            raise TypeError('Boyue requires a request-local function contract')
        body = self._body(response_model, prompt)
        response = transport.send(self.ledger, body, self.url, self.api_key, self.execution_id, timeout_seconds,
                                  error_capture=getattr(self, 'synthetic_error_capture', None))
        attempt = self.ledger.pending.transport_attempts[-1]
        try:
            envelope = response.json()
        except ValueError:
            envelope = None
        else:
            attempt.mark('RESPONSE_PARSED')
        if not isinstance(envelope, dict):
            envelope = {}
        usage_data = envelope.get('usage')
        usage_data = usage_data if isinstance(usage_data, dict) else {}
        details = usage_data.get('completion_tokens_details')
        details = details if isinstance(details, dict) else {}
        usage = None
        input_tokens, output_tokens = _token(usage_data, 'prompt_tokens'), _token(usage_data, 'completion_tokens')
        if input_tokens is not None and output_tokens is not None:
            usage = TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens,
                               reasoning_tokens=_token(details, 'reasoning_tokens'), text_tokens=_token(details, 'text_tokens'))
        choices = envelope.get('choices')
        first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = first.get('message')
        tool_calls = message.get('tool_calls') if isinstance(message, dict) else None
        tool = tool_calls[0] if isinstance(tool_calls, list) and len(tool_calls) == 1 and isinstance(tool_calls[0], dict) else {}
        function = tool.get('function')
        arguments = function.get('arguments') if isinstance(function, dict) else None
        expected = body['tool_choice']['function']['name']
        ambiguous = (isinstance(choices, list) and len(choices) > 1
                     or isinstance(message, dict) and message.get('function_call') is not None)
        matched = (not ambiguous and bool(self.execution_id)
                   and isinstance(function, dict) and function.get('name') == expected)
        usable = matched
        invalid_reason = None if usable else f'return one complete {response_model.__name__} tool call'
        invalid_arguments = False
        value = arguments
        if usable:
            try:
                output = json.loads(arguments) if isinstance(arguments, str) else arguments
            except ValueError:
                output = None
            usable = isinstance(output, dict)
            if usable:
                value = output
            else:
                invalid_arguments = True
                invalid_reason = 'return valid JSON tool arguments'
        finish_reason = first.get('finish_reason')
        if finish_reason is not None and finish_reason not in ('stop','tool_calls','length','content_filter','function_call'):
            finish_reason = 'other'
        attempt.completion_id = transport.safe_id(envelope.get('id'), self.api_key)
        attempt.finish_reason = finish_reason
        attempt.usage_received = input_tokens is not None or output_tokens is not None
        receipt = {'stage': stage, 'response': {'id': attempt.completion_id, 'usage': usage_data},
                   'expected_function': expected, 'returned_function': transport.safe_id(function.get('name'), self.api_key)
                   if isinstance(function, dict) else None,
                   'wire_arguments': arguments, 'finish_reason': finish_reason}
        if invalid_arguments:
            receipt['invalid_arguments'] = True
        if ambiguous or not matched and tool_calls not in (None, []):
            receipt['unexpected_tool_call'] = True
        if isinstance(message, dict) and isinstance(message.get('content'), str):
            receipt['assistant_text'] = message['content']
        self.responses.append(receipt)
        if finish_reason == 'length':
            invalid_reason = ('provider generation reached the output limit; preserve distinct sourced findings and '
                              'required fields, avoid repeating prose, and finish the complete tool arguments')
        elif finish_reason not in {'tool_calls', 'stop'}:
            invalid_reason = 'provider did not finish with a completed tool response' if finish_reason is None else (
                f'provider stopped before a complete structured response ({finish_reason})')
        model = envelope.get('model')
        return ProviderResponse(value=value if usable and not invalid_reason else None, usage=usage,
                                model_name=transport.safe_id(model, self.api_key), finish_reason=finish_reason,
                                invalid_reason=invalid_reason)


def _compact_schema(schema):
    for key in ('title', 'default'):
        schema.pop(key, None)
    for item in [*schema.get('properties', {}).values(), *schema.get('$defs', {}).values(),
                 *schema.get('anyOf', []), *schema.get('oneOf', [])]:
        _compact_schema(item)
    if isinstance(schema.get('items'), dict):
        _compact_schema(schema['items'])


def _token(mapping, key):
    value = mapping.get(key)
    return value if type(value) is int and value >= 0 else None


class GlobalBudget(RequestBudget):
    def __init__(self, config: MultiConfig, checkpoint):
        super().__init__(config)
        self.checkpoint = checkpoint
        self.stage = 'prepare'
        self.schema_sha256 = ''
        self.draft_sha256 = None
        self.reserve: tuple[str, ...] = ()
        self.pending: ModelRequest | None = None
        self.tripped: str | None = None
        self.tool_details: list[dict] = []
        self.warnings: list[dict] = []
        self.receipt = None
        self.role = 'prepare'
        self.operation = 'initial'
        self.next_request_id = None
        self.stage_deadline = self.started + 2 * config.request_timeout_seconds

    def start_stage(self, stage, schema, reserve, *, draft_sha256=None, role=None):
        self.stage = stage
        self.role = role or stage
        self.operation = 'semantic_revision' if stage == 'revise' else 'initial'
        self.stage_deadline = time.monotonic() + 2 * self.config.request_timeout_seconds
        self.schema_sha256 = hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()
        self.reserve = reserve
        self.draft_sha256 = draft_sha256

    def counts(self, *, delta=False):
        calls = [call for call in self.calls if (call.stage == 'pharmacy_delta') == delta
                 and not (call.provider == 'boyue' and not call.transport_attempts
                          and call.transport_status == 'TRANSPORT_FAILED')]
        retries = [call for call in calls for _ in call.transport_attempts[1:]]
        return (len(calls) + len(retries),
                sum(call.input_tokens if call.input_tokens is not None else call.estimated_input_tokens for call in calls)
                + sum(call.estimated_input_tokens for call in retries),
                sum(call.output_tokens if call.output_tokens is not None else call.max_output_tokens for call in calls)
                + sum(call.max_output_tokens for call in retries))

    def totals(self):
        return tuple(regular + delta for regular, delta in zip(self.counts(), self.counts(delta=True)))

    def observed_usage(self):
        usage = {'model_requests': self.totals()[0], 'logical_requests': len(self.calls),
                 'transport_http_attempts': sum(len(call.transport_attempts) for call in self.calls),
                 'transport_retries': self.transport_retries, 'tool_calls': len(self.tool_details),
                 'http_calls': sum(row['http'] for row in self.tool_details)}
        for operation in ('field_repair', 'regenerate', 'semantic_revision'):
            usage[operation] = sum(call.operation == operation for call in self.calls)
        for key in ('input_tokens', 'output_tokens', 'reasoning_tokens', 'text_tokens'):
            values = [getattr(call, key) for call in self.calls if getattr(call, key) is not None]
            usage[key] = sum(values) if values else None
            usage[f'{key}_reported_requests'] = len(values)
        return usage

    def warn(self, name, value, threshold):
        if any(row['metric'] == name for row in self.warnings):
            return
        self.warnings.append({'metric': name, 'value': value, 'threshold': threshold,
                              'elapsed_seconds': time.monotonic() - self.started})
        LOGGER.warning('observation %s=%s exceeded %s', name, value, threshold)

    def observe_thresholds(self):
        if self.config.bounded:
            return
        usage = self.observed_usage()
        usage['elapsed_seconds'] = time.monotonic() - self.started
        for key, threshold in (
            ('elapsed_seconds', self.config.wall_time_seconds),
            ('model_requests', self.config.max_model_requests), ('tool_calls', self.config.max_tool_calls),
            ('http_calls', self.config.max_http_calls), ('input_tokens', self.config.max_input_tokens),
            ('output_tokens', self.config.max_total_output_tokens),
        ):
            if usage[key] is not None and usage[key] > threshold:
                self.warn(key, usage[key], threshold)

    def check_input_usage(self):
        if self.config.bounded:
            super().check_input_usage()

    def _caps(self):
        return self.config.max_model_requests, self.config.max_input_tokens, self.config.max_total_output_tokens

    @property
    def transport_retries(self):
        return sum(max(0, len(call.transport_attempts) - 1) for call in self.calls)

    def retry_block(self, call):
        if self.tripped:
            return 'model_or_token_budget'
        if self.transport_retries >= self.config.max_transport_retries:
            return 'transport_retry_budget'
        if self.remaining_seconds() <= 0:
            return 'wall_deadline'
        if self.retry_seconds() <= 0:
            return 'downstream_time_reserve'
        if call.estimated_input_tokens > self.config.input_limit(call.stage, call.max_output_tokens):
            return 'model_or_token_budget'
        try:
            self.check_aggregate_budget(call.estimated_input_tokens, call.max_output_tokens)
        except BudgetExhausted:
            return 'model_or_token_budget'
        return None

    def retry_seconds(self):
        return self.remaining_seconds() - len(self.reserve) * self.config.request_timeout_seconds

    def can_reserve(self, stages):
        if not self.config.bounded:
            return True
        used = self.totals()
        caps = self._caps()
        need = (len(stages), sum(max(0, self.config.input_limit(stage)) for stage in stages),
                sum(self.config.output_limit(stage) for stage in stages))
        return not self.tripped and all(a + b <= limit for a, b, limit in zip(used, need, caps)) and (
            self.remaining_seconds() >= len(stages) * self.config.request_timeout_seconds
        )

    def length_retry_output_limit(self, stage):
        return min(self.config.output_limit(stage) * 2, self.config.max_output_tokens)

    def output_for_request(self, stage, estimated_input=None):
        if self.pending is not None and self.pending.stage == stage:
            return self.pending.max_output_tokens
        base = self.config.output_limit(stage)
        attempts = [call for call in self.calls if call.stage == stage]
        if len(attempts) == 1 and attempts[0].finish_reason == 'length':
            limit = self.length_retry_output_limit(stage)
            if self.config.bounded and estimated_input is not None:
                limit = min(limit, self.config.context_window_tokens - estimated_input)
            return max(base, limit)
        return base

    def before_request(self, prompt, estimated):
        stage = self.stage
        if type(estimated) is not int or estimated <= 0:
            raise BudgetExhausted('invalid input token estimate')
        output_limit = self.output_for_request(stage, estimated)
        if stage == 'pharmacy_delta' and not self.config.allow_pharmacy_delta:
            raise BudgetExhausted('delta review disabled')
        attempts = [call for call in self.calls if call.stage == stage]
        if len(attempts) >= 2:
            raise BudgetExhausted('stage already used its two model requests')
        if self.config.bounded:
            self.check_request_budget(prompt, estimated, output_limit)
        elif self.transport_retries:
            self.check_aggregate_budget(estimated, output_limit)
        timeout = self.dispatch_timeout(self.config.request_timeout_seconds)
        if timeout <= 0:
            raise BudgetExhausted('wall time reserved for downstream stages or exhausted')
        self.pending = ModelRequest(
            stage=stage, role=self.role, operation=self.operation, attempt=len(attempts) + 1,
            status='failed', elapsed_seconds=0, transport_status='PENDING', transport_states=['PENDING'],
            logical_request_id=self.next_request_id or uuid4().hex,
            estimated_input_tokens=estimated, max_output_tokens=output_limit,
            token_count_method='utf8_bytes_plus_overhead', started_at=datetime.now(timezone.utc).isoformat(),
            retry_reason=attempts[-1].error if attempts else None,
            prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
            schema_sha256=self.schema_sha256, draft_sha256=self.draft_sha256, error='dispatch outcome unavailable',
        )
        self.calls.append(self.pending)
        self.next_request_id = None
        try:
            self.checkpoint()
        except (OSError, KeyboardInterrupt):
            self.calls.pop()
            self.pending = None
            raise
        timeout = self.dispatch_timeout(self.config.request_timeout_seconds)
        if timeout <= 0:
            self.calls.pop()
            self.pending = None
            self.checkpoint()
            raise BudgetExhausted('wall time exhausted before dispatch')
        return estimated, timeout

    def check_request_budget(self, prompt, estimated, output_limit):
        if self.tripped:
            raise BudgetExhausted(self.tripped)
        if estimated > self.config.input_limit(self.stage, output_limit):
            raise BudgetExhausted('stage input exceeds its configured context budget')
        if len(prompt) > self.config.max_prompt_chars:
            raise BudgetExhausted('prompt character limit exceeded')
        self.check_aggregate_budget(estimated, output_limit)

    def check_aggregate_budget(self, estimated, output_limit):
        count, inputs, outputs = self.totals()
        cap, input_cap, output_cap = self._caps()
        if (count + 1 + len(self.reserve) > cap
                or inputs + estimated + sum(max(0, self.config.input_limit(s)) for s in self.reserve) > input_cap
                or outputs + output_limit + sum(self.config.output_limit(s) for s in self.reserve) > output_cap):
            raise BudgetExhausted('global request or token budget reserved or exhausted')

    def dispatch_timeout(self, timeout):
        if not self.config.bounded:
            return timeout
        return min(timeout, self.remaining_seconds() - len(self.reserve) * self.config.request_timeout_seconds)

    def record(self, *, stage, estimated, started, usage=None, error=None, model_name=None, finish_reason=None):
        call = self.pending
        if call is None or call.stage != stage:
            raise RuntimeError('model attempt does not match the reserved request')
        self.pending = None
        call.error, call.finish_reason, call.model_name = error, finish_reason, model_name
        call.elapsed_seconds = max(0, time.monotonic() - started)
        if usage:
            for key in ('input_tokens', 'output_tokens', 'reasoning_tokens', 'text_tokens'):
                setattr(call, key, getattr(usage, key))
        if self.receipt:
            self.receipt(call)
        if call.input_tokens is not None and call.input_tokens > estimated:
            if self.config.bounded:
                self.tripped = 'provider usage exceeded the reserved tokens'
            else:
                self.warn('input_tokens_above_byte_estimate', call.input_tokens, estimated)
        if call.output_tokens is not None and call.output_tokens > call.max_output_tokens:
            if self.config.bounded:
                self.tripped = 'provider usage exceeded the reserved tokens'
            else:
                self.warn('output_tokens_above_requested_limit', call.output_tokens, call.max_output_tokens)
        if not self.config.bounded and call.input_tokens is not None and call.output_tokens is not None:
            context_tokens = call.input_tokens + call.output_tokens
            if context_tokens > self.config.context_window_tokens:
                self.warn('usage_above_configured_context_reference', context_tokens, self.config.context_window_tokens)
        call.error = self.tripped or error
        call.status = 'failed' if call.error else 'completed'
        if call.transport_attempts:
            last = call.transport_attempts[-1]
            call.provider_request_id = last.provider_request_id
            call.completion_id = last.completion_id
            if call.status == 'completed':
                last.mark('VALIDATED')
            if call.transport_status in {'IN_PROGRESS','RETRYING'}:
                transport.transition(call, 'OUTCOME_UNKNOWN' if any(a.outcome_unknown for a in call.transport_attempts)
                                     else 'TRANSPORT_FAILED')
        elif call.transport_status == 'PENDING':
            call.transport_status = None  # legacy/test providers do not report HTTP observations
            call.transport_states.clear()
        self.observe_thresholds()
        LOGGER.info('stage %s request %s %s finish=%s input=%s output=%s reasoning=%s text=%s seconds=%.1f',
                    stage, call.attempt, call.status, call.finish_reason, call.input_tokens, call.output_tokens,
                    call.reasoning_tokens, call.text_tokens, call.elapsed_seconds)
        self.checkpoint()
        if self.tripped and error is None:
            raise BudgetExhausted(self.tripped)

    def tool(self, phase, operation, function, *, network=False):
        if self.config.bounded:
            limits = LIMITS[phase]
            phase_rows = [row for row in self.tool_details if row['phase'] == phase]
            if (len(self.tool_operations) >= self.config.max_tool_calls or len(phase_rows) >= limits.tools
                    or network and (sum(row['http'] for row in self.tool_details) >= self.config.max_http_calls
                                    or sum(row['http'] for row in phase_rows) >= limits.http)):
                raise BudgetExhausted('tool operation budget exhausted')
        timeout = self.dispatch_timeout(self.config.tool_timeout_seconds)
        if self.tripped or timeout <= 0:
            raise BudgetExhausted('tool time reserved for downstream stages or exhausted')
        record = ToolCallRecord(operation=operation, status='failed', elapsed_seconds=0, error='tool outcome unavailable')
        self.tool_operations.append(record)
        self.tool_details.append({'phase': phase, 'http': network, 'started_at': datetime.now(timezone.utc).isoformat(),
                                  'call': record})
        try:
            self.checkpoint()
        except (OSError, KeyboardInterrupt):
            self.tool_operations.pop()
            self.tool_details.pop()
            raise
        timeout = self.dispatch_timeout(timeout)
        if timeout <= 0:
            self.tool_operations.pop()
            self.tool_details.pop()
            self.checkpoint()
            raise BudgetExhausted('wall time exhausted before tool dispatch')
        LOGGER.info('stage %s tool %s %s', phase, len(self.tool_operations), operation)
        start = time.monotonic()
        try:
            result = function(timeout)
            if time.monotonic() - start > timeout:
                raise TimeoutError('tool exceeded its deadline')
            record.status, record.error = 'completed', None
            return result
        except (Exception, KeyboardInterrupt) as exc:
            record.error = f'{type(exc).__name__}: {exc}'
            raise
        finally:
            record.elapsed_seconds = time.monotonic() - start
            self.observe_thresholds()
            self.checkpoint()
