"""Exact report-claim reuse across drafts; no clinical verdict inference."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json


AUDIT_POLICY_VERSION = 'conditional-applicability-v1'


AUDIT_CLAIM_PROJECTION_FIELDS = (
    'claim_id', 'claim', 'citation', 'source_core_summary', 'evidence_level',
    'evidence_handle', 'evidence_receipt_id', 'verified', 'source_agent',
    'source_claim_id', 'source_output_id', 'source_revision', 'claim_origin',
    'derived_from_claim_ids',
)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def _digest(value):
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _report_projection(report):
    """Hash clinical wording, not output revision/audit bookkeeping."""
    return {
        key: value for key, value in (report or {}).items()
        if key not in {
            'claim_citations', 'systemic_assessment', 'pharmacy_assessment',
            'proposed_actions', 'workflow_validation', 'systemic_contract_warnings',
            'evidence_policy_events', 'report_metadata',
        }
    }


def audit_claim_fingerprint(report, claim):
    """Bind a judgment to its exact evidence and report wording context."""
    return _digest({
        'audit_policy_version': AUDIT_POLICY_VERSION,
        'report_context': _report_projection(report),
        'claim': {key: deepcopy(claim.get(key))
                  for key in AUDIT_CLAIM_PROJECTION_FIELDS},
    })


def audit_findings_match_current_policy(report, findings):
    """Require every preserved judgment to use the current semantic policy."""
    from core.audit_identity import active_claims
    by_id = {claim['claim_id']: claim for claim in active_claims(report)}
    if not isinstance(findings, list):
        return False
    return all(
        isinstance(row, dict)
        and row.get('claim_id') in by_id
        and row.get('audit_context_fingerprint') == audit_claim_fingerprint(
            report, by_id[row['claim_id']])
        for row in findings
    )


def audit_reuse_plan(previous, report):
    """Select completed judgments whose exact context/evidence is unchanged.

    A missing or partial old audit cannot authorize a new request. An empty
    selection is valid only if the new report actually contains no active
    claims. No claim ID alone is sufficient to reuse a verdict.
    """
    from core.audit_identity import active_claims, audit_context_manifest

    claims = active_claims(report)
    previous = previous if isinstance(previous, dict) else {}
    if previous.get('audit_execution_status') != 'complete':
        # Partial/transport-failed audits have their own exact-ID recovery
        # path. Do not reinterpret a subset as a full new report's reuse plan.
        return {
            'reusable': [], 'pending': list(map(deepcopy, claims)),
            'reused_findings': [], 'fingerprints': {
                claim['claim_id']: audit_claim_fingerprint(report, claim) for claim in claims},
            'previous_complete_for_pending': False,
            'previous_audit_incomplete': previous.get('audit_execution_status') == 'incomplete',
            'manifest': audit_context_manifest(report),
        }
    rows = previous.get('audit_findings') or []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        rows = []
    by_claim = {}
    duplicates = set()
    for row in rows:
        claim_id = row.get('claim_id')
        if claim_id in by_claim:
            duplicates.add(claim_id)
        by_claim[claim_id] = row
    duplicate_ids = {claim_id for claim_id, count in __import__('collections').Counter(
        claim.get('claim_id') for claim in claims).items() if count != 1}
    reusable = []
    missing = []
    fingerprints = {}
    for claim in claims:
        claim_id = claim['claim_id']
        fingerprint = audit_claim_fingerprint(report, claim)
        fingerprints[claim_id] = fingerprint
        row = by_claim.get(claim_id)
        if (claim_id not in duplicate_ids and claim_id not in duplicates
                and row is not None and row.get('audit_context_fingerprint') == fingerprint):
            reusable.append({'claim': deepcopy(claim), 'finding': deepcopy(row),
                             'fingerprint': fingerprint})
        else:
            missing.append(deepcopy(claim))
    previous_status = previous.get('audit_execution_status')
    # A previously complete audit can supply only exact unchanged claims;
    # the recovery executor still audits every pending/changed current claim.
    previous_complete = previous_status == 'complete'
    return {
        'reusable': reusable,
        'pending': missing,
        'reused_findings': [row['finding'] for row in reusable],
        'fingerprints': fingerprints,
        'previous_complete_for_pending': previous_complete,
        'previous_audit_incomplete': previous_status == 'incomplete',
        'manifest': audit_context_manifest(report),
    }


def bind_reused_findings(reusable, report_sha256):
    """Preserve verdict values and lineage, never convert reused to new work."""
    rows = []
    for row in reusable or []:
        finding = deepcopy(row['finding'])
        finding.update({
            'audited_report_sha256': report_sha256,
            'audit_reuse_status': 'exact_claim_and_context_reused',
            'audit_reuse_source_fingerprint': row['fingerprint'],
            'audit_context_fingerprint': row['fingerprint'],
        })
        rows.append(finding)
    return rows


def attach_fresh_fingerprints(findings, fingerprints, report_sha256):
    rows = []
    for finding in findings or []:
        claim_id = finding.get('claim_id')
        if claim_id not in fingerprints:
            raise ValueError('Fresh audit finding has no exact current-report fingerprint')
        rows.append({**deepcopy(finding),
                     'audited_report_sha256': report_sha256,
                     'audit_context_fingerprint': fingerprints[claim_id]})
    return rows


def merge_reused_audit(previous, plan, fresh, report, report_sha256):
    """Combine exact reused judgments and freshly executed claim judgments."""
    from core.audit_identity import identity_errors
    if identity_errors(report, fresh.get('audit_findings') or [])['unexpected']:
        raise ValueError('Fresh audit returned an unexpected current-report claim ID')
    fresh = deepcopy(fresh or {})
    from core.audit_identity import active_claims, validate_batch_judgments
    expected = [claim['claim_id'] for claim in active_claims(report)]
    by_id = {**{row['claim']['claim_id']: row['claim'] for row in plan['reusable']},
             **{claim['claim_id']: claim for claim in plan['pending']}}
    fresh_findings = validate_batch_judgments(
        [by_id[finding['claim_id']] for finding in fresh.get('audit_findings') or []],
        {'audit_findings': fresh.get('audit_findings') or []},
    ) if fresh.get('audit_findings') else []
    reused = bind_reused_findings(plan['reusable'], report_sha256)
    fresh_bound = attach_fresh_fingerprints(fresh_findings, plan['fingerprints'], report_sha256)
    by_id = {row['claim_id']: row for row in [*reused, *fresh_bound]}
    missing = [claim_id for claim_id in expected if claim_id not in by_id]
    duplicate = [claim_id for claim_id in expected if len([
        row for row in [*reused, *fresh_bound] if row['claim_id'] == claim_id]) != 1]
    ordered = [by_id[claim_id] for claim_id in expected if claim_id in by_id]
    fresh.update({
        'audit_findings': ordered,
        'audit_reuse': {
            'status': 'applied',
            'reused_claim_ids': [row['claim']['claim_id'] for row in plan['reusable']],
            'freshly_audited_claim_ids': [row['claim_id'] for row in fresh_bound],
            'previous_audit_incomplete': plan['previous_audit_incomplete'],
            'unchanged_evidence_and_report_context_only': True,
            'fingerprints': plan['fingerprints'],
        },
    })
    coverage = deepcopy(fresh.get('audit_coverage') or {})
    reuse_counts = {
        claim_id: len([finding for finding in ordered if finding['claim_id'] == claim_id])
        for claim_id in expected
    }
    coverage.update({
        'status': 'complete' if not missing and not duplicate and len(ordered) == len(expected)
                  else 'incomplete',
        'completed_claim_ids': [row['claim_id'] for row in ordered],
        'reused_claim_ids': [row['claim_id'] for row in reused],
        'missing_audit_claim_ids': missing,
        'duplicate_audit_claim_ids': [claim_id for claim_id, count in reuse_counts.items()
                                      if count > 1],
    })
    fresh['audit_coverage'] = coverage
    fresh['audit_execution_status'] = 'complete' if coverage['status'] == 'complete' else 'incomplete'
    if missing or duplicate:
        fresh['audit_execution_error'] = {
            'kind': 'audit_coverage', 'claim_ids': sorted(set(missing + duplicate)),
            'reason': 'audit_reuse_requires_exact_complete_coverage',
        }
    return fresh


def next_claim_recovery(audit):
    """Expose only genuinely failed pending claims for the existing recovery path."""
    from core.audit_identity import active_claims
    audit = audit if isinstance(audit, dict) else {}
    if audit.get('audit_execution_status') != 'incomplete':
        return None
    error = audit.get('audit_execution_error') or {}
    if not isinstance(error, dict) or error.get('kind') not in {'retryable_transport', 'audit_coverage'}:
        return None
    if error.get('reason') == 'audit_reuse_requires_exact_complete_coverage':
        return None
    # Reused complete findings are not re-purchased after a different batch
    # fails. Only the new pending transport errors are eligible for recovery.
    reused = set((audit.get('audit_reuse') or {}).get('reused_claim_ids') or [])
    pending = [claim_id for claim_id in error.get('claim_ids') or []
               if claim_id not in reused]
    return pending or None