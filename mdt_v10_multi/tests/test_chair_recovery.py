"""Offline recovery invariants for the semantic Chair boundary."""
from copy import deepcopy
import json

import pytest
from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.chair_assembly import AssemblyResult, assemble_chair_draft, chair_binding
from mdt_v10_multi.chair_schema import ChairSynthesis
from mdt_v10_multi.fields import CHAIR_INPUT, STAGES
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import MDTDraft
from mdt_v10_multi.recovery import CandidateRecovery, LocalError, SemanticChairRecovery
from mdt_v10_multi.safety import action_quantity_problems, sequence_quantity_problems, validate_draft_structure
from mdt_v10_multi.validation import Problem


def payload():
    return {
        'patient_spans': [{'id': f'P{i:04d}'} for i in range(1, 4)],
        'evidence': [{'id': 'E0001'}, {'id': 'E0002'}],
        'independent_judgments': [
            {'judgment_key': 'imaging_judgment', 'source_ref': 'S002', 'role': 'imaging'},
            {'judgment_key': 'radiation_judgment', 'source_ref': 'S004', 'role': 'radiation'},
            {'judgment_key': 'radiation_proposal', 'source_ref': 'S005', 'role': 'radiation'},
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
        'overall_assessment': {'statement': '影像提示病灶变化，局部治疗决策仍取决于既往照射记录。'},
        'specialist_dispositions': [
            {
                'judgment_key': 'imaging_judgment', 'disposition': 'adopt',
                'rationale': '采纳影像科对病灶变化的独立判断',
                'difference': '影像科与放疗科对局部治疗时机的判断不同',
                'related_judgment_keys': ['radiation_judgment'],
            },
            {
                'judgment_key': 'radiation_judgment', 'disposition': 'correct',
                'rationale': '依据放疗科方案修正局部治疗条件',
            },
        ],
        'actions': [
            {
                'action_key': 'collect', 'action': '调取既往放疗记录',
                'rationale': '核对既往照射范围后再决定局部治疗',
                'kind': 'testing', 'intent': 'consider', 'priority': 'preferred',
            },
            {
                'action_key': 'review', 'adopt_judgment_key': 'radiation_proposal', 'depends_on': ['collect'],
                'coordination': '取得既往放疗记录后评估放射治疗',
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


def recovery(validate=None, *, proposal_key='radiation_proposal', evidence=True):
    binding = payload()
    if not evidence:
        binding['evidence'] = []
        for upstream in binding['upstream_opinions']:
            for judgment in upstream['opinion']['assessment'] + upstream['opinion']['proposed_actions']:
                judgment['e_refs'] = []
                judgment.pop('parameters', None)
    binding['independent_judgments'][2]['judgment_key'] = proposal_key
    refs = LocalReferences()
    refs.add('specialists/radiation/proposed_actions/0', 'S005')
    refs.chair_binding = binding
    context = {
        **binding,
        'independent_judgments': [
            {key: value for key, value in row.items() if key != 'source_ref'}
            for row in binding['independent_judgments']
        ],
    }
    return CandidateRecovery('orchestrator', ChairSynthesis, refs, context, validate=validate)


def paths(error):
    return {problem.path for problem in error.value.problems}


def test_canonical_inheritance_uses_visible_accepted_sources_with_original_paths():
    binding = payload()
    findings = [
        {'source_id': 'S007', 'statement': '右额叶新强化点性质待定。', 'p_refs': ['P0001']},
        {'source_id': 'S008', 'statement': '报告提示水肿，原始图像仍待调取。', 'p_refs': ['P0002']},
    ]
    binding['upstream_opinions'][1]['opinion']['patient_findings'] = findings
    _, paths_by_judgment = chair_binding(binding)
    binding['source_paths'] = {
        'S008': 'specialists/radiation/patient_findings/1',
        'S006': 'specialists/radiation/proposed_actions/0/parameters/0',
        **{row['source_ref']: row['path'] for row in paths_by_judgment.values()},
    }
    assembled = assemble_chair_draft(synthesis(), binding)
    assert [row.statement for row in assembled.draft.timeline] == [findings[1]['statement']]
    assert assembled.draft.timeline[0].p_refs == ['P0002']
    assert [row.action_id for row in assembled.draft.actions] == ['A1', 'A2']
    assert 'S007' not in chair_binding(binding)[0]
    binding['source_paths']['S008'] = 'specialists/radiation/patient_findings/0'
    with pytest.raises(ValueError, match='conflicting canonical path'):
        assemble_chair_draft(synthesis(), binding)


def test_dynamic_schema_limits_sources_and_judgment_keys_and_preserves_local_action_keys():
    assert STAGES['orchestrator'] is ChairSynthesis
    assert 'independent_judgments' in CHAIR_INPUT
    rec = recovery()
    assert isinstance(rec, SemanticChairRecovery)
    schema = rec.contract.schema.model_json_schema()
    json.dumps(schema)
    assert schema['additionalProperties'] is False
    assert schema['$defs']['IndependentJudgment']['enum'] == [
        'imaging_judgment', 'radiation_judgment', 'radiation_proposal',
    ]
    assert schema['$defs']['AdoptableProposal']['const'] == 'radiation_proposal'
    action = schema['$defs']['ChairAction']['properties']
    assert 'enum' not in json.dumps(action['depends_on'])
    assert 'enum' not in json.dumps(schema['$defs']['UnresolvedIssue']['properties']['action_keys'])
    assert set(schema['$defs']['OverallAssessment']['properties']) == {'statement', 'p_refs', 'e_refs'}
    assert {'p_refs', 'e_refs'}.isdisjoint(action)
    for private_field in ('basis_refs', 'action_id', 'parameters',
                          'pharmacy_conditions', 'pharmacy_change', 'pharmacy_match'):
        assert f'"{private_field}"' not in json.dumps(schema)

    valid = synthesis()
    assert rec.contract.schema.model_validate(valid)
    valid['actions'][1]['adopt_judgment_key'] = 'radiation_judgment'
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
    assert rec.provenance['current_status/0'] == 'unresolved'
    assert rec.provenance['actions/1'] == 'inherited'
    assert rec.assembly_result.adopted_from == {'A2': 'specialists/radiation/proposed_actions/0'}
    assert result.sequence[0].action_ids == ['A2', 'A1']
    assert result.decision_gaps[0].action_ids == ['A2']
    assert rec.semantic_report['status'] == 'PASS'
    assert rec.attempts[-1]['semantic_validation']['status'] == 'PASS'
    json.dumps(rec.assembly_result.model_dump(mode='json'), ensure_ascii=False)
    assert raw == original


def test_chair_overview_binds_only_visible_patient_and_evidence_references():
    raw = synthesis()
    overview = dict(raw['overall_assessment'], p_refs=['P0001'], e_refs=['E0001'])
    raw['overall_assessment'] = overview
    rec = recovery()
    status = rec.submit(raw).current_status[0]
    assert status.source_status is None
    assert status.p_refs == ['P0001'] and status.e_refs == ['E0001']
    assert rec.provenance['current_status/0'] == 'direct'

    for field, invalid in [('p_refs', 'P9999'), ('e_refs', 'E9999'), ('e_refs', 'P0001')]:
        invalid_row = {**raw, 'overall_assessment': {**overview, field: [invalid]}}
        with pytest.raises(ValidationError):
            rec.contract.schema.model_validate(invalid_row)


@pytest.mark.parametrize('evidence,patient_refs,evidence_refs,fixed_evidence', [
    (False, ['P0001', 'P0001'], ['E0001'], []),
    (True, ['P9999'], ['E9999'], ['E0001']),
    (True, ['P0001', 'P0001'], ['E0001', 'E0001'], ['E0001']),
])
def test_chair_repairs_references_without_reopening_unrelated_fields(evidence, patient_refs, evidence_refs, fixed_evidence):
    raw = synthesis()
    overview = raw['overall_assessment']
    overview.update(p_refs=patient_refs, e_refs=evidence_refs)
    original = deepcopy(raw)
    rec = recovery(evidence=evidence)
    patient_path = ('overall_assessment', 'p_refs')
    evidence_path = ('overall_assessment', 'e_refs')

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    assert paths(caught) == {patient_path, evidence_path}
    edits = {problem.path: f'edit_{i}' for i, problem in enumerate(rec.repair.issues, 1)}
    result = rec.submit({edits[patient_path]: ['P0001'], edits[evidence_path]: fixed_evidence},
                        repair=rec.repair, last=True)

    expected = deepcopy(original)
    expected['overall_assessment'].update(p_refs=['P0001'], e_refs=fixed_evidence)
    assert rec.merged == expected and raw == original
    assert result.current_status[0].p_refs == ['P0001']
    assert result.current_status[0].e_refs == fixed_evidence


def test_simultaneous_dynamic_dag_and_degenerate_errors_are_all_located():
    raw = synthesis()
    raw['overall_assessment']['statement'] = None
    raw['specialist_dispositions'][0]['judgment_key'] = 'stale_judgment'
    raw['actions'][1]['depends_on'] = ['missing']
    raw['actions'][0]['rationale'] = '调'
    raw['actions'][1]['adopt_judgment_key'] = 'radiation_judgment'
    raw['unresolved_issues'][0]['action_keys'] = ['missing']
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    assert {
        ('overall_assessment', 'statement'),
        ('specialist_dispositions', 0, 'judgment_key'),
        ('actions', 1, 'depends_on'),
        ('actions', 0, 'rationale'),
        ('actions', 1, 'adopt_judgment_key'),
        ('unresolved_issues', 0, 'action_keys'),
    } <= paths(caught)
    assert rec.semantic_report['status'] == 'REJECT'
    assert raw == original


def test_proposal_repair_uses_same_snapshot_and_cannot_move_between_requests():
    rec = recovery()
    raw = synthesis()
    raw['actions'][1]['adopt_judgment_key'] = 'stale_judgment'
    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    assert paths(caught) == {('actions', 1, 'adopt_judgment_key')}
    repair_schema = rec.repair.schema.model_json_schema()
    request_schema = rec.contract.schema.model_json_schema()
    assert repair_schema['$defs']['AdoptableProposal'] == request_schema['$defs']['AdoptableProposal']
    sibling = recovery(proposal_key='other_proposal')
    with pytest.raises(LocalError):
        sibling.submit(synthesis())
    with pytest.raises(OutputValidationError, match='does not belong to this request'):
        sibling.submit({'edit_1': 'radiation_proposal'}, repair=rec.repair)
    with pytest.raises(ValidationError):
        rec.repair.schema.model_validate({'edit_1': 'other_proposal'})
    with pytest.raises(ValidationError):
        sibling.repair.schema.model_validate({'edit_1': 'radiation_proposal'})
    result = rec.submit({'edit_1': 'radiation_proposal'}, repair=rec.repair, last=True)
    assert result.actions[1].action == '评估立体定向放射治疗'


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
            'intent': 'conditional',
            'depends_on': ['review'], 'coordination': '放射治疗评估后复核实施条件',
        },
        {
            'action_key': 'sibling', 'action': '复查脑部增强磁共振',
            'rationale': '独立影像随访不依赖被隔离的行动', 'kind': 'followup',
            'intent': 'consider',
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
    assert [json.loads(item.submitted_json) for item in rec.isolated] == original['actions'][:3]
    assert rec.attempts[-1]['status'] == 'partial'
    assert raw == original


def test_last_resort_isolation_removes_unknown_dependency_and_its_descendants():
    raw = synthesis()
    raw['actions'][1]['depends_on'] = ['missing']
    raw['actions'].append({
        'action_key': 'downstream', 'action': '复核局部治疗实施条件',
        'rationale': '在放射治疗评估后核对实施条件', 'kind': 'followup', 'intent': 'conditional',
        'depends_on': ['review'], 'coordination': '放射治疗评估后复核实施条件',
    })
    raw['unresolved_issues'][0]['action_keys'] = ['downstream', 'collect']
    original = deepcopy(raw)
    rec = recovery()

    result = rec.submit(raw, last=True)

    assert [action.action for action in result.actions] == [original['actions'][0]['action']]
    assert rec.action_mapping == {'collect': 'A1'}
    assert result.decision_gaps[0].action_ids == ['A1']
    assert [item.location for item in rec.isolated] == ['actions/1', 'actions/2']
    assert [json.loads(item.submitted_json) for item in rec.isolated] == original['actions'][1:]
    assert rec.attempts[-1]['status'] == 'partial'
    assert raw == original


def test_chair_isolation_preserves_issue_links_across_validation_passes():
    raw = synthesis()
    raw['actions'][1].update(depends_on=[], coordination=None)
    raw['actions'].extend([
        {**raw['actions'][0], 'action': '核对记录中报告的照射范围'},
        {**raw['actions'][0], 'action_key': 'comparison', 'action': '调取对照影像'},
    ])
    raw['unresolved_issues'][0]['action_keys'] = ['collect', 'review', 'comparison']

    def validate(draft):
        for index, row in enumerate(draft.actions):
            if row.action == '评估立体定向放射治疗':
                raise LocalError(Problem(('actions', index, 'parameters'), 'Additional source check failed.',
                                         isolate=('actions', index)))
        return draft

    rec = recovery(validate)
    result = rec.submit(raw, last=True)

    assert rec.action_mapping == {'comparison': 'A1'}
    assert result.decision_gaps[0].action_ids == ['A1']
    assert {item.location for item in rec.isolated} == {'actions/0', 'actions/1', 'actions/2'}
    assert [path for path in rec.final_fields if path[:3] == ['unresolved_issues', 0, 'action_keys']] == [
        ['unresolved_issues', 0, 'action_keys', 2],
    ]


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
        'kind': 'followup', 'intent': 'consider',
    }]
    raw['unresolved_issues'] = []
    rec = recovery()
    result = rec.submit(raw)
    assert isinstance(result, MDTDraft)
    assert rec.semantic_report['status'] == 'WARNING'
    assert rec.attempts[-1]['status'] == 'accepted'
    assert rec.attempts[-1]['semantic_validation']['findings'][0]['code'] == 'short_clinical_expression'


def test_inherited_action_source_error_can_only_reselect_the_proposal():
    def validate(_):
        raise LocalError(Problem(('actions', 1, 'p_refs'), 'canonical source diagnostic'))

    rec = recovery(validate)
    with pytest.raises(LocalError) as caught:
        rec.submit(synthesis())
    assert paths(caught) == {('actions', 1, 'adopt_judgment_key')}
    assert rec.repair.schema.model_json_schema()['$defs']['AdoptableProposal']['const'] == 'radiation_proposal'


@pytest.mark.parametrize('unsafe_coordination', [False, True])
def test_chair_can_rewrite_an_adopted_action_with_unsafe_inherited_quantities(unsafe_coordination):
    def validate(draft):
        problems = [
            issue for i, row in enumerate(draft.actions)
            for issue in action_quantity_problems(row.model_dump(), ('actions', i), {}, {})
        ]
        problems.extend(issue for i, row in enumerate(draft.sequence)
                        for issue in sequence_quantity_problems(row, ('sequence', i), {}))
        if problems:
            raise LocalError(*problems)
        return draft

    rec = recovery(validate, evidence=False)
    proposal = rec.binding['upstream_opinions'][1]['opinion']['proposed_actions'][0]
    proposal['risks'] = ['需要每3个月复查。']
    raw = synthesis()
    if unsafe_coordination:
        raw['actions'][1]['coordination'] = '取得记录后每3个月复查。'

    with pytest.raises(LocalError) as exc:
        rec.submit(raw)
    assert paths(exc) == {('actions', 1)}
    assert 'executable quantity in risks' in str(exc.value)
    if unsafe_coordination:
        assert 'coordination text' in str(exc.value)
        assert rec.retain_valid_candidate('no_progress') is None
    else:
        assert exc.value.problems[0].isolate == ('actions', 1)
    repair = rec.repair
    correction = {'action': '取得放疗记录后讨论局部治疗。', 'rationale': '需核对既往照射范围及重复照射风险。',
                  'kind': 'radiation', 'intent': 'conditional'}
    if unsafe_coordination:
        with pytest.raises(ValidationError, match='coordination'):
            repair.apply({'edit_1': correction})
        assert repair.valid_edits({'edit_1': correction}) == raw
        correction['coordination'] = '取得完整既往放疗资料后评估。'
    else:
        with pytest.raises(OutputValidationError, match='unexpected object or fields'):
            repair.apply({'edit_1': {**correction, 'coordination': '改写已有效的顺序。'}})
    for forbidden in ('action_key', 'adopt_judgment_key', 'depends_on'):
        with pytest.raises(OutputValidationError, match='unexpected object or fields'):
            repair.apply({'edit_1': {**correction, forbidden: raw['actions'][1][forbidden]}})

    result = rec.submit({'edit_1': correction}, repair=repair)
    assert repair.applied_fields == [['actions', 1]]
    merged = {key: value for key, value in raw['actions'][1].items() if key != 'adopt_judgment_key'}
    merged.update(correction)
    assert rec.merged == {**raw, 'actions': [raw['actions'][0], merged]}
    assert result.actions[1].source_status == 'unresolved'
    assert result.actions[1].parameters == [] and result.actions[1].p_refs == []
    assert result.sequence[0].action_ids == ['A2', 'A1']
    assert result.sequence[0].statement == merged['coordination']
    assert result.decision_gaps[0].action_ids == ['A2']
    assert rec.assembly_result.adopted_from == {}
    assert proposal['risks'] == ['需要每3个月复查。']


@pytest.mark.parametrize('target,invalid,replacement', [
    (('overall_assessment', 'statement'), None, '影像变化仍需结合既往治疗记录综合判断。'),
    (('actions', 1, 'coordination'), None, '取得既往放疗记录后评估放射治疗'),
])
def test_contract_errors_have_one_shot_targeted_repairs(target, invalid, replacement):
    raw = synthesis()
    row = raw
    for part in target[:-1]:
        row = row[part]
    row[target[-1]] = invalid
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


@pytest.mark.parametrize('difference, keys', [
    (None, []),
    ('影像科确认病灶变化，放疗科需先复核既往受量再决定局部干预。', ['radiation_judgment']),
])
@pytest.mark.parametrize('missing', ['difference', 'related_judgment_keys'])
def test_incomplete_difference_can_be_completed_or_cleared(difference, keys, missing):
    raw = synthesis()
    raw['overall_assessment']['statement'] = None
    raw['specialist_dispositions'][0][missing] = None if missing == 'difference' else []
    rec = recovery()
    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    target = ('specialist_dispositions', 0)
    assert paths(caught) == {('overall_assessment', 'statement'), target}
    repair = rec.repair
    edits = {p.path: f'edit_{i}' for i, p in enumerate(repair.issues, 1)}
    summary = '影像提示病灶变化，复核照射记录后评估局部治疗。'
    pair = {'difference': difference, 'related_judgment_keys': keys}
    changes = {edits[('overall_assessment', 'statement')]: summary, edits[target]: pair}

    with pytest.raises(OutputValidationError, match='unexpected object or fields'):
        rec.submit({**changes, edits[target]: {**pair, 'judgment_key': 'radiation_judgment'}}, repair=repair)
    invalid_pair = {'difference': summary, 'related_judgment_keys': []}
    with pytest.raises(ValidationError, match='difference requires related_judgment_keys'):
        repair.schema.model_validate({**changes, edits[target]: invalid_pair})
    with pytest.raises(LocalError):
        rec.submit({**changes, edits[target]: {'difference': summary,
                   'related_judgment_keys': ['foreign_judgment']}}, repair=repair)
    assert rec.accepted_input is None
    assert rec.merged['overall_assessment']['statement'] == summary
    assert rec.merged['specialist_dispositions'] == raw['specialist_dispositions']
    assert [problem.path for problem in rec.repair.issues] == [target]
    with pytest.raises(OutputValidationError, match='does not belong to this request'):
        rec.submit(changes, repair=repair)

    result = rec.submit({'edit_1': pair}, repair=rec.repair)
    assert len(result.specialist_differences) == int(difference is not None)
    expected = deepcopy(raw)
    expected['overall_assessment']['statement'] = summary
    expected['specialist_dispositions'][0].update(pair)
    assert rec.merged == expected


def test_missing_summary_and_adopted_action_coordination_are_repaired_together():
    raw = synthesis()
    raw['overall_assessment']['statement'] = None
    raw['actions'][1]['coordination'] = None
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)
    assert {
        ('overall_assessment', 'statement'),
        ('actions', 1, 'coordination'),
    } <= paths(caught)
    edits = {problem.path: f'edit_{i}' for i, problem in enumerate(rec.repair.issues, 1)}
    result = rec.submit({
        edits[('overall_assessment', 'statement')]: synthesis()['overall_assessment']['statement'],
        edits[('actions', 1, 'coordination')]: '取得既往放疗记录后评估放射治疗',
    }, repair=rec.repair, last=True)

    assert isinstance(result, MDTDraft)
    expected = deepcopy(original)
    expected['overall_assessment']['statement'] = synthesis()['overall_assessment']['statement']
    expected['actions'][1]['coordination'] = '取得既往放疗记录后评估放射治疗'
    assert rec.merged == expected


@pytest.mark.parametrize('wrapper', ['{}', '`{}。`', '```json\n{}\n```', '~~~json\n{}\n~~~', '﹛{}﹜', '{}。', None])
def test_chair_coordination_patch_requires_prose_and_preserves_independent_action(wrapper):
    raw = synthesis()
    action = raw['actions'][1]
    coordination = action.pop('coordination')
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError):
        rec.submit(raw)
    alternatives = rec.repair.schema.model_json_schema()['properties']['edit_1']['anyOf']
    assert {item['type'] for item in alternatives} == {'string', 'null'}
    serialized = json.dumps({**action, 'coordination': f'＂{coordination}＂'}, ensure_ascii=False)
    if wrapper == '﹛{}﹜':
        serialized = json.dumps({**action, 'coordination': coordination}, ensure_ascii=False)[1:-1]
    invalid_prose = wrapper.format(serialized) if wrapper else json.dumps(serialized, ensure_ascii=False)
    with pytest.raises(LocalError) as caught:
        rec.submit({'edit_1': invalid_prose}, repair=rec.repair)
    assert paths(caught) == {('actions', 1, 'coordination')}
    assert caught.value.problems[0].category == 'non_narrative_content'

    result = rec.submit({'edit_1': coordination}, repair=rec.repair, last=True)
    assert result.sequence[0].statement == coordination
    assert result.sequence[0].action_ids == ['A2', 'A1']
    assert rec.merged['actions'][0] == original['actions'][0]
    assert rec.merged['unresolved_issues'] == original['unresolved_issues']
    assert raw == original


