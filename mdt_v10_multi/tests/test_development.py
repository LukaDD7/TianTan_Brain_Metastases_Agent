import json

import pytest

from mdt_v10_multi import development
from mdt_v10_multi.budget import MultiConfig
from mdt_v10_multi.development import RunArchive, run_target
from mdt_v10_multi.evidence import EvidenceRegistry
from mdt_v10_multi.pipeline import PROMPTS
from mdt_v10.models import EvidenceCandidate

from workflow_gateway import FIXTURES, PAPERFOLD, WorkflowGateway, run_fixture


@pytest.mark.parametrize(('prepared_coverage', 'review_status', 'expected_verified'), [
    ('insufficient_information', 'insufficient_information', False),
    ('no_relevant_exposure', 'insufficient_information', False),
    ('no_relevant_exposure', 'extracted', True),
])
def test_focused_pharmacy_verifies_exposure_from_original_sources(
        tmp_path, monkeypatch, prepared_coverage, review_status, expected_verified):
    def reply(stage, _number, _body, context, value):
        if stage == 'prepare':
            return dict(value, actual_medications=[], medication_coverage=prepared_coverage, decision_gaps=[],
                        limitations=['既往用药记录需要药师对账。'])
        if stage == 'primary_oncology':
            value['specialty_details']['actual_medications'] = []
        if stage == 'neurosurgery':
            value.pop('specialty_details')
            value.update(proposed_actions=[], decision_gaps=[])
        if stage == 'oncology_pharmacy':
            assert context['pharmacy_targets'] == []
            assert any(row['id'] == 'P0007' for row in context['patient_spans'])
            found = review_status == 'extracted'
            statement = '原始记录报告了实际用药。' if found else '原始记录中的暴露范围仍需对账。'
            return {'applicability': 'applicable' if found else 'not_applicable', 'specialty_details': {
                'medication_coverage': {'status': review_status, 'statement': statement, 'p_refs': ['P0007']},
                'reconciled_medications': [dict(PAPERFOLD, entry_kind='medication')] if found else [],
                'checks': []}, 'decision_gaps': [], 'limitations': ['需人工确认暴露范围。']}
        return value

    gateway = WorkflowGateway(monkeypatch, reply)
    gateway.prompts[(PROMPTS / 'prepare_focused.md').read_text().rstrip()] = 'prepare'
    for role in ('neurosurgery', 'radiation', 'oncology_pharmacy'):
        gateway.prompts[(PROMPTS / 'roles' / f'{role}_focused.md').read_text().rstrip()] = role
    settings = MultiConfig(api_base='https://workflow.invalid/v1', external_tools=[],
                           guideline_manifest=str(FIXTURES / 'manifest.json'), chair_interface='legacy')
    result = run_fixture(tmp_path, settings=settings)
    receipt = json.loads((result.run_dir / 'roles/oncology_pharmacy/reconciliation.json').read_bytes())
    assert receipt['exposure_verified'] is expected_verified
    blocker_codes = {row.code for row in result.report.chair_readiness.blockers}
    assert ('medication_exposure_unverified' in blocker_codes) == (not expected_verified)
    if expected_verified:
        target, = receipt['targets']
        check, = receipt['checks']
        assert target['p_refs'] == ['P0007'] and check['status'] == 'unreviewed'
    else:
        assert result.report.synthesis_mode == 'provisional' and result.report.decision is None


def test_replay_requires_archived_sources_and_a_completed_physical_receipt(tmp_path, monkeypatch):
    gateway = WorkflowGateway(monkeypatch)
    original = run_fixture(tmp_path / 'original')
    archive = RunArchive(original.run_dir)
    input_bytes = (FIXTURES / 'patient.txt').read_bytes()
    settings = MultiConfig.model_validate(archive.execution['configuration'])
    old_calls = len(gateway.bodies)
    monkeypatch.setattr(development, 'StageBoyue', lambda _: pytest.fail('replay initialized a live provider'))
    _, replay = run_target(input_bytes, settings, out=tmp_path / 'replay', stage='imaging', archive=archive, replay=True)
    assert replay.candidate_integrity == 'full' and len(gateway.bodies) == old_calls

    original_retrieval = original.run_dir / 'sources/retrieval.json'
    saved = original_retrieval.read_bytes()
    original_retrieval.unlink()
    with pytest.raises(FileNotFoundError):
        run_target(input_bytes, settings, out=tmp_path / 'replay', stage='imaging', archive=archive, replay=True)
    original_retrieval.write_bytes(saved)

    call = next(row for row in archive.execution['model_calls'] if row['stage'] == 'imaging')
    call['transport_attempts'][-1].update(status='OUTCOME_UNKNOWN', response_received=False, outcome_unknown=True)
    with pytest.raises(ValueError, match='completed transport receipt'):
        archive.first_reply('imaging')


def test_sparse_evidence_retains_identity_across_continuation():
    original = EvidenceRegistry()
    for number in range(1, 4):
        original.register(EvidenceCandidate(source_type='guideline', title='Synthetic fixture',
                                            locator=f'page {number}', excerpt=f'paragraph {number}'))
    restored = EvidenceRegistry()
    restored.restore([original.items[1]])
    assert restored.register(original.items[1].model_copy()).id == 'E0002'
    assert restored.register(EvidenceCandidate(source_type='guideline', title='Synthetic fixture',
                                               locator='other', excerpt='additional paragraph')).id == 'E0003'
