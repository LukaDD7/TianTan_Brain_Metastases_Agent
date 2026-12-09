"""Positive field lists must hold if a canonical model acquires private metadata."""
import json
from copy import deepcopy

import httpx
import pytest
from jsonschema import Draft202012Validator
from pydantic import ConfigDict, Field, ValidationError, create_model

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import EvidenceCandidate
from mdt_v10_multi import models as m
from mdt_v10_multi.contract import RequestContract
from mdt_v10_multi.fields import HANDOFF, OUTPUT, STAGES, PROMPT_FIELDS, fields_for, handoff_dump
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import ImagingAssessment
from mdt_v10_multi.pharmacy import PharmacyTarget
from mdt_v10_multi.pipeline import stage_prompt
from mdt_v10_multi.recovery import CandidateRecovery, LocalError
from test_transport import fixture_run, Gateway, returned


def test_future_internal_field_is_absent_from_wire():
    extended = create_model('ExtendedAssessment', __base__=ImagingAssessment, internal_only=(str, 'secret'))
    schema = RequestContract('imaging', extended, LocalReferences(), {'patient_spans':[], 'evidence':[]}).schema
    assert 'internal_only' not in schema.model_json_schema()['properties']


def test_handoff_uses_reviewed_names_when_storage_uses_serialization_aliases():
    class StoredItem(m.AssessmentItem):
        model_config = ConfigDict(serialize_by_alias=True)
        statement: str = Field(serialization_alias='storage_column')

    item = StoredItem(statement='Mint', p_refs=['P0001'])
    assert handoff_dump(item) == {'statement':'Mint', 'p_refs':['P0001'], 'e_refs':[]}


@pytest.mark.parametrize('value', [{'storage_column':'private-canary'}, ('private-canary',)])
def test_handoff_rejects_a_new_container_before_assembling_prompt(value):
    future = create_model('FutureImaging', __base__=ImagingAssessment, specialty_details=(type(value), ...))
    incompatible = future(role='imaging', execution_status='completed', limitations=['Synthetic'], specialty_details=value)
    with pytest.raises(TypeError, match='Unreviewed handoff value'):
        handoff_dump(incompatible)


def test_runtime_mapping_in_a_specialist_list_cannot_reach_the_chair(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda *_: pytest.fail('unreviewed handoff reached the provider'))
    future = create_model('FutureOpinion', __base__=ImagingAssessment, assessment=(list[dict[str, str]], ...))
    opinion = future(role='imaging', execution_status='completed', specialty_details={},
                     assessment=[{'statement':'mint', 'internal_note':'canary'}])
    record = m.RoleExecutionRecord(role='imaging', stage='imaging', execution_status='completed', elapsed_seconds=0)
    run.specialists.append(m.SpecialistRun(record=record, opinion=opinion))
    with pytest.raises(TypeError, match='Unreviewed handoff value'):
        run.chair(m.Preparation(), synthesis_mode='provisional')
    assert not gateway.requests and not run.budget.calls


