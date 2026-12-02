"""Component diagnostics on a named, authorized local snapshot. Offline unless an explicit live mode is chosen."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import EvidenceItem
from mdt_v10_multi.budget import INPUT_SEPARATOR, MultiConfig, StageBoyue
from mdt_v10_multi.evidence import EvidenceAccess
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import (ClinicalRoles, Foundation, Local, MDTDraft, PharmacyDeltaOutput,
                                 Preparation, RoleExecutionRecord, SPECIALTY_MODELS, SpecialistRun)
from mdt_v10_multi.pharmacy import collect_targets, delta_targets, supplement_reconciliation
from mdt_v10_multi.pipeline import PROMPTS, Run, digest, validate_refs
from mdt_v10_multi.recovery import CandidateRecovery, LocalError, at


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
    assert run.input_sha256 == ledger['input_sha256']
    assert [s.model_dump(mode='json') for s in run.spans] == read(folder / 'sources/patient.json')
    evidence = read(folder / 'sources/evidence.json')
    assert all(hashlib.sha256(e['excerpt'].encode()).hexdigest() == e['content_sha256'] for e in evidence)
    run.evidence = [EvidenceItem.model_validate(row) for row in evidence]
    run.retrieval.registry = SimpleNamespace(items=run.evidence)
    run.retrieval.records = [EvidenceAccess.model_validate(row) for row in read(folder / 'sources/retrieval.json')]
    prepared = Preparation(limitations=['自动准备不可用，后续角色以原始病历为依据。'])
    for stage in ('prepare', *ClinicalRoles):
        path = folder / 'roles' / stage
        record = read(path / 'record.json')
        assert record in ledger['stages']
        raw = read(path / 'output.json') if (path / 'output.json').exists() else None
        assert (digest(raw) if raw is not None else None) == record['output_sha256']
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
        p, e = ({item['id'] for item in payload[key]} for key in ('patient_spans', 'evidence'))
        def validate(value):
            validate_refs(value, p, e)
            return check(value)
        recovery = CandidateRecovery(stage, schema, refs, payload, lambda v: validate_refs(v, p, e), validate)
        context.update(stage=stage, refs=refs, schema=schema, payload=payload, recovery=recovery,
                       prompt=(PROMPTS / prompt_file).read_text() + INPUT_SEPARATOR +
                              json.dumps(payload, ensure_ascii=False, separators=(',', ':')))
        raise Captured()
    with patch.object(run, 'generate', intercept):
        try:
            invoke()
        except Captured:
            return context
    raise ValueError('stage was not reached')


def stage_context(run, prep, folder, stage):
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
    if stage == 'evidence_auditor':
        initial = MDTDraft.model_validate(read(folder / 'drafts/initial.json'))
        path = folder / 'roles/pharmacy_delta/output.json'
        if path.exists():
            chair = MDTDraft.model_validate(read(folder / 'roles/orchestrator/output.json'))
            run.delta_targets = delta_targets(chair.actions, run.pharmacy_targets, owner='chair_delta')
            run.delta_checks = PharmacyDeltaOutput.model_validate(read(path)).checks
        return capture(run, lambda: run.audit(initial))
    raise ValueError(f'unsupported archive stage {stage}')


def import_old(raw, context):
    """Translate *exact* old canonical references only at the archived wire boundary."""
    copy = deepcopy(raw)
    mapped = []
    paths = context['refs'].by_path
    for key in ('findings', 'specialist_dispositions', 'checks'):
        where = ['specialty_details', 'checks'] if key == 'checks' and 'specialty_details' in copy else [key]
        rows = copy.get('specialty_details', copy).get(key, []) if key == 'checks' else copy.get(key, [])
        for i, row in enumerate(rows):
            old = row['target']
            if old in paths:
                row['target'] = paths[old]
                mapped.append(dict(path=[*where, i, 'target'], original=old, current=row['target']))
    if 'resolved_prior_findings' in copy:
        copy['resolved_finding_ids'] = [f'F{i+1:03d}' for i in copy.pop('resolved_prior_findings')]
        mapped.append(dict(path=['resolved_prior_findings'], current='resolved_finding_ids'))
    return copy, mapped


def geometry(candidate):
    return {k: len(v) for k,v in candidate.items() if isinstance(v,list)}


def original_locations(raw, context, error):
    if not error:
        return []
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
    raise ValueError('unclassified historical error; preserve the error before continuing')


def offline_answer(context, entry):
    folder, stage, i = Path(entry['run']), entry['stage'], entry['attempt']-1
    path = folder / 'roles' / stage
    for name,key in [('provider_outputs','provider_file_sha256'), ('candidates','candidate_file_sha256')]:
        assert hashlib.sha256((path / f'{name}.json').read_bytes()).hexdigest() == entry[key]
    original = read(path/'candidates.json')[i]
    wire = read(path/'provider_outputs.json')[i]
    assert hashlib.sha256(wire['wire_arguments'].encode()).hexdigest() == entry['wire_sha256']
    raw = original['value']
    imported, mapping = import_old(raw, context)
    recovery = context['recovery']
    locations = original_locations(raw, context, entry['original_error'])
    assert bool(locations) == bool(entry['original_error'])
    result = dict(stage=stage,attempt=i+1,source_wire=entry['wire_sha256'],old=entry['original_status'],
                  original_error=entry['original_error'], original_locations=locations, exact_id_imports=mapping,
                  original_counts=geometry(raw))
    try:
        output = recovery.submit(imported, last=True)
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


def replays(run, prepared, folder, entries):
    results, outputs = [], {}
    for entry in entries:
        stage=entry['stage']
        context=stage_context(run, prepared, folder, stage)
        saved_role=read(folder/'roles'/stage/'record.json')
        assert saved_role['p_refs']==[x['id'] for x in context['payload']['patient_spans']]
        assert saved_role['e_refs']==[x['id'] for x in context['payload']['evidence']]
        result, output=offline_answer(context,entry)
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
    run.write('request.private.json',dict(prompt=prompt,schema=schema))
    run._response_start=0
    estimated=provider.estimate_input_tokens(response_model=repair.schema,prompt=prompt)
    estimated,timeout=run.budget.before_request(prompt,estimated)
    started=time.monotonic()
    response=None
    record=dict(original_wire=entry['wire_sha256'], allowed=[p.path for p in repair.issues])
    error=None
    try:
        response=provider.complete(stage='prepare',response_model=repair.schema,prompt=prompt,timeout_seconds=timeout)
        if response.invalid_reason:
            raise OutputValidationError(response.invalid_reason)
        candidate=repair.apply(response.value)
        restored=deepcopy(candidate)
        for p in repair.issues:
            at(restored,p.path[:-1])[p.path[-1]]=at(original,p.path)
        assert restored==original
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
    ap.add_argument('mode',choices=['offline','isolate','live-repair','live-chair','live-audit'])
    for name in ('run','input','index','out'):
        ap.add_argument('--'+name,type=Path,required=True)
    args=ap.parse_args()
    os.umask(0o077)
    live=args.mode.startswith('live-')
    run,prep=load_run(args.run,args.input,args.out,live=live)
    entries=[r for r in read(args.index) if Path(r['run'])==args.run.resolve()]
    if not entries:
        raise ValueError('no immutable candidate index for this run')
    if args.mode=='offline':
        replays(run,prep,args.run,entries)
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
                      findings=len(review.findings),material=len(review.material_findings)))
    if live:
        run.checkpoint('component_finished')
    print(args.mode,run.run_dir.name,'model requests',len(run.budget.calls))


if __name__=='__main__':
    main()
