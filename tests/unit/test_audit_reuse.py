"""P4 exact claim/context audit reuse preserves semantic review boundaries."""
from copy import deepcopy
import json

from langchain_core.messages import AIMessage
import pytest

from core.audit_identity import (
    AuditBatchOutput, HolisticAuditOutput, audit_active_claims,
)
from core.audit_reuse import (
    audit_claim_fingerprint, audit_reuse_plan, merge_reused_audit,
)


PATIENT = 'synthetic patient'


def report():
    return {'mdt_consensus': 'same report wording',
            'claim_citations': [
                {'claim_id': 'c1', 'claim': 'unchanged claim', 'citation': 'source A',
                 'source_core_summary': 'unchanged evidence', 'evidence_level': 'Guideline',
                 'evidence_handle': 'E1234567890abcde', 'verified': True},
                {'claim_id': 'c2', 'claim': 'changed claim', 'citation': 'source B',
                 'source_core_summary': 'changed evidence', 'evidence_level': 'PubMed',
                 'evidence_handle': 'E1234567890abcdf', 'verified': True},
            ]}


def previous_audit(report_value=None):
    report_value = report_value or report()
    return {'audit_execution_status': 'complete', 'audit_findings': [
        {'claim_id': claim['claim_id'], 'claim': claim['claim'], 'citation': claim['citation'],
         'physical_traceability': True, 'support_consistency': True,
         'ebm_level_correctness': True, 'physical_replay_status': 'verified',
         'semantic_support_status': 'direct',
         'patient_applicability': 'applicable', 'evidence_level': claim['evidence_level'],
         'audit_comments': 'synthetic review', 'audit_context_fingerprint': audit_claim_fingerprint(claim, PATIENT)}
        for claim in report_value['claim_citations']]}


def test_only_changed_claim_gets_a_fresh_audit_and_reused_verdict_is_preserved():
    current = report()
    current['claim_citations'][1]['source_core_summary'] = 'new source evidence'
    plan = audit_reuse_plan(previous_audit(), current, PATIENT)
    assert [row['claim']['claim_id'] for row in plan['reusable']] == ['c1']
    assert [row['claim_id'] for row in plan['pending']] == ['c2']
    requests = []
    def request(batch, repair=False, batch_id=''):
        requests.append([row['claim_id'] for row in batch])
        return {'audit_findings': [{
            'claim_id': row['claim_id'], 'physical_traceability': True,
            'support_consistency': False, 'ebm_level_correctness': True,
            'physical_replay_status': 'verified',
            'semantic_support_status': 'partial', 'patient_applicability': 'uncertain',
            'evidence_level': 'PubMed', 'audit_comments': 'fresh review required',
            'revision_action': 'withdraw', 'revision_claim': None,
        } for row in batch]}
    fresh = audit_active_claims(current, 'synthetic', 'synthetic', request,
                                claim_ids=['c2'])
    merged = merge_reused_audit(previous_audit(), plan, fresh, current, 'new-sha')
    assert requests == [['c2']]
    assert [row['claim_id'] for row in merged['audit_findings']] == ['c1', 'c2']
    assert merged['audit_findings'][0]['audit_reuse_status'] == 'exact_claim_and_context_reused'
    assert merged['audit_findings'][0]['semantic_support_status'] == 'direct'
    assert merged['audit_findings'][1]['semantic_support_status'] == 'partial'
    assert merged['audit_execution_status'] == 'complete'
    assert merged['audit_reuse']['reused_claim_ids'] == ['c1']


def test_legacy_policy_fingerprints_are_never_reused_for_same_report():
    from core.audit_reuse import audit_findings_match_current_policy
    current = report()
    previous = previous_audit()
    for row in previous['audit_findings']:
        row['audit_context_fingerprint'] = 'legacy-policy-fingerprint'
    plan = audit_reuse_plan(previous, current, PATIENT)
    assert not plan['reusable']
    assert [claim['claim_id'] for claim in plan['pending']] == ['c1', 'c2']
    assert not audit_findings_match_current_policy(
        current, previous['audit_findings'], PATIENT)
    assert audit_findings_match_current_policy(
        current, previous_audit()['audit_findings'], PATIENT)


