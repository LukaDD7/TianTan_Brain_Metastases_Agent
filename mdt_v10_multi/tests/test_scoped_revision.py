import json
from copy import deepcopy

import httpx
import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.decision import apply_revision
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import AuditFinding, AuditorOutput, DraftRevision, MDTDraft
from mdt_v10_multi.pharmacy import delta_targets
from mdt_v10_multi.pipeline import PROMPTS, Run, digest, submission_prompt
from mdt_v10_multi.recovery import CandidateRecovery
from mdt_v10_multi.safety import validate_draft_structure
from mdt_v10_multi.scoped_revision import ScopedActionRevision
from mdt_v10_multi.validation import LocalError
from scripts import v10_1_revision_closure as closure
from workflow_gateway import envelope


HISTORY = closure.archive.ROOT / 'workspace/traces/v10_1_mdt_workflow_closure_tXr2lS'


def test_local_revision_repair_keeps_procedure_risk_and_inherited_inline_sources():
    initial = MDTDraft.model_validate({
        'current_status': [{'statement': 'Preserve the synthetic status.', 'p_refs': ['P0001']}],
        'actions': [{'action_id': 'A1', 'kind': 'testing', 'intent': 'conditional',
                     'action': 'Review the synthetic sampling procedure using E0001.',
                     'rationale': 'The simulated finding requires confirmation.',
                     'procedure': 'Synthetic tissue sampling', 'pharmacy_procedure': 'invasive',
                     'prerequisites': ['Verify the original record before the procedure.'], 'p_refs': ['P0001']}],
        'sequence': [{'statement': 'Review the synthetic record before scheduling.',
                      'p_refs': ['P0001'], 'action_ids': ['A1']}],
        'uncertainties': ['Keep the unedited uncertainty.'],
    })
    finding = AuditFinding(target='actions/0', category='pharmacy', severity='major',
                           description='The synthetic prerequisites need clarification.',
                           required_change='Clarify the reason and dependent timing.',
                           repairable_with_current_sources=True)

    def recovery():
        refs = LocalReferences(draft=initial, revision=True)
        draft, findings = refs.draft_view(initial), refs.findings_view([finding])
        payload = {'patient_spans': [{'id': 'P0001', 'text': 'Synthetic patient record.'}],
                   'evidence': [{'id': 'E0001'}, {'id': 'E0002'}],
                   'upstream_opinions': [], 'pharmacy_targets': [], 'pharmacy_checks': [],
                   'clinical_as_of': None, 'knowledge_cutoff': None,
                   'draft_to_revise': draft, 'findings': findings}

        def validate(edits):
            revised = apply_revision(initial, edits)
            validate_draft_structure(revised)
            return revised

        return CandidateRecovery('revise', DraftRevision, refs, payload, local_revision=True, validate=validate)

    rec = recovery()
    ids = rec.refs.by_path
    view = rec.revision_scope.request_view(rec.contract.schema)
    assert view['evidence'] == [{'id': 'E0001'}, {'id': 'E0002'}]
    assert {name for name, field in view['action_parameter_fields'].items() if field['required']} == {
        'name', 'value', 'e_refs',
    }
    assert view['action_parameter_fields'].keys() == {'name', 'value', 'unit', 'e_refs', 'conditions'}
    action = next(item for item in view['items'] if item['target_id'] == ids['actions/0'])
    assert action['procedure'] == {'name': 'Synthetic tissue sampling', 'pharmacy_risk': 'invasive'}
    answer = {'edits': [
        {'target': ids['actions/0'], 'finding_ids': ['F001'], 'reason': 'Address the synthetic prerequisite.',
         'changes': {'rationale': '待定'}},
        {'target': ids['sequence/0'], 'finding_ids': ['F001'], 'reason': 'Coordinate timing with the procedure.',
         'changes': {'statement': '待定'}},
    ]}
    unknown = deepcopy(answer)
    unknown['edits'][0]['changes']['e_refs'] = ['E9999']
    with pytest.raises(OutputValidationError, match='outside the visible source view'):
        rec.submit(unknown)

    illegal_key = 'Synthetic sentence accidentally supplied as a field name.'
    invalid = {'edits': [answer['edits'][0], {
        'target': 'new_actions', 'finding_ids': ['F001'], 'reason': 'Address the synthetic prerequisite.',
        'changes': {'pharmacy_review_status': 'reviewed', illegal_key: 'Value'},
    }]}
    with pytest.raises(OutputValidationError, match='new_actions: remove <non-field key>') as rejected:
        rec.submit(invalid)
    assert '<non-field key>' in str(rejected.value)
    assert illegal_key not in str(rejected.value)
    assert rec.accepted_input is None

    prose_parameter = deepcopy(answer)
    prose_parameter['edits'][0]['changes']['parameters'] = [{
        'schedule': 'Following clinical reassessment.', 'scope': 'The synthetic follow-up.',
    }]
    with pytest.raises(OutputValidationError, match='unexpected object or fields'):
        rec.submit(prose_parameter)
    assert rec.accepted_input is None

    with pytest.raises(OutputValidationError, match='placeholder'):
        rec.submit(answer)
    corrections = {('actions', 0, 'replacement', 'rationale'): 'The planned sampling requires pharmacy review.',
                   ('sequence', 0, 'replacement', 'statement'): 'Schedule after reviewing the procedural prerequisites.'}
    assert {issue.path for issue in rec.repair.issues} == corrections.keys()
    patched = rec.submit({f'edit_{index}': corrections[issue.path]
                          for index, issue in enumerate(rec.repair.issues, 1)}, repair=rec.repair)
    expected = initial.actions[0].model_copy(update={'rationale': corrections['actions', 0, 'replacement', 'rationale']})
    assert patched.actions == [expected]
    assert patched.current_status == initial.current_status and patched.uncertainties == initial.uncertainties
    assert patched.sequence[0].action_ids == ['A1']
    assert [target.procedure_safety for target in delta_targets(patched.actions, ())] == ['invasive']