def test_wrong_kind_proposal_and_invalid_dependency_are_collected_together():
    raw = synthesis()
    raw['actions'][1]['adopt_judgment_key'] = 'radiation_judgment'
    raw['actions'][1]['depends_on'] = ['missing']
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    assert {
        ('actions', 1, 'adopt_judgment_key'),
        ('actions', 1, 'depends_on'),
    } <= paths(caught)
    edits = {problem.path: f'edit_{i}' for i, problem in enumerate(rec.repair.issues, 1)}
    result = rec.submit({
        edits[('actions', 1, 'depends_on')]: ['collect'],
        edits[('actions', 1, 'adopt_judgment_key')]: 'radiation_proposal',
    }, repair=rec.repair, last=True)
    assert isinstance(result, MDTDraft)
    assert len(rec.accepted_input.specialist_dispositions) == 2


def test_dependency_repair_does_not_reopen_matching_assessment_text():
    raw = synthesis()
    raw['overall_assessment']['statement'] = 'missing'
    raw['actions'][1]['depends_on'] = ['missing']
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    assert paths(caught) == {('actions', 1, 'depends_on')}
    result = rec.submit({'edit_1': ['collect']}, repair=rec.repair, last=True)
    assert isinstance(result, MDTDraft)
    expected = deepcopy(original)
    expected['actions'][1]['depends_on'] = ['collect']
    assert rec.merged == expected
    assert raw == original


