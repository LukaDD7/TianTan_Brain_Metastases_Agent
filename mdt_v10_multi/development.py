"""Run one stage, continue from an archived prefix, or replay a saved submission."""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from datetime import date
from pathlib import Path

from mdt_v10.dates import latest_date
from mdt_v10.llm import OutputValidationError
from mdt_v10.models import EvidenceItem

from .chair_schema import ChairSynthesis, upgrade_chair_dependencies, uses_archived_chair_dependencies
from .budget import (INITIAL_STAGES, INPUT_SEPARATOR, KIMI_TOOL_INSTRUCTION, MINIMAX_M4, StageBoyue,
                     _compact_schema, tool_choice_matches)
from .evidence import EvidenceAccess
from .interface import LocalReferences, has_episode_response_ids
from .memory.cohort import FrozenEvidence
from .models import (Foundation, Local, MDTDraft, PharmacyCheck, PharmacyDeltaOutput, Preparation, ReviewRecord,
                     ReviewFollowup, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun)
from .pharmacy import (PharmacyTarget, action_statuses, bind_delta_isolations, collect_targets, complete_checks,
                       missing_check, supplement_reconciliation)
from .pipeline import (PROMPTS, PREPARATION_UNAVAILABLE, Run, _unchanged_action_for_finding, digest,
                       submission_prompt)
from .scoped_revision import HISTORICAL_CONTEXT, revision_focus
from .transport import (body_tool_spec, matches_structured_receipt, safe_id, structured_error, structured_reply,
                        tool_reply_fields, verify_structured_projection)
from .validation import validate_refs


def request_context(prompt):
    # A full regeneration appends feedback after the unchanged input object.
    context = prompt.partition(INPUT_SEPARATOR)[2]
    return json.JSONDecoder().raw_decode(context)[0]


def _review_draft_path(review_path):
    if review_path.parent.name.startswith('round_'):
        draft_path = review_path.with_name('draft.json')
    elif review_path.name == 'revision_review.json':
        draft_path = review_path.with_name('revision.json')
    elif review_path.name == 'initial_review.json':
        draft_path = review_path.with_name('initial.json')
    else:
        raise ValueError('review follow-up path must identify a saved initial or revision review')
    if not draft_path.is_file():
        raise ValueError('review follow-up draft is missing beside the saved review')
    return draft_path


