"""Explicit context contracts and bounded per-claim evidence auditing.

The active final-report claims are the only enumeration authority for per-claim
judgments. Source outputs and revision tasks provide context, never output IDs.
"""
from collections import Counter
from copy import deepcopy
import hashlib
import json
import re
from typing import Literal

from pydantic import BaseModel, Field, StrictBool, field_validator, model_validator

from core.revision_context import MAX_SUBMITTED_REVIEW_BATCH_CHARS
from core.specialist_output_hydration import iter_specialist_claim_collections

from skills.evidence_reliability.scripts.report import (
    audit_findings_schema_errors,
    normalize_audit_finding_enums,
)

from schemas.pharmacy import ClinicalAuditFinding
from schemas.v6_expert_schemas import AuditFinding


class HolisticSafetyViolation(BaseModel):
    """Strict transport only for the direct holistic audit, not legacy agents."""
    rule_id: str = Field(min_length=1)
    rule_name: str = Field(min_length=1)
    severity: Literal['critical', 'major', 'minor']
    description: str = Field(min_length=1)
    remediation: str = Field(min_length=1)
    clinical_reason: str = Field(min_length=1)

    @field_validator('rule_id', 'rule_name', 'description', 'remediation', 'clinical_reason')
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError('Safety violation identity and repair text must not be blank')
        return value


AUDIT_CONTEXT_VERSION = '1.0.0'
AUDIT_BATCH_SIZE = 4
REVIEW_IDENTITY_REPAIR_SUFFIX = (
    "\n\nBOUNDED IDENTITY REPAIR: The previous response omitted or changed "
    "the exact requested owner/finding_id pairs. Return every pair in request "
    "order; do not audit other tasks or invent closure."
)


class ClaimAuditIdentityRepair(BaseModel):
    audit_findings: list[AuditFinding] = Field(
        description='One finding for every requested exact claim_id. Never group claims or invent IDs.')


class RevisionResolutionAudit(BaseModel):
    """Exact review receipt for a submitted source repair, never a metric claim."""
    finding_id: str
    owner: str
    status: str
    rationale: str


class HolisticAuditOutput(BaseModel):
    """Model-facing schema must expose the full clinical and safety contract."""
    clinical_audit_version: str = '1.0.0'
    clinical_findings: list[ClinicalAuditFinding] = Field(default_factory=list)
    detected_violations: list[HolisticSafetyViolation] = Field(default_factory=list)
    revision_resolutions: list[RevisionResolutionAudit] = Field(
        default_factory=list,
        description='Internal assembly channel; leave empty. Python obtains exact receipts in bounded repair calls.')


def deterministic_holistic_summary(output):
    findings = output.get('clinical_findings') or []
    violations = output.get('detected_violations') or []
    incomplete = (output.get('audit_execution_status') not in (None, 'complete')
                  or bool(output.get('holistic_audit_error')))
    if not findings and not violations:
        if incomplete:
            return ('Audit execution is incomplete; no valid material clinical findings or '
                    'current-action safety violations were preserved. This is not clinical approval.')
        return 'No material clinical findings or current-action safety violations were returned.'
    parts = []
    if findings:
        ids = ', '.join(row.get('finding_id', 'unknown') for row in findings)
        parts.append(f'Material clinical findings ({len(findings)}): {ids}.')
    if violations:
        ids = ', '.join(row.get('rule_id', 'unknown') for row in violations)
        parts.append(f'Current-action safety violations ({len(violations)}): {ids}.')
    prefix = 'Audit execution is incomplete. ' if incomplete else ''
    return (prefix + ' '.join(parts)
            + ' These findings require structured closure; this summary is not clinical approval.')


def holistic_audit_system_prompt():
    """Scope the direct holistic call; per-claim judgments have another contract."""
    return """You are the final-report clinical and safety auditor for one direct structured-output call.
Use only the supplied current report, patient record and deterministic warnings.
Do not call tools, use TODO lists, enumerate per-claim audit findings or calculate EGR/SCR.
Python separately audits every active claim and calculates the evidence metrics.

Return HolisticAuditOutput, not AuditorOutput or AuditBatchOutput. In clinical_findings, report
material clinical/evidence/expression limitations, not every stylistic issue. Use the exact enum
values specified in the human context. Every clinical_finding must include nonempty finding_id,
kind, owner, severity, location, description, repair_instruction, semantic_support and
patient_applicability. The location must identify the exact current-report module, field,
option ID or claim ID being criticized. Use option_ids=[] and evidence_ids=[] when none apply.
In detected_violations, identify an actual current-recommendation
safety violation with rule_id, rule_name, severity, description, remediation and clinical_reason.
Every clinical_finding repair_instruction must be executable by its named owner and must not create
another safety violation. Every detected_violation remediation must be executable by the
orchestrator using existing SA evidence and the explicit safety fallbacks below; violations have
no owner field. If an antiedema regimen or local-treatment procedure is absent from SA evidence,
do not demand that a report rewrite invent it. Add a major clinical_finding for the responsible
source SA and limit the violation remediation to current urgent specialist assessment, an explicit
execution prerequisite and preservation of non-executable care until that assessment occurs.
An orchestrator report revision may change report prose, options/actions
and contract-permitted claim wording using existing SA evidence. It cannot change SA-owned
source_core_summary, citation_type, claim_type, verified or replay metadata, convert evidence_level
unknown to N/A, or manufacture missing patient quotations, labels, investigator brochures, approvals
or patient data. For source-owned provenance repairs, use active_claim_source_owners to select the
source SA; never guess an owner. If that map has no source owner for the claim, do not invent a
source assignment or use owner=python. Use owner=orchestrator only for an executable withdrawal:
remove the unsupported report claim and dependent prose/options while preserving the explicit
clinical limitation. If withdrawal would make the report unsafe or meaningless, state that clearly
for bounded stop arbitration.
For symptomatic brain metastases with severe edema, ventricular compression/midline shift or focal
neurological deficits, routine reassessment in 2-4 weeks is not a sufficient repair. Require current
urgent radiation-oncology and neurosurgical assessment, an antiedema plan and timely local therapy
or a specifically justified exception. When SA evidence supplies no antiedema regimen or local
procedure, the safe report fallback is the urgent assessment plus an explicit source-evidence gap
and execution prerequisite, without a fabricated dose or procedure; the separate major source
finding must request the missing clinical plan. Future deterioration/escalation thresholds cannot
substitute for that current urgent assessment.
Receipt validation, failed
searches, prior therapy, excluded alternatives and absent typed actions are not themselves proposed
therapy. Do not suppress a genuine contraindication merely because a deterministic rule also flags it.

For every task whose status is awaiting_clinical_review, Python makes a separate bounded call
with the exact submitted Output and required_action. Do not invent revision_resolutions in this
report-wide call. Its only responsibilities are material clinical findings and actual
current-recommendation safety violations; missing task receipts remain incomplete in Python.
Do not return a narrative summary: Python derives it from valid structured rows. Preserve
uncertainty in the structured findings; never fabricate closure or clinical approval."""

