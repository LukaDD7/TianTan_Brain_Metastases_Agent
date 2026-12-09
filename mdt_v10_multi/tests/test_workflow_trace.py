"""End-to-end acceptance must detect a locally well-formed but incorrect handoff."""
import pytest

from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi import pipeline
from scripts.v10_1_workflow_audit import rehearse


@pytest.mark.parametrize('delta,gate', [(False, 'complete'), (True, 'complete')])
def test_full_synthetic_orchestrator_offline(tmp_path, delta, gate):
    trace = rehearse(tmp_path, delta=delta)
    assert trace['real_posts'] == 0 and trace['gate'] == gate
    assert trace['live_preflight']['live_status'] == 'NOT RUN'
    assert trace['live_preflight']['prepare_max_output_tokens'] is None
    assert trace['live_preflight']['offline_sum_output_limits'] is None
    assert len(trace['stages']) == (12 if delta else 11)
    assert all(stage['downstream_handoff_hashes'] for stage in trace['stages'])
    assert [event['at'] for event in trace['events']] == sorted(event['at'] for event in trace['events'])


@pytest.mark.parametrize('mutation', ['wrong_prior_statement', 'dangling_prior_action', 'missing_rx', 'wrong_prior_edit'])
def test_incorrect_handoff_cannot_certify_a_trace(tmp_path, monkeypatch, mutation):
    method = {'missing_rx': 'pharmacy_view', 'wrong_prior_edit': 'edits_view'}.get(mutation, 'draft_view')
    original = getattr(LocalReferences, method)
    def altered(self, *args):
        view = original(self, *args)
        if mutation == 'missing_rx' and len(view) == 2:
            return view[:1]
        if mutation == 'wrong_prior_edit':
            view['current_status'][0]['finding_ids'] = ['F009']
        if self.by_path.get('report') == 'prior.report' and method == 'draft_view':
            if mutation == 'wrong_prior_statement':
                view['current_status'][0]['statement'] = 'wrong original'
            else:
                view['sequence'][0]['action_refs'] = ['MISSING_ACTION']
        return view
    monkeypatch.setattr(LocalReferences, method, altered)
    with pytest.raises(ValueError, match='Synthetic workflow acceptance failed'):
        rehearse(tmp_path)


@pytest.mark.parametrize('mutation', ['missing_candidate', 'wrong_evidence_metadata', 'missing_evidence',
                                      'missing_lesion_id'])
def test_semantically_corrupted_projection_cannot_pass(tmp_path, monkeypatch, mutation):
    if mutation == 'missing_candidate':
        original = pipeline.audited_actions
        monkeypatch.setattr(pipeline, 'audited_actions', lambda actions, confirmed: original(actions, confirmed)[:1])
    elif mutation == 'wrong_evidence_metadata':
        project = pipeline.evidence_handoff
        monkeypatch.setattr(pipeline, 'evidence_handoff', lambda item: dict(
            project(item), source_type='label', title='Incorrect source', publication_date='2088-01-20'))
    elif mutation == 'missing_evidence':
        project = pipeline.RunEvidence.view
        def omit_radiation_passage(self, role, upstream=()):
            return [e for e in project(self, role, upstream) if role != 'radiation' or e.id != 'E0002']
        monkeypatch.setattr(pipeline.RunEvidence, 'view', omit_radiation_passage)
    else:
        project = LocalReferences.specialist_view

        def omit_binding(self, runs):
            view = project(self, runs)
            for row in view:
                if row['role'] == 'imaging':
                    row['opinion']['specialty_details']['lesions'][0].pop('source_id')
            return view

        monkeypatch.setattr(LocalReferences, 'specialist_view', omit_binding)
    with pytest.raises(ValueError, match='Synthetic workflow acceptance failed'):
        rehearse(tmp_path, delta=(mutation == 'missing_candidate'))
