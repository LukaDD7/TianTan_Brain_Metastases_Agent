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
from unittest.mock import patch
from urllib.parse import urlsplit

from mdt_v10.llm import OutputValidationError
from mdt_v10.models import EvidenceItem
from mdt_v10_multi.budget import INPUT_SEPARATOR, MultiConfig, StageBoyue
from mdt_v10_multi.chair_schema import (ChairNarrative, ChairSynthesis, SemanticKey, upgrade_chair_dependencies,
                                        uses_archived_chair_dependencies)
from mdt_v10_multi.development import RunArchive, revision_replay_input
from mdt_v10_multi.evidence import EvidenceAccess
from mdt_v10_multi.interface import LocalReferences, has_episode_response_ids
from mdt_v10_multi.models import (ChairReadiness, ClinicalRoles, DraftRevision, Foundation, Local, MDTDraft, PharmacyCheck,
                                 PharmacyDeltaOutput, Preparation, ReReviewOutput, ReviewRecord, RoleExecutionRecord,
                                 SPECIALTY_MODELS, SpecialistRun)
from mdt_v10_multi.pharmacy import PharmacyTarget, collect_targets, supplement_reconciliation
from mdt_v10_multi.pipeline import PROMPTS, Run, digest, submission_prompt
from mdt_v10_multi.recovery import LocalError, Repair, at
from mdt_v10_multi.validation import Problem
from scripts.v10_1_freeze_candidates import argument_sha, matches_completion, role_directories, verify_arguments


EXTERNAL_PATCH_CLOSURES = {'unavailable_patch', 'undispatched_patch', 'malformed_patch', 'truncated_patch', 'missing_tool_patch'}
ARCHIVED_EPISODE_DATE_DESCRIPTION = '从 p_refs 所支持的本疗程实际给药记录逐字复制日期，保留原精度。未记录或归属不明确时用空列表。'


def episode_date_property(schema):
    return schema.get('$defs', {}).get('TreatmentEpisode', {}).get('properties', {}).get('administration_dates_as_reported', {})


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
    archive = RunArchive(folder)
    evidence = archive.source('sources/evidence.json')
    if any(hashlib.sha256(e['excerpt'].encode()).hexdigest() != e['content_sha256'] for e in evidence):
        raise ValueError('archived evidence excerpt does not match its fingerprint')
    run.evidence = [EvidenceItem.model_validate(row) for row in evidence]
    run.retrieval.registry.restore(run.evidence)
    run.retrieval.records = [EvidenceAccess.model_validate(row) for row in archive.source('sources/retrieval.json')]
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


def capture(run, invoke, *, revision_request=None):
    """Obtain the production stage context and validators without dispatching a request."""
    context = {}
    def intercept(stage, role, schema, prompt_file, payload, *, check, refs=None):
        refs = refs or LocalReferences()
        options = {}
        if stage == 'revise' and revision_request is not None:
            payload, options = revision_replay_input(
                payload, revision_request['schema'], request_view(revision_request['prompt']))
        recovery = run.candidate_recovery(stage, schema, refs, payload, check, **options)
        if recovery.revision_scope is not None:
            prompt_file = 'revise_local.md'
        instruction = (PROMPTS / prompt_file).read_text(encoding='utf-8')
        context.update(stage=stage, refs=refs, schema=schema, payload=payload, recovery=recovery,
                       prompt=submission_prompt(instruction, payload, stage, refs, recovery,
                                                focused=run.config.upstream_interface == 'focused'))
        raise Captured()
    with patch.object(run, 'generate', intercept):
        try:
            invoke()
        except Captured:
            return context
    raise ValueError('stage was not reached')


def saved_request(folder, call, *, role_directory=None):
    directory = role_directory if role_directory is not None else folder / 'roles' / call['stage']
    request = read(directory / f"request_{call['attempt']}.json")
    if (hashlib.sha256(request['prompt'].encode()).hexdigest() != call['prompt_sha256']
            or hashlib.sha256(json.dumps(request['schema'], sort_keys=True).encode()).hexdigest() != call['schema_sha256']):
        raise ValueError('archived prompt or schema does not match its dispatch')
    return request


def request_view(prompt):
    return json.JSONDecoder().raw_decode(prompt.partition(INPUT_SEPARATOR)[2])[0]


