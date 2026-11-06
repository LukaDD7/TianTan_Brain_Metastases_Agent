from copy import deepcopy

from tests.unit.test_holistic_audit_contract import resolution, task

from core.audit_identity import (
    AuditBatchOutput,
    active_claims,
    audit_active_claims,
    audit_claim_batch_prompt,
    audit_context_manifest,
    holistic_audit_input,
    repair_audit_identity,
    validate_batch_judgments,
)
import pytest
from skills.evidence_reliability.scripts.report import (
    audit_findings_schema_errors,
    audit_metrics,
    normalize_audit_finding_enums,
)


def judgment(cid, supported=False):
    return {'claim_id':cid,'claim':'Current assertion','citation':'Registered source',
            'physical_traceability':True,'support_consistency':supported,'ebm_level_correctness':False,
            'semantic_support_status':'direct' if supported else 'unsupported',
            'patient_applicability':'applicable','physical_replay_status':'verified',
            'audit_comments':'Independent test judgment.'}


def report():
    return {'claim_citations':[{'claim_id':cid,'claim':'Current assertion','tool_name':'search_evidence','verified':True} for cid in ('a','b')]}


def test_active_claim_manifest_and_prompt_make_context_roles_explicit():
    data = report()
    data['patient_summary'] = {'primary_diagnosis': 'synthetic'}
    manifest = audit_context_manifest(data, batch_size=1)
    assert manifest['active_claim_count'] == 2
    assert manifest['context_contract_version'] == '1.0.0'
    assert [b['claim_ids'] for b in manifest['batches']] == [['a'], ['b']]
    assert 'CURRENT_FINAL_REPORT_CLAIM_CITATIONS_ONLY' == manifest['active_claim_authority']
    assert manifest['context_roles']['latest_source_outputs']
    prompt = audit_claim_batch_prompt(data, data['claim_citations'][:1], 'deidentified record', 'cutoff')
    assert 'CONTEXT 1: AUTHORITATIVE ACTIVE-CLAIM BATCH' in prompt
    assert 'CONTEXT 2: CURRENT FINAL REPORT' in prompt
    assert 'CONTEXT 3: PATIENT RECORD (facts only)' in prompt
    assert '"context_role": "active_claims"' in prompt
    assert 'semantic_support_status=direct|partial|unsupported|uncertain' in prompt
    assert 'patient_applicability=applicable|extrapolated|not_applicable|uncertain' in prompt
    assert 'scope limits belong in' in prompt


    holistic = holistic_audit_input(
        data, 'deidentified record', 'cutoff',
        latest_source_outputs=[{'agent': 'source-sa', 'output': {'source_claim_id': 'upstream'}}],
        revision_tasks=[{'finding_id': 'repair-me'}],
        supplemental_context='replay receipt summary')
    assert 'CURRENT FINAL REPORT (this is the report under review)' in holistic
    for role in ('final_report', 'patient_record', 'latest_source_outputs', 'revision_tasks'):
        assert f'"context_role": "{role}"' in holistic
    assert 'never an active-claim ID source' in holistic
    assert 'replay receipt summary' in holistic


def test_source_revision_prompts_are_bounded_and_keep_exact_evidence():
    from core.audit_identity import revision_review_input
    giant_source = 'x' * 300_000
    giant_unrelated_claim = 'y' * 300_000
    tasks = [{
        'owner': 'source-sa', 'finding_id': 'binding_e1', 'target_field': 'e1',
        'status': 'awaiting_clinical_review', 'checked_revision': 2,
        'checked_output_id': 'output-2', 'required_action': 'Read the source and bind e1.',
        'acceptance_checks': [{'kind': 'bound_claims', 'path': '', 'claim_ids': ['e1']}],
    }]
    latest = [{'agent': 'source-sa', 'output_id': 'output-2', 'source_revision': 2,
               'status': 'success', 'extraction_method': 'structured_response',
               'output': {'reasoning': giant_source,
                          'oncology_citations': [
                              {'claim_id': 'e1', 'claim': 'Target claim', 'source_core_summary': 'Source passage',
                               'evidence_handle': 'read-e1', 'tool_args_json': giant_source},
                              {'claim_id': 'other', 'claim': giant_unrelated_claim},
                          ]}}]
    from core.audit_identity import revision_review_prompt
    batches = revision_review_input(latest, tasks)
    assert len(batches) == 1
    prompt = revision_review_prompt(batches[0])
    assert 'binding_e1' in prompt and 'output-2' in prompt
    assert 'Target claim' in prompt and 'read-e1' in prompt
    assert 'Source passage' not in prompt  # The exact handle, not replay prose, is authoritative.
    assert giant_source not in prompt and giant_unrelated_claim not in prompt
    assert len(prompt) < 5_000


