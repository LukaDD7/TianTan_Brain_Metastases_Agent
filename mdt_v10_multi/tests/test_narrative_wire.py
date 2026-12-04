"""The production adapter projects authored prose and keeps local intake strict."""
import json

import httpx
import pytest
from pydantic import ValidationError

from mdt_v10_multi.decision import apply_revision
from mdt_v10_multi.fields import STAGES
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import ChairDraft, DraftRevision, MDTDraft, PatientFinding
from mdt_v10_multi.recovery import CandidateRecovery, LocalError
from test_transport import Gateway, fixture_run, returned


def parameters(body):
    return body['tools'][0]['function']['parameters']


def properties(body, name):
    return parameters(body)['$defs'][name]['properties']


@pytest.mark.parametrize(('stage', 'definition', 'field'), [
    ('prepare', 'PatientFinding', 'statement'),
    ('prepare', 'DrugComponent', 'name'),
    ('imaging', 'ImagingLesion', 'imaging_appearance'),
    ('imaging', 'ImagingLesion', 'location'),
    ('imaging', 'Procedure', 'name'),
    ('primary_oncology', 'MedicationUse', 'actual_use'),
    ('molecular_pathology', 'MolecularResult', 'statement'),
    ('neurosurgery', 'AssessmentItem', 'statement'),
    ('radiation', 'ActionProposal', 'rationale'),
    ('oncology_pharmacy', 'PharmacyCheck', 'assessment'),
    ('pharmacy_delta', 'PharmacyCheck', 'assessment'),
    ('orchestrator', 'OverallAssessment', 'statement'),
    ('revise', 'UncertaintiesEdit', 'reason'),
    ('evidence_auditor', 'AuditFinding', 'description'),
    ('re_review', 'AuditFinding', 'required_change'),
])
def test_stage_post_omits_nonblank_keywords_on_reviewed_prose(tmp_path, monkeypatch, stage, definition, field):
    run = fixture_run(tmp_path, chair_interface='semantic')
    gateway = Gateway(monkeypatch, lambda *_: httpx.Response(401))
    role = {'revise': 'orchestrator', 're_review': 'evidence_auditor', 'pharmacy_delta': 'oncology_pharmacy'}.get(stage, stage)
    payload = {**run.context(), 'available_guidelines': []}
    run.generate(stage, role, STAGES[stage], 'prepare.md', payload)
    body, = gateway.requests
    schema = properties(body, definition)[field]
    [string] = [branch for branch in schema.get('anyOf', [schema]) if branch['type'] == 'string']
    assert not {'pattern', 'minLength'}.intersection(string)
    assert parameters(body)['additionalProperties'] is False


def test_prepare_wire_preserves_reference_query_and_exact_identity_constraints(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda *_: httpx.Response(401))
    run.generate('prepare', 'prepare', STAGES['prepare'], 'prepare.md', {**run.context(), 'available_guidelines': []})
    body, = gateway.requests
    assert parameters(body)['$defs']['PatientSource']['const'] == 'P0001'
    assert properties(body, 'PatientFinding')['p_refs']['minItems'] == 1
    assert properties(body, 'GuidelineTask')['query']['minLength'] == 1
    assert properties(body, 'GuidelineTask')['query']['maxLength'] == 350
    assert PatientFinding.model_json_schema()['properties']['statement']['pattern'] == r'\S'
    with pytest.raises(ValidationError):
        PatientFinding(statement=' ', p_refs=['P0001'])