class RevisionResolutionBatchOutput(BaseModel):
    """Transport shape for a bounded source-repair review; no clinical summary."""
    revision_resolutions: list[RevisionResolutionAudit] = Field(
        description='Exactly one resolution per requested task, in request order, with exact owner/finding_id.')


def revision_review_system_prompt():
    return """You are reviewing a small batch of source-repair submissions in one direct structured-output call.
Do not call tools, write a clinical summary, enumerate claim findings, or calculate EGR/SCR.
For every task in REVIEW BATCH, return exactly one revision_resolution with its exact owner and
finding_id, in request order. Compare the submitted_output, not a later or earlier draft, with the
required_action and acceptance checks. Mechanical submission alone is not clinical resolution.
Use resolved only when the submission addresses the repair; unresolved when it does not; blocked
only when a submitted repair cannot be completed. For closure_policy=mechanical_absence,
current_workflow_finding_present=true means the objective defect still exists: return unresolved
or blocked, never resolved. When it is false, the exact current valid Output no longer has that
objective defect; assess the remaining required_action and acceptance checks. Python resolves eligible
fully mechanical tasks before this call and preserves unresolved or blocked verdicts in clinical review.
For closure_policy=clinical_review, a truthful disclosed limitation may
be accepted even when the corresponding true-state finding remains. For a stale_review task, compare
the exact prior and current pharmacy Outputs, their clinical differences, and the current upstream
projection in supplemental_context. Resolve only after independently judging that the current upstream
changes were reassessed and each retained prior conclusion remains clinically applicable; resubmitting
identical fields or refreshing a source hash is never sufficient by itself. Never omit a task, copy an
unrelated task ID, or fabricate evidence/closure. Put your comparison in rationale.
When withdrawn_claim_ids is present, require a claim-specific withdrawal or qualification disclosure
in the submitted clinical findings/limitations, including why the prior wording lacked support and
its remaining limitation/next step. Simply deleting the citation, leaving a dangling evidence reference,
or emitting an unsupported withdrawal citation is not resolved.
Contract conventions: when a schema-typed numeric field whose required_action demanded
REMOVING an unsupported numeric value is submitted as null (the schema-typed
"not computed / no score" state) together with the substituted qualitative wording in a
review-visible field, that satisfies the repair — null is the explicit no-score state,
not a residual numeric score. A literal numeric zero is NOT a "no score" state and
remains unresolved when the repair required removing the numeric score. This convention
applies only to removal-type repairs; a repair that demands obtaining or verifying a
numeric value with evidence is NOT satisfied by null."""


def _task_source_projection(output, task, scope_tasks=None):
    """Review the actual submitted clinical Output, not guessed report field names.

    A binding-only task is deliberately narrow: its acceptance criterion is the
    exact claim's executed evidence handle and current source summary. Other tasks need the source-owned
    clinical fields because report locations such as ``radiation_plan`` are not
    SA schema paths.  The bounded projection retains those fields verbatim and
    omits reasoning/replay payloads; oversize input fails closed before review.
    """
    from core.revision_context import (
        MAX_SUBMITTED_REVIEW_OUTPUT_CHARS, review_citation_projection,
        submitted_clinical_observation,
    )

    binding_only = bool(task.get('acceptance_checks')) and all(
        check.get('kind') == 'bound_claims' for check in task.get('acceptance_checks') or [])
    if not binding_only:
        return submitted_clinical_observation(output)

    claim_ids = set()
    for scope_task in scope_tasks or [task]:
        claim_ids.update(scope_task.get('withdrawn_claim_ids') or [])
        for check in scope_task.get('acceptance_checks') or []:
            claim_ids.update(check.get('claim_ids') or [])
        scope_target = scope_task.get('target_field') or ''
        if re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', scope_target):
            claim_ids.update({scope_target, scope_target.removeprefix('binding_')})
    claim_ids.discard('')
    projected = {}
    if any(scope_task.get('withdrawn_claim_ids') for scope_task in scope_tasks or [task]):
        # A claim can disappear from *_citations while its withdrawal rationale
        # lives in the source-owned clinical findings/limitations. Preserve that
        # exact text for the independent reviewer; omission alone is not proof
        # that the unsupported recommendation was withdrawn responsibly.
        clinical = submitted_clinical_observation(output)
        projected.update({key: value for key, value in clinical.items()
                          if not key.endswith('_citations') and key != 'surgical_rationale'})
    for key, value in iter_specialist_claim_collections(output):
        # This batch's binding scope is the union of only its own tasks.
        # Keep the explicitly requested claim IDs in source order, never
        # unrelated claims found by recursive scalar/key matching.
        claims = [review_citation_projection(claim, include_source_summary=True) for claim in value
                  if isinstance(claim, dict) and claim.get('claim_id') in claim_ids]
        if claims:
            projected[key] = claims
    serialized = json.dumps(projected, ensure_ascii=False, separators=(',', ':'))
    if len(serialized) > MAX_SUBMITTED_REVIEW_OUTPUT_CHARS:
        raise ValueError(
            f"Submitted bound-claim observation exceeds {MAX_SUBMITTED_REVIEW_OUTPUT_CHARS} chars; "
            "refine the source output before clinical review instead of silently dropping evidence."
        )
    return projected