def test_reused_findings_must_still_satisfy_the_current_handoff_schema():
    import pytest

    current = report()
    previous = previous_audit()
    previous['audit_findings'][0].update(
        support_consistency=False, semantic_support_status='partial',
        revision_action='replace', revision_claim='x' * 1601,
    )
    plan = audit_reuse_plan(previous, current, PATIENT)
    assert [row['claim']['claim_id'] for row in plan['reusable']] == ['c1', 'c2']
    with pytest.raises(ValueError, match='revision_claim'):
        merge_reused_audit(previous, plan, {'audit_findings': []}, current, 'new-sha')


def test_changed_report_wording_reuses_exact_claim_audits():
    baseline = report()
    baseline['mdt_consensus'] = 'same report wording [source A] [source B]'
    current = deepcopy(baseline)
    current['mdt_consensus'] = 'changed overall context [source A] [source B]'
    plan = audit_reuse_plan(previous_audit(baseline), current, PATIENT)
    assert [row['claim']['claim_id'] for row in plan['reusable']] == ['c1', 'c2']
    assert plan['pending'] == []


def test_unrelated_report_change_preserves_both_exact_claim_audits():
    baseline = report()
    baseline['mdt_consensus'] = 'same report wording [source A] [source B]'
    current = deepcopy(baseline)
    current['overall_confidence'] = 'changed unreferenced module'
    plan = audit_reuse_plan(previous_audit(baseline), current, PATIENT)
    assert [row['claim']['claim_id'] for row in plan['reusable']] == ['c1', 'c2']
    assert plan['pending'] == []


def test_changed_usage_is_left_to_report_level_audit():
    baseline = report()
    baseline['mdt_consensus'] = 'same A wording [source A]'
    baseline['overall_confidence'] = 'same B wording [source B]'
    current = deepcopy(baseline)
    current['mdt_consensus'] = 'changed A wording [source A]'
    plan = audit_reuse_plan(previous_audit(baseline), current, PATIENT)
    assert [row['claim']['claim_id'] for row in plan['reusable']] == ['c1', 'c2']
    assert plan['pending'] == []


def test_changed_option_condition_does_not_repeat_unchanged_claim_support():
    baseline = report()
    baseline['treatment_options'] = [{
        'option_id': 'a', 'rationale': 'Use A [source A]',
        'when_to_choose': 'old condition', 'evidence_citation_ids': ['source A'],
    }, {
        'option_id': 'b', 'rationale': 'Use B [source B]',
        'when_to_choose': 'same condition', 'evidence_citation_ids': ['source B'],
    }]
    current = deepcopy(baseline)
    current['treatment_options'][0]['when_to_choose'] = 'new condition'
    plan = audit_reuse_plan(previous_audit(baseline), current, PATIENT)
    assert [row['claim']['claim_id'] for row in plan['reusable']] == ['c1', 'c2']
    assert plan['pending'] == []


def test_patient_record_change_forces_fresh_applicability_audit():
    current = report()
    previous = previous_audit(current)
    plan = audit_reuse_plan(previous, current, PATIENT)
    assert len(plan['reusable']) == 2
    plan = audit_reuse_plan(previous, current, 'changed patient record')
    assert not plan['reusable']
    assert len(plan['pending']) == 2


def test_same_id_different_evidence_or_duplicate_never_reuses():
    current = report()
    old = previous_audit()
    current['claim_citations'][0]['evidence_handle'] = 'E1234567890abccc'
    assert [row['claim']['claim_id'] for row in audit_reuse_plan(old, current, PATIENT)['reusable']] == ['c2']
    current = report()
    current['claim_citations'].append(deepcopy(current['claim_citations'][0]))
    import pytest
    with pytest.raises(ValueError, match="unique"):
        audit_reuse_plan(old, current, PATIENT)


