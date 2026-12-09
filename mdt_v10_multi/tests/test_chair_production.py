import pytest

from mdt_v10_multi.budget import MultiConfig
from mdt_v10_multi.chair_schema import ChairSynthesis
from mdt_v10_multi.models import MDTDraft
from mdt_v10_multi.pipeline import digest, run_mdt
from mdt_v10_multi.safety import retain_linked_actions, retain_unrelated_prose
from test_execution import PATIENT, ScriptedProvider, config, read


IMAGING_OBSERVATION = (
    'The synthetic interval image shows opposing changes between the two markers. '
    'The first marker increased on the most recent image. The other marker decreased in the same interval. '
    'The records identify the date of the comparison but do not describe the intervening synthetic regimen. '
    '完成。结束。以上。'
)


class SemanticChairProvider(ScriptedProvider):
    def reply(self, stage, context):
        if stage == 'imaging':
            result = super().reply(stage, context)
            result['patient_findings'] = [{**self.fact(), 'statement': IMAGING_OBSERVATION}]
            return result
        if stage != 'orchestrator':
            return super().reply(stage, context)
        judgments = context['independent_judgments']
        return {
            'overall_assessment': {
                'statement': 'The synthetic record shows mixed interval changes and uncertain subsequent treatment.',
            },
            'specialist_dispositions': [
                {'judgment_key': row['judgment_key'], 'disposition': 'adopt',
                 'rationale': f"Adopt the completed {row['role']} synthetic judgment."}
                for row in judgments
            ],
            'actions': [{
                'action_key': 'review',
                'action': 'Review the synthetic source record',
                'rationale': 'The completed synthetic judgment supports source review',
                'kind': 'testing', 'intent': 'consider', 'priority': 'preferred',
            }],
            'unresolved_issues': [],
            'no_action_reason': None,
        }


def test_semantic_chair_is_default_and_preserves_audit_and_readiness(tmp_path):
    assert MultiConfig.model_fields['chair_interface'].default == 'semantic'
    provider = SemanticChairProvider()
    result = run_mdt(PATIENT, config(chair_interface='semantic'), output_root=tmp_path, provider=provider)

    stage, instruction, context, schema = next(row for row in provider.requests if row[0] == 'orchestrator')
    assert schema is not ChairSynthesis
    assert set(schema.model_fields) == set(ChairSynthesis.model_fields)
    assert context['independent_judgments']
    assert context['prepared']['patient_findings'] == [provider.fact()]
    definitions = schema.model_json_schema()['$defs']
    fields = definitions['ChairAction']['properties']
    assert {'p_refs', 'e_refs', 'basis_refs', 'parameters', 'pharmacy_change'}.isdisjoint(fields)
    assert 'ChairAdoptedAction' not in definitions
    upstream = context['upstream_opinions'][0]['opinion']['assessment'][0]
    assert upstream['judgment_key'] == context['independent_judgments'][0]['judgment_key']
    assert set(context['independent_judgments'][0]) == {'judgment_key', 'role'}
    timeline = read(result, 'roles/orchestrator/output.json')['timeline']
    assert timeline[0]['observation_date'] == '2026-01-03'
    assert timeline[0]['date_precision'] == 'day'
    assert any(row['statement'] == provider.fact()['statement'] for row in timeline)
    recovery = read(result, 'roles/orchestrator/recovery.json')
    assert recovery['action_bindings'] == {'review': 'A1'}
    assert recovery['provenance']['actions/0'] == 'unresolved'
    assert read(result, 'chair_handoff_audit.json')['retention_invariants']['passed']
    auditor = next(row for row in provider.requests if row[0] == 'evidence_auditor')[2]
    assert [row['statement'] for row in auditor['draft']['timeline']] == [row['statement'] for row in timeline]
    for section in ('current_status', 'actions', 'specialist_dispositions'):
        assert auditor['draft'][section][0]['source_status'] == 'unresolved'
        assert auditor['draft'][section][0]['p_refs'] == auditor['draft'][section][0]['e_refs'] == []
    review = read(result, 'drafts/initial_review.json')
    draft = read(result, 'drafts/initial.json')
    assert review['draft_sha256'] == review['execution']['draft_sha256'] == digest(draft)
    audit_record = read(result, 'roles/evidence_auditor/record.json')
    assert audit_record['draft_sha256'] == result.report.selected_draft_sha256 == digest(draft)
    assert review['run_id'] == result.run_dir.name
    assert result.report.chair_readiness.final_ready
    assert result.report.review_status == 'reviewed'
    assert result.report.status == 'restricted'
    assert result.report.decision is None
    research = read(result, 'drafts/research_review.json')
    assert research['decision']['actions'][0]['action_id'] == 'A1'
    assert research['timeline'] == research['decision']['timeline']
    assert research['timeline'][0]['observation_date'] == research['last_observation_date'] == '2026-01-03'
    rendered = (result.run_dir / 'drafts/research_review.md').read_text()
    assert '最近病程观察日期 2026-01-03' in rendered
    assert '[关键时间线](#case-timeline)' in rendered
    assert not result.report.clinical_approval


