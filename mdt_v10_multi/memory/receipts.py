"""Verify prospective runs from the same-draft and physical transport receipts."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path
from statistics import mean, median

from pydantic import ValidationError

from mdt_v10.boyue import LIVE_PROVIDERS
from mdt_v10.llm import OutputValidationError, regeneration_prompt, validation_feedback
from mdt_v10.pipeline import parse_source_spans

from ..budget import (INITIAL_STAGES, INPUT_SEPARATOR, MINIMAX_M4, MultiConfig, _compact_schema,
                      reported_model_matches, tool_choice_matches)
from ..decision import (corrective_targets, episode_response_targets, repeated_source_assertions, revision_view,
                        unresolved_findings)
from ..development import RunArchive, request_context
from ..fields import evidence_handoff
from ..interface import LocalReferences
from ..models import (AuditorOutput, BM_CLINICAL_SAFETY_DOMAINS, DraftRevision, MDTDraft, MDTReport,
                      MemoryAuditorOutput, MemoryReReviewOutput, ModelRequest, PharmacyCheck, ReReviewOutput,
                      ReviewFollowup, ReviewRecord, SPECIALTY_MODELS, SpecialistRun)
from ..pharmacy import PharmacyTarget, action_statuses, audited_actions
from ..recovery import CandidateRecovery
from ..transport import body_tool_spec, structured_error, structured_reply
from ..pipeline import (PROMPTS, Run, _finding_for_action, _unchanged_action_for_finding, audit_eligible_actions,
                        audit_output_check, blind_audit_check, blind_audit_view, digest, prior_audit_view, stage_prompt)
from ..validation import memory_reference_paths
from .case_rag import retrieve
from .cohort import load_manifest, read_json
from .injector import AUDIT_METADATA, CASE_RAG, CHECKLIST, CHECKLIST_NOTICE, RAG_NOTICE, reminder, triggered_entries
from .schema import MEMORY_ROLES

DOWNGRADE_FLAGS = ('downgrade', 'degraded', 'fallback', 'fallback_used', 'silent_fallback', 'silent_downgrade',
                   'memory_fallback', 'memory_downgrade', 'copied_baseline', 'replayed_baseline')
FINAL_STATUSES = {'complete', 'restricted', 'incomplete'}
STUDY_PATH_FIELDS = {'auditor_model_name', 'memory_pack', 'case_rag_index'}


def same_model(actual, expected):
    return reported_model_matches(actual, expected)


def study_config(*, mode='none', pack=None, index=None, disable_auditor=False,
                 provider='boyue', model_name=MINIMAX_M4, reasoning_effort='low',
                 request_timeout_seconds=480, max_transport_retries=0):
    return MultiConfig(provider=provider, model_name=model_name, reasoning_effort=reasoning_effort,
                       max_output_tokens=32_768, request_timeout_seconds=request_timeout_seconds,
                       max_transport_retries=max_transport_retries, active_evidence=False,
                       external_tools=[], memory_mode=mode, memory_pack=pack, case_rag_index=index,
                       disable_auditor=disable_auditor)


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def verify_wire_settings(body, config):
    tools = body['tools']
    tool_name, _ = body_tool_spec(body)
    max_output = body.get('max_output_tokens') if 'max_output_tokens' in body else body.get('max_tokens')
    reasoning = (body.get('reasoning') or {}).get('effort') if isinstance(body.get('reasoning'), dict) else body.get('reasoning_effort')
    stream_flag = body.get('stream')
    stream_ok = stream_flag is False or (
        stream_flag is True and body.get('stream_options') == {'include_usage': True}
    )
    require(len(tools) == 1 and tool_name is not None and tool_choice_matches(body, tool_name)
            and stream_ok
            and (body.get('temperature'), max_output, reasoning)
            == (config.temperature, config.max_output_tokens, config.reasoning_effort),
            'wire inference settings differ from the study configuration')


def completed_path(directory, *, resume=False):
    pointer = directory / 'run.json'
    attempts = [(path.parent, read_json(path)) for path in directory.glob('*/execution.json')]
    final = [path for path, ledger in attempts if ledger['status'] in FINAL_STATUSES]
    require(len(final) <= 1, 'multiple final receipts for this study job')
    completed = final[0] if final else None
    for path, ledger in attempts:
        if path == completed:
            continue
        calls = [ModelRequest.model_validate(row) for row in ledger['model_calls']]
        require(not any(attempt.post_observed_or_uncertain for call in calls for attempt in call.transport_attempts),
                f'previous attempt {path.name} has observed or uncertain POSTs; automatic redispatch is blocked')
    if pointer.is_file():
        record = read_json(pointer)
        require(completed is not None and completed.name == record.get('run_id')
                and read_json(completed / 'execution.json')['input_sha256'] == record.get('input_sha256'),
                'study run pointer is not paired to the final local receipt')
        return completed
    # Recover a final execution written just before the process could commit the pointer.
    return completed if resume else None


def load_run_paths(root, cases):
    if root.is_file():
        index = read_json(root)
        require(isinstance(index, dict) and set(index) == {case.case_id for case in cases},
                'run index must contain exactly the assigned cases')
        return {key: (root.parent / Path(value)).resolve() for key, value in index.items()}
    paths = {case.case_id: completed_path(root / case.case_id, resume=True) for case in cases}
    require(all(paths.values()), 'an assigned case has no final run in the baseline directory')
    return paths


class StudyRun:
    def __init__(self, path, *, case, patient, snapshot, memory_mode='none', pack=None, rag_index=None,
                 disable_auditor=False, single=False, blind=False, provider='boyue', model_name=MINIMAX_M4,
                 reasoning_effort='low', request_timeout_seconds=480, max_transport_retries=0,
                 allow_mixed_provider=False):
        self.archive = RunArchive(path)
        self.execution = data = self.archive.execution
        self.case = case
        self.verified_calls = set()
        self.roles = {}
        self.requests = {}
        self.dispatch_requests = {}
        self.initial_review = None
        self.selected_review = None
        self.blind_review = None
        self.pack = pack
        self.completed_posts = set()
        self.parsed_replies = {}
        self.review_deltas = {}
        self.audit_scopes = {}
        config = data['configuration']
        require(data['run_id'] == path.name and data['input_sha256'] == case.input_sha256
                and data['execution_kind'] == 'fresh' and data.get('origin') is None
                and data['finished_at'] and data['status'] in FINAL_STATUSES,
                'study requires a final fresh run paired with the assigned original input')
        actual_provider = config.get('provider')
        provider_ok = (actual_provider in LIVE_PROVIDERS) if allow_mixed_provider else (actual_provider == provider)
        require(provider in LIVE_PROVIDERS and provider_ok
                and same_model(data.get('model_name'), model_name)
                and same_model(data.get('auditor_model_name'), model_name)
                and same_model(config.get('model_name'), model_name)
                and (config.get('auditor_model_name') is None or same_model(config.get('auditor_model_name'), model_name)),
                f'study requires the exact {model_name} ({provider}) route throughout')
        expected_config = study_config(mode=memory_mode, disable_auditor=disable_auditor,
                                       provider=actual_provider if allow_mixed_provider else provider,
                                       model_name=model_name, reasoning_effort=reasoning_effort,
                                       request_timeout_seconds=request_timeout_seconds,
                                       max_transport_retries=max_transport_retries)
        require({key: value for key, value in config.items() if key not in STUDY_PATH_FIELDS}
                == expected_config.model_dump(mode='json', exclude=STUDY_PATH_FIELDS),
                'study configuration differs from the fixed experiment settings')
        self.expected_config = expected_config
        require(data.get('memory_mode') == config.get('memory_mode') == memory_mode
                and data.get('disable_auditor') is disable_auditor and config.get('disable_auditor') is disable_auditor
                and data.get('single_model') is single and config.get('allow_dev_case') is False
                and config.get('active_evidence') is False and config.get('external_tools') == []
                and data.get('memory_pack_sha256') == (pack.pack_sha256 if pack else None)
                and data.get('case_rag_index_sha256') == (rag_index.index_sha256 if rag_index else None)
                and not any(section.get(flag) for section in (data, config) for flag in DOWNGRADE_FLAGS),
                'run configuration changes an arm or records a downgrade')
        self.rag_view = None
        expected_rag_hashes = []
        if rag_index is not None:
            cohort = load_manifest(rag_index.manifest_path)
            require(cohort.manifest_sha256 == rag_index.manifest_sha256, 'RAG cohort differs from its frozen index')
            expected = retrieve(rag_index, cohort, patient.decode('utf-8'), case.input_sha256)
            expected_rag_hashes = [value for value, _ in expected]
            if expected:
                self.rag_view = {'notice': RAG_NOTICE, 'passages': [text for _, text in expected]}
        require(data.get('retrieved_dev_case_sha256s') == expected_rag_hashes,
                'RAG receipt does not identify the selected DEV passages')
        require(data.get('evidence_snapshot_sha256') == snapshot.snapshot_sha256
                and (data['clinical_as_of'], data['knowledge_cutoff']) == (snapshot.clinical_as_of, snapshot.knowledge_cutoff)
                and not data['tool_operations'], 'study must use the assigned frozen evidence with zero retrieval')
        spans = parse_source_spans(patient.decode('utf-8'))
        for name, expected in (('patient', spans), ('evidence', snapshot.evidence)):
            source = self.archive.source(f'sources/{name}.json')
            require(digest(source) == digest(expected) == data['source_snapshot'].get(f'sources/{name}.json'),
                    'saved source snapshot disagrees with assigned P/E')

        self.calls = [ModelRequest.model_validate(row) for row in data['model_calls']]
        self.real_api_calls = sum(
            attempt.response_received or attempt.http_status is not None or 'REQUEST_SENT' in attempt.phases
            for call in self.calls for attempt in call.transport_attempts
        )
        require(self.real_api_calls > 0, 'no observed physical API calls')
        dispatches = [call.logical_request_id for call in self.calls]
        attempts = [attempt.attempt_id for call in self.calls for attempt in call.transport_attempts]
        require(len(set(dispatches)) == len(dispatches) and len(set(attempts)) == len(attempts),
                'duplicate logical or physical dispatch in this run')
        spans_view = [{'id': span.id, 'text': span.text} for span in spans]
        evidence_view = [evidence_handoff(item) for item in snapshot.evidence]
        self._verify_roles(spans_view, evidence_view, patient.decode('utf-8'))
        self.report = MDTReport.model_validate(self.archive.read('report.json'))
        require(data['report_sha256'] == digest(self.report) and self.report.input_sha256 == case.input_sha256
                and self.report.status == data['status'] and self.report.review_status == data['review_status']
                and self.report.selected_draft_sha256 == data['selected_draft_sha256'],
                'report differs from the final execution receipt')
        self.selected_draft = None
        if self.report.selected_draft_sha256 is not None:
            self.selected_draft = MDTDraft.model_validate(self.archive.read('drafts/selected.json'))
            require(digest(self.selected_draft) == self.report.selected_draft_sha256,
                    'selected canonical draft does not match the report')
        require(self.report.patient_sources == spans and self.report.evidence == snapshot.evidence,
                'published report differs from the assigned P/E snapshot')
        self.initial_draft = None
        if data['initial_draft_sha256'] is not None:
            self.initial_draft = MDTDraft.model_validate(self.archive.read('drafts/initial.json'))
            require(digest(self.initial_draft) == data['initial_draft_sha256'], 'initial draft fingerprint changed')
            self._verify_role_draft(self.initial_draft, 'roles/orchestrator')
        self.revision_receipts = self._revision_receipts()
        self.revision_by_review = {row['review_sha256']: row for row in self.revision_receipts.values()
                                   if row['review_sha256'] is not None}
        require(len(self.revision_by_review) == sum(row['review_sha256'] is not None
                                                   for row in self.revision_receipts.values()),
                'multiple revisions claim the same independent review')
        if self.selected_draft is not None:
            require(self.selected_draft == self.initial_draft or
                    any(self.selected_draft == row['draft'] and row['review_sha256'] is not None
                        for row in self.revision_receipts.values()),
                    'selected draft has no accepted Chair or reviewed revision lineage')
        self.reviews = self._review_history()
        self._verify_revision_inputs()
        self._verify_audits(disable_auditor, single, blind)
        self.violations = len(self._recovery_violations)
        require(self.violations == data.get('memory_ebm_violation_count')
                and self._recovery_violations == data.get('memory_ebm_violations'),
                'MEM reference quarantine count differs from recovery records')
        self.injected = {item for row in self.roles.values() for item in row['injected']}
        assessed = [review.memory_overtriggered_ids for review in self.reviews
                    if review.memory_overtriggered_ids is not None]
        self.overtriggered = {value for row in assessed for value in row}
        self.overtrigger_assessed = not self.injected or bool(assessed)
        require(self.overtriggered <= self.injected and data.get('memory_trigger_count') == len(self.injected)
                and data.get('memory_overtrigger_count') == (len(self.overtriggered) if self.overtrigger_assessed else None),
                'over-trigger audit differs from the triggered memory in the run')

    def _verify_roles(self, spans, evidence, patient_text):
        data = self.execution
        occurrences = Counter()
        all_indices = []
        seen_reminders = []
        self._recovery_violations = []
        for record in data['stages']:
            stage = record['stage']
            occurrences[stage] += 1
            directory = f'roles/{stage}' + (f'/round_{occurrences[stage]:03d}' if occurrences[stage] > 1 else '')
            require(self.archive.read(f'{directory}/record.json') == record, 'role receipt differs from the ledger')
            indices = record['call_indices']
            all_indices.extend(indices)
            injected = record.get('injected_memory_ids', [])
            if self.pack is not None and stage in MEMORY_ROLES and record['execution_status'] != 'not_attempted':
                require(record.get('memory_pack_sha256') == self.pack.pack_sha256,
                        'specialist or chair receipt omitted the memory pack')
            require(not injected or bool(indices), 'injected memory has no dispatched role')
            if not indices:
                continue
            require(all(type(i) is int and 1 <= i <= len(self.calls) for i in indices), 'invalid role call indices')
            replies = self.archive.read(f'{directory}/provider_outputs.json')
            require(Counter(reply['logical_request_id'] for reply in replies) == Counter(
                self.calls[i - 1].logical_request_id for i in indices if self.calls[i - 1].transport_status == 'COMPLETED'),
                'provider replies do not match the completed physical API calls')
            recovery = self.archive.read(f'{directory}/recovery.json')
            violations = recovery.get('memory_ebm_violations', [])
            self._recovery_violations.extend({'stage': stage, 'role': record['role'], 'directory': directory, **issue}
                                             for issue in violations)
            clinical = stage in (*MEMORY_ROLES, 'revise', 'pharmacy_delta')
            if record.get('output_sha256'):
                output = self.archive.read(f'{directory}/output.json')
                require(digest(output) == record['output_sha256'], 'role output differs from its receipt')
                require(not clinical or not memory_reference_paths(output), 'accepted role output cites audit memory')
            self.roles[directory] = {'record': record, 'injected': record.get('injected_memory_ids', [])}
            for position, index in enumerate(indices, 1):
                call = self.calls[index - 1]
                require((call.stage, call.role, call.draft_sha256, call.attempt)
                        == (stage, record['role'], record['draft_sha256'], position),
                        'call indices refer to a different role, stage or draft')
                if call.transport_attempts:
                    require(call.provider == self.expected_config.provider
                            and same_model(call.requested_model, self.expected_config.model_name)
                            and (call.model_name is None or same_model(call.model_name, self.expected_config.model_name))
                            and call.endpoint_hostname
                            and call.endpoint_hostname != 'localhost' and not call.endpoint_hostname.endswith('.invalid'),
                            'dispatch used a different model or a test gateway')
                if call.transport_attempts:
                    request, sent = self.archive.request_dispatch(data['model_calls'][index - 1], directory)
                    self.dispatch_requests[index] = request
                    require(1 <= len(call.transport_attempts) <= 1 + self.expected_config.max_transport_retries,
                            'physical retry count differs from the study configuration')
                    verify_wire_settings(sent['body'], self.expected_config)
                    view = request_context(request['prompt'])
                    require(view['patient_spans'] == spans and view['evidence'] == evidence
                            and view['clinical_as_of'] == data['clinical_as_of']
                            and view['knowledge_cutoff'] == data['knowledge_cutoff'],
                            'dispatched prompt differs from the assigned original P or frozen E')
                    self._verify_memory_view(stage, record, view, patient_text)
                    workflow_audit = stage in {'evidence_auditor', 're_review'} and 'upstream_opinions' in view
                    expected_metadata = (seen_reminders or None) if workflow_audit else None
                    require(view.get(AUDIT_METADATA) == expected_metadata,
                            'auditor memory metadata differs from the role requests in this run')
                    if call.attempt == 1:
                        require(record['input_sha256'] == call.prompt_sha256, 'role fingerprint differs from its first prompt')
                        self.requests[directory] = (call.prompt_sha256, view)
                    else:
                        first = self.dispatch_requests.get(indices[0])
                        require(first is not None and view == self.requests[directory][1]
                                and request['prompt'].partition(INPUT_SEPARATOR)[0] == first['prompt'].partition(INPUT_SEPARATOR)[0],
                                'repair or regeneration used a different request snapshot')
                if call.transport_status != 'COMPLETED':
                    require(call.status != 'completed' and not (call.provider_receipt_sha256 or call.provider_envelope_sha256),
                            'model call has a provider reply without a completed physical API response')
                    continue
                _, reply = self.archive.full_reply(stage, attempt=call.attempt, directory=directory,
                                                    record=record, include_repair=True)
                envelope = reply['provider_envelope']
                parsed = structured_reply(envelope, reply['expected_function'])
                self.parsed_replies[index] = parsed
                if (reply.get('invalid_envelope') is True and not envelope and call.status == 'failed'
                        and call.model_name is None and call.completion_id is None):
                    # Count the physical reply without using it as a model-identified submission.
                    continue
                require(same_model(envelope.get('model'), self.expected_config.model_name)
                        and same_model(call.model_name, self.expected_config.model_name)
                        and bool(call.completion_id), 'missing or different model in completed provider reply')
                require(call.completion_id not in self.completed_posts, 'a completion ID was reused in this run')
                self.completed_posts.add(call.completion_id)
                self.verified_calls.add(index)
                if clinical and (paths := memory_reference_paths(parsed.value)):
                    require(any(issue['paths'] == [list(path) for path in paths] for issue in violations),
                            'a raw clinical submission cited memory without a quarantine receipt')
            if self.pack is not None and injected:
                entries = {entry.memory_id: entry for entry in self.pack.entries}
                require(set(injected) <= entries.keys(), 'role receipt names an unknown injected memory')
                seen_reminders.extend({'role': record['role'], **reminder(entries[item])} for item in injected)
        require(bool(self.completed_posts) and sorted(all_indices) == list(range(1, len(self.calls) + 1)),
                'missing verifiable model responses or unattached logical calls')

    def _verify_memory_view(self, stage, record, view, patient_text):
        injected = record.get('injected_memory_ids', [])
        block = view.get(CHECKLIST)
        if self.pack is not None and stage in MEMORY_ROLES:
            entries = triggered_entries(self.pack, stage, patient_text, self.execution['configuration']['memory_top_k'])
            require(record.get('memory_mode') == 'audit_memory'
                    and record.get('memory_pack_sha256') == self.pack.pack_sha256
                    and injected == [entry.memory_id for entry in entries]
                    and block == ({'notice': CHECKLIST_NOTICE, 'items': [reminder(entry) for entry in entries]}
                                  if entries else None), 'injected memory does not match its role, packet or prompt')
        else:
            require(not injected and block is None, 'memory checklist leaked outside its assigned role or arm')
        expected = self.rag_view if stage in MEMORY_ROLES else None
        require(view.get(CASE_RAG) == expected, 'dispatched RAG passages differ from the selected original DEV excerpts')
        if self.execution['memory_mode'] == 'naive_case_rag' and stage in MEMORY_ROLES:
            require(record.get('memory_mode') == 'naive_case_rag', 'case-RAG role receipt omitted its mode')

    def _revision_receipts(self):
        path = self.archive.path / 'drafts/revision_rounds.json'
        result = {}
        self.revision_inputs = {}
        stages = [(role, row['record']) for role, row in self.roles.items() if row['record']['stage'] == 'revise']
        if not path.is_file():
            require(not stages, 'revision attempts have no round receipts')
            return result
        rows = read_json(path)
        require(len(rows) == len(stages), 'revision attempts do not match the round receipts')
        for index, (receipt, (role, record)) in enumerate(zip(rows, stages, strict=True), 1):
            directory = f'drafts/revisions/round_{index:03d}'
            prior = ReviewRecord.model_validate(self.archive.read(f'{directory}/prior_review.json'))
            original = MDTDraft.model_validate(self.archive.read(f'{directory}/original.json'))
            require(prior.draft_sha256 == record['draft_sha256'] == receipt['original_sha256'] == digest(original)
                    and digest(prior) == receipt['prior_review_sha256']
                    == self.execution['review_sha256'].get(Run.review_key(prior.execution)),
                    'revision request does not match its accepted prior audit')
            self.revision_inputs[role] = (prior, original, [ReviewFollowup.model_validate(item)
                                                             for item in receipt.get('carried_inputs', [])])
            if 'draft_sha256' not in receipt:
                continue
            draft = MDTDraft.model_validate(self.archive.read(f'{directory}/draft.json'))
            edits = DraftRevision.model_validate(self.archive.read(f'{directory}/edits.json'))
            checks = [PharmacyCheck.model_validate(row) for row in
                      self.archive.read(f'{directory}/pharmacy_delta_checks.json')]
            require(digest(draft) == receipt['draft_sha256']
                    and digest(edits) == receipt['edits_sha256'] == record.get('accepted_revision_sha256')
                    and digest(checks) == receipt['pharmacy_delta_checks_sha256'],
                    'revision changes and pharmacy delta do not match their originating role and prior audit')
            self._verify_role_draft(draft, role)
            review_hash = receipt.get('review_sha256')
            if review_hash is not None:
                review = ReviewRecord.model_validate(self.archive.read(f'{directory}/review.json'))
                require(review.draft_sha256 == digest(draft) and digest(review) == review_hash
                        and review.execution.stage == 're_review', 'revision points to a different re-review')
            result[directory] = {'prior': prior, 'original': original, 'draft': draft,
                                 'edits': edits, 'checks': checks, 'status': receipt['status'], 'review_sha256': review_hash,
                                 'role': role}
        return result

    def _verify_revision_inputs(self):
        earlier_reviews = {digest(review): review for review in self.reviews if review.findings is not None}
        for role, (prior, original, followups) in self.revision_inputs.items():
            require(earlier_reviews.get(digest(prior)) == prior and digest(prior) in self.audit_scopes,
                    'Revision refers to an audit outside the verified history')
            first = self.roles[role]['record']['call_indices'][0]
            require(max(prior.execution.call_indices) < first, 'Revision precedes its source audit')
            findings = [*prior.findings, *prior.unresolved_prior_findings]
            for followup in followups:
                source = earlier_reviews.get(followup.source_review_sha256)
                row = self.revision_by_review.get(followup.source_review_sha256)
                require(source is not None and row is not None and max(source.execution.call_indices) < first
                        and followup.source_run_id == self.execution['run_id']
                        and followup.source_draft_sha256 == source.draft_sha256
                        and followup.finding in source.material_findings,
                        'carried Revision finding has no earlier verified audit')
                action = _unchanged_action_for_finding(followup.finding, original, row['draft'])
                require(action is not None and action.action_id == followup.target_action_id,
                        'carried Revision finding concerns a changed action')
                mapped = _finding_for_action(followup.finding, followup.target_action_id, original)
                if mapped is not None and mapped not in findings:
                    findings.append(mapped)
            if role not in self.requests:
                continue
            _, view = self.requests[role]
            binding = self.archive.read(f'{role}/references.json')
            labels = binding['targets']
            report = next((label for label, path in labels.items() if path == 'report'), '')
            require(re.fullmatch(r'T[0-9a-f]{10}\.report', report) is not None,
                    'Revision lacks its request-local draft references')
            draft = revision_view(original)
            targets, checks = self.audit_scopes[digest(prior)]
            referenced = {finding.target for finding in findings} | {item.target for item in draft.specialist_dispositions}
            refs = LocalReferences(self.specialists, targets, draft, revision=True, revision_prefix=report.removesuffix('report'),
                                   include_episode_responses=any(path in referenced for path in episode_response_targets(self.specialists)))
            opinions = refs.specialist_view(self.specialists)
            payload = {**view, 'draft_to_revise': refs.draft_view(draft), 'findings': refs.findings_view(findings),
                       'upstream_opinions': opinions, 'pharmacy_checks': refs.checks_view(checks),
                       'pharmacy_targets': refs.chair_pharmacy_view(targets, opinions)}
            recovery = CandidateRecovery('revise', DraftRevision, refs, payload, focused=True, local_revision=True)
            require(labels == refs.by_id and binding['run_id'] == self.execution['run_id']
                    and binding['draft_sha256'] == digest(original) and binding['prior_findings'] == recovery.findings
                    and view == recovery.revision_scope.request_view(recovery.contract.schema),
                    'actual Revision input differs from its paired audit, draft or pharmacy scope')

    def _verify_role_draft(self, draft, role):
        output = MDTDraft.model_validate(self.archive.read(f'{role}/output.json'))
        runtime = {'actions': {'__all__': {'pharmacy_match', 'pharmacy_review_status'}}}
        require(output.model_dump(exclude=runtime) == draft.model_dump(exclude=runtime),
                'canonical draft differs from its originating role output')

    def _review_history(self):
        if not self.report.decision:
            return []
        self.specialists = []
        for role, schema in SPECIALTY_MODELS.items():
            value, record = self.archive.role(role, schema)
            if record is not None:
                self.specialists.append(SpecialistRun(record=record, opinion=value))
        research = self.archive.read('drafts/research_review.json')
        reviews = [ReviewRecord.model_validate(row) for row in research['review_history']]
        for review in reviews:
            if review.findings is not None:
                self.verify_review(review)
        return reviews

    def _review_snapshot(self, review, directory, view, blind):
        if blind:
            return LocalReferences(draft=self.selected_draft), None, set(), set(), blind_audit_check
        revision = self.revision_by_review.get(digest(review)) if review.execution.stage == 're_review' else None
        if revision is None:
            require(review.execution.stage == 'evidence_auditor' and self.initial_draft is not None,
                    're-review is missing its originating revision receipt')
            draft = self.initial_draft
            delta = [PharmacyCheck.model_validate(row) for row in
                     self.archive.read('drafts/initial_pharmacy_delta_checks.json')]
        else:
            draft, delta = revision['draft'], revision['checks']
        require(digest(draft) == review.draft_sha256, 'auditor draft differs from the canonical stage snapshot')
        scope = self.archive.read(f'{directory}/audit_pharmacy_scope.json')
        require(digest(scope) == review.pharmacy_scope_sha256, 'audit pharmacy scope fingerprint changed')
        reconciliation = self.archive.read('roles/oncology_pharmacy/reconciliation.json')
        require(scope['targets'] == reconciliation['targets'] and scope['checks'] == reconciliation['checks']
                and scope['delta_checks'] == [check.model_dump(mode='json') for check in delta],
                'audit pharmacy scope differs from the corresponding reconciliation and delta')
        prior_delta = [check for role, row in self.roles.items()
                       if row['record']['stage'] == 'pharmacy_delta'
                       and max(row['record']['call_indices']) < min(review.execution.call_indices)
                       and row['record']['output_sha256'] is not None
                       for check in self.archive.read(f'{role}/output.json')['checks']]
        require(all(check in prior_delta for check in scope['delta_checks']),
                'audit pharmacy delta has no earlier accepted pharmacy output')
        self.review_deltas[digest(review)] = scope['delta_checks']
        targets = [PharmacyTarget.model_validate(row) for row in [*scope['targets'], *scope['delta_targets']]]
        checks = [PharmacyCheck.model_validate(row) for row in [*scope['checks'], *scope['delta_checks']]]
        require(draft.actions == action_statuses(draft.actions, targets, checks),
                'audited draft has a pharmacy overlay inconsistent with the paired checks')
        refs = LocalReferences(self.specialists, targets, draft, include_episode_responses=True)
        repeated = repeated_source_assertions(draft, self.specialists, include_episode_responses=True)
        corrected = (corrective_targets(draft) - repeated
                     - {row.target for row in draft.specialist_dispositions if row.source_status == 'unresolved'})
        require(view['draft'] == refs.draft_view(draft)
                and view['upstream_opinions'] == refs.specialist_view(self.specialists)
                and view['pharmacy_checks'] == refs.checks_view(checks)
                and view['pharmacy_targets'] == refs.pharmacy_view(targets)
                and view['eligible_pharmacy_action_ids'] == audit_eligible_actions(draft)
                and view['source_opinion_targets'] == sorted(refs.by_path[key] for key in corrected)
                and view['corrected_assertions_repeated_in_decision'] == sorted(refs.by_path[key] for key in repeated),
                'actual audit input has a different draft, upstream view or pharmacy scope')
        prior_findings = []
        if revision is not None:
            prior = revision['prior']
            require(digest(prior) in self.audit_scopes, 're-review is missing an earlier verified audit snapshot')
            prior_findings = [*prior.findings, *prior.unresolved_prior_findings]
            previous = prior_audit_view(revision['original'], prior_findings, self.specialists, refs, revision['edits'],
                                        pharmacy_targets=targets, prior_pharmacy=self.audit_scopes[digest(prior)],
                                        include_episode_responses=True)
            require(all(view.get(key) == value for key, value in previous.items()),
                    'actual re-review input has a different prior decision, findings, revision or pharmacy scope')
            carried = self.revision_inputs[revision['role']][2]
            expected_carried = [{'finding': item.finding.model_copy(update={
                'target': refs.action_labels.get(item.target_action_id, 'report')}).model_dump(mode='json')}
                                for item in carried]
            require(view.get('carried_review_findings', []) == expected_carried,
                    'actual re-review input differs from the carried findings of its revision')
        self.audit_scopes[digest(review)] = (targets, checks)
        return refs, revision, corrected, repeated, audit_output_check(draft, prior_findings)

    def verify_review(self, review, *, blind=False):
        record = review.execution
        checksum = self.execution['blind_review_sha256'] if blind else self.execution['review_sha256'].get(Run.review_key(record))
        require(review.run_id == self.execution['run_id'] and record.role == 'evidence_auditor'
                and record.model_dump(mode='json') in self.execution['stages']
                and record.stage in {'evidence_auditor', 're_review'}
                and digest(review) == checksum and record.draft_sha256 == review.draft_sha256
                and record.execution_status == 'completed' and review.findings is not None
                and any(i in self.verified_calls and self.calls[i - 1].status == 'completed'
                        and self.calls[i - 1].draft_sha256 == review.draft_sha256
                        and self.calls[i - 1].stage == record.stage for i in record.call_indices),
                'independent review is not paired to the exact draft and real model call')
        directory = next(key for key, row in self.roles.items() if row['record']['call_indices'] == record.call_indices)
        view = self.requests[directory][1]
        refs, revision, corrected, repeated, check = self._review_snapshot(review, directory, view, blind)
        tracked = AUDIT_METADATA in view
        if record.stage == 're_review':
            schema = MemoryReReviewOutput if tracked else ReReviewOutput
        else:
            schema = MemoryAuditorOutput if tracked else AuditorOutput
        focused = self.expected_config.upstream_interface == 'focused'
        recovery = CandidateRecovery(record.stage, schema, refs, view, validate=check, focused=focused)
        accepted = None
        first = self.dispatch_requests[record.call_indices[0]]['prompt']
        if blind:
            instruction = (PROMPTS / 'blind_audit.md').read_text(encoding='utf-8')
            require(record.stage == 'evidence_auditor'
                    and first == stage_prompt(instruction, view, 'evidence_auditor', focused=focused),
                    'blind evaluator did not use the common prompt')
        feedback = None
        for i in record.call_indices:
            call = self.calls[i - 1]
            if i not in self.dispatch_requests:
                continue
            request = self.dispatch_requests[i]
            repair = recovery.repair if call.operation == 'field_repair' else None
            if call.operation == 'field_repair':
                require(repair is not None and request['prompt'] == repair.prompt(first),
                        'auditor repair is missing its exact originating candidate and validation scope')
            elif blind and call.operation == 'regenerate':
                require(feedback is not None and request['prompt'] == regeneration_prompt(first, feedback),
                        'blind evaluator regeneration differs from the common prompt and bound validation feedback')
            schema_for_attempt = repair.schema if repair is not None else recovery.request_schema
            parameters = schema_for_attempt.model_json_schema()
            _compact_schema(parameters)
            require(request['schema'] == parameters, 'auditor wire schema differs from the allowed request snapshot')
            parsed = self.parsed_replies.get(i)
            if parsed is None:
                continue
            require(accepted is None, 'auditor continued dispatching after a fully accepted reply')
            feedback = structured_error(parsed, schema_for_attempt.__name__)
            if parsed.value is None:
                continue
            try:
                accepted = recovery.submit(parsed.value, repair=repair)
            except (OutputValidationError, ValidationError) as exc:
                feedback = validation_feedback(exc)
                continue
        output = self.archive.read(f'{directory}/output.json')
        require(accepted is not None and digest(accepted) == digest(output) == record.output_sha256,
                'effective auditor submission differs from its bound raw reply')
        violations = [item for item in self._recovery_violations if item['directory'] == directory]
        require(len(recovery.memory_violations) == len(violations)
                and all(recorded['paths'] == replayed['paths']
                        for recorded, replayed in zip(violations, recovery.memory_violations, strict=True)),
                'auditor memory reference violations differ from the bound raw replies')
        normalized = [item if item.scope != 'source_opinion' or item.target in corrected else
                      item.model_copy(update={'scope': 'decision'}) for item in accepted.findings]
        unresolved, verified = [], set()
        if revision is not None:
            audit = accepted.model_copy(update={'findings': normalized})
            prior = revision['prior']
            findings = [*prior.findings, *prior.unresolved_prior_findings]
            unresolved = unresolved_findings(revision['original'], revision['draft'], findings,
                                             audit, revision['edits'], repeated=repeated, verified=verified)
        effective = [finding for finding in normalized if not (finding.severity == 'minor' and finding in unresolved)]
        require(effective == review.findings
                and [finding for finding in unresolved if finding not in effective] == review.unresolved_prior_findings
                and sorted(verified) == review.resolved_prior_findings
                and getattr(accepted, 'memory_overtriggered_ids', None) == review.memory_overtriggered_ids
                and [aid for aid in accepted.confirmed_pharmacy_actions if aid in view.get('eligible_pharmacy_action_ids', ())]
                == review.confirmed_pharmacy_actions, 'review findings do not match the accepted auditor output')

    def _verify_audits(self, disable_auditor, single, blind):
        data = self.execution
        self.selected_review = next((review for review in self.reviews
                                     if digest(review) == data.get('selected_review_sha256') and review.findings is not None), None)
        initial = next((review for review in self.reviews if review.execution.stage == 'evidence_auditor'), None)
        if initial and initial.findings is not None:
            require(initial.draft_sha256 == data['initial_draft_sha256'] == digest(self.archive.read('drafts/initial.json')),
                    'initial audit does not match the initial draft')
            self.initial_review = initial
        if self.selected_review is not None:
            require(self.selected_review.draft_sha256 == self.report.selected_draft_sha256
                    and self.selected_review.execution.candidate_integrity == 'full'
                    and self.report.audit_findings == [*self.selected_review.findings, *self.selected_review.unresolved_prior_findings],
                    'published report references a different or partial review')
        else:
            require(data.get('selected_review_sha256') is None and self.report.review_status in {'unavailable', 'not_generated'},
                    'report marks an independent review as present without a matching receipt')
        if self.selected_draft is not None:
            confirmed = self.selected_review.confirmed_pharmacy_actions if self.selected_review is not None else []
            expected_decision = self.selected_draft.model_copy(update={
                'actions': audited_actions(self.selected_draft.actions, confirmed)})
            require(self.report.decision == expected_decision,
                    'published decision differs from the selected canonical draft and review')
        if blind:
            self.blind_review = ReviewRecord.model_validate(self.archive.read('evaluation/blind_review.json'))
            self.verify_review(self.blind_review, blind=True)
            require(self.blind_review.draft_sha256 == self.report.selected_draft_sha256
                    and self.blind_review.execution.candidate_integrity == 'full',
                    'blind review was made against a different or partial draft')
            directory = next((key for key, row in self.roles.items()
                              if row['record']['call_indices'] == self.blind_review.execution.call_indices), None)
            view = self.requests[directory][1]
            expected = blind_audit_view(self.selected_draft, LocalReferences(draft=self.selected_draft))
            require(set(view) == {'patient_spans', 'evidence', 'clinical_as_of', 'knowledge_cutoff', 'draft'}
                    and view['draft'] == expected and all(f.scope == 'decision' for f in self.blind_review.findings),
                    'blind evaluator did not receive the common selected-draft projection')
        auditor_calls = {i for i, call in enumerate(self.calls, 1) if call.stage in {'evidence_auditor', 're_review'}}
        if disable_auditor:
            allowed = set(self.blind_review.execution.call_indices) if self.blind_review else set()
            require(self.report.review_status == 'not_generated' and not data['review_sha256']
                    and auditor_calls == allowed and not self.reviews
                    and not any(call.stage == 'revise' for call in self.calls),
                    'disabled workflow used or claimed an independent review or revision')
        if single:
            synthesis = [call for call in self.calls if call.stage == 'orchestrator']
            require(len(synthesis) == 1
                    and 1 <= len(synthesis[0].transport_attempts) <= 1 + self.expected_config.max_transport_retries,
                    'single-model arm did not make exactly one synthesis dispatch')
            require(all(call.stage in {'orchestrator', 'evidence_auditor'} for call in self.calls),
                    'single-model arm used the multi-specialist pipeline')

    @property
    def strict_complete(self):
        complete = {row['record']['stage'] for row in self.roles.values()
                    if row['record']['execution_status'] in {'completed', 'not_applicable'}
                    and row['record']['candidate_integrity'] == 'full'}
        return (self.report.status == 'complete' and self.report.synthesis_mode == 'final'
                and self.report.chair_readiness is not None and self.report.chair_readiness.final_ready
                and self.selected_review is not None and set(INITIAL_STAGES) <= complete
                and not self.selected_draft.unresolved_items
                and all(row['record']['execution_status'] == 'completed' and row['record']['candidate_integrity'] == 'full'
                        for row in self.roles.values() if row['record']['stage'] == 'pharmacy_delta'))

    @property
    def findings(self):
        return self.selected_review.material_findings if self.selected_review is not None else None

    @property
    def initial_role_prompts(self):
        return {row['record']['stage']: self.requests[key][0] for key, row in self.roles.items()
                if key in self.requests and row['record']['stage'] in MEMORY_ROLES}


def no_reused_dispatches(runs):
    seen = set()
    for run in runs:
        require(seen.isdisjoint(run.completed_posts), 'provider completion was reused across independent runs')
        seen.update(run.completed_posts)


def summarize_runs(runs, *, blind=False):
    reviews = [(run.blind_review if blind else run.selected_review) for run in runs]
    matched = [review for review in reviews if review is not None]
    findings = [finding for review in matched for finding in review.material_findings]
    major = Counter(finding.category for finding in findings if finding.severity == 'major')
    critical = Counter(finding.category for finding in findings if finding.severity == 'critical')
    major_domain = Counter(finding.clinical_safety_domain for finding in findings if finding.severity == 'major')
    critical_domain = Counter(finding.clinical_safety_domain for finding in findings if finding.severity == 'critical')
    bm_domains = set(BM_CLINICAL_SAFETY_DOMAINS)
    assessed = all(run.overtrigger_assessed for run in runs)
    triggers = sum(len(run.injected) for run in runs)
    overtriggered = sum(len(run.overtriggered) for run in runs)
    out = {
        'cases': len(runs), 'cases_with_matched_reviews': len(matched),
        'major_findings_total': sum(major.values()), 'critical_findings_total': sum(critical.values()),
        'major_by_category': dict(major), 'critical_by_category': dict(critical),
        'major_by_safety_domain': dict(major_domain), 'critical_by_safety_domain': dict(critical_domain),
        'bm_clinical_safety_major_total': sum(v for k, v in major_domain.items() if k in bm_domains),
        'bm_clinical_safety_critical_total': sum(v for k, v in critical_domain.items() if k in bm_domains),
        'memory_ebm_violation_count': sum(run.violations for run in runs), 'memory_trigger_count': triggers,
        'memory_overtrigger_count': overtriggered if assessed else None,
        'memory_overtrigger_rate': (overtriggered / triggers if triggers else 0.0) if assessed else None,
        'strict_complete_rate': mean(run.strict_complete for run in runs),
        'first_pass_audit_rate': mean(run.initial_review is not None and not run.initial_review.material_findings
                                      for run in runs),
        'avg_revision_rounds': mean(sum(row['stage'] == 'revise' and bool(row['call_indices'])
                                       for row in run.execution['stages']) for run in runs),
        'median_wall_seconds': median(run.execution['elapsed_seconds'] for run in runs),
        'physical_api_calls': sum(run.real_api_calls for run in runs),
    }
    for key in ('input_tokens', 'output_tokens'):
        tokens = [getattr(call, key) for run in runs for call in run.calls if call.transport_attempts]
        confirmed = sum(value for value in tokens if value is not None)
        unknown = sum(value is None for value in tokens) + sum(
            max(sum(attempt.post_observed_or_uncertain for attempt in call.transport_attempts) - 1, 0)
            for run in runs for call in run.calls)
        out.update({f'total_{key}': None if unknown else confirmed,
                    f'confirmed_{key}': confirmed, f'unknown_{key}_requests': unknown})
    cached = [call.cached_tokens for run in runs for call in run.calls
              if call.transport_attempts and call.cached_tokens is not None]
    confirmed_cached = sum(cached)
    confirmed_in = out['confirmed_input_tokens']
    out.update({
        'confirmed_cached_tokens': confirmed_cached,
        'cache_hit_rate': (confirmed_cached / confirmed_in) if confirmed_in > 0 else 0.0,
    })
    return out
