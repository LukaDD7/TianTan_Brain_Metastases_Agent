"""Build frozen cohorts, distill DEV findings, and promote only after live VAL replay."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import get_args

from pydantic import Field, ValidationError

from mdt_v10.boyue import LIVE_PROVIDERS, load_local_env
from mdt_v10.models import EvidenceItem
from mdt_v10.pipeline import parse_source_spans

from ..budget import GlobalBudget, INPUT_SEPARATOR, KIMI_PRO, KIMI_TOOL_INSTRUCTION, MINIMAX_M4, StageBoyue
from ..development import RunArchive
from ..fields import WireModel
from ..models import ModelRequest
from ..pipeline import digest
from ..transport import body_tool_spec, matches_structured_receipt, structured_reply
from .case_rag import build_index
from .cohort import (FrozenEvidence, SPLITS, build_split, load_manifest, read_case, read_json, sealed, write_json)
from .estimates import dry_budget
from .experiment_runner import (approved_pack, locked_directory, run_job, study_cases, study_config,
                                verify_experiment)
from .guardrails import freeze_pack, load_memory_pack, validate_memory_entry_ebm, validate_memory_pack_integrity
from .injector import TAG_TERMS
from .receipts import (StudyRun, load_run_paths, no_reused_dispatches, require, same_model, summarize_runs,
                       verify_wire_settings)
from .schema import AuditCategory, AuditMemoryEntry, ConsolidationProposal, MEMORY_ROLES, MemoryCandidate

ROLE_CODES = dict(zip(MEMORY_ROLES, ('IMG', 'ONC', 'MOL', 'NS', 'RAD', 'PHARM', 'CHAIR'), strict=True))
MAX_DISTILLED_ENTRIES_PER_CLUSTER = 2
MAX_ENTRIES_PER_BUCKET = 3
MAX_ENTRY_OVERTRIGGER_COUNT = 2
MIN_TRIGGERS_FOR_OVERTRIGGER_RATE = 2
MAX_ENTRY_OVERTRIGGER_RATE = 0.20
DISTILL_PROMPT = (
    '从已审阅的开发期缺陷中提炼该角色可以重复使用的核查动作。依据多条记录判断共性及适用范围。'
    '每组缺陷最多提炼 1–2 条高浓缩、可跨病例复用的核查规则；同源或相近核查要点应合并为一条，严禁把单个病例拆成多条细碎条目。'
    '写明何时回查本例原始 P、核查哪些执行前提，以及需要重新检索或核验的权威 E 类型。'
    '只使用可解释的触发标签或普通临床术语。保留证据不适用时应暂缓的边界。'
    '不得复制病例标识、姓名、日期、引文编号或病例原文，不得给出处方或疗效数值。'
    '没有可泛化核查动作时提交空列表。'
)
CONSOLIDATE_PROMPT = (
    '结合本组现有记忆条目（existing_entries）与本轮开发期新缺陷（observed_defects），执行跨轮受控合并。'
    '对每条现有记忆或新缺陷返回操作：KEEP（保留原条目不变，需填 target_memory_id）、'
    'MERGE（将新缺陷合并强化进现有条目，需填 target_memory_id 与更新后的 candidate）、'
    '或 ADD（确实属于不同风险机制且本组总数不超过 3 条时新增，需填 candidate 且不填 target_memory_id）。'
    '严禁重复建规；同源要点必须 MERGE。不得复制病例标识、姓名、日期、引文编号或病例原文，不得给出处方或疗效数值。'
)


class DistilledChecklist(WireModel):
    entries: list[MemoryCandidate] = Field(max_length=MAX_DISTILLED_ENTRIES_PER_CLUSTER)


class ConsolidatedChecklist(WireModel):
    operations: list[ConsolidationProposal] = Field(max_length=MAX_ENTRIES_PER_BUCKET)


class ProviderDistiller:
    """Use the same function calling, physical attempt ledger and model identity as the MDT workflow."""

    def __init__(self, directory, *, config=None):
        self.directory = directory
        self.config = config or study_config()
        self.requests = []
        self.responses = []

    def __call__(self, task):
        # Prepare is the existing generic observe-mode transport envelope; the
        # stored task and function identify this logical call as distillation.
        config = self.config
        budget = GlobalBudget(config, lambda: None)
        provider = StageBoyue(config).for_run(budget)
        provider.requires_exact_model = True
        provider.validate_configuration()

        def save_request(stage, execution_id, body):
            self.requests.append({'task': task, 'logical_request_id': execution_id, 'body': body,
                                  'request_sha256': digest(body)})
            write_json(self.directory / 'distiller_request.json', self.requests)

        budget.request_receipt = save_request

        def bind_response(call):
            if provider.responses:
                raw = provider.responses[-1]
                call.provider_receipt_sha256 = digest(raw)
                call.provider_envelope_sha256 = digest(raw['provider_envelope'])

        budget.receipt = bind_response
        consolidating = bool(task.get('existing_entries'))
        response_schema = ConsolidatedChecklist if consolidating else DistilledChecklist
        base_prompt = CONSOLIDATE_PROMPT if consolidating else DISTILL_PROMPT
        payload_key = 'operations' if consolidating else 'entries'
        limit = MAX_ENTRIES_PER_BUCKET if consolidating else MAX_DISTILLED_ENTRIES_PER_CLUSTER
        prompt = provider.prepare_request_prompt(base_prompt + INPUT_SEPARATOR + json.dumps(task, ensure_ascii=False))
        parameters = provider._parameters(response_schema)
        budget.start_stage('prepare', parameters, ())
        estimate = provider.estimate_input_tokens(response_model=response_schema, prompt=prompt)
        estimate, timeout = budget.before_request(prompt, estimate)
        started = time.monotonic()
        reply = None
        error = None
        try:
            reply = provider.complete(stage='prepare', response_model=response_schema, prompt=prompt,
                                      timeout_seconds=timeout)
            require(same_model(reply.model_name, config.model_name) and reply.invalid_reason is None
                    and isinstance(reply.value, dict) and set(reply.value) == {payload_key}
                    and isinstance(reply.value[payload_key], list)
                    and len(reply.value[payload_key]) <= limit,
                    f'{config.model_name} did not submit a complete distiller checklist')
            return reply.value[payload_key]
        except (RuntimeError, KeyboardInterrupt) as exc:
            error = type(exc).__name__
            raise
        finally:
            budget.record(stage='prepare', estimated=estimate, started=started, error=error,
                          usage=reply.usage if reply else None, model_name=reply.model_name if reply else None,
                          finish_reason=reply.finish_reason if reply else None)
            self.responses.append({'model_calls': [call.model_dump(mode='json') for call in budget.calls],
                                   'provider_outputs': provider.responses})
            write_json(self.directory / 'distiller_response.json', self.responses)


def study_runs(root, cases, **kwargs):
    paths = load_run_paths(root, [case for case, _, _ in cases])
    return [StudyRun(paths[case.case_id], case=case, patient=patient, snapshot=snapshot, **kwargs)
            for case, patient, snapshot in cases]


def target_role(finding):
    parts = finding.target.split('/')
    if len(parts) >= 2 and parts[0] == 'specialists' and parts[1] in MEMORY_ROLES:
        return parts[1]
    return 'oncology_pharmacy' if finding.category == 'pharmacy' else 'orchestrator'


def extract_defects(dev_runs):
    clusters = defaultdict(list)
    for run in dev_runs:
        require(run.case.split == 'DEV_EVOLUTION' and run.initial_review is not None
                and run.initial_review.execution.candidate_integrity == 'full',
                'DEV distillation requires a real paired initial review for every assigned case')
        evidence = {item['id']: item for item in run.archive.source('sources/evidence.json')}
        lineage = digest(run.execution)
        for review in run.reviews:
            if review.findings is None or review.execution.candidate_integrity != 'full':
                continue
            review_hash = digest(review)
            require(review_hash in run.review_deltas, 'DEV review was made against an unaccounted draft')
            corrections = [row for row in run.revision_receipts.values() if row['prior'] == review]
            material = review.material_findings
            for index, finding in enumerate([*review.findings, *review.unresolved_prior_findings]):
                if finding not in material:
                    continue
                clusters[target_role(finding), finding.category].append({
                    'finding': finding.model_dump(mode='json'),
                    'source_types': sorted({evidence[key]['source_type'] for key in finding.e_refs}),
                    'revision_deltas': [distill_revision(row, index) for row in corrections],
                    'pharmacy_delta_checks': run.review_deltas[review_hash],
                    'run_hash': lineage,
                })
    return clusters


def distill_revision(row, finding_index):
    edits = row['edits'].model_dump(mode='json')
    linked = {section: [edit for edit in entries if finding_index in edit['finding_indices']]
              for section, entries in edits.items() if isinstance(entries, list)
              and section != 'no_action_reason_finding_indices'}
    if finding_index in edits['no_action_reason_finding_indices']:
        linked['no_action_reason'] = edits['no_action_reason']
    return {'status': row['status'], 'draft_revision': linked,
            'pharmacy_delta_checks': [check.model_dump(mode='json') for check in row['checks']]}


def clinical_content(value):
    if isinstance(value, list):
        return [clinical_content(item) for item in value]
    if isinstance(value, dict):
        return {key: clinical_content(item) for key, item in value.items() if
                key not in {'index', 'finding_indices', 'p_refs', 'e_refs', 'action_id', 'action_ids',
                            'target', 'pharmacy_match', 'check_targets'}}
    return value


def _entry_summary(entry):
    return {
        'memory_id': entry.memory_id,
        'trigger_pattern': entry.trigger_pattern.model_dump(mode='json'),
        'check_directive': entry.check_directive,
        'evidence_requirement': entry.evidence_requirement,
        'supporting_finding_count': entry.source_lineage.supporting_finding_count,
    }


def distillation_tasks(clusters, surviving_entries=None):
    by_bucket = defaultdict(list)
    for entry in (surviving_entries or ()):
        by_bucket[entry.target_role, entry.audit_error_category].append(entry)
    tasks = []
    for (role, category), defects in sorted(clusters.items()):
        payload = {
            'target_role': role,
            'audit_error_category': category,
            'available_clinical_tags': list(TAG_TERMS),
            'observed_defects': [clinical_content({key: value for key, value in row.items()
                                                  if key != 'run_hash'}) for row in defects],
        }
        existing = by_bucket.get((role, category))
        if existing:
            payload['existing_entries'] = [_entry_summary(item) for item in existing]
        tasks.append((role, category, payload))
    return tasks


def _distiller_body_parts(body):
    if 'instructions' in body and 'input' in body:
        return body['instructions'], body['input']
    messages = body.get('messages') or []
    require(len(messages) >= 2, 'distiller body is missing prompt messages')
    return messages[0]['content'], messages[1]['content']


def verify_distiller(directory, clusters, *, config=None, surviving_entries=None):
    tasks = distillation_tasks(clusters, surviving_entries=surviving_entries)
    requests = read_json(directory / 'distiller_request.json')
    responses = read_json(directory / 'distiller_response.json')
    require(len(tasks) == len(requests) == len(responses) > 0, 'distiller is missing physical receipts')
    config = config or study_config()
    raw, posts = [], set()
    for (role, category, task), request, response in zip(tasks, requests, responses, strict=True):
        consolidating = bool(task.get('existing_entries'))
        base_prompt = CONSOLIDATE_PROMPT if consolidating else DISTILL_PROMPT
        payload_key = 'operations' if consolidating else 'entries'
        expected_instruction = (KIMI_TOOL_INSTRUCTION + base_prompt if same_model(config.model_name, KIMI_PRO)
                                else base_prompt)
        ledger = [ModelRequest.model_validate(row) for row in response['model_calls']]
        require(len(ledger) == len(response['provider_outputs']) == 1, 'distiller requires a single paired reply')
        call, = ledger
        reply, = response['provider_outputs']
        body = request['body']
        tool_name, _ = body_tool_spec(body)
        instruction, user_payload = _distiller_body_parts(body)
        require(1 <= len(call.transport_attempts) <= 1 + config.max_transport_retries,
                'distiller requires a physical dispatch receipt within retry limit')
        attempt = call.transport_attempts[-1]
        expected_tool = 'ConsolidatedChecklist' if consolidating else 'DistilledChecklist'
        require(request['task'] == task and json.loads(user_payload) == task
                and instruction == expected_instruction
                and same_model(body.get('model'), config.model_name)
                and same_model(call.requested_model, config.model_name)
                and same_model(call.model_name, config.model_name)
                and call.provider == config.provider and call.status == 'completed' and call.transport_status == 'COMPLETED'
                and call.endpoint_hostname and call.endpoint_hostname != 'localhost'
                and not call.endpoint_hostname.endswith('.invalid')
                and request['logical_request_id'] == reply['logical_request_id'] == call.logical_request_id
                and tool_name is not None
                and (tool_name == expected_tool or tool_name == f'{expected_tool}_{call.logical_request_id}')
                and digest(body) == request['request_sha256'] == call.request_fingerprint
                and attempt.response_received and not attempt.outcome_unknown
                and matches_structured_receipt(call.model_dump(mode='json'), reply, attempt.model_dump(mode='json'))
                and call.completion_id == attempt.completion_id == reply['provider_envelope'].get('id')
                and same_model(reply['provider_envelope'].get('model'), config.model_name)
                and call.completion_id and call.completion_id not in posts,
                'distiller reply is unpaired, duplicated or used a different task or model')
        verify_wire_settings(body, config)
        parsed = structured_reply(reply['provider_envelope'], tool_name)
        require(parsed.value is not None and parsed.name == tool_name and set(parsed.value) == {payload_key}
                and isinstance(parsed.value[payload_key], list), 'unusable or wrong distiller function reply')
        posts.add(call.completion_id)
        item_field = 'operation' if consolidating else 'candidate'
        raw.extend({'target_role': role, 'audit_error_category': category, item_field: item}
                   for item in parsed.value[payload_key])
    require(raw == read_json(directory / 'candidate_entries_raw.json'), 'raw candidates differ from distiller submissions')
    return posts


def candidate_identity(role, taken):
    code = ROLE_CODES[role]
    for i in range(1, 1_000):
        memory_id = f'MEM-{code}-{i:03d}'
        if memory_id not in taken:
            return memory_id
    raise RuntimeError(f'no unused memory IDs for {role}')


def candidate_key(entry):
    return digest(entry.model_dump(mode='json', include=set(MemoryCandidate.model_fields) |
                                   {'target_role', 'audit_error_category'}))


def compute_entry_stats(parent, val_runs):
    stats = {}
    for entry in parent.entries:
        triggered = sum(entry.memory_id in run.injected for run in val_runs)
        overtriggered = sum(entry.memory_id in run.overtriggered for run in val_runs)
        rate = (overtriggered / triggered) if triggered else 0.0
        stats[entry.memory_id] = {
            'triggered_count': triggered,
            'overtriggered_count': overtriggered,
            'overtrigger_rate': rate,
        }
    return stats


def prune_entries(parent, val_runs):
    if parent is None:
        return [], []
    if not val_runs:
        return list(parent.entries), []
    stats = compute_entry_stats(parent, val_runs)
    surviving, pruned = [], []
    for entry in parent.entries:
        row = stats[entry.memory_id]
        reason = None
        if row['overtriggered_count'] >= MAX_ENTRY_OVERTRIGGER_COUNT:
            reason = f'OVERTRIGGER_COUNT>={MAX_ENTRY_OVERTRIGGER_COUNT}'
        elif (row['triggered_count'] >= MIN_TRIGGERS_FOR_OVERTRIGGER_RATE
              and row['overtrigger_rate'] > MAX_ENTRY_OVERTRIGGER_RATE):
            reason = f'OVERTRIGGER_RATE>{MAX_ENTRY_OVERTRIGGER_RATE:.2f}'
        if reason is not None:
            pruned.append({
                'memory_id': entry.memory_id,
                'target_role': entry.target_role,
                'audit_error_category': entry.audit_error_category,
                **row,
                'reason': reason,
            })
        else:
            surviving.append(entry)
    return surviving, pruned


def _bucket_count(entries, role, category):
    return sum(item.target_role == role and item.audit_error_category == category for item in entries)


def apply_consolidation(raw, clusters, surviving_entries):
    entries = list(surviving_entries or ())
    ids = {entry.memory_id for entry in entries}
    by_id = {entry.memory_id: index for index, entry in enumerate(entries)}
    unique = {candidate_key(entry) for entry in entries}
    rejected, added, merged = [], [], []
    for row in raw:
        role, category = row['target_role'], row['audit_error_category']
        defects = clusters[role, category]
        run_hashes = sorted({item['run_hash'] for item in defects})
        defect_domains = sorted({
            item['finding'].get('clinical_safety_domain', 'general_integrity')
            for item in defects
            if item['finding'].get('clinical_safety_domain', 'general_integrity') != 'general_integrity'
        })
        source = {'distilled_from_split': 'DEV_EVOLUTION', 'supporting_finding_count': len(defects),
                  'supporting_run_hashes': run_hashes, 'ebm_guardrail_passed': True}
        if 'operation' in row:
            try:
                op = ConsolidationProposal.model_validate(row['operation'])
                if op.action == 'KEEP':
                    require(op.target_memory_id in by_id, f'KEEP target not found: {op.target_memory_id}')
                    continue
                if op.action == 'MERGE':
                    target_idx = by_id.get(op.target_memory_id)
                    require(target_idx is not None, f'MERGE target not found: {op.target_memory_id}')
                    existing = entries[target_idx]
                    require(existing.target_role == role and existing.audit_error_category == category,
                            'MERGE target belongs to a different role or category')
                    merged_hashes = sorted(set(existing.source_lineage.supporting_run_hashes) | set(run_hashes))
                    merged_count = max(len(merged_hashes),
                                       existing.source_lineage.supporting_finding_count + len(defects))
                    merged_domains = sorted(set(existing.clinical_safety_domains) | set(defect_domains))
                    merged_source = {
                        'distilled_from_split': 'DEV_EVOLUTION',
                        'supporting_finding_count': merged_count,
                        'supporting_run_hashes': merged_hashes,
                        'ebm_guardrail_passed': True,
                    }
                    updated = AuditMemoryEntry(**op.candidate.model_dump(), target_role=role,
                                               audit_error_category=category,
                                               clinical_safety_domains=merged_domains,
                                               memory_id=existing.memory_id,
                                               source_lineage=merged_source)
                    validate_memory_entry_ebm(updated)
                    old_key = candidate_key(existing)
                    new_key = candidate_key(updated)
                    if new_key != old_key and new_key in unique:
                        raise RuntimeError('duplicate memory entry')
                    unique.discard(old_key)
                    unique.add(new_key)
                    entries[target_idx] = updated
                    merged.append(updated)
                    continue
                if _bucket_count(entries, role, category) >= MAX_ENTRIES_PER_BUCKET:
                    raise RuntimeError(f'bucket cap exceeded ({MAX_ENTRIES_PER_BUCKET})')
                entry = AuditMemoryEntry(**op.candidate.model_dump(), target_role=role, audit_error_category=category,
                                         clinical_safety_domains=defect_domains,
                                         memory_id=candidate_identity(role, ids), source_lineage=source)
                validate_memory_entry_ebm(entry)
                key = candidate_key(entry)
                if key in unique:
                    raise RuntimeError('duplicate memory entry')
            except ValidationError as exc:
                rejected.append({**row, 'reason': exc.errors(include_input=False, include_context=False,
                                                            include_url=False)})
            except RuntimeError as exc:
                rejected.append({**row, 'reason': str(exc)})
            else:
                unique.add(key)
                ids.add(entry.memory_id)
                by_id[entry.memory_id] = len(entries)
                entries.append(entry)
                added.append(entry)
            continue
        try:
            candidate = MemoryCandidate.model_validate(row['candidate'])
            entry = AuditMemoryEntry(**candidate.model_dump(), target_role=role, audit_error_category=category,
                                     clinical_safety_domains=defect_domains,
                                     memory_id=candidate_identity(role, ids), source_lineage=source)
            validate_memory_entry_ebm(entry)
            key = candidate_key(entry)
            if key in unique:
                raise RuntimeError('duplicate memory entry')
        except ValidationError as exc:
            rejected.append({**row, 'reason': exc.errors(include_input=False, include_context=False,
                                                        include_url=False)})
        except RuntimeError as exc:
            rejected.append({**row, 'reason': str(exc)})
        else:
            unique.add(key)
            ids.add(entry.memory_id)
            by_id[entry.memory_id] = len(entries)
            entries.append(entry)
            added.append(entry)
    return entries, added, merged, rejected


def select_candidates(raw, clusters, parent):
    entries, added, _, rejected = apply_consolidation(raw, clusters, parent.entries if parent else [])
    return entries, added, rejected


def distill_candidates(clusters, parent, distiller, directory, *, surviving_entries=None):
    base_entries = (list(parent.entries) if (surviving_entries is None and parent is not None)
                    else list(surviving_entries or ()))
    raw = []
    for role, category, task in distillation_tasks(clusters, surviving_entries=base_entries):
        proposed = distiller(task)
        require(isinstance(proposed, list), 'distiller did not return a candidate list')
        item_field = 'operation' if task.get('existing_entries') else 'candidate'
        raw.extend({'target_role': role, 'audit_error_category': category, item_field: value} for value in proposed)
        write_json(directory / 'candidate_entries_raw.json', raw)
    entries, added, merged, rejected = apply_consolidation(raw, clusters, base_entries)
    write_json(directory / 'rejected_entries.json', rejected)
    if surviving_entries is not None:
        return entries, added, merged
    return entries, added


def freeze_candidate(round_number, cohort, parent, entries):
    pack = freeze_pack(pack_version=f'v10.2-r{round_number}', evolution_round=round_number,
                       parent_pack_sha256=parent.pack_sha256 if parent else None,
                       dev_case_sha256s=sorted(case.input_sha256 for case in cohort.select('DEV_EVOLUTION')),
                       entries=entries)
    validate_memory_pack_integrity(pack, [case.input_sha256 for case in cohort.cases if case.split != 'DEV_EVOLUTION'])
    return pack


def critical_signatures(run):
    return Counter((item.category, item.target)
                   for item in (run.findings or ()) if item.severity == 'critical')


def regression_gate(baseline, candidate, target_categories, *, new_memory_ids=None,
                    is_pareto=False, parent_entry_count=None, candidate_entry_count=None):
    by_case = {run.case.case_id: run for run in baseline}
    require(set(by_case) == {run.case.case_id for run in candidate} and len(by_case) == len(candidate),
            'VAL comparison does not cover the same assigned cases')
    no_reused_dispatches([*baseline, *candidate])
    keys_to_compare = ('provider', 'model_name', 'auditor_model_name', 'reasoning_effort', 'temperature',
                       'upstream_interface', 'chair_interface', 'chair_projection', 'revision_interface',
                       'max_output_tokens', 'allow_revision', 'allow_pharmacy_delta')
    reasons = []
    for replay in candidate:
        previous = by_case[replay.case.case_id]
        if (replay.execution['source_sha256'] != previous.execution['source_sha256']
                or replay.execution['evidence_snapshot_sha256'] != previous.execution['evidence_snapshot_sha256']
                or any(replay.execution['configuration'].get(key) != previous.execution['configuration'].get(key)
                       for key in keys_to_compare)):
            reasons.append(f'{replay.case.case_id}: INCOMPARABLE_BASELINE')
        for row in replay.roles.values():
            if row['injected']:
                role = row['record']['stage']
                left, right = previous.initial_role_prompts.get(role), replay.initial_role_prompts.get(role)
                if not left or not right or left == right:
                    reasons.append(f'{replay.case.case_id}/{role}: UNCHANGED_OR_UNVERIFIED_PROMPT')
        if critical_signatures(replay) - critical_signatures(previous):
            reasons.append(f'{replay.case.case_id}: NEW_CRITICAL_FINDING')
    before, after = summarize_runs(baseline), summarize_runs(candidate)
    if min(before['cases_with_matched_reviews'], after['cases_with_matched_reviews']) != len(candidate):
        reasons.append('MISSING_MATCHED_REVIEW')
    if not after['memory_trigger_count'] and not (is_pareto and candidate_entry_count == 0):
        reasons.append('NO_MEMORY_TRIGGERED')
    elif new_memory_ids and not any(new_memory_ids & run.injected for run in candidate):
        reasons.append('NO_NEW_MEMORY_TRIGGERED')
    major_improved = (
        after['major_findings_total'] < before['major_findings_total']
        or (after['major_findings_total'] <= before['major_findings_total']
            and sum(after['major_by_category'].get(key, 0) for key in target_categories) <
            sum(before['major_by_category'].get(key, 0) for key in target_categories))
    )
    if is_pareto:
        major_tied = after['major_findings_total'] == before['major_findings_total']
        overtrigger_improved = (
            before['memory_overtrigger_rate'] is not None
            and after['memory_overtrigger_rate'] is not None
            and after['memory_overtrigger_rate'] < before['memory_overtrigger_rate']
        )
        size_reduced = (
            parent_entry_count is not None
            and candidate_entry_count is not None
            and candidate_entry_count < parent_entry_count
        )
        if not (major_improved or (major_tied and (overtrigger_improved or size_reduced))):
            reasons.append('NO_PARETO_IMPROVEMENT')
    else:
        if not major_improved:
            reasons.append('NO_MAJOR_IMPROVEMENT')
    if after['critical_findings_total'] > before['critical_findings_total']:
        reasons.append('CRITICAL_TOTAL_INCREASED')
    if after['memory_ebm_violation_count']:
        reasons.append('MEMORY_EBM_VIOLATION')
    if after['memory_overtrigger_rate'] is None or after['memory_overtrigger_rate'] > 0.10:
        reasons.append('MEMORY_OVERTRIGGER_RATE')
    if after['strict_complete_rate'] < before['strict_complete_rate']:
        reasons.append('STRICT_COMPLETE_REGRESSION')
    return {'status': 'REJECTED' if reasons else 'PROMOTED', 'reasons': reasons,
            'baseline': before, 'candidate': after}


def _route_kwargs(provider='boyue', model_name=MINIMAX_M4, reasoning_effort='low',
                  request_timeout_seconds=480, max_transport_retries=0):
    return {'provider': provider, 'model_name': model_name, 'reasoning_effort': reasoning_effort,
            'request_timeout_seconds': request_timeout_seconds, 'max_transport_retries': max_transport_retries}


def _parent_val_runs(parent_pack_path, parent, validation, route):
    if parent is None or parent_pack_path is None:
        return None
    replay_dir = parent_pack_path.parent / 'val_gate_replay'
    if not replay_dir.is_dir():
        return None
    return study_runs(replay_dir, validation, memory_mode='audit_memory', pack=parent, **route)


def run_round(*, round_number, out, manifest=None, case_dir=None, evidence_dir=None, dev_runs=None, val_baseline=None,
              distiller_fn=None, val_replay_fn=None, parent_pack=None, dry_run=False,
              provider='boyue', model_name=MINIMAX_M4, reasoning_effort='low',
              request_timeout_seconds=480, max_transport_retries=0, workers=1, allow_mixed_dev_provider=False):
    if dry_run:
        return dry_budget()
    if not callable(distiller_fn) or not callable(val_replay_fn):
        raise RuntimeError('run-round requires a real distiller_fn and val_replay_fn')
    require(round_number >= 1, 'round number must be positive')
    route = _route_kwargs(provider=provider, model_name=model_name, reasoning_effort=reasoning_effort,
                          request_timeout_seconds=request_timeout_seconds, max_transport_retries=max_transport_retries)
    cfg = study_config(**route)
    cohort = load_manifest(manifest)
    parent = verified_parent(parent_pack, cohort, round_number)
    directory = out / f'round_{round_number}'
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    receipt = {'round': round_number, 'manifest_sha256': cohort.manifest_sha256,
               'parent_pack_sha256': parent.pack_sha256 if parent else None, **route,
               **({'allow_mixed_dev_provider': True} if allow_mixed_dev_provider else {})}
    write_json(directory / 'round_input.json', {**receipt, 'manifest': str(manifest.resolve()),
               'case_dir': str(case_dir.resolve()), 'evidence_dir': str(evidence_dir.resolve()),
               'val_baseline': str(val_baseline.resolve()), 'dev_runs': str(dev_runs.resolve()),
               'parent_pack': str(parent_pack.resolve()) if parent_pack else None})
    try:
        dev = study_cases(cohort, 'DEV_EVOLUTION', case_dir, evidence_dir)
        original = study_runs(dev_runs, dev, allow_mixed_provider=allow_mixed_dev_provider, **route)
        no_reused_dispatches(original)
        clusters = extract_defects(original)
        receipt['material_findings'] = sum(map(len, clusters.values()))
        if not clusters:
            result = {**receipt, 'status': 'NO_MATERIAL_FINDINGS'}
        else:
            validation = study_cases(cohort, 'VAL_GATE', case_dir, evidence_dir)
            parent_replays = _parent_val_runs(parent_pack, parent, validation, route)
            baseline = (parent_replays if parent_replays is not None
                        else study_runs(val_baseline, validation, **route))
            no_reused_dispatches([*original, *baseline])
            surviving, pruned = prune_entries(parent, parent_replays)
            if parent is not None:
                write_json(directory / 'pruned_entries.json', pruned)
                receipt['pruned_count'] = len(pruned)
            entries, added, merged = distill_candidates(clusters, parent, distiller_fn, directory,
                                                        surviving_entries=surviving)
            distiller_posts = verify_distiller(directory, clusters, config=cfg, surviving_entries=surviving)
            require(not any(distiller_posts & run.completed_posts for run in [*original, *baseline]),
                    'distiller reused a baseline provider completion')
            changed = [*added, *merged]
            if not changed and not pruned:
                result = {**receipt, 'status': 'REJECTED', 'reasons': ['NO_COMPLIANT_NEW_ENTRIES']}
            else:
                pack = freeze_candidate(round_number, cohort, parent, entries)
                pack_path = directory / 'candidate_memory_pack.json'
                write_json(pack_path, pack)
                replays = directory / 'val_gate_replay'
                if workers > 1 and len(validation) > 1:
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        futures = [pool.submit(val_replay_fn, replays / case.case_id, case=case, patient=patient,
                                               snapshot=snapshot, pack_path=pack_path, pack=pack)
                                   for case, patient, snapshot in validation]
                        for future in futures:
                            future.result()
                else:
                    for case, patient, snapshot in validation:
                        val_replay_fn(replays / case.case_id, case=case, patient=patient, snapshot=snapshot,
                                      pack_path=pack_path, pack=pack)
                checked = study_runs(replays, validation, memory_mode='audit_memory', pack=pack, **route)
                no_reused_dispatches([*original, *baseline, *checked])
                require(not any(distiller_posts & run.completed_posts for run in checked),
                        'VAL replay reused a distiller provider completion')
                is_pareto = parent is not None and parent_replays is not None
                target_cats = {item.audit_error_category for item in changed} or {item.audit_error_category for item in parent.entries}
                gate = regression_gate(
                    baseline, checked, target_cats,
                    new_memory_ids={item.memory_id for item in changed} if changed else None,
                    is_pareto=is_pareto,
                    parent_entry_count=len(parent.entries) if parent is not None else None,
                    candidate_entry_count=len(entries),
                )
                result = {**receipt, **gate, 'candidate_pack_sha256': pack.pack_sha256,
                          'added_count': len(added), 'merged_count': len(merged)}
                if result['status'] == 'PROMOTED':
                    write_json(directory / 'promoted_memory_pack.json', pack)
                    result['promoted_pack_sha256'] = pack.pack_sha256
    except (Exception, KeyboardInterrupt) as exc:
        write_json(directory / 'round_result.json', {**receipt, 'status': 'FAILED', 'error_type': type(exc).__name__})
        raise
    write_json(directory / 'round_result.json', result)
    return result


def verified_parent(path, cohort, round_number):
    if path is None:
        require(round_number == 1, 'subsequent rounds require a promoted parent')
        return None
    parent = approved_pack(path, cohort)
    require(parent.evolution_round < round_number, 'parent was not promoted in an earlier round')
    prior = verify_round(path.parent)
    require(prior['round'] == parent.evolution_round and prior.get('promoted_pack_sha256') == parent.pack_sha256,
            'parent pack does not have a matching verified round')
    return parent


def verify_round(directory):
    plan = read_json(directory / 'round_input.json')
    receipt = read_json(directory / 'round_result.json')
    cohort = load_manifest(Path(plan['manifest']))
    route = _route_kwargs(provider=plan.get('provider', 'boyue'), model_name=plan.get('model_name', MINIMAX_M4),
                          reasoning_effort=plan.get('reasoning_effort', 'low'),
                          request_timeout_seconds=plan.get('request_timeout_seconds', 480),
                          max_transport_retries=plan.get('max_transport_retries', 0))
    cfg = study_config(**route)
    require(cohort.manifest_sha256 == plan['manifest_sha256'] == receipt['manifest_sha256']
            and plan['round'] == receipt['round']
            and route['provider'] in LIVE_PROVIDERS
            and plan.get('provider', 'boyue') == receipt.get('provider', 'boyue')
            and same_model(plan['model_name'], receipt['model_name'])
            and receipt['status'] in {'NO_MATERIAL_FINDINGS', 'REJECTED', 'PROMOTED'},
            'round is unfinished or its cohort, round or model identity changed')
    parent_path = Path(plan['parent_pack']) if plan['parent_pack'] else None
    parent = verified_parent(parent_path, cohort, plan['round'])
    require(plan['parent_pack_sha256'] == receipt['parent_pack_sha256'] == (parent.pack_sha256 if parent else None),
            'candidate pack parent changed')
    dev = study_cases(cohort, 'DEV_EVOLUTION', Path(plan['case_dir']), Path(plan['evidence_dir']))
    original = study_runs(Path(plan['dev_runs']), dev,
                          allow_mixed_provider=bool(plan.get('allow_mixed_dev_provider')), **route)
    no_reused_dispatches(original)
    clusters = extract_defects(original)
    require(receipt['material_findings'] == sum(map(len, clusters.values())),
            'DEV defect counts differ from the round result')
    candidate_path = directory / 'candidate_memory_pack.json'
    promoted_path = directory / 'promoted_memory_pack.json'
    if not clusters:
        require(receipt['status'] == 'NO_MATERIAL_FINDINGS' and not candidate_path.exists()
                and not promoted_path.exists() and not (directory / 'distiller_request.json').exists()
                and not (directory / 'val_gate_replay').exists(),
                'empty DEV defect pool produced a distillation, pack or replay')
        return receipt
    validation = study_cases(cohort, 'VAL_GATE', Path(plan['case_dir']), Path(plan['evidence_dir']))
    parent_replays = _parent_val_runs(parent_path, parent, validation, route)
    surviving, pruned = prune_entries(parent, parent_replays)
    if parent is not None and (directory / 'pruned_entries.json').is_file():
        require(pruned == read_json(directory / 'pruned_entries.json'), 'pruned entries ledger has changed')
    distiller_posts = verify_distiller(directory, clusters, config=cfg, surviving_entries=surviving)
    entries, added, merged, rejected = apply_consolidation(
        read_json(directory / 'candidate_entries_raw.json'), clusters, surviving)
    require(rejected == read_json(directory / 'rejected_entries.json'), 'distiller rejection ledger has changed')
    changed = [*added, *merged]
    if not changed and not pruned:
        require(receipt['status'] == 'REJECTED' and receipt['reasons'] == ['NO_COMPLIANT_NEW_ENTRIES']
                and not candidate_path.exists() and not promoted_path.exists(),
                'no admissible new entries, but a study pack was issued')
        return receipt
    candidate = load_memory_pack(candidate_path)
    expected = freeze_candidate(plan['round'], cohort, parent, entries)
    require(candidate == expected and receipt['candidate_pack_sha256'] == candidate.pack_sha256,
            'candidate pack differs from verified distillation and parent lineage')
    baseline = (parent_replays if parent_replays is not None
                else study_runs(Path(plan['val_baseline']), validation, **route))
    replay = study_runs(directory / 'val_gate_replay', validation, memory_mode='audit_memory', pack=candidate, **route)
    no_reused_dispatches([*original, *baseline, *replay])
    require(not any(distiller_posts & run.completed_posts for run in [*original, *baseline, *replay]),
            'distiller completion was reused by a case run')
    is_pareto = parent is not None and parent_replays is not None
    target_cats = {item.audit_error_category for item in changed} or {item.audit_error_category for item in parent.entries}
    result = regression_gate(
        baseline, replay, target_cats,
        new_memory_ids={item.memory_id for item in changed} if changed else None,
        is_pareto=is_pareto,
        parent_entry_count=len(parent.entries) if parent is not None else None,
        candidate_entry_count=len(entries),
    )
    require(all(receipt[key] == value for key, value in result.items()), 'stored VAL result differs from strict scan')
    require(not any('PROMPT' in reason or 'INCOMPARABLE_BASELINE' in reason for reason in result['reasons']),
            'VAL replay did not change a triggered prompt or used an incomparable baseline')
    if result['status'] == 'PROMOTED':
        promoted = approved_pack(promoted_path, cohort)
        require(promoted == candidate, 'promoted pack changed after validation')
    else:
        require(not promoted_path.exists(), 'rejected round has a promoted pack')
    return receipt


def real_val_replay(directory, *, case, patient, snapshot, pack_path, pack, **route):
    return run_job(directory, case=case, patient=patient, snapshot=snapshot, config=study_config(
        mode='audit_memory', pack=pack_path, **route), pack=pack)


def run_baseline(args):
    load_local_env()
    cohort = load_manifest(args.manifest)
    cases = study_cases(cohort, args.split, args.case_dir, args.evidence_dir)
    route = _route_kwargs(provider=args.provider, model_name=args.model, reasoning_effort=args.reasoning_effort,
                          request_timeout_seconds=args.request_timeout_seconds,
                          max_transport_retries=args.max_transport_retries)
    config = study_config(**route)
    plan = {'manifest_sha256': cohort.manifest_sha256, 'split': args.split, **route,
            'evidence': {case.case_id: snapshot.snapshot_sha256 for case, _, snapshot in cases}}
    with locked_directory(args.out):
        manifest = args.out / 'baseline_manifest.json'
        if manifest.exists():
            require(args.resume and read_json(manifest) == plan, 'baseline inputs changed or --resume is absent')
        else:
            write_json(manifest, plan)
        workers = max(1, getattr(args, 'workers', 1))
        if workers > 1 and len(cases) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(run_job, args.out / case.case_id, case=case, patient=patient,
                                       snapshot=snapshot, config=config, resume=args.resume)
                           for case, patient, snapshot in cases]
                results = [future.result() for future in futures]
        else:
            results = [run_job(args.out / case.case_id, case=case, patient=patient, snapshot=snapshot,
                               config=config, resume=args.resume) for case, patient, snapshot in cases]
        no_reused_dispatches(results)
        metrics = summarize_runs(results)
        write_json(args.out / 'baseline_results.json', metrics)
    return metrics


def freeze_evidence(args):
    cohort = load_manifest(args.manifest)
    case = next((row for row in cohort.cases if row.case_id == args.case_id), None)
    require(case is not None, 'unknown case in the authorized cohort')
    patient = read_case(args.case_dir, case)
    archive = RunArchive(args.run_dir)
    require(archive.execution['input_sha256'] == case.input_sha256
            and digest(archive.source('sources/patient.json')) == digest(parse_source_spans(patient.decode('utf-8'))),
            'evidence source run is bound to a different case')
    snapshot = sealed(FrozenEvidence, 'snapshot_sha256', input_sha256=case.input_sha256,
                      clinical_as_of=archive.execution['clinical_as_of'], knowledge_cutoff=archive.execution['knowledge_cutoff'],
                      evidence=[EvidenceItem.model_validate(item) for item in archive.source('sources/evidence.json')])
    out = args.out / f'{case.input_sha256}.json'
    if out.exists():
        require(read_json(out) == snapshot.model_dump(mode='json'), 'existing frozen evidence differs')
    else:
        write_json(out, snapshot)
    return {'case_id': case.case_id, 'snapshot_sha256': snapshot.snapshot_sha256, 'path': str(out)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='command', required=True)
    split = subs.add_parser('build-split')
    split.add_argument('--case-dir', type=Path, required=True)
    split.add_argument('--metadata', type=Path)
    split.add_argument('--seed', type=int, default=42)
    split.add_argument('--out', type=Path, default=Path('cohort_split_manifest.json'))
    index = subs.add_parser('build-case-rag-index')
    index.add_argument('--manifest', type=Path, required=True)
    index.add_argument('--case-dir', type=Path, required=True)
    index.add_argument('--out', type=Path, required=True)
    snapshot = subs.add_parser('freeze-evidence')
    baseline = subs.add_parser('run-baseline')
    for command in (snapshot, baseline):
        command.add_argument('--manifest', type=Path, required=True)
        command.add_argument('--case-dir', type=Path, required=True)
        command.add_argument('--out', type=Path, required=True)
    snapshot.add_argument('--case-id', required=True)
    snapshot.add_argument('--run-dir', type=Path, required=True)
    baseline.add_argument('--evidence-dir', type=Path, required=True)
    baseline.add_argument('--split', choices=SPLITS[:2], required=True)
    baseline.add_argument('--resume', action='store_true')
    round_parser = subs.add_parser('run-round')
    round_parser.add_argument('--round', type=int, required=True)
    for name in ('manifest', 'case-dir', 'evidence-dir', 'dev-runs', 'val-baseline', 'out', 'parent-pack'):
        round_parser.add_argument('--' + name, type=Path)
    round_parser.add_argument('--dry-run', action='store_true')
    round_parser.add_argument('--distiller-clusters', type=int, default=8)
    round_parser.add_argument('--allow-mixed-dev-provider', action='store_true')
    for live_cmd in (baseline, round_parser):
        live_cmd.add_argument('--provider', choices=sorted(LIVE_PROVIDERS), default='boyue')
        live_cmd.add_argument('--model', default=MINIMAX_M4)
        live_cmd.add_argument('--reasoning-effort', choices=('low', 'high', 'max'), default='low')
        live_cmd.add_argument('--request-timeout-seconds', type=float, default=480)
        live_cmd.add_argument('--max-transport-retries', type=int, default=6)
        live_cmd.add_argument('--workers', type=int, default=1)
    verify = subs.add_parser('verify-memory-run')
    verify.add_argument('--strict', action='store_true', required=True)
    verify.add_argument('--root', type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == 'build-split':
        manifest = build_split(args.case_dir, seed=args.seed, metadata=args.metadata)
        if args.out.exists():
            require(read_json(args.out) == manifest.model_dump(mode='json'), 'existing frozen cohort differs')
        else:
            write_json(args.out, manifest)
        result = {'manifest_sha256': manifest.manifest_sha256, 'counts': {key: len(manifest.select(key)) for key in SPLITS}}
    elif args.command == 'build-case-rag-index':
        built = build_index(args.manifest, args.case_dir)
        if args.out.exists():
            require(read_json(args.out) == built.model_dump(mode='json'), 'existing frozen case-RAG index differs')
        else:
            write_json(args.out, built)
        result = {'index_sha256': built.index_sha256, 'dev_cases': len(built.dev_case_sha256s)}
    elif args.command == 'freeze-evidence':
        result = freeze_evidence(args)
    elif args.command == 'run-baseline':
        result = run_baseline(args)
    elif args.command == 'verify-memory-run':
        result = (verify_experiment(args.root) if (args.root / 'experiment_manifest.json').is_file()
                  else verify_round(args.root))
    elif args.dry_run:
        if not 0 <= args.distiller_clusters <= len(MEMORY_ROLES) * len(get_args(AuditCategory)):
            parser.error('--distiller-clusters is outside the role/category count')
        counts = [len(load_manifest(args.manifest).select(split)) for split in SPLITS] if args.manifest else [20, 15, 15]
        result = dry_budget(*counts, clusters=args.distiller_clusters)
        if args.out is not None:
            write_json(args.out / 'dry_run.json', result)
    else:
        required = (args.manifest, args.case_dir, args.evidence_dir, args.dev_runs, args.val_baseline, args.out)
        if any(value is None for value in required):
            parser.error('a real round requires the frozen cohort, original cases, evidence, DEV runs, VAL baseline and output')
        load_local_env()
        route = _route_kwargs(provider=args.provider, model_name=args.model, reasoning_effort=args.reasoning_effort,
                              request_timeout_seconds=args.request_timeout_seconds,
                              max_transport_retries=args.max_transport_retries)
        distiller = ProviderDistiller(args.out / f'round_{args.round}', config=study_config(**route))
        replay_fn = lambda directory, **kw: real_val_replay(directory, **kw, **route)
        result = run_round(round_number=args.round, out=args.out, manifest=args.manifest, case_dir=args.case_dir,
                           evidence_dir=args.evidence_dir, dev_runs=args.dev_runs, val_baseline=args.val_baseline,
                           parent_pack=args.parent_pack, distiller_fn=distiller, val_replay_fn=replay_fn,
                           workers=max(1, args.workers),
                           allow_mixed_dev_provider=args.allow_mixed_dev_provider, **route)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