def test_compound_pharmacy_repair_preserves_source_owned_clinical_output():
    """A report compound location must not be mistaken for an SA schema filter."""
    from core.audit_identity import _task_source_projection
    giant = 'x' * 300_000
    task = {
        'target_field': (
            'systemic_assessment.current_regimen.identity_uncertainty; '
            'systemic_assessment.systemic_options; oncology_citations; '
            'candidate_drug_list; recommended_systemic_drug caveat text only'
        ),
        'required_action': (
            'Re-cite po_e01, po_e02, po_e05, po_e06, po_e07 and po_e16 with '
            'the read handle; preserve gaps and bind the new label to po_01/po_05.'
        ),
        'description': 'po_e17 and po_e18 are explicitly named; po_e199 is not an existing ID.',
        'acceptance_checks': [],
    }
    claims = [{'claim_id': f'po_e{i:02d}', 'claim': f'clinical assertion {i}',
               'source_core_summary': f'read source {i}', 'evidence_handle': f'read-{i}',
               'tool_args_json': giant} for i in range(1, 20)]
    output = {
        'reasoning': giant,
        'candidate_drug_list': [{'drug': 'recorded agent'}],
        'recommended_systemic_drug': 'Conditional strategy, not a verified prescription.',
        'oncology_citations': claims,
        'systemic_assessment': {
            'current_regimen': {'identity_uncertainty': 'Schedule and dose basis remain unresolved.'},
            'systemic_options': [{'option_id': 'po_01', 'limitations': ['Attending confirmation required.']}],
            'evidence_alignment': [{'evidence_id': 'po_e17', 'binding': 'partial'}],
        },
    }
    projected = _task_source_projection(output, task)
    assert {row['claim_id'] for row in projected['oncology_citations']} == {
        f'po_e{i:02d}' for i in range(1, 20)}
    assert projected['candidate_drug_list'] == output['candidate_drug_list']
    assert projected['recommended_systemic_drug'] == output['recommended_systemic_drug']
    assert projected['systemic_assessment'] == output['systemic_assessment']
    assert all('tool_args_json' not in row and 'source_core_summary' not in row
               for row in projected['oncology_citations'])
    serialized = str(projected)
    assert giant not in serialized
    assert len(serialized) < 10_000
    # Any actually submitted oversized clinical statement remains visible as an
    # execution failure; it must never be silently shortened for a reviewer.
    output['systemic_assessment']['unrelated_history'] = giant
    with pytest.raises(ValueError, match='cannot be clinically reviewed losslessly'):
        _task_source_projection(output, task)


def test_revision_review_never_promotes_missing_or_empty_output_to_resolution():
    from core.audit_identity import validate_revision_review_batch
    with pytest.raises(ValueError, match='exact ordered task identities'):
        validate_revision_review_batch({'revision_resolutions': []}, [task()])
    with pytest.raises(ValueError, match='reviewed submitted Output'):
        validate_revision_review_batch({'revision_resolutions': [resolution()]},
                                       [{**task(), 'checked_revision': None}])


    def unexpected(*args, **kwargs):
        raise AssertionError('model must not be called')
    with pytest.raises(ValueError, match='unique non-empty'):
        audit_active_claims({'claim_citations': [{'claim_id': 'a'}, {'claim_id': 'a'}]},
                            'record', '', unexpected)


@pytest.mark.parametrize('mutate', [
    lambda rows: [rows[0]],
    lambda rows: [rows[0], dict(rows[0], claim_id='upstream_sa_claim'), rows[1]],
    lambda rows: [rows[1], rows[0]],
])
def test_wrong_batch_identity_is_not_accepted(mutate):
    rows = [judgment('a'), judgment('b')]
    with pytest.raises(ValueError, match='exact ordered claim IDs'):
        validate_batch_judgments(report()['claim_citations'],
                                 {'audit_findings': mutate(rows)})


