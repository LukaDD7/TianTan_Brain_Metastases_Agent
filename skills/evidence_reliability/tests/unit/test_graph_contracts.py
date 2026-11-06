import json
import hashlib
from copy import deepcopy
from unittest.mock import MagicMock
import pytest
from core.evidence_policy import evidence_context,validate_context
from core.evidence_receipts import ReceiptStore,validate_receipt
from skills.evidence_reliability.scripts.report import actionability_warnings


def test_chair_removed_source_stays_out_but_pool_is_preserved(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from nodes.node_orchestrator_review.tests.unit.test_node_orchestrator_review import _make_minimal_state,_mock_mdt_final_report
    ctx=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'t'})
    state=_make_minimal_state();state['run_contract_context']=ctx
    response=_mock_mdt_final_report(claim_citations=[{'citation':'REF-1'}]);data=response.model_dump()
    for key in ['primary_tumor_assessment','molecular_profile','surgical_assessment','radiation_plan','systemic_therapy_recommendation','mdt_consensus']:
        data[key]='Conditional discussion [REF-1]'
    response.model_dump.return_value=data
    llm=MagicMock();llm.with_structured_output.return_value.invoke.return_value={'parsed': response, 'raw': MagicMock(), 'parsing_error': None}
    monkeypatch.setattr(graph,'get_brain_client_langchain',lambda:llm)
    result=graph.node_orchestrator_review(state);report=json.loads(result['final_report'])
    assert len(result['source_evidence_pool'])==2
    assert len(report['claim_citations'])==1 and report['claim_citations'][0]['citation']=='PMID:29145322'
    assert '[REF-' not in result['final_report']


def test_direct_claim_auditor_without_tool_receipt_has_no_metric_authority(monkeypatch):
    import core.v9_orchestrator_graph as graph
    ctx=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'audit-test'})
    class Model:
        def with_structured_output(self,schema,include_raw=False):
            class Call:
                def invoke(self,*args,**kwargs):
                    return {} if not include_raw else {'raw': MagicMock(response_metadata={}, usage_metadata={}),
                                                      'parsed': {}, 'parsing_error': None}
            return Call()
    monkeypatch.setattr(graph,'create_deep_agent',lambda **kwargs:(_ for _ in ()).throw(AssertionError('No deepagent tool audit')))
    monkeypatch.setattr(graph,'get_sa_config',lambda *args,**kwargs:{'model':Model(),'system_prompt':'audit'})
    state={'run_contract_context':ctx,'patient_input':'source','evidence_receipts':[],
           'final_report':json.dumps({'claim_citations':[{'claim_id':'c','claim':'assertion','citation':'source','tool_name':'search_evidence','verified':True}]})}
    result=graph.node_evidence_audit(state)
    assert result['evidence_receipts']==[]
    assert result['audit_result']['_python_metrics']['egr'] is None
    assert result['audit_result']['audit_execution_status']=='incomplete'


def test_bounded_claim_audit_preserves_holistic_clinical_and_safety_findings(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import current_context
    from core.audit_identity import AuditBatchOutput,HolisticAuditOutput,validate_holistic_audit_output
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    ctx=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'audit-test'})
    holistic={'clinical_findings':[{'finding_id':'clinical_gap','kind':'patient_fact','owner':'patient_data','location':'report','description':'Missing fact','repair_instruction':'Obtain fact','semantic_support':'uncertain','patient_applicability':'uncertain'}],
              'detected_violations':[{'rule_id':'SI-001','severity':'critical'}],
              'revision_resolutions':[]}
    class BatchModel:
        def with_structured_output(self,schema,include_raw=False):
            assert schema in {AuditBatchOutput,HolisticAuditOutput}
            class Batch:
                def invoke(self,payload):
                    text=payload[-1].content
                    if schema is HolisticAuditOutput:
                        assert 'CURRENT FINAL REPORT' in text
                        parsed = holistic
                    else:
                        assert 'CURRENT FINAL REPORT' in text and 'AUTHORITATIVE ACTIVE-CLAIM BATCH' in text
                        parsed = {'audit_findings':[judgment('c',True)]}
                    if not include_raw:
                        return parsed
                    from langchain_core.messages import AIMessage
                    raw = AIMessage(content='', tool_calls=[{'name':schema.__name__,'args':parsed,'id':'test'}])
                    raw.response_metadata = {'finish_reason':'tool_calls','model_name':'test','id':'test'}
                    raw.usage_metadata = {'input_tokens':1,'output_tokens':1}
                    return {'raw':raw,'parsed':parsed,'parsing_error':None}
            return Batch()
    monkeypatch.setattr(graph,'get_sa_config',lambda *args,**kwargs:{'model':BatchModel(),'system_prompt':'audit'})
    state={'run_contract_context':ctx,'patient_input':'source','evidence_receipts':[],
           'final_report':json.dumps({'claim_citations':[{'claim_id':'c','claim':'assertion','citation':'source','tool_name':'search_evidence','verified':True}]})}
    result=graph.node_evidence_audit(state)
    audit=result['audit_result']
    assert audit['clinical_findings']==validate_holistic_audit_output(holistic,[])['clinical_findings']
    assert audit['detected_violations']==holistic['detected_violations']
    assert audit['revision_resolutions'] == []
    assert [row['claim_id'] for row in audit['audit_findings']]==['c']
    assert audit['audit_coverage']['status']=='complete'
    request = next(row for row in audit['audit_request_receipts'] if row['batch_id']=='active_claims_001')
    assert request['batch_id']=='active_claims_001'
    assert request['claim_ids']==['c'] and request['repair_attempt'] is False
    assert request['output_contract']=='AuditBatchOutput'
    assert [message['role'] for message in request['messages']]==['system','human']
    human = request['messages'][1]
    assert human['content'].startswith('cutoff') or 'AUTHORITATIVE ACTIVE-CLAIM BATCH' in human['content']
    assert '"context_role": "active_claims"' in human['content']
    assert 'CONTEXT 2: CURRENT FINAL REPORT' in human['content']
    assert 'CONTEXT 3: PATIENT RECORD (facts only)' in human['content']
    assert hashlib.sha256(human['content'].encode()).hexdigest()==human['content_sha256']
    assert audit['_python_metrics']['egr']==1


