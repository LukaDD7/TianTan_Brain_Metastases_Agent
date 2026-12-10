from copy import deepcopy
import json
from pathlib import Path

import pytest

from mdt_v10_multi.projection import (
    project_chair_context,
    trim_closure_suffix,
    validate_retention_invariants,
)


FROZEN = Path(
    'workspace/traces/v10_1_chair_semantic_reliability_20261204/'
    'frozen_9cf6cd0/controlled_experiment/revised_context.json'
)


def load_frozen():
    return json.loads(FROZEN.read_text())


def primary(context):
    return next(row for row in context['upstream_opinions'] if row['role'] == 'primary_oncology')


def paragraphs(context):
    return [
        paragraph
        for evidence in context['evidence']
        for paragraph in evidence['excerpt'].split('\n\n')
        if paragraph
    ]


@pytest.mark.skipif(not FROZEN.exists(), reason='frozen controlled-experiment context is not present')
def test_frozen_projection_filters_only_empty_episodes_and_deduplicates_exact_paragraphs():
    original = load_frozen()
    before = deepcopy(original)
    result = project_chair_context(original)
    projected = result['context']

    assert original == before
    assert projected is not original
    assert len(primary(before)['opinion']['specialty_details']['episodes']) == 32
    retained = primary(projected)['opinion']['specialty_details']['episodes']
    assert len(retained) == 8
    assert all(set(row) - {'source_id', 'p_refs', 'e_refs'} for row in retained)
    assert sum('administration_dates_as_reported' in row for row in retained) == 8

    assert len(paragraphs(projected)) == 3
    assert len(set(paragraphs(projected))) == 3
    assert len(paragraphs(before)) == 7
    assert {row['id'] for row in projected['evidence']} == {'E0001', 'E0002', 'E0003'}
    assert {row['locator'] for row in projected['evidence']} == {row['locator'] for row in before['evidence']}
    occurrences = [
        occurrence
        for row in result['audit_context']['evidence']
        for paragraph in row['dedup']['paragraphs']
        for occurrence in paragraph['occurrences']
    ]
    assert len(occurrences) == 7
    assert {row['evidence_id'] for row in occurrences} == {'E0001', 'E0002', 'E0003'}
    assert result['retention_invariants']['passed']
    assert result['retention_ledger']


@pytest.mark.skipif(not FROZEN.exists(), reason='frozen controlled-experiment context is not present')
def test_frozen_projection_retains_decision_atoms_and_registers_only_independent_judgments():
    original = load_frozen()
    result = project_chair_context(original)
    projected = result['context']
    text = json.dumps(projected, ensure_ascii=False)

    assert projected['patient_spans'] == original['patient_spans']
    for atom in (
        '右额叶微小新强化点性质待定',
        '无灌注序列',
        '2031-03-01',
        '同日日记另记暂停',
        '当日实际使用',
        '患者希望保留手部功能',
        '不能据此认定为本方案的颅外疗效',
    ):
        assert atom in text
    radiation = next(row for row in projected['upstream_opinions'] if row['role'] == 'radiation')
    pharmacy = next(row for row in projected['upstream_opinions'] if row['role'] == 'oncology_pharmacy')
    assert [row['source_id'] for row in radiation['opinion']['specialty_details']['plans']] == ['S056', 'S057']
    assert [row['source_id'] for row in pharmacy['opinion']['specialty_details']['checks']] == ['S064', 'S065']

    judgments = projected['independent_judgments']
    assert [row['judgment_key'] for row in judgments] == ['J001', 'J002', 'J003', 'J004']
    assert {row['source_ref'] for row in judgments} == {'S056', 'S057', 'S064', 'S065'}
    assert all(row['role'] in {'radiation', 'oncology_pharmacy'} for row in judgments)
    assert {row['role'] for row in projected['missing_opinions']} == {'molecular_pathology', 'neurosurgery'}
    assert not validate_retention_invariants(original, result['audit_context'], result['retention_ledger'])