def archived_delta_prefix(directory):
    path = directory / 'references.json'
    if not path.is_file():
        return None  # An explicitly skipped delta did not allocate references.
    prefixes = {match[1] or '' for label in read(path)['targets']
                if (match := re.fullmatch(r'(D[0-9a-f]{10}\.)?RX[0-9]+', label))}
    if len(prefixes) != 1:
        raise ValueError('archived pharmacy delta has inconsistent reference scope')
    return prefixes.pop()


def revision_base_prompt(recovery, first_prompt):
    if recovery.revision_scope is None:
        return first_prompt
    instruction = first_prompt.partition(INPUT_SEPARATOR)[0]
    visible = recovery.revision_scope.request_view(recovery.contract.schema)
    return instruction + INPUT_SEPARATOR + json.dumps(visible, ensure_ascii=False, separators=(',', ':'))


def first_dispatch(ledger, record):
    indices = record['call_indices']
    index = indices[0] if indices else None
    if type(index) is not int or not 1 <= index <= len(ledger['model_calls']):
        raise ValueError('archived stage has no matching first dispatch')
    call = ledger['model_calls'][index - 1]
    if (call['stage'] != record['stage'] or call['attempt'] != 1
            or call.get('draft_sha256') != record.get('draft_sha256')):
        raise ValueError('archived stage request does not match its dispatch')
    return call


def archived_output(directory, record, schema):
    if read(directory / 'record.json') != record:
        raise ValueError(f"archived {record['stage']} record differs from the ledger")
    if record['output_sha256'] is None:
        return None
    value = read(directory / 'output.json')
    if digest(value) != record['output_sha256']:
        raise ValueError(f"archived {record['stage']} output does not match its fingerprint")
    return schema.model_validate(value)


def reconciliation_checks(ledger, folder, receipt, targets):
    checks = [PharmacyCheck.model_validate(row) for row in receipt['checks']]
    outside_scope = [check for check in checks if check.target not in targets]
    if outside_scope:
        # Older continuations wrote the reused initial delta alongside base checks.
        # Only recognize that exact output, paired with the reused Chair draft.
        records = ledger['stages']
        chair_index = next((i for i, row in enumerate(records) if row['stage'] == 'orchestrator'), -1)
        if 0 <= chair_index < len(records) - 1:
            chair, delta = records[chair_index:chair_index + 2]
            _, directory = list(role_directories(folder, records))[chair_index + 1]
            if (not chair['call_indices'] and not delta['call_indices']
                    and delta['stage'] == 'pharmacy_delta' and delta['role'] == 'oncology_pharmacy'
                    and chair['output_sha256'] is not None and delta['draft_sha256'] == chair['output_sha256']):
                output = archived_output(directory, delta, PharmacyDeltaOutput)
                if output is not None and outside_scope == output.checks:
                    return [check for check in checks if check.target in targets]
        raise ValueError('archived reconciliation checks include a target outside the base pharmacy scope')
    return checks


