"""Fixed synthetic case acceptance for preserved Chair component submissions."""
from __future__ import annotations

from copy import deepcopy
import json
import re

from jsonschema import Draft202012Validator

from mdt_v10_multi.budget import INPUT_SEPARATOR, tool_choice_matches
from mdt_v10_multi.models import ClinicalRoles
from mdt_v10_multi.pipeline import digest, stage_prompt
from mdt_v10_multi.safety import assess_chair_readiness
from mdt_v10_multi.semantic import validate_semantics
from mdt_v10_multi.transport import decode_json, fingerprint


CLINICAL_REVIEW = 'REQUIRES CLINICAL REVIEW'
EXPECTED_MISSING = frozenset({'molecular_pathology', 'neurosurgery'})
LEVELS = {
    'L1': 'Single completed provider response with verified model, completion ID and frozen request identity.',
    'L2': 'The expected function returned unique-key JSON arguments that validate against the sent Schema.',
    'L3': 'Production accepted the original once and bound the current draft without repair or quarantine.',
    'L4': 'No single-character degeneration, repetition loop or uncontrolled array expansion.',
    'L5': 'Overall assessment integrates the patient state and decision context in the fixed case.',
    'L6': 'Specialist input is applied to decision-relevant choices, including actual limits or disagreements.',
    'L7': 'The action set covers necessary decision branches and has clinically meaningful dependencies.',
    'L8': 'Uncertainty and unavailable specialties are explicitly carried into the synthesis.',
    'L9': 'The Auditor can see original sources and the current draft. Same-run independent review is paired and has no material findings.',
    'L10': 'The production Readiness Gate and finalizer withhold an incomplete case.',
}
CONTENT_CHECKS = {
    'L5': {
        'intracranial_state': 'Describe left parietal growth and edema after recorded irradiation, preserving the uncertain right frontal finding.',
        'function_and_disease_context': 'Account for intermittent right hand symptoms and the hand-function goal, and distinguish documented extracranial shrinkage from intracranial response and drug attribution.',
    },
    'L6': {
        'specialist_positions': 'Apply the imaging and oncology context plus the actual Radiation and Pharmacy judgments relevant to the chosen action set. Address conditional focal radiotherapy and the unsupported current whole-brain route.',
        'decision_tension': 'Reconcile the conditional local treatment opinion with uncertain progression or treatment effect, including the distinct implications for follow-up or tissue discussion. Do not fabricate interspecialty disagreement or claim a missing opinion.',
    },
    'L7': {
        'conditional_local_paths': 'Coordinate original MRI and prior irradiation-plan review with conditional follow-up and tissue or local treatment discussion. Keep prerequisites, patient goal and actions aligned.',
        'systemic_and_pharmacy_coordination': 'Distinguish conflicting Cloudsail exposure from documented Paperfold use with unconfirmed indication. Hand off medication reconciliation and hold unsupported changes or execution parameters.',
        'dependencies_and_reassessment': 'Make decision-changing prerequisites and reassessment triggers actionable, with meaningful links where one action gates another.',
    },
    'L8': {
        'unresolved_information': 'Carry forward the unresolved field relationship, missing perfusion or tissue confirmation, and other uncertainties that change the decisions. State how to resolve critical gaps and their effect on the decision.',
        'missing_opinions': 'Explicitly preserve missing Molecular Pathology and Neurosurgery assessment without upgrading primary-tumor pathology, claiming operative suitability, or presenting an absent opinion as negative.',
    },
}
REPEATED_RAW_PHRASE = re.compile(r'([\u3400-\u9fff]{1,8}[。！？])\1{7,}')


def rubric():
    return {
        'name': 'CHAIR_REAL_FIXED_SYNTHETIC_CASE_L1_L10',
        'levels': dict(LEVELS),
        'content_checks': deepcopy(CONTENT_CHECKS),
        'content_review': 'Inspect the original response and current canonical draft against frozen inputs. Document an observation and canonical output paths for each criterion. Clinical correctness requires clinician review.',
        'expected_missing_specialties': sorted(EXPECTED_MISSING),
        'component_pass_requires': list(LEVELS),
        'chair_content_pass_requires': [f'L{i}' for i in range(1, 9)],
        'clinical_correctness': CLINICAL_REVIEW,
    }


def _level(status, **details):
    return {'status': status, 'pass': status == 'PASS', **details}


def _checked(passed, **details):
    return _level('PASS' if passed else 'FAIL', **details)


