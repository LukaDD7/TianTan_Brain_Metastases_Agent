"""Explicit context contracts and bounded per-claim evidence auditing.

The active final-report claims are the only enumeration authority for per-claim
judgments. Source outputs and revision tasks provide context, never output IDs.
"""
from collections import Counter
from copy import deepcopy
import hashlib
import json

from pydantic import BaseModel, Field, field_validator

from schemas.v6_expert_schemas import AuditFinding


AUDIT_CONTEXT_VERSION = '1.0.0'
AUDIT_BATCH_SIZE = 4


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
    """Transport shape only; exact revision identities are validated separately."""
    clinical_audit_version: str = '1.0.0'
    clinical_findings: list[dict] = Field(default_factory=list)
    detected_violations: list[dict] = Field(default_factory=list)
    revision_resolutions: list[RevisionResolutionAudit] = Field(default_factory=list)
    summary: str = ''


class RawAuditFinding(BaseModel):
    """Transport shape: normalize explicit human aliases before metric use."""
    claim_id: str
    claim: str = ''
    citation: str = ''
    physical_traceability: bool | str
    support_consistency: bool
    ebm_level_correctness: bool = False
    semantic_support_status: str | None = None
    patient_applicability: str | None = None
    physical_replay_status: str | None = None
    audit_comments: str = ''


class AuditBatchOutput(BaseModel):
    audit_findings: list[RawAuditFinding]

    @field_validator('audit_findings')
    @classmethod
    def reject_empty_or_blank_id(cls, findings):
        if not findings:
            raise ValueError('An audit batch must contain per-claim judgments')
        if any(not finding.claim_id for finding in findings):
            raise ValueError('Every audit finding must have an exact claim_id')
        return findings


def validate_holistic_audit_output(response, tasks):
    """Validate semantic findings and require one receipt per submitted task."""
    from schemas.pharmacy import ClinicalAuditFinding, RevisionResolution
    response = response.model_dump() if hasattr(response, 'model_dump') else response
    output = dict(response)
    output['clinical_findings'] = [
        ClinicalAuditFinding.model_validate(row).model_dump()
        for row in output.get('clinical_findings') or []
    ]
    resolutions = [
        RevisionResolution.model_validate(row).model_dump()
        for row in output.get('revision_resolutions') or []
    ]
    expected = {(task['owner'], task['finding_id']): task
                for task in tasks or []
                if task.get('status') == 'awaiting_clinical_review'}
    seen = set()
    for row in resolutions:
        key = (row['owner'], row['finding_id'])
        if key in seen:
            raise ValueError(f'Duplicate revision resolution: {key}')
        seen.add(key)
        if key not in expected:
            raise ValueError(f'Resolution does not identify a submitted revision task: {key}')
        if row['status'] == 'blocked':
            task = expected[key]
            latest = task.get('checked_revision')
            if latest is None or task.get('attempts', 0) < 1:
                raise ValueError('Blocked requires a reviewed submitted Output, not an unexecuted repair')
    missing = sorted(set(expected) - seen)
    if missing:
        raise ValueError(f'Missing exact revision resolutions for submitted tasks: {missing}')
    output['revision_resolutions'] = resolutions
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
    batches = [claims[index:index + batch_size] for index in range(0, len(claims), batch_size)]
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


