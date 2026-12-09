import json

import httpx
import pytest

from mdt_v10_multi.budget import MultiConfig, StageBoyue
from scripts import v10_1_synthetic_provider_smoke as smoke
from test_transport import Gateway, returned


def valid_probe_result(body):
    name = body['tools'][0]['function']['name'].rsplit('_', 1)[0]
    ctx = json.JSONDecoder().raw_decode(body['messages'][1]['content'])[0]
    observation = {'statement':'The synthetic card is lilac.','p_refs':['P0001'],'e_refs':['E0001']}
    action = {'action':'Read the lilac card.','rationale':'Check the colour.','kind':'testing','intent':'consider',
              'action_key':'read_card','p_refs':['P0001']}
    if name in {'MDTDraft', 'ChairDraft'}:
        target = ctx['upstream_opinions'][0]['opinion']['assessment'][0]['source_id']
        return {'current_status':[observation], 'actions':[action], 'no_action_reason':None,
                'sequence':[dict(observation,action_refs=['read_card'])],
                'specialist_dispositions':[dict(observation,statement='Adopt the lilac imaging assessment.',
                                                 target=target,disposition='adopt')]}
    if name == 'DraftRevision':
        target = ctx['draft_to_revise']['actions'][0]['target_id']
        return {'actions':[{'target_id':target, 'replacement':dict(action, action_key='read_lilac'),
                            'reason':'correct colour', 'finding_ids':['F001']}]}
    if name == 'AuditorOutput':
        return {'findings':[{'severity':'minor','category':'patient_fact','target':'A1','description':'wrong colour',
                             'required_change':'use lilac','repairable_with_current_sources':True,'p_refs':['P0001']}]}
    if name == 'ReReviewOutput':
        return {'findings':[], 'resolved_finding_ids':['F001']}
    if name == 'Preparation':
        return {'evidence_tasks':[{'role':'shared','query':'colour','provider':'guideline','corpus_ids':['swatch-index'],
                                     'p_refs':['P0001']}]}
    if name == 'FieldCorrections':
        return {'edit_1': {'target': 'RX001', 'status': 'unreviewed',
                           'assessment': 'The mint token needs review.', 'p_refs': ['P0003']}}
    details = {}
    if name == 'PharmacyAssessment':
        details = {'checks':[{'target':'RX001','status':'unreviewed','assessment':'Assess the imaginary token reconciliation.','p_refs':['P0003']}]}
    return {'assessment':[observation], 'specialty_details':details}


@pytest.mark.parametrize('retry', [False, True])
def test_boyue_campaign_has_one_shared_nonresetting_cap(tmp_path, monkeypatch, retry):
    settings = MultiConfig(api_base='https://' + smoke.HOST + '/v1', budget_mode='bounded', external_tools=[], reasoning_effort='low',
                 max_model_requests=8,max_transport_retries=1,max_output_tokens=512,max_total_output_tokens=4096,
                 max_tool_calls=0,max_http_calls=0,chair_interface='legacy')
    def handle(req, body, n):
        assert body['max_tokens'] == 512 and smoke.MARKER in body['messages'][0]['content']
        if retry and n == 1:
            raise httpx.ReadTimeout('synthetic')
        return returned(body, valid_probe_result(body))
    gateway = Gateway(monkeypatch, handle)
    directory = tmp_path / 'campaign'
    result = smoke.campaign(directory, settings, StageBoyue(settings, api_key='never-print-secret'))
    assert len(gateway.requests) == result['requests'] == 8
    assert result['observed_usage']['transport_retries'] == int(retry) and result['observed_usage']['tool_calls'] == 0
    assert all(r['status'] == 'VERIFIED' for r in result['probes'][:7]), [
        (r['probe'], r['status'], r.get('error_type')) for r in result['probes']]
    assert result['probes'][7]['status'] == ('NOT RUN' if retry else 'VERIFIED')
    assert 'never-print-secret' not in (directory / 'receipt.json').read_text()
    with pytest.raises(FileExistsError):
        smoke.campaign(directory, settings, StageBoyue(settings, api_key='never-print-secret'))
    assert len(gateway.requests) == 8


def test_synthetic_error_receipt_redaction():
    body = b'{"error":{"code":"invalid_schema","param":"tools.0","details":{"api_key":"x","url":"https://u:p@example.invalid/?secret=yes","text":"Bearer private"}}}'
    err = smoke.redact_error(body, 'another-fixture-key')['error']
    assert err == {'code':'invalid_schema', 'param':'tools.0',
                   'details':{'api_key':'[REDACTED]','url':'[URL]','text':'[REDACTED]'}}


