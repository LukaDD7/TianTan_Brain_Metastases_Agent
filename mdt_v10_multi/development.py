"""Run one stage, continue from an archived prefix, or replay a saved first reply."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date

from mdt_v10.dates import latest_date
from mdt_v10.llm import OutputValidationError
from mdt_v10.models import EvidenceItem

from .budget import INITIAL_STAGES, INPUT_SEPARATOR, StageBoyue, _compact_schema
from .evidence import EvidenceAccess
from .interface import LocalReferences
from .models import (Foundation, Local, MDTDraft, PharmacyCheck, PharmacyDeltaOutput, Preparation, ReviewRecord,
                     RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun)
from .pharmacy import (PharmacyTarget, action_statuses, bind_delta_isolations, collect_targets, complete_checks,
                       delta_targets, supplement_reconciliation)
from .pipeline import PROMPTS, PREPARATION_UNAVAILABLE, Run, digest, stage_prompt
from .transport import decode_json, safe_id
from .validation import validate_refs


class RunArchive:
    def __init__(self, path):
        self.path = path.resolve()
        self.execution = self.read('execution.json')

    def read(self, name):
        return json.loads((self.path / name).read_bytes())

    def source(self, name):
        raw = self.read(name)
        expected = self.execution.get('source_snapshot', {}).get(name)
        if expected is not None and digest(raw) != expected:
            raise ValueError(f'archived {name} differs from its source snapshot')
        return raw

    def role(self, stage, schema):
        record_path = f'roles/{stage}/record.json'
        if not (self.path / record_path).is_file():
            return None, None
        record = self.read(record_path)
        if record['stage'] != stage or record not in self.execution['stages']:
            raise ValueError(f'archived {stage} record differs from its execution ledger')
        output = None
        if record['output_sha256'] is not None:
            raw = self.read(f'roles/{stage}/output.json')
            if digest(raw) != record['output_sha256']:
                raise ValueError(f'archived {stage} output differs from its recorded hash')
            output = schema.model_validate(raw)
        return output, RoleExecutionRecord.model_validate(record)

    def first_reply(self, stage):
        calls = [c for c in self.execution['model_calls'] if c['stage'] == stage and c['attempt'] == 1]
        if len(calls) != 1:
            raise ValueError(f'expected one initial call for {stage} in the archive')
        call = calls[0]
        physical = call.get('transport_attempts', [])
        if (call.get('transport_status') != 'COMPLETED' or not physical
                or physical[-1]['status'] != 'COMPLETED' or not physical[-1]['response_received']
                or physical[-1]['outcome_unknown'] or physical[-1]['completion_id'] != call['completion_id']):
            raise ValueError('archived first reply lacks a matching completed transport receipt')
        request = self.read(f'roles/{stage}/request_1.json')
        if (hashlib.sha256(request['prompt'].encode()).hexdigest() != call['prompt_sha256']
                or hashlib.sha256(json.dumps(request['schema'], sort_keys=True).encode()).hexdigest() != call['schema_sha256']):
            raise ValueError('archived prompt or schema does not match the first call')
        requests = self.read(f'roles/{stage}/provider_requests.json')
        replies = self.read(f'roles/{stage}/provider_outputs.json')
        sent = next((row for row in requests if row['logical_request_id'] == call['logical_request_id']), None)
        reply = next((row for row in replies if row.get('logical_request_id') == call['logical_request_id']), None)
        if (not sent or digest(sent['body']) != sent['request_sha256']
                or sent['request_sha256'] != call['request_fingerprint'] or not reply or reply['stage'] != stage):
            raise ValueError('archived first reply is unavailable or unpaired')
        instruction, _, context = request['prompt'].partition(INPUT_SEPARATOR)
        body = sent['body']
        if (body['messages'] != [{'role': 'system', 'content': instruction}, {'role': 'user', 'content': context}]
                or body['tools'][0]['function']['parameters'] != request['schema']
                or reply['expected_function'] != body['tool_choice']['function']['name']):
            raise ValueError('archived first request differs from the dispatched body')
        envelope = reply['provider_envelope']
        expected = call.get('provider_envelope_sha256')
        if (expected is not None and digest(envelope) != expected
                or safe_id(envelope.get('id')) != call['completion_id']
                or reply['response']['id'] != call['completion_id']):
            raise ValueError('archived Provider envelope differs from the first-call record')
        choices = envelope.get('choices')
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get('message')
        calls = message.get('tool_calls') if isinstance(message, dict) else None
        tool = calls[0] if isinstance(calls, list) and len(calls) == 1 and isinstance(calls[0], dict) else {}
        function = tool.get('function')
        arguments, name = (function.get('arguments'), safe_id(function.get('name'))) if isinstance(function, dict) else (None, None)
        if reply['wire_arguments'] != arguments or reply['returned_function'] != name:
            raise ValueError('archived tool projection differs from the Provider envelope')
        if reply['finish_reason'] != call['finish_reason'] or choice.get('finish_reason') != reply['finish_reason']:
            raise ValueError('archived finish reason differs from the first-call record')
        if reply['finish_reason'] in {'stop', 'tool_calls'} and (len(choices or ()) != 1 or message.get('function_call') is not None):
            raise ValueError('archived first reply contains ambiguous function calls')
        return request, reply

    def copy_role(self, run, stage, output, record):
        if output is not None:
            run.write(f'roles/{stage}/output.json', output)
        reused = record.model_copy(update={'call_indices': []})
        run.stages.append(reused)
        run.write(f'roles/{stage}/record.json', reused)
        return reused

    def restore(self, run, stage, *, replay):
        if (run.input_sha256 != self.execution['input_sha256']
                or run.clinical_as_of != self.execution['clinical_as_of']
                or run.knowledge_cutoff != self.execution['knowledge_cutoff']
                or [row.model_dump(mode='json') for row in run.spans] != self.source('sources/patient.json')):
            raise ValueError('case or time boundaries differ from the archived execution')
        ordered = (*INITIAL_STAGES, 'revise')
        prefix = ordered[:ordered.index(stage)]
        roles = {'shared'} if prefix else set()
        for group in (Foundation, Local):
            if set(group).intersection((*prefix, stage)):
                roles.update(group)
        if 'oncology_pharmacy' in prefix or (replay and stage == 'oncology_pharmacy'):
            roles.add('oncology_pharmacy')
        access_path = 'sources/retrieval.json'
        snapshot = self.execution.get('source_snapshot', {})
        if access_path in snapshot or (self.path / access_path).is_file():
            access = self.source(access_path)
        else:
            access = []
        if 'sources/evidence.json' in snapshot:
            evidence = self.source('sources/evidence.json')
        else:
            evidence = None
        if not replay:
            # A role can start its model request only after its retrieval has finished.
            finished = {row['stage'] for key in ('stages', 'model_calls') for row in self.execution[key]}
            if finished.intersection(SPECIALTY_MODELS):
                finished.add('shared')
            roles.intersection_update(finished)
        run.retrieval.records = [EvidenceAccess.model_validate({**row, 'tool_indices': []})
                                 for row in access if row['role'] in roles]
        visible_ids = {ref for row in run.retrieval.records for ref in row.e_refs}
        if visible_ids:
            if evidence is None:
                evidence = self.source('sources/evidence.json')
            items = [EvidenceItem.model_validate(row) for row in evidence if row['id'] in visible_ids]
            if {row.id for row in items} != visible_ids:
                raise ValueError('archived evidence receipt is missing a source')
            cutoff = run.retrieval.knowledge_cutoff
            if cutoff and any((latest_date(item.publication_date) or date.max) > cutoff for item in items):
                raise ValueError('archived evidence has an unknown date or exceeds the knowledge cutoff')
            run.retrieval.registry.restore(items)
            run.write('sources/evidence.json', items)
        run.write(access_path, run.retrieval.records)
        prepared = Preparation(limitations=[PREPARATION_UNAVAILABLE])
        for name in prefix:
            if name == 'prepare':
                value, record = self.role(name, Preparation)
                if value is not None:
                    prepared = value
            elif name in SPECIALTY_MODELS:
                value, record = self.role(name, SPECIALTY_MODELS[name])
            else:
                continue  # Reviews are never imported as newly certified results.
            if record is None:
                continue
            if value is not None:
                validate_refs(value, set(record.p_refs), set(record.e_refs) & visible_ids)
                if name in SPECIALTY_MODELS and value.role != name:
                    raise ValueError('archived specialist role does not match the record')
            reused = self.copy_role(run, name, value, record)
            if name in SPECIALTY_MODELS:
                run.specialists.append(SpecialistRun(record=reused, opinion=value))
        run.origin = {'run_id': self.execution['run_id'], 'path': str(self.path),
                      'source_sha256': self.execution['source_sha256'],
                      'reused_outputs': {r.stage: r.output_sha256 for r in run.stages}}
        if 'oncology_pharmacy' in prefix:
            upstream = [r for r in run.specialists if r.record.role != 'oncology_pharmacy']
            targets = collect_targets(prepared, upstream)
            pharmacy = next((r.opinion for r in run.specialists if r.record.role == 'oncology_pharmacy'), None)
            if pharmacy and pharmacy.execution_status == 'completed':
                evidence = {item.id: item for item in run.retrieval.registry.items}
                targets, _ = supplement_reconciliation(prepared, upstream, pharmacy.specialty_details, targets, evidence)
                path = 'roles/oncology_pharmacy/reconciliation.json'
                archived = self.read(path) if (self.path / path).is_file() else {}
                prior_targets = {row['id']: PharmacyTarget.model_validate(row) for row in archived.get('targets', ())}
                if replay and archived:
                    targets = list(prior_targets.values())
                    run.reconciliation_checks = [PharmacyCheck.model_validate(row) for row in archived['checks']
                                                 if row['target'] in prior_targets]
                else:
                    unchanged = {target.id for target in targets if target == prior_targets.get(target.id)}
                    checked = [check for check in pharmacy.specialty_details.checks if check.target in unchanged]
                    run.reconciliation_checks = complete_checks(checked, targets, evidence)
                if archived:
                    run.write(path, archived)
            run.pharmacy_targets = targets
        return prepared, {row.role for row in run.retrieval.records}

    def initial_draft(self, run):
        chair, record = self.role('orchestrator', MDTDraft)
        if chair is None:
            raise ValueError('the archive has no accepted Chair draft')
        self.copy_role(run, 'orchestrator', chair, record)
        run.origin['reused_outputs']['orchestrator'] = record.output_sha256
        draft = MDTDraft.model_validate(self.read('drafts/initial.json'))
        archived_hash = digest(draft)
        initial_hash = self.execution.get('initial_draft_sha256')
        if initial_hash is not None and initial_hash != archived_hash:
            raise ValueError('archived initial draft differs from its execution ledger')
        delta, delta_record = self.role('pharmacy_delta', PharmacyDeltaOutput)
        matched_delta = delta is not None and delta_record.draft_sha256 == record.output_sha256
        runtime_fields = {'actions': {'__all__': {'pharmacy_match', 'pharmacy_review_status'}}}
        if draft.model_dump(exclude=runtime_fields) != chair.model_dump(exclude=runtime_fields):
            raise ValueError('archived initial draft differs from its Chair output')
        if archived_hash != digest(chair) and initial_hash is None and self.execution.get('selected_draft_sha256') != archived_hash:
            self.initial_review(draft)
        if matched_delta:
            self.restore_delta(run, chair, delta, delta_record)
        run.initial_draft_sha256 = archived_hash
        run.write('drafts/initial.json', draft)
        return draft

    def restore_delta(self, run, chair, delta, record):
        targets = delta_targets(chair.actions, run.pharmacy_targets, owner='chair_delta')
        refs = LocalReferences(run.specialists, [*run.pharmacy_targets, *targets], chair)
        request_path = 'roles/pharmacy_delta/request_1.json'
        if record.call_indices:
            request, _ = self.first_reply('pharmacy_delta')
        elif (self.path / request_path).is_file():
            request = self.read(request_path)
            if hashlib.sha256(request['prompt'].encode()).hexdigest() != record.input_sha256:
                raise ValueError('reused Pharmacy Delta request differs from its stage record')
        else:
            return  # Older continuations retained the output without the scope proof.
        archived = json.loads(request['prompt'].partition(INPUT_SEPARATOR)[2])['pharmacy_targets']
        binding_path = 'roles/pharmacy_delta/references.json'
        binding = self.read(binding_path)
        if (binding['run_id'] != self.execution['run_id'] or binding['stage'] != record.stage
                or binding['draft_sha256'] != record.draft_sha256):
            raise ValueError('archived Pharmacy Delta targets disagree with the execution binding')

        def scopes(rows, labels):
            return {labels[row['id']]: {k: v for k, v in row.items() if k not in ('id', 'action_ref')}
                    for row in rows}

        if scopes(archived, binding['targets']) != scopes(refs.pharmacy_view(targets), refs.by_id):
            return  # The live continuation can request new checks on the changed scope.
        if not {check.target for check in delta.checks} <= {target.id for target in targets}:
            raise ValueError('archived Pharmacy Delta checks do not match their original targets')
        run.delta_attempted = True
        run.delta_targets, run.delta_checks = targets, delta.checks
        run.delta_isolations = bind_delta_isolations(record.isolated_items, targets, binding['targets'])
        self.copy_role(run, 'pharmacy_delta', delta, record)
        run.write(request_path, request)
        run.write(binding_path, {**binding, 'run_id': run.run_dir.name})
        run.origin['reused_outputs']['pharmacy_delta'] = record.output_sha256

    def initial_review(self, draft):
        review = ReviewRecord.model_validate(self.read('drafts/initial_review.json'))
        record = review.execution
        calls = self.execution['model_calls']
        if (review.run_id != self.execution['run_id'] or review.draft_sha256 != digest(draft)
                or record.draft_sha256 != review.draft_sha256 or record.stage != 'evidence_auditor'
                or record.execution_status != 'completed' or review.findings is None
                or digest(review) != self.execution['review_sha256'].get('evidence_auditor')
                or not any(1 <= i <= len(calls) and calls[i - 1]['stage'] == record.stage
                           and calls[i - 1]['draft_sha256'] == review.draft_sha256
                           and calls[i - 1]['status'] == 'completed' for i in record.call_indices)):
            raise ValueError('archived initial audit is not paired with the draft and execution')
        return review


class ReplayRun(Run):
    def generate(self, stage, role, schema, prompt_file, payload, *, check=None, refs=None):
        request, reply = self.archive.first_reply(stage)
        self.active_stage = stage
        refs = refs if refs is not None else LocalReferences()
        archived_context = json.loads(request['prompt'].partition(INPUT_SEPARATOR)[2])
        if stage == 'revise' and 'revision_focus' not in archived_context:
            payload = {key: value for key, value in payload.items() if key != 'revision_focus'}
        prompt = stage_prompt((PROMPTS / prompt_file).read_text(encoding='utf-8'), payload, stage, refs=refs,
                              focused=self.config.upstream_interface == 'focused')
        replay_context = json.loads(prompt.partition(INPUT_SEPARATOR)[2])
        if stage == 'revise':
            for context in (replay_context, archived_context):
                for focus in context.get('revision_focus', ()):
                    focus['related_items'].sort(key=lambda row: row.get('target_id', row.get('source_id', '')))
        if replay_context != archived_context:
            raise ValueError('current stage context differs from the original reply context')
        recovery = self.candidate_recovery(stage, schema, refs, payload, check)
        wire = recovery.contract.schema.model_json_schema()
        _compact_schema(wire)
        self.write(f'roles/{stage}/request_1.json', {'prompt': prompt, 'schema': wire})
        self.write(f'roles/{stage}/provider_outputs.json', [reply])
        output = None
        detail = None
        try:
            if (reply['finish_reason'] not in {'stop', 'tool_calls'} or reply.get('unexpected_tool_call')
                    or reply['returned_function'] != reply['expected_function']):
                raise OutputValidationError('archived first reply did not complete the expected tool call')
            raw = reply['wire_arguments']
            output = recovery.submit(decode_json(raw) if isinstance(raw, str) else raw, last=True)
        except (OutputValidationError, ValueError) as exc:
            detail = str(exc)
        record = RoleExecutionRecord(role=role, stage=stage, elapsed_seconds=0,
                    execution_status=getattr(output, 'execution_status', 'completed') if output is not None else 'failed',
                    detail=detail, input_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                    output_sha256=digest(output) if output is not None else None, draft_sha256=payload.get('draft_sha256'),
                    p_refs=[row['id'] for row in payload['patient_spans']], e_refs=[row['id'] for row in payload['evidence']],
                    candidate_integrity=('partial' if recovery.isolated else 'full') if output is not None else None,
                    isolated_items=recovery.isolated if output is not None else [])
        self.write(f'roles/{stage}/recovery.json', {'execution_kind': 'offline_replay', 'source_run': self.origin,
                    'original_reply_sha256': digest(reply), 'wire_schema_matches': wire == request['schema'],
                    'validation_attempts': recovery.attempts, 'rejection_reason': detail})
        if output is not None:
            self.last_submission = recovery.accepted_input
            self.write(f'roles/{stage}/output.json', output)
        self.stages.append(record)
        self.write(f'roles/{stage}/record.json', record)
        return output, record


def run_target(input_bytes, config, *, out, stage, archive=None, continuation=False, replay=False,
               clinical_as_of=None, knowledge_cutoff=None):
    if archive:
        if clinical_as_of is None:
            clinical_as_of = archive.execution['clinical_as_of']
        if knowledge_cutoff is None:
            knowledge_cutoff = archive.execution['knowledge_cutoff']
    run_type = ReplayRun if replay else Run
    provider = None if replay else StageBoyue(config)
    run = run_type(config, out, provider, input_bytes=input_bytes,
                   clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff)
    run.execution_kind = 'offline_replay' if replay else 'continued' if continuation else 'component_live'
    run.active_stage = stage
    try:
        prepared, restored = archive.restore(run, stage, replay=replay) if archive else (None, set())
        initial = archive.initial_draft(run) if stage in {'evidence_auditor', 'revise'} else None
        prior = archive.initial_review(initial) if stage == 'revise' else None
        if stage == 'evidence_auditor' and not replay:
            targets, checks = run.pharmacy_coverage()
            initial = initial.model_copy(update={'actions': action_statuses(initial.actions, targets, checks)})
        catalog = None
        if replay:
            run.archive = archive
            if stage == 'prepare':
                request, _ = archive.first_reply(stage)
                catalog = json.loads(request['prompt'].partition(INPUT_SEPARATOR)[2])['available_guidelines']
            elif stage == 'revise':
                bindings = archive.read('roles/revise/references.json')
                label = next((label for label, path in bindings['targets'].items() if path == 'report'), '')
                if (bindings['run_id'] != archive.execution['run_id'] or bindings['stage'] != stage
                        or bindings['draft_sha256'] != digest(initial) or not re.fullmatch(r'T[0-9a-f]{10}\.report', label)):
                    raise ValueError('archived revision references differ from the original draft binding')
                run.revision_reference_prefix = label.removesuffix('report')
            restored.update({'shared', *SPECIALTY_MODELS})  # All evidence in a replay comes from the archive.
        sequence = INITIAL_STAGES[INITIAL_STAGES.index(stage):] if continuation else (stage,)
        result = run.execute(requested=sequence, prepared=prepared, initial=initial, component=not continuation,
                             archived_retrieval=restored, prepare_catalog=catalog, prior_review=prior)
        return run.run_dir, result
    except KeyboardInterrupt:
        run.abort('cancelled', 'operator cancelled')
        raise
    except Exception as exc:
        run.abort('failed', f'{type(exc).__name__}: {exc}')
        raise