def test_same_report_transport_recovery_preserves_prior_judgments_and_budget(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import current_context
    from core.audit_identity import AuditBatchOutput, HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'audit-recovery-test'})
    report_dict = {'claim_citations': [
        {'claim_id': 'a', 'claim': 'first assertion', 'citation': 'source a',
         'tool_name': 'search_evidence', 'verified': True},
        {'claim_id': 'b', 'claim': 'second assertion', 'citation': 'source b',
         'tool_name': 'search_evidence', 'verified': True},
        {'claim_id': 'c', 'claim': 'third assertion', 'citation': 'source c',
         'tool_name': 'search_evidence', 'verified': True},
    ]}
    report = json.dumps(report_dict)
    digest = hashlib.sha256(report.encode()).hexdigest()
    class TransportFailure(RuntimeError):
        pass
    phase = {'recovering': False}
    claim_batches = []
    holistic_count = 0
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    nonlocal holistic_count
                    if schema is HolisticAuditOutput:
                        holistic_count += 1
                        parsed = {'clinical_findings': [], 'detected_violations': [],
                                  'revision_resolutions': [], 'summary': 'same report'}
                    else:
                        text = payload[-1].content
                        marker = '=== CONTEXT 1: AUTHORITATIVE ACTIVE-CLAIM BATCH (this is the final report claim subset) ===\n'
                        import json as json_module
                        batch = json_module.loads(text.split(marker, 1)[1].split(
                            '\n\n=== CONTEXT 2:', 1)[0])
                        ids = [row['claim_id'] for row in batch['claims']]
                        claim_batches.append((phase['recovering'], ids))
                        if ids == ['a', 'b', 'c'] and phase['recovering'] is not True:
                            parsed = {'audit_findings': [judgment('a', True)]}
                        elif ids == ['a', 'b', 'c']:
                            raise TransportFailure('recovery transport failure')
                        elif ids == ['b'] and phase['recovering'] is not True:
                            raise TransportFailure('connection lost')
                        else:
                            parsed = {'audit_findings': [judgment(claim_id, True)
                                                            for claim_id in ids]}
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsed': parsed, 'parsing_error': None}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {
        'model': Model(), 'system_prompt': 'audit'})
    import core.audit_identity as audit_identity
    original_audit_active_claims = audit_identity.audit_active_claims
    def one_claim_batches(*args, **kwargs):
        kwargs['batch_size'] = 1
        return original_audit_active_claims(*args, **kwargs)
    monkeypatch.setattr(audit_identity, 'audit_active_claims', one_claim_batches)
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    monkeypatch.setattr(graph, '_is_retryable_llm_error',
                        lambda exc: isinstance(exc, TransportFailure))
    state = {'run_contract_context': ctx, 'patient_input': 'record', 'evidence_receipts': [],
             'final_report': report, 'revision_count': 2, 'sa_revision_count': 1}
    with evidence_context(ctx):
        first = graph.node_evidence_audit(state)
    first_audit = first['audit_result']
    assert claim_batches == [(False, ['a']), (False, ['b']), (False, ['c'])]
    assert first_audit['audit_coverage']['retryable_claim_ids'] == ['b']
    assert [row['claim_id'] for row in first_audit['audit_findings']] == ['a', 'c']
    assert first_audit['_python_metrics']['egr'] is None
    assert first['audit_recovery'] == {'status': 'pending', 'attempt': 0,
                                       'audited_report_sha256': digest, 'claim_ids': ['b']}
    assert graph.route_after_gate_1({**state, **first}) == 'node_evidence_audit'

    phase['recovering'] = True
    recovered_state = {**state, **first}
    with evidence_context(ctx):
        second = graph.node_evidence_audit(recovered_state)
    second_audit = second['audit_result']
    assert claim_batches[-1] == (True, ['b'])
    assert [row['claim_id'] for row in second_audit['audit_findings']] == ['a', 'b', 'c']
    assert second_audit['audit_findings'][0] == first_audit['audit_findings'][0]
    assert second_audit['audit_findings'][2] == first_audit['audit_findings'][1]
    assert second_audit['_python_metrics']['egr'] == 1
    assert second_audit['audit_coverage']['recovery_attempt'] == 1
    assert second['audit_recovery']['status'] == 'not_required'
    assert 'revision_count' not in second and 'sa_revision_count' not in second
    request_ids = [row['batch_id'] for row in second_audit['audit_request_receipts']]
    assert len(request_ids) == len(set(request_ids))
    assert 'active_claims_recovery_001' in request_ids
    assert holistic_count == 1

    phase['recovering'] = 'repeat_failure'
    with evidence_context(ctx):
        failed = graph.node_evidence_audit(recovered_state)
    assert failed['audit_recovery']['status'] == 'exhausted'
    assert failed['audit_result']['_python_metrics']['egr'] is None
    assert graph.route_after_gate_1({**recovered_state, **failed}) == 'node_orchestrator_failure_arbitration'


