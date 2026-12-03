"""Deterministic Final/Provisional Chair readiness with fictional records."""
import pytest

from mdt_v10_multi.models import (
    ChairReadiness, ClinicalRoles, IsolatedItem, PharmacyCheck, Preparation, SPECIALTY_MODELS, RoleExecutionRecord,
    SpecialistRun,
)
from mdt_v10_multi.pharmacy import PharmacyTarget
from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.pipeline import Run, run_mdt
from mdt_v10_multi.safety import assess_chair_readiness

from test_execution import PATIENT, ScriptedProvider, config, read


def specialist(role, status='completed', *, partial=False):
    opinion = SPECIALTY_MODELS[role].model_validate({
        'role': role, 'execution_status': 'not_applicable' if status == 'not_applicable' else 'completed',
        'limitations': ['Synthetic status reason'] if status == 'not_applicable' else [],
        'assessment': [] if status == 'not_applicable' else [
            {'statement': role + ' synthetic assessment', 'p_refs': ['P0001']}],
        'specialty_details': {},
    })
    record = RoleExecutionRecord(role=role, stage=role, execution_status=status, elapsed_seconds=0,
                                 candidate_integrity='partial' if partial else 'full')
    return SpecialistRun(record=record, opinion=opinion)


def complete_specialists():
    return [specialist(role) for role in ClinicalRoles]


def test_six_complete_specialties_are_final_ready():
    readiness = assess_chair_readiness(complete_specialists(), [], [])
    assert isinstance(readiness, ChairReadiness)
    assert readiness.final_ready and readiness.blockers == []


@pytest.mark.parametrize('missing', [('imaging',), ('molecular_pathology', 'neurosurgery')])
def test_failed_specialties_are_all_named_and_never_negative_opinions(missing):
    runs = [specialist(role, 'failed') if role in missing else specialist(role) for role in ClinicalRoles]
    for role in missing:
        runs[ClinicalRoles.index(role)].opinion = None
    readiness = assess_chair_readiness(runs, [], [])
    assert not readiness.final_ready
    assert {b.role for b in readiness.blockers} == set(missing)
    assert all(b.code == 'unavailable' for b in readiness.blockers)


def test_non_pharmacy_not_applicable_requires_explicit_authorization():
    runs = complete_specialists()
    runs[0] = specialist('imaging', 'not_applicable')
    denied = assess_chair_readiness(runs, [], [])
    assert not denied.final_ready and denied.blockers[0].code == 'unauthorized_not_applicable'
    allowed = assess_chair_readiness(runs, [], [], authorized_not_applicable=('imaging',))
    assert allowed.final_ready and allowed.authorized_not_applicable_roles == ['imaging']


@pytest.mark.parametrize('defect', ['partial', 'isolated'])
def test_authorized_not_applicable_still_requires_a_complete_handoff(defect):
    runs = complete_specialists()
    runs[0] = specialist('imaging', 'not_applicable', partial=defect == 'partial')
    if defect == 'isolated':
        runs[0].record.isolated_items = [IsolatedItem(stage='imaging', location='assessment/0',
                                                      reason='Synthetic unverified item', submitted_json='{}')]
    readiness = assess_chair_readiness(runs, [], [], authorized_not_applicable=('imaging',))
    assert not readiness.final_ready
    assert [blocker.code for blocker in readiness.blockers] == ['partial_handoff']


def test_pharmacy_na_is_scope_limited_to_no_actual_targets():
    runs = complete_specialists()
    runs[-1] = specialist('oncology_pharmacy', 'not_applicable')
    assert assess_chair_readiness(runs, [], []).final_ready
    target = PharmacyTarget(id='synthetic/0', kind='procedure', context='Synthetic procedure', p_refs=['P0001'])
    readiness = assess_chair_readiness(runs, [target], [])
    assert not readiness.final_ready
    assert {b.code for b in readiness.blockers} == {'unauthorized_not_applicable', 'pharmacy_coverage_missing'}


def test_partial_or_inconsistent_handoff_cannot_become_final():
    runs = complete_specialists()
    runs[0] = specialist('imaging', partial=True)
    readiness = assess_chair_readiness(runs, [], [])
    assert not readiness.final_ready and readiness.blockers[0].code == 'partial_handoff'
    runs = complete_specialists()
    runs[0].record.execution_status = 'failed'
    readiness = assess_chair_readiness(runs, [], [])
    assert {b.code for b in readiness.blockers} == {'inconsistent_record'}