def test_evidence_handoff_reads_only_references_in_the_visible_opinion(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    for colour in ('private', 'explicit', 'inline'):
        run.retrieval.registry.register(EvidenceCandidate(source_type='paper', title=colour, locator=colour, excerpt=colour))
    future = create_model('FutureOpinion', __base__=ImagingAssessment, internal_archive_note=(str, 'E0001'))
    opinion = future(role='imaging', execution_status='completed', specialty_details={},
                     assessment=[{'statement':'Synthetic E0003', 'e_refs':['E0002']}])
    record = m.RoleExecutionRecord(role='imaging', stage='imaging', execution_status='completed',
                                   elapsed_seconds=0, e_refs=['E0002', 'E0003'])
    gateway = Gateway(monkeypatch, lambda *_: httpx.Response(401))
    run.specialist('neurosurgery', m.Preparation(), [m.SpecialistRun(record=record, opinion=opinion)])
    body, = gateway.requests
    view = json.loads(body['messages'][1]['content'])
    assert [item['id'] for item in view['evidence']] == ['E0002', 'E0003']
    assert 'internal_archive_note' not in json.dumps(body) and 'E0001' not in json.dumps(body)


def test_internal_default_cannot_drive_source_validation_or_regeneration(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    future = create_model('FutureOpinion', __base__=ImagingAssessment, internal_archive_note=(str, 'E9000'))
    gateway = Gateway(monkeypatch, lambda req, body, n: returned(body))
    output, record = run.generate('imaging', 'imaging', future, 'roles/imaging.md', run.context())
    assert record.execution_status == 'completed' and output.internal_archive_note == 'E9000'
    assert len(gateway.requests) == 1 and 'E9000' not in json.dumps(gateway.requests)
    recovery = CandidateRecovery('imaging', future, LocalReferences(), run.context())
    with pytest.raises(OutputValidationError, match='outside the visible source view'):
        recovery.submit({'assessment':[{'statement':'unseen E9000', 'p_refs':['P0001']}], 'specialty_details':{}})


@pytest.mark.parametrize('stage', STAGES)
def test_every_stage_actual_post_projects_reviewed_shape(tmp_path, monkeypatch, stage):
    model = STAGES[stage]
    extended = create_model('Future' + model.__name__, __base__=model, internal_only=(str, 'secret-canary'))
    run = fixture_run(tmp_path)
    payload = {**run.context(), 'internal_only':'secret-canary', 'draft_sha256':'private-hash',
               'available_guidelines': [], 'prepared': {}, 'pharmacy_targets': []}
    role = {'supplement_evidence':'imaging','revise':'orchestrator','re_review':'evidence_auditor','pharmacy_delta':'oncology_pharmacy'}.get(stage,stage)
    gateway = Gateway(monkeypatch, lambda *_: httpx.Response(401))
    _, record = run.generate(stage, role, extended, 'prepare.md', payload)
    assert record.transport_status == 'TRANSPORT_FAILED'
    sent, = gateway.requests
    schema = sent['tools'][0]['function']['parameters']
    Draft202012Validator.check_schema(schema)
    assert not any(word in json.dumps(sent) for word in ('internal_only','secret-canary','private-hash'))
    assert set(json.loads(sent['messages'][1]['content'])) == set(payload).intersection(PROMPT_FIELDS[stage])
    baseline = RequestContract(stage, model, LocalReferences(), payload)
    assert set(schema['properties']) == set(baseline.schema.model_fields)
    assert schema['additionalProperties'] is False
    assert record.role == role and run.budget.calls[0].schema_sha256
    assert run.provider._parameters(baseline.schema)['properties'] == schema['properties']


def test_field_catalog_covers_runtime_mapping_and_rejects_removed_renamed_or_aliased(monkeypatch):
    assert set(PROMPT_FIELDS) == set(STAGES)
    for catalog in (OUTPUT,HANDOFF):
        for model, fields in catalog.items():
            assert len(set(fields)) == len(fields)
            assert set(fields_for(model, catalog)) <= model.model_fields.keys()
    original = m.ImagingAssessment.model_fields
    changed = {k:v for k,v in original.items() if k != 'specialty_details'}
    monkeypatch.setattr(m.ImagingAssessment,'__pydantic_fields__',{**changed, 'renamed_details':original['specialty_details']})
    with pytest.raises(TypeError, match='Missing runtime mapping'):
        fields_for(m.ImagingAssessment, OUTPUT)
    alias = create_model('AliasedAuditor', __base__=m.AuditorOutput, findings=(list[m.AuditFinding], Field(alias='internal_only')))
    with pytest.raises(TypeError, match='alias'):
        RequestContract('evidence_auditor', alias, LocalReferences(), {'patient_spans':[], 'evidence':[]})


def test_internal_fields_nested_in_source_never_reach_tool_schema_or_handoff_prompt():
    fact_type = create_model('StoredItem', __base__=m.AssessmentItem, internal_note=(str,'secret-canary'))
    opinion_type = create_model('StoredImaging', __base__=m.ImagingAssessment, assessment=(list[fact_type],...))
    opinion = opinion_type(role='imaging', execution_status='completed', specialty_details={},
                          assessment=[{'statement':'Dot', 'p_refs':['P0001']}])
    run = m.SpecialistRun(record=m.RoleExecutionRecord(role='imaging',stage='imaging',execution_status='completed',elapsed_seconds=0),
                          opinion=opinion)
    refs = LocalReferences([run])
    view = refs.specialist_view([run])
    assert view[0]['opinion']['assessment'][0]['source_id'] in refs.by_id
    assert 'secret-canary' not in stage_prompt('fixture', {'upstream_opinions':view}, 'orchestrator')
    assert 'internal_note' not in json.dumps(handoff_dump(opinion))
    contract = RequestContract('imaging', opinion_type, LocalReferences(), {'patient_spans':[{'id':'P0001'}], 'evidence':[]})
    Draft202012Validator.check_schema(contract.schema.model_json_schema())
    assert 'internal_note' not in json.dumps(contract.schema.model_json_schema())


def test_schema_constructs_and_empty_domain_have_defined_json_semantics():
    payload = {'patient_spans':[{'id':'P0001'},{'id':'P0002'}], 'evidence':[], 'available_guidelines':[{'corpus_id':'mint'}]}
    for stage in STAGES:
        schema = RequestContract(stage, STAGES[stage], LocalReferences(), payload).schema.model_json_schema()
        Draft202012Validator.check_schema(schema)
    prep = RequestContract('prepare', m.Preparation, LocalReferences(), payload).schema.model_json_schema()
    branch = prep['properties']['evidence_tasks']['items']
    assert branch['discriminator']['propertyName'] == 'provider' and len(branch['oneOf']) == len(m.TOOL_ARGUMENTS)
    validator = Draft202012Validator(prep)
    entry = {'role':'shared','provider':'guideline','query':'mint','corpus_ids':['mint']}
    assert validator.is_valid({'evidence_tasks':[entry]})
    assert not validator.is_valid({'evidence_tasks':[{**entry,'external_terms':['irrelevant']}]})
    rx = RequestContract('pharmacy_delta', m.PharmacyDeltaOutput, LocalReferences(), payload).schema.model_json_schema()
    assert rx['required'] == ['checks'] and rx['properties']['checks']['type'] == 'array'
    assert Draft202012Validator(rx).is_valid({'checks':[]})
    check = {'target':'RX001','status':'unreviewed','assessment':'Mint','p_refs':['P0001']}
    assert not Draft202012Validator(rx).is_valid({'checks':[check]})
    image = RequestContract('imaging', m.ImagingAssessment, LocalReferences(), payload).schema.model_json_schema()
    assert image['$defs']['PatientSource']['enum'] == ['P0001','P0002']
    optional = image['$defs']['PatientFinding']['properties']['observation_date']['anyOf']
    assert {b['type'] for b in optional} == {'string','null'}


def test_foreign_patch_with_same_rx_label_cannot_cross_requests():
    payload = {'patient_spans':[{'id':'P0001'}], 'evidence':[]}
    def request(name):
        target = PharmacyTarget(id=name, kind='procedure', context='Mint', p_refs=['P0001'])
        refs = LocalReferences(pharmacy=[target])
        return CandidateRecovery('pharmacy_delta', m.PharmacyDeltaOutput, refs,
                                 {**payload, 'pharmacy_targets':refs.pharmacy_view([target])})
    left, right = request('left.local'), request('right.local')
    check = {'target':'RX999','status':'unreviewed','assessment':'Mint','p_refs':['P0001']}
    for rec in (left,right):
        with pytest.raises(LocalError):
            rec.submit({'checks':[deepcopy(check)]})
    patch = {'edit_1': {**check, 'target': 'RX001', 'assessment': 'Check the mint token.'}}
    assert left.repair.schema.model_validate(patch)
    with pytest.raises(OutputValidationError, match='does not belong'):
        right.submit(patch, repair=left.repair, last=True)
    valid = right.submit(patch, repair=right.repair, last=True)
    assert valid.checks[0].target == 'right.local'
    assert valid.checks[0].assessment == patch['edit_1']['assessment'] and check['target'] == 'RX999'
    wire = right.repair.schema.model_json_schema()
    assert set(wire['properties']) == {'edit_1'} and Draft202012Validator(wire).is_valid(patch)
    with pytest.raises(ValidationError):
        right.repair.schema.model_validate({'edit_1': {**patch['edit_1'], 'target': 'RX002'}})


def test_new_required_storage_field_fails_locally_before_model_or_repair(tmp_path, monkeypatch):
    run = fixture_run(tmp_path)
    gateway = Gateway(monkeypatch, lambda req, body, n: returned(body))
    future = create_model('FutureImaging', __base__=ImagingAssessment, internal_patient_key=(str, ...))
    with pytest.raises(TypeError, match='runtime binding'):
        run.generate('imaging', 'imaging', future, 'roles/imaging.md', run.context())
    assert not gateway.requests and not run.budget.calls


def test_repair_cannot_offer_a_canonical_only_field():
    from mdt_v10_multi.validation import Problem
    def check(_):
        raise LocalError(Problem(('storage_nonce',), 'diagnostic for local storage', str))
    r = CandidateRecovery('imaging', ImagingAssessment, LocalReferences(),
                          {'patient_spans':[{'id':'P0001'}], 'evidence':[]}, validate=check)
    with pytest.raises(RuntimeError, match='outside the model-facing contract'):
        r.submit({'assessment':[{'statement':'Dot','p_refs':['P0001']}], 'specialty_details':{}})
    assert r.repair is None


def test_specialist_handle_missing_from_display_is_unavailable_to_chair_and_auditor():
    opinion = ImagingAssessment(role='imaging',execution_status='completed',specialty_details={},
                                  assessment=[{'statement':'Dot','p_refs':['P0001']}])
    source = m.SpecialistRun(record=m.RoleExecutionRecord(role='imaging',stage='imaging',
                              execution_status='completed',elapsed_seconds=0), opinion=opinion)
    refs = LocalReferences([source])
    view = refs.specialist_view([source])
    hidden = view[0]['opinion'].pop('assessment')[0]['source_id']
    payload = {'patient_spans':[{'id':'P0001'}],'evidence':[],'upstream_opinions':view}
    for stage in ('orchestrator', 'evidence_auditor'):
        contract = RequestContract(stage, STAGES[stage], refs, payload)
        assert hidden not in contract.specialist and hidden not in contract.audit
        assert view[0]['source_id'] in contract.specialist


def test_named_type_alias_cannot_export_unreviewed_nested_fields():
    from typing_extensions import TypeAliasType
    child = create_model('FutureDetails', __base__=m.ImagingDetails, internal_note=(str, 'private'))
    alias = TypeAliasType('StoredImagingAlias', child)
    future = create_model('FutureImaging', __base__=ImagingAssessment, specialty_details=(alias, ...))
    r = CandidateRecovery('imaging', future, LocalReferences(), {'patient_spans':[], 'evidence':[]})
    assert 'internal_note' not in json.dumps(r.contract.schema.model_json_schema())
    assert r.submit({'limitations':['synthetic'], 'specialty_details':{}}).specialty_details.internal_note == 'private'


@pytest.mark.parametrize('annotation', [dict[str, m.ImagingDetails], tuple[m.ImagingDetails, ...]])
def test_unreviewed_container_blocks_dispatch(annotation):
    future = create_model('FutureImaging', __base__=ImagingAssessment, specialty_details=(annotation, ...))
    with pytest.raises(TypeError, match='Unreviewed model-facing field type'):
        RequestContract('imaging', future, LocalReferences(), {'patient_spans':[], 'evidence':[]})
