from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from copy import copy, deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from threading import Lock, RLock
from uuid import uuid4

from pydantic import Field, model_validator
from pydantic_core import from_json

from mdt_v10.boyue import BoyueProvider, LIVE_PROVIDERS
from mdt_v10.llm import BudgetExhausted, RequestBudget
from mdt_v10.models import ProviderResponse, RunConfig, TokenUsage, ToolCallRecord

from .models import ClinicalRole, ModelRequest
from . import transport
from .fields import WireModel
from .memory.schema import MemoryMode

LOGGER = logging.getLogger(__name__)
FLASH_OUTPUT_SETTING = 32_768
RECOVERY_INPUT_RESERVATION = 48_000
INPUT_SEPARATOR = '\n\n输入：\n'
KIMI_PRO = 'kimi-k3.1-pro'
MINIMAX_M4 = 'MiniMax-M4'
# Explicit allowlist for provider-reported canonical model IDs (e.g. Azure chat/completions reports 'Kimi-K3.1' for 'kimi-k3.1-pro').
REPORTED_MODEL_ALIASES = {
    'kimi-k3.1-pro': frozenset({'kimi-k3.1-pro', 'kimi-k3.1'}),
}


def reported_model_matches(actual, expected):
    if not isinstance(actual, str) or not isinstance(expected, str):
        return False
    a, e = actual.casefold(), expected.casefold()
    return a == e or a in REPORTED_MODEL_ALIASES.get(e, ())
MINIMAX_M4_TEMPERATURE = 0.7
KIMI_TOOL_INSTRUCTION = (
    '本轮通过唯一注册工具提交。阅读该工具的参数定义，调用它一次并填齐必填参数。助手消息正文留空。\n\n'
)


def tool_choice_matches(body, name):
    choice = body.get('tool_choice')
    return (choice == {'type': 'function', 'function': {'name': name}}
            or choice == {'type': 'function', 'name': name}
            or (str(body.get('model') or '').casefold() == KIMI_PRO.casefold() and choice == 'auto'))


@dataclass(frozen=True)
class Limits:
    input: int
    output: int
    tools: int = 0
    http: int = 0


