"""Final artifact identity, fact traceability and audit arithmetic."""
from copy import deepcopy
import hashlib
import json


def normalize_audit_finding_enums(findings):
    """Normalize explicit legacy/model spellings without changing judgments.

    This is a vocabulary boundary, not a relaxation of the direct-support gate.
    Unknown values remain visible and therefore fail closed in audit_metrics.
    """
    normalized = deepcopy(findings)
    changes = []
    physical = {'satisfied': True, 'unsatisfied': False, 'verified': True,
                'replayable': True, 'failed': False, 'not_traceable': False}
    semantics = {
        'direct': 'direct', 'direct_with_scope_limit': 'direct',
        'partial': 'partial', 'unsupported': 'unsupported', 'uncertain': 'uncertain',
    }
    applicability = {
        'direct': 'applicable', 'applicable': 'applicable',
        'direct_patient_fact': 'applicable',
        'conditionally_applicable': 'applicable',
        'partial': 'extrapolated', 'extrapolated': 'extrapolated',
        'limited_extrapolation_explicitly_disclosed': 'extrapolated',
        'extrapolated_with_explicit_limits': 'extrapolated',
        'direct_for_general_testing_recommendations_not_for_csf_strategy': 'extrapolated',
        'conditional_extrapolation_disclosed': 'extrapolated',
        'conditionally_extrapolated': 'extrapolated',
        'not_applicable': 'not_applicable', 'uncertain': 'uncertain',
    }
    for index, finding in enumerate(normalized):
        if not isinstance(finding, dict):
            continue
        for field, mapping in [('physical_traceability', physical),
                               ('semantic_support_status', semantics),
                               ('patient_applicability', applicability)]:
            old = finding.get(field)
            if isinstance(old, str) and old.strip().lower() in mapping:
                new = mapping[old.strip().lower()]
                finding[field] = new
                if old != new:
                    changes.append({'finding_index': index, 'field': field,
                                    'from': old, 'to': new})
    return normalized, changes


def audit_findings_schema_errors(findings):
    """Report unsupported values before vocabulary normalization.

    This lightweight check runs at the raw structured-tool boundary. Unknown
    values stay visible and fail closed rather than becoming model judgments.
    """
    errors = []
    physical = {'satisfied', 'unsatisfied', 'verified', 'replayable',
                'failed', 'not_traceable'}
    semantics = {None, 'direct', 'direct_with_scope_limit',
                 'partial', 'unsupported', 'uncertain'}
    applicability = {
        None, 'direct', 'applicable', 'direct_patient_fact',
        'conditionally_applicable', 'partial', 'extrapolated',
        'limited_extrapolation_explicitly_disclosed',
        'extrapolated_with_explicit_limits',
        'direct_for_general_testing_recommendations_not_for_CSF_strategy',
        'conditional_extrapolation_disclosed', 'conditionally_extrapolated',
        'not_applicable', 'uncertain',
    }
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            errors.append(f'audit_findings[{index}]: not_an_object')
            continue
        for field, allowed in [('physical_traceability', physical),
                               ('semantic_support_status', semantics),
                               ('patient_applicability', applicability)]:
            value = finding.get(field)
            valid = (
                type(value) is bool or type(value) is str and value in allowed
                if field == 'physical_traceability' else value in allowed)
            if not valid:
                errors.append(f'audit_findings[{index}].{field}: invalid_value={value!r}')
    return errors


def claim_evidence_domain(claim):
    from core.specialist_output_hydration import has_external_source_marker
    from .binding import is_patient_record_claim
    unbound_patient_observation = (
        claim.get('claim_type') == 'patient_observation'
        and not (claim.get('evidence_handle') or claim.get('evidence_receipt_id'))
        and claim.get('tool_name') in {None, '', 'patient_record'}
        and not has_external_source_marker(claim)
    )
    return ('patient_record'
            if is_patient_record_claim(claim) or unbound_patient_observation
            else 'external_evidence')


