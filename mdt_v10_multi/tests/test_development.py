import json

import httpx
import pytest

from mdt_v10.models import EvidenceItem, SourceSpan
from mdt_v10_multi import development
from mdt_v10_multi.budget import INPUT_SEPARATOR, MultiConfig, StageBoyue
from mdt_v10_multi.development import RunArchive, run_target
from mdt_v10_multi.evidence import EvidenceRegistry
from mdt_v10_multi.models import AuditFinding, MDTDraft, ReviewRecord, RoleExecutionRecord
from mdt_v10_multi.pipeline import PROMPTS, digest
from mdt_v10.models import EvidenceCandidate

import workflow_gateway
from workflow_gateway import CLOUDSAIL, FIXTURES, PAPERFOLD, WorkflowGateway, add_chair_target, envelope, run_fixture


def test_historical_review_followup_requires_matching_sources_and_unchanged_action(tmp_path):
    source = tmp_path / 'source'
    draft = MDTDraft.model_validate({'actions': [{
        'action_id': 'A1', 'action': 'Assess an urgent synthetic change.',
        'rationale': 'Use the documented symptom trigger.', 'kind': 'urgent', 'intent': 'conditional',
        'p_refs': ['P0001'], 'e_refs': ['E0001'],
    }], 'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']} ]})
    spans = [SourceSpan(id='P0001', text='Synthetic source observation.', start=0, end=29)]
    evidence = EvidenceItem(id='E0001', source_type='guideline', title='Synthetic guidance', locator='E0001',
                           excerpt='Synthetic evidence passage.', retrieved_at='2026-12-12',
                           content_sha256='1' * 64)
    unrecorded_evidence = EvidenceItem(
        id='E0002', source_type='guideline', title='Unrecorded synthetic source', locator='E0002',
        excerpt='This source was not visible to the historical auditor.', retrieved_at='2026-12-12',
        content_sha256='2' * 64,
    )
    finding = AuditFinding(
        severity='major', category='clinical_safety', target='actions/0',
        description='The unchanged action needs an urgent-care condition.', p_refs=['P0001'], e_refs=['E0001'],
        required_change='State that urgent care is not delayed while routine checks are pending.',
        repairable_with_current_sources=True,
    )
    unrecorded_finding = finding.model_copy(update={
        'description': 'This finding cites evidence outside the recorded auditor context.',
        'e_refs': ['E0002'],
    })
    execution = RoleExecutionRecord(
        role='evidence_auditor', stage='re_review', execution_status='completed', call_indices=[1],
        elapsed_seconds=1, output_sha256='2' * 64, draft_sha256=digest(draft), p_refs=['P0001'], e_refs=['E0001'],
        candidate_integrity='full',
    )
    review = ReviewRecord(run_id='source-run', draft_sha256=digest(draft), execution=execution,
                          findings=[finding, unrecorded_finding])
    source.mkdir()
    (source / 'drafts/revisions/round_001').mkdir(parents=True)
    (source / 'sources').mkdir()
    (source / 'drafts/revisions/round_001/draft.json').write_text(draft.model_dump_json(), encoding='utf-8')
    (source / 'drafts/revisions/round_001/review.json').write_text(review.model_dump_json(), encoding='utf-8')
    (source / 'sources/patient.json').write_text(json.dumps([spans[0].model_dump(mode='json')]), encoding='utf-8')
    (source / 'sources/evidence.json').write_text(json.dumps([
        evidence.model_dump(mode='json'), unrecorded_evidence.model_dump(mode='json'),
    ]), encoding='utf-8')
    source_ledger = {
        'run_id': 'source-run', 'input_sha256': '3' * 64, 'clinical_as_of': None, 'knowledge_cutoff': None,
        'stages': [execution.model_dump(mode='json')], 'review_sha256': {'re_review/1': digest(review)},
    }
    (source / 'execution.json').write_text(json.dumps(source_ledger), encoding='utf-8')
    current = tmp_path / 'current'
    current.mkdir()
    (current / 'execution.json').write_text(json.dumps({
        'run_id': 'current-run', 'input_sha256': '3' * 64, 'clinical_as_of': None, 'knowledge_cutoff': None,
    }), encoding='utf-8')
    current_archive = RunArchive(current)

    imported = development.load_review_followups(
        source / 'drafts/revisions/round_001/review.json', draft,
        current_archive=current_archive, current_spans=spans,
        current_evidence_items=[evidence, unrecorded_evidence],
    )

    assert len(imported) == 1
    assert imported[0].source_run_id == 'source-run'
    assert imported[0].target_action_id == 'A1'
    assert imported[0].source_review_sha256 == digest(review)
    assert imported[0].finding.description == finding.description

    review_path = source / 'drafts/revisions/round_001/review.json'
    execution_path = source / 'execution.json'
    wrong_role_record = execution.model_copy(update={'role': 'orchestrator'})
    wrong_role_review = review.model_copy(update={'execution': wrong_role_record})
    review_path.write_text(wrong_role_review.model_dump_json(), encoding='utf-8')
    source_ledger['stages'] = [wrong_role_record.model_dump(mode='json')]
    source_ledger['review_sha256'] = {'re_review/1': digest(wrong_role_review)}
    execution_path.write_text(json.dumps(source_ledger), encoding='utf-8')
    with pytest.raises(ValueError, match='not a complete review'):
        development.load_review_followups(
            review_path, draft, current_archive=current_archive, current_spans=spans,
            current_evidence_items=[evidence, unrecorded_evidence],
        )

    review_path.write_text(review.model_dump_json(), encoding='utf-8')
    partial_ledger_record = execution.model_copy(update={'candidate_integrity': 'partial'})
    source_ledger['stages'] = [partial_ledger_record.model_dump(mode='json')]
    source_ledger['review_sha256'] = {'re_review/1': digest(review)}
    execution_path.write_text(json.dumps(source_ledger), encoding='utf-8')
    with pytest.raises(ValueError, match='execution-ledger receipt'):
        development.load_review_followups(
            review_path, draft, current_archive=current_archive, current_spans=spans,
            current_evidence_items=[evidence],
        )

    source_ledger['stages'] = [execution.model_dump(mode='json')]
    execution_path.write_text(json.dumps(source_ledger), encoding='utf-8')
    changed = draft.model_copy(deep=True)
    changed.actions[0].action += ' Do not wait for a routine visit.'
    with pytest.raises(ValueError, match='no major decision finding on an unchanged action'):
        development.load_review_followups(
            source / 'drafts/revisions/round_001/review.json', changed,
            current_archive=current_archive, current_spans=spans, current_evidence_items=[evidence],
        )
    changed_evidence = evidence.model_copy(update={'excerpt': 'A different evidence passage.'})
    with pytest.raises(ValueError, match='no major decision finding on an unchanged action'):
        development.load_review_followups(
            source / 'drafts/revisions/round_001/review.json', draft,
            current_archive=current_archive, current_spans=spans,
            current_evidence_items=[changed_evidence, unrecorded_evidence],
        )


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
        if stage == 'orchestrator' and expected_verified:
            pharmacy = next(row['opinion'] for row in context['upstream_opinions'] if row['role'] == 'oncology_pharmacy')
            check, = pharmacy['specialty_details']['checks']
            value['specialist_dispositions'].append({
                'target': check['source_id'], 'disposition': 'conditional',
                'statement': check['assessment'], 'p_refs': check['p_refs'],
            })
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
    assert not result.report.chair_readiness.blockers
    assert result.report.synthesis_mode == 'final' and result.report.decision is not None
    if expected_verified:
        target, = receipt['targets']
        check, = receipt['checks']
        assert target['p_refs'] == ['P0007'] and check['status'] == 'unreviewed'
    else:
        clause = '实际用药暴露范围仍待核对'
        assert any(clause in limitation for limitation in result.report.limitations)
        chair_input = next(context for stage, _, context in gateway.bodies if stage == 'orchestrator')
        assert clause in chair_input['medication_exposure_note']
        assert clause in (result.run_dir / 'report.md').read_text()