@pytest.mark.parametrize(('variant', 'visible'), [
    ('withheld_dependent', ['A1', 'A4']),
    ('withheld_prerequisite', ['A4']),
    ('repeated_action_in_gap', ['A4']),
    ('unsafe_gap', ['A4']),
    ('unsafe_sequence', ['A1', 'A4']),
    ('disputed_sequence', ['A1', 'A4']),
    ('repeated_action_in_sequence', ['A1']),
    ('rewritten_sequence', ['A1', 'A4']),
    ('rewritten_gap', ['A1', 'A4']),
])
def test_semantic_publication_preserves_required_conditions(tmp_path, variant, visible):
    second_action = 'Review interval marker changes.'
    unsafe_instruction = 'Prescribe the unverified fixture intervention.'
    condition = 'Document the original acquisition method before interpreting the marker.'

    class PublicationProvider(SemanticChairProvider):
        def reply(self, stage, context):
            if stage == 'prepare':
                return {'patient_findings': [self.fact()], 'actual_medications': [],
                        'medication_coverage': 'no_relevant_exposure', 'decision_gaps': [],
                        'evidence_tasks': [], 'limitations': []}
            if stage in {'molecular_pathology', 'neurosurgery'}:
                output = super().reply(stage, context)
                del output['specialty_details']
                if stage == 'neurosurgery':
                    output.update(proposed_actions=[], decision_gaps=[])
                return output
            if stage == 'oncology_pharmacy':
                return {'execution_status': 'completed', 'specialty_details': {
                    'medication_coverage': {'status': 'no_relevant_exposure',
                                            'statement': 'The test marker record contains no relevant exposure.',
                                            'p_refs': ['P0001']},
                    'reconciled_medications': [], 'checks': []}, 'decision_gaps': [], 'limitations': []}
            if stage == 'orchestrator':
                output = super().reply(stage, context)
                output['overall_assessment']['p_refs'] = ['P0001']
                coordination = 'Use the source comparison to choose the follow-on assessment.'
                if variant == 'unsafe_sequence':
                    coordination = unsafe_instruction
                elif variant == 'disputed_sequence':
                    output['overall_assessment']['statement'] = coordination
                elif variant == 'repeated_action_in_sequence':
                    coordination = 'A separate condition remains. Review the independent laboratory record.'
                actions = [
                    ('baseline', 'Compare the original source records.', []),
                    ('interval', second_action, ['baseline']),
                    ('summary', 'Document the synthetic extent assessment.', ['interval']),
                    ('independent', 'Review the independent laboratory record.', []),
                ]
                held = {'withheld_prerequisite': 'baseline', 'repeated_action_in_sequence': 'independent'}
                safe = variant in {'unsafe_gap', 'unsafe_sequence', 'disputed_sequence'}
                output['actions'] = [{'action_key': key, 'action': statement, 'kind': 'testing', 'intent': 'consider',
                    'rationale': (unsafe_instruction if not safe and key == held.get(variant, 'interval')
                                  else 'The original fixture record can clarify the documented assessment.'),
                    'depends_on': dependencies,
                    'coordination': (coordination if key == 'interval' else
                                     'The interval comparison informs the extent assessment.' if dependencies else None),
                } for key, statement, dependencies in actions]
                branch = {'repeated_action_in_gap': second_action, 'unsafe_gap': unsafe_instruction}.get(variant, condition)
                output['unresolved_issues'] = [{
                    'action_keys': ['baseline', 'interval'], 'missing_information': 'Original acquisition method.',
                    'why_it_matters': 'Comparison depends on a consistent acquisition method.',
                    'how_to_obtain': 'Retrieve the original fixture record.', 'responsible_specialty': 'Imaging',
                    'decision_branch': branch,
                }]
                return output
            if stage == 'evidence_auditor':
                observations = context['draft']
                targets = [row for field in ('actions', 'sequence', 'specialist_dispositions')
                           for row in observations[field] if row.get('source_status') == 'unresolved']
                findings = [{'severity': 'minor', 'category': 'evidence', 'target': row['target_id'],
                             'description': 'Bind the documented fixture source.', 'p_refs': ['P0001'],
                             'required_change': 'Attach the source.', 'repairable_with_current_sources': True}
                            for row in targets]
                if variant == 'rewritten_gap':
                    findings.append({**findings[0], 'severity': 'major',
                                     'target': observations['decision_gaps'][0]['target_id']})
                elif variant == 'disputed_sequence':
                    findings.append({**findings[0], 'severity': 'major', 'category': 'contradiction',
                                     'target': observations['current_status'][0]['target_id'],
                                     'description': 'The record does not support this sequence.',
                                     'required_change': 'Correct the stated status.'})
                return {'findings': findings}
            if stage == 'revise':
                items = {row['target_id']: row for row in context['items']}
                edits = []
                for finding in context['findings']:
                    row = items[finding['target']]
                    changes = {'p_refs': ['P0001']}
                    if row['section'] == 'decision_gaps':
                        changes = {'decision_branch': 'Confirm the original protocol before interpretation.',
                                   'action_refs': row['action_refs'][::-1]}
                    elif variant == 'disputed_sequence' and row['section'] == 'current_status':
                        changes['statement'] = 'The fixture contains two independent laboratory records.'
                    elif variant == 'rewritten_sequence' and row['section'] == 'sequence':
                        changes['statement'] = 'Coordinate after reviewing the comparison in the source record.'
                    edits.append({'target': finding['target'], 'changes': changes,
                                  'finding_ids': [finding['finding_id']], 'reason': 'Apply the reported correction.'})
                return {'edits': edits}
            if stage == 're_review':
                return {'findings': [], 'resolved_finding_ids': [row['finding_id'] for row in context['prior_findings']]}
            return super().reply(stage, context)

    result = run_mdt(PATIENT, config(chair_interface='semantic', budget_mode='observe', upstream_interface='focused',
                                     revision_interface='local'),
                     output_root=tmp_path, provider=PublicationProvider())
    report = read(result, 'report.json')
    research = read(result, 'drafts/research_review.json')
    revised = read(result, 'drafts/revision.json')
    assert report['status'] == 'restricted' and report['review_status'] == 'reviewed'
    assert report['selected_draft_sha256'] == digest(revised)
    assert [row['action_id'] for row in research['decision']['actions']] == ['A1', 'A2', 'A3', 'A4']
    expected_gap_links = ['A2', 'A1'] if variant == 'rewritten_gap' else ['A1', 'A2']
    assert research['decision']['decision_gaps'][0]['action_ids'] == expected_gap_links
    assert [row['action_id'] for row in report['decision']['actions']] == visible
    assert not report['decision']['sequence']
    if variant == 'disputed_sequence':
        assert any('行动时序涉及独立审核指出的事实问题' in item for item in report['limitations'])
        assert research['decision']['sequence'][0]['action_ids'] == ['A2', 'A1']
    rendered = (result.run_dir / 'report.md').read_text()
    assert unsafe_instruction not in rendered and second_action not in rendered
    if 'A1' in visible:
        assert report['decision']['decision_gaps'] == [{**revised['decision_gaps'][0], 'action_ids': ['A1']}]
        assert revised['decision_gaps'][0]['decision_branch'].rstrip('.') in rendered
    else:
        assert not report['decision']['decision_gaps']