def test_disposition_binding_issues_survive_independently_invalid_fields():
    raw = synthesis()
    raw['specialist_dispositions'][0]['related_judgment_keys'] = ['imaging_judgment']
    raw['specialist_dispositions'][1]['judgment_key'] = 'imaging_judgment'
    raw['actions'][1]['depends_on'] = ['missing']
    raw['unresolved_issues'][0]['why_it_matters'] = None
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    replacements = {
        ('specialist_dispositions', 0, 'related_judgment_keys'): ['radiation_judgment'],
        ('specialist_dispositions', 1, 'judgment_key'): 'radiation_judgment',
        ('actions', 1, 'depends_on'): ['collect'],
        ('unresolved_issues', 0, 'why_it_matters'): '影响局部治疗的可行性和风险判断',
    }
    assert paths(caught) == replacements.keys()
    edits = {f'edit_{i}': replacements[problem.path] for i, problem in enumerate(rec.repair.issues, 1)}
    result = rec.submit(edits, repair=rec.repair, last=True)
    assert isinstance(result, MDTDraft)
    expected = deepcopy(original)
    expected['specialist_dispositions'][0]['related_judgment_keys'] = ['radiation_judgment']
    expected['specialist_dispositions'][1]['judgment_key'] = 'radiation_judgment'
    expected['actions'][1]['depends_on'] = ['collect']
    expected['unresolved_issues'][0]['why_it_matters'] = replacements[('unresolved_issues', 0, 'why_it_matters')]
    assert rec.merged == expected
    assert raw == original