@pytest.mark.parametrize('model', ['deepseek-v4-pro', 'kimi-k3.1-pro'])
def test_replay_requires_archived_sources_and_a_completed_physical_receipt(tmp_path, monkeypatch, model):
    gateway = WorkflowGateway(monkeypatch)
    settings = MultiConfig(model_name=model, api_base='https://workflow.invalid/v1',
                           guideline_manifest=str(FIXTURES / 'manifest.json'),
                           chair_interface='legacy', upstream_interface='legacy')
    original = run_fixture(tmp_path / 'original', settings=settings)
    archive = RunArchive(original.run_dir)
    input_bytes = (FIXTURES / 'patient.txt').read_bytes()
    other_model = 'deepseek-v4-pro' if model == 'kimi-k3.1-pro' else 'kimi-k3.1-pro'
    settings = MultiConfig.model_validate({**archive.execution['configuration'], 'model_name': other_model})
    old_calls = len(gateway.bodies)
    monkeypatch.setattr(development, 'StageBoyue', lambda _: pytest.fail('replay initialized a live provider'))
    directory, replay = run_target(input_bytes, settings, out=tmp_path / 'replay', stage='imaging', archive=archive, replay=True)
    assert replay.candidate_integrity == 'full' and len(gateway.bodies) == old_calls
    request_path = 'roles/imaging/request_1.json'
    assert json.loads((directory / request_path).read_bytes()) == archive.read(request_path)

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