def test_identifiers_do_not_count_as_withheld_treatment_mentions():
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'The independent finding is supported.', 'e_refs': ['E0002']}],
        'actions': [
            {'action_id': action_id, 'action': description, 'rationale': 'Clarify the source.',
             'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001'], 'procedure': procedure}
            for action_id, description, procedure in (
                ('A1', 'Retrieve the original report.', None),
                ('A2', 'Compare the verified observations.', None),
                ('A3', 'Evaluate the unverified intervention.', 'E0002'),
                ('A4', 'Evaluate the separate unverified intervention.', 'A1'),
            )
        ],
        'sequence': [{'statement': 'Compare once the original report is available.',
                      'action_ids': ['A2', 'A1'], 'e_refs': ['E0002']}],
        'decision_gaps': [{'missing_information': 'The original acquisition date.',
                           'why_it_matters': 'It identifies the interval.',
                           'how_to_obtain': 'Retrieve the signed report.',
                           'responsible_specialty': 'Imaging',
                           'decision_branch': 'Compare when the date has been verified.',
                           'action_ids': ['A1', 'A2']}],
    })
    links = {('sequence', 0), ('decision_gaps', 0)}
    visible, gaps = retain_linked_actions(draft, draft.actions[:2], {}, chair_links=links)
    assert visible == draft.actions[:2] and gaps == draft.decision_gaps
    unsafe = draft.sequence[0].model_copy(update={'statement': 'Proceed with E0002 after retrieval.'})
    assert retain_unrelated_prose(draft.sequence + [unsafe], draft.actions[2:], {}) == draft.sequence
    assert retain_unrelated_prose(draft.current_status, draft.actions[2:], {}) == draft.current_status