def review_snapshot(run, folder, stages, *, before_delta=None):
    """Restore the pharmaceutical coverage and notices visible at the supplied ledger prefix."""
    ledger = read(folder / 'execution.json')
    if stages != ledger['stages'][:len(stages)]:
        raise ValueError('review snapshot must use a prefix of the execution ledger')
    view = copy(run)
    view.stages = []
    reconciliation = read(folder / 'roles/oncology_pharmacy/reconciliation.json')
    view.pharmacy_targets = [PharmacyTarget.model_validate(t) for t in reconciliation['targets']]
    target_ids = {target.id for target in view.pharmacy_targets}
    view.reconciliation_checks = reconciliation_checks(ledger, folder, reconciliation, target_ids)
    view.delta_targets, view.delta_checks, view.delta_isolations, view.delta_missing = [], [], [], set()

    def restore_delta(draft, expected):
        consumed = False

        def generate(stage, role, schema, prompt_file, payload, *, check, refs):
            nonlocal consumed
            if expected is None:
                raise ValueError('archived pharmacy scope lacks a recorded delta')
            record, directory = expected
            output = archived_output(directory, record, schema)
            binding = read(directory / 'references.json')
            if (binding['run_id'] != folder.name or binding['input_sha256'] != run.input_sha256
                    or binding['stage'] != stage or record['stage'] != stage or record['role'] != role
                    or binding['draft_sha256'] != record['draft_sha256']
                    or record['draft_sha256'] != payload['draft_sha256']
                    or binding['targets'] != refs.by_id):
                raise ValueError('pharmacy references do not belong to the archived request')
            if record['call_indices']:
                call = first_dispatch(ledger, record)
                visible = request_view(saved_request(folder, call, role_directory=directory)['prompt'])
                for field in ('pharmacy_targets', 'prior_pharmacy_targets'):
                    if field in visible and visible[field] != payload[field]:
                        raise ValueError('archived pharmacy request has a different review scope')
            allowed = {refs.by_id[target['id']] for target in payload['pharmacy_targets']}
            if output is not None and any(check.target not in allowed for check in output.checks):
                raise ValueError('archived pharmacy check is outside the reviewed scope')
            consumed = True
            return output, RoleExecutionRecord.model_validate(record)

        def skip(stage, role, reason):
            nonlocal consumed
            if expected is None:
                raise ValueError('archived pharmacy scope lacks a recorded skip')
            record, directory = expected
            output = archived_output(directory, record, PharmacyDeltaOutput)
            if (output is not None or record['stage'] != stage or record['role'] != role
                    or record['call_indices'] or record['execution_status'] != 'not_attempted'):
                raise ValueError('archived pharmacy skip does not match the recorded stage')
            consumed = True

        prefix = archived_delta_prefix(expected[1]) if expected else None
        with patch.object(view, 'generate', generate), patch.object(view, 'skip', skip):
            updated = view.review_changes(draft, pharmacy_prefix=prefix)
        if expected is not None and not consumed:
            raise ValueError('archived pharmacy stage does not match its chair scope')
        return updated

    def delta_draft(record):
        if chair is None:
            raise ValueError('pharmacy delta has no preceding chair draft')
        if record['draft_sha256'] == digest(chair):
            return chair
        if record['draft_sha256'] == digest(effective) or not record['call_indices'] and record['draft_sha256'] is None:
            return effective
        raise ValueError('pharmacy delta does not match its chair draft')

    stages_and_paths = [(record, directory) for record, (_, directory)
                        in zip(stages, role_directories(folder, stages), strict=True)
                        if record['stage'] != 'supplement_evidence']
    per_draft_scope = (folder / 'drafts/revision_rounds.json').is_file()
    chair = effective = None
    for i, (record, directory) in enumerate(stages_and_paths):
        stage = record['stage']
        if stage in {'orchestrator', 'revise'} and record['output_sha256']:
            chair = effective = archived_output(directory, record, MDTDraft)
            delta_follows = (i + 1 < len(stages_and_paths) and stages_and_paths[i + 1][0]['stage'] == 'pharmacy_delta'
                             or i + 1 == len(stages_and_paths) and before_delta is not None)
            if per_draft_scope and not delta_follows:
                effective = restore_delta(chair, None)
        elif stage == 'pharmacy_delta':
            effective = restore_delta(delta_draft(record), (record, directory))
        else:
            chair = effective = None
        view.stages.append(RoleExecutionRecord.model_validate(record))
    if before_delta is not None:
        return view, delta_draft(before_delta)
    return view


def archived_prior_pair(folder, ledger, occurrence, position):
    rounds = read(folder / 'drafts/revision_rounds.json')
    if not 1 <= occurrence <= len(rounds):
        raise ValueError('archived revision round is missing')
    path = folder / 'drafts/revisions' / f'round_{occurrence:03d}'
    draft = read(path / 'original.json')
    review = read(path / 'prior_review.json')
    receipt = rounds[occurrence - 1]
    draft_hash, review_hash = digest(draft), digest(review)
    if receipt['original_sha256'] != draft_hash or receipt['prior_review_sha256'] != review_hash:
        raise ValueError('revision round does not match its archived original draft and prior review')

    paths = list(role_directories(folder, ledger['stages']))
    prior_position = next((i for i in reversed(range(position))
                           if ledger['stages'][i]['stage'] in {'evidence_auditor', 're_review'}), None)
    prior_stage = 'evidence_auditor' if occurrence == 1 else 're_review'
    raw_record = review['execution']
    record = RoleExecutionRecord.model_validate(raw_record)
    if (prior_position is None or raw_record != ledger['stages'][prior_position]
            or raw_record != read(paths[prior_position][1] / 'record.json')
            or record.stage != prior_stage or record.role != 'evidence_auditor'
            or record.execution_status != 'completed' or review['findings'] is None
            or review['run_id'] != folder.name or record.draft_sha256 != draft_hash or review['draft_sha256'] != draft_hash
            or ledger.get('review_sha256', {}).get(Run.review_key(record)) != review_hash
            or not any(1 <= idx <= len(ledger['model_calls'])
                       and ledger['model_calls'][idx - 1]['stage'] == prior_stage
                       and ledger['model_calls'][idx - 1]['draft_sha256'] == draft_hash
                       and ledger['model_calls'][idx - 1]['status'] == 'completed' for idx in record.call_indices)):
        raise ValueError('revision round does not match the preceding independent review')
    if occurrence == 1:
        previous = folder / 'drafts'
        original_file, review_file = ('initial.json', 'initial_review.json')
    else:
        previous = path.with_name(f'round_{occurrence - 1:03d}')
        original_file, review_file = ('draft.json', 'review.json')
    if draft_hash != digest(read(previous / original_file)) or review_hash != digest(read(previous / review_file)):
        raise ValueError('revision round does not use the preceding archived draft and review pair')
    return draft, review, path, receipt