@pytest.mark.parametrize('submitted_statement,correction', [
    ('Review the observation before scheduling.', {'p_refs': ['P0001']}),
    ('待定', {'e_refs': ['E0001'], 'statement': 'Review the verified observation before scheduling.'}),
])
def test_local_assessment_source_repair_accepts_one_sourced_list(submitted_statement, correction):
    initial = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']}],
        'actions': [{'action_id': 'A1', 'action': 'Review the synthetic record.', 'kind': 'testing',
                     'intent': 'consider', 'rationale': 'Verify the observation.', 'p_refs': ['P0001']}],
        'sequence': [{'statement': 'Review before scheduling.', 'p_refs': ['P0001'], 'action_ids': ['A1']},
                     {'statement': 'Document the observation.', 'p_refs': ['P0001'], 'action_ids': ['A1']}],
    })
    refs = LocalReferences(draft=initial, revision=True)
    findings = refs.findings_view([AuditFinding(
        target='actions/0', category='evidence', severity='major',
        description='Check the sequence for the synthetic action.', required_change='Clarify its timing.',
        repairable_with_current_sources=True, e_refs=['E0001'])])
    draft = refs.draft_view(initial)
    payload = {'patient_spans': [{'id': 'P0001', 'text': 'Synthetic patient record.'}],
               'evidence': [{'id': 'E0001'}, {'id': 'E0002'}], 'upstream_opinions': [],
               'pharmacy_targets': [], 'pharmacy_checks': [], 'clinical_as_of': None,
               'knowledge_cutoff': None, 'draft_to_revise': draft, 'findings': findings}
    recovery = CandidateRecovery('revise', DraftRevision, refs, payload, local_revision=True,
                                 validate=lambda edits: apply_revision(initial, edits))
    answer = {'edits': [
        {'target': refs.by_path['sequence/0'], 'finding_ids': ['F001'], 'reason': 'Clarify the timing.',
         'changes': {'statement': submitted_statement, 'p_refs': []}},
        {'target': refs.by_path['sequence/1'], 'finding_ids': ['F001'], 'reason': 'Clarify documentation.',
         'changes': {'statement': 'Document the observation after review.'}},
    ]}
    with pytest.raises(OutputValidationError, match='P or E'):
        recovery.submit(answer)
    repair = recovery.repair
    assert [issue.path for issue in repair.issues] == [('sequence', 0, 'replacement')]
    wire = Draft202012Validator(StageBoyue(MultiConfig())._parameters(repair.schema))
    if submitted_statement == '待定':
        assert 'placeholder' in repair.issues[0].reason
        assert not wire.is_valid({'edit_1': {'e_refs': ['E0001']}})
    wire.validate({'edit_1': correction})
    full_view_correction = {**correction, 'e_refs': ['E0002']}
    wire.validate({'edit_1': full_view_correction})
    for invalid in ({**correction, 'p_refs': [], 'e_refs': []},
                    {**correction, 'e_refs': ['E9999']},
                    {**correction, 'statement': None},
                    {**correction, 'p_refs': ['P0001', 'P0001']}):
        assert not wire.is_valid({'edit_1': invalid})
        with pytest.raises(ValidationError):
            repair.apply({'edit_1': invalid})
    with pytest.raises(OutputValidationError, match='outside the visible source view'):
        recovery.submit({'edit_1': {**correction, 'e_refs': ['E9999']}}, repair=repair)

    patched = recovery.submit({'edit_1': correction}, repair=repair)
    assert patched.sequence[0].model_dump() == {
        **initial.sequence[0].model_dump(),
        **answer['edits'][0]['changes'],
        **correction,
    }
    assert patched.sequence[1] == initial.sequence[1].model_copy(update={
        'statement': 'Document the observation after review.',
    })
    assert patched.current_status == initial.current_status and patched.actions == initial.actions