def submitted_review_identity(task):
    """Exact source generation, not merely a reusable finding identifier."""
    return (
        task.get('owner'), task.get('finding_id'),
        task.get('checked_output_id'), task.get('checked_revision'),
    )


def _review_batch_exceeds_limit(batch):
    return _prompt_char_count(batch) + len(REVIEW_IDENTITY_REPAIR_SUFFIX) > MAX_SUBMITTED_REVIEW_BATCH_CHARS


def _review_projection_scope(task):
    checks = task.get('acceptance_checks') or []
    return 'bound_claims' if checks and all(
        check.get('kind') == 'bound_claims' for check in checks) else 'full_clinical'


def _review_projection_identity(task):
    return (
        task.get('owner'), task.get('checked_output_id'), task.get('checked_revision'),
        _review_projection_scope(task),
    )


def revision_review_input(latest_source_outputs, tasks, supplemental_context=None):
    records = {record.get('agent'): record for record in latest_source_outputs or []}
    rows = []
    for task in tasks:
        record = records.get(task.get('owner'), {})
        output_id = task.get('checked_output_id')
        revision = task.get('checked_revision')
        if (not isinstance(task.get('owner'), str) or not task['owner'].strip()
                or not isinstance(task.get('finding_id'), str) or not task['finding_id'].strip()
                or not isinstance(task.get('required_action'), str)
                or not task['required_action'].strip()
                or not isinstance(task.get('acceptance_checks'), list)
                or not all(isinstance(check, dict) and isinstance(check.get('kind'), str)
                           and check['kind'] for check in task['acceptance_checks'])
                or record.get('status') != 'success'
                or record.get('extraction_method') not in {
                    'structured_response', 'tool_calls', 'direct_structured_completion'}
                or not isinstance(record.get('output'), dict) or not record.get('output')
                or not isinstance(output_id, str) or not output_id.strip()
                or not isinstance(revision, int) or isinstance(revision, bool)
                or revision < 0
                or record.get('output_id') != output_id
                or record.get('source_revision') != revision):
            raise ValueError(
                f"Submitted revision requires one exact, successful structured generation "
                f"before clinical review: {task.get('owner')}:{task.get('finding_id')}")
        rows.append({
            'owner': task['owner'], 'finding_id': task['finding_id'],
            'checked_revision': task.get('checked_revision'),
            'checked_output_id': task.get('checked_output_id'),
            'target_field': task.get('target_field'), 'required_action': task.get('required_action'),
            'description': task.get('description'), 'acceptance_checks': task.get('acceptance_checks'),
            'closure_policy': task.get('closure_policy', 'clinical_review'),
            'current_workflow_finding_present': bool(task.get('current_workflow_finding_present')),
            'withdrawn_claim_ids': task.get('withdrawn_claim_ids') or [],
            'mechanical_failures': task.get('mechanical_failures'), 'attempts': task.get('attempts'),
        })
    supplemental_context = supplemental_context or {}
    batches = []
    batch_tasks = []
    batch_outputs = {}
    generation_projections = {}
    for task in tasks:
        key = _review_projection_identity(task)
        if key not in generation_projections:
            scope_tasks = [candidate for candidate in tasks
                           if _review_projection_identity(candidate) == key]
            generation_projections[key] = _task_source_projection(
                records[task['owner']].get('output') or {}, task, scope_tasks)
    def batch_projection(batch_rows, key):
        # Binding evidence is shared by same-scope tasks in this batch only.
        # After a size split, do not leak another batch's claims into this one.
        scope_tasks = [candidate for candidate in batch_rows
                       if _review_projection_identity(candidate) == key]
        return _task_source_projection(
            records[key[0]].get('output') or {}, scope_tasks[0], scope_tasks)

    def review_batch(batch_rows, outputs, contexts):
        batch = {'tasks': batch_rows, 'submitted_outputs': outputs}
        selected = {owner: contexts[owner] for owner in dict.fromkeys(
            row['owner'] for row in batch_rows) if owner in contexts}
        if selected:
            batch['supplemental_context'] = selected
        return batch

    for row in rows:
        key = _review_projection_identity(row)
        output = generation_projections[key]
        candidate_tasks = [*batch_tasks, row]
        candidate_outputs = dict(batch_outputs)
        candidate_outputs[key] = output if _review_projection_scope(row) == 'full_clinical' \
            else batch_projection(candidate_tasks, key)
        if _review_batch_exceeds_limit(review_batch(
                candidate_tasks, candidate_outputs, supplemental_context)):
            if not batch_tasks:
                raise ValueError(
                    f"Submitted review task exceeds {MAX_SUBMITTED_REVIEW_BATCH_CHARS} chars: "
                    f"{row['owner']}:{row['finding_id']}"
                )
            batches.append(review_batch(batch_tasks, batch_outputs, supplemental_context))
            batch_tasks = [row]
            batch_outputs = {key: batch_projection(batch_tasks, key)}
            if _review_batch_exceeds_limit(review_batch(
                    batch_tasks, batch_outputs, supplemental_context)):
                raise ValueError(
                    f"Submitted review task exceeds {MAX_SUBMITTED_REVIEW_BATCH_CHARS} chars: "
                    f"{row['owner']}:{row['finding_id']}"
                )
        else:
            batch_tasks = candidate_tasks
            batch_outputs = candidate_outputs
    if batch_tasks:
        batches.append(review_batch(batch_tasks, batch_outputs, supplemental_context))
    return batches


def _prompt_char_count(batch):
    return len(_revision_review_prompt(batch))


def revision_review_prompt(batch):
    """Only the stored, size-checked batch may become an LLM prompt."""
    return _revision_review_prompt(batch)


