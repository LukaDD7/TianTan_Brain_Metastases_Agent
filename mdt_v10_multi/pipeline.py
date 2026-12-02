from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field

from mdt_v10.boyue import BoyueProvider
from mdt_v10.llm import BudgetExhausted, LLMCallError, OutputValidationError, StructuredLLM
from mdt_v10.models import StrictModel
from mdt_v10.pipeline import _current_commit, atomic_write_text, parse_source_spans

from .budget import INITIAL_STAGES, INPUT_SEPARATOR, GlobalBudget, MultiConfig, StageBoyue, _token
from .decision import (DRAFT_SECTIONS, apply_revision, corrective_targets, repeated_source_assertions,
                       revision_problems, revision_view, unresolved_findings, validate_dispositions)
from .interface import LocalReferences
from .recovery import CandidateRecovery, LocalError, Problem
from .evidence import RunEvidence
from .pharmacy import (action_statuses, audited_actions, collect_targets, complete_checks, delta_targets,
                       supplement_reconciliation)
from .render import ROLE_NAMES, render_markdown
from .safety import (
    draft_has_unstructured_instruction, publish_specialist, restrict_actions, source_observations,
    validate_draft_structure,
)
from .models import (
    AssessmentItem, AuditorOutput, DraftRevision, Foundation, Local, MDTDraft, MDTReport, PharmacyDeltaOutput, Preparation,
    SpecialistSection, SpecialistStatus,
    ReReviewOutput, ReviewRecord, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun,
)

PROMPTS = Path(__file__).with_name('prompts')
LOGGER = logging.getLogger(__name__)
INLINE_REF = re.compile(r'(?<![A-Za-z0-9])([PE]\d{4})(?![A-Za-z0-9])')


def _json_value(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode='json')
    raise TypeError(type(value).__name__)


def compact(value):
    return value.model_dump(mode='json', exclude_defaults=True, exclude_none=True)


def digest(value):
    data = json.dumps(value, ensure_ascii=False, default=_json_value, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _source_hash():
    local = Path(__file__).parent
    baseline = local.parent / 'mdt_v10'
    files = [*local.glob('*.py'), *PROMPTS.rglob('*.md'), *baseline.glob('*.py'), baseline / 'guidelines.json']
    return digest({str(file.relative_to(local.parent)): hashlib.sha256(file.read_bytes()).hexdigest() for file in files})


def _write_json(path, value):
    data = json.dumps(value, indent=2, ensure_ascii=False, default=_json_value)
    atomic_write_text(path, data + '\n')


def validate_refs(value, patient_ids, evidence_ids):
    def visit(node):
        if isinstance(node, dict):
            for field, child in node.items():
                if field in {'p_refs', 'e_refs'}:
                    allowed = patient_ids if field == 'p_refs' else evidence_ids
                    if not isinstance(child, list) or any(not isinstance(ref, str) or ref not in allowed for ref in child):
                        raise OutputValidationError(f'{field} contains a reference outside the visible source view')
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)
        elif isinstance(node, str) and set(INLINE_REF.findall(node)) - (patient_ids | evidence_ids):
            raise OutputValidationError('inline reference outside the visible source view')

    visit(value.model_dump(mode='json') if isinstance(value, BaseModel) else value)


class RunResult(StrictModel):
    run_dir: Path
    report: MDTReport
    stages: list[RoleExecutionRecord] = Field(default_factory=list)
    model_requests: int
    tool_calls: int

    @property
    def exit_code(self):
        return {'complete': 0, 'restricted': 2, 'incomplete': 2}[self.report.status]


