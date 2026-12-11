from types import SimpleNamespace

import httpx
import pytest
from pydantic import ValidationError

from mdt_v10 import http
from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.decision import apply_revision, unresolved_findings
from mdt_v10_multi.models import (
    ActionProposal, AuditFinding, DraftRevision, DrugComponent, MDTAction, MDTDraft, MedicationUse, PharmacyCheck,
    Preparation, ReReviewOutput, SpecialistDisposition,
)
from mdt_v10_multi.pharmacy import _names_in, action_statuses, action_targets, audited_actions, collect_targets, complete_checks
from mdt_v10_multi.pipeline import run_mdt
from mdt_v10_multi.safety import validate_draft_structure

from test_evidence import action, candidate, manifest
from test_execution import PATIENT, ScriptedProvider, config, read
from test_safety import MAJOR, RevisingProvider


def test_targeted_withdrawal_and_dependencies():
    proposal = MDTAction.model_validate(action(candidate(), action_id='A1'))
    initial = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}],
                       actions=[proposal, proposal.model_copy(update={'action_id': 'A2'})],
                       sequence=[{'action_ids': ['A2'], 'statement': 'Later', 'p_refs': ['P0001']}])
    edits = {'actions': [{'index': 1, 'replacement': None, 'reason': 'Inapplicable fixture route'}]}
    with pytest.raises(OutputValidationError, match='existing action'):
        validate_draft_structure(apply_revision(initial, DraftRevision.model_validate(edits)))
    edits['sequence'] = [{'index': 0, 'replacement': None, 'reason': 'Withdrawn dependency'}]
    revised = apply_revision(initial, DraftRevision.model_validate(edits))
    validate_draft_structure(revised)
    assert revised.actions == [proposal] and initial.sequence[0].action_ids == ['A2']
    with pytest.raises(ValidationError):
        DraftRevision(actions=[{'index': 0, 'reason': 'missing replacement'}])


def test_revision_feedback_identifies_original_bounds_dangling_link_and_pharmacy_scope():
    initial = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}],
                       actions=[MDTAction.model_validate(action(candidate(), action_id='A1'))])
    fact = {'statement': 'Follow up on the synthetic action', 'p_refs': ['P0001']}
    initial.current_status *= 13
    row = {'index': 13, 'reason': 'Add observation', 'replacement': fact}
    with pytest.raises(OutputValidationError, match=r'index 13.*original count 13.*index null'):
        apply_revision(initial, DraftRevision(current_status=[row]))
    revised = apply_revision(initial, DraftRevision(current_status=[{**row, 'index': None}]))
    assert len(revised.current_status) == 14
    edits = DraftRevision(sequence=[{'index': None, 'reason': 'Link follow-up',
                                     'replacement': {**fact, 'action_ids': ['A2']}}])
    revised = apply_revision(initial, edits)
    with pytest.raises(OutputValidationError, match=r'sequence/0.*A2.*A1'):
        validate_draft_structure(revised)
    test = MDTAction(action_id='A2', action='Review images', rationale='Synthetic clinical rationale', kind='testing', intent='consider',
                     p_refs=['P0001'], pharmacy_conditions=['Check counts before administration'])
    revised.actions.append(test)
    validate_draft_structure(revised)
    assert action_statuses([test], [], [])[0].pharmacy_review_status == 'unreviewed'
    revised.actions[0].pharmacy_conditions = test.pharmacy_conditions
    test.pharmacy_conditions = []
    validate_draft_structure(revised)
    assert action_statuses([test], [], [])[0].pharmacy_review_status == 'not_applicable'


@pytest.mark.parametrize('overrides,expected', [
    ({}, ['Check the synthetic baseline.']),
    ({'pharmacy_conditions': ['Check the synthetic follow-up.']}, ['Check the synthetic follow-up.']),
    ({'pharmacy_conditions': []}, []),
])
def test_replacement_preserves_omitted_pharmacy_conditions(overrides, expected):
    action_payload = action(candidate(), action_id='A1')
    original = MDTAction.model_validate({**action_payload, 'pharmacy_conditions': ['Check the synthetic baseline.']})
    draft = MDTDraft(current_status=[{'statement': 'Synthetic status', 'p_refs': ['P0001']}], actions=[original])
    revision = DraftRevision.model_validate({'actions': [{'index': 0, 'reason': 'Updated fixture scope.',
        'replacement': {**action_payload, 'pharmacy_change': 'Recheck the fixture scope.', **overrides}}]})

    updated, = apply_revision(draft, revision).actions

    assert updated.pharmacy_conditions == expected
    assert updated.pharmacy_change == 'Recheck the fixture scope.'
    assert draft.actions[0].pharmacy_conditions == ['Check the synthetic baseline.']


