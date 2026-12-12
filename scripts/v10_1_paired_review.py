"""Run a blinded two-arm clinical review with request-scoped shared evidence IDs."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import Field, ValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mdt_v10.boyue import BoyueProvider
from mdt_v10 import http
from mdt_v10.llm import LLMCallError, StructuredLLM
from mdt_v10.models import RunConfig, StrictModel
from mdt_v10_multi.transport import TransportAttempt, decode_json, safe_id


class PairFinding(StrictModel):
    domain: str
    arm: Literal['X', 'Y', 'both']
    significance: Literal['material', 'major', 'minor', 'uncertain']
    finding: str = Field(min_length=1)
    patient_refs: list[str] = Field(default_factory=list)
    evidence_keys: list[str] = Field(default_factory=list)


class PairReviewOutput(StrictModel):
    differences: list[PairFinding]
    important_paths_preserved: Literal['yes', 'partially', 'no', 'uncertain']
    assessment: str = Field(min_length=1)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _receipt_hash(value: dict) -> str:
    serialized = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return _sha256(serialized.encode('utf-8'))


def _safe_error_value(value, *, parameter=False):
    if not isinstance(value, str) or len(value) > 120:
        return None
    pattern = r'[A-Za-z0-9_.\[\]-]+' if parameter else r'[A-Za-z0-9_.:-]+'
    return value if re.fullmatch(pattern, value) else None


def _provider_error_summary(status, raw, *, truncated, credential=None):
    summary = {'http_status': status, 'response_body_bytes': len(raw),
               'response_body_sha256': _sha256(raw), 'response_body_truncated': truncated}
    if not 400 <= status < 600:
        return summary
    try:
        value = decode_json(raw)
    except (ValueError, RecursionError):
        return summary
    error = value.get('error') if isinstance(value, dict) else None
    if not isinstance(error, dict):
        return summary
    request_id = next((identifier for source in (value, error)
                       for field in ('request_id', 'requestId', 'request-id')
                       if (identifier := safe_id(source.get(field), credential))), None)
    if request_id is None and isinstance(error.get('message'), str):
        match = re.search(r'\brequest[\s_-]?id\s*[:=]\s*([A-Za-z0-9][A-Za-z0-9_.:-]{0,159})'
                          r'(?![A-Za-z0-9_.:-])', error['message'], re.IGNORECASE)
        if match:
            request_id = safe_id(match.group(1).rstrip('.'), credential)
    if request_id:
        summary['provider_request_id'] = request_id
    for field in ('code', 'type', 'param'):
        safe = _safe_error_value(error.get(field), parameter=field == 'param')
        if safe and not (credential and credential in safe):
            summary[f'provider_{field}'] = safe
    message = error.get('message')
    if not isinstance(message, str):
        return summary
    normalized = message.casefold()
    if (re.search(r'\b(?:a )?parameter specified in the request is not valid\b', normalized)
            or re.search(r'(?:invalid|not valid).{0,24}(?:parameter|param)|(?:parameter|param).{0,24}(?:is )?(?:invalid|not valid)', normalized)):
        category = 'invalid_parameter'
    elif re.search(r'context.{0,24}(?:length|limit)|(?:maximum|max).{0,24}tokens?|input tokens?', normalized):
        category = 'token_limit'
    elif re.search(r'request body|payload|too large|entity too large|content length|body size', normalized):
        category = 'request_size_limit'
    elif re.search(r'json schema|schema|tool|function|parameter', normalized):
        category = 'structured_contract'
    elif re.search(r'auth|api key|credential', normalized):
        category = 'authorization'
    elif re.search(r'invalid request|malformed|unsupported|missing required', normalized):
        category = 'invalid_request'
    else:
        category = 'unclassified'
    summary['provider_error_category'] = category
    summary['provider_message_characters'] = len(message)
    summary['provider_message_sha256'] = _sha256(message.encode('utf-8'))
    return summary


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


class RecordingBoyueProvider(BoyueProvider):
    def __init__(self, provider_config, input_estimate):
        super().__init__(provider_config)
        self.requests = []
        self.http_attempts = []
        self.input_estimate = input_estimate

    def estimate_input_tokens(self, *, response_model, prompt):
        return self.input_estimate

    def complete(self, *, stage, response_model, prompt, timeout_seconds):
        body = self._body(response_model, prompt)
        request_sha256 = _receipt_hash(body)
        self.requests.append({'stage': stage, 'body': body, 'request_sha256': request_sha256})
        attempt = TransportAttempt(number=1, timeouts=http.timeout_settings(timeout_seconds))
        started = time.monotonic()
        response_metadata = {}

        def capture_response(status, raw, *, truncated):
            attempt.outcome_unknown = status == 408 or 500 <= status < 600
            attempt.response_received = not truncated
            if not 200 <= status < 300:
                attempt.failure_kind = f'http_{status}'
            if not truncated:
                attempt.mark('RESPONSE_BODY_RECEIVED')
            error_summary = _provider_error_summary(status, raw, truncated=truncated,
                                                    credential=self.api_key)
            if not attempt.provider_request_id and error_summary.get('provider_request_id'):
                attempt.provider_request_id = error_summary['provider_request_id']
            response_metadata.update(error_summary)

        observation = http.observation.set((attempt, capture_response, self.api_key, capture_response))
        try:
            result = super().complete(stage=stage, response_model=response_model, prompt=prompt,
                                      timeout_seconds=timeout_seconds)
        except BaseException:
            attempt.status = 'FAILED'
            raise
        else:
            attempt.status = 'COMPLETED'
            response = self.responses[-1].get('response', {}) if self.responses else {}
            attempt.completion_id = safe_id(response.get('id'), self.api_key)
            choices = response.get('choices')
            first_choice = choices[0] if isinstance(choices, list) and choices else {}
            attempt.finish_reason = safe_id(first_choice.get('finish_reason'))
            attempt.usage_received = result.usage is not None
            return result
        finally:
            http.observation.reset(observation)
            attempt.elapsed_ms = round((time.monotonic() - started) * 1000, 3)
            receipt = {
                **attempt.model_dump(mode='json'),
                'stage': stage,
                'request_sha256': request_sha256,
                **response_metadata,
            }
            receipt['provider_request_id'] = (attempt.provider_request_id
                                              or response_metadata.get('provider_request_id'))
            self.http_attempts.append(receipt)


def prepare_review_input(value: dict, *, deduplicate_shared_sections=True) -> tuple[dict, dict]:
    """Translate each arm's local E IDs into the shared, visible W namespace."""
    patient_spans = value.get('patient_spans')
    arms = value.get('arms')
    evidence = value.get('evidence')
    if not isinstance(patient_spans, list) or not isinstance(arms, dict) or set(arms) != {'X', 'Y'}:
        raise ValueError('paired input requires patient_spans and exactly X/Y arms')
    if not patient_spans:
        raise ValueError('paired input requires non-empty patient source text')
    if not isinstance(evidence, dict) or not evidence:
        raise ValueError('paired input requires a non-empty shared evidence dictionary')

    patient_ids = {row.get('id') for row in patient_spans if isinstance(row, dict)}
    evidence_ids = set(evidence)
    if (len(patient_ids) != len(patient_spans) or None in patient_ids
            or any(not isinstance(ref, str) or not re.fullmatch(r'P\d{3,}', ref) for ref in patient_ids)):
        raise ValueError('patient source IDs must be present and unique')
    if any(not isinstance(row.get('text'), str) or not row['text'].strip() for row in patient_spans):
        raise ValueError('every patient source reference must contain non-empty text')
    if any(not isinstance(key, str) or not re.fullmatch(r'W\d{3,}', key) for key in evidence_ids):
        raise ValueError('shared evidence must use stable W-prefixed IDs')
    for key, item in evidence.items():
        if (not isinstance(item, dict)
                or any(not isinstance(item.get(field), str) or not item[field].strip()
                       for field in ('source_type', 'title', 'excerpt'))):
            raise ValueError(f'shared evidence {key} requires a source type, title, and readable excerpt')

    normalized_arms = {}
    bindings = []
    evidence_origins = {key: {'origin_arms': [], 'arm_source_refs': {'X': [], 'Y': []}}
                        for key in sorted(evidence_ids)}
    for arm_name in ('X', 'Y'):
        arm = arms[arm_name]
        if not isinstance(arm, dict) or not isinstance(arm.get('decision'), dict):
            raise ValueError(f'arm {arm_name} requires a structured decision')
        evidence_index = arm.get('evidence_index')
        if not isinstance(evidence_index, dict):
            raise ValueError(f'arm {arm_name} requires its E-to-W evidence index')
        if any(not isinstance(source_ref, str) or not re.fullmatch(r'E\d{3,}', source_ref)
               or target not in evidence_ids for source_ref, target in evidence_index.items()):
            raise ValueError(f'arm {arm_name} has an invalid or unavailable evidence binding')

        local_index = dict(evidence_index)
        decision = copy.deepcopy(arm['decision'])
        revision_history = copy.deepcopy(arm.get('revision_history') or {})
        if not isinstance(revision_history, dict):
            raise ValueError(f'arm {arm_name} revision_history must be an object')
        _validate_patient_refs(decision, patient_ids, arm_name)
        _validate_patient_refs(revision_history, patient_ids, arm_name)
        _bind_source_refs(decision, local_index, patient_ids, evidence_ids, arm_name)
        _bind_source_refs(revision_history, local_index, patient_ids, evidence_ids, arm_name)
        for source_ref, evidence_key in sorted(local_index.items()):
            bindings.append({'arm': arm_name, 'source_ref': source_ref, 'evidence_key': evidence_key})
            evidence_origins[evidence_key]['arm_source_refs'][arm_name].append(source_ref)
        normalized_arms[arm_name] = {
            'decision': decision,
            'synthesis_mode': arm.get('synthesis_mode'),
            'revision_history': revision_history,
        }

    for origin in evidence_origins.values():
        origin['origin_arms'] = [arm for arm, refs in origin['arm_source_refs'].items() if refs]
    unbound_evidence = sorted(key for key, origin in evidence_origins.items() if not origin['origin_arms'])
    if unbound_evidence:
        raise ValueError(f'shared evidence is absent from both arm source indexes: {unbound_evidence}')

    shared_sections = {}
    for field in sorted(set(normalized_arms['X']['decision']) & set(normalized_arms['Y']['decision'])):
        x_value = normalized_arms['X']['decision'][field]
        y_value = normalized_arms['Y']['decision'][field]
        serialized = json.dumps(x_value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        if (deduplicate_shared_sections and x_value == y_value
                and len(serialized.encode('utf-8')) >= 128):
            shared_sections[field] = copy.deepcopy(x_value)
            for arm_name in ('X', 'Y'):
                normalized_arms[arm_name]['decision'].pop(field)
                normalized_arms[arm_name].setdefault('shared_identical_decision_fields', []).append(field)

    prepared = {
        'patient_spans': copy.deepcopy(patient_spans),
        'arms': normalized_arms,
        'shared_decision_sections': shared_sections,
        'evidence': copy.deepcopy(evidence),
    }
    provenance = {
        'evidence_bindings': bindings,
        'evidence_origins': evidence_origins,
        'allowed_patient_refs': sorted(patient_ids),
        'allowed_evidence_keys': sorted(evidence_ids),
    }
    return prepared, provenance


def _bind_source_refs(value, index, patient_ids, evidence_ids, arm_name, *, allow_bound_shared=False):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == 'e_refs':
                if not isinstance(child, list):
                    raise ValueError(f'arm {arm_name} contains a malformed e_refs field')
                translated = []
                for source_ref in child:
                    if source_ref not in index:
                        raise ValueError(f'arm {arm_name} cites E reference absent from its evidence index')
                    evidence_key = index[source_ref]
                    translated.append(evidence_key)
                value[key] = list(dict.fromkeys(translated))
            else:
                value[key] = _bind_source_refs(child, index, patient_ids, evidence_ids, arm_name,
                                                allow_bound_shared=allow_bound_shared)
    elif isinstance(value, list):
        return [_bind_source_refs(child, index, patient_ids, evidence_ids, arm_name,
                                  allow_bound_shared=allow_bound_shared) for child in value]
    elif isinstance(value, str):
        def replace_reference(match):
            prefix, digits = match.groups()
            source_ref = prefix + digits
            if prefix == 'P':
                if source_ref not in patient_ids:
                    raise ValueError(f'arm {arm_name} contains a patient reference absent from the shared input: {source_ref}')
                return source_ref
            if prefix == 'W':
                if allow_bound_shared and source_ref in index.values():
                    return source_ref
                raise ValueError(f'arm {arm_name} contains an unbound shared evidence key: {source_ref}')
            if source_ref not in index:
                raise ValueError(f'arm {arm_name} contains an evidence label absent from its index: {source_ref}')
            return index[source_ref]

        return re.sub(r'(?<![A-Za-z0-9_])([PEW])(\d{3,})(?![A-Za-z0-9_])', replace_reference, value)
    return value


def _validate_patient_refs(value, patient_ids, arm_name):
    if isinstance(value, dict):
        for key, child in value.items():
            if key == 'p_refs':
                if not isinstance(child, list) or any(ref not in patient_ids for ref in child):
                    raise ValueError(f'arm {arm_name} cites patient references absent from the shared input')
            else:
                _validate_patient_refs(child, patient_ids, arm_name)
    elif isinstance(value, list):
        for child in value:
            _validate_patient_refs(child, patient_ids, arm_name)


def validate_pair_review(output: PairReviewOutput, provenance: dict) -> list[dict]:
    patient_refs = set(provenance['allowed_patient_refs'])
    evidence_keys = set(provenance['allowed_evidence_keys'])
    bindings = []
    for finding_index, finding in enumerate(output.differences, 1):
        if not finding.patient_refs and not finding.evidence_keys:
            raise ValueError(f'finding {finding_index} must cite at least one visible patient or evidence source')
        invalid_patient = sorted(set(finding.patient_refs) - patient_refs)
        invalid_evidence = sorted(set(finding.evidence_keys) - evidence_keys)
        if invalid_patient:
            raise ValueError(f'finding {finding_index} cites patient references outside the shared input: {invalid_patient}')
        if invalid_evidence:
            raise ValueError(f'finding {finding_index} cites evidence keys outside the shared input: {invalid_evidence}')
        if len(set(finding.patient_refs)) != len(finding.patient_refs):
            raise ValueError(f'finding {finding_index} repeats a patient reference')
        if len(set(finding.evidence_keys)) != len(finding.evidence_keys):
            raise ValueError(f'finding {finding_index} repeats an evidence key')
        for evidence_key in finding.evidence_keys:
            origin = provenance['evidence_origins'][evidence_key]
            bindings.append({
                'finding_index': finding_index,
                'finding_arm': finding.arm,
                'evidence_key': evidence_key,
                'reviewer_visible': True,
                'origin_arms': origin['origin_arms'],
                'arm_source_refs': origin['arm_source_refs'],
            })
        narrative_fields = finding.model_dump(exclude={'patient_refs', 'evidence_keys'})
        if any(_contains_inline_reference(value) for value in narrative_fields.values()):
            raise ValueError(f'finding {finding_index} must place source references in its structured reference fields')
    if _contains_inline_reference(output.assessment):
        raise ValueError('assessment must place source references in finding reference fields')
    return bindings


def _contains_inline_reference(value):
    if isinstance(value, str):
        return re.search(r'(?<![A-Za-z0-9_])[PEW]\d{3,}(?![A-Za-z0-9_])', value) is not None
    if isinstance(value, dict):
        return any(_contains_inline_reference(child) for child in value.values())
    if isinstance(value, list):
        return any(_contains_inline_reference(child) for child in value)
    return False


def _review_context(prepared: dict, provenance: dict) -> dict:
    return {**prepared, 'evidence_origins': {
        key: {'reviewer_visible': True, 'origin_arms': value['origin_arms']}
        for key, value in provenance['evidence_origins'].items()
    }}


def review_prompt(prepared: dict, provenance: dict) -> str:
    instructions = """比较两份报告的患者事实、关键决策路径、治疗实施条件、证据适用性、备选路径和审核修订连续性。以实际可见的患者原文 P、共享证据窗口 W 和两臂报告为依据。

X 与 Y 表示报告臂。finding.arm 表示主要涉及哪份报告，不限制证据来源必须来自同一臂。两份报告及本请求的完整 evidence 字典均对你可见。evidence_origins.origin_arms 表示该窗口原先提供给哪些报告臂，reviewer_visible 表示该窗口在本次配对评审中可读。为解释相对差异，可以引用另一臂原先可见的证据。每项临床差异至少引用一项实际可见的患者或证据来源。所有患者和证据引用只填入 patient_refs 与 evidence_keys，分别使用共同 P 编号和 W 编号，不要在自然语言中嵌入 P、E 或 W 编号。

`shared_decision_sections` 中的分节在 X、Y 两份报告中内容完全一致，运行时仅保留一份。`shared_identical_decision_fields` 标明该报告臂引用了哪些共享分节。将共享分节同时视为两臂内容，不要把它们理解为缺失。

区分有来源支持的临床实质差异、证据适用性差异、审核连续性不足和无法由当前材料确定的问题。不要把自动审核关闭数量当作正确率，也不要把本次比较写成医生签核。保留会改变实施的依赖、时效、具体药学条件及替代路径。仅指出可由当前可见材料定位的问题。"""
    context = _review_context(prepared, provenance)
    serialized = json.dumps(context, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return f'{instructions}\n\n配对评审输入 JSON\n{serialized}'


def _execution_record(run_id, input_hash, started_at, model_calls, status, elapsed_seconds,
                      error=None, preflight=None, http_attempts=()):
    input_known = all(row.get('input_tokens') is not None for row in model_calls)
    output_known = all(row.get('output_tokens') is not None for row in model_calls)
    usage = {
        'model_requests': len(model_calls),
        'input_tokens': (sum(row['input_tokens'] for row in model_calls) if input_known else None),
        'output_tokens': (sum(row['output_tokens'] for row in model_calls) if output_known else None),
        'input_tokens_known_subtotal': sum(row.get('input_tokens') or 0 for row in model_calls),
        'output_tokens_known_subtotal': sum(row.get('output_tokens') or 0 for row in model_calls),
        'input_tokens_reported_requests': sum(row.get('input_tokens') is not None for row in model_calls),
        'output_tokens_reported_requests': sum(row.get('output_tokens') is not None for row in model_calls),
        'usage_unknown_requests': sum(row.get('input_tokens') is None or row.get('output_tokens') is None
                                      for row in model_calls),
        'monetary_cost': 'unknown',
    }
    result = {
        'run_id': run_id,
        'execution_kind': 'paired_research_review',
        'input_sha256': input_hash,
        'started_at': started_at,
        'finished_at': datetime.now(timezone.utc).isoformat(),
        'status': status,
        'model': model_calls[0].get('model_name') if model_calls else None,
        'elapsed_seconds': elapsed_seconds,
        'model_calls': model_calls,
        'http_attempts': list(http_attempts),
        'observed_usage': usage,
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
    }
    if error:
        result['error'] = error
    if preflight is not None:
        result['preflight'] = preflight
    return result


def _provider_config(args) -> RunConfig:
    return RunConfig(
        model_name=args.model,
        reasoning_effort=args.reasoning_effort,
        max_output_tokens=args.max_output_tokens,
        context_window_tokens=args.context_window_tokens,
        max_request_input_tokens=120_000,
        temperature=1.0,
        max_model_requests=1,
        max_input_tokens=120_000,
        max_prompt_chars=250_000,
        request_timeout_seconds=args.request_timeout_seconds,
        wall_time_seconds=args.wall_time_seconds,
        finalize_reserve_seconds=30,
    )


def _calibrated_input_estimate(calibration_run: Path, prompt: str, config: RunConfig) -> dict:
    """Reserve one request from a comparable, measured same-model review call."""
    calibration_run = calibration_run.resolve()
    execution = json.loads((calibration_run / 'execution.json').read_text(encoding='utf-8'))
    calibration_kind = execution.get('execution_kind')
    archived_model = (execution.get('model') if calibration_kind == 'paired_research_review'
                      else execution.get('configuration', {}).get('model_name'))
    if archived_model not in (None, config.model_name):
        raise ValueError('calibration run model differs from the requested model')

    provider = BoyueProvider(config, api_key='offline-estimate-only')
    current_body = provider._body(PairReviewOutput, prompt)
    current_bytes = len(json.dumps(current_body, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
    measurements = []
    if calibration_kind == 'paired_research_review':
        if execution.get('status') != 'paired_research_review_complete':
            raise ValueError('paired calibration run did not complete a review')
        request_rows = json.loads((calibration_run / 'provider_requests.json').read_text(encoding='utf-8'))
        output_rows = json.loads((calibration_run / 'provider_outputs.json').read_text(encoding='utf-8'))
        calls = execution.get('model_calls', [])
        attempts = execution.get('http_attempts', [])
        if len(request_rows) == len(output_rows) == len(calls) == len(attempts) == 1:
            sent, = request_rows
            reply, = output_rows
            call, = calls
            attempt, = attempts
            body = sent.get('body')
            response = reply.get('response')
            usage = response.get('usage') if isinstance(response, dict) else None
            tokens = usage.get('prompt_tokens') if isinstance(usage, dict) else None
            request_hash = sent.get('request_sha256')
            response_bytes = (json.dumps(response, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
                              if isinstance(response, dict) else b'')
            if (isinstance(body, dict) and isinstance(response, dict) and isinstance(usage, dict)
                    and execution.get('model') == config.model_name
                    and call.get('model_name') == config.model_name and call.get('stage') == 'evidence_auditor'
                    and call.get('status') == 'completed'
                    and reply.get('stage') == 'evidence_auditor'
                    and sent.get('stage') == 'evidence_auditor'
                    and body.get('model') == config.model_name
                    and attempt.get('stage') == 'evidence_auditor'
                    and attempt.get('status') == 'COMPLETED'
                    and attempt.get('http_status', 0) in range(200, 300)
                    and attempt.get('response_received') and not attempt.get('response_body_truncated')
                    and not attempt.get('outcome_unknown')
                    and request_hash == attempt.get('request_sha256') == _receipt_hash(body)
                    and len(response_bytes) == attempt.get('response_body_bytes')
                    and _sha256(response_bytes) == attempt.get('response_body_sha256')
                    and response.get('model') == config.model_name
                    and isinstance(tokens, int) and not isinstance(tokens, bool) and tokens > 0
                    and call.get('input_tokens') == tokens
                    and call.get('output_tokens') == usage.get('completion_tokens')
                    and len(body.get('tools', [])) == 1
                    and isinstance(body['tools'][0].get('function', {}).get('parameters'), dict)):
                body_bytes = len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
                if current_bytes * 0.5 <= body_bytes <= current_bytes * 1.5:
                    measurements.append((tokens, body_bytes))
    else:
        requests_path = calibration_run / 'roles/evidence_auditor/provider_requests.json'
        outputs_path = calibration_run / 'roles/evidence_auditor/provider_outputs.json'
        request_rows = json.loads(requests_path.read_text(encoding='utf-8'))
        output_rows = json.loads(outputs_path.read_text(encoding='utf-8'))
        call_rows = {}
        for row in execution.get('model_calls', []):
            logical_id = row.get('logical_request_id')
            if logical_id:
                call_rows.setdefault(logical_id, []).append(row)
        requests = {}
        for row in request_rows:
            logical_id = row.get('logical_request_id')
            if logical_id:
                requests.setdefault(logical_id, []).append(row)
        outputs = {}
        for row in output_rows:
            logical_id = row.get('logical_request_id')
            if logical_id:
                outputs.setdefault(logical_id, []).append(row)
        for logical_id, reply_rows in outputs.items():
            sent_rows = requests.get(logical_id, [])
            calls = call_rows.get(logical_id, [])
            if len(reply_rows) != 1 or len(sent_rows) != 1 or len(calls) != 1:
                continue
            row, = reply_rows
            sent, = sent_rows
            call, = calls
            body = sent.get('body')
            envelope = row.get('provider_envelope')
            usage = envelope.get('usage') if isinstance(envelope, dict) else None
            tokens = usage.get('prompt_tokens') if isinstance(usage, dict) else None
            transport_attempts = call.get('transport_attempts', []) if isinstance(call, dict) else []
            attempt = transport_attempts[-1] if transport_attempts else {}
            transport_completed = bool(call and call.get('transport_status') == 'COMPLETED'
                                       and attempt.get('status') == 'COMPLETED'
                                       and attempt.get('response_received') and not attempt.get('outcome_unknown')
                                       and attempt.get('completion_id') == call.get('completion_id'))
            envelope_hash = call.get('provider_envelope_sha256') if isinstance(call, dict) else None
            receipt_hash = call.get('provider_receipt_sha256') if isinstance(call, dict) else None
            response = row.get('response') if isinstance(row, dict) else None
            if (not isinstance(sent, dict) or not isinstance(body, dict) or not isinstance(envelope, dict)
                    or not transport_completed or body.get('model') != config.model_name
                    or not isinstance(tokens, int) or isinstance(tokens, bool) or tokens < 1
                    or call.get('input_tokens') != tokens
                    or call.get('model_name') != config.model_name
                    or envelope.get('model') != config.model_name
                    or call.get('stage') != 'evidence_auditor'
                    or sent.get('request_sha256') != call.get('request_fingerprint')
                    or sent.get('request_sha256') != _receipt_hash(body)
                    or not envelope_hash or envelope_hash != _receipt_hash(envelope)
                    or receipt_hash and receipt_hash != _receipt_hash(row)
                    or row.get('stage') != 'evidence_auditor'
                    or row.get('physical_attempt_id') != attempt.get('attempt_id')
                    or envelope.get('id') != call.get('completion_id')
                    or not isinstance(response, dict) or response.get('id') != call.get('completion_id')
                    or response.get('model') != config.model_name
                    or response.get('usage') != usage
                    or len(body.get('tools', [])) != 1
                    or not isinstance(body['tools'][0].get('function', {}).get('parameters'), dict)):
                continue
            body_bytes = len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
            if body_bytes < current_bytes * 0.5 or body_bytes > current_bytes * 1.5:
                continue
            measurements.append((tokens, body_bytes))
    if not measurements:
        raise ValueError('calibration run has no completed, comparable same-model review request with reported input usage')

    largest_scaled_measurement = max(tokens * current_bytes / body_bytes for tokens, body_bytes in measurements)
    reserved = int(largest_scaled_measurement * 1.35 + 1024)
    return {
        'method': f'same_model_{calibration_kind or "evidence_auditor"}_measured_usage_scaled_by_comparable_request_bytes_plus_35_percent_and_1024',
        'calibration_kind': calibration_kind or 'evidence_auditor',
        'calibration_run_id': execution.get('run_id'),
        'calibration_input_sha256': execution.get('input_sha256'),
        'calibration_same_paired_snapshot': False,
        'calibration_requests': len(measurements),
        'largest_reported_input_tokens': max(tokens for tokens, _ in measurements),
        'estimated_current_input_tokens': reserved,
        'current_body_utf8_bytes': current_bytes,
        'context_window_tokens': config.context_window_tokens,
        'max_output_tokens': config.max_output_tokens,
        'max_request_input_tokens': config.max_request_input_tokens,
        'model_request_limit': config.max_model_requests,
    }


def run(args) -> int:
    input_path = args.inputs.resolve()
    output_dir = args.out.resolve()
    started_at = datetime.now(timezone.utc).isoformat()
    started_clock = time.monotonic()
    run_id = f'{datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")}_{uuid4().hex[:12]}'
    output_dir.mkdir(parents=True, mode=0o700, exist_ok=False)

    provider = None
    llm = None
    source_hash = None
    preflight = None
    status, error, exit_code = 'failed', None, 1
    try:
        raw_bytes = input_path.read_bytes()
        source_hash = _sha256(raw_bytes)
        value = json.loads(raw_bytes)
        if not isinstance(value, dict):
            raise ValueError('paired input root must be a JSON object')
        prepared, provenance = prepare_review_input(
            value, deduplicate_shared_sections=not getattr(args, 'keep_identical_sections', False))
        context = _review_context(prepared, provenance)
        prompt = review_prompt(prepared, provenance)
        _write_json(output_dir / 'paired_review_inputs.json', prepared)
        _write_json(output_dir / 'comparison_source_bindings.json', provenance)
        if args.prepare_only:
            status, exit_code = 'prepared_only', 0
        else:
            if args.calibration_run is None:
                raise ValueError('--live requires a comparable same-model --calibration-run with reported Provider usage')
            config = _provider_config(args)
            if not args.prepare_only:
                preflight = _calibrated_input_estimate(args.calibration_run, prompt, config)
                estimate = preflight['estimated_current_input_tokens']
                if estimate > min(config.max_request_input_tokens,
                                  config.context_window_tokens - config.max_output_tokens,
                                  config.max_input_tokens):
                    raise ValueError(f'calibrated input reservation exceeds configured request budget: {estimate}')
                preflight['admitted'] = True
                provider = RecordingBoyueProvider(config, estimate)
                llm = StructuredLLM(provider, config)
                result = llm.generate(stage='evidence_auditor', response_model=PairReviewOutput, prompt=prompt,
                                      allow_structure_retry=False)
                bound = validate_pair_review(result, provenance)
                _write_json(output_dir / 'pair_review.json', result.model_dump(mode='json'))
                _write_json(output_dir / 'finding_evidence_bindings.json', bound)
                status, error, exit_code = 'paired_research_review_complete', None, 0
    except KeyboardInterrupt:
        status, error, exit_code = 'interrupted', 'KeyboardInterrupt', 130
    except Exception as exc:
        status, error = 'failed', f'{type(exc).__name__}: {exc}'
    finally:
        calls = [call.model_dump(mode='json') for call in llm.budget.calls] if llm else []
        _write_json(output_dir / 'provider_requests.json', provider.requests if provider else [])
        _write_json(output_dir / 'provider_outputs.json', provider.responses if provider else [])
        _write_json(output_dir / 'execution.json', _execution_record(
            run_id, source_hash, started_at, calls, status, time.monotonic() - started_clock, error, preflight,
            provider.http_attempts if provider else ()))
    return exit_code


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--inputs', type=Path, required=True, help='Archived paired_review_inputs.json')
    parser.add_argument('--out', type=Path, required=True, help='Private output directory')
    parser.add_argument('--calibration-run', type=Path,
                        help='Completed same-model evidence-auditor run of comparable request size used for input reservation')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--prepare-only', action='store_true')
    mode.add_argument('--live', action='store_true')
    parser.add_argument('--keep-identical-sections', action='store_true',
                        help='Control condition that includes identical report sections separately for both arms')
    parser.add_argument('--model', default='kimi-k3.1-pro')
    parser.add_argument('--reasoning-effort', choices=('low', 'high', 'max'), default='low')
    parser.add_argument('--max-output-tokens', type=int, default=8000)
    parser.add_argument('--context-window-tokens', type=int, default=131072)
    parser.add_argument('--request-timeout-seconds', type=float, default=900)
    parser.add_argument('--wall-time-seconds', type=float, default=1800)
    args = parser.parse_args(argv)
    os.umask(0o077)
    return run(args)


if __name__ == '__main__':
    raise SystemExit(main())