class Run:
    def __init__(self, config, output_root, provider, *, input_bytes, clinical_as_of, knowledge_cutoff):
        self.config = config
        self.started_at = _utc_now()
        self.input_sha256 = hashlib.sha256(input_bytes).hexdigest()
        self.clinical_as_of = self.checked_boundary(clinical_as_of)
        self.knowledge_cutoff = self.checked_boundary(knowledge_cutoff)
        self.spans = parse_source_spans(input_bytes.decode('utf-8'))
        self.stages = []
        self.active_stage = 'prepare'
        self.specialists = []
        self.provider = provider
        self.llm = StructuredLLM(provider, config)
        self.budget = GlobalBudget(config, self.checkpoint)
        self.llm.budget = self.budget
        self.budget.receipt = self.record_provider_receipt
        if isinstance(self.provider, StageBoyue):
            self.provider.ledger = self.budget
        self.evidence = []
        self.source_hash = _source_hash()
        self.git_commit = _current_commit()
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
        self.run_dir = output_root.resolve() / f'{stamp}_{uuid4().hex[:12]}'
        self.run_dir.mkdir(parents=True, mode=0o700)
        self.retrieval = RunEvidence(config, self.budget, knowledge_cutoff=self.knowledge_cutoff,
                                     clinical_as_of=self.clinical_as_of, spans=self.spans, save=self.write)
        self.pharmacy_targets = []
        self.delta_targets = []
        self.delta_checks = []
        self.delta_attempted = False
        self.reconciliation_checks = None
        self.review_digests = {}

    @staticmethod
    def checked_boundary(value):
        if value is not None and date.fromisoformat(value).isoformat() != value:
            raise ValueError('time boundaries must use YYYY-MM-DD')
        return value

    def write(self, name, value):
        _write_json(self.run_dir / name, value)

    def record_provider_receipt(self, call):
        raw = getattr(self.provider, 'responses', [])
        if not raw or raw[-1].get('stage') != call.stage or len(raw) == self._response_start:
            return
        self._response_start = len(raw)
        response = raw[-1].get('response') or {}
        arguments = raw[-1].get('wire_arguments')
        if arguments is None:
            arguments = raw[-1].get('assistant_text')
        if arguments is not None:
            call.wire_output_chars = len(arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False))
        if isinstance(response.get('id'), str):
            call.provider_request_id = response['id']
        usage = response.get('usage')
        usage = usage if isinstance(usage, dict) else {}
        if call.input_tokens is None:
            call.input_tokens = _token(usage, 'prompt_tokens')
        if call.output_tokens is None:
            call.output_tokens = _token(usage, 'completion_tokens')
        details = usage.get('completion_tokens_details')
        if isinstance(details, dict):
            for field in ('reasoning_tokens', 'text_tokens'):
                if getattr(call, field) is None:
                    setattr(call, field, _token(details, field))
        cost = usage.get('cost')
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost < float('inf'):
            call.provider_cost = cost
            currency = usage.get('currency')
            if isinstance(currency, str):
                call.provider_cost_currency = currency

    def checkpoint(self, status='running', **final):
        self.write('execution.json', {
            'run_id': self.run_dir.name, 'input_sha256': self.input_sha256,
            'commit': self.git_commit, 'source_sha256': self.source_hash,
            'configuration': self.config, 'status': status, 'started_at': self.started_at,
            'clinical_as_of': self.clinical_as_of, 'knowledge_cutoff': self.knowledge_cutoff,
            'elapsed_seconds': time.monotonic() - self.budget.started,
            'active_stage': self.active_stage if status == 'running' else None,
            'remaining_initial_stages': [stage for stage in INITIAL_STAGES
                                         if stage != self.active_stage and stage not in {row.stage for row in self.stages}],
            'stages': self.stages, 'model_calls': self.budget.calls, 'tool_operations': self.budget.tool_details,
            'review_sha256': self.review_digests,
            'observed_usage': self.budget.observed_usage(), 'resource_warnings': self.budget.warnings,
            'global_budget_used': self.budget.totals(),
            'regular_budget_used': self.budget.counts(), 'delta_budget_used': self.budget.counts(delta=True),
            'stop_reason': self.budget.tripped, **final,
        })

    def context(self, *, evidence=None):
        view = self.evidence if evidence is None else evidence
        return {
            'clinical_as_of': self.clinical_as_of, 'knowledge_cutoff': self.knowledge_cutoff,
            'patient_spans': [{'id': span.id, 'text': span.text} for span in self.spans],
            'evidence': [item.model_dump(mode='json', exclude={'retrieved_at', 'content_sha256'}, exclude_none=True)
                         for item in view],
        }

    def reserve_after(self, stage):
        if not self.config.bounded:
            return ()
        if stage == 'revise':
            return ('re_review', 're_review')
        if stage == 'pharmacy_delta':
            reviewer = 're_review' if any(record.stage == 'revise' for record in self.stages) else 'evidence_auditor'
            return (reviewer, reviewer)
        if stage not in INITIAL_STAGES:
            return ()
        remaining = INITIAL_STAGES[INITIAL_STAGES.index(stage) + 1:]
        extra = tuple(task for task in ('orchestrator', 'evidence_auditor') if task in remaining)
        if extra and self.budget.can_reserve((stage, *remaining, *extra)):
            return (*remaining, *extra)
        return remaining

    def skip(self, stage, role, reason):
        record = RoleExecutionRecord(role=role, stage=stage, execution_status='not_attempted', detail=reason, elapsed_seconds=0)
        self.write(f'roles/{stage}/record.json', record)
        self.stages.append(record)
        LOGGER.info('stage %s skipped: %s', stage, reason)
        self.checkpoint()
        return record

    def generate(self, stage, role, schema, prompt_file, payload, *, check=None, refs=None):
        first_call = len(self.budget.calls)
        wire_start = self._response_start = len(getattr(self.provider, 'responses', []))
        first_candidate = len(self.llm.candidates)
        p_refs = [row['id'] for row in payload['patient_spans']]
        e_refs = [row['id'] for row in payload['evidence']]
        patient_ids, evidence_ids = set(p_refs), set(e_refs)
        start = time.monotonic()
        prompt_hash = None
        output = None
        detail = None
        error_detail = None
        status = 'failed'
        interrupted = False
        self.active_stage = stage
        later = [name for name in INITIAL_STAGES if name != stage and name not in {row.stage for row in self.stages}]
        LOGGER.info('stage %s starting, upcoming=%s', stage, ','.join(later) or 'finalize or review if needed')

        def validate(value):
            validate_refs(value, patient_ids, evidence_ids)
            return check(value) if check else value

        refs = refs if refs is not None else LocalReferences()

        def before_request(request_model, current_prompt):
            wire_schema = request_model.model_json_schema()
            if isinstance(self.provider, StageBoyue):
                wire_schema = self.provider._body(request_model, current_prompt)['tools'][0]['function']['parameters']
            self.budget.schema_sha256 = hashlib.sha256(json.dumps(wire_schema, sort_keys=True).encode()).hexdigest()
            attempt = 1 + len(self.budget.calls) - first_call
            self.write(f'roles/{stage}/request_{attempt}.json', {'prompt': current_prompt, 'schema': wire_schema})

        recovery = CandidateRecovery(stage, schema, refs, payload,
                                     lambda raw: validate_refs(raw, patient_ids, evidence_ids), validate, before_request)

        try:
            instruction = (PROMPTS / prompt_file).read_text(encoding='utf-8')
            if isinstance(self.provider, StageBoyue):
                self.provider.stage = stage

            def make_prompt():
                return instruction + INPUT_SEPARATOR + json.dumps(payload, ensure_ascii=False, separators=(',', ':'))

            prompt = make_prompt()
            if self.config.bounded and stage == 'prepare' and isinstance(self.provider, StageBoyue):
                catalog = payload['available_guidelines']
                retry_input_limit = self.config.input_limit(stage, self.budget.length_retry_output_limit(stage))
                # The logical retry reuses the patient record and can add validation feedback.
                while catalog and self.provider.estimate_input_tokens(response_model=schema, prompt=prompt) > retry_input_limit - 512:
                    catalog.pop()
                    prompt = make_prompt()
            prompt_hash = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
            wire_schema = schema.model_json_schema()
            if isinstance(self.provider, StageBoyue):
                wire_schema = self.provider._body(schema, prompt)['tools'][0]['function']['parameters']
            self.budget.start_stage(stage, wire_schema, self.reserve_after(stage), draft_sha256=payload.get('draft_sha256'))
            if refs.by_id:
                self.write(f'roles/{stage}/references.json', {
                    'run_id': self.run_dir.name, 'input_sha256': self.input_sha256, 'stage': stage,
                    'draft_sha256': payload.get('draft_sha256'), 'view_sha256': digest(payload),
                    'specialist_output_hashes': {r.record.role: r.record.output_sha256 for r in refs.specialists},
                    'targets': refs.by_id, 'prior_findings': recovery.findings})
            output = self.llm.generate(stage=stage, response_model=schema, prompt=prompt, recovery=recovery)
            self.last_submission = recovery.accepted_input
            if isinstance(output, MDTDraft) and recovery.isolated:
                output = output.model_copy(update={'unresolved_items': [*output.unresolved_items, *recovery.isolated]})
            status = getattr(output, 'execution_status', 'completed')
        except BudgetExhausted as exc:
            status = 'not_attempted' if first_call == len(self.budget.calls) else 'failed'
            detail = str(exc) if self.budget.pending is None else 'provider dispatch did not return a usable result'
            error_detail = str(exc)
        except (LLMCallError, UnicodeError) as exc:
            detail = ('模型输出或请求失败，参见本地执行记录。' if len(self.budget.calls) > first_call
                      else '请求配置或角色提示不可用。')
            error_detail = f'{type(exc).__name__}: {exc}'
        except KeyboardInterrupt:
            interrupted = True
            detail = error_detail = '运行由操作者取消。'
        finally:
            if self.budget.pending is not None:
                self.budget.record(stage=stage, estimated=self.budget.pending.estimated_input_tokens,
                                   started=start, error='operator cancelled' if interrupted else
                                   'dispatch did not return a usable result')
        record = RoleExecutionRecord(
            role=role, stage=stage, execution_status=status, detail=detail,
            elapsed_seconds=time.monotonic() - start,
            input_sha256=self.budget.calls[first_call].prompt_sha256 if len(self.budget.calls) > first_call else prompt_hash,
            output_sha256=digest(output) if output is not None else None, draft_sha256=payload.get('draft_sha256'),
            output_chars=len(output.model_dump_json()) if output is not None else None,
            call_indices=list(range(first_call + 1, len(self.budget.calls) + 1)), p_refs=p_refs, e_refs=e_refs,
            isolated_items=recovery.isolated if output is not None else [],
            candidate_integrity=('partial' if recovery.isolated else 'full') if output is not None else None,
        )
        self.stages.append(record)
        role_dir = f'roles/{stage}'
        try:
            if error_detail:
                self.write(f'{role_dir}/error.json', {'error': error_detail})
            self.write(f'{role_dir}/candidates.json', self.llm.candidates[first_candidate:])
            if isinstance(self.provider, StageBoyue):
                replies = self.provider.responses[wire_start:]
                self.write(f'{role_dir}/provider_outputs.json', replies)
            if output is not None:
                self.write(f'{role_dir}/output.json', output)
            self.write(f'{role_dir}/record.json', record)
        except KeyboardInterrupt:
            record.execution_status = 'failed'
            record.detail = '操作者取消，角色产物可能未写完。'
            self.write(f'{role_dir}/record.json', record)
            raise
        self.checkpoint()
        LOGGER.info('stage %s %s requests=%s output_chars=%s seconds=%.1f', stage, status,
                    len(record.call_indices), record.output_chars, record.elapsed_seconds)
        if interrupted:
            raise KeyboardInterrupt
        return output, record

    def prepare(self):
        self.budget.reserve = self.reserve_after('prepare')
        catalog = self.retrieval.load_catalog()
        payload = {**self.context(), 'available_guidelines': [
            {'corpus_id': row['corpus_id'], 'title': row['title']} for row in catalog
        ]}
        def check(preparation):
            return self.retrieval.validate_preparation(preparation, visible_catalog=payload['available_guidelines'])

        output, _ = self.generate('prepare', 'prepare', Preparation, 'prepare.md', payload, check=check)
        return output or Preparation(limitations=['自动准备不可用，后续角色以原始病历为依据。'])

    def specialist(self, role, prepared, upstream):
        evidence = self.retrieval.view(role, upstream)
        refs = LocalReferences(upstream, self.pharmacy_targets if role == 'oncology_pharmacy' else ())
        payload = {**self.context(evidence=evidence), 'role': role,
                   'upstream_isolated_items': self.non_specialist_isolations(),
                   'prepared': compact(prepared.model_copy(update={'evidence_tasks': []})),
                   'upstream_opinions': refs.specialist_view(upstream), 'retrieval_coverage': self.retrieval.coverage(role)}

        def check(output):
            output.proposed_actions = action_statuses(output.proposed_actions, (), ())
            if role == 'oncology_pharmacy' and self.pharmacy_targets and output.execution_status == 'not_applicable':
                raise OutputValidationError('pharmacy must assess the supplied medications or procedure targets')
            if role == 'oncology_pharmacy' and output.execution_status == 'completed':
                details = output.specialty_details
                details.checks = complete_checks(details.checks, self.pharmacy_targets, {item.id: item for item in evidence},
                                                 field=('specialty_details', 'checks'))
            return output

        if role == 'oncology_pharmacy':
            payload['pharmacy_targets'] = refs.pharmacy_view(self.pharmacy_targets)
        output, record = self.generate(role, role, SPECIALTY_MODELS[role], f'roles/{role}.md', payload, check=check, refs=refs)
        self.specialists.append(SpecialistRun(record=record, opinion=output))

    def pharmacy_coverage(self):
        opinion = next((run.opinion for run in self.specialists if run.record.role == 'oncology_pharmacy'), None)
        checks = opinion.specialty_details.checks if opinion and opinion.execution_status == 'completed' else []
        if self.reconciliation_checks is not None:
            checks = self.reconciliation_checks
        return [*self.pharmacy_targets, *self.delta_targets], [*checks, *self.delta_checks]

    def chair(self, prepared, *, previous=None, findings=(), historical=False):
        stage = 'orchestrator' if previous is None else 'revise'
        targets, checks = self.pharmacy_coverage()
        original = revision_view(MDTDraft.model_validate(previous)) if previous is not None else None
        refs = LocalReferences(self.specialists, targets, original)
        payload = {**self.context(), 'prepare_limitations': prepared.limitations,
                   'upstream_opinions': refs.specialist_view(self.specialists),
                   'pharmacy_checks': refs.checks_view(checks),
                   'pharmacy_targets': refs.pharmacy_view(targets),
                   'upstream_isolated_items': self.non_specialist_isolations()}
        schema, prompt = MDTDraft, 'orchestrator.md'
        if previous is not None:
            historical = historical or isinstance(previous, dict)
            schema, prompt = DraftRevision, 'revise.md'
            payload.update(draft_to_revise=refs.draft_view(original), draft_sha256=digest(previous),
                           original_section_counts={section: len(getattr(original, section)) for section in DRAFT_SECTIONS},
                           original_action_indices={action.action_id: i for i, action in enumerate(original.actions)},
                           findings=refs.findings_view(findings))
            if historical:
                payload['historical_input'] = '旧稿已有行动分配了本报告内 ID。补齐旧时序的行动链接，优先保留有效行动。'

        def check(value):
            if original is not None:
                indices = [i for field in DRAFT_SECTIONS for edit in getattr(value, field) for i in edit.finding_indices]
                if any(i >= len(findings) for i in [*indices, *value.no_action_reason_finding_indices]):
                    raise OutputValidationError('edit finding_indices must refer to the supplied initial findings')
                if value.no_action_reason_finding_indices and not value.no_action_reason:
                    raise OutputValidationError('link findings to the actual replacement no_action_reason')
            draft = apply_revision(original, value) if original is not None else value
            try:
                validate_dispositions(draft, self.specialists)
                validate_draft_structure(draft)
            except LocalError as exc:
                if original is None:
                    raise
                raise LocalError(*revision_problems(original, value, exc.problems)) from exc
            validate_refs(draft, {span.id for span in self.spans}, {item.id for item in self.evidence})
            fresh_ids = {edit.replacement.action_id for edit in value.actions
                         if edit.replacement and edit.replacement.pharmacy_change} if original is not None else set()
            draft.actions = action_statuses(draft.actions, targets, checks, fresh_ids=fresh_ids)
            return draft

        draft, _ = self.generate(stage, 'orchestrator', schema, prompt, payload, check=check, refs=refs)
        if draft and previous is not None:
            self.write('drafts/revision_edits.json', self.last_submission)
        return draft

    def non_specialist_isolations(self):
        return [item.model_dump(mode='json') for record in self.stages
                if record.stage in ('prepare', 'pharmacy_delta') for item in record.isolated_items]

    def review_changes(self, draft):
        if draft is None or self.delta_attempted:
            return draft
        targets = delta_targets(draft.actions, self.pharmacy_targets, owner='chair_delta')
        if not targets:
            return draft
        if not self.config.allow_pharmacy_delta:
            self.skip('pharmacy_delta', 'oncology_pharmacy', '已关闭单次变更组件复核。')
            self.delta_attempted = True
            return draft
        self.delta_attempted = True
        self.delta_targets = targets
        refs = LocalReferences(self.specialists, [*self.pharmacy_targets, *targets], draft)
        payload = {**self.context(), 'draft_sha256': digest(draft),
                   'pharmacy_targets': refs.pharmacy_view(targets),
                   'draft_actions': refs.draft_view(draft)['actions'],
                   'upstream_opinions': refs.specialist_view(self.specialists)}

        def check(output):
            output.checks = complete_checks(output.checks, targets, {item.id: item for item in self.evidence})
            return output

        output, _ = self.generate('pharmacy_delta', 'oncology_pharmacy', PharmacyDeltaOutput,
                                  'pharmacy_delta.md', payload, check=check, refs=refs)
        if not output:
            return draft
        self.delta_checks = output.checks
        coverage, checks = self.pharmacy_coverage()
        return draft.model_copy(update={'actions': action_statuses(list(draft.actions), coverage, checks)})

    def audit_inputs(self, draft, *, initial=None, prior=None, edits=None):
        """Build the visible review snapshot and its validator without dispatching or certifying a review."""
        repeated = repeated_source_assertions(draft, self.specialists)
        corrected = corrective_targets(draft) - repeated
        action_ids = {action.action_id for action in draft.actions}
        eligible = [action.action_id for action in draft.actions if action.pharmacy_match
                    and action.pharmacy_match.status in {'conditional', 'reviewed'}]
        identifier = digest(draft)
        pharmacy_targets, checks = self.pharmacy_coverage()
        refs = LocalReferences(self.specialists, pharmacy_targets, draft)
        payload = {**self.context(), 'draft': refs.draft_view(draft), 'draft_sha256': identifier,
                   'upstream_isolated_items': self.non_specialist_isolations(),
                   'upstream_opinions': refs.specialist_view(self.specialists),
                   'source_opinion_targets': sorted(refs.by_path[k] for k in corrected), 'eligible_pharmacy_action_ids': eligible,
                   'corrected_assertions_repeated_in_decision': sorted(refs.by_path[k] for k in repeated),
                   'pharmacy_targets': refs.pharmacy_view(pharmacy_targets),
                   'pharmacy_checks': refs.checks_view(checks)}
        prior_findings = [*prior.findings, *prior.unresolved_prior_findings] if prior else []
        if prior is not None:
            if digest(initial) != prior.draft_sha256:
                raise ValueError('prior review does not correspond to the supplied original draft')
            prior_draft = MDTDraft.model_validate(initial)
            prior_refs = LocalReferences(self.specialists, pharmacy_targets, prior_draft, prior=True)
            payload['prior_findings'] = prior_refs.findings_view(prior_findings)
            payload['prior_draft_sha256'] = prior.draft_sha256
            payload['prior_draft'] = prior_refs.draft_view(prior_draft)
            if edits is not None:
                payload['revision_edits'] = prior_refs.edits_view(edits)

        def check(output):
            confirmed = output.confirmed_pharmacy_actions
            if len(set(confirmed)) != len(confirmed) or not set(confirmed) <= action_ids:
                raise LocalError(Problem(('confirmed_pharmacy_actions',), f'use distinct eligible action IDs from {eligible}', list[str]))
            if isinstance(output, ReReviewOutput):
                resolved = output.resolved_prior_findings
                if len(set(resolved)) != len(resolved) or not set(resolved) <= set(range(len(prior_findings))):
                    raise OutputValidationError('resolved_prior_findings must use unique indices from prior_findings')
            return output

        return payload, refs, check

    def audit(self, draft, *, initial=None, prior=None, edits=None):
        if (initial is None) != (prior is None) or (prior is not None and not self.audit_matches(initial, prior)):
            raise ValueError('re-review requires the independently reviewed original from this run')
        stage = 'evidence_auditor' if initial is None else 're_review'
        if draft is None:
            self.skip(stage, 'evidence_auditor', '没有生成可审核的主席稿。')
            return None
        schema = AuditorOutput if initial is None else ReReviewOutput
        payload, refs, check = self.audit_inputs(draft, initial=initial, prior=prior, edits=edits)
        result, record = self.generate(stage, 'evidence_auditor', schema, 'evidence_auditor.md', payload, check=check, refs=refs)
        # Retain the submitted opinion in roles/. Apply only verifiable bindings to the effective review.
        corrected = {refs.by_id[key] for key in payload['source_opinion_targets']}
        repeated = {refs.by_id[key] for key in payload['corrected_assertions_repeated_in_decision']}
        eligible = payload['eligible_pharmacy_action_ids']
        prior_findings = [*prior.findings, *prior.unresolved_prior_findings] if prior else []
        notes = []
        if result:
            findings = list(result.findings)
            for index, finding in enumerate(findings):
                if finding.scope == 'source_opinion' and finding.target not in corrected:
                    findings[index] = finding.model_copy(update={'scope': 'decision'})
                    reason = ('原意见的完整陈述仍逐字出现在有效综合稿中' if finding.target in repeated
                              else '所指条目缺少有来源的主席纠正或不采纳记录')
                    notes.append(f'第 {index + 1} 条原报为原始专科意见问题。{reason}，本稿仍按有效决策问题审阅。')
            unsupported = [aid for aid in result.confirmed_pharmacy_actions if aid not in eligible]
            if unsupported:
                notes.append('药学确认缺少可继承的核对记录，相关行动仍按原核对状态展示。涉及 ' + '、'.join(unsupported))
            result = result.model_copy(update={'findings': findings, 'confirmed_pharmacy_actions': [
                aid for aid in result.confirmed_pharmacy_actions if aid in eligible]})
        unresolved = unresolved_findings(MDTDraft.model_validate(initial), draft, prior_findings, result, edits,
                                         repeated=repeated) if prior else []
        review = ReviewRecord(run_id=self.run_dir.name, draft_sha256=payload['draft_sha256'],
                            execution=record, findings=result.findings if result else [],
                            verification_notes=notes,
                            unresolved_prior_findings=unresolved,
                            confirmed_pharmacy_actions=result.confirmed_pharmacy_actions if result else [],
                            resolved_prior_findings=result.resolved_prior_findings if isinstance(result, ReReviewOutput) else [])
        if result is not None:
            self.review_digests[stage] = digest(review)
        return review

    def revise_once(self, prepared, initial, review):
        if not (self.audit_matches(initial, review) and review.material_findings):
            return initial, review
        can_revise = self.config.allow_revision and any(item.repairable_with_current_sources for item in review.material_findings)
        if not can_revise or not self.budget.can_reserve(('revise', 'revise', 're_review', 're_review')):
            self.skip('revise', 'orchestrator', '本轮修订条件或修订与重审的预留预算不足。')
            return initial, review
        revision = self.chair(prepared, previous=initial, findings=review.findings)
        if revision is None:
            self.skip('re_review', 'evidence_auditor', '修订未产生有效稿件。')
            return initial, review
        initial_delta = self.delta_targets, self.delta_checks
        revision = self.review_changes(revision)
        self.write('drafts/revision.json', revision)
        edits = DraftRevision.model_validate_json((self.run_dir / 'drafts/revision_edits.json').read_text(encoding='utf-8'))
        reassessment = self.audit(revision, initial=initial, prior=review, edits=edits)
        self.write('drafts/revision_review.json', reassessment)
        if reassessment.execution.execution_status == 'completed':
            return revision, reassessment
        self.delta_targets, self.delta_checks = initial_delta
        return initial, review

    def audit_matches(self, draft, review):
        if draft is None or review is None:
            return False
        identifier = digest(draft)
        record = review.execution
        if (record.role != 'evidence_auditor' or record.stage not in {'evidence_auditor', 're_review'}
                or record.execution_status != 'completed' or record.draft_sha256 != identifier
                or review.draft_sha256 != identifier or review.run_id != self.run_dir.name
                or self.review_digests.get(record.stage) != digest(review)):
            return False
        return any(1 <= index <= len(self.budget.calls)
                   and self.budget.calls[index - 1].stage == record.stage
                   and self.budget.calls[index - 1].draft_sha256 == identifier
                   and self.budget.calls[index - 1].status == 'completed' for index in record.call_indices)

    def finalize(self, prepared, draft, review):
        affected = {run.record.role for run in self.specialists if run.record.execution_status in {'failed', 'not_attempted'}}
        preparation_failed = self.stages[0].execution_status != 'completed'
        incomplete = bool(affected or preparation_failed or draft is None)
        limitations = []
        if affected:
            names = '、'.join(ROLE_NAMES[role] for role in sorted(affected))
            limitations.append(f'缺少{names}评估。依赖这些意见的判断需相应科室复核。')
        if preparation_failed:
            limitations.append('自动准备失败。患者资料由原始病历和各科观察核对。')
        if draft is None:
            limitations.append('主席稿未生成。综合优先级与治疗时序由 MDT 团队核查。')
        reviewed = self.audit_matches(draft, review)
        material = review.material_findings if reviewed else []
        confirmed = review.confirmed_pharmacy_actions if reviewed else []
        if draft and not reviewed:
            limitations.append('独立证据审阅不可用。综合行动需要临床团队另行核查。')
        if material:
            for finding in material:
                limitations.append(f'独立审核保留重要问题（{finding.target}，{finding.category}）。相关临床解释和行动待对应专科核查。')
        if not self.evidence:
            limitations.append('本次取证未登记可用外部原文。相关疗效、安全及参数需要补证。')
        evidence_by_id = {item.id: item for item in self.evidence}
        isolated = [item for record in self.stages if record.stage in (*SPECIALTY_MODELS, 'prepare', 'pharmacy_delta')
                    for item in record.isolated_items]
        if draft:
            isolated.extend(draft.unresolved_items)
        if isolated:
            limitations.append(f'有 {len(isolated)} 个未核实的隔离条目，独审及各科需结合原件核查。')
        safe = reviewed and not material and not incomplete and not isolated
        patient = {span.id: span.text for span in self.spans}
        timeline = draft.timeline if safe else source_observations(prepared.patient_findings, patient)
        reviewed_draft = draft.model_copy(update={'actions': audited_actions(draft.actions, confirmed)}) if draft else None
        decision = None
        if safe:
            actions = restrict_actions(reviewed_draft.actions, evidence_by_id, self.clinical_as_of)
            withheld = len(actions) != len(draft.actions) or draft_has_unstructured_instruction(draft)
            if withheld:
                limitations.append('部分行动的证据、患者前提或药学覆盖尚未充分。报告暂缓呈现相应行动和综合时序。')
            if withheld:
                timeline = source_observations(draft.timeline, patient)
                if actions:
                    summary = AssessmentItem(statement='临床状态请核对患者原文。', p_refs=[self.spans[0].id])
                    decision = MDTDraft(current_status=[summary], timeline=timeline, actions=actions)
            else:
                decision = reviewed_draft
                limitations.extend(prepared.limitations)
        else:
            withheld = bool(draft and draft.actions)
        evidence_limited = not self.evidence and bool(draft and draft.actions)
        status = 'incomplete' if incomplete else 'restricted' if not safe or withheld or evidence_limited else 'complete'
        if draft is None:
            review_status = 'not_generated'
        elif not reviewed:
            review_status = 'unavailable'
        elif material:
            review_status = 'major_findings'
        else:
            review_status = 'reviewed'
        dates = [item.observation_date for item in timeline if item.date_precision == 'day']
        corrected_roles = {target.split('/')[1] for target in corrective_targets(draft)} if draft else set()
        specialists = [publish_specialist(run, withheld=not safe or withheld, patient=patient,
                                         corrected=run.record.role in corrected_roles)
                       for run in self.specialists]
        report = MDTReport(
            status=status, input_sha256=self.input_sha256, clinical_as_of=self.clinical_as_of,
            knowledge_cutoff=self.knowledge_cutoff, patient_sources=self.spans, timeline=timeline,
            last_observation_date=max(dates, default=None), evidence=self.evidence, specialists=specialists,
            limitations=limitations, review_status=review_status, decision=decision,
            specialist_dispositions=draft.specialist_dispositions if safe and not withheld else [],
            selected_draft_sha256=digest(draft) if draft else None,
        )
        if draft or self.specialists:
            full_specialists = [SpecialistSection(record=SpecialistStatus(role=run.record.role,
                                execution_status=run.record.execution_status), opinion=run.opinion) for run in self.specialists]
            folder = self.run_dir / 'drafts'
            history = [ReviewRecord.model_validate_json(path.read_bytes())
                       for filename in ('initial_review.json', 'revision_review.json')
                       if (path := folder / filename).is_file()]
            edits = (DraftRevision.model_validate_json((folder / 'revision_edits.json').read_bytes())
                     if (folder / 'revision_edits.json').is_file() else None)
            original = MDTDraft.model_validate_json((folder / 'initial.json').read_bytes()) if edits else None
            research = report.model_copy(update={
                'decision': reviewed_draft, 'specialists': full_specialists,
                'specialist_dispositions': draft.specialist_dispositions if draft else [],
                'isolated_items': isolated,
                'pharmacy_delta_checks': self.delta_checks,
                'audit_findings': [*review.findings, *review.unresolved_prior_findings] if reviewed else [],
                'review_history': history, 'revision_edits': edits,
                'selected_review_stage': review.execution.stage if reviewed else None,
            })
            self.write('drafts/research_review.json', research)
            atomic_write_text(self.run_dir / 'drafts/research_review.md',
                              render_markdown(research, research=True, initial=original, revision_edits=edits))
        self.write('report.json', report)
        atomic_write_text(self.run_dir / 'report.md', render_markdown(report))
        self.checkpoint(status, finished_at=_utc_now(), report_sha256=digest(report),
                        selected_draft_sha256=report.selected_draft_sha256, review_status=review_status)
        return RunResult(run_dir=self.run_dir, report=report, stages=self.stages, model_requests=len(self.budget.calls),
                         tool_calls=len(self.budget.tool_operations))

    def execute(self):
        self.checkpoint()
        self.write('sources/patient.json', self.spans)
        prepared = self.prepare()
        tasks = prepared.evidence_tasks
        self.retrieval.retrieve('prepare', ('shared',), tasks)
        self.active_stage = 'imaging'
        self.retrieval.retrieve('imaging', Foundation, tasks)
        for role in Foundation:
            self.specialist(role, prepared, ())
        foundation = tuple(self.specialists)
        self.active_stage = 'neurosurgery'
        self.retrieval.retrieve('neurosurgery', Local, tasks)
        for role in Local:
            self.specialist(role, prepared, foundation)
        self.pharmacy_targets = collect_targets(prepared, self.specialists)
        self.active_stage = 'oncology_pharmacy'
        self.retrieval.labels(self.pharmacy_targets)
        self.retrieval.retrieve('oncology_pharmacy', ('oncology_pharmacy',), tasks)
        self.specialist('oncology_pharmacy', prepared, tuple(self.specialists))
        pharmacist = self.specialists[-1].opinion
        missing_upstream = any(r.role in {'prepare', 'primary_oncology'} and r.execution_status != 'completed'
                               for r in self.stages)
        if pharmacist and pharmacist.execution_status == 'completed' and missing_upstream:
            self.pharmacy_targets, self.reconciliation_checks = supplement_reconciliation(
                prepared, self.specialists[:-1], pharmacist.specialty_details, self.pharmacy_targets,
                {item.id: item for item in self.retrieval.view('oncology_pharmacy', self.specialists[:-1])})
        self.write('roles/oncology_pharmacy/reconciliation.json', {'targets': self.pharmacy_targets,
                   'checks': self.pharmacy_coverage()[1], 'upstream_missing': missing_upstream})
        self.evidence = self.retrieval.freeze()
        self.write('sources/evidence.json', self.evidence)
        initial = self.review_changes(self.chair(prepared))
        if initial:
            self.write('drafts/initial.json', initial)
        initial_review = self.audit(initial)
        if initial_review:
            self.write('drafts/initial_review.json', initial_review)
        draft, review = self.revise_once(prepared, initial, initial_review)
        return self.finalize(prepared, draft, review)

    def abort(self, status, error):
        # Preserve partial publication locally and leave the default filenames
        # available only for a run with a final execution receipt.
        for name in ('report.json', 'report.md'):
            path = self.run_dir / name
            if path.exists():
                path.replace(self.run_dir / f'unfinalized_{name}')
        self.checkpoint(status, finished_at=_utc_now(), error=error)


def run_mdt(input_bytes: bytes, config: MultiConfig, *, output_root: Path, provider=None,
            clinical_as_of=None, knowledge_cutoff=None):
    if provider is None:
        if config.provider != 'boyue':
            raise ValueError('test configuration requires an explicit test provider')
        provider = StageBoyue(config)
    if isinstance(provider, BoyueProvider) and not isinstance(provider, StageBoyue):
        raise ValueError('V10.1 requires its stage-limited Boyue adapter')
    if isinstance(provider, StageBoyue) and provider.config != config:
        raise ValueError('provider configuration must match the run budget configuration')
    if getattr(provider, 'test_only', False) and config.provider != 'fake':
        raise ValueError('a test provider requires explicit fake configuration')
    run = Run(config, output_root, provider, input_bytes=input_bytes, clinical_as_of=clinical_as_of,
              knowledge_cutoff=knowledge_cutoff)
    try:
        return run.execute()
    except KeyboardInterrupt:
        run.abort('cancelled', 'operator cancelled')
        raise
    except Exception as exc:
        try:
            run.abort('failed', f'{type(exc).__name__}: {exc}')
        except OSError:
            LOGGER.error('could not save the final failure receipt')
        raise