def _revision_review_prompt(batch):
    tasks = batch['tasks'] if isinstance(batch, dict) else batch
    if isinstance(batch, dict) and 'submitted_outputs' in batch:
        for task in batch['tasks']:
            task['projection_scope'] = _review_projection_scope(task)
        body = {
            'tasks': tasks,
            'submitted_outputs': [
                {'owner': owner, 'source_key': f"{owner}|{output_id}|{revision}",
                 'projection_scope': projection_scope,
                 'checked_output_id': output_id, 'checked_revision': revision,
                 'output': output}
                for (owner, output_id, revision, projection_scope), output in batch['submitted_outputs'].items()
            ],
        }
        if batch.get('supplemental_context'):
            body['supplemental_context'] = [
                {'owner': owner, **context}
                for owner, context in batch['supplemental_context'].items()
            ]
    else:
        body = {'tasks': tasks}
    return (
        '=== REVIEW BATCH (exact submitted revisions; not a full-report audit) ===\n'
        + 'SUBMITTED_OUTPUTS are keyed by exact owner/output_id/revision plus projection_scope. '
          'Every task compares its exact generation: full_clinical for ordinary repairs, '
          'bound_claims for claim-binding-only checks.\n'
        + json.dumps(body, ensure_ascii=False)
        + '\n=== OUTPUT BOUNDARY ===\nReturn revision_resolutions only; exact ordered owner/finding_id pairs; '
          'resolved, unresolved, or blocked. No clinical_findings, detected_violations, summary, or claim audit.'
    )


def validate_revision_review_batch(response, tasks):
    expected = [(task['owner'], task['finding_id']) for task in tasks]
    rows = response.model_dump() if hasattr(response, 'model_dump') else response
    if not isinstance(rows, dict):
        raise ValueError('Submitted review response must be a resolution object')
    resolutions = rows.get('revision_resolutions') or []
    if not isinstance(resolutions, list):
        raise ValueError('Submitted review resolutions must be a list')
    actual = [(row.get('owner'), row.get('finding_id')) for row in resolutions]
    if actual != expected:
        raise HolisticAuditIdentityError(
            f'Revision review must return exact ordered task identities: expected={expected}, actual={actual}',
            {'clinical_findings': [], 'detected_violations': [], 'revision_resolutions': []})
    from schemas.pharmacy import RevisionResolution
    result = [RevisionResolution.model_validate(row).model_dump() for row in resolutions]
    for task, row in zip(tasks, result):
        if (row['status'] == 'resolved'
                and task.get('closure_policy') == 'mechanical_absence'
                and task.get('current_workflow_finding_present')):
            raise HolisticAuditIdentityError(
                'A mechanical-absence task cannot resolve while its current workflow finding remains present',
                {'clinical_findings': [], 'detected_violations': [], 'revision_resolutions': []})
        if row['status'] == 'blocked' and (task.get('checked_revision') is None or task.get('attempts', 0) < 1):
            raise HolisticAuditIdentityError(
                'Blocked requires a reviewed submitted Output, not an unexecuted repair',
                {'clinical_findings': [], 'detected_violations': [], 'revision_resolutions': []})
    return result


class RawAuditFinding(BaseModel):
    """One semantic judgment; Python retains the active claim and citation.

    Do not require the model to copy the long clinical text back into its
    function-tool arguments. The required descriptions make every semantic
    field an explicit task instead of an optional placeholder.
    """
    claim_id: str = Field(description='Exact active claim_id from this batch; never an upstream ID.')
    physical_traceability: StrictBool = Field(
        description='Boolean only: whether the saved execution receipt and physical source are valid and identifiable. '
                    'Put handles, receipts and explanations in audit_comments, never in this field.')
    support_consistency: bool = Field(
        description='Whether the source substantively supports the claim without material overstatement.')
    ebm_level_correctness: bool = Field(
        description='Whether evidence_level fits the source design and role; patient facts are not trial evidence.')
    semantic_support_status: str = Field(
        description='Required: exactly one of direct, partial, unsupported, uncertain.')
    patient_applicability: str = Field(
        description='Required: exactly one of applicable, extrapolated, not_applicable, uncertain.')
    physical_replay_status: str = Field(
        description='Required: verified, failed, negative_result, not_applicable, or uncertain. '
                    'This is independent of semantic support.')
    audit_comments: str = Field(
        min_length=1,
        description='Required concise claim-specific comparison of the source and wording, '
                    'including applicability limits. Never an empty placeholder.')
    revision_action: Literal['preserve', 'replace', 'withdraw'] = Field(
        default='preserve',
        description='Use preserve for a direct claim. For partial, unsupported or uncertain support, '
                    'return replace with a directly supported atomic revision_claim, or withdraw.')
    revision_claim: str | None = Field(
        default=None, max_length=1600,
        description='For replace only: the exact bounded atomic replacement supported by this claim\'s '
                    'single existing source. Null for preserve or withdraw. Do not copy the rejected claim.')


    @model_validator(mode='after')
    def complete_revision_handoff(self):
        if self.revision_action == 'replace':
            if not isinstance(self.revision_claim, str) or not self.revision_claim.strip():
                raise ValueError('revision_action=replace requires a nonblank revision_claim')
        elif self.revision_claim is not None:
            raise ValueError('revision_claim is allowed only for revision_action=replace')
        if self.semantic_support_status != 'direct' and self.revision_action == 'preserve':
            raise ValueError(
                'A non-direct claim requires revision_action=replace or withdraw, not preserve')
        return self


class AuditBatchOutput(BaseModel):
    audit_findings: list[RawAuditFinding] = Field(
        description='Exactly one complete judgment per requested active claim, in batch order. '
                    'Never stop after a prefix. Do not copy claim or citation text: Python retains it by ID.')

    @field_validator('audit_findings')
    @classmethod
    def reject_empty_or_blank_id(cls, findings):
        if not findings:
            raise ValueError('An audit batch must contain per-claim judgments')
        if any(not finding.claim_id for finding in findings):
            raise ValueError('Every audit finding must have an exact claim_id')
        return findings