def audit_metrics(report, audit_output):
    claims = report.get('claim_citations') or []
    findings, _ = normalize_audit_finding_enums(audit_output.get('audit_findings') or [])
    table = {}
    duplicate_ids = set()
    for finding in findings:
        cid = finding.get('claim_id')
        if cid in table:
            duplicate_ids.add(cid)
        if cid:
            table[cid] = finding
    patient_facts = [c for c in claims if claim_evidence_domain(c) == 'patient_record']
    external = [c for c in claims if claim_evidence_domain(c) == 'external_evidence']
    def reviewed(c):
        return c.get('claim_id') in table and c.get('claim_id') not in duplicate_ids
    def supported(c):
        f = table.get(c.get('claim_id'), {})
        return (reviewed(c) and f.get('support_consistency') is True
                and f.get('semantic_support_status') == 'direct'
                and f.get('patient_applicability') in {'applicable','extrapolated'})
    def grounded(c):
        return c.get('verified') is True and reviewed(c)
    grounded_external = [c['claim_id'] for c in external if grounded(c)]
    grounded_patient_facts = [c['claim_id'] for c in patient_facts if grounded(c)]
    egr = len(grounded_external) / len(external) if external else None
    patient_fact_traceability = (
        len(grounded_patient_facts) / len(patient_facts) if patient_facts else None)
    scr = sum(supported(c) for c in claims) / len(claims) if claims else None
    missing = [c.get('claim_id') for c in claims if not reviewed(c)]
    violations = bool(audit_output.get('detected_violations'))
    material_clinical_findings = bool(audit_output.get('clinical_findings'))
    egr_passed = egr is None or egr >= 0.85
    patient_fact_traceability_passed = (
        patient_fact_traceability is None or patient_fact_traceability >= 0.85)
    support_passed = scr is not None and scr >= 0.85
    origin_metrics = {
        origin: {'total': 0, 'supported': 0, 'failed': 0}
        for origin in ('verbatim', 'derived', 'unclassified')
    }
    for claim in claims:
        origin = claim.get('claim_origin')
        if origin not in {'verbatim', 'derived'}:
            source_claim = claim.get('source_claim')
            if isinstance(source_claim, str) and claim.get('source_claim_id'):
                origin = 'verbatim' if claim.get('claim') == source_claim else 'derived'
            else:
                origin = 'unclassified'
        origin_metrics[origin]['total'] += 1
        origin_metrics[origin]['supported' if supported(claim) else 'failed'] += 1
    claim_origin_metrics = {'total_claims': len(claims), **origin_metrics}
    return {'egr':egr,'support_consistency_rate':scr,'auditor_pass_threshold':audit_output.get('pass_threshold'),
            'patient_fact_traceability_rate':patient_fact_traceability,
            'claim_origin_metrics':claim_origin_metrics,
            'derived_claim_count':origin_metrics['derived']['total'],
            'derived_claim_support_failures':origin_metrics['derived']['failed'],
            'audit_findings_support_failures':sum(not supported(c) for c in claims),
            'audit_findings_count':len(claims),'has_detected_violations':violations,
            'has_material_clinical_findings':material_clinical_findings,
            'egr_passed':egr_passed,'support_passed':support_passed,
            'patient_fact_traceability_passed':patient_fact_traceability_passed,
            'auditor_passed':not violations and not material_clinical_findings and not missing,
            'passed':(egr_passed and patient_fact_traceability_passed and support_passed
                      and not violations and not material_clinical_findings and not missing),
            'basis':'source_separated_deterministic_physical_and_semantic_claims_v2',
            'external_count':len(external),'grounded_external_count':len(grounded_external),
            'patient_fact_count':len(patient_facts),
            'grounded_patient_fact_count':len(grounded_patient_facts),
            'external_claim_ids':[c['claim_id'] for c in external],
            'grounded_external_claim_ids':grounded_external,
            'patient_fact_claim_ids':[c['claim_id'] for c in patient_facts],
            'grounded_patient_fact_claim_ids':grounded_patient_facts,
            'missing_audit_claim_ids':missing,'duplicate_audit_claim_ids':sorted(x for x in duplicate_ids if x)}