def test_stale_or_malformed_recovery_cannot_trigger_an_all_claim_reaudit(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import AuditBatchOutput, HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'invalid-audit-recovery-test'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                               'citation': 'source', 'verified': True}]})
    active_calls = []
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    if schema is AuditBatchOutput:
                        active_calls.append(payload[-1].content)
                        parsed = {'audit_findings': [judgment('a', True)]}
                    else:
                        parsed = {'clinical_findings': [], 'detected_violations': [],
                                  'revision_resolutions': []}
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsed': parsed, 'parsing_error': None}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    for recovery in (
        {'status': 'pending', 'attempt': 0, 'audited_report_sha256': 'old', 'claim_ids': ['a']},
        {'status': 'pending', 'attempt': 0, 'audited_report_sha256': hashlib.sha256(report.encode()).hexdigest(),
         'claim_ids': ['forged']},
        {'status': 'pending', 'attempt': True, 'claim_ids': ['a']},
        'not-a-receipt',
    ):
        prior = {'audit_execution_status': 'incomplete',
                 'audited_report_sha256': hashlib.sha256(report.encode()).hexdigest(),
                 'audit_execution_error': {'kind': 'retryable_transport', 'claim_ids': ['a']},
                 'audit_findings': [], 'audit_request_receipts': [],
                 'audit_coverage': {'status': 'incomplete', 'retryable_claim_ids': ['a'],
                                    'batches': []}}
        with evidence_context(ctx):
            result = graph.node_evidence_audit({
                'run_contract_context': ctx, 'patient_input': 'record', 'final_report': report,
                'audit_recovery': recovery, 'audit_result': prior})
        assert result['audit_recovery']['status'] == 'not_required'
        assert result['audit_result']['audit_execution_status'] == 'incomplete'
    assert active_calls == []


def test_claim_remediation_preserves_reasons_but_not_transport_voids():
    from core.v9_orchestrator_graph import _audit_claim_remediation
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    finding = {**judgment('a'), 'claim': 'claim text', 'citation': 'source',
               'audit_comments': 'The citation does not support the exact wording.'}
    rows = _audit_claim_remediation({'audit_execution_status': 'complete',
                                     'audit_findings': [finding]})
    assert len(rows) == 1
    assert rows[0]['claim_id'] == 'a'
    assert rows[0]['audit_comments'] == finding['audit_comments']
    assert _audit_claim_remediation({'audit_execution_status': 'incomplete',
                                     'audit_findings': [finding]}) == []


def test_claim_remediation_is_actionable_and_bounded():
    from core.v9_orchestrator_graph import _audit_claim_remediation
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    unsupported = {**judgment('a'), 'claim': 'x' * 3000, 'citation': 'y' * 3000,
                   'audit_comments': 'z' * 3000}
    supported = judgment('supported', True)
    supported.update(claim='Supported observation', citation='source',
                     audit_comments='No change needed.', ebm_level_correctness=True)
    rows = _audit_claim_remediation(
        {'audit_execution_status': 'complete',
         'audit_findings': [supported, *[{**unsupported, 'claim_id': f'c{i}'} for i in range(3)]]},
        max_findings=3, max_chars=50)
    assert [row['claim_id'] for row in rows] == ['c0', 'c1', 'c2']
    assert all(len(row[key]) <= 50 for row in rows
               for key in ('claim', 'citation', 'audit_comments'))
    assert all(row['claim'].endswith('[truncated; full observation in audit_result]')
               for row in rows)
    with pytest.raises(ValueError, match='no observations were silently omitted'):
        _audit_claim_remediation({'audit_execution_status': 'complete',
                                  'audit_findings': [unsupported, unsupported]},
                                 max_findings=1, max_chars=50)
    assert _audit_claim_remediation({'audit_execution_status': 'incomplete',
                                     'audit_findings': [unsupported]}) == []


@pytest.mark.parametrize('defect', [
    {'ebm_level_correctness': False},
    {'physical_traceability': False},
    {'physical_replay_status': 'failed'},
])
def test_claim_remediation_preserves_independent_evidence_defects(defect):
    from core.v9_orchestrator_graph import _audit_claim_remediation
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    finding = judgment('a', True)
    finding.update(defect, audit_comments='Correct this independent evidence defect.')
    rows = _audit_claim_remediation({'audit_execution_status': 'complete',
                                     'audit_findings': [finding]})
    assert len(rows) == 1
    assert rows[0]['audit_comments'] == finding['audit_comments']
    for key in ('support_consistency', 'physical_traceability', 'ebm_level_correctness'):
        assert rows[0][key] == finding[key]
    assert rows[0]['physical_replay_status'] == finding['physical_replay_status']