@pytest.mark.parametrize('kind', [
    'response', 'episode', 'repeated_correction', 'changed_source', 'other_correction',
    'changed_status_source', 'changed_timeline_source',
])
def test_episode_audit_isolates_the_target_and_binds_the_repeated_fact(tmp_path, monkeypatch, kind):
    whole_episode = kind == 'episode'
    repeats_after_revision = kind not in {'response', 'episode'}
    wrong = {'statement': '左顶叶在本次模拟复查缩小。', 'p_refs': ['P0005'],
             'observation_date': '2031-04-02', 'date_precision': 'day'}
    copied = {'statement': wrong['statement'], 'p_refs': wrong['p_refs'], 'certainty': 'observed'}
    valid = {'statement': '胸部原发灶缩小。', 'p_refs': ['P0006']}
    course = {'components': [CLOUDSAIL['component']], 'p_refs': ['P0003'], 'responses': [wrong, valid]}

    def episode(context):
        return context['upstream_opinions'][1]['opinion']['specialty_details']['episodes'][0]

    def inject(stage, _number, body, context, value):
        if stage == 'primary_oncology':
            value['specialty_details']['episodes'] = [course]
            value['patient_findings'] = [copied, valid]
        elif stage == 'orchestrator':
            assert 'source_id' not in episode(context)['responses'][0]
            value['timeline'].append(wrong)
            if kind == 'changed_status_source':
                value['current_status'].append({'statement': wrong['statement'], 'p_refs': ['P0006']})
            if whole_episode:
                value['specialist_dispositions'].append({
                    'target': episode(context)['source_id'], 'disposition': 'correct',
                    'statement': '应根据对应病历重新核对疗效。', 'p_refs': ['P0005'],
                })
        elif stage == 'evidence_auditor':
            original = episode(context)
            wrong_id, valid_id = (response['source_id'] for response in original['responses'])
            assert len({original['source_id'], wrong_id, valid_id}) == 3
            schema = body['tools'][0]['function']['parameters']
            assert {wrong_id, valid_id} <= set(schema['$defs']['AuditTarget']['enum'])
            target = original['source_id'] if whole_episode else wrong_id
            assert target not in context['source_opinion_targets']
            if whole_episode:
                assert target in context['corrected_assertions_repeated_in_decision']
            value['findings'] = [{'severity': 'major', 'category': 'patient_fact', 'target': target,
                'scope': 'source_opinion' if whole_episode else 'decision', 'description': '误读左顶叶病灶变化。',
                'required_change': '纠正左顶叶疗效观察。', 'p_refs': ['P0005'],
                'repairable_with_current_sources': not whole_episode}]
        elif stage == 'revise':
            target = episode(context)['responses'][0]['source_id']
            finding, = context['findings']
            assert finding['target'] == target
            old = next(row for row in context['draft_to_revise']['timeline'] if row['statement'] == wrong['statement'])
            correction = {'target': target, 'disposition': 'correct',
                          'statement': '左顶叶强化灶增大，组织性质待核。', 'p_refs': ['P0005']}
            dispositions = [correction]
            if kind in {'repeated_correction', 'changed_source'}:
                correction.update(statement=wrong['statement'], p_refs=['P0006' if kind == 'changed_source' else 'P0005'])
            elif kind == 'other_correction':
                source = context['upstream_opinions'][1]['opinion']['patient_findings'][0]['source_id']
                dispositions.append({**correction, 'target': source, 'statement': wrong['statement']})
            value = {'timeline': [{'target_id': old['target_id'], 'finding_ids': ['F001'],
                                   'replacement': None, 'reason': '移除误读。'}],
                     'specialist_dispositions': [{'target_id': None, 'finding_ids': ['F001'], 'reason': '标出原文。',
                                                  'replacement': row} for row in dispositions]}
            if kind == 'changed_timeline_source':
                value['timeline'][0].update(replacement={**wrong, 'p_refs': ['P0006']}, reason='改引另一条记录。')
        elif stage == 're_review':
            target = episode(context)['responses'][0]['source_id']
            assert context['prior_findings'][0]['target'] == target
            if repeats_after_revision:
                assert target not in context['source_opinion_targets']
                assert target in context['corrected_assertions_repeated_in_decision']
            else:
                assert target in context['source_opinion_targets']
        return value

    gateway = WorkflowGateway(monkeypatch, inject)
    original = run_fixture(tmp_path / 'original')
    oncology = original.report.specialists[1].opinion
    assert oncology.assessment and any(row.statement == wrong['statement'] for row in oncology.patient_findings)
    report = (original.run_dir / 'report.md').read_text()
    assert '独审提示事实待核 · ' + wrong['statement'] in report
    assert valid['statement'] in report
    if whole_episode:
        assert original.report.review_status == 'major_findings' and original.report.decision is not None
    else:
        assert original.report.selected_review_stage == 're_review'
        if repeats_after_revision:
            assert original.report.review_status == 'major_findings' and original.report.decision is not None
    retained, = oncology.specialty_details.episodes
    assert [row.statement for row in retained.responses] == [wrong['statement'], valid['statement']]
    assert [row.statement for row in oncology.patient_findings] == [wrong['statement'], valid['statement']]

    archive = RunArchive(original.run_dir)
    settings = MultiConfig.model_validate(archive.execution['configuration'])
    calls = len(gateway.bodies)
    directory, replay = run_target((FIXTURES / 'patient.txt').read_bytes(), settings, out=tmp_path / 'replay',
                                   stage='evidence_auditor', archive=archive, replay=True)
    assert len(gateway.bodies) == calls
    assert replay.candidate_integrity == 'full'
    receipt = json.loads((directory / 'roles/evidence_auditor/recovery.json').read_bytes())
    assert receipt['wire_schema_matches']