def holistic_audit_input(report, patient_input, temporal, latest_source_outputs=None,
                         revision_tasks=None, supplemental_context=''):
    """Label every material role instead of concatenating anonymous payloads."""
    contexts = [
        ('CONTEXT 1: CURRENT FINAL REPORT (this is the report under review)',
         {'context_role': 'final_report', 'report': report}),
        ('CONTEXT 2: PATIENT RECORD (deidentified facts only)',
         {'context_role': 'patient_record', 'record': patient_input}),
        ('CONTEXT 3: LATEST SOURCE OUTPUTS (background; not active-claim IDs)',
         {'context_role': 'latest_source_outputs', 'outputs': latest_source_outputs or []}),
        ('CONTEXT 4: OPEN REVISION TASKS (repair context; not active-claim IDs)',
         {'context_role': 'revision_tasks', 'tasks': revision_tasks or []}),
    ]
    manifest = audit_context_manifest(report)
    return (
        temporal + '\n\n'
        + json.dumps({'context_contract_version': manifest['context_contract_version'],
                      'active_claim_authority': manifest['active_claim_authority'],
                      'instruction': 'Audit the CURRENT FINAL REPORT only. Source outputs and revision tasks '
                                     'are background, never an active-claim ID source. Return holistic '
                                     'clinical/safety findings and revision resolutions; Python separately '
                                     'owns bounded per-claim audit_findings and EGR/SCR.'}, ensure_ascii=False)
        + '\n\n' + '\n\n'.join(
            f'=== {title} ===\n{json.dumps(body, ensure_ascii=False)}'
            for title, body in contexts)
        + '\n\n=== CONTEXT 5: DETERMINISTIC REPLAY AND CITATION WARNINGS ===\n'
        + 'node_citation_verify has already replayed structured tool calls. '
          'For external citations with verified=true and non-empty source_core_summary, treat physical '
          'traceability as satisfied unless the source is negative/no-hit or the claim overstates it. '
          'Distinguish physical replay from semantic support.\n'
        + supplemental_context
        + '\n\n=== OUTPUT BOUNDARY ===\n'
        + 'Only the current final report is being audited. Do not enumerate upstream source IDs.\n'
        + 'For every clinical_finding, kind MUST be exactly one of: patient_fact, missing_evidence, '
          'source_plan, report_expression, citation_display, execution, stale_review. '
          'semantic_support MUST be exactly one of: direct, partial, unsupported, uncertain. '
          'patient_applicability MUST be exactly one of: applicable, extrapolated, not_applicable, uncertain. '
          'Put prose explanations only in description and repair_instruction. '
          'Every revision_resolution needs the exact submitted owner/finding_id and status '
          'resolved, unresolved, or blocked. Never use free text in these enum fields.'
    )


def claim_batch_report_projection(report, claims):
    """Current report wording plus only this batch's evidence.

    Full upstream bundle copies, every other claim, and tool replay metadata are
    execution/audit context, not necessary model input for a four-claim batch.
    The full report and all role-separated prompts remain in the graph/trace.
    """
    projected = {
        key: deepcopy(value) for key, value in report.items()
        if key not in {
            'claim_citations', 'systemic_assessment', 'pharmacy_assessment',
            'proposed_actions', 'workflow_validation', 'systemic_contract_warnings',
            'evidence_policy_events',
        }
    }
    projected['claim_citations'] = [{
        key: deepcopy(claim.get(key)) for key in (
            'claim_id', 'claim', 'citation', 'source_core_summary', 'evidence_level',
            'evidence_handle', 'evidence_receipt_id', 'verified',
        )
    } for claim in claims]
    projected['projection_contract'] = {
        'scope': 'current_report_wording_and_this_active_claim_batch_only',
        'active_claim_ids': [claim['claim_id'] for claim in claims],
        'full_report_remains_in': 'MDTState.final_report and audit_request_receipts',
        'excluded': 'other claims, duplicate upstream bundles, action/workflow mirrors, tool replay arguments and execution metadata',
    }
    return projected