def test_actual_repair_keeps_prompt_snapshot_and_healthy_fields(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    initial = {
        'patient_findings': [{'statement': ' ', 'p_refs': ['P0001']}],
        'limitations': ['The original synthetic visit does not include external records.'],
    }
    repaired_text = 'The synthetic chart reports a new observation for review.'
    gateway = Gateway(monkeypatch, lambda req, body, ordinal: returned(
        body, initial if ordinal == 1 else {'edit_1': repaired_text},
    ))
    result, record = run.generate('prepare', 'prepare', STAGES['prepare'], 'prepare.md',
                                  {**run.context(), 'available_guidelines': []})
    first, repair = gateway.requests
    assert record.execution_status == 'completed'
    assert result.patient_findings[0].statement == repaired_text
    assert result.patient_findings[0].p_refs == ['P0001']
    assert result.limitations == initial['limitations']
    assert repair['messages'][0] == first['messages'][0]
    assert repair['messages'][1]['content'].startswith(first['messages'][1]['content'] + '\n\n')
    assert parameters(repair)['required'] == ['edit_1']
    edit = parameters(repair)['properties']['edit_1']
    assert edit['type'] == 'string'
    assert not {'minLength', 'pattern'}.intersection(edit)
    assert r'\S' not in edit['description']
    assert repair['tool_choice']['function']['name'] != first['tool_choice']['function']['name']
    receipt = json.loads((run.run_dir / 'roles/prepare/recovery.json').read_text())
    assert receipt['original_candidate'] == initial
    assert receipt['validation_attempts'][1]['applied_fields'] == [['patient_findings', 0, 'statement']]


def test_legacy_wire_keeps_comparator_and_revision_nullable_text_is_projected(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda *_: httpx.Response(401))
    payload = run.context()
    run.generate('orchestrator', 'orchestrator', ChairDraft, 'orchestrator_legacy.md', payload)
    run.generate('revise', 'orchestrator', DraftRevision, 'revise.md', payload)
    legacy, revise = gateway.requests
    assert properties(legacy, 'ChairStatus')['statement']['pattern'] == r'\S'
    replacement = properties(revise, 'UncertaintiesEdit')['replacement']['anyOf']
    assert replacement == [{'type': 'string'}, {'type': 'null'}]
    assert properties(revise, 'EvidenceParameter')['value']['pattern'] == r'\S'


def test_revision_no_action_reason_patch_reflects_whether_actions_remain():
    draft = MDTDraft.model_validate({
        'current_status': [{'statement': 'The synthetic record documents an observation.', 'p_refs': ['P0001']}],
        'actions': [{
            'action_id': 'A1', 'action': 'Review the synthetic record', 'kind': 'testing',
            'intent': 'consider', 'rationale': 'Clarify the synthetic observation', 'p_refs': ['P0001'],
        }],
    })
    refs = LocalReferences(draft=draft, revision=True)
    original = refs.draft_view(draft)
    payload = {'patient_spans': [{'id': 'P0001'}], 'evidence': [], 'draft_to_revise': original}
    recovery = CandidateRecovery('revise', DraftRevision, refs, payload)
    recovery.validate = lambda revision: apply_revision(draft, revision)
    withdrawal = {'actions': [{
        'target_id': original['actions'][0]['target_id'], 'replacement': None,
        'reason': 'The original review is no longer indicated in the synthetic record',
    }]}
    with pytest.raises(LocalError):
        recovery.submit(withdrawal)
    repair = recovery.repair
    assert [issue.path for issue in repair.issues] == [('no_action_reason',)]
    schema = repair.schema.model_json_schema()
    assert schema['required'] == ['edit_1']
    field = schema['properties']['edit_1']
    assert field['type'] == 'string'
    assert not {'minLength', 'pattern'}.intersection(field)
    with pytest.raises(ValidationError):
        repair.schema.model_validate({'edit_1': ' '})
    reason = 'The synthetic record documents no decision that is currently indicated.'
    revised = recovery.submit({'edit_1': reason}, repair=repair, last=True)
    assert revised.actions == []
    assert revised.no_action_reason == reason

    with pytest.raises(LocalError):
        recovery.submit({'no_action_reason': reason})
    repair = recovery.repair
    assert [issue.path for issue in repair.issues] == [('no_action_reason',)]
    assert repair.schema.model_json_schema()['properties']['edit_1']['type'] == 'null'
    revised = recovery.submit({'edit_1': None}, repair=repair, last=True)
    assert revised.actions == draft.actions
    assert revised.no_action_reason is None