@pytest.mark.parametrize('substantive,confirmed,recurs,closed', [
    (True, True, False, True),
    (False, True, False, False),
    (True, False, False, False),
    (True, True, True, False),
])
def test_minor_pharmacy_closure_uses_the_existing_re_review(substantive, confirmed, recurs, closed):
    option = MDTAction.model_validate(action(candidate(), action_id='A1'))
    draft = MDTDraft(current_status=[{'statement': 'Synthetic status', 'p_refs': ['P0001']}], actions=[option])
    finding = AuditFinding.model_validate({**MAJOR, 'target': 'actions/0', 'category': 'pharmacy', 'severity': 'minor'})
    finding_edits = DraftRevision(actions=[{'index': 0, 'reason': 'Check the fixture condition.',
        'finding_indices': [0], 'replacement': option.model_copy(update={
            'rationale': 'Updated the synthetic condition.' if substantive else option.rationale})}])
    review = ReReviewOutput(findings=[finding] if recurs else [], resolved_prior_findings=[0] if confirmed else [])
    verified = set()

    remaining = unresolved_findings(draft, apply_revision(draft, finding_edits), [finding], review, finding_edits,
                                    verified=verified)

    assert verified == ({0} if closed else set())
    assert remaining == ([] if closed else [finding])


@pytest.mark.parametrize('flag_source', [False, True])
def test_audit_preserves_raw_opinion_and_withholds_unbound_action(tmp_path, flag_source):
    draft = ScriptedProvider().reply('orchestrator', {})
    draft['no_action_reason'] = None
    draft['actions'] = [
        {'action_key': 'support', 'action': 'Assess the support option', 'rationale': 'Synthetic clinical rationale', 'kind': 'supportive',
         'intent': 'conditional', 'p_refs': ['P0001'], 'pharmacy_conditions': ['Unknown medication component']},
        {'action_key': 'collect', 'action': 'Collect the prior record', 'rationale': 'Synthetic clinical rationale', 'kind': 'testing',
         'intent': 'consider', 'p_refs': ['P0001']},
    ]
    source = {**MAJOR, 'target': 'S010', 'scope': 'source_opinion'}
    submitted = {'findings': [source] if flag_source else [], 'confirmed_pharmacy_actions': ['A1']}
    provider = ScriptedProvider({'orchestrator': [draft], 'evidence_auditor': [submitted, {'edit_1': []}]})
    result = run_mdt(PATIENT, config(allow_revision=False), output_root=tmp_path, provider=provider)
    requests = [ctx for stage, _, ctx, _ in provider.requests if stage == 'evidence_auditor']
    assert len(requests) == 2
    assert requests[0]['source_opinion_targets'] == [] and requests[0]['eligible_pharmacy_action_ids'] == []
    recovery = read(result, 'roles/evidence_auditor/recovery.json')
    assert recovery['original_candidate'] == submitted
    assert [row['status'] for row in recovery['validation_attempts']] == ['rejected', 'accepted']
    assert recovery['validation_attempts'][-1]['applied_fields'] == [['confirmed_pharmacy_actions']]
    raw = read(result, 'roles/evidence_auditor/output.json')
    assert raw['confirmed_pharmacy_actions'] == []
    effective = read(result, 'drafts/initial_review.json')
    assert effective['confirmed_pharmacy_actions'] == []
    research = read(result, 'drafts/research_review.json')
    assert [a['pharmacy_review_status'] for a in research['decision']['actions']] == ['unreviewed','not_applicable']
    assert result.report.status == 'complete'
    if flag_source:
        assert raw['findings'][0]['scope'] == 'source_opinion'
        assert effective['findings'][0]['scope'] == 'decision' and result.report.decision is not None
    else:
        assert [a.action_id for a in result.report.decision.actions] == ['A1', 'A2']
        assert result.report.decision.actions[0].pharmacy_review_status == 'unreviewed'
    assert not any('缺少可继承的核对记录' in note for note in effective['verification_notes'])
    assert recovery['validation_attempts'][0]['detected_problems'][0]['allowed_fields'] == [['confirmed_pharmacy_actions']]


@pytest.mark.parametrize('location', ['actions/0', 'actions', 'report'])
def test_closure_requires_applied_linked_change_but_may_add_an_action_anywhere(location):
    option = MDTAction.model_validate(action(candidate(), action_id='A1'))
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}],
                   actions=[option])
    prior = [AuditFinding.model_validate({**MAJOR, 'target': location, 'category': 'omission'})]
    audit = ReReviewOutput(findings=[], resolved_prior_findings=[0])
    edit = DraftRevision(actions=[{'index': 0, 'reason': 'Reordered', 'finding_indices': [0],
                                   'replacement': option.model_copy(update={'priority': 'preferred'})}])
    assert unresolved_findings(old, apply_revision(old, edit), prior, audit, edit)

    added = option.model_copy(update={'action_id': 'A2', 'action': 'Retrieve a separate record'})
    append = DraftRevision(actions=[{'index': None, 'replacement': added, 'reason': 'New option',
                                     'finding_indices': [0]}])
    revised = apply_revision(old, append)
    assert not unresolved_findings(old, revised, prior, audit, append)
    assert unresolved_findings(old, old, prior, audit, append)
    assert unresolved_findings(old, revised, prior, audit, DraftRevision())

    redundant = append.model_copy(deep=True)
    redundant.actions[0].replacement = option.model_copy(update={'action_id': 'A2', 'p_refs': ['P0002']})
    assert unresolved_findings(old, apply_revision(old, redundant), prior, audit, redundant)
    append.actions[0].finding_indices = []
    assert unresolved_findings(old, revised, prior, audit, append)



