"""Synthetic boundary invariants. All cases and source texts in this module are invented."""
import json
from copy import deepcopy

import pytest
from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import (ChairDraft, DraftRevision, ImagingAssessment, MDTDraft, MolecularAssessment,
                                  NeurosurgeryAssessment, OncologyAssessment, PharmacyAssessment, PharmacyDeltaOutput,
                                  Preparation, ReReviewOutput)
from mdt_v10_multi.decision import apply_revision
from mdt_v10_multi.safety import validate_draft_structure
from mdt_v10_multi.pharmacy import PharmacyTarget
from mdt_v10_multi.recovery import CandidateRecovery, LocalError
from mdt_v10_multi.semantic import bind_episode_date_spellings, treatment_episode_problems


def fact(label, p='P0001'):
    return dict(statement=label, p_refs=[p], observation_date='2001-06', date_precision='day')


def boundary(stage, schema, refs=None, **extra):
    payload = {'patient_spans': [{'id': 'P0001'}, {'id': 'P0002'}], 'evidence': [], **extra}
    return CandidateRecovery(stage, schema, refs or LocalReferences(), payload)


def test_pharmacy_json_object_string_is_normalized_only_when_it_matches_the_schema():
    rec = boundary('oncology_pharmacy', PharmacyAssessment)
    encoded = json.dumps({'reconciled_medications': [], 'checks': []})
    normalized = rec._semantic_input({'specialty_details': encoded})
    assert normalized['specialty_details'] == {'reconciled_medications': [], 'checks': []}
    assert rec.normalizations[0]['path'] == ['specialty_details']
    assert rec.normalizations[0]['operation'] == 'json_object_string_to_schema_object'
    assert len(rec.normalizations[0]['original_sha256']) == 64

    invalid = json.dumps({'reconciled_medications': [], 'unreviewed_extra': 'must stay visible'})
    preserved = rec._semantic_input({'specialty_details': invalid})
    assert preserved['specialty_details'] == invalid
    assert len(rec.normalizations) == 1

    valid_prefix_with_trailing_fields = encoded + ', "assessment": ["keep this clinical content"]'
    preserved = rec._semantic_input({'specialty_details': valid_prefix_with_trailing_fields})
    assert preserved['specialty_details'] == valid_prefix_with_trailing_fields
    assert len(rec.normalizations) == 1


@pytest.mark.parametrize('encoded', [
    '{"reconciled_medications":[{"component":{"name":"Drug A"}}],'
    '"reconciled_medications":[],"checks":[]}',
    '{"reconciled_medications":[{"component":{"name":"Drug A","name":"Drug B"}}],"checks":[]}',
])
def test_pharmacy_json_object_string_with_duplicate_keys_is_preserved(encoded):
    rec = boundary('oncology_pharmacy', PharmacyAssessment)

    normalized = rec._semantic_input({'specialty_details': encoded})

    assert normalized['specialty_details'] == encoded
    assert rec.normalizations == []


@pytest.mark.parametrize('initial_status', ['extracted', 'no_relevant_exposure'])
def test_pharmacy_coverage_conflict_repairs_the_status_field_in_place(initial_status):
    from mdt_v10_multi.pipeline import medication_coverage_problem

    targets = []

    def validate(opinion):
        if problem := medication_coverage_problem(opinion.specialty_details, targets):
            raise LocalError(problem)
        return opinion

    rec = CandidateRecovery(
        'oncology_pharmacy', PharmacyAssessment, LocalReferences(),
        {'patient_spans': [{'id': 'P0001', 'text': 'A source records a prior regimen with no identifiable components.'}],
         'evidence': [], 'pharmacy_targets': [], 'upstream_opinions': []},
        focused=True, validate=validate,
    )
    candidate = {
        'applicability': 'applicable',
        'specialty_details': {
            'reconciled_medications': [{
                'component': {'name': 'Unspecified historical treatment'},
                'status': 'historical', 'actual_use': 'The source does not identify the regimen components.',
                'p_refs': ['P0001'], 'entry_kind': 'information_gap',
            }],
            'checks': [],
            'medication_coverage': {
                'status': initial_status, 'statement': 'A prior regimen was recorded.', 'p_refs': ['P0001'],
            },
        },
    }

    with pytest.raises(LocalError) as rejected:
        rec.submit(candidate)

    assert [problem.path for problem in rejected.value.problems] == [
        ('specialty_details', 'medication_coverage', 'status')]
    fixed = rec.submit({'edit_1': 'insufficient_information'}, repair=rec.repair, last=True)
    assert fixed.specialty_details.medication_coverage.status == 'insufficient_information'
    assert fixed.specialty_details.reconciled_medications[0].entry_kind == 'information_gap'
    assert rec.attempts[-1]['applied_fields'] == [
        ['specialty_details', 'medication_coverage', 'status']]


def test_first_repair_collects_24_bad_references_and_linked_date_without_rewriting_siblings():
    targets = [PharmacyTarget(id=f'local/{i}', kind='procedure', context='Fixture', p_refs=['P0001'])
               for i in range(24)]
    refs = LocalReferences(pharmacy=targets)
    recovery = boundary('oncology_pharmacy', PharmacyAssessment, refs, pharmacy_targets=refs.pharmacy_view(targets))
    checks = [dict(target=f'unknown{i}', status='unreviewed', assessment='Verify the synthetic source and target', p_refs=['P0001'])
              for i in range(24)]
    answer = dict(execution_status='completed', patient_findings=[fact('Observation')],
                  specialty_details={'checks': checks}, limitations=['Preserve this'])
    original = deepcopy(answer)
    with pytest.raises(LocalError):
        recovery.submit(answer)
    repair = recovery.repair
    assert len(repair.issues) == 25
    edits = {}
    for i, issue in enumerate(repair.issues, 1):
        if issue.path == ('patient_findings', 0):
            assert set(issue.members) == {'observation_date', 'date_precision'}
            edits[f'edit_{i}'] = dict(observation_date='2001-06', date_precision='month')
        else:
            edits[f'edit_{i}'] = refs.by_path[targets[issue.path[2]].id]
    out = recovery.submit(edits, repair=repair, last=True)
    assert out.patient_findings[0].statement == 'Observation'
    assert [c.target for c in out.specialty_details.checks] == [t.id for t in targets]
    assert out.limitations == original['limitations'] and answer == original


def test_date_quarantine_preserves_the_same_sourced_fact_or_fails_closed():
    recovery = boundary('prepare', Preparation)
    good = dict(statement='Independent observation', p_refs=['P0002'])
    bad = fact('Conflicting date')
    duplicate = {**bad, 'date_precision': 'month'}
    out = recovery.submit({'patient_findings': [bad, duplicate, good]}, last=True)
    assert [f.model_dump(exclude_defaults=True) for f in out.patient_findings] == [duplicate, good]
    assert recovery.isolated[0].location == 'patient_findings/0'
    for answer in ({'patient_findings': [bad], 'limitations': ['Fixture']},
                   {'patient_findings': [bad, good]},
                   {'patient_findings': [bad, duplicate], 'actual_medications': [
                       dict(component={'name':'Fixture'}, actual_use='Reported', status='unknown', p_refs=['P0001'])]},
                   {'patient_findings': [{**bad, 'p_refs': ['P9999']}, good]}):
        with pytest.raises(OutputValidationError):
            boundary('prepare', Preparation).submit(answer, last=True)


def test_specialty_result_has_a_two_field_date_patch_and_cannot_be_dropped():
    raw = dict(execution_status='completed', limitations=['Synthetic'],
               specialty_details={'results': [{**fact('Synthetic result'), 'result_status':'uncertain',
                                                'observation_date':'2001-06-15','date_precision':'unknown'}]})
    recovery = boundary('molecular_pathology', MolecularAssessment)
    with pytest.raises(LocalError):
        recovery.submit(raw)
    repair = recovery.repair
    assert repair.issues[0].path == ('specialty_details','results',0)
    with pytest.raises(OutputValidationError):
        recovery.submit({'edit_1': dict(observation_date='2001-06-15', date_precision='unknown')}, repair=repair,last=True)
    assert set(map(tuple, repair.attempted_fields)) == {
        ('specialty_details','results',0,'observation_date'), ('specialty_details','results',0,'date_precision')}
    assert not recovery.isolated


@pytest.mark.parametrize('status', ['positive', 'uncertain', 'not_documented', 'unavailable'])
def test_molecular_handoff_uses_structured_result_instead_of_raw_specimen_claim(status):
    raw_statement = 'Q7在脑组织中为阳性。'
    source = '肺组织Q7阳性。' if status == 'positive' else '脑组织测序结果待回报。'
    certainty = 'reported' if status == 'positive' else 'uncertain'
    result = {'result_status': status, 'statement': raw_statement, 'p_refs': ['P0001'],
              'alteration': 'Q7' if status == 'positive' else None}
    raw = {'assessment': [{'statement': '结果尚待核对。', 'p_refs': ['P0001']}],
           'specialty_details': {'results': [result]}}
    recovery = CandidateRecovery('molecular_pathology', MolecularAssessment, LocalReferences(),
                                 {'patient_spans': [{'id': 'P0001', 'text': source}], 'evidence': []}, focused=True)
    schema = recovery.contract.schema.model_json_schema()['$defs']['MolecularResult']
    runtime_fields = {'statement', 'certainty', 'comparison_target', 'anatomical_compartment', 'status_excerpt'}
    assert runtime_fields.isdisjoint(schema['properties']) and 'alteration' in schema['required']
    accepted, = recovery.submit(raw).specialty_details.results
    assert accepted.result_status == status and accepted.certainty == certainty
    assert accepted.status_excerpt == (source.rstrip('。') if status == 'positive' else None)
    assert '脑组织' not in accepted.statement and accepted.p_refs == ['P0001']
    assert recovery.submitted['specialty_details']['results'][0]['statement'] == raw_statement