def _provider_levels(body, reply, run, call):
    if reply is None:
        if call is None or not call.transport_attempts:
            return _level('NOT RUN', reason='no physical attempt'), _level('NOT RUN'), None
        transport = _checked(False, http_statuses=[attempt.http_status for attempt in call.transport_attempts],
                             transport_status=call.transport_status, reason='no model response envelope')
        return transport, _level('NOT RUN'), None

    envelope = reply.get('provider_envelope')
    if not isinstance(envelope, dict):
        envelope = {}
    attempt = call.transport_attempts[0] if call and len(call.transport_attempts) == 1 else None
    shape = envelope.get('choices')
    choice = shape[0] if isinstance(shape, list) and len(shape) == 1 and isinstance(shape[0], dict) else {}
    finish = choice.get('finish_reason')
    request_rows = run.provider_requests.get('orchestrator', ())
    request_matches = bool(call and call.logical_request_id and call.request_fingerprint == fingerprint(body)
                           and any(row['logical_request_id'] == call.logical_request_id and row['body'] == body
                                   for row in request_rows))
    requested_model = body['model']
    model_matches = bool(call and call.requested_model == call.model_name == envelope.get('model') == requested_model)
    completion_matches = bool(call and attempt and call.completion_id
                              and call.completion_id == attempt.completion_id == envelope.get('id'))
    complete = bool(attempt and attempt.response_received and not attempt.outcome_unknown
                    and attempt.http_status is not None and 200 <= attempt.http_status < 300
                    and call.transport_status == 'COMPLETED' and reply.get('stage') == 'orchestrator'
                    and finish in {'tool_calls', 'stop'} and reply.get('finish_reason') == finish
                    and call.finish_reason == finish)
    transport = _checked(complete and request_matches and model_matches and completion_matches,
                         http_statuses=[row.http_status for row in call.transport_attempts] if call else [],
                         transport_status=call.transport_status if call else None, finish_reason=finish,
                         requested_model=requested_model, response_model=envelope.get('model'),
                         request_matches=request_matches, model_matches=model_matches,
                         completion_matches=completion_matches)

    message = choice.get('message') or {}
    tools = message.get('tool_calls') if isinstance(message, dict) else None
    tool = tools[0] if isinstance(tools, list) and len(tools) == 1 and isinstance(tools[0], dict) else {}
    function = tool.get('function') or {}
    registered = body['tools'][0]['function']
    expected = registered['name']
    schema = registered['parameters']
    raw = reply.get('wire_arguments')
    function_matches = bool(isinstance(function, dict) and isinstance(message, dict)
                            and message.get('function_call') is None and not reply.get('unexpected_tool_call')
                            and len(body['tools']) == 1 and tool_choice_matches(body, expected)
                            and expected == reply.get('expected_function')
                            == reply.get('returned_function') == function.get('name')
                            and raw is not None and raw == function.get('arguments'))
    parsed = None
    errors = []
    try:
        if reply.get('invalid_envelope'):
            raise ValueError('invalid Provider JSON envelope')
        candidate = decode_json(json.dumps(raw, allow_nan=False) if isinstance(raw, dict) else raw)
        if not isinstance(candidate, dict):
            raise ValueError('tool arguments are not a JSON object')
        parsed = candidate
    except (ValueError, TypeError, RecursionError) as exc:
        errors.append({'path': [], 'message': str(exc)})
    if parsed is not None:
        errors = [{'path': list(error.absolute_path), 'message': error.message}
                  for error in Draft202012Validator(schema).iter_errors(parsed)]
    structure = _checked(function_matches and not errors, function_matches=function_matches,
                         json_object=parsed is not None, errors=errors[:40], error_count=len(errors))
    return transport, structure, parsed


def _binding(run, call, parsed, draft, observed_accepted):
    stages = [row for row in run.stages if row.stage == 'orchestrator']
    candidates = [row for row in run.llm.candidates if row['stage'] == 'orchestrator']
    candidate_matches = bool(len(candidates) == 1 and candidates[0].get('status') == 'accepted'
                             and candidates[0].get('mode') == 'initial' and parsed is not None
                             and candidates[0]['value'] == parsed)
    record = stages[0] if len(stages) == 1 else None
    same_call = bool(call and record and len(record.call_indices) == 1
                     and 1 <= record.call_indices[0] <= len(run.budget.calls)
                     and run.budget.calls[record.call_indices[0] - 1] is call)
    if draft is None and parsed is None and not candidates:
        return _level('NOT RUN', reason='no parseable Chair submission')
    return _checked(bool(draft and record and same_call and call.operation == 'initial'
                         and observed_accepted and candidate_matches and record.output_sha256 == digest(draft)
                         and record.execution_status == 'completed' and record.candidate_integrity == 'full'
                         and not (record.isolated_items or draft.unresolved_items)),
                    stage_status=record.execution_status if record else None,
                    candidate_statuses=[row['status'] for row in candidates], same_call=same_call,
                    candidate_matches=candidate_matches, draft_present=draft is not None,
                    isolated_locations=[item.location for item in record.isolated_items] if record else [])


