"""One bounded auditor-owned repair of missing/duplicate per-claim judgments."""
from collections import Counter
from copy import deepcopy

from pydantic import BaseModel, Field
from schemas.v6_expert_schemas import AuditFinding


class ClaimAuditIdentityRepair(BaseModel):
    audit_findings: list[AuditFinding] = Field(description="One finding for every requested exact claim_id. Never group claims or invent IDs.")


def identity_errors(report, findings):
    expected = [c.get('claim_id') for c in report.get('claim_citations') or []]
    counts = Counter(f.get('claim_id') for f in findings if isinstance(f, dict))
    return {'missing': [cid for cid in expected if counts[cid] == 0],
            'duplicate': [cid for cid in expected if counts[cid] > 1],
            'unexpected': [cid for cid in counts if cid not in expected],
            'invalid_report_identity': any(not cid for cid in expected) or len(set(expected)) != len(expected)}


def repair_audit_identity(report, audit, request_repair):
    """Never assign a grouped judgment to source IDs or manufacture support."""
    output = deepcopy(audit)
    findings = output.get('audit_findings') or []
    errors = identity_errors(report, findings)
    target_ids = set(errors['missing'] + errors['duplicate'])
    if not target_ids or errors['invalid_report_identity']:
        return output
    receipt = {'attempted': True, 'before': errors, 'status': 'unresolved'}
    output['audit_identity_repair'] = receipt
    # Keep the exact original response for replay, including aggregate IDs.
    receipt['original_findings'] = deepcopy(findings)
    targets = [deepcopy(c) for c in report.get('claim_citations') or [] if c.get('claim_id') in target_ids]
    try:
        response = request_repair(targets)
        response = response.model_dump() if hasattr(response, 'model_dump') else response
        repaired = ClaimAuditIdentityRepair.model_validate(response).model_dump()['audit_findings']
        repair_ids = [r['claim_id'] for r in repaired]
        if set(repair_ids) != target_ids or len(repair_ids) != len(target_ids):
            raise ValueError('Repair must return exactly one judgment per requested claim_id')
        expected = {c['claim_id'] for c in report.get('claim_citations') or []}
        preserved = [f for f in findings if f.get('claim_id') in expected and f.get('claim_id') not in target_ids]
        output['audit_findings'] = preserved + repaired
        receipt.update(status='complete', repaired_claim_ids=repair_ids,
                       after=identity_errors(report, output['audit_findings']))
    except Exception as exc:
        receipt.update(error=f'{type(exc).__name__}: {exc}', after=errors)
    return output