def load_review_followups(review_path, selected_draft, *, current_archive, current_spans, current_evidence_items):
    """Import only source-verified major findings on unchanged actions."""
    review_path = Path(review_path).resolve()
    source_root = next((parent for parent in review_path.parents if (parent / 'execution.json').is_file()), None)
    if source_root is None or not review_path.is_file():
        raise ValueError('review follow-up must point to a saved review inside a completed run directory')
    source = RunArchive(source_root)
    if any(source.execution.get(key) != current_archive.execution.get(key)
           for key in ('input_sha256', 'clinical_as_of', 'knowledge_cutoff')):
        raise ValueError('review follow-up belongs to a different patient input or clinical time boundary')

    source_review = ReviewRecord.model_validate(json.loads(review_path.read_bytes()))
    source_draft = MDTDraft.model_validate(json.loads(_review_draft_path(review_path).read_bytes()))
    record = source_review.execution
    if (source_review.run_id != source.execution.get('run_id')
            or record.role != 'evidence_auditor'
            or record.stage not in {'evidence_auditor', 're_review'}
            or record.execution_status != 'completed' or record.candidate_integrity != 'full'
            or source_review.findings is None
            or source_review.draft_sha256 != digest(source_draft)
            or record.draft_sha256 != source_review.draft_sha256):
        raise ValueError('review follow-up is not a complete review bound to its source draft')
    key = f'{record.stage}/{record.call_indices[0]}' if record.call_indices else None
    matching_ledger_record = record.model_dump(mode='json')
    if (not key or source.execution.get('review_sha256', {}).get(key) != digest(source_review)
            or not any(row == matching_ledger_record for row in source.execution.get('stages', []))):
        raise ValueError('review follow-up is missing its matching execution-ledger receipt')

    source_patient = {row['id']: row['text'] for row in source.source('sources/patient.json')}
    current_patient = {row.id: row.text for row in current_spans}
    source_evidence = {row['id']: row for row in source.source('sources/evidence.json')}
    current_evidence = {row.id: row.model_dump(mode='json') for row in current_evidence_items}
    eligible = []
    for finding in source_review.findings:
        if finding.scope != 'decision' or finding.severity not in {'critical', 'major'}:
            continue
        if (not set(finding.p_refs) <= set(record.p_refs)
                or not set(finding.e_refs) <= set(record.e_refs)):
            continue
        if any(ref not in source_patient or current_patient.get(ref) != source_patient[ref]
               for ref in finding.p_refs):
            continue
        if any(ref not in source_evidence or current_evidence.get(ref) != source_evidence[ref]
               for ref in finding.e_refs):
            continue
        action = _unchanged_action_for_finding(
            finding, source_draft, selected_draft, finding_draft='previous')
        if action is None:
            continue
        eligible.append(ReviewFollowup(
            source_run_id=source.execution['run_id'],
            source_review_sha256=digest(source_review),
            source_draft_sha256=source_review.draft_sha256,
            selected_draft_sha256=digest(selected_draft),
            target_action_id=action.action_id,
            finding=finding,
        ))
    if not eligible:
        raise ValueError('saved review has no major decision finding on an unchanged action with matching P/E sources')
    return eligible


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

    def first_role_record(self, stage):
        record_path = f'roles/{stage}/record.json'
        if not (self.path / record_path).is_file():
            return None
        record = self.read(record_path)
        first = next((row for row in self.execution['stages'] if row['stage'] == stage), None)
        if record != first:
            raise ValueError(f'archived {stage} record differs from its execution ledger')
        return record

    def role(self, stage, schema):
        record = self.first_role_record(stage)
        if record is None:
            return None, None
        return self.role_output(f'roles/{stage}', record, schema)

    def role_output(self, directory, record, schema):
        if self.read(f'{directory}/record.json') != record:
            raise ValueError(f"archived {record['stage']} record differs from its execution ledger")
        output = None
        if record['output_sha256'] is not None:
            raw = self.read(f'{directory}/output.json')
            if digest(raw) != record['output_sha256']:
                raise ValueError(f"archived {record['stage']} output differs from its recorded hash")
            output = schema.model_validate(raw)
        return output, RoleExecutionRecord.model_validate(record)

    def full_reply(self, stage, *, attempt=1, directory=None, record=None, include_repair=False):
        """Verify a completed first submission or full regeneration against its POST."""
        if type(attempt) is not int or attempt < 1:
            raise ValueError('archived reply attempt must be a positive integer')
        calls = self.execution['model_calls']
        if directory is None:
            directory = f'roles/{stage}'
            record = self.first_role_record(stage)
        elif self.read(f'{directory}/record.json') != record or record not in self.execution['stages']:
            raise ValueError(f'archived {stage} record differs from its execution ledger')
        if record is not None:
            indices = record['call_indices']
            if any(type(index) is not int or not 1 <= index <= len(calls) for index in indices):
                raise ValueError(f'archived {stage} has an invalid call index')
            calls = [calls[index - 1] for index in indices]
        candidates = [call for call in calls if call['stage'] == stage and call['attempt'] == attempt
                      and (record is None or call.get('draft_sha256') == record.get('draft_sha256'))]
        later_operations = {'regenerate', 'field_repair'} if include_repair else {'regenerate'}
        if len(candidates) != 1 or (attempt > 1 and candidates[0].get('operation') not in later_operations):
            raise ValueError(f'archived {stage} attempt {attempt} is not a unique full submission')
        call = candidates[0]
        physical = call.get('transport_attempts', [])
        if (call.get('transport_status') != 'COMPLETED' or not physical
                or physical[-1]['status'] != 'COMPLETED' or not physical[-1]['response_received']
                or physical[-1]['outcome_unknown'] or physical[-1]['completion_id'] != call['completion_id']):
            raise ValueError('archived reply lacks a matching completed transport receipt')
        request, sent = self.request_dispatch(call, directory)
        replies = [row for row in self.read(f'{directory}/provider_outputs.json')
                   if row.get('logical_request_id') == call['logical_request_id']]
        if len(replies) != 1:
            raise ValueError('archived reply is unavailable or unpaired')
        reply, = replies
        tool_name, _ = body_tool_spec(sent['body'])
        if reply['stage'] != stage or reply['expected_function'] != tool_name:
            raise ValueError('archived reply belongs to a different function or stage')
        envelope = reply['provider_envelope']
        expected = call.get('provider_envelope_sha256')
        if (expected is not None and digest(envelope) != expected
                or safe_id(envelope.get('id')) != call['completion_id']
                or reply['response']['id'] != call['completion_id']):
            raise ValueError('archived Provider envelope differs from the call record')
        if call.get('provider_receipt_sha256') or 'structured_format' in reply or 'physical_attempt_id' in reply:
            parsed = structured_reply(envelope, tool_name)
            if (not matches_structured_receipt(call, reply, physical[-1])
                    or parsed.finish != call['finish_reason'] or not verify_structured_projection(reply, parsed)):
                raise ValueError('archived structured projection differs from the completed Provider reply')
            return request, reply
        message, function, ambiguous, finish = tool_reply_fields(envelope)
        arguments, name = function.get('arguments'), safe_id(function.get('name'))
        if reply['wire_arguments'] != arguments or reply['returned_function'] != name:
            raise ValueError('archived tool projection differs from the Provider envelope')
        if reply['finish_reason'] != call['finish_reason'] or finish != reply['finish_reason']:
            raise ValueError('archived finish reason differs from the first-call record')
        unexpected = ambiguous or (name != reply['expected_function'] and message.get('tool_calls') not in (None, []))
        if bool(reply.get('unexpected_tool_call')) != unexpected:
            raise ValueError('archived tool call ambiguity differs from the Provider envelope')
        return request, reply

    def request_dispatch(self, call, directory):
        attempt = call['attempt']
        request = self.read(f'{directory}/request_{attempt}.json')
        call_label = 'the first call' if attempt == 1 else f'call attempt {attempt}'
        if (hashlib.sha256(request['prompt'].encode()).hexdigest() != call['prompt_sha256']
                or hashlib.sha256(json.dumps(request['schema'], sort_keys=True).encode()).hexdigest() != call['schema_sha256']):
            raise ValueError(f'archived prompt or schema does not match {call_label}')
        dispatch = call['logical_request_id']
        enqueued = [row for row in self.read(f'{directory}/provider_requests.json')
                    if row.get('logical_request_id') == dispatch]
        if not dispatch or len(enqueued) != 1:
            raise ValueError('archived dispatch is missing or ambiguous')
        sent, = enqueued
        body = sent['body']
        if (digest(body) != sent['request_sha256'] or sent['request_sha256'] != call['request_fingerprint']
                or call.get('requested_model') is not None and body['model'] != call['requested_model']):
            raise ValueError('archived request fingerprint or model does not match the dispatch')
        instruction, _, context = request['prompt'].partition(INPUT_SEPARATOR)
        tool_name, tool_parameters = body_tool_spec(body)
        if 'messages' in body:
            prompt_matches = body['messages'] == [{'role': 'system', 'content': instruction}, {'role': 'user', 'content': context}]
        else:
            prompt_matches = body.get('instructions') == instruction and body.get('input') == context
        if (not prompt_matches
                or tool_parameters != request['schema']
                or len(body.get('tools') or ()) != 1 or not tool_choice_matches(body, tool_name)
                or not isinstance(tool_name, str) or not tool_name):
            raise ValueError('archived request differs from the dispatched body')
        return request, sent

    def first_reply(self, stage, *, directory=None, record=None):
        return self.full_reply(stage, directory=directory, record=record)

    def copy_role(self, run, stage, output, record):
        directory = run.stage_directory(stage)
        if output is not None:
            run.write(f'{directory}/output.json', output)
        reused = record.model_copy(update={'call_indices': []})
        run.stages.append(reused)
        run.write(f'{directory}/record.json', reused)
        return reused

    def planner_archive(self, role):
        # Continued runs keep the original specialist record but have no planner call of their own for it.
        archive = self
        seen = {archive.path}
        while (origin := archive.execution.get('origin')) and role in origin['reused_outputs']:
            record = archive.first_role_record(role)
            if record is None or record['call_indices'] or record['output_sha256'] != origin['reused_outputs'][role]:
                raise ValueError('reused specialist record differs from its archive origin')
            parent = RunArchive(Path(origin['path']))
            previous = parent.first_role_record(role)
            if (parent.path in seen or parent.execution['run_id'] != origin['run_id']
                    or parent.execution['source_sha256'] != origin['source_sha256']
                    or any(parent.execution[key] != archive.execution[key]
                           for key in ('input_sha256', 'clinical_as_of', 'knowledge_cutoff'))
                    or previous is None or {**previous, 'call_indices': []} != record):
                raise ValueError('reused specialist does not match its originating execution')
            seen.add(parent.path)
            archive = parent
        return archive

    def preceding_retrieval(self, role, access):
        # The planner is dispatched after preparation reads and before its own reads.
        archive = self.planner_archive(role)
        occurrence = 0
        for record in archive.execution['stages']:
            if record['stage'] != 'supplement_evidence':
                continue
            occurrence += 1
            if record['role'] != role or not record['call_indices']:
                continue
            index = record['call_indices'][0]
            calls = archive.execution['model_calls']
            if not 1 <= index <= len(calls) or calls[index - 1]['stage'] != 'supplement_evidence':
                raise ValueError('archived evidence plan does not match the dispatch ledger')
            base = 'roles/supplement_evidence' + (f'/round_{occurrence:03d}' if occurrence > 1 else '')
            if archive.read(f'{base}/record.json') != record:
                raise ValueError('archived evidence plan differs from the stage record')
            request = archive.read(f'{base}/request_1.json')
            prompt = request['prompt']
            if hashlib.sha256(prompt.encode()).hexdigest() != calls[index - 1]['prompt_sha256']:
                raise ValueError('archived evidence plan prompt differs from the dispatch')
            view = request_context(prompt)
            if view['role_task'] != role:
                continue
            size = len(view['retrieval_coverage'])
            visible = [row for row in access if row['role'] in {'shared', role}][:size]
            keys = ('role', 'provider', 'query', 'outcome', 'search_terms', 'detail', 'e_refs')
            coverage = [{key: row[key] for key in keys if row.get(key) is not None} for row in visible]
            if coverage != view['retrieval_coverage']:
                raise ValueError('archived evidence planner coverage differs from its retrieval prefix')
            retained = {id(row) for row in visible}
            return [row for row in access if row['role'] != role or id(row) in retained]
        return access

    def restore(self, run, stage, *, replay, requested, replay_attempt=1):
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
            for role in requested:
                if role in roles and role in SPECIALTY_MODELS:
                    access = self.preceding_retrieval(role, access)
            # A role can start its model request only after its retrieval has finished.
            finished = {row['stage'] for key in ('stages', 'model_calls') for row in self.execution[key]}
            if finished.intersection(SPECIALTY_MODELS):
                finished.add('shared')
            roles.intersection_update(finished)
        # Chair, Delta and Auditor may add evidence after the specialist handoff.
        # Restore only what was delivered in the selected prefix or replay request.
        late_stages = set()
        if stage in {'evidence_auditor', 'revise'}:
            late_stages.update({'orchestrator', 'pharmacy_delta'})
        if stage == 'revise' or (replay and stage == 'evidence_auditor'):
            late_stages.add('evidence_auditor')
        if replay:
            late_stages.add(stage)
        late_refs = set()
        for row in self.execution['stages']:
            if row['stage'] in late_stages:
                late_refs.update(row.get('e_refs', ()))
            if row['stage'] == 'evidence_auditor':
                break  # Delta and evidence added in later revision rounds are a different snapshot.
        if replay:
            request, _ = self.full_reply(stage, attempt=replay_attempt)
            context = request_context(request['prompt'])
            late_refs.update(item['id'] for item in context.get('evidence', ()))
        receipt_refs = {ref for row in access for ref in row['e_refs']}
        if run.frozen_evidence is not None:
            receipt_refs = {item.id for item in run.frozen_evidence.evidence}
        if not late_refs <= receipt_refs:
            raise ValueError('archived stage evidence lacks a retrieval receipt or a frozen source')
        allowed_phases = set(prefix) | set(Foundation) | set(Local)
        if replay:
            allowed_phases.add(stage)
        def early_receipt(row):
            return row['role'] in roles and (not row.get('phase') or row['phase'] in allowed_phases)

        run.retrieval.records = [
            EvidenceAccess.model_validate({**row, 'tool_indices': [],
                                           'e_refs': row['e_refs'] if early_receipt(row) else refs})
            for row in access
            if (refs := [ref for ref in row['e_refs'] if ref in late_refs
                         and (not row.get('phase') or row['phase'] in late_stages)]) or early_receipt(row)
        ]
        visible_ids = {ref for row in run.retrieval.records for ref in row.e_refs}
        if run.frozen_evidence is not None:
            visible_ids = {item.id for item in run.frozen_evidence.evidence}
        elif visible_ids:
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
                validate_refs(value, set(record.p_refs), set(record.e_refs) & visible_ids,
                              patient_text={row.id: row.text for row in run.spans})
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
            run.pharmacy_targets = targets
        return prepared, {row.role for row in run.retrieval.records}

    def initial_draft(self, run, *, replay=False):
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
        runtime_fields = {'actions': {'__all__': {'pharmacy_match', 'pharmacy_review_status'}}}
        if draft.model_dump(exclude=runtime_fields) != chair.model_dump(exclude=runtime_fields):
            raise ValueError('archived initial draft differs from its Chair output')
        if archived_hash != digest(chair) and initial_hash is None and self.execution.get('selected_draft_sha256') != archived_hash:
            self.initial_review(draft)
        preceding = self.execution['stages']
        chair_position = next(i for i, row in enumerate(preceding) if row['stage'] == 'orchestrator')
        effective = chair
        occurrence = 0
        for row in preceding[chair_position + 1:]:
            if row['stage'] == 'supplement_evidence':
                continue
            if row['stage'] != 'pharmacy_delta':
                break
            occurrence += 1
            directory = 'roles/pharmacy_delta' + (f'/round_{occurrence:03d}' if occurrence > 1 else '')
            delta, delta_record = self.role_output(directory, row, PharmacyDeltaOutput)
            subject = chair if delta_record.draft_sha256 == record.output_sha256 else effective
            if delta is not None or replay:
                if not self.restore_delta(run, subject, delta, delta_record, directory, replay=replay):
                    break  # Scope changed. The current run must obtain its own checks.
            targets, checks = run.pharmacy_coverage()
            effective = subject.model_copy(update={'actions': action_statuses(subject.actions, targets, checks)})
        run.initial_draft_sha256 = archived_hash
        run.write('drafts/initial.json', draft)
        return draft

    def restore_delta(self, run, chair, delta, record, directory, *, replay=False):
        current, retained, targets = run.delta_scope(chair)
        request_path = f'{directory}/request_1.json'
        if not (self.path / request_path).is_file():
            # An explicitly disabled delta never gets a request. Reconstruct
            # its missing scope only to compare with the saved downstream view.
            if (not replay or delta is not None or record.stage != 'pharmacy_delta'
                    or record.role != 'oncology_pharmacy' or record.execution_status != 'not_attempted'
                    or record.call_indices or record.draft_sha256 is not None or not targets
                    or self.execution['configuration'].get('allow_pharmacy_delta') is not False):
                return False
            run.retain_delta_scope(current, retained, targets)
            self.copy_role(run, 'pharmacy_delta', None, record)
            return True
        if record.draft_sha256 != digest(chair):
            return False
        prior = [*run.pharmacy_targets, *retained]
        refs = LocalReferences(run.specialists, [*prior, *targets], chair)
        if delta is not None and record.call_indices:
            request, _ = self.first_reply(record.stage, directory=directory, record=record.model_dump(mode='json'))
        else:
            request = self.read(request_path)
        if hashlib.sha256(request['prompt'].encode()).hexdigest() != record.input_sha256:
            raise ValueError('archived Pharmacy Delta request differs from its stage record')
        archived = request_context(request['prompt'])
        binding_path = f'{directory}/references.json'
        binding = self.read(binding_path)
        if (binding['run_id'] != self.execution['run_id'] or binding['stage'] != record.stage
                or binding['draft_sha256'] != record.draft_sha256
                or binding['input_sha256'] != run.input_sha256 or record.role != 'oncology_pharmacy'):
            raise ValueError('archived Pharmacy Delta targets disagree with the execution binding')

        def scopes(rows, labels):
            return {labels[row['id']]: {k: v for k, v in row.items() if k not in ('id', 'action_ref')}
                    for row in rows}

        for field, rows in (('pharmacy_targets', targets), ('prior_pharmacy_targets', prior)):
            if field not in archived or scopes(archived[field], binding['targets']) != scopes(refs.pharmacy_view(rows), refs.by_id):
                return False
        checks = delta.checks if delta is not None else []
        if not {check.target for check in checks} <= {target.id for target in targets}:
            raise ValueError('archived Pharmacy Delta checks do not match their original targets')
        if delta is not None:
            # The archive has restored the registry. execute() freezes it later.
            validate_refs(delta, set(record.p_refs) & {row.id for row in run.spans},
                          set(record.e_refs) & {row.id for row in run.retrieval.registry.items})
        run.retain_delta_scope(current, retained, targets)
        run.delta_checks.extend(checks)
        accepted = {check.target: check for check in checks}
        run.delta_missing = {target.id for target in targets
                             if target.id not in accepted
                             or (target.p_refs and accepted[target.id] == missing_check(target))}
        run.delta_isolations.extend(bind_delta_isolations(record.isolated_items, targets, binding['targets']))
        destination = run.stage_directory('pharmacy_delta')
        self.copy_role(run, 'pharmacy_delta', delta, record)
        run.write(f'{destination}/request_1.json', request)
        run.write(f'{destination}/references.json', {**binding, 'run_id': run.run_dir.name})
        run.origin['reused_outputs'][destination.removeprefix('roles/')] = record.output_sha256
        return True

    def initial_review(self, draft, *, replay=False):
        path = 'drafts/initial_review.json'
        if (replay and self.execution.get('execution_kind') == 'component_live'
                and not (self.path / path).exists()):
            # A Revision component used the parent audit as input. It did not run an audit of its own.
            origin = self.execution.get('origin')
            if not origin or not origin.get('path'):
                raise ValueError('archived Revision component has no originating audit')
            parent = RunArchive(Path(origin['path']))
            if (parent.execution['run_id'] != origin['run_id']
                    or parent.execution['source_sha256'] != origin['source_sha256']
                    or any(parent.execution[key] != self.execution[key]
                           for key in ('input_sha256', 'clinical_as_of', 'knowledge_cutoff'))):
                raise ValueError('archived Revision component does not match its originating execution')
            return parent.initial_review(draft)
        review = ReviewRecord.model_validate(self.read(path))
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


def revision_replay_input(payload, wire_schema, archived_view):
    fields = wire_schema.get('properties', {})
    local = 'edits' in fields
    sequence_fields = (archived_view.get('editable_fields', {}).get('sequence', ()) if local else
                       wire_schema.get('$defs', {}).get('SequenceStep', {}).get('properties', {}))
    historical_context = None
    if local and 'action_kinds' not in archived_view:
        payload = {**payload, 'archived_revision_scope': True}
    if local and 'context_request' in fields:
        historical_context = set(HISTORICAL_CONTEXT) - set(archived_view['available_context'])
    if historical_context is not None or 'revision_focus' in archived_view:
        focus = revision_focus(payload['draft_to_revise'], payload['findings'], payload)
        payload = {'revision_focus': focus, **payload}
    return payload, {'local_revision': local, 'historical_revision_context': historical_context,
                     'directed_sequence': 'directed' in sequence_fields}


class ReplayRun(Run):
    def audit(self, draft, **kwargs):
        request, _ = self.archive.full_reply('evidence_auditor', attempt=self.replay_attempt)
        archived_context = request_context(request['prompt'])
        return super().audit(draft, include_episode_responses=has_episode_response_ids(archived_context), **kwargs)

    def generate(self, stage, role, schema, prompt_file, payload, *, check=None, refs=None):
        request, reply = self.archive.full_reply(stage, attempt=self.replay_attempt)
        payload, memory_metadata = self.role_memory_context(stage, payload)
        self.active_stage = stage
        refs = refs if refs is not None else LocalReferences()
        archived_context = request_context(request['prompt'])
        if 'medication_exposure_note' in payload and 'medication_exposure_note' not in archived_context:
            # Older requests treated unverified exposure as a readiness blocker.
            payload = {key: value for key, value in payload.items() if key != 'medication_exposure_note'}
            if archived_context.get('synthesis_mode') == 'provisional' and payload.get('synthesis_mode') == 'final':
                payload['synthesis_mode'] = 'provisional'
        if stage == 'orchestrator' and 'prepared' in payload and 'prepared' not in archived_context:
            payload = {key: value for key, value in payload.items() if key != 'prepared'}
            refs.chair_binding.pop('prepared', None)
        revision_options = {}
        if stage == 'revise':
            payload, revision_options = revision_replay_input(payload, request['schema'], archived_context)
        if stage == 'molecular_pathology' and self.config.upstream_interface == 'focused':
            self.grouped_molecular = 'specialty_details' not in request['schema'].get('properties', {})
            prompt_file = ('roles/molecular_pathology_grouped.md' if self.grouped_molecular
                           else 'roles/molecular_pathology.md')
        recovery = self.candidate_recovery(stage, schema, refs, payload, check, **revision_options)
        if recovery.revision_scope is not None:
            prompt_file = 'revise_local.md'
        instruction = (PROMPTS / prompt_file).read_text(encoding='utf-8')
        prompt = submission_prompt(instruction, payload, stage, refs, recovery,
                                   focused=self.config.upstream_interface == 'focused')
        if request['prompt'].startswith(KIMI_TOOL_INSTRUCTION):
            prompt = KIMI_TOOL_INSTRUCTION + prompt
        replay_context = request_context(prompt)
        if stage == 'revise':
            for context in (replay_context, archived_context):
                for focus in context.get('revision_focus', ()):
                    focus['related_items'].sort(key=lambda row: row.get('target_id', row.get('source_id', '')))
        if replay_context != archived_context:
            raise ValueError('current stage context differs from the original reply context')
        wire = recovery.request_schema.model_json_schema()
        _compact_schema(wire)
        p_refs = [row['id'] for row in replay_context['patient_spans']]
        e_refs = [row['id'] for row in replay_context['evidence']]
        if recovery.revision_scope is not None:
            p_refs = sorted(recovery.contract.patient)
            e_refs = sorted(recovery.contract.evidence)
        self.write(f'roles/{stage}/request_1.json', {'prompt': prompt, 'schema': wire})
        self.write(f'roles/{stage}/provider_outputs.json', [reply])
        output = None
        detail = None
        try:
            parsed = structured_reply(reply['provider_envelope'], reply['expected_function'])
            if parsed.value is None:
                raise OutputValidationError(structured_error(parsed, recovery.request_schema.__name__))
            candidate = parsed.value
            if schema is ChairSynthesis and uses_archived_chair_dependencies(request['schema']):
                candidate = upgrade_chair_dependencies(
                    candidate, validate_sources=recovery.contract.validate_sources)
            output = recovery.submit(candidate, last=True)
        except (OutputValidationError, ValueError, RecursionError) as exc:
            detail = str(exc)
        record = RoleExecutionRecord(role=role, stage=stage, elapsed_seconds=0,
                    execution_status=getattr(output, 'execution_status', 'completed') if output is not None else 'failed',
                    detail=detail, input_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                    output_sha256=digest(output) if output is not None else None, draft_sha256=payload.get('draft_sha256'),
                    p_refs=p_refs, e_refs=e_refs,
                    candidate_integrity=('partial' if recovery.isolated else 'full') if output is not None else None,
                    isolated_items=recovery.isolated if output is not None else [], **memory_metadata)
        self.memory_violations.extend({'stage': stage, 'role': role, 'directory': f'roles/{stage}', **issue}
                                      for issue in recovery.memory_violations)
        self.write(f'roles/{stage}/recovery.json', {'execution_kind': 'offline_replay', 'source_run': self.origin,
                    'original_reply_sha256': digest(reply), 'original_attempt': self.replay_attempt,
                    'structured_format': parsed.format, 'structured_error': parsed.error,
                    'wire_schema_matches': wire == request['schema'],
                    'validation_attempts': recovery.attempts, 'normalizations': recovery.normalizations,
                    'rejection_reason': detail})
        if output is not None:
            self.last_submission = recovery.accepted_input
            self.write(f'roles/{stage}/output.json', output)
        self.stages.append(record)
        self.write(f'roles/{stage}/record.json', record)
        return output, record