def test_empty_claim_audit_is_bounded_and_never_passes(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import AuditBatchOutput, HolisticAuditOutput
    from core.run_artifacts import terminal_execution_reasons
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'empty-claim-audit'})
    calls = []
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    calls.append(schema)
                    assert schema is HolisticAuditOutput
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None, 'parsed': {
                        'clinical_findings': [], 'detected_violations': [],
                        'revision_resolutions': [], 'summary': 'No active claims.'}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    state = {'run_contract_context': ctx, 'patient_input': 'record',
             'final_report': json.dumps({'claim_citations': []}),
             'report_execution_receipt': {'status': 'complete'}, 'gate_1_passed': False}
    result = graph.node_evidence_audit(state)
    assert calls == [HolisticAuditOutput]
    assert result['audit_result']['audit_execution_status'] == 'incomplete'
    assert result['audit_result']['audit_execution_error']['kind'] == 'no_active_claims'
    assert result['egr_score'] is None
    assert result['audit_recovery'] == {'status': 'not_required', 'attempt': 0}
    assert graph.route_after_gate_1({**state, **result}) == 'node_orchestrator_failure_arbitration'
    assert 'current_report_audit_incomplete' in terminal_execution_reasons({**state, **result})


@pytest.mark.parametrize('error,recovery_attempt,retryable_ids', [
    ('bad', 0, ['a']), (['bad'], 0, ['a']), ('bad', 'bad', ['a']),
    ({'kind': 'retryable_transport'}, True, ['a']),
    ({'kind': 'retryable_transport'}, 0, 'a'),
    ({'kind': 'retryable_transport'}, 0, ['a', 'a']),
])
def test_malformed_audit_state_cannot_crash_recovery_or_gate_routing(
        error, recovery_attempt, retryable_ids):
    from core.v9_orchestrator_graph import _audit_recovery_request, _next_audit_recovery, route_after_gate_1
    report = json.dumps({'claim_citations': [{'claim_id': 'a'}]})
    prior = {'audited_report_sha256': hashlib.sha256(report.encode()).hexdigest(),
             'audit_execution_status': 'incomplete', 'audit_execution_error': error,
             'audit_coverage': {'recovery_attempt': recovery_attempt,
                                'retryable_claim_ids': retryable_ids}}
    state = {'final_report': report, 'audit_result': prior,
             'run_contract_context': {'evidence_handoff_version': '1.0.0'},
             'audit_recovery': {'status': 'pending', 'attempt': 0,
                                'audited_report_sha256': prior['audited_report_sha256'],
                                'claim_ids': ['a']}}
    assert _audit_recovery_request(state, prior['audited_report_sha256']) is None
    assert _next_audit_recovery(prior)['status'] in {'pending', 'not_required', 'exhausted'}
    if _next_audit_recovery(prior)['status'] == 'pending':
        assert error == {'kind': 'retryable_transport'}
    assert route_after_gate_1(state) == 'node_orchestrator_failure_arbitration'


def test_recovery_preserves_holistic_error_and_submitted_resolution_receipts(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'mixed-holistic-claim-failure'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                               'citation': 'source', 'verified': True}]})
    digest = hashlib.sha256(report.encode()).hexdigest()
    resolution = {'owner': 'source-sa', 'finding_id': 'f1', 'status': 'unresolved',
                  'rationale': 'Already reviewed exact submission.'}
    submitted = {'status': 'complete', 'reviewed_submission_identities': [{'owner': 'source-sa'}]}
    prior = {'audited_report_sha256': digest, 'audit_execution_status': 'incomplete',
             'holistic_audit_error': 'synthetic holistic execution error',
             'audit_execution_error': {'kind': 'retryable_transport', 'claim_ids': ['a']},
             'clinical_findings': [], 'detected_violations': [],
             'audit_findings': [], 'revision_resolutions': [resolution],
             'submitted_revision_review': submitted,
             'submitted_revision_request_receipts': [{'batch_id': 'submitted_revision_001'}],
             'audit_coverage': {'status': 'incomplete', 'retryable_claim_ids': ['a'],
                                'batches': []}, 'audit_request_receipts': []}
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    assert schema is not HolisticAuditOutput, 'Do not repeat failed holistic audit'
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None,
                            'parsed': {'audit_findings': [judgment('a', True)]}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    state = {'run_contract_context': ctx, 'patient_input': 'record', 'final_report': report,
             'audit_result': prior, 'audit_recovery': {'status': 'pending', 'attempt': 0,
                                                        'audited_report_sha256': digest,
                                                        'claim_ids': ['a']}}
    result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert audit['holistic_audit_error'] == prior['holistic_audit_error']
    assert audit['audit_execution_error']['kind'] == 'audit_contract'
    assert audit['revision_resolutions'] == []
    assert audit['submitted_revision_review'] == submitted
    assert audit['submitted_revision_request_receipts'] == prior['submitted_revision_request_receipts']


def test_recovery_rejects_invalid_historical_judgment_identities():
    from core.v9_orchestrator_graph import _merge_audit_recovery
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    report = {'claim_citations': [
        {'claim_id': 'a', 'claim': 'Current assertion', 'citation': 'Registered source'},
        {'claim_id': 'b', 'claim': 'Current assertion', 'citation': 'Registered source'},
    ]}
    recovery = {
        'audit_findings': [judgment('b', True)],
        'audit_coverage': {'status': 'complete', 'completed_claim_ids': ['b'],
                           'batches': []},
        'audit_request_receipts': [{'batch_id': 'active_claims_recovery_001'}],
    }
    for previous_findings in (
        [judgment('a', True), judgment('a', True)],
        [{'claim_id': 'a'}],
        [{**judgment('a', True), 'claim': 'foreign report', 'citation': 'foreign source'}],
        [judgment('missing', True)],
        None,
        'malformed',
    ):
        before_recovery = deepcopy(recovery)
        merged = _merge_audit_recovery(
            {'audit_findings': previous_findings,
             'audit_request_receipts': [{'batch_id': 'active_claims_001'}]},
            recovery, report, 'report-sha')
        assert merged['audit_execution_status'] == 'incomplete'
        assert merged['audit_execution_error']['kind'] == 'audit_contract'
        assert merged['audit_coverage']['status'] == 'incomplete'
        assert [row['batch_id'] for row in merged['audit_request_receipts']] == [
            'active_claims_001', 'active_claims_recovery_001']
        assert recovery == before_recovery
    merged = _merge_audit_recovery(
        {'audit_findings': [judgment('a', True)]}, recovery, report, 'report-sha')
    assert merged.get('audit_execution_status') != 'incomplete', merged.get('audit_execution_error')
    assert merged['audit_coverage']['status'] == 'complete'


