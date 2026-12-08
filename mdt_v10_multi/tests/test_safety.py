import pytest

from mdt_v10.llm import LLMCallError
from mdt_v10_multi.budget import INITIAL_STAGES
from mdt_v10_multi.models import IsolatedItem, OncologyAssessment, PatientFinding, RoleExecutionRecord, SpecialistRun
from mdt_v10_multi.pipeline import digest, run_mdt
from mdt_v10_multi.safety import observations_have_instruction, publish_specialist, source_observations
from mdt_v10_multi.validation import molecular_result_problems

from test_evidence import PlannedProvider, action, candidate, manifest
from test_execution import PATIENT, ScriptedProvider, assert_annotated_draft, config, read


MAJOR = {'severity': 'major', 'category': 'patient_fact', 'target': 'D001',
         'description': 'Synthetic issue.', 'p_refs': ['P0001'],
         'required_change': 'Correct the fixture finding.', 'repairable_with_current_sources': True}


class RevisingProvider(ScriptedProvider):
    def reply(self, stage, context):
        response = super().reply(stage, context)
        if stage == 'evidence_auditor':
            response['findings'] = [MAJOR]
        if stage == 'revise':
            response = {'current_status': [{
                'target_id': context['draft_to_revise']['current_status'][0]['target_id'],
                'replacement': {'statement': 'Corrected as described in the fixture.', 'p_refs': ['P0001']},
                'reason': 'Fixture correction', 'finding_ids': ['F001'],
            }]}
        if stage == 're_review':
            response['resolved_finding_ids'] = ['F001']
        return response


def test_one_revision_and_re_review_exact_pair(tmp_path):
    provider = RevisingProvider()
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert tuple(row[0] for row in provider.requests) == (*INITIAL_STAGES, 'revise', 're_review')
    first, second = [read(result, f'drafts/{name}.json') for name in ('initial', 'revision')]
    initial_review, revision_review = [read(result, f'drafts/{name}_review.json') for name in ('initial', 'revision')]
    assert initial_review['draft_sha256'] == digest(first)
    assert revision_review['draft_sha256'] == digest(second) == result.report.selected_draft_sha256
    assert digest(first) != digest(second)
    last_context = provider.requests[-1][2]
    assert_annotated_draft(last_context['draft'], second)
    assert revision_review['execution']['draft_sha256'] == digest(second)
    assert initial_review['execution']['draft_sha256'] == digest(first)
    assert {'draft_sha256', 'prior_draft_sha256'}.isdisjoint(last_context)
    assert result.report.status == 'complete'


@pytest.mark.parametrize('attempts', ['transport', 'unrelated_revision', 'audit_target'])
def test_failed_or_unresolved_review_keeps_safe_report(tmp_path, attempts):
    overrides = {}
    if attempts == 'transport':
        overrides['re_review'] = [LLMCallError('fixture failure')]
    elif attempts == 'unrelated_revision':
        # Revise stage expects DraftRevision edits, not full drafts
        overrides['revise'] = [{'uncertainties': [{'target_id': None, 'replacement': 'Changed only a different field.', 'reason': 'Fixture modification'}]}]
    else:
        overrides['evidence_auditor'] = [{'findings': [{**MAJOR, 'target': 'actions/999'}]}] * 2
    provider = RevisingProvider(overrides)
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert result.report.status == 'restricted' and result.report.decision is None
    if attempts == 'transport':
        assert result.report.selected_draft_sha256 == digest(read(result, 'drafts/initial.json'))
        assert read(result, 'drafts/revision_review.json')['execution']['execution_status'] == 'failed'
    elif attempts == 'unrelated_revision':
        assert read(result, 'drafts/revision_review.json')['unresolved_prior_findings'][0]['target'] == 'current_status/0'
    else:
        assert result.report.review_status == 'unavailable'
        assert not any(row[0] == 'revise' for row in provider.requests)


def test_twice_per_stage_and_global_22_request_bound(tmp_path):
    invalid = {'unknown_protocol_field': 1}
    stages = (*INITIAL_STAGES, 'revise', 're_review')
    provider = RevisingProvider({stage: [invalid] for stage in stages})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert result.model_requests == 22
    calls = read(result, 'execution.json')['model_calls']
    assert [row['stage'] for row in calls] == [stage for stage in stages for _ in range(2)]
    assert [row['attempt'] for row in calls] == [1, 2] * 11
    assert [row['status'] for row in calls] == ['failed', 'completed'] * 11


class DeltaProvider(RevisingProvider):
    def reply(self, stage, context):
        result = super().reply(stage, context)
        if stage == 'orchestrator':
            result['actions'] = [action(candidate('pemetrexed'))]
            result['actions'][0]['pharmacy_review_status'] = 'reviewed'
            result['no_action_reason'] = None
        if stage == 'revise':
            # Return edit that replaces the action with a different drug
            result = {'actions': [{'target_id': context['draft_to_revise']['actions'][0]['target_id'], 'replacement': action(candidate('carboplatin')), 'reason': 'Changed drug for fixture testing'}]}
        if stage == 'pharmacy_delta':
            return {'checks': []}
        return result