@pytest.mark.parametrize('source', ['肺组织Q7阳性。', '肺组织Q7结果待报告。'])
def test_focused_molecular_gap_cannot_contradict_the_same_documented_result(source):
    result = {'result_status': 'not_documented', 'alteration': 'Q7', 'specimen': '肺组织',
              'p_refs': ['P0001']}
    raw = {'assessment': [{'statement': '请核对检测记录。', 'p_refs': ['P0001']}],
           'specialty_details': {'results': [result]}}
    recovery = CandidateRecovery('molecular_pathology', MolecularAssessment, LocalReferences(),
                                 {'patient_spans': [{'id': 'P0001', 'text': source}], 'evidence': []}, focused=True)
    with pytest.raises(LocalError, match='cited record gives a status'):
        recovery.submit(raw)


def test_molecular_excerpt_binding_does_not_pick_one_of_two_conflicting_statuses():
    result = {'result_status': 'positive', 'alteration': 'Q7', 'p_refs': ['P0001']}
    source = '肺组织Q7阳性。脑组织Q7阴性。'
    recovery = CandidateRecovery('molecular_pathology', MolecularAssessment, LocalReferences(),
                                 {'patient_spans': [{'id': 'P0001', 'text': source}], 'evidence': []}, focused=True)
    candidate = {'specialty_details': {'results': [result]}}
    with pytest.raises(LocalError, match='does not bind a unique result'):
        recovery.submit(candidate)
    result['specimen'] = '肺组织'
    accepted, = recovery.submit(candidate).specialty_details.results
    assert accepted.status_excerpt == '肺组织Q7阳性'
    recovery.patient['P0001'] = '肺组织Q7阳性。肺组织Q7阳性复核记录。'
    with pytest.raises(LocalError, match='does not bind a unique result'):
        recovery.submit(candidate)


def test_grouped_molecular_report_copies_only_visible_source_lines_in_record_order():
    report = '标本甲：Q7读数28%；R2报告待核对。'
    heading = '标本甲检测报告'
    detail = '标本甲补充检测记录。'
    independent = '标本乙的独立报告。'
    payload = {'patient_spans': [{'id': 'P0001', 'text': heading}, {'id': 'P0002', 'text': report},
                                 {'id': 'P0003', 'text': detail}, {'id': 'P0004', 'text': independent}],
               'evidence': []}
    recovery = CandidateRecovery('molecular_pathology', MolecularAssessment, LocalReferences(), payload, focused=True,
                                 grouped_molecular=True)
    assessment = {'statement': '测量读数保留原单位，待核对报告解读。', 'p_refs': ['P0002']}
    raw = {'patient_findings': [{'p_refs': ['P0004']}, {'p_refs': ['P0002', 'P0001']},
                                {'p_refs': ['P0003', 'P0002']}], 'assessment': [assessment]}
    output = recovery.submit(raw)
    combined, separate = output.patient_findings
    assert combined.p_refs == ['P0001', 'P0002', 'P0003']
    assert combined.statement == f'{heading}\n{report}\n{detail}'
    assert separate.p_refs == ['P0004'] and separate.statement == independent
    assert output.assessment[0].statement == assessment['statement']
    assert output.specialty_details.results == []
    raw['patient_findings'] = [{'p_refs': ['P0002', 'P0003', 'P0002']}]
    [group] = recovery.submit(raw).patient_findings
    assert group.p_refs == ['P0002', 'P0003'] and group.statement == f'{report}\n{detail}'
    raw['patient_findings'] = [{'p_refs': ['P0002', 'P9999', 'P0002']}]
    with pytest.raises(OutputValidationError):
        recovery.submit(raw)


def rx_target(name):
    return PharmacyTarget(id=name, kind='procedure', context='Synthetic procedure', p_refs=['P0001'])


def check(target):
    return dict(target=target, status='unreviewed', assessment='Verify the source', p_refs=['P0001'])


def action(label):
    return dict(action=label, rationale='Synthetic rationale', kind='testing', intent='consider', p_refs=['P0001'])


def test_reference_only_treatment_episode_is_not_clinical_content():
    raw = {'execution_status': 'completed', 'specialty_details': {'episodes': [{'p_refs': ['P0001']}]}}
    with pytest.raises(OutputValidationError):
        boundary('primary_oncology', OncologyAssessment).submit(raw, last=True)
    valid = {'execution_status': 'completed', 'specialty_details': {'episodes': [
        {'treatment_line': 'Synthetic first line', 'p_refs': ['P0001']}]}}
    out = boundary('primary_oncology', OncologyAssessment).submit(valid, last=True)
    assert out.specialty_details.episodes[0].treatment_line == 'Synthetic first line'
    for field, value in [('treatment_line', '   '), ('stop_reason', '   '),
                         ('administration_dates_as_reported', ['']), ('components', [])]:
        episode = {'p_refs': ['P0001'], field: value}
        candidate = {'execution_status': 'completed', 'specialty_details': {'episodes': [episode]}}
        with pytest.raises(OutputValidationError):
            boundary('primary_oncology', OncologyAssessment).submit(candidate, last=True)


def test_empty_treatment_episode_is_isolated_without_removing_documented_sibling():
    episode = {'p_refs': ['P0001'], 'components': [{'name': 'ExampleDrug'}]}
    raw = {'execution_status': 'completed', 'specialty_details': {'episodes': [
        episode, {'p_refs': ['P0002']}]}}
    recovery = boundary('primary_oncology', OncologyAssessment)
    with pytest.raises(LocalError):
        recovery.submit(raw)
    result = recovery.submit({'edit_1': {'p_refs': ['P0002']}}, repair=recovery.repair, last=True)
    retained, = result.specialty_details.episodes
    assert retained.p_refs == episode['p_refs'] and retained.components[0].name == 'ExampleDrug'
    isolated, = recovery.isolated
    assert isolated.location == 'specialty_details/episodes/1'
    assert recovery.attempts[-1]['status'] == 'partial'


def test_episode_date_can_be_documented_in_a_separate_passage():
    spans = [{'id': 'P0001', 'text': '已给药，组分为虚构甲药与虚构乙药。'},
             {'id': 'P0002', 'text': '给药记录：上段联合方案给药日为2026年1月3日。'}]
    value = {'specialty_details': {'episodes': [{
        'p_refs': ['P0001', 'P0002'], 'components': [{'name': '虚构甲药'}, {'name': '虚构乙药'}],
        'administration_dates_as_reported': ['2026年1月3日'],
    }]}}
    assert not list(treatment_episode_problems(value, spans, focused=True))


def test_focused_episode_binds_date_padding_to_the_cited_spelling():
    spans = [{'id': 'P0001', 'text': '2026-1-03使用虚构甲药。'},
             {'id': 'P0002', 'text': '2026-02-04使用虚构乙药。'}]
    recovery = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                                 {'patient_spans': spans, 'evidence': []}, focused=True)
    raw = {'assessment': [{'statement': '病历记录两次独立给药。', 'p_refs': ['P0001', 'P0002']}],
           'specialty_details': {'episodes': [
               {'components': [{'name': '虚构甲药'}], 'p_refs': ['P0001'],
                'administration_dates_as_reported': ['2026-01-03']},
               {'components': [{'name': '虚构乙药'}], 'p_refs': ['P0002'],
                'administration_dates_as_reported': ['2026-02-04']},
           ]}}
    accepted = recovery.submit(raw)
    first, second = accepted.specialty_details.episodes
    assert first.administration_dates_as_reported == ['2026-1-03']
    assert first.p_refs == ['P0001']
    assert second.model_dump(exclude_defaults=True) == raw['specialty_details']['episodes'][1]
    assert recovery.original_candidate == raw and recovery.repair is None
    assert recovery.attempts[0]['episode_date_spelling_bindings'] == [
        ['specialty_details', 'episodes', 0, 'administration_dates_as_reported', 0]]


def test_focused_episode_does_not_bind_a_date_from_another_cited_source():
    spans = [{'id': 'P0001', 'text': '虚构甲药于2026-1-03给药。'},
             {'id': 'P0002', 'text': '虚构乙药于2026-1-4给药。'}]
    value = {'specialty_details': {'episodes': [{
        'components': [{'name': '虚构甲药'}], 'p_refs': ['P0001', 'P0002'],
        'administration_dates_as_reported': ['2026-01-04'],
    }]}}

    assert bind_episode_date_spellings(value, {row['id']: row['text'] for row in spans}) == []

    recovery = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                                 {'patient_spans': spans, 'evidence': []}, focused=True)
    raw = {'assessment': [{'statement': '需要核实各疗程的实际给药日期。', 'p_refs': ['P0001', 'P0002']}],
           **value}
    with pytest.raises(LocalError, match='Copy the administration dates as written'):
        recovery.submit(raw)
    assert 'episode_date_spelling_bindings' not in recovery.attempts[0]


