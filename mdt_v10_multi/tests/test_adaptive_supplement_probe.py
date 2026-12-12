from types import SimpleNamespace
import json

import pytest
from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import SourceSpan
from mdt_v10_multi.contract import RequestContract
from mdt_v10_multi.fields import HANDOFF, OUTPUT, STAGES
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import Preparation, RoleExecutionRecord
from mdt_v10_multi.recovery import CandidateRecovery, LocalError
from scripts.v10_1_adaptive_supplement_probe import (
    ROLE, _adaptive_specialist, _run_arm, _turn_schema, _validate_turn,
)


def test_adaptive_turn_has_a_scoped_request_contract():
    schema = _turn_schema()
    stage = 'supplement_evidence'
    original_stage = STAGES[stage]
    OUTPUT[schema] = ('evidence_sufficiency', 'assessment', 'queries')
    STAGES[stage] = schema
    try:
        payload = {
            'clinical_as_of': None,
            'knowledge_cutoff': None,
            'patient_spans': [{'id': 'P0001', 'text': 'Synthetic source observation.'}],
            'evidence': [{
                'id': 'E0001', 'source_type': 'guideline', 'title': 'Synthetic guideline',
                'locator': 'section 1', 'excerpt': 'Synthetic evidence passage.', 'content_sha256': 'a' * 64,
            }],
            'role': ROLE,
            'role_task': ROLE,
            'available_providers': ['guideline'],
            'available_guidelines': [{'corpus_id': 'brain_guidelines', 'title': 'Synthetic guideline'}],
            'upstream_isolated_items': [],
            'prepared': {'decision_gaps': []},
            'upstream_opinions': [],
            'retrieval_coverage': {},
        }
        contract = RequestContract(stage, schema, LocalReferences(), payload, focused=True)
        request_schema = contract.schema.model_json_schema()
    finally:
        STAGES[stage] = original_stage
        OUTPUT.pop(schema)

    assert {'evidence_sufficiency', 'assessment', 'queries'} <= set(request_schema['properties'])
    assert not {'run_id', 'execution_id', 'input_sha256'} & set(request_schema['properties'])
    schema_text = str(request_schema)
    assert "'guideline'" in schema_text
    assert "'pubmed'" not in schema_text
    assert "'oncokb'" not in schema_text
    assert 'brain_guidelines' in schema_text


def test_adaptive_contract_restores_the_nested_specialist_assessment():
    schema = _turn_schema()
    stage = 'supplement_evidence'
    original_stage = STAGES[stage]
    OUTPUT[schema] = ('evidence_sufficiency', 'assessment', 'queries')
    HANDOFF[schema] = ('evidence_sufficiency', 'assessment', 'queries')
    STAGES[stage] = schema
    payload = {
        'clinical_as_of': None,
        'knowledge_cutoff': None,
        'patient_spans': [{'id': 'P0001', 'text': 'Synthetic oncology observation.'}],
        'evidence': [],
        'role': ROLE,
        'role_task': ROLE,
        'available_providers': ['guideline'],
        'available_guidelines': [{'corpus_id': 'brain_guidelines', 'title': 'Synthetic guideline'}],
        'upstream_isolated_items': [],
        'prepared': {'decision_gaps': []},
        'upstream_opinions': [],
        'retrieval_coverage': {},
    }

    try:
        contract = RequestContract(stage, schema, LocalReferences(), payload, focused=True)
        wire = contract.schema.model_json_schema()
        assessment_ref = wire['properties']['assessment']['anyOf'][0]['$ref'].rsplit('/', 1)[-1]
        nested_fields = wire['$defs'][assessment_ref]['properties']
        query_schema = wire['properties']['queries']['items']['oneOf']
        provider_literals = {
            wire['$defs'][branch['$ref'].rsplit('/', 1)[-1]]['properties']['provider']['const']
            for branch in query_schema
        }
        corpus_literals = {
            wire['$defs'][wire['$defs'][branch['$ref'].rsplit('/', 1)[-1]]
                          ['properties']['corpus_ids']['items']['$ref'].rsplit('/', 1)[-1]]['const']
            for branch in query_schema
        }

        assert 'applicability' in nested_fields
        assert 'role' not in nested_fields
        assert 'execution_status' not in nested_fields
        assert provider_literals == {'guideline'}
        assert corpus_literals == {'brain_guidelines'}
        with pytest.raises(ValidationError):
            contract.schema.model_validate({
                'evidence_sufficiency': 'need_targeted_source',
                'assessment': None,
                'queries': [{
                    'query': 'synthetic query', 'provider': 'guideline',
                    'corpus_ids': ['unlisted_corpus'],
                }],
            })

        recovery = CandidateRecovery(
            stage, schema, LocalReferences(), payload, focused=True,
            validate=lambda turn: _validate_turn(
                turn,
                run=SimpleNamespace(spans=[SimpleNamespace(id='P0001')], retrieval=SimpleNamespace(
                    validate_queries=lambda *_args: None,
                    view=lambda *_args: [],
                )),
                catalog=payload['available_guidelines'], providers=['guideline'],
                validate_opinion=lambda opinion: opinion,
            ),
        )
        result = recovery.submit({
            'evidence_sufficiency': 'sufficient',
            'assessment': {
                'applicability': 'applicable',
                'assessment': [{'statement': 'Synthetic sourced judgment.', 'p_refs': ['P0001']}],
                'specialty_details': {},
            },
            'queries': [],
        }, last=True)
    finally:
        STAGES[stage] = original_stage
        OUTPUT.pop(schema)
        HANDOFF.pop(schema)

    assert result.assessment.role == ROLE
    assert result.assessment.execution_status == 'completed'