def fact_ledger(patient, review):
    rows = []
    for check in (review or {}).get('fact_checks') or []:
        quote = check.get('source_quote') or ''
        start = patient.find(quote) if quote else -1
        rows.append({'parameter':check['parameter'],'declared_status':check['status'],
                     'source_quote':quote or None,'source_span':[start,start+len(quote)] if start>=0 else None,
                     'quote_matches_record':bool(quote) and start>=0,'observed_at':check.get('observed_at'),
                     'current_value_confirmed':False,
                     'freshness_note':'Date and current suitability require clinical interpretation; no historical value is promoted by this ledger.'})
    return {'record_sha256':hashlib.sha256(patient.encode()).hexdigest(),'facts':rows,'clinical_approval':False}


def actionability_warnings(report):
    warnings = []; summary = report.get('patient_summary') or {}
    if summary.get('kps_score') is None:
        warnings.append('预后评分所需KPS未提供；不能据此计算该评分，也不自动推断ECOG或所有治疗域均不可讨论。')
    diagnosis = str(summary.get('primary_diagnosis') or '').strip()
    if not diagnosis or diagnosis in {'unknown','未知','原发未明'}:
        warnings.append('原发诊断字段未确定；相关病种策略需要专科澄清。')
    for task in ((report.get('pharmacy_assessment') or {}).get('evidence_obligations') or []):
        if task.get('status') not in {'fulfilled','not_applicable'}:
            warnings.append(f"药学任务{task.get('obligation_id')}尚未完成：{task.get('explanation','')}")
    return warnings


def final_report_checks(report: dict, patient: str, outputs: list, receipts: list, context: dict) -> dict:
    from core.v9_orchestrator_graph import read_final_report
    from core.evidence_policy import evidence_context
    from nodes.node_citation_verify.scripts.verify_citations import verify_citations
    from core.safety_invariants import run_safety_check
    schema_error = None
    try:
        read_final_report(report)
    except ValueError as exc:
        schema_error = str(exc)
    with evidence_context(context):
        citations, n_good, n_bad, n_skipped = verify_citations(deepcopy(report.get('claim_citations') or []), evidence_receipts=receipts)
    actions = report.get('proposed_actions') or []
    proposed = [a for a in actions if a.get('intent') in {'proposed','conditional'}]
    # The typed action path is authoritative when the report supplies intents.
    # Do not let historical prose in a JSON field masquerade as a new order.
    rules = run_safety_check(json.dumps(proposed,ensure_ascii=False),{o['agent']:o['output'] for o in outputs}) if proposed else run_safety_check(json.dumps(report,ensure_ascii=False),{o['agent']:o['output'] for o in outputs})
    projected_rules = run_safety_check(json.dumps(proposed,ensure_ascii=False),{o['agent']:o['output'] for o in outputs})
    return {'check_version':'1.0.0','schema_valid':schema_error is None,'schema_error':schema_error,
            'physical_citation_counts':{'verified':n_good,'failed':n_bad,'skipped':n_skipped},
            'legacy_full_report_rules':rules,'structured_action_rules':projected_rules,
            'structured_action_count':len(proposed),
            'structured_action_scope':('typed_proposed_and_conditional_actions' if proposed else
                                       'unavailable_no_typed_actions_conservative_full_report_fallback'),
            'structured_action_coverage':'available' if proposed else 'unavailable',
            'rules_disagreement_requires_review':rules.get('passed')!=projected_rules.get('passed'),
            'patient_fact_ledger':fact_ledger(patient,report.get('pharmacy_assessment')),
            'clinical_approval':False,'graph_gate_result_unchanged':True}