def test_cycle_repair_does_not_open_unrelated_action_rows():
    raw = synthesis()
    raw['actions'][0].update(depends_on=['review'], coordination='放疗评估后核对既往照射资料。')
    raw['actions'][1]['coordination'] = '协调当前放疗评估和照射记录审核。'
    raw['actions'].append({
        'action_key': 'sibling', 'action': '安排独立影像复查',
        'rationale': '随访病灶变化以更新影像评估', 'kind': 'followup', 'intent': 'consider',
    })
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    assert paths(caught) == {('actions', 1, 'depends_on')}
    assert rec.repair.issues[0].category == 'dependency_cycle'
    result = rec.submit({'edit_1': []}, repair=rec.repair, last=True)
    assert isinstance(result, MDTDraft)
    expected = deepcopy(original)
    expected['actions'][1]['depends_on'] = []
    assert rec.merged == expected
    assert raw == original


def test_corrupt_judgment_registry_blocks_candidate_admission_and_repair():
    rec = recovery()
    rec.binding['independent_judgments'][0]['source_ref'] = 'unavailable_source'
    raw = synthesis()
    raw['actions'][1]['depends_on'] = ['missing']

    with pytest.raises(OutputValidationError, match='invalid Chair binding snapshot'):
        rec.submit(raw)

    assert rec.repair is None
    assert rec.accepted_input is None
    assert rec.attempts[-1]['status'] == 'rejected'
    assert rec.attempts[-1]['detected_problems'][0]['allowed_fields'] == []