@pytest.mark.parametrize(('failure', 'error', 'detail'), [
    ('missing_message', 'missing_candidate', 'tool call or JSON object'),
    ('unknown_finish', 'incomplete_finish', 'did not finish with a complete structured response'),
    ('ambiguous_choices', 'ambiguous_reply', 'ambiguous structured submissions'),
    ('unfinished_references', 'incomplete_finish', 'reached the output limit'),
    ('truncated_stop', 'truncated_json', 'returned truncated JSON'),
])
def test_replay_records_an_unusable_original_reply(tmp_path, monkeypatch, failure, error, detail):
    def reply(stage, number, body, _context, value):
        if stage != 'imaging' or number != 1:
            return None
        if failure == 'unfinished_references':
            value['assessment'][0]['p_refs'] *= 40
        response = json.loads(envelope(body, value, len(gateway.bodies)).content)
        first = response['choices'][0]
        if failure == 'missing_message':
            first['message'] = None
        elif failure == 'unknown_finish':
            first['finish_reason'] = 'unrecognized'
        elif failure == 'ambiguous_choices':
            response['choices'].append(first)
        elif failure == 'unfinished_references':
            first['finish_reason'] = 'length'
        elif failure == 'truncated_stop':
            first['finish_reason'] = 'stop'
            first['message']['tool_calls'][0]['function']['arguments'] = '{"assessment":[{"statement":"Synthetic'
        return httpx.Response(200, json=response)

    gateway = WorkflowGateway(monkeypatch, reply)
    original = run_fixture(tmp_path / 'original')
    archive = RunArchive(original.run_dir)
    source = (FIXTURES / 'patient.txt').read_bytes()
    settings = MultiConfig.model_validate(archive.execution['configuration'])
    dispatched = len(gateway.bodies)
    monkeypatch.setattr(development, 'StageBoyue', lambda _: pytest.fail('replay initialized a live provider'))
    directory, replay = run_target(source, settings, out=tmp_path / 'replay', stage='imaging', archive=archive, replay=True)

    assert len(gateway.bodies) == dispatched
    assert replay.execution_status == 'failed' and replay.output_sha256 is None
    assert detail in replay.detail
    wire, = json.loads((directory / 'roles/imaging/provider_outputs.json').read_bytes())
    assert wire['structured_error'] == error
    assert wire == archive.read('roles/imaging/provider_outputs.json')[0]


