from copy import deepcopy

from core.audit_identity import repair_audit_identity
from skills.evidence_reliability.scripts.report import (
    audit_findings_schema_errors,
    audit_metrics,
    normalize_audit_finding_enums,
)


def judgment(cid, supported=False):
    return {'claim_id':cid,'claim':'Current assertion','citation':'Registered source',
            'physical_traceability':True,'support_consistency':supported,'ebm_level_correctness':False,
            'semantic_support_status':'direct' if supported else 'unsupported',
            'patient_applicability':'applicable','audit_comments':'Independent test judgment.'}


def report():
    return {'claim_citations':[{'claim_id':cid,'claim':'Current assertion','tool_name':'search_evidence','verified':True} for cid in ('a','b')]}


def test_missing_id_gets_one_focused_reaudit_without_changing_existing_judgment():
    audit={'audit_findings':[judgment('a'),judgment('invented_group')],'clinical_findings':[{'finding_id':'original_issue'}]}
    before=deepcopy(audit);calls=[]
    def repair(targets):
        calls.append([c['claim_id'] for c in targets]);return {'audit_findings':[judgment('b',True)]}
    result=repair_audit_identity(report(),audit,repair)
    assert calls==[['b']] and audit==before
    assert result['audit_findings'][0]==audit['audit_findings'][0]
    assert result['clinical_findings']==audit['clinical_findings']
    assert result['audit_identity_repair']['status']=='complete'
    metrics=audit_metrics(report(),result)
    assert metrics['missing_audit_claim_ids']==[] and metrics['support_consistency_rate']==0.5
    assert not metrics['passed']  # ID completeness must not turn real unsupported claims into passes.


def test_duplicate_judgments_require_new_auditor_judgment_not_python_selection():
    result=repair_audit_identity(report(),{'audit_findings':[judgment('a'),judgment('a',True),judgment('b',True)]},
        lambda targets:{'audit_findings':[judgment('a')]})
    assert [r['claim_id'] for r in result['audit_findings']].count('a')==1
    assert next(r for r in result['audit_findings'] if r['claim_id']=='a')['support_consistency'] is False


def test_failed_or_wrong_identity_repair_stays_unresolved_and_does_not_repeat():
    calls=[];audit={'audit_findings':[judgment('a')]}
    def wrong(targets):
        calls.append(1);return {'audit_findings':[judgment('another_group')]}
    result=repair_audit_identity(report(),audit,wrong)
    assert len(calls)==1 and result['audit_findings']==audit['audit_findings']
    assert result['audit_identity_repair']['status']=='unresolved'
    assert audit_metrics(report(),result)['missing_audit_claim_ids']==['b']


def test_transport_failure_cannot_become_an_audit_judgment():
    def fail(targets):raise TimeoutError('Unavailable')
    result=repair_audit_identity(report(),{'audit_findings':[]},fail)
    assert result['audit_findings']==[] and result['audit_identity_repair']['status']=='unresolved'
    assert 'TimeoutError' in result['audit_identity_repair']['error']


def test_complete_audit_and_invalid_report_identity_do_not_spend_a_repair_call():
    def unexpected(targets):raise AssertionError('should not call model')
    audit={'audit_findings':[judgment('a'),judgment('b')]}
    assert repair_audit_identity(report(),audit,unexpected)==audit
    assert repair_audit_identity({'claim_citations':[{'claim_id':None}]},{'audit_findings':[]},unexpected)=={'audit_findings':[]}


def test_explicit_human_audit_labels_normalize_without_changing_support():
    raw={'audit_findings':[judgment('a', True), judgment('b', True)]}
    raw['audit_findings'][0]['physical_traceability']='satisfied'
    raw['audit_findings'][0]['patient_applicability']='direct'
    raw['audit_findings'][1]['patient_applicability']='partial'
    assert audit_findings_schema_errors(raw['audit_findings'])==[]
    normalized,changes=normalize_audit_finding_enums(raw['audit_findings'])
    assert raw['audit_findings'][0]['physical_traceability']=='satisfied'
    assert normalized[0]['physical_traceability'] is True
    assert [f['patient_applicability'] for f in normalized]==['applicable','extrapolated']
    assert audit_metrics(report(),raw)['egr']==1.0
    assert audit_metrics(report(),raw)['support_consistency_rate']==1.0
    assert len(changes)==3


def test_enum_normalization_does_not_report_noop_repairs():
    _, changes = normalize_audit_finding_enums([judgment('a', True)])
    assert changes == []


def test_partial_support_still_fails_and_unknown_enum_fails_closed():
    raw={'audit_findings':[judgment('a', True),judgment('b', True)]}
    raw['audit_findings'][0]['semantic_support_status']='partial'
    assert audit_metrics(report(),raw)['support_consistency_rate']==0.5
    assert not audit_metrics(report(),raw)['passed']
    raw['audit_findings'][1]['patient_applicability']='direct/partial'
    assert audit_findings_schema_errors(raw['audit_findings'])
    assert not audit_metrics(report(),raw)['passed']