def test_inherited_timeline_accepts_the_same_short_observations_as_prepare(tmp_path):
    class ShortObservationProvider(SemanticChairProvider):
        def reply(self, stage, context):
            output = super().reply(stage, context)
            if stage == 'prepare':
                output['patient_findings'].append({**self.fact(), 'statement': 'MRI'})
            return output

    provider = ShortObservationProvider()
    result = run_mdt(PATIENT, config(chair_interface='semantic'), output_root=tmp_path, provider=provider)
    draft = read(result, 'drafts/initial.json')
    timeline = next(row[2]['draft']['timeline'] for row in provider.requests if row[0] == 'evidence_auditor')
    assert {row['statement'] for row in timeline} == {IMAGING_OBSERVATION, provider.fact()['statement'], 'MRI'}
    assert read(result, 'drafts/initial_review.json')['draft_sha256'] == digest(draft)


@pytest.mark.parametrize('decision_finding', [True, False])
def test_timeline_fact_finding_withholds_only_the_inherited_observation(tmp_path, decision_finding):
    class DisputedObservationProvider(SemanticChairProvider):
        def reply(self, stage, context):
            output = super().reply(stage, context)
            wrong = {**self.fact(), 'anatomical_compartment': 'Right', 'comparison_target': 'prior scan'}
            if stage == 'imaging':
                left = {**wrong, 'anatomical_compartment': 'Left'}
                output['patient_findings'] = [wrong, left]
                wrong_lesion = {**wrong, 'location': 'Right marker', 'imaging_appearance': 'Synthetic marker'}
                output['specialty_details']['lesions'] = [wrong_lesion,
                    {**wrong_lesion, 'observation_date': '2026-01-02'},
                    {**left, 'location': 'Left marker', 'imaging_appearance': 'Synthetic marker'}]
                output['assessment'].append({'statement': wrong['statement'], 'p_refs': wrong['p_refs']})
            elif stage == 'primary_oncology':
                refs = ['P0002'] if decision_finding else ['P0001']
                extra_source = {**wrong, 'p_refs': refs}
                valid_response = {**extra_source, 'comparison_target': 'baseline scan'}
                output['patient_findings'] = [extra_source]
                output['specialty_details']['cancer_type'] = extra_source
                output['specialty_details']['episodes'] = [
                    {'p_refs': ['P0002'], 'administration_dates_as_reported': ['2026-01-02'],
                     'responses': [{**extra_source, 'p_refs': ['P0001', 'P0002']}, valid_response]},
                    {'p_refs': ['P0002'], 'responses': [extra_source]},
                ]
                if not decision_finding:
                    output['specialty_details']['episodes'][0]['responses'].append({**wrong, 'p_refs': ['P0002']})
            elif stage == 'evidence_auditor':
                row = context['draft']['timeline'][0]
                original = context['upstream_opinions'][0]['opinion']['patient_findings'][0]
                assert row['p_refs'] == (['P0001', 'P0002'] if decision_finding else ['P0001'])
                issue = {
                    'severity': 'major', 'category': 'patient_fact',
                    'description': 'The right-sided observation has an incorrect comparison target.',
                    'required_change': 'Verify the comparison study in the fixture.',
                    'p_refs': ['P0001'], 'repairable_with_current_sources': False,
                }
                output['findings'] = [{**issue, 'scope': 'source_opinion', 'target': original['source_id']}]
                if decision_finding:
                    output['findings'].append({**issue, 'target': row['target_id']})
            return output

    result = run_mdt(PATIENT, config(chair_interface='semantic'), output_root=tmp_path,
                     provider=DisputedObservationProvider())
    assert result.report.review_status == 'major_findings'
    imaging, oncology = [section.opinion for section in result.report.specialists[:2]]
    assert [row.anatomical_compartment for row in imaging.patient_findings] == ['Left']
    assert [(row.location, row.observation_date) for row in imaging.specialty_details.lesions] == [
        ('Right marker', '2026-01-02'), ('Left marker', '2026-01-03')]
    assert not oncology.patient_findings
    assert oncology.specialty_details.cancer_type is None
    episode, = oncology.specialty_details.episodes
    assert episode.administration_dates_as_reported == ['2026-01-02']
    assert [row.comparison_target for row in episode.responses] == (
        ['baseline scan'] if decision_finding else ['baseline scan', 'prior scan'])
    assert imaging.assessment and oncology.assessment
    assert all(row.statement != DisputedObservationProvider.fact()['statement'] for row in imaging.assessment)
    research = read(result, 'drafts/research_review.json')
    assert [len(section['opinion']['patient_findings']) for section in research['specialists'][:2]] == [2, 1]
    report_lines = (result.run_dir / 'drafts/research_review.md').read_text().splitlines()
    assert any('独审提示事实待核' in line and 'Right marker' in line and '2026-01-03' in line for line in report_lines)
    assert all('独审提示事实待核' not in line for line in report_lines if 'Right marker' in line and '2026-01-02' in line)
    assert any('独审提示事实待核 · ' + DisputedObservationProvider.fact()['statement'] in line
               and '（' not in line for line in report_lines)