def test_focused_episode_does_not_collapse_same_date_across_multiple_sources():
    spans = [{'id': 'P0001', 'text': '虚构甲药于2026-1-03给药。'},
             {'id': 'P0002', 'text': '虚构乙药于2026-1-03给药。'}]
    value = {'specialty_details': {'episodes': [{
        'components': [{'name': '虚构甲药'}], 'p_refs': ['P0001', 'P0002'],
        'administration_dates_as_reported': ['2026-01-03'],
    }]}}

    assert bind_episode_date_spellings(value, {row['id']: row['text'] for row in spans}) == []


def test_focused_episode_binds_same_calendar_date_with_other_dates_in_one_source():
    text = '虚构甲药于2026-1-03给药，后复查于2026-1-04，虚构乙药于2026-1-05给药。'
    spans = [{'id': 'P0001', 'text': text}]
    recovery = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                                 {'patient_spans': spans, 'evidence': []}, focused=True)
    episode = {'p_refs': ['P0001'], 'components': [{'name': '虚构乙药'}],
               'treatment_line': '一线后续阶段', 'administration_dates_as_reported': ['2026-01-05']}
    raw = {'assessment': [{'statement': '记录了两个不同给药阶段。', 'p_refs': ['P0001']}],
           'specialty_details': {'episodes': [episode]}}

    accepted = recovery.submit(raw, last=True)

    assert accepted.specialty_details.episodes[0].administration_dates_as_reported == ['2026-1-05']
    assert accepted.specialty_details.episodes[0].components[0].name == '虚构乙药'
    assert accepted.specialty_details.episodes[0].treatment_line == '一线后续阶段'
    assert recovery.attempts[0]['episode_date_spelling_bindings'] == [
        ['specialty_details', 'episodes', 0, 'administration_dates_as_reported', 0]]


def test_focused_episode_keeps_cross_source_date_attribution_ambiguous():
    spans = [{'id': 'P0001', 'text': '虚构甲药于2026-1-03给药。'},
             {'id': 'P0002', 'text': '虚构乙药于2026-1-4给药。'}]
    value = {'specialty_details': {'episodes': [{
        'components': [{'name': '虚构甲药'}], 'p_refs': ['P0001', 'P0002'],
        'administration_dates_as_reported': ['2026-01-04'],
    }]}}

    assert bind_episode_date_spellings(value, {row['id']: row['text'] for row in spans}) == []


@pytest.mark.parametrize('source_text', [
    '2026-1月使用虚构甲药。',
    '2026-1-04使用虚构甲药。',
    '记录含2026-1-3与2026-1-03。',
    '记录号为12026-1-03。',
    '记录为2026-1-03-2。',
    '记录号为RX2026-1-03A。',
    '记录号为RX-2026-1-03。',
    '记录号为2026-1-03.RX。',
])
def test_focused_episode_spelling_cannot_add_precision_or_choose_a_different_date(source_text):
    spans = [{'id': 'P0001', 'text': source_text},
             {'id': 'P0002', 'text': '2026-1-03使用虚构乙药。'}]
    recovery = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                                 {'patient_spans': spans, 'evidence': []}, focused=True)
    raw = {'assessment': [{'statement': '需要核实给药时间。', 'p_refs': ['P0001']}],
           'specialty_details': {'episodes': [{'components': [{'name': '虚构甲药'}], 'p_refs': ['P0001'],
                                              'administration_dates_as_reported': ['2026-01-03']}]}}
    with pytest.raises(LocalError, match='Copy the administration dates as written'):
        recovery.submit(raw)
    assert 'episode_date_spelling_bindings' not in recovery.attempts[0]


def test_unsupported_focused_episode_can_be_isolated_after_repair_stops():
    spans = [{'id': 'P0001', 'text': '使用虚构甲药。'}, {'id': 'P0002', 'text': '另行使用虚构乙药。'}]
    rec = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                            {'patient_spans': spans, 'evidence': []}, focused=True)
    raw = {
        'assessment': [{'statement': '病历记录先后两次独立的药物暴露。', 'p_refs': ['P0001', 'P0002']}],
        'specialty_details': {'episodes': [
            {'p_refs': ['P0001'], 'components': [{'name': '虚构甲药'}]},
            {'p_refs': ['P0002'], 'components': [{'name': '虚构乙药'}],
             'administration_dates_as_reported': ['未记录']},
        ]},
    }
    with pytest.raises(LocalError):
        rec.submit(raw)
    result = rec.retain_valid_candidate('no_progress')
    assert result is not None
    assert result.assessment[0].statement == raw['assessment'][0]['statement']
    assert [row.components[0].name for row in result.specialty_details.episodes] == ['虚构甲药']
    assert [row.location for row in rec.isolated] == ['specialty_details/episodes/1']
    assert rec.attempts[-1]['status'] == 'partial'


@pytest.mark.parametrize('invalid_dates', [
    ['2026-02-03'], ['2026-01'], ['2026-02-04'], ['2026-02-05', '未记载', 2026],
])
def test_focused_episode_date_requires_the_reported_value_in_its_sources(invalid_dates):
    spans = [{'id': 'P0001', 'text': '2026-01-03使用虚构甲药。2026-02-05复查影像。'},
             {'id': 'P0002', 'text': '2026-02-04使用虚构乙药。'}]
    rec = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                            {'patient_spans': spans, 'evidence': []}, focused=True)
    course = {'p_refs': ['P0001'], 'components': [{'name': '虚构甲药'}]}
    raw = {'assessment': [{'statement': '病历记录两次独立的药物暴露。', 'p_refs': ['P0001', 'P0002']}],
           'specialty_details': {'episodes': [{**course, 'administration_dates_as_reported': [
               '2026-01-03', *invalid_dates]}]}}
    with pytest.raises(LocalError, match='Copy the administration dates as written'):
        rec.submit(raw)
    assert rec.repair.issues[0].path == ('specialty_details', 'episodes', 0, 'administration_dates_as_reported')
    correct = rec.submit({'edit_1': ['2026-01-03']}, repair=rec.repair, last=True)
    assert correct.specialty_details.episodes[0].administration_dates_as_reported == ['2026-01-03']
    assert correct.assessment[0].statement == raw['assessment'][0]['statement']


def test_unrepaired_episode_metadata_preserves_sourced_siblings():
    spans = [{'id': 'P0001', 'text': '2026-01-03使用虚构甲药。2026-02-05复查影像。'},
             {'id': 'P0002', 'text': '2026-02-04使用虚构乙药。'}]
    recovery = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                                 {'patient_spans': spans, 'evidence': []}, focused=True)
    good = {'p_refs': ['P0002'], 'components': [{'name': '虚构乙药'}],
            'administration_dates_as_reported': ['2026-02-04']}
    bad = {'p_refs': ['P0001'], 'components': [{'name': '虚构甲药'}],
           'administration_dates_as_reported': ['2026-01-03', '2026-02-05', '未记载', 2026]}
    assessment = [{'statement': '病历记录两次独立的药物暴露。', 'p_refs': ['P0001', 'P0002']}]
    raw = {'assessment': assessment, 'specialty_details': {'episodes': [bad, good]}}
    with pytest.raises(OutputValidationError, match='reference outside the visible source view'):
        recovery.submit({**raw, 'specialty_details': {'episodes': [{**bad, 'p_refs': ['P9999']}, good]}})
    with pytest.raises(LocalError, match='Copy the administration dates as written'):
        recovery.submit(raw)
    result = recovery.retain_valid_candidate('no_progress')
    assert result is not None
    assert [row.model_dump(exclude_defaults=True) for row in result.specialty_details.episodes] == [good]
    assert result.assessment[0].statement == assessment[0]['statement']
    isolated, = recovery.isolated
    assert isolated.location == 'specialty_details/episodes/0'
    assert json.loads(isolated.submitted_json) == bad


def test_episode_repairs_clear_unrecorded_metadata_without_replacing_the_course():
    spans = [{'id': 'P0001', 'text': '2026-01-03使用虚构甲药。'},
             {'id': 'P0002', 'text': '使用虚构乙药。2026-02-05复查影像。'}]
    rec = CandidateRecovery('primary_oncology', OncologyAssessment, LocalReferences(),
                            {'patient_spans': spans, 'evidence': []}, focused=True)
    good = {'p_refs': ['P0001'], 'components': [{'name': '虚构甲药'}],
            'administration_dates_as_reported': ['2026-01-03']}
    course = {'p_refs': ['P0002'], 'components': [{'name': '虚构乙药'}], 'treatment_line': '一线'}
    raw = {'assessment': [{'statement': '病历记录两次独立的药物暴露。', 'p_refs': ['P0001', 'P0002']}],
           'specialty_details': {'episodes': [good, {**course,
               'stop_reason': '未记载', 'administration_dates_as_reported': ['2026-02-05', '未记载']}]}}
    with pytest.raises(LocalError):
        rec.submit(raw)
    repair = rec.repair
    fields = {'stop_reason': None, 'administration_dates_as_reported': []}
    assert {issue.path for issue in repair.issues} == {('specialty_details', 'episodes', 1, f) for f in fields}
    edits = {f'edit_{i}': fields[issue.path[-1]] for i, issue in enumerate(repair.issues, 1)}
    result = rec.submit(edits, repair=repair)
    assert [row.model_dump(exclude_defaults=True) for row in result.specialty_details.episodes] == [good, course]
    assert result.assessment[0].statement == raw['assessment'][0]['statement']
    assert rec.submitted == raw and not rec.isolated


