import pytest

from mdt_v10_multi.models import MDTDraft, ReviewRecord
from mdt_v10_multi.pipeline import Run, digest, run_mdt
from mdt_v10_multi.pharmacy import action_targets, audited_actions, action_statuses
from mdt_v10_multi.safety import restrict_actions

from test_execution import PATIENT, ScriptedProvider, config, read
from test_safety import MAJOR, RevisingProvider


@pytest.mark.parametrize('name', [None, '不详', ' — ', 'unknown procedure', '不详。', '术式未明确', '操作名称不详', '操作名称：不详'])
def test_unidentified_procedure_cannot_be_verified_or_released(name):
    raw = {'action_id':'A1','action':'Discuss procedure','kind':'surgery','intent':'conditional',
           'rationale':'Synthetic clinical rationale','p_refs':['P0001'],'procedure':{'name':name,'pharmacy_risk':'invasive'}}
    draft=MDTDraft.model_validate({'current_status':[{'statement':'Current synthetic patient status','p_refs':['P0001']}], 'actions':[raw]})
    actions=audited_actions(action_statuses(draft.actions,[],[]),['A1'])
    assert not action_targets(actions,'chair') and actions[0].pharmacy_review_status=='unreviewed'
    assert restrict_actions(actions,{},None)==[]


def test_typed_patch_preserves_other_items_and_real_error_positions(tmp_path):
    prep={'patient_findings':[ScriptedProvider.fact()],'evidence_tasks':[
        {'role':'shared','provider':'pubmed','query':str(i),'external_terms':['bad']} for i in range(2)]}
    provider=ScriptedProvider({'prepare':[prep,{'edit_1':['AURA3'],'edit_2':['still invalid']},
                                          {'edit_1':['still invalid']}]})
    result=run_mdt(PATIENT,config(budget_mode='observe'),output_root=tmp_path,provider=provider)
    first, second, third=read(result,'roles/prepare/candidates.json')
    assert first['value']==prep and second['value']=={'edit_1':['AURA3'],'edit_2':['still invalid']}
    assert second['allowed_fields']==[['evidence_tasks',0,'external_terms'],['evidence_tasks',1,'external_terms']]
    assert third['allowed_fields']==[['evidence_tasks',1,'external_terms']]
    assert third['accepted_after']=='structure_no_progress'
    retained=read(result,'roles/prepare/output.json')
    assert retained['patient_findings'][0]['statement']==prep['patient_findings'][0]['statement']
    assert [t['external_terms'] for t in retained['evidence_tasks']]==[['AURA3']]
    raw,=read(result,'roles/prepare/record.json')['isolated_items']
    assert raw['location']=='evidence_tasks/1'
    assert result.stages[0].candidate_integrity=='partial'
    assert read(result,'drafts/research_review.json')['isolated_items']==[raw]
    assert raw['submitted_json'] not in (result.run_dir/'report.md').read_text()
    notice, = next(r[2] for r in provider.requests if r[0]=='evidence_auditor')['upstream_isolated_items']
    assert notice == {'stage': 'prepare', 'section': 'evidence_tasks', 'status': 'unverified', 'reason': raw['reason']}
    assert 'still invalid' not in str(notice)
    assert result.report.decision is None


def test_degenerate_specialist_assessment_is_isolated_and_blocks_final_chair(tmp_path):
    raw = {'assessment': [{'statement': '调', 'p_refs': ['P0001']}],
           'patient_findings': [ScriptedProvider.fact()], 'specialty_details': {}}
    result = run_mdt(PATIENT, config(), output_root=tmp_path,
                     provider=ScriptedProvider({'imaging': [raw, {}]}))
    imaging = result.stages[1]
    assert imaging.execution_status == 'completed' and imaging.candidate_integrity == 'partial'
    assert [row.location for row in imaging.isolated_items] == ['assessment/0']
    assert result.report.synthesis_mode == 'provisional'
    assert not result.report.chair_readiness.final_ready and result.report.decision is None
    assert read(result, 'roles/imaging/output.json')['patient_findings']


def test_repair_fixes_only_the_submitted_procedure_risk(tmp_path):
    row={'action':'Evaluate operation','rationale':'Synthetic clinical rationale','kind':'testing','intent':'consider',
         'procedure':{'name':'Synthetic biopsy','pharmacy_risk':'typo'},'p_refs':['P0001']}
    raw=ScriptedProvider().reply('imaging',{})
    raw['proposed_actions']=[row]
    provider=ScriptedProvider({'imaging':[raw,{'edit_1':'invasive'}]})
    result=run_mdt(PATIENT,config(budget_mode='observe'),output_root=tmp_path,provider=provider)
    records=read(result,'roles/imaging/candidates.json')
    assert [x['status'] for x in records]==['rejected','accepted']
    assert records[1]['allowed_fields']==[['proposed_actions',0,'procedure','pharmacy_risk']]
    output=read(result,'roles/imaging/output.json')
    assert output['assessment'][0]['statement']==raw['assessment'][0]['statement']
    assert output['proposed_actions'][0]['procedure']=='Synthetic biopsy'
    assert output['proposed_actions'][0]['pharmacy_procedure']=='invasive'


