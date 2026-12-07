"""Fixed synthetic component probes for the authorized Boyue endpoint. No clinical tool dispatch."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

from mdt_v10.llm import LLMCallError
from mdt_v10.models import EvidenceItem
from mdt_v10.pipeline import atomic_write_text
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.decision import apply_revision
from mdt_v10_multi.fields import STAGES
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import (AuditFinding, ChairDraft, DrugComponent, ImagingAssessment, MDTDraft, ReviewRecord,
                                  RoleExecutionRecord, SpecialistRun)
from mdt_v10_multi.pharmacy import PharmacyTarget, complete_checks
from mdt_v10_multi.pipeline import Run, digest, specialist_validator, stage_prompt
from mdt_v10_multi.recovery import CandidateRecovery, LocalError

MARKER = 'SYNTHETIC_TEST_ONLY'
HOST = 'apicz.boyuerichdata.com'
SOURCE = (f'{MARKER}. Synthetic Patient A visits a fictional colour-card clinic. Imaging card shows a lilac circle.\n'
          'Invented pathology slide carries a cobalt triangle stamp.\n'
          'Mock medication record lists one paper token of imaginary Lumenmint.\n').encode()
INSTRUCTION = (f'{MARKER}. This is a software interface exercise using fictional objects. '
               'Return one concise tool call, using only supplied references. Omit optional empty fields. ')
CAP = 8


@dataclass
class Probe:
    name: str
    recovery: CandidateRecovery
    prompt: str
    verify_binding: Callable[[object], bool]
    patch: bool = False


def probes(run):
    # All scenarios are independent. No model answer from another probe is used as a source.
    excerpt = 'The fictional swatch book names the lilac circle.'
    run.evidence = [EvidenceItem(id='E0001', source_type='paper', title=MARKER + ' Imaginary swatch book',
                                locator='fictional card one', excerpt=excerpt, retrieved_at='2091-01-01',
                                content_sha256=hashlib.sha256(excerpt.encode()).hexdigest())]
    ctx = run.context()
    observation = dict(statement='A lilac circle is printed on the card.', p_refs=['P0001'])
    opinion = ImagingAssessment(role='imaging', execution_status='completed', assessment=[observation], specialty_details={})
    specialists = [SpecialistRun(record=RoleExecutionRecord(role='imaging', stage='imaging', execution_status='completed',
                                                            elapsed_seconds=0), opinion=opinion)]
    target = PharmacyTarget(id='synthetic-local-mint', kind='actual_medication', context='Fictional paper token',
                            p_refs=['P0003'], components=[DrugComponent(name='Lumenmint')])
    archived = MDTDraft.model_validate({'current_status':[observation], 'actions':[{
        'action_id':'A1', 'action':'Read the blank card.', 'rationale':'Check the printed colour.',
        'kind':'testing','intent':'consider','p_refs':['P0001']}],
        'sequence':[{'statement':'Read the card first.', 'p_refs':['P0001'], 'action_ids':['A1']}]})
    note = AuditFinding(severity='minor', category='patient_fact', target='actions/0', description='Blank is inaccurate.',
                        p_refs=['P0001'], required_change='Replace blank with lilac.', repairable_with_current_sources=True)

    def probe(name, stage, refs, extra, task, binding, *, validate=None):
        payload = {**ctx, **extra}
        schema = ChairDraft if stage == 'orchestrator' and run.config.chair_interface == 'legacy' else STAGES[stage]
        recovery = CandidateRecovery(stage, schema, refs, payload, validate=validate)
        return Probe(name, recovery, stage_prompt(INSTRUCTION + task, payload, stage), binding)

    yield probe('specialist', 'imaging', LocalReferences(), {},
                'Give one assessment about the lilac circle citing the imaging card and the fictional swatch book. '
                'Include an empty specialty_details object.',
                lambda result: any('P0001' in a.p_refs and 'E0001' in a.e_refs for a in result.assessment),
                validate=specialist_validator('imaging', (), run.evidence))
    rx = LocalReferences(pharmacy=[target])
    rx_view = {'pharmacy_targets':rx.pharmacy_view([target])}
    def validate_delta(output):
        output.checks = complete_checks(output.checks, [target], {item.id:item for item in run.evidence})
        return output
    yield probe('pharmacy_rx', 'oncology_pharmacy', rx, rx_view,
                'Give one short assessment of the paper token with its patient source. '
                'In specialty_details.checks give one unreviewed check for the supplied RX target citing the token source.',
                lambda r: any(c.target == target.id and 'P0003' in c.p_refs for c in r.specialty_details.checks),
                validate=specialist_validator('oncology_pharmacy', [target], run.evidence))
    chair = LocalReferences(specialists)
    yield probe('chair_action_sequence', 'orchestrator', chair, {'upstream_opinions':chair.specialist_view(specialists)},
                'Report current_status with a patient reference. Propose one testing action to read the lilac card, '
                'using action_key read_card. Link a one-step sequence to that key. Adopt the specific imaging '
                'assessment in specialist_dispositions using its attached source_id. Cite the imaging card. '
                'Set no_action_reason to null because an action is present.',
                lambda d: bool(len(d.actions) == 1 and d.actions[0].action_id == 'A1'
                               and any(s.action_ids == ['A1'] for s in d.sequence)
                               and any(s.target == 'specialists/imaging/assessment/0' for s in d.specialist_dispositions)),
                validate=run.chair_validator(specialists, (), ()))
    edit = LocalReferences(draft=archived, revision=True)
    yield probe('revision', 'revise', edit, {'draft_to_revise':edit.draft_view(archived), 'findings':edit.findings_view([note])},
                'Edit only the single original action. Use its target_id, cite the original finding_id, and replace '
                'blank with lilac in the action. Use action_key read_lilac in the replacement. Preserve the sequence.',
                lambda r: bool(len(r.actions) == 1 and r.actions[0].index == 0 and r.actions[0].finding_indices == [0]
                               and r.actions[0].replacement and r.actions[0].replacement.action_id == 'A1'
                               and 'lilac' in r.actions[0].replacement.action.lower()
                               and apply_revision(archived, r).sequence == archived.sequence),
                validate=run.chair_validator((), (), (), original=archived, findings=[note]))
    audit = LocalReferences(draft=archived)
    yield probe('auditor', 'evidence_auditor', audit, {'draft':audit.draft_view(archived)},
                'Report one minor patient_fact finding on the action whose blank card conflicts with the imaging '
                'source. Use the target attached to that action and cite its source. Request changing blank to lilac.',
                lambda r: any(f.target == 'actions/0' and 'P0001' in f.p_refs for f in r.findings),
                validate=run.audit_inputs(archived)[2])
    patch = probe('field_repair', 'pharmacy_delta', rx, rx_view,
                  'Reassess the supplied mint-token target. In the replacement check, report "The mint token needs review." '
                  'as unreviewed and cite the token source.',
                  lambda r: len(r.checks) == 1 and r.checks[0].target == target.id
                  and r.checks[0].status == 'unreviewed' and r.checks[0].p_refs == ['P0003'],
                  validate=validate_delta)
    bad = {'checks':[{'target':'RX999','assessment':'Keep the mint observation.','status':'unreviewed','p_refs':['P0003']}]}
    try:
        patch.recovery.submit(bad)
    except LocalError:
        if [i.path for i in patch.recovery.repair.issues] != [('checks', 0)]:
            raise ValueError('unexpected synthetic correction scope')
    else:
        raise ValueError('synthetic invalid candidate was accepted')
    patch.prompt = patch.recovery.repair.prompt(patch.prompt)
    patch.patch = True
    yield patch
    catalog = [{'corpus_id':'swatch-index', 'title':MARKER + ' swatches'}]
    yield probe('discriminated_union', 'prepare', LocalReferences(), {'available_guidelines':catalog},
                'Plan one guideline task for role shared using corpus swatch-index about printed colours. '
                'Cite the imaging card. This is a fictional catalog. No tool will execute.',
                lambda r: any(t.provider == 'guideline' and t.corpus_ids == ['swatch-index']
                              and 'P0001' in t.p_refs for t in r.evidence_tasks),
                validate=lambda r: run.retrieval.validate_preparation(r, visible_catalog=catalog))
    updated = archived.model_copy(deep=True)
    updated.actions[0].action = 'Read the lilac card.'
    prior = LocalReferences(draft=archived, prior=True)
    current = LocalReferences(draft=updated)
    prior_fixture = ReviewRecord(draft_sha256=digest(archived), findings=[note], execution=RoleExecutionRecord(
        role='evidence_auditor', stage='evidence_auditor', execution_status='completed', elapsed_seconds=0))
    yield probe('re_review', 're_review', current, {'draft':current.draft_view(updated), 'prior_draft':prior.draft_view(archived),
                'prior_findings':prior.findings_view([note])},
                'The original blank-card issue has been corrected. Return no new findings and resolve that original finding.',
                lambda r: r.findings == [] and r.resolved_prior_findings == [0],
                validate=run.audit_inputs(updated, initial=archived, prior=prior_fixture)[2])


def redact_error(raw, credential):
    """Keep the structure of a synthetic schema rejection, withholding credentials and network locations."""
    def scrub(value):
        if isinstance(value, dict):
            return {scrub(str(k)): ('[REDACTED]' if re.search(r'authorization|credential|cookie|secret|api.?key|'
                    r'(^|_)token$|password|headers|proxy', str(k), re.I) else scrub(v)) for k,v in value.items()}
        if isinstance(value, list):
            return [scrub(v) for v in value]
        if isinstance(value, str):
            if credential:
                value = value.replace(credential, '[REDACTED]')
            value = re.sub(r'(?:https?|socks5h?)://[^\s"<>]+', '[URL]', value, flags=re.I)
            return re.sub(r'\b(?:Bearer\s+\S+|sk-[A-Za-z0-9_-]+)', '[REDACTED]', value, flags=re.I)
        return value
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeError):
        data = {'text':raw.decode('utf-8',errors='replace')}
    return scrub(data)


def execute_probe(run, p):
    provider, ledger, llm = run.provider, run.budget, run.llm
    recovery = p.recovery
    stage = recovery.stage
    schema = recovery.repair.schema if p.patch else recovery.contract.schema
    provider.stage = stage
    role = {'revise':'orchestrator','re_review':'evidence_auditor','pharmacy_delta':'oncology_pharmacy'}.get(stage,stage)
    ledger.start_stage(stage, provider._parameters(schema), (), role=role)
    if p.patch:
        ledger.operation = 'field_repair'
    run.active_stage = stage
    errors = []
    def capture(code, body, *, truncated):
        errors.append({'http_status':code, 'body':redact_error(body,provider.api_key), 'truncated':truncated})
    provider.synthetic_error_capture = capture
    first_call = len(ledger.calls)
    first_reply = run._response_start = len(provider.responses)
    started = time.monotonic()
    value, error = None, None
    try:
        if p.patch:
            def merge(answer):
                return recovery.submit(answer.model_dump(mode='json'), repair=recovery.repair, last=True)
            value = llm.generate(stage=stage, response_model=schema, prompt=p.prompt, validate_output=merge, allow_structure_retry=False)
        else:
            value = llm.generate(stage=stage, response_model=schema, prompt=p.prompt, recovery=recovery, allow_structure_retry=False)
    except LLMCallError as exc:
        error = type(exc).__name__
    finally:
        provider.synthetic_error_capture = None
    calls = ledger.calls[first_call:]
    if not calls:
        return {'probe':p.name, 'status':'NOT RUN', 'requests':0, 'error':error}
    call, = calls
    attempts = call.transport_attempts
    replies = provider.responses[first_reply:]
    run.write(f'probes/{p.name}/producer.private.json', {
        'marker':MARKER, 'logical_request_id':call.logical_request_id, 'prompt':p.prompt,
        'schema':provider._parameters(schema), 'provider_outputs':replies, 'validation':recovery.attempts,
        'accepted_submission':recovery.accepted_input, 'action_mapping':recovery.action_mapping})
    reply = replies[-1] if replies else {}
    try:
        raw = reply.get('wire_arguments')
        parsed = isinstance(json.loads(raw) if isinstance(raw, str) else raw, dict)
    except ValueError:
        parsed = False
    finished = bool(reply and reply['expected_function'] == reply['returned_function'] and
                    reply['finish_reason'] in ('stop','tool_calls') and raw is not None)
    accepted = True if reply and reply.get('finish_reason') is not None and attempts[-1].http_status == 200 else None
    if accepted is None and errors:
        last_error = errors[-1]
        detail = last_error['body'].get('error') if isinstance(last_error['body'], dict) else None
        if last_error['http_status'] in (400, 422) and isinstance(detail, dict):
            code, param = str(detail.get('code', '')).lower(), str(detail.get('param', '')).lower()
            if 'schema' in code or param.startswith('tools') and 'parameters' in param:
                accepted = False
    validated = value is not None and call.status == 'completed' and not recovery.isolated
    bound = bool(validated and p.verify_binding(recovery.accepted_input))
    if p.name == 'revision':
        bound = bound and recovery.action_mapping.get('read_lilac') == 'A1'
    if p.name == 'chair_action_sequence':
        bound = bound and recovery.action_mapping.get('read_card') == 'A1'
    if p.patch:
        bound = bound and recovery.repair.applied_fields == [['checks',0]]
    return {'probe':p.name, 'status':'VERIFIED' if finished and parsed and bound else 'IMPLEMENTED BUT NOT FULLY VERIFIED',
            'stage':stage, 'requests':len(attempts), 'elapsed_ms':round((time.monotonic()-started)*1000,2),
            'connection_observed':any(a.http_status is not None or 'CONNECTED' in a.phases for a in attempts),
            'schema_accepted':accepted, 'function_completed':finished, 'json_object':parsed, 'runtime_valid':validated,
            'reference_bound':bound, 'error_type':error, 'http_errors':errors,
            'input_tokens':call.input_tokens,'output_tokens':call.output_tokens,'reasoning_tokens':call.reasoning_tokens,
            'finish_reason':call.finish_reason,'logical_request_id':call.logical_request_id,'request_fingerprint':call.request_fingerprint,
            'schema_sha256':call.schema_sha256,'states':call.transport_states,'attempts':[a.model_dump() for a in attempts]}


def campaign(out, settings, provider):
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    report = {'marker':MARKER, 'model':settings.model_name,'reasoning_effort':settings.reasoning_effort,
              'endpoint_hostname':urlsplit(provider.url).hostname, 'request_cap':CAP,
              'output_limit':settings.max_output_tokens, 'probes':[]}
    def save():
        atomic_write_text(out / 'receipt.json', json.dumps(report,ensure_ascii=False,indent=2) + '\n')
    try:
        provider.validate_configuration()
        if (provider.config != settings or not settings.bounded or settings.max_model_requests > CAP
                or settings.max_output_tokens > 512 or settings.max_transport_retries > 1
                or settings.max_total_output_tokens > CAP * 512 or settings.external_tools
                or settings.max_tool_calls or settings.max_http_calls):
            raise LLMCallError('synthetic campaign configuration exceeds its authorized limits')
        if report['endpoint_hostname'] != HOST:
            raise LLMCallError('authorized Boyue hostname does not match')
    except LLMCallError as exc:
        report.update(status='NOT RUN', requests=0, reason=str(exc))
        save()
        return report
    run = Run(settings, out / 'private', provider, input_bytes=SOURCE, clinical_as_of=None, knowledge_cutoff=None)
    report.update(source_sha256=run.source_hash, run_id=run.run_dir.name, requests=0, status='IN_PROGRESS')
    save()
    # Build and check every local fixture before the first POST.
    pending = list(probes(run))
    for p in pending:
        if run.budget.totals()[0] >= CAP:
            result = {'probe':p.name, 'status':'NOT RUN', 'requests':0, 'reason':'campaign cap'}
        else:
            result = execute_probe(run, p)
        report['probes'].append(result)
        report['requests'] = run.budget.observed_usage()['transport_http_attempts']
        save()
        if result.get('attempts') and result['attempts'][-1]['failure_kind'] in ('http_401','http_403','tls','connection_denied','dns'):
            if result['attempts'][-1]['retry_decision'] == 'non_retryable':
                report['stop_reason'] = result['attempts'][-1]['failure_kind']
                break
    for p in pending[len(report['probes']):]:
        report['probes'].append({'probe':p.name,'status':'NOT RUN','requests':0,'reason':report['stop_reason']})
    report['status'] = 'VERIFIED' if all(p['status'] == 'VERIFIED' for p in report['probes']) else 'IMPLEMENTED BUT NOT FULLY VERIFIED'
    report['observed_usage'] = run.budget.observed_usage()
    save()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', required=True, action='store_true')
    parser.add_argument('--out', required=True, type=Path, help='New private campaign directory')
    args = parser.parse_args(argv)
    settings = MultiConfig(reasoning_effort='low', budget_mode='bounded', max_model_requests=CAP, max_transport_retries=1,
                           max_output_tokens=512, max_total_output_tokens=CAP*512, request_timeout_seconds=60,
                           wall_time_seconds=550, finalize_reserve_seconds=5, external_tools=[], max_tool_calls=0, max_http_calls=0)
    report = campaign(args.out, settings, StageBoyue(settings))
    print(report['status'], 'HTTP attempts', report['requests'])
    return 0 if report['status'] == 'VERIFIED' else 1


if __name__ == '__main__':
    raise SystemExit(main())