def test_closure_trimming_requires_three_certain_terminal_sentences():
    text = '右额叶病灶性质待定。无灌注序列，不能鉴别治疗相关改变。完成。结束。以上。'
    assert trim_closure_suffix(text)[0] == '右额叶病灶性质待定。无灌注序列，不能鉴别治疗相关改变。'

    for uncertain in (
        '右额叶病灶性质待定。完成。结束。',
        '右额叶病灶性质待定。完成。继续观察。结束。',
        '右额叶病灶性质待定。完成。无更多。末句。',
    ):
        trimmed, removed = trim_closure_suffix(uncertain)
        assert removed is None
        assert trimmed == uncertain


def test_unclassified_fields_and_date_only_episode_are_retained_by_default():
    context = {
        'future_field': {'nested': ['preserve', 3]},
        'patient_spans': [],
        'evidence': [],
        'upstream_opinions': [{
            'role': 'primary_oncology',
            'execution_status': 'completed',
            'opinion': {
                'specialty_details': {
                    'episodes': [
                        {'source_id': 'S001', 'p_refs': ['P0001']},
                        {'source_id': 'S002', 'p_refs': ['P0001'],
                         'administration_dates_as_reported': ['2031-04-03']},
                    ],
                },
            },
        }],
    }
    result = project_chair_context(context)
    assert result['context']['future_field'] == context['future_field']
    assert len(primary(result['context'])['opinion']['specialty_details']['episodes']) == 1
    reasons = {row['reason'] for row in result['retention_ledger']}
    assert 'reference_only_episode' in reasons
    assert 'unclassified_default_retained' in reasons


@pytest.mark.skipif(not FROZEN.exists(), reason='frozen controlled-experiment context is not present')
def test_retention_invariants_detect_lost_patient_fact_and_independent_plan():
    original = load_frozen()
    result = project_chair_context(original)
    projected = result['context']
    projected['patient_spans'][4]['text'] = '右额叶病灶已确诊。'
    radiation = next(row for row in projected['upstream_opinions'] if row['role'] == 'radiation')
    radiation['opinion']['specialty_details']['plans'].pop()

    problems = validate_retention_invariants(original, projected, result['retention_ledger'])
    assert problems
    assert {row['code'] for row in problems} >= {
        'unclassified_field_changed', 'upstream_list_changed', 'judgment_registry_changed',
    }


def test_treatment_status_is_not_trimmed_and_duplicate_evidence_has_visible_equivalent():
    treatment_line = '诱导治疗。完成。结束。以上。'
    first, second = '合成指南的首段。', '合成指南的次段。'
    context = {
        'patient_spans': [{'id': 'P0001', 'text': '合成治疗记录。'}],
        'upstream_opinions': [{
            'role': 'primary_oncology', 'execution_status': 'completed',
            'opinion': {'specialty_details': {'episodes': [
                {'source_id': 'S001', 'p_refs': ['P0001'], 'treatment_line': treatment_line},
            ]}},
        }],
        'evidence': [
            {'id': 'E0001', 'excerpt': first},
            {'id': 'E0002', 'excerpt': f'{first}\n\n{second}'},
            {'id': 'E0003', 'excerpt': f'{first}\n\n{second}'},
        ],
    }
    result = project_chair_context(context)
    projected = result['context']
    retained = primary(projected)['opinion']['specialty_details']['episodes'][0]
    assert retained['treatment_line'] == treatment_line
    evidence = {row['id']: row for row in projected['evidence']}
    assert evidence['E0003']['excerpt'] == ''
    assert set(evidence['E0003']['equivalent_excerpt_refs']) == {'E0001', 'E0002'}
    assert evidence['E0002']['equivalent_excerpt_refs'] == ['E0001']


def test_decision_gap_is_an_independent_judgment_for_canonical_coverage():
    context = {
        'patient_spans': [], 'evidence': [],
        'upstream_opinions': [{
            'role': 'primary_oncology', 'execution_status': 'completed',
            'opinion': {'decision_gaps': [{
                'source_id': 'S010', 'missing_information': '合成资料',
                'why_it_matters': '影响分支', 'how_to_obtain': '调取资料',
                'responsible_specialty': '主诊', 'decision_branch': '取得后决定', 'p_refs': ['P0001'],
            }]},
        }],
    }
    result = project_chair_context(context)
    assert result['context']['independent_judgments'] == [
        {'judgment_key': 'J001', 'source_ref': 'S010', 'role': 'primary_oncology'},
    ]