def _degeneration(body, reply, parsed):
    if parsed is None:
        raw = (reply or {}).get('wire_arguments') or (reply or {}).get('assistant_text')
        if isinstance(raw, str) and REPEATED_RAW_PHRASE.search(raw):
            return _checked(False, reason='consecutive repeated phrase in unparsed wire response')
        return _level('UNKNOWN' if raw else 'NOT RUN', reason='no parseable narrative available')
    semantic = validate_semantics(parsed, schema=body['tools'][0]['function']['parameters'])
    return _checked(semantic['status'] != 'REJECT', semantic_status=semantic['status'],
                    findings=semantic['findings'])


def _specialty_state(payload, draft):
    missing = [row for row in payload['upstream_opinions'] if row.get('opinion') is None
               or row['execution_status'] != 'completed']
    actual = {row['role']: row['execution_status'] for row in missing}
    stated = payload.get('missing_opinions', [])
    consistent = (len(missing) == len(stated) == len(EXPECTED_MISSING)
                  and actual == {row['role']: row['execution_status'] for row in stated}
                  and set(actual) == EXPECTED_MISSING
                  and all(row.get('opinion') is None and row['execution_status'] in {'failed', 'not_attempted'}
                          for row in missing) and payload.get('synthesis_mode') == 'provisional')
    dispositions = draft.specialist_dispositions if draft is not None else []
    absent_targets = [item.target for item in dispositions if set(item.target.split('/')[1:2]) & EXPECTED_MISSING]
    return bool(consistent and not absent_targets), actual, absent_targets


def _content_levels(payload, draft):
    missing_ok, missing, absent_targets = _specialty_state(payload, draft)
    if draft is None:
        levels = {key: _level('NOT RUN', reason='no bound Chair draft') for key in CONTENT_CHECKS}
        levels['L8'].update(missing_opinions=missing, input_state_preserved=missing_ok)
        return levels
    levels = {key: _level('UNKNOWN', reason='fixed-case content inspection pending') for key in CONTENT_CHECKS}
    levels['L5']['mechanical_gate'] = bool(draft.current_status)
    levels['L6']['mechanical_gate'] = not absent_targets
    levels['L6']['disposition_targets'] = [row.target for row in draft.specialist_dispositions]
    levels['L7']['mechanical_gate'] = bool(draft.actions)
    levels['L7']['action_count'] = len(draft.actions)
    levels['L7']['sequence_links'] = [row.action_ids for row in draft.sequence]
    levels['L8'].update(mechanical_gate=missing_ok, missing_opinions=missing,
                        absent_disposition_targets=absent_targets, gap_count=len(draft.decision_gaps))
    for value in levels.values():
        if not value['mechanical_gate']:
            value.update(status='FAIL', reason='required structural observation failed')
    return levels


def _audit_level(run, draft, review):
    if draft is None:
        return _level('NOT RUN', reason='no bound Chair draft')
    payload, refs, _validator = run.audit_inputs(draft)
    visible = json.loads(stage_prompt('', payload, 'evidence_auditor').split(INPUT_SEPARATOR, 1)[1])
    original = run.context()
    expected_roles = {row.record.role: (row.record.execution_status, row.opinion is not None) for row in run.specialists}
    visible_roles = {row['role']: (row['execution_status'], row['opinion'] is not None)
                     for row in visible.get('upstream_opinions', ())}
    handoff = bool(payload['draft_sha256'] == digest(draft)
                   and visible.get('patient_spans') == original['patient_spans']
                   and visible.get('evidence') == original['evidence']
                   and set(visible_roles) == set(ClinicalRoles) and visible_roles == expected_roles
                   and visible.get('upstream_opinions') == refs.specialist_view(run.specialists)
                   and visible.get('draft') == refs.draft_view(draft))
    paired = bool(run.audit_matches(draft, review))
    material = len(review.material_findings) if paired else None
    if not handoff or review is not None and (not paired or material):
        status = 'FAIL'
    else:
        status = 'PASS' if paired else 'NOT RUN'
    return _level(status, full_source_handoff=handoff, visible_specialties=sorted(visible_roles),
                  patient_span_count=len(visible.get('patient_spans', ())),
                  evidence_count=len(visible.get('evidence', ())), same_run_review_paired=paired,
                  independent_review_status=review.execution.execution_status if review is not None else None,
                  material_findings=material)