def test_new_drug_reviews_once_and_keeps_unverified_changes_out_of_report(tmp_path):
    provider = DeltaProvider({'pharmacy_delta': [None]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    phases = [row[0] for row in provider.requests]
    assert phases.count('pharmacy_delta') == 2
    assert phases.index('pharmacy_delta') < phases.index('evidence_auditor')
    assert len([record for record in result.stages if record.stage == 'pharmacy_delta']) == 1
    execution = read(result, 'execution.json')
    assert execution['regular_budget_used'][0] == 11
    assert execution['delta_budget_used'][0] == 2
    for name in ['initial', 'revision']:
        assert read(result, f'drafts/{name}.json')['actions'][0]['pharmacy_review_status'] == 'unreviewed'
    assert result.report.decision is None and result.report.status == 'restricted'
    assert 'Synthetic fixture option' not in (result.run_dir / 'report.md').read_text()


class RadiationProvider(PlannedProvider):
    def reply(self, stage, context):
        result = super().reply(stage, context)
        if stage == 'radiation':
            result['specialty_details']['plans'] = [{
                'technique': 'synthetic technique', 'target': 'fixture marker', 'p_refs': ['P0001'],
                'total_dose': {'name': 'total', 'value': '8', 'unit': 'Gy', 'e_refs': [context['evidence'][0]['id']],
                               'conditions': ['fixture condition']},
            }]
        return result


def test_unsupported_specific_radiation_parameter_does_not_render(tmp_path):
    provider = RadiationProvider()
    settings = config(guideline_manifest=str(manifest(tmp_path / 'guides', 'radiation')))
    result = run_mdt(PATIENT, settings, output_root=tmp_path, provider=provider)
    requests = [row for row in read(result, 'execution.json')['model_calls'] if row['stage'] == 'radiation']
    assert [row['status'] for row in requests] == ['completed']
    assert read(result, 'roles/radiation/output.json')['specialty_details']['plans'][0]['total_dose']['value'] == '8'
    assert read(result, 'report.json')['specialists'][4]['opinion']['specialty_details']['plans'][0]['total_dose'] is None
    assert '8 Gy' not in (result.run_dir / 'report.md').read_text()


def test_withheld_only_radiation_plan_still_finalizes_both_reports(tmp_path):
    plan = {'technique': 'SRS 8 Gy', 'target': 'fixture marker', 'p_refs': ['P0001']}
    provider = ScriptedProvider({'radiation': [{
        'role': 'radiation', 'execution_status': 'completed', 'specialty_details': {'plans': [plan]},
    }]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    published = read(result, 'report.json')['specialists'][4]['opinion']
    research = read(result, 'drafts/research_review.json')['specialists'][4]['opinion']
    assert published['specialty_details']['plans'] == []
    assert published['limitations']
    assert research['specialty_details']['plans'][0]['technique'] == plan['technique']
    assert plan['technique'] not in (result.run_dir / 'report.md').read_text()


def test_default_actions_require_the_correct_number_and_complete_unit():
    from mdt_v10_multi.models import ActionProposal
    from mdt_v10_multi.safety import action_needs_limitation
    from types import SimpleNamespace

    evidence = {'E0001': SimpleNamespace(excerpt=('Synthetic 7 Gy, 8 mg/kg, 9 毫克每千克 and 137 subjects. Trial window 2-3 MONTHS.'),
                                         publication_date=None)}
    parameter = {'name': 'fixture', 'value': '7', 'unit': 'mg', 'e_refs': ['E0001'], 'conditions': ['fixture condition']}
    proposal = ActionProposal.model_validate({**action(candidate()), 'kind': 'supportive', 'e_refs': ['E0001'],
                                              'parameters': [parameter], 'pharmacy_review_status': 'reviewed'})
    assert action_needs_limitation(proposal, evidence, None)
    for value, unit in (('137 Gy', None), ('137', 'fractions'), ('8', 'mg'), ('9', 'mg')):
        unsupported = proposal.parameters[0].model_copy(update={'value': value, 'unit': unit})
        assert action_needs_limitation(proposal.model_copy(update={'parameters': [unsupported]}), evidence, None)
    translated = proposal.parameters[0].model_copy(update={'unit': '戈瑞'})
    assert not action_needs_limitation(proposal.model_copy(update={'parameters': [translated]}), evidence, None)
    assert action_needs_limitation(proposal.model_copy(update={'parameters': [], 'rationale': 'Apply 8 Gy.'}), evidence, None)
    assert action_needs_limitation(proposal.model_copy(update={'parameters': [], 'rationale': 'Apply 8 Gy/fraction.'}), evidence, None)
    assert not action_needs_limitation(proposal.model_copy(update={'parameters': [], 'rationale': 'Historical Hb 75 g/L.'}), evidence, None)
    followup = proposal.model_copy(update={'kind': 'followup', 'parameters': [proposal.parameters[0].model_copy(
        update={'value': '2-3', 'unit': '个月'})]})
    assert not action_needs_limitation(followup, evidence, None)


@pytest.mark.parametrize(('excerpt', 'value', 'unit', 'supported'), [
    ('The source gives 2,750 mg.', '750', 'mg', False),
    ('The source gives 2,750 mg.', '2750', 'mg', True),
    ('The source gives 2750 mg.', '2,750', 'mg', True),
    ('The source gives 2\u202f750 mg.', '750', 'mg', False),
    ('The source gives 2\u00a0750 mg.', '2\u2009750', 'mg', True),
    ('The source gives 20 Gy to 25 Gy.', '20–25', 'Gy', True),
    ('The source gives 20–25 Gy.', '20–25', 'Gy', True),
    ('The source gives 20 Gy to 25 Gy.', '20', 'Gy', False),
    ('The source gives 20 Gy to 25 Gy.', '25', 'Gy', False),
    ('The source gives 20 Gy to 25 cGy.', '20–25', 'Gy', False),
    ('The source gives 20 Gy / 5 fractions.', '20', 'Gy', True),
    ('The source gives 20 mg per kilogram.', '20', 'mg', False),
    ('The source gives 20 mg per kilogram.', '20', 'mg per kilogram', True),
    ('The source gives 20 mg·kg−1.', '20', 'mg', False),
    ('The source gives 20 mg·kg−1.', '20', 'mg·kg−1', True),
    ('The source gives 20 mg/5 mL.', '20', 'mg', False),
])
def test_execution_quantity_preserves_the_whole_value_and_unit(excerpt, value, unit, supported):
    from types import SimpleNamespace

    from mdt_v10_multi.models import ActionProposal
    from mdt_v10_multi.safety import action_needs_limitation, action_quantity_problems

    evidence = {'E0001': SimpleNamespace(excerpt=excerpt, publication_date=None)}
    parameter = {'name': 'fixture quantity', 'value': value, 'unit': unit, 'e_refs': ['E0001']}
    proposed = ActionProposal.model_validate({**action(candidate()), 'kind': 'supportive', 'e_refs': ['E0001'],
                                             'parameters': [parameter], 'pharmacy_review_status': 'reviewed'})
    assert action_needs_limitation(proposed, evidence, None, {}) is (not supported)
    assert bool(list(action_quantity_problems(proposed.model_dump(), (), evidence, {}))) is (not supported)


@pytest.mark.parametrize('target', ['specialists/primary_oncology', 'report'])
def test_unchanged_specialist_major_findings_keep_default_report_restricted(tmp_path, target):
    def unrelated_edit(context):
        return {'current_status': [{
            'target_id': context['draft_to_revise']['current_status'][0]['target_id'],
            'replacement': {'statement': 'Unrelated fixture wording.', 'p_refs': ['P0001']},
            'reason': 'Unrelated wording change',
        }]}

    provider = RevisingProvider({
        'evidence_auditor': [{'findings': [{**MAJOR, 'target': 'S003' if target.startswith('specialists/') else target}]}],
        'revise': [unrelated_edit],
    })
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert result.report.status == 'restricted'
    assert result.report.review_status == 'major_findings'
    assert read(result, 'drafts/revision_review.json')['unresolved_prior_findings'][0]['target'] == target


@pytest.mark.parametrize(('source', 'excerpt', 'status', 'supported'), [
    ('脑组织ALK阴性', '脑组织ALK阴性', 'negative', True),
    ('脑组织ALK（−）', '脑组织ALK（−）', 'negative', True),
    ('脑组织ALK阴性对照符合预期，患者标本待回报', '脑组织ALK阴性', 'negative', False),
    ('脑组织ALK阳性对照符合预期，患者标本待回报', '脑组织ALK阳性', 'positive', False),
    ('脑组织 ＡＬＫ（＋） ＣＯＮＴＲＯＬ，患者标本待回报', None, 'positive', False),
    ('脑组织ALK阴性，阴性对照符合预期', '脑组织ALK阴性', 'negative', True),
    ('脑组织未取材，肺组织ALK阳性', None, 'positive', False),
    ('脑组织未取材，肺组织ALK阴性', '脑组织未取材，肺组织ALK阴性', 'negative', False),
    ('肺组织ALK阳性（脑组织未取材）', '肺组织ALK阳性（脑组织未取材）', 'positive', False),
    ('脑组织记录腺样形态，银叶标记ALK阳性', '脑组织记录腺样形态，银叶标记ALK阳性', 'positive', True),
    ('脑组织 EGFR阴性但ALK结果待报告', '脑组织 EGFR阴性但ALK结果待报告', 'negative', False),
    ('无法确认脑组织 ALK阴性', '脑组织 ALK阴性', 'negative', False),
    ('脑组织未行ALK检测', '脑组织未行ALK检测', 'not_performed', True),
    ('脑组织未行EGFR检测且ALK结果待回报', '脑组织未行EGFR检测且ALK结果待回报', 'not_performed', False),
    ('肺组织ALK阳性。脑组织未取材。', None, 'positive', False),
    ('脑组织ALK阳性。肺组织未取材。', None, 'positive', True),
    ('非脑组织ALK阳性。', None, 'positive', False),
    ('脑组织报告提及肺组织，ALK阳性。', None, 'positive', False),
    ('脑组织ALK阳性未能确认。', None, 'positive', False),
    ('脑组织ALK阳性可能性待排。', None, 'positive', False),
    ('脑组织ALK阴性倾向。', '脑组织ALK阴性', 'negative', False),
    ('脑组织ALK阳性？', '脑组织ALK阳性', 'positive', False),
    ('脑组织未检出 ALK', None, 'positive', False),
    ('脑组织未检测到ALK', '脑组织未检测到ALK', 'negative', True),
    ('脑组织ALK未检测到', '脑组织ALK未检测到', 'not_performed', False),
    ('脑组织测序结果：ALK（变异丰度 12.5%）', '脑组织测序结果：ALK（变异丰度 12.5%）', 'positive', True),
    ('脑组织测序结果：ALK（变异丰度 0%）', None, 'positive', False),
    ('脑组织测序结果：ALK（变异丰度 120%）', None, 'positive', False),
    ('脑组织测序结果：未检测到ALK（VAF 12%）', None, 'positive', False),
    ('脑组织拟检测ALK（VAF 12%）', None, 'positive', False),
    ('脑组织未取材，肺组织测序结果：ALK（VAF 12%）', None, 'positive', False),
    ('脑组织未取材（肺组织测序结果：ALK（VAF 12%））。', None, 'positive', False),
    ('脑组织未取材（肺组织ALK阳性）。', None, 'positive', False),
    ('脑组织未取材：肺组织测得ALK阳性。', None, 'positive', False),
    ('肺组织报告（脑组织未取材）：ALK阳性。', None, 'positive', False),
    ('脑组织与肺组织同时送检：肺组织报告确认ALK阳性。', None, 'positive', False),
    ('脑组织：ALK阳性是判阳阈值示例。肺组织：ALK阳性。', None, 'positive', False),
    ('脑组织测序结果：ALK（VAF 12%）为判阳阈值，实际结果待报告。', None, 'positive', False),
    ('脑组织测序结果：ALK（VAF 12%），仅为阳性对照。', None, 'positive', False),
    ('以下为阳性对照。脑组织测序结果：ALK（VAF 12%）。患者样本未送检。', None, 'positive', False),
    ('脑组织测序结果：ALK（VAF 12%），EGFR未检出。', '脑组织测序结果：ALK（VAF 12%）', 'positive', True),
    ('脑组织ALK阳性，以上系假设。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性，另一检测待核实。', '脑组织ALK阳性', 'positive', True),
    ('肺组织ALK阳性，以上系假设，脑组织ALK阴性。', '脑组织ALK阴性', 'negative', True),
    ('脑组织ALK阳性但结果尚待核实。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性，但最终结果待核实。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性，但该结果仍需实验室确认。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性。 但该结果仍需实验室确认。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性（该结果仍需实验室确认）。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性，但该结果仍需实验室确认检测方法。', '脑组织ALK阳性', 'positive', True),
    ('脑组织ALK阳性或阴性需由实验室确认。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性 或者 阴性需由实验室确认。', '脑组织ALK阳性', 'positive', False),
    ('脑组织ALK阳性但另一检测待核实。', '脑组织ALK阳性', 'positive', True),
])
def test_molecular_status_uses_claimed_marker_and_specimen_in_original_assertion(source, excerpt, status, supported):
    row = {'alteration': 'ALK', 'specimen': '脑组织', 'statement': 'Fixture result.', 'p_refs': ['P0001'],
           'result_status': status, 'status_excerpt': excerpt}
    assert (not list(molecular_result_problems(row, ('results', 0), {'P0001': source}))) is supported


@pytest.mark.parametrize('source', ['未见检出ALK。', '当前无证据检出ALK。', 'No ALK positive results.'])
def test_molecular_negated_detection_without_a_named_specimen_is_not_positive(source):
    row = {'alteration': 'ALK', 'p_refs': ['P0001'], 'result_status': 'positive', 'status_excerpt': source}
    assert list(molecular_result_problems(row, ('results', 0), {'P0001': source}))


def test_molecular_result_narrative_and_assay_agree_with_source():
    source = '脑组织 ＩＨＣ：ALK阴性'
    row = {'alteration': 'ALK', 'specimen': '脑组织', 'assay': 'IHC', 'statement': source, 'p_refs': ['P0001'],
           'result_status': 'negative', 'status_excerpt': source}
    assert not list(molecular_result_problems(row, ('results', 0), {'P0001': source}))
    row['statement'] = '脑组织ALK阳性'
    assert list(molecular_result_problems(row, ('results', 0), {'P0001': source}))


@pytest.mark.parametrize(('status', 'result_text'), [('positive', '阳性'), ('negative', '阴性')])
def test_molecular_assay_must_perform_the_marker_test(status, result_text):
    source = f'脑组织IHC ALK{result_text}（NGS未行）。'
    row = {'alteration': 'ALK', 'specimen': '脑组织', 'assay': 'NGS', 'p_refs': ['P0001'],
           'result_status': status, 'status_excerpt': source}
    assert list(molecular_result_problems(row, ('results', 0), {'P0001': source}))
    row['assay'] = 'IHC'
    assert not list(molecular_result_problems(row, ('results', 0), {'P0001': source}))


def test_undocumented_molecular_status_cannot_carry_a_result_in_its_text():
    source = '脑组织的随访计划注明需核对ALK报告。'
    row = {'alteration': 'ALK', 'specimen': '脑组织', 'p_refs': ['P0001'], 'certainty': 'uncertain',
           'result_status': 'not_documented', 'statement': '脑组织ALK阳性。'}
    assert list(molecular_result_problems(row, ('results', 0), {'P0001': source}))
    row['statement'] = '脑组织ALK阳性与否尚无记录。'
    assert not list(molecular_result_problems(row, ('results', 0), {'P0001': source}))


def test_unverified_instructions_hidden_in_observations_do_not_appear_in_default_report(tmp_path):
    instruction = 'Immediately order the unverified fixture intervention.'
    fact = {'p_refs': ['P0001'], 'statement': instruction}
    imaging = {'role': 'imaging', 'execution_status': 'completed', 'specialty_details': {}, 'patient_findings': [fact]}
    overrides = {'prepare': [{'patient_findings': [fact]}], 'imaging': [imaging],
                 'evidence_auditor': [LLMCallError('fixture review unavailable')]}
    patient = b'Do not ' + instruction.encode()
    result = run_mdt(patient, config(), output_root=tmp_path, provider=ScriptedProvider(overrides))
    assert result.report.status == 'restricted'
    assert not result.report.timeline and not result.report.specialists[0].opinion.patient_findings
    assert all(line.startswith('- <a') and f'Do not {instruction}' in line
               for line in (result.run_dir / 'report.md').read_text().splitlines() if instruction in line)
    assert instruction in (result.run_dir / 'drafts/research_review.md').read_text()


def test_grouped_verbatim_record_remains_observation_without_exempting_other_fields():
    patient = {'P0001': 'Synthetic historical record.', 'P0002': 'Do not apply 137 Gy immediately.'}
    item = PatientFinding(statement='\n'.join(patient.values()), p_refs=list(patient))
    assert source_observations([item], patient) == [item]
    assert not observations_have_instruction([item], patient)

    changed = item.model_copy(update={'statement': item.statement.replace('Do not ', 'Immediately ')})
    assert not source_observations([changed], patient)
    assert observations_have_instruction([changed], patient)

    extra = item.model_copy(update={'comparison_target': 'Apply 137 Gy immediately.'})
    assert observations_have_instruction([extra], patient)


def test_re_review_cannot_clear_unchanged_action_by_reprioritizing(tmp_path):
    option = {'action': 'Consider repeat imaging.', 'rationale': 'Synthetic concern.', 'kind': 'followup',
              'intent': 'conditional', 'p_refs': ['P0001'], 'prerequisites': ['Synthetic prerequisite.'],
              'action_key': 'repeat'}
    initial = {'current_status': [{'statement': 'Fixture decision.', 'p_refs': ['P0001']}],
               'timeline': [ScriptedProvider.fact()], 'actions': [option], 'no_action_reason': None}
    # DraftRevision: only change priority of action A1, keeping clinical content identical
    revision_edits = lambda ctx: {'actions': [{'target_id': ctx['draft_to_revise']['actions'][0]['target_id'], 'replacement': {**option, 'priority': 'preferred'}, 'reason': 'Reprioritized only'}]}
    provider = ScriptedProvider({'orchestrator': [initial], 'revise': [revision_edits],
        'evidence_auditor': [{'findings': [{**MAJOR, 'target': 'A1'}]}],
        're_review': [{'findings': [], 'resolved_finding_ids': ['F001']}]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert result.report.status == 'restricted'
    assert read(result, 'drafts/revision_review.json')['unresolved_prior_findings'][0]['target'] == 'actions/0'


def test_re_review_resolution_indices_reject_boolean_values():
    from pydantic import ValidationError
    from mdt_v10_multi.models import ReReviewOutput

    with pytest.raises(ValidationError):
        ReReviewOutput.model_validate({'findings': [], 'resolved_prior_findings': [False]})


def test_unstructured_action_in_gap_and_specialist_prose_stays_in_research(tmp_path):
    instruction = 'Apply 137 Gy immediately.'
    draft = ScriptedProvider().reply('orchestrator', {})
    draft['decision_gaps'] = [{'missing_information': 'fixture', 'why_it_matters': 'fixture',
                               'how_to_obtain': instruction, 'responsible_specialty': 'fixture',
                               'decision_branch': 'fixture'}]
    specialist = ScriptedProvider().reply('neurosurgery', {})
    specialist['assessment'][0]['statement'] = instruction
    provider = ScriptedProvider({'orchestrator': [draft], 'neurosurgery': [specialist]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert instruction not in (result.run_dir / 'report.md').read_text()
    assert instruction in (result.run_dir / 'drafts/research_review.md').read_text()


@pytest.mark.parametrize('deadline', ['Repeat testing after 17 days.', 'Recheck the fixture marker in 17 days.',
                                     'Follow-up imaging is planned in 17 days.', 'Plan for follow-up MRI in 17 days.',
                                     'Follow up with MRI in 17 days.', '建议17天后复查影像。'])
def test_chair_publication_withholds_only_unsafe_rows_and_linked_actions(tmp_path, deadline):
    historical = {'statement': '2026-01-01: past fixture exposure was 21 mg.', 'p_refs': ['P0003']}
    directive = 'Apply 137 Gy immediately.'
    withheld_proposal = 'Start the withheld fixture intervention.'
    gap = {'missing_information': 'Test report unavailable.', 'why_it_matters': 'Result needs interpretation.',
           'how_to_obtain': 'Retrieve the recorded report.', 'responsible_specialty': 'Fixture service',
           'decision_branch': 'Decide after reviewing the report.'}
    actions = [{'action_key': key, 'action': label, 'rationale': 'Review the available fixture records.',
                'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}
               for key, label in [('safe', 'Review original images'), ('first', withheld_proposal),
                                  ('related', 'Review retrieved report'), ('another', 'Reconcile archived notes')]]
    actions.append({**actions[0], 'action_key': 'repetition', 'action': 'Review laboratory documentation',
                    'rationale': 'Review the report to decide the next step. ' + withheld_proposal})
    unsafe = {'statement': directive, 'p_refs': ['P0001']}
    repeated = {'statement': withheld_proposal, 'p_refs': ['P0001']}
    unsupported_timing = {'statement': deadline, 'p_refs': ['P0004']}
    draft = {'current_status': [historical, unsafe, repeated, unsupported_timing],
             'timeline': [historical, unsafe, repeated, unsupported_timing],
             'actions': actions, 'no_action_reason': None,
             'sequence': [{'statement': 'Review original images first.', 'action_refs': ['safe'], 'p_refs': ['P0001']},
                          {'statement': deadline, 'action_refs': ['first'], 'p_refs': ['P0001']},
                          {'statement': 'Read the retrieved report.', 'action_refs': ['first', 'related'], 'p_refs': ['P0001']}],
             'decision_gaps': [{**gap, 'action_refs': ['safe']},
                               {**gap, 'why_it_matters': deadline, 'action_refs': ['another']},
                               {**gap, 'decision_branch': withheld_proposal, 'action_refs': ['safe']},
                               {**gap, 'decision_branch': withheld_proposal}],
             'uncertainties': [withheld_proposal]}
    patient = PATIENT + (historical['statement'] + '\r\nThe past observation lasted 17 days.\r\n').encode()
    imaging = ScriptedProvider().reply('imaging', {})
    imaging['patient_findings'] = [repeated, historical]
    imaging['assessment'].extend((repeated, unsupported_timing))
    provider = ScriptedProvider({'orchestrator': [draft], 'imaging': [imaging]})
    result = run_mdt(patient, config(), output_root=tmp_path, provider=provider)
    selected = read(result, 'drafts/initial.json')
    research = read(result, 'drafts/research_review.json')
    assert result.report.status == 'restricted' and result.report.review_status == 'reviewed'
    assert result.report.selected_draft_sha256 == digest(selected) == read(result, 'drafts/initial_review.json')['draft_sha256']
    assert research['decision'] == selected
    decision = result.report.decision
    assert [row.action_id for row in decision.actions] == ['A1']
    assert [row.action_ids for row in decision.sequence] == [['A1']]
    assert [row.statement for row in decision.current_status] == [historical['statement']]
    assert [row.statement for row in result.report.timeline] == [historical['statement']]
    assert [row.missing_information for row in decision.decision_gaps] == [gap['missing_information']]
    rendered = (result.run_dir / 'report.md').read_text()
    assert all(item not in rendered for item in (directive, deadline, withheld_proposal))
    assert [row.statement for row in result.report.specialists[0].opinion.patient_findings] == [historical['statement']]
    assert [row['statement'] for row in research['specialists'][0]['opinion']['assessment']] == [
        'imaging fixture opinion', withheld_proposal, deadline]
    assert all(any(path in item for item in result.report.limitations)
               for path in ('current_status/1', 'current_status/3', 'timeline/1', 'timeline/3',
                            'sequence/1', 'decision_gaps/1'))


def test_a_local_prose_issue_leaves_the_unrelated_linked_action_and_history(tmp_path):
    status = {'statement': 'Past exposure is documented as 21 mg.', 'p_refs': ['P0003']}
    history = {'statement': '2026-01-01: 既往持续口服试验品21 mg。', 'p_refs': ['P0003']}
    future = {'statement': '口服试验品21 mg。', 'p_refs': ['P0003']}
    unsupported = {'statement': 'Reported historical fixture exposure is 92 mg.', 'p_refs': ['P0001']}
    dated = {'observation_date': '2026-01-03', 'date_precision': 'day', 'p_refs': ['P0004']}
    measurement = {**dated, 'statement': 'Right lesion diameter measured 18 mm.'}
    repeat = {**dated, 'statement': 'Next MRI in 17 days.'}
    bare_order = 'Please prescribe the fictional drug immediately.'
    draft = {'current_status': [status, history, future],
             'timeline': [history, unsupported, measurement, repeat],
             'actions': [{'action_key': 'safe', 'action': 'Review original images',
                          'rationale': 'Review the available fixture records.', 'kind': 'testing',
                          'intent': 'consider', 'p_refs': ['P0001']},
                         {'action_key': 'orders', 'action': 'Review the archived visit', 'rationale': bare_order,
                          'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}],
             'sequence': [{'statement': bare_order, 'action_refs': ['safe'], 'p_refs': ['P0001']}],
             'uncertainties': ['Apply 137 Gy immediately.'], 'no_action_reason': None}
    patient = PATIENT + (history['statement'] + '\r\n'
                         'The recorded diameter was 18 mm and the prior observation interval was 17 days.\r\n').encode()
    imaging = ScriptedProvider().reply('imaging', {})
    imaging['patient_findings'] = [measurement, repeat]
    imaging['assessment'].append({'statement': repeat['statement'], 'p_refs': repeat['p_refs']})
    imaging['assessment'].extend({'statement': text, 'p_refs': ['P0001']}
                                 for text in ('Apply 137 Gy immediately.', bare_order))
    provider = ScriptedProvider({'orchestrator': [draft], 'imaging': [imaging]})
    result = run_mdt(patient, config(), output_root=tmp_path, provider=provider)
    assert result.report.status == 'restricted'
    assert [row.action_id for row in result.report.decision.actions] == ['A1']
    assert not result.report.decision.sequence
    assert bare_order not in (result.run_dir / 'report.md').read_text()
    assert bare_order in (result.run_dir / 'drafts/research_review.md').read_text()
    assert [row.statement for row in result.report.decision.current_status] == [status['statement'], history['statement']]
    assert [row.statement for row in result.report.timeline] == [history['statement'], measurement['statement']]
    assert not result.report.decision.uncertainties
    imaging_result = result.report.specialists[0].opinion
    assert [row.statement for row in imaging_result.assessment] == ['imaging fixture opinion']
    assert [row.statement for row in imaging_result.patient_findings] == [measurement['statement']]
    assert repeat['statement'] not in (result.run_dir / 'report.md').read_text()
    assert repeat['statement'] in (result.run_dir / 'drafts/research_review.md').read_text()
    assert result.report.specialists[3].opinion.assessment[0].statement == 'neurosurgery fixture opinion'


def test_scoped_audit_issue_preserves_other_specialty_interpretations(tmp_path):
    provider = RevisingProvider({'evidence_auditor': [{'findings': [{**MAJOR, 'target': 'S002',
                                'repairable_with_current_sources': False}]}]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert result.report.status == 'restricted' and result.report.decision is None
    assert result.report.review_status == 'major_findings'
    assert result.report.specialists[0].opinion.assessment == []
    assert result.report.specialists[3].opinion.assessment[0].statement == 'neurosurgery fixture opinion'
    assert read(result, 'drafts/research_review.json')['specialists'][0]['opinion']['assessment']


def test_withheld_medication_does_not_reappear_as_a_prose_instruction(tmp_path):
    instruction = 'Start FictionalDrug now.'
    recommendation = 'FictionalDrug is recommended.'
    continuation = '虚构胶囊可继续使用。'
    passive = ('FictionalDrug may be continued.', 'FictionalDrug 可以继续使用。',
               'FictionalDrug can safely be continued.', 'Avoid discontinuation of FictionalDrug.',
               'Continue the established regimen, including FictionalDrug.')
    followup = 'MRI follow-up in 17 days.'
    history = '既往持续使用虚构胶囊（FictionalDrug，口服胶囊）。另有折纸口服胶囊（FictionalDrug，口服胶囊）。'
    independent = '建议使用已有记录查对其他口服胶囊。'
    avoid = '避免按照旧记录恢复 FictionalDrug'
    imaging = ScriptedProvider().reply('imaging', {})
    imaging['patient_findings'] = [{'statement': row, 'p_refs': ['P0003']} for row in (instruction, history)]
    imaging['assessment'].extend({'statement': row, 'p_refs': ['P0001']}
                                 for row in (instruction, recommendation, continuation, followup))
    draft = ScriptedProvider().reply('orchestrator', {})
    draft['current_status'].append({'statement': continuation, 'p_refs': ['P0001']})
    draft['uncertainties'] = [recommendation, followup, 'Clarify the documented comparison scan.']
    draft['no_action_reason'] = None
    draft['actions'] = [
        {'action_key': 'retained', 'action': 'Review original images', 'kind': 'testing',
         'intent': 'consider', 'rationale': independent, 'p_refs': ['P0001']},
        {'action_key': 'unreviewed', 'action': 'Propose unreviewed systemic treatment', 'kind': 'systemic',
         'intent': 'consider', 'rationale': 'Fixture drug proposal.', 'p_refs': ['P0001'],
         'components': [{'name': 'FictionalDrug'}]},
        {'action_key': 'echo', 'action': 'Review laboratory documentation', 'kind': 'testing',
         'intent': 'consider', 'rationale': continuation, 'p_refs': ['P0001']},
        {'action_key': 'avoid', 'action': avoid, 'kind': 'testing', 'intent': 'avoid',
         'rationale': '核对既往用药资料。', 'p_refs': ['P0001']},
        {'action_key': 'contradictory', 'action': 'Avoid resuming FictionalDrug, then start FictionalDrug',
         'kind': 'testing', 'intent': 'avoid', 'rationale': 'Review the chart.', 'p_refs': ['P0001']},
        *[{'action_key': f'passive_{i}', 'action': f'Review clinical record {i}', 'kind': 'testing',
           'intent': 'consider', 'rationale': text, 'p_refs': ['P0001']} for i, text in enumerate(passive)],
    ]
    def unreviewed_delta(context):
        target, = context['pharmacy_targets']
        return {'checks': [{'target': target['id'], 'status': 'unreviewed',
                            'assessment': 'The fixture has no applicable medication evidence.',
                            'p_refs': target['p_refs']}]}

    result = run_mdt(PATIENT + history.encode(), config(), output_root=tmp_path,
                     provider=ScriptedProvider({'orchestrator': [draft], 'imaging': [imaging],
                                                'pharmacy_delta': [unreviewed_delta]}))
    assert result.report.status == 'restricted'
    assert [row.action_id for row in result.report.decision.actions] == ['A1', 'A4']
    assert result.report.decision.uncertainties == ['Clarify the documented comparison scan.']
    assert [row.statement for row in result.report.specialists[0].opinion.patient_findings] == [history]
    for name in ('report.md', 'report.json'):
        rendered = (result.run_dir / name).read_text()
        assert not any(item in rendered for item in (instruction, recommendation, continuation, followup, *passive))
        assert avoid in rendered and independent in rendered
    research = (result.run_dir / 'drafts/research_review.md').read_text()
    assert all(item in research for item in (instruction, recommendation, continuation, history, followup))


@pytest.mark.parametrize('represented', [True, False])
def test_contrast_exposure_awaiting_review_is_not_published_as_prose(tmp_path, represented):
    recommendations = ('MRI with contrast is recommended.', 'Repeat MRI with contrast is recommended.',
                       '建议行增强头颅 MRI。', 'Perform a brain MRI with contrast.', 'MRI with contrast should be obtained.',
                       'MRI with intravenous contrast is recommended.', 'Brain MRI with and without contrast is recommended.',
                       'MRI w/ contrast is recommended.', 'Postcontrast MRI is recommended.',
                       'MRI with contrast, after verification, should be obtained.')
    record_review = 'Review the archived Contrast-enhanced MRI record.'
    draft = ScriptedProvider().reply('orchestrator', {})
    draft['no_action_reason'] = None
    draft['actions'] = [
        *[{'action_key': f'echo_{i}', 'action': f'Check fixture result {i}', 'kind': 'testing',
           'intent': 'consider', 'rationale': statement, 'p_refs': ['P0001']}
          for i, statement in enumerate(recommendations)],
        {'action_key': 'record', 'action': record_review, 'kind': 'testing', 'intent': 'consider',
         'rationale': 'Verify the existing record date.', 'p_refs': ['P0001']},
    ]
    if represented:
        draft['actions'].insert(0, {
            'action_key': 'withheld', 'action': 'Perform the fixture scan', 'kind': 'testing', 'intent': 'consider',
            'rationale': 'Fixture safety check.', 'p_refs': ['P0001'],
            'procedure': {'name': 'Contrast-enhanced MRI', 'pharmacy_risk': 'contrast'},
        })
    draft['uncertainties'] = [recommendations[0], 'Confirm the date of the separate CT.']
    imaging = ScriptedProvider().reply('imaging', {})
    imaging['assessment'] = [{'statement': statement, 'p_refs': ['P0001']} for statement in (*recommendations, record_review)]

    def unsafe_delta(context):
        target, = context['pharmacy_targets']
        return {'checks': [{'target': target['id'], 'status': 'unsafe',
                            'assessment': 'A synthetic safety prerequisite failed.',
                            'p_refs': target['p_refs']}]}

    provider = ScriptedProvider({'orchestrator': [draft], 'imaging': [imaging], 'pharmacy_delta': [unsafe_delta]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert ('pharmacy_delta' in [stage for stage, *_ in provider.requests]) == represented
    assert result.report.status == 'restricted'
    assert [row.action for row in result.report.decision.actions] == [record_review]
    assert result.report.decision.uncertainties == ['Confirm the date of the separate CT.']
    for name in ('report.md', 'report.json'):
        rendered = (result.run_dir / name).read_text()
        assert record_review in rendered
        assert all(statement not in rendered for statement in recommendations)
    research = (result.run_dir / 'drafts/research_review.md').read_text()
    assert all(statement in research for statement in recommendations)


def test_isolated_treatment_history_does_not_reappear_in_specialist_prose():
    planned = '拟使用虚构药物。'
    received = '患者已接受虚构药物。'
    independent = '胸部和颅内需要分别评估。'
    patient = {'P0001': planned, 'P0002': '合成胸部随访。'}
    role = 'primary_oncology'
    opinion = OncologyAssessment(role=role, execution_status='completed', specialty_details={}, assessment=[
        {'statement': received, 'p_refs': ['P0001']},
        {'statement': independent, 'p_refs': ['P0002']},
    ], patient_findings=[
        {'statement': received, 'p_refs': ['P0001']},
        {'statement': planned, 'p_refs': ['P0001']},
        {'statement': independent, 'p_refs': ['P0002']},
    ])
    record = RoleExecutionRecord(role=role, stage=role, execution_status='completed', elapsed_seconds=0,
        candidate_integrity='partial', isolated_items=[IsolatedItem(stage=role, location='specialty_details/episodes/0',
            reason='The cited material records a planned treatment.', submitted_json='{"p_refs":["P0001"]}')])
    published, _ = publish_specialist(SpecialistRun(record=record, opinion=opinion), allow_interpretations=True,
                                     patient=patient, affected_targets=(), withheld_actions=())
    assert [row.statement for row in published.opinion.assessment] == [independent]
    assert [row.statement for row in published.opinion.patient_findings] == [planned, independent]
    assert [row.statement for row in opinion.assessment] == [received, independent]
    assert [row.statement for row in opinion.patient_findings] == [received, planned, independent]


@pytest.mark.parametrize('intent', ['defer', 'avoid', 'conditional'])
def test_pharmacy_limit_applies_on_nonpreferred_or_repeated_actions(tmp_path, intent):
    statement = 'Order the synthetic intervention immediately.'
    draft = {'current_status': [{'statement': statement, 'p_refs': ['P0001']}],
             'actions': [{**action(candidate()), 'intent': intent, 'action': statement}], 'no_action_reason': None}
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=ScriptedProvider({'orchestrator': [draft]}))
    assert result.report.status == 'restricted' and result.report.decision is None
    assert statement not in (result.run_dir / 'report.md').read_text()


def test_forged_audit_stage_does_not_match_draft(tmp_path, monkeypatch):
    from mdt_v10_multi.pipeline import Run

    original = Run.audit

    def audit(self, draft, **kwargs):
        review = original(self, draft, **kwargs)
        substituted_execution = next(record for record in self.stages if record.role == 'orchestrator')
        return review.model_copy(update={'execution': substituted_execution})

    monkeypatch.setattr(Run, 'audit', audit)
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=ScriptedProvider())
    assert result.report.status == 'restricted' and result.report.review_status == 'unavailable'


def test_delta_retries_contribute_to_the_global_limit(tmp_path):
    invalid = {'unexpected_field': 1}
    overrides = {stage: [invalid] for stage in (*INITIAL_STAGES, 'pharmacy_delta', 'revise', 're_review')}
    provider = DeltaProvider(overrides)
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    execution = read(result, 'execution.json')
    assert 18 <= result.model_requests == len(provider.requests) <= 22
    assert execution['global_budget_used'][0] == result.model_requests
    assert execution['delta_budget_used'][0] == 2


def test_observe_reaches_re_review_with_structured_recovery_and_later_delta(tmp_path):
    stages = (*INITIAL_STAGES[:8], 'pharmacy_delta', 'evidence_auditor', 'revise', 're_review')
    provider = DeltaProvider({stage: [{'unexpected_field': 1}] for stage in stages})
    result = run_mdt(PATIENT, config(budget_mode='observe'), output_root=tmp_path, provider=provider)
    calls = read(result, 'execution.json')['model_calls']
    assert result.model_requests == len(calls) == 25
    expected = [(stage, status) for stage in stages for status in ('failed', 'completed')]
    expected.insert(-2, ('pharmacy_delta', 'completed'))
    assert [(row['stage'], row['status']) for row in calls] == expected