def test_holistic_schema_failure_with_transport_like_enum_text_is_not_transport(monkeypatch):
    """Model-generated enum text like 'timeout' must never relabel a contract failure."""
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'holistic-schema-transport-lookalike'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                              'citation': 'source', 'verified': True}]})
    parsed = []
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    if schema is HolisticAuditOutput:
                        # Invalid model-generated enum value containing a
                        # transport-looking marker inside Pydantic's message.
                        raw = AIMessage(content='')
                        raw.response_metadata = {}
                        raw.usage_metadata = {}
                        error = Exception(
                            "ValidationError: Input should be 'direct' or 'partial' "
                            "input_value='timeout'")
                        return {'raw': raw, 'parsing_error': error, 'parsed': None}
                    parsed.append(judgment('a', True))
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None,
                            'parsed': {'audit_findings': [judgment('a', True)]}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    state = {'run_contract_context': ctx, 'patient_input': 'record',
             'final_report': report}
    with evidence_context(ctx):
        result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert audit['audit_execution_error']['kind'] == 'audit_contract'
    assert audit['audit_execution_error'].get('component') != 'holistic_audit' or (
        audit['audit_execution_error'].get('kind') != 'retryable_transport')
    assert result['audit_recovery']['status'] == 'not_required'


def test_holistic_transport_failure_is_a_transport_error_not_a_contract_failure(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import AuditBatchOutput, HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'holistic-transport-failure'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                              'citation': 'source', 'verified': True}]})
    import httpx
    from openai import APIConnectionError
    transport = APIConnectionError(
        request=httpx.Request('POST', 'https://unit.invalid/'))
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    if schema is HolisticAuditOutput:
                        # The exact exception family the openai SDK request
                        # loop raises for a real transport failure; its MRO
                        # does not include any builtin transport type.
                        raise transport
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None,
                            'parsed': {'audit_findings': [judgment('a', True)]}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    state = {'run_contract_context': ctx, 'patient_input': 'record',
             'final_report': report}
    with evidence_context(ctx):
        result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert audit['audit_execution_error']['kind'] == 'retryable_transport'
    assert audit['audit_execution_error']['component'] == 'holistic_audit'
    assert audit['audit_execution_error']['claim_ids'] == []
    # The claim-ID recovery channel must not silently re-run only claims for a
    # failed holistic component; the failure stays explicit, not auto-routed.
    assert result['audit_recovery']['status'] == 'not_required'
    assert 'holistic_transport_failure_outside_claim_recovery' == (
        result['audit_recovery'].get('reason'))
    assert graph.route_after_gate_1({**state, **result}) == 'node_orchestrator_failure_arbitration'


def test_claim_batch_parsing_failure_with_transport_like_enum_text_is_not_transport(monkeypatch):
    """A model-generated invalid enum literal 'timeout' in a claim-batch parsing
    error must be classified as contract failure, never retryable transport."""
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import AuditBatchOutput, HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'claim-batch-schema-transport-lookalike'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                              'citation': 'source', 'verified': True}]})
    calls = []
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    calls.append(schema)
                    if schema is AuditBatchOutput:
                        raw = AIMessage(content='')
                        raw.response_metadata = {}
                        raw.usage_metadata = {}
                        error = Exception(
                            "ValidationError: Input should be 'direct' or 'partial' "
                            "input_value='timeout'")
                        return {'raw': raw, 'parsing_error': error, 'parsed': None}
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None,
                            'parsed': {'clinical_findings': [], 'detected_violations': [],
                                       'revision_resolutions': [], 'summary': ''}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    state = {'run_contract_context': ctx, 'patient_input': 'record',
             'final_report': report}
    with evidence_context(ctx):
        result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    # A request-level contract failure gets exactly one bounded identity
    # repair (the same parity the validate-failure path has); the repair here
    # returns the same malformed shape, so the batch ends non-retryable and
    # the recovery channel never opens for schema text.
    assert calls.count(AuditBatchOutput) == 2
    failed_batches = [batch for batch in audit['audit_coverage']['batches']
                      if batch.get('error')]
    assert len(failed_batches) == 1
    assert failed_batches[0].get('repair_attempted') is True
    assert failed_batches[0].get('retryable') is False
    retryable_batches = [batch for batch in audit['audit_coverage']['batches']
                         if batch.get('retryable')]
    assert retryable_batches == []
    assert audit['audit_coverage']['retryable_claim_ids'] == []
    assert result['audit_recovery']['status'] == 'not_required'
    assert audit['audit_execution_error'].get('kind') != 'retryable_transport'