def test_missing_old_judgment_and_partial_coverage_stay_incomplete():
    current = report()
    plan = audit_reuse_plan({}, current, PATIENT)
    assert len(plan['pending']) == 2
    fresh = {'audit_findings': [{
        'claim_id': 'c2', 'physical_traceability': True,
        'support_consistency': True, 'ebm_level_correctness': True,
        'physical_replay_status': 'verified',
        'semantic_support_status': 'direct', 'patient_applicability': 'applicable',
        'evidence_level': 'PubMed', 'audit_comments': 'synthetic',
    }]}
    merged = merge_reused_audit({}, plan, fresh, current, 'new-sha')
    assert merged['audit_execution_status'] == 'incomplete'
    assert merged['audit_execution_error']['claim_ids'] == ['c1']


def test_real_audit_node_reuses_only_exact_unchanged_claims(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from core.audit_reuse import audit_claim_fingerprint
    from tests.unit.test_holistic_audit_contract import (
        AuditModel, audit_state, claim_judgment, install_auditor,
    )
    state = audit_state()
    current = json.loads(state['final_report'])
    current['mdt_consensus'] = 'synthetic unchanged context'
    state['final_report'] = json.dumps(current)
    previous = previous_audit()
    old_claim = previous['audit_findings'][0]
    old_claim['claim_id'] = 'duration'
    old_claim['audit_context_fingerprint'] = audit_claim_fingerprint(current['claim_citations'][0], state['patient_input'])
    old_claim.update(claim_judgment())
    state['audit_result'] = {
        'audit_execution_status': 'complete', 'audited_report_sha256': 'old-report',
        'audit_findings': [old_claim],
        'audit_receipt': {'status': 'complete'},
    }
    model = AuditModel([{}], claim_judgment())
    graph = install_auditor(monkeypatch, model)
    first = graph.node_evidence_audit(state)
    audit = first['audit_result']
    assert audit['audit_execution_status'] == 'complete'
    assert audit['audit_findings'][0]['claim_id'] == 'duration'
    assert audit['audit_reuse']['reused_claim_ids'] == ['duration']
    assert model.claim == claim_judgment()
    assert first['audit_recovery']['status'] == 'not_required'


def test_real_audit_node_reads_preserved_audit_after_report_identity_changes(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_holistic_audit_contract import (
        AuditModel, audit_state, claim_judgment, install_auditor,
    )
    state = audit_state()
    current = json.loads(state['final_report'])
    previous = previous_audit()
    old_claim = previous['audit_findings'][0]
    old_claim['claim_id'] = 'duration'
    old_claim['audit_context_fingerprint'] = audit_claim_fingerprint(
        current['claim_citations'][0], state['patient_input'])
    old_claim.update(claim_judgment())
    previous = {
        'audit_execution_status': 'complete', 'audited_report_sha256': 'old-report',
        'audit_findings': [old_claim],
    }
    state['audit_result'] = {
        'audit_execution_status': 'incomplete', 'audited_report_sha256': None,
        'audit_findings': [],
    }
    state['report_execution_receipt'] = {
        'status': 'complete', 'previous_report_audit': previous,
    }
    model = AuditModel([{}], claim_judgment())
    graph = install_auditor(monkeypatch, model)
    result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'complete'
    assert audit['audit_reuse']['reused_claim_ids'] == ['duration']
    assert audit['audit_reuse']['freshly_audited_claim_ids'] == []
    assert audit['audit_findings'][0]['semantic_support_status'] == 'direct'


def test_graph_audit_transport_recovery_keeps_reused_claim_out_of_new_calls(monkeypatch):
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_holistic_audit_contract import (
        AuditModel, audit_state, claim_judgment, install_auditor,
    )
    from tests.unit.test_audit_identity import _finding
    state = audit_state()
    current = json.loads(state['final_report'])
    current['mdt_consensus'] = 'synthetic unchanged context'
    current['claim_citations'].append({
        'claim_id': 'new-claim', 'claim': 'new claim', 'citation': 'new source',
        'source_core_summary': 'new evidence', 'evidence_level': 'N/A', 'verified': True,
    })
    state['final_report'] = json.dumps(current)
    old = previous_audit()['audit_findings'][0]
    old['claim_id'] = 'duration'
    old.update(_finding('duration'))
    old['claim'] = current['claim_citations'][0]['claim']
    old['citation'] = current['claim_citations'][0]['citation']
    old['audit_context_fingerprint'] = audit_claim_fingerprint(current['claim_citations'][0], state['patient_input'])
    state['audit_result'] = {
        'audit_execution_status': 'complete', 'audited_report_sha256': 'old-report',
        'audit_findings': [old], 'audit_receipt': {'status': 'complete'},
    }
    class TransportError(Exception):
        pass
    monkeypatch.setattr(graph, '_HOLISTIC_TRANSPORT_EXCEPTIONS', (TransportError,))
    monkeypatch.setattr(graph, '_is_retryable_llm_error', lambda exc: isinstance(exc, TransportError))
    class TransportModel:
        def __init__(self):
            self.calls = []
        def with_structured_output(self, schema, include_raw=False):
            model = self
            class Call:
                def invoke(self, messages):
                    model.calls.append(schema)
                    if schema is HolisticAuditOutput:
                        raw = AIMessage(content='', response_metadata={
                            'finish_reason': 'stop', 'model_name': 'synthetic', 'id': 'holistic'})
                        return {'raw': raw, 'parsed': {}, 'parsing_error': None}
                    raise TransportError('synthetic disconnected')
            return Call()
    model = TransportModel()
    graph = install_auditor(monkeypatch, model)
    first = graph.node_evidence_audit(state)
    audit = first['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert audit['audit_reuse']['reused_claim_ids'] == ['duration']
    assert first['audit_recovery']['claim_ids'] == ['new-claim']
    model = AuditModel([{}], _finding('new-claim'))
    graph = install_auditor(monkeypatch, model)
    second = graph.node_evidence_audit({**state, **first})
    recovered = second['audit_result']
    assert recovered['audit_execution_status'] == 'complete'
    assert [row['claim_id'] for row in recovered['audit_findings']] == ['duration', 'new-claim']
    assert second['audit_recovery']['status'] == 'not_required'
    preserved = next(row for row in recovered['audit_findings'] if row['claim_id'] == 'duration')
    assert preserved['audit_reuse_status'] == 'exact_claim_and_context_reused'
    assert preserved['semantic_support_status'] == 'direct'


@pytest.mark.parametrize('malformed_previous', [False, True])
def test_recovery_reuses_only_valid_previous_findings(monkeypatch, malformed_previous):
    import hashlib
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_holistic_audit_contract import (
        AuditModel, audit_state, install_auditor,
    )
    from tests.unit.test_audit_identity import _finding
    state = audit_state()
    current = json.loads(state['final_report'])
    current['claim_citations'].extend([{
        'claim_id': 'new-claim', 'claim': 'new claim', 'citation': 'new source',
        'source_core_summary': 'new evidence', 'evidence_level': 'N/A', 'verified': True,
    }, {
        'claim_id': 'never-audited', 'claim': 'unreviewed claim', 'citation': 'other source',
        'source_core_summary': 'other evidence', 'evidence_level': 'N/A', 'verified': True,
    }])
    state['final_report'] = json.dumps(current)
    report_sha = hashlib.sha256(state['final_report'].encode()).hexdigest()
    old = previous_audit()['audit_findings'][0]
    old['claim_id'] = 'duration'
    old.update(_finding('duration'))
    old['claim'] = current['claim_citations'][0]['claim']
    old['citation'] = current['claim_citations'][0]['citation']
    old['audit_context_fingerprint'] = audit_claim_fingerprint(
        current['claim_citations'][0], state['patient_input'])
    if malformed_previous:
        old['claim'] = 'stale text that does not match the current claim'
    state['audit_result'] = {
        'audit_execution_status': 'incomplete', 'audited_report_sha256': report_sha,
        'audit_findings': [old], 'audit_receipt': {'status': 'complete'},
        'audit_coverage': {'retryable_claim_ids': ['new-claim']},
        'audit_execution_error': {
            'kind': 'retryable_transport', 'claim_ids': ['new-claim']},
    }
    state['audit_recovery'] = {
        'status': 'pending', 'attempt': 0, 'audited_report_sha256': report_sha,
        'claim_ids': ['new-claim'],
    }
    model = AuditModel([{}], _finding('new-claim'))
    graph = install_auditor(monkeypatch, model)

    result = graph.node_evidence_audit(state)

    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'incomplete'
    assert audit['audit_reuse']['reused_claim_ids'] == (
        [] if malformed_previous else ['duration'])
    assert audit['audit_reuse']['freshly_audited_claim_ids'] == ['new-claim']
    assert audit['_python_metrics']['missing_audit_claim_ids'] == (
        ['duration', 'never-audited'] if malformed_previous else ['never-audited'])


def test_legacy_policy_transport_recovery_falls_back_to_full_claim_audit(monkeypatch):
    import hashlib
    import core.v9_orchestrator_graph as graph
    from tests.unit.test_holistic_audit_contract import (
        AuditModel, audit_state, claim_judgment, install_auditor,
    )
    from tests.unit.test_audit_identity import _finding
    state = audit_state()
    current = json.loads(state['final_report'])
    current['claim_citations'].append({
        'claim_id': 'new-claim', 'claim': 'new claim', 'citation': 'new source',
        'source_core_summary': 'new evidence', 'evidence_level': 'N/A', 'verified': True,
    })
    state['final_report'] = json.dumps(current)
    report_sha = hashlib.sha256(state['final_report'].encode()).hexdigest()
    old = previous_audit()['audit_findings'][0]
    old['claim_id'] = 'duration'
    old.update(_finding('duration'))
    old['claim'] = current['claim_citations'][0]['claim']
    old['citation'] = current['claim_citations'][0]['citation']
    old['audit_context_fingerprint'] = 'legacy-policy-fingerprint'
    state['audit_result'] = {
        'audit_execution_status': 'incomplete', 'audited_report_sha256': report_sha,
        'audit_findings': [old], 'audit_receipt': {'status': 'complete'},
        'audit_coverage': {'retryable_claim_ids': ['new-claim']},
        'audit_execution_error': {'kind': 'retryable_transport',
                                  'claim_ids': ['new-claim']},
    }
    state['audit_recovery'] = {
        'status': 'pending', 'attempt': 0, 'audited_report_sha256': report_sha,
        'claim_ids': ['new-claim'],
    }
    fresh_rows = [claim_judgment(), _finding('new-claim')]
    model = AuditModel([{}], fresh_rows)
    graph = install_auditor(monkeypatch, model)
    result = graph.node_evidence_audit(state)
    audit = result['audit_result']
    assert audit['audit_execution_status'] == 'complete'
    assert audit['audit_reuse']['reused_claim_ids'] == []
    assert audit['audit_reuse']['freshly_audited_claim_ids'] == ['duration', 'new-claim']
    assert [row['claim_id'] for row in audit['audit_findings']] == ['duration', 'new-claim']


def test_old_fingerprint_is_never_trusted_after_evidence_change():
    current = report()
    previous = previous_audit()
    previous['audit_findings'][0]['audit_context_fingerprint'] = 'legacy-unbound'
    assert [row['claim']['claim_id'] for row in audit_reuse_plan(previous, current, PATIENT)['reusable']] == ['c2']