@pytest.mark.parametrize('unknown_source', [False, True])
def test_completed_repeated_refs_keep_raw_reply_and_revalidate_sources(tmp_path, monkeypatch, unknown_source):
    def reply(stage, number, body, _context, value):
        if stage == 'imaging':
            refs = value['assessment'][0]['p_refs']
            refs[:] = (['P9999'] if unknown_source else refs) * 40
        return value

    gateway = WorkflowGateway(monkeypatch, reply)
    original = run_fixture(tmp_path / 'original')
    archive = RunArchive(original.run_dir)
    source = (FIXTURES / 'patient.txt').read_bytes()
    settings = MultiConfig.model_validate(archive.execution['configuration'])
    dispatched = len(gateway.bodies)
    monkeypatch.setattr(development, 'StageBoyue', lambda _: pytest.fail('replay initialized a live provider'))
    directory, replay = run_target(source, settings, out=tmp_path / 'replay', stage='imaging', archive=archive, replay=True)
    wire = archive.read('roles/imaging/provider_outputs.json')[0]
    record = archive.read('roles/imaging/record.json')
    assert len(gateway.bodies) == dispatched
    assert wire['repeating_reference_list']['items'] == 40
    assert json.loads((directory / 'roles/imaging/provider_outputs.json').read_bytes())[0] == wire
    assert len(json.loads(wire['wire_arguments'])['assessment'][0]['p_refs']) == 40
    recovery = json.loads((directory / 'roles/imaging/recovery.json').read_bytes())
    attempt, = recovery['validation_attempts']
    if unknown_source:
        assert 'duplicate_source_references_removed' not in attempt
        assert replay.execution_status == record['execution_status'] == 'failed'
        assert 'outside the visible source view' in replay.detail
    else:
        assert attempt['duplicate_source_references_removed'] == 39
        assert replay.output_sha256 == record['output_sha256']
        refs = archive.read('roles/imaging/output.json')['assessment'][0]['p_refs']
        assert len(refs) == 1


@pytest.mark.parametrize('grouped', [False, True])
def test_focused_molecular_replay_uses_the_archived_interface(tmp_path, monkeypatch, grouped):
    gateway = WorkflowGateway(monkeypatch)
    settings = MultiConfig(api_base='https://workflow.invalid/v1', external_tools=[],
                           guideline_manifest=str(FIXTURES / 'manifest.json'))
    source = (FIXTURES / 'patient.txt').read_bytes()
    initialize = development.Run.__init__

    def initialize_archive(run, *args, **kwargs):
        initialize(run, *args, **kwargs)
        run.grouped_molecular = grouped

    stage = 'molecular_pathology'
    with monkeypatch.context() as origin:
        origin.setattr(development.Run, '__init__', initialize_archive)
        origin.setattr(development, 'StageBoyue', lambda config: StageBoyue(config, api_key='offline-placeholder'))
        original, recorded = run_target(source, settings, out=tmp_path / 'original', stage=stage)
    assert recorded.candidate_integrity == 'full'

    archive = RunArchive(original)
    monkeypatch.setattr(development, 'StageBoyue', lambda _: pytest.fail('replay initialized a live provider'))
    directory, replay = run_target(source, settings, out=tmp_path / 'replay', stage=stage, archive=archive, replay=True)
    assert gateway.counts[stage] == 1
    assert replay.candidate_integrity == 'full' and replay.output_sha256 == recorded.output_sha256
    path = f'roles/{stage}'
    receipt = json.loads((directory / path / 'recovery.json').read_bytes())
    assert receipt['wire_schema_matches'] and receipt['execution_kind'] == 'offline_replay'
    request = json.loads((directory / path / 'request_1.json').read_bytes())
    assert request == archive.read(f'{path}/request_1.json')
    output = json.loads((directory / path / 'output.json').read_bytes())
    if grouped:
        report_group, = output['patient_findings']
        line = next(row['text'] for row in archive.source('sources/patient.json') if row['id'] == 'P0002')
        assert report_group['statement'] == line and report_group['p_refs'] == ['P0002']
        assert output['specialty_details']['results'] == []
    else:
        result, = output['specialty_details']['results']
        assert result['specimen'] == '虚构肺腺癌组织标本' and result['result_status'] == 'positive'