def test_local_revision_exposes_and_checks_dependents_before_withdrawal():
    initial = MDTDraft.model_validate({
        'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']}],
        'actions': [{'action_id': f'A{i}', 'action': f'Consider synthetic action {i}.', 'kind': 'testing',
                     'rationale': 'Preserve the sourced reason.', 'intent': 'consider', 'p_refs': ['P0001']}
                    for i in range(1, 5)],
        'sequence': [{'statement': 'Coordinate the synthetic actions.', 'p_refs': ['P0001'],
                      'action_ids': [f'A{i}', f'A{i + 1}']} for i in range(1, 4)],
    })
    refs = LocalReferences(draft=initial, revision=True)
    findings = refs.findings_view([AuditFinding(target='actions/0', category='evidence', severity='major',
        description='Review the dependency.', required_change='Resolve the synthetic conflict.',
        repairable_with_current_sources=True)])
    draft = refs.draft_view(initial)
    payload = {'patient_spans': [{'id': 'P0001', 'text': 'Synthetic patient record.'}], 'evidence': [],
               'upstream_opinions': [], 'pharmacy_targets': [], 'pharmacy_checks': [],
               'clinical_as_of': None, 'knowledge_cutoff': None, 'draft_to_revise': draft, 'findings': findings}

    def validate(edits):
        revised = apply_revision(initial, edits)
        validate_draft_structure(revised)
        return revised

    recovery = CandidateRecovery('revise', DraftRevision, refs, payload, local_revision=True, validate=validate)
    labels = refs.by_path
    assert labels['actions/2'] in recovery.contract.revision_targets
    assert labels['sequence/2'] in recovery.contract.revision_targets
    edits = [{'target': labels['actions/2'], 'finding_ids': ['F001'], 'reason': 'Withdraw the conflicting action.',
              'changes': None}]
    with pytest.raises(OutputValidationError):
        recovery.submit({'edits': edits})
    assert recovery.repair.issues[0].path == ('sequence',)
    assert recovery.repair.issues[0].dependent_rows == (1, 2)
    for i, retained in ((1, 1), (2, 3)):
        edits.append({'target': labels[f'sequence/{i}'], 'finding_ids': ['F001'], 'reason': 'Preserve valid links.',
                      'changes': {'action_refs': [labels[f'actions/{retained}']]}})
    revised = recovery.submit({'edits': edits})
    assert [row.action_id for row in revised.actions] == ['A1', 'A2', 'A4']
    assert revised.sequence[0] == initial.sequence[0]
    assert [row.action_ids for row in revised.sequence[1:]] == [['A2'], ['A4']]
    assert revised.current_status == initial.current_status


