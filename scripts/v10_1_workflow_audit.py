"""Exercise the fixed fictitious workflow through StageBoyue with a local HTTPX transport.

Run as a module from the repository root. This command performs no live dispatch.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

from mdt_v10_multi.budget import INITIAL_STAGES, INPUT_SEPARATOR, MultiConfig, tool_choice_matches
from mdt_v10_multi.decision import DRAFT_SECTIONS
from mdt_v10_multi.fields import handoff_dump
from mdt_v10_multi.models import (ClinicalRoles, DraftRevision, MDTDraft, PharmacyCheck, Preparation,
                                  ReviewRecord, SPECIALTY_MODELS)
from mdt_v10_multi.pharmacy import PharmacyTarget, delta_targets
from mdt_v10_multi.pipeline import Run, digest
from mdt_v10_multi.tests.workflow_gateway import FIXTURES, OPINIONS, WorkflowGateway, add_chair_target, run_fixture
from mdt_v10_multi.validation import INLINE_REF, validate_refs

MARKER = 'SYNTHETIC_MDT_CASE_001'
LIMITS = {'logical_requests': 30, 'physical_posts': 40, 'input_tokens': 120000, 'output_tokens': 30000}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def read(path):
    return json.loads(path.read_bytes())


def hash_text(text):
    return sha256(text.encode()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError('Synthetic workflow acceptance failed: ' + message)


def budget_preflight(calls):
    # Run the comparison on the actual intercepted production payload setting.
    output_limit = MultiConfig(reasoning_effort='low').output_limit('prepare')
    require(calls[0]['stage'] == 'prepare' and calls[0]['max_output_tokens'] == output_limit,
            'Prepare differs from production CLI configuration')
    blocked = output_limit is not None and output_limit > LIMITS['output_tokens']
    output_limits = [call['max_output_tokens'] for call in calls]
    return {'limits': LIMITS, 'production_mode': 'observe', 'model': calls[0]['requested_model'],
            'reasoning_effort': 'low', 'prepare_max_output_tokens': output_limit,
            'estimated_input_for_first_post': calls[0]['estimated_input_tokens'],
            'offline_sum_input_reservations': sum(c['estimated_input_tokens'] for c in calls),
            'offline_sum_output_limits': None if None in output_limits else sum(output_limits),
            'live_status': 'NOT RUN', 'live_logical_requests': 0, 'live_posts': 0,
            'actual_live_usage': None, 'stop_before': 'prepare.first_post' if blocked else None,
            'reason': 'first non-streaming output reservation exceeds campaign budget' if blocked else
                      'offline audit only'}


def canonical_opinion(node, paths, path):
    """Decode the intercepted projection without running its producer a second time."""
    # The whole opinion's S is on its enclosing status record. Every addressable
    # child carries its own S, including wrapped scalar values.
    if path.count('/') > 1 and path in paths.values():
        require(isinstance(node, dict) and paths.get(node.get('source_id')) == path, 'missing source at ' + path)
    if isinstance(node, list):
        return [canonical_opinion(item, paths, f'{path}/{index}') for index, item in enumerate(node)]
    if not isinstance(node, dict):
        return node
    node = dict(node)
    if 'source_id' in node:
        require(paths.get(node.pop('source_id')) == path, 'opinion source at ' + path)
        if set(node) == {'value'}:
            return node['value']
    if path.startswith('specialists/oncology_pharmacy/specialty_details/checks/') and 'target' in node:
        node['target'] = paths.get(node['target'])
    return {k: canonical_opinion(v, paths, f'{path}/{k}') for k, v in node.items()}


def compare_draft(view, stored, paths, *, actions_only=False):
    # Reverse the request-local references before comparing *all* visible fields
    # and list lengths to the stored draft. Old/current views use different maps.
    expected = handoff_dump(MDTDraft.model_validate(stored))
    if actions_only:
        expected = {'actions': expected['actions']}
    value = deepcopy(view)
    for field in DRAFT_SECTIONS:
        for i, item in enumerate(value.get(field, [])):
            require(paths.get(item.pop('target_id', None)) == f'{field}/{i}', 'draft item identity ' + field)
            if field == 'actions':
                item['action_id'] = expected[field][i]['action_id']
                if item.get('pharmacy_match'):
                    match = item['pharmacy_match']
                    match['check_targets'] = [paths.get(ref) for ref in match['check_targets']]
            elif field in ('sequence', 'decision_gaps'):
                action_by_path = {f'actions/{i}': a['action_id'] for i, a in enumerate(stored['actions'])}
                item['action_ids'] = [action_by_path.get(paths.get(ref)) for ref in item.pop('action_refs', [])]
            elif field == 'specialist_dispositions':
                item['target'] = paths.get(item['target'])
            elif field == 'uncertainties':
                value[field][i] = item['value']
    require(value == expected, 'draft projection differs from selected canonical artifact')


def source_at_path(opinions, path):
    parts = path.split('/')
    require(len(parts) >= 3 and parts[0] == 'specialists' and parts[1] in opinions, 'source reference owner')
    value = SPECIALTY_MODELS[parts[1]].model_validate(opinions[parts[1]])
    for part in parts[2:]:
        value = value[int(part)] if isinstance(value, list) else getattr(value, part)
    return value


def compare_rx(view, models, paths, draft, opinions=None):
    require(len(view) == len(models), 'medication target count')
    for shown, target in zip(view, models, strict=True):
        row = deepcopy(shown)
        require(paths.get(row.pop('id', None)) == target.id, 'medication target identity')
        if target.action_path:
            formal = target.action_path.split('/')[-1]
            expected = next((f'actions/{i}' for i, a in enumerate(draft['actions']) if a['action_id'] == formal), None)
            require(expected and paths.get(row.pop('action_ref', None)) == expected, 'medication action identity')
        expected_reports = handoff_dump(target, exclude_defaults=True, exclude_none=True).get('medication_reports', [])
        require(len(row.get('medication_reports', [])) == len(expected_reports), 'medication report count')
        for index, report in enumerate(row.get('medication_reports', [])):
            if set(report) != {'role', 'source_ref'}:
                continue
            require(opinions is not None and report['role'] in opinions, 'compact medication report owner')
            path = paths.get(report['source_ref'])
            role = report['role']
            field = 'actual_medications' if role == 'primary_oncology' else 'reconciled_medications'
            require(path and path.startswith(f'specialists/{role}/specialty_details/{field}/'),
                    'compact medication report path')
            original = handoff_dump(source_at_path(opinions, path), exclude_defaults=True, exclude_none=True)
            require(original == expected_reports[index]['medication'], 'compact medication report content')
            row['medication_reports'][index] = expected_reports[index]
        require(row == handoff_dump(target, exclude_defaults=True, exclude_none=True), 'medication episode or scope')


def compare_checks(view, stored, paths, opinions=None):
    expected = [handoff_dump(PharmacyCheck.model_validate(row), exclude_defaults=True) for row in stored]
    require(len(view) == len(expected), 'pharmacy check count')
    decoded = []
    for index, shown in enumerate(view):
        row = dict(shown)
        if 'source_id' not in row:
            decoded.append({**row, 'target': paths.get(row['target'])})
            continue
        require(set(row) == {'source_id', 'target', 'status'}, 'compact pharmacy check fields')
        path = paths.get(row['source_id'])
        require(path == f'specialists/oncology_pharmacy/specialty_details/checks/{index}',
                'compact pharmacy check path')
        if opinions is not None:
            original = handoff_dump(source_at_path(opinions, path), exclude_defaults=True)
            require(original == expected[index], 'compact pharmacy check content')
        require(paths.get(row['target']) == expected[index]['target'] and row['status'] == expected[index]['status'],
                'compact pharmacy check target and status')
        decoded.append(expected[index])
    require(decoded == expected, 'pharmacy checks and source scope')


def review_receipt(run, ledger, stage, draft, review):
    require(review['draft_sha256'] == digest(draft) == review['execution']['draft_sha256'], stage + ' draft')
    require(review['run_id'] == run.name and review['execution']['stage'] == stage, stage + ' identity')
    record = ReviewRecord.model_validate(review).execution
    receipts = ledger['review_sha256']
    require(digest(review) == receipts.get(Run.review_key(record), receipts.get(stage)), stage + ' effective review')
    calls = ledger['model_calls']
    matched = (calls[index - 1] for index in record.call_indices if 1 <= index <= len(calls))
    require(any(call['stage'] == stage and call['draft_sha256'] == review['draft_sha256']
                and call['status'] == 'completed' for call in matched), stage + ' call')


def trace_run(result, gateway, events, delta):
    run = result.run_dir
    ledger = read(run / 'execution.json')
    calls = ledger['model_calls']
    require(len(calls) == len(gateway.bodies), 'expected one physical attempt for each accepted stage')
    require(all(r['execution_status'] == 'completed' for r in ledger['stages']), 'stage execution')
    expected = [*INITIAL_STAGES[:-1], *(['pharmacy_delta'] if delta else []), INITIAL_STAGES[-1], 'revise', 're_review']
    require([c['stage'] for c in calls] == expected, 'required roles or ordering')
    sources = read(run / 'sources/patient.json')
    original_text = (FIXTURES / 'patient.txt').read_text(encoding='utf-8')
    require(hash_text(original_text) == ledger['input_sha256'] and len(sources) == 8 and
            all(row['text'] == original_text[row['start']:row['end']] for row in sources), 'original source spans')
    patient = [{'id': r['id'], 'text': r['text']} for r in sources]
    evidence = {r['id']: r for r in read(run / 'sources/evidence.json')}
    opinions = {role: read(run / f'roles/{role}/output.json') for role in ClinicalRoles}
    initial = read(run / 'drafts/initial.json')
    revised = read(run / 'drafts/revision.json')
    first_review = read(run / 'drafts/initial_review.json')
    second_review = read(run / 'drafts/revision_review.json')
    edits = read(run / 'drafts/revision_edits.json')
    report = read(run / 'report.json')
    research = read(run / 'drafts/research_review.json')
    recon = read(run / 'roles/oncology_pharmacy/reconciliation.json')
    raw_chair = read(run / 'roles/orchestrator/output.json')
    base_rx = [PharmacyTarget.model_validate(row) for row in recon['targets']]
    delta_rx = delta_targets(MDTDraft.model_validate(raw_chair).actions, base_rx, owner='chair_delta') if delta else []
    delta_checks = read(run / 'roles/pharmacy_delta/output.json')['checks'] if delta else []
    initial_paths = read(run / 'roles/evidence_auditor/references.json')['targets']
    prior_paths = {(key if key.startswith('S') else 'prior.' + key): path
                   for key, path in initial_paths.items() if not key.startswith('RX')}
    prior_target_ids = {target for action in initial['actions'] if action.get('pharmacy_match')
                        for target in action['pharmacy_match']['check_targets']}
    prior_targets = [target for target in base_rx + delta_rx if target.id in prior_target_ids]
    prior_checks = [check for check in recon['checks'] + delta_checks if check['target'] in prior_target_ids]
    prior_paths.update({f'prior.RX{i:03d}': target.id for i, target in enumerate(prior_targets, 1)})
    for key in revised:
        if key != 'current_status':
            require(initial[key] == revised[key], 'untargeted revision: ' + key)
    require(initial['current_status'] != revised['current_status'] and edits['current_status'][0]['finding_indices'] == [0],
            'submitted and applied revision')
    require([r['p_refs'] for r in recon['targets']] == [['P0003'], ['P0007']], 'medication episodes')
    require([c['status'] for c in recon['checks']] == ['conditional', 'unreviewed'], 'medication conflict')
    require(opinions['oncology_pharmacy']['specialty_details']['checks'] == recon['checks'], 'on-disk pharmacy checks')
    review_receipt(run, ledger, 'evidence_auditor', initial, first_review)
    review_receipt(run, ledger, 're_review', revised, second_review)
    require(first_review['findings'][0]['target'] == 'current_status/0' and second_review['findings'] == [] and
            second_review['resolved_prior_findings'] == [0] and not second_review['unresolved_prior_findings'],
            'finding closure')
    require(report['selected_draft_sha256'] == digest(revised) and report['selected_review_stage'] == 're_review'
            and ledger['report_sha256'] == digest(report) == digest(result.report), 'final projection binding')
    require(report['patient_sources'] == sources and report['clinical_approval'] is False, 'source retention')
    for draft in (initial, revised):
        identifiers = [a['action_id'] for a in draft['actions']]
        require(identifiers == (['A1', 'A2'] if delta else ['A1']) and
                all(s['action_ids'] == ['A1'] for s in draft['sequence']), 'action or sequence identity')
    require(report['status'] == ('restricted' if delta else 'complete'), 'publication outcome')
    require(research['decision'] == revised, 'unabridged research decision')
    if delta:
        allowed, withheld = revised['actions']
        require(allowed['action_id'] == 'A1' and allowed['pharmacy_review_status'] == 'not_applicable'
                and withheld['action_id'] == 'A2' and withheld['pharmacy_review_status'] == 'unreviewed'
                and report['decision']['actions'] == [allowed] and report['decision']['sequence'] == revised['sequence']
                and report['specialist_dispositions'] == revised['specialist_dispositions'],
                'delta publication of verified action scope')
    else:
        require(report['decision'] == revised, 'selected decision')
    prepared = read(run / 'roles/prepare/output.json')
    retrieval = read(run / 'sources/retrieval.json')
    shared, = (r for r in retrieval if r['role'] == 'shared')
    require(shared['query'] == prepared['evidence_tasks'][0]['query'] and shared['outcome'] == 'read'
            and shared['p_refs'] == ['P0005'] and shared['e_refs'], 'Prepare to local evidence')
    events.append({'at': ledger['started_at'], 'kind': 'initialize', 'input_artifact_sha256': ledger['input_sha256']})
    for index, op in enumerate(ledger['tool_operations'], 1):
        require(not op['http'] and op['call']['status'] == 'completed', 'offline tool')
        events.append({'at': op['started_at'], 'kind': 'local_tool', 'index': index, 'stage': op['phase'],
                       'operation': op['call']['operation'], 'elapsed_seconds': op['call']['elapsed_seconds'],
                       'retrieval_receipts': [digest(r) for r in retrieval if index in r['tool_indices']]})
    edges = []
    def edge(source, consumer, view, original, *, producer=None):
        edges.append({'source': source, 'producer': producer or source, 'consumer': consumer, 'source_sha256': digest(original),
                      'received_projection_sha256': digest(view)})

    rows = []
    for call, (stage, body, ctx) in zip(calls, gateway.bodies):
        folder = run / 'roles' / stage
        request = read(folder / 'request_1.json')
        registered = body['tools'][0]['function']
        schema = registered['parameters']
        actual = read(folder / 'output.json')
        result_hash = digest(actual)
        record = read(folder / 'record.json')
        mapping = read(folder / 'references.json') if (folder / 'references.json').exists() else {}
        require(not mapping or (mapping['run_id'] == run.name and mapping['input_sha256'] == ledger['input_sha256']),
                stage + ' reference owner')
        response, = read(folder / 'provider_outputs.json')
        candidate, = read(folder / 'candidates.json')
        parsed = json.loads(response['wire_arguments'])
        require(stage == call['stage'] and len(body['tools']) == 1 and tool_choice_matches(body, registered['name'])
                and registered['name'] == response['expected_function'] == response['returned_function']
                and response['expected_function'].endswith(call['logical_request_id']), stage + ' function')
        require(call['request_fingerprint'] == digest(body) and call['prompt_sha256'] == hash_text(request['prompt'])
                and schema == request['schema'] and call['schema_sha256'] == hash_text(json.dumps(schema, sort_keys=True)),
                stage + ' wire fingerprints')
        require([message['role'] for message in body['messages']] == ['system', 'user']
                and INPUT_SEPARATOR.join(message['content'] for message in body['messages']) == request['prompt'],
                stage + ' actual context and instruction')
        require(candidate['status'] == 'accepted' and parsed == candidate['value']
                and record['output_sha256'] == result_hash and record['candidate_integrity'] == 'full', stage + ' acceptance')
        p_ids = {r['id'] for r in ctx['patient_spans']}
        e_ids = {r['id'] for r in ctx['evidence']}
        validate_refs(parsed, p_ids, e_ids)
        require(ctx['patient_spans'] == patient, stage + ' patient source slices')
        edge('sources/patient.json', stage, ctx['patient_spans'], sources)
        for item in ctx['evidence']:
            saved = evidence[item['id']]
            expected_e = {key: saved[key] for key in ('id', 'source_type', 'title', 'excerpt', 'publication_date')
                          if saved.get(key) is not None}
            expected_e['locator'] = saved['id'] + '#' + saved['locator'].rsplit('#', 1)[1]
            require(item == expected_e, stage + ' evidence provenance and exact read window')
            edge('evidence/' + item['id'], stage, item, saved)
        if 'prepared' in ctx:
            expected_prep = Preparation.model_validate(prepared).model_copy(update={'evidence_tasks': []})
            require(ctx['prepared'] == handoff_dump(expected_prep, exclude_defaults=True, exclude_none=True),
                    stage + ' prepared projection')
            edge('prepare', stage, ctx['prepared'], prepared)
        upstream = ctx.get('upstream_opinions', [])
        names = [r['role'] for r in upstream]
        required = (list(ClinicalRoles) if stage not in ('prepare', *ClinicalRoles) else
                    list(ClinicalRoles[:5]) if stage == 'oncology_pharmacy' else
                    list(ClinicalRoles[:3]) if stage in ClinicalRoles[3:5] else [])
        require(names == required, stage + ' specialist isolation and coverage')
        if stage == 'prepare':
            expected_evidence = set()
        elif stage in ClinicalRoles:
            expected_evidence = {ref for receipt in retrieval if receipt['role'] in ('shared', stage)
                                 for ref in receipt['e_refs']}
            for role in required:
                upstream_opinion = SPECIALTY_MODELS[role].model_validate(opinions[role])
                visible = handoff_dump(upstream_opinion, exclude_none=True, exclude_defaults=True)
                expected_evidence.update(ref for ref in INLINE_REF.findall(json.dumps(visible, ensure_ascii=False))
                                         if ref.startswith('E'))
        else:
            expected_evidence = set(evidence)
        require(len(e_ids) == len(ctx['evidence']) and e_ids == expected_evidence, stage + ' evidence coverage')
        for row in upstream:
            role = row['role']
            require(mapping['specialist_output_hashes'][role] == digest(opinions[role]) and
                    mapping['targets'][row['source_id']] == 'specialists/' + role and
                    row['opinion']['assessment'][0]['statement'] == OPINIONS[role][0] and
                    row['opinion']['assessment'][0]['p_refs'] == [OPINIONS[role][1]] and
                    mapping['targets'][row['opinion']['assessment'][0]['source_id']] == f'specialists/{role}/assessment/0',
                    stage + ' specialist object identity')
            expected_opinion = handoff_dump(SPECIALTY_MODELS[role].model_validate(opinions[role]),
                                            exclude_none=True, exclude_defaults=True)
            require(canonical_opinion(row['opinion'], mapping['targets'], f'specialists/{role}') == expected_opinion,
                    stage + ' full opinion projection of ' + role)
            edge(role, stage, row, opinions[role])
        paths = mapping.get('targets', {})
        if stage == 're_review':
            compare_rx(ctx['prior_pharmacy_targets'], prior_targets, prior_paths, initial, opinions)
            compare_checks(ctx['prior_pharmacy_checks'], prior_checks, prior_paths)
        if stage == 'oncology_pharmacy':
            # In this fixture the original two reporters describe one episode.
            earlier = base_rx[0].model_copy(update={'medication_reports': base_rx[0].medication_reports[:2]})
            compare_rx(ctx['pharmacy_targets'], [earlier], paths, raw_chair, opinions)
        elif 'pharmacy_targets' in ctx:
            has_delta = delta and stage in ('revise', 'evidence_auditor', 're_review')
            targets = base_rx + delta_rx if has_delta else base_rx
            if stage == 'pharmacy_delta':
                compare_rx(ctx['prior_pharmacy_targets'], base_rx, paths, raw_chair, opinions)
                targets = delta_rx
            compare_rx(ctx['pharmacy_targets'], targets, paths, raw_chair, opinions)
            if 'pharmacy_checks' in ctx:
                checked = recon['checks'] + delta_checks if has_delta else recon['checks']
                compare_checks(ctx['pharmacy_checks'], checked, paths, opinions)
            edge('oncology_pharmacy/reconciliation', stage, ctx.get('prior_pharmacy_targets', ctx['pharmacy_targets'])[:len(base_rx)],
                 recon, producer='oncology_pharmacy')
            if has_delta:
                edge('pharmacy_delta', stage, ctx['pharmacy_checks'][len(base_rx):], delta_checks)
        for field in ('draft_to_revise', 'draft', 'draft_actions', 'prior_draft'):
            if field not in ctx:
                continue
            if field == 'draft_actions':
                origin, producer = raw_chair, 'orchestrator'
                compare_draft({'actions': ctx[field]}, origin, paths, actions_only=True)
            else:
                amended = stage == 're_review' and field == 'draft'
                origin, producer = (revised, 'revise') if amended else (initial, 'orchestrator')
                compare_draft(ctx[field], origin, prior_paths if field == 'prior_draft' else paths)
            edge('roles/orchestrator/output' if field == 'draft_actions' else 'drafts/' +
                 ('revision' if producer == 'revise' else 'initial'), stage + '/' + field, ctx[field], origin, producer=producer)
        if stage in ('revise', 're_review'):
            visible = ctx['findings'] if stage == 'revise' else ctx['prior_findings']
            finding_paths = paths if stage == 'revise' else prior_paths
            expected = [{**f, 'finding_id': f'F{i+1:03d}'} for i, f in enumerate(first_review['findings'])]
            require([{**f, 'target': finding_paths.get(f['target'])} for f in visible] == expected,
                    stage + ' source and target of each prior finding')
            edge('initial_review', stage, visible, first_review, producer='evidence_auditor')
        if stage == 're_review':
            actual_edits = deepcopy(ctx['revision_edits'])
            for edit in actual_edits.get('current_status', []):
                require(prior_paths.get(edit.pop('target_id')) == 'current_status/0', 'prior edit target')
                edit['index'] = 0
                require(edit.pop('finding_ids', None) == ['F001'], 'edit to finding')
                edit['finding_indices'] = [0]
            require(actual_edits == handoff_dump(DraftRevision.model_validate(edits), exclude_defaults=True),
                    'revision edit projection')
            edge('revision_edits', stage, ctx['revision_edits'], edits, producer='revise')
        attempt, = call['transport_attempts']
        row = {'stage': stage, 'stage_id': run.name + '/' + stage, 'role': record['role'],
               'logical_request_id': call['logical_request_id'], 'attempt_id': attempt['attempt_id'],
               'provider_request_id': call['provider_request_id'], 'prompt_sha256': call['prompt_sha256'],
               'schema_sha256': call['schema_sha256'], 'request_sha256': call['request_fingerprint'],
               'input_artifact_sha256': digest(ctx), 'parsed_output_sha256': digest(parsed), 'output_artifact_sha256': result_hash,
               'estimated_input_bytes_plus_overhead': call['estimated_input_tokens'], 'max_output_tokens': body.get('max_tokens'),
               'simulated_input_tokens': call['input_tokens'], 'simulated_output_tokens': call['output_tokens'],
               'real_usage': None, 'finish_reason': call['finish_reason'], 'validation': record['execution_status'],
               'reference_binding': 'verified for fixture', 'recovery': call['operation'],
               'candidate_integrity': record['candidate_integrity'], 'transport_states': call['transport_states'],
               'stream': body['stream'], 'context_fields': list(ctx),
               'p_refs': sorted(p_ids), 'e_refs': sorted(e_ids), 'upstream_roles': names, 'elapsed_ms': attempt['elapsed_ms']}
        rows.append(row)
        events.append({'at': call['started_at'], 'kind': 'logical_request', 'stage': stage, 'id': call['logical_request_id']})
        events.append({'at': attempt['started_at'], 'kind': 'mock_http_post', 'stage': stage, 'attempt': attempt['attempt_id']})
    edge('prepare', 'evidence_router/shared', shared, prepared['evidence_tasks'][0])
    edge('revision', 'report/decision', report['decision'], revised, producer='revise')
    edge('re_review', 'report', {'status': report['review_status'], 'selection': report['selected_review_stage'],
                                 'draft': report['selected_draft_sha256']}, second_review)
    for row in rows:
        outgoing = [e for e in edges if e['producer'] == row['stage']]
        require(bool(outgoing), row['stage'] + ' has no downstream receipt')
        row['downstream_handoff_hashes'] = [{'artifact': e['source'], 'consumer': e['consumer'],
                                           'sha256': e['received_projection_sha256']} for e in outgoing]
    events.append({'at': ledger['finished_at'], 'kind': 'publication_gate', 'status': report['status'],
                   'selected_draft_sha256': report['selected_draft_sha256'], 'report_sha256': digest(report)})
    return {'case': MARKER, 'run_id': run.name, 'source_sha256': ledger['source_sha256'], 'git_base': ledger['commit'],
            'mode': 'real orchestrator / HTTPX MockTransport / local synthetic corpus', 'gate': report['status'],
            'real_posts': 0, 'stages': rows, 'handoffs': edges, 'events': sorted(events, key=lambda e: e['at']),
            'ledger': ledger['observed_usage'], 'live_preflight': budget_preflight(calls)}


def rehearse(out, *, delta=False):
    events = []
    original = Run.write
    def observe_write(run, name, value):
        original(run, name, value)
        if (name.startswith(('drafts/', 'sources/')) or name.endswith(('/output.json', '/record.json',
                '/reconciliation.json')) or name == 'report.json'):
            events.append({'at': datetime.now(timezone.utc).isoformat(), 'kind': 'artifact_write',
                           'file': name, 'artifact_sha256': digest(read(run.run_dir / name))})
    from pytest import MonkeyPatch
    with MonkeyPatch.context() as mp, patch.object(Run, 'write', observe_write):
        gateway = WorkflowGateway(mp, add_chair_target if delta else None)
        result = run_fixture(out)
    trace = trace_run(result, gateway, events, delta)
    write(result.run_dir / 'synthetic_wire_payloads.json', [body for _, body, _ in gateway.bodies])
    write(result.run_dir / 'trace.json', trace)
    return trace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True, help='New directory for these two offline runs')
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    for branch in ('normal', 'delta'):
        trace = rehearse(args.out / branch, delta=branch == 'delta')
        print(branch, trace['run_id'], trace['gate'], 'mock POSTs', len(trace['stages']), 'live POSTs', trace['real_posts'])


if __name__ == '__main__':
    main()