@pytest.mark.parametrize(('interface', 'rounds', 'fail_later_review'), [
    ('local', 1, False), ('local', 2, False), ('local', 2, True), ('replacement', 1, False),
])
def test_replay_revision_uses_the_first_rounds_own_request_snapshot(
        tmp_path, monkeypatch, interface, rounds, fail_later_review):
    ordinary_reply = workflow_gateway.reply

    def reply(stage, context):
        if stage != 'revise' or 'items' not in context:
            return ordinary_reply(stage, context)
        finding, = context['findings']
        item = next(row for row in context['items'] if row['target_id'] == finding['target'])
        ref = 'P0006' if item['section'] == 'current_status' else 'P0005'
        source = next(row['text'] for row in context['patient_spans'] if row['id'] == ref)
        return {'edits': [{'target': item['target_id'], 'finding_ids': [finding['finding_id']],
                           'reason': '补入本项审阅所要求的病历观察。',
                           'changes': {'statement': source, 'p_refs': [ref]}}]}

    def inject(stage, number, _body, context, value):
        if stage == 're_review' and number == 2 and fail_later_review:
            return httpx.Response(401)
        if stage == 're_review' and number < rounds:
            value['findings'] = [{'severity': 'major', 'category': 'omission',
                                  'target': context['draft']['timeline'][0]['target_id'],
                                  'description': '时序遗漏影像观察。',
                                  'required_change': '补入病历已有的影像观察。',
                                  'p_refs': ['P0005'], 'repairable_with_current_sources': True}]
        return value

    monkeypatch.setattr(workflow_gateway, 'reply', reply)
    gateway = WorkflowGateway(monkeypatch, inject)
    gateway.prompts[(PROMPTS / 'prepare_focused.md').read_text().rstrip()] = 'prepare'
    gateway.prompts[(PROMPTS / 'revise_local.md').read_text().rstrip()] = 'revise'
    for role in ('neurosurgery', 'radiation', 'oncology_pharmacy'):
        gateway.prompts[(PROMPTS / 'roles' / f'{role}_focused.md').read_text().rstrip()] = role
    settings = MultiConfig(api_base='https://workflow.invalid/v1', external_tools=[],
                           guideline_manifest=str(FIXTURES / 'manifest.json'), chair_interface='legacy',
                           revision_interface=interface)
    original = run_fixture(tmp_path / 'original', settings=settings)
    assert gateway.counts['revise'] == gateway.counts['re_review'] == rounds
    archive = RunArchive(original.run_dir)
    selected_round = rounds - int(fail_later_review)
    selected = f'drafts/revisions/round_{selected_round:03d}'
    selected_review = archive.read(f'{selected}/review.json')
    assert archive.read('drafts/revision_review.json') == selected_review
    assert archive.read('drafts/revision_edits.json') == archive.read(f'{selected}/edits.json')
    assert archive.read('drafts/revision.json') == archive.read(f'{selected}/draft.json')
    assert digest(archive.read(f'{selected}/draft.json')) == original.report.selected_draft_sha256
    summaries = archive.execution['review_sha256']
    call_index = selected_review['execution']['call_indices'][0]
    assert summaries['re_review'] == summaries[f're_review/{call_index}'] == digest(selected_review)
    if fail_later_review:
        failed = archive.read('drafts/revisions/round_002/review.json')
        assert failed['execution']['execution_status'] == 'failed' and failed['findings'] is None
        assert failed['draft_sha256'] != original.report.selected_draft_sha256
        failed_index = failed['execution']['call_indices'][0]
        assert f're_review/{failed_index}' not in summaries
        assert original.report.review_status == 'major_findings' and original.report.decision is not None
    revisions = [record for record in archive.execution['stages'] if record['stage'] == 'revise']
    for number, record in enumerate(revisions, 1):
        path = 'roles/revise' if number == 1 else f'roles/revise/round_{number:03d}'
        requests = archive.read(f'{path}/provider_requests.json')
        expected = [archive.execution['model_calls'][index - 1]['logical_request_id'] for index in record['call_indices']]
        assert [row['logical_request_id'] for row in requests] == expected
        if interface == 'local':
            request = archive.read(f'{path}/request_1.json')
            context = json.loads(request['prompt'].split(INPUT_SEPARATOR, 1)[1])
            assert context['action_parameter_fields']['e_refs']['required']
            assert not context['action_parameter_fields']['conditions']['required']
    first = archive.read('roles/revise/record.json')
    if interface == 'replacement':
        archive.execution['configuration'].pop('revision_interface')
        settings = MultiConfig.model_validate(archive.execution['configuration'])
    calls = len(gateway.bodies)
    monkeypatch.setattr(development, 'StageBoyue', lambda _: pytest.fail('replay initialized a live provider'))
    directory, replay = run_target((FIXTURES / 'patient.txt').read_bytes(), settings, out=tmp_path / 'replay',
                                   stage='revise', archive=archive, replay=True)
    assert len(gateway.bodies) == calls
    assert replay.candidate_integrity == 'full' and replay.output_sha256 == first['output_sha256']
    assert replay.draft_sha256 == first['draft_sha256']
    assert replay.p_refs == first['p_refs'] and replay.e_refs == first['e_refs']
    receipt = json.loads((directory / 'roles/revise/recovery.json').read_bytes())
    assert receipt['wire_schema_matches'] and receipt['execution_kind'] == 'offline_replay'
    from scripts.v10_1_freeze_candidates import entries
    from scripts.v10_1_replay_interface import load_run, replays

    indexed, prepared = load_run(archive.path, FIXTURES / 'patient.txt', tmp_path / 'indexed', live=False)
    replays(indexed, prepared, archive.path, list(entries(archive.path, {'revise'})))
    replayed = json.loads((indexed.run_dir / 'replay.private.json').read_bytes())
    assert replayed['provider_requests'] == 0 and len(gateway.bodies) == calls
    assert [row['result'] for row in replayed['candidates']] == ['accepted'] * rounds
    assert [row['output'] for row in replayed['candidates']] == [row['output_sha256'] for row in revisions]
    if rounds > 1:
        other_request = archive.read('roles/revise/round_002/request_1.json')
        (archive.path / 'roles/revise/request_1.json').write_text(json.dumps(other_request))
        with pytest.raises(ValueError, match='does not match the first call'):
            archive.first_reply('revise')


