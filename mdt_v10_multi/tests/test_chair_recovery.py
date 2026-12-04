"""Offline recovery invariants for the semantic Chair boundary."""
from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from mdt_v10_multi.chair_assembly import AssemblyResult
from mdt_v10_multi.chair_schema import ChairSynthesis
from mdt_v10_multi.contract import RequestContract
from mdt_v10_multi.fields import CHAIR_INPUT, STAGES
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import MDTDraft
from mdt_v10_multi.recovery import CandidateRecovery, LocalError, SemanticChairRecovery
from mdt_v10_multi.safety import validate_draft_structure
from mdt_v10_multi.validation import Problem


def payload():
    return {
        'patient_spans': [{'id': f'P{i:04d}'} for i in range(1, 4)],
        'evidence': [{'id': 'E0001'}, {'id': 'E0002'}],
        'independent_judgments': [
            {'judgment_key': 'imaging_judgment', 'source_ref': 'S002', 'role': 'imaging'},
            {'judgment_key': 'radiation_judgment', 'source_ref': 'S004', 'role': 'radiation'},
        ],
        'upstream_opinions': [
            {
                'role': 'imaging', 'execution_status': 'completed', 'source_id': 'S001',
                'opinion': {
                    'assessment': [{
                        'source_id': 'S002', 'statement': '右额叶强化灶较既往增大',
                        'p_refs': ['P0001', 'P0002'], 'e_refs': ['E0001'],
                    }],
                    'proposed_actions': [], 'specialty_details': {},
                },
            },
            {
                'role': 'radiation', 'execution_status': 'completed', 'source_id': 'S003',
                'opinion': {
                    'assessment': [{
                        'source_id': 'S004', 'statement': '局部治疗需结合既往照射记录',
                        'p_refs': ['P0002', 'P0003'], 'e_refs': ['E0001', 'E0002'],
                    }],
                    'proposed_actions': [{
                        'source_id': 'S005', 'action': '评估立体定向放射治疗',
                        'rationale': '明确既往照射范围后评估局部治疗',
                        'kind': 'radiation', 'intent': 'conditional',
                        'p_refs': ['P0003'], 'e_refs': ['E0002'],
                        'parameters': [{
                            'source_id': 'S006', 'name': '总剂量', 'value': '30', 'unit': 'Gy',
                            'e_refs': ['E0002'], 'conditions': ['脑转移局部治疗方案'],
                        }],
                    }],
                    'specialty_details': {},
                },
            },
        ],
    }


def synthesis():
    return {
        'overall_assessment': {'statement': None, 'basis_refs': ['S002']},
        'specialist_dispositions': [
            {
                'judgment_key': 'imaging_judgment', 'disposition': 'adopt',
                'rationale': '采纳影像科对病灶变化的独立判断',
                'difference': '影像科与放疗科对局部治疗时机的判断不同',
                'related_judgment_keys': ['radiation_judgment'],
            },
            {
                'judgment_key': 'radiation_judgment', 'disposition': 'correct',
                'rationale': '依据放疗科方案修正局部治疗条件', 'basis_refs': ['S005'],
            },
        ],
        'actions': [
            {
                'action_key': 'collect', 'action': '调取既往放疗记录',
                'rationale': '核对既往照射范围后再决定局部治疗',
                'kind': 'testing', 'intent': 'consider', 'priority': 'preferred',
                'basis_refs': ['S002'],
            },
            {
                'action_key': 'review', 'action': '评估立体定向放射治疗',
                'rationale': '明确既往照射范围后评估局部治疗',
                'kind': 'radiation', 'intent': 'conditional', 'priority': 'alternative',
                'basis_refs': ['S005'], 'depends_on': ['collect'],
                'coordination': '取得既往放疗记录后评估放射治疗',
                'pharmacy_conditions': ['核对围治疗期用药与监测条件'],
                'parameters': [{
                    'name': '总剂量', 'value': '30', 'unit': 'Gy',
                    'conditions': ['脑转移局部治疗方案'], 'basis_refs': ['S006'],
                }],
            },
        ],
        'unresolved_issues': [{
            'missing_information': '缺少既往照射野图',
            'why_it_matters': '影响再次局部治疗的安全性判断',
            'how_to_obtain': '调取既往放疗记录和剂量分布图',
            'responsible_specialty': '放疗科',
            'decision_branch': '取得完整记录后再决定局部治疗',
            'action_keys': ['review'],
        }],
        'no_action_reason': None,
    }