def test_same_finding_reported_again_on_linked_new_action_remains_open():
    option = MDTAction.model_validate(action(candidate(), action_id='A1'))
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}],
                   actions=[option])
    new = option.model_copy(update={'action_id': 'A2', 'action': 'Retrieve another specified record'})
    edits = DraftRevision(actions=[{'index': None, 'replacement': new, 'reason': 'Add the missing records request',
                                    'finding_indices': [0]}])
    initial = AuditFinding.model_validate({**MAJOR, 'target': 'actions/0', 'category': 'omission'})
    repeated = initial.model_copy(update={'target': 'actions/1', 'severity': 'minor'})
    audit = ReReviewOutput(findings=[repeated], resolved_prior_findings=[0])
    verified = set()
    assert unresolved_findings(old, apply_revision(old, edits), [initial], audit, edits, verified=verified) == [initial]
    assert not verified


def test_repeated_finding_on_replacement_of_withdrawn_action_remains_editable():
    option = MDTAction.model_validate(action(candidate(), action_id='A1'))
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}],
                   actions=[option])
    new = option.model_copy(update={'action_id': 'A2', 'action': 'Retrieve another specified record'})
    edits = DraftRevision(actions=[{'index': 0, 'replacement': None, 'reason': 'Withdraw the original',
                                    'finding_indices': [0]},
                                   {'index': None, 'replacement': new, 'reason': 'Try a new option',
                                    'finding_indices': [0]}])
    initial = AuditFinding.model_validate({**MAJOR, 'target': 'actions/0', 'category': 'omission'})
    revised = apply_revision(old, edits)
    audit = ReReviewOutput(findings=[initial.model_copy(update={'severity': 'minor'})])
    assert unresolved_findings(old, revised, [initial], audit, edits) == [initial]


def test_replayed_effective_changes_ignore_pharmacy_field_restoration():
    option = MDTAction.model_validate({**action(candidate(), action_id='A1'),
                                      'pharmacy_conditions': ['Confirm a matching protocol.']})
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}],
                   actions=[option])
    replacement = MDTAction.model_validate(option.model_dump(exclude={'pharmacy_conditions'}))
    edits = DraftRevision(
        actions=[{'index': 0, 'replacement': replacement, 'reason': 'Repeat action content', 'finding_indices': [0]}],
        uncertainties=[{'index': None, 'replacement': 'Confirm independently recorded data.', 'reason': 'Other edit'}],
    )
    finding = AuditFinding.model_validate({**MAJOR, 'target': 'actions/0'})
    audit = ReReviewOutput(findings=[], resolved_prior_findings=[0])
    assert unresolved_findings(old, apply_revision(old, edits), [finding], audit, edits)


def test_changed_source_disposition_needs_reverification():
    disposition = SpecialistDisposition(target='specialists/radiation/assessment/0', disposition='correct',
                                        statement='Fixture population restriction', e_refs=['E0001'])
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}], specialist_dispositions=[disposition])
    finding = AuditFinding.model_validate({**MAJOR, 'target': disposition.target, 'scope': 'source_opinion'})
    audit = ReReviewOutput(findings=[])
    assert not unresolved_findings(old, old, [finding], audit)
    for rows in ([], [disposition.model_copy(update={'disposition': 'conditional'})],
                 [disposition.model_copy(update={'statement': 'Changed substantive interpretation'})]):
        updated = old.model_copy(update={'specialist_dispositions': rows})
        assert unresolved_findings(old, updated, [finding], audit)[0].scope == 'decision'