def test_case20_descriptive_enums_normalize_without_changing_clinical_judgment():
    """Fresh Case20 failed before any batch completed on these exact labels."""
    raw = [judgment(cid, True) for cid in ('a', 'b')]
    raw[0]['patient_applicability'] = 'direct_patient_fact'
    raw[1]['semantic_support_status'] = 'direct_with_scope_limit'
    raw[1]['patient_applicability'] = 'limited_extrapolation_explicitly_disclosed'
    assert audit_findings_schema_errors(raw) == []
    result = validate_batch_judgments(report()['claim_citations'], {'audit_findings': raw})
    assert result[0]['patient_applicability'] == 'applicable'
    assert result[1]['semantic_support_status'] == 'direct'
    assert result[1]['patient_applicability'] == 'extrapolated'
    assert audit_metrics(report(), {'audit_findings': result})['support_consistency_rate'] == 1.0


@pytest.mark.parametrize('label', [
    'extrapolated_with_explicit_limits',
    'direct_for_general_testing_recommendations_not_for_CSF_strategy',
])
def test_case20_repair_applicability_aliases_remain_extrapolated(label):
    raw = [judgment('a', True), judgment('b', True)]
    raw[0]['patient_applicability'] = label
    result = validate_batch_judgments(report()['claim_citations'], {'audit_findings': raw})
    assert result[0]['patient_applicability'] == 'extrapolated'


def test_batch_audit_retries_once_and_preserves_raw_responses():
    calls = []
    def request(targets, repair=False, batch_id=''):
        calls.append(([c['claim_id'] for c in targets], repair, batch_id))
        if not repair:
            return {'audit_findings': [judgment('upstream_group')]}
        return AuditBatchOutput.model_validate({'audit_findings': [judgment(c['claim_id'], True) for c in targets]})
    result = audit_active_claims(report(), 'record', '', request)
    assert calls == [(['a', 'b'], False, 'active_claims_001'), (['a', 'b'], True, 'active_claims_001')]
    assert result['audit_coverage']['status'] == 'complete'
    assert result['audit_coverage']['batches'][0]['repair_attempted'] is True
    assert result['audit_coverage']['batches'][0]['raw_response']['audit_findings'][0]['claim_id'] == 'upstream_group'
    assert audit_metrics(report(), result)['support_consistency_rate'] == 1.0


def test_failed_identity_repair_does_not_merge_unreviewed_claims():
    calls = []
    def request(targets, repair=False, batch_id=''):
        calls.append((repair, batch_id))
        return {'audit_findings': [judgment('wrong_source_id')]}
    result = audit_active_claims(report(), 'record', '', request)
    assert calls == [(False, 'active_claims_001'), (True, 'active_claims_001')]
    assert result['audit_findings'] == []
    assert result['audit_coverage']['status'] == 'incomplete'
    assert result['audit_coverage']['completed_claim_ids'] == []
    assert len(result['audit_coverage']['batches']) == 1
    assert result['audit_coverage']['retryable_claim_ids'] == []


@pytest.mark.parametrize('mutate', [
    lambda row: {**row, 'claim_id': 'timeout'},
    lambda row: {**row, 'patient_applicability': 'temporarily unavailable'},
])
def test_validation_error_text_never_becomes_transport_recovery(mutate):
    calls = []
    def request(targets, repair=False, batch_id=''):
        calls.append(repair)
        rows = [judgment(claim['claim_id'], True) for claim in targets]
        if not repair:
            rows[0] = mutate(rows[0])
        return {'audit_findings': rows}
    def unexpected_transport(exc):
        raise AssertionError('validation errors must not enter transport classification')
    request.retryable_execution_error = unexpected_transport
    result = audit_active_claims(report(), 'record', '', request, batch_size=1)
    assert calls == [False, True, False, True]
    assert result['audit_coverage']['status'] == 'complete'
    assert result['audit_coverage']['retryable_claim_ids'] == []
    assert all(row['repair_attempted'] for row in result['audit_coverage']['batches'])