LIMITS = {
    'prepare': Limits(16_000, 3_000, 12, 4),
    'supplement_evidence': Limits(48_000, 3_000),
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
CONDITIONAL_STAGES = ('pharmacy_delta', 'revise', 're_review')
EXPECTED_INPUT = dict.fromkeys(INITIAL_STAGES + CONDITIONAL_STAGES, 48_000) | {
    'prepare': 7_500, 'imaging': 12_000, 'primary_oncology': 13_500, 'molecular_pathology': 14_000,
    'neurosurgery': 36_000, 'radiation': 36_000, 'oncology_pharmacy': 70_000,
    'orchestrator': 74_000, 'evidence_auditor': 92_000, 'pharmacy_delta': 69_000,
    'revise': 81_000, 're_review': 96_000,
}
EXPECTED_OUTPUT = dict.fromkeys(INITIAL_STAGES + CONDITIONAL_STAGES, 12_000) | {
    'prepare': 19_500, 'imaging': 10_000, 'primary_oncology': 13_500, 'molecular_pathology': 8_500,
    'neurosurgery': 14_500, 'radiation': 11_000, 'oncology_pharmacy': 21_000,
    'orchestrator': 26_000, 'evidence_auditor': 25_000, 'pharmacy_delta': 12_000,
    'revise': 20_000, 're_review': 14_000,
}
EXPECTED_SECONDS = dict.fromkeys(INITIAL_STAGES + CONDITIONAL_STAGES, 120) | {
    'prepare': 115, 'imaging': 60, 'primary_oncology': 85, 'molecular_pathology': 55,
    'neurosurgery': 95, 'radiation': 85, 'oncology_pharmacy': 130,
    'orchestrator': 150, 'evidence_auditor': 155, 'pharmacy_delta': 75,
    'revise': 115, 're_review': 105,
}


class MultiConfig(RunConfig):
    model_name: str = MINIMAX_M4
    auditor_model_name: str | None = Field(default=None, min_length=1)
    memory_mode: MemoryMode = 'none'
    memory_pack: Path | None = None
    case_rag_index: Path | None = None
    disable_auditor: bool = False
    memory_top_k: int = Field(default=5, ge=1, le=5)
    allow_dev_case: bool = False
    budget_mode: Literal['observe', 'bounded', 'governed'] = 'observe'
    upstream_interface: Literal['focused', 'legacy'] = 'focused'
    active_evidence: bool = True
    reasoning_effort: Literal['low', 'high', 'max'] | None = 'low'
    external_tools: list[Literal['pubmed', 'label', 'oncokb']] = Field(default_factory=lambda: ['pubmed', 'label'])
    max_model_requests: int = Field(default=22, ge=1, le=80)
    max_physical_requests: int = Field(default=30, ge=1, le=80)
    max_recovery_requests: int = Field(default=6, ge=0, le=22)
    max_tool_calls: int = Field(default=40, ge=0, le=40)
    max_http_calls: int = Field(default=16, ge=0, le=16)
    max_input_tokens: int = Field(default=760_000, ge=1, le=1_500_000)
    max_total_output_tokens: int = Field(default=128_000, ge=1, le=1_000_000)
    max_total_tokens: int = Field(default=888_000, ge=1, le=2_500_000)
    max_output_tokens: int | None = Field(default=None, ge=256)
    max_request_input_tokens: int = Field(default=48_000, ge=1, le=131_072)
    tool_timeout_seconds: float | None = Field(default=None, gt=0)
    request_timeout_seconds: float | None = Field(default=None, gt=0)
    wall_time_seconds: float = Field(default=3840, gt=0)
    finalize_reserve_seconds: float = Field(default=60, ge=0)
    allow_pharmacy_delta: bool = True
    authorized_not_applicable_roles: list[ClinicalRole] = Field(default_factory=list)
    allow_provisional_synthesis: bool = True
    chair_interface: Literal['semantic', 'legacy'] = 'semantic'
    chair_projection: bool = True
    revision_interface: Literal['local', 'replacement'] = 'local'
    max_transport_retries: int | None = Field(default=None, ge=0)

    @model_validator(mode='before')
    @classmethod
    def run_defaults(cls, data):
        if not isinstance(data, dict):
            return data
        model = data.get('model_name', MINIMAX_M4)
        if model == MINIMAX_M4:
            data = {**data, 'temperature': MINIMAX_M4_TEMPERATURE}
        elif model == KIMI_PRO:
            data = {**data, 'temperature': 1.0}
        if data.get('budget_mode') == 'bounded':
            return {'upstream_interface': 'legacy', 'max_output_tokens': 12_000, 'request_timeout_seconds': 150,
                    'tool_timeout_seconds': 12, 'max_transport_retries': 4, 'revision_interface': 'replacement', **data}
        if data.get('budget_mode') == 'governed':
            return {'upstream_interface': 'legacy', 'max_input_tokens': 1_500_000, 'max_total_output_tokens': 500_000,
                    'max_total_tokens': 1_700_000, 'max_request_input_tokens': 131_072,
                    'max_output_tokens': FLASH_OUTPUT_SETTING, 'wall_time_seconds': 3_600,
                    'request_timeout_seconds': 480, 'tool_timeout_seconds': 12, 'max_transport_retries': 4,
                    'revision_interface': 'replacement', **data}
        if data.get('upstream_interface') == 'legacy':
            return {'revision_interface': 'replacement', **data}
        return data

    @model_validator(mode='after')
    def check_time(self):
        if self.budget_mode != 'observe' and any(value is None for value in (
                self.max_output_tokens, self.request_timeout_seconds, self.tool_timeout_seconds,
                self.max_transport_retries)):
            raise ValueError('bounded and governed modes require their request, tool, retry and output limits')
        if self.bounded:
            if self.wall_time_seconds <= self.finalize_reserve_seconds:
                raise ValueError('wall time must leave time before the finalization reserve')
            if self.max_output_tokens > 16_000:
                raise ValueError('bounded output limit must be at most 16000')
            if (self.max_model_requests > 22 or self.max_input_tokens > 760_000
                    or self.max_total_output_tokens > 128_000):
                raise ValueError('legacy bounded mode retains its original aggregate limits')
        elif self.governed and self.max_output_tokens >= self.context_window_tokens:
            raise ValueError('output setting must leave space in the configured context window')
        return self

    @property
    def effective_auditor_model(self):
        return self.auditor_model_name or self.model_name

    def model_for_stage(self, stage):
        return self.effective_auditor_model if stage in {'evidence_auditor', 're_review'} else self.model_name

    @property
    def bounded(self):
        return self.budget_mode == 'bounded'

    @property
    def governed(self):
        return self.budget_mode == 'governed'

    def input_limit(self, stage, output_tokens=None):
        output_tokens = self.output_limit(stage) if output_tokens is None else output_tokens
        remaining_context = self.context_window_tokens - (output_tokens or 0)
        if self.governed:
            return min(self.max_request_input_tokens, remaining_context)
        return min(LIMITS[stage].input, self.max_request_input_tokens, remaining_context)

    def output_limit(self, stage):
        return min(LIMITS[stage].output, self.max_output_tokens) if self.bounded else self.max_output_tokens

    def recovery_reservation(self):
        return (self.max_recovery_requests, self.max_recovery_requests * RECOVERY_INPUT_RESERVATION,
                self.max_recovery_requests * self.max_output_tokens)


class CampaignBudget:
    """Allocate non-overlapping worst-case run envelopes within one online campaign."""

    def __init__(self, *, max_runs=2, max_physical_requests=80, max_input_tokens=1_500_000,
                 max_total_output_tokens=1_000_000, wall_time_seconds=7_200):
        self.limits = {'runs': max_runs, 'physical_requests': max_physical_requests,
                       'input_tokens': max_input_tokens, 'output_tokens': max_total_output_tokens,
                       'wall_time_seconds': wall_time_seconds}
        self.allocations = {}
        self.lock = Lock()

    def register(self, run_id, config):
        if not config.governed:
            raise ValueError('campaign allocation requires governed mode')
        requested = {'runs': 1, 'physical_requests': config.max_physical_requests,
                     'input_tokens': config.max_input_tokens, 'output_tokens': config.max_total_output_tokens,
                     'wall_time_seconds': config.wall_time_seconds}
        with self.lock:
            if run_id in self.allocations:
                raise BudgetExhausted('campaign run identity was already allocated')
            used = {key: sum(row[key] for row in self.allocations.values()) for key in requested}
            shortfalls = {key: used[key] + value - self.limits[key] for key, value in requested.items()
                          if used[key] + value > self.limits[key]}
            if shortfalls:
                raise BudgetExhausted('campaign allocation exceeded: ' + json.dumps(shortfalls, sort_keys=True))
            self.allocations[run_id] = requested
            allocated = {key: used[key] + requested[key] for key in requested}
            return {'run_id': run_id, 'requested': requested, 'allocated': allocated,
                    'limits': dict(self.limits)}


@dataclass
class Reservation:
    logical_request_id: str
    role: str
    stage: str
    request_type: str
    input_tokens: int
    output_tokens: int
    recovery: bool
    attempt_id: str | None = None
    actual_input_tokens: int | None = None
    actual_output_tokens: int | None = None
    status: str = 'active'


class StageBoyue(BoyueProvider):
    """Use Boyue function calling with stage-specific limits and run-bound replies."""

    stage = 'prepare'
    requires_exact_model = False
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
            adapter.synthetic_response_capture = None
            return adapter

    def prepare_request_prompt(self, prompt):
        self.execution_id = uuid4().hex
        if self.ledger is not None:
            self.ledger.next_request_id = self.execution_id
        if self.config.model_for_stage(self.stage) == KIMI_PRO:
            return KIMI_TOOL_INSTRUCTION + prompt
        return prompt

    def _parameters(self, response_model):
        schema = response_model.model_json_schema()
        _compact_schema(schema)
        return schema

    def _body(self, response_model, prompt):
        body = super()._body(response_model, prompt)
        body['model'] = self.config.model_for_stage(self.stage)
        if body['model'] == MINIMAX_M4:
            body['temperature'] = MINIMAX_M4_TEMPERATURE
        elif body['model'] != KIMI_PRO and self.config.model_name == KIMI_PRO:
            body['temperature'] = RunConfig.model_fields['temperature'].default
        output_limit = self.ledger.output_for_request(self.stage) if self.ledger else self.config.output_limit(self.stage)
        if self.api_protocol == 'responses':
            if output_limit is None:
                body.pop('max_output_tokens', None)
            else:
                body['max_output_tokens'] = output_limit
            name = response_model.__name__[:30]
            body['tools'][0]['name'] = name
            body['tool_choice']['name'] = name
            if body['model'].casefold() == KIMI_PRO.casefold():
                body.update(temperature=1.0, tool_choice='auto')
            instruction, separator, context = prompt.partition(INPUT_SEPARATOR)
            if separator:
                body['instructions'] = instruction
                body['input'] = context
            return body
        if output_limit is None:
            body.pop('max_tokens')
        else:
            body['max_tokens'] = output_limit
        # Keep the tool name stable across calls so provider prompt caching can hit the prefix.
        name = response_model.__name__[:30]
        body['tools'][0]['function']['name'] = name
        body['tool_choice']['function']['name'] = name
        if body['model'].casefold() == KIMI_PRO.casefold():
            # Kimi thinking mode accepts only auto here. The exact tool name still binds the reply.
            body.update(temperature=1.0, tool_choice='auto')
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
        if self.ledger.request_receipt is not None:
            self.ledger.request_receipt(stage, self.execution_id, body)
        response = transport.send(self.ledger, body, self.url, self.api_key, self.execution_id, timeout_seconds,
                                  error_capture=getattr(self, 'synthetic_error_capture', None),
                                  response_capture=getattr(self, 'synthetic_response_capture', None),
                                  auth_headers=self.auth_headers(),
                                  provider_name=self.config.provider)
        attempt = self.ledger.pending.transport_attempts[-1]
        try:
            envelope = transport.decode_envelope(response.content, streamed=bool(body.get('stream')))
        except (ValueError, RecursionError):
            envelope = None
        invalid_envelope = not isinstance(envelope, dict)
        if not invalid_envelope:
            attempt.mark('RESPONSE_PARSED')
        else:
            envelope = {}
        usage_data = envelope.get('usage')
        usage_data = usage_data if isinstance(usage_data, dict) else {}
        if self.api_protocol == 'responses':
            input_details = usage_data.get('input_tokens_details')
            details = usage_data.get('output_tokens_details')
            input_tokens = _token(usage_data, 'input_tokens')
            output_tokens = _token(usage_data, 'output_tokens')
        else:
            input_details = usage_data.get('prompt_tokens_details')
            details = usage_data.get('completion_tokens_details')
            input_tokens = _token(usage_data, 'prompt_tokens')
            output_tokens = _token(usage_data, 'completion_tokens')
        input_details = input_details if isinstance(input_details, dict) else {}
        details = details if isinstance(details, dict) else {}
        usage = None
        if input_tokens is not None or output_tokens is not None:
            usage = TokenUsage(input_tokens=input_tokens, output_tokens=output_tokens,
                               cached_tokens=_token(input_details, 'cached_tokens'),
                               reasoning_tokens=_token(details, 'reasoning_tokens'), text_tokens=_token(details, 'text_tokens'))
        expected, _ = transport.body_tool_spec(body)
        reply = transport.structured_reply(envelope, expected)
        attempt.completion_id = transport.safe_id(envelope.get('id'), self.api_key)
        attempt.finish_reason = reply.finish
        attempt.usage_received = input_tokens is not None or output_tokens is not None
        receipt = {'stage': stage, 'logical_request_id': self.execution_id, 'physical_attempt_id': attempt.attempt_id,
                   'response': {'id': attempt.completion_id, 'usage': usage_data}, 'provider_envelope': envelope,
                   'expected_function': expected, **transport.structured_projection(reply, self.api_key)}
        if invalid_envelope:
            receipt['invalid_envelope'] = True
        assistant_text = transport.assistant_text_from_envelope(envelope)
        if isinstance(assistant_text, str):
            receipt['assistant_text'] = assistant_text
        repeated = None
        if self.config.budget_mode == 'observe' and not invalid_envelope and (
                reply.value is not None or reply.name == expected or reply.malformed_tool_name
                or reply.format == 'content'):
            repeated = repeating_reference_list(reply.value if reply.value is not None else reply.raw)
            if repeated:
                receipt['repeating_reference_list'] = repeated
        self.responses.append(receipt)
        reported_model = transport.safe_id(envelope.get('model'), self.api_key)
        if self.requires_exact_model:
            if envelope.get('error') is not None:
                raise transport.TransportFailure('Boyue returned an error envelope for the requested model')
            if (reported_model or reply.value is not None) and not reported_model_matches(reported_model, body['model']):
                raise transport.TransportFailure('Boyue response did not identify the exact requested model')
        return ProviderResponse(
            value=reply.value, usage=usage, model_name=reported_model,
            finish_reason=reply.finish,
            invalid_reason=transport.structured_error(reply, response_model.__name__),
            invalid_kind='invalid_envelope' if invalid_envelope else reply.error,
            stop_recovery=reply.error == 'refused' or bool(repeated and reply.value is None),
            malformed_tool_name=reply.malformed_tool_name,
            unusable_patch_arguments=reply.raw if reply.malformed_tool_name else None,
        )


def repeating_reference_list(value, *, collapse=False):
    """Detect repetition. The historical adapter used collapse for archive verification."""
    if isinstance(value, str):
        try:
            value = from_json(value, allow_partial=True)
        except (ValueError, RecursionError):
            return None
    first = None
    remaining = [value]
    while remaining:
        node = remaining.pop()
        if isinstance(node, dict):
            for field in ('p_refs', 'e_refs'):
                refs = node.get(field)
                if isinstance(refs, list) and len(refs) >= 32 and all(isinstance(ref, str) for ref in refs):
                    distinct = list(dict.fromkeys(refs))
                    if len(refs) >= 3 * len(distinct):
                        first = first or {'field': field, 'items': len(refs), 'distinct': len(distinct)}
                        if not collapse:
                            return first
                        node[field] = distinct
            remaining.extend(node.values())
        elif isinstance(node, list):
            remaining.extend(node)
    return first


def _is_dynamic_enum_def(defn):
    return (isinstance(defn, dict) and 'properties' not in defn
            and ('enum' in defn or 'const' in defn or 'not' in defn or 'pattern' in defn))


def _compact_schema(schema):
    for key in ('title', 'default'):
        schema.pop(key, None)
    for item in [*schema.get('properties', {}).values(), *schema.get('$defs', {}).values(),
                 *schema.get('anyOf', []), *schema.get('oneOf', [])]:
        _compact_schema(item)
    if isinstance(schema.get('items'), dict):
        _compact_schema(schema['items'])
    # Order static schema fields before $defs, and static object defs before per-case
    # dynamic enums (PatientSource, ExternalSource, AuditTarget, etc.), so serialized
    # tool prefixes stay maximally identical across cases for provider prompt caching.
    defs = schema.get('$defs')
    if isinstance(defs, dict) and len(defs) > 1:
        static_defs = [(k, v) for k, v in defs.items() if not _is_dynamic_enum_def(v)]
        dynamic_defs = [(k, v) for k, v in defs.items() if _is_dynamic_enum_def(v)]
        defs.clear()
        defs.update(static_defs)
        defs.update(dynamic_defs)
    if '$defs' in schema and len(schema) > 1:
        defs_val = schema.pop('$defs')
        schema['$defs'] = defs_val


def _token(mapping, key):
    value = mapping.get(key)
    return value if type(value) is int and value >= 0 else None


class GlobalBudget(RequestBudget):
    def __init__(self, config: MultiConfig, checkpoint, *, campaign=None, run_id=None):
        super().__init__(config)
        self.checkpoint = checkpoint
        self.campaign = campaign
        self.campaign_allocation = campaign.register(run_id, config) if campaign else None
        self._budget_lock = RLock()
        self._accounted_reservations: list[Reservation] = []
        self.reservations: dict[str, Reservation] = {}
        self._settled_calls: set[str] = set()
        self.budget_trace: list[dict] = []
        self.stage = 'prepare'
        self.schema_sha256 = ''
        self.draft_sha256 = None
        self.reserve: tuple[str, ...] = ()
        self.pending: ModelRequest | None = None
        self.tripped: str | None = None
        self.tool_details: list[dict] = []
        self.warnings: list[dict] = []
        self.receipt = None
        self.request_receipt = None
        self.role = 'prepare'
        self.operation = 'initial'
        self.next_request_id = None
        self.stage_start_call = 0
        self.stage_deadline = self._stage_deadline(self.started)

    def _stage_deadline(self, now):
        return float('inf') if self.config.budget_mode == 'observe' else now + 2 * self.config.request_timeout_seconds

    def start_stage(self, stage, schema, reserve, *, draft_sha256=None, role=None):
        self.stage = stage
        self.role = role or stage
        self.operation = 'semantic_revision' if stage == 'revise' else 'initial'
        self.stage_start_call = len(self.calls)
        self.stage_deadline = self._stage_deadline(time.monotonic())
        self.schema_sha256 = hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest()
        self.reserve = reserve
        self.draft_sha256 = draft_sha256

    def _usage_upper(self, reservation):
        if reservation.status == 'released':
            return 0, 0, 0
        return (1,
                reservation.actual_input_tokens if reservation.actual_input_tokens is not None else reservation.input_tokens,
                reservation.actual_output_tokens if reservation.actual_output_tokens is not None else reservation.output_tokens)

    def _recovery_used(self):
        return tuple(sum(values) for values in zip(*(self._usage_upper(row) for row in self._accounted_reservations
                                                    if row.recovery), (0, 0, 0)))

    def _remaining_recovery(self):
        return tuple(max(0, limit - used) for limit, used in
                     zip(self.config.recovery_reservation(), self._recovery_used()))

    def context_input_estimate(self, byte_estimate):
        return (byte_estimate + 3) // 4 + 1024 if self.config.governed else byte_estimate

    def _downstream_need(self, stages=None):
        stages = self.reserve if stages is None else stages
        inputs = (self.config.input_limit(stage) for stage in stages)
        return (len(stages), sum(inputs), sum(self.config.output_limit(stage) for stage in stages))

    def _governed_capacity_shortfalls(self, additional=(0, 0, 0), stages=None, *, consume_recovery=False):
        used = self.totals()
        stages = self.reserve if stages is None else stages
        conditional = tuple(stage for stage in stages if stage in CONDITIONAL_STAGES)
        mandatory = tuple(stage for stage in stages if stage not in CONDITIONAL_STAGES)
        downstream = self._downstream_need(mandatory)
        conditional_need = self._downstream_need(conditional)
        recovery = self._remaining_recovery()
        current_recovery = additional if consume_recovery else (0, 0, 0)
        if current_recovery[0] + conditional_need[0] > recovery[0]:
            return {'recovery_requests': current_recovery[0] + conditional_need[0] - recovery[0]}
        recovery = tuple(max(0, remaining - requested) for remaining, requested in
                         zip(recovery, tuple(sum(values) for values in zip(current_recovery, conditional_need))))
        required = tuple(sum(values) for values in zip(used, additional, downstream, conditional_need, recovery))
        caps = (self.config.max_physical_requests, self.config.max_input_tokens,
                self.config.max_total_output_tokens)
        shortfalls = {name: value - cap for name, value, cap in
                      zip(('physical_requests', 'input_tokens', 'output_tokens'), required, caps) if value > cap}
        total_required = required[1] + required[2]
        if total_required > self.config.max_total_tokens:
            shortfalls['total_tokens'] = total_required - self.config.max_total_tokens
        return shortfalls

    def _check_governed_capacity(self, additional=(0, 0, 0), stages=None, *, consume_recovery=False):
        shortfalls = self._governed_capacity_shortfalls(additional, stages, consume_recovery=consume_recovery)
        if 'recovery_requests' in shortfalls:
            raise BudgetExhausted('governed recovery request budget exhausted')
        if shortfalls:
            raise BudgetExhausted('governed budget exhausted: ' + json.dumps(shortfalls, sort_keys=True))
        used = self.totals()
        stages = self.reserve if stages is None else stages
        return tuple(sum(values) for values in zip(used, additional, self._downstream_need(stages)))

    def _global_overrun(self):
        used = self.totals()
        caps = (self.config.max_physical_requests, self.config.max_input_tokens,
                self.config.max_total_output_tokens)
        overrun = {name: value - cap for name, value, cap in
                   zip(('physical_requests', 'input_tokens', 'output_tokens'), used, caps) if value > cap}
        if used[1] + used[2] > self.config.max_total_tokens:
            overrun['total_tokens'] = used[1] + used[2] - self.config.max_total_tokens
        return overrun

    def _trace(self, event, reservation, *, decision='allowed', reason=None, budget_before=None, call=None):
        before = self.totals() if budget_before is None else budget_before
        count, inputs, outputs = self.totals()
        classification = None
        if call is not None:
            row_overrun = {name: actual - reserved for name, actual, reserved in (
                ('input_tokens', reservation.actual_input_tokens, reservation.input_tokens),
                ('output_tokens', reservation.actual_output_tokens, reservation.output_tokens),
            ) if actual is not None and actual > reserved}
            classification = {
                'estimate_deviation': call.estimate_deviation,
                'reservation_overrun': row_overrun,
                'call_reservation_overrun': call.reservation_overrun,
                'global_budget_overrun': call.global_budget_overrun,
                'remaining_capacity_insufficient': call.remaining_capacity_insufficient,
                'calibration_warnings': call.calibration_warnings,
            }
        self.budget_trace.append({
            'event': event, 'role': reservation.role, 'stage': reservation.stage,
            'request_type': reservation.request_type, 'logical_request_id': reservation.logical_request_id,
            'attempt_id': reservation.attempt_id,
            'requested_reservation': {'input_tokens': reservation.input_tokens,
                                      'output_tokens': reservation.output_tokens},
            'reserved_for_downstream': dict(zip(('physical_requests', 'input_tokens', 'output_tokens'),
                                                self._downstream_need())),
            'request_output_limit': reservation.output_tokens,
            'provider_reported_usage': {'input_tokens': reservation.actual_input_tokens,
                                        'output_tokens': reservation.actual_output_tokens},
            'uncertain_usage': {'input_tokens': reservation.status != 'released' and reservation.actual_input_tokens is None,
                                'output_tokens': reservation.status != 'released' and reservation.actual_output_tokens is None},
            'settlement': reservation.status,
            'budget_before': dict(zip(('physical_requests', 'input_tokens_upper', 'output_tokens_upper'), before)),
            'budget_after': {'physical_requests': count, 'input_tokens_upper': inputs, 'output_tokens_upper': outputs},
            'dispatch_decision': decision, 'rejection_reason': reason,
            'usage_classification': classification,
        })

    def preflight(self, downstream):
        mandatory = ['prepare', *downstream]
        reservation = self._downstream_need(mandatory)
        recovery = self.config.recovery_reservation()
        required = tuple(sum(values) for values in zip(reservation, recovery))
        expected = {'requests': len(mandatory), 'input_tokens': sum(EXPECTED_INPUT[s] for s in mandatory),
                    'output_tokens': sum(EXPECTED_OUTPUT[s] for s in mandatory),
                    'seconds': sum(EXPECTED_SECONDS[s] for s in mandatory)}
        shortfalls = {name: value - cap for name, value, cap in
                      zip(('physical_requests', 'input_tokens', 'output_tokens'), required,
                          (self.config.max_physical_requests, self.config.max_input_tokens,
                           self.config.max_total_output_tokens)) if value > cap}
        if required[1] + required[2] > self.config.max_total_tokens:
            shortfalls['total_tokens'] = required[1] + required[2] - self.config.max_total_tokens
        if len(mandatory) > self.config.max_model_requests:
            shortfalls['logical_requests'] = len(mandatory) - self.config.max_model_requests
        if expected['seconds'] + self.config.finalize_reserve_seconds > self.config.wall_time_seconds:
            shortfalls['wall_time_seconds'] = (expected['seconds'] + self.config.finalize_reserve_seconds
                                               - self.config.wall_time_seconds)
        return {
            'mode': self.config.budget_mode, 'planned_mandatory_stages': mandatory,
            'mandatory_stages': mandatory, 'conditional_stages': list(CONDITIONAL_STAGES),
            'expected_request_count': len(mandatory), 'expected': expected,
            'maximum_permitted_physical_requests': self.config.max_physical_requests,
            'conservative_reservation_requirement': dict(zip(('physical_requests', 'input_tokens', 'output_tokens'), required)),
            'recovery_reserve': dict(zip(('requests', 'input_tokens', 'output_tokens'), recovery)),
            'configured_global_limits': {'logical_requests': self.config.max_model_requests,
                'physical_requests': self.config.max_physical_requests, 'input_tokens': self.config.max_input_tokens,
                'output_tokens': self.config.max_total_output_tokens, 'total_tokens': self.config.max_total_tokens,
                'wall_time_seconds': self.config.wall_time_seconds},
            'model_constraints': {'context_window_tokens': self.config.context_window_tokens,
                                  'max_output_tokens_per_request': self.config.max_output_tokens,
                                  'max_request_input_tokens': self.config.max_request_input_tokens,
                                  'context_input_estimate': 'UTF-8 body bytes / 4 + 1024; calibrated against local history, not a tokenizer guarantee'},
            'campaign_allocation': self.campaign_allocation,
            'shortfalls': shortfalls, 'feasible': not shortfalls,
            'input_estimate_method': 'The provider records its dispatch byte estimate; preflight uses historical expectations and configured maxima',
            'output_hard_cap_scope': 'Provider max_tokens is the reservation authority; actual usage is settled, global/downstream shortfalls stop later dispatch, and absent usage remains conservatively occupied',
            'monetary_cost': 'UNKNOWN',
        }

    def accounting(self):
        confirmed = {'physical_requests': 0, 'input_tokens': 0, 'output_tokens': 0}
        uncertain = {'physical_requests': 0, 'input_tokens': 0, 'output_tokens': 0}
        active = {'physical_requests': 0, 'input_tokens': 0, 'output_tokens': 0}
        for row in self._accounted_reservations:
            if row.status == 'released':
                continue
            count, inputs, outputs = self._usage_upper(row)
            confirmed['physical_requests'] += int(row.actual_input_tokens is not None and row.actual_output_tokens is not None)
            confirmed['input_tokens'] += row.actual_input_tokens or 0
            confirmed['output_tokens'] += row.actual_output_tokens or 0
            missing_input = row.actual_input_tokens is None
            missing_output = row.actual_output_tokens is None
            uncertain['physical_requests'] += int(missing_input or missing_output)
            uncertain['input_tokens'] += inputs if missing_input else 0
            uncertain['output_tokens'] += outputs if missing_output else 0
            if row.status == 'active':
                active.update(physical_requests=active['physical_requests'] + 1,
                              input_tokens=active['input_tokens'] + inputs,
                              output_tokens=active['output_tokens'] + outputs)
        upper = {key: confirmed[key] + uncertain[key] for key in confirmed}
        remaining = {
            'physical_requests': max(0, self.config.max_physical_requests - upper['physical_requests']),
            'input_tokens': max(0, self.config.max_input_tokens - upper['input_tokens']),
            'output_tokens': max(0, self.config.max_total_output_tokens - upper['output_tokens']),
            'total_tokens': max(0, self.config.max_total_tokens - upper['input_tokens'] - upper['output_tokens']),
        }
        return {'confirmed': confirmed, 'uncertain': uncertain, 'active_reservations': active,
                'estimated_upper_bound': upper, 'remaining_capacity': remaining,
                'actual_monetary_cost': 'UNKNOWN'}

    def counts(self, *, delta=False):
        calls = [call for call in self.calls if (call.stage == 'pharmacy_delta') == delta
                 and not (call.provider in LIVE_PROVIDERS and not call.transport_attempts
                          and call.transport_status == 'TRANSPORT_FAILED')]
        attempts, inputs = 0, 0
        outputs = []
        for call in calls:
            count = max(1, len(call.transport_attempts))
            attempts += count
            if self.config.budget_mode == 'observe' and call.transport_attempts:
                count = sum(attempt.post_observed_or_uncertain for attempt in call.transport_attempts)
            if not count:
                continue
            estimated = call.estimated_input_tokens
            inputs += call.input_tokens if call.input_tokens is not None else estimated
            inputs += (count - 1) * estimated
            outputs.append(call.output_tokens if call.output_tokens is not None else call.max_output_tokens)
            outputs.extend([call.max_output_tokens] * (count - 1))
        return attempts, inputs, None if None in outputs else sum(outputs)

    def totals(self):
        if self.config.governed:
            with self._budget_lock:
                return tuple(sum(values) for values in zip(*(self._usage_upper(row) for row in self._accounted_reservations),
                                                           (0, 0, 0)))
        return tuple(regular + delta if regular is not None and delta is not None else None
                     for regular, delta in zip(self.counts(), self.counts(delta=True)))

    def observed_usage(self):
        usage = {'model_requests': self.totals()[0], 'logical_requests': len(self.calls),
                 'transport_http_attempts': sum(len(call.transport_attempts) for call in self.calls),
                 'transport_retries': self.transport_retries, 'tool_calls': len(self.tool_details),
                 'http_calls': sum(row['http'] for row in self.tool_details)}
        for operation in ('field_repair', 'regenerate', 'semantic_revision'):
            usage[operation] = sum(call.operation == operation for call in self.calls)
        for key in ('input_tokens', 'output_tokens', 'cached_tokens', 'reasoning_tokens', 'text_tokens'):
            values = [getattr(call, key) for call in self.calls if getattr(call, key) is not None]
            usage[key] = sum(values) if values else None
            usage[f'{key}_reported_requests'] = len(values)
        posts = 0
        usage_unknown = 0
        for call in self.calls:
            # A connect failure can be a transport attempt without a possible POST.
            sent = sum(attempt.post_observed_or_uncertain for attempt in call.transport_attempts)
            posts += sent
            usage_unknown += max(0, sent - int(call.input_tokens is not None and call.output_tokens is not None))
        usage['physical_posts'] = posts
        usage['provider_usage_unknown_posts'] = usage_unknown
        reported_costs = [call for call in self.calls if call.provider_cost is not None]
        currencies = {call.provider_cost_currency for call in reported_costs}
        usage['provider_cost'] = 'unknown'
        if posts and len(reported_costs) == posts and len(currencies) == 1 and None not in currencies:
            usage['provider_cost'] = {'amount': sum(call.provider_cost for call in reported_costs),
                                      'currency': currencies.pop()}
        if self.config.governed:
            usage['budget_accounting'] = self.accounting()
            usage['budget_trace_events'] = len(self.budget_trace)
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
        if self.config.budget_mode == 'observe':
            retries = len(call.transport_attempts) - 1
            limit = self.config.max_transport_retries
            # The validation baseline recovered after eight pre-dispatch TLS failures.
            # Bound observed POST retries per request while retaining that recovery.
            return 'request_retry_limit' if retries >= (8 if limit is None else limit) else None
        if self.tripped:
            return 'model_or_token_budget'
        if self.transport_retries >= self.config.max_transport_retries:
            return 'transport_retry_budget'
        if self.remaining_seconds() <= 0:
            return 'wall_deadline'
        if self.retry_seconds() <= 0:
            return 'downstream_time_reserve'
        if self.context_input_estimate(call.estimated_input_tokens) > self.config.input_limit(call.stage, call.max_output_tokens):
            return 'model_or_token_budget'
        if self.config.governed:
            return None
        try:
            self.check_aggregate_budget(call.estimated_input_tokens, call.max_output_tokens)
        except BudgetExhausted:
            return 'model_or_token_budget'
        return None

    def _expected_downstream_seconds(self):
        conditional = sum(stage in CONDITIONAL_STAGES for stage in self.reserve)
        recovery = max(0, self._remaining_recovery()[0] - conditional) if self.config.governed else 0
        return sum(EXPECTED_SECONDS[stage] for stage in self.reserve) + recovery * 90

    def retry_seconds(self):
        if self.config.budget_mode == 'observe':
            return self.stage_deadline - time.monotonic()
        if self.config.governed:
            return self.remaining_seconds() - self._expected_downstream_seconds()
        return self.remaining_seconds() - len(self.reserve) * self.config.request_timeout_seconds

    def can_reserve(self, stages):
        if self.config.governed:
            conditional = tuple(stage for stage in stages if stage in CONDITIONAL_STAGES)
            remaining_recovery = self._remaining_recovery()
            try:
                self._check_governed_capacity(stages=stages)
            except BudgetExhausted:
                return False
            recovery_seconds = (remaining_recovery[0] - len(conditional)) * 90
            downstream_seconds = sum(EXPECTED_SECONDS[stage] for stage in self.reserve) + recovery_seconds
            return (not self.tripped and self.remaining_seconds() >=
                    sum(EXPECTED_SECONDS[stage] for stage in stages) + downstream_seconds)
        if not self.config.bounded:
            return True
        used = self.totals()
        caps = self._caps()
        need = (len(stages), sum(max(0, self.config.input_limit(stage)) for stage in stages),
                sum(self.config.output_limit(stage) for stage in stages))
        return not self.tripped and all(a + b <= limit for a, b, limit in zip(used, need, caps)) and (
            self.remaining_seconds() >= len(stages) * self.config.request_timeout_seconds
        )

    def length_retry_output_limit(self, stage, *, observed_output=None):
        base = self.config.output_limit(stage)
        if base is None:
            return None
        return min(base * 2, self.config.max_output_tokens)

    def output_for_request(self, stage, estimated_input=None):
        if self.pending is not None and self.pending.stage == stage:
            return self.pending.max_output_tokens
        base = self.config.output_limit(stage)
        attempts = self.calls[self.stage_start_call:]
        if len(attempts) == 1 and attempts[0].finish_reason == 'length':
            limit = self.length_retry_output_limit(stage, observed_output=attempts[0].output_tokens)
            if self.config.bounded and estimated_input is not None:
                limit = max(base, min(limit, self.config.context_window_tokens - estimated_input))
            return limit
        return base

    def _new_governed_reservation(self, call, *, recovery):
        reservation = Reservation(call.logical_request_id, call.role or call.stage, call.stage,
                                  call.operation, call.estimated_input_tokens, call.max_output_tokens, recovery)
        with self._budget_lock:
            before = self.totals()
            try:
                self._check_governed_capacity((1, reservation.input_tokens, reservation.output_tokens),
                                              consume_recovery=recovery)
                if len(self.calls) + len(self.reserve) > self.config.max_model_requests:
                    raise BudgetExhausted('logical request budget cannot cover mandatory downstream stages')
                recovery_count = self._recovery_used()[0] + int(recovery)
                if recovery_count > self.config.max_recovery_requests:
                    raise BudgetExhausted('governed recovery request budget exhausted')
            except BudgetExhausted as exc:
                self._trace('rejected', reservation, decision='rejected', reason=str(exc), budget_before=before)
                raise
            self._accounted_reservations.append(reservation)
            self.reservations[call.logical_request_id] = reservation
            self._trace('reserved', reservation, budget_before=before)
            return reservation

    def reserve_physical(self, call, attempt):
        if not self.config.governed:
            return
        with self._budget_lock:
            before = self.totals()
            existing = self.reservations.get(call.logical_request_id)
            if existing is not None and existing.attempt_id is None and attempt.number == 1:
                self.reservations.pop(call.logical_request_id)
                existing.attempt_id = attempt.attempt_id
                self.reservations[attempt.attempt_id] = existing
                self._trace('dispatch_reserved', existing, budget_before=before)
                return
            reservation = Reservation(call.logical_request_id, call.role or call.stage, call.stage,
                                      'transport_retry', call.estimated_input_tokens, call.max_output_tokens,
                                      True, attempt_id=attempt.attempt_id)
            try:
                self._check_governed_capacity((1, reservation.input_tokens, reservation.output_tokens),
                                              consume_recovery=True)
                if self._recovery_used()[0] + 1 > self.config.max_recovery_requests:
                    raise BudgetExhausted('governed recovery request budget exhausted')
            except BudgetExhausted as exc:
                self._trace('rejected', reservation, decision='rejected', reason=str(exc), budget_before=before)
                raise
            self._accounted_reservations.append(reservation)
            self.reservations[attempt.attempt_id] = reservation
            self._trace('reserved', reservation, budget_before=before)

    def release_unsent(self, call, attempt_id=None):
        if not self.config.governed:
            return
        with self._budget_lock:
            keys = [key for key, row in self.reservations.items()
                    if row.logical_request_id == call.logical_request_id
                    and (attempt_id is None and row.attempt_id is None or row.attempt_id == attempt_id)]
            for key in keys:
                before = self.totals()
                reservation = self.reservations.pop(key)
                reservation.status = 'released'
                self._trace('released_unsent', reservation, budget_before=before)

    def settle(self, call):
        if not self.config.governed:
            return
        with self._budget_lock:
            identity = call.logical_request_id or f'legacy-{id(call)}'
            if identity in self._settled_calls:
                raise RuntimeError('logical request already settled')
            self._settled_calls.add(identity)
            rows = [row for row in self._accounted_reservations if row.logical_request_id == call.logical_request_id
                    and row.status != 'released']
            by_attempt = {attempt.attempt_id: attempt for attempt in call.transport_attempts}
            responded = next((attempt for attempt in reversed(call.transport_attempts) if attempt.response_received), None)
            for index, row in enumerate(rows):
                attempt = by_attempt.get(row.attempt_id)
                known_unsent = (attempt is not None and not attempt.post_observed_or_uncertain) or (
                                    attempt is None and not call.transport_attempts and call.provider in LIVE_PROVIDERS
                                    and call.transport_status == 'TRANSPORT_FAILED')
                before = self.totals()
                if known_unsent:
                    row.status = 'released'
                    self.reservations.pop(row.attempt_id or row.logical_request_id, None)
                    self._trace('released_unsent', row, budget_before=before)
                    continue
                is_response = (row.attempt_id == responded.attempt_id if responded is not None
                               else not call.transport_attempts and index == 0)
                if is_response:
                    row.actual_input_tokens = call.input_tokens
                    row.actual_output_tokens = call.output_tokens
                row.status = 'settled'
                self.reservations.pop(row.attempt_id or row.logical_request_id, None)
                self._trace('settled', row, budget_before=before)
            self._check_governed_capacity()

    def before_request(self, prompt, estimated):
        stage = self.stage
        if type(estimated) is not int or estimated <= 0:
            raise BudgetExhausted('invalid input token estimate')
        output_limit = self.output_for_request(stage, estimated)
        if stage == 'pharmacy_delta' and not self.config.allow_pharmacy_delta:
            raise BudgetExhausted('delta review disabled')
        attempts = self.calls[self.stage_start_call:]
        if self.config.budget_mode != 'observe' and len(attempts) >= 2:
            raise BudgetExhausted('stage already used its two model requests')
        if self.config.governed:
            if self.tripped:
                raise BudgetExhausted(self.tripped)
            if len(self.calls) >= self.config.max_model_requests:
                raise BudgetExhausted('logical request budget exhausted')
            if self.context_input_estimate(estimated) > self.config.input_limit(stage, output_limit):
                raise BudgetExhausted('stage input exceeds its configured context budget')
            if len(prompt) > self.config.max_prompt_chars:
                raise BudgetExhausted('prompt character limit exceeded')
        elif self.config.bounded:
            self.check_request_budget(prompt, estimated, output_limit)
        timeout = self.dispatch_timeout(self.config.request_timeout_seconds)
        if timeout <= 0:
            raise BudgetExhausted('wall time reserved for downstream stages or exhausted')
        self.pending = ModelRequest(
            stage=stage, role=self.role, operation=self.operation, attempt=len(attempts) + 1,
            status='failed', elapsed_seconds=0, transport_status='PENDING', transport_states=['PENDING'],
            logical_request_id=self.next_request_id or uuid4().hex,
            estimated_input_tokens=estimated, max_output_tokens=output_limit,
            context_input_estimate=self.context_input_estimate(estimated),
            token_count_method='utf8_bytes_plus_overhead; context=utf8_bytes_div4_plus_1024',
            started_at=datetime.now(timezone.utc).isoformat(),
            retry_reason=attempts[-1].error if attempts else None,
            prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
            schema_sha256=self.schema_sha256, draft_sha256=self.draft_sha256, error='dispatch outcome unavailable',
        )
        self.calls.append(self.pending)
        self.next_request_id = None
        if self.config.governed:
            try:
                self._new_governed_reservation(
                    self.pending, recovery=self.pending.attempt > 1 or self.pending.stage in CONDITIONAL_STAGES)
            except BaseException:
                self.calls.pop()
                self.pending = None
                raise
        try:
            self.checkpoint()
        except (OSError, KeyboardInterrupt):
            if self.config.governed:
                self.release_unsent(self.pending)
            self.calls.pop()
            self.pending = None
            raise
        timeout = self.dispatch_timeout(self.config.request_timeout_seconds)
        if timeout <= 0:
            if self.config.governed:
                self.release_unsent(self.pending)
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
        if timeout is None:
            return float('inf')
        if self.config.governed:
            return min(timeout, self.remaining_seconds() - self._expected_downstream_seconds())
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
            for key in ('input_tokens', 'output_tokens', 'cached_tokens', 'reasoning_tokens', 'text_tokens'):
                setattr(call, key, getattr(usage, key))
        if self.receipt:
            self.receipt(call)
        if self.config.governed:
            if call.input_tokens is not None and call.context_input_estimate is not None:
                call.estimate_deviation = call.input_tokens - call.context_input_estimate
                if call.estimate_deviation > 0:
                    warning = f'input usage exceeded the point estimate by {call.estimate_deviation} tokens'
                    call.calibration_warnings.append(warning)
                    self.warnings.append({'metric': 'input_point_estimate_deviation', 'value': call.estimate_deviation,
                                          'threshold': 0, 'logical_request_id': call.logical_request_id,
                                          'elapsed_seconds': time.monotonic() - self.started})
            try:
                self.settle(call)
            except BudgetExhausted:
                call.global_budget_overrun = self._global_overrun()
                if call.global_budget_overrun:
                    self.tripped = 'global_budget_overrun: ' + json.dumps(call.global_budget_overrun, sort_keys=True)
                else:
                    call.remaining_capacity_insufficient = self._governed_capacity_shortfalls()
                    self.tripped = ('remaining_capacity_insufficient: '
                                    + json.dumps(call.remaining_capacity_insufficient, sort_keys=True))
            overrun = {}
            rows = [row for row in self._accounted_reservations
                    if row.logical_request_id == call.logical_request_id and row.status != 'released']
            for row in rows:
                for name, actual, reserved in (
                    ('input_tokens', row.actual_input_tokens, row.input_tokens),
                    ('output_tokens', row.actual_output_tokens, row.output_tokens),
                ):
                    if actual is not None and actual > reserved:
                        overrun[name] = overrun.get(name, 0) + actual - reserved
            call.reservation_overrun = overrun
            for row in rows:
                self._trace('usage_classified', row, reason=self.tripped,
                            decision='blocked_following_dispatch' if self.tripped else 'allowed', call=call)
        else:
            if call.input_tokens is not None and call.input_tokens > estimated:
                if self.config.bounded:
                    self.tripped = 'provider usage exceeded the reserved tokens'
                else:
                    self.warn('input_tokens_above_byte_estimate', call.input_tokens, estimated)
            if (call.output_tokens is not None and call.max_output_tokens is not None
                    and call.output_tokens > call.max_output_tokens):
                if self.config.bounded:
                    self.tripped = 'provider usage exceeded the reserved tokens'
                else:
                    self.warn('output_tokens_above_requested_limit', call.output_tokens, call.max_output_tokens)
        if not self.config.bounded and call.input_tokens is not None and call.output_tokens is not None:
            context_tokens = call.input_tokens + call.output_tokens
            if context_tokens > self.config.context_window_tokens:
                self.warn('usage_above_configured_context_reference', context_tokens, self.config.context_window_tokens)
        call.error = (self.tripped or error) if self.config.bounded else error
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
        if self.tripped and error is None and not self.config.governed:
            raise BudgetExhausted(self.tripped)

    def tool(self, phase, operation, function, *, network=False, transport_attempt=None):
        if self.config.bounded or self.config.governed:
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
        detail = {'phase': phase, 'http': network, 'started_at': datetime.now(timezone.utc).isoformat(), 'call': record}
        if transport_attempt is not None:
            detail['transport'] = transport_attempt
        self.tool_details.append(detail)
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
            result = function(timeout if math.isfinite(timeout) else None)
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
