"""Offline engineering replay of retained Case2; never clinical validation."""
import json
from pathlib import Path

import pytest

from core.evidence_policy import evidence_context
from core.revision_tracking import prepare_tasks, evaluate_tasks


def historical_state():
    path = Path(__file__).resolve().parents[4] / 'workspace/traces/evidence_reliability_20261019/case2/final_checkpoint_snapshot.json'
    if not path.exists():
        pytest.skip('Private historical Case2 artifacts are not installed')
    return json.loads(path.read_text())


def test_actual_case2_wrong_python_owners_return_to_primary_oncology():
    import core.v9_orchestrator_graph as graph
    state = historical_state()
    requests = graph._source_repair_requests(state)
    owners = {r['finding_id']: r['agent'] for r in requests}
    assert owners['audit_po_e01']=='primary-oncology-specialist'
    assert owners['audit_po_e02']=='primary-oncology-specialist'
    assert owners['audit_ns_indication']=='neurosurgery-specialist'


def test_actual_case2_all_three_structured_pharmacy_revisions_remain_unresolved():
    import core.v9_orchestrator_graph as graph
    state = historical_state()
    pharmacy = [r for r in state['sa_outputs'] if r['agent']=='oncology-pharmacy-specialist']
    assert len(pharmacy)==4
    baseline = graph._latest_sa_outputs([r for r in state['sa_outputs'] if r['agent']!='oncology-pharmacy-specialist']+[pharmacy[0]])
    ledger = prepare_tasks({'sa_revision_requests':[{'agent':'oncology-pharmacy-specialist','finding_id':'matrix',
        'reason':'Missing requested support matrix','instruction':'Fill each source option and component'}]}, baseline)
    for revision in pharmacy[1:]:
        ledger = evaluate_tasks(ledger, [r for r in baseline if r['agent']!='oncology-pharmacy-specialist']+[revision])
        task = ledger['oncology-pharmacy-specialist:matrix']
        assert task['status']=='unresolved' and task['mechanical_failures']
    assert task['attempts']==3


def test_actual_source_grade_repair_survives_restore_with_physical_metadata_intact():
    import core.v9_orchestrator_graph as graph
    state = historical_state()
    with evidence_context(state['run_contract_context']):
        citations = graph._extract_citations_from_sa_outputs(graph._latest_sa_outputs(state['sa_outputs']))
    citation = next(c for c in citations if c.get('claim_id')=='po_e01')
    report = {'mdt_consensus':'Conditional statement [REF-1]', 'claim_citations':[
        {'citation':'REF-1','claim':'Synthetic corrected report claim for transport regression',
         'evidence_level':'Synthetic corrected grade'}]}
    result, errors, _ = graph._restore_ref_citations_and_substitute(report, [citation])
    repaired = result['claim_citations'][0]
    assert not errors
    assert repaired['claim']=='Synthetic corrected report claim for transport regression'
    assert repaired['evidence_level']=='Synthetic corrected grade'
    assert repaired['source_evidence_level']==citation['evidence_level']
    for key in ('source_agent','source_core_summary','tool_name','tool_args_json','evidence_handle','evidence_receipt_id','source_provenance'):
        assert repaired.get(key)==citation.get(key)