def test_claim_batch_request_contract_failure_recovers_via_identity_repair(monkeypatch):
    """A request-level contract failure gets the same bounded identity repair
    the validate-failure path has; a successful repair completes the batch and
    its receipt stays in audit_coverage."""
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import AuditBatchOutput, HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'claim-batch-request-contract-repair'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                              'citation': 'source', 'verified': True}]})
    calls = []
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    calls.append(schema)
                    if schema is AuditBatchOutput:
                        if len([c for c in calls if c is AuditBatchOutput]) == 1:
                            # First call: malformed structured response with
                            # transport-looking text in the parsing error.
                            raw = AIMessage(content='')
                            raw.response_metadata = {}
                            raw.usage_metadata = {}
                            return {'raw': raw, 'parsing_error': Exception(
                                "ValidationError: Input should be 'direct' or "
                                "'partial' input_value='timeout'"), 'parsed': None}
                        raw = AIMessage(content='')
                        raw.response_metadata = {}
                        raw.usage_metadata = {}
                        return {'raw': raw, 'parsing_error': None,
                                'parsed': {'audit_findings': [judgment('a', True)]}}
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None,
                            'parsed': {'clinical_findings': [], 'detected_violations': [],
                                       'revision_resolutions': [], 'summary': ''}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    state = {'run_contract_context': ctx, 'patient_input': 'record',
             'final_report': report}
    with evidence_context(ctx):
        result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert calls.count(AuditBatchOutput) == 2
    batches = audit['audit_coverage']['batches']
    assert len(batches) == 1
    assert batches[0]['status'] == 'complete'
    assert batches[0].get('repair_attempted') is True
    assert 'recovered_from_initial_error' in batches[0]
    assert [row['claim_id'] for row in audit['audit_findings']] == ['a']
    assert audit['audit_execution_status'] != 'incomplete' or (
        audit.get('audit_execution_error', {}).get('kind') != 'retryable_transport')
    assert result['audit_recovery']['status'] == 'not_required'


def test_claim_batch_real_provider_transport_failure_is_retryable(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import AuditBatchOutput, HolisticAuditOutput
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'claim-batch-real-transport'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                              'citation': 'source', 'verified': True}]})
    import httpx
    from openai import APIConnectionError
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    if schema is AuditBatchOutput:
                        raise APIConnectionError(
                            request=httpx.Request('POST', 'https://unit.invalid/'))
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None,
                            'parsed': {'clinical_findings': [], 'detected_violations': [],
                                       'revision_resolutions': [], 'summary': ''}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    state = {'run_contract_context': ctx, 'patient_input': 'record',
             'final_report': report}
    with evidence_context(ctx):
        result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert audit['audit_execution_error']['kind'] == 'retryable_transport'
    assert audit['audit_execution_error']['claim_ids'] == ['a']
    assert result['audit_recovery']['status'] == 'pending'
    assert result['audit_recovery']['claim_ids'] == ['a']


