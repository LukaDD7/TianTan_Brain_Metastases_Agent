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
    llm=MagicMock();llm.with_structured_output.return_value.invoke.return_value=response
    monkeypatch.setattr(graph,'get_brain_client_langchain',lambda:llm)
    result=graph.node_orchestrator_review(state);report=json.loads(result['final_report'])
    assert len(result['source_evidence_pool'])==2
    assert len(report['claim_citations'])==1 and report['claim_citations'][0]['citation']=='PMID:29145322'
    assert '[REF-' not in result['final_report']


def test_independent_auditor_appends_valid_own_scope_receipts(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.evidence_policy import current_context
    ctx=validate_context({'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'audit-test'})
    class Agent:
        def stream(self,*args,**kwargs):
            current_context()['_receipt_store'].record('search_evidence',{},'{"hits":[{"text":"audit evidence"}]}')
            yield {'structured_response':{'audit_findings':[{'claim_id':'c','physical_traceability':True,'support_consistency':True,'semantic_support_status':'direct','patient_applicability':'applicable'}],'pass_threshold':True,'detected_violations':[]}}
    monkeypatch.setattr(graph,'create_deep_agent',lambda **kwargs:Agent())
    monkeypatch.setattr(graph,'get_sa_config',lambda *args,**kwargs:{})
    state={'run_contract_context':ctx,'patient_input':'source','evidence_receipts':[],
           'final_report':json.dumps({'claim_citations':[{'claim_id':'c','claim':'assertion','citation':'source','tool_name':'search_evidence','verified':True}]})}
    result=graph.node_evidence_audit(state)
    assert len(result['evidence_receipts'])==1
    assert result['evidence_receipts'][0]['scope_id']=='audit-test/evidence-auditor'
    assert validate_receipt(result['evidence_receipts'][0],ctx)
    assert result['audit_result']['_python_metrics']['egr']==1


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
