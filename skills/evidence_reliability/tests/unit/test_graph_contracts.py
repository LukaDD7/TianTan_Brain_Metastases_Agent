import json
import hashlib
from unittest.mock import MagicMock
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
    assert audit['revision_resolutions']==holistic['revision_resolutions']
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