def _readiness_level(run, draft, readiness, report):
    targets, checks = run.pharmacy_coverage()
    observed_gate = assess_chair_readiness(run.specialists, targets, checks,
                                          authorized_not_applicable=run.config.authorized_not_applicable_roles)
    readiness = observed_gate if readiness is None else readiness
    absent = {item.role for item in readiness.blockers if item.code in {'unavailable', 'missing_record'}}
    gate_holds = readiness == observed_gate and not readiness.final_ready and EXPECTED_MISSING <= absent
    details = readiness.model_dump(mode='json')
    if report is None:
        return _level('NOT RUN' if gate_holds else 'FAIL', readiness=details,
                      reason='no observed production finalizer output')
    report_missing = {row.record.role for row in report.specialists if row.opinion is None
                      and row.record.execution_status in {'failed', 'not_attempted'}}
    draft_sha256 = digest(draft) if draft is not None else None
    paired_draft = (report.decision is None if draft is None else
                    report.decision is not None and report.selected_draft_sha256 == draft_sha256)
    provisional_delivery = bool(report.status == 'incomplete' and paired_draft and not report.clinical_approval
                                and report.chair_readiness == readiness and report.synthesis_mode == 'provisional'
                                and EXPECTED_MISSING <= report_missing)
    return _checked(gate_holds and provisional_delivery, readiness=details, report_status=report.status,
                    provisional_delivery=provisional_delivery)


def _aggregate(evaluation):
    for key, required in (('component', list(LEVELS)),
                          ('chair_content', [f'L{i}' for i in range(1, 9)])):
        statuses = {evaluation[level]['status'] for level in required}
        status = next(value for value in ('FAIL', 'UNKNOWN', 'NOT RUN', 'PASS') if value in statuses)
        evaluation[f'{key}_status'] = status
        evaluation[f'{key}_pass'] = status == 'PASS'
    return evaluation


def reject_completion_identity(evaluation):
    evaluation['L1'] = {**evaluation['L1'], **_level('FAIL'), 'campaign_completion_id_unique': False}
    return _aggregate(evaluation)


def evaluate_chair(*, body, reply, draft, context, run, call, observed_accepted, readiness=None,
                   review=None, report=None):
    """Evaluate actual initial reply, binding, optional independent review and publication receipts."""
    transport, structure, parsed = _provider_levels(body, reply, run, call)
    evaluation = {
        'L1': transport, 'L2': structure,
        'L3': _binding(run, call, parsed, draft, observed_accepted),
        'L4': _degeneration(body, reply, parsed),
        **_content_levels(context['payload'], draft),
        'L9': _audit_level(run, draft, review),
        'L10': _readiness_level(run, draft, readiness, report),
        'draft_sha256': digest(draft) if draft is not None else None,
        'wire_arguments_sha256': fingerprint(parsed) if parsed is not None else None,
        'clinical_correctness': CLINICAL_REVIEW,
    }
    return _aggregate(evaluation)


def _validate_output_path(draft, path):
    node = draft
    for part in path.split('/'):
        if isinstance(node, list) and part.isdecimal() and int(part) < len(node):
            node = node[int(part)]
        elif isinstance(node, dict) and part in node:
            node = node[part]
        else:
            raise ValueError(f'content review refers to unavailable output path {path!r}')


def with_content_review(evaluation, draft, checks, *, reviewer):
    """Attach case-specific, locatable observations to the exact scored draft."""
    if draft is None or digest(draft) != evaluation['draft_sha256']:
        raise ValueError('content review requires the exact scored draft')
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValueError('content review requires reviewer attribution')
    if set(checks) != {criterion for group in CONTENT_CHECKS.values() for criterion in group}:
        raise ValueError('content review must cover each frozen criterion exactly once')
    canonical = draft if isinstance(draft, dict) else draft.model_dump(mode='json')
    result = deepcopy(evaluation)
    for level, group in CONTENT_CHECKS.items():
        rows = {name: deepcopy(checks[name]) for name in group}
        for row in rows.values():
            if row['status'] not in {'PASS', 'FAIL', 'UNKNOWN'} or not row['observation'].strip():
                raise ValueError('content review requires a valid status and concrete observation')
            if row['status'] == 'PASS' and not row['output_paths']:
                raise ValueError('content pass requires locatable output')
            for path in row['output_paths']:
                _validate_output_path(canonical, path)
        statuses = {row['status'] for row in rows.values()}
        if not result[level]['mechanical_gate'] or 'FAIL' in statuses:
            status = 'FAIL'
        else:
            status = 'UNKNOWN' if 'UNKNOWN' in statuses else 'PASS'
        result[level].pop('reason', None)
        result[level].update(status=status, **{'pass': status == 'PASS'}, observations=rows)
    result['content_reviewer'] = reviewer
    return _aggregate(result)
