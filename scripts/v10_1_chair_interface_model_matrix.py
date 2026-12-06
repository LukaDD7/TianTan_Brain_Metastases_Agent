"""Frozen four-call Chair comparison. Offline preparation unless --live is explicit."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import types
from collections import Counter
from copy import deepcopy
from pathlib import Path
from typing import Annotated, get_args, get_origin
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator
from pydantic import BaseModel
from typing_extensions import TypeAliasType

from mdt_v10 import http
from mdt_v10.llm import LLMCallError, StructuredLLM
from mdt_v10.models import EvidenceItem
from mdt_v10.pipeline import atomic_write_text
from mdt_v10_multi import models as current_models
from mdt_v10_multi.budget import CampaignBudget, MultiConfig, StageBoyue
from mdt_v10_multi.content import chair_content_problems, chair_task_adequacy
from mdt_v10_multi.evidence import EvidenceAccess
from mdt_v10_multi.models import (ChairDraft, ClinicalRoles, MDTDraft, PharmacyCheck, Preparation,
                                 RoleExecutionRecord, SpecialistRun)
from mdt_v10_multi.pharmacy import PharmacyTarget
from mdt_v10_multi.fields import handoff_dump
from mdt_v10_multi.pipeline import Run, digest
from mdt_v10_multi.recovery import CandidateRecovery
from mdt_v10_multi.transport import fingerprint as request_fingerprint
from scripts.v10_1_replay_interface import capture, import_old, read, saved_request

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / 'mdt_v10_multi/tests/fixtures/workflow/patient.txt'
RUN2 = ROOT / 'workspace/traces/v10_1_real_synthetic_e2e_second/20261203T102644_a470c819e9f7'
FLASH = 'deepseek-v4.1-flash'
PRO = 'deepseek-v4.1-pro'
HOST = 'apicz.boyuerichdata.com'
HISTORICAL_COMMIT = '6565f069905c963ea3a7e05e2b74da86a3a9bd68'
OUTPUT_LIMIT = 32_768
INPUT_RESERVATION_MARGIN_BYTES = 2_048
CONDITIONS = {'B': ('revised', FLASH), 'D': ('revised', PRO)}
REPEATS = (1, 2)
EXECUTION_ORDER = (('B', 1), ('D', 1), ('D', 2), ('B', 2))


def write(path, value):
    atomic_write_text(path, json.dumps(value, ensure_ascii=False, indent=2, default=_json) + '\n')


def _json(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode='json')
    raise TypeError(type(value).__name__)


def sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                      separators=(',', ':')).encode()).hexdigest()


def source_manifest():
    paths = [Path(__file__).resolve(), ROOT / 'scripts/v10_1_replay_interface.py',
             ROOT / 'scripts/v10_1_replay_b1_semantic.py']
    for directory, pattern in ((ROOT / 'mdt_v10', '*.py'), (ROOT / 'mdt_v10_multi', '*.py'),
                               (ROOT / 'mdt_v10_multi/prompts', '*.md')):
        paths.extend(directory.glob(pattern))
    return {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(set(paths))}


def source_commit():
    return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, check=True,
                          capture_output=True, text=True).stdout.strip()


def input_snapshot():
    files = {str(path.relative_to(RUN2)): hashlib.sha256(path.read_bytes()).hexdigest()
             for path in sorted(RUN2.rglob('*')) if path.is_file()}
    return {'fixture_sha256': hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
            'historical_run_id': RUN2.name, 'run2_files': files,
            'snapshot_sha256': sha({'fixture_sha256': hashlib.sha256(FIXTURE.read_bytes()).hexdigest(),
                                    'historical_run_id': RUN2.name, 'run2_files': files})}


def require_run2(run2):
    if Path(run2).resolve() != RUN2.resolve():
        raise ValueError('the controlled comparison is pinned to the authorized Run 2 snapshot')
    return RUN2


def rubric():
    return {
        'name': 'CHAIR_FIXED_CASE_COMPONENT_PASS',
        'frozen_before_dispatch': True,
        'required_per_call': ['function_call_completed', 'provider_schema_compliant',
                              'observed_runtime_accepted', 'runtime_accepted_without_isolation',
                              'decision_complete_shape', 'content_adequate', 'specialist_integration_complete',
                              'request_identity_valid', 'model_identity_matched', 'budget_fully_accounted'],
        'forbidden_per_call': ['semantic_content_warnings', 'repetition_loop_detected', 'budget_tripped',
                               'execution_error', 'missing_or_uncertain_usage', 'post_dispatch_freeze_error'],
        'finish_reasons': ['stop', 'tool_calls'],
        'calls_per_model': 2,
        'partial_if_only_one_call_passes': True,
        'scope': 'One fixed synthetic provisional Chair diagnostic; not general capability or clinical correctness.',
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
    }


def historical_models(commit):
    source = subprocess.run(['git', 'show', f'{commit}:mdt_v10_multi/models.py'], cwd=ROOT,
                            check=True, capture_output=True, text=True).stdout
    name = '_v10_1_archived_chair_models_' + commit[:8]
    module = types.ModuleType(name)
    module.__file__ = f'{commit}:mdt_v10_multi/models.py'
    module.__package__ = 'mdt_v10_multi'
    sys.modules[name] = module
    exec(compile(source, module.__file__, 'exec'), module.__dict__)
    return module, hashlib.sha256(source.encode()).hexdigest()


def construct_archived(model, raw):
    """Construct a pinned historical shape; its execution receipt, not new validators, is its authority."""
    if not isinstance(raw, dict):
        raise TypeError('archived model must be an object')
    values = {}
    for name, field in model.model_fields.items():
        if name in raw:
            values[name] = construct_archived_annotation(field.annotation, raw[name])
    return model.model_construct(**values)


def construct_archived_annotation(annotation, raw):
    if raw is None:
        return None
    if isinstance(annotation, TypeAliasType):
        return construct_archived_annotation(annotation.__value__, raw)
    if get_origin(annotation) is Annotated:
        return construct_archived_annotation(get_args(annotation)[0], raw)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return construct_archived(annotation, raw)
    if get_origin(annotation) is list:
        item_type, = get_args(annotation)
        return [construct_archived_annotation(item_type, row) for row in raw]
    choices = [choice for choice in get_args(annotation)
               if isinstance(choice, type) and issubclass(choice, BaseModel)]
    if len(choices) == 1:
        return construct_archived(choices[0], raw)
    if choices and isinstance(raw, dict) and 'role' in raw:
        selected = next((choice for choice in choices
                         if raw['role'] in get_args(choice.model_fields['role'].annotation)), None)
        if selected is not None:
            return construct_archived(selected, raw)
    if choices:
        raise TypeError('ambiguous archived model branch')
    return raw


def construct_current(value):
    """Preserve an archived object graph without applying newly added clinical validators."""
    if isinstance(value, BaseModel):
        model = getattr(current_models, type(value).__name__, None)
        if model is None or not issubclass(model, BaseModel):
            raise TypeError(f'unreviewed archived model {type(value).__name__}')
        return model.model_construct(**{name: construct_current(getattr(value, name))
                                       for name in type(value).model_fields})
    if isinstance(value, list):
        return [construct_current(item) for item in value]
    return value


def restore(run2, patient, out):
    ledger = read(run2 / 'execution.json')
    if (ledger['run_id'] != run2.name or ledger['commit'] != HISTORICAL_COMMIT
            or ledger['input_sha256'] != hashlib.sha256(patient).hexdigest()
            or not patient.startswith(b'SYNTHETIC_MDT_CASE_001')):
        raise ValueError('the authorized Run 2 synthetic snapshot does not match')
    settings = MultiConfig.model_validate(ledger['configuration'])
    run = Run(settings, out / 'restoration', None, input_bytes=patient,
              clinical_as_of=ledger['clinical_as_of'], knowledge_cutoff=ledger['knowledge_cutoff'])
    if [s.model_dump(mode='json') for s in run.spans] != read(run2 / 'sources/patient.json'):
        raise ValueError('archived patient spans differ from the fixture')
    evidence = read(run2 / 'sources/evidence.json')
    if any(hashlib.sha256(row['excerpt'].encode()).hexdigest() != row['content_sha256'] for row in evidence):
        raise ValueError('archived evidence fingerprint mismatch')
    run.evidence = [EvidenceItem.model_validate(row) for row in evidence]
    run.retrieval.registry = types.SimpleNamespace(items=run.evidence)
    run.retrieval.records = [EvidenceAccess.model_validate(row) for row in read(run2 / 'sources/retrieval.json')]
    legacy, legacy_sha = historical_models(ledger['commit'])
    migrations = []
    for role in ClinicalRoles:
        record = read(run2 / 'roles' / role / 'record.json')
        path = run2 / 'roles' / role / 'output.json'
        raw = read(path) if path.exists() else None
        if (record not in ledger['stages'] or record['stage'] != role
                or (digest(raw) if raw is not None else None) != record['output_sha256']):
            raise ValueError(f'archived {role} output does not match execution')
        opinion = None
        if raw is not None:
            archived = construct_archived(legacy.SPECIALTY_MODELS[role], raw)
            opinion = construct_current(archived)
            before = archived.model_dump(mode='json', exclude_none=True, exclude_defaults=True)
            after = opinion.model_dump(mode='json', exclude_none=True, exclude_defaults=True, warnings=False)
            if before != after:
                raise ValueError(f'legacy migration changed {role} content')
            reference_only = sum(not (row.treatment_line or row.stop_reason or row.components or row.responses
                                      or any(row.administration_dates_as_reported))
                                 for row in getattr(archived.specialty_details, 'episodes', []))
            migrations.append({'role': role, 'adapter': 'pinned_historical_shape_construct_then_current_shape_construct',
                               'reference_only_episodes_preserved': reference_only,
                               'entry_kind_absent_preserved': role == 'oncology_pharmacy'})
        run.specialists.append(SpecialistRun.model_construct(
            record=RoleExecutionRecord.model_validate(record), opinion=opinion))
    reconciliation = read(run2 / 'roles/oncology_pharmacy/reconciliation.json')
    run.pharmacy_targets = [PharmacyTarget.model_validate(row) for row in reconciliation['targets']]
    run.reconciliation_checks = [PharmacyCheck.model_validate(row) for row in reconciliation['checks']]
    prepared = Preparation(limitations=['自动准备不可用，后续角色以原始病历为依据。'])
    write(out / 'legacy_migration.json', {
        'historical_commit': ledger['commit'], 'historical_models_sha256': legacy_sha,
        'reason': 'Read-only experiment adaptation; no archived item was discarded or clinically edited.',
        'items': migrations, 'pharmacy_targets_restored_from_reconciliation': len(run.pharmacy_targets),
    })
    return run, prepared


def check_body(body, model):
    expected = {'model', 'temperature', 'max_tokens', 'stream', 'messages', 'tools', 'tool_choice', 'reasoning_effort'}
    if (set(body) != expected or body['model'] != model or body['temperature'] != 0
            or body['max_tokens'] != OUTPUT_LIMIT or body['stream'] is not False
            or body['reasoning_effort'] != 'low' or len(body['tools']) != 1
            or body['tool_choice']['function']['name'] != body['tools'][0]['function']['name']):
        raise ValueError('frozen request differs from the controlled generation contract')


def original_request(run2):
    ledger = read(run2 / 'execution.json')
    record = read(run2 / 'roles/orchestrator/record.json')
    call = ledger['model_calls'][record['call_indices'][0] - 1]
    saved = saved_request(run2, call)
    requests = read(run2 / 'roles/orchestrator/provider_requests.json')
    row = next(row for row in requests if row['logical_request_id'] == call['logical_request_id'])
    body = deepcopy(row['body'])
    if row['request_sha256'] != digest(body):
        raise ValueError('invalid archived request fingerprint')
    instruction, context = body['messages']
    visible = json.loads(context['content'])
    if (instruction['content'] + '\n\n输入：\n' + context['content'] != saved['prompt']
            or body['tools'][0]['function']['parameters'] != saved['schema']
            or not body['tools'][0]['function']['name'].endswith('_' + call['logical_request_id'])):
        raise ValueError('provider body differs from the archived Chair dispatch')
    check_body(body, FLASH)
    return body, visible, call['logical_request_id']


def revised_request(context, model):
    settings = MultiConfig(model_name=model, reasoning_effort='low', budget_mode='governed',
                           max_model_requests=1, max_physical_requests=1, max_recovery_requests=0,
                           max_transport_retries=0, max_output_tokens=OUTPUT_LIMIT,
                           request_timeout_seconds=480, wall_time_seconds=480, finalize_reserve_seconds=0,
                           external_tools=[], max_tool_calls=0, max_http_calls=0)
    provider = StageBoyue(settings, api_key='offline-preparation-only')
    provider.stage = 'orchestrator'
    prompt = context['prompt']
    schema = context['recovery'].contract.schema
    logical_id = hashlib.sha256((prompt + json.dumps(provider._parameters(schema), sort_keys=True)).encode()).hexdigest()[:32]
    provider.execution_id = logical_id
    body = provider._body(schema, prompt)
    check_body(body, model)
    if body['tools'][0]['function']['parameters'] != provider._parameters(schema):
        raise ValueError('revised provider schema differs from its request contract')
    return body, logical_id


def make_plan(original, revised, logical_ids, comparator=PRO):
    if not comparator or comparator == FLASH:
        raise ValueError('comparator must be a distinct exact model ID')
    conditions = {condition: (interface, comparator if model == PRO else model)
                  for condition, (interface, model) in CONDITIONS.items()}
    requests = {}
    for condition, (interface, model) in conditions.items():
        source = original if interface == 'original' else revised
        body = deepcopy(source)
        body['model'] = model
        check_body(body, model)
        requests[condition] = {'interface': interface, 'model': model, 'logical_request_id': logical_ids[interface],
                               'body': body, 'repeats': list(REPEATS), 'transport_retries': 0,
                               'structure_retries': 0, 'recovery_requests': 0}
    for interface in ('original', 'revised'):
        pair = [requests[c] for c, (kind, _) in conditions.items() if kind == interface]
        if not pair:
            continue
        flash = next(row for row in pair if row['model'] == FLASH)
        other = next(row for row in pair if row['model'] == comparator)
        without_model = lambda row: {k: v for k, v in row['body'].items() if k != 'model'}
        if without_model(flash) != without_model(other):
            raise ValueError(f'{interface} model arms differ beyond model ID')
    for condition, row in requests.items():
        repeat_bodies = [deepcopy(row['body']) for _ in REPEATS]
        if any(body != repeat_bodies[0] for body in repeat_bodies[1:]):
            raise ValueError('repeated calls must use identical frozen bodies')
        row['repeat_body_sha256'] = [sha(body) for body in repeat_bodies]
    return requests


def input_comparison(run, original_payload, context):
    revised = context['payload']
    original_opinions = original_payload['upstream_opinions']
    if revised['upstream_opinions'] != original_opinions:
        raise ValueError('revised Chair changed the frozen specialist handoffs')
    for field in ('patient_spans', 'evidence', 'prepare_limitations'):
        if revised[field] != original_payload[field]:
            raise ValueError(f'revised Chair changed frozen {field}')
    opinions = {row['role']: row['opinion'] for row in original_opinions if row['opinion']}
    paths = context['refs'].by_id
    def archived_at(path):
        parts = path.split('/')
        if parts[:1] != ['specialists'] or parts[1] not in opinions:
            raise ValueError('invalid archived specialist path')
        value = opinions[parts[1]]
        for part in parts[2:]:
            value = value[int(part)] if isinstance(value, list) else value[part]
        return value
    shown_targets = revised['pharmacy_targets']
    if len(shown_targets) != len(run.pharmacy_targets):
        raise ValueError('revised Chair lost a pharmacy target')
    for shown, target in zip(shown_targets, run.pharmacy_targets, strict=True):
        row = deepcopy(shown)
        if paths.get(row.pop('id')) != target.id:
            raise ValueError('revised Chair changed a pharmacy target identity')
        expected_reports = handoff_dump(target, exclude_defaults=True, exclude_none=True).get('medication_reports', [])
        reports = row.get('medication_reports', [])
        if len(reports) != len(expected_reports):
            raise ValueError('revised Chair lost a medication report')
        for index, report in enumerate(reports):
            if set(report) == {'role', 'source_ref'}:
                original = dict(archived_at(paths[report['source_ref']]))
                original.pop('source_id', None)
                if original != expected_reports[index]['medication'] or report['role'] != expected_reports[index]['role']:
                    raise ValueError('compact medication report differs from its archived source')
                reports[index] = expected_reports[index]
        if row != handoff_dump(target, exclude_defaults=True, exclude_none=True):
            raise ValueError('revised Chair changed a pharmacy target')
    expected_checks = [handoff_dump(row, exclude_defaults=True) for row in run.reconciliation_checks]
    if len(revised['pharmacy_checks']) != len(expected_checks):
        raise ValueError('revised Chair lost a pharmacy check')
    for index, (shown, expected) in enumerate(zip(revised['pharmacy_checks'], expected_checks, strict=True)):
        row = dict(shown)
        if 'source_id' in row:
            original = dict(archived_at(paths[row['source_id']]))
            original.pop('source_id', None)
            original['target'] = paths.get(original['target'], original['target'])
            if original != expected:
                raise ValueError('compact pharmacy check differs from its archived source')
        if paths.get(row['target']) != expected['target'] or row['status'] != expected['status']:
            raise ValueError('revised Chair changed a pharmacy check target or status')

    def metrics(payload):
        strings = []
        def collect(value):
            if isinstance(value, str):
                strings.append(value)
            elif isinstance(value, dict):
                for child in value.values():
                    collect(child)
            elif isinstance(value, list):
                for child in value:
                    collect(child)
        collect(payload)
        counts = Counter(strings)
        return {'utf8_bytes': len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()),
                'characters': len(json.dumps(payload, ensure_ascii=False, separators=(',', ':'))),
                'conservative_token_estimate_utf8_div4_plus1024': len(json.dumps(
                    payload, ensure_ascii=False, separators=(',', ':')).encode()) // 4 + 1024,
                'string_instances': len(strings), 'duplicate_string_instances': sum(n - 1 for n in counts.values()),
                'duplicate_string_ratio': round(sum(n - 1 for n in counts.values()) / max(1, len(strings)), 6)}
    return {'original': metrics(original_payload), 'revised': metrics(revised),
            'patient_and_evidence_identical': True, 'specialist_handoffs_identical': True,
            'pharmacy_target_and_check_lossless_binding': True,
            'revised_only_fields': sorted(set(revised) - set(original_payload)),
            'token_estimates_are_not_provider_usage': True}


def build_plan(run2, patient, out, comparator=PRO):
    require_run2(run2)
    snapshot = input_snapshot()
    out.mkdir(parents=True, mode=0o700, exist_ok=False)
    run, prepared = restore(run2, patient, out)
    original, original_payload, original_id = original_request(run2)
    context = capture(run, lambda: run.chair(prepared, synthesis_mode='provisional'))
    context['specialists'] = run.specialists
    revised, revised_id = revised_request(context, FLASH)
    requests = make_plan(original, revised, {'original': original_id, 'revised': revised_id}, comparator)
    comparison = input_comparison(run, original_payload, context)
    missing_opinions = [item.record.role for item in run.specialists
                        if item.record.execution_status != 'completed' or item.opinion is None]
    if set(missing_opinions) != {'molecular_pathology', 'neurosurgery'} or len(missing_opinions) != 2:
        raise ValueError('Run 2 missing-opinion snapshot differs from the frozen provisional task')
    if snapshot != input_snapshot():
        raise ValueError('Run 2 or fixture changed while building the experiment')
    plan = {'fixture': 'SYNTHETIC_MDT_CASE_001', 'historical_run': run2.name,
            'historical_commit': HISTORICAL_COMMIT, 'task': 'provisional_chair_diagnostic',
            'final_synthesis': False, 'publication': False, 'full_e2e': False,
            'missing_opinions': missing_opinions,
            'conditions': requests, 'input_comparison': comparison,
            'models': {'flash': FLASH, 'comparator': comparator}, 'seed': 'absent', 'top_p': 'absent',
            'historical_pilot_conditions_excluded': ['A1', 'A2', 'historical B1'],
            'monetary_cost': 'UNKNOWN', 'maximum_logical_requests': 4, 'maximum_physical_posts': 4,
            'source_commit': source_commit(), 'source_files': source_manifest(),
            'input_snapshot_sha256': snapshot['snapshot_sha256'],
            'engineering_rubric_sha256': sha(rubric())}
    write(out / 'experiment_plan.json', plan)
    for condition, row in requests.items():
        write(out / condition / 'request_body.json', row['body'])
    write(out / 'revised_context.json', context['payload'])
    write(out / 'revised_schema.json', revised['tools'][0]['function']['parameters'])
    return plan, context


def freeze_manifest_path(out):
    return out.parent / f'{out.name}.freeze_manifest.json'


def freeze_experiment(out):
    paths = [out / 'experiment_plan.json', out / 'model_selection.json', out / 'revised_context.json',
             out / 'revised_schema.json', out / 'engineering_rubric.json']
    paths.extend(out / condition / 'request_body.json' for condition in CONDITIONS)
    artifacts = {str(path.relative_to(out)): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}
    logical_bodies = {f'{condition}{repeat}': {
        'path': f'{condition}/request_body.json',
        'sha256': artifacts[f'{condition}/request_body.json'],
    } for condition, repeat in EXECUTION_ORDER}
    manifest = {'status': 'FROZEN', 'source_commit': source_commit(), 'source_files': source_manifest(),
                'input_snapshot': input_snapshot(), 'artifacts': artifacts, 'logical_request_bodies': logical_bodies,
                'manifest_location': 'outside the experiment directory; verified before and after every model POST'}
    write(freeze_manifest_path(out), manifest)
    return manifest


def verify_freeze(out):
    manifest = read(freeze_manifest_path(out))
    if manifest['source_commit'] != source_commit() or manifest['source_files'] != source_manifest():
        raise ValueError('source or Git commit changed after experiment freeze')
    for relative, expected in manifest['artifacts'].items():
        path = out / relative
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ValueError(f'frozen experiment artifact changed: {relative}')
    plan = read(out / 'experiment_plan.json')
    if plan['source_commit'] != manifest['source_commit'] or plan['source_files'] != manifest['source_files']:
        raise ValueError('plan source identity differs from the external freeze manifest')
    snapshot = input_snapshot()
    if manifest.get('input_snapshot') != snapshot or plan.get('input_snapshot_sha256') != snapshot['snapshot_sha256']:
        raise ValueError('Run 2 or fixture content changed after experiment freeze')
    if sha(read(out / 'engineering_rubric.json')) != plan['engineering_rubric_sha256']:
        raise ValueError('engineering rubric changed after experiment freeze')
    for invocation, item in manifest['logical_request_bodies'].items():
        condition, repeat = invocation[0], int(invocation[1:])
        expected_body = plan['conditions'][condition]['body']
        if repeat not in REPEATS or read(out / item['path']) != expected_body:
            raise ValueError(f'frozen request identity differs for {invocation}')
        if item['sha256'] != manifest['artifacts'][item['path']] or hashlib.sha256(
                (out / item['path']).read_bytes()).hexdigest() != item['sha256']:
            raise ValueError(f'frozen request bytes differ for {invocation}')
    return manifest


class FrozenBodyProvider(StageBoyue):
    def __init__(self, config, body, logical_request_id, **kwargs):
        super().__init__(config, **kwargs)
        self.frozen_body = deepcopy(body)
        self.frozen_logical_request_id = logical_request_id

    def prepare_request_prompt(self, prompt):
        self.execution_id = self.frozen_logical_request_id
        if self.ledger is not None:
            self.ledger.next_request_id = self.execution_id
        return prompt

    def _body(self, response_model, prompt):
        return deepcopy(self.frozen_body)

    def estimate_input_tokens(self, *, response_model, prompt):
        return input_reservation(self.frozen_body)


def input_reservation(body):
    wire_bytes = len(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode())
    return wire_bytes + INPUT_RESERVATION_MARGIN_BYTES


def invocation_config(model, input_cap):
    return MultiConfig(model_name=model, reasoning_effort='low', budget_mode='governed',
                       max_model_requests=1, max_physical_requests=1, max_recovery_requests=0,
                       max_transport_retries=0, max_output_tokens=OUTPUT_LIMIT,
                       max_input_tokens=input_cap, max_total_output_tokens=OUTPUT_LIMIT,
                       max_total_tokens=input_cap + OUTPUT_LIMIT,
                       request_timeout_seconds=480, wall_time_seconds=480, finalize_reserve_seconds=0,
                       external_tools=[], max_tool_calls=0, max_http_calls=0)


def discover_models(provider, out, comparator=None):
    provider.validate_configuration()
    if urlsplit(provider.url).hostname != HOST:
        raise ValueError('unexpected authorized provider host')
    endpoint = provider.url.removesuffix('/chat/completions') + '/models'
    started = time.monotonic()
    try:
        response = http.request('GET', endpoint, timeout_seconds=30,
                                headers={'Authorization': f'Bearer {provider.api_key}'})
        envelope = response.json()
        rows = envelope.get('data', []) if isinstance(envelope, dict) else []
        ids = [row.get('id') for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)]
        selected_ids = {FLASH, PRO} | ({comparator} if comparator else set())
        selected = [row for row in rows if isinstance(row, dict) and row.get('id') in selected_ids]
        result = {'status': 'VERIFIED', 'http_status': response.status_code,
                  'elapsed_seconds': time.monotonic() - started, 'available_ids': ids,
                  'selected_models': selected,
                  'model_records': {row['id']: row for row in rows if isinstance(row, dict) and isinstance(row.get('id'), str)},
                  'flash_available': FLASH in ids, 'pro_available': PRO in ids,
                  'comparator_model_id': comparator,
                  'comparator_available': comparator in ids if comparator else None,
                  'pro_fallback_allowed': False, 'monetary_price': 'UNKNOWN'}
    except Exception as exc:
        result = {'status': 'UNKNOWN', 'elapsed_seconds': time.monotonic() - started,
                  'error_type': type(exc).__name__, 'flash_available': False, 'pro_available': False,
                  'comparator_model_id': comparator, 'comparator_available': False if comparator else None,
                  'pro_fallback_allowed': False, 'monetary_price': 'UNKNOWN'}
    write(out / 'provider_models.json', result)
    return result


def model_selection(discovery, comparator):
    ids = discovery.get('available_ids', [])
    if discovery.get('status') != 'VERIFIED' or FLASH not in ids or comparator not in ids or comparator == FLASH:
        raise ValueError('both exact frozen model IDs must be returned by the same Boyue endpoint')
    selected = discovery.get('model_records', {}).get(comparator, {})
    return {
        'status': 'VERIFIED_EXACT_PROVIDER_IDS',
        'provider': HOST,
        'flash_model_id': FLASH,
        'comparator_model_id': comparator,
        'selection_basis': 'Exact provider-listed ID selected after discovery; no version equivalence is inferred.',
        'provider_model_record': selected,
        'function_calling': 'VERIFIED_ONLY_BY_CONTROLLED_COMPONENT_CALL',
        'structured_output': 'VERIFIED_ONLY_BY_CONTROLLED_COMPONENT_CALL',
        'context_length_tokens': selected.get('context_length', 'UNKNOWN'),
        'maximum_output_tokens': selected.get('max_output_tokens', 'UNKNOWN'),
        'requested_output_tokens_both_models': OUTPUT_LIMIT,
        'parameter_compatibility': 'Identical frozen body except model; temperature=0, reasoning_effort=low, no seed/top_p.',
        'provider_confounding': 'UNKNOWN_INTERNAL_GATEWAY_ROUTING; same configured endpoint and exact model IDs',
        'monetary_price': 'UNKNOWN',
    }


def text_metrics(value, raw):
    strings = []
    structural_fields = {
        'action_key', 'action_refs', 'p_refs', 'e_refs', 'target', 'source_ref', 'id', 'role', 'roles',
        'kind', 'intent', 'priority', 'disposition', 'status', 'execution_status', 'applicability',
        'certainty', 'date_precision', 'pharmacy_risk', 'name', 'route', 'formulation',
    }
    def collect(item, field=None):
        if field in structural_fields:
            return
        if isinstance(item, str):
            strings.append(item)
        elif isinstance(item, dict):
            for key, child in item.items():
                collect(child, key)
        elif isinstance(item, list):
            for child in item:
                collect(child, field)
    collect(value)
    text = re.sub(r'\s+', '', '\n'.join(strings) if strings else (raw or ''))
    width = 24
    grams = [text[i:i+width] for i in range(max(0, len(text) - width + 1))]
    sentences = [re.sub(r'\s+', '', s) for s in re.split(r'[。！？!?；;\n]+', '\n'.join(strings) if strings else (raw or ''))]
    sentences = [s for s in sentences if len(s) >= 8]
    counts = Counter(sentences)
    return {'repeated_char_24gram_ratio': round(1 - len(set(grams)) / max(1, len(grams)), 6),
            'duplicated_sentence_ratio': round(sum(n - 1 for n in counts.values()) / max(1, len(sentences)), 6),
            'maximum_sentence_repetitions': max(counts.values(), default=0),
            'text_characters': len(text), 'ngram_definition': 'normalized output string values; overlapping 24-character shingles'}


def semantic_content_warnings(parsed):
    return [{'code': problem.category, **problem.record()} for problem in chair_content_problems(parsed)]


def evaluate(condition, reply, context, original_payload):
    raw = reply.get('wire_arguments')
    parsed = None
    try:
        candidate = json.loads(raw) if isinstance(raw, str) else raw
        parsed = candidate if isinstance(candidate, dict) else None
    except ValueError:
        pass
    body_schema = reply['expected_function']  # Always record the paired function even for malformed replies.
    request_body = reply['request_body']
    errors = list(Draft202012Validator(request_body['tools'][0]['function']['parameters']).iter_errors(parsed)) \
        if parsed is not None else []
    legacy = condition in {'A', 'C'} or CONDITIONS.get(condition, ('revised', None))[0] == 'original'
    payload = original_payload if legacy else context['payload']
    recovery = CandidateRecovery('orchestrator', MDTDraft if legacy else ChairDraft,
                                 context['refs'], payload, validate=context['recovery'].validate)
    output, validation_error = None, None
    if parsed is not None:
        candidate = deepcopy(parsed)
        try:
            if legacy:
                if isinstance(candidate.get('execution_id'), str):
                    candidate.pop('execution_id')
                candidate, _ = import_old(candidate, context)
            output = recovery.submit(candidate)
        except Exception as exc:
            validation_error = f'{type(exc).__name__}: {exc}'
    submitted_actions = parsed.get('actions', []) if parsed else []
    actions = submitted_actions if isinstance(submitted_actions, list) else []
    keys = [row.get('action_key') for row in actions
            if isinstance(row, dict) and isinstance(row.get('action_key'), str)]
    key_set = set(keys)
    invalid_action_refs = []
    for section in ('sequence', 'decision_gaps'):
        submitted_rows = parsed.get(section, []) if parsed else []
        rows = submitted_rows if isinstance(submitted_rows, list) else []
        for row in rows:
            refs = row.get('action_refs', []) if isinstance(row, dict) else []
            if isinstance(refs, list):
                invalid_action_refs.extend(ref for ref in refs
                                           if not isinstance(ref, str) or ref not in key_set)
    submitted_dispositions = parsed.get('specialist_dispositions', []) if parsed else []
    dispositions = submitted_dispositions if isinstance(submitted_dispositions, list) else []
    invalid_targets = [row.get('target') for row in dispositions
                       if isinstance(row, dict) and (not isinstance(row.get('target'), str)
                                                     or row.get('target') not in context['refs'].by_id)]
    repetition = text_metrics(parsed, raw if isinstance(raw, str) else None)
    repetition_loop = bool(repetition['repeated_char_24gram_ratio'] >= 0.2
                           or repetition['maximum_sentence_repetitions'] >= 3)
    content_warnings = semantic_content_warnings(parsed)
    task_adequacy = chair_task_adequacy(output, context.get('specialists', []),
                                       patient_text=recovery.patient) if output is not None else None
    return {'function_name_paired': body_schema, 'function_call_completed': bool(
                reply.get('expected_function') == reply.get('returned_function')
                and reply.get('finish_reason') in {'stop', 'tool_calls'} and raw is not None),
            'json_object': parsed is not None, 'provider_schema_compliant': parsed is not None and not errors,
            'provider_schema_errors': [{'path': list(e.path), 'message': e.message} for e in errors[:20]],
            'runtime_accepted_without_isolation': output is not None and not recovery.isolated,
            'runtime_validation_error': validation_error, 'isolated_items': [x.model_dump() for x in recovery.isolated],
            'action_count': len(actions), 'invalid_reference_count': len(invalid_action_refs) + len(invalid_targets),
            'invalid_action_references': invalid_action_refs, 'invalid_specialist_targets': invalid_targets,
            'decision_complete_shape': bool(actions or (parsed or {}).get('no_action_reason')),
            'semantic_content_warnings': content_warnings,
            'content_adequate': not content_warnings and bool(
                task_adequacy and task_adequacy['content_adequate']),
            'specialist_integration_complete': bool(
                task_adequacy and task_adequacy['specialist_integration_complete']),
            'task_adequacy': task_adequacy,
            'clinical_validity': 'REQUIRES CLINICAL REVIEW',
            'specialist_integration_count': len({context['refs'].by_id.get(row.get('target'), '').split('/')[1]
                                                 for row in dispositions if isinstance(row, dict)
                                                 and isinstance(row.get('target'), str)
                                                 and context['refs'].by_id.get(row.get('target'), '').startswith('specialists/')}),
            'repetition_loop_detected': repetition_loop, **repetition,
            'acceptance_basis': 'current-code replay of the saved wire arguments'}


def execute_one(condition, repeat, row, context, original_payload, patient, out, campaign):
    estimated = input_reservation(row['body'])
    settings = invocation_config(row['model'], estimated)
    provider = FrozenBodyProvider(settings, row['body'], row['logical_request_id'])
    invocation = f'{condition}{repeat}'
    run = Run(settings, out / 'invocations', provider, input_bytes=patient,
              clinical_as_of='2031-04-04', knowledge_cutoff='2031-04-04', campaign=campaign)
    run._response_start = 0
    run.provider.stage = 'orchestrator'
    schema = MDTDraft if row['interface'] == 'original' else ChairDraft
    recovery = CandidateRecovery('orchestrator', schema, context['refs'],
                                 original_payload if schema is MDTDraft else context['payload'],
                                 validate=context['recovery'].validate)
    request_model = recovery.contract.schema
    run.budget.start_stage('orchestrator', row['body']['tools'][0]['function']['parameters'], (), role='orchestrator')
    preflight = {'planned_mandatory_stages': ['orchestrator'], 'conditional_stages': [],
                 'expected_request_count': 1, 'maximum_permitted_physical_requests': 1,
                 'expected_input_tokens': run.budget.context_input_estimate(estimated),
                 'conservative_input_reservation': estimated,
                 'input_estimation_method': f'utf8_bytes_plus_{INPUT_RESERVATION_MARGIN_BYTES}_not_a_tokenizer_guarantee',
                 'expected_output_tokens': OUTPUT_LIMIT, 'recovery_reserve': {'requests': 0},
                 'configured_global_limits': {'physical_requests': 1, 'input_tokens': estimated,
                                              'output_tokens': OUTPUT_LIMIT, 'total_tokens': estimated + OUTPUT_LIMIT,
                                              'wall_time_seconds': 480},
                 'model_constraints': {'context_window_tokens': settings.context_window_tokens,
                                       'max_output_tokens_per_request': OUTPUT_LIMIT},
                 'campaign_allocation': run.budget.campaign_allocation,
                 'feasible': run.budget.context_input_estimate(estimated) <= settings.input_limit('orchestrator'),
                 'monetary_cost': 'UNKNOWN'}
    run.write('budget_preflight.json', preflight)
    if not preflight['feasible']:
        run.checkpoint('failed')
        return {'condition': condition, 'repeat': repeat, 'interface': row['interface'], 'model': row['model'],
                'status': 'NOT_RUN', 'reason': 'infeasible preflight', 'logical_requests': 0, 'physical_posts': 0,
                'transport_attempts': 0, 'controlled_valid': False}
    started = time.monotonic()
    error = None
    try:
        prompt = context['prompt'] if row['interface'] == 'revised' else (
            row['body']['messages'][0]['content'] + '\n\n输入：\n' + row['body']['messages'][1]['content'])
        run.llm.generate(stage='orchestrator', response_model=request_model,
                         prompt=prompt, recovery=recovery, allow_structure_retry=False)
    except (LLMCallError, ValueError) as exc:
        error = f'{type(exc).__name__}: {exc}'.replace(run.provider.api_key or '\0', '[REDACTED]')
    finally:
        if run.budget.pending is not None:
            run.budget.record(stage='orchestrator', estimated=estimated, started=started,
                              error='component did not return')
    calls = run.budget.calls
    call = calls[0] if calls else None
    replies = run.provider.responses
    reply = dict(replies[-1]) if replies else {}
    reply['request_body'] = deepcopy(row['body'])
    run.write('provider_outputs.json', run.provider.responses)
    evaluation = evaluate(condition, reply, context, original_payload) if replies else {
        'function_call_completed': False, 'json_object': False, 'provider_schema_compliant': False,
        'runtime_accepted_without_isolation': False}
    accounting = run.budget.accounting()
    model_matched = bool(call and call.model_name == row['model'])
    attempts = call.transport_attempts if call else []
    physical_posts = accounting['estimated_upper_bound']['physical_requests']
    candidate_statuses = [candidate['status'] for candidate in run.llm.candidates]
    request_identity_valid = bool(call and call.endpoint_hostname == HOST
                                  and call.request_fingerprint == request_fingerprint(row['body']))
    budget_fully_accounted = bool(not run.budget.tripped
                                  and not any(accounting['uncertain'].values())
                                  and not any(accounting['active_reservations'].values())
                                  and not call.global_budget_overrun and not call.remaining_capacity_insufficient) if call else False
    result = {'condition': condition, 'repeat': repeat, 'interface': row['interface'], 'model': row['model'],
              'experiment_invocation_id': invocation, 'run_id': run.run_dir.name,
              'logical_request_id': f"{row['logical_request_id']}:{invocation}",
              'frozen_function_request_id': row['logical_request_id'], 'attempt_ids': [a.attempt_id for a in attempts],
              'logical_requests': len(calls), 'physical_posts': physical_posts, 'transport_attempts': len(attempts),
              'response_id': call.completion_id if call else None,
              'provider_request_id': call.provider_request_id if call else None,
              'requested_model': row['model'], 'response_model': call.model_name if call else None,
              'model_identity_matched': model_matched, 'request_identity_valid': request_identity_valid,
              'controlled_valid': bool(model_matched and request_identity_valid and physical_posts == 1
                                       and len(attempts) == 1 and call.transport_status == 'COMPLETED'),
              'finish_reason': call.finish_reason if call else None,
              'input_tokens': call.input_tokens if call else None, 'output_tokens': call.output_tokens if call else None,
              'reasoning_tokens': call.reasoning_tokens if call else None, 'text_tokens': call.text_tokens if call else None,
              'elapsed_seconds': call.elapsed_seconds if call else time.monotonic() - started,
              'transport_status': call.transport_status if call else None, 'error': error,
              'budget_accounting': accounting, 'budget_tripped': run.budget.tripped,
              'budget_fully_accounted': budget_fully_accounted,
              'candidate_statuses': candidate_statuses,
              'observed_runtime_accepted': candidate_statuses == ['accepted'],
              'evaluation': dict(evaluation, acceptance_basis='current-code replay of the saved wire arguments')}
    run.write('component_result.json', result)
    run.checkpoint('component_finished')
    write(out / condition / f'result_{repeat}.json', result)
    return result


def summarize(results):
    summary = []
    campaign_freeze_valid = all(not row.get('post_dispatch_freeze_error')
                                and not row.get('pre_dispatch_freeze_error') for row in results)
    for condition in CONDITIONS:
        rows = [row for row in results if row['condition'] == condition]
        executed = [row for row in rows if row.get('physical_posts', 0) > 0]
        valid = [row for row in executed if row.get('controlled_valid')]
        def rate(field):
            return sum(bool(row.get('evaluation', {}).get(field)) for row in executed) / len(executed) if executed else None
        new = CONDITIONS[condition][0] == 'revised'
        passed = bool(new and len(rows) == len(executed) == len(valid) == 2
                      and {row.get('repeat') for row in rows} == {1, 2} and all(
            row['evaluation'].get('function_call_completed')
            and row['evaluation'].get('provider_schema_compliant')
            and row.get('observed_runtime_accepted')
            and row['evaluation'].get('runtime_accepted_without_isolation')
            and row['evaluation'].get('decision_complete_shape')
            and row['evaluation'].get('content_adequate')
            and row['evaluation'].get('specialist_integration_complete')
            and not row['evaluation'].get('repetition_loop_detected')
            and not row['evaluation'].get('semantic_content_warnings')
            and not row.get('budget_tripped') and row.get('budget_fully_accounted') and not row.get('error')
            and not row.get('post_dispatch_freeze_error')
            and row.get('finish_reason') in {'stop', 'tool_calls'} for row in valid))
        model = next((row.get('model') for row in rows if row.get('model')), CONDITIONS[condition][1])
        freeze_valid = campaign_freeze_valid
        summary.append({'condition': condition, 'interface': CONDITIONS[condition][0], 'model': model,
                        'planned_calls': 2, 'executed_calls': len(executed),
                        'not_run_calls': max(0, 2 - len(executed)),
                        'physical_posts': sum(row.get('physical_posts', 0) for row in executed),
                        'controlled_valid_calls': len(valid),
                        'budget_clean_calls': sum(bool(row.get('budget_fully_accounted')) for row in executed),
                        'schema_pass_rate': rate('provider_schema_compliant'),
                        'observed_runtime_acceptance_rate': (
                            sum(bool(row.get('observed_runtime_accepted')) for row in executed) / len(executed)
                            if executed else None),
                        'runtime_acceptance_rate': rate('runtime_accepted_without_isolation'),
                        'content_adequacy_rate': rate('content_adequate'),
                        'specialist_integration_complete_rate': rate('specialist_integration_complete'),
                        'repetition_loop_count': sum(bool(row['evaluation'].get('repetition_loop_detected')) for row in valid),
                        'semantic_warning_count': sum(bool(row['evaluation'].get('semantic_content_warnings')) for row in valid),
                        'completion_tokens': [row.get('output_tokens') for row in executed],
                        'reasoning_tokens': [row.get('reasoning_tokens') for row in executed],
                        'text_tokens': [row.get('text_tokens') for row in executed],
                        'finish_reasons': [row.get('finish_reason') for row in executed],
                        'elapsed_seconds': [row.get('elapsed_seconds') for row in executed],
                        'freeze_valid': freeze_valid, 'chair_component_pass': passed and freeze_valid,
                        'status': 'FREEZE_VIOLATION' if not freeze_valid else
                        ('VERIFIED' if passed else
                         ('NOT_RUN' if not executed else 'IMPLEMENTED BUT NOT FULLY VERIFIED'))})
    return summary


def run_live(plan, context, run2, out, models):
    require_run2(run2)
    verify_freeze(out)
    patient = FIXTURE.read_bytes()
    _, original_payload, _ = original_request(run2)
    available = set(models.get('available_ids', []))
    enabled = [c for c, (_, model) in CONDITIONS.items()
               if (plan['models']['comparator'] if model == PRO else model) in available]
    allocations = [input_reservation(plan['conditions'][condition]['body']) for condition, _ in EXECUTION_ORDER]
    campaign = CampaignBudget(max_runs=4, max_physical_requests=4,
                              max_input_tokens=sum(allocations), max_total_output_tokens=4 * OUTPUT_LIMIT,
                              wall_time_seconds=4 * 480)
    expected_inputs = [(value + 3) // 4 + 1024 for value in allocations]
    component_preflights = []
    for (condition, repeat), reservation, point in zip(EXECUTION_ORDER, allocations, expected_inputs, strict=True):
        row = plan['conditions'][condition]
        settings = invocation_config(row['model'], reservation)
        reasons = []
        if condition not in enabled:
            reasons.append('exact model ID unavailable')
        if point > settings.input_limit('orchestrator', OUTPUT_LIMIT):
            reasons.append('context/input hard capacity insufficient')
        prompt_characters = sum(len(message['content']) for message in row['body']['messages']) + 6
        if prompt_characters > settings.max_prompt_chars:
            reasons.append('prompt character limit exceeded')
        component_preflights.append({
            'experiment_invocation_id': f'{condition}{repeat}', 'model': row['model'],
            'hard_input_reservation': reservation, 'input_point_estimate': point,
            'hard_output_reservation': OUTPUT_LIMIT, 'prompt_characters': prompt_characters,
            'maximum_physical_requests': 1, 'automatic_retry': False,
            'feasible': not reasons, 'reasons': reasons,
        })
    preflight = {
        'planned_mandatory_stages': ['provisional orchestrator diagnostic'] * 4,
        'conditional_stages': [], 'expected_request_count': 4,
        'maximum_permitted_physical_requests': 4, 'expected_input_tokens': expected_inputs,
        'expected_output_tokens': OUTPUT_LIMIT * 4, 'conservative_input_reservation': allocations,
        'recovery_reserve': {'requests': 0, 'physical_posts': 0},
        'configured_global_limits': campaign.limits,
        'model_constraints': {'configured_context_window_tokens': MultiConfig().context_window_tokens,
                              'max_output_tokens_per_request': OUTPUT_LIMIT,
                              'provider_verified_model_limits': 'UNKNOWN'},
        'execution_order': [f'{condition}{repeat}' for condition, repeat in EXECUTION_ORDER],
        'component_preflights': component_preflights,
        'feasible': len(component_preflights) == 4 and all(row['feasible'] for row in component_preflights),
        'monetary_cost': 'UNKNOWN',
    }
    write(out / 'campaign_preflight.json', preflight)
    write(out / 'campaign_budget.json', {'outer_authorization': {'logical_requests': 4, 'physical_posts': 4,
            'input_tokens': 1_500_000, 'output_tokens': 1_000_000, 'wall_time_seconds': 7_200},
            'allocated': campaign.limits, 'automatic_retry': False, 'automatic_e2e': False,
            'comparator_exact_id_required': True, 'fallback': False, 'monetary_price': 'UNKNOWN'})
    if not preflight['feasible']:
        return [{'condition': condition, 'repeat': repeat, 'interface': plan['conditions'][condition]['interface'],
                 'model': plan['conditions'][condition]['model'], 'status': 'NOT_RUN',
                 'reason': 'four-call campaign preflight infeasible', 'physical_posts': 0}
                for condition, repeat in EXECUTION_ORDER]
    results = []
    stop = None
    for condition, repeat in EXECUTION_ORDER:
        row = plan['conditions'][condition]
        if condition not in enabled or stop:
            reasons = []
            if condition not in enabled:
                reasons.append('exact model ID unavailable')
            if stop:
                reasons.append(stop)
            result = {'condition': condition, 'repeat': repeat, 'interface': row['interface'], 'model': row['model'],
                      'status': 'NOT_RUN', 'reason': '; '.join(reasons), 'physical_posts': 0}
        else:
            try:
                verify_freeze(out)
            except Exception as exc:
                stop = f'campaign stopped before dispatch by freeze verification: {type(exc).__name__}'
                result = {'condition': condition, 'repeat': repeat, 'interface': row['interface'],
                          'model': row['model'], 'status': 'NOT_RUN', 'reason': stop, 'physical_posts': 0,
                          'pre_dispatch_freeze_error': type(exc).__name__}
            else:
                result = execute_one(condition, repeat, row, context, original_payload, patient, out, campaign)
                try:
                    verify_freeze(out)
                except Exception as exc:
                    result['post_dispatch_freeze_error'] = type(exc).__name__
                    stop = f'campaign stopped after receipt by freeze verification: {type(exc).__name__}'
                if result.get('post_dispatch_freeze_error'):
                    pass
                elif result['physical_posts'] and result['budget_tripped']:
                    stop = 'campaign stopped by budget accounting protection'
                elif result['physical_posts'] and not result['model_identity_matched']:
                    stop = 'campaign stopped because returned model identity differed'
                elif result['transport_status'] in {'TRANSPORT_FAILED', 'OUTCOME_UNKNOWN'}:
                    stop = 'single transport attempt failed; automatic resampling is forbidden'
        results.append(result)
        write(out / condition / f'result_{repeat}.json', result)
        write(out / 'results.json', results)
        write(out / 'summary.json', summarize(results))
    return results


def reanalyze(run2, patient, out):
    require_run2(run2)
    manifest = verify_freeze(out)
    analysis = out / 'reanalysis'
    run, prepared = restore(run2, patient, analysis)
    _, original_payload, _ = original_request(run2)
    context = capture(run, lambda: run.chair(prepared, synthesis_mode='provisional'))
    context['specialists'] = run.specialists
    original_results = read(out / 'results.json')
    before_reanalysis = analysis / 'summary_before_reanalysis.json'
    original_summary = read(before_reanalysis if before_reanalysis.exists() else out / 'summary.json')
    results = []
    for original in original_results:
        row = deepcopy(original)
        if row.get('physical_posts', 0) > 0:
            receipt = out / 'invocations' / row['run_id'] / 'provider_outputs.json'
            reply = dict(read(receipt)[-1])
            reply['request_body'] = read(out / row['condition'] / 'request_body.json')
            row['evaluation'] = evaluate(row['condition'], reply, context, original_payload)
            row['reanalysis'] = {'provider_outputs_sha256': hashlib.sha256(receipt.read_bytes()).hexdigest(),
                                 'original_result_sha256': hashlib.sha256(json.dumps(
                                     original, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
                                 'raw_receipt_modified': False}
        else:
            row['precise_not_run_reason'] = original.get('reason', 'not executed; see the original result')
        row['reanalysis_original_result_sha256'] = hashlib.sha256(json.dumps(
            original, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        results.append(row)
    write(analysis / 'summary_before_reanalysis.json', original_summary)
    write(analysis / 'results.json', results)
    summary = summarize(results)
    write(analysis / 'summary.json', summary)
    rubric_path = out / 'engineering_rubric.json'
    write(analysis / 'metadata.json', {
        'status': 'OFFLINE_REANALYSIS', 'provider_model_posts': 0, 'raw_receipts_modified': False,
        'original_results_sha256': hashlib.sha256((out / 'results.json').read_bytes()).hexdigest(),
        'original_summary_sha256': hashlib.sha256((out / 'summary.json').read_bytes()).hexdigest(),
        'current_source_commit': source_commit(), 'current_source_files': source_manifest(),
        'input_snapshot_sha256': manifest['input_snapshot']['snapshot_sha256'],
        'current_rubric_sha256': hashlib.sha256(rubric_path.read_bytes()).hexdigest() if rubric_path.exists() else 'UNKNOWN',
        'original_top_level_summary_modified': False,
        'limitation': 'Current source hashes describe reanalysis, not a recovered exact snapshot of the live experiment.'})
    return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run2', type=Path, default=RUN2)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--discovery', type=Path)
    parser.add_argument('--comparator')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--discover-only', action='store_true')
    mode.add_argument('--prepare-only', action='store_true')
    mode.add_argument('--live', action='store_true')
    mode.add_argument('--reanalyze-existing', action='store_true')
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.discover_only:
        args.out.mkdir(parents=True, mode=0o700, exist_ok=False)
        provider = StageBoyue(MultiConfig(model_name=FLASH, budget_mode='governed'))
        result = discover_models(provider, args.out, comparator=args.comparator)
        print(json.dumps({'status': result['status'], 'available_ids': result.get('available_ids', [])},
                         ensure_ascii=False, indent=2))
        return 0
    if args.reanalyze_existing:
        results = reanalyze(args.run2.resolve(), FIXTURE.read_bytes(), args.out.resolve())
        print(json.dumps(summarize(results), ensure_ascii=False, indent=2))
        return 0
    if args.prepare_only:
        if not args.discovery or not args.comparator:
            raise ValueError('preparation requires --discovery and --comparator')
        discovery = read(args.discovery)
        selection = model_selection(discovery, args.comparator)
        plan, _ = build_plan(args.run2.resolve(), FIXTURE.read_bytes(), args.out.resolve(), args.comparator)
        write(args.out / 'model_selection.json', selection)
        write(args.out / 'engineering_rubric.json', rubric())
        freeze_experiment(args.out.resolve())
        write(args.out / 'execution_status.json', {'status': 'PREPARED', 'provider_model_posts': 0,
                                                   'live_dispatch_requires': '--live'})
        print('PREPARED', args.out, 'provider model POSTs 0')
        return 0
    if args.live:
        if not args.comparator:
            raise ValueError('live execution requires the frozen --comparator')
        out = args.out.resolve()
        require_run2(args.run2.resolve())
        verify_freeze(out)
        plan = read(out / 'experiment_plan.json')
        if plan['models']['comparator'] != args.comparator or plan['maximum_physical_posts'] != 4:
            raise ValueError('live model or request cap differs from the frozen plan')
        if plan['source_files'] != source_manifest():
            raise ValueError('runtime source changed after experiment freeze')
        for condition, row in plan['conditions'].items():
            if read(out / condition / 'request_body.json') != row['body']:
                raise ValueError(f'{condition} request body changed after experiment freeze')
        frozen_selection = read(out / 'model_selection.json')
        discovery_dir = out / 'live_discovery'
        discovery_dir.mkdir(mode=0o700, exist_ok=False)
        provider = StageBoyue(MultiConfig(model_name=FLASH, budget_mode='governed'))
        models = discover_models(provider, discovery_dir, comparator=args.comparator)
        selection = model_selection(models, args.comparator)
        if (selection['flash_model_id'], selection['comparator_model_id'], selection['provider']) != (
                frozen_selection['flash_model_id'], frozen_selection['comparator_model_id'], frozen_selection['provider']):
            raise ValueError('live model identity differs from frozen selection')
        write(out / 'live_model_selection.json', selection)
        run, prepared = restore(args.run2.resolve(), FIXTURE.read_bytes(), out / 'live_context')
        context = capture(run, lambda: run.chair(prepared, synthesis_mode='provisional'))
        context['specialists'] = run.specialists
        results = run_live(plan, context, args.run2.resolve(), out, models)
        verify_freeze(out)
        print(json.dumps(summarize(results), ensure_ascii=False, indent=2))
        return 0
    raise ValueError('select --discover-only, --prepare-only, --live or --reanalyze-existing')


if __name__ == '__main__':
    raise SystemExit(main())