def test_cycle_quarantine_preserves_independent_action_and_its_issue_link():
    raw = synthesis()
    raw['actions'][0].update(depends_on=['review'], coordination='放疗评估后核对既往照射资料。')
    raw['actions'].append({
        'action_key': 'dependent', 'action': '核对后续局部治疗实施条件',
        'rationale': '基于取得的既往资料核对后续局部治疗的实施条件',
        'kind': 'followup', 'intent': 'conditional', 'depends_on': ['collect'],
        'coordination': '在既往资料核对后复核实施条件。',
    })
    raw['actions'].append({
        'action_key': 'sibling', 'action': '安排独立影像复查',
        'rationale': '随访病灶变化以更新影像评估', 'kind': 'followup', 'intent': 'consider',
    })
    raw['unresolved_issues'][0]['action_keys'] = ['dependent', 'sibling']
    rec = recovery()

    result = rec.submit(raw, last=True)

    assert rec.action_mapping == {'sibling': 'A1'}
    assert result.decision_gaps[0].action_ids == ['A1']
    assert [item.location for item in rec.isolated] == ['actions/0', 'actions/1', 'actions/2']
    assert [json.loads(item.submitted_json) for item in rec.isolated] == raw['actions'][:3]
    assert rec.attempts[-1]['status'] == 'partial'