def test_pharmacy_reconciliation_requires_an_explicit_semantic_entry_kind():
    recovery = boundary('oncology_pharmacy', PharmacyAssessment)
    schema = recovery.contract.schema.model_json_schema()
    entry = schema['$defs']['ReconciledMedication']
    assert 'entry_kind' in entry['required']
    medication = {'component': {'name': 'Synthetic drug'}, 'status': 'current',
                  'actual_use': 'Documented use', 'p_refs': ['P0001']}
    raw = {'execution_status': 'completed', 'specialty_details': {'reconciled_medications': [medication]}}
    with pytest.raises(OutputValidationError):
        recovery.submit(raw, last=True)
    for kind in ('medication', 'information_gap'):
        answer = {'execution_status': 'completed', 'limitations': ['Synthetic limitation'],
                  'specialty_details': {'reconciled_medications': [{**medication, 'entry_kind': kind}]}}
        assert recovery.submit(answer, last=True).specialty_details.reconciled_medications[0].entry_kind == kind
    repair_recovery = boundary('oncology_pharmacy', PharmacyAssessment)
    with pytest.raises(LocalError):
        repair_recovery.submit(raw)
    repair = repair_recovery.repair
    assert repair.schema.model_json_schema()['properties']['edit_1']['enum'] == ['medication', 'information_gap']
    with pytest.raises(ValidationError):
        repair.schema.model_validate({'edit_1': 'unknown_category'})
    repaired = repair_recovery.submit({'edit_1': 'information_gap'}, repair=repair, last=True)
    assert repaired.specialty_details.reconciled_medications[0].component.name == 'Synthetic drug'
    assert repaired.specialty_details.reconciled_medications[0].actual_use == 'Documented use'


def test_rx_reference_vocabulary_matches_retry_and_preserves_separate_note():
    targets = [rx_target('internal/a'), rx_target('internal/b')]
    refs = LocalReferences(pharmacy=targets)
    selected = refs.pharmacy_view(targets[:1])
    rec = boundary('pharmacy_delta', PharmacyDeltaOutput, refs, pharmacy_targets=selected)
    for bad in ('RX002', 'RX009', 'RX001 or RX002', 'internal/a'):
        with pytest.raises(ValidationError):
            rec.contract.schema.model_validate({'checks': [check(bad)]})
        with pytest.raises(LocalError):
            rec.submit({'checks': [check(bad)]})
        with pytest.raises(ValidationError):
            rec.repair.schema.model_validate({'edit_1': check(bad)})
    assert rec.repair.schema.model_validate({'edit_1': check('RX001')}).edit_1.target == 'RX001'
    answer = check('RX001 historical annotation')
    accepted = rec.submit({'checks': [answer]})
    assert (accepted.checks[0].target, accepted.checks[0].target_note) == ('internal/a', 'historical annotation')
    assert answer['target'] == 'RX001 historical annotation'
    empty = boundary('pharmacy_delta', PharmacyDeltaOutput, refs, pharmacy_targets=[])
    assert empty.contract.schema.model_validate({'checks': []}).checks == []
    with pytest.raises(ValidationError):
        empty.contract.schema.model_validate({'checks': [check('RX001')]})


def test_multiple_valid_rx_and_one_date_change_have_exact_receipt():
    targets = [rx_target(f'internal/{i}') for i in range(24)]
    refs = LocalReferences(pharmacy=targets)
    rec = boundary('oncology_pharmacy', PharmacyAssessment, refs, pharmacy_targets=refs.pharmacy_view(targets))
    rows = [check(k) for k in refs.by_id]
    answer = dict(execution_status='completed', specialty_details={'checks': rows},
                  patient_findings=[fact('Keep the finding')])
    with pytest.raises(LocalError):
        rec.submit(answer)
    assert len(rec.repair.issues) == 1
    patch = {'edit_1': {'observation_date': '2001-06', 'date_precision': 'month'}}
    result = rec.submit(patch, repair=rec.repair, last=True)
    receipt = rec.attempts[-1]
    assert receipt['applied_fields'] == [['patient_findings', 0, 'date_precision']]
    assert receipt['merged_candidate']['specialty_details'] == answer['specialty_details']
    assert len(result.specialty_details.checks) == 24 and not rec.isolated
    assert rec.submitted == answer and receipt['final_accepted_fields']


def test_rejected_merge_records_attempts_and_actual_changes_without_silent_isolation():
    targets = [rx_target('internal/original')]
    refs = LocalReferences(pharmacy=targets)
    rec = boundary('oncology_pharmacy', PharmacyAssessment, refs, pharmacy_targets=refs.pharmacy_view(targets))
    raw = dict(execution_status='completed', specialty_details={'checks': [check('RX999')]},
               patient_findings=[fact('Unique patient fact')])
    with pytest.raises(LocalError):
        rec.submit(raw)
    edits = {f'edit_{i}': ({'observation_date': '2001-06', 'date_precision': 'day'} if p.members else 'RX001')
             for i, p in enumerate(rec.repair.issues, 1)}
    with pytest.raises(LocalError):
        rec.submit(edits, repair=rec.repair, last=True)
    record = rec.attempts[1]
    assert rec.submitted == raw and record['status'] == 'rejected'
    assert len(record['attempted_fields']) == 3 and record['applied_fields'] == [['specialty_details', 'checks', 0, 'target']]
    assert record['rejection_reason'] and record['repair_validation_error'] and not record['final_accepted_fields']
    assert record['merged_candidate']['specialty_details']['checks'][0]['target'] == 'RX001'
    assert rec.isolated == []


def test_duplicate_pharmacy_target_and_invalid_date_reported_before_one_repair():
    targets = [rx_target('internal/a'), rx_target('internal/b')]
    refs = LocalReferences(pharmacy=targets)
    rec = boundary('oncology_pharmacy', PharmacyAssessment, refs, pharmacy_targets=refs.pharmacy_view(targets))
    raw = dict(execution_status='completed', patient_findings=[fact('Observation')],
               specialty_details={'checks': [check('RX001'), check('RX001')]})
    with pytest.raises(LocalError):
        rec.submit(raw)
    assert set(p.path for p in rec.repair.issues) == {
        ('patient_findings', 0), ('specialty_details', 'checks', 0, 'target'), ('specialty_details', 'checks', 1, 'target')}


def test_overlength_list_does_not_hide_unknown_objects_or_missing_required_sources():
    guideline = dict(provider='guideline', role='shared', query='Synthetic query')
    unknown = {**guideline, 'corpus_ids': [{'unexpected': 'Synthetic marker'}]}
    unsourced = dict(provider='oncokb', role='shared', query='Synthetic molecular question',
                     molecular={'gene':'EGFR','alteration':'L858R','tumor_type':'NSCLC'})
    for row in (unknown, unsourced):
        rec = boundary('prepare', Preparation)
        with pytest.raises(OutputValidationError):
            rec.submit({'evidence_tasks': [guideline] * 12 + [row]})
        assert rec.repair is None


def test_unsourced_specialist_content_remains_fatal_when_an_independent_field_is_invalid():
    raw = dict(execution_status='completed', assessment=[dict(statement='')], limitations=['Unknown'],
               specialty_details={'results': [dict(result_status='uncertain', **fact('Synthetic'))]})
    rec = boundary('molecular_pathology', MolecularAssessment)
    with pytest.raises(OutputValidationError):
        rec.submit(raw)
    assert rec.repair is None


def test_tool_specific_schema_and_empty_evidence_vocabulary():
    payload = {'available_guidelines': [{'corpus_id': 'synthetic-guide'}]}
    schema = boundary('prepare', Preparation, **payload).contract.schema
    task = dict(provider='guideline', role='shared', query='Synthetic question', corpus_ids=['synthetic-guide'])
    assert schema.model_validate({'evidence_tasks': [task]}).evidence_tasks
    for invalid in ({**task, 'corpus_ids':['absent']}, {**task, 'fallback_terms':['AURA3']},
                    {**task, 'p_refs':['P9999']}, {**task, 'provider':'pubmed'}):
        with pytest.raises(ValidationError):
            schema.model_validate({'evidence_tasks':[invalid]})
    assert boundary('re_review', ReReviewOutput).contract.schema.model_validate({'findings':[]})
    with pytest.raises(ValidationError):
        boundary('re_review', ReReviewOutput).contract.schema.model_validate({'findings':[], 'resolved_finding_ids':['F001']})


def test_new_action_identity_and_dangling_links_are_repaired_together():
    rec = boundary('orchestrator', ChairDraft)
    raw = dict(current_status=[dict(statement='Current synthetic patient status', p_refs=['P0001'])],
               actions=[action('Retrieve the missing report')], no_action_reason=None,
               sequence=[dict(statement='Retrieve the synthetic report first', p_refs=['P0001'], action_refs=['retrieve'])])
    with pytest.raises(LocalError):
        rec.submit(raw)
    edits = {f'edit_{i}': ('retrieve' if p.path[-1] == 'action_key' else ['retrieve'])
             for i, p in enumerate(rec.repair.issues, 1)}
    result = rec.submit(edits, repair=rec.repair, last=True)
    validate_draft_structure(result)
    assert result.actions[0].action_id == 'A1' and result.sequence[0].action_ids == ['A1']
    assert raw['actions'] == [action('Retrieve the missing report')]


