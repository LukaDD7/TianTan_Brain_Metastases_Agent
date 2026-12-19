from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import date, datetime, timezone
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel, Field

from mdt_v10.boyue import BoyueProvider, LIVE_PROVIDERS
from mdt_v10.llm import BudgetExhausted, LLMCallError, OutputValidationError, StructuredLLM
from mdt_v10.models import StrictModel
from mdt_v10.pipeline import _current_commit, atomic_write_text, parse_source_spans

from .budget import INITIAL_STAGES, INPUT_SEPARATOR, MINIMAX_M4, GlobalBudget, MultiConfig, StageBoyue, _token
from .chair_assembly import disputed_observation
from .decision import (DRAFT_SECTIONS, apply_revision, corrective_targets, episode_response_targets, finding_issue_keys,
                       finding_topics, repeated_source_assertions, revision_problems, revision_row_keys, revision_view,
                       specialist_object, unresolved_findings, validate_dispositions)
from .interface import LocalReferences, finding_id
from .memory.case_rag import load_index, retrieve as retrieve_cases
from .memory.cohort import verify_seal
from .memory.guardrails import load_memory_pack
from .memory.injector import (AUDIT_INSTRUCTION, AUDIT_METADATA, CASE_RAG, CHECKLIST, CHECKLIST_NOTICE,
                              RAG_NOTICE, reminder, triggered_entries)
from .memory.schema import MEMORY_ROLES
from .contract import attached_sources
from .fields import (PROMPT_FIELDS, SCOPED_REVISION_INPUT, SCOPED_RE_REVIEW_INPUT, evidence_handoff,
                     evidence_planner_view, handoff_dump)
from .recovery import CandidateRecovery
from .chair_schema import ChairSynthesis
from .projection import label_chair_judgments, project_chair_context
from .validation import LocalError, Problem, validate_refs
from .evidence import RunEvidence
from .pharmacy import (action_statuses, action_targets, audited_actions, bind_delta_isolations, collect_targets,
                       complete_checks, delta_targets, reconciliation_limitations, same_delta_scope, selected_delta_checks,
                       supplement_reconciliation)
from .render import ROLE_NAMES, render_markdown
from .scoped_revision import is_revision_finding
from .safety import (
    assess_chair_readiness, unresolved_draft_sources, validate_draft_structure,
)
from .transport import TransportFailure, body_tool_spec
from .models import (
    AssessmentItem, AuditorOutput, ChairDraft, ClinicalRoles, DraftRevision, EvidencePlan, Foundation, Local, MDTDraft, MDTReport,
    MedicationCoverage, MemoryAuditorOutput, MemoryReReviewOutput, PatientFinding, PharmacyDeltaOutput, Preparation, ReviewFollowup, SpecialistSection, SpecialistStatus,
    ReReviewOutput, ReviewRecord, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun, TreatmentEpisode,
)

PROMPTS = Path(__file__).with_name('prompts')
LOGGER = logging.getLogger(__name__)
PREPARATION_UNAVAILABLE = '自动准备不可用，后续角色以原始病历为依据。'
REVISION_NOT_NEEDED = '同稿审核没有可进入修订的决策问题。'
EXPOSURE_LIMITATION = '实际用药暴露范围仍待核对。涉及用药启停或围操作的决策须先完成用药对账。'
SOURCE_FACTS = (
    'P 是患者原始记录，可能相互矛盾或缺失。E 是外部证据，须核实其对本病例和拟议路径的适用性。'
    'Prepare、专科意见 S 和药学目标 RX 是可核实的线索。对改变本专业判断的内容，回查原始 P/E，'
    '写明自己的结论、依据和待核条件。发现上游表述与原始记录冲突时，在专业意见及相应结构化字段中纠正。'
    '区分病历事实、推断和资料缺失。阴性须有结果和适用标本，确认未做须有病历明载。'
    '按病灶区室、对照检查和每项干预的独立时点解释疗效。按原始记录区分已给药、现用状态和计划。'
    '历史测量、给药、照射及派生量写入有来源的观察或评估，派生值交代计算依据。'
    '样本量及 OS、PFS、DOR 等研究结果写入证据解释。'
    '行动是供医生评估的候选管理建议，含信息获取、条件性治疗与暂缓。按各自的成分、途径或操作交接前提。'
    '接口提供 parameters 且确需拟执行量值时，保留适用证据支持的原单位和区间。'
    '量值待定时写明核对资料及其影响的决策。'
)


def _review_finding_signature(finding, draft):
    target = finding.target
    parts = target.split('/')
    if len(parts) == 2 and parts[0] == 'actions':
        token = parts[1]
        if token.isdecimal():
            position = int(token)
            action = draft.actions[position] if position < len(draft.actions) else None
        else:
            action = next((item for item in draft.actions if item.action_id == token), None)
        if action is not None and action.action_id:
            target = ('actions', action.action_id)
    return (target, finding.severity, finding.scope, finding.category,
            ' '.join(finding.required_change.split()), frozenset(finding.p_refs),
            frozenset(finding.e_refs))


def _action_for_finding(finding, draft):
    parts = finding.target.split('/')
    if len(parts) != 2 or parts[0] != 'actions':
        return None

    token = parts[1]
    if token.isdecimal():
        position = int(token)
        return draft.actions[position] if position < len(draft.actions) else None
    else:
        return next((item for item in draft.actions if item.action_id == token), None)


def _action_by_id(action_id, draft):
    return next((item for item in draft.actions if item.action_id == action_id), None)


def _finding_for_action(finding, action_id, draft):
    index = next((i for i, action in enumerate(draft.actions) if action.action_id == action_id), None)
    return finding.model_copy(update={'target': f'actions/{index}'}) if index is not None else None


def _review_followup_signature(followup):
    """Identify the clinical concern while allowing later reviews to refresh its details."""
    finding = followup.finding
    return (followup.target_action_id, finding.severity, finding.scope, finding.category,
            ' '.join(finding.required_change.split()), frozenset(finding.p_refs), frozenset(finding.e_refs))


def _unchanged_action_for_finding(finding, previous, candidate, *, finding_draft='candidate'):
    """Resolve a finding's action identity across drafts with matching source scope."""
    if finding_draft not in {'previous', 'candidate'}:
        raise ValueError('finding_draft must identify the previous or candidate draft')
    cited_action = _action_for_finding(finding, previous if finding_draft == 'previous' else candidate)
    if cited_action is None or not cited_action.action_id:
        return None

    original = _action_by_id(cited_action.action_id, previous)
    current = _action_by_id(cited_action.action_id, candidate)
    if original is None or current is None:
        return None
    if original.model_dump(mode='json', exclude={'action_id'}) != current.model_dump(
            mode='json', exclude={'action_id'}):
        return None

    cited_patient = set(finding.p_refs)
    cited_evidence = set(finding.e_refs)
    if not (cited_patient or cited_evidence) or not cited_patient <= set(current.p_refs):
        return None
    # A new E citation can be the evidence the reviewer wants added to the
    # unchanged action. Its validity and current-request visibility are checked
    # at structured intake, so it need not already be attached to that action.
    return current


def _finding_matches_unchanged_action(finding, previous, candidate):
    return _unchanged_action_for_finding(finding, previous, candidate) is not None


def _new_material_review_findings(previous_findings, revised_findings, previous, candidate):
    previous_signatures = {_review_finding_signature(item, previous) for item in previous_findings}
    new_findings = [item for item in revised_findings
                    if _review_finding_signature(item, candidate) not in previous_signatures]
    carried = [item for item in new_findings if _finding_matches_unchanged_action(item, previous, candidate)]
    return new_findings, carried


def medication_coverage_problem(details, effective_targets):
    coverage = details.medication_coverage
    if coverage is None:
        return None
    status = coverage.status
    exposures = any(target.kind == 'actual_medication' for target in effective_targets)
    gaps = any(row.entry_kind == 'information_gap' for row in details.reconciled_medications)
    if status == 'extracted' and not exposures:
        reason = ('No actual medication exposure target was assembled from the sourced records. '
                  'Use insufficient_information when the submitted information_gap leaves exposure scope unresolved, '
                  'or no_relevant_exposure only when the record supports that conclusion.')
    elif status == 'no_relevant_exposure' and (exposures or gaps):
        reason = ('Align this status with the medication exposure targets assembled from sourced patient records. '
                  'Use extracted when a relevant medication exposure is established, or '
                  'insufficient_information when the record leaves the exposure scope unresolved.')
    else:
        return None
    return Problem(('specialty_details', 'medication_coverage', 'status'), reason, MedicationCoverage)


def _json_value(value):
    if isinstance(value, BaseModel):
        return value.model_dump(mode='json')
    raise TypeError(type(value).__name__)


def compact(value):
    return handoff_dump(value, exclude_defaults=True, exclude_none=True)


