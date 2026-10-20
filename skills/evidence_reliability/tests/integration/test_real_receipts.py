"""Reproduce the genuine large label failure using retained SQLite/receipt artifacts."""
import json
from pathlib import Path
import pytest
from core.evidence_receipts import ReceiptStore, validate_receipt, fetch_evidence_receipt, bind_claim_receipts
from core.evidence_policy import evidence_context
from skills.evidence_reliability.scripts.handoff import envelope,receipt_handle

ROOT=Path(__file__).resolve().parents[4]


@pytest.fixture(autouse=True)
def require_private_replay_artifacts():
    if not (ROOT/'workspace/traces/full_corpus_rag_20261019/case16_full/final_checkpoint_snapshot.json').exists():
        pytest.skip('Optional private receipt replay artifacts are not installed')


def test_original_case16_successful_large_label_survives_envelope_and_readback():
    path=ROOT/'workspace/traces/full_corpus_rag_20261019/case16_full/final_checkpoint_snapshot.json'
    s=json.loads(path.read_text());ctx={**s['run_contract_context'],'evidence_handoff_version':'1.0.0'}
    original=next(r for r in s['evidence_receipts'] if r['receipt_id'].startswith('er_4105dd46'))
    ctx['_receipt_store']=ReceiptStore(ctx,original['scope_id'],s['evidence_receipts'])
    assert validate_receipt(original,ctx) and len(original['result_json'])>80000
    with evidence_context(ctx):
        e=envelope(original,ctx);read=json.loads(fetch_evidence_receipt(e['section_handles']['dosage_administration']))
        assert read['status']=='success' and read['text']
        claim={'claim':'physical transport only, not a clinical conclusion','evidence_handle':read['evidence_handle']}
        assert bind_claim_receipts([claim],ctx['_receipt_store'].rows(),ctx)==[]
        assert claim['source_provenance']['source_sha256']==json.loads(original['result_json'])['content_hash']
        assert len(json.dumps(e))<4000
        # Same old event still cannot become label evidence.
        failed=next(r for r in s['evidence_receipts'] if r['receipt_id'].startswith('er_2037f08'))
        result=json.loads(fetch_evidence_receipt(receipt_handle(failed),section='dosage_administration'))
        assert result['status']=='error'


def test_real_full_catalog_keeps_all_33_visible():
    from core.evidence_policy import validate_context
    from skills.full_pdf_evidence.scripts.runtime import resolve_profile
    from skills.clinical_evidence_retrieval import list_evidence_corpora
    from core.evidence_receipts import record_result
    paths,profile=resolve_profile('doctor-full-v1');ctx=validate_context({'manifest_paths':paths,'evidence_profile':profile,'pharmacy_review_v1':True,'evidence_handoff_version':'1.0.0','receipt_run_id':'catalog'})
    ctx['_receipt_store']=ReceiptStore(ctx,'catalog/test')
    with evidence_context(ctx):
        result=json.loads(record_result(list_evidence_corpora,ctx,(),{},list_evidence_corpora()))
    assert len(result['hits'])==33


def test_real_report_gets_current_schema_and_independent_final_checks():
    from skills.evidence_reliability.scripts.report import final_report_checks
    from core.v9_orchestrator_graph import _latest_sa_outputs
    base=ROOT/'workspace/traces/full_corpus_rag_20261019/case16_full'
    state=json.loads((base/'final_checkpoint_snapshot.json').read_text())
    report=json.loads((base/'traces/doctor-full-v1-case16-20261019/report.json').read_text())
    report.update(payload_version='3.1.0',contract_version='1.1.0-rc.1',proposed_actions=[])
    before=json.dumps(report,ensure_ascii=False,sort_keys=True)
    checks=final_report_checks(report,state['patient_input'],_latest_sa_outputs(state['sa_outputs']),
        state['evidence_receipts'],{**state['run_contract_context'],'evidence_handoff_version':'1.0.0'})
    assert checks['schema_valid'] and checks['clinical_approval'] is False
    assert checks['patient_fact_ledger']['facts']
    assert json.dumps(report,ensure_ascii=False,sort_keys=True)==before
