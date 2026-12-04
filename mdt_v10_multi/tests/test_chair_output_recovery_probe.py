from copy import deepcopy

from scripts.v10_1_chair_output_recovery_probe import _paths_outside_scope
from mdt_v10_multi.validation import Problem


def test_recovery_scope_preserves_existing_dispositions_with_targeted_edit_and_append():
    original = {
        'specialist_dispositions': [{'judgment_key': 'J001', 'rationale': '待'}],
        'actions': [{'action_key': 'review', 'depends_on': ['collect'], 'alternatives': ['请求原始记录。']}],
    }
    scope = [
        Problem(('specialist_dispositions',), 'Supply a missing opinion.', append_only=True),
        Problem(('specialist_dispositions', 0, 'rationale'), 'Supply the clinical rationale.'),
    ]
    repaired = deepcopy(original)
    repaired['specialist_dispositions'][0]['rationale'] = '局部治疗需核对既往照射范围。'
    repaired['specialist_dispositions'].append({'judgment_key': 'J002', 'rationale': '需要调取既往图像。'})
    assert _paths_outside_scope(original, repaired, scope) == []
    repaired['specialist_dispositions'][0]['judgment_key'] = 'J002'
    repaired['actions'][0]['depends_on'] = []
    assert _paths_outside_scope(original, repaired, scope) == [
        ['actions', 0, 'depends_on'],
        ['specialist_dispositions', 0, 'judgment_key'],
    ]


def test_recovery_scope_detects_row_withdrawal_and_json_type_change():
    old = {'actions': [{'enabled': True}, {'enabled': True}]}
    scope = [Problem(('actions',), 'Append missing action.', append_only=True)]
    assert _paths_outside_scope(old, {'actions': []}, scope) == [['actions']]
    assert _paths_outside_scope(old, {'actions': [{'enabled': 1}, {'enabled': True}]}, scope) == [
        ['actions', 0, 'enabled']
    ]