@pytest.mark.parametrize('existing_dependency', [False, True])
def test_local_revision_can_add_directed_timing_and_repairs_only_the_new_cycle(tmp_path, existing_dependency):
    sequence = [{'statement': 'Review the records after they have been retrieved.',
                 'action_ids': ['A2', 'A1'], 'directed': True, 'p_refs': ['P0001']}]
    initial = MDTDraft.model_validate({
        'current_status': [{'statement': 'The synthetic record needs review.', 'p_refs': ['P0001']}],
        'actions': [
            {'action_id': key, 'action': action, 'kind': 'testing', 'intent': 'consider',
             'rationale': 'The original record needs to be verified.', 'p_refs': ['P0001'],
             'pharmacy_review_status': 'not_applicable'}
            for key, action in [('A1', 'Retrieve the original record.'), ('A2', 'Review the original record.')]
        ],
        'sequence': sequence if existing_dependency else [],
    })
    finding = AuditFinding(target='actions/0', category='omission', severity='major',
                           description='The synthetic workflow is incomplete.',
                           required_change='Clarify the plan and its prerequisites.',
                           repairable_with_current_sources=True)
    config = MultiConfig(api_base='https://workflow.invalid/v1', external_tools=[], revision_interface='local')
    run = Run(config, tmp_path, None, input_bytes=b'Synthetic patient record.', clinical_as_of='2031-04-04',
              knowledge_cutoff='2031-04-04')
    refs = LocalReferences(draft=initial, revision=True)
    payload = {**run.context(), 'draft_to_revise': refs.draft_view(initial), 'findings': refs.findings_view([finding])}
    recovery = run.candidate_recovery('revise', DraftRevision, refs, payload,
                                      run.chair_validator([], [], [], original=initial, findings=[finding]))
    provider = StageBoyue(config, api_key='offline')
    prompt = submission_prompt((PROMPTS / 'revise_local.md').read_text(), payload, 'revise', refs, recovery,
                               focused=False)
    first = provider._body(recovery.request_schema, prompt)
    context = json.loads(first['messages'][1]['content'])
    assert 'directed' in context['editable_fields']['sequence']
    a1, a2 = refs.action_labels.values()
    timing = {'statement': 'Complete the current review before requesting the original record.',
              'directed': True, 'action_refs': [a1, a2], 'p_refs': ['P0001']}
    new_reason = 'Use the archive for verifying the original record.'
    answer = {'edits': [
        {'target': a1, 'finding_ids': ['F001'], 'changes': {'rationale': new_reason}},
        {'target': 'new_sequence', 'finding_ids': ['F001'], 'changes': timing},
    ]}
    if existing_dependency:
        with pytest.raises(LocalError, match='dependency cycle') as rejected:
            recovery.submit(answer)
        repair = recovery.repair
        assert [issue.path for issue in rejected.value.problems] == [('sequence', 0, 'replacement')]
        patch_body = provider._body(repair.schema, repair.prompt(prompt))
        repair_user = patch_body['messages'][1]['content']
        _, offset = json.JSONDecoder().raw_decode(repair_user)
        repair_task = json.loads(repair_user[offset:].splitlines()[-1])['allowed_fields']['edit_1']
        assert repair_task['target'] == 'new_sequence'
        assert repair_task['value'] == timing
        correction = {**timing, 'directed': False, 'statement': 'Request confirmation from the archive in parallel.'}
        parameters = patch_body['tools'][0]['function']['parameters']
        wire = Draft202012Validator(parameters)
        assert not wire.is_valid({'edit_1': {**correction, 'p_refs': ['P9999']}})
        wire.validate({'edit_1': correction})
        revised = recovery.submit({'edit_1': correction}, repair=repair, last=True)
        assert revised.sequence[0] == initial.sequence[0] and revised.sequence[1].directed is False
    else:
        revised = recovery.submit(answer)
        assert revised.sequence[0].directed is True and revised.sequence[0].action_ids == ['A1', 'A2']
    assert revised.actions[0].rationale == new_reason
    assert revised.actions[1] == initial.actions[1] and revised.current_status == initial.current_status