def test_one_invalid_disposition_keeps_draft_review_bound_and_default_restricted(tmp_path):
    initial=ScriptedProvider().reply('orchestrator',{})
    step={'statement':'Retrieve report first','action_refs':['retrieve'],'p_refs':['P0001']}
    item={'action_key':'retrieve','action':'Retrieve report','kind':'testing','intent':'consider','rationale':'Synthetic clinical rationale','p_refs':['P0001']}
    initial.update(actions=[item],sequence=[step],no_action_reason=None,specialist_dispositions=[
        {'target':'S002','disposition':'adopt','statement':'Valid opinion','p_refs':['P0001']},
        {'target':'RX005','disposition':'adopt','statement':'Unbound fixture','p_refs':['P0001']}])
    provider=ScriptedProvider({'orchestrator':[initial,{'edit_1':'prior.D001'}]})
    result=run_mdt(PATIENT,config(),output_root=tmp_path,provider=provider)
    draft=read(result,'drafts/initial.json')
    assert len(draft['actions']) == len(draft['sequence']) == 1
    assert len(draft['specialist_dispositions']) == 6
    assert draft['sequence'][0]['statement']==step['statement']
    isolated,=draft['unresolved_items']
    assert isolated['location']=='specialist_dispositions/1' and 'RX005' in isolated['submitted_json']
    patch = read(result, 'roles/orchestrator/candidates.json')[1]
    assert patch['status'] == 'rejected' and patch['value'] == {'edit_1': 'prior.D001'}
    review=read(result,'drafts/initial_review.json')
    assert digest(draft)==review['draft_sha256']==result.report.selected_draft_sha256
    assert review['execution']['execution_status']=='completed' and result.report.decision is None
    research = (result.run_dir/'drafts/research_review.md').read_text()
    assert r'specialist\_dispositions/1' in research and '(research_review.json)' in research
    assert research.index('## 未解决问题和安全限制') < research.index('## 重要证据及来源')
    assert 'Unbound fixture' in read(result, 'drafts/research_review.json')['isolated_items'][0]['submitted_json']
    assert 'Unbound fixture' not in (result.run_dir/'report.md').read_text()


@pytest.mark.parametrize('alteration',[{'role':'neurosurgery'},{'input_sha256':'other-case'},
                                       {'assessment':[{'statement':'PrivateMarker','p_refs':['P9999']}]}])
def test_unsafe_candidate_never_enters_next_prompt(tmp_path,alteration):
    raw={**ScriptedProvider().reply('imaging',{}),'limitations':['PrivateMarker'],**alteration}
    provider=ScriptedProvider({'imaging':[raw]})
    result=run_mdt(PATIENT,config(),output_root=tmp_path,provider=provider)
    retry=read(result,'roles/imaging/request_2.json')['prompt']
    assert 'PrivateMarker' not in retry and 'previous_candidate' not in retry
    assert result.stages[1].candidate_integrity=='full'


def test_prior_local_targets_are_rejected_in_current_audit(tmp_path):
    provider=RevisingProvider({'re_review':[{'findings':[{'target':'prior.D001'}]},
                                           {'edit_1':'prior.A1'}]})
    result=run_mdt(PATIENT,config(),output_root=tmp_path,provider=provider)
    payload=[r[2] for r in provider.requests if r[0]=='re_review'][0]
    assert payload['prior_draft']['current_status'][0]['target_id']=='prior.D001'
    assert payload['draft']['current_status'][0]['target_id']=='D001'
    assert payload['prior_findings'][0]['target']=='prior.D001'
    assert read(result,'drafts/revision_review.json')['execution']['execution_status']=='failed'
    assert result.report.status=='restricted'


def test_object_in_revision_finding_ids_never_enters_a_retry(tmp_path):
    edit = { 'replacement': {'statement': 'Current synthetic patient status', 'p_refs': ['P0001']},
            'reason': 'Fixture change', 'finding_ids': [{'extra': 'ForeignFixtureMarker'}]}
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=RevisingProvider({'revise': [lambda ctx: {'current_status': [{**edit, 'target_id': ctx['draft_to_revise']['current_status'][0]['target_id']}]}]}))
    assert 'ForeignFixtureMarker' not in read(result, 'roles/revise/request_2.json')['prompt']


