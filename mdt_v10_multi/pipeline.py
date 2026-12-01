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

from .budget import INITIAL_STAGES, GlobalBudget, MultiConfig, StageBoyue, _token
from .evidence import RunEvidence
from .pharmacy import action_statuses, collect_targets, complete_checks
from .render import render_markdown
from .models import (
    AuditorOutput, ClinicalRoles, Foundation, Local, MDTDraft, MDTReport, Preparation,
    ReviewRecord, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun,
)

PROMPTS = Path(__file__).with_name('prompts')
INPUT_SEPARATOR = '\n\n输入：\n'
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
                if field in {'p_refs', 'e_refs'} and isinstance(child, list):
                    allowed = patient_ids if field == 'p_refs' else evidence_ids
                    if set(child) - allowed:
                        raise OutputValidationError(f'{field} contains a reference outside the visible source view')
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)
        elif isinstance(node, str) and set(INLINE_REF.findall(node)) - (patient_ids | evidence_ids):
            raise OutputValidationError('inline reference outside the visible source view')

    visit(value.model_dump(mode='json'))


def upstream_view(specialists):
    return [{**run.record.handoff(), 'opinion': compact(run.opinion) if run.opinion is not None else None}
            for run in specialists]


def audit_targets(draft, specialists):
    targets = ['report']
    for field in ('current_status', 'timeline', 'actions', 'sequence', 'specialist_differences', 'decision_gaps', 'uncertainties'):
        targets.append(field)
        targets.extend(f'{field}/{index}' for index in range(len(getattr(draft, field))))
    targets.extend(f'specialists/{run.record.role}' for run in specialists)
    return targets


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
        self.specialists = []
        self.provider = provider
        self.llm = StructuredLLM(provider, config)
        self.budget = GlobalBudget(config, self.checkpoint)
        self.llm.budget = self.budget
        self.budget.receipt = self.record_provider_receipt
        self.evidence = []
        self.source_hash = _source_hash()
        self.git_commit = _current_commit()
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')
        self.run_dir = output_root.resolve() / f'{stamp}_{uuid4().hex[:12]}'
        self.run_dir.mkdir(parents=True, mode=0o700)
        self.checkpoint()
        self.write('sources/patient.json', self.spans)
        self.retrieval = RunEvidence(config, self.budget, knowledge_cutoff=self.knowledge_cutoff,
                                     clinical_as_of=self.clinical_as_of, spans=self.spans, save=self.write)
        self.pharmacy_targets = []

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
        if isinstance(response.get('id'), str):
            call.provider_request_id = response['id']
        usage = response.get('usage')
        usage = usage if isinstance(usage, dict) else {}
        if call.input_tokens is None:
            call.input_tokens = _token(usage, 'prompt_tokens')
        if call.output_tokens is None:
            call.output_tokens = _token(usage, 'completion_tokens')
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
            'stages': self.stages, 'model_calls': self.budget.calls, 'tool_operations': self.budget.tool_details,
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
        if stage not in INITIAL_STAGES:
            return ('re_review', 're_review') if stage == 'revise' else ()
        remaining = INITIAL_STAGES[INITIAL_STAGES.index(stage) + 1:]
        extra = tuple(task for task in ('orchestrator', 'evidence_auditor') if task in remaining)
        if extra and self.budget.can_reserve((stage, *remaining, *extra)):
            return (*remaining, *extra)
        return remaining

    def skip(self, stage, role, reason):
        record = RoleExecutionRecord(role=role, stage=stage, execution_status='not_attempted', detail=reason, elapsed_seconds=0)
        self.write(f'roles/{stage}/record.json', record)
        self.stages.append(record)
        self.checkpoint()
        return record

    def generate(self, stage, role, schema, prompt_file, payload, *, check=None):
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
        logging.getLogger(__name__).info('stage %s', stage)

        def validate(value):
            validate_refs(value, patient_ids, evidence_ids)
            return check(value) if check else value

        try:
            instruction = (PROMPTS / prompt_file).read_text(encoding='utf-8')
            prompt = instruction + INPUT_SEPARATOR + json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
            prompt_hash = hashlib.sha256(prompt.encode('utf-8')).hexdigest()
            wire_schema = schema.model_json_schema()
            if isinstance(self.provider, StageBoyue):
                self.provider.stage = stage
                wire_schema = self.provider._body(schema, prompt)['tools'][0]['function']['parameters']
            self.budget.start_stage(stage, wire_schema, self.reserve_after(stage), draft_sha256=payload.get('draft_sha256'))
            output = self.llm.generate(stage=stage, response_model=schema, prompt=prompt, validate_output=validate)
            status = getattr(output, 'execution_status', 'completed')
        except BudgetExhausted as exc:
            status = 'not_attempted' if first_call == len(self.budget.calls) else 'failed'
            detail = str(exc) if self.budget.pending is None else 'provider dispatch did not return a usable result'
            error_detail = str(exc)
        except (LLMCallError, OSError, UnicodeError) as exc:
            detail = ('模型输出或请求失败，参见本地执行记录。' if len(self.budget.calls) > first_call
                      else '请求配置或角色提示不可用。')
            error_detail = f'{type(exc).__name__}: {exc}'
        finally:
            if self.budget.pending is not None:
                self.budget.record(stage=stage, estimated=self.budget.pending.estimated_input_tokens,
                                   started=start, error='dispatch did not return a usable result')
        record = RoleExecutionRecord(
            role=role, stage=stage, execution_status=status, detail=detail,
            elapsed_seconds=time.monotonic() - start, input_sha256=prompt_hash,
            output_sha256=digest(output) if output is not None else None, draft_sha256=payload.get('draft_sha256'),
            call_indices=list(range(first_call + 1, len(self.budget.calls) + 1)), p_refs=p_refs, e_refs=e_refs,
        )
        role_dir = f'roles/{stage}'
        self.write(f'{role_dir}/record.json', record)
        if error_detail:
            self.write(f'{role_dir}/error.json', {'error': error_detail})
        if output is not None:
            self.write(f'{role_dir}/output.json', output)
        self.write(f'{role_dir}/candidates.json', self.llm.candidates[first_candidate:])
        if isinstance(self.provider, StageBoyue):
            replies = self.provider.responses[wire_start:]
            self.write(f'{role_dir}/provider_outputs.json', replies)
        self.stages.append(record)
        self.checkpoint()
        return output, record

    def prepare(self):
        self.budget.reserve = self.reserve_after('prepare')
        catalog = self.retrieval.load_catalog()
        payload = {**self.context(), 'available_guidelines': catalog}
        output, _ = self.generate('prepare', 'prepare', Preparation, 'prepare.md', payload,
                                  check=self.retrieval.validate_preparation)
        return output or Preparation(limitations=['自动准备不可用，后续角色以原始病历为依据。'])

    def specialist(self, role, prepared, upstream):
        evidence = self.retrieval.view(role, upstream)
        payload = {**self.context(evidence=evidence), 'role': role,
                   'prepared': compact(prepared.model_copy(update={'evidence_tasks': []})),
                   'upstream_opinions': upstream_view(upstream), 'retrieval_coverage': self.retrieval.coverage(role)}

        def check(output):
            output.proposed_actions = action_statuses(output.proposed_actions, (), ())
            if role == 'oncology_pharmacy' and self.pharmacy_targets and output.execution_status == 'not_applicable':
                raise OutputValidationError('pharmacy must assess the supplied medications or procedure targets')
            if role == 'oncology_pharmacy' and output.execution_status == 'completed':
                details = output.specialty_details
                details.checks = complete_checks(details.checks, self.pharmacy_targets, {item.id: item for item in evidence})
            return output

        if role == 'oncology_pharmacy':
            payload['pharmacy_targets'] = [compact(target) for target in self.pharmacy_targets]
        output, record = self.generate(role, role, SPECIALTY_MODELS[role], f'roles/{role}.md', payload, check=check)
        self.specialists.append(SpecialistRun(record=record, opinion=output))

    def pharmacy_checks(self):
        opinion = self.specialists[-1].opinion
        return opinion.specialty_details.checks if opinion is not None and opinion.execution_status == 'completed' else []

    def chair(self, prepared):
        payload = {**self.context(), 'prepare_limitations': prepared.limitations,
                   'upstream_opinions': upstream_view(self.specialists),
                   'pharmacy_targets': [compact(target) for target in self.pharmacy_targets]}

        def check(draft):
            active = {run.record.role for run in self.specialists if run.record.execution_status == 'completed'}
            if any(set(item.roles) - active for item in draft.specialist_differences):
                raise OutputValidationError('a difference must refer to completed specialists')
            draft.actions = action_statuses(draft.actions, self.pharmacy_targets, self.pharmacy_checks())
            return draft

        draft, _ = self.generate('orchestrator', 'orchestrator', MDTDraft, 'orchestrator.md', payload, check=check)
        return draft

    def audit(self, draft):
        if draft is None:
            self.skip('evidence_auditor', 'evidence_auditor', '没有生成可审核的主席稿。')
            return None
        targets = audit_targets(draft, self.specialists)
        identifier = digest(draft)
        payload = {**self.context(), 'draft': draft.model_dump(mode='json'), 'draft_sha256': identifier,
                   'upstream_opinions': upstream_view(self.specialists), 'audit_targets': targets}

        def check(output):
            if any(finding.target not in targets for finding in output.findings):
                raise OutputValidationError('audit finding must reference a supplied target')
            return output

        result, record = self.generate('evidence_auditor', 'evidence_auditor', AuditorOutput, 'evidence_auditor.md', payload, check=check)
        return ReviewRecord(draft_sha256=identifier, execution=record, findings=result.findings if result else [])

    def execute(self):
        prepared = self.prepare()
        tasks = prepared.evidence_tasks
        self.retrieval.retrieve('prepare', ('shared',), tasks)
        self.retrieval.retrieve('imaging', Foundation, tasks)
        for role in Foundation:
            self.specialist(role, prepared, ())
        foundation = tuple(self.specialists)
        self.retrieval.retrieve('neurosurgery', Local, tasks)
        for role in Local:
            self.specialist(role, prepared, foundation)
        self.pharmacy_targets = collect_targets(prepared, self.specialists)
        self.retrieval.labels(self.pharmacy_targets)
        self.retrieval.retrieve('oncology_pharmacy', ('oncology_pharmacy',), tasks)
        self.specialist('oncology_pharmacy', prepared, tuple(self.specialists))
        self.evidence = self.retrieval.freeze()
        self.write('sources/evidence.json', self.evidence)
        draft = self.chair(prepared)
        if draft:
            self.write('drafts/initial.json', draft)
        review = self.audit(draft)
        if review:
            self.write('drafts/initial_review.json', review)
        absent = [run.record.role for run in self.specialists
                  if run.record.execution_status in {'failed', 'not_attempted'}]
        limitations = list(prepared.limitations)
        if absent:
            limitations.append('缺少以下专科评估，相关决策需临床团队补充核查。' + '、'.join(absent))
        status = 'incomplete' if absent or draft is None else 'restricted'
        dates = [item.observation_date for item in prepared.patient_findings if item.date_precision == 'day']
        report = MDTReport(status=status, input_sha256=self.input_sha256, clinical_as_of=self.clinical_as_of,
                           knowledge_cutoff=self.knowledge_cutoff, patient_sources=self.spans, timeline=prepared.patient_findings,
                           last_observation_date=max(dates, default=None), evidence=self.evidence, specialists=self.specialists, limitations=limitations,
                           selected_draft_sha256=review.draft_sha256 if review else None)
        self.write('report.json', report)
        atomic_write_text(self.run_dir / 'report.md', render_markdown(report))
        self.checkpoint(status, finished_at=_utc_now(), report_sha256=digest(report))
        return RunResult(run_dir=self.run_dir, report=report, stages=self.stages, model_requests=len(self.budget.calls),
                         tool_calls=len(self.budget.tool_operations))


def run_mdt(input_bytes: bytes, config: MultiConfig, *, output_root: Path, provider=None,
            clinical_as_of=None, knowledge_cutoff=None):
    if provider is None:
        if config.provider != 'boyue':
            raise ValueError('test configuration requires an explicit test provider')
        provider = StageBoyue(config)
    if isinstance(provider, BoyueProvider) and not isinstance(provider, StageBoyue):
        raise ValueError('V10.1 requires its stage-limited Boyue adapter')
    if getattr(provider, 'test_only', False) and config.provider != 'fake':
        raise ValueError('a test provider requires explicit fake configuration')
    run = Run(config, output_root, provider, input_bytes=input_bytes, clinical_as_of=clinical_as_of,
              knowledge_cutoff=knowledge_cutoff)
    try:
        return run.execute()
    except Exception as exc:
        run.checkpoint('failed', finished_at=_utc_now(), error=f'{type(exc).__name__}: {exc}')
        raise