def test_local_revision_edits_related_draft_items_from_one_request():
    initial = MDTDraft.model_validate({
        'current_status': [{'statement': 'Preserve the synthetic status.', 'p_refs': ['P0001']}],
        'actions': [{'action_id': 'A1', 'action': 'Review the observation.', 'kind': 'testing',
                     'intent': 'consider', 'rationale': 'Verify the observation.', 'p_refs': ['P0001']}],
        'uncertainties': ['Preserve the remaining uncertainty.'],
    })
    audit_refs = LocalReferences(draft=initial)
    audit_label = audit_refs.by_path['current_status/0']
    refs = LocalReferences(draft=initial, revision=True)
    target = refs.by_path['current_status/0']
    findings = refs.findings_view([AuditFinding(
        target='actions/0', category='evidence', severity='major',
        description='Clarify the scope of the synthetic observation.',
        required_change=f'Clarify the action and also revise {audit_label}.',
        repairable_with_current_sources=True,
    )])
    draft = refs.draft_view(initial)
    payload = {'patient_spans': [{'id': 'P0001', 'text': 'Synthetic patient record.'}], 'evidence': [],
               'upstream_opinions': [], 'pharmacy_targets': [], 'pharmacy_checks': [],
               'clinical_as_of': None, 'knowledge_cutoff': None, 'draft_to_revise': draft, 'findings': findings}

    def validate(edits):
        revised = apply_revision(initial, edits)
        validate_draft_structure(revised)
        return revised

    recovery = CandidateRecovery('revise', DraftRevision, refs, payload, local_revision=True, validate=validate)
    reply = {'edits': [
        {'target': refs.by_path['actions/0'], 'finding_ids': ['F001'], 'reason': 'Clarify the action.',
         'changes': {'rationale': 'Verify the observation against the original record.'}},
        {'target': target, 'finding_ids': ['F001'], 'reason': 'Clarify the status.',
         'changes': {'statement': 'The synthetic record includes an observation to verify.'}},
    ]}
    assert target in recovery.contract.revision_targets
    foreign_target = LocalReferences(draft=initial, revision=True).by_path['current_status/0']
    for rejected_target in (audit_label, foreign_target):
        foreign_reply = deepcopy(reply)
        foreign_reply['edits'][1]['target'] = rejected_target
        with pytest.raises(OutputValidationError, match='item shown in the draft'):
            recovery.submit(foreign_reply)
        assert recovery.accepted_input is None

    view = recovery.revision_scope.request_view(recovery.contract.schema)
    assert next(item for item in view['items'] if item['target_id'] == target)['statement'] == initial.current_status[0].statement
    wire = Draft202012Validator(StageBoyue(MultiConfig())._parameters(recovery.request_schema))
    wire.validate(reply)
    assert not wire.is_valid({'edits': []})
    obsolete = {**reply, 'context_request': ['draft']}
    assert not wire.is_valid(obsolete)
    with pytest.raises(ValidationError):
        recovery.submit(obsolete)
    assert recovery.accepted_input is None

    revised = recovery.submit(reply)
    assert revised.actions == [initial.actions[0].model_copy(update=reply['edits'][0]['changes'])]
    assert revised.current_status == [initial.current_status[0].model_copy(update=reply['edits'][1]['changes'])]
    assert revised.uncertainties == initial.uncertainties