def smoke_settings(**changes):
    limits = dict(api_base='https://' + smoke.HOST + '/v1', budget_mode='bounded', external_tools=[], max_model_requests=8,
                  max_transport_retries=1, max_output_tokens=512, max_total_output_tokens=4096,
                  max_tool_calls=0, max_http_calls=0)
    return MultiConfig(**{**limits, **changes})


@pytest.mark.parametrize('changes', [{'max_model_requests':9}, {'max_output_tokens':513}, {'budget_mode':'observe'}])
def test_campaign_rejects_unbounded_settings_before_first_dispatch(tmp_path, monkeypatch, changes):
    settings = smoke_settings(**changes)
    gateway = Gateway(monkeypatch, lambda *_: pytest.fail('unauthorized POST'))
    report = smoke.campaign(tmp_path / 'receipts', settings, StageBoyue(settings, api_key='fixture-key'))
    assert report['status'] == 'NOT RUN' and report['requests'] == len(gateway.requests) == 0


def test_explicit_gateway_schema_rejection_and_truncated_unknown_error(tmp_path, monkeypatch):
    settings = smoke_settings()
    def reject(req, body, n):
        if n == 1:
            return httpx.Response(422, json={'error':{'code':'invalid_schema','param':'tools.0.function.parameters',
                                                   'Authorization':'Bearer internal'}})
        if n == 2:
            return httpx.Response(400, content=b'?' * 70000)
        return httpx.Response(401)
    gateway = Gateway(monkeypatch, reject)
    report = smoke.campaign(tmp_path / 'receipts', settings, StageBoyue(settings, api_key='fixture-key'))
    a, b, c = report['probes'][:3]
    assert report['requests'] == len(gateway.requests) == 3
    assert a['schema_accepted'] is False and a['http_errors'][0]['body']['error']['Authorization'] == '[REDACTED]'
    assert b['schema_accepted'] is None and b['http_errors'][0]['truncated']
    assert len(b['http_errors'][0]['body']['text']) == 65536
    assert c['schema_accepted'] is None and not c['function_completed']


def test_duplicate_audit_confirmation_fails_component_validation_and_preserves_source(tmp_path, monkeypatch):
    settings = smoke_settings()
    def duplicate(req, body, n):
        raw = valid_probe_result(body)
        if body['tools'][0]['function']['name'].startswith('AuditorOutput_'):
            raw['confirmed_pharmacy_actions'] = ['A1', 'A1']
        return returned(body, raw)
    Gateway(monkeypatch, duplicate)
    dest = tmp_path / 'receipts'
    results = smoke.campaign(dest, settings, StageBoyue(settings, api_key='fixture-key'))
    audit, = [p for p in results['probes'] if p['probe'] == 'auditor']
    assert audit['function_completed'] and audit['json_object'] and not audit['runtime_valid'] and not audit['reference_bound']
    row = json.loads((dest / 'private' / results['run_id'] / 'probes/auditor/producer.private.json').read_bytes())
    assert row['logical_request_id'] == audit['logical_request_id']
    assert row['validation'][-1]['status'] == 'rejected' and row['provider_outputs'][0]['wire_arguments']


@pytest.mark.parametrize('probe_name,mutation', [
    ('revision', {'no_action_reason_finding_ids':['F001']}),
    ('pharmacy_rx', {'applicability':'not_applicable', 'limitations':['Synthetic.'], 'specialty_details':{}}),
])
def test_component_uses_production_stage_admission(tmp_path, monkeypatch, probe_name, mutation):
    from mdt_v10_multi.pipeline import Run
    settings = smoke_settings()
    run = Run(settings, tmp_path, StageBoyue(settings, api_key='fixture-key'), input_bytes=smoke.SOURCE,
              clinical_as_of=None, knowledge_cutoff=None)
    probe = next(p for p in smoke.probes(run) if p.name == probe_name)
    gateway = Gateway(monkeypatch, lambda req, body, n: returned(body, {**valid_probe_result(body), **mutation}))
    row = smoke.execute_probe(run, probe)
    assert len(gateway.requests) == 1 and row['function_completed'] and row['json_object']
    assert not row['runtime_valid'] and not row['reference_bound']