class RevisionResolutionBatchOutput(BaseModel):
    """Transport shape for a bounded source-repair review; no clinical summary."""
    revision_resolutions: list[RevisionResolutionAudit] = Field(
        description='Exactly one resolution per requested task, in request order, with exact owner/finding_id.')

    @field_validator('revision_resolutions')
    @classmethod
    def require_complete_nonempty_judgment(cls, rows):
        if not rows:
            raise ValueError('A revision-review batch must not be empty')
        if any(not row.owner or not row.finding_id or not row.rationale.strip() for row in rows):
            raise ValueError('Every resolution requires exact identity and a task-specific rationale')
        return rows


class HolisticAuditIdentityError(ValueError):
    """Identity failure carrying only independently schema-valid semantics."""

    def __init__(self, message, audit_output):
        super().__init__(message)
        self.audit_output = audit_output


def validate_holistic_audit_output(response, tasks):
    """Validate report-wide findings; separate calls own exact repair receipts.

    An invalid receipt in this output is never executed.  It therefore cannot
    close a task or masquerade as a valid receipt from the bounded review path.
    """
    from schemas.pharmacy import ClinicalAuditFinding, RevisionResolution
    response = response.model_dump() if hasattr(response, 'model_dump') else response
    output = dict(response)
    output.setdefault('clinical_findings', [])
    output.setdefault('detected_violations', [])
    output.pop('summary', None)
    output['clinical_findings'] = [
        ClinicalAuditFinding.model_validate(row).model_dump()
        for row in output.get('clinical_findings') or []
    ]
    resolutions = [
        RevisionResolution.model_validate(row).model_dump()
        for row in output.get('revision_resolutions') or []
    ]
    if resolutions:
        raise HolisticAuditIdentityError(
            'Holistic output must not return revision resolutions; use the bounded submitted-revision reviewer.',
            output)
    output['revision_resolutions'] = []
    output['summary'] = deterministic_holistic_summary(output)
    return output


def holistic_finding_contract_instruction():
    return (
        'Every clinical_finding must include nonempty finding_id, kind, owner, severity, '
        'location, description, repair_instruction, semantic_support and patient_applicability. '
        'location MUST identify the exact current-report module, field, option ID or claim ID '
        'being criticized; never omit it or copy an upstream source location. '
        'Use option_ids=[] and evidence_ids=[] when none apply. '
        'Every detected_violation must include rule_id, rule_name, severity, description, '
        'remediation and clinical_reason.'
    )


def preserve_valid_holistic_semantics(response):
    """Retain only independently valid rows after an incomplete holistic call.

    Partial preservation is diagnostic evidence, never audit completion or a
    license to close source tasks. Invalid row indices stay visible in receipts.
    """
    response = response.model_dump() if hasattr(response, 'model_dump') else response
    response = response if isinstance(response, dict) else {}
    findings, violations, errors = [], [], []
    for index, row in enumerate(response.get('clinical_findings') or []):
        try:
            findings.append(ClinicalAuditFinding.model_validate(row).model_dump())
        except Exception as exc:
            errors.append({'collection': 'clinical_findings', 'index': index, 'error': str(exc)})
    for index, row in enumerate(response.get('detected_violations') or []):
        try:
            violations.append(HolisticSafetyViolation.model_validate(row).model_dump())
        except Exception as exc:
            errors.append({'collection': 'detected_violations', 'index': index, 'error': str(exc)})
    output = {
        'clinical_findings': findings,
        'detected_violations': violations,
        'revision_resolutions': [],
        'preserved_semantic_row_errors': errors,
    }
    output['summary'] = deterministic_holistic_summary(output)
    return output


def validate_holistic_semantic_findings(response):
    """Validate the semantic subset without claiming revision-task closure."""
    from schemas.pharmacy import ClinicalAuditFinding, RevisionResolution
    response = response.model_dump() if hasattr(response, 'model_dump') else response
    output = dict(response)
    output['clinical_findings'] = [
        ClinicalAuditFinding.model_validate(row).model_dump()
        for row in output.get('clinical_findings') or []
    ]
    output['revision_resolutions'] = [
        RevisionResolution.model_validate(row).model_dump()
        for row in output.get('revision_resolutions') or []
    ]
    return output


def active_claims(report):
    claims = report.get('claim_citations') or []
    ids = [claim.get('claim_id') for claim in claims]
    if any(not claim_id for claim_id in ids) or len(set(ids)) != len(ids):
        raise ValueError('Final report claim_citations must have unique non-empty claim_id values')
    return claims


def audit_context_manifest(report, batch_size=AUDIT_BATCH_SIZE):
    """Make the final-report boundary visible before any model call."""
    claims = active_claims(report)
    batches = claim_batches(claims, batch_size)
    return {
        'context_contract_version': AUDIT_CONTEXT_VERSION,
        'active_claim_authority': 'CURRENT_FINAL_REPORT_CLAIM_CITATIONS_ONLY',
        'active_claim_count': len(claims),
        'active_claim_sha256': hashlib.sha256(
            json.dumps([claim['claim_id'] for claim in claims], ensure_ascii=False).encode()).hexdigest(),
        'batch_size': batch_size,
        'batches': [{'batch_id': f'active_claims_{index + 1:03d}',
                     'claim_ids': [claim['claim_id'] for claim in batch]}
                    for index, batch in enumerate(batches)],
        'context_roles': {
            'final_report': 'Clinical wording under review; not an enumeration source beyond its active claim list.',
            'active_claims': 'The only authoritative claim_id list; exactly one judgment per claim per batch.',
            'latest_source_outputs': 'Background source responsibility only; upstream IDs must not be emitted.',
            'revision_tasks': 'Open source/report repair context; never an active-claim enumeration source.',
            'patient_record': 'Patient-specific facts; not an external evidence source or ID source.',
        },
    }