def archived_revision(run, prepared, folder, ledger, position, *, request=None):
    if ledger['run_id'] != folder.name or ledger['input_sha256'] != run.input_sha256:
        raise ValueError('revision archive does not belong to the supplied run')
    stages = ledger['stages']
    occurrence, directory = list(role_directories(folder, stages))[position]
    record = stages[position]
    draft, prior, _, _ = archived_prior_pair(folder, ledger, occurrence, position)
    if (record['stage'] != 'revise' or record['role'] != 'orchestrator'
            or record['draft_sha256'] != digest(draft)):
        raise ValueError('revision does not match the archived original draft')
    bindings = read(directory / 'references.json')
    report_label = next((label for label, path in bindings['targets'].items() if path == 'report'), '')
    if (bindings['run_id'] != folder.name or bindings['input_sha256'] != run.input_sha256
            or bindings['stage'] != 'revise' or bindings['draft_sha256'] != record['draft_sha256']
            or not re.fullmatch(r'T[0-9a-f]{10}\.report', report_label)):
        raise ValueError('archived revision references differ from the original draft binding')
    first = saved_request(folder, first_dispatch(ledger, record), role_directory=directory)
    if request is not None and request['schema'] != first['schema']:
        raise ValueError('archived revision regeneration has a different submission schema')
    visible = request_view(first['prompt'])
    view = review_snapshot(run, folder, stages[:position])
    view.chair_readiness = ChairReadiness.model_validate(read(folder / 'chair_readiness.json'))
    view.synthesis_mode = 'final' if view.chair_readiness.final_ready else 'provisional'
    view.revision_reference_prefix = report_label.removesuffix('report')
    review = ReviewRecord.model_validate(prior)
    view.evidence = archived_evidence(view, [row['id'] for row in visible['evidence']])
    view.medication_exposure_note = visible.get('medication_exposure_note')
    context = capture(view, lambda: view.chair(prepared, previous=MDTDraft.model_validate(draft),
                                               findings=[*review.findings, *review.unresolved_prior_findings],
                                               historical='historical_input' in visible), revision_request=request or first)
    if context['refs'].by_id != bindings['targets'] or context['payload']['draft_sha256'] != record['draft_sha256']:
        raise ValueError('revision references differ from the reconstructed request')
    return context