def test_missing_duplicate_and_isolated_handoffs_are_distinct_blockers():
    readiness = assess_chair_readiness(complete_specialists()[:-1], [], [])
    assert not readiness.final_ready and readiness.blockers[0].code == 'missing_record'
    runs = [*complete_specialists(), specialist('imaging')]
    readiness = assess_chair_readiness(runs, [], [])
    assert not readiness.final_ready and readiness.blockers[0].code == 'duplicate_record'
    runs = complete_specialists()
    runs[0].record.isolated_items = [IsolatedItem(stage='imaging', location='assessment/0',
                                                  reason='Synthetic unverified item', submitted_json='{}')]
    readiness = assess_chair_readiness(runs, [], [])
    assert not readiness.final_ready and readiness.blockers[0].code == 'partial_handoff'


def test_failed_pharmacy_with_actual_target_cannot_be_final():
    runs = complete_specialists()
    runs[-1] = specialist('oncology_pharmacy', 'failed')
    runs[-1].opinion = None
    target = PharmacyTarget(id='synthetic/0', kind='procedure', context='Synthetic procedure', p_refs=['P0001'])
    readiness = assess_chair_readiness(runs, [target], [])
    assert not readiness.final_ready
    assert {b.code for b in readiness.blockers} == {'unavailable', 'pharmacy_coverage_missing'}


def test_completed_pharmacy_must_cover_every_actual_target():
    target = PharmacyTarget(id='synthetic/0', kind='procedure', context='Synthetic procedure', p_refs=['P0001'])
    check = PharmacyCheck(target=target.id, status='unreviewed', assessment='Synthetic check', p_refs=['P0001'])
    assert assess_chair_readiness(complete_specialists(), [target], [check]).final_ready
    readiness = assess_chair_readiness(complete_specialists(), [target], [])
    assert not readiness.final_ready and readiness.blockers[0].code == 'pharmacy_coverage_missing'


def test_unauthorized_all_na_run_is_provisional_and_not_complete(tmp_path):
    replies = {role: [{'applicability': 'not_applicable', 'limitations': ['Synthetic NA reason'],
                       'specialty_details': {}}] for role in ClinicalRoles}
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=ScriptedProvider(replies))
    assert result.report.status == 'incomplete' and result.report.decision is None
    assert result.report.synthesis_mode == 'provisional'
    assert not result.report.chair_readiness.final_ready
    assert not result.report.clinical_approval
    contexts = [ctx for stage, _, ctx, _ in ScriptedProvider(replies).requests]
    assert contexts == []
    chair = read(result, 'roles/orchestrator/request_1.json')['prompt']
    assert 'provisional' in chair and 'missing_opinions' in chair


def test_authorized_na_can_pass_final_gate_without_changing_clinical_approval(tmp_path):
    replies = {role: [{'applicability': 'not_applicable', 'limitations': ['Synthetic NA reason'],
                       'specialty_details': {}}] for role in ClinicalRoles}
    result = run_mdt(PATIENT, config(authorized_not_applicable_roles=list(ClinicalRoles[:-1])),
                     output_root=tmp_path, provider=ScriptedProvider(replies))
    assert result.report.chair_readiness.final_ready
    assert result.report.synthesis_mode == 'final'
    assert result.report.status == 'complete' and result.report.decision is not None
    assert not result.report.clinical_approval


def test_direct_final_chair_and_finalize_fail_closed_without_readiness(tmp_path):
    provider = ScriptedProvider({})
    run = Run(config(), tmp_path, provider, input_bytes=PATIENT, clinical_as_of=None, knowledge_cutoff=None)
    with pytest.raises(OutputValidationError, match='Readiness'):
        run.chair(Preparation(), synthesis_mode='final')
    assert provider.requests == []
    result = run.finalize(Preparation(), None, None)
    assert result.report.status == 'incomplete' and result.report.decision is None
    assert any('Readiness' in limitation for limitation in result.report.limitations)


def test_final_only_mode_blocks_chair_and_audit_before_dispatch(tmp_path):
    replies = {'imaging': [None, None]}
    provider = ScriptedProvider(replies)
    result = run_mdt(PATIENT, config(allow_provisional_synthesis=False), output_root=tmp_path, provider=provider)
    stages = [stage for stage, *_ in provider.requests]
    assert 'orchestrator' not in stages and 'evidence_auditor' not in stages
    assert result.report.synthesis_mode == 'not_run' and result.report.decision is None
    assert read(result, 'roles/orchestrator/record.json')['execution_status'] == 'not_attempted'
    assert result.report.status == 'incomplete'


def test_provisional_mode_retains_missing_opinion_snapshot_without_final_decision(tmp_path):
    provider = ScriptedProvider({'imaging': [None, None]})
    result = run_mdt(PATIENT, config(allow_provisional_synthesis=True), output_root=tmp_path, provider=provider)
    context = next(ctx for stage, _, ctx, _ in provider.requests if stage == 'orchestrator')
    assert context['synthesis_mode'] == 'provisional'
    assert context['missing_opinions'] == [{'role': 'imaging', 'execution_status': 'failed'}]
    assert result.report.synthesis_mode == 'provisional' and result.report.decision is None
    assert result.report.review_status == 'reviewed'
