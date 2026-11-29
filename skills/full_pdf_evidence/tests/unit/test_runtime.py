import json
from pathlib import Path
import pytest
from core.evidence_policy import evidence_context,validate_context,bind_evidence_tool
from core.evidence_receipts import ReceiptStore
from skills.full_pdf_evidence.scripts.common import rrf,contained,terms
from skills.full_pdf_evidence.scripts.runtime import load_snapshot,page_record,render_page,search_snapshot
from skills.clinical_evidence_retrieval import list_evidence_corpora,fetch_evidence_passage
from skills.clinical_evidence_retrieval.scripts.full_pdf_tools import read_evidence_page,view_evidence_page

def context(snapshot):
    return validate_context({'manifest_paths':[str(snapshot)],'evidence_profile':{'profile':'doctor-full-v1'},'knowledge_cutoff':'2026-10-19'})

def test_bilingual_lexical_and_source(snapshot):
    for q in ['卡铂','carboplatin']:
        r=search_snapshot(str(snapshot),q,semantic=False)
        assert r['hits'][0]['pdf_page']==1
        assert r['retrieval_mode']=='lexical'
    assert page_record(str(snapshot),'doctor_full_unit',2)['previous_page']==1

def test_semantic_failure_is_reported(snapshot):
    r=search_snapshot(str(snapshot),'carboplatin')
    assert r['semantic_status']=='unavailable' and r['hits']

def test_tampered_snapshot_rejected_after_cached_read(snapshot):
    load_snapshot(str(snapshot));(snapshot.parent/'vectors.npy').write_bytes(b'changed')
    with pytest.raises(ValueError,match='hash_mismatch'):load_snapshot(str(snapshot))

def test_invalid_path_and_page(snapshot):
    with pytest.raises(ValueError,match='escape'):contained(snapshot.parent,'../secret')
    with pytest.raises(ValueError,match='out_of_range'):page_record(str(snapshot),'doctor_full_unit',0)
    with pytest.raises(ValueError,match='unknown'):page_record(str(snapshot),'not_registered',1)

def test_unknown_date_remains_visible_but_not_eligible(snapshot):
    with evidence_context(context(snapshot)):
        r=json.loads(list_evidence_corpora());assert len(r['hits'])==1
        assert r['hits'][0]['provenance']['eligible_as_of_cutoff'] is False
        assert 'date_unknown_at_cutoff' in r['hits'][0]['provenance']['quality_flags']
        p=json.loads(fetch_evidence_passage('doctor_full_unit',1,6));assert p['hits'][0]['provenance']['pdf_pages']==[1,2]

def test_real_image_tool_preserves_multimodal_content_and_small_receipt(snapshot):
    from langchain_core.tools import StructuredTool
    ctx={**context(snapshot),'receipt_run_id':'unit','pharmacy_review_v1':True}
    ctx['_receipt_store']=ReceiptStore(ctx,'unit/test')
    tool=StructuredTool.from_function(func=bind_evidence_tool(view_evidence_page,ctx),response_format='content_and_artifact')
    message=tool.invoke({'type':'tool_call','id':'call-page','name':'view_evidence_page','args':{'corpus_id':'doctor_full_unit','pdf_page':1}})
    assert message.content[1]['type']=='image_url'
    assert message.content[1]['image_url']['url'].startswith('data:image/png;base64,')
    assert message.artifact['evidence_receipt_id']
    assert 'base64' not in ctx['_receipt_store'].new_rows()[0]['result_json']

def test_page_adapter_error_and_metadata(snapshot):
    with evidence_context(context(snapshot)):
        assert json.loads(read_evidence_page('doctor_full_unit',3))['stop']['reason']=='page_unavailable'
        r=json.loads(read_evidence_page('doctor_full_unit',1));assert r['hits'][0]['provenance']['pdf_pages']==[1]

def test_rrf_and_token_coverage():
    assert rrf(['a','b'],['b','c'],2)[0][0]=='b'
    assert '肾功' in terms('肾功能') and 'egfr' in terms('EGFR')

def test_future_document_is_visible_with_explicit_cutoff_flag(snapshot):
    value=json.loads(snapshot.read_text());value['corpora'][0]['published_at']='2027-01-01';snapshot.write_text(json.dumps(value))
    with evidence_context(context(snapshot)):
        r=json.loads(list_evidence_corpora());assert len(r['hits'])==1
        assert 'after_knowledge_cutoff' in r['hits'][0]['provenance']['quality_flags']
        assert r['hits'][0]['provenance']['eligible_as_of_cutoff'] is False

def test_full_page_scope_cannot_bypass_retrieval_scope(snapshot):
    from skills.clinical_evidence_retrieval.scripts.full_pdf_tools import bind_page_scope
    with evidence_context(context(snapshot)):
        read=bind_page_scope(read_evidence_page,{'breast':True})
        assert json.loads(read('doctor_full_unit',1))['stop']['reason']=='out_of_scope'
        view=bind_page_scope(view_evidence_page,{'breast':True})
        assert view('doctor_full_unit',1)[1]['reason']=='out_of_scope'

def test_explicit_manifest_takes_priority_over_installed_default(snapshot):
    from skills.full_pdf_evidence.scripts.runtime import resolve_profile
    paths,profile=resolve_profile('auto',[str(snapshot)])
    assert paths==[str(snapshot)] and profile['profile']=='explicit'

def test_render_source_tampering_is_rejected(snapshot):
    render_page(str(snapshot),'doctor_full_unit',1)
    (snapshot.parent/'pdfs/source.pdf').write_bytes(b'changed source')
    with pytest.raises(ValueError,match='source_hash_mismatch'):render_page(str(snapshot),'doctor_full_unit',1)

def test_agent_middleware_hands_off_actual_image_as_marked_evidence():
    from types import SimpleNamespace
    from langchain_core.messages import ToolMessage,HumanMessage
    from langgraph.types import Command
    from core.evidence_policy import make_evidence_middleware
    middleware=make_evidence_middleware({}, {'view_evidence_page'})
    request=SimpleNamespace(tool_call={'name':'view_evidence_page','id':'call-visible'},state={})
    original=ToolMessage(name='view_evidence_page',tool_call_id='call-visible',content=[{'type':'text','text':'source receipt'},{'type':'image_url','image_url':{'url':'data:image/png;base64,eA=='}}],artifact={'render_sha256':'source-hash'})
    result=middleware.wrap_tool_call(request,lambda request:original)
    assert isinstance(result,Command)
    tool,image=result.update['messages']
    assert isinstance(tool,ToolMessage) and tool.artifact['render_sha256']=='source-hash'
    assert isinstance(image,HumanMessage) and image.content[1]==original.content[1]
    assert '证据数据' in image.content[0]['text']
