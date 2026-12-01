from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass

from pydantic import Field, model_validator

from mdt_v10 import http
from mdt_v10.boyue import BoyueProvider
from mdt_v10.llm import BudgetExhausted, RequestBudget
from mdt_v10.models import ProviderResponse, RunConfig, TokenUsage, ToolCallRecord

from .models import ModelRequest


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
    max_model_requests: int = Field(default=22, ge=1, le=22)
    max_tool_calls: int = Field(default=40, ge=0, le=40)
    max_http_calls: int = Field(default=16, ge=0, le=16)
    max_input_tokens: int = Field(default=760_000, ge=1, le=760_000)
    max_total_output_tokens: int = Field(default=128_000, ge=1, le=128_000)
    max_output_tokens: int = Field(default=12_000, ge=256, le=16_000)
    max_request_input_tokens: int = Field(default=48_000, ge=1, le=48_000)
    tool_timeout_seconds: float = Field(default=12, gt=0, le=12)
    wall_time_seconds: float = Field(default=3840, gt=0)
    finalize_reserve_seconds: float = Field(default=60, ge=0)
    allow_pharmacy_delta: bool = True

    @model_validator(mode='after')
    def check_time(self):
        if self.wall_time_seconds <= self.finalize_reserve_seconds:
            raise ValueError('wall time must leave time before the finalization reserve')
        return self

    def input_limit(self, stage, output_tokens=None):
        output_tokens = self.output_limit(stage) if output_tokens is None else output_tokens
        return min(LIMITS[stage].input, self.max_request_input_tokens, self.context_window_tokens - output_tokens)

    def output_limit(self, stage):
        return min(LIMITS[stage].output, self.max_output_tokens)


class StageBoyue(BoyueProvider):
    """Use Boyue function calling with stage-specific limits and run-bound replies."""

    stage = 'prepare'
    execution_id = None
    ledger = None

    def _body(self, response_model, prompt):
        body = super()._body(response_model, prompt)
        body['max_tokens'] = self.ledger.output_for_request(self.stage) if self.ledger else self.config.output_limit(self.stage)
        schema = body['tools'][0]['function']['parameters']
        _compact_schema(schema)
        if self.execution_id:
            schema['properties']['execution_id'] = {'type': 'string', 'description': 'Copy execution_id exactly from the request.'}
            schema.setdefault('required', []).append('execution_id')
        instruction, separator, context = prompt.partition('\n\n输入：\n')
        if separator:
            body['messages'] = [{'role': 'system', 'content': instruction}, {'role': 'user', 'content': context}]
        return body

    def estimate_input_tokens(self, *, response_model, prompt):
        body = self._body(response_model, prompt)
        return len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 512

    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        self.validate_configuration()
        response = http.request('POST', self.url, timeout_seconds=timeout_seconds,
                                headers={'Authorization': f'Bearer {self.api_key}'},
                                json=self._body(response_model, prompt))
        try:
            envelope = response.json()
        except ValueError:
            envelope = None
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
        usable = isinstance(function, dict) and function.get('name') == response_model.__name__
        value = arguments
        if usable and self.execution_id:
            try:
                output = json.loads(arguments) if isinstance(arguments, str) else arguments
            except ValueError:
                output = None
            usable = isinstance(output, dict) and output.get('execution_id') == self.execution_id
            if usable:
                value = {key: item for key, item in output.items() if key != 'execution_id'}
        finish_reason = first.get('finish_reason')
        finish_reason = finish_reason if isinstance(finish_reason, str) else None
        self.responses.append({'stage': stage, 'response': {'id': envelope.get('id'), 'usage': usage_data},
                               'wire_arguments': arguments, 'finish_reason': finish_reason})
        model = envelope.get('model')
        return ProviderResponse(value=value if usable and finish_reason != 'length' else None, usage=usage,
                                model_name=model if isinstance(model, str) else None, finish_reason=finish_reason)