def archived_re_review(run, folder, source, position=None):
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

    stages = ledger['stages']
    if position is None:
        position = next(i for i, row in enumerate(stages) if row['stage'] == 're_review')
    occurrence, directory = list(role_directories(folder, stages))[position]
    reviewed = read(directory / 'record.json')
    if reviewed != stages[position] or reviewed['stage'] != 're_review' or reviewed['role'] != 'evidence_auditor':
        raise ValueError('re-review does not match the archived execution')
    hashes = ledger.get('review_sha256', {})
    rounds_path = folder / 'drafts/revision_rounds.json'
    if source == folder and rounds_path.is_file():
        prior_draft, prior_review, round_path, receipt = archived_prior_pair(folder, ledger, occurrence, position)
        current = read(round_path / 'draft.json')
        round_review = read(round_path / 'review.json')
        if (receipt['draft_sha256'] != digest(current) or receipt['review_sha256'] != digest(round_review)
                or round_review['execution'] != reviewed or round_review['draft_sha256'] != digest(current)
                or round_review['run_id'] != folder.name):
            raise ValueError('re-review round does not match the archived draft and review')
        if reviewed['execution_status'] == 'completed':
            review_key = Run.review_key(RoleExecutionRecord.model_validate(reviewed))
            if hashes.get(review_key) != digest(round_review):
                raise ValueError('re-review round does not match its execution fingerprint')
        initial, review = prior_draft, prior_review
        edits = DraftRevision.model_validate(read(round_path / 'edits.json'))
    else:
        if occurrence != 1:
            raise ValueError('later re-review lacks a round archive')
        current = read(folder / 'drafts/revision.json')
        edits = DraftRevision.model_validate(read(folder / 'drafts/revision_edits.json'))
    if reviewed['draft_sha256'] != digest(current):
        raise ValueError('re-review does not match the archived revision')
    if source == folder:
        run = review_snapshot(run, folder, stages[:position])
    prior_pharmacy = None
    visible = {}
    request_path = directory / 'request_1.json'
    if request_path.is_file():
        prompt = saved_request(folder, first_dispatch(ledger, reviewed), role_directory=directory)['prompt']
        visible = json.loads(prompt.split(INPUT_SEPARATOR, 1)[1])
        if 'prior_pharmacy_targets' in visible:
            prior_position = next(i for i, stage in enumerate(stages[:position]) if stage == review['execution'])
            prior_pharmacy = review_snapshot(run, folder, stages[:prior_position]).pharmacy_coverage()
    if request_path.is_file():
        run = copy(run)
        run.evidence = archived_evidence(run, [row['id'] for row in visible['evidence']])
    payload, refs, check = run.audit_inputs(MDTDraft.model_validate(current), initial=initial,
                                          prior=ReviewRecord.model_validate(review), edits=edits,
                                          prior_pharmacy=prior_pharmacy,
                                          include_episode_responses=has_episode_response_ids(visible))
    if request_path.is_file():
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
    return dict(payload=payload, refs=refs, recovery=run.candidate_recovery('re_review', ReReviewOutput, refs, payload, check))


def archived_evidence(run, identifiers):
    delivered = {ref for receipt in run.retrieval.records for ref in receipt.e_refs}
    items = {item.id: item for item in run.evidence}
    if len(set(identifiers)) != len(identifiers) or set(identifiers) - (items.keys() & delivered):
        raise ValueError('archived request evidence lacks an authorized source or receipt')
    return [items[key] for key in identifiers]


def stage_context(run, prep, folder, stage, *, source_run=None, position=None, request=None):
    if request is not None:
        run = copy(run)
        run.execution_kind = 'offline_replay'
        visible = request_view(request['prompt'])
        if stage != 'revise':
            run.evidence = archived_evidence(run, [row['id'] for row in visible['evidence']])
        if stage in ClinicalRoles:
            run.retrieval = copy(run.retrieval)
            records = [row for row in run.retrieval.records if row.role in {'shared', stage}]
            run.retrieval.records = records[:len(visible['retrieval_coverage'])]
            if run.retrieval.coverage(stage) != visible['retrieval_coverage']:
                raise ValueError('archived specialist retrieval coverage differs from the received prefix')
    if stage == 'prepare':
        with patch.object(run, 'evidence', []):
            return capture(run, run.prepare)
    if stage in ClinicalRoles:
        upstream = () if stage in Foundation else run.specialists[:3] if stage in Local else run.specialists[:5]
        grouped = (run.grouped_molecular if stage != 'molecular_pathology' or request is None
                   else 'specialty_details' not in request['schema'].get('properties', {}))
        with patch.object(run, 'grouped_molecular', grouped):
            return capture(run, lambda: run.specialist(stage, prep, upstream))
    if stage == 'orchestrator':
        return capture(run, lambda: run.chair(prep))
    if stage == 're_review':
        return archived_re_review(run, folder, source_run or folder, position=position)
    if stage in ('pharmacy_delta', 'evidence_auditor', 'revise'):
        ledger = read(folder / 'execution.json')
        stages = ledger['stages']
        if position is None:
            position = next(i for i, row in enumerate(stages) if row['stage'] == stage)
    if stage == 'revise':
        return archived_revision(run, prep, folder, ledger, position, request=request)
    if stage == 'pharmacy_delta':
        view, draft = review_snapshot(run, folder, stages[:position], before_delta=stages[position])
        _, directory = list(role_directories(folder, stages))[position]
        prefix = archived_delta_prefix(directory)
        return capture(view, lambda: view.review_changes(draft, pharmacy_prefix=prefix))
    if stage == 'evidence_auditor':
        initial = MDTDraft.model_validate(read(folder / 'drafts/initial.json'))
        view = review_snapshot(run, folder, stages[:position])
        visible = request_view(request['prompt']) if request is not None else {}
        return capture(view, lambda: view.audit(initial, include_episode_responses=has_episode_response_ids(visible)))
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
    return {k: len(v) for k,v in candidate.items() if isinstance(v,list)} if isinstance(candidate, dict) else {}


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


