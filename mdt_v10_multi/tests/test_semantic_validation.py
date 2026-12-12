import json
from pathlib import Path

import pytest

from mdt_v10_multi.semantic import validate_semantics


EXPERIMENT = Path(
    'workspace/traces/v10_1_chair_semantic_reliability_20261204/'
    'frozen_9cf6cd0/controlled_experiment/invocations'
)
CALLS = {
    'D1': '20261203T202039_29019e6fffcb',
    'D2': '20261203T202339_0166d5cfda1a',
}


def draft(action='复查脑部增强MRI', rationale='明确病灶变化后再决定局部治疗'):
    return {
        'overall_assessment': {'statement': '右额叶强化病灶的性质尚待明确。'},
        'specialist_dispositions': [{
            'judgment_key': 'J001', 'disposition': 'adopt', 'rationale': '采纳影像科对病灶变化的判断。',
        }],
        'actions': [{
            'action_key': 'review',
            'action': action,
            'rationale': rationale,
            'kind': 'testing',
            'intent': 'consider',
        }],
        'no_action_reason': None,
        'unresolved_issues': [],
    }


def codes(report):
    return {row['code'] for row in report['findings']}


@pytest.mark.parametrize('label', ['D1', 'D2'])
def test_frozen_degenerate_outputs_are_rejected(label):
    path = EXPERIMENT / CALLS[label] / 'provider_outputs.json'
    if not path.exists():
        pytest.skip('frozen controlled-experiment provider output is not present')
    output = json.loads(path.read_text())[0]
    arguments = json.loads(output['wire_arguments'])
    report = validate_semantics(arguments)
    assert report['status'] == 'REJECT'
    assert 'single_character_content' in codes(report)
    assert all({'path', 'code', 'reason'} <= set(row) for row in report['findings'])
    if label == 'D1':
        assert 'extreme_reference_repetition' in codes(report)
    else:
        assert {'array_expansion', 'schema_field_name_loop', 'repeated_string_items'} <= codes(report)


def test_normal_narrative_and_uncertain_short_finding_are_not_false_positive():
    report = validate_semantics(draft())
    assert report['status'] == 'PASS', report['findings']
    assert report['findings'] == []

    long_text = (
        '对比既往增强MRI，左顶叶强化灶增大并伴周围水肿，但既往照射野图缺失，'
        '目前不能可靠区分肿瘤进展与治疗相关改变；应先复核原始图像和剂量记录，'
        '再由多学科团队讨论局部治疗与短期随访的条件。'
    )
    candidate = draft(rationale=long_text)
    candidate['overall_assessment']['statement'] = long_text
    assert validate_semantics(candidate)['status'] == 'PASS'


def test_short_clinical_expression_is_field_specific_without_a_global_minimum():
    assert validate_semantics(draft(action='观察'))['status'] == 'WARNING'
    assert validate_semantics(draft(action='复查脑部增强MRI'))['status'] == 'PASS'
    rejected = validate_semantics(draft(action='调', rationale='左'))
    assert rejected['status'] == 'REJECT'
    assert codes(rejected) == {'single_character_content'}
    assert {row['path'] for row in rejected['findings']} == {'actions/0/action', 'actions/0/rationale'}


@pytest.mark.parametrize('value', ['', '   ', 'TBD。', '具体原因：待定', 'N/A（待补）'])
def test_blank_and_placeholder_content_is_rejected(value):
    report = validate_semantics(draft(rationale=value))
    assert report['status'] == 'REJECT'
    assert codes(report) <= {'blank_content', 'placeholder_content'}
    assert report['findings'][0]['path'] == 'actions/0/rationale'


def test_reference_repetition_repeated_strings_and_array_expansion_are_distinct():
    candidate = draft()
    candidate['actions'][0]['dependency'] = {'after': ['review'] * 100}
    report = validate_semantics(candidate)
    assert 'extreme_reference_repetition' in codes(report)

    candidate = draft()
    candidate['specialist_dispositions'][0]['related_judgment_keys'] = ['J002'] * 40
    assert 'extreme_reference_repetition' in codes(validate_semantics(candidate))

    candidate = draft()
    candidate['actions'][0]['risks'] = ['出血风险需结合操作评估'] * 4
    assert 'repeated_string_items' in codes(validate_semantics(candidate))

    candidate = draft()
    candidate['actions'][0]['risks'] = [f'合成风险{i}' for i in range(600)]
    report = validate_semantics(candidate)
    assert 'array_expansion' in codes(report)
    assert report['status'] == 'REJECT'