def digest(value):
    data = json.dumps(value, ensure_ascii=False, default=_json_value, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


def _source_hashes():
    local = Path(__file__).parent
    baseline = local.parent / 'mdt_v10'
    files = [*local.glob('*.py'), *(local / 'memory').glob('*.py'), *PROMPTS.rglob('*.md'), *baseline.glob('*.py'), baseline / 'guidelines.json']
    return {str(file.relative_to(local.parent)): hashlib.sha256(file.read_bytes()).hexdigest() for file in files}


def _write_json(path, value):
    data = json.dumps(value, indent=2, ensure_ascii=False, default=_json_value)
    atomic_write_text(path, data + '\n')


def stage_prompt(instruction, payload, stage, *, refs=None, focused=False):
    fields = PROMPT_FIELDS[stage]
    if stage == 'revise' and refs is not None and refs.action_revision is not None:
        fields = SCOPED_REVISION_INPUT
    if stage == 're_review' and refs is not None and refs.resolvable_findings is not None:
        fields = SCOPED_RE_REVIEW_INPUT
    visible = {key: value for key, value in payload.items() if key in fields}
    if stage in {'evidence_auditor', 're_review'} and AUDIT_METADATA in visible:
        instruction = instruction.rstrip() + '\n\n' + AUDIT_INSTRUCTION
    if focused:
        instruction = instruction.rstrip() + '\n\n' + SOURCE_FACTS
    return instruction + INPUT_SEPARATOR + json.dumps(
        visible, ensure_ascii=False, separators=(',', ':'))


def submission_prompt(instruction, payload, stage, refs, recovery, *, focused):
    if recovery.revision_scope is not None:
        return instruction.rstrip() + INPUT_SEPARATOR + json.dumps(
            recovery.revision_scope.request_view(recovery.contract.schema), ensure_ascii=False, separators=(',', ':'))
    return stage_prompt(instruction, payload, stage, refs=refs, focused=focused)


def blind_audit_view(draft, refs):
    view = refs.draft_view(draft)
    view.pop('unresolved_items', None)
    notes = [*view.pop('specialist_differences'), *view.pop('specialist_dispositions')]
    if notes:
        view['decision_context'] = [{key: value for key, value in row.items() if key not in {'roles', 'target'}}
                                    for row in notes]
    for action in view['actions']:
        for key in ('pharmacy_match', 'pharmacy_review_status', 'pharmacy_change'):
            action.pop(key, None)
    return view


def blind_audit_check(output):
    if any(finding.scope != 'decision' for finding in output.findings):
        raise OutputValidationError('blind findings must refer to the effective decision')
    return output


def audit_eligible_actions(draft):
    return [action.action_id for action in draft.actions if action.pharmacy_match
            and action.pharmacy_match.status in {'conditional', 'reviewed'}]


def audit_output_check(draft, prior_findings):
    action_ids = {action.action_id for action in draft.actions}
    eligible = audit_eligible_actions(draft)

    def check(output):
        if getattr(output, 'memory_overtriggered_ids', ()) and not any(f.scope == 'decision' for f in output.findings):
            raise LocalError(Problem(('memory_overtriggered_ids',), 'each reported misuse must be addressed by a decision finding', list[str]))
        confirmed = output.confirmed_pharmacy_actions
        if len(set(confirmed)) != len(confirmed) or not set(confirmed) <= action_ids:
            raise LocalError(Problem(('confirmed_pharmacy_actions',), f'use distinct eligible action IDs from {eligible}', list[str]))
        if isinstance(output, ReReviewOutput):
            resolved = output.resolved_prior_findings
            if len(set(resolved)) != len(resolved) or not set(resolved) <= set(range(len(prior_findings))):
                raise OutputValidationError('resolved_prior_findings must use unique indices from prior_findings')
        return output

    return check


def prior_audit_view(prior_draft, prior_findings, specialists, current_refs, edits, *, pharmacy_targets,
                     prior_pharmacy, include_episode_responses):
    previous = {}
    if prior_pharmacy is None:
        # Reproduce pre-snapshot requests in the offline archive reader.
        refs = LocalReferences(specialists, pharmacy_targets, prior_draft, prior=True,
                               include_episode_responses=include_episode_responses)
    else:
        targets, checks = prior_pharmacy
        used = {target for action in prior_draft.actions if action.pharmacy_match
                for target in action.pharmacy_match.check_targets}
        targets = [target for target in targets if target.id in used]
        refs = LocalReferences(specialists, targets, prior_draft, prior=True, pharmacy_prefix='prior.',
                               include_episode_responses=include_episode_responses)
        previous['prior_pharmacy_targets'] = refs.pharmacy_view(targets)
        previous['prior_pharmacy_checks'] = refs.checks_view([check for check in checks if check.target in used])
    previous.update(prior_findings=refs.findings_view(prior_findings), prior_draft=refs.draft_view(prior_draft))
    if edits is not None:
        previous['revision_edits'] = refs.edits_view(edits, current_refs)
    return previous


def unavailable_patch_reason(exc, call, replies):
    """Identify missing or truncated replies that permit revalidation of the preceding merge."""
    if isinstance(exc, TransportFailure):
        # A denied resend after a physical failure costs no tokens to revalidate
        # locally. Pre-dispatch rejections are handled separately.
        return 'unavailable_patch' if call.transport_attempts else None
    if not isinstance(exc.__cause__, OutputValidationError):
        return None
    if not replies:
        # A non-live adapter may provide a length receipt without a wire envelope.
        return 'truncated_patch' if call.provider not in LIVE_PROVIDERS and call.finish_reason == 'length' else None
    reply = replies[-1]
    attempts = call.transport_attempts
    if (reply.get('unexpected_tool_call') or reply.get('invalid_envelope') or reply['stage'] != call.stage
            or reply['logical_request_id'] != call.logical_request_id
            or reply['finish_reason'] != call.finish_reason
            or call.transport_status != 'COMPLETED' or not attempts
            or reply.get('physical_attempt_id') != attempts[-1].attempt_id):
        return None
    error = reply['structured_error']
    finish, form = call.finish_reason, reply['structured_format']
    if finish == 'length' and error in {'truncated_json', 'invalid_json', 'incomplete_finish', 'missing_candidate'}:
        return 'truncated_patch'
    if finish != 'stop' and (form not in {'tool_calls', 'function_call'} or finish != form):
        return None
    if error == 'truncated_json':
        return 'truncated_patch'
    if error == 'invalid_json':
        return 'malformed_patch'
    if error == 'missing_candidate' and isinstance(reply.get('assistant_text'), str):
        return 'missing_tool_patch'
    return None


def specialist_validator(role, targets, evidence):
    def check(output):
        output.proposed_actions = action_statuses(output.proposed_actions, (), ())
        if role == 'oncology_pharmacy':
            for limitation in reconciliation_limitations(output.specialty_details.reconciled_medications):
                if limitation not in output.limitations:
                    output.limitations.append(limitation)
        if role == 'oncology_pharmacy' and targets and output.execution_status == 'not_applicable':
            raise OutputValidationError('pharmacy must assess the supplied medications or procedure targets')
        if role == 'oncology_pharmacy' and output.execution_status == 'completed':
            details = output.specialty_details
            details.checks = complete_checks(details.checks, targets, {item.id: item for item in evidence},
                                             field=('specialty_details', 'checks'))
        return output
    return check


def validate_provider(config, provider):
    if provider is None:
        return
    if isinstance(provider, BoyueProvider) and not isinstance(provider, StageBoyue):
        raise ValueError('V10.1 requires its stage-limited Boyue adapter')
    if isinstance(provider, StageBoyue):
        if config.provider not in (LIVE_PROVIDERS | {'fake'}):
            raise ValueError('StageBoyue requires explicit live provider or synthetic fixture configuration')
        if provider.config != config:
            raise ValueError('provider configuration must match the run budget configuration')
        return
    if config.provider in LIVE_PROVIDERS:
        raise ValueError('Live provider runs require StageBoyue; a test provider requires explicit fake configuration')
    if config.provider != 'fake' or not getattr(provider, 'test_only', False):
        raise ValueError('a test provider requires explicit fake configuration and test_only=True')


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
    def __init__(self, config, output_root, provider, *, input_bytes, clinical_as_of, knowledge_cutoff, campaign=None,
                 frozen_evidence=None, blind_review=False, single_model=False, strict_provider=False):
        validate_provider(config, provider)
        self.config = config
        self.started_at = _utc_now()
        self.input_sha256 = hashlib.sha256(input_bytes).hexdigest()
        self.patient_text = input_bytes.decode('utf-8')
        self.memory_pack = None
        self.case_rag_index_sha256 = None
        self.case_rag_passages = []
        self.memory_violations = []
        if config.allow_dev_case and frozen_evidence is not None:
            raise RuntimeError('--allow-dev-case cannot be used in a frozen-evidence study')
        if config.memory_mode == 'audit_memory':
            self.memory_pack = load_memory_pack(
                config.memory_pack, () if config.allow_dev_case else (self.input_sha256,))
        elif config.memory_mode == 'naive_case_rag':
            index, manifest = load_index(config.case_rag_index)
            self.case_rag_index_sha256 = index.index_sha256
            self.case_rag_passages = retrieve_cases(index, manifest, self.patient_text, self.input_sha256)
        self.frozen_evidence = frozen_evidence
        if frozen_evidence is not None:
            verify_seal(frozen_evidence, 'snapshot_sha256')
            if frozen_evidence.input_sha256 != self.input_sha256:
                raise RuntimeError('frozen evidence is bound to a different case')
            if (clinical_as_of not in (None, frozen_evidence.clinical_as_of)
                    or knowledge_cutoff not in (None, frozen_evidence.knowledge_cutoff)):
                raise RuntimeError('runtime dates disagree with the frozen evidence snapshot')
            clinical_as_of, knowledge_cutoff = frozen_evidence.clinical_as_of, frozen_evidence.knowledge_cutoff
        self.blind_review_enabled = blind_review
        self.single_model = single_model
        self.blind_review_sha256 = None
        self.strict_gateway = config.provider == 'boyue' and (
            strict_provider or config.auditor_model_name == MINIMAX_M4
            or config.memory_mode != 'none' or self.frozen_evidence is not None)
        if isinstance(provider, StageBoyue) and self.strict_gateway:
            provider.validate_configuration()
        self.clinical_as_of = self.checked_boundary(clinical_as_of)
        self.knowledge_cutoff = self.checked_boundary(knowledge_cutoff)
        self.spans = parse_source_spans(self.patient_text)
        self.stages = []
        self.active_stage = 'prepare'
        self.specialists = []
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
        self.run_dir = output_root.resolve() / f'{stamp}_{uuid4().hex[:12]}'
        self.run_dir.mkdir(parents=True, mode=0o700)
        self.budget = GlobalBudget(config, self.checkpoint, campaign=campaign, run_id=self.run_dir.name)
        self.provider = provider.for_run(self.budget) if isinstance(provider, StageBoyue) else provider
        if isinstance(self.provider, StageBoyue):
            self.provider.requires_exact_model = self.strict_gateway
        self.llm = StructuredLLM(self.provider, config)
        self.llm.budget = self.budget
        self.budget.receipt = self.record_provider_receipt
        self.budget.request_receipt = self.record_provider_request
        self.provider_requests = {}
        self.source_snapshot = {}
        self.evidence = []
        self.source_files = _source_hashes()
        self.source_hash = digest(self.source_files)
        self.git_commit = _current_commit()
        self.retrieval = RunEvidence(config, self.budget, knowledge_cutoff=self.knowledge_cutoff,
                                     clinical_as_of=self.clinical_as_of, spans=self.spans, save=self.write)
        if self.frozen_evidence is not None:
            self.retrieval.registry.restore(self.frozen_evidence.evidence)
            self.evidence = self.retrieval.freeze()
        self.pharmacy_targets = []
        self.delta_targets = []
        self.delta_checks = []
        self.delta_isolations = []
        self.delta_missing = set()
        self.reconciliation_checks = None
        self.review_digests = {}
        self.review_history = []
        self.review_followups = []
        self.disputed_observations = []
        self.revision_edits = None
        self.revision_original = None
        self.last_submission = None
        self.chair_readiness = None
        self.medication_exposure_note = None
        self.synthesis_mode = 'not_run'
        self.execution_kind = 'fresh'
        self.origin = None
        self.initial_draft_sha256 = None
        self.revision_reference_prefix = None
        self.grouped_molecular = True
        self.active_role_dir = 'roles/prepare'
        self.role_request_start = 0

    def role_memory_context(self, stage, payload):
        if stage not in MEMORY_ROLES or self.config.memory_mode == 'none':
            return payload, {}
        metadata = {'memory_mode': self.config.memory_mode}
        if self.memory_pack is not None:
            entries = triggered_entries(self.memory_pack, stage, self.patient_text, self.config.memory_top_k)
            metadata.update(memory_pack_sha256=self.memory_pack.pack_sha256,
                            injected_memory_ids=[entry.memory_id for entry in entries])
            if entries:
                payload = {**payload, CHECKLIST: {'notice': CHECKLIST_NOTICE, 'items': [reminder(entry) for entry in entries]}}
        elif self.case_rag_passages:
            payload = {**payload, CASE_RAG: {'notice': RAG_NOTICE, 'passages': [
                passage for _, passage in self.case_rag_passages]}}
        return payload, metadata

    def audit_memory_context(self):
        if self.memory_pack is None:
            return []
        entries = {entry.memory_id: entry for entry in self.memory_pack.entries}
        return [{'role': stage.role, **reminder(entries[memory_id])}
                for stage in self.stages for memory_id in stage.injected_memory_ids]

    @staticmethod
    def checked_boundary(value):
        if value is not None and date.fromisoformat(value).isoformat() != value:
            raise ValueError('time boundaries must use YYYY-MM-DD')
        return value

    def write(self, name, value):
        _write_json(self.run_dir / name, value)
        if name in {'sources/evidence.json', 'sources/patient.json', 'sources/retrieval.json'}:
            self.source_snapshot[name] = digest(value)

    def record_provider_request(self, stage, logical_request_id, body):
        records = self.provider_requests.setdefault(stage, [])
        if any(row['logical_request_id'] == logical_request_id for row in records):
            raise RuntimeError('provider request body was already recorded for this logical request')
        records.append({'logical_request_id': logical_request_id, 'request_sha256': digest(body), 'body': body})
        self.write(f'{self.active_role_dir}/provider_requests.json', records[self.role_request_start:])

    def record_provider_receipt(self, call):
        raw = getattr(self.provider, 'responses', [])
        if not raw or raw[-1].get('stage') != call.stage or len(raw) == self._response_start:
            return
        if call.logical_request_id:
            receipt = raw[-1]
            request = next((row for row in self.provider_requests.get(call.stage, ())
                            if row['logical_request_id'] == call.logical_request_id), None)
            request_tool_name, _ = body_tool_spec(request['body']) if request is not None else (None, None)
            if (request is None or receipt.get('logical_request_id') != call.logical_request_id
                    or receipt['expected_function'] != request_tool_name
                    or not call.transport_attempts
                    or receipt.get('physical_attempt_id') != call.transport_attempts[-1].attempt_id
                    or request['request_sha256'] != digest(request['body'])):
                raise RuntimeError('provider receipt does not belong to the reserved request')
        self._response_start = len(raw)
        if 'provider_envelope' in raw[-1]:
            call.provider_envelope_sha256 = digest(raw[-1]['provider_envelope'])
        if call.logical_request_id and 'structured_format' in raw[-1]:
            call.provider_receipt_sha256 = digest(raw[-1])
        response = raw[-1].get('response') or {}
        arguments = raw[-1].get('wire_arguments')
        if arguments is None:
            arguments = raw[-1].get('assistant_text')
        if arguments is not None:
            call.wire_output_chars = len(arguments if isinstance(arguments, str) else json.dumps(arguments, ensure_ascii=False))
        usage = response.get('usage')
        usage = usage if isinstance(usage, dict) else {}
        if call.input_tokens is None:
            call.input_tokens = _token(usage, 'prompt_tokens') if 'prompt_tokens' in usage else _token(usage, 'input_tokens')
        if call.output_tokens is None:
            call.output_tokens = _token(usage, 'completion_tokens') if 'completion_tokens' in usage else _token(usage, 'output_tokens')
        details = usage.get('completion_tokens_details') or usage.get('output_tokens_details')
        if isinstance(details, dict):
            for field in ('reasoning_tokens', 'text_tokens'):
                if getattr(call, field) is None:
                    setattr(call, field, _token(details, field))
        cost = usage.get('cost')
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and 0 <= cost < float('inf'):
            call.provider_cost = cost
            currency = usage.get('currency')
            if isinstance(currency, str) and len(currency) == 3 and currency.isascii() and currency.isalpha():
                call.provider_cost_currency = currency

    def checkpoint(self, status='running', **final):
        if self.config.governed:
            self.write('budget_trace.json', self.budget.budget_trace)
        self.write('execution.json', {
            'run_id': self.run_dir.name, 'input_sha256': self.input_sha256,
            'commit': self.git_commit, 'source_sha256': self.source_hash,
            'source_snapshot': self.source_snapshot,
            'execution_kind': self.execution_kind, 'origin': self.origin,
            'initial_draft_sha256': self.initial_draft_sha256,
            'configuration': self.config, 'status': status, 'started_at': self.started_at,
            'model_name': self.config.model_name, 'auditor_model_name': self.config.effective_auditor_model,
            'memory_mode': self.config.memory_mode, 'disable_auditor': self.config.disable_auditor,
            'memory_pack_sha256': self.memory_pack.pack_sha256 if self.memory_pack else None,
            'case_rag_index_sha256': self.case_rag_index_sha256,
            'retrieved_dev_case_sha256s': [value for value, _ in self.case_rag_passages],
            'memory_ebm_violation_count': len(self.memory_violations),
            'memory_ebm_violations': self.memory_violations,
            'memory_overtrigger_count': self.memory_overtrigger_count(),
            'memory_trigger_count': len({row['memory_id'] for row in self.audit_memory_context()}),
            'evidence_snapshot_sha256': self.frozen_evidence.snapshot_sha256 if self.frozen_evidence else None,
            'single_model': self.single_model, 'blind_review_sha256': self.blind_review_sha256,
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

    def memory_overtrigger_count(self):
        assessments = [review.memory_overtriggered_ids for review in self.review_history
                       if review.memory_overtriggered_ids is not None]
        if not assessments and self.audit_memory_context():
            return None
        return len({memory_id for ids in assessments for memory_id in ids})

    def context(self, *, evidence=None):
        view = self.evidence if evidence is None else evidence
        return {
            'clinical_as_of': self.clinical_as_of, 'knowledge_cutoff': self.knowledge_cutoff,
            'patient_spans': [{'id': span.id, 'text': span.text} for span in self.spans],
            'evidence': [evidence_handoff(item) for item in view],
        }

    def reserve_after(self, stage):
        if self.config.budget_mode == 'observe':
            return ()
        if stage == 'revise':
            return ('re_review', 're_review') if self.config.bounded else ('re_review',)
        if stage == 'pharmacy_delta':
            reviewer = 're_review' if any(record.stage == 'revise' for record in self.stages) else 'evidence_auditor'
            return (reviewer, reviewer) if self.config.bounded else (reviewer,)
        if stage not in INITIAL_STAGES:
            return ()
        remaining = INITIAL_STAGES[INITIAL_STAGES.index(stage) + 1:]
        if self.config.disable_auditor:
            remaining = tuple(name for name in remaining if name != 'evidence_auditor')
        if self.config.governed:
            return remaining
        extra = tuple(task for task in ('orchestrator', 'evidence_auditor') if task in remaining)
        if extra and self.budget.can_reserve((stage, *remaining, *extra)):
            return (*remaining, *extra)
        return remaining

    def skip(self, stage, role, reason):
        record = RoleExecutionRecord(role=role, stage=stage, execution_status='not_attempted', detail=reason, elapsed_seconds=0)
        self.write(f'{self.stage_directory(stage)}/record.json', record)
        self.stages.append(record)
        LOGGER.info('stage %s skipped: %s', stage, reason)
        self.checkpoint()
        return record

    def stage_directory(self, stage):
        occurrence = 1 + sum(row.stage == stage for row in self.stages)
        return f'roles/{stage}' if occurrence == 1 else f'roles/{stage}/round_{occurrence:03d}'

    def candidate_recovery(self, stage, schema, refs, payload, check, before_request=None, *,
                           local_revision=None, historical_revision_context=None, directed_sequence=None):
        if local_revision is None:
            local_revision = self.config.revision_interface == 'local'
        local = (stage == 'revise' and schema is DraftRevision and local_revision
                 and refs.action_revision is None and 'historical_input' not in payload)
        return CandidateRecovery(stage, schema, refs, payload, validate=check, before_request=before_request,
                                 focused=self.config.upstream_interface == 'focused', local_revision=local,
                                 historical_revision_context=historical_revision_context,
                                 grouped_molecular=self.grouped_molecular,
                                 directed_sequence=directed_sequence)

    def generate(self, stage, role, schema, prompt_file, payload, *, check=None, refs=None, allow_structure_retry=True):
        payload, memory_metadata = self.role_memory_context(stage, payload)
        self.last_submission = None
        first_call = len(self.budget.calls)
        wire_start = self._response_start = len(getattr(self.provider, 'responses', []))
        first_candidate = len(self.llm.candidates)
        p_refs = [row['id'] for row in payload['patient_spans']]
        e_refs = [row['id'] for row in payload['evidence']]
        start = time.monotonic()
        prompt_hash = None
        output = None
        detail = None
        error_detail = None
        suppressed_patch = None
        status = 'failed'
        interrupted = False
        gateway_failure = None
        self.active_stage = stage
        role_dir = self.active_role_dir = self.stage_directory(stage)
        self.role_request_start = len(self.provider_requests.get(stage, ()))
        later = [name for name in INITIAL_STAGES if name != stage and name not in {row.stage for row in self.stages}]
        LOGGER.info('stage %s starting, upcoming=%s', stage, ','.join(later) or 'finalize or review if needed')

        refs = refs if refs is not None else LocalReferences()

        def before_request(request_model, current_prompt):
            nonlocal p_refs, e_refs
            wire_schema = request_model.model_json_schema()
            if isinstance(self.provider, StageBoyue):
                _, wire_schema = body_tool_spec(self.provider._body(request_model, current_prompt))
            self.budget.schema_sha256 = hashlib.sha256(json.dumps(wire_schema, sort_keys=True).encode()).hexdigest()
            attempt = 1 + len(self.budget.calls) - first_call
            if attempt > 1:
                self.budget.operation = 'field_repair' if recovery.repair else 'regenerate'
            if recovery.revision_scope is not None:
                p_refs = sorted(recovery.contract.patient)
                e_refs = sorted(recovery.contract.evidence)
            self.write(f'{role_dir}/request_{attempt}.json', {'prompt': current_prompt, 'schema': wire_schema})

        def make_recovery():
            return self.candidate_recovery(stage, schema, refs, payload, check, before_request)

        recovery = make_recovery()

        try:
            if recovery.revision_scope is not None:
                prompt_file = 'revise_local.md'
            instruction = (PROMPTS / prompt_file).read_text(encoding='utf-8')
            if isinstance(self.provider, StageBoyue):
                self.provider.stage = stage

            focused = self.config.upstream_interface == 'focused'
            prompt = submission_prompt(instruction, payload, stage, refs, recovery, focused=focused)
            if self.config.bounded and stage == 'prepare' and isinstance(self.provider, StageBoyue):
                catalog = payload['available_guidelines']
                retry_input_limit = self.config.input_limit(stage, self.budget.length_retry_output_limit(stage))
                # The logical retry reuses the patient record and can add validation feedback.
                while catalog and self.provider.estimate_input_tokens(response_model=recovery.contract.schema, prompt=prompt) > retry_input_limit - 512:
                    catalog.pop()
                    recovery = make_recovery()
                    prompt = stage_prompt(instruction, payload, stage, focused=focused)
            prompt_hash = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
            request_model = recovery.request_schema
            wire_schema = request_model.model_json_schema()
            if isinstance(self.provider, StageBoyue):
                _, wire_schema = body_tool_spec(self.provider._body(request_model, prompt))
            self.budget.start_stage(stage, wire_schema, self.reserve_after(stage),
                                    draft_sha256=payload.get('draft_sha256'), role=role)
            if refs.by_id:
                self.write(f'{role_dir}/references.json', {
                    'run_id': self.run_dir.name, 'input_sha256': self.input_sha256, 'stage': stage,
                    'draft_sha256': payload.get('draft_sha256'), 'view_sha256': digest(payload),
                    'specialist_output_hashes': {r.record.role: r.record.output_sha256 for r in refs.specialists},
                    'targets': refs.by_id, 'prior_findings': recovery.findings})
            try:
                output = self.llm.generate(stage=stage, response_model=request_model, prompt=prompt, recovery=recovery,
                                           recover_while_progressing=self.config.budget_mode == 'observe',
                                           **({'allow_structure_retry': False} if not allow_structure_retry else {}))
            except LLMCallError as exc:
                if isinstance(exc, TransportFailure) and self.strict_gateway:
                    raise
                calls = self.budget.calls[first_call:]
                if self.budget.tripped:
                    raise
                replies = getattr(self.provider, 'responses', [])[wire_start:]
                if isinstance(exc, BudgetExhausted):
                    if (not calls or self.budget.pending is not None
                            or self.budget.operation != 'field_repair' or recovery.repair is None):
                        raise
                    reason = 'undispatched_patch'
                elif len(calls) >= 2 and calls[-1].operation == 'field_repair':
                    reason = unavailable_patch_reason(exc, calls[-1], replies)
                else:
                    raise
                retained_candidate = self.llm.revalidation_candidate
                if reason is None or retained_candidate is None:
                    raise
                if reason in {'truncated_patch', 'malformed_patch'} and replies:
                    try:
                        recovery.check_unusable_patch_boundary(replies[-1]['wire_arguments'])
                    except OutputValidationError as conflict:
                        raise LLMCallError(f'unusable patch violates its request boundary: {conflict}') from conflict
                output = recovery.retain_valid_candidate(reason)
                if output is None:
                    raise
                if reason == 'undispatched_patch':
                    suppressed_patch = str(exc)
                    detail = '定点补丁未派发，已重验最近完整稿并保留独立有效条目。'
                elif reason == 'missing_tool_patch':
                    detail = '定点修复缺少结构化结果。已重验前一份候选并保留有效条目。'
                retained_candidate.update(status='partial', accepted_after=reason,
                    isolated_locations=[item.location for item in recovery.isolated])
            self.last_submission = recovery.accepted_input
            status = getattr(output, 'execution_status', 'completed')
        except BudgetExhausted as exc:
            dispatched = self.budget.calls[first_call:]
            unsent = all(call.provider in LIVE_PROVIDERS and not call.transport_attempts for call in dispatched)
            status = 'not_attempted' if unsent else 'failed'
            detail = str(exc) if self.budget.pending is None else 'provider dispatch did not return a usable result'
            error_detail = str(exc)
        except (LLMCallError, UnicodeError) as exc:
            if isinstance(exc, TransportFailure) and self.strict_gateway:
                gateway_failure = exc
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
        calls = self.budget.calls[first_call:]
        if (memory_metadata.get('injected_memory_ids') and isinstance(self.provider, StageBoyue)
                and not any(attempt.post_observed_or_uncertain for call in calls for attempt in call.transport_attempts)):
            memory_metadata['injected_memory_ids'] = []
        transport_status = calls[-1].transport_status if calls else None
        if transport_status in ('TRANSPORT_FAILED', 'OUTCOME_UNKNOWN'):
            detail = ('定点补丁未取得，已重验最近完整稿并保留独立有效条目。' if output is not None
                      else '未获得本次调用的完整模型结果。')
        record = RoleExecutionRecord(
            role=role, stage=stage, execution_status=status, detail=detail,
            elapsed_seconds=time.monotonic() - start,
            input_sha256=self.budget.calls[first_call].prompt_sha256 if len(self.budget.calls) > first_call else prompt_hash,
            output_sha256=digest(output) if output is not None else None, draft_sha256=payload.get('draft_sha256'),
            output_chars=len(output.model_dump_json()) if output is not None else None,
            call_indices=list(range(first_call + 1, len(self.budget.calls) + 1)), p_refs=p_refs, e_refs=e_refs,
            isolated_items=recovery.isolated if output is not None else [],
            candidate_integrity=('partial' if recovery.isolated else 'full') if output is not None else None,
            transport_status=transport_status, **memory_metadata,
            accepted_revision_sha256=(digest(self.last_submission) if self.frozen_evidence is not None
                                      and stage == 'revise' and self.last_submission is not None else None),
        )
        self.stages.append(record)
        self.memory_violations.extend({'stage': stage, 'role': role, 'directory': role_dir, **issue}
                                      for issue in recovery.memory_violations)
        try:
            if error_detail:
                self.write(f'{role_dir}/error.json', {'error': error_detail})
            candidates = self.llm.candidates[first_candidate:]
            self.write(f'{role_dir}/candidates.json', candidates)
            assembly = getattr(recovery, 'assembly_result', None) if output is not None else None
            self.write(f'{role_dir}/recovery.json', {'original_candidate': candidates[0]['value'] if candidates else None,
                       'validation_attempts': recovery.attempts, 'final_status': status,
                       **({'memory_ebm_violations': recovery.memory_violations} if recovery.memory_violations else {}),
                       'rejection_reason': error_detail, 'action_bindings': recovery.action_mapping if output is not None else {},
                       'provenance': getattr(recovery, 'provenance', {}) if output is not None else {},
                       'normalizations': recovery.normalizations,
                       **({'patch_admission_denial': suppressed_patch} if suppressed_patch else {}),
                       **({'adopted_from': assembly.adopted_from} if assembly else {})})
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
        if gateway_failure is not None:
            raise RuntimeError(f'Boyue failed at {stage}; the requested route was stopped') from gateway_failure
        return output, record

    def prepare(self, *, catalog=None):
        self.budget.reserve = self.reserve_after('prepare')
        catalog = self.retrieval.load_catalog() if catalog is None else catalog
        payload = {**self.context(), 'available_guidelines': [
            {'corpus_id': row['corpus_id'], 'title': row['title']} for row in catalog
        ]}
        def check(preparation):
            return self.retrieval.validate_preparation(preparation, visible_catalog=payload['available_guidelines'])

        prompt = 'prepare_focused.md' if self.config.upstream_interface == 'focused' else 'prepare.md'
        output, _ = self.generate('prepare', 'prepare', Preparation, prompt, payload, check=check)
        return output or Preparation(limitations=[PREPARATION_UNAVAILABLE])

    def supplement_evidence(self, stage, role, payload):
        if (self.frozen_evidence is not None or not self.config.active_evidence or self.config.budget_mode != 'observe'
                or self.execution_kind == 'offline_replay' or not isinstance(self.provider, StageBoyue)):
            return set()
        catalog = [{'corpus_id': row['corpus_id'], 'title': row['title']} for row in self.retrieval.catalog]
        providers = [provider for provider in dict.fromkeys(self.config.external_tools)
                     if provider in {'pubmed', 'oncokb'}]
        if catalog:
            providers.append('guideline')
        if not providers:
            return set()
        view = {**evidence_planner_view(payload), 'role_task': stage, 'available_guidelines': catalog,
                'available_providers': providers, 'retrieval_coverage': self.retrieval.coverage(role)}

        def check(plan):
            self.retrieval.validate_queries(plan.queries, catalog)
            validate_refs(plan, {row['id'] for row in view['patient_spans']},
                          {row['id'] for row in view['evidence']})
            if any(query.provider not in providers for query in plan.queries):
                raise OutputValidationError('choose a provider from available_providers')
            return plan

        plan, _ = self.generate('supplement_evidence', role, EvidencePlan, 'supplement_evidence.md', view, check=check)
        if plan is None:
            return set()
        identifiers = self.retrieval.supplement(role, stage, plan)
        self.evidence = self.retrieval.registry.items
        return identifiers

    def specialist(self, role, prepared, upstream):
        evidence = self.evidence if self.frozen_evidence is not None else self.retrieval.view(role, upstream)
        refs = LocalReferences(upstream, self.pharmacy_targets if role == 'oncology_pharmacy' else ())
        payload = {**self.context(evidence=evidence), 'role': role,
                   'upstream_isolated_items': [i.notice() for i in self.non_specialist_isolations()],
                   'prepared': compact(prepared.model_copy(update={'evidence_tasks': []})),
                   'upstream_opinions': refs.specialist_view(upstream), 'retrieval_coverage': self.retrieval.coverage(role)}

        if role == 'oncology_pharmacy':
            payload['pharmacy_targets'] = refs.pharmacy_view(self.pharmacy_targets)
        if self.frozen_evidence is None:
            self.supplement_evidence(role, role, payload)
            evidence = self.retrieval.view(role, upstream)
        payload.update(evidence=[evidence_handoff(item) for item in evidence],
                       retrieval_coverage=self.retrieval.coverage(role))
        validate_opinion = specialist_validator(role, self.pharmacy_targets, evidence)
        effective_targets = self.pharmacy_targets

        def validate_reconciliation(output):
            nonlocal effective_targets
            opinion = validate_opinion(output)
            effective_targets = self.pharmacy_targets
            details = opinion.specialty_details
            if opinion.execution_status == 'not_applicable' and collect_targets(
                    prepared, upstream, reconciled=details.reconciled_medications):
                raise OutputValidationError('pharmacy reported a medication episode requiring reconciliation; '
                                            'assess it with its P source or correct the inconsistent submission')
            if opinion.execution_status == 'completed' and details.reconciled_medications:
                effective_targets, details.checks = supplement_reconciliation(
                    prepared, upstream, details, self.pharmacy_targets, {item.id: item for item in evidence})
            if self.config.upstream_interface == 'focused':
                if problem := medication_coverage_problem(details, effective_targets):
                    raise LocalError(problem)
            return opinion

        check = validate_opinion
        if role == 'oncology_pharmacy':
            check = validate_reconciliation

        prompt = f'roles/{role}.md'
        if self.config.upstream_interface == 'focused' and role in {'neurosurgery', 'radiation', 'oncology_pharmacy'}:
            prompt = f'roles/{role}_focused.md'
        if role == 'molecular_pathology' and self.config.upstream_interface == 'focused' and self.grouped_molecular:
            prompt = 'roles/molecular_pathology_grouped.md'
        output, record = self.generate(role, role, SPECIALTY_MODELS[role], prompt, payload, check=check, refs=refs)
        if role == 'oncology_pharmacy' and output is not None:
            self.pharmacy_targets = effective_targets
        self.specialists.append(SpecialistRun(record=record, opinion=output))

    def base_pharmacy_checks(self):
        if self.reconciliation_checks is not None:
            return self.reconciliation_checks
        opinion = next((run.opinion for run in self.specialists if run.record.role == 'oncology_pharmacy'), None)
        return opinion.specialty_details.checks if opinion and opinion.execution_status == 'completed' else []

    def pharmacy_coverage(self):
        return [*self.pharmacy_targets, *self.delta_targets], [*self.base_pharmacy_checks(), *self.delta_checks]

    def chair(self, prepared, *, previous=None, findings=(), historical=False,
              synthesis_mode=None, readiness=None):
        synthesis_mode = synthesis_mode or self.synthesis_mode or 'final'
        readiness = readiness if readiness is not None else self.chair_readiness
        if synthesis_mode == 'final' and (readiness is None or not readiness.final_ready):
            raise OutputValidationError('Final MDT Chair requires a passing Readiness Gate')
        stage = 'orchestrator' if previous is None else 'revise'
        targets, checks = self.pharmacy_coverage()
        original = revision_view(MDTDraft.model_validate(previous)) if previous is not None else None
        referenced = {finding.target for finding in findings}
        if original is not None:
            referenced.update(item.target for item in original.specialist_dispositions)
        refs = LocalReferences(self.specialists, targets, original, revision=original is not None,
                               revision_prefix=self.revision_reference_prefix,
                               include_episode_responses=any(path in referenced for path in episode_response_targets(self.specialists)))
        opinions = refs.specialist_view(self.specialists)
        missing = [{'role': run.record.role, 'execution_status': run.record.execution_status}
                   for run in self.specialists if run.record.execution_status != 'completed' or run.opinion is None]
        payload = {**self.context(), 'prepare_limitations': prepared.limitations,
                   'synthesis_mode': synthesis_mode, 'missing_opinions': missing,
                   'upstream_opinions': opinions,
                   'pharmacy_checks': refs.checks_view(checks, compact=previous is None),
                   'pharmacy_targets': refs.chair_pharmacy_view(targets, opinions),
                   'upstream_isolated_items': [i.notice() for i in self.non_specialist_isolations(original)]}
        if self.medication_exposure_note:
            payload['medication_exposure_note'] = self.medication_exposure_note
        if previous is None and self.supplement_evidence(stage, 'orchestrator', payload):
            payload.update(self.context())
        semantic = previous is None and self.config.chair_interface == 'semantic'
        schema = ChairSynthesis if semantic else ChairDraft
        prompt = 'orchestrator.md' if semantic else 'orchestrator_legacy.md'
        if semantic:
            payload['prepared'] = {'patient_findings': [compact(row) for row in prepared.patient_findings]}
            projection = project_chair_context(payload)
            visible = projection['context'] if self.config.chair_projection else payload
            visible_sources = set(attached_sources(visible['upstream_opinions']))
            refs.chair_binding = {
                'prepared': visible['prepared'],
                'upstream_opinions': opinions,
                'independent_judgments': projection['context']['independent_judgments'],
                'source_paths': {ref: path for ref, path in refs.by_id.items() if ref in visible_sources},
            }
            payload = label_chair_judgments(visible, projection['judgment_registry'])
            self.write('chair_handoff_audit.json', {
                'projection_enabled': self.config.chair_projection,
                'judgment_registry': projection['judgment_registry'],
                'retention_ledger': projection['retention_ledger'],
                'retention_invariants': projection['retention_invariants'],
                'visible_source_paths': refs.chair_binding['source_paths'],
            })
        if previous is not None:
            historical = historical or isinstance(previous, dict)
            schema, prompt = DraftRevision, 'revise.md'
            draft = refs.draft_view(original)
            visible_findings = refs.findings_view(findings)
            payload.update(draft_to_revise=draft, draft_sha256=digest(previous), findings=visible_findings)
            needs_sources = [row for finding, row in zip(findings, visible_findings, strict=True)
                             if is_revision_finding(finding) and not finding.repairable_with_current_sources]
            if needs_sources and self.supplement_evidence(stage, 'orchestrator', {
                    **payload, 'draft': draft, 'findings': needs_sources}):
                payload.update(self.context())
            if historical:
                payload['historical_input'] = '旧稿已有行动分配了本报告内 ID。补齐旧时序的行动链接，优先保留有效行动。'

        check = self.chair_validator(self.specialists, targets, checks, original=original, findings=findings)
        draft, _ = self.generate(stage, 'orchestrator', schema, prompt, payload, check=check, refs=refs)
        if draft and previous is not None:
            self.revision_edits = self.last_submission.model_copy(deep=True)
            self.revision_original = MDTDraft.model_validate(previous).model_copy(deep=True)
            self.write('drafts/revision_edits.json', self.revision_edits)
        return draft

    def chair_validator(self, specialists, targets, checks, *, original=None, findings=()):
        patient = {span.id: span.text for span in self.spans}
        evidence = {item.id: item for item in self.evidence}
        revision_base = original.model_copy(update={'actions': action_statuses(original.actions, targets, checks)}) \
            if original is not None else None

        def check(value):
            if original is not None:
                indices = [i for field in DRAFT_SECTIONS for edit in getattr(value, field) for i in edit.finding_indices]
                if any(i >= len(findings) for i in [*indices, *value.no_action_reason_finding_indices]):
                    raise OutputValidationError('edit finding_indices must refer to the supplied initial findings')
                if value.no_action_reason_finding_indices and not value.no_action_reason:
                    raise OutputValidationError('link findings to the actual replacement no_action_reason')
            draft = apply_revision(revision_base, value) if revision_base is not None else value
            problems = []
            for validator in (lambda d: validate_dispositions(d, specialists),
                              lambda d: validate_draft_structure(d, patient_text=patient,
                                                                 previous=revision_base)):
                try:
                    validator(draft)
                except LocalError as exc:
                    problems.extend(exc.problems)
            if problems:
                raise LocalError(*(revision_problems(original, value, problems) if original is not None else problems))
            validate_refs(handoff_dump(draft), set(patient), set(evidence), patient_text=patient)
            fresh_ids = set()
            if original is not None:
                prior_changes = {action.action_id: action.pharmacy_change for action in original.actions}
                fresh_ids.update(action.action_id for action in draft.actions
                                 if action.pharmacy_change and action.pharmacy_change != prior_changes.get(action.action_id))
                fresh_ids.update(edit.replacement.action_id for edit in value.actions
                                 if edit.replacement and edit.replacement.pharmacy_change)
            draft.actions = action_statuses(draft.actions, targets, checks, fresh_ids=fresh_ids)
            return draft

        return check

    def non_specialist_isolations(self, draft=None):
        items = [item for record in self.stages if record.stage == 'prepare' for item in record.isolated_items]
        if draft is None or not self.delta_targets or not self.delta_isolations:
            return items
        current = action_targets(draft.actions, 'chair_delta')
        matched = {key for action in draft.actions if action.pharmacy_match for key in action.pharmacy_match.check_targets}
        active = {t.id for t in self.delta_targets if t in current or t.id in matched}
        # A check with no resolvable target remains a limitation while any target
        # from the originating delta is still relevant to the selected draft.
        return items + [item for key, item in self.delta_isolations if key in active or (key is None and active)]

    def delta_scope(self, draft):
        requested = delta_targets(draft.actions, self.pharmacy_targets, self.base_pharmacy_checks(), owner='chair_delta')
        current = action_targets(draft.actions, 'chair_delta')
        previous = {target.id: target for target in self.delta_targets}
        requested_ids = {target.id for target in requested}
        objections = {check.target for check in self.delta_checks if check.status == 'unsafe'}
        retained = []
        for target in current:
            old = previous.get(target.id)
            if old is not None and target.id not in self.delta_missing and (
                    (target.id in requested_ids and old == target)
                    or (target.id in objections and same_delta_scope(old, target))):
                retained.append(old)
        retained_by_id = {target.id: target for target in retained}
        targets = [target for target in requested if target.id not in retained_by_id]
        effective = [retained_by_id.get(target.id, target) for target in current
                     if target.id in retained_by_id or target.id in requested_ids]
        return effective, retained, targets

    def retain_delta_scope(self, current, retained, targets):
        retained_ids = {target.id for target in retained}
        self.delta_checks = [check for check in self.delta_checks if check.target in retained_ids]
        self.delta_isolations = [(key, item) for key, item in self.delta_isolations
                                 if key in retained_ids or (key is None and retained_ids)]
        self.delta_targets = current
        self.delta_missing = {target.id for target in targets}

    def review_changes(self, draft, *, pharmacy_prefix=None):
        if draft is None:
            return draft
        observe = self.config.budget_mode == 'observe'
        current, retained, targets = self.delta_scope(draft)
        if not observe and any(record.stage == 'pharmacy_delta' for record in self.stages):
            # Keep the originating scope for checks inherited by the Chair validator.
            matched = {key for action in draft.actions if action.pharmacy_match
                       for key in action.pharmacy_match.check_targets}
            retained_by_id = {target.id: target for target in retained}
            retained_by_id.update((target.id, target) for target in self.delta_targets
                                  if target.id in matched and target.id not in self.delta_missing)
            retained = list(retained_by_id.values())
            targets = [target for target in targets if target.id not in retained_by_id]
            self.retain_delta_scope([*retained, *targets], retained, targets)
            return draft
        self.retain_delta_scope(current, retained, targets)
        if not targets:
            coverage, checks = self.pharmacy_coverage()
            return draft.model_copy(update={'actions': action_statuses(draft.actions, coverage, checks)})
        if not self.config.allow_pharmacy_delta:
            self.skip('pharmacy_delta', 'oncology_pharmacy', '本次运行关闭药学增量复核。')
            coverage, checks = self.pharmacy_coverage()
            return draft.model_copy(update={'actions': action_statuses(draft.actions, coverage, checks)})
        if (self.frozen_evidence is None and 'label' in self.config.external_tools
                and self.execution_kind != 'offline_replay'):
            self.retrieval.labels(targets, phase='pharmacy_delta')
            self.evidence = self.retrieval.registry.items
        prior = [*self.pharmacy_targets, *retained]
        if pharmacy_prefix is None:
            pharmacy_prefix = f'D{uuid4().hex[:10]}.'
        refs = LocalReferences(self.specialists, [*prior, *targets], draft, pharmacy_prefix=pharmacy_prefix)
        payload = {**self.context(), 'draft_sha256': digest(draft),
                   'pharmacy_targets': refs.pharmacy_view(targets),
                   'prior_pharmacy_targets': refs.pharmacy_view(prior),
                   'draft_actions': refs.draft_view(draft)['actions'],
                   'upstream_opinions': refs.specialist_view(self.specialists)}

        if self.supplement_evidence('pharmacy_delta', 'oncology_pharmacy',
                                    {**payload, 'draft': {'actions': payload['draft_actions']}}):
            payload.update(self.context())

        def check(output):
            output.checks = complete_checks(output.checks, targets, {item.id: item for item in self.evidence},
                                            fill_missing=False)
            return output

        output, record = self.generate('pharmacy_delta', 'oncology_pharmacy', PharmacyDeltaOutput,
                                       'pharmacy_delta.md', payload, check=check, refs=refs)
        self.delta_isolations.extend(bind_delta_isolations(record.isolated_items, targets, refs.by_id))
        if output is not None:
            self.delta_checks.extend(output.checks)
            self.delta_missing.difference_update(check.target for check in output.checks)
        coverage, checks = self.pharmacy_coverage()
        return draft.model_copy(update={'actions': action_statuses(draft.actions, coverage, checks)})

    def audit_inputs(self, draft, *, initial=None, prior=None, edits=None, prior_pharmacy=None,
                     include_episode_responses=True):
        """Build the visible review snapshot and its validator without dispatching or certifying a review."""
        repeated = repeated_source_assertions(draft, self.specialists, include_episode_responses=include_episode_responses)
        corrected = (corrective_targets(draft) - repeated
                     - {row.target for row in draft.specialist_dispositions if row.source_status == 'unresolved'})
        eligible = audit_eligible_actions(draft)
        identifier = digest(draft)
        pharmacy_targets, checks = self.pharmacy_coverage()
        refs = LocalReferences(self.specialists, pharmacy_targets, draft, include_episode_responses=include_episode_responses)
        payload = {**self.context(), 'draft': refs.draft_view(draft), 'draft_sha256': identifier,
                   'upstream_isolated_items': [i.notice() for i in self.non_specialist_isolations(draft)],
                   'upstream_opinions': refs.specialist_view(self.specialists),
                   'source_opinion_targets': sorted(refs.by_path[k] for k in corrected), 'eligible_pharmacy_action_ids': eligible,
                   'corrected_assertions_repeated_in_decision': sorted(refs.by_path[k] for k in repeated),
                   'pharmacy_targets': refs.pharmacy_view(pharmacy_targets),
                   'pharmacy_checks': refs.checks_view(checks)}
        prior_findings = [*prior.findings, *prior.unresolved_prior_findings] if prior else []
        if prior is not None:
            if digest(initial) != prior.draft_sha256:
                raise ValueError('prior review does not correspond to the supplied original draft')
            payload['prior_draft_sha256'] = prior.draft_sha256
            payload.update(prior_audit_view(MDTDraft.model_validate(initial), prior_findings, self.specialists,
                           refs, edits, pharmacy_targets=pharmacy_targets, prior_pharmacy=prior_pharmacy,
                           include_episode_responses=include_episode_responses))
        return payload, refs, audit_output_check(draft, prior_findings)

    def audit(self, draft, *, initial=None, prior=None, edits=None, prior_pharmacy=None,
              include_episode_responses=True, carried_followups=()):
        if (initial is None) != (prior is None) or (prior is not None and not self.audit_matches(initial, prior)):
            raise ValueError('re-review requires the independently reviewed original from this run')
        if prior is not None and prior_pharmacy is None:
            raise ValueError('re-review requires the pharmacy scope of the prior draft')
        stage = 'evidence_auditor' if initial is None else 're_review'
        if self.config.disable_auditor:
            self.skip(stage, 'evidence_auditor', '本次运行关闭流程内独立审核。')
            return None
        if draft is None:
            self.skip(stage, 'evidence_auditor', '没有生成可审核的主席稿。')
            return None
        schema = AuditorOutput if initial is None else ReReviewOutput
        payload, refs, check = self.audit_inputs(draft, initial=initial, prior=prior, edits=edits,
                                                prior_pharmacy=prior_pharmacy,
                                                include_episode_responses=include_episode_responses)
        def carried_view(current_refs):
            rows = []
            for item in carried_followups:
                target_id = current_refs.action_labels.get(item.target_action_id, 'report')
                finding = item.finding.model_copy(update={'target': target_id}).model_dump(mode='json')
                rows.append({'finding': finding})
            return rows

        if carried_followups:
            payload['carried_review_findings'] = carried_view(refs)
        if self.supplement_evidence(stage, 'evidence_auditor', {
                **payload, 'clinical_questions': [finding.required_change for finding in
                                                 [*(prior.findings + prior.unresolved_prior_findings if prior else []),
                                                   *(item.finding for item in carried_followups)]]}):
            payload, refs, check = self.audit_inputs(draft, initial=initial, prior=prior, edits=edits,
                                                    prior_pharmacy=prior_pharmacy,
                                                    include_episode_responses=include_episode_responses)
            if carried_followups:
                payload['carried_review_findings'] = carried_view(refs)
        if memory := self.audit_memory_context():
            payload[AUDIT_METADATA] = memory
            schema = MemoryAuditorOutput if initial is None else MemoryReReviewOutput
        scope_sha256 = None
        if self.frozen_evidence is not None:
            scope = {'targets': self.pharmacy_targets, 'checks': self.base_pharmacy_checks(),
                     'delta_targets': self.delta_targets, 'delta_checks': self.delta_checks}
            self.write(f'{self.stage_directory(stage)}/audit_pharmacy_scope.json', scope)
            scope_sha256 = digest(scope)
        result, record = self.generate(stage, 'evidence_auditor', schema, 'evidence_auditor.md', payload, check=check, refs=refs)
        return self._record_review(draft, payload, refs, result, record, initial=initial, prior=prior, edits=edits,
                                   scope_sha256=scope_sha256)

    def _record_review(self, draft, payload, refs, result, record, *, initial=None, prior=None, edits=None,
                       scope_sha256=None):
        stage = record.stage
        if (digest(draft) != payload['draft_sha256'] or record.draft_sha256 != payload['draft_sha256']
                or result is not None and digest(result) != record.output_sha256):
            raise ValueError('review receipt does not match its draft and submitted output')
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
        submitted_resolutions = set(result.resolved_prior_findings) if isinstance(result, ReReviewOutput) else set()
        verified = set()
        if refs.resolvable_findings is not None:
            if any(finding_id(i) not in refs.resolvable_findings for i in submitted_resolutions):
                raise ValueError('scoped re-review attempted to close a finding outside the accepted revision')
            verified = submitted_resolutions
            unresolved = [finding for i, finding in enumerate(prior_findings) if i not in verified]
        else:
            unresolved = unresolved_findings(MDTDraft.model_validate(initial), draft, prior_findings, result, edits,
                                             repeated=repeated, verified=verified) if prior else []
            unverified = sorted(submitted_resolutions - verified)
            if unverified:
                notes.append('重审申报关闭、仍待核对闭合情况的问题编号 '
                             + '、'.join(finding_id(i) for i in unverified) + '。')
        findings = None
        if result is not None:
            # Keep the original unresolved source issue even if the auditor repeats it.
            findings = [finding for finding in result.findings
                        if not (finding.severity == 'minor' and finding in unresolved)]
            unresolved = [finding for finding in unresolved if finding not in findings]
        review = ReviewRecord(run_id=self.run_dir.name, draft_sha256=payload['draft_sha256'],
                            execution=record, findings=findings,
                            verification_notes=notes,
                            unresolved_prior_findings=unresolved,
                            confirmed_pharmacy_actions=result.confirmed_pharmacy_actions if result else [],
                            resolved_prior_findings=sorted(verified),
                            memory_overtriggered_ids=getattr(result, 'memory_overtriggered_ids', None),
                            pharmacy_scope_sha256=scope_sha256)
        if result is not None and record.call_indices:
            review_digest = digest(review)
            self.review_digests[self.review_key(record)] = review_digest
            if record.stage == 'evidence_auditor':
                self.review_digests.setdefault('evidence_auditor', review_digest)
            if self.audit_matches(draft, review):
                self.record_disputed_observations(draft, review)
        self.review_history.append(review.model_copy(deep=True))
        return review

    def retain_carried_review_findings(self, review, selected_draft, attempted_draft, findings):
        mapped = []
        for finding in findings:
            if finding.scope != 'decision' or finding.severity not in {'critical', 'major'}:
                continue
            action = _unchanged_action_for_finding(finding, selected_draft, attempted_draft)
            if action is not None:
                mapped.append((finding, action.action_id))
        if not mapped:
            return review, []

        details = '；'.join(
            f"{action_id}（{finding.target}，P={'、'.join(finding.p_refs) or '无'}，"
            f"E={'、'.join(finding.e_refs) or '无'}）"
            for finding, action_id in mapped)
        note = (f'本轮重审绑定未选稿 {review.draft_sha256}。问题 {details} 对应本轮未修改且仍保留在当前选稿中的行动，'
                '所引 P/E 均仍属于该行动的来源范围。此项审核知识已作为定点修订输入，当前重审回执不构成所选稿的配对审核。')
        updated = review.model_copy(update={'verification_notes': [*review.verification_notes, note]})
        if not self.review_history or self.review_history[-1].draft_sha256 != review.draft_sha256:
            raise ValueError('carried review finding must follow its recorded review')
        self.review_history[-1] = updated
        self.review_digests[self.review_key(updated.execution)] = digest(updated)
        if updated.execution.stage == 'evidence_auditor':
            self.review_digests.setdefault('evidence_auditor', digest(updated))
        source_review_sha256 = digest(updated)
        followups = [ReviewFollowup(
            source_run_id=updated.run_id or self.run_dir.name,
            source_review_sha256=source_review_sha256,
            source_draft_sha256=updated.draft_sha256,
            selected_draft_sha256=digest(selected_draft),
            target_action_id=action_id,
            finding=finding,
        ) for finding, action_id in mapped]
        return updated, followups

    def record_disputed_observations(self, draft, review):
        # Resolve indices against the draft and source opinions actually audited.
        # A later Chair revision does not rewrite the frozen specialist submissions.
        targets = {finding.target for finding in review.findings
                   if finding.severity in {'critical', 'major'}
                   and finding.category in {'patient_fact', 'contradiction'}}
        rows = [row for field in ('timeline', 'current_status', 'sequence', 'specialist_differences', 'specialist_dispositions')
                for index, row in enumerate(getattr(draft, field))
                if f'{field}/{index}' in targets]
        opinions = {run.record.role: run for run in self.specialists}
        for target in targets:
            parts = target.split('/')
            if parts[0] == 'specialists' and len(parts) > 2 and parts[1] in opinions:
                row = specialist_object(opinions[parts[1]], target)
                if isinstance(row, (PatientFinding, AssessmentItem)):
                    rows.append(row)
                elif isinstance(row, TreatmentEpisode):
                    rows.extend(row.responses)
        self.disputed_observations.extend(rows)

    @staticmethod
    def review_key(record):
        return f'{record.stage}/{record.call_indices[0]}' if record.call_indices else None

    def revise_and_reaudit(self, prepared, initial, review):
        def revision_findings(review):
            return [finding for finding in [*review.findings, *review.unresolved_prior_findings]
                    if is_revision_finding(finding)]

        row_keys = revision_row_keys(initial) if initial is not None else {}
        if not self.audit_matches(initial, review):
            return initial, review, row_keys
        carried_followups = [item for item in self.review_followups
                             if _action_by_id(item.target_action_id, initial) is not None]
        pending = revision_findings(review)
        pending.extend(item for followup in carried_followups
                       if (item := _finding_for_action(followup.finding, followup.target_action_id, initial))
                       is not None and item not in pending)
        if not pending:
            return initial, review, row_keys
        if not self.config.allow_revision:
            self.skip('revise', 'orchestrator', '本次运行关闭自动修订。')
            return initial, review, row_keys
        observe = self.config.budget_mode == 'observe'
        recovery = ('revise', 're_review')
        if not observe and not self.budget.can_reserve(recovery if self.config.governed else recovery * 2):
            self.skip('revise', 'orchestrator', '所选研究模式的修订与重审预算不足。')
            return initial, review, row_keys
        draft = initial
        seen_drafts = {digest(draft)}
        seen_issues = finding_issue_keys(row_keys, pending)
        revisited_topics = set()
        rounds = []
        while pending:
            directory = f'drafts/revisions/round_{len(rounds) + 1:03d}'
            selected_before_attempt = draft
            active_carried_followups = carried_followups
            receipt = {'original_sha256': review.draft_sha256, 'prior_review_sha256': digest(review)}
            if self.frozen_evidence is not None and active_carried_followups:
                receipt['carried_inputs'] = [item.model_dump(mode='json') for item in active_carried_followups]
            rounds.append(receipt)
            selected_edits = self.revision_edits, self.revision_original
            # Audit the exact effective draft including its own pharmacy coverage.
            selected_delta = self.delta_targets, self.delta_checks, self.delta_isolations, self.delta_missing
            prior_pharmacy = self.pharmacy_coverage()
            findings = [*review.findings, *review.unresolved_prior_findings]
            findings.extend(item for followup in active_carried_followups
                            if (item := _finding_for_action(followup.finding, followup.target_action_id, draft))
                            is not None and item not in findings)
            self.write(f'{directory}/original.json', draft)
            self.write(f'{directory}/prior_review.json', review)
            revision = self.chair(prepared, previous=draft, findings=findings)
            if revision is None:
                self.skip('re_review', 'evidence_auditor', '修订未产生有效稿件。')
                receipt['status'] = 'revision_unavailable'
                self.write('drafts/revision_rounds.json', rounds)
                break
            revision = self.review_changes(revision)
            identifier = digest(revision)
            receipt['draft_sha256'] = identifier
            self.write(f'{directory}/edits.json', self.revision_edits)
            if self.frozen_evidence is not None:
                self.write(f'{directory}/pharmacy_delta_checks.json', self.delta_checks)
                receipt.update(edits_sha256=digest(self.revision_edits),
                               pharmacy_delta_checks_sha256=digest(self.delta_checks))
            self.write(f'{directory}/draft.json', revision)
            if observe and identifier in seen_drafts:
                receipt['status'] = 'draft_repeated'
            else:
                reassessment = self.audit(revision, initial=draft, prior=review, edits=self.revision_edits,
                                          prior_pharmacy=prior_pharmacy,
                                          carried_followups=active_carried_followups)
                self.write(f'{directory}/review.json', reassessment)
                receipt['review_sha256'] = digest(reassessment)
                paired = self.audit_matches(revision, reassessment)
                # Keep the first attempt available to legacy readers.
                if len(rounds) == 1:
                    self.write('drafts/revision.json', revision)
                    self.write('drafts/revision_review.json', reassessment)
                if paired:
                    seen_drafts.add(identifier)
                    before, after = review.material_findings, reassessment.material_findings
                    revised_keys = revision_row_keys(revision, previous=row_keys, edits=self.revision_edits,
                                                     round_number=len(rounds))
                    old_risk, risk = (
                        (len(finding_issue_keys(keys, [item for item in rows if item.severity == 'critical'])),
                         len(finding_issue_keys(keys, rows)), len(unresolved_draft_sources(candidate)))
                        for keys, rows, candidate in ((row_keys, before, draft), (revised_keys, after, revision))
                    )
                    next_pending = revision_findings(reassessment)
                    previous_issues = finding_issue_keys(row_keys, pending)
                    issues = finding_issue_keys(revised_keys, next_pending)
                    closed = finding_issue_keys(row_keys, [findings[i] for i in reassessment.resolved_prior_findings
                                                           if is_revision_finding(findings[i])])
                    new_issues = issues - previous_issues
                    revisited = finding_topics(new_issues) & finding_topics(seen_issues)
                    new_material_findings, new_carried_findings = _new_material_review_findings(
                        before, after, draft, revision)
                    carried_review_knowledge = (
                        bool(new_material_findings)
                        and len(new_carried_findings) == len(new_material_findings)
                        and risk[2] <= old_risk[2]
                        and risk[0] - old_risk[0] <= sum(item.severity == 'critical' for item in new_carried_findings)
                        and risk[1] - old_risk[1] <= len(finding_issue_keys(
                            revised_keys, new_carried_findings) - finding_issue_keys(row_keys, before))
                    )
                    advancing = risk < old_risk or (
                        risk == old_risk and bool(closed - issues)
                        and new_issues.isdisjoint(seen_issues)
                        and (len(issues) < len(previous_issues) or revisited.isdisjoint(revisited_topics)))
                    if advancing and risk == old_risk:
                        # Allow a distinct correction on the same row. Repeated restatements
                        # need an audited reduction in unresolved issues to extend the loop.
                        revisited_topics.update(revisited)
                    if risk <= old_risk or carried_review_knowledge:
                        if len(rounds) > 1:
                            self.write('drafts/revision.json', revision)
                            self.write('drafts/revision_review.json', reassessment)
                        if carried_review_knowledge:
                            receipt['new_findings_on_unchanged_actions'] = [
                                {'target': item.target, 'p_refs': item.p_refs, 'e_refs': item.e_refs}
                                for item in new_carried_findings]
                        seen_issues.update(issues)
                        draft, review, row_keys = revision, reassessment, revised_keys
                        if active_carried_followups:
                            retained_followups = []
                            for item in self.review_followups:
                                if item not in active_carried_followups:
                                    retained_followups.append(item)
                                    continue
                                prior_action = _action_by_id(item.target_action_id, selected_before_attempt)
                                current_action = _action_by_id(item.target_action_id, revision)
                                changed = (prior_action is not None and current_action is not None
                                           and prior_action.model_dump(mode='json', exclude={'action_id'})
                                           != current_action.model_dump(mode='json', exclude={'action_id'}))
                                mapped_finding = item.finding.model_copy(
                                    update={'target': f'actions/{item.target_action_id}'})
                                current_finding = any(
                                    _review_finding_signature(finding, revision)
                                    == _review_finding_signature(mapped_finding, selected_before_attempt)
                                    for finding in reassessment.findings or ())
                                if current_action is not None and not changed and not current_finding:
                                    retained_followups.append(item.model_copy(update={
                                        'selected_draft_sha256': digest(revision),
                                        'status': 'not_reaffirmed_on_selected_draft',
                                    }))
                            self.review_followups = retained_followups
                            carried_followups = [item for item in retained_followups
                                                 if item.target_action_id in {a.action_id for a in revision.actions}]
                        pending = next_pending
                        receipt['status'] = ('reviewed' if advancing or carried_review_knowledge or not observe
                                             else 'reviewed_without_progress')
                        self.write('drafts/revision_rounds.json', rounds)
                        if ((carried_review_knowledge and self.budget.can_reserve(recovery))
                                or observe and advancing):
                            continue
                        break
                    if new_carried_findings:
                        reassessment, followups = self.retain_carried_review_findings(
                            reassessment,
                            selected_before_attempt,
                            revision,
                            new_carried_findings,
                        )
                        positions = {_review_followup_signature(item): index
                                     for index, item in enumerate(self.review_followups)}
                        refreshed_followups = []
                        for item in followups:
                            key = _review_followup_signature(item)
                            index = positions.get(key)
                            if index is None:
                                positions[key] = len(self.review_followups)
                                self.review_followups.append(item)
                                refreshed_followups.append(item)
                            elif self.review_followups[index] != item:
                                self.review_followups[index] = item
                                refreshed_followups.append(item)
                        receipt['review_sha256'] = digest(reassessment)
                        receipt['unselected_review_findings'] = [
                            item.model_dump(mode='json') for item in refreshed_followups]
                        if refreshed_followups:
                            self.write(f'{directory}/review.json', reassessment)
                            if len(rounds) == 1:
                                self.write('drafts/revision_review.json', reassessment)
                        if refreshed_followups and self.budget.can_reserve(recovery):
                            selected_action_ids = {action.action_id for action in draft.actions}
                            carried_followups = [item for item in self.review_followups
                                                 if item.target_action_id in selected_action_ids]
                            pending = [item.finding for item in carried_followups]
                            receipt['status'] = 'reviewed_with_carried_findings'
                            self.write('drafts/revision_rounds.json', rounds)
                            continue
                    receipt['status'] = 'reviewed_without_progress'
                else:
                    receipt['status'] = 'review_unavailable'
            self.revision_edits, self.revision_original = selected_edits
            self.delta_targets, self.delta_checks, self.delta_isolations, self.delta_missing = selected_delta
            if self.revision_edits is not None:
                self.write('drafts/revision_edits.json', self.revision_edits)
            self.write('drafts/revision_rounds.json', rounds)
            break
        return draft, review, row_keys

    def audit_matches(self, draft, review):
        if draft is None or review is None:
            return False
        identifier = digest(draft)
        record = review.execution
        if (record.role != 'evidence_auditor' or record.stage not in {'evidence_auditor', 're_review'}
                or record.candidate_integrity == 'partial' or record.isolated_items
                or record.execution_status != 'completed' or review.findings is None or record.draft_sha256 != identifier
                or review.draft_sha256 != identifier or review.run_id != self.run_dir.name
                or self.review_digests.get(self.review_key(record)) != digest(review)):
            return False
        return any(1 <= index <= len(self.budget.calls)
                   and self.budget.calls[index - 1].stage == record.stage
                   and self.budget.calls[index - 1].draft_sha256 == identifier
                   and self.budget.calls[index - 1].status == 'completed' for index in record.call_indices)

    def finalize(self, prepared, draft, review):
        affected = {run.record.role for run in self.specialists if run.record.execution_status in {'failed', 'not_attempted'}}
        preparation_failed = not self.single_model and not any(
            record.stage == 'prepare' and record.execution_status == 'completed' for record in self.stages)
        status = 'incomplete' if affected or preparation_failed or draft is None else 'complete'
        limitations = [self.medication_exposure_note] if self.medication_exposure_note else []
        if affected:
            names = '、'.join(ROLE_NAMES[role] for role in sorted(affected))
            limitations.append(f'缺少{names}评估。依赖这些意见的判断需相应科室复核。')
        if preparation_failed:
            limitations.append('自动准备失败。患者资料由原始病历和各科观察核对。')
        if self.execution_kind == 'continued':
            limitations.append('本次从既有执行记录续跑，执行来源见 execution.json。')
        if draft is None:
            limitations.append('主席稿未生成。综合优先级与治疗时序由 MDT 团队核查。')
        reviewed = self.audit_matches(draft, review)
        if draft and not reviewed:
            limitations.append('当前主席稿缺少配对的独立证据审核。综合行动供 MDT 讨论，需另行核查。')
        if not self.evidence:
            limitations.append('本次取证未登记可用外部原文。相关疗效、安全及参数需要补证。')
        isolated = [item for record in self.stages if record.stage in SPECIALTY_MODELS
                    for item in record.isolated_items]
        isolated.extend(self.non_specialist_isolations(draft))
        if draft:
            isolated.extend(draft.unresolved_items)
        if isolated:
            limitations.append(f'有 {len(isolated)} 个未核实的隔离条目，独审及各科需结合原件核查。')
        if draft and self.delta_missing:
            limitations.append('药学增量复核仍有缺项，实施前须核对受影响行动的药学条件。')

        self.retrieval.freeze()
        if draft is None or self.config.disable_auditor:
            review_status = 'not_generated'
        elif not reviewed:
            review_status = 'unavailable'
        elif review.material_findings:
            review_status = 'major_findings'
        else:
            review_status = 'reviewed'
        confirmed = review.confirmed_pharmacy_actions if reviewed else []
        decision = draft.model_copy(update={'actions': audited_actions(draft.actions, confirmed)}) if draft else None
        timeline = draft.timeline if draft else prepared.patient_findings
        dates = (row.observation_date for row in timeline if row.date_precision == 'day'
                 and not disputed_observation(row, self.disputed_observations))
        report = MDTReport(
            status=status, input_sha256=self.input_sha256, clinical_as_of=self.clinical_as_of,
            knowledge_cutoff=self.knowledge_cutoff, patient_sources=self.spans, timeline=timeline,
            last_observation_date=max(dates, default=None), evidence=self.evidence,
            specialists=[SpecialistSection(record=SpecialistStatus(role=run.record.role,
                         execution_status=run.record.execution_status), opinion=run.opinion) for run in self.specialists],
            initial_input_limitations=prepared.limitations if not preparation_failed else [],
            limitations=limitations, review_status=review_status, decision=decision,
            specialist_dispositions=draft.specialist_dispositions if draft else [],
            selected_draft_sha256=digest(draft) if draft else None,
            selected_review_stage=review.execution.stage if reviewed else None,
            pharmacy_delta_checks=selected_delta_checks(draft.actions if draft else (), self.delta_targets,
                                                       self.delta_checks, confirmed),
            audit_findings=[*review.findings, *review.unresolved_prior_findings] if reviewed else None,
            review_followups=[item.model_copy(deep=True) for item in self.review_followups
                              if draft and _action_by_id(item.target_action_id, draft) is not None],
            audit_verification_notes=review.verification_notes if reviewed else [],
            chair_readiness=self.chair_readiness, synthesis_mode=self.synthesis_mode,
        )
        if draft or self.specialists:
            research = report.model_copy(update={
                'isolated_items': isolated,
                'review_history': self.review_history,
                'revision_edits': self.revision_edits if report.selected_review_stage == 're_review' else None,
            })
            self.write('drafts/research_review.json', research)
            atomic_write_text(self.run_dir / 'drafts/research_review.md',
                              render_markdown(research, research=True, initial=self.revision_original,
                                              revision_edits=research.revision_edits,
                                              disputed_observations=self.disputed_observations))
        if draft is not None and self.frozen_evidence is not None:
            self.write('drafts/selected.json', draft)
        self.write('report.json', report)
        atomic_write_text(self.run_dir / 'report.md', render_markdown(report, disputed_observations=self.disputed_observations))
        review_digests = dict(self.review_digests)
        if reviewed and report.selected_review_stage == 're_review':
            review_digests['re_review'] = review_digests[self.review_key(review.execution)]
        self.checkpoint(status, finished_at=_utc_now(), report_sha256=digest(report),
                        selected_draft_sha256=report.selected_draft_sha256, review_status=review_status,
                        review_sha256=review_digests,
                        selected_review_sha256=digest(review) if reviewed else None)
        return RunResult(run_dir=self.run_dir, report=report, stages=self.stages, model_requests=self.budget.totals()[0],
                         tool_calls=len(self.budget.tool_operations))

    def finish_handoff(self, prepared):
        missing_upstream = any(r.role in {'prepare', 'primary_oncology'} and r.execution_status != 'completed'
                               for r in self.stages)
        pharmacy = next((r.opinion for r in self.specialists if r.record.role == 'oncology_pharmacy'), None)
        medication_review = pharmacy.specialty_details.medication_coverage if pharmacy else None
        exposures = any(target.kind == 'actual_medication' for target in self.pharmacy_targets)
        exposure_verified = self.config.upstream_interface == 'legacy' or bool(medication_review and (
            (medication_review.status == 'extracted' and exposures)
            or (medication_review.status == prepared.medication_coverage == 'no_relevant_exposure' and not exposures)
        ))
        self.medication_exposure_note = None if exposure_verified else EXPOSURE_LIMITATION
        checks = self.base_pharmacy_checks()
        self.write('roles/oncology_pharmacy/reconciliation.json', {'targets': self.pharmacy_targets,
                   'checks': checks, 'upstream_missing': missing_upstream,
                   'prepare_medication_coverage': prepared.medication_coverage,
                   'pharmacy_medication_coverage': medication_review, 'exposure_verified': exposure_verified})
        self.evidence = self.retrieval.registry.items
        self.write('sources/evidence.json', self.evidence)
        self.chair_readiness = assess_chair_readiness(
            self.specialists, self.pharmacy_targets, checks,
            authorized_not_applicable=self.config.authorized_not_applicable_roles,
        )
        self.synthesis_mode = 'final' if self.chair_readiness.final_ready else 'provisional'
        self.write('chair_readiness.json', self.chair_readiness)

    def initial_chair(self, prepared):
        if not self.chair_readiness.final_ready and not self.config.allow_provisional_synthesis:
            self.synthesis_mode = 'not_run'
            self.skip('orchestrator', 'orchestrator', 'Final Readiness 未通过，且本次运行禁用 Provisional Synthesis。')
            return None
        return self.chair(prepared, synthesis_mode=self.synthesis_mode, readiness=self.chair_readiness)

    def blind_review(self, draft):
        if draft is None:
            return
        refs = LocalReferences(draft=draft)
        payload = {**self.context(), 'draft': blind_audit_view(draft, refs), 'draft_sha256': digest(draft)}

        result, record = self.generate('evidence_auditor', 'evidence_auditor', AuditorOutput,
                                       'blind_audit.md', payload, check=blind_audit_check, refs=refs)
        review = ReviewRecord(run_id=self.run_dir.name, draft_sha256=digest(draft), execution=record,
                              findings=result.findings if result is not None else None)
        self.write('evaluation/blind_review.json', review)
        self.blind_review_sha256 = digest(review)

    def execute_single_model(self):
        draft, _ = self.generate('orchestrator', 'orchestrator', ChairSynthesis, 'single_llm.md', self.context(),
                                 check=self.chair_validator((), (), ()), allow_structure_retry=False)
        if draft is not None:
            self.write('drafts/initial.json', draft)
            self.initial_draft_sha256 = digest(draft)
        self.blind_review(draft)
        return self.finalize(Preparation(), draft, None)

    def execute(self, *, requested=INITIAL_STAGES, prepared=None, initial=None, component=False,
                archived_retrieval=(), prepare_catalog=None, prior_review=None):
        if self.config.governed:
            self.write('run_manifest.json', {
                'run_id': self.run_dir.name, 'input_sha256': self.input_sha256,
                'commit': self.git_commit, 'source_sha256': self.source_hash, 'source_files': self.source_files,
                'configuration': self.config, 'campaign_allocation': self.budget.campaign_allocation,
            })
            preflight = self.budget.preflight(self.reserve_after('prepare'))
            self.write('budget_preflight.json', preflight)
            if not preflight['feasible']:
                raise BudgetExhausted('infeasible governed preflight: ' + json.dumps(preflight['shortfalls'], sort_keys=True))
        self.checkpoint()
        self.write('sources/patient.json', self.spans)
        if self.frozen_evidence is not None:
            self.write('sources/evidence.json', self.evidence)
        if self.single_model:
            return self.execute_single_model()
        if 'prepare' in requested:
            prepared = self.prepare(catalog=[] if self.frozen_evidence is not None else prepare_catalog)
        elif (self.frozen_evidence is None and self.execution_kind != 'offline_replay'
              and ((set(requested).intersection(ClinicalRoles) - set(archived_retrieval))
                   or self.config.active_evidence and self.config.budget_mode == 'observe')):
            self.retrieval.load_catalog()
        prepared = prepared or Preparation(limitations=[PREPARATION_UNAVAILABLE])
        if (self.frozen_evidence is None and set(requested).intersection(ClinicalRoles)
                and 'shared' not in archived_retrieval):
            self.retrieval.retrieve('prepare', ('shared',), prepared.evidence_tasks)
        for group in (Foundation, Local):
            # Local roles share the same foundation snapshot, including when both are rerun.
            upstream = tuple(run for run in self.specialists if run.record.role in Foundation) if group == Local else ()
            active = tuple(role for role in group if role in requested)
            if active:
                self.active_stage = active[0]
                if self.frozen_evidence is None:
                    self.retrieval.retrieve(active[0], tuple(role for role in active if role not in archived_retrieval),
                                            prepared.evidence_tasks)
                for role in active:
                    self.specialist(role, prepared, upstream)
        if 'oncology_pharmacy' in requested:
            self.pharmacy_targets = collect_targets(prepared, self.specialists)
            self.active_stage = 'oncology_pharmacy'
            if self.frozen_evidence is None and 'oncology_pharmacy' not in archived_retrieval:
                self.retrieval.labels(self.pharmacy_targets)
                self.retrieval.retrieve('oncology_pharmacy', ('oncology_pharmacy',), prepared.evidence_tasks)
            self.specialist('oncology_pharmacy', prepared, tuple(self.specialists))
        if set(requested).intersection({'orchestrator', 'evidence_auditor', 'revise'}):
            self.finish_handoff(prepared)
        if 'orchestrator' in requested:
            initial = self.initial_chair(prepared)
            if not component:
                initial = self.review_changes(initial)
        elif initial is not None:
            if not self.chair_readiness.final_ready and not self.config.allow_provisional_synthesis:
                self.synthesis_mode = 'not_run'
                initial = None
            elif not component:
                initial = self.review_changes(initial)
        if initial is not None:
            self.write('drafts/initial.json', initial)
            if self.frozen_evidence is not None:
                self.write('drafts/initial_pharmacy_delta_checks.json', self.delta_checks)
            self.initial_draft_sha256 = digest(initial)
            self.checkpoint()
        initial_review = None
        if 'evidence_auditor' in requested:
            initial_review = self.audit(initial)
            if initial_review:
                self.write('drafts/initial_review.json', initial_review)
        if 'revise' in requested:
            if prior_review is None:
                raise ValueError('revision debugging requires an archived draft and its paired initial review')
            if initial is None:
                self.skip('revise', 'orchestrator', 'Final Readiness 未通过，且本次运行禁用 Provisional Synthesis。')
            elif self.execution_kind != 'offline_replay' and not any(
                    is_revision_finding(finding) for finding in prior_review.findings):
                self.skip('revise', 'orchestrator', REVISION_NOT_NEEDED)
            else:
                revision = self.chair(prepared, previous=initial, findings=prior_review.findings)
                if revision is not None:
                    self.write('drafts/revision.json', revision)
        if component:
            self.checkpoint('component_finished', finished_at=_utc_now())
            return self.stages[-1]
        draft, review, _ = self.revise_and_reaudit(prepared, initial, initial_review)
        if self.blind_review_enabled:
            self.blind_review(draft)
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
            clinical_as_of=None, knowledge_cutoff=None, campaign=None, frozen_evidence=None,
            blind_review=False, single_model=False):
    if (single_model or blind_review) and (frozen_evidence is None or config.budget_mode != 'observe'):
        raise RuntimeError('comparative evaluation requires a frozen evidence snapshot and observe mode')
    if single_model and (not config.disable_auditor or config.memory_mode != 'none' or not blind_review):
        raise RuntimeError('single-model evaluation requires one synthesis request and an independent blind review')
    strict_provider = provider is None and config.model_name == MINIMAX_M4
    if provider is None:
        if config.provider not in LIVE_PROVIDERS:
            raise ValueError('test configuration requires an explicit test provider')
        provider = StageBoyue(config)
    validate_provider(config, provider)
    run = Run(config, output_root, provider, input_bytes=input_bytes, clinical_as_of=clinical_as_of,
              knowledge_cutoff=knowledge_cutoff, campaign=campaign, frozen_evidence=frozen_evidence,
              single_model=single_model, blind_review=blind_review, strict_provider=strict_provider)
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