def recovery(validate=None):
    return CandidateRecovery('orchestrator', ChairSynthesis, LocalReferences(), payload(), validate=validate)


def paths(error):
    return {problem.path for problem in error.value.problems}


def test_dynamic_schema_uses_visible_s_and_j_domains_but_local_action_keys():
    assert STAGES['orchestrator'] is ChairSynthesis
    assert 'independent_judgments' in CHAIR_INPUT
    rec = recovery()
    assert isinstance(rec, SemanticChairRecovery)
    schema = rec.contract.schema.model_json_schema()
    json.dumps(schema)
    assert schema['additionalProperties'] is False
    assert schema['$defs']['ChairBasisRef']['enum'] == ['S001', 'S002', 'S003', 'S004', 'S005', 'S006']
    assert schema['$defs']['IndependentJudgment']['enum'] == ['imaging_judgment', 'radiation_judgment']
    action = schema['$defs']['ChairAction']['properties']
    assert 'enum' not in json.dumps(action['depends_on'])
    assert 'enum' not in json.dumps(schema['$defs']['UnresolvedIssue']['properties']['action_keys'])
    assert {'p_refs', 'e_refs', 'action_id', 'pharmacy_match'}.isdisjoint(action)

    valid = synthesis()
    assert rec.contract.schema.model_validate(valid)
    valid['overall_assessment']['basis_refs'] = ['S999']
    with pytest.raises(ValidationError):
        rec.contract.schema.model_validate(valid)
    with pytest.raises(ValidationError):
        rec.contract.schema.model_validate({**synthesis(), 'storage_nonce': 'private'})


def test_valid_chair_returns_canonical_draft_and_serializable_assembly_receipt():
    original = synthesis()
    raw = deepcopy(original)
    seen = []

    def validate(draft):
        seen.append(draft)
        validate_draft_structure(draft)
        return draft

    rec = recovery(validate)
    result = rec.submit(raw)

    assert isinstance(result, MDTDraft) and seen == [result]
    assert isinstance(rec.accepted_input, ChairSynthesis)
    assert isinstance(rec.assembly_result, AssemblyResult)
    assert rec.action_mapping == {'collect': 'A1', 'review': 'A2'}
    assert rec.provenance['current_status/0'] == 'inherited'
    assert rec.provenance['actions/1'] == 'unresolved'
    assert result.sequence[0].action_ids == ['A2', 'A1']
    assert result.decision_gaps[0].action_ids == ['A2']
    assert rec.semantic_report['status'] == 'PASS'
    assert rec.attempts[-1]['semantic_validation']['status'] == 'PASS'
    json.dumps(rec.assembly_result.model_dump(mode='json'), ensure_ascii=False)
    assert raw == original


def test_simultaneous_dynamic_dag_and_degenerate_errors_are_all_located():
    raw = synthesis()
    raw['overall_assessment']['basis_refs'] = ['S999']
    raw['specialist_dispositions'][0]['judgment_key'] = 'stale_judgment'
    raw['actions'][1]['depends_on'] = ['missing']
    raw['actions'][1]['rationale'] = '调'
    raw['unresolved_issues'][0]['action_keys'] = ['missing']
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    assert {
        ('overall_assessment', 'basis_refs'),
        ('specialist_dispositions', 0, 'judgment_key'),
        ('actions', 1, 'depends_on'),
        ('actions', 1, 'rationale'),
        ('unresolved_issues', 0, 'action_keys'),
    } <= paths(caught)
    assert rec.semantic_report['status'] == 'REJECT'
    assert raw == original