def test_transport_failure_skips_identity_repair_and_preserves_later_batches():
    calls = []
    class ConnectionFailure(RuntimeError):
        pass
    def request(targets, repair=False, batch_id=''):
        ids = [claim['claim_id'] for claim in targets]
        calls.append((ids, repair, batch_id))
        if ids == ['a']:
            raise ConnectionFailure('transport unavailable')
        return {'audit_findings': [judgment(claim_id, True) for claim_id in ids]}
    request.retryable_execution_error = lambda exc: isinstance(exc, ConnectionFailure)
    result = audit_active_claims(report(), 'record', '', request, batch_size=1)
    assert calls == [(['a'], False, 'active_claims_001'),
                     (['b'], False, 'active_claims_002')]
    assert [row['claim_id'] for row in result['audit_findings']] == ['b']
    assert result['audit_coverage']['retryable_claim_ids'] == ['a']
    assert result['audit_coverage']['execution_failure_claim_ids'] == ['a']
    assert result['audit_coverage']['status'] == 'incomplete'
    assert result['audit_coverage']['batches'][0]['repair_attempted'] is False


def test_transport_failure_during_identity_repair_is_explicitly_recoverable():
    class ConnectionFailure(RuntimeError):
        pass
    calls = []
    def request(targets, repair=False, batch_id=''):
        calls.append(repair)
        if repair:
            raise ConnectionFailure('connection lost during re-audit')
        return {'audit_findings': [judgment('wrong_id')]}
    request.retryable_execution_error = lambda exc: isinstance(exc, ConnectionFailure)
    result = audit_active_claims(report(), 'record', '', request)
    assert calls == [False, True]
    assert result['audit_findings'] == []
    assert result['audit_coverage']['retryable_claim_ids'] == ['a', 'b']


@pytest.mark.parametrize('claim_ids', [
    [], ['a', 'a'], ['missing'], ['a', 1], 'a', {'a': True},
])
def test_recovery_requires_unique_exact_current_report_subset(claim_ids):
    def unexpected(*args, **kwargs):
        raise AssertionError('invalid recovery must fail before any model call')
    with pytest.raises(ValueError, match='Audit recovery'):
        audit_active_claims(report(), 'record', '', unexpected, claim_ids=claim_ids)


def test_recovery_audits_only_requested_claims_with_distinct_receipt_ids():
    calls = []
    def request(targets, repair=False, batch_id=''):
        calls.append(([claim['claim_id'] for claim in targets], repair, batch_id))
        return {'audit_findings': [judgment(claim['claim_id'], True) for claim in targets]}
    result = audit_active_claims(
        report(), 'record', '', request, claim_ids=['b'],
        batch_id_prefix='active_claims_recovery', batch_size=1)
    assert calls == [(['b'], False, 'active_claims_recovery_001')]
    assert [row['claim_id'] for row in result['audit_findings']] == ['b']
    assert result['audit_coverage']['status'] == 'complete'
    assert result['audit_coverage']['manifest']['active_claim_count'] == 2
    assert result['audit_coverage']['manifest']['request_scope'] == 'recovery_subset'
    assert result['audit_coverage']['manifest']['requested_claim_ids'] == ['b']
    assert [row['claim_ids'] for row in result['audit_coverage']['manifest']['batches']] == [['a'], ['b']]
    assert [row['claim_ids'] for row in result['audit_coverage']['manifest']['requested_batches']] == [['b']]


def test_batch_boundary_preserves_case21_explicit_aliases_before_structured_validation():
    raw = [judgment('a', True), judgment('b', True)]
    raw[0]['physical_traceability'] = 'verified'
    raw[0]['patient_applicability'] = 'conditionally_applicable'
    raw[1]['patient_applicability'] = 'conditional_extrapolation_disclosed'
    result = validate_batch_judgments(report()['claim_citations'], {'audit_findings': raw})
    assert result[0]['physical_traceability'] is True
    assert [r['patient_applicability'] for r in result] == ['applicable', 'extrapolated']
    assert audit_metrics(report(), {'audit_findings': result})['egr'] == 1.0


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