def test_single_added_action_binding_normalizes_refs_and_ignores_echoed_pharmacy_status():
    initial = MDTDraft(current_status=[{'statement': 'Sourced status.', 'p_refs': ['P0001']}],
                       actions=[{'action_id': 'A1', 'action': 'Review original scan.', 'rationale': 'Check the original.',
                                 'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}])
    refs = LocalReferences(draft=initial, revision=True)
    findings = refs.findings_view([AuditFinding(
        target='report', category='omission', severity='major', description='The comparison is missing.',
        required_change='Request the original comparison.', repairable_with_current_sources=False)])
    payload = {'patient_spans': [{'id': 'P0001', 'text': 'Synthetic patient record.'}], 'evidence': [],
               'clinical_as_of': None, 'knowledge_cutoff': None, 'draft_to_revise': refs.draft_view(initial),
               'findings': findings}
    rec = CandidateRecovery('revise', DraftRevision, refs, payload, local_revision=True,
                            validate=lambda edits: apply_revision(initial, edits))
    addition = {'target': 'new_actions', 'finding_ids': ['F001', 'F001'],
                'changes': {'action': 'Compare the original reports.', 'rationale': 'Confirm directly comparable scans.',
                            'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001'],
                            'pharmacy_review_status': 'reviewed'}}
    sequence = {'target': 'new_sequence', 'finding_ids': ['F001'], 'reason': 'Specify the assessment order.',
                'changes': {'statement': 'Compare the reports as they become available.',
                            'action_refs': ['new_actions', 'new_actions'], 'p_refs': ['P0001']}}
    raw = {'edits': [addition, sequence]}
    draft = rec.submit(raw)
    assert draft.actions[0] == initial.actions[0]
    assert draft.actions[1].pharmacy_review_status == 'unreviewed'
    assert draft.sequence[0].action_ids == [draft.actions[1].action_id] == ['A2']
    assert rec.accepted_input.actions[0].finding_indices == [0]
    assert rec.accepted_input.actions[0].reason
    assert rec.submitted == raw

    collision = {'target': refs.by_path['actions/0'], 'finding_ids': ['F001'], 'reason': 'Refine the original.',
                 'changes': {'action_key': 'new_actions'}}
    with pytest.raises(LocalError, match='distinct semantic key'):
        rec.submit({'edits': [collision, *raw['edits']]})
    with pytest.raises(OutputValidationError, match='findings from this request'):
        rec.submit({'edits': [{**addition, 'finding_ids': ['F002']}]})


def test_existing_unsourced_timing_stays_explicitly_unresolved_after_revision():
    initial = MDTDraft(current_status=[{'statement': 'Sourced status.', 'p_refs': ['P0001']}],
                       actions=[{'action_id': 'A1', 'action': 'Review original scan.', 'rationale': 'Check the original.',
                                 'kind': 'testing', 'intent': 'consider', 'p_refs': ['P0001']}],
                       sequence=[{'action_ids': ['A1'], 'statement': 'Discuss the assessment tomorrow.',
                                  'source_status': 'unresolved'}])
    refs = LocalReferences(draft=initial, revision=True)
    finding = AuditFinding(target='sequence/0', category='evidence', severity='major',
                           description='Timing lacks supporting evidence.', required_change='Qualify the timing.',
                           repairable_with_current_sources=False)
    payload = {'patient_spans': [{'id': 'P0001', 'text': 'Synthetic patient record.'}], 'evidence': [],
               'clinical_as_of': None, 'knowledge_cutoff': None, 'draft_to_revise': refs.draft_view(initial),
               'findings': refs.findings_view([finding])}
    rec = CandidateRecovery('revise', DraftRevision, refs, payload, local_revision=True,
                            validate=lambda edits: apply_revision(initial, edits))
    revised = rec.submit({'edits': [{'target': refs.by_path['sequence/0'], 'finding_ids': ['F001'],
                          'changes': {'statement': 'Discuss timing after reviewing the scan.'}}]})
    assert revised.sequence[0].source_status == 'unresolved' and not revised.sequence[0].p_refs
    assert revised.actions == initial.actions
    with pytest.raises(OutputValidationError, match='P or E'):
        rec.submit({'edits': [{'target': 'new_sequence', 'finding_ids': ['F001'],
                               'changes': {'statement': 'Consider another timeline.',
                                           'action_refs': [refs.action_labels['A1']]}}]})


def action_replacements():
    return {'actions': {binding.action_id: {
        'prerequisites': [name for name, _ in binding.prerequisites],
        'rationale': [binding.rationale_options[0].key],
        'p_refs': list(binding.p_refs), 'e_refs': list(binding.e_refs),
    } for binding in closure.BINDINGS}}


@pytest.mark.parametrize("field,reference", [("p_refs", "P0001"), ("e_refs", "E0001")])
def test_reference_duplicates_are_normalized_only_for_visible_sources(field, reference):
    draft = MDTDraft.model_validate({
        "current_status": [{"statement": "Sourced synthetic status", "p_refs": ["P0001"]}],
    })
    refs = LocalReferences(draft=draft)
    payload = {"patient_spans": [{"id": "P0001"}], "evidence": [{"id": "E0001"}]}
    recovery = CandidateRecovery("evidence_auditor", AuditorOutput, refs, payload)
    answer = {"findings": [{
        "severity": "major", "category": "evidence", "target": "D001",
        "description": "The synthesis needs direct support.",
        "required_change": "Bind the exact relevant sources.",
        "repairable_with_current_sources": True, field: [reference, reference],
    }]}
    validator = Draft202012Validator(recovery.contract.schema.model_json_schema())
    assert not validator.is_valid(answer)
    unknown = reference[0] + "9999"
    answer["findings"][0][field] = [unknown, unknown]
    with pytest.raises(OutputValidationError, match="outside the visible source view"):
        recovery.submit(answer)
    answer["findings"][0][field] = [reference, reference]
    result = recovery.submit(answer)
    assert result.findings[0].target == "current_status/0"
    assert getattr(result.findings[0], field) == [reference]
    assert answer["findings"][0][field] == [reference, reference]


def test_scoped_revision_rejects_multiple_out_of_scope_fields_atomically():
    initial = MDTDraft.model_validate({'current_status': [{'statement': 'Synthetic status.', 'p_refs': ['P0001']}], 'actions': [
        {'action_id': f'A{i}', 'action': 'Synthetic action under consideration.',
         'kind': 'testing', 'intent': 'consider', 'rationale': 'Preserve this original action.',
         'source_status': 'unresolved', 'p_refs': []} for i in range(1, 9)]})
    findings = [AuditFinding(target=target, category='clinical_safety', severity='major',
                             description='Synthetic prerequisite missing.', required_change='State the prerequisite.',
                             repairable_with_current_sources=True) for target in closure.FINDING_TARGETS]
    refs = LocalReferences(draft=initial)
    refs.action_revision = ScopedActionRevision(initial, findings, closure.BINDINGS)
    payload = {'patient_spans': [{'id': f'P{i:04}'} for i in range(2, 9)],
               'evidence': [{'id': 'E0001'}, {'id': 'E0002'}],
               'findings': [refs.findings_view(findings)[binding.finding_index] for binding in closure.BINDINGS]}
    recovery = CandidateRecovery('revise', DraftRevision, refs, payload,
                                 validate=lambda edits: refs.action_revision.accept(edits, lambda draft: None))
    answer = action_replacements()
    invalid = deepcopy(answer) | {'timeline': []}
    invalid['actions']['A3']['action_id'] = 'A9'
    invalid['actions']['A5'] = invalid['actions'].pop('A4')
    validator = Draft202012Validator(recovery.contract.schema.model_json_schema())
    assert not validator.is_valid(invalid)
    with pytest.raises(ValidationError) as rejected:
        recovery.submit(invalid)
    assert {problem['loc'] for problem in rejected.value.errors()} >= {
        ('timeline',), ('actions', 'A3', 'action_id'), ('actions', 'A4'), ('actions', 'A5')}
    assert recovery.accepted_input is None

    for ref in ('P0004', 'P9999', 'P0005'):
        invalid = deepcopy(answer)
        invalid['actions']['A3']['p_refs'][1] = ref
        assert not validator.is_valid(invalid)
        with pytest.raises((ValidationError, OutputValidationError)):
            recovery.submit(invalid)

    new_draft = recovery.submit(answer)
    assert [i for i, (before, after) in enumerate(zip(initial.actions, new_draft.actions)) if before != after] == [2, 3]
    assert [row.action_id for row in new_draft.actions] == [row.action_id for row in initial.actions]
    assert initial.actions[2].prerequisites == []


@pytest.mark.skipif(not HISTORY.is_dir(), reason='authorized local archive is unavailable')
@pytest.mark.parametrize('outcome', ['paired', 'review_lost', 'review_length', 'revision_stale_request'])
def test_frozen_revision_and_same_draft_review_at_http_boundary(tmp_path, monkeypatch, outcome):
    requests = []

    def handle(request):
        assert request.method == 'POST' and str(request.url) == closure.campaign.ENDPOINT
        body = json.loads(request.content)
        context = json.loads(body['messages'][1]['content'])
        requests.append((body, context))
        schema = Draft202012Validator(body['tools'][0]['function']['parameters'])
        if len(requests) == 1:
            assert body['max_tokens'] == 16_384
            assert [row['finding_id'] for row in context['findings']] == ['F004', 'F005']
            assert [row['target_id'] for row in context['draft_to_revise']['actions']] == ['A3', 'A4']
            assert set(context['draft_to_revise']) == {'actions', 'action_defaults', 'dependencies'}
            assert {row['target'] for row in context['pharmacy_checks']} == {'RX005', 'RX006'}
            assert {'upstream_opinions', 'draft', 'timeline'}.isdisjoint(context)
            reply = action_replacements()
            schema.validate(reply)
            return envelope(body, reply, 1, wrong_function=outcome == 'revision_stale_request')
        assert body['max_tokens'] == 12_288
        assert context['prior_review']['sha256'] == closure.REVIEW_SHA
        assert len(context['draft']['actions']) == 8 and len(context['prior_findings']) == 7
        assert context['draft_sha256'] != closure.ORIGINAL_SHA
        if outcome == 'review_lost':
            raise httpx.ReadError('synthetic response loss', request=request)
        if outcome == 'review_length' and len(requests) == 2:
            truncated = envelope(body, None, 2, finish='length', raw='').json()
            truncated['usage']['completion_tokens'] = 12_288
            return httpx.Response(200, json=truncated)
        if len(requests) == 3:
            assert outcome == 'review_length' and body['reasoning_effort'] == 'none'
            assert context == requests[1][1]
            assert body['messages'] == requests[1][0]['messages']
            assert body['tool_choice'] != requests[1][0]['tool_choice']
        else:
            assert len(requests) == 2 and body['reasoning_effort'] == 'low'
        reply = {'resolved_finding_ids': ['F004', 'F005'], 'findings': [{
            'target': 'timeline', 'severity': 'major', 'category': 'omission',
            'description': 'A separate synthetic issue was found in the timeline.',
            'required_change': 'Check the independently recorded timeline.',
            'repairable_with_current_sources': True,
        }]}
        schema.validate(reply)
        assert not schema.is_valid(reply | {'resolved_finding_ids': ['F001']})
        return envelope(body, reply, len(requests))

    monkeypatch.setenv('BOYU_API_KEY', 'synthetic-offline-placeholder')
    monkeypatch.setattr(httpx, 'AsyncHTTPTransport', lambda *, retries: httpx.MockTransport(handle))
    destination = tmp_path / 'dispatch'
    if outcome == 'paired':
        closure.execute(HISTORY, destination)
    else:
        message = 'no scoped revision' if outcome == 'revision_stale_request' else 'no paired independent re-review'
        with pytest.raises(ValueError, match=message):
            closure.execute(HISTORY, destination)

    preflight = closure.archive.read(destination / 'preflight.json')
    assert preflight['review_reserve'] >= 35_000
    assert preflight['revision']['input_context_estimate'] <= 10_000
    summary = closure.archive.read(destination / 'settlement.json')
    assert summary['physical_attempts'] == len(requests) == (1 if outcome == 'revision_stale_request' else 2)
    assert summary['transport_retries'] == 0 and summary['remaining_round_tokens'] >= 0
    run = destination / summary['run_id']
    initial = closure.archive.read(run / 'drafts/initial.json')
    original_review = closure.archive.read(run / 'drafts/initial_review.json')
    assert digest(initial) == closure.ORIGINAL_SHA and digest(original_review) == closure.REVIEW_SHA
    if outcome == 'revision_stale_request':
        assert not (run / 'drafts/revision.json').exists() and not (run / 'report.json').exists()
        return

    reserved = next(row['reserved_for_downstream'] for row in closure.archive.read(run / 'budget_trace.json')
                    if row['stage'] == 'revise' and row['attempt_id'])
    assert reserved['input_tokens'] + reserved['output_tokens'] == preflight['review_reserve']
    revised = closure.archive.read(run / 'drafts/revision.json')
    review = closure.archive.read(run / 'drafts/revision_review.json')
    assert digest(revised) == requests[1][1]['draft_sha256'] == review['draft_sha256']
    assert {k: v for k, v in initial.items() if k != 'actions'} == {k: v for k, v in revised.items() if k != 'actions'}
    assert [i for i, (old, new) in enumerate(zip(initial['actions'], revised['actions'])) if old != new] == [2, 3]
    for old, new in zip(initial['actions'], revised['actions']):
        for key in ('action_id', 'procedure', 'components', 'parameters', 'pharmacy_match', 'pharmacy_review_status'):
            assert old[key] == new[key]
    assert [call['stage'] for call in summary['model_usage']] == ['revise', 're_review']
    if outcome == 'paired':
        report = closure.archive.read(run / 'report.json')
        assert report['decision'] is None and report['selected_review_stage'] == 're_review'
        assert report['review_status'] == 'major_findings'
        assert summary['result']['unresolved'] == ['F001', 'F002', 'F003', 'F006', 'F007']
        assert len(review['findings']) == 1 and review['execution']['stage'] == 're_review'
    elif outcome == 'review_lost':
        assert summary['model_usage'][-1]['transport_attempts'][0]['outcome_unknown']
        assert not (run / 'report.json').exists()
        assert closure.archive.read(run / 'unfinalized_report.json')['decision'] is None
        with pytest.raises(ValueError, match='definitive length response'):
            closure.continue_review(HISTORY, destination)
        assert len(requests) == 2
    else:
        original_manifest = closure.archive.read(destination / 'SHA256_MANIFEST.json')
        closure.continue_review(HISTORY, destination)
        continuation = destination.with_name(destination.name + '-review')
        settled = closure.archive.read(continuation / 'settlement.json')
        assert len(requests) == settled['round_physical_attempts'] == 3
        assert settled['result']['paired_review'] and settled['result']['draft_sha256'] == digest(revised)
        assert settled['result']['unresolved'] == ['F001', 'F002', 'F003', 'F006', 'F007']
        assert settled['remaining_round_tokens'] == (summary['remaining_round_tokens']
            - settled['settled_input_upper'] - settled['settled_output_upper'])
        assert closure.file_digests(destination, closure.artifact_files(destination)) == original_manifest
        with pytest.raises(FileExistsError):
            closure.continue_review(HISTORY, destination)
        assert len(requests) == 3