def test_unknown_s_repair_uses_the_same_request_snapshot():
    rec = recovery()
    raw = synthesis()
    raw['overall_assessment']['basis_refs'] = ['S999']
    with pytest.raises(LocalError):
        rec.submit(raw)
    repair_schema = rec.repair.schema.model_json_schema()
    request_schema = rec.contract.schema.model_json_schema()
    assert repair_schema['$defs']['ChairBasisRef']['enum'] == request_schema['$defs']['ChairBasisRef']['enum']
    with pytest.raises(ValidationError):
        rec.repair.schema.model_validate({'edit_1': ['S999']})
    result = rec.submit({'edit_1': ['S004']}, repair=rec.repair, last=True)
    assert result.current_status[0].statement == '局部治疗需结合既往照射记录'


def test_missing_disposition_is_an_append_only_repair_that_preserves_sibling():
    raw = synthesis()
    retained = deepcopy(raw['specialist_dispositions'][0])
    appended = deepcopy(raw['specialist_dispositions'].pop())
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    problem = next(problem for problem in caught.value.problems
                   if problem.path == ('specialist_dispositions',))
    assert problem.category == 'append_items'
    result = rec.submit({'edit_1': [appended]}, repair=rec.repair, last=True)

    assert [row.judgment_key for row in rec.accepted_input.specialist_dispositions] == [
        'imaging_judgment', 'radiation_judgment']
    assert rec.submitted['specialist_dispositions'] == [retained]
    assert result.specialist_dispositions[0].statement == retained['rationale']


def test_targeted_action_repair_preserves_non_target_action_and_issue():
    raw = synthesis()
    raw['actions'][1]['depends_on'] = ['missing']
    untouched_action = deepcopy(raw['actions'][0])
    untouched_issue = deepcopy(raw['unresolved_issues'][0])
    rec = recovery()
    with pytest.raises(LocalError):
        rec.submit(raw)
    edit = next(f'edit_{i}' for i, problem in enumerate(rec.repair.issues, 1)
                if problem.path == ('actions', 1, 'depends_on'))
    result = rec.submit({edit: ['collect']}, repair=rec.repair, last=True)
    assert rec.accepted_input.actions[0].model_dump(exclude_defaults=True, exclude_none=True) == untouched_action
    assert rec.accepted_input.unresolved_issues[0].model_dump() == untouched_issue
    assert result.actions[0].action == untouched_action['action']


def test_last_resort_isolation_removes_dependency_closure_and_stale_issue_links_only():
    raw = synthesis()
    raw['actions'][0]['rationale'] = '调'
    raw['actions'].extend([
        {
            'action_key': 'downstream', 'action': '复核局部治疗实施条件',
            'rationale': '在放射治疗评估后核对实施条件', 'kind': 'followup',
            'intent': 'conditional', 'basis_refs': ['S002'],
            'depends_on': ['review'], 'coordination': '放射治疗评估后复核实施条件',
        },
        {
            'action_key': 'sibling', 'action': '复查脑部增强磁共振',
            'rationale': '独立影像随访不依赖被隔离的行动', 'kind': 'followup',
            'intent': 'consider', 'basis_refs': ['S002'],
        },
    ])
    raw['unresolved_issues'][0]['action_keys'] = ['review', 'sibling']
    raw['unresolved_issues'].append({
        'missing_information': '缺少治疗计划剂量记录',
        'why_it_matters': '影响局部治疗参数的独立核对',
        'how_to_obtain': '从放疗系统导出完整计划',
        'responsible_specialty': '放疗科',
        'decision_branch': '保留资料缺口并等待独立核查',
        'action_keys': ['review'],
    })
    original = deepcopy(raw)
    rec = recovery()

    result = rec.submit(raw, last=True)

    assert [action.action_key for action in rec.accepted_input.actions] == ['sibling']
    assert [action.action for action in result.actions] == ['复查脑部增强磁共振']
    assert rec.action_mapping == {'sibling': 'A1'}
    assert rec.accepted_input.unresolved_issues[0].action_keys == ['sibling']
    assert rec.accepted_input.unresolved_issues[1].action_keys == []
    assert [item.location for item in rec.isolated] == ['actions/0', 'actions/1', 'actions/2']
    assert raw == original


def test_isolating_every_action_never_invents_a_no_action_decision():
    raw = synthesis()
    raw['actions'] = [raw['actions'][0]]
    raw['actions'][0]['rationale'] = '调'
    raw['unresolved_issues'] = []
    rec = recovery()
    with pytest.raises(LocalError) as caught:
        rec.submit(raw, last=True)
    assert ('no_action_reason',) in paths(caught)
    assert rec.accepted_input is None