def test_revision_component_replays_its_paired_parent_audit(tmp_path, monkeypatch):
    gateway = WorkflowGateway(monkeypatch)
    settings = MultiConfig(api_base='https://workflow.invalid/v1', guideline_manifest=str(FIXTURES / 'manifest.json'),
                           chair_interface='legacy', upstream_interface='legacy', revision_interface='replacement')
    original = run_fixture(tmp_path / 'original', settings=settings)
    parent = RunArchive(original.run_dir)
    patient = (FIXTURES / 'patient.txt').read_bytes()
    monkeypatch.setattr(development, 'StageBoyue', lambda config: StageBoyue(config, api_key='offline-placeholder'))
    folder, live = run_target(patient, settings, out=tmp_path / 'component', stage='revise', archive=parent)
    assert live.candidate_integrity == 'full' and not (folder / 'drafts/initial_review.json').exists()

    child = RunArchive(folder)
    calls = len(gateway.bodies)
    monkeypatch.setattr(development, 'StageBoyue', lambda _: pytest.fail('replay initialized a live provider'))
    replay_dir, replay = run_target(patient, settings, out=tmp_path / 'replay', stage='revise', archive=child, replay=True)
    assert len(gateway.bodies) == calls and replay.output_sha256 == live.output_sha256
    assert not (replay_dir / 'report.md').exists()
    child.execution['origin']['source_sha256'] = 'different-source'
    with pytest.raises(ValueError, match='does not match its originating execution'):
        run_target(patient, settings, out=tmp_path / 'unpaired', stage='revise', archive=child, replay=True)


