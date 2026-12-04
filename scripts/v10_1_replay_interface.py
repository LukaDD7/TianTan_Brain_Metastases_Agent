"""Component diagnostics on a named, authorized local snapshot. Offline unless an explicit live mode is chosen."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from collections import Counter
from copy import copy, deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import EvidenceItem
from mdt_v10_multi.budget import INPUT_SEPARATOR, MultiConfig, StageBoyue
from mdt_v10_multi.evidence import EvidenceAccess
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import (ClinicalRoles, DraftRevision, Foundation, Local, MDTDraft, PharmacyCheck,
                                 PharmacyDeltaOutput, Preparation, ReReviewOutput, ReviewRecord, RoleExecutionRecord,
                                 SPECIALTY_MODELS, SpecialistRun)
from mdt_v10_multi.pharmacy import (PharmacyTarget, bind_delta_isolations, collect_targets, delta_targets,
                                   supplement_reconciliation)
from mdt_v10_multi.pipeline import PROMPTS, Run, digest, stage_prompt
from mdt_v10_multi.recovery import CandidateRecovery, LocalError, at
from scripts.v10_1_freeze_candidates import matches_completion


def read(path):
    return json.loads(path.read_bytes())


def load_run(folder, patient, dest, *, live):
    ledger = read(folder / 'execution.json')
    settings = MultiConfig.model_validate(ledger['configuration'])
    if settings.provider != 'boyue' or settings.budget_mode != 'observe':
        raise ValueError('expected a formal observe-mode snapshot')
    provider = StageBoyue(settings) if live else None
    if live:
        provider.validate_configuration()
        if urlsplit(provider.url).hostname != 'apicz.boyuerichdata.com':
            raise ValueError('unexpected authorized provider host')
    run = Run(settings, dest, provider, input_bytes=patient.read_bytes(), clinical_as_of=ledger['clinical_as_of'],
              knowledge_cutoff=ledger['knowledge_cutoff'])
    if (run.input_sha256 != ledger['input_sha256']
            or [s.model_dump(mode='json') for s in run.spans] != read(folder / 'sources/patient.json')):
        raise ValueError('archived patient sources do not match the supplied input')
    evidence = read(folder / 'sources/evidence.json')
    if any(hashlib.sha256(e['excerpt'].encode()).hexdigest() != e['content_sha256'] for e in evidence):
        raise ValueError('archived evidence excerpt does not match its fingerprint')
    run.evidence = [EvidenceItem.model_validate(row) for row in evidence]
    run.retrieval.registry = SimpleNamespace(items=run.evidence)
    run.retrieval.records = [EvidenceAccess.model_validate(row) for row in read(folder / 'sources/retrieval.json')]
    prepared = Preparation(limitations=['自动准备不可用，后续角色以原始病历为依据。'])
    for stage in ('prepare', *ClinicalRoles):
        path = folder / 'roles' / stage
        record = read(path / 'record.json')
        raw = read(path / 'output.json') if (path / 'output.json').exists() else None
        if (record not in ledger['stages'] or record['stage'] != stage
                or (digest(raw) if raw is not None else None) != record['output_sha256']):
            raise ValueError(f'archived {stage} output does not match its execution')
        if stage == 'prepare':
            if raw is not None:
                prepared = Preparation.model_validate(raw)
        else:
            opinion = SPECIALTY_MODELS[stage].model_validate(raw) if raw else None
            run.specialists.append(SpecialistRun(record=RoleExecutionRecord.model_validate(record), opinion=opinion))
    run.pharmacy_targets = collect_targets(prepared, run.specialists[:-1])
    run.write('origin.private.json', dict(historical_run=folder.name, patient=run.input_sha256,
              evidence=digest(evidence), clinical_as_of=run.clinical_as_of, knowledge_cutoff=run.knowledge_cutoff,
              original_source=ledger['source_sha256'], current_source=run.source_hash, model=settings.model_name,
              inputs={s.record.role:s.record.output_sha256 for s in run.specialists}))
    return run, prepared


class Captured(Exception):
    pass


def capture(run, invoke):
    """Obtain the production stage context and validators without dispatching a request."""
    context = {}
    def intercept(stage, role, schema, prompt_file, payload, *, check, refs=None):
        refs = refs or LocalReferences()
        from mdt_v10_multi.chair_schema import ChairSynthesis
        from mdt_v10_multi.recovery import SemanticChairRecovery
        recovery_type = SemanticChairRecovery if stage == 'orchestrator' and schema is ChairSynthesis else CandidateRecovery
        recovery = recovery_type(stage, schema, refs, payload, validate=check)
        context.update(stage=stage, refs=refs, schema=schema, payload=payload, recovery=recovery,
                       prompt=stage_prompt((PROMPTS / prompt_file).read_text(), payload, stage))
        raise Captured()
    with patch.object(run, 'generate', intercept):
        try:
            invoke()
        except Captured:
            return context
    raise ValueError('stage was not reached')


def saved_request(folder, call):
    request = read(folder / 'roles' / call['stage'] / f"request_{call['attempt']}.json")
    if (hashlib.sha256(request['prompt'].encode()).hexdigest() != call['prompt_sha256']
            or hashlib.sha256(json.dumps(request['schema'], sort_keys=True).encode()).hexdigest() != call['schema_sha256']):
        raise ValueError('archived prompt or schema does not match its dispatch')
    return request


def review_snapshot(run, folder, stages):
    """Restore the pharmaceutical coverage and notices that were visible before re-review."""
    view = copy(run)
    view.stages = [RoleExecutionRecord.model_validate(row) for row in stages]
    reconciliation = read(folder / 'roles/oncology_pharmacy/reconciliation.json')
    view.pharmacy_targets = [PharmacyTarget.model_validate(t) for t in reconciliation['targets']]
    view.reconciliation_checks = [PharmacyCheck.model_validate(c) for c in reconciliation['checks']]
    view.delta_targets, view.delta_checks, view.delta_isolations = [], [], []
    for i, record in enumerate(view.stages):
        if record.stage != 'pharmacy_delta' or not record.draft_sha256:
            continue
        chair = 'revise' if any(r.stage == 'revise' for r in view.stages[:i]) else 'orchestrator'
        original = read(folder / 'roles' / chair / 'output.json')
        if digest(original) != record.draft_sha256:
            raise ValueError('pharmacy delta does not match the submitted chair draft')
        view.delta_targets = delta_targets(MDTDraft.model_validate(original).actions, view.pharmacy_targets, owner='chair_delta')
        if record.isolated_items:
            refs = read(folder / 'roles/pharmacy_delta/references.json')
            if (refs['run_id'] != folder.name or refs['input_sha256'] != run.input_sha256
                    or refs['stage'] != record.stage or refs['draft_sha256'] != record.draft_sha256):
                raise ValueError('pharmacy references do not belong to the archived request')
            view.delta_isolations = bind_delta_isolations(record.isolated_items, view.delta_targets, refs['targets'])
        if record.output_sha256:
            delta = read(folder / 'roles/pharmacy_delta/output.json')
            if digest(delta) != record.output_sha256:
                raise ValueError('pharmacy delta output does not match its fingerprint')
            view.delta_checks = PharmacyDeltaOutput.model_validate(delta).checks
    return view


def archived_re_review(run, folder, source):
    """Build the output decoder from a paired archive. This never certifies a new review."""
    ledger = read(folder / 'execution.json')
    upstream = ledger if source == folder else read(source / 'execution.json')
    if (ledger['input_sha256'] != run.input_sha256 or upstream['input_sha256'] != run.input_sha256
            or ledger['run_id'] != folder.name or upstream['run_id'] != source.name):
        raise ValueError('re-review archive does not belong to the supplied source run')
    initial = read(source / 'drafts/initial.json')
    review = read(source / 'drafts/initial_review.json')
    record = read(source / 'roles/evidence_auditor/record.json')
    if (record not in upstream['stages'] or record != review['execution']
            or record['stage'] != 'evidence_auditor' or record['role'] != 'evidence_auditor'
            or review.get('run_id', source.name) != source.name
            or record['execution_status'] != 'completed' or record['draft_sha256'] != digest(initial)
            or review['draft_sha256'] != digest(initial)
            or not any(1 <= i <= len(upstream['model_calls'])
                       and upstream['model_calls'][i-1]['stage'] == record['stage']
                       and upstream['model_calls'][i-1]['draft_sha256'] == record['draft_sha256']
                       and upstream['model_calls'][i-1]['status'] == 'completed' for i in record['call_indices'])):
        raise ValueError('initial review does not match the archived initial draft and execution')
    if source != folder:
        origin = read(folder / 'origin.private.json')
        snapshots = origin['snapshots']
        if (origin['history'] != source.name or origin['original_input_sha256'] != run.input_sha256
                or origin['historical_commit'] != upstream['commit'] or origin['historical_source_sha256'] != upstream['source_sha256']
                or any(origin[key] != upstream[key] or ledger[key] != upstream[key] for key in ('clinical_as_of', 'knowledge_cutoff'))
                or origin['patient'] != digest(read(source / 'sources/patient.json'))
                or origin['evidence'] != digest(read(source / 'sources/evidence.json'))
                or any(snapshots[s] != read(source / 'roles' / s / 'record.json')['output_sha256']
                       for s in ('prepare', *ClinicalRoles))
                or snapshots['initial'] != digest(initial) or digest(read(folder / 'drafts/historical.json')) != digest(initial)
                or digest(read(folder / 'drafts/historical_review.json')) != digest(review)):
            raise ValueError('re-review component does not match its archived source snapshots')
        review_hash = snapshots['initial_review']
    else:
        review_hash = upstream.get('review_sha256', {}).get('evidence_auditor')
    if review_hash != digest(review):
        raise ValueError('initial review does not match its archived fingerprint')

    current = read(folder / 'drafts/revision.json')
    reviewed = read(folder / 'roles/re_review/record.json')
    if (reviewed not in ledger['stages'] or reviewed['stage'] != 're_review' or reviewed['role'] != 'evidence_auditor'
            or reviewed['draft_sha256'] != digest(current)):
        raise ValueError('re-review does not match the archived revision')
    edits = DraftRevision.model_validate(read(folder / 'drafts/revision_edits.json'))
    if source == folder:
        run = review_snapshot(run, folder, ledger['stages'][:ledger['stages'].index(reviewed)])
    payload, refs, check = run.audit_inputs(MDTDraft.model_validate(current), initial=initial,
                                          prior=ReviewRecord.model_validate(review), edits=edits)
    request_path = folder / 'roles/re_review/request_1.json'
    if request_path.is_file():
        first = ledger['model_calls'][reviewed['call_indices'][0] - 1]
        if first['stage'] != 're_review' or first['attempt'] != 1 or first['draft_sha256'] != digest(current):
            raise ValueError('re-review request does not match its dispatch')
        prompt = saved_request(folder, first)['prompt']
        visible = json.loads(prompt.split(INPUT_SEPARATOR, 1)[1])
        expected = {k: v for k, v in payload.items() if k not in ('draft_sha256', 'prior_draft_sha256') or k in visible}
        if digest(visible) != digest(expected):
            raise ValueError('archived re-review input differs from the paired clinical and pharmacy snapshots')
    else:
        # Early split archives kept the accepted canonical edit submission instead of request_1.
        revisions = read(folder / 'roles/revise/candidates.json')
        revision_record = read(folder / 'roles/revise/record.json')
        if (source == folder or revision_record not in ledger['stages'] or revision_record['stage'] != 'revise'
                or revision_record['role'] != 'orchestrator' or revision_record['execution_status'] != 'completed'
                or revision_record['draft_sha256'] != digest(initial) or revision_record['output_sha256'] != digest(current)
                or revisions[-1]['status'] != 'accepted'
                or DraftRevision.model_validate(revisions[-1]['value']) != edits):
            raise ValueError('re-review lacks a matching archived revision submission')
    return dict(payload=payload, refs=refs, recovery=CandidateRecovery('re_review', ReReviewOutput, refs, payload, validate=check))


def stage_context(run, prep, folder, stage, *, source_run=None):
    if stage == 'prepare':
        with patch.object(run, 'evidence', []):
            return capture(run, run.prepare)
    if stage in ClinicalRoles:
        upstream = () if stage in Foundation else run.specialists[:3] if stage in Local else run.specialists[:5]
        return capture(run, lambda: run.specialist(stage, prep, upstream))
    if stage == 'orchestrator':
        return capture(run, lambda: run.chair(prep))
    if stage == 'pharmacy_delta':
        draft = MDTDraft.model_validate(read(folder / 'roles/orchestrator/output.json'))
        with patch.object(run, 'delta_attempted', False):
            return capture(run, lambda: run.review_changes(draft))
    if stage == 're_review':
        return archived_re_review(run, folder, source_run or folder)
    if stage == 'evidence_auditor':
        initial = MDTDraft.model_validate(read(folder / 'drafts/initial.json'))
        stages = read(folder / 'execution.json')['stages']
        before_audit = stages[:next(i for i, r in enumerate(stages) if r['stage'] == stage)]
        view = review_snapshot(run, folder, before_audit)
        return capture(view, lambda: view.audit(initial))
    raise ValueError(f'unsupported archive stage {stage}')


def import_old(raw, context):
    """Translate *exact* old canonical references only at the archived wire boundary."""
    copy = deepcopy(raw)
    mapped = []
    paths = context['refs'].by_path
    if context['recovery'].stage == 'orchestrator':
        # Archive migration only. Preserve the exact linkage declared in the old
        # submission. Missing and dangling references still reach the validator.
        actions = copy.get('actions', [])
        keys = {}
        for i, action in enumerate(actions):
            if 'action_id' not in action:
                continue
            identifier = action.pop('action_id')
            if identifier is None:
                continue
            if not isinstance(identifier, str) or not re.fullmatch(r'A[1-9][0-9]*', identifier) or identifier in keys:
                raise OutputValidationError('ambiguous or invalid archived action identity')
            keys[identifier] = key = 'archived_' + identifier.lower()
            action['action_key'] = key
            mapped.append(dict(path=['actions', i, 'action_id'], original=identifier, current=key))
        for section in ('sequence', 'decision_gaps'):
            for i, row in enumerate(copy.get(section, [])):
                if 'action_ids' in row:
                    old = row.pop('action_ids')
                    row['action_refs'] = [keys.get(ref, ref) for ref in old]
                    mapped.append(dict(path=[section, i, 'action_ids'], original=old, current=row['action_refs']))
    for key in ('findings', 'specialist_dispositions', 'checks'):
        where = ['specialty_details', 'checks'] if key == 'checks' and 'specialty_details' in copy else [key]
        rows = copy.get('specialty_details', copy).get(key, []) if key == 'checks' else copy.get(key, [])
        for i, row in enumerate(rows):
            old = row['target']
            if old in paths:
                row['target'] = paths[old]
                mapped.append(dict(path=[*where, i, 'target'], original=old, current=row['target']))
    if 'resolved_prior_findings' in copy:
        positions = copy.pop('resolved_prior_findings')
        if 'resolved_finding_ids' in copy:
            raise OutputValidationError('ambiguous archived finding references')
        by_position = {i: identifier for identifier, i in context['recovery'].contract.findings.items()}
        if not isinstance(positions, list) or any(type(i) is not int or i not in by_position for i in positions):
            raise OutputValidationError('archived finding positions must be integers from the prior review')
        copy['resolved_finding_ids'] = [by_position[i] for i in positions]
        mapped.append(dict(path=['resolved_prior_findings'], original=positions, current=copy['resolved_finding_ids']))
    return copy, mapped


def geometry(candidate):
    return {k: len(v) for k,v in candidate.items() if isinstance(v,list)}


def original_locations(raw, context, error):
    if not error:
        return []
    # Pydantic emits one standalone location line for each invalid typed list member.
    if positions := re.findall(r'^resolved_prior_findings(?:\.(\d+))?$', error, flags=re.MULTILINE):
        return ['resolved_prior_findings' + ('/' + pos if pos else '') for pos in positions]
    if match := re.match(r'actions/(\d+):', error):
        field = 'components' if 'components' in error else 'procedure'
        return [f'proposed_actions/{match[1]}/{field}']
    if 'exact ID from available_guidelines' in error:
        ids = {x['corpus_id'] for x in context['payload']['available_guidelines']}
        return [f'evidence_tasks/{i}/corpus_ids' for i,t in enumerate(raw['evidence_tasks']) if set(t['corpus_ids']) - ids]
    if 'PubMed fallback' in error:
        return [f'evidence_tasks/{i}/fallback_terms' for i,t in enumerate(raw['evidence_tasks'])
                if t['provider'] != 'pubmed' and t.get('fallback_terms')]
    if 'no_action_reason' in error:
        return ['actions','no_action_reason',*[f'sequence/{i}/action_ids' for i,step in enumerate(raw['sequence']) if step['action_ids']]]
    if 'pharmacy check must cite' in error:
        targets = {t.id:t for t in context['refs'].pharmacy}
        return [f'specialty_details/checks/{i}/p_refs' for i,c in enumerate(raw['specialty_details']['checks'])
                if not set(c['p_refs']).intersection(targets[c['target']].p_refs)]
    if 'distinct completed opinion' in error or 'supplied target' in error:
        key = 'findings' if 'findings' in raw else 'specialist_dispositions'
        return [f'{key}/{i}/target' for i,row in enumerate(raw[key]) if row['target'] not in context['refs'].by_path]
    if 'source_opinion' in error:
        allowed = context['payload']['source_opinion_targets']
        return [f'findings/{i}/scope' for i,row in enumerate(raw['findings']) if row.get('scope')=='source_opinion'
                and context['refs'].by_path.get(row['target']) not in allowed]
    return []  # Keep the original diagnostic when its location cannot be established.


def indexed_candidate(entry):
    stage, attempt = entry['stage'], entry['attempt']
    if type(attempt) is not int or attempt not in (1, 2):
        raise ValueError('invalid indexed attempt')
    path = Path(entry['run']) / 'roles' / stage
    records = []
    for name, key in [('candidates', 'candidate_file_sha256'), ('provider_outputs', 'provider_file_sha256')]:
        data = (path / f'{name}.json').read_bytes()
        if hashlib.sha256(data).hexdigest() != entry[key]:
            raise ValueError('indexed candidate or provider receipt fingerprint differs')
        records.append(json.loads(data)[attempt-1])
    original, wire = records
    if (original['stage'] != stage or wire['stage'] != stage or original['attempt'] != attempt
            or original['status'] != entry['original_status'] or original['error'] != entry['original_error']
            or hashlib.sha256(wire['wire_arguments'].encode()).hexdigest() != entry['wire_sha256']):
        raise ValueError('index differs from the archived candidate or provider receipt')
    if 'call' in entry and not matches_completion(entry['call'], wire):
        raise ValueError('indexed provider response does not belong to the dispatch')
    raw = original['value']
    submitted = json.loads(wire['wire_arguments'])
    if 'execution_id' in submitted and 'execution_id' not in raw:
        # This generation archived the authenticated response and the stripped
        # candidate separately. Both files and the exact wire bytes are pinned above.
        if not isinstance(submitted.pop('execution_id'), str):
            raise ValueError('invalid archived execution identity')
    if digest(submitted) != digest(raw):
        raise ValueError('archived wire arguments do not match the candidate')
    return original


def offline_answer(context, entry, *, original=None, repair=None):
    recovery = context['recovery']
    if recovery.stage != entry['stage']:
        raise ValueError('archived stage does not match the replay contract')
    original = indexed_candidate(entry) if original is None else original
    raw, mode = original['value'], original.get('mode')
    try:
        locations = original_locations(raw, context, entry['original_error'])
    except (KeyError, TypeError, IndexError):
        locations = []  # The diagnostic names a shape absent from this archived answer.
    result = dict(stage=entry['stage'],attempt=entry['attempt'],mode=mode or 'archived_full',source_wire=entry['wire_sha256'],old=entry['original_status'],
                  original_error=entry['original_error'], original_locations=locations, exact_id_imports=[],
                  original_location_status='located' if locations else 'unlocated' if entry['original_error'] else 'none',
                  original_counts=geometry(raw))
    try:
        candidate = raw
        if mode is None:
            candidate, result['exact_id_imports'] = import_old(raw, context)
        elif mode == 'field_repair' and repair is None:
            raise ValueError('archived repair requires its original candidate and checked edit scope')
        output = recovery.submit(candidate, repair=repair, last=mode is None or entry['attempt'] == 2)
    except ValueError as exc:
        result.update(result='rejected', error=str(exc))
        return result,None
    result.update(result='partial' if recovery.isolated else 'accepted', output=digest(output),
                  output_counts=geometry(output.model_dump()), isolated=[s.model_dump() for s in recovery.isolated])
    return result,output


def events(targets):
    meds = [t for t in targets if t.kind=='actual_medication']
    return dict(events=len(meds), conflicts=sum(len({r.medication.status for r in t.medication_reports})>1 for t in meds),
                source_counts=dict(Counter(r.role for t in meds for r in t.medication_reports)))


def replays(run, prepared, folder, entries, *, source_run=None):
    results, outputs = [], {}
    ledger = read(folder / 'execution.json')
    if len({(r['stage'], r['attempt']) for r in entries}) != len(entries):
        raise ValueError('duplicate indexed candidate')
    previous = {}
    for entry in sorted(entries, key=lambda row: row['call_number']):
        stage, ordinal = entry['stage'], entry['call_number']
        saved = read(folder / 'roles' / stage / 'record.json')
        if (Path(entry['run']).resolve() != folder.resolve() or type(ordinal) is not int
                or not 1 <= ordinal <= len(ledger['model_calls']) or ordinal not in saved['call_indices']
                or saved not in ledger['stages'] or saved['stage'] != stage
                or digest(entry['call']) != digest(ledger['model_calls'][ordinal-1]) or entry['call']['stage'] != stage
                or entry['call']['attempt'] != entry['attempt'] or entry['input'] != run.input_sha256
                or entry['commit'] != ledger['commit'] or entry['source'] != ledger['source_sha256']):
            raise ValueError('indexed candidate does not match its original dispatch')
        original = indexed_candidate(entry)
        mode = original.get('mode')
        if mode is not None and mode not in (('initial',) if entry['attempt'] == 1 else ('regenerate', 'field_repair')):
            raise ValueError('invalid archived candidate mode for indexed attempt')
        request = None
        if mode or (folder / 'roles' / stage / f"request_{entry['attempt']}.json").exists():
            request = saved_request(folder, entry['call'])
        repair = None
        if mode == 'field_repair':
            if stage not in previous:
                raise ValueError('indexed field repair has no paired first attempt')
            context, first_prompt = previous[stage]
            repair = context['recovery'].repair
            if (repair is None or [list(p.path) for p in repair.issues] != original.get('allowed_fields')
                    or repair.prompt(first_prompt) != request['prompt']
                    or StageBoyue(run.config, api_key='offline')._parameters(repair.schema) != request['schema']):
                raise ValueError('archived field repair scope differs from the reconstructed contract')
        else:
            context = stage_context(run, prepared, folder, stage, source_run=source_run)
        payload = context['payload']
        if (saved['p_refs'] != [x['id'] for x in payload['patient_spans']] or saved['e_refs'] != [x['id'] for x in payload['evidence']]
                or stage == 're_review' and entry['call']['draft_sha256'] != payload['draft_sha256']):
            raise ValueError('indexed dispatch differs from its source or draft snapshot')
        result, output = offline_answer(context, entry, original=original, repair=repair)
        if mode == 'initial':
            previous[stage] = (context, request['prompt'])
        if output is not None:
            outputs[stage,entry['attempt']]=output
        results.append(result)
    notes={}
    if not prepared.actual_medications and ('prepare',2) in outputs and ('primary_oncology',2) in outputs:
        prep,onc = outputs['prepare',2],outputs['primary_oncology',2]
        restored=[r.model_copy(update={'opinion':onc}) if r.record.role=='primary_oncology' else r for r in run.specialists[:-1]]
        pharm=run.specialists[-1].opinion.specialty_details
        new=collect_targets(prep,restored)
        supplement, checks=supplement_reconciliation(prepared,run.specialists[:-1],pharm,run.pharmacy_targets,
                                                     {e.id:e for e in run.evidence})
        notes.update(original=events(run.pharmacy_targets), prepare=len(prep.actual_medications),
                     oncology=len(onc.specialty_details.actual_medications), pharmacist=len(pharm.reconciled_medications),
                     restored=events(new), restored_with_pharmacist=events(collect_targets(prep,restored,reconciled=pharm.reconciled_medications)),
                     pharmacist_fallback=events(supplement), fallback_check_states=dict(Counter(c.status for c in checks if c.target.startswith('actual_medications/'))))
    assert not run.budget.calls
    run.write('replay.private.json',dict(candidates=results,medications=notes,provider_requests=0))


def recovered_chair(run,prep,folder,entries):
    ctx=stage_context(run,prep,folder,'orchestrator')
    entry,=[e for e in entries if e['stage']=='orchestrator' and e['attempt']==2]
    result, draft = offline_answer(ctx,entry)
    assert result['result']=='partial'
    draft=draft.model_copy(update={'unresolved_items':ctx['recovery'].isolated})
    raw=read(folder/'roles/orchestrator/candidates.json')[1]['value']
    assert len(draft.actions)==len(raw['actions'])==17 and len(draft.sequence)==len(raw['sequence'])==6
    assert draft.sequence==MDTDraft.model_validate(raw).sequence
    assert len(draft.specialist_dispositions)==12 and len(draft.unresolved_items)==1
    for persisted, submitted in zip(draft.actions, MDTDraft.model_validate(raw).actions, strict=True):
        assert persisted.model_dump(exclude={'pharmacy_review_status','pharmacy_match'})==submitted.model_dump(exclude={'pharmacy_review_status','pharmacy_match'})
    run.write('drafts/recovered.json', draft)
    run.write('isolation.private.json', dict(original_wire=entry['wire_sha256'], adjudicated_target=None,
              selected=digest(draft), checked_actions=17,checked_steps=6,bound_dispositions=12,
              unresolved=[x.model_dump() for x in draft.unresolved_items]))
    return draft


def replay_specialist(run, prepared, folder, stage, control=None):
    """Replay the first specialty submission bound to its archived request and provider receipt."""
    path = folder / 'roles' / stage
    request = read(path / 'request_1.json')
    record = read(path / 'record.json')
    call = read(folder / 'execution.json')['model_calls'][record['call_indices'][0] - 1]
    wire = read(path / 'provider_outputs.json')[0]
    original = read(path / 'candidates.json')[0]
    if not (call['stage'] == wire['stage'] == original['stage'] == stage and call['attempt'] == original['attempt'] == 1
            and call['prompt_sha256'] == hashlib.sha256(request['prompt'].encode()).hexdigest()
            and call['schema_sha256'] == hashlib.sha256(json.dumps(request['schema'], sort_keys=True).encode()).hexdigest()
            and wire['returned_function'] and wire['returned_function'] == wire['expected_function']
            and wire['finish_reason'] in ('tool_calls', 'stop') and matches_completion(call, wire)
            and digest(json.loads(wire['wire_arguments'])) == digest(original['value'])):
        raise ValueError('archived request, candidate and provider receipt must match')
    context = stage_context(run, prepared, folder, stage)
    source_view = json.loads(request['prompt'].split(INPUT_SEPARATOR, 1)[1])
    if source_view != context['payload']:
        raise ValueError('archived specialty input differs from the supplied snapshot')
    recovery = context['recovery']
    try:
        recovery.submit(original['value'])
    except ValueError:
        pass  # submit retained the outcome and every allowed edit in its receipt.
    receipt = {'source_wire_sha256': hashlib.sha256(wire['wire_arguments'].encode()).hexdigest(),
               'historical_status': original['status'], 'submission_only': recovery.attempts[-1],
               'provider_requests': len(run.budget.calls)}
    if control is not None:
        if not recovery.repair:
            raise ValueError('the original has no authorized repair slots')
        patch_values = read(control)
        try:
            recovery.submit(patch_values, repair=recovery.repair, last=True)
        except ValueError:
            pass
        receipt['constructed_structural_control'] = recovery.attempts[-1]
    run.write('specialist-replay.private.json', receipt)


def single_repair(run, prep, folder, entries):
    ctx=stage_context(run,prep,folder,'prepare')
    entry,=[e for e in entries if e['stage']=='prepare' and e['attempt']==1]
    wire=read(folder/'roles/prepare/provider_outputs.json')[0]['wire_arguments']
    assert hashlib.sha256(wire.encode()).hexdigest()==entry['wire_sha256']
    original=json.loads(wire)
    original.pop('execution_id')
    recovery=ctx['recovery']
    try:
        recovery.submit(original)
    except LocalError:
        pass
    repair=recovery.repair
    assert repair and all(p.path[0]=='evidence_tasks' and p.path[-1]=='corpus_ids' for p in repair.issues)
    provider=run.provider
    provider.stage='prepare'
    prompt=provider.prepare_request_prompt(repair.prompt(ctx['prompt']))
    body=provider._body(repair.schema,prompt)
    schema=body['tools'][0]['function']['parameters']
    run.budget.start_stage('prepare',schema,())
    run.budget.operation = 'field_repair'
    run.write('request.private.json',dict(prompt=prompt,schema=schema))
    run._response_start=0
    estimated=provider.estimate_input_tokens(response_model=repair.schema,prompt=prompt)
    estimated,timeout=run.budget.before_request(prompt,estimated)
    started=time.monotonic()
    response=None
    record=dict(original_wire=entry['wire_sha256'], semantic_original=digest(repair.original), allowed=[p.path for p in repair.issues])
    error=None
    try:
        response=provider.complete(stage='prepare',response_model=repair.schema,prompt=prompt,timeout_seconds=timeout)
        if response.invalid_reason:
            raise OutputValidationError(response.invalid_reason)
        candidate=repair.apply(response.value)
        restored=deepcopy(candidate)
        for p in repair.issues:
            at(restored,p.path[:-1])[p.path[-1]]=at(repair.original,p.path)
        assert restored==repair.original
        output=recovery.submit(response.value,repair=repair,last=True)
        record.update(accepted=not bool(recovery.isolated),isolated=len(recovery.isolated),non_target_changes=0,counts=geometry(output.model_dump()))
        run.write('repaired.private.json',output)
    except Exception as exc:
        error=f'{type(exc).__name__}: {exc}'
        record.update(accepted=False,error=error)
    finally:
        run.budget.record(stage='prepare',estimated=estimated,started=started,usage=response.usage if response else None,
                          model_name=response.model_name if response else None,finish_reason=response.finish_reason if response else None,error=error)
        run.write('provider_outputs.private.json',provider.responses)
        run.write('result.private.json',record)
        run.checkpoint('component_finished')


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mode',choices=['offline','offline-role','isolate','live-repair','live-chair','live-audit'])
    for name in ('run','input','out'):
        ap.add_argument('--'+name,type=Path,required=True)
    ap.add_argument('--index', type=Path, help='Immutable historical candidate index for the indexed modes.')
    ap.add_argument('--source-run', type=Path, help='Full source run for a separately archived offline re-review component.')
    ap.add_argument('--stage', choices=ClinicalRoles, help='Saved specialty for offline-role.')
    ap.add_argument('--control', type=Path, help='Optional local constructed patch for offline-role.')
    args=ap.parse_args()
    if args.mode == 'offline-role' and not args.stage:
        ap.error('offline-role requires --stage')
    if args.mode != 'offline-role' and (args.stage or args.control or not args.index):
        ap.error('indexed modes require --index; --stage and --control apply to offline-role')
    if args.source_run and args.mode != 'offline':
        ap.error('--source-run applies only to offline re-review')
    os.umask(0o077)
    live=args.mode.startswith('live-')
    run,prep=load_run(args.source_run or args.run,args.input,args.out,live=live)
    if args.mode == 'offline-role':
        replay_specialist(run, prep, args.run, args.stage, args.control)
        print(args.mode, run.run_dir.name, 'model requests', len(run.budget.calls))
        return
    entries=[r for r in read(args.index) if Path(r['run'])==args.run.resolve()]
    if not entries:
        raise ValueError('no immutable candidate index for this run')
    if args.mode=='offline':
        if args.source_run and any(entry['stage'] != 're_review' for entry in entries):
            ap.error('a separate source run requires a re-review-only component')
        replays(run,prep,args.run,entries,source_run=args.source_run)
    elif args.mode=='live-repair':
        single_repair(run,prep,args.run,entries)
    elif args.mode=='live-chair':
        draft=run.chair(prep)
        run.write('result.private.json',dict(accepted=draft is not None,selected=digest(draft) if draft else None,
                  actions=len(draft.actions) if draft else 0,sequence=len(draft.sequence) if draft else 0))
    else:
        draft=recovered_chair(run,prep,args.run,entries)
        if args.mode=='live-audit':
            review=run.audit(draft)
            run.write('independent_review.private.json',review)
            run.write('result.private.json',dict(paired=run.audit_matches(draft,review),selected=digest(draft),
                      findings=len(review.findings) if review.findings is not None else None,
                      material=len(review.material_findings) if run.audit_matches(draft,review) else None))
    if live:
        run.checkpoint('component_finished')
    print(args.mode,run.run_dir.name,'model requests',len(run.budget.calls))


if __name__=='__main__':
    main()
