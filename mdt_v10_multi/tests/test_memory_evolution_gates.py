"""Offline V10.2 gates. All provider replies in this file are test fixtures."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from mdt_v10 import http
from mdt_v10.models import EvidenceItem
from mdt_v10_multi import pipeline
from mdt_v10_multi.budget import INPUT_SEPARATOR, KIMI_PRO, KIMI_TOOL_INSTRUCTION, MINIMAX_M4, MultiConfig, StageBoyue
from mdt_v10_multi.memory import evolution, experiment_runner
from mdt_v10_multi.memory.case_rag import build_index, load_index, retrieve
from mdt_v10_multi.memory.cohort import CohortManifest, FrozenEvidence, build_split, read_json, sealed, sha256, write_json
from mdt_v10_multi.memory.estimates import ARMS
from mdt_v10_multi.memory.guardrails import freeze_pack, load_memory_pack, validate_memory_entry_ebm
from mdt_v10_multi.memory.injector import AUDIT_METADATA, CASE_RAG, CHECKLIST, triggered_entries
from mdt_v10_multi.memory.receipts import StudyRun
from mdt_v10_multi.memory.schema import AuditMemoryEntry
from mdt_v10_multi.models import AuditFinding, Preparation
from mdt_v10_multi.pipeline import run_mdt
from mdt_v10_multi.recovery import Repair
from mdt_v10_multi.validation import LocalError, MemoryReferenceError, memory_reference_paths

from test_chair_recovery import recovery as chair_recovery, synthesis
from test_execution import PATIENT, ScriptedProvider, config, read
from workflow_gateway import FIXTURES, WorkflowGateway, envelope, run_fixture

ROOT = Path(__file__).resolve().parents[2]


def entry(role='radiation', memory_id='MEM-RAD-001', **changes):
    return AuditMemoryEntry.model_validate({
        'memory_id': memory_id, 'target_role': role, 'audit_error_category': 'omission',
        'trigger_pattern': {'clinical_tags': [], 'keywords_any': ['synthetic']},
        'check_directive': '核对历史照射记录与适用区室。',
        'evidence_requirement': '查阅指南并核验适用情境。',
        'source_lineage': {'distilled_from_split': 'DEV_EVOLUTION', 'supporting_run_hashes': ['a' * 64],
                           'supporting_finding_count': 1, 'ebm_guardrail_passed': True},
        **changes,
    })


def make_pack(path, hashes=('b' * 64,), entries=None):
    pack = freeze_pack(pack_version='offline-gate', evolution_round=1, parent_pack_sha256=None,
                       dev_case_sha256s=list(hashes), entries=[entry()] if entries is None else entries)
    write_json(path, pack)
    return pack


@pytest.fixture
def cohort(tmp_path):
    # Use three existing repository fixtures verbatim; no case generation in the study path.
    sources = (PATIENT, (FIXTURES / 'patient.txt').read_bytes(),
               (ROOT / 'mdt_v10/tests/fixtures/synthetic_case.txt').read_bytes())
    directory = tmp_path / 'cases'
    directory.mkdir()
    for i, contents in enumerate(sources):
        (directory / f'source{i}.txt').write_bytes(contents)
    manifest = build_split(directory, seed=42)
    path = tmp_path / 'cohort.json'
    write_json(path, manifest)
    return directory, path, manifest, sources


def test_gate1_split_is_disjoint_and_index_reads_dev_only(tmp_path, cohort):
    directory, path, manifest, sources = cohort
    assert manifest == build_split(directory, seed=42)
    assert {case.input_sha256 for case in manifest.cases} == {sha256(data) for data in sources}
    dev, val, held = [manifest.select(split)[0] for split in ('DEV_EVOLUTION', 'VAL_GATE', 'TEST_HELD_OUT')]
    invalid = manifest.model_dump()
    invalid['cases'][0]['patient_sha256'] = invalid['cases'][1]['patient_sha256'] = 'a' * 64
    with pytest.raises(ValidationError, match='patient appears'):
        CohortManifest.model_validate(invalid)
    invalid['cases'][1]['input_sha256'] = invalid['cases'][0]['input_sha256']
    with pytest.raises(ValidationError, match='duplicate input_sha256'):
        CohortManifest.model_validate(invalid)

    index_path = tmp_path / 'rag.json'
    write_json(index_path, build_index(path, directory))
    index, frozen = load_index(index_path)
    query = (directory / held.source).read_text()
    (directory / held.source).unlink()
    (directory / val.source).unlink()
    assert [key for key, _ in retrieve(index, frozen, query, held.input_sha256)] == [dev.input_sha256]
    assert retrieve(index, frozen, query, dev.input_sha256) == []
    bad_index = sealed(type(index), 'index_sha256', **{
        **index.model_dump(exclude={'index_sha256'}), 'dev_case_sha256s': [held.input_sha256]})
    write_json(index_path, bad_index)
    with pytest.raises(RuntimeError, match='DEV_EVOLUTION'):
        load_index(index_path)


def test_gate1_pack_tamper_mutability_and_case_overlap(tmp_path):
    file = tmp_path / 'pack.json'
    pack = make_pack(file, hashes=[sha256(PATIENT)])
    assert load_memory_pack(file) == pack
    with pytest.raises(RuntimeError, match='DEV_EVOLUTION'):
        load_memory_pack(file, [sha256(PATIENT)])
    with pytest.raises(RuntimeError, match='DEV_EVOLUTION'):
        run_mdt(PATIENT, config(memory_mode='audit_memory', memory_pack=file), output_root=tmp_path,
                provider=ScriptedProvider())
    result = run_mdt(PATIENT, config(memory_mode='audit_memory', memory_pack=file, allow_dev_case=True),
                     output_root=tmp_path, provider=ScriptedProvider())
    assert read(result, 'execution.json')['memory_pack_sha256'] == pack.pack_sha256
    original = file.read_text()
    file.write_text(original.replace('核对历史', '核查历史'))
    with pytest.raises(RuntimeError, match='SHA-256 mismatch'):
        load_memory_pack(file)
    write_json(file, pack.model_copy(update={'frozen': False}))
    with pytest.raises(RuntimeError, match='must be frozen'):
        load_memory_pack(file)


@pytest.mark.parametrize('text', [
    '核对 2026-12-18 用药。', '核对住院号 270321 记录。', '患者姓名：张三。',
    '核查 case_17 与 P0008。', '按 E0032 核对。', '建议采用某具体方案。',
    '推荐首选该方案。', '应当给予该药。', '报告有效率和中位OS。',
])
def test_gate2_guardrails_block_sensitive_or_prescriptive_text(text):
    with pytest.raises(RuntimeError):
        validate_memory_entry_ebm(entry(check_directive=text))
    with pytest.raises(RuntimeError):
        validate_memory_entry_ebm(entry(evidence_requirement=text))


def test_gate2_trigger_scores_and_obeys_role_even_when_all_match(tmp_path):
    patient = PATIENT.decode('utf-8')
    lower = entry(memory_id='MEM-RAD-002')
    higher = entry(memory_id='MEM-RAD-003', source_lineage={
        **lower.source_lineage.model_dump(), 'supporting_finding_count': 3})
    pack = make_pack(tmp_path / 'pack.json', entries=[lower, higher, entry('oncology_pharmacy', 'MEM-PHARM-001')])
    assert [row.memory_id for row in triggered_entries(pack, 'radiation', patient, 2)] == [
        'MEM-RAD-003', 'MEM-RAD-002']
    assert [row.memory_id for row in triggered_entries(pack, 'oncology_pharmacy', patient, 5)] == ['MEM-PHARM-001']
    assert not triggered_entries(pack, 'imaging', patient, 5)
    assert not triggered_entries(pack, 'radiation', '', 5)


def test_gate2_memory_reference_quarantines_whole_submission_even_with_another_error(tmp_path):
    raw = {'assessment': [{'statement': 'As supported by MEM-IMG-001.', 'p_refs': ['MEM-IMG-001'],
                           'e_refs': ['E9999']}, {'statement': 'Independent opinion.', 'p_refs': ['P0001']}]}
    assert memory_reference_paths(raw) == [('assessment', 0, 'statement'), ('assessment', 0, 'p_refs', 0)]
    pack = tmp_path / 'pack.json'
    make_pack(pack, entries=[entry('imaging', 'MEM-IMG-001')])
    provider = ScriptedProvider({'imaging': [raw, raw]})
    result = run_mdt(PATIENT, config(memory_mode='audit_memory', memory_pack=pack), output_root=tmp_path,
                     provider=provider)
    ledger = read(result, 'execution.json')
    assert ledger['memory_ebm_violation_count'] == 2
    recovery = read(result, 'roles/imaging/recovery.json')
    assert recovery['original_candidate'] == raw
    assert all(row['category'] == 'memory_ebm_violation' for row in recovery['memory_ebm_violations'])
    assert result.report.specialists[0].opinion is None
    assert result.report.specialists[1].opinion is not None
    imaging = [row for row in provider.requests if row[0] == 'imaging']
    assert len(imaging) == 2 and imaging[0][2][CHECKLIST] == imaging[1][2][CHECKLIST]
    assert not any(CHECKLIST in context for stage, _, context, _ in provider.requests if stage != 'imaging')


def test_gate2_wrong_auditor_memory_id_fails_and_retry_keeps_request_scope(tmp_path):
    path = tmp_path / 'pack.json'
    make_pack(path)
    replies = [
        {'findings': [sample_finding('minor').model_dump(mode='json')], 'memory_overtriggered_ids': ['MEM-CHAIR-009']},
        {'edit_1': ['MEM-RAD-001']},
    ]
    gateway = ScriptedProvider({'evidence_auditor': replies})
    result = run_mdt(PATIENT, config(memory_mode='audit_memory', memory_pack=path), output_root=tmp_path,
                     provider=gateway)
    calls = [row for row in gateway.requests if row[0] == 'evidence_auditor']
    assert len(calls) == 2 and calls[0][2][AUDIT_METADATA] == calls[1][2][AUDIT_METADATA]
    assert calls[0][2][AUDIT_METADATA][0]['memory_id'] == 'MEM-RAD-001'
    data = read(result, 'execution.json')
    assert data['memory_overtrigger_count'] == 1
    assert data['memory_trigger_count'] == 1


def test_gate2_cannot_cite_memory_in_prerequisites_or_malformed_field_repairs():
    raw = synthesis()
    raw['actions'][0]['prerequisites'] = ['按 MEM-CHAIR-001 核对检查。']
    recovery = chair_recovery()
    with pytest.raises(MemoryReferenceError):
        recovery.submit(raw)
    assert recovery.memory_violations[0]['paths'] == [['actions', 0, 'prerequisites', 0]]
    raw = synthesis()
    raw['overall_assessment']['statement'] = None
    with pytest.raises(LocalError):
        recovery.submit(raw)
    key = next(f'edit_{i}' for i, issue in enumerate(recovery.repair.issues, 1)
               if issue.path == ('overall_assessment', 'statement'))
    with pytest.raises(MemoryReferenceError):
        recovery.submit({key: ['以 MEM-CHAIR-001 为依据。']}, repair=recovery.repair)
    assert recovery.memory_violations[-1]['paths'] == [[key, 0]]


def test_gate3_missing_pack_or_adapter_has_no_fallback(tmp_path):
    provider = ScriptedProvider()
    with pytest.raises(RuntimeError, match='requires --memory-pack'):
        run_mdt(PATIENT, config(memory_mode='audit_memory'), output_root=tmp_path, provider=provider)
    assert provider.requests == []
    for distiller, replay in ((None, lambda: None), (lambda: None, None)):
        with pytest.raises(RuntimeError, match='distiller_fn and val_replay_fn'):
            evolution.run_round(round_number=1, out=tmp_path, distiller_fn=distiller, val_replay_fn=replay)


def test_gate3_gateway_failure_aborts_memory_run(monkeypatch, tmp_path):
    pack = tmp_path / 'memory.json'
    make_pack(pack)
    settings = MultiConfig(memory_mode='audit_memory', memory_pack=pack, max_transport_retries=0,
                           api_base='https://offline.invalid/v1')
    sent = []

    def unreachable(method, url, **kwargs):
        sent.append(kwargs['json'])
        raise httpx.ConnectError('offline fixture')

    monkeypatch.setattr(http, 'request', unreachable)
    with pytest.raises(RuntimeError, match='Boyue failed at prepare'):
        run_mdt(PATIENT, settings, output_root=tmp_path, provider=StageBoyue(settings, api_key='fixture'))
    execution, = tmp_path.glob('*/execution.json')
    data = json.loads(execution.read_text())
    assert len(sent) == 1 and sent[0]['model'] == MINIMAX_M4
    assert data['status'] == 'failed' and data['memory_mode'] == 'audit_memory'
    assert not (execution.parent / 'report.json').exists()


@pytest.mark.parametrize(('main_model', 'auditor_model'), [(MINIMAX_M4, KIMI_PRO), (KIMI_PRO, MINIMAX_M4)])
def test_auditor_override_changes_only_audit_stages_and_retains_kimi_tool_contract(main_model, auditor_model):
    settings = MultiConfig(model_name=main_model, auditor_model_name=auditor_model, temperature=0)
    assert settings.temperature == (0.7 if main_model == MINIMAX_M4 else 1.0)
    adapter = StageBoyue(settings, api_key='fixture')
    for stage in ('prepare', 'orchestrator', 'evidence_auditor', 'revise', 're_review'):
        adapter.stage = stage
        prompt = adapter.prepare_request_prompt('fixture')
        body = adapter._body(Preparation, prompt)
        assert body['model'] == (auditor_model if stage in {'evidence_auditor', 're_review'} else main_model)
        if body['model'] == KIMI_PRO:
            assert body['temperature'] == 1 and body['tool_choice'] == 'auto'
            assert prompt.startswith(KIMI_TOOL_INSTRUCTION)
        else:
            assert body['temperature'] == 0.7 and body['reasoning_effort'] == 'low'
            assert body['tool_choice'] == {'type': 'function', 'function': {'name': body['tools'][0]['function']['name']}}
            assert prompt == 'fixture'


@pytest.mark.parametrize('wrong_stage', ['evidence_auditor', 're_review'])
def test_gate3_minimax_auditor_rejects_a_reply_routed_to_the_kimi_main_model(tmp_path, monkeypatch, wrong_stage):
    def wrong_model(stage, number, body, context, value):
        if stage == wrong_stage:
            assert body['model'] == MINIMAX_M4 and body['temperature'] == 0.7
            return envelope({**body, 'model': KIMI_PRO}, value, 42)

    WorkflowGateway(monkeypatch, wrong_model)
    settings = MultiConfig(model_name=KIMI_PRO, auditor_model_name=MINIMAX_M4, max_transport_retries=0,
                           api_base='https://workflow.invalid/v1', chair_interface='legacy', upstream_interface='legacy',
                           active_evidence=False, external_tools=[], guideline_manifest=str(FIXTURES / 'manifest.json'))
    with pytest.raises(RuntimeError, match=f'Boyue failed at {wrong_stage}'):
        run_fixture(tmp_path, settings=settings)
    ledger, = tmp_path.glob('*/execution.json')
    assert read_json(ledger)['status'] == 'failed' and not (ledger.parent / 'report.json').exists()


def test_gate4_empty_actual_defect_extraction_stops_before_distillation(tmp_path, cohort, monkeypatch):
    directory, path, manifest, _ = cohort
    endpoint = OfflineStudyGateway(monkeypatch)
    case, = manifest.select('DEV_EVOLUTION')
    evidence = tmp_path / 'evidence'
    snapshot = frozen_evidence(evidence, case)
    dev_runs = tmp_path / 'dev'
    baseline = experiment_runner.run_job(dev_runs / case.case_id, case=case,
                                         patient=(directory / case.source).read_bytes(), snapshot=snapshot,
                                         config=experiment_runner.study_config())
    assert baseline.initial_review.material_findings == []
    posts = len(endpoint.bodies)
    never = lambda *a, **k: pytest.fail('No model or replay may run for an empty defect pool')
    result = evolution.run_round(round_number=1, out=tmp_path, manifest=path, case_dir=directory,
                                 evidence_dir=evidence, dev_runs=dev_runs, val_baseline=tmp_path / 'unused-val',
                                 distiller_fn=never, val_replay_fn=never)
    assert result['status'] == 'NO_MATERIAL_FINDINGS'
    assert json.loads((tmp_path / 'round_1/round_result.json').read_text()) == result
    assert not (tmp_path / 'round_1/candidate_memory_pack.json').exists()
    assert evolution.main(['verify-memory-run', '--strict', '--root', str(tmp_path / 'round_1')]) == 0
    assert len(endpoint.bodies) == posts


def sample_finding(severity):
    return AuditFinding(severity=severity, category='omission', target='report', description=f'fixture {severity}',
                        required_change='check the fixture source', repairable_with_current_sources=True)


def gate_case(*, prompt, major, critical, violations=0, triggers=True):
    findings = [sample_finding('major')] * major + [sample_finding('critical')] * critical
    review = SimpleNamespace(material_findings=findings)
    ids = ['MEM-RAD-001'] if triggers else []
    return SimpleNamespace(case=SimpleNamespace(case_id='val-1'), findings=findings, completed_posts={prompt},
                           selected_review=review, initial_review=review, roles={
                               'radiation': {'injected': ids, 'record': {'stage': 'radiation'}}},
                           initial_role_prompts={'radiation': prompt}, overtrigger_assessed=True,
                           injected=set(ids), overtriggered=set(), violations=violations, strict_complete=True,
                           execution={'elapsed_seconds': 50, 'stages': [], 'source_sha256': 'a',
                                      'evidence_snapshot_sha256': 'b', 'configuration': {}}, calls=[], real_api_calls=9)


@pytest.mark.parametrize(('critical', 'violations', 'reason'), [
    (1, 0, 'CRITICAL_TOTAL_INCREASED'), (0, 1, 'MEMORY_EBM_VIOLATION'),
])
def test_gate4_rolls_back_even_when_major_defects_improve(critical, violations, reason):
    baseline = gate_case(prompt='base', major=1, critical=0, triggers=False)
    replay = gate_case(prompt='changed', major=0, critical=critical, violations=violations)
    result = evolution.regression_gate([baseline], [replay], {'omission'})
    assert result['status'] == 'REJECTED' and reason in result['reasons']
    assert 'promoted_pack_sha256' not in result


def test_gate4_detects_unchanged_prompt_and_critical_replacement_at_equal_totals():
    baseline = gate_case(prompt='same', major=1, critical=1, triggers=False)
    replay = gate_case(prompt='changed', major=0, critical=1)
    replay.initial_role_prompts['radiation'] = 'same'
    replay.findings[0] = replay.findings[0].model_copy(update={'target': 'actions[0]', 'description': 'different critical defect'})
    result = evolution.regression_gate([baseline], [replay], {'omission'})
    assert result['status'] == 'REJECTED'
    assert any(reason.endswith('UNCHANGED_OR_UNVERIFIED_PROMPT') for reason in result['reasons'])
    assert any(reason.endswith('NEW_CRITICAL_FINDING') for reason in result['reasons'])
    assert 'CRITICAL_TOTAL_INCREASED' not in result['reasons']


def test_gate4_same_critical_target_rephrasing_does_not_false_reject():
    baseline = gate_case(prompt='base', major=1, critical=1, triggers=False)
    replay = gate_case(prompt='changed', major=0, critical=1)
    replay.findings[0] = replay.findings[0].model_copy(update={'description': 'rephrased wording of same defect'})
    result = evolution.regression_gate([baseline], [replay], {'omission'})
    assert result['status'] == 'PROMOTED'
    assert not result['reasons']


def test_gate4_inherited_trigger_cannot_promote_an_unseen_new_entry():
    baseline = gate_case(prompt='baseline', major=2, critical=0, triggers=False)
    replay = gate_case(prompt='candidate', major=1, critical=0)
    result = evolution.regression_gate([baseline], [replay], {'omission'}, new_memory_ids={'MEM-RAD-002'})
    assert result['status'] == 'REJECTED' and result['reasons'] == ['NO_NEW_MEMORY_TRIGGERED']


class OfflineStudyGateway:
    def __init__(self, monkeypatch, *, material=False, introduce_critical=False, force_audit_repair=False,
                 fail_blind=False):
        self.bodies = []
        self.material = material
        self.introduce_critical = introduce_critical
        self.force_audit_repair = force_audit_repair
        self.fail_blind = fail_blind
        monkeypatch.setenv('BOYU_API_BASE', 'https://boyue.example.net/v1')
        monkeypatch.setenv('BOYU_API_KEY', 'fixture')
        monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(self.handle))

    def handle(self, request):
        body = json.loads(request.content)
        assert body['model'] == MINIMAX_M4 and body['temperature'] == 0.7
        tool = body['tools'][0]['function']
        self.bodies.append(body)
        stage = tool['name'].split('_', 1)[0]
        context = json.JSONDecoder().raw_decode(body['messages'][1]['content'])[0]
        props = tool['parameters']['properties']
        statement = {'statement': '受试例的专科判断需要复核记录。', 'p_refs': ['P0001']}
        if stage == 'DistilledChecklist':
            candidate = entry(trigger_pattern={'clinical_tags': [], 'keywords_any': ['synthetic']})
            keep = {'trigger_pattern', 'check_directive', 'evidence_requirement'}
            candidate = candidate.model_dump(mode='json', include=keep)
            value = {'entries': [candidate, {**candidate, 'check_directive': '应当给予具体方案。'}]}
        elif stage == 'FieldCorrections' and self.force_audit_repair:
            key, = props
            value = {key: 'minor'}
        elif stage == 'LocalRevision':
            finding = context['findings'][0]
            value = {'edits': [{'target': finding['target'], 'finding_ids': [finding['finding_id']],
                               'changes': {'statement': '本例应补核患者功能记录。'}}]}
        elif stage == 'Preparation':
            value = {'patient_findings': [], 'actual_medications': [], 'evidence_tasks': [], 'decision_gaps': [],
                     'limitations': ['当前资料有待核对。'], 'medication_coverage': 'no_relevant_exposure'}
        elif stage == 'ChairSynthesis':
            value = {'overall_assessment': statement, 'specialist_dispositions': [
                {'judgment_key': row['judgment_key'], 'disposition': 'conditional',
                 'rationale': '仍需按病例核对该专科意见。', 'p_refs': ['P0001']}
                for row in context.get('independent_judgments', [])],
                     'actions': [], 'unresolved_issues': [], 'no_action_reason': '现有记录不足以提出可实施行动。'}
        elif stage == 'PharmacyAssessment':
            value = {'applicability': 'applicable', 'specialty_details': {
                'medication_coverage': {'status': 'no_relevant_exposure', **statement},
                'reconciled_medications': [], 'checks': []}}
        elif 'AuditorOutput' in stage or 'ReReviewOutput' in stage:
            value = {'findings': []}
            monitored = 'memory_overtriggered_ids' in props
            if monitored:
                value['memory_overtriggered_ids'] = []
            workflow = 'upstream_opinions' in context
            if not workflow and self.fail_blind:
                return httpx.Response(503)
            if workflow and self.force_audit_repair:
                finding = sample_finding('minor').model_dump(mode='json')
                value['findings'].append({**finding, 'severity': 'invalid'})
            if self.material and workflow and (not monitored or self.introduce_critical):
                severity = 'critical' if monitored else 'major'
                finding = sample_finding(severity).model_dump(mode='json')
                finding['target'] = context['draft']['current_status'][0]['target_id']
                finding['p_refs'] = ['P0001']
                value['findings'].append(finding)
        else:
            value = {'applicability': 'applicable', 'assessment': [statement]}
            for field, result in {'specialty_details': {}, 'proposed_actions': [], 'decision_gaps': [],
                                  'patient_findings': []}.items():
                if field in props:
                    value[field] = result
            if stage == 'OncologyAssessment':
                response = next((row for row in context['patient_spans'] if '虚构胸部随访' in row['text']), None)
                if response is not None:
                    refs = [response['id']]
                    value['specialty_details']['episodes'] = [
                        {'p_refs': refs, 'responses': [{'statement': response['text'], 'p_refs': refs}]}]
        return envelope(body, value, len(self.bodies))


def frozen_evidence(root, case):
    evidence = (FIXTURES / 'evidence.txt').read_text()
    snapshot = sealed(FrozenEvidence, 'snapshot_sha256', input_sha256=case.input_sha256, evidence=[
        EvidenceItem(id='E0001', source_type='guideline', title='Offline evidence fixture',
                     locator='fixture', excerpt=evidence, retrieved_at='2031-04-04',
                     content_sha256=sha256(evidence.encode('utf-8')))])
    write_json(root / f'{case.input_sha256}.json', snapshot)
    return snapshot


def configured_round(tmp_path, cohort):
    directory, path, manifest, _ = cohort
    evidence_dir = tmp_path / 'evidence'
    for case in manifest.cases:
        frozen_evidence(evidence_dir, case)
    runs = []
    for split in ('DEV_EVOLUTION', 'VAL_GATE'):
        case, = manifest.select(split)
        patient = (directory / case.source).read_bytes()
        snapshot = evolution.study_cases(manifest, split, directory, evidence_dir)[0][2]
        root = tmp_path / split
        run = experiment_runner.run_job(root / case.case_id, case=case, patient=patient, snapshot=snapshot,
                                        config=experiment_runner.study_config())
        assert run.initial_review.material_findings and run.strict_complete
        runs.append(root)
    out = tmp_path / 'evolution'
    result = evolution.run_round(round_number=1, out=out, manifest=path, case_dir=directory,
                                 evidence_dir=evidence_dir, dev_runs=runs[0], val_baseline=runs[1],
                                 distiller_fn=evolution.ProviderDistiller(out / 'round_1'),
                                 val_replay_fn=evolution.real_val_replay)
    round_dir = out / 'round_1'
    assert evolution.main(['verify-memory-run', '--strict', '--root', str(round_dir)]) == 0
    return round_dir, evidence_dir, result


def test_gate4_round_rejects_new_critical_and_never_writes_promoted_pack(tmp_path, cohort, monkeypatch):
    OfflineStudyGateway(monkeypatch, material=True, introduce_critical=True)
    round_dir, _, result = configured_round(tmp_path, cohort)
    assert result['status'] == 'REJECTED' and 'CRITICAL_TOTAL_INCREASED' in result['reasons']
    assert (round_dir / 'candidate_memory_pack.json').is_file()
    assert not (round_dir / 'promoted_memory_pack.json').exists()


def test_gate5_full_five_arm_cli_resume_and_strict_verification(tmp_path, cohort, monkeypatch):
    directory, path, manifest, _ = cohort
    held, = manifest.select('TEST_HELD_OUT')
    patient = (directory / held.source).read_bytes()
    endpoint = OfflineStudyGateway(monkeypatch, material=True)
    round_dir, evidence_dir, result = configured_round(tmp_path, cohort)
    assert result['status'] == 'PROMOTED'
    assert len(json.loads((round_dir / 'rejected_entries.json').read_bytes())) == 1
    snapshot = evolution.study_cases(manifest, 'TEST_HELD_OUT', directory, evidence_dir)[0][2]
    pack_path = round_dir / 'promoted_memory_pack.json'
    pack = load_memory_pack(pack_path)
    endpoint.material = False
    prior_requests = len(endpoint.bodies)
    index = tmp_path / 'index.json'
    write_json(index, build_index(path, directory))
    output = tmp_path / 'study'
    args = ['--manifest', str(path), '--case-dir', str(directory), '--evidence-dir', str(evidence_dir),
            '--memory-pack', str(pack_path), '--case-rag-index', str(index), '--out', str(output)]
    assert experiment_runner.main(args) == 0
    assert experiment_runner.main([*args, '--resume']) == 0
    requests = len(endpoint.bodies)
    study_bodies = endpoint.bodies[prior_requests:]
    assert len(study_bodies) > 5 and len({body['model'] for body in study_bodies}) == 1
    for body in study_bodies:
        context = json.JSONDecoder().raw_decode(body['messages'][1]['content'])[0]
        assert context['patient_spans'] and context['evidence'][0]['id'] == 'E0001'
    assert sum(CHECKLIST in json.loads(body['messages'][1]['content']) for body in study_bodies) == 1
    assert any(CASE_RAG in json.loads(body['messages'][1]['content']) for body in study_bodies)
    assert evolution.main(['verify-memory-run', '--strict', '--root', str(output)]) == 0
    assert len(endpoint.bodies) == requests
    one, = (output / held.case_id / ARMS[4]).glob('*/execution.json')
    ledger = json.loads(one.read_text())
    for key, value in (('model_name', KIMI_PRO), ('memory_pack_sha256', '2' * 64), ('silent_fallback', True)):
        write_json(one, {**ledger, key: value})
        with pytest.raises(RuntimeError):
            evolution.main(['verify-memory-run', '--strict', '--root', str(output)])
    write_json(one, {**ledger, 'model_calls': [{**row, 'transport_attempts': []} for row in ledger['model_calls']]})
    with pytest.raises(RuntimeError, match='physical API'):
        StudyRun(one.parent, case=held, patient=patient, snapshot=snapshot, memory_mode='audit_memory', pack=pack,
                 max_transport_retries=6)


def test_gate5_val_replay_paths_require_a_changed_prompt_and_real_wire_receipts(tmp_path, cohort, monkeypatch):
    directory, _, manifest, _ = cohort
    endpoint = OfflineStudyGateway(monkeypatch)
    case, = manifest.select('VAL_GATE')
    dev, = manifest.select('DEV_EVOLUTION')
    patient = (directory / case.source).read_bytes()
    snapshot = frozen_evidence(tmp_path, case)
    pack_path = tmp_path / 'pack.json'
    pack = make_pack(pack_path, hashes=[dev.input_sha256], entries=[
        entry(trigger_pattern={'clinical_tags': [], 'keywords_any': [patient.decode().splitlines()[0][:9]]})])
    baseline = experiment_runner.run_job(tmp_path / 'base', case=case, patient=patient, snapshot=snapshot,
                                         config=experiment_runner.study_config())
    replay = evolution.real_val_replay(tmp_path / 'replay', case=case, patient=patient, snapshot=snapshot,
                                       pack_path=pack_path, pack=pack)
    assert baseline.initial_role_prompts['radiation'] != replay.initial_role_prompts['radiation']
    assert baseline.real_api_calls > 0 and replay.real_api_calls > 0 and endpoint.bodies
    assert replay.injected == {'MEM-RAD-001'}
    # Identical empty audit findings cannot cause promotion merely because requests differ.
    assert evolution.regression_gate([baseline], [replay], {'omission'})['reasons'] == ['NO_MAJOR_IMPROVEMENT']


def test_gate5_checks_episode_labels_and_each_audit_repair_snapshot(tmp_path, cohort, monkeypatch):
    directory, _, manifest, _ = cohort
    patient = (FIXTURES / 'patient.txt').read_bytes()
    case = next(case for case in manifest.cases if case.input_sha256 == sha256(patient))
    snapshot = frozen_evidence(tmp_path, case)
    OfflineStudyGateway(monkeypatch, force_audit_repair=True)
    baseline = experiment_runner.run_job(tmp_path / 'valid', case=case, patient=patient, snapshot=snapshot,
                                         config=experiment_runner.study_config())
    view = baseline.requests['roles/evidence_auditor'][1]
    oncology = next(record for record in view['upstream_opinions'] if record['role'] == 'primary_oncology')
    assert oncology['opinion']['specialty_details']['episodes'][0]['responses'][0]['source_id'].startswith('S')
    assert baseline.initial_review.findings[0].severity == 'minor'
    original = Repair.prompt

    def changed_view(self, original_prompt):
        prompt = original(self, original_prompt)
        instruction, _, body = prompt.partition(INPUT_SEPARATOR)
        visible, end = json.JSONDecoder().raw_decode(body)
        visible['draft']['current_status'][0]['statement'] = 'Different text presented only to the repair call.'
        return instruction + INPUT_SEPARATOR + json.dumps(visible, ensure_ascii=False) + body[end:]

    monkeypatch.setattr(Repair, 'prompt', changed_view)
    with pytest.raises(RuntimeError, match='different request snapshot'):
        experiment_runner.run_job(tmp_path / 'tampered', case=case, patient=patient, snapshot=snapshot,
                                  config=experiment_runner.study_config())


def test_gate5_resume_stops_after_an_observed_single_model_post(tmp_path, cohort, monkeypatch):
    directory, _, manifest, _ = cohort
    case, = manifest.select('TEST_HELD_OUT')
    patient = (directory / case.source).read_bytes()
    snapshot = frozen_evidence(tmp_path, case)
    endpoint = OfflineStudyGateway(monkeypatch, fail_blind=True)
    kwargs = dict(case=case, patient=patient, snapshot=snapshot,
                  config=experiment_runner.study_config(disable_auditor=True), single=True, blind=True)
    with pytest.raises(RuntimeError, match='Boyue failed'):
        experiment_runner.run_job(tmp_path / 'arm0', **kwargs)
    posts = len(endpoint.bodies)
    endpoint.fail_blind = False
    with pytest.raises(RuntimeError, match='previous attempt.*observed or uncertain POSTs'):
        experiment_runner.run_job(tmp_path / 'arm0', resume=True, **kwargs)
    assert posts == len(endpoint.bodies) == 2


def test_gate5_revision_post_must_use_the_actual_prior_audit_findings(tmp_path, cohort, monkeypatch):
    directory, _, manifest, _ = cohort
    case, = manifest.select('DEV_EVOLUTION')
    patient = (directory / case.source).read_bytes()
    snapshot = frozen_evidence(tmp_path, case)
    OfflineStudyGateway(monkeypatch, material=True)
    initial_prompt = pipeline.submission_prompt

    def swap_finding(instruction, payload, stage, refs, recovery, *, focused):
        prompt = initial_prompt(instruction, payload, stage, refs, recovery, focused=focused)
        if stage == 'revise':
            instruction, _, body = prompt.partition(INPUT_SEPARATOR)
            view = json.loads(body)
            view['findings'][0]['required_change'] = 'A different edit from the paired audit.'
            prompt = instruction + INPUT_SEPARATOR + json.dumps(view, ensure_ascii=False)
        return prompt

    monkeypatch.setattr(pipeline, 'submission_prompt', swap_finding)
    with pytest.raises(RuntimeError, match='Revision input differs from its paired audit'):
        experiment_runner.run_job(tmp_path / 'swapped', case=case, patient=patient, snapshot=snapshot,
                                  config=experiment_runner.study_config())


def test_gate5_blind_evaluator_rejects_an_arm_label_in_the_system_prompt(tmp_path, cohort, monkeypatch):
    directory, _, manifest, _ = cohort
    case, = manifest.select('TEST_HELD_OUT')
    patient = (directory / case.source).read_bytes()
    snapshot = frozen_evidence(tmp_path, case)
    OfflineStudyGateway(monkeypatch)
    original = pipeline.submission_prompt
    blind_instruction = (pipeline.PROMPTS / 'blind_audit.md').read_text(encoding='utf-8')

    def labeled(instruction, payload, stage, refs, recovery, *, focused):
        if instruction == blind_instruction:
            instruction = 'Arm 0.\n' + instruction
        return original(instruction, payload, stage, refs, recovery, focused=focused)

    monkeypatch.setattr(pipeline, 'submission_prompt', labeled)
    with pytest.raises(RuntimeError, match='blind evaluator did not use the common prompt'):
        experiment_runner.run_job(tmp_path / 'arm0', case=case, patient=patient, snapshot=snapshot,
                                  config=experiment_runner.study_config(disable_auditor=True), single=True, blind=True)


@pytest.mark.parametrize('invalid_envelope', [False, True])
def test_gate5_counts_the_physical_reply_before_specialist_regeneration(tmp_path, cohort, monkeypatch, invalid_envelope):
    directory, _, manifest, _ = cohort
    case, = manifest.select('VAL_GATE')
    patient = (directory / case.source).read_bytes()
    snapshot = frozen_evidence(tmp_path, case)
    gateway = OfflineStudyGateway(monkeypatch)
    handle = gateway.handle
    truncated = False

    def truncate_first_imaging(request):
        nonlocal truncated
        body = json.loads(request.content)
        if not truncated and body['tools'][0]['function']['name'] == 'ImagingAssessment':
            truncated = True
            gateway.bodies.append(body)
            if invalid_envelope:
                return httpx.Response(200, content=b'invalid response body')
            return envelope(body, {}, len(gateway.bodies), finish='length', raw='{"assessment":[')
        return handle(request)

    monkeypatch.setattr(gateway, 'handle', truncate_first_imaging)
    checked = experiment_runner.run_job(tmp_path / 'job', case=case, patient=patient, snapshot=snapshot,
                                       config=experiment_runner.study_config())
    assert truncated and checked.strict_complete
    assert checked.real_api_calls == len(gateway.bodies)
    run_dir, = (tmp_path / 'job').glob('*/execution.json')
    ledger = read_json(run_dir)
    first, second = [call for call in ledger['model_calls'] if call['stage'] == 'imaging']
    assert first['provider_receipt_sha256'] and second['operation'] == 'regenerate'
    first.update(transport_status='TRANSPORT_FAILED', transport_attempts=[])
    write_json(run_dir, ledger)
    with pytest.raises(RuntimeError, match='provider replies do not match the completed physical API calls'):
        StudyRun(run_dir.parent, case=case, patient=patient, snapshot=snapshot)


@pytest.mark.parametrize('inject_arm_label', [False, True])
def test_gate5_blind_regeneration_uses_only_the_bound_validation_feedback(tmp_path, cohort, monkeypatch, inject_arm_label):
    directory, _, manifest, _ = cohort
    case, = manifest.select('TEST_HELD_OUT')
    patient = (directory / case.source).read_bytes()
    snapshot = frozen_evidence(tmp_path, case)
    gateway = OfflineStudyGateway(monkeypatch)
    handle = gateway.handle
    truncated = False

    def truncate_first_blind_review(request):
        nonlocal truncated
        body = json.loads(request.content)
        if not truncated and body['tools'][0]['function']['name'] == 'AuditorOutput':
            truncated = True
            gateway.bodies.append(body)
            return envelope(body, {}, len(gateway.bodies), finish='length', raw='{"findings":[')
        return handle(request)

    monkeypatch.setattr(gateway, 'handle', truncate_first_blind_review)
    kwargs = dict(case=case, patient=patient, snapshot=snapshot,
                  config=experiment_runner.study_config(disable_auditor=True), single=True, blind=True)
    if inject_arm_label:
        prepare = StageBoyue.prepare_request_prompt

        def labeled_regeneration(self, prompt):
            prepared = prepare(self, prompt)
            return prepared + '\nArm 0.' if self.stage == 'evidence_auditor' and truncated else prepared

        monkeypatch.setattr(StageBoyue, 'prepare_request_prompt', labeled_regeneration)
        with pytest.raises(RuntimeError, match='blind evaluator regeneration differs'):
            experiment_runner.run_job(tmp_path / 'arm0', **kwargs)
    else:
        run = experiment_runner.run_job(tmp_path / 'arm0', **kwargs)
        assert run.blind_review and run.blind_review.execution.candidate_integrity == 'full'
    assert truncated and len(gateway.bodies) == 3


@pytest.mark.parametrize(('key', 'value'), [('reasoning_effort', 'high'), ('max_tokens', 16000), ('tool_choice', 'auto')])
def test_gate5_distiller_rejects_wire_settings_different_from_the_study(tmp_path, monkeypatch, key, value):
    OfflineStudyGateway(monkeypatch)
    original = StageBoyue._body

    def changed_body(self, model, prompt):
        body = original(self, model, prompt)
        if model is evolution.DistilledChecklist:
            body[key] = value
        return body

    monkeypatch.setattr(StageBoyue, '_body', changed_body)
    clusters = {('radiation', 'omission'): [{'run_hash': 'a' * 64, 'finding': {'description': 'Offline finding'}}]}
    evolution.distill_candidates(clusters, None, evolution.ProviderDistiller(tmp_path), tmp_path)
    with pytest.raises(RuntimeError, match='wire inference settings differ'):
        evolution.verify_distiller(tmp_path, clusters)


@pytest.mark.parametrize(('get_status', 'post_status'), [(200, 200), (503, 200), (200, 429)])
def test_gateway_probe_checks_http_status_even_with_a_valid_response_body(monkeypatch, get_status, post_status):
    from scripts import v10_2_probe_minimax_m4 as gateway_probe

    monkeypatch.setenv('BOYU_API_BASE', 'https://boyue.invalid/v1')
    monkeypatch.setenv('BOYU_API_KEY', 'offline-fixture')
    requests = []

    def handle(request):
        requests.append(request.method)
        if request.method == 'GET':
            return httpx.Response(get_status, json={'data': [{'id': MINIMAX_M4}]})
        body = json.loads(request.content)
        assert body['temperature'] == 0.7 and body['max_tokens'] == 32768 and body['reasoning_effort'] == 'low'
        response = envelope(body, {'result': 'ready'}, 1)
        return httpx.Response(post_status, content=response.content)

    monkeypatch.setattr(httpx, 'HTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    receipt = gateway_probe.probe()
    assert requests == ['GET', 'POST']
    assert receipt['passed'] is (get_status == post_status == 200)


def test_dry_runs_make_zero_provider_calls(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(http, 'request', lambda *args, **kwargs: pytest.fail('dry run dispatched a request'))
    assert evolution.main(['run-round', '--round', '1', '--dry-run', '--out', str(tmp_path)]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['api_calls_made'] == 0 and data['totals']['first_submissions']['calls'] == 1073
    assert data['temperature'] == 0.7
    assert experiment_runner.main(['--dry-run']) == 0
    data = json.loads(capsys.readouterr().out)
    assert data['api_calls_made'] == 0 and data['temperature'] == 0.7


def test_audit_fix_expanded_tags_and_ebm_check_directives():
    from mdt_v10_multi.memory.injector import extract_clinical_tags

    sample = (
        '头颅MRI示多发脑转移伴显著瘤周水肿及中线移位，桥脑受压，已予甘露醇及地塞米松脱水。'
        '外院EGFR基因检测阳性，曾服奥希替尼；KPS 60分，近期有少量瘤卒中出血及抗凝史，原发灶不明。'
    )
    tags = extract_clinical_tags(sample)
    assert {
        'cerebral_edema_mass_effect', 'driver_mutation_context', 'multiple_brain_metastases',
        'eloquent_or_brainstem_lesion', 'unknown_primary_or_unconfirmed_histology',
        'performance_status_context', 'bleeding_or_anticoagulation_risk',
    } <= tags
    validate_memory_entry_ebm(entry(
        check_directive='核查所引文献是否仅报告单臂有效率而缺少中位OS/PFS对照。',
        evidence_requirement='核验权威指南与III期随机对照试验中的生存获益证据。',
    ))


def test_audit_fix_azure_streaming_distiller_and_case_insensitive_model(tmp_path, monkeypatch):
    monkeypatch.setenv('AZURE_RESPONSES_API_BASE', 'https' + '://boyue.example.net/openai/v1/responses')
    monkeypatch.setenv('AZURE_RESPONSES_API_KEY', 'fixture-azure')
    bodies = []

    def handle_azure(request):
        assert str(request.url).endswith('/openai/v1/chat/completions')
        body = json.loads(request.content)
        bodies.append(body)
        tool_name = body['tools'][0]['function']['name']
        candidate = entry(trigger_pattern={'clinical_tags': ['cerebral_edema_mass_effect'], 'keywords_any': ['水肿']})
        payload = {'entries': [candidate.model_dump(mode='json', include={'trigger_pattern', 'check_directive', 'evidence_requirement'})]}
        args = json.dumps(payload, ensure_ascii=False)
        mid = len(args) // 2
        sse = (
            'data: ' + json.dumps({
                'id': 'chatcmpl_azure_001', 'model': 'Kimi-K3.1-Pro',
                'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'call_1', 'type': 'function', 'function': {'name': tool_name, 'arguments': args[:mid]}}]}, 'finish_reason': None}],
            }) + '\n\n'
            'data: ' + json.dumps({
                'id': 'chatcmpl_azure_001', 'model': 'Kimi-K3.1-Pro',
                'choices': [{'index': 0, 'delta': {'tool_calls': [{'index': 0, 'function': {'arguments': args[mid:]}}]}, 'finish_reason': 'tool_calls'}],
            }) + '\n\n'
            'data: ' + json.dumps({
                'id': 'chatcmpl_azure_001', 'model': 'Kimi-K3.1-Pro',
                'choices': [],
                'usage': {'prompt_tokens': 120, 'completion_tokens': 45, 'completion_tokens_details': {'reasoning_tokens': 10}},
            }) + '\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=sse.encode('utf-8'))

    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle_azure))
    cfg = experiment_runner.study_config(provider='azure', model_name=KIMI_PRO, reasoning_effort='low',
                                         request_timeout_seconds=1200, max_transport_retries=2)
    clusters = {('radiation', 'omission'): [{'run_hash': 'a' * 64, 'finding': {'description': 'Offline finding'}}]}
    entries, added = evolution.distill_candidates(clusters, None, evolution.ProviderDistiller(tmp_path, config=cfg), tmp_path)
    assert len(entries) == 1 and len(added) == 1
    posts = evolution.verify_distiller(tmp_path, clusters, config=cfg)
    assert posts == {'chatcmpl_azure_001'}
    assert bodies[0]['max_tokens'] == 32_768 and bodies[0]['reasoning_effort'] == 'low'
    assert bodies[0]['stream'] is True and bodies[0]['stream_options'] == {'include_usage': True}


def test_negation_window_blocks_false_positive_tags_and_keywords(tmp_path):
    from mdt_v10_multi.memory.injector import extract_clinical_tags

    negated_note = (
        '患者否认既往颅脑放疗史，未见明显脑水肿及中线移位，无出血倾向，否认抗凝治疗史，'
        '排除脑膜转移，暂未行开颅手术。头颅MRI未见原发灶。'
    )
    tags = extract_clinical_tags(negated_note)
    assert 'prior_cns_radiation' not in tags
    assert 'cerebral_edema_mass_effect' not in tags
    assert 'bleeding_or_anticoagulation_risk' not in tags
    assert 'leptomeningeal_suspected' not in tags
    assert 'planned_neurosurgery' not in tags
    # '未见原发灶' is itself an affirmative diagnostic gap term and must still trigger.
    assert 'unknown_primary_or_unconfirmed_histology' in tags

    # Asymptomatic edema and mixed negated + affirmative clauses must still trigger.
    assert 'cerebral_edema_mass_effect' in extract_clinical_tags('头颅MRI示无症状脑水肿。')
    assert 'cerebral_edema_mass_effect' in extract_clinical_tags('右额叶未见明显脑水肿，但左顶叶伴显著瘤周水肿。')

    # Negated keyword_any must not bypass tag negation filtering.
    pack = make_pack(tmp_path / 'pack.json', entries=[
        entry('orchestrator', 'MEM-CHAIR-001',
              trigger_pattern={'clinical_tags': ['cerebral_edema_mass_effect'], 'keywords_any': ['脑水肿', '中线移位']}),
    ])
    assert triggered_entries(pack, 'orchestrator', '头颅MRI未见明显脑水肿及中线移位。', 5) == []
    assert [row.memory_id for row in triggered_entries(pack, 'orchestrator', '左顶叶伴显著脑水肿。', 5)] == ['MEM-CHAIR-001']


def test_distiller_entry_cap_and_cli_retry_defaults():
    candidate = entry(trigger_pattern={'clinical_tags': ['cerebral_edema_mass_effect'], 'keywords_any': ['水肿']})
    item = candidate.model_dump(mode='json', include={'trigger_pattern', 'check_directive', 'evidence_requirement'})
    assert evolution.MAX_DISTILLED_ENTRIES_PER_CLUSTER == 2
    assert len(evolution.DistilledChecklist.model_validate({'entries': [item, item]}).entries) == 2
    with pytest.raises(ValidationError):
        evolution.DistilledChecklist.model_validate({'entries': [item, item, item]})


def test_phase2_val_driven_pruning_thresholds(tmp_path):
    e1 = entry('radiation', 'MEM-RAD-001')  # 2 overtriggers -> prune by count
    e2 = entry('radiation', 'MEM-RAD-002')  # 3 triggers, 1 overtrigger (33% > 20%) -> prune by rate
    e3 = entry('radiation', 'MEM-RAD-003')  # 5 triggers, 1 overtrigger (20%) -> keep
    e4 = entry('radiation', 'MEM-RAD-004')  # 1 trigger, 1 overtrigger (sample too small) -> keep
    parent = make_pack(tmp_path / 'parent.json', entries=[e1, e2, e3, e4])

    def run(injected, overtriggered):
        return SimpleNamespace(injected=set(injected), overtriggered=set(overtriggered))

    val_runs = [
        run({'MEM-RAD-001', 'MEM-RAD-002', 'MEM-RAD-003', 'MEM-RAD-004'},
            {'MEM-RAD-001', 'MEM-RAD-002', 'MEM-RAD-003', 'MEM-RAD-004'}),
        run({'MEM-RAD-001', 'MEM-RAD-002', 'MEM-RAD-003'}, {'MEM-RAD-001'}),
        run({'MEM-RAD-002', 'MEM-RAD-003'}, set()),
        run({'MEM-RAD-003'}, set()),
        run({'MEM-RAD-003'}, set()),
    ]
    surviving, pruned = evolution.prune_entries(parent, val_runs)
    assert [row.memory_id for row in surviving] == ['MEM-RAD-003', 'MEM-RAD-004']
    assert {row['memory_id']: row['reason'] for row in pruned} == {
        'MEM-RAD-001': 'OVERTRIGGER_COUNT>=2',
        'MEM-RAD-002': 'OVERTRIGGER_RATE>0.20',
    }


def test_phase2_same_bucket_consolidation_keep_merge_add_and_ebm_fallback():
    from mdt_v10_multi.memory.schema import ConsolidationProposal

    e1 = entry('radiation', 'MEM-RAD-001', source_lineage={
        'distilled_from_split': 'DEV_EVOLUTION', 'supporting_run_hashes': ['1' * 64],
        'supporting_finding_count': 1, 'ebm_guardrail_passed': True})
    e2 = entry('radiation', 'MEM-RAD-002')
    cand_merged = {'trigger_pattern': {'clinical_tags': [], 'keywords_any': ['synthetic', '水肿']},
                   'check_directive': '核对既往放疗记录及周边水肿范围。',
                   'evidence_requirement': '查阅最新权威指南核验复照条件。'}
    cand_bad = {**cand_merged, 'check_directive': '应当给予具体方案。'}
    cand_add1 = {**cand_merged, 'check_directive': '核对神经外科术后病理与放疗时机。'}
    cand_add2 = {**cand_merged, 'check_directive': '核对全身治疗洗脱期与脑放疗顺序。'}
    clusters = {('radiation', 'omission'): [{'run_hash': '2' * 64, 'finding': {'description': 'new defect'}}]}

    raw = [
        {'target_role': 'radiation', 'audit_error_category': 'omission',
         'operation': {'action': 'KEEP', 'target_memory_id': 'MEM-RAD-002'}},
        {'target_role': 'radiation', 'audit_error_category': 'omission',
         'operation': {'action': 'MERGE', 'target_memory_id': 'MEM-RAD-001', 'candidate': cand_bad}},
        {'target_role': 'radiation', 'audit_error_category': 'omission',
         'operation': {'action': 'MERGE', 'target_memory_id': 'MEM-RAD-001', 'candidate': cand_merged}},
        {'target_role': 'radiation', 'audit_error_category': 'omission',
         'operation': {'action': 'ADD', 'candidate': cand_add1}},
        {'target_role': 'radiation', 'audit_error_category': 'omission',
         'operation': {'action': 'ADD', 'candidate': cand_add2}},
    ]
    entries, added, merged, rejected = evolution.apply_consolidation(raw, clusters, [e1, e2])
    assert len(entries) == 3  # bucket cap = 3
    assert len(added) == 1 and added[0].memory_id == 'MEM-RAD-003'
    assert len(merged) == 1 and merged[0].memory_id == 'MEM-RAD-001'
    assert merged[0].source_lineage.supporting_finding_count == 2
    assert merged[0].source_lineage.supporting_run_hashes == ['1' * 64, '2' * 64]
    assert len(rejected) == 2  # EBM-blocked merge + bucket-cap-blocked add
    assert 'bucket cap' in rejected[1]['reason']

    with pytest.raises(ValidationError):
        ConsolidationProposal.model_validate({'action': 'KEEP'})
    with pytest.raises(ValidationError):
        ConsolidationProposal.model_validate({'action': 'MERGE', 'target_memory_id': 'MEM-RAD-001'})
    with pytest.raises(ValidationError):
        ConsolidationProposal.model_validate({'action': 'ADD', 'target_memory_id': 'MEM-RAD-001', 'candidate': cand_add1})


def test_phase2_pareto_val_regression_gate():
    base = gate_case(prompt='base', major=1, critical=0, triggers=True)
    base.overtriggered = {'MEM-RAD-001'}
    tied_cleaner = gate_case(prompt='changed', major=1, critical=0, triggers=True)
    tied_cleaner.overtriggered = set()

    # Major tied, over-trigger rate improved (1.0 -> 0.0) -> PROMOTED
    res1 = evolution.regression_gate([base], [tied_cleaner], {'omission'},
                                     is_pareto=True, parent_entry_count=3, candidate_entry_count=3)
    assert res1['status'] == 'PROMOTED'

    # Major tied, over-trigger tied (0.0 -> 0.0), pack shrank (3 -> 2) -> PROMOTED
    base_clean = gate_case(prompt='base', major=1, critical=0, triggers=True)
    res2 = evolution.regression_gate([base_clean], [tied_cleaner], {'omission'},
                                     is_pareto=True, parent_entry_count=3, candidate_entry_count=2)
    assert res2['status'] == 'PROMOTED'

    # Major tied, over-trigger tied, pack size unchanged (3 -> 3) -> REJECTED
    res3 = evolution.regression_gate([base_clean], [tied_cleaner], {'omission'},
                                     is_pareto=True, parent_entry_count=3, candidate_entry_count=3)
    assert res3['status'] == 'REJECTED' and 'NO_PARETO_IMPROVEMENT' in res3['reasons']

    # Even if pack shrinks, new critical finding or EBM violation MUST reject
    bad_replay = gate_case(prompt='changed', major=0, critical=1, violations=1, triggers=True)
    res4 = evolution.regression_gate([base_clean], [bad_replay], {'omission'},
                                     is_pareto=True, parent_entry_count=3, candidate_entry_count=1)
    assert res4['status'] == 'REJECTED'
    assert 'CRITICAL_TOTAL_INCREASED' in res4['reasons']
    assert 'MEMORY_EBM_VIOLATION' in res4['reasons']


def test_prompt_caching_stable_tool_name_and_cached_tokens_tracking(monkeypatch):
    from mdt_v10_multi.budget import GlobalBudget
    from mdt_v10_multi.fields import WireModel
    from mdt_v10_multi.memory.receipts import summarize_runs

    class CacheWire(WireModel):
        ok: bool

    monkeypatch.setenv('AZURE_RESPONSES_API_BASE', 'https://azure-cache.invalid/openai/v1/responses')
    monkeypatch.setenv('AZURE_RESPONSES_API_KEY', 'az-cache-key')
    cfg = MultiConfig(provider='azure', model_name=KIMI_PRO, reasoning_effort='low', max_output_tokens=512)
    adapter = StageBoyue(cfg)
    ledger1 = GlobalBudget(cfg, lambda: None)
    ledger2 = GlobalBudget(cfg, lambda: None)
    bound1 = adapter.for_run(ledger1)
    bound2 = adapter.for_run(ledger2)
    bound1.stage = bound2.stage = 'prepare'
    prompt1 = bound1.prepare_request_prompt('SYSTEM PREFIX\n\n输入：\n{"case":1}')
    prompt2 = bound2.prepare_request_prompt('SYSTEM PREFIX\n\n输入：\n{"case":1}')
    assert prompt1 == prompt2
    assert bound1.execution_id and bound2.execution_id and bound1.execution_id != bound2.execution_id
    params = CacheWire.model_json_schema()
    ledger1.start_stage('prepare', params, ())
    ledger1.before_request(prompt1, 512)
    ledger2.start_stage('prepare', params, ())
    ledger2.before_request(prompt2, 512)
    body1 = bound1._body(CacheWire, prompt1)
    body2 = bound2._body(CacheWire, prompt2)
    assert body1['tools'][0]['function']['name'] == 'CacheWire'
    assert body1['tools'] == body2['tools']
    assert body1['messages'] == body2['messages']

    def fake_request(method, url, *, timeout_seconds, **kwargs):
        sse = (
            'data: ' + json.dumps({
                'id': 'chatcmpl_cache_1', 'model': 'Kimi-K3.1',
                'choices': [{'index': 0, 'delta': {'role': 'assistant', 'tool_calls': [{'index': 0, 'id': 'call_1', 'type': 'function', 'function': {'name': 'CacheWire', 'arguments': '{"ok": true}'}}]}, 'finish_reason': 'tool_calls'}],
            }) + '\n\n'
            'data: ' + json.dumps({
                'id': 'chatcmpl_cache_1', 'model': 'Kimi-K3.1',
                'choices': [],
                'usage': {'prompt_tokens': 3000, 'completion_tokens': 40,
                          'prompt_tokens_details': {'cached_tokens': 2560},
                          'completion_tokens_details': {'reasoning_tokens': 10}},
            }) + '\n\n'
            'data: [DONE]\n\n'
        )
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, content=sse.encode('utf-8'))

    monkeypatch.setattr(http, 'request', fake_request)
    resp = bound1.complete(stage='prepare', response_model=CacheWire, prompt=prompt1, timeout_seconds=10.0)
    ledger1.record(stage='prepare', estimated=512, started=0.0, usage=resp.usage,
                   model_name=resp.model_name, finish_reason=resp.finish_reason)
    assert resp.usage.cached_tokens == 2560
    assert ledger1.observed_usage()['cached_tokens'] == 2560
    assert ledger1.calls[0].cached_tokens == 2560

    fake_run = gate_case(prompt='p', major=0, critical=0, triggers=False)
    fake_run.calls = [SimpleNamespace(input_tokens=3000, output_tokens=40, cached_tokens=2560,
                                      transport_attempts=[SimpleNamespace(post_observed_or_uncertain=True)])]
    summary = summarize_runs([fake_run])
    assert summary['confirmed_cached_tokens'] == 2560
    assert summary['cache_hit_rate'] == pytest.approx(2560 / 3000)


def test_compact_schema_orders_static_fields_before_dynamic_enums():
    from mdt_v10_multi.budget import _compact_schema

    schema = {
        '$defs': {
            'PatientSource': {'enum': ['P0001', 'P0002'], 'type': 'string'},
            'AssessmentItem': {
                'properties': {'statement': {'type': 'string'}},
                'required': ['statement'],
                'type': 'object',
            },
            'ExternalSource': {'const': 'E0001', 'type': 'string'},
        },
        'properties': {'assessment': {'items': {'$ref': '#/$defs/AssessmentItem'}, 'type': 'array'}},
        'required': ['assessment'],
        'type': 'object',
    }
    original = json.loads(json.dumps(schema))
    _compact_schema(schema)
    assert schema == original  # Python dict equality stays intact for receipts.py
    keys = list(schema.keys())
    assert keys[-1] == '$defs'
    def_keys = list(schema['$defs'].keys())
    assert def_keys.index('AssessmentItem') < def_keys.index('PatientSource')
    assert def_keys.index('AssessmentItem') < def_keys.index('ExternalSource')


def test_recovery_unwraps_imaging_specialty_details_string_and_reports_extra_keys():
    from mdt_v10.llm import OutputValidationError
    from mdt_v10_multi.interface import LocalReferences
    from mdt_v10_multi.models import ImagingAssessment
    from mdt_v10_multi.recovery import CandidateRecovery

    payload = {
        'clinical_as_of': None, 'knowledge_cutoff': None,
        'patient_spans': [{'id': 'P0001', 'text': '头颅MRI示右额叶占位 2.5cm，伴水肿。'}],
        'evidence': [],
    }
    recovery = CandidateRecovery('imaging', ImagingAssessment, LocalReferences(), payload, focused=True)
    details_str = json.dumps({
        'lesions': [{
            'statement': '右额叶占位 2.5cm，伴水肿。',
            'p_refs': ['P0001'],
            'location': '右额叶',
            'imaging_appearance': '占位伴水肿',
        }]
    }, ensure_ascii=False)
    valid = {
        'applicability': 'applicable',
        'assessment': [{'statement': '右额叶占位伴水肿。', 'p_refs': ['P0001']}],
        'specialty_details': details_str,
    }
    out = recovery.submit(valid)
    assert out.specialty_details.lesions[0].location == '右额叶'
    assert recovery.normalizations and recovery.normalizations[0]['operation'] == 'json_object_string_to_schema_object'

    # Extra key inside JSON-string specialty_details must NOT silently unwrap
    bad_str = json.dumps({'lesions': [], 'extraBogusKey': 1})
    with pytest.raises(LocalError):
        recovery.submit({**valid, 'specialty_details': bad_str})

    # Unexpected key in candidate object must report exact path and key name
    bad_extra = {**valid, 'specialty_details': {'lesions': []}, 'limit': ['typo']}
    with pytest.raises(OutputValidationError, match=r'unexpected object or fields.*unexpected keys limit'):
        recovery.submit(bad_extra)


def test_episode_date_problem_forbids_inferred_relative_dates():
    from mdt_v10_multi.semantic import treatment_episode_problems

    specialist = {
        'specialty_details': {
            'episodes': [{
                'components': [{'name': 'osimertinib'}],
                'administration_dates_as_reported': ['2022-01-05'],
                'p_refs': ['P0001'],
            }]
        }
    }
    spans = [{'id': 'P0001', 'text': '昨日入院后给予奥希替尼治疗。'}]
    problems = list(treatment_episode_problems(specialist, spans, focused=True))
    assert len(problems) == 1
    assert problems[0].reason.startswith('Copy the administration dates as written')
    assert 'Do not infer calendar dates from relative expressions' in problems[0].reason
    assert 'use []' in problems[0].reason


def test_large_vocabulary_uses_wire_pattern_with_strict_local_literal():
    from mdt_v10_multi.budget import _compact_schema
    from mdt_v10_multi.contract import MAX_WIRE_ENUM_VALUES, RequestContract
    from mdt_v10_multi.interface import LocalReferences

    # Case 1: > MAX_WIRE_ENUM_VALUES (e.g. 950 spans) -> wire schema uses pattern, local Pydantic stays exact Literal
    large_spans = [{'id': f'P{i:04d}', 'text': f'line {i}'} for i in range(1, MAX_WIRE_ENUM_VALUES + 51)]
    payload_large = {'clinical_as_of': None, 'knowledge_cutoff': None, 'patient_spans': large_spans, 'evidence': []}
    contract_large = RequestContract('prepare', Preparation, LocalReferences(), payload_large, focused=True)
    schema_large = contract_large.schema.model_json_schema()
    _compact_schema(schema_large)
    ps_def = schema_large['$defs']['PatientSource']
    assert 'enum' not in ps_def
    assert ps_def['type'] == 'string' and ps_def['pattern'] == r'^P\d{4,}$'
    def_keys = list(schema_large['$defs'].keys())
    assert def_keys.index('PatientFinding') < def_keys.index('PatientSource')

    base_ok = {
        'patient_findings': [{'statement': '有明确依据。', 'p_refs': ['P0001', f'P{MAX_WIRE_ENUM_VALUES + 50:04d}']}],
        'actual_medications': [], 'evidence_tasks': [], 'decision_gaps': [], 'limitations': [],
        'medication_coverage': 'no_relevant_exposure',
    }
    parsed = contract_large.schema.model_validate(base_ok)
    assert parsed.patient_findings[0].p_refs == ['P0001', f'P{MAX_WIRE_ENUM_VALUES + 50:04d}']

    # Out-of-range P-ref matching regex MUST still be rejected locally by Pydantic Literal
    bad = {**base_ok, 'patient_findings': [{'statement': '越界引用。', 'p_refs': ['P9999']}]}
    with pytest.raises(ValidationError):
        contract_large.schema.model_validate(bad)

    # Case 2: <= MAX_WIRE_ENUM_VALUES -> wire schema retains exact enum
    small_spans = [{'id': f'P{i:04d}', 'text': f'line {i}'} for i in range(1, 11)]
    payload_small = {'clinical_as_of': None, 'knowledge_cutoff': None, 'patient_spans': small_spans, 'evidence': []}
    contract_small = RequestContract('prepare', Preparation, LocalReferences(), payload_small, focused=True)
    schema_small = contract_small.schema.model_json_schema()
    assert schema_small['$defs']['PatientSource']['enum'] == [f'P{i:04d}' for i in range(1, 11)]