@pytest.mark.parametrize('missing_initial_checks', [False, True])
def test_continued_review_replays_with_reused_initial_delta(tmp_path, monkeypatch, missing_initial_checks):
    from scripts.v10_1_freeze_candidates import entries
    from scripts.v10_1_replay_interface import load_run, replays

    def reply(stage, number, body, context, value):
        if stage == 'pharmacy_delta':
            if missing_initial_checks and number == 1:
                return {'checks': []}
            for check in value['checks']:
                check['e_refs'] = [context['evidence'][0]['id']]
        return add_chair_target(stage, number, body, context, value)

    gateway = WorkflowGateway(monkeypatch, reply)
    original = run_fixture(tmp_path / 'original')
    archive = RunArchive(original.run_dir)
    settings = MultiConfig.model_validate({**archive.execution['configuration'], 'api_base': 'https://workflow.invalid/v1'})
    patient = FIXTURES / 'patient.txt'
    monkeypatch.setattr(development, 'StageBoyue', lambda config: StageBoyue(config, api_key='offline-placeholder'))
    folder, _ = run_target(patient.read_bytes(), settings, out=tmp_path / 'continued',
                           stage='evidence_auditor', archive=archive, continuation=True)
    continued = RunArchive(folder)
    delta = continued.first_role_record('pharmacy_delta')
    assert delta['call_indices'] == []
    assert gateway.counts['pharmacy_delta'] == (3 if missing_initial_checks else 1)
    receipt = 'roles/oncology_pharmacy/reconciliation.json'
    base = continued.read(receipt)
    assert {check['target'] for check in base['checks']} == {target['id'] for target in base['targets']}

    frozen = list(entries(folder, {'re_review'}))
    assert len(frozen) == 1
    restored, prepared = load_run(folder, patient, tmp_path / 'replay', live=False)
    calls = len(gateway.bodies)
    replays(restored, prepared, folder, frozen)
    result = json.loads((restored.run_dir / 'replay.private.json').read_bytes())
    assert result['provider_requests'] == 0 and len(gateway.bodies) == calls
    assert result['candidates'][0]['result'] == 'accepted'

    legacy_delta = continued.read('roles/pharmacy_delta/output.json')['checks']
    _, initial_replay = run_target(patient.read_bytes(), settings, out=tmp_path / 'initial_replay',
                                   stage='evidence_auditor', archive=continued, replay=True)
    assert initial_replay.candidate_integrity == 'full'
    delta_directory = (folder / 'roles/pharmacy_delta/round_002' if missing_initial_checks
                       else archive.path / 'roles/pharmacy_delta')
    raw_reply = delta_directory / 'provider_outputs.json'
    raw = raw_reply.read_bytes()
    raw_reply.unlink()
    with pytest.raises(FileNotFoundError, match='provider_outputs.json'):
        run_target(patient.read_bytes(), settings, out=tmp_path / 'unpaired_replay', stage='evidence_auditor',
                   archive=continued if missing_initial_checks else archive, replay=True)
    raw_reply.write_bytes(raw)
    if missing_initial_checks:
        assert legacy_delta == []
        assert continued.read('roles/pharmacy_delta/round_002/output.json')['checks']
        _, revision_replay = run_target(patient.read_bytes(), settings, out=tmp_path / 'revision_replay',
                                        stage='revise', archive=continued, replay=True)
        assert revision_replay.candidate_integrity == 'full'
        frozen = list(entries(folder, {'pharmacy_delta', 're_review'}))
        assert [entry['stage'] for entry in frozen] == ['pharmacy_delta', 're_review']
        replays(restored, prepared, folder, frozen)
        result = json.loads((restored.run_dir / 'replay.private.json').read_bytes())
        assert [row['result'] for row in result['candidates']] == ['accepted', 'accepted']
        assert len(gateway.bodies) == calls
        return
    assert legacy_delta[0]['e_refs'] == ['E0001']
    (folder / receipt).write_text(json.dumps({**base, 'checks': [*base['checks'], *legacy_delta]}))
    replays(restored, prepared, folder, frozen)
    assert json.loads((restored.run_dir / 'replay.private.json').read_bytes()) == result

    legacy_delta[0]['assessment'] = '另一稿件的核对'
    (folder / receipt).write_text(json.dumps({**base, 'checks': [*base['checks'], *legacy_delta]}))
    with pytest.raises(ValueError, match='outside the base pharmacy scope'):
        replays(restored, prepared, folder, frozen)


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