def run_target(input_bytes, config, *, out, stage, archive=None, continuation=False, replay=False,
               replay_attempt=1, clinical_as_of=None, knowledge_cutoff=None, review_followup_paths=()):
    if archive:
        if clinical_as_of is None:
            clinical_as_of = archive.execution['clinical_as_of']
        if knowledge_cutoff is None:
            knowledge_cutoff = archive.execution['knowledge_cutoff']
    frozen = None
    if archive and (snapshot := archive.execution.get('evidence_snapshot_sha256')):
        frozen = FrozenEvidence(input_sha256=archive.execution['input_sha256'],
                                clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff,
                                evidence=archive.source('sources/evidence.json'), snapshot_sha256=snapshot)
    run_type = ReplayRun if replay else Run
    provider = None if replay else StageBoyue(config)
    run = run_type(config, out, provider, input_bytes=input_bytes, frozen_evidence=frozen,
                   clinical_as_of=clinical_as_of, knowledge_cutoff=knowledge_cutoff,
                   strict_provider=not replay and config.model_name == MINIMAX_M4)
    run.execution_kind = 'offline_replay' if replay else 'continued' if continuation else 'component_live'
    run.active_stage = stage
    try:
        if archive:
            archived_mode = archive.execution.get('memory_mode', 'none')
            archived_binding = (archived_mode, archive.execution.get('memory_pack_sha256'),
                                archive.execution.get('case_rag_index_sha256'))
            current_binding = (config.memory_mode, run.memory_pack.pack_sha256 if run.memory_pack else None,
                               run.case_rag_index_sha256)
            if (archived_binding != current_binding or archived_mode == 'audit_memory'
                    and archive.execution['configuration'].get('memory_top_k', 5) != config.memory_top_k):
                raise RuntimeError('archive and requested memory bindings differ')
        sequence = INITIAL_STAGES[INITIAL_STAGES.index(stage):] if continuation else (stage,)
        prepared, restored = archive.restore(run, stage, replay=replay, requested=sequence,
                                             replay_attempt=replay_attempt) if archive else (None, set())
        initial = archive.initial_draft(run, replay=replay) if stage in {'evidence_auditor', 'revise'} else None
        prior = archive.initial_review(initial, replay=replay) if stage == 'revise' else None
        if review_followup_paths:
            if not continuation or stage != 'evidence_auditor' or replay or archive is None or initial is None:
                raise ValueError('review follow-ups require continuation from evidence_auditor with a source archive')
            imported = []
            for path in review_followup_paths:
                imported.extend(load_review_followups(
                    path, initial, current_archive=archive, current_spans=run.spans,
                    current_evidence_items=run.retrieval.registry.items))
            run.review_followups.extend(imported)
            run.write('review_followups/imported.json', [item.model_dump(mode='json') for item in imported])
        if stage == 'evidence_auditor' and not replay:
            targets, checks = run.pharmacy_coverage()
            initial = initial.model_copy(update={'actions': action_statuses(initial.actions, targets, checks)})
        catalog = None
        if replay:
            run.archive = archive
            run.replay_attempt = replay_attempt
            if stage == 'prepare':
                request, _ = archive.full_reply(stage, attempt=replay_attempt)
                catalog = request_context(request['prompt'])['available_guidelines']
            elif stage == 'revise':
                bindings = archive.read('roles/revise/references.json')
                label = next((label for label, path in bindings['targets'].items() if path == 'report'), '')
                if (bindings['run_id'] != archive.execution['run_id'] or bindings['stage'] != stage
                        or bindings['draft_sha256'] != digest(initial) or not re.fullmatch(r'T[0-9a-f]{10}\.report', label)):
                    raise ValueError('archived revision references differ from the original draft binding')
                run.revision_reference_prefix = label.removesuffix('report')
            restored.update({'shared', *SPECIALTY_MODELS})  # All evidence in a replay comes from the archive.
        result = run.execute(requested=sequence, prepared=prepared, initial=initial, component=not continuation,
                             archived_retrieval=restored, prepare_catalog=catalog, prior_review=prior)
        return run.run_dir, result
    except KeyboardInterrupt:
        run.abort('cancelled', 'operator cancelled')
        raise
    except Exception as exc:
        run.abort('failed', f'{type(exc).__name__}: {exc}')
        raise