def indexed_reply(entry, directory=None):
    stage, attempt = entry['stage'], entry['attempt']
    if type(attempt) is not int or attempt < 1:
        raise ValueError('invalid indexed attempt')
    path = directory if directory is not None else Path(entry['run']) / 'roles' / stage
    records = []
    for name, key in [('candidates', 'candidate_file_sha256'), ('provider_outputs', 'provider_file_sha256')]:
        data = (path / f'{name}.json').read_bytes()
        if hashlib.sha256(data).hexdigest() != entry[key]:
            raise ValueError('indexed candidate or provider receipt fingerprint differs')
        records.append(json.loads(data))
    matching = [(candidate, receipt) for candidate, receipt in zip(*records, strict=True)
                if candidate['attempt'] == attempt]
    if len(matching) != 1:
        raise ValueError('indexed attempt does not identify one archived candidate and reply')
    original, wire = matching[0]
    if (original['stage'] != stage or wire['stage'] != stage or original['attempt'] != attempt
            or original['status'] != entry['original_status'] or original['error'] != entry['original_error']
            or argument_sha(wire) != entry['wire_sha256']):
        raise ValueError('index differs from the archived candidate or provider receipt')
    if 'call' in entry and not matches_completion(entry['call'], wire):
        raise ValueError('indexed provider response does not belong to the dispatch')
    verify_arguments(original, wire)
    return original, wire


def archived_chair_repair(config, previous, prompt, correction, fields, current_repair):
    """Match the archived fields to the recovered scope, including unchanged fields."""
    types = {'coordination': ChairNarrative | None, 'depends_on': list[SemanticKey]}
    descriptions = correction['schema'].get('properties', {})
    current = {issue.path: issue for issue in current_repair.issues} if current_repair else {}
    issues = []
    for index, field in enumerate(fields, 1):
        path = tuple(field)
        if len(path) == 3 and path[0] == 'actions' and path[-1] in types:
            reason = descriptions[f'edit_{index}']['description']
            issues.append(Problem(path, reason, types[path[-1]]))
        elif path in current:
            issues.append(current[path])
        else:
            raise ValueError('archived dependency repair differs from the current correction scope')
    repair = Repair(previous, issues)
    if (repair.prompt(prompt) != correction['prompt']
            or StageBoyue(config, api_key='offline')._parameters(repair.schema) != correction['schema']):
        raise ValueError('archived dependency repair scope differs from its dispatch')
    return repair