def test_revision_targets_survive_reordering_and_bind_add_replace_withdraw_and_gap():
    initial = MDTDraft.model_validate(dict(current_status=[dict(statement='Original synthetic current status', p_refs=['P0001'])],
        actions=[dict(action('Complete first review'), action_id='A5'),
                 dict(action('Complete second review'), action_id='A2')]))
    refs = LocalReferences(draft=initial, revision=True)
    view = refs.draft_view(initial)
    first, second = [row['target_id'] for row in view['actions']]
    view['actions'].reverse()
    rec = boundary('revise', DraftRevision, refs, draft_to_revise=view)
    gap = dict(missing_information='The synthetic report is missing', why_it_matters='It changes the synthetic decision',
               how_to_obtain='Retrieve the complete synthetic report', responsible_specialty='Imaging',
               decision_branch='Review the synthetic options after retrieval', action_refs=['collect'])
    edit = lambda target, replacement: dict(target_id=target, reason='Fixture change', replacement=replacement)
    raw = dict(actions=[edit(second, None), edit(None, dict(action('Collect new evidence'),action_key='collect')),
                        edit(first, action('Correct the first review'))],
               sequence=[edit(None, dict(statement='Subsequent step', p_refs=['P0001'], action_refs=[first,'collect']))],
               decision_gaps=[edit(None,gap)])
    patched = apply_revision(initial, rec.submit(raw))
    validate_draft_structure(patched)
    assert [(a.action_id, a.action) for a in patched.actions] == [
        ('A5','Correct the first review'), ('A6','Collect new evidence')]
    assert patched.sequence[0].action_ids == ['A5','A6'] and patched.decision_gaps[0].action_ids == ['A6']
    assert [a.action for a in initial.actions] == ['Complete first review','Complete second review']
    stale = LocalReferences(draft=initial, revision=True).draft_view(initial)['actions'][0]['target_id']
    for invalid in ([edit(stale,None)], [edit('A999',None)], [edit(first,None), edit(first,None)],
                    [dict(index=0, replacement=None, reason='Fixture')]):
        with pytest.raises(OutputValidationError):
            rec.submit({'actions':invalid}, last=True)


def test_revision_repairs_patient_status_statement_and_source_together():
    initial = MDTDraft(current_status=[{'statement': 'Original synthetic status', 'p_refs': ['P0001']}],
                       no_action_reason='The synthetic record has no actionable clinical finding')
    refs = LocalReferences(draft=initial, revision=True)
    view = refs.draft_view(initial)
    rec = boundary('revise', DraftRevision, refs, draft_to_revise=view, evidence=[{'id': 'E0001'}])
    status_schema = rec.contract.schema.model_json_schema()['$defs']['ChairStatus']
    assert set(status_schema['required']) == {'statement', 'p_refs'}
    assert status_schema['properties']['p_refs']['minItems'] == 1
    assert status_schema['properties']['p_refs']['maxItems'] == 2
    raw = {'current_status': [{'target_id': view['current_status'][0]['target_id'],
                              'reason': 'Correct the synthetic status',
                              'replacement': {'e_refs': ['E0001']}}],
           'uncertainties': [{'target_id': None, 'reason': 'Record the related uncertainty',
                              'replacement': 'The timing of the synthetic assessment is unknown'}]}
    with pytest.raises(LocalError):
        rec.submit(raw)
    repair = rec.repair
    problem, = repair.issues
    assert problem.path == ('current_status', 0, 'replacement')
    assert problem.members == ('statement', 'p_refs')
    for patch in ({'statement': 'Corrected synthetic status', 'p_refs': []},
                  {'statement': 'Corrected synthetic status', 'p_refs': ['P9999']}):
        with pytest.raises(OutputValidationError):
            rec.submit({'edit_1': patch}, repair=repair, last=True)
    accepted = rec.submit({'edit_1': {'statement': 'Corrected synthetic status', 'p_refs': ['P0002']}},
                          repair=repair, last=True)
    revised = apply_revision(initial, accepted)
    validate_draft_structure(revised)
    assert revised.current_status[0].statement == 'Corrected synthetic status'
    assert revised.current_status[0].p_refs == ['P0002']
    assert revised.current_status[0].e_refs == ['E0001']
    assert revised.uncertainties == [raw['uncertainties'][0]['replacement']]


def test_revision_isolates_only_a_degenerate_append_and_preserves_a_valid_replacement():
    initial = MDTDraft.model_validate({
        'current_status': [{'statement': 'Original synthetic current status', 'p_refs': ['P0001']}],
        'actions': [dict(action('Complete the original synthetic review'), action_id='A1')],
    })
    refs = LocalReferences(draft=initial, revision=True)
    view = refs.draft_view(initial)
    target = view['actions'][0]['target_id']
    edit = lambda target_id, replacement: {
        'target_id': target_id, 'replacement': replacement,
        'reason': 'Address the synthetic review finding', 'finding_ids': ['F001']}
    raw = {'actions': [
        edit(target, action('Complete the corrected synthetic review')),
        edit(None, dict(action('调'), action_key='bad', rationale='左')),
    ], 'sequence': [
        edit(None, {'statement': 'This step depends only on the degenerate addition', 'p_refs': ['P0001'],
                    'action_refs': ['bad']}),
    ], 'decision_gaps': [
        edit(None, {'missing_information': 'The synthetic report remains incomplete',
                    'why_it_matters': 'It determines whether the retained review is sufficient',
                    'how_to_obtain': 'Retrieve the complete synthetic report',
                    'responsible_specialty': 'Imaging',
                    'decision_branch': 'Retain the corrected review while removing the invalid addition',
                    'action_refs': ['bad', target]}),
    ]}
    rec = CandidateRecovery('revise', DraftRevision, refs, {
        'patient_spans': [{'id': 'P0001'}], 'evidence': [],
        'draft_to_revise': view, 'findings': [{'finding_id': 'F001'}],
    })
    def validate(value):
        from mdt_v10_multi.decision import apply_revision, revision_problems
        draft = apply_revision(initial, value)
        try:
            validate_draft_structure(draft)
        except LocalError as exc:
            raise LocalError(*revision_problems(initial, value, exc.problems)) from exc
        return draft
    rec.validate = validate
    out = rec.submit(raw, last=True)
    assert [row.action for row in out.actions] == ['Complete the corrected synthetic review']
    assert len(out.sequence) == 0 and len(out.decision_gaps) == 1
    assert out.decision_gaps[0].action_ids == ['A1']
    revised = out
    assert [row.action for row in revised.actions] == ['Complete the corrected synthetic review']
    assert revised.sequence == [] and revised.decision_gaps[0].action_ids == ['A1']
    assert [row.location for row in rec.isolated] == ['actions/1', 'sequence/0']
    detected = rec.attempts[-1]['detected_problems']
    assert {tuple(row['path']) for row in detected} == {
        ('actions', 1, 'replacement', 'action'), ('actions', 1, 'replacement', 'rationale')}
    assert all(row['category'] == 'content_degenerate' for row in detected)


def test_bad_replacement_isolates_new_dependents_but_preserves_original_and_valid_status_edit():
    initial = MDTDraft.model_validate({
        'current_status': [{'statement': 'Original synthetic current status', 'p_refs': ['P0001']}],
        'actions': [dict(action('Complete the original synthetic review'), action_id='A1')],
    })
    refs = LocalReferences(draft=initial, revision=True)
    view = refs.draft_view(initial)
    action_target = view['actions'][0]['target_id']
    status_target = view['current_status'][0]['target_id']

    def edit(target_id, replacement):
        return {'target_id': target_id, 'replacement': replacement,
                'reason': 'Address the synthetic review finding', 'finding_ids': ['F001']}

    bad = dict(action('调'), action_key='bad', rationale='左')
    raw = {
        'current_status': [edit(status_target, {'statement': 'Preserve this valid corrected status',
                                                'p_refs': ['P0001']})],
        'actions': [edit(action_target, bad)],
        'sequence': [edit(None, {'statement': 'This new step uses the rejected replacement',
                                 'p_refs': ['P0001'], 'action_refs': ['bad']})],
        'decision_gaps': [edit(None, {
            'missing_information': 'The synthetic report remains incomplete',
            'why_it_matters': 'It changes the synthetic decision branch',
            'how_to_obtain': 'Retrieve the complete synthetic report',
            'responsible_specialty': 'Imaging',
            'decision_branch': 'Review the original action after retrieving the report',
            'action_refs': ['bad']})],
    }
    rec = CandidateRecovery('revise', DraftRevision, refs, {
        'patient_spans': [{'id': 'P0001'}], 'evidence': [], 'draft_to_revise': view,
        'findings': [{'finding_id': 'F001'}],
    })

    def validate(value):
        from mdt_v10_multi.decision import revision_problems
        draft = apply_revision(initial, value)
        try:
            validate_draft_structure(draft)
        except LocalError as exc:
            raise LocalError(*revision_problems(initial, value, exc.problems)) from exc
        return draft

    rec.validate = validate
    out = rec.submit(raw, last=True)
    assert out.current_status[0].statement == 'Preserve this valid corrected status'
    assert [row.action for row in out.actions] == ['Complete the original synthetic review']
    assert out.sequence == [] and out.decision_gaps[0].action_ids == []
    assert [row.location for row in rec.isolated] == ['actions/0', 'sequence/0']