def test_whole_sequence_edit_patch_uses_the_same_wire_finding_ids(tmp_path):
    initial = ScriptedProvider().reply('orchestrator', {})
    initial['no_action_reason'] = None
    initial['actions'] = [
        {'action_key': aid.lower(), 'action': 'Check synthetic finding ' + aid, 'rationale': 'Synthetic clinical rationale', 'kind': 'testing',
         'intent': 'consider', 'p_refs': ['P0001']} for aid in ('A1', 'A2')]
    step = {'statement': 'Check first', 'action_refs': ['a1'], 'p_refs': ['P0001']}
    initial['sequence'] = [step]
    def withdraw(ctx):
        target = ctx['draft_to_revise']['actions'][0]['target_id']
        return {'actions': [{'target_id': target, 'replacement': None, 'reason': 'Fixture withdrawal', 'finding_ids': ['F001']}]}

    def fix(ctx):
        draft = ctx['draft_to_revise']
        return {'edit_1': [{'target_id': draft['sequence'][0]['target_id'],
                            'replacement': {**step, 'action_refs': [draft['actions'][1]['target_id']]},
                            'reason': 'Adjust the dependent sequence', 'finding_ids': ['F001']}]}

    provider = RevisingProvider({'orchestrator': [initial], 'revise': [withdraw, fix]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    edits = read(result, 'drafts/revision_edits.json')
    assert edits['actions'][0]['finding_indices'] == edits['sequence'][0]['finding_indices'] == [0]
    assert read(result, 'drafts/revision.json')['sequence'][0]['action_ids'] == ['A2']
    assert read(result, 'roles/revise/candidates.json')[1]['allowed_fields'] == [['sequence']]


def test_review_cannot_be_substituted_between_runs_with_the_same_draft(tmp_path):
    def execute(patient, provider):
        run = Run(config(allow_revision=False), tmp_path, provider, input_bytes=patient,
                  clinical_as_of=None, knowledge_cutoff=None)
        result = run.execute()
        draft = MDTDraft.model_validate(read(result, 'drafts/initial.json'))
        review = ReviewRecord.model_validate(read(result, 'drafts/initial_review.json'))
        return run, draft, review

    first, draft, adverse = execute(PATIENT, ScriptedProvider({'evidence_auditor': [{'findings': [MAJOR]}]}))
    _, second_draft, favorable = execute(PATIENT + b'Another synthetic observation.', ScriptedProvider())
    assert draft == second_draft and first.audit_matches(draft, adverse)
    assert not first.audit_matches(draft, favorable)
    assert not first.audit_matches(draft, adverse.model_copy(update={'findings': []}))
    assert not first.audit_matches(draft, favorable.model_copy(update={'run_id': first.run_dir.name}))
    before = len(first.budget.calls)
    with pytest.raises(ValueError, match='from this run'):
        first.audit(draft, initial=draft, prior=favorable)
    assert len(first.budget.calls) == before


def test_mistyped_provider_is_a_repairable_task_field(tmp_path):
    task = {'role': 'shared', 'provider': ['guideline'], 'query': 'synthetic'}
    answer = {'patient_findings': [ScriptedProvider.fact()], 'evidence_tasks': [task]}
    result = run_mdt(PATIENT, config(), output_root=tmp_path,
                     provider=ScriptedProvider({'prepare': [answer, {'edit_1': 'guideline'}]}))
    assert read(result, 'roles/prepare/candidates.json')[1]['allowed_fields'] == [['evidence_tasks', 0, 'provider']]
    assert read(result, 'roles/prepare/output.json')['evidence_tasks'][0]['provider'] == 'guideline'


def test_mismatched_identity_in_patch_fails_the_role(tmp_path):
    task = {'role': 'shared', 'provider': 'guideline', 'corpus_ids': ['unknown'], 'query': 'synthetic'}
    answer = {'patient_findings': [ScriptedProvider.fact()], 'evidence_tasks': [task]}
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=ScriptedProvider(
        {'prepare': [answer, {'edit_1': [], 'input_sha256': 'foreign-case'}]}))
    assert result.stages[0].execution_status == 'failed' and not result.stages[0].isolated_items


@pytest.mark.parametrize('metadata', [{'input_sha256': 'other-case'}, {'unsupported_metadata': 'other-case'},
                                      {'statement': {'unsupported_metadata': 'ForeignFixtureMarker'}}])
def test_unexpected_metadata_on_unbound_item_stays_out_of_retry_and_audit(tmp_path, metadata):
    initial = ScriptedProvider().reply('orchestrator', {})
    initial['specialist_dispositions'] = [{'target': 'missing', 'disposition': 'adopt',
        'statement': 'ForeignFixtureMarker', 'p_refs': ['P0001'], **metadata}]
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=ScriptedProvider({'orchestrator': [initial]}))
    for stage, attempt in [('orchestrator', 2), ('evidence_auditor', 1)]:
        prompt = read(result, f'roles/{stage}/request_{attempt}.json')['prompt']
        assert 'ForeignFixtureMarker' not in prompt and 'other-case' not in prompt