def holistic_report_projection(report):
    """Current report wording only; claim evidence is audited separately."""
    projected = {
        key: deepcopy(value) for key, value in report.items()
        if key not in {
            'claim_citations', 'systemic_assessment', 'pharmacy_assessment',
            'proposed_actions', 'workflow_validation', 'systemic_contract_warnings',
            'evidence_policy_events', 'report_metadata',
        }
    }
    claims = active_claims(report)
    projected['projection_contract'] = {
        'scope': 'current_report_wording_for_clinical_and_safety_audit',
        'active_claim_count': len(claims),
        'active_claim_ids': [claim['claim_id'] for claim in claims],
        'active_claim_source_owners': {
            claim['claim_id']: claim['source_agent'] for claim in claims
            if claim.get('source_agent')
        },
        'instruction': ('Claim IDs preserve report references. Per-claim evidence support '
                        'is returned by the separate claim auditor, not repeated here. '
                        'Use active_claim_source_owners for source-repair ownership; '
                        'never guess a source SA when the map has no entry.'),
    }
    projected['current_actions'] = deepcopy(report.get('proposed_actions') or [])
    from core.revision_context import submitted_clinical_observation
    for key in ('systemic_assessment', 'pharmacy_assessment'):
        value = report.get(key)
        if isinstance(value, dict):
            projected.update(submitted_clinical_observation({key: value}))
    return projected


def holistic_audit_input(report, patient_input, temporal, supplemental_context=''):
    """One report-level clinical/safety review without upstream or evidence bundles."""
    manifest = audit_context_manifest(report)
    contexts = [
        ('CONTEXT 1: CURRENT FINAL REPORT (clinical wording under review)',
         {'context_role': 'final_report', 'report': holistic_report_projection(report)}),
        ('CONTEXT 2: PATIENT RECORD (deidentified facts only)',
         {'context_role': 'patient_record', 'record': patient_input}),
    ]
    return (
        temporal + '\n\n'
        + json.dumps({
            'context_contract_version': manifest['context_contract_version'],
            'active_claim_authority': manifest['active_claim_authority'],
            'instruction': ('Audit only current-report clinical consistency, citation roles and safety. '
                            'Python separately owns per-claim evidence findings, EGR/SCR and exact '
                            'submitted-revision receipts. Do not infer missing evidence from the absence '
                            'of source excerpts in this report-level call.'),
        }, ensure_ascii=False)
        + '\n\n' + '\n\n'.join(
            f'=== {title} ===\n{json.dumps(body, ensure_ascii=False)}'
            for title, body in contexts)
        + '\n\n=== CONTEXT 3: DETERMINISTIC RECEIPT AND CITATION WARNINGS ===\n'
        + 'node_citation_verify has validated saved execution receipts without rerunning tools. '
          'verified=true means physical provenance only, not semantic support or clinical suitability.\n'
        + supplemental_context
        + '\n\n=== OUTPUT BOUNDARY ===\n'
        + 'Only the current final report is being audited. Do not enumerate upstream source IDs or '
          'per-claim audit findings. For report-only clinical/safety findings, use '
          'semantic_support=uncertain unless the supplied patient record directly resolves the issue.\n'
        + 'For every clinical_finding, kind MUST be exactly one of: patient_fact, missing_evidence, '
          'source_plan, report_expression, citation_display, execution, stale_review. '
          'semantic_support MUST be exactly one of: direct, partial, unsupported, uncertain. '
          'patient_applicability MUST be exactly one of: applicable, extrapolated, not_applicable, uncertain. '
        + holistic_finding_contract_instruction() + ' '
        + 'Put prose explanations only in description, repair_instruction and clinical_reason. '
          'Do not return a summary or revision_resolutions from this report-level call; Python owns '
          'the deterministic summary and separate '
          'exact-submission review receipts. Never use free text in enum fields.'
    )


def claim_batches(claims, batch_size=AUDIT_BATCH_SIZE):
    if type(batch_size) is not int or batch_size < 1:
        raise ValueError('Audit batch size must be a positive integer')
    return [claims[index:index + batch_size]
            for index in range(0, len(claims), batch_size)]


def audit_claim_projection(claim):
    return {key: deepcopy(claim.get(key)) for key in (
        'claim_id', 'claim', 'citation', 'source_core_summary', 'evidence_level',
        'evidence_handle', 'evidence_receipt_id', 'verified',
    )}


def audit_claim_batch_prompt(report, claims, patient_input, temporal, repair=False):
    manifest = audit_context_manifest(report)
    batch_ids = [claim['claim_id'] for claim in claims]
    return (
        temporal + '\n\n'
        '=== CONTEXT 1: AUTHORITATIVE ACTIVE-CLAIM BATCH ===\n'
        + json.dumps({'context_role': 'active_claims',
                      'authority': manifest['active_claim_authority'],
                      'batch_claim_ids': batch_ids,
                      'instruction': 'Return EXACTLY one AuditFinding for each listed claim_id, in the same order. '
                                     'Do not output IDs from any other context. Do not merge or split claims.',
                      'claims': [audit_claim_projection(claim) for claim in claims]}, ensure_ascii=False)
        + '\n\n=== CONTEXT 2: PATIENT RECORD (facts only) ===\n'
        + patient_input
        + '\n\n=== OUTPUT BOUNDARY ===\n'
        + ('This is a bounded identity repair for the active batch; do not re-audit unrelated IDs.\n' if repair else '')
        + 'Only audit_findings is returned by this call. Python merges batches and computes EGR/SCR. '
          'The previous attempt is not authoritative: you MUST include every requested claim_id, even if '
          'you previously returned only a prefix. Empty findings are never a valid batch response. '
          'Judge semantic support, patient applicability and evidence-level wording independently. '
          'For physical_traceability, copy the claim\'s deterministic verified boolean exactly; do not '
          're-audit receipt existence or fail a verified patient fact because it has no external tool receipt. '
          'Use ONLY these exact enum values, even when adding limitations in audit_comments: '
          'physical_traceability=true|false; semantic_support_status=direct|partial|unsupported|uncertain; '
          'patient_applicability=applicable|extrapolated|not_applicable|uncertain. '
          'For a directly verified patient fact, use applicable, not direct_patient_fact. '
          'For a general source applied to this patient, use extrapolated; scope limits belong in '
          'audit_comments, never in the enum value. '
          'Judge patient_applicability for the exact claim as written, not merely whether the patient '
          'currently satisfies every treatment-eligibility trigger. A directly supported conditional claim '
          'whose trigger is unknown remains applicable or extrapolated when that trigger remains explicit; '
          'record the unmet/unknown trigger in audit_comments instead of automatically choosing uncertain. '
          'Use uncertain when applicability as written genuinely cannot be judged, and not_applicable when '
          'the source condition excludes this patient. The separate report-level audit reviews citation roles. '
          'Preserve uncertainty; never invent evidence or upgrade partial support to direct. '
          'For every non-direct claim, also return the exact handoff: revision_action=replace with a '
          'revision_claim containing only the directly supported atomic wording from this same source, '
          'or revision_action=withdraw when no such wording exists. Do not repeat the rejected compound '
          'claim as revision_claim and do not put a replacement only in audit_comments. Direct claims use '
          'revision_action=preserve and revision_claim=null. For direct + preserve, audit_comments is '
          'ONE short sentence (at most 240 characters) stating the support/applicability conclusion. '
          'Do not repeat the claim, source excerpt, handles, patient record or audit process. '
          'For every non-direct, false or uncertain judgment, briefly name the concrete discrepancy and '
          'repair reason instead of copying source text.'
    )