@pytest.mark.parametrize('details,path', [
    ({'urgency': {'statement': '调', 'p_refs': ['P0001']}},
     ('specialty_details', 'urgency', 'statement')),
    ({'procedure_goals': [{'statement': '调', 'p_refs': ['P0001']}]},
     ('specialty_details', 'procedure_goals', 0, 'statement')),
])
def test_neurosurgery_degenerate_content_has_a_model_visible_repair_path(details, path):
    rec = boundary('neurosurgery', NeurosurgeryAssessment)
    with pytest.raises(LocalError) as caught:
        rec.submit({'specialty_details': details})
    assert [problem.path for problem in caught.value.problems] == [path]
    out = rec.submit({'edit_1': '评估合成病例的手术目标与紧迫程度'}, repair=rec.repair, last=True)
    assert out.execution_status == 'completed'


def test_clinical_applicability_replaces_execution_state_and_rejects_spoofed_or_conflicting_status():
    rec = boundary('molecular_pathology', MolecularAssessment)
    base = dict(specialty_details={}, limitations=['Synthetic limitation'])
    assert {'role', 'execution_status'}.isdisjoint(rec.contract.schema.model_fields)
    assert rec.submit(base).execution_status == 'completed'
    assert rec.submit({**base, 'applicability': 'not_applicable'}).execution_status == 'not_applicable'
    assert rec.submit({**base, 'role': 'molecular_pathology', 'execution_status': 'not_applicable'}).role == 'molecular_pathology'
    for extra in ({'role': 'imaging'}, {'execution_status': 'failed'},
                  {'execution_status': 'completed', 'applicability': 'not_applicable'},
                  {'applicability': 'not_applicable', 'proposed_actions': [{'intent': 'typo'}]}):
        with pytest.raises(OutputValidationError):
            rec.submit({**base, **extra}, last=True)


def test_sourced_specialty_details_are_clinical_content_without_requiring_duplicate_assessment():
    rec = boundary('imaging', ImagingAssessment)
    lesion = dict(statement='Synthetic lesion', location='Fixture', imaging_appearance='Enhancing', p_refs=['P0001'])
    out = rec.submit({'specialty_details': {'lesions': [lesion]}})
    assert out.execution_status == 'completed' and out.specialty_details.lesions[0].p_refs == ['P0001']
    with pytest.raises(OutputValidationError, match='completed requires'):
        rec.submit({'specialty_details': {}}, last=True)


def test_chair_collects_independent_field_and_mutual_exclusion_in_the_first_repair():
    answer = dict(current_status=[dict(statement='Current synthetic patient status', p_refs=['P0001'])],
                  actions=[{**action('Test the structured contract'), 'intent': 'mistyped', 'pharmacy_review_status': 'reviewed'}],
                  no_action_reason='No synthetic action is currently justified')
    rec = boundary('orchestrator', ChairDraft)
    with pytest.raises(LocalError):
        rec.submit(answer)
    repair = rec.repair
    assert {p.path for p in repair.issues} == {('actions', 0, 'intent'), ('no_action_reason',)}
    values = {f'edit_{i}': ('conditional' if p.path[-1] == 'intent' else None)
              for i, p in enumerate(repair.issues, 1)}
    reason = next(f'edit_{i}' for i,p in enumerate(repair.issues, 1) if p.path == ('no_action_reason',))
    with pytest.raises(ValidationError):
        repair.schema.model_validate({**values, reason: 'retain the error'})
    assert repair.prompt('Fixture').count('mistyped') == 1
    out = rec.submit(values, repair=repair, last=True)
    validate_draft_structure(out)
    assert out.actions[0].intent == 'conditional'
    assert ['actions', 0, 'pharmacy_review_status'] not in rec.attempts[-1]['final_accepted_fields']
    assert rec.submitted == answer


def test_repair_cannot_hide_unknown_nested_object_in_an_isolatable_scalar():
    targets = [rx_target('internal/a'), rx_target('internal/b')]
    refs = LocalReferences(pharmacy=targets)
    rec = boundary('pharmacy_delta', PharmacyDeltaOutput, refs, pharmacy_targets=refs.pharmacy_view(targets))
    with pytest.raises(LocalError):
        rec.submit({'checks': [check('RX887'), check('RX888')]})
    with pytest.raises(OutputValidationError, match='unexpected object'):
        rec.submit({'edit_1': 'RX001', 'edit_2': {'unknown_object': 'Synthetic'}}, repair=rec.repair, last=True)
    assert rec.attempts[-1]['status'] == 'rejected' and not rec.isolated


def test_sources_are_checked_directly_by_the_request_contract_even_without_pipeline_callback():
    rec = CandidateRecovery('prepare', Preparation, LocalReferences(), {'patient_spans': [{'id': 'P0001'}], 'evidence': []})
    for answer in ({'patient_findings': [dict(statement='Synthetic', p_refs=['P0002'])]},
                   {'limitations': ['External claim E0009']}):
        with pytest.raises(OutputValidationError, match='visible source view'):
            rec.submit(answer)
        assert rec.repair is None and rec.attempts[-1]['detected_problems']


@pytest.mark.parametrize('invalid_sibling_link', [False, True])
def test_revision_dependency_repair_preserves_completed_sibling_and_rejects_retargeting(tmp_path, invalid_sibling_link):
    from test_execution import PATIENT, ScriptedProvider, config, read
    from test_safety import RevisingProvider
    from mdt_v10_multi.pipeline import run_mdt

    draft = ScriptedProvider().reply('orchestrator', {})
    draft['no_action_reason'] = None
    draft['actions'] = [dict(action('Complete ' + key + ' synthetic review'), action_key=key)
                        for key in ('first', 'second')]
    draft['sequence'] = [dict(statement='Complete the ' + key + ' synthetic review', action_refs=[key], p_refs=['P0001'])
                         for key in ('first', 'second')]

    def step(label, target):
        return dict(statement=label, action_refs=[target], p_refs=['P0001'])

    def edit(target, replacement):
        return dict(target_id=target, replacement=replacement, reason='Synthetic revision', finding_ids=['F001'])

    def withdraw(ctx):
        old = ctx['draft_to_revise']
        a, b = [item['target_id'] for item in old['actions']]
        return {'actions': [edit(a, None)], 'sequence': [
            edit(old['sequence'][1]['target_id'], step('Preserve my valid change', 'absent' if invalid_sibling_link else b))]}

    def repair(ctx):
        old = ctx['draft_to_revise']
        a, b = [item['target_id'] for item in old['actions']]
        s0, s1 = [item['target_id'] for item in old['sequence']]
        schema = provider.requests[-1][3]
        for wrong in ([edit(s1, step('Overwrite the synthetic step', b))],
                      [edit(s0, step('Replace with a stale synthetic link', a))],
                      [edit(s0, step('Use a bare canonical synthetic ID', 'A2'))]):
            with pytest.raises(ValidationError):
                schema.model_validate({'edit_1': wrong})
        corrections = {'edit_1': [edit(s0, step('Fix the other step', b))]}
        if invalid_sibling_link:
            corrections['edit_2'] = [b]
        return corrections

    provider = RevisingProvider({'orchestrator': [draft], 'revise': [withdraw, repair]})
    result = run_mdt(PATIENT, config(budget_mode='observe'), output_root=tmp_path, provider=provider)
    revised = read(result, 'drafts/revision.json')
    assert [s['statement'] for s in revised['sequence']] == ['Fix the other step', 'Preserve my valid change']
    assert all(s['action_ids'] == ['A2'] for s in revised['sequence'])
    receipt = read(result, 'roles/revise/recovery.json')['validation_attempts'][-1]
    expected = [['sequence', 1]]
    if invalid_sibling_link:
        expected.append(['sequence', 0, 'replacement', 'action_refs'])
    assert receipt['applied_fields'] == expected
    assert receipt['allowed_scope'][0]['append_edits_for_original_rows'] == [0]
    assert read(result, 'drafts/revision_review.json')['execution']['draft_sha256'] == result.report.selected_draft_sha256


def test_missing_decision_and_bad_date_use_one_targeted_repair(tmp_path):
    from mdt_v10_multi.pipeline import run_mdt
    from test_execution import PATIENT, ScriptedProvider, config, read

    complete = ScriptedProvider().reply('orchestrator', {})
    first = {**complete, 'timeline': [fact('Synthetic timeline')]}
    del first['no_action_reason']
    patch = {'edit_1': complete['no_action_reason'],
             'edit_2': {'observation_date': '2001-06', 'date_precision': 'month'}}
    result = run_mdt(PATIENT, config(), output_root=tmp_path,
                     provider=ScriptedProvider({'orchestrator': [first, patch]}))
    attempts = read(result, 'roles/orchestrator/candidates.json')
    assert [a['status'] for a in attempts] == ['rejected', 'accepted']
    assert attempts[1]['mode'] == 'field_repair'
    assert read(result, 'drafts/initial.json')['no_action_reason'] == complete['no_action_reason']
    assert read(result, 'drafts/initial_review.json')['draft_sha256'] == result.report.selected_draft_sha256