def offline_answer(context, entry, *, original=None, repair=None, archived_chair=False, archived_repair=None, last=None):
    recovery = context['recovery']
    if recovery.stage != entry['stage']:
        raise ValueError('archived stage does not match the replay contract')
    original = indexed_reply(entry)[0] if original is None else original
    raw, mode = original['value'], original.get('mode')
    try:
        locations = original_locations(raw, context, entry['original_error'])
    except (KeyError, TypeError, IndexError):
        locations = []  # The diagnostic names a shape absent from this archived answer.
    result = dict(stage=entry['stage'],attempt=entry['attempt'],mode=mode or 'archived_full',source_wire=entry['wire_sha256'],old=entry['original_status'],
                  original_error=entry['original_error'], original_locations=locations, exact_id_imports=[],
                  original_location_status='located' if locations else 'unlocated' if entry['original_error'] else 'none',
                  original_counts=geometry(raw))
    if raw is None:
        return dict(result, result='unusable_reply'), None
    try:
        candidate = raw
        if archived_repair is not None:
            candidate = archived_repair.apply(raw)
            if any(issue.path[-1] == 'coordination' and at(candidate, issue.path) is None
                   and at(candidate, issue.path[:-1]).get('depends_on') for issue in archived_repair.issues):
                raise OutputValidationError('archived coordination repair did not provide each required explanation')
            result['archived_dependency_repair_fields'] = archived_repair.applied_fields
        elif mode is None:
            candidate, result['exact_id_imports'] = import_old(raw, context)
        elif mode == 'field_repair' and repair is None:
            raise ValueError('archived repair requires its original candidate and checked edit scope')
        if archived_chair:
            candidate = upgrade_chair_dependencies(candidate, validate_sources=recovery.contract.validate_sources)
            result['archived_chair_dependencies'] = True
        terminal = entry['attempt'] == 2 if last is None else last
        output = recovery.submit(candidate, repair=repair, last=mode is None or terminal)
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
    if (any(type(row['call_number']) is not int for row in entries)
            or len({row['call_number'] for row in entries}) != len(entries)):
        raise ValueError('duplicate indexed candidate')
    stages = ledger['stages']
    paths = list(role_directories(folder, stages))
    positions = {}
    for position, saved in enumerate(stages):
        for ordinal in saved['call_indices']:
            if ordinal in positions:
                raise ValueError('indexed call is shared by multiple stage receipts')
            positions[ordinal] = position
    previous = {}
    retried_repairs = set()
    for entry in sorted(entries, key=lambda row: row['call_number']):
        stage, ordinal = entry['stage'], entry['call_number']
        if ordinal not in positions or not 1 <= ordinal <= len(ledger['model_calls']):
            raise ValueError('indexed candidate does not match its original dispatch')
        position = positions[ordinal]
        _, directory = paths[position]
        saved = read(directory / 'record.json')
        if (Path(entry['run']).resolve() != folder.resolve() or saved != stages[position]
                or saved['stage'] != stage or saved['draft_sha256'] != entry['call'].get('draft_sha256')
                or digest(entry['call']) != digest(ledger['model_calls'][ordinal-1]) or entry['call']['stage'] != stage
                or entry['call']['attempt'] != entry['attempt'] or entry['input'] != run.input_sha256
                or entry['commit'] != ledger['commit'] or entry['source'] != ledger['source_sha256']):
            raise ValueError('indexed candidate does not match its original dispatch')
        original, wire = indexed_reply(entry, directory)
        mode = original.get('mode')
        if mode is not None and mode not in (('initial',) if entry['attempt'] == 1 else ('regenerate', 'field_repair')):
            raise ValueError('invalid archived candidate mode for indexed attempt')
        request = None
        if mode or (directory / f"request_{entry['attempt']}.json").exists():
            request = saved_request(folder, entry['call'], role_directory=directory)
        preceding = previous.get(directory)
        is_next = preceding is not None and preceding[2] == entry['attempt'] - 1
        repair = None
        archived_repair = None
        if mode == 'field_repair':
            if not is_next:
                raise ValueError('indexed field repair has no paired preceding attempt')
            context, first_prompt = preceding[:2]
            recovery = context['recovery']
            fields = original.get('allowed_fields') or []
            if (archive := context.get('archived_chair_candidate')) and fields and any(
                    len(path) == 3 and path[0] == 'actions' and path[2] in {'coordination', 'depends_on'}
                    for path in fields):
                archived_repair = archived_chair_repair(run.config, archive, first_prompt, request, fields, recovery.repair)
            elif not preceding[3]:
                raise ValueError('indexed field repair has no paired preceding attempt')
            else:
                repair = recovery.repair
                parameters = StageBoyue(run.config, api_key='offline')._parameters(repair.schema) if repair else {}
                if context.get('archived_episode_date_spelling') and (date_property := episode_date_property(parameters)):
                    date_property['description'] = ARCHIVED_EPISODE_DATE_DESCRIPTION
                if (repair is None or [list(p.path) for p in repair.issues] != fields
                        or repair.prompt(revision_base_prompt(recovery, first_prompt)) != request['prompt']
                        or parameters != request['schema']):
                    raise ValueError('archived field repair scope differs from the reconstructed contract')
        elif mode == 'regenerate' and is_next:
            context, first_prompt = preceding[:2]
            scope = context['recovery'].revision_scope
            if scope is not None and 'available_context' in scope.view:
                context = stage_context(run, prepared, folder, stage, position=position, request=request)
        else:
            first = (saved_request(folder, first_dispatch(ledger, saved), role_directory=directory)
                     if mode == 'regenerate' else request)
            context = stage_context(run, prepared, folder, stage, source_run=source_run, position=position, request=first)
            if mode == 'regenerate' and context['recovery'].revision_scope is not None:
                raise ValueError('indexed revision regeneration has no paired preceding attempt')
            if first is not None:
                first_prompt = first['prompt']
        payload = context['payload']
        recovery = context['recovery']
        if stage in {'pharmacy_delta', 'evidence_auditor', 'revise', 're_review'} and (
                entry['call']['draft_sha256'] != payload['draft_sha256']):
            raise ValueError('indexed dispatch differs from its source or draft snapshot')
        final_call = ordinal == saved['call_indices'][-1]
        if recovery.revision_scope is None or final_call:
            current_refs = ([row['id'] for row in payload['patient_spans']], [row['id'] for row in payload['evidence']])
            if recovery.revision_scope is not None:
                current_refs = sorted(recovery.contract.patient), sorted(recovery.contract.evidence)
            if (saved['p_refs'], saved['e_refs']) != current_refs:
                raise ValueError('indexed dispatch differs from its source or draft snapshot')
        if request is not None and preceding is None and stage != 'revise':
            if payload['evidence'] != request_view(first_prompt)['evidence']:
                raise ValueError('archived evidence view differs from the reconstructed source snapshot')
        if stage == 'primary_oncology' and request is not None and preceding is None:
            if episode_date_property(request['schema']).get('description') == ARCHIVED_EPISODE_DATE_DESCRIPTION:
                # Exact indexed replay must reproduce the archived initial rejection and patch scope.
                recovery.bind_episode_dates = False
                context['archived_episode_date_spelling'] = True
        if stage == 'revise' and request is not None:
            visible = request_view(request['prompt'])
            expected = request_view(revision_base_prompt(recovery, context['prompt']))
            if visible != expected:
                raise ValueError('indexed revision request differs from the reconstructed scope')
        if stage == 'pharmacy_delta' and request is not None and mode != 'field_repair':
            visible = request_view(request['prompt'])
            for field in ('pharmacy_targets', 'prior_pharmacy_targets'):
                if field in visible and visible[field] != payload[field]:
                    raise ValueError('indexed pharmacy request differs from its reconstructed scope')
        closure = original.get('accepted_after')
        external_closure = closure in EXTERNAL_PATCH_CLOSURES
        last = entry['attempt'] > 1 and final_call and not external_closure
        archived_chair = (archived_repair is not None or request is not None and recovery.schema is ChairSynthesis
                          and uses_archived_chair_dependencies(request['schema']))
        result, output = offline_answer(context, entry, original=original, repair=repair, last=last,
                                        archived_chair=archived_chair, archived_repair=archived_repair)
        if archived_chair and archived_repair is None and original['status'] == 'rejected':
            context['archived_chair_candidate'] = original['value']
        can_repair = result['result'] == 'rejected' and recovery.repair is not None and recovery.repair is not repair
        if original.get('retry_decision') == 'resubmit_repair':
            if (repair is None or repair in retried_repairs or result['result'] != 'unusable_reply'
                    or not wire.get('malformed_tool_name') or wire.get('repeating_reference_list')):
                raise ValueError('archived repair resend lacks a matching protocol failure')
            recovery.check_unusable_patch_boundary(wire['wire_arguments'])
            retried_repairs.add(repair)
            can_repair = True
        if external_closure:
            schema = MDTDraft if stage in {'orchestrator', 'revise'} else context['schema']
            archived = archived_output(directory, saved, schema)
            if original['status'] != 'partial' or saved['candidate_integrity'] != 'partial' or archived is None:
                raise ValueError('retained candidate does not match the recorded partial stage output')
            result.update(result='archived_partial', recorded_closure=closure, archived_output=digest(archived))
            output = None
        result['call_number'] = ordinal
        if mode is not None:
            previous[directory] = (context, first_prompt, entry['attempt'], can_repair)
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
            and matches_completion(call, wire) and original['value'] is not None):
        raise ValueError('archived request, candidate and provider receipt must match')
    verify_arguments(original, wire)
    context = stage_context(run, prepared, folder, stage, request=request)
    source_view = json.loads(request['prompt'].split(INPUT_SEPARATOR, 1)[1])
    if source_view != request_view(context['prompt']):
        raise ValueError('archived specialty input differs from the supplied snapshot')
    recovery = context['recovery']
    try:
        recovery.submit(original['value'])
    except ValueError:
        pass  # submit retained the outcome and every allowed edit in its receipt.
    receipt = {'source_wire_sha256': argument_sha(wire),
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
