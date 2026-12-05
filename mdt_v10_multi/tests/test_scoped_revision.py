import json
from copy import deepcopy

import httpx
import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from mdt_v10.llm import OutputValidationError
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import AuditFinding, AuditorOutput, DraftRevision, MDTDraft
from mdt_v10_multi.pipeline import digest
from mdt_v10_multi.recovery import CandidateRecovery
from mdt_v10_multi.scoped_revision import ScopedActionRevision
from scripts import v10_1_revision_closure as closure
from workflow_gateway import envelope


HISTORY = closure.archive.ROOT / 'workspace/traces/v10_1_mdt_workflow_closure_tXr2lS'


def action_replacements():
    return {'actions': {binding.action_id: {
        'prerequisites': [name for name, _ in binding.prerequisites],
        'rationale': [binding.rationale_options[0].key],
        'p_refs': list(binding.p_refs), 'e_refs': list(binding.e_refs),
    } for binding in closure.BINDINGS}}


@pytest.mark.parametrize("field,reference", [("p_refs", "P0001"), ("e_refs", "E0001")])
def test_reference_duplicates_fail_wire_and_runtime(field, reference):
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
    with pytest.raises(OutputValidationError, match="duplicate"):
        recovery.submit(answer)
    answer["findings"][0][field].pop()
    assert validator.is_valid(answer)
    assert recovery.submit(answer).findings[0].target == "current_status/0"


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