def test_withdrawal_can_relink_an_original_step_to_an_initially_unnamed_addition(tmp_path):
    from mdt_v10_multi.pipeline import run_mdt
    from test_execution import PATIENT, ScriptedProvider, config, read
    from test_safety import RevisingProvider

    draft = ScriptedProvider().reply('orchestrator', {})
    draft['no_action_reason'] = None
    draft.update(actions=[dict(action('Complete first synthetic review'), action_key='first')],
                 sequence=[dict(statement='First step', action_refs=['first'], p_refs=['P0001'])])

    def withdraw(ctx):
        old = ctx['draft_to_revise']['actions'][0]['target_id']
        return {'actions': [dict(target_id=old, replacement=None, reason='Fixture withdrawal'),
                            dict(target_id=None, replacement=action('New check'), reason='Fixture addition')]}

    def repair(ctx):
        step = ctx['draft_to_revise']['sequence'][0]['target_id']
        return {'edit_1': 'new_check', 'edit_2': [dict(target_id=step, reason='Fixture dependency',
                replacement=dict(statement='Check when indicated', p_refs=['P0001'], action_refs=['new_check']))]}

    provider = RevisingProvider({'orchestrator': [draft], 'revise': [withdraw, repair]})
    result = run_mdt(PATIENT, config(budget_mode='observe'), output_root=tmp_path, provider=provider)
    saved = read(result, 'drafts/revision.json')
    assert [(a['action_id'], a['action']) for a in saved['actions']] == [('A2', 'New check')]
    assert saved['sequence'][0]['action_ids'] == ['A2']


def test_medication_event_errors_in_same_row_are_collected_before_retry():
    rec = boundary('prepare', Preparation)
    med = {'actual_use': 'Synthetic recorded exposure', 'component': {'name': 'Fixture'},
           'status': 'undecided', 'event_date': '2001-02-30', 'p_refs': ['P0001']}
    with pytest.raises(LocalError):
        rec.submit({'actual_medications': [med]})
    assert {p.path for p in rec.repair.issues} == {
        ('actual_medications', 0, 'status'), ('actual_medications', 0, 'event_date')}
    edits = {f'edit_{i}': ('unknown' if p.path[-1] == 'status' else '2001-02')
             for i, p in enumerate(rec.repair.issues, 1)}
    accepted = rec.submit(edits, repair=rec.repair, last=True)
    assert accepted.actual_medications[0].actual_use == med['actual_use']
    assert accepted.actual_medications[0].event_date == '2001-02'


def test_reordered_finding_view_binds_original_positions_and_rejects_foreign_ids():
    refs = LocalReferences()
    findings = [{'finding_id': 'F002'}, {'finding_id': 'F001'}]
    rec = boundary('re_review', ReReviewOutput, refs, prior_findings=findings)
    assert rec.submit({'findings': [], 'resolved_finding_ids': ['F002', 'F001']}).resolved_prior_findings == [1, 0]
    for key in ('F003', 'RX001', 'S001'):
        with pytest.raises(ValidationError):
            rec.contract.schema.model_validate({'findings': [], 'resolved_finding_ids': [key]})
        with pytest.raises(OutputValidationError):
            rec.submit({'findings': [], 'resolved_finding_ids': [key]}, last=True)


def test_archived_chair_and_review_use_the_stage_of_the_bound_contract(tmp_path):
    from scripts.v10_1_replay_interface import import_old, offline_answer

    recovery = boundary('orchestrator', MDTDraft)
    context = {'recovery': recovery, 'refs': recovery.refs}
    original = {'actions': [dict(action('Review imaging'), action_id='A7')],
                'sequence': [{'action_ids': ['A7']}]}
    imported, _ = import_old(original, context)
    assert imported['sequence'][0]['action_refs'] == [imported['actions'][0]['action_key']]
    assert original['actions'][0]['action_id'] == 'A7' and original['sequence'][0]['action_ids'] == ['A7']
    with pytest.raises(ValueError, match='stage'):
        offline_answer(context, {'run': str(tmp_path), 'stage': 're_review', 'attempt': 1})


def test_review_repairability_requires_an_explicit_boolean_and_records_type_correction():
    from mdt_v10_multi.models import AuditorOutput

    refs = LocalReferences()
    refs.add('report', 'report')
    rec = boundary('evidence_auditor', AuditorOutput, refs)
    finding = dict(severity='major', category='patient_fact', target='report', p_refs=['P0001'],
                   description='Synthetic finding', required_change='Verify the fixture', repairable_with_current_sources=1)
    for value in (1, 'false'):
        with pytest.raises(ValidationError):
            rec.contract.schema.model_validate({'findings': [{**finding, 'repairable_with_current_sources': value}]})
    with pytest.raises(LocalError):
        rec.submit({'findings': [finding]})
    with pytest.raises(ValidationError):
        rec.repair.schema.model_validate({'edit_1': 1})
    assert rec.submit({'edit_1': True}, repair=rec.repair, last=True).findings[0].repairable_with_current_sources is True
    assert rec.attempts[-1]['applied_fields'] == [['findings', 0, 'repairable_with_current_sources']]
    assert rec.merged['findings'][0]['repairable_with_current_sources'] is True


def test_archived_re_review_keeps_invalid_positions_out_of_accepted_counts(tmp_path):
    import hashlib
    import json
    from scripts.v10_1_replay_interface import offline_answer

    recovery = boundary('re_review', ReReviewOutput, prior_findings=[{'finding_id': 'F001'}, {'finding_id': 'F002'}])
    context = {'recovery': recovery, 'refs': recovery.refs}
    folder = tmp_path / 'roles' / 're_review'
    folder.mkdir(parents=True)
    entry = {'run': str(tmp_path), 'stage': 're_review', 'attempt': 1,
             'original_status': 'accepted', 'original_error': None}

    def archive(candidate, wire_candidate):
        arguments = json.dumps(wire_candidate)
        recorded = {'stage': 're_review', 'attempt': 1, 'value': candidate,
                    'status': entry['original_status'], 'error': entry['original_error']}
        receipt = {'stage': 're_review', 'wire_arguments': arguments, 'finish_reason': 'tool_calls',
                   'expected_function': 'submit_review', 'returned_function': 'submit_review'}
        for name, rows in [('candidates', [recorded]), ('provider_outputs', [receipt])]:
            (folder / f'{name}.json').write_text(json.dumps(rows))
        entry.update(candidate_file_sha256=hashlib.sha256((folder / 'candidates.json').read_bytes()).hexdigest(),
                     provider_file_sha256=hashlib.sha256((folder / 'provider_outputs.json').read_bytes()).hexdigest(),
                     wire_sha256=hashlib.sha256(arguments.encode()).hexdigest())

    for old in ([False], [True], [-1], [0.0], ['0'], '0', None):
        raw = {'findings': [], 'resolved_prior_findings': old}
        if old == [False] and type(old[0]) is bool:
            with pytest.raises(ValidationError) as invalid:
                ReReviewOutput.model_validate(raw)
            entry.update(original_status='rejected', original_error=str(invalid.value))
        archive(raw, raw)
        result, output = offline_answer(context, entry)
        assert result['result'] == 'rejected' and output is None
        if entry['original_error']:
            assert result['original_locations'] == ['resolved_prior_findings/0']
            assert result['original_location_status'] == 'located'
            entry.update(original_status='accepted', original_error=None)
    mixed = {'findings': [], 'resolved_prior_findings': [0], 'resolved_finding_ids': ['F002']}
    archive(mixed, mixed)
    assert offline_answer(context, entry)[0]['result'] == 'rejected'
    valid = {'findings': [], 'resolved_prior_findings': [1, 0]}
    archive(valid, valid)
    result, output = offline_answer(context, entry)
    assert result['result'] == 'accepted' and output.resolved_prior_findings == [1, 0]
    entry.update(original_status='rejected', original_error='Unclassified archived diagnostic')
    archive(valid, valid)
    result, _ = offline_answer(context, entry)
    assert result['original_error'] == entry['original_error'] and result['original_locations'] == []
    assert result['original_location_status'] == 'unlocated'
    archive(valid, {**valid, 'resolved_prior_findings': [True, False]})
    with pytest.raises(ValueError, match='wire'):
        offline_answer(context, entry)