def test_missing_specialty_and_degenerate_disposition_are_repaired_together():
    raw = synthesis()
    missing = raw['specialist_dispositions'].pop()
    corrected_rationale = raw['specialist_dispositions'][0]['rationale']
    raw['specialist_dispositions'][0]['rationale'] = '调'
    original = deepcopy(raw)
    rec = recovery()

    with pytest.raises(LocalError) as caught:
        rec.submit(raw)

    additions = ('specialist_dispositions',)
    rationale = ('specialist_dispositions', 0, 'rationale')
    assert paths(caught) == {additions, rationale}
    edits = {problem.path: f'edit_{index}' for index, problem in enumerate(rec.repair.issues, 1)}
    request = json.loads(rec.repair.prompt('frozen first-answer prompt').rsplit('\n', 1)[1])
    assert request['allowed_fields'][edits[additions]]['operation'] == 'append'
    assert request['previous_candidate']['specialist_dispositions'][0]['_repair'] == {
        edits[rationale]: ['rationale'],
    }
    assert rec.repair.schema.model_json_schema()['$defs']['MissingSpecialtyJudgment']['enum'] == [
        'radiation_judgment', 'radiation_proposal',
    ]

    result = rec.submit({
        edits[additions]: [missing],
        edits[rationale]: corrected_rationale,
    }, repair=rec.repair, last=True)

    assert isinstance(result, MDTDraft)
    assert rec.merged == synthesis()
    assert raw == original
    assert rec.attempts[-1]['applied_fields'] == [
        ['specialist_dispositions', 1],
        ['specialist_dispositions', 0, 'rationale'],
    ]