def _candidate_recovery(payload):
    schema = _turn_schema()
    stage = 'supplement_evidence'
    OUTPUT[schema] = ('evidence_sufficiency', 'assessment', 'queries')
    HANDOFF[schema] = ('evidence_sufficiency', 'assessment', 'queries')
    original_stage = STAGES[stage]
    STAGES[stage] = schema
    recovery = CandidateRecovery(stage, schema, LocalReferences(), payload, focused=True)
    return recovery, schema, original_stage


def _clear_adaptive_registration(schema, original_stage):
    STAGES['supplement_evidence'] = original_stage
    OUTPUT.pop(schema)
    HANDOFF.pop(schema)


def test_adaptive_assessment_still_requires_focused_oncology_judgment():
    from mdt_v10_multi.pipeline import specialist_validator

    payload = {
        'patient_spans': [{'id': 'P0001', 'text': 'Synthetic oncology observation.'}],
        'evidence': [], 'role_task': ROLE,
        'available_guidelines': [{'corpus_id': 'synthetic', 'title': 'Synthetic guideline'}],
        'available_providers': ['guideline'],
    }
    recovery, schema, original_stage = _candidate_recovery(payload)
    recovery.validate = lambda turn: _validate_turn(
        turn, run=SimpleNamespace(spans=[SimpleNamespace(id='P0001')], retrieval=SimpleNamespace(
            validate_queries=lambda *_args: None, view=lambda *_args: [],
        )), catalog=payload['available_guidelines'], providers=['guideline'],
        validate_opinion=specialist_validator(ROLE, (), []),
    )

    try:
        with pytest.raises(OutputValidationError, match='source-linked clinical judgment'):
            recovery.submit({
                'evidence_sufficiency': 'sufficient',
                'assessment': {
                    'applicability': 'applicable', 'assessment': [],
                    'limitations': ['The source does not include a documented oncology assessment.'],
                    'specialty_details': {},
                },
                'queries': [],
            }, last=True)
    finally:
        _clear_adaptive_registration(schema, original_stage)


def test_adaptive_assessment_does_not_bypass_treatment_date_source_checks():
    from mdt_v10_multi.pipeline import specialist_validator

    payload = {
        'patient_spans': [{'id': 'P0001', 'text': 'Drug A administered on 2024-01-03.'}],
        'evidence': [], 'role_task': ROLE,
        'available_guidelines': [{'corpus_id': 'synthetic', 'title': 'Synthetic guideline'}],
        'available_providers': ['guideline'],
    }
    recovery, schema, original_stage = _candidate_recovery(payload)
    recovery.validate = lambda turn: _validate_turn(
        turn, run=SimpleNamespace(spans=[SimpleNamespace(id='P0001')], retrieval=SimpleNamespace(
            validate_queries=lambda *_args: None, view=lambda *_args: [],
        )), catalog=payload['available_guidelines'], providers=['guideline'],
        validate_opinion=specialist_validator(ROLE, (), []),
    )

    try:
        with pytest.raises(LocalError, match='administration dates as written'):
            recovery.submit({
                'evidence_sufficiency': 'sufficient',
                'assessment': {
                    'applicability': 'applicable',
                    'assessment': [{'statement': 'Prior therapy was administered.', 'p_refs': ['P0001']}],
                    'specialty_details': {'episodes': [{
                        'treatment_line': 'Prior therapy',
                        'components': [{'name': 'Drug A'}],
                        'administration_dates_as_reported': ['2024-01-04'],
                        'p_refs': ['P0001'],
                    }]},
                },
                'queries': [],
            })
    finally:
        _clear_adaptive_registration(schema, original_stage)


def test_adaptive_probe_uses_standard_specialist_when_no_provider_is_available(tmp_path):
    class Retrieval:
        def view(self, _role, _upstream):
            return []

        def coverage(self, _role):
            return {}

    class Run:
        def __init__(self):
            self.run_dir = tmp_path
            self.retrieval = Retrieval()
            self.specialists = []

        def context(self, *, evidence):
            return {'patient_spans': [], 'evidence': evidence}

        def non_specialist_isolations(self):
            return []

        def specialist(self, role, _prepared, _upstream):
            self.specialists.append(SimpleNamespace(
                record=RoleExecutionRecord(
                    role=role, stage=role, execution_status='completed', elapsed_seconds=1,
                    output_sha256='a' * 64, candidate_integrity='full',
                ),
                opinion=None,
            ))

    run = Run()
    result = _adaptive_specialist(run, Preparation(), [])

    assert result['decision'] == 'no_provider_standard_specialist'
    assert result['record'].role == ROLE
    assert len(run.specialists) == 1