def active_claim_batch_system_prompt():
    """Task-specific instructions for a direct, tool-free structured call.

    The legacy evidence-auditor skill mixes this batch task with a deepagent,
    tool retrieval, TODO management, holistic findings and safety invariants.
    Those incompatible responsibilities must not be sent to the batch model.
    """
    return """You are the bounded active-claim evidence auditor for one direct structured-output call.
Use only this batch's preserved claims/evidence and the patient record.
Do not call tools, use TODO lists, run the 15-item safety checklist, resolve revision tasks,
or enumerate upstream source IDs. This is not a holistic report/safety/revision audit.

Return one complete AuditFinding for every requested active claim_id in the exact given order.
Do not stop after a prefix. Do not copy claim or citation text: Python retains them by ID.
For each claim, read its source_core_summary and compare it with the exact clinical wording.
Independently judge semantic support, patient applicability and evidence level.
For physical_traceability, copy the claim's deterministic verified boolean exactly. Do not re-audit
receipt existence or fail a verified patient fact for lacking an external tool receipt.
Fill every schema field, including all three semantic statuses and nonempty claim-specific
audit_comments. An empty judgment, null status or copied prefix is not a completed audit.
For direct + preserve, write one short sentence (at most 240 characters) with only the
support/applicability conclusion. Never repeat claim text, evidence excerpts, handles, patient
record text or your audit process. Non-direct, false or uncertain judgments must instead name
the concrete discrepancy and repair reason without copying source text.
For partial, unsupported or uncertain support, return revision_action=replace plus an exact atomic
revision_claim directly supported by this same source, or revision_action=withdraw if none exists.
The replacement must differ from the rejected claim; never hide the replacement only in audit_comments.
Use preserve with revision_claim=null for direct claims. This is a structured handoff to the report
author, not permission to invent a new recommendation, source or clinical fact.
Patient applicability concerns the exact claim as written, not just current treatment eligibility.
When a supported claim explicitly preserves an unknown biomarker, diagnosis or other trigger,
judge that conditional claim applicable/extrapolated as appropriate and explain the unresolved trigger
in audit_comments; do not automatically mark it uncertain. Use not_applicable when the patient is
outside the source scope. The separate report-level audit reviews citation roles and cross-module
safety. Preserve uncertainty; do not invent evidence or upgrade partial support to direct."""


def validate_batch_judgments(claims, response):
    response = response.model_dump() if hasattr(response, 'model_dump') else response
    findings = normalize_audit_finding_enums(response['audit_findings'])[0]
    expected = [claim['claim_id'] for claim in claims]
    actual = [finding.get('claim_id') for finding in findings]
    if actual != expected:
        raise ValueError(f'Audit batch must return exact ordered claim IDs: expected={expected}, actual={actual}')
    errors = audit_findings_schema_errors(findings)
    if errors:
        raise ValueError(f'Audit batch has unsupported judgment vocabulary: {errors}')
    findings = AuditBatchOutput.model_validate({'audit_findings': findings}).model_dump()['audit_findings']
    by_id = {claim['claim_id']: claim for claim in claims}
    for finding in findings:
        if (finding.get('revision_action') == 'replace'
                and finding.get('revision_claim', '').strip()
                == (by_id[finding['claim_id']].get('claim') or '').strip()):
            raise ValueError(
                f"Audit replacement for {finding['claim_id']} repeats the rejected claim verbatim")
    return [{**finding,
             'claim': by_id[finding['claim_id']].get('claim', ''),
             'citation': by_id[finding['claim_id']].get('citation', '')}
            for finding in findings]