def _compact_schema(schema):
    for key in ('title', 'default'):
        schema.pop(key, None)
    for item in [*schema.get('properties', {}).values(), *schema.get('$defs', {}).values(), *schema.get('anyOf', [])]:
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
        self.receipt = None

    def start_stage(self, stage, schema, reserve, *, draft_sha256=None):
        self.stage = stage
        self.schema_sha256 = hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()
        self.reserve = reserve
        self.draft_sha256 = draft_sha256

    def counts(self, *, delta=False):
        calls = [call for call in self.calls if (call.stage == 'pharmacy_delta') == delta]
        return (len(calls),
                sum(call.input_tokens if call.input_tokens is not None else call.estimated_input_tokens for call in calls),
                sum(call.output_tokens if call.output_tokens is not None else call.max_output_tokens for call in calls))

    def totals(self):
        return tuple(regular + delta for regular, delta in zip(self.counts(), self.counts(delta=True)))

    def _caps(self):
        return self.config.max_model_requests, self.config.max_input_tokens, self.config.max_total_output_tokens

    def can_reserve(self, stages):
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
            if estimated_input is not None:
                limit = min(limit, self.config.context_window_tokens - estimated_input)
            return max(base, limit)
        return base

    def before_request(self, prompt, estimated):
        stage = self.stage
        delta = stage == 'pharmacy_delta'
        if self.tripped:
            raise BudgetExhausted(self.tripped)
        if type(estimated) is not int or estimated <= 0:
            raise BudgetExhausted('invalid input token estimate')
        output_limit = self.output_for_request(stage, estimated)
        if estimated > self.config.input_limit(stage, output_limit):
            raise BudgetExhausted('stage input exceeds its configured context budget')
        if len(prompt) > self.config.max_prompt_chars:
            raise BudgetExhausted('prompt character limit exceeded')
        count, inputs, outputs = self.totals()
        cap, input_cap, output_cap = self._caps()
        if delta and not self.config.allow_pharmacy_delta:
            raise BudgetExhausted('delta review disabled')
        reserves = self.reserve
        if (count + 1 + len(reserves) > cap
                or inputs + estimated + sum(max(0, self.config.input_limit(s)) for s in reserves) > input_cap
                or outputs + output_limit + sum(self.config.output_limit(s) for s in reserves) > output_cap):
            raise BudgetExhausted('global request or token budget reserved or exhausted')
        remaining = self.remaining_seconds() - len(self.reserve) * self.config.request_timeout_seconds
        if remaining <= 0:
            raise BudgetExhausted('wall time reserved for downstream stages or exhausted')
        attempts = sum(call.stage == stage for call in self.calls)
        if attempts >= 2:
            raise BudgetExhausted('stage already used its two model requests')
        self.pending = ModelRequest(
            stage=stage, attempt=attempts + 1, status='failed', elapsed_seconds=0,
            estimated_input_tokens=estimated, max_output_tokens=output_limit,
            prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
            schema_sha256=self.schema_sha256, draft_sha256=self.draft_sha256, error='dispatch outcome unavailable',
        )
        self.calls.append(self.pending)
        try:
            self.checkpoint()
        except OSError:
            self.calls.pop()
            self.pending = None
            raise
        remaining = self.remaining_seconds() - len(self.reserve) * self.config.request_timeout_seconds
        if remaining <= 0:
            self.calls.pop()
            self.pending = None
            self.checkpoint()
            raise BudgetExhausted('wall time exhausted before dispatch')
        return estimated, min(self.config.request_timeout_seconds, remaining)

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
        if ((call.input_tokens is not None and call.input_tokens > estimated)
                or (call.output_tokens is not None and call.output_tokens > call.max_output_tokens)):
            self.tripped = 'provider usage exceeded the reserved tokens'
        call.error = self.tripped or error
        call.status = 'failed' if call.error else 'completed'
        self.checkpoint()
        if self.tripped and error is None:
            raise BudgetExhausted(self.tripped)

    def tool(self, phase, operation, function, *, network=False):
        limits = LIMITS[phase]
        phase_rows = [row for row in self.tool_details if row['phase'] == phase]
        if (len(self.tool_operations) >= self.config.max_tool_calls or len(phase_rows) >= limits.tools
                or network and (sum(row['http'] for row in self.tool_details) >= self.config.max_http_calls
                                or sum(row['http'] for row in phase_rows) >= limits.http)):
            raise BudgetExhausted('tool operation budget exhausted')
        available = self.remaining_seconds() - len(self.reserve) * self.config.request_timeout_seconds
        if self.tripped or available <= 0:
            raise BudgetExhausted('tool time reserved for downstream stages or exhausted')
        timeout = min(self.config.tool_timeout_seconds, available)
        start = time.monotonic()
        record = ToolCallRecord(operation=operation, status='failed', elapsed_seconds=0, error='tool outcome unavailable')
        self.tool_operations.append(record)
        self.tool_details.append({'phase': phase, 'http': network, 'call': record})
        try:
            self.checkpoint()
        except OSError:
            self.tool_operations.pop()
            self.tool_details.pop()
            raise
        available = self.remaining_seconds() - len(self.reserve) * self.config.request_timeout_seconds
        if available <= 0:
            self.tool_operations.pop()
            self.tool_details.pop()
            self.checkpoint()
            raise BudgetExhausted('wall time exhausted before tool dispatch')
        timeout = min(timeout, available)
        start = time.monotonic()
        try:
            result = function(timeout)
            if time.monotonic() - start > timeout:
                raise TimeoutError('tool exceeded its deadline')
            record.status, record.error = 'completed', None
            return result
        except Exception as exc:
            record.error = f'{type(exc).__name__}: {exc}'
            raise
        finally:
            record.elapsed_seconds = time.monotonic() - start
            self.checkpoint()