def audit_claim_batch_prompt(report, claims, patient_input, temporal, repair=False):
    manifest = audit_context_manifest(report)
    batch_ids = [claim['claim_id'] for claim in claims]
    report_projection = claim_batch_report_projection(report, claims)
    return (
        temporal + '\n\n'
        '=== CONTEXT 1: AUTHORITATIVE ACTIVE-CLAIM BATCH (this is the final report claim subset) ===\n'
        + json.dumps({'context_role': 'active_claims',
                      'authority': manifest['active_claim_authority'],
                      'batch_claim_ids': batch_ids,
                      'instruction': 'Return EXACTLY one AuditFinding for each listed claim_id, in the same order. '
                                     'Do not output IDs from any other context. Do not merge or split claims.',
                      'claims': claims}, ensure_ascii=False)
        + '\n\n=== CONTEXT 2: CURRENT FINAL REPORT WORDING AND THIS BATCH EVIDENCE (clinical wording under review) ===\n'
        + json.dumps(report_projection, ensure_ascii=False)
        + '\n\n=== CONTEXT 3: PATIENT RECORD (facts only) ===\n'
        + patient_input
        + '\n\n=== OUTPUT BOUNDARY ===\n'
        + ('This is a bounded identity repair for the active batch; do not re-audit unrelated IDs.\n' if repair else '')
        + 'Only audit_findings is returned by this call. Python merges batches and computes EGR/SCR. '
          'The previous attempt is not authoritative: you MUST include every requested claim_id, even if '
          'you previously returned only a prefix. Empty findings are never a valid batch response. '
          'Judge physical replay, semantic support, patient applicability and evidence-level wording independently. '
          'Use ONLY these exact enum values, even when adding limitations in audit_comments: '
          'physical_traceability=true|false; semantic_support_status=direct|partial|unsupported|uncertain; '
          'patient_applicability=applicable|extrapolated|not_applicable|uncertain. '
          'For a directly verified patient fact, use applicable, not direct_patient_fact. '
          'For a general source applied to this patient, use extrapolated; scope limits belong in '
          'audit_comments, never in the enum value. '
          'Preserve uncertainty; never invent evidence or upgrade partial support to direct.'
    )


def validate_batch_judgments(claims, response):
    response = response.model_dump() if hasattr(response, 'model_dump') else response
    from skills.evidence_reliability.scripts.report import (
        audit_findings_schema_errors, normalize_audit_finding_enums,
    )
    findings = normalize_audit_finding_enums(response['audit_findings'])[0]
    errors = audit_findings_schema_errors(findings)
    if errors:
        raise ValueError(f'Audit batch has unsupported judgment vocabulary: {errors}')
    findings = AuditBatchOutput.model_validate({'audit_findings': findings}).model_dump()['audit_findings']
    expected = [claim['claim_id'] for claim in claims]
    actual = [finding['claim_id'] for finding in findings]
    if actual != expected:
        raise ValueError(f'Audit batch must return exact ordered claim IDs: expected={expected}, actual={actual}')
    return findings


def audit_active_claims(report, patient_input, temporal, request_batch, batch_size=AUDIT_BATCH_SIZE):
    """Audit bounded active-claim batches; preserve all raw responses for replay."""
    claims = active_claims(report)
    batches = [claims[index:index + batch_size] for index in range(0, len(claims), batch_size)]
    findings = []
    receipts = []
    for index, batch in enumerate(batches):
        receipt = {'batch_id': f'active_claims_{index + 1:03d}',
                   'claim_ids': [claim['claim_id'] for claim in batch], 'status': 'unresolved'}
        try:
            raw = request_batch(deepcopy(batch), repair=False, batch_id=receipt['batch_id'])
            raw = raw.model_dump() if hasattr(raw, 'model_dump') else raw
            receipt['raw_response'] = deepcopy(raw)
            batch_findings = validate_batch_judgments(batch, raw)
        except Exception as exc:
            receipt['initial_error'] = f'{type(exc).__name__}: {exc}'
            try:
                raw = request_batch(deepcopy(batch), repair=True, batch_id=receipt['batch_id'])
                raw = raw.model_dump() if hasattr(raw, 'model_dump') else raw
                receipt['repair_raw_response'] = deepcopy(raw)
                batch_findings = validate_batch_judgments(batch, raw)
                receipt['repair_attempted'] = True
            except Exception as repair_exc:
                receipt.update(error=f'{type(repair_exc).__name__}: {repair_exc}', repair_attempted=True)
                receipts.append(receipt)
                return {'audit_findings': findings,
                        'audit_coverage': {'status': 'incomplete', 'batches': receipts,
                                           'completed_claim_ids': [finding['claim_id'] for finding in findings],
                                           'manifest': audit_context_manifest(report)}}
        findings.extend(batch_findings)
        receipt['status'] = 'complete'
        receipts.append(receipt)
    return {'audit_findings': findings,
            'audit_coverage': {'status': 'complete', 'batches': receipts,
                               'completed_claim_ids': [finding['claim_id'] for finding in findings],
                               'manifest': audit_context_manifest(report)}}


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