def test_aggregate_closure_needs_link_to_edited_item_or_no_action_reason():
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}],
                   no_action_reason='Pending fixture context')
    audit = ReReviewOutput(findings=[], resolved_prior_findings=[0])
    prior = [AuditFinding.model_validate({**MAJOR, 'target': 'report'})]
    edit = DraftRevision(no_action_reason='Rephrased fixture context')
    assert unresolved_findings(old, apply_revision(old, edit), prior, audit, edit)
    edit.no_action_reason_finding_indices = [0]
    assert not unresolved_findings(old, apply_revision(old, edit), prior, audit, edit)
    a1 = MDTAction.model_validate(action(candidate(), action_id='A1'))
    a2 = a1.model_copy(update={'action_id': 'A2', 'rationale': 'Separate option'})
    old = old.model_copy(update={'actions': [a1, a2], 'no_action_reason': None})
    edit = DraftRevision(actions=[{'index': 1, 'reason': 'Changed second option',
                                   'replacement': a2.model_copy(update={'rationale': 'New rationale'})}])
    prior[0].target = 'actions'
    assert unresolved_findings(old, apply_revision(old, edit), prior, audit, edit)


def test_existing_disputed_specialist_correction_needs_a_real_change():
    item = SpecialistDisposition(target='specialists/radiation/assessment/0', disposition='correct',
                                 statement='Original correction', e_refs=['E0001'])
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}], specialist_dispositions=[item])
    edit = DraftRevision(specialist_dispositions=[{'index': 0, 'replacement': item,
                                                   'reason': 'No change', 'finding_indices': [0]}])
    review = ReReviewOutput(findings=[], resolved_prior_findings=[0])
    for target in (item.target, 'specialists/radiation'):
        prior = [AuditFinding.model_validate({**MAJOR, 'target': target})]
        assert unresolved_findings(old, apply_revision(old, edit), prior, review, edit)
        unrelated = DraftRevision(uncertainties=[{'index': None, 'replacement': 'Check administrative context.',
                                                  'reason': 'Unrelated addition'}])
        assert unresolved_findings(old, apply_revision(old, unrelated), prior, review, unrelated)


def test_linked_nested_reference_correction_counts_but_deleting_action_reference_does_not():
    option = MDTAction.model_validate({**action(candidate(), action_id='A1'), 'e_refs': ['E0001', 'E0002'],
        'parameters': [{'name': 'Spacing', 'value': '10', 'unit': 'mm', 'e_refs': ['E0002']}]})
    old = MDTDraft(current_status=[{'statement': 'Fixture patient status', 'p_refs': ['P0001']}], actions=[option])
    edit = DraftRevision(actions=[{'index': 0, 'reason': 'Correct source', 'finding_indices': [0],
                                   'replacement': option.model_copy(deep=True)}])
    audit = ReReviewOutput(findings=[], resolved_prior_findings=[0])
    prior = [AuditFinding.model_validate({**MAJOR, 'target': 'actions/0', 'category': 'evidence'})]
    edit.actions[0].replacement.e_refs = ['E0001']
    assert unresolved_findings(old, apply_revision(old, edit), prior, audit, edit)
    edit.actions[0].replacement.e_refs = option.e_refs
    edit.actions[0].replacement.parameters[0].e_refs = ['E0001']
    assert not unresolved_findings(old, apply_revision(old, edit), prior, audit, edit)
    edit.actions[0].replacement = None
    edit.no_action_reason = 'The proposed action was withdrawn.'
    assert unresolved_findings(old, apply_revision(old, edit), prior, audit, edit)


@pytest.mark.parametrize(('target', 'linked_section'), [
    ('actions/0', 'actions'), ('actions', 'actions'), ('report', 'actions'),
    ('report', 'sequence'), ('sequence/0', 'sequence'), ('sequence', 'sequence'),
])
def test_withdrawal_and_unrelated_changes_cannot_close_an_action_finding(target, linked_section):
    option = MDTAction.model_validate(action(candidate(), action_id='A1'))
    old = MDTDraft(current_status=[{'statement': 'Fixture status', 'p_refs': ['P0001']}], actions=[option],
                   sequence=[{'action_ids': ['A1'], 'statement': 'Proceed later.', 'p_refs': ['P0001']}])
    additional = option.model_copy(update={'action_id': 'A2', 'action': 'Request separate records'})
    edits = DraftRevision(actions=[{'index': 0, 'replacement': None, 'reason': 'Withdraw'},
                                  {'index': None, 'replacement': additional, 'reason': 'Add a separate option'}],
                          sequence=[{'index': 0, 'replacement': None, 'reason': 'Remove withdrawn dependency'}])
    link = edits.sequence[0] if linked_section == 'sequence' else edits.actions[0]
    link.finding_indices = [0]
    finding = AuditFinding.model_validate({**MAJOR, 'target': target, 'category': 'clinical_safety'})
    audit = ReReviewOutput(findings=[], resolved_prior_findings=[0])
    assert unresolved_findings(old, apply_revision(old, edits), [finding], audit, edits)

    replacement = option.model_copy(update={'intent': 'defer', 'rationale': 'Confirm the documented prerequisite.'})
    edits = DraftRevision(actions=[{'index': 0, 'replacement': replacement, 'reason': 'Defer pending confirmation',
                                   'finding_indices': [0]}],
                          sequence=[{'index': 0, 'reason': 'Correct timing', 'finding_indices': [0],
                                     'replacement': {'action_ids': ['A1'], 'statement': 'Reassess after confirmation.',
                                                     'p_refs': ['P0001']}}])
    assert not unresolved_findings(old, apply_revision(old, edits), [finding], audit, edits)