def audit_active_claims(report, patient_input, temporal, request_batch,
                        batch_size=AUDIT_BATCH_SIZE, claim_ids=None,
                        batch_id_prefix='active_claims'):
    """Audit bounded active-claim batches and preserve raw response receipts.

    A recovery subset must be an explicit list of unique IDs from this exact
    report. Transport failures skip identity repair but do not abandon later
    batches; their IDs remain available for one graph-level bounded recovery.
    """
    claims = active_claims(report)
    if claim_ids is not None:
        if not isinstance(claim_ids, list):
            raise ValueError('Audit recovery claim subset must be a list')
        expected = [claim_id for claim_id in claim_ids if isinstance(claim_id, str)]
        if (not expected or len(expected) != len(claim_ids)
                or len(set(expected)) != len(expected)
                or set(expected) - {claim['claim_id'] for claim in claims}):
            raise ValueError('Audit recovery requires a unique exact current-report claim subset')
        claims_by_id = {claim['claim_id']: claim for claim in claims}
        claims = [claims_by_id[claim_id] for claim_id in expected]
    if not isinstance(batch_id_prefix, str) or not re.fullmatch(
            r'[a-z][a-z0-9_]*', batch_id_prefix):
        raise ValueError('Audit batch ID prefix must be a bounded snake-case identifier')
    batches = claim_batches(claims, batch_size)
    findings = []
    receipts = []
    for index, batch in enumerate(batches):
        receipt = {'batch_id': f'{batch_id_prefix}_{index + 1:03d}',
                   'claim_ids': [claim['claim_id'] for claim in batch],
                   'status': 'unresolved'}
        initial_exc = None
        try:
            raw = request_batch(deepcopy(batch), repair=False, batch_id=receipt['batch_id'])
        except Exception as exc:
            initial_exc = exc
            receipt['initial_error'] = f'{type(exc).__name__}: {exc}'
            retryable = getattr(request_batch, 'retryable_execution_error', lambda _: False)(exc)
            if retryable:
                # The identity-repair request is not another transport retry.
                # Preserve the execution failure and leave the rest of the
                # current claim list explicitly unreviewed.
                receipt.update(
                    error=receipt['initial_error'], repair_attempted=False,
                    execution_error=True, retryable=True,
                )
                receipts.append(receipt)
                continue
            # A request-level contract failure falls through to the same
            # bounded identity repair the validate-failure path uses; if the
            # repair also fails, the terminal receipt below records it.
        if initial_exc is None:
            try:
                raw = raw.model_dump() if hasattr(raw, 'model_dump') else raw
                receipt['raw_response'] = deepcopy(raw)
                batch_findings = validate_batch_judgments(batch, raw)
            except Exception as exc:
                # Contract/schema failures are never classified by matching
                # their clinical text against network-error substrings.
                initial_exc = exc
                receipt['initial_error'] = f'{type(exc).__name__}: {exc}'
            else:
                findings.extend(batch_findings)
                receipt['status'] = 'complete'
                receipts.append(receipt)
                continue
        try:
            raw = request_batch(deepcopy(batch), repair=True, batch_id=receipt['batch_id'])
        except Exception as repair_exc:
            retryable = getattr(request_batch, 'retryable_execution_error', lambda _: False)(repair_exc)
            receipt.update(
                error=f'{type(repair_exc).__name__}: {repair_exc}',
                repair_attempted=True,
                execution_error=retryable,
                retryable=retryable,
            )
            receipts.append(receipt)
            continue
        try:
            raw = raw.model_dump() if hasattr(raw, 'model_dump') else raw
            receipt['repair_raw_response'] = deepcopy(raw)
            batch_findings = validate_batch_judgments(batch, raw)
        except Exception as repair_exc:
            receipt.update(
                error=f'{type(repair_exc).__name__}: {repair_exc}',
                repair_attempted=True,
                execution_error=False,
                retryable=False,
            )
            receipts.append(receipt)
            continue
        if initial_exc is not None:
            receipt['repair_attempted'] = True
            receipt['recovered_from_initial_error'] = receipt.pop('initial_error', None)
        findings.extend(batch_findings)
        receipt['status'] = 'complete'
        receipts.append(receipt)
    findings_by_id = {finding['claim_id']: finding for finding in findings}
    ordered_findings = [findings_by_id[claim['claim_id']] for claim in claims
                        if claim['claim_id'] in findings_by_id]
    return {'audit_findings': ordered_findings,
            'audit_coverage': {
                'status': ('complete' if len(ordered_findings) == len(claims) else 'incomplete'),
                'batches': receipts,
                'completed_claim_ids': [finding['claim_id'] for finding in ordered_findings],
                'execution_failure_claim_ids': [
                    claim_id for receipt in receipts if receipt.get('execution_error')
                    for claim_id in receipt.get('claim_ids') or []],
                'retryable_claim_ids': [
                    claim_id for receipt in receipts if receipt.get('retryable')
                    for claim_id in receipt.get('claim_ids') or []],
                'manifest': {
                    **audit_context_manifest(report, batch_size=batch_size),
                    'requested_claim_ids': [claim['claim_id'] for claim in claims],
                    'request_scope': ('recovery_subset' if claim_ids is not None
                                      else 'all_active_claims'),
                    'requested_batches': [{
                        'batch_id': f'{batch_id_prefix}_{index + 1:03d}',
                        'claim_ids': [claim['claim_id'] for claim in batch],
                    } for index, batch in enumerate(batches)],
                },
            }}


def identity_errors(report, findings):
    expected = [claim.get('claim_id') for claim in report.get('claim_citations') or []]
    counts = Counter(finding.get('claim_id') for finding in findings if isinstance(finding, dict))
    return {'missing': [claim_id for claim_id in expected if counts[claim_id] == 0],
            'duplicate': [claim_id for claim_id in expected if counts[claim_id] > 1],
            'unexpected': [claim_id for claim_id in counts if claim_id not in expected],
            'invalid_report_identity': any(not claim_id for claim_id in expected) or len(set(expected)) != len(expected)}


def repair_audit_identity(report, audit, request_repair):
    """Compatibility helper for saved traces and bounded isolated repairs.

    New graph execution uses audit_active_claims; this helper never assigns a
    grouped judgment to source IDs or manufactures semantic support.
    """
    output = deepcopy(audit)
    findings = output.get('audit_findings') or []
    errors = identity_errors(report, findings)
    target_ids = set(errors['missing'] + errors['duplicate'])
    if not target_ids or errors['invalid_report_identity']:
        return output
    receipt = {'attempted': True, 'before': errors, 'status': 'unresolved'}
    output['audit_identity_repair'] = receipt
    receipt['original_findings'] = deepcopy(findings)
    targets = [deepcopy(claim) for claim in report.get('claim_citations') or []
               if claim.get('claim_id') in target_ids]
    try:
        response = request_repair(targets)
        repaired = validate_batch_judgments(targets, response)
        expected = {claim['claim_id'] for claim in report.get('claim_citations') or []}
        preserved = [finding for finding in findings
                     if finding.get('claim_id') in expected and finding.get('claim_id') not in target_ids]
        output['audit_findings'] = preserved + repaired
        receipt.update(status='complete', repaired_claim_ids=[finding['claim_id'] for finding in repaired],
                       after=identity_errors(report, output['audit_findings']))
    except Exception as exc:
        receipt.update(error=f'{type(exc).__name__}: {exc}', after=errors)
    return output