def test_offline_cli_binds_re_review_to_archived_drafts_and_initial_review(tmp_path, monkeypatch):
    import json
    import sys
    import httpx
    from mdt_v10 import http
    from mdt_v10_multi.budget import StageBoyue
    from mdt_v10_multi.pipeline import run_mdt
    from scripts.v10_1_freeze_candidates import entries
    from scripts.v10_1_replay_interface import main
    from test_execution import PATIENT, config
    from test_safety import DeltaProvider

    settings = config(budget_mode='observe', api_base='https://example.invalid/v1').model_copy(update={'provider': 'boyue'})
    adapter = StageBoyue(settings, api_key='synthetic')
    fixture = DeltaProvider()
    def transport(method, url, **kwargs):
        body = kwargs['json']
        context, _ = json.JSONDecoder().raw_decode(body['messages'][1]['content'])
        reply = fixture.reply(adapter.stage, context)
        if adapter.stage == 're_review':
            reply = ({'edit_1': ['F001']} if body['tool_choice']['function']['name'].startswith('FieldCorrections_')
                     else {'findings': [], 'resolved_finding_ids': ['F001', 'F001']})
        function = {'name': body['tool_choice']['function']['name'], 'arguments': json.dumps(reply)}
        return httpx.Response(200, json={'id': 'fixture-' + function['name'], 'model': 'synthetic',
            'choices': [{'finish_reason': 'tool_calls', 'message': {'tool_calls': [{'function': function}]}}],
            'usage': {'prompt_tokens': 25, 'completion_tokens': 20}})

    monkeypatch.setattr(http, 'request', transport)
    folder = run_mdt(PATIENT, settings, output_root=tmp_path, provider=adapter).run_dir
    index, patient, out = tmp_path/'index.json', tmp_path/'input.txt', tmp_path/'offline'
    indexed = list(entries(folder, {'re_review'}))
    assert [r['original_status'] for r in indexed] == ['rejected', 'accepted']
    index.write_text(json.dumps(indexed))
    patient.write_bytes(PATIENT)
    monkeypatch.setattr(http, 'request', lambda *a, **kw: pytest.fail('offline replay dispatched a request'))
    monkeypatch.setattr(sys, 'argv', ['replay', 'offline', '--run', str(folder), '--index', str(index),
                                      '--input', str(patient), '--out', str(out)])
    main()
    receipt, = out.glob('*/replay.private.json')
    result = json.loads(receipt.read_bytes())
    assert result['provider_requests'] == 0 and [r['result'] for r in result['candidates']] == ['rejected', 'accepted']
    assert result['candidates'][0]['stage'] == 're_review'
    assert result['candidates'][1]['mode'] == 'field_repair'
    for bad_index in ([*indexed, indexed[-1]], [dict(indexed[0], original_status='accepted'), indexed[1]]):
        index.write_text(json.dumps(bad_index))
        with pytest.raises(ValueError, match='index'):
            main()
    index.write_text(json.dumps(indexed))
    for n, key, changed_value in [(1, 'schema', {}), (2, 'prompt', 'Unrelated synthetic dispatch')]:
        path = folder / 'roles/re_review' / f'request_{n}.json'
        original = path.read_bytes()
        path.write_text(json.dumps({**json.loads(original), key: changed_value}))
        with pytest.raises(ValueError, match='dispatch'):
            main()
        path.write_bytes(original)
    delta = folder/'roles/pharmacy_delta/output.json'
    saved_delta = delta.read_bytes()
    delta.write_text(json.dumps({'checks': [*json.loads(saved_delta)['checks'], check('foreign/scope')]}))
    with pytest.raises(ValueError, match='pharmacy|review'):
        main()
    delta.write_bytes(saved_delta)
    saved = folder/'drafts/initial_review.json'
    changed = json.loads(saved.read_bytes())
    changed['findings'][0]['description'] = 'Different synthetic review'
    saved.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match='review'):
        main()


def test_provider_receives_the_same_rx_domain_for_original_and_field_repair():
    from mdt_v10_multi.budget import MultiConfig, StageBoyue

    targets = [rx_target('internal/alpha'), rx_target('internal/beta')]
    refs = LocalReferences(pharmacy=targets)
    rec = boundary('pharmacy_delta', PharmacyDeltaOutput, refs, pharmacy_targets=refs.pharmacy_view(targets))
    with pytest.raises(LocalError):
        rec.submit({'checks': [check('RX999')]})
    provider = StageBoyue(MultiConfig(api_base='https://example.invalid/v1'), api_key='synthetic')
    for model in (rec.contract.schema, rec.repair.schema):
        prompt = provider.prepare_request_prompt('Synthetic request')
        body = provider._body(model, prompt)
        params = body['tools'][0]['function']['parameters']
        assert params['$defs']['PharmacyTargetId']['enum'] == ['RX001', 'RX002']
        if model is rec.repair.schema:
            assert params['properties']['edit_1']['$ref'] == '#/$defs/PharmacyCheck'
        field = params['$defs']['PharmacyCheck']['properties']['target']
        assert field['$ref'] == '#/$defs/PharmacyTargetId'
    assert rec.submit({'edit_1': check('RX002')}, repair=rec.repair, last=True).checks[0].target == targets[1].id


def test_duplicate_delta_check_cannot_be_retargeted_without_reassessment():
    targets = [rx_target(f'internal/{name}') for name in ('alpha', 'beta', 'gamma')]
    refs = LocalReferences(pharmacy=targets)
    rec = boundary('pharmacy_delta', PharmacyDeltaOutput, refs, pharmacy_targets=refs.pharmacy_view(targets))
    original = {'checks': [check('RX001'), check('RX001'), check('RX003')]}
    with pytest.raises(LocalError):
        rec.submit(original)
    repair = rec.repair
    assert [issue.path for issue in repair.issues] == [('checks', 0), ('checks', 1)]
    result = rec.submit({'edit_1': check('RX001'), 'edit_2': 'RX002'}, repair=repair, last=True)
    assert [(row.target, row.assessment) for row in result.checks] == [
        (targets[2].id, original['checks'][2]['assessment'])]
    assert [item.location for item in rec.isolated] == ['checks/0', 'checks/1']

    reassessment = {**check('RX002'), 'assessment': 'Independently checked the second target.'}
    merged = repair.apply({'edit_1': original['checks'][0], 'edit_2': reassessment})
    assert merged['checks'] == [original['checks'][0], reassessment, original['checks'][2]]
    assert repair.attempted_fields == [['checks', 0], ['checks', 1]]
    assert repair.applied_fields == [['checks', 1]]


def test_unmatched_executable_instruction_in_observations_stays_in_research_after_empty_review(tmp_path):
    from test_execution import PATIENT, ScriptedProvider, config, read
    from mdt_v10_multi.pipeline import run_mdt

    fixture = ScriptedProvider()
    text = 'Administer 17 mg of synthetic marker.'
    finding = {'statement': text, 'p_refs': ['P0001']}
    chair = {**fixture.reply('orchestrator', {}), 'timeline': [finding]}
    imaging = {**fixture.reply('imaging', {}), 'patient_findings': [finding]}
    result = run_mdt(PATIENT, config(), output_root=tmp_path,
                     provider=ScriptedProvider({'orchestrator': [chair], 'imaging': [imaging]}))
    assert read(result, 'drafts/initial_review.json')['execution']['execution_status'] == 'completed'
    assert result.report.timeline[0].statement == text
    assert text in (result.run_dir / 'report.md').read_text()
    assert text in (result.run_dir / 'drafts/research_review.md').read_text()


def test_preparation_and_specialty_details_keep_unbound_instructions_in_research(tmp_path):
    from mdt_v10_multi.pipeline import run_mdt
    from test_execution import PATIENT, ScriptedProvider, config, read

    def instruction(label):
        return f'Administer 17 mg of synthetic {label}.'

    def medication(label):
        return dict(component={'name': 'Synthetic ingredient'}, status='unknown',
                    actual_use=instruction(label), p_refs=['P0001'])

    ref = {'p_refs': ['P0001']}
    details = {
        'imaging': {'lesions': [dict(**ref, statement='Synthetic lesion', location='Fixture',
                                     imaging_appearance=instruction('appearance'))]},
        'primary_oncology': {'episodes': [dict(**ref, treatment_line=instruction('episode'))],
                             'actual_medications': [medication('exposure')]},
        'molecular_pathology': {'results': [dict(**ref, statement=instruction('assay'), result_status='pending')]},
        'radiation': {'prior_irradiation': [dict(**ref, statement=instruction('radiation'))]},
        'oncology_pharmacy': {'reconciled_medications': [
            {**medication('reconciliation'), 'entry_kind': 'medication'}]},
    }
    fixture = ScriptedProvider()
    replies = {stage: [{**fixture.reply(stage, {}), 'specialty_details': items}] for stage, items in details.items()}
    replies['prepare'] = [{**fixture.reply('prepare', {}), 'limitations': ['Ordinary limitation', instruction('limit')]}]
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=ScriptedProvider(replies))
    assert result.report.status == 'complete' and result.report.review_status == 'reviewed'
    assert 'Ordinary limitation' in result.report.initial_input_limitations
    assert 'Ordinary limitation' not in result.report.limitations
    assert read(result, 'report.json')['initial_input_limitations'] == ['Ordinary limitation', instruction('limit')]
    assert '## 病例准备阶段的资料局限' in (result.run_dir / 'report.md').read_text()
    assert all(row.record.execution_status == 'completed' for row in result.report.specialists)
    research = (result.run_dir / 'drafts/research_review.json').read_text()
    public = (result.run_dir / 'report.json').read_text() + (result.run_dir / 'report.md').read_text()
    for label in ('limit', 'appearance', 'episode', 'exposure', 'assay', 'radiation', 'reconciliation'):
        assert instruction(label) in research and instruction(label) in public
    assert read(result, 'drafts/initial_review.json')['draft_sha256'] == result.report.selected_draft_sha256


def test_historical_order_keeps_negation_and_requires_the_whole_cited_span(tmp_path):
    from mdt_v10_multi.pipeline import run_mdt
    from test_execution import ScriptedProvider, config

    sentence = 'Do not administer 17 mg of synthetic marker.'
    full = {'statement': sentence, 'p_refs': ['P0001']}
    fragment = {'statement': sentence.removeprefix('Do not '), 'p_refs': ['P0001']}
    fixture = ScriptedProvider()
    replies = {'orchestrator': [{**fixture.reply('orchestrator', {}), 'timeline': [full, fragment]}],
               'imaging': [{**fixture.reply('imaging', {}), 'patient_findings': [full, fragment]}]}
    result = run_mdt(sentence.encode(), config(), output_root=tmp_path, provider=ScriptedProvider(replies))
    assert [row.statement for row in result.report.timeline] == [sentence, sentence.removeprefix('Do not ')]
    assert [row.statement for row in result.report.specialists[0].opinion.patient_findings] == [sentence, sentence.removeprefix('Do not ')]