def test_invalid_recovery_receipt_keeps_not_invoked_holistic_receipt(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_identity import HolisticAuditOutput
    from langchain_core.messages import AIMessage
    ctx = validate_context({'pharmacy_review_v1': True, 'evidence_handoff_version': '1.0.0',
                            'receipt_run_id': 'invalid-recovery-receipt'})
    report = json.dumps({'claim_citations': [{'claim_id': 'a', 'claim': 'assertion',
                                              'citation': 'source', 'verified': True}]})
    digest = hashlib.sha256(report.encode()).hexdigest()
    model_calls = []
    class Model:
        def with_structured_output(self, schema, include_raw=False):
            class Call:
                def invoke(self, payload):
                    model_calls.append(schema)
                    raw = AIMessage(content='')
                    raw.response_metadata = {}
                    raw.usage_metadata = {}
                    return {'raw': raw, 'parsing_error': None,
                            'parsed': {'clinical_findings': [], 'detected_violations': [],
                                       'revision_resolutions': [], 'summary': ''}}
            return Call()
    monkeypatch.setattr(graph, 'get_sa_config', lambda *args, **kwargs: {'model': Model()})
    monkeypatch.setattr(graph, '_invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    prior = {'audited_report_sha256': digest, 'audit_execution_status': 'incomplete',
             'audit_execution_error': {'kind': 'retryable_transport', 'claim_ids': ['a']},
             'audit_findings': [], 'audit_request_receipts': [{'batch_id': 'active_claims_001'}],
             'audit_coverage': {'status': 'incomplete', 'completed_claim_ids': [],
                                'retryable_claim_ids': ['a'], 'batches': []}}
    state = {'run_contract_context': ctx, 'patient_input': 'record', 'final_report': report,
             'audit_result': prior,
             'audit_recovery': {'status': 'pending', 'attempt': 0,
                                'audited_report_sha256': 'stale', 'claim_ids': ['a']}}
    with evidence_context(ctx):
        result = graph.node_evidence_audit(state)
    assert model_calls == []
    receipts = result['audit_result']['audit_request_receipts']
    assert any(row.get('batch_id') == (
        'holistic_final_report_not_invoked_for_invalid_claim_recovery')
        and row.get('status') == 'not_invoked_for_invalid_claim_recovery'
        for row in receipts), receipts
    assert any(row.get('batch_id') == 'active_claims_001' for row in receipts)
    assert result['audit_result']['audit_execution_status'] == 'incomplete'


def test_merged_manifest_describes_union_of_initial_and_recovery_passes():
    from core.v9_orchestrator_graph import _merge_audit_recovery
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    report = {'claim_citations': [
        {'claim_id': cid, 'claim': 'Current assertion', 'citation': 'Registered source'}
        for cid in ('a', 'b')]}
    previous = {
        'audit_findings': [judgment('b', True)],
        'audit_coverage': {'status': 'incomplete', 'completed_claim_ids': ['b'],
                           'retryable_claim_ids': ['a'], 'recovery_attempt': 0,
                           'manifest': {'request_scope': 'all_active_claims',
                                        'requested_claim_ids': ['a', 'b']},
                           'batches': [{'batch_id': 'active_claims_001'}]},
        'audit_request_receipts': [{'batch_id': 'active_claims_001'}],
    }
    recovery = {
        'audit_findings': [judgment('a', True)],
        'audit_coverage': {'status': 'complete', 'completed_claim_ids': ['a'],
                           'manifest': {'request_scope': 'recovery_subset',
                                        'requested_claim_ids': ['a']},
                           'batches': [{'batch_id': 'active_claims_recovery_001'}]},
        'audit_request_receipts': [{'batch_id': 'active_claims_recovery_001'}],
    }
    merged = _merge_audit_recovery(previous, recovery, report, 'sha')
    assert merged['audit_coverage']['status'] == 'complete'
    manifest = merged['audit_coverage']['manifest']
    assert manifest['request_scope'] == 'recovered_active_claims'
    assert manifest['requested_claim_ids'] == ['a', 'b']
    passes = manifest['passes']
    assert [row['pass'] for row in passes] == ['initial', 'recovery']
    assert passes[0]['manifest']['request_scope'] == 'all_active_claims'
    assert passes[1]['manifest']['request_scope'] == 'recovery_subset'
    batch_ids = [row['batch_id'] for row in merged['audit_coverage']['batches']]
    assert batch_ids == ['active_claims_001', 'active_claims_recovery_001']


def test_total_initial_transport_failure_recovers_from_empty_findings():
    from core.v9_orchestrator_graph import _merge_audit_recovery
    from skills.evidence_reliability.tests.unit.test_audit_identity import judgment
    report = {'claim_citations': [
        {'claim_id': cid, 'claim': 'Current assertion', 'citation': 'Registered source'}
        for cid in ('a', 'b')]}
    previous = {
        'audit_findings': [],
        'audit_coverage': {'status': 'incomplete', 'completed_claim_ids': [],
                           'retryable_claim_ids': ['a', 'b']},
        'audit_request_receipts': [{'batch_id': 'active_claims_001'}],
    }
    recovery = {
        'audit_findings': [judgment('a', True), judgment('b', True)],
        'audit_coverage': {'status': 'complete', 'completed_claim_ids': ['a', 'b']},
        'audit_request_receipts': [{'batch_id': 'active_claims_recovery_001'}],
    }
    merged = _merge_audit_recovery(previous, recovery, report, 'sha')
    assert merged.get('audit_execution_error') is None
    assert merged['audit_coverage']['status'] == 'complete'
    assert [row['claim_id'] for row in merged['audit_findings']] == ['a', 'b']
    assert [row['batch_id'] for row in merged['audit_request_receipts']] == [
        'active_claims_001', 'active_claims_recovery_001']


def test_nested_malformed_recovery_receipt_cannot_crash_routing():
    from core.v9_orchestrator_graph import _audit_recovery_request, route_after_gate_1
    report = json.dumps({'claim_citations': [{'claim_id': 'a'}]})
    digest = hashlib.sha256(report.encode()).hexdigest()
    for receipt in (None, 'bad', [], {}):
        state = {'final_report': report,
                 'run_contract_context': {'evidence_handoff_version': '1.0.0'},
                 'audit_recovery': {'status': 'pending', 'attempt': 0,
                                    'audited_report_sha256': digest, 'claim_ids': ['a']},
                 'audit_result': {
                     'audited_report_sha256': digest, 'audit_execution_status': 'incomplete',
                     'audit_execution_error': {'kind': 'retryable_transport'},
                     'audit_receipt': receipt, 'audit_request_receipts': 'bad',
                     'audit_coverage': {'retryable_claim_ids': ['a']}}}
        assert _audit_recovery_request(state, digest) is None
        assert route_after_gate_1(state) == 'node_orchestrator_failure_arbitration'


def test_arbitration_connection_failure_stops_instead_of_clinical_fail_open(monkeypatch):
    from core.v9_orchestrator_graph import node_orchestrator_failure_arbitration, route_after_failure_arbitration
    from langgraph.graph import END
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.side_effect = RuntimeError('connection lost')
    monkeypatch.setattr('core.v9_orchestrator_graph.get_brain_client_langchain', lambda: llm)
    monkeypatch.setattr('core.v9_orchestrator_graph._invoke_llm_with_retry',
                        lambda invoke, payload, **kwargs: invoke(payload))
    result = node_orchestrator_failure_arbitration({
        'final_report': json.dumps({'claim_citations': []}),
        'report_execution_receipt': {'status': 'complete'}, 'gate_1_passed': False})
    assert result['failure_arbitration_decision']['action'] == 'stop'
    assert result['failure_arbitration_warning'] == ''
    assert 'unavailable' in result['failure_arbitration_decision']['rationale']
    assert route_after_failure_arbitration({
        'final_report': json.dumps({'claim_citations': []}),
        'report_execution_receipt': {'status': 'complete'},
        **result}) == END


def test_new_report_invalidates_prior_transport_recovery(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from nodes.node_orchestrator_review.tests.unit.test_node_orchestrator_review import _make_minimal_state, _mock_mdt_final_report
    state = _make_minimal_state()
    state['audit_recovery'] = {'status': 'pending', 'attempt': 0,
                               'audited_report_sha256': 'old', 'claim_ids': ['old']}
    llm = MagicMock()
    llm.with_structured_output.return_value.invoke.return_value = {
        'parsed': _mock_mdt_final_report(), 'raw': MagicMock(), 'parsing_error': None}
    monkeypatch.setattr(graph, 'get_brain_client_langchain', lambda: llm)
    result = graph.node_orchestrator_review(state)
    assert result['audit_recovery'] == {'status': 'not_required', 'attempt': 0}


def test_gate1_transport_recovery_graph_edge_is_registered():
    import core.v9_orchestrator_graph as graph
    app = graph.build_v9_mdt_graph()
    edges = app.get_graph().edges
    assert any(edge.source == 'node_gate_1' and edge.target == 'node_evidence_audit'
               and edge.conditional for edge in edges)


def test_missing_kps_does_not_overwrite_all_clinical_modules():
    import core.v9_orchestrator_graph as graph
    ctx=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0'})
    report={'patient_summary':{'primary_diagnosis':'肺腺癌','kps_score':None},'missing_data_that_changes_decision':['补齐病理分子结果'],
            'mdt_consensus':'conditional discussion','systemic_therapy_recommendation':'source strategy'}
    with evidence_context(ctx):
        warnings=graph._report_actionability_warnings(report)
        graph._downgrade_actionable_language_for_missing_data(report,warnings)
    assert not any('原发肿瘤类型未明' in x for x in warnings)
    assert report['systemic_therapy_recommendation']=='source strategy'


def test_local_label_jurisdiction_alias_sections_and_hash(tmp_path):
    from skills.molecular_evidence_tools.scripts.api_tools import drug_label_lookup_skill
    body={'source_version':'20261018','route':'静脉','jurisdiction':'CN','safety_sections':{'dosage_administration':'Original test section','warnings_precautions':'Original test warnings'}}
    raw=json.dumps(body).encode();(tmp_path/'label.json').write_bytes(raw)
    manifest={'label_snapshots':[{'canonical_name':'pemetrexed','path':'label.json','sha256':hashlib.sha256(raw).hexdigest()}]}
    (tmp_path/'manifest.json').write_text(json.dumps(manifest))
    ctx={'evidence_policy':'offline_fixed','evidence_handoff_version':'1.0.0','manifest_paths':[str(tmp_path/'manifest.json')],'knowledge_cutoff':'2026-10-19'}
    with evidence_context(ctx):
        result=json.loads(drug_label_lookup_skill('培美曲塞二钠','iv',['dosage_and_administration','warnings_and_precautions'],'CN'))
        assert result['retrieval_status']=='content_available' and result['identity']['jurisdiction']=='CN'
        assert result['safety_sections']==body['safety_sections']
        error=json.loads(drug_label_lookup_skill('pemetrexed','iv',['wrong_section']))
        assert error['invalid_sections']==['wrong_section'] and error['allowed_sections']
    (tmp_path/'label.json').write_text('tampered')
    with evidence_context(ctx):assert json.loads(drug_label_lookup_skill('pemetrexed'))['reason']=='source_hash_mismatch'


def test_interaction_failure_is_unknown_not_a_negative(monkeypatch):
    import skills.drug_interaction_skill as mod
    monkeypatch.setattr(mod,'check_drug_interaction',lambda *args:'❌ unavailable')
    result=json.loads(mod.drug_interaction_skill('a','b'))
    assert result['status']=='error' and result['interaction_found'] is None and result['interaction_status']=='unknown'


def test_fulfilled_label_obligation_requires_each_requested_section_read():
    from core.evidence_receipts import fetch_evidence_receipt
    from skills.evidence_reliability.scripts.handoff import receipt_handle
    from skills_sa.oncology_pharmacy_sa.tests.fixtures import records
    from skills_sa.oncology_pharmacy_sa.scripts.review_contract import validate_review
    rows=records();ctx=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'test'})
    store=ReceiptStore(ctx,'test/oncology-pharmacy-specialist');ctx['_receipt_store']=store
    parent=store.record('pharmacy_label_lookup',{'drug_name':'carboplatin','required_sections':'dosage_administration,warnings_precautions'},json.dumps({
        'status':'success','retrieval_status':'content_available','identity':{'canonical_name':'carboplatin','active_ingredients':['CARBOPLATIN'],'route':'intravenous'},
        'safety_sections':{'dosage_administration':'Original dosing text','warnings_precautions':'Original warnings'}}))
    review=rows[-1]['output']['pharmacy_assessment']
    with evidence_context(ctx):
        dosing=json.loads(fetch_evidence_receipt(receipt_handle(parent)+':section:dosage_administration'))
        task={'obligation_id':'e','option_ids':['o1'],'drug_or_regimen':'卡铂静脉输注','purpose':'safety','status':'fulfilled',
              'required_sections':['dosage_administration','warnings_precautions'],'receipt_ids':[dosing['evidence_handle']],'explanation':'read source'}
        review['evidence_obligations']=[task]
        result=validate_review('',rows,store.rows(),ctx)
        assert any('必需标签章节' in f['description'] for f in result['findings'])
        warning=json.loads(fetch_evidence_receipt(receipt_handle(parent)+':section:warnings_precautions'))
        task['receipt_ids'].append(warning['evidence_handle'])
        result=validate_review('',rows,store.rows(),ctx)
        assert not any('必需标签章节' in f['description'] for f in result['findings'])