def test_schema_field_name_loop_is_rejected_without_relying_on_string_length():
    candidate = draft()
    candidate['actions'][0]['risks'] = [
        'risks', 'rationale', 'prerequisites', 'pharmacy_conditions',
        'p_refs', 'priority', 'intent', 'kind', 'action_key', 'parameters',
        'alternatives', 'action', 'components', 'procedure', '活',
    ] * 230
    report = validate_semantics(candidate)
    assert 'schema_field_name_loop' in codes(report)
    assert report['status'] == 'REJECT'


def test_duplicate_actions_and_dependency_problems_have_precise_paths():
    candidate = draft()
    second = dict(candidate['actions'][0], action_key='review-again')
    candidate['actions'].append(second)
    report = validate_semantics(candidate)
    assert 'duplicate_action' in codes(report)
    assert 'actions/1' in {row['path'] for row in report['findings']}

    candidate = draft()
    candidate['actions'][0]['dependency'] = {'after': ['missing']}
    candidate['unresolved_issues'] = [{
        'missing_information': '缺少既往照射野图',
        'why_it_matters': '影响局部治疗选择',
        'how_to_obtain': '调取原始放疗记录',
        'responsible_specialty': '放疗科',
        'decision_branch': '取得记录后再决定',
        'action_keys': ['also-missing'],
    }]
    report = validate_semantics(candidate)
    assert report['status'] == 'REJECT'
    assert {row['path'] for row in report['findings'] if row['code'] == 'unknown_action_reference'} == {
        'actions/0/dependency/after', 'unresolved_issues/0/action_keys'}


def test_empty_decision_and_conflicting_no_action_reason_are_rejected():
    candidate = draft()
    candidate['actions'] = []
    candidate['no_action_reason'] = None
    assert validate_semantics(candidate)['status'] == 'REJECT'

    candidate = draft()
    candidate['no_action_reason'] = '当前没有需要执行的行动'
    report = validate_semantics(candidate)
    assert report['status'] == 'REJECT'
    assert 'conflicting_no_action_reason' in codes(report)


def test_non_string_dependency_is_a_located_rejection_not_a_validator_crash():
    candidate = draft()
    candidate['actions'][0]['dependency'] = {'after': [{'unexpected': 'review'}]}
    report = validate_semantics(candidate)
    assert report['status'] == 'REJECT'
    assert report['findings'] == [{
        'status': 'REJECT',
        'path': 'actions/0/dependency/after',
        'code': 'invalid_action_reference',
        'reason': 'Every action dependency must be a request-local string reference.',
    }]


def test_new_chair_adoption_and_all_local_dependency_references():
    candidate = draft()
    candidate['actions'].append({
        'action_key': 'assess', 'adopt_judgment_key': 'J002',
        'dependency': {'after': ['review'], 'condition': '在影像复核后再评估治疗条件。'},
    })
    candidate['unresolved_issues'] = [{
        'missing_information': '缺少既往原始影像', 'why_it_matters': '原始图像影响复核',
        'how_to_obtain': '调取原始影像', 'responsible_specialty': '影像科',
        'decision_branch': '取得影像后复核', 'action_keys': ['assess'],
    }]
    assert validate_semantics(candidate)['status'] == 'PASS'

    adopted = candidate['actions'][1]
    adopted['dependency'].update(after=['missing', 'missing'], condition='调')
    candidate['unresolved_issues'][0]['action_keys'] = ['also-missing']
    report = validate_semantics(candidate)
    assert report['status'] == 'REJECT'
    assert codes(report) >= {'unknown_action_reference', 'duplicate_action_reference', 'single_character_content'}
    assert not any(row['path'] == 'overall_assessment/statement' for row in report['findings'])

    adopted['dependency']['after'] = ['assess']
    candidate['unresolved_issues'][0]['action_keys'] = []
    assert 'self_dependency' in codes(validate_semantics(candidate))
