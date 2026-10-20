"""Real complete collection, PDF renderer, SQLite and local encoder dependencies."""
import json
from pathlib import Path
import pytest
from skills.full_pdf_evidence.scripts.runtime import resolve_profile,load_snapshot,page_record,search_snapshot,render_page
from core.evidence_policy import validate_context,evidence_context
from core.sa_configs import get_sa_config
from skills.clinical_evidence_retrieval import list_evidence_corpora
from nodes.node_citation_verify.scripts.verify_citations import CITATION_TOOL_REGISTRY


def installed():
    paths,_=resolve_profile('doctor-full-v1');return paths[0]


def test_complete_collection_roundtrip_and_actual_encoder():
    p=installed();m=load_snapshot(p);assert m['document_count']==33 and m['page_count']==618
    count=0
    for d in m['corpora']:
        for n in range(1,d['page_count']+1):
            r=page_record(p,d['corpus_id'],n);assert r['end_line']>=r['start_line'];count+=1
    assert count==618
    for q in ['培美曲塞 肾功能','pemetrexed renal function','stereotactic radiosurgery']:
        result=search_snapshot(p,q,max_results=3);assert result['hits']
        assert result['semantic_status']=='available',result
        assert result['retrieval_mode']=='hybrid_rrf'
    raw,artifact=render_page(p,m['corpora'][0]['corpus_id'],1)
    assert raw.startswith(b'\x89PNG') and artifact['clinical_approval'] is False


def test_shared_specialist_registration_and_replay():
    paths,profile=resolve_profile('doctor-full-v1')
    ctx=validate_context({'manifest_paths':paths,'evidence_profile':profile,'pharmacy_review_v1':True})
    with evidence_context(ctx):
        catalog=json.loads(list_evidence_corpora());assert len(catalog['hits'])==33
        for role in ['primary-oncology-specialist','oncology-pharmacy-specialist','radiation-oncology-specialist','neurosurgery-specialist','molecular-pathology-specialist','imaging-specialist','evidence-auditor']:
            tools={t.name:t for t in get_sa_config(role)['tools']}
            assert tools['view_evidence_page'].response_format=='content_and_artifact'
            assert {'search_evidence','read_evidence_page'}.issubset(tools)
        cid=catalog['hits'][0]['provenance']['corpus_id']
        r=json.loads(CITATION_TOOL_REGISTRY['view_evidence_page'](cid,1));assert r['status']=='success'
        assert r['source_provenance']['pdf_pages']==[1]


def test_original_26_page_snapshot_remains_replayable():
    from skills.clinical_evidence_retrieval import fetch_evidence_passage
    old=Path(__file__).resolve().parents[4]/'workspace/references/doctor_brain_metastasis_20261007/runtime_manifest.effa0297e7d7.json'
    ctx=validate_context({'manifest_paths':[str(old)],'evidence_policy':'doctor_collection_only','knowledge_cutoff':'2026-10-17'})
    with evidence_context(ctx):
        listing=json.loads(list_evidence_corpora());assert len(listing['hits'])==26
        hit=json.loads(fetch_evidence_passage('doctor_6a98da430332_p005_b4b10630',1,10))
        assert hit['hits'][0]['provenance']['pdf_pages']==[5]
        assert not hit['stop']