def test_short_chinese_warning_is_audited_without_false_rejection():
    raw = synthesis()
    raw['actions'] = [{
        'action_key': 'observe', 'action': '观察', 'rationale': '病情稳定时继续随访病灶变化',
        'kind': 'followup', 'intent': 'consider', 'basis_refs': ['S002'],
    }]
    raw['unresolved_issues'] = []
    rec = recovery()
    result = rec.submit(raw)
    assert isinstance(result, MDTDraft)
    assert rec.semantic_report['status'] == 'WARNING'
    assert rec.attempts[-1]['status'] == 'accepted'
    assert rec.attempts[-1]['semantic_validation']['findings'][0]['code'] == 'short_clinical_expression'


def test_canonical_action_source_error_maps_back_to_semantic_basis_refs():
    def validate(_):
        raise LocalError(Problem(('actions', 0, 'p_refs'), 'canonical source diagnostic'))

    rec = recovery(validate)
    with pytest.raises(LocalError) as caught:
        rec.submit(synthesis())
    assert ('actions', 0, 'basis_refs') in paths(caught)


@pytest.mark.parametrize('target,replacement', [
    (('overall_assessment', 'basis_refs'), ['S002']),
    (('specialist_dispositions', 1, 'basis_refs'), ['S005']),
    (('actions', 1, 'coordination'), '取得既往放疗记录后评估放射治疗'),
])
def test_business_rule_errors_have_one_shot_targeted_repairs(target, replacement):
    raw = synthesis()
    if target == ('overall_assessment', 'basis_refs'):
        raw['overall_assessment']['basis_refs'] = ['S002', 'S004']
    elif target == ('specialist_dispositions', 1, 'basis_refs'):
        raw['specialist_dispositions'][1].pop('basis_refs')
    else:
        raw['actions'][1]['coordination'] = None
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    assert target in paths(caught)
    edit = next(f'edit_{i}' for i, problem in enumerate(rec.repair.issues, 1)
                if problem.path == target)
    result = rec.submit({edit: replacement}, repair=rec.repair, last=True)

    assert isinstance(result, MDTDraft)
    expected = deepcopy(original)
    parent = expected
    for part in target[:-1]:
        parent = parent[part]
    parent[target[-1]] = replacement
    assert rec.merged == expected


def test_statement_less_adoption_and_business_rule_are_repaired_together():
    raw = synthesis()
    raw['overall_assessment']['basis_refs'] = ['S005']
    raw['actions'][1]['coordination'] = None
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    assert {
        ('overall_assessment', 'basis_refs'),
        ('actions', 1, 'coordination'),
    } <= paths(caught)
    edits = {problem.path: f'edit_{i}' for i, problem in enumerate(rec.repair.issues, 1)}
    result = rec.submit({
        edits[('overall_assessment', 'basis_refs')]: ['S002'],
        edits[('actions', 1, 'coordination')]: '取得既往放疗记录后评估放射治疗',
    }, repair=rec.repair, last=True)

    assert isinstance(result, MDTDraft)
    expected = deepcopy(original)
    expected['overall_assessment']['basis_refs'] = ['S002']
    expected['actions'][1]['coordination'] = '取得既往放疗记录后评估放射治疗'
    assert rec.merged == expected


def test_missing_disposition_and_invalid_dependency_are_collected_together():
    raw = synthesis()
    appended = deepcopy(raw['specialist_dispositions'].pop())
    raw['actions'][1]['depends_on'] = ['missing']
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    assert {
        ('specialist_dispositions',),
        ('actions', 1, 'depends_on'),
    } <= paths(caught)
    edits = {problem.path: f'edit_{i}' for i, problem in enumerate(rec.repair.issues, 1)}
    result = rec.submit({
        edits[('actions', 1, 'depends_on')]: ['collect'],
        edits[('specialist_dispositions',)]: [appended],
    }, repair=rec.repair, last=True)
    assert isinstance(result, MDTDraft)
    assert len(rec.accepted_input.specialist_dispositions) == 2