def test_disputed_status_and_lesion_preserve_distinct_patient_observations(tmp_path):
    wrong_status = {'statement': 'Both synthetic markers shrank.', 'p_refs': ['P0001']}
    enhancement = {'statement': 'Peripheral enhancement is reported.', 'p_refs': ['P0001'],
                   'imaging_appearance': 'Peripheral enhancement'}
    imaging = ScriptedProvider().reply('imaging', {})
    imaging['assessment'].append(wrong_status)
    imaging['patient_findings'] = [wrong_status, {**wrong_status, 'observation_date': '2026-01-02',
                                                  'date_precision': 'day', 'anatomical_compartment': 'left'}]
    imaging['specialty_details']['lesions'] = [{**enhancement, 'location': side} for side in ('Right', 'Left')]

    def review(context):
        source = context['upstream_opinions'][0]['opinion']['specialty_details']['lesions'][0]['source_id']
        common = {'severity': 'major', 'category': 'patient_fact', 'required_change': 'Check the original images.',
                  'p_refs': ['P0001'], 'repairable_with_current_sources': False}
        return {'findings': [
            {**common, 'target': context['draft']['current_status'][0]['target_id'],
             'description': 'The two observations were conflated.'},
            {**common, 'scope': 'source_opinion', 'target': source, 'description': 'The right marker has no enhancement.'},
        ]}

    provider = ScriptedProvider({'imaging': [imaging], 'evidence_auditor': [review],
                                 'orchestrator': [{'current_status': [wrong_status], 'actions': [],
                                                   'no_action_reason': 'Fixture observation only.'}]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert result.report.review_status == 'major_findings'
    opinion = result.report.specialists[0].opinion
    assert [row.statement for row in opinion.assessment] == ['imaging fixture opinion']
    assert [row.anatomical_compartment for row in opinion.patient_findings] == ['left']
    assert [row.location for row in opinion.specialty_details.lesions] == ['Left']
    research = (result.run_dir / 'drafts/research_review.md').read_text()
    assert '独审提示事实待核 · Both synthetic markers shrank.' in research
    assert '独审提示事实待核 · Right' in research
    assert '独审提示事实待核 · Left' not in research


def test_minor_source_binding_can_trigger_revision_and_same_draft_review(tmp_path):
    class BindingProvider(SemanticChairProvider):
        def reply(self, stage, context):
            if stage == 'evidence_auditor':
                overview = context['draft']['current_status'][0]
                return {'findings': [{'severity': 'minor', 'scope': 'decision', 'category': 'evidence',
                    'target': overview['target_id'], 'description': 'The supported status lacks a bound source.',
                    'required_change': 'Attach the source for this status.', 'p_refs': ['P0001'],
                    'repairable_with_current_sources': True}]}
            if stage == 'revise':
                overview = context['draft_to_revise']['current_status'][0]
                return {'current_status': [{'target_id': overview['target_id'], 'finding_ids': ['F001'],
                    'replacement': {'statement': overview['statement'], 'p_refs': ['P0001']},
                    'reason': 'Bind documented status'}]}
            return super().reply(stage, context)

    result = run_mdt(PATIENT, config(chair_interface='semantic', budget_mode='observe'), output_root=tmp_path,
                     provider=BindingProvider())
    revised = read(result, 'drafts/revision.json')
    assert revised['current_status'][0]['p_refs'] == ['P0001']
    assert 'source_status' not in revised['current_status'][0]
    assert result.report.selected_review_stage == 're_review'
    assert result.report.selected_draft_sha256 == digest(revised)
    assert result.report.status == 'restricted' and result.report.decision is None


def test_unbound_minor_finding_survives_an_omission_in_re_review(tmp_path):
    class BindingProvider(SemanticChairProvider):
        def reply(self, stage, context):
            if stage == 'evidence_auditor':
                return {'findings': [
                    {'severity': 'minor', 'scope': 'decision', 'category': 'evidence',
                     'target': context['draft'][field][0]['target_id'],
                     'description': 'The supported statement lacks a bound source.',
                     'required_change': 'Attach the supporting patient source.', 'p_refs': ['P0001'],
                     'repairable_with_current_sources': True}
                    for field in ('current_status', 'actions')
                ]}
            if stage == 'revise':
                field = 'current_status' if not context['draft_to_revise']['current_status'][0]['p_refs'] else 'actions'
                row = context['draft_to_revise'][field][0]
                finding = next(f for f in context['findings'] if f['target'] == row['target_id'])
                fields = ('statement',) if field == 'current_status' else ('action', 'rationale', 'kind', 'intent', 'priority')
                replacement = {key: row[key] for key in fields}
                return {field: [{'target_id': row['target_id'], 'finding_ids': [finding['finding_id']],
                                 'replacement': {**replacement, 'p_refs': ['P0001']}, 'reason': 'Bind the source.'}]}
            if stage == 're_review':
                original = context['prior_draft']['current_status'][0]
                target = context['prior_draft']['actions'][0]['target_id'] if original['p_refs'] else original['target_id']
                findings = [] if original['p_refs'] else [{
                    'severity': 'minor', 'category': 'omission', 'target': context['draft']['current_status'][0]['target_id'],
                    'description': 'The summary could be clearer.', 'required_change': 'Clarify after source review.',
                    'repairable_with_current_sources': False,
                }]
                return {'findings': findings, 'resolved_finding_ids': [
                    f['finding_id'] for f in context['prior_findings'] if f['target'] == target]}
            return super().reply(stage, context)

    result = run_mdt(PATIENT, config(chair_interface='semantic', budget_mode='observe'),
                     output_root=tmp_path, provider=BindingProvider())
    first = read(result, 'drafts/revisions/round_001/review.json')
    assert [row['target'] for row in first['unresolved_prior_findings']] == ['actions/0']
    final = read(result, 'drafts/revisions/round_002/draft.json')
    final_review = read(result, 'drafts/revisions/round_002/review.json')
    assert final['actions'][0]['p_refs'] == ['P0001']
    assert result.report.selected_draft_sha256 == final_review['draft_sha256'] == digest(final)
    research = (result.run_dir / 'drafts/research_review.md').read_text()
    assert '1 · 轻微 · 有效决策 · current\\_status/0' in research
    assert '2 · 轻微 · 有效决策 · actions/0' in research
    assert '上一轮待处理问题 2' in research
    assert f'上一轮待处理问题对应稿件 `{first["draft_sha256"]}`' in research


@pytest.mark.parametrize('provisional', [False, True])
def test_failed_specialty_preserves_absence_and_blocks_final_decision(tmp_path, provisional):
    provider = SemanticChairProvider({'radiation': [None, None]})
    result = run_mdt(
        PATIENT, config(chair_interface='semantic', allow_provisional_synthesis=provisional),
        output_root=tmp_path, provider=provider,
    )

    chair_requests = [row for row in provider.requests if row[0] == 'orchestrator']
    assert not result.report.chair_readiness.final_ready
    assert result.report.status == 'incomplete'
    assert result.report.decision is None
    assert any(row.role == 'radiation' and row.code == 'unavailable'
               for row in result.report.chair_readiness.blockers)
    if provisional:
        _, _, context, _ = chair_requests[0]
        assert context['synthesis_mode'] == result.report.synthesis_mode == 'provisional'
        assert context['missing_opinions'] == [{'role': 'radiation', 'execution_status': 'failed'}]
        assert all(row['role'] != 'radiation' for row in context['independent_judgments'])
        absent = next(row for row in context['upstream_opinions'] if row['role'] == 'radiation')
        assert absent['opinion'] is None
        assert result.report.review_status == 'reviewed'
    else:
        assert chair_requests == []
        assert result.report.synthesis_mode == 'not_run'
        assert result.report.review_status == 'not_generated'


def test_missing_specialty_judgment_and_unknown_dependency_are_reported_together(tmp_path):
    class MissingDispositionProvider(SemanticChairProvider):
        def reply(self, stage, context):
            result = super().reply(stage, context)
            if stage == 'orchestrator':
                result['specialist_dispositions'].pop()
                result['actions'][0].update(
                    depends_on=['missing'],
                    coordination='Review after retrieving the specified synthetic source.',
                )
            return result

    provider = MissingDispositionProvider()
    result = run_mdt(PATIENT, config(chair_interface='semantic'), output_root=tmp_path, provider=provider)

    receipt = read(result, 'roles/orchestrator/recovery.json')
    first = receipt['validation_attempts'][0]
    assert first['status'] == 'rejected'
    assert {tuple(row['path']) for row in first['detected_problems']} == {
        ('specialist_dispositions',), ('actions', 0, 'depends_on'),
    }


def test_unprojected_and_projected_semantic_conditions_share_prompt_and_schema(tmp_path):
    runs = []
    for projected in (False, True):
        provider = SemanticChairProvider()
        result = run_mdt(PATIENT, config(chair_interface='semantic', chair_projection=projected),
                         output_root=tmp_path / str(projected), provider=provider)
        request = next(row for row in provider.requests if row[0] == 'orchestrator')
        runs.append((request, read(result, 'roles/orchestrator/output.json')))
    (first, first_output), (second, second_output) = runs
    assert first[1] == second[1]
    assert first[3].model_json_schema() == second[3].model_json_schema()
    assert first_output == second_output
    assert first[2]['independent_judgments'] == second[2]['independent_judgments']
    original = first[2]['upstream_opinions'][0]['opinion']['patient_findings'][0]['statement']
    projected = second[2]['upstream_opinions'][0]['opinion']['patient_findings'][0]['statement']
    assert original == first_output['timeline'][0]['statement'] == IMAGING_OBSERVATION
    assert projected == IMAGING_OBSERVATION.removesuffix(' 完成。结束。以上。')


def test_new_chair_drug_intent_with_new_conditions_enters_pharmacy_delta(tmp_path):
    class PharmacyIntentProvider(SemanticChairProvider):
        def reply(self, stage, context):
            result = super().reply(stage, context)
            ingredient = [{'name': 'SyntheticIngredient', 'route': 'oral'}]
            if stage == 'primary_oncology':
                result['proposed_actions'] = [{
                    'action': 'Review the synthetic regimen', 'rationale': 'The fixture documents a prior regimen.',
                    'kind': 'systemic', 'intent': 'consider', 'p_refs': ['P0002'],
                    'components': ingredient, 'prerequisites': ['Confirm the prior exposure'],
                }]
            elif stage == 'orchestrator':
                result['actions'][0].update(
                    kind='systemic', components=[{'name': 'SyntheticIngredient'}],
                    prerequisites=['Confirm the fixture laboratory result before review'],
                )
            elif stage == 'pharmacy_delta':
                result = {'checks': [{
                    'target': context['pharmacy_targets'][0]['id'],
                    'status': 'unreviewed',
                    'assessment': 'The fixture documents prior use but no current laboratory values.',
                    'p_refs': ['P0002'],
                }]}
            return result

    provider = PharmacyIntentProvider()
    result = run_mdt(PATIENT, config(chair_interface='semantic'), output_root=tmp_path, provider=provider)

    _, _, delta, _ = next(row for row in provider.requests if row[0] == 'pharmacy_delta')
    assert len(delta['pharmacy_targets']) == 1
    target = delta['pharmacy_targets'][0]
    assert target['action_ref'] == 'A1'
    assert target['components'] == [{'name': 'SyntheticIngredient'}]
    assert target['prerequisites'] == ['Confirm the fixture laboratory result before review']
    assert delta['prior_pharmacy_targets'][0]['prerequisites'] == ['Confirm the prior exposure']
    assert delta['prior_pharmacy_targets'][0]['components'] == [{'name': 'SyntheticIngredient', 'route': 'oral'}]
    check = read(result, 'roles/pharmacy_delta/output.json')['checks'][0]
    assert check['target'] == 'chair_delta/actions/A1/components/0'
    assert check['p_refs'] == ['P0002']
    assert check['status'] == 'unreviewed'


def test_legacy_condition_keeps_original_prompt_and_schema(tmp_path):
    provider = ScriptedProvider()
    result = run_mdt(PATIENT, config(chair_interface='legacy'), output_root=tmp_path, provider=provider)
    stage, instruction, context, schema = next(row for row in provider.requests if row[0] == 'orchestrator')
    assert 'current_status' in schema.model_fields
    assert 'independent_judgments' not in context
    assert 'current_status' in instruction
    assert read(result, 'roles/orchestrator/output.json')['current_status']