def test_adaptive_turn_validates_visible_patient_and_provider_scope():
    class Retrieval:
        def validate_queries(self, _queries, _catalog):
            return None

        def view(self, _role, _upstream):
            return [SimpleNamespace(id='E0001')]

    run = SimpleNamespace(
        retrieval=Retrieval(),
        spans=[SimpleNamespace(id='P0001')],
    )
    catalog = [{'corpus_id': 'brain_guidelines', 'title': 'Synthetic guideline'}]
    schema = _turn_schema()
    turn = schema.model_validate({
        'evidence_sufficiency': 'need_targeted_source',
        'assessment': None,
        'queries': [{
            'query': 'brain metastases stereotactic radiation indications',
            'provider': 'guideline',
            'corpus_ids': ['brain_guidelines'],
            'p_refs': ['P0001'],
        }],
    })

    checked = _validate_turn(
        turn, run=run, catalog=catalog, providers=['guideline'], validate_opinion=lambda value: value,
    )
    assert checked.evidence_sufficiency == 'need_targeted_source'

    with pytest.raises(OutputValidationError, match='available to this specialist'):
        _validate_turn(
            turn, run=run, catalog=catalog, providers=[], validate_opinion=lambda value: value,
        )


def test_adaptive_turn_rejects_unscoped_patient_reference():
    class Retrieval:
        def validate_queries(self, _queries, _catalog):
            return None

        def view(self, _role, _upstream):
            return [SimpleNamespace(id='E0001')]

    run = SimpleNamespace(retrieval=Retrieval(), spans=[SimpleNamespace(id='P0001')])
    turn = _turn_schema().model_validate({
        'evidence_sufficiency': 'need_targeted_source',
        'assessment': None,
        'queries': [{
            'query': 'brain metastases systemic therapy',
            'provider': 'guideline',
            'corpus_ids': ['brain_guidelines'],
            'p_refs': ['P9999'],
        }],
    })

    with pytest.raises(OutputValidationError):
        _validate_turn(
            turn, run=run, catalog=[{'corpus_id': 'brain_guidelines', 'title': 'Synthetic guideline'}],
            providers=['guideline'], validate_opinion=lambda value: value,
        )


def test_failed_arm_receipt_keeps_run_identity_and_partial_stage_records(tmp_path, monkeypatch):
    class Retrieval:
        records = []
        catalog = [{'corpus_id': 'brain_guidelines', 'title': 'Synthetic guideline'}]

        def view(self, _role, _upstream):
            return [SimpleNamespace(id='E0001', content_sha256='b' * 64)]

        def load_catalog(self):
            return self.catalog

        def coverage(self, _role):
            return {}

        class Registry:
            items = []

        registry = Registry()

    class Run:
        def __init__(self):
            self.run_dir = tmp_path / 'run-id'
            self.run_dir.mkdir()
            self.retrieval = Retrieval()
            self.config = SimpleNamespace(external_tools=[], guideline_manifest=str(guideline_manifest))
            self.budget = SimpleNamespace(calls=[], tool_operations=[])
            self.input_sha256 = 'a' * 64
            self.spans = [SourceSpan(id='P0001', text='Synthetic source.', start=0, end=17)]
            self.stages = [RoleExecutionRecord(
                role=ROLE, stage='supplement_evidence', execution_status='completed',
                elapsed_seconds=1, output_sha256='c' * 64, candidate_integrity='full',
            )]

        def write(self, _path, value):
            self.saved_receipt = value

        def checkpoint(self, _status):
            self.checkpoint_written = True

    guideline_manifest = tmp_path / 'guidelines.json'
    guideline_manifest.write_text('{}', encoding='utf-8')
    run = Run()

    class Archive:
        execution = {'run_id': 'source-run', 'commit': 'source-commit'}

    monkeypatch.setattr('scripts.v10_1_adaptive_supplement_probe._create_run',
                        lambda *_args: run)
    monkeypatch.setattr('scripts.v10_1_adaptive_supplement_probe._adaptive_specialist',
                        lambda *_args: (_ for _ in ()).throw(RuntimeError('private error')))
    record = RoleExecutionRecord(
        role='prepare', stage='prepare', execution_status='completed', elapsed_seconds=1,
        output_sha256='d' * 64, candidate_integrity='full',
    )
    snapshot = (Archive(), b'patient', SimpleNamespace(), [], [], [])

    receipt = _run_arm(tmp_path / 'source-run', tmp_path / 'arm', snapshot, arm='adaptive_specialist')

    assert receipt['status'] == 'partial'
    assert receipt['run_id'] == 'run-id'
    assert receipt['run_dir'] == str(run.run_dir)
    assert receipt['stage_records'][0]['stage'] == 'supplement_evidence'
    assert receipt['error_type'] == 'RuntimeError'
    assert run.checkpoint_written
    assert 'private error' not in json.dumps(receipt)
