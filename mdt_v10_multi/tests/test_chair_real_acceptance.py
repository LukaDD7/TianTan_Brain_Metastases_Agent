"""Offline acceptance checks using production dispatch, binding, audit and finalization."""
import json
from functools import partial

import httpx
import pytest

from mdt_v10 import http
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.models import ClinicalRoles, Preparation, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun
from mdt_v10_multi.pipeline import Run
from mdt_v10_multi.safety import assess_chair_readiness
from scripts.v10_1_chair_real_acceptance import (
    CLINICAL_REVIEW, CONTENT_CHECKS, EXPECTED_MISSING, evaluate_chair, with_content_review,
)
from workflow_gateway import FIXTURES, envelope


def _component(tmp_path, monkeypatch, *, statement='The reports document interval intracranial change.',
               rewrite_response=lambda response: response):
    settings = MultiConfig(api_base='https://workflow.invalid/v1', external_tools=[],
                           chair_interface='semantic', max_transport_retries=0)
    provider = StageBoyue(settings, api_key='offline-placeholder')
    run = Run(settings, tmp_path, provider, input_bytes=(FIXTURES / 'patient.txt').read_bytes(),
              clinical_as_of='2031-04-04', knowledge_cutoff='2031-04-04')
    run.llm.generate = partial(run.llm.generate, allow_structure_retry=False)
    run.skip('prepare', 'prepare', 'Synthetic component fixture')
    for role in ClinicalRoles:
        present = role not in EXPECTED_MISSING
        record = RoleExecutionRecord(role=role, stage=role, execution_status='completed' if present else 'failed',
                                     elapsed_seconds=0, candidate_integrity='full' if present else None)
        opinion = None
        if present:
            opinion = SPECIALTY_MODELS[role](role=role, execution_status='completed', specialty_details={},
                                             limitations=['Engineering-only synthetic role receipt.'])
        run.specialists.append(SpecialistRun(record=record, opinion=opinion))
    run.chair_readiness = assess_chair_readiness(run.specialists, *run.pharmacy_coverage())
    run.synthesis_mode = 'provisional'
    captured = {}

    def request(method, url, *, json: dict, **kwargs):
        assert method == 'POST' and url.startswith('https://workflow.invalid/')
        if run.active_stage == 'evidence_auditor':
            return envelope(json, {'findings': []}, 2)
        assert run.active_stage == 'orchestrator'
        captured['body'] = json
        return rewrite_response(envelope(json, {'overall_assessment': {'statement': statement}, 'specialist_dispositions': [],
                               'actions': [{'action_key': 'review_images', 'action': 'Review existing scan images',
                                            'rationale': 'Compare the reported interval anatomical changes.',
                                            'kind': 'testing', 'intent': 'consider'}],
                               'unresolved_issues': [], 'no_action_reason': None}, 1))

    monkeypatch.setattr(http, 'request', request)
    prepared = Preparation()
    draft = run.chair(prepared)
    body = captured['body']
    result = run.finalize(prepared, draft, None)
    return run, prepared, {'body': body, 'reply': run.provider.responses[0], 'draft': draft,
                           'context': {'payload': json.loads(body['messages'][1]['content'])},
                           'run': run, 'call': run.budget.calls[0],
                           'observed_accepted': [row['status'] for row in run.llm.candidates] == ['accepted'],
                           'report': result.report}


def test_schema_and_binding_pass_without_certifying_content_or_review(tmp_path, monkeypatch):
    _run, _prepared, inputs = _component(tmp_path, monkeypatch)
    result = evaluate_chair(**inputs)

    assert all(result[level]['pass'] for level in ('L1', 'L2', 'L3', 'L4', 'L10'))
    assert {result[level]['status'] for level in CONTENT_CHECKS} == {'UNKNOWN'}
    assert result['L9']['full_source_handoff'] and result['L9']['status'] == 'NOT RUN'
    assert not result['component_pass'] and result['clinical_correctness'] == CLINICAL_REVIEW

    checks = {name: {'status': 'FAIL', 'observation': 'The mock draft omits the decision detail.', 'output_paths': []}
              for group in CONTENT_CHECKS.values() for name in group}
    review = with_content_review(result, inputs['draft'], checks, reviewer='Synthetic regression fixture')
    assert review['chair_content_status'] == 'FAIL'
    assert not review['component_pass']
    checks['intracranial_state'].update(status='PASS', output_paths=['actions/7'])
    with pytest.raises(ValueError, match='unavailable output path'):
        with_content_review(result, inputs['draft'], checks, reviewer='Synthetic regression fixture')


def test_legally_shaped_degenerate_narrative_fails_acceptance(tmp_path, monkeypatch):
    _run, _prepared, inputs = _component(tmp_path, monkeypatch, statement='终')
    evaluation = evaluate_chair(**inputs)

    assert evaluation['L1']['pass'] and evaluation['L2']['pass']
    assert not evaluation['L3']['pass'] and evaluation['L4']['status'] == 'FAIL'
    assert evaluation['L9']['status'] == 'NOT RUN'
    assert evaluation['L10']['provisional_delivery']


@pytest.mark.parametrize('representation', ('arguments_string', 'arguments_object', 'envelope'))
def test_ambiguous_raw_json_cannot_bind(tmp_path, monkeypatch, representation):
    def rewrite(response):
        body = response.json()
        function = body['choices'][0]['message']['tool_calls'][0]['function']
        arguments = function['arguments'].replace('"statement":', '"statement":"Conflicting value","statement":', 1)
        if representation == 'arguments_string':
            function['arguments'] = arguments
            return httpx.Response(200, json=body)
        if representation == 'arguments_object':
            function['arguments'] = 'synthetic-argument-marker'
            raw = json.dumps(body).replace('"synthetic-argument-marker"', arguments, 1)
        else:
            raw = '{"id":"other-completion",' + response.text[1:]
        return httpx.Response(200, content=raw.encode())

    run, _prepared, inputs = _component(tmp_path, monkeypatch, rewrite_response=rewrite)
    evaluation = evaluate_chair(**inputs)
    assert inputs['draft'] is None
    assert all(row['status'] != 'accepted' for row in run.llm.candidates)
    assert all(evaluation[level]['status'] == 'FAIL' for level in ('L2', 'L3'))
    assert evaluation['L1']['pass'] == (representation == 'arguments_string')
    assert (inputs['call'].input_tokens is not None) == (representation == 'arguments_string')
    assert evaluation['L10']['provisional_delivery']


def test_review_requires_current_run_record_and_draft(tmp_path, monkeypatch):
    run, prepared, inputs = _component(tmp_path, monkeypatch)
    review = run.audit(inputs['draft'])
    inputs['report'] = run.finalize(prepared, inputs['draft'], review).report
    result = evaluate_chair(**inputs, review=review)

    assert result['L9']['pass'] and result['L9']['same_run_review_paired']
    assert result['L10']['pass'] and inputs['report'].decision is not None
    mismatched = review.model_copy(update={'run_id': 'an-older-run'})
    result = evaluate_chair(**inputs, review=mismatched)
    assert result['L9']['status'] == 'FAIL' and not result['L9']['same_run_review_paired']