@pytest.mark.parametrize('target', ['actions', 'report'])
def test_closure_compares_effective_action_with_pharmacy_match(target):
    a1 = MDTAction.model_validate({**action(candidate(), action_id='A1'),
                                   'pharmacy_match': {'check_targets': ['target'], 'status': 'reviewed'}})
    a2 = a1.model_copy(update={'action_id': 'A2'})
    old = MDTDraft(current_status=[{'statement': 'Current synthetic patient status', 'p_refs': ['P0001']}], actions=[a1, a2])
    edit = DraftRevision(actions=[
        {'index': 0, 'replacement': a1.model_copy(update={'priority': 'preferred', 'pharmacy_match': None}),
         'reason': 'Reprioritize', 'finding_indices': [0]},
        {'index': 1, 'replacement': a2.model_copy(update={'rationale': 'Unrelated edit'}), 'reason': 'Unrelated'}])
    effective = apply_revision(old, edit)
    effective.actions[0].pharmacy_match = a1.pharmacy_match
    prior = [AuditFinding.model_validate({**MAJOR, 'category': 'pharmacy', 'target': target})]
    review = ReReviewOutput(findings=[], resolved_prior_findings=[0])
    assert unresolved_findings(old, effective, prior, review, edit)


def test_research_records_both_audits_and_only_selected_decision_is_published(tmp_path):
    first = ScriptedProvider().reply('orchestrator', {})
    path = 'S004'
    first['specialist_dispositions'] = [{'target': path, 'disposition': 'correct', 'statement': 'Sourced correction',
                                       'p_refs': ['P0001']}]
    source = {**MAJOR, 'target': path, 'scope': 'source_opinion', 'description': 'Original error'}
    provider = RevisingProvider({'orchestrator': [first], 'evidence_auditor': [{'findings': [MAJOR, source]}]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    research = read(result, 'drafts/research_review.json')
    assert research['selected_review_stage'] == 're_review'
    assert [x['execution']['stage'] for x in research['review_history']] == ['evidence_auditor', 're_review']
    private = (result.run_dir / 'drafts/research_review.md').read_text()
    assert all(word in private for word in ['初审', '重审', 'Original error', '所指原始条目', 'Fixture correction'])
    assert 'primary\\_oncology fixture opinion' in (result.run_dir / 'report.md').read_text()
    assert '独审提示事实待核' in (result.run_dir / 'report.md').read_text()
    assert read(result, 'roles/primary_oncology/output.json')['assessment'][0]['statement'] == 'primary_oncology fixture opinion'


def test_noop_revision_still_has_its_own_review(tmp_path):
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=RevisingProvider({'revise': [{}]}))
    assert read(result, 'drafts/revision.json') == read(result, 'drafts/initial.json')
    assert read(result, 'drafts/revision_review.json')['unresolved_prior_findings']
    assert result.report.status == 'complete'


@pytest.mark.parametrize('name', ['   ', '—/()', '\u200b'])
def test_component_identity_and_positive_source_require_a_name(name):
    with pytest.raises(ValidationError, match=r'\\S|identifying letter or number'):
        DrugComponent(name=name)
    assert not _names_in('Synthetic source text —/() with whitespace.', [name.strip()])
    assert _names_in('Synthetic record for 5-FU.', ['5-fu'])
    assert DrugComponent(name='氟尿嘧啶').name == '氟尿嘧啶'


@pytest.mark.parametrize('prior_scope', [{'pharmacy_conditions': ['Identify the safety prerequisite']},
                                         {'components': [candidate()]}])
def test_same_action_cannot_discard_its_last_safety_binding(prior_scope):
    routine = MDTAction(action_id='A1', action='Synthetic follow-up', rationale='Synthetic clinical rationale',
                        kind='followup', intent='consider', p_refs=['P0001'])
    old = MDTDraft(current_status=[{'statement': 'Synthetic status', 'p_refs': ['P0001']}],
                   actions=[MDTAction.model_validate({**routine.model_dump(), **prior_scope})])
    changes = DraftRevision(actions=[{'index': 0, 'replacement': routine, 'reason': 'Reword the follow-up'}])
    revised = apply_revision(old, changes)
    prior_targets = action_targets(old.actions, 'chair_delta')
    checks = [PharmacyCheck(target=t.id, status='reviewed', assessment='Fixture', p_refs=['P0001']) for t in prior_targets]
    effective, = action_statuses(revised.actions, prior_targets, checks)
    assert effective.pharmacy_review_status == 'unreviewed' and effective.pharmacy_match is None
    assert effective.pharmacy_conditions == old.actions[0].pharmacy_conditions
    changes = DraftRevision(actions=[{'index': 0, 'replacement': None, 'reason': 'Original option withdrawn'},
                                     {'index': None, 'replacement': routine.model_copy(update={'action_id': 'A2'}),
                                      'reason': 'Renumber the same follow-up'}])
    duplicate, = action_statuses(apply_revision(old, changes).actions, prior_targets, checks)
    assert duplicate.pharmacy_review_status == 'unreviewed'
    changes.actions[1].replacement.action = 'Request the existing imaging record'
    new_action, = action_statuses(apply_revision(old, changes).actions, prior_targets, checks)
    assert new_action.action_id == 'A2' and new_action.pharmacy_review_status == 'not_applicable'


@pytest.mark.parametrize('placeholder', ['unknown', '不详'])
def test_matching_missing_identity_cannot_supply_a_pharmacy_review(placeholder):
    option = MDTAction.model_validate(action(candidate(placeholder), action_id='A1'))
    targets = action_targets([option], 'chair_delta')
    check = PharmacyCheck(target=targets[0].id, status='reviewed', assessment='Synthetic', p_refs=['P0001'], e_refs=['E0001'])
    evidence = {'E0001': SimpleNamespace(source_type='guideline', excerpt='Medication status unknown 不详')}
    assert complete_checks([check], targets, evidence)[0].status == 'unreviewed'
    assert action_statuses([option], targets, [check])[0].pharmacy_match is None


def test_pending_delta_trace_requires_a_unique_exact_current_scope():
    option = MDTAction.model_validate({**action(candidate(), action_id='A1'),
                                       'alternatives': ['Consider a corticosteroid alternative.']})
    target, = action_targets([option], 'chair_delta')
    check = PharmacyCheck(target=target.id, status='unreviewed', assessment='Synthetic', p_refs=['P0001'])
    pending, = action_statuses([option], [target], [check])
    assert pending.pharmacy_match.check_targets == [target.id]
    assert audited_actions([pending], ['A1'])[0].pharmacy_review_status == 'unreviewed'

    changed = option.model_copy(update={'prerequisites': ['A new safety prerequisite.']})
    assert action_statuses([changed], [target], [check])[0].pharmacy_match is None
    assert action_statuses([option], [target], [check], fresh_ids=['A1'])[0].pharmacy_match is None
    assert action_statuses([option], [target, target], [check])[0].pharmacy_match is None
    assert action_statuses([option], [target], [check, check])[0].pharmacy_match is None
    another = option.model_copy(update={'action_id': 'A2'})
    assert action_statuses([another], [target], [check])[0].pharmacy_match is None


@pytest.mark.parametrize('second_status', ['reviewed', 'unreviewed'])
def test_delta_checks_stay_with_action_and_prerequisites(second_status):
    from mdt_v10_multi.pharmacy import selected_delta_checks

    first = MDTAction.model_validate({**action(candidate(), action_id='A2'), 'prerequisites': ['Check the archive.']})
    second = first.model_copy(update={'action_id': 'A3', 'p_refs': ['P0002'],
                                     'prerequisites': ['The archived finding has been checked.']})
    targets = action_targets([first, second], 'chair_delta')
    checks = [PharmacyCheck(target=target.id, status=status, assessment='Synthetic', p_refs=target.p_refs)
              for target, status in zip(targets, ('unsafe', second_status))]
    effective = action_statuses([first, second], targets, checks)
    assert [a.pharmacy_match.check_targets for a in effective] == [[t.id] for t in targets]
    assert [a.pharmacy_match.status for a in effective] == ['unsafe', second_status]
    assert [a.pharmacy_review_status for a in audited_actions(effective, ['A3'])] == ['unsafe', second_status]
    assert selected_delta_checks(effective, targets, checks, []) == checks
    changed = second.model_copy(update={'prerequisites': ['Continue without checking the archive.']})
    assert action_statuses([changed], targets, checks)[0].pharmacy_match is None


@pytest.mark.parametrize('quoted', [False, True])
def test_corrected_source_assertion_in_effective_decision(tmp_path, quoted):
    source_text = 'The synthetic lesion was on the left.'
    target = 'specialists/radiation/assessment/0'
    specialist = ScriptedProvider().reply('radiation', {})
    specialist['assessment'][0]['statement'] = source_text
    first = ScriptedProvider().reply('orchestrator', {})
    first['specialist_dispositions'] = [{'target': 'S010', 'disposition': 'correct',
                                        'statement': 'The synthetic finding is right-sided.', 'p_refs': ['P0001']}]
    first['current_status'][0]['statement'] = (f'The source wording “{source_text}” is incorrect. See P0001.'
                                               if quoted else source_text)
    finding = {**MAJOR, 'target': 'S010', 'scope': 'source_opinion'}
    provider = RevisingProvider({'radiation': [specialist], 'orchestrator': [first],
                                 'evidence_auditor': [{'findings': [finding]}], 'revise': [{}]})
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    review = read(result, 'drafts/initial_review.json')
    assert read(result, 'roles/evidence_auditor/output.json')['findings'][0]['scope'] == 'source_opinion'
    if quoted:
        assert review['findings'][0]['scope'] == 'source_opinion'
        assert result.report.status == 'complete'
    else:
        assert review['findings'][0]['scope'] == 'decision'
        assert read(result, 'drafts/revision_review.json')['unresolved_prior_findings'][0]['target'] == target
        assert result.report.status == 'complete' and result.report.decision is not None


def test_prior_source_finding_reappears_in_new_gap_after_revision(tmp_path):
    provider = RevisingProvider()
    first = provider.reply('orchestrator', {})
    target = 'specialists/radiation/assessment/0'
    first['specialist_dispositions'] = [{'target': 'S010', 'disposition': 'decline',
                                        'statement': 'Documented fixture correction.', 'p_refs': ['P0001']}]
    gap = dict(missing_information='Fixture measurement', how_to_obtain='Read existing report',
               responsible_specialty='Radiation', decision_branch='Discuss the result',
               why_it_matters='radiation fixture opinion')
    def changes(context):
        edits = provider.reply('revise', context)
        edits['decision_gaps'] = [{'target_id': None, 'replacement': gap, 'reason': 'Explain why comparison matters'}]
        return edits
    source = {**MAJOR, 'target': 'S010', 'scope': 'source_opinion'}
    provider.overrides = {'orchestrator': [first], 'evidence_auditor': [{'findings': [MAJOR, source]}],
                          'revise': [changes], 're_review': [{'findings': [], 'resolved_finding_ids': ['F001', 'F002']}]}
    result = run_mdt(PATIENT, config(), output_root=tmp_path, provider=provider)
    assert read(result, 'drafts/initial_review.json')['findings'][1]['scope'] == 'source_opinion'
    retained, = read(result, 'drafts/revision_review.json')['unresolved_prior_findings']
    assert retained['target'] == target and retained['scope'] == 'decision'
    assert result.report.decision.decision_gaps
    assert '独审问题待处理' in (result.run_dir / 'report.md').read_text()


def test_reconciliation_conflict_and_routine_procedure_scope():
    medication = MedicationUse(component=candidate(), status='current', actual_use='Fixture use',
                               p_refs=['P0001'])
    stopped = medication.model_copy(update={'status': 'stopped', 'p_refs': ['P0002']})
    imaging = ActionProposal(action='Review earlier imaging', rationale='Synthetic clinical rationale', kind='testing', intent='consider',
                             procedure='Read MRI', p_refs=['P0001'])
    upstream = SimpleNamespace(record=SimpleNamespace(role='primary_oncology'), opinion=SimpleNamespace(
        specialty_details=SimpleNamespace(actual_medications=[stopped]), proposed_actions=[imaging]))
    targets = collect_targets(Preparation(actual_medications=[medication]), [upstream])
    assert len(targets) == 1 and len(targets[0].medication_reports) == 2
    check = PharmacyCheck(target=targets[0].id, status='reviewed', assessment='Fixture', p_refs=['P0001', 'P0002'])
    assert complete_checks([check], targets, {})[0].status == 'conditional'
    past = medication.model_copy(update={'status': 'historical', 'historical_relevance': 'Prior intolerance'})
    episodes = collect_targets(Preparation(actual_medications=[medication, past]), [upstream])
    assert [[r.medication.status for r in t.medication_reports] for t in episodes] == [['current', 'stopped'], ['historical']]
    assert action_statuses([imaging], [], [])[0].pharmacy_review_status == 'not_applicable'
    surgery = ActionProposal.model_validate(action(procedure='需麻醉的操作'))
    reread = ActionProposal.model_validate_json(surgery.model_dump_json())
    targets = action_targets([reread], 'neurosurgery')
    assert targets == action_targets([surgery], 'neurosurgery') and len(targets) == 1
    check = check.model_copy(update={'target': targets[0].id, 'e_refs': ['E0001'], 'support_excerpt': 'anesthesia safety'})
    assert complete_checks([check], targets, {'E0001': SimpleNamespace(source_type='guideline', excerpt='Synthetic anesthesia safety')})[0].status == 'reviewed'


@pytest.mark.parametrize('risk,matched', [(None, True), ('Fixture risk', False), ('New material risk', False)])
def test_same_delta_requires_auditor_and_new_risk_cannot_reuse_it(tmp_path, risk, matched):
    option = {**action(candidate()), 'pharmacy_change': 'Fixture risk'}
    draft = ScriptedProvider().reply('orchestrator', {})
    draft.update(actions=[option], no_action_reason=None)
    replacement = {**option, 'pharmacy_change': risk, 'rationale': 'Synthetic rephrased clinical rationale', 'p_refs': ['P0001','P0002'],
                   'pharmacy_match': {'check_targets': ['forged'], 'status': 'reviewed'}}
    prepare = {'evidence_tasks': [{'role': 'shared', 'query': 'shared', 'corpus_ids': ['shared'], 'provider': 'guideline'}]}
    def delta(context):
        target, = context['pharmacy_targets']
        return {'checks': [{'target': target['id'], 'status': 'conditional',
                            'assessment': 'Fixture safety condition', 'p_refs': ['P0001'], 'e_refs': ['E0001']}]}

    provider = RevisingProvider({'prepare': [prepare], 'orchestrator': [draft], 'pharmacy_delta': [delta],
        'evidence_auditor': [{'findings': [MAJOR], 'confirmed_pharmacy_actions': ['A1']}], 'revise': [lambda ctx: {'actions': [
        {'target_id': ctx['draft_to_revise']['actions'][0]['target_id'], 'replacement': replacement, 'reason': 'Fixture edit'}]}]})
    result = run_mdt(PATIENT, config(guideline_manifest=str(manifest(tmp_path / 'guides', 'pemetrexed'))),
                     output_root=tmp_path, provider=provider)
    revised = read(result, 'drafts/revision.json')['actions'][0]
    assert revised['pharmacy_change'] == (risk or 'Fixture risk')
    assert bool(revised['pharmacy_match']) is matched
    assert revised['pharmacy_review_status'] == 'unreviewed'
    assert sum(row.stage == 'pharmacy_delta' for row in result.stages) == 1


def test_inherited_pharmacy_coverage_needs_independent_confirmation():
    base = MDTAction.model_validate(action(candidate(), candidate('carboplatin'), action_id='A3'))
    group = action_targets([base], 'primary_oncology')
    checks = [PharmacyCheck(target=t.id, status='conditional', assessment='Fixture', p_refs=['P0001']) for t in group]
    changed = base.model_copy(update={'prerequisites': ['Non-drug condition'], 'p_refs': ['P0002','P0001']})
    pending = action_statuses([changed], group, checks)
    assert pending[0].pharmacy_review_status == 'unreviewed'
    assert audited_actions(pending, [])[0].pharmacy_review_status == 'unreviewed'
    assert audited_actions(pending, ['A3'])[0].pharmacy_review_status == 'unreviewed'
    unchanged = action_statuses([base.model_copy(update={'p_refs': ['P0002', 'P0001']})], group, checks)
    assert audited_actions(unchanged, ['A3'])[0].pharmacy_review_status == 'conditional'
    for changed in (base.model_copy(update={'components': base.components[:1]}),
                    base.model_copy(update={'components': [base.components[0].model_copy(update={'route': 'oral'}), base.components[1]]})):
        assert action_statuses([changed], group, checks)[0].pharmacy_match is None


def test_empty_pubmed_runs_one_purposeful_rewrite_and_auth_is_recorded_once(tmp_path, monkeypatch):
    seen = []
    def request(method, url, **kwargs):
        seen.append(url)
        if 'oncokb' in url:
            raise http.HTTPRequestError('HTTP 401', status_code=401)
        return httpx.Response(200, json={'esearchresult': {'idlist': []}})
    monkeypatch.setattr(http, 'request', request)
    monkeypatch.setenv('ONCOKB_API_KEY', 'synthetic')
    planned = [{'role':'primary_oncology', 'query':'Fixture', 'provider':'pubmed', 'external_terms':['ROS1','brain metastases'],
                'fallback_terms':['TRIDENT-1'], 'fallback_purpose':'Find the treated ROS1 cohort'}]
    planned.extend({'role':'molecular_pathology', 'query':'Fixture', 'provider':'oncokb', 'p_refs':['P0001'],
                    'molecular': {'gene':'EGFR','tumor_type':'Non-Small Cell Lung Cancer','alteration': variant}}
                   for variant in ('L858R', 'T790M'))
    planned.append({**planned[1], 'role': 'oncology_pharmacy'})
    result = run_mdt(b'NSCLC EGFR L858R and EGFR T790M positive.', config(external_tools=['pubmed','oncokb'],budget_mode='observe'),
                     output_root=tmp_path, provider=ScriptedProvider({'prepare':[{'evidence_tasks':planned}]}))
    rows = read(result, 'sources/retrieval.json')
    assert [row['search_terms'] for row in rows if row['provider']=='pubmed'] == [['ROS1','brain metastases'], ['TRIDENT-1']]
    assert [row['outcome'] for row in rows if row['provider']=='oncokb'] == ['auth_failed','not_attempted','not_attempted']
    assert sum('oncokb' in url for url in seen) == 1
