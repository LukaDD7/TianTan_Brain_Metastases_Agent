from copy import deepcopy

import pytest

from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.pharmacy import delta_targets
from mdt_v10_multi.projection import project_chair_context
from mdt_v10_multi.recovery import LocalError
from mdt_v10_multi.safety import validate_draft_structure
from mdt_v10_multi.semantic import documented_medication_names, validate_semantics
from mdt_v10_multi.tests.test_chair_recovery import recovery, synthesis


def test_chair_provider_hides_nonempty_keywords_but_preserves_binding_and_blank_check():
    rec = recovery()
    provider = StageBoyue(MultiConfig(), api_key='offline')
    schema = provider._body(rec.contract.schema, 'synthetic')['tools'][0]['function']['parameters']
    assert schema['$defs']['OverallAssessment']['properties']['statement']['type'] == 'string'
    assert set(schema['$defs']['OverallAssessment']['properties']['statement']).isdisjoint({'minLength', 'pattern'})
    action = schema['$defs']['ChairAction']['properties']
    assert action['action_key']['pattern'] and schema['$defs']['ChairDependency']['properties']['after']['items']['pattern']
    assert schema['$defs']['IndependentJudgment']['enum']
    assert schema['additionalProperties'] is False
    assert 'no_action_reason' not in schema['required']
    candidate = synthesis()
    candidate['overall_assessment']['statement'] = '   '
    with pytest.raises(LocalError):
        rec.submit(candidate)


def test_no_action_condition_after_provider_omission():
    candidate = synthesis()
    del candidate['no_action_reason']
    assert recovery().submit(candidate).actions
    candidate['actions'] = []
    candidate['unresolved_issues'][0]['action_keys'] = []
    with pytest.raises(LocalError, match='no_action_reason'):
        recovery().submit(candidate)
    candidate['no_action_reason'] = '现有资料只支持团队讨论，需先完成安全资料复核。'
    assert not recovery().submit(candidate).actions
    with pytest.raises(LocalError, match='no_action_reason'):
        recovery().submit({**synthesis(), 'no_action_reason': candidate['no_action_reason']})


@pytest.mark.parametrize('procedure', ['活检', 'SRS', 'MRI', '左顶叶病灶切除术',
                                       '开颅切除术，手术靶区有待术前影像确定', '立体定向活检（标本部位尚待评估）'])
def test_procedure_accepts_complete_short_names(procedure):
    assert validate_semantics({'actions': [{'procedure': procedure}]})['status'] == 'PASS'


@pytest.mark.parametrize('procedure', [
    '立', 'X', '[', '待定', '切除（左顶叶', '活检，活检', '未知操作',
])
def test_procedure_rejects_non_names(procedure):
    result = validate_semantics({'actions': [{'procedure': procedure}]})
    assert result['status'] == 'REJECT'
    assert result['findings'][0]['path'] == 'actions/0/procedure'


@pytest.mark.parametrize('name', [
    'Cloud', '云帆', 'X', '药名不详', '未知药物', 'components', '帆片', 'sail', '该药待核实',
])
def test_drug_identity_rejects_truncation_and_placeholders(name):
    result = validate_semantics(
        {'actions': [{'components': [{'name': name}]}]},
        documented_medications={'Cloudsail', '云帆片'},
        schema={'properties': {'components': {}}},
    )
    assert result['status'] == 'REJECT'
    assert result['findings'][0]['path'] == 'actions/0/components/0/name'


@pytest.mark.parametrize('name', ['Cloudsail', '云帆片', '5-FU', 'Syntheticine'])
def test_complete_drug_labels_allow_pharmacy_verification(name):
    result = validate_semantics(
        {'actions': [{'components': [{'name': name}]}]},
        documented_medications={'Cloudsail', '云帆片'},
    )
    assert result['status'] == 'PASS'


def test_new_medication_intent_creates_pharmacy_target_with_pending_identity_details():
    candidate = synthesis()
    candidate['actions'][0].update(kind='systemic', components=[{'name': 'Syntheticine'}])
    draft = recovery().submit(candidate)
    target, = delta_targets(draft.actions, [])
    assert target.components[0].name == 'Syntheticine'
    assert target.components[0].route is None
    assert target.components[0].formulation is None
    forbidden = deepcopy(candidate)
    forbidden['actions'][0]['components'][0]['route'] = 'oral'
    with pytest.raises(OutputValidationError):
        recovery().submit(forbidden)


@pytest.mark.parametrize('projection', [False, True])
def test_medication_grounding_uses_only_exact_patient_spans_in_current_snapshot(projection):
    context = {
        'patient_spans': [{'id': 'P0001', 'text': '既往记录原文为云帆片（Cloudsail）。'},
                          {'id': 'P0002', 'text': '其他陈述提到 Skyport 和 Harbour。'}],
        'pharmacy_targets': [
            {'kind': 'actual_medication', 'components': [{'name': '云帆片（Cloudsail）'}], 'p_refs': ['P0001']},
            {'kind': 'actual_medication', 'components': [{'name': 'Skyport'}], 'p_refs': ['P0001']},
            {'kind': 'proposed_component', 'components': [{'name': 'Harbour'}], 'p_refs': ['P0002']},
        ],
    }
    if projection:
        context = project_chair_context(context)['context']
    assert documented_medication_names(context) == {'云帆片(cloudsail)', '云帆片', 'cloudsail'}


@pytest.mark.parametrize('source_change', [
    {'procedure': '左'}, {'components': [{'name': '右'}]},
    {'procedure': 'procedure'}, {'components': [{'name': 'name'}]},
])
def test_degenerate_adopted_identity_is_scoped_to_judgment_selection(source_change):
    rec = recovery()
    proposal = rec.binding['upstream_opinions'][1]['opinion']['proposed_actions'][0]
    proposal.update(source_change)
    with pytest.raises(LocalError, match='Adopted source S005') as exc:
        rec.submit(synthesis())
    problem, = exc.value.problems
    assert problem.path == ('actions', 1, 'adopt_judgment_key')
    assert problem.isolate == ('actions', 1)
    assert all(proposal[key] == value for key, value in source_change.items())


@pytest.mark.parametrize('scope', ['invasive', None])
def test_adopted_conditional_procedure_keeps_specialist_conditions(scope):
    rec = recovery()
    proposal = rec.binding['upstream_opinions'][1]['opinion']['proposed_actions'][0]
    proposal.update(kind='surgery', procedure='立体定向活检，取材部位待定',
                    prerequisites=['由术前影像和功能定位确定取材对象。'])
    if scope:
        proposal['pharmacy_procedure'] = scope
    else:
        proposal.pop('pharmacy_procedure', None)
    draft = rec.submit(synthesis())
    assert draft.actions[1].procedure == proposal['procedure']
    assert draft.actions[1].prerequisites == proposal['prerequisites']
    assert draft.actions[1].pharmacy_procedure == scope
    assert not rec.isolated


def test_inherited_timeline_error_has_a_terminal_source_boundary():
    rec = recovery(validate=lambda draft: validate_draft_structure(draft) or draft)
    rec.binding['upstream_opinions'][0]['opinion']['patient_findings'] = [{
        'source_id': 'S007', 'statement': '影像观察。影像观察。', 'p_refs': ['P0001'],
    }]
    with pytest.raises(OutputValidationError, match='inherited Chair timeline.*timeline/0/statement'):
        rec.submit(synthesis())
