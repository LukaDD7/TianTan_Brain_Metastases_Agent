"""Run the bounded Revision, independent Re-review and Oncology probe on the frozen synthetic case."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from collections import Counter
from dataclasses import asdict
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from jsonschema import Draft202012Validator
from pydantic import Field

from mdt_v10.llm import ReceiptWriteError
from mdt_v10_multi.budget import INPUT_SEPARATOR, MultiConfig, StageBoyue
from mdt_v10_multi.decision import apply_revision, validate_dispositions
from mdt_v10_multi.interface import LocalReferences, finding_id
from mdt_v10_multi.models import DraftRevision, MDTDraft, ReReviewOutput, ReviewRecord
from mdt_v10_multi.pharmacy import action_targets, target_key
from mdt_v10_multi.pipeline import PROMPTS, Run, digest, stage_prompt
from mdt_v10_multi.recovery import CandidateRecovery, json_object
from mdt_v10_multi.safety import validate_draft_structure
from mdt_v10_multi.scoped_revision import ActionRevisionBinding, RevisionReason, ScopedActionRevision
from mdt_v10_multi.transport import fingerprint
from mdt_v10_multi.validation import validate_refs
from scripts import v10_1_closure_audit as qualified
from scripts import v10_1_closure_campaign as campaign
from scripts import v10_1_closure_oncology as oncology
from scripts.v10_1_closure_campaign import archive

ORIGIN = '20261204T171831_0e103e3a3bf4'
ORIGINAL_SHA = '78ab23eaa56b0a0b35f2f62abe36b4dbf2c7cbc2c1092f6e808ae4e54ca2231a'
REVIEW_SHA = '89cca25a1aceee42ce893551721282215befd16c30a766f8647504d710ec9cf4'
LENGTH_ATTEMPT = '1ea105e686b648cfb5cfc708701ff015'
CLINICAL_REVIEW = 'REQUIRES CLINICAL REVIEW'
TOKEN_LIMIT, POST_LIMIT, STARTING_BALANCE = 90_000, 5, 180_652
REVISION, RE_REVIEW = 'revise', 're_review'
REVIEW_OUTPUT = 12_288
ONCOLOGY_ORIGIN = '20261204T173021_8b09f0285fcd'
ONCOLOGY_OUTPUT = 12_288
FINDING_TARGETS = ('current_status/0', 'current_status/0', 'actions', 'actions/2',
                   'actions/3', 'timeline', 'timeline/0')
RX = {'A3': 'RX005', 'A4': 'RX006'}
REVISION_PROMPT = 'revise_scoped_actions.md'
REVIEW_PROMPT = 're_review_scoped_actions.md'

# Scope reviewed against F004/F005 and their frozen P, E and RX records.
BINDINGS = (
    ActionRevisionBinding('A3', 3, (
        ('mri_protocol', '影像并读结论出具后，确认复查的灌注与弥散方案及是否需要对比剂。'),
        ('contrast_safety', '如需对比剂，先完成肾功能核查与对比剂安全评估，确认符合使用条件后才执行。'),
        ('hand_function_baseline', '拟用九孔插板试验评估右手功能，待负责专科确认适用后，于复查前记录评估日期、完成情况及原始用时，作为同法复评基线。'),
        ('mri_pending', '上述适用前提未满足时，复查维持待定，暂不执行。'),
    ), (
        RevisionReason('imaging_gap', '本次 MRI 未行灌注序列，两处病灶需分别比较。', ('P0005',)),
        RevisionReason('hand_function', '病历记录间歇性右手笨拙，患者希望保留手功能。', ('P0006', 'P0008')),
    ), ('P0005', 'P0006', 'P0008'), ('E0001',)),
    ActionRevisionBinding('A4', 4, (
        ('bleeding_risk', '取材前完成凝血功能和出血风险评估，由神经外科确认风险可接受。'),
        ('medication_exposure', '对账云帆片（Cloudsail）与折纸胶囊（Paperfold）的实际及近期暴露、适应证和相关合并用药，核对云帆片自述服用与暂停记录及折纸胶囊当日使用记录。'),
        ('sampling_pending', '暴露未核实或上述安全前提未完成时，保留待核风险，暂缓取材。'),
    ), (
        RevisionReason('tissue_gap', '现有病历提供肺原发组织标本结果，颅内病灶尚未取材。', ('P0002',)),
        RevisionReason('field_map_gap', '左顶叶强化灶与既往照射范围关系待核，旧靶区图缺失。', ('P0004', 'P0005', 'P0008')),
        RevisionReason('hand_function', '病历记录右手笨拙与保留手功能的诉求，需结合并读及功能评估讨论取材。', ('P0006', 'P0008')),
    ), ('P0002', 'P0003', 'P0004', 'P0005', 'P0006', 'P0007', 'P0008'), ('E0001', 'E0002')),
)


class ClosureConfig(MultiConfig):
    review_input_reserve: int = Field(ge=0)
    reasoning_effort: Literal['low', 'none'] = 'low'

    def output_limit(self, stage):
        return REVIEW_OUTPUT if stage == RE_REVIEW else super().output_limit(stage)

    def input_limit(self, stage, output_tokens=None):
        if stage == REVISION:
            return min(10_000, super().input_limit(stage, output_tokens))
        if stage == RE_REVIEW:
            return min(self.review_input_reserve, super().input_limit(stage, output_tokens))
        return super().input_limit(stage, output_tokens)

    def recovery_reservation(self):
        # Both scheduled recovery stages have explicit leases. There is no speculative retry allocation.
        return self.max_recovery_requests, self.review_input_reserve, REVIEW_OUTPUT


def config(review_input_reserve, *, remaining_tokens=TOKEN_LIMIT, review_only=False):
    slots = 1 if review_only else 2
    return ClosureConfig(budget_mode='governed', model_name=campaign.MODEL,
        api_base=campaign.ENDPOINT.removesuffix('/chat/completions'),
        reasoning_effort='none' if review_only else 'low', temperature=0,
        max_output_tokens=16_384, max_total_output_tokens=REVIEW_OUTPUT if review_only else 16_384 + REVIEW_OUTPUT,
        max_input_tokens=remaining_tokens, max_total_tokens=remaining_tokens, max_model_requests=slots,
        max_physical_requests=slots, max_recovery_requests=slots, max_transport_retries=0,
        request_timeout_seconds=480, wall_time_seconds=1200, external_tools=[], max_http_calls=0, max_tool_calls=0,
        review_input_reserve=review_input_reserve)


class ScopedClosureRun(campaign.ClosureRun):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.llm.generate = partial(self.llm.generate, allow_structure_retry=False)
        self.request_plans = {}

    def record_provider_request(self, stage, logical_request_id, body):
        expected = self.request_plans.get(stage)
        if expected is None or stage in self.provider_requests or campaign.handoff_request_signature(
                body, logical_request_id) != expected['signature']:
            raise ReceiptWriteError('dispatch does not match the preflight for this stage')
        if stage == RE_REVIEW and (
                self.budget.draft_sha256 != expected['draft_sha256'] or
                digest(archive.read(self.run_dir / 'drafts/revision.json')) != expected['draft_sha256']):
            raise ReceiptWriteError('re-review does not match the accepted saved revision')
        super().record_provider_request(stage, logical_request_id, body)


def file_digests(directory, files):
    return {str(path): hashlib.sha256((directory / path).read_bytes()).hexdigest() for path in sorted(files)}


def evidence_text(row):
    # The stable E handle is sufficient to cite the exact archived excerpt.
    return {name: row[name] for name in ('id', 'source_type', 'title', 'excerpt', 'publication_date')}


def frozen(run, original_root):
    source = original_root / 'audit_qualified' / ORIGIN
    paths = ('execution.json', 'drafts/initial.json', 'drafts/initial_review.json',
             'roles/evidence_auditor/output.json', 'roles/evidence_auditor/references.json',
             'roles/evidence_auditor/provider_requests.json', 'roles/revise/request_1.json',
             'roles/revise/provider_outputs.json', 'roles/revise/provider_requests.json',
             'roles/revise/recovery.json', f'raw/{LENGTH_ATTEMPT}/provider_response.body',
             f'raw/{LENGTH_ATTEMPT}/provider_response.json')
    hashes = file_digests(source, paths)
    prepared, reconstructed, _ = qualified.restore(run, original_root)
    ledger = archive.read(source / 'execution.json')
    initial = MDTDraft.model_validate(archive.read(source / 'drafts/initial.json'))
    prior = ReviewRecord.model_validate(archive.read(source / 'drafts/initial_review.json'))
    role, output = qualified.accepted_stage(source, ledger, 'evidence_auditor')
    auditor_refs = archive.read(source / 'roles/evidence_auditor/references.json')
    view, refs, _ = run.audit_inputs(initial, include_episode_responses=False)
    if (ledger['run_id'] != ORIGIN or ledger['input_sha256'] != run.input_sha256
            or (ledger['clinical_as_of'], ledger['knowledge_cutoff']) != (run.clinical_as_of, run.knowledge_cutoff)
            or not digest(initial) == digest(reconstructed) == ORIGINAL_SHA == prior.draft_sha256
            == role.draft_sha256 == auditor_refs['draft_sha256']
            or not digest(prior) == REVIEW_SHA == ledger['review_sha256']['evidence_auditor']
            or prior.run_id != ORIGIN or prior.execution != role or auditor_refs['run_id'] != ORIGIN
            or digest(view) != auditor_refs['view_sha256'] or refs.by_id != auditor_refs['targets']
            or output['findings'] != [row.model_dump(mode='json') for row in prior.findings]
            or tuple(finding.target for finding in prior.findings) != FINDING_TARGETS):
        raise ValueError('original review is not paired with the frozen synthetic draft and source view')
    [call] = [row for row in ledger['model_calls'] if row['stage'] == REVISION]
    [attempt] = call['transport_attempts']
    [old_reply] = archive.read(source / 'roles/revise/provider_outputs.json')
    [request] = archive.read(source / 'roles/revise/provider_requests.json')
    recovery = archive.read(source / 'roles/revise/recovery.json')
    request_snapshot = archive.saved_request(source, call)
    raw_folder = source / 'raw' / LENGTH_ATTEMPT
    raw_receipt = archive.read(raw_folder / 'provider_response.json')
    raw_reply = (raw_folder / 'provider_response.body').read_bytes()
    revision_view = json.loads(request_snapshot['prompt'].partition(INPUT_SEPARATOR)[2])
    if (not attempt['attempt_id'] == LENGTH_ATTEMPT == raw_receipt['attempt_id']
            or not call['finish_reason'] == old_reply['finish_reason'] == 'length'
            or attempt['outcome_unknown'] or raw_receipt['truncated'] or raw_receipt['http_status'] != 200
            or not call['logical_request_id'] == request['logical_request_id']
            == old_reply['logical_request_id'] == raw_receipt['logical_request_id']
            or not call['request_fingerprint'] == request['request_sha256']
            == raw_receipt['request_sha256'] == fingerprint(request['body'])
            or not hashlib.sha256(raw_reply).hexdigest() == raw_receipt['response_sha256']
            or json.loads(raw_reply) != old_reply['provider_envelope']
            or revision_view['patient_spans'] != view['patient_spans'] or revision_view['evidence'] != view['evidence']
            or len(revision_view['findings']) != len(FINDING_TARGETS)
            or recovery['final_status'] != 'failed' or recovery['original_candidate'] is not None):
        raise ValueError('archived truncated revision does not match the failed provider attempt')
    partial = old_reply['wire_arguments']
    refs_used = Counter(re.findall(r'"(E\d{4})"', partial))
    run.write('sources/revision_ancestor.json', {
        'run_id': ORIGIN, 'draft_sha256': ORIGINAL_SHA, 'review_sha256': REVIEW_SHA,
        'audit_source_view_sha256': auditor_refs['view_sha256'], 'files': hashes,
        'archived_revision_attempt': LENGTH_ATTEMPT, 'historical_usage': old_reply['response']['usage'],
        'historical_reference_occurrences': refs_used, 'clinical_correctness': CLINICAL_REVIEW,
    })
    return prepared, initial, prior, source, hashes


def revision_inputs(run, initial, prior):
    scope = ScopedActionRevision(initial, prior.findings, BINDINGS)
    targets, checks = run.pharmacy_coverage()
    full = LocalReferences(run.specialists, targets, initial)
    targeted = {full.by_id[rx]: aid for aid, rx in RX.items()}
    coverage = [target for target in targets if target.id in targeted]
    selected_checks = [check for check in checks if check.target in targeted]
    if (len(coverage) != len(RX) or len(selected_checks) != len(RX)
            or {check.target for check in selected_checks} != targeted.keys()
            or any(check.status != 'conditional' for check in selected_checks)):
        raise ValueError('expected two original conditional Pharmacy Delta checks')
    refs = LocalReferences(draft=initial)
    refs.action_revision = scope
    for target in coverage:
        aid = targeted[target.id]
        action = initial.actions[scope.positions[aid]]
        if (action.pharmacy_review_status != 'unreviewed' or not action.pharmacy_match
                or action.pharmacy_match.status != 'conditional' or action.pharmacy_match.check_targets != [target.id]):
            raise ValueError('targeted original action does not match its conditional Pharmacy Delta')
        refs.add(target.id, RX[aid])
    view = refs.draft_view(initial)
    original_actions = []
    for binding in scope.bindings:
        original_actions.append(view['actions'][scope.positions[binding.action_id]] | {
            'required_prerequisites': dict(binding.prerequisites),
            'conditions_sources': {'p_refs': binding.p_refs, 'e_refs': binding.e_refs, 'pharmacy_check': RX[binding.action_id]},
            'rationale_options': [asdict(reason) for reason in binding.rationale_options],
        })
    refs.originals['actions'] = {aid: scope.positions[aid] for aid in RX}
    context = run.context()
    p_ids = {ref for binding in BINDINGS for ref in binding.p_refs}
    e_ids = {ref for binding in BINDINGS for ref in binding.e_refs}
    draft_to_revise, defaults = compact_draft({'actions': original_actions})
    payload = {
        **context, 'draft_sha256': ORIGINAL_SHA,
        'patient_spans': [row for row in context['patient_spans'] if row['id'] in p_ids],
        'evidence': [evidence_text(row) for row in context['evidence'] if row['id'] in e_ids],
        'findings': [refs.findings_view(prior.findings)[binding.finding_index] for binding in BINDINGS],
        'draft_to_revise': {**draft_to_revise, 'action_defaults': defaults.get('actions', {}), 'dependencies': {
            'A3': '影像并读后复查', 'A4': '并读及补充序列仍不能定性时，先获取神经外科评估',
        }},
        'pharmacy_checks': refs.checks_view(selected_checks),
    }

    def validate(draft):
        validate_draft_structure(draft)
        validate_dispositions(draft, run.specialists)
        validate_refs(draft, {span.id for span in run.spans}, {item.id for item in run.evidence})
        for i in refs.originals['actions'].values():
            before = action_targets([initial.actions[i]], 'chair_delta')
            after = action_targets([draft.actions[i]], 'chair_delta')
            if [target_key(row) for row in before] != [target_key(row) for row in after]:
                raise ValueError('scoped edit changes the assessed pharmacy procedure or treatment')

    return payload, refs, lambda edits: scope.accept(edits, validate)


def compact_draft(view):
    """Factor repeated field values without removing any item or clinical text."""
    draft, defaults = dict(view), {}
    for section, rows in view.items():
        if not isinstance(rows, list) or len(rows) < 2:
            continue
        common = {}
        for name in rows[0]:
            if any(name not in row for row in rows):
                continue
            values = Counter(json.dumps(row[name], ensure_ascii=False, separators=(',', ':')) for row in rows)
            value, count = values.most_common(1)[0]
            if count > 1:
                common[name] = json.loads(value)
        if common:
            defaults[section] = common
            draft[section] = [{key: value for key, value in row.items()
                               if key not in common or value != common[key]} for row in rows]
    return draft, defaults


def review_inputs(run, initial, revised, prior, edits):
    if digest(apply_revision(initial, edits)) != digest(revised):
        raise ValueError('re-review draft does not match the accepted revision edits')
    payload, refs, check = run.audit_inputs(revised, initial=initial, prior=prior, include_episode_responses=False)
    refs.resolvable_findings = {binding.finding_id for binding in BINDINGS}
    # Retain the full semantic draft and the entire evidence set. Keep original
    # specialist items that bear on the action gates, dispositions and status.
    source_paths = {row.target for row in revised.specialist_dispositions}
    source_paths.update({
        'specialists/imaging/patient_findings/4',
        'specialists/radiation/specialty_details/prior_irradiation/0',
        'specialists/oncology_pharmacy/limitations/0',
    })
    cited_sources = {
        sid for finding in prior.findings
        for sid in re.findall(r'S\d{3}', finding.description + ' ' + finding.required_change)
    }
    sources = (cited_sources | {refs.by_path[path] for path in source_paths}
               | set(payload['source_opinion_targets']) | set(payload['corrected_assertions_repeated_in_decision']))
    for role in payload['upstream_opinions']:
        if notices := role.get('isolated_items'):
            counts = Counter((row['section'], row['reason']) for row in notices)
            role['isolated_items'] = [{'section': section, 'reason': reason, 'status': 'unverified', 'count': count}
                                      for (section, reason), count in counts.items()]
        if role['detail'] is None:
            del role['detail']
        if not role['opinion']:
            continue
        for fields in (role['opinion'], role['opinion'].get('specialty_details', {})):
            for name, rows in list(fields.items()):
                if isinstance(rows, list):
                    fields[name] = [row for row in rows if row['source_id'] in sources]
                elif isinstance(rows, dict) and 'source_id' in rows and rows['source_id'] not in sources:
                    del fields[name]
    # The original finding cites this passage for missing contrast and renal data.
    # Supply that exact sentence and mark the source item as an excerpt.
    [imaging] = [role for role in payload['upstream_opinions'] if role['role'] == 'imaging']
    [renal_source] = [row for row in imaging['opinion']['patient_findings'] if row['source_id'] == 'S002']
    excerpt = '该次检查未提及对比剂剂量或肾功能，属未提供信息。'
    if excerpt not in renal_source['statement']:
        raise ValueError('frozen imaging record no longer contains the relevant original passage')
    renal_source.update(statement=excerpt, is_excerpt=True)
    payload['evidence'] = [evidence_text(row) for row in payload['evidence']]
    del payload['prior_draft']
    compact, defaults = compact_draft(payload['draft'] | {'prior_findings': payload['prior_findings']})
    payload['prior_findings'] = compact.pop('prior_findings')
    payload['draft'], payload['draft_defaults'] = compact, defaults
    payload['prior_review'] = {
        'sha256': digest(prior), 'confirmed_pharmacy_actions': prior.confirmed_pharmacy_actions,
        'verification_notes': prior.verification_notes, 'execution_status': prior.execution.execution_status,
    }
    payload['revision_edits'] = [{
        'target_id': edit.replacement.action_id,
        'finding_ids': [finding_id(i) for i in edit.finding_indices],
        'prior_prerequisites': initial.actions[edit.index].prerequisites,
        'prior_intent': initial.actions[edit.index].intent,
        'prior_source_status': initial.actions[edit.index].source_status,
    } for edit in edits.actions]
    # Other matched actions remain auditable from the draft; only RX005/006
    # have a full source comparison and can be confirmed by this scoped review.
    payload['eligible_pharmacy_action_ids'] = list(RX)
    payload['pharmacy_targets'] = [{key: row[key] for key in ('id', 'kind', 'procedure', 'procedure_safety')}
                                   | {'action_ref': aid}
                                   for aid, rx in RX.items() for row in payload['pharmacy_targets'] if row['id'] == rx]
    payload['pharmacy_checks'] = [row for row in payload['pharmacy_checks'] if row['target'] in RX.values()]
    return payload, refs, check


def request_plan(run, stage, schema, prompt_file, payload, refs):
    wire = CandidateRecovery(stage, schema, refs, payload).contract.schema
    prompt = stage_prompt((PROMPTS / prompt_file).read_text(), payload, stage, refs=refs)
    provider = StageBoyue(run.config, api_key='offline-preflight')
    provider.stage = stage
    provider.execution_id = '0' * 32
    body = provider._body(wire, prompt)
    Draft202012Validator.check_schema(body['tools'][0]['function']['parameters'])
    estimated = provider.estimate_input_tokens(response_model=wire, prompt=prompt)
    context_input = run.budget.context_input_estimate(estimated)
    if context_input > run.config.input_limit(stage):
        raise ValueError(f'{stage} exceeds its context envelope')
    return {
        'signature': campaign.handoff_request_signature(body, provider.execution_id),
        'draft_sha256': payload['draft_sha256'], 'input_upper': estimated,
        'input_context_estimate': context_input, 'output_cap': body['max_tokens'],
        'prompt_sha256': hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
        'context_sha256': digest(json.loads(body['messages'][-1]['content'])),
        'wire_schema_sha256': digest(body['tools'][0]['function']['parameters']),
    }


def make_run(original_root, destination, settings, *, live=False):
    provider = StageBoyue(settings, api_key=None if live else 'offline-preflight')
    discovery = archive.read(original_root / 'provider_models.json')
    if (provider.url != campaign.ENDPOINT or discovery['status'] != 'VERIFIED'
            or campaign.MODEL not in discovery['available_ids']):
        raise ValueError('provider endpoint or model does not match the authorized gateway')
    provider.validate_configuration()
    run = ScopedClosureRun(settings, destination, provider, component='scoped_revision',
        input_bytes=archive.FIXTURE.read_bytes(), clinical_as_of='2031-04-04', knowledge_cutoff='2031-04-04')
    return run


def preflight(original_root):
    with TemporaryDirectory(prefix='ttbm-scoped-revision-') as temporary:
        run = make_run(original_root, Path(temporary), config(TOKEN_LIMIT))
        _, initial, prior, _, hashes = frozen(run, original_root)
        payload, refs, check = revision_inputs(run, initial, prior)
        revision_plan = request_plan(run, REVISION, DraftRevision, REVISION_PROMPT, payload, refs)
        # Every accepted alternative is a subset of this bounded reply.
        sample = {'actions': {b.action_id: {
            'prerequisites': list(dict(b.prerequisites)), 'rationale': [r.key for r in b.rationale_options],
            'p_refs': list(b.p_refs), 'e_refs': list(b.e_refs),
        } for b in BINDINGS}}
        candidate = CandidateRecovery(REVISION, DraftRevision, refs, payload, validate=check)
        draft = candidate.submit(sample)
        context, review_refs, _ = review_inputs(run, initial, draft, prior, candidate.accepted_input)
        worst_case = request_plan(run, RE_REVIEW, ReReviewOutput, REVIEW_PROMPT, context, review_refs)
        review_reserve = max(35_000, worst_case['input_upper'] + REVIEW_OUTPUT)
        if revision_plan['input_upper'] + revision_plan['output_cap'] + review_reserve > TOKEN_LIMIT:
            raise ValueError(f'revision and downstream reservation exceed {TOKEN_LIMIT}: {revision_plan}, {worst_case}')
        return {'clinical_correctness': CLINICAL_REVIEW, 'source_runtime_sha256': run.source_hash,
                'source_files': file_digests(campaign.archive.ROOT, [Path(__file__).resolve().relative_to(campaign.archive.ROOT)]),
                'ancestor_files': hashes, 'revision': revision_plan, 'review_reserve': review_reserve,
                'review_input_upper': review_reserve - REVIEW_OUTPUT, 'review_preview_nonclinical': worst_case,
                'token_limit': TOKEN_LIMIT, 'post_limit': POST_LIMIT}


def artifact_files(destination):
    return [path.relative_to(destination) for path in destination.rglob('*')
            if path.is_file() and path != destination / 'SHA256_MANIFEST.json']


def settle(run, destination, result, *, previous=None):
    physical, inputs, outputs = run.budget.totals()
    calls = run.budget.calls
    attempts = sum(len(call.transport_attempts) for call in calls)
    prior_tokens = TOKEN_LIMIT - previous['remaining_round_tokens'] if previous else 0
    consumed = prior_tokens + inputs + outputs
    archive.write(destination / 'settlement.json', {
        'clinical_correctness': CLINICAL_REVIEW, 'run_id': run.run_dir.name, 'source_sha256': run.source_hash,
        'logical_requests': len(calls), 'physical_attempts': attempts,
        'round_physical_attempts': attempts + (previous.get('round_physical_attempts', previous['physical_attempts'])
                                                if previous else 0),
        'settled_physical_upper': physical, 'settled_input_upper': inputs, 'settled_output_upper': outputs,
        'remaining_round_tokens': TOKEN_LIMIT - consumed, 'remaining_balance': STARTING_BALANCE - consumed,
        'model_usage': [call.model_dump(mode='json') for call in calls],
        'transport_retries': run.budget.transport_retries, 'result': result,
    })
    archive.write(destination / 'SHA256_MANIFEST.json', file_digests(destination, artifact_files(destination)))


def save_revision(run, initial, draft, edits, result):
    run.revision_edits, run.revision_original = edits, initial
    run.write('drafts/revision.json', draft)
    run.write('drafts/revision_edits.json', edits)
    result.update(accepted=True, draft_sha256=digest(draft), revision_edits_sha256=digest(edits))


def review_draft(run, prepared, initial, prior, draft, edits, payload, refs, check, plan, result):
    run.request_plans[RE_REVIEW] = plan
    run.write('re_review_preflight.json', plan | {'revision_edits_sha256': digest(edits)})
    submitted, record = run.generate(RE_REVIEW, 'evidence_auditor', ReReviewOutput, REVIEW_PROMPT, payload,
                                    refs=refs, check=check)
    review = run._record_review(draft, payload, refs, submitted, record, initial=initial, prior=prior, edits=edits)
    run.write('drafts/revision_review.json', review)
    paired = record.candidate_integrity == 'full' and run.audit_matches(draft, review)
    report = run.finalize(prepared, draft, review).report
    if report.decision is not None:
        raise ValueError('scoped experiment cannot publish an MDT decision')
    result.update(
        paired_review=paired, review_sha256=digest(review) if paired else None,
        resolved=[finding_id(i) for i in review.resolved_prior_findings] if paired else [],
        unresolved=[finding_id(i) for i in range(len(prior.findings))
                    if not paired or i not in review.resolved_prior_findings],
        submitted_findings=len(review.findings) if review.findings is not None else None,
        report_status=report.status, review_status=report.review_status, decision_published=False,
    )
    if not paired:
        raise ValueError('accepted revision has no paired independent re-review')


def execute(original_root, destination):
    plan = preflight(original_root)
    destination.mkdir(mode=0o700)
    archive.write(destination / 'preflight.json', plan)
    run = make_run(original_root, destination, config(plan['review_input_upper']), live=True)
    result = {'accepted': False, 'paired_review': False}
    try:
        prepared, initial, prior, source, hashes = frozen(run, original_root)
        if hashes != plan['ancestor_files'] or run.source_hash != plan['source_runtime_sha256']:
            raise ValueError('the frozen sources or runtime changed after preflight')
        run.write('drafts/initial.json', initial)
        run.write('drafts/initial_review.json', prior)
        payload, refs, check = revision_inputs(run, initial, prior)
        run.request_plans[REVISION] = plan['revision']
        draft, record = run.generate(REVISION, 'orchestrator', DraftRevision, REVISION_PROMPT, payload,
                                     refs=refs, check=check)
        if draft is None or record.candidate_integrity != 'full':
            raise ValueError('no scoped revision was admitted')
        edits = run.last_submission
        if digest(draft) != record.output_sha256 or digest(draft) == digest(initial):
            raise ValueError('accepted revision does not identify a new draft')
        save_revision(run, initial, draft, edits, result)
        payload, refs, check = review_inputs(run, initial, draft, prior, edits)
        review_plan = request_plan(run, RE_REVIEW, ReReviewOutput, REVIEW_PROMPT, payload, refs)
        if (review_plan['input_upper'] + review_plan['output_cap'] > plan['review_reserve']
                or sum(run.budget.totals()[1:]) + review_plan['input_upper'] + review_plan['output_cap'] > TOKEN_LIMIT):
            raise ValueError('accepted revision exceeds the reserved review envelope')
        review_draft(run, prepared, initial, prior, draft, edits, payload, refs, check, review_plan, result)
        if file_digests(source, hashes) != hashes:
            raise ValueError('frozen archive was modified during closure')
    except BaseException as exc:
        result['failure'] = f'{type(exc).__name__}: {exc}'
        run.abort('failed', result['failure'])
        raise
    finally:
        settle(run, destination, result)
    print(run.run_dir, result)


def length_receipt(previous):
    manifest = archive.read(previous / 'SHA256_MANIFEST.json')
    if file_digests(previous, artifact_files(previous)) != manifest:
        raise ValueError('the completed revision archive fails its file manifest')
    summary = archive.read(previous / 'settlement.json')
    folder = previous / summary['run_id']
    ledger = archive.read(folder / 'execution.json')
    calls = ledger['model_calls']
    if (ledger['run_id'] != summary['run_id'] or calls != summary['model_usage']
            or [call['stage'] for call in calls] != [REVISION, RE_REVIEW]
            or summary['physical_attempts'] != 2 or summary['transport_retries']
            or not summary['result']['accepted'] or summary['result']['paired_review']
            or any(len(call['transport_attempts']) != 1 for call in calls)):
        raise ValueError('the prior run is not one accepted revision followed by a failed re-review')
    call = calls[-1]
    [attempt] = call['transport_attempts']
    raw = folder / 'raw' / attempt['attempt_id']
    if (call['finish_reason'] != 'length' or not attempt['response_received']
            or attempt['outcome_unknown'] or attempt['http_status'] != 200):
        raise ValueError('re-review continuation requires a definitive length response')
    receipt = archive.read(raw / 'provider_response.json')
    body = (raw / 'provider_response.body').read_bytes()
    [request] = archive.read(folder / 'roles/re_review/provider_requests.json')
    if (receipt['truncated'] or receipt['stage'] != RE_REVIEW or receipt['attempt_id'] != attempt['attempt_id']
            or not call['logical_request_id'] == request['logical_request_id'] == receipt['logical_request_id']
            or not call['request_fingerprint'] == request['request_sha256'] == receipt['request_sha256']
            == fingerprint(request['body'])
            or hashlib.sha256(body).hexdigest() != receipt['response_sha256']
            or json.loads(body)['choices'][0]['finish_reason'] != 'length'):
        raise ValueError('re-review continuation could not bind the length response to its request')
    tokens = sum((call['input_tokens'] if call['input_tokens'] is not None else call['estimated_input_tokens'])
                 + (call['output_tokens'] if call['output_tokens'] is not None else call['max_output_tokens'])
                 for call in calls)
    if (summary['remaining_round_tokens'] != TOKEN_LIMIT - tokens
            or summary['physical_attempts'] + 1 > POST_LIMIT or TOKEN_LIMIT - tokens <= REVIEW_OUTPUT):
        raise ValueError('prior usage leaves insufficient verified budget for re-review')
    return summary, folder, ledger, manifest


def continue_review(original_root, previous):
    """Use one new logical request after a confirmed truncation of the independent review."""
    summary, folder, ledger, manifest = length_receipt(previous)
    destination = previous.with_name(previous.name + '-review')
    remaining = summary['remaining_round_tokens']
    settings = config(remaining - REVIEW_OUTPUT, remaining_tokens=remaining, review_only=True)
    destination.mkdir(mode=0o700)
    run = make_run(original_root, destination, settings, live=True)
    result = {'accepted': False, 'paired_review': False}
    try:
        prepared, initial, prior, source, hashes = frozen(run, original_root)
        record, accepted = qualified.accepted_stage(folder, ledger, REVISION)
        [reply] = archive.read(folder / 'roles/revise/provider_outputs.json')
        payload, refs, check = revision_inputs(run, initial, prior)
        candidate = CandidateRecovery(REVISION, DraftRevision, refs, payload, validate=check)
        draft = candidate.submit(reply['wire_arguments'])
        edits = candidate.accepted_input
        if (ledger['input_sha256'] != run.input_sha256 or record.draft_sha256 != ORIGINAL_SHA
                or not digest(draft) == digest(accepted) == summary['result']['draft_sha256']
                == digest(archive.read(folder / 'drafts/revision.json'))
                or not digest(edits) == summary['result']['revision_edits_sha256']
                == digest(archive.read(folder / 'drafts/revision_edits.json'))):
            raise ValueError('the accepted revision could not be reproduced from its archived reply')
        run.write('sources/imported_accepted_revision.json', {
            'clinical_correctness': CLINICAL_REVIEW, 'revision_run_id': folder.name,
            'archive_manifest_sha256': digest(manifest), 'draft_sha256': digest(draft),
            'revision_edits_sha256': digest(edits), 'revision_receipt': ledger['model_calls'][0]['logical_request_id'],
            'truncated_review_receipt': ledger['model_calls'][1]['logical_request_id'],
        })
        run.write('drafts/initial.json', initial)
        run.write('drafts/initial_review.json', prior)
        save_revision(run, initial, draft, edits, result)
        payload, refs, check = review_inputs(run, initial, draft, prior, edits)
        plan = request_plan(run, RE_REVIEW, ReReviewOutput, REVIEW_PROMPT, payload, refs)
        [previous_request] = archive.read(folder / 'roles/re_review/provider_requests.json')
        expected_body = previous_request['body'] | {'reasoning_effort': settings.reasoning_effort}
        expected_signature = campaign.handoff_request_signature(expected_body, previous_request['logical_request_id'])
        if (plan['input_upper'] + plan['output_cap'] > remaining
                or plan['draft_sha256'] != ledger['model_calls'][1]['draft_sha256']
                or plan['prompt_sha256'] != ledger['model_calls'][1]['prompt_sha256']
                or plan['signature'] != expected_signature):
            raise ValueError('continuation would change the reviewed input, schema, or approved budget')
        archive.write(destination / 'preflight.json', plan | {
            'prior_physical_attempts': summary['physical_attempts'], 'remaining_round_tokens': remaining,
            'reasoning_effort': settings.reasoning_effort,
        })
        review_draft(run, prepared, initial, prior, draft, edits, payload, refs, check, plan, result)
        if file_digests(source, hashes) != hashes or file_digests(previous, artifact_files(previous)) != manifest:
            raise ValueError('a frozen source archive was modified during re-review')
    except BaseException as exc:
        result['failure'] = f'{type(exc).__name__}: {exc}'
        run.abort('failed', result['failure'])
        raise
    finally:
        settle(run, destination, result, previous=summary)
    print(run.run_dir, result)


def verified_review_budget(previous):
    initial, _, _, _ = length_receipt(previous)
    directory = previous.with_name(previous.name + '-review')
    manifest = archive.read(directory / 'SHA256_MANIFEST.json')
    if file_digests(directory, artifact_files(directory)) != manifest:
        raise ValueError('the independent review archive fails its file manifest')
    summary = archive.read(directory / 'settlement.json')
    folder = directory / summary['run_id']
    ledger = archive.read(folder / 'execution.json')
    record, _ = qualified.accepted_stage(folder, ledger, RE_REVIEW)
    review = ReviewRecord.model_validate(archive.read(folder / 'drafts/revision_review.json'))
    result = summary['result']
    receipts = ledger['review_sha256']
    review_hash = receipts.get(Run.review_key(record), receipts.get(RE_REVIEW))
    if (not result['paired_review'] or not result['accepted'] or result['decision_published']
            or review.run_id != ledger['run_id'] or review.execution != record
            or not digest(archive.read(folder / 'drafts/revision.json')) == review.draft_sha256
            == result['draft_sha256'] == initial['result']['draft_sha256'] == ledger['selected_draft_sha256']
            or not digest(review) == result['review_sha256'] == review_hash
            or ledger['model_calls'] != summary['model_usage'] or summary['physical_attempts'] != 1
            or summary['round_physical_attempts'] != initial['physical_attempts'] + 1
            or summary['remaining_round_tokens'] != initial['remaining_round_tokens']
            - summary['settled_input_upper'] - summary['settled_output_upper']
            or summary['round_physical_attempts'] + 1 > POST_LIMIT):
        raise ValueError('oncology probe requires the settled, paired independent re-review and one spare POST')
    return summary, digest(manifest)


def oncology_ancestor(original_root, plan):
    source = original_root / oncology.COMPONENT / ONCOLOGY_ORIGIN
    role = Path('roles') / oncology.STAGE
    files = file_digests(source, [role / f'{name}.json' for name in (
        'request_1', 'provider_requests', 'provider_outputs', 'candidates', 'record')])
    request = archive.read(source / role / 'request_1.json')
    [wire] = archive.read(source / role / 'provider_requests.json')
    [reply] = archive.read(source / role / 'provider_outputs.json')
    [candidate] = archive.read(source / role / 'candidates.json')
    record = archive.read(source / role / 'record.json')
    _, _, context = request['prompt'].partition(INPUT_SEPARATOR)
    old_schema = request['schema']['$defs']
    if (context != wire['body']['messages'][-1]['content']
            or hashlib.sha256(context.encode()).hexdigest() != plan['frozen_context_sha256']
            or request['schema'] != wire['body']['tools'][0]['function']['parameters']
            or fingerprint(wire['body']) != wire['request_sha256']
            or wire['logical_request_id'] != reply['logical_request_id']
            or candidate['status'] != 'rejected' or record['execution_status'] != 'failed'
            or candidate['value'] != json_object(reply['wire_arguments'])
            or len(old_schema['TreatmentEpisode']['anyOf']) != 5
            or (old_schema['ExternalSource']['minLength'], old_schema['ExternalSource']['maxLength']) != (1, 0)):
        raise ValueError('archived oncology failure does not match the frozen context and wire receipt')
    return source, files


def oncology_plan(original_root, previous):
    summary, review_manifest = verified_review_budget(previous)
    remaining = summary['remaining_round_tokens']
    if remaining <= ONCOLOGY_OUTPUT:
        raise ValueError('no input headroom after reserving the one-POST Oncology output window')
    settings = oncology.settings().model_copy(update={'max_input_tokens': remaining - ONCOLOGY_OUTPUT,
        'max_total_output_tokens': ONCOLOGY_OUTPUT, 'max_total_tokens': remaining, 'max_output_tokens': ONCOLOGY_OUTPUT})
    plan = oncology.preflight(original_root, settings)
    plan['source_files'].update(file_digests(archive.ROOT, [Path(__file__).resolve().relative_to(archive.ROOT)]))
    source, files = oncology_ancestor(original_root, plan)
    plan.update(clinical_correctness=CLINICAL_REVIEW, ancestor_run_id=source.name, ancestor_files=files,
                paired_review_manifest_sha256=review_manifest, before_round_physical_attempts=summary['round_physical_attempts'],
                before_round_tokens=remaining, reserved_physical_posts=1,
                reserved_tokens=plan['first_dispatch_input_estimate'] + ONCOLOGY_OUTPUT)
    return plan, settings, summary, source


def execute_oncology(original_root, previous):
    plan, settings, summary, source = oncology_plan(original_root, previous)
    provider = StageBoyue(settings)
    provider.validate_configuration()
    if provider.url != campaign.ENDPOINT:
        raise ValueError('oncology probe is bound to the authorized gateway')
    destination = previous.parent / 'oncology'
    destination.mkdir(mode=0o700)
    archive.write(destination / 'preflight.json', plan)
    run, prepared, _, _ = oncology.reconstruct(original_root, destination, provider, settings,
        plan['first_request_sha256_excluding_execution_identity'])
    result = {'status': 'NOT_VERIFIED'}
    try:
        if run.source_hash != plan['source_runtime_sha256'] or file_digests(source, plan['ancestor_files']) != plan['ancestor_files']:
            raise ValueError('the frozen oncology source or runtime changed after preflight')
        run.specialist(oncology.STAGE, prepared, ())
        run.checkpoint('component_completed')
        [specialist] = run.specialists
        result['execution'] = specialist.record.model_dump(mode='json')
        if specialist.record.candidate_integrity == 'full' and specialist.record.execution_status == 'completed':
            ledger = archive.read(run.run_dir / 'execution.json')
            _, output = qualified.accepted_stage(run.run_dir, ledger, oncology.STAGE)
            folder = run.run_dir / 'roles' / oncology.STAGE
            [wire] = archive.read(folder / 'provider_requests.json')
            [reply] = archive.read(folder / 'provider_outputs.json')
            [candidate] = archive.read(folder / 'candidates.json')
            [call] = ledger['model_calls']
            [attempt] = call['transport_attempts']
            raw_body = archive.read(run.run_dir / 'raw' / attempt['attempt_id'] / 'provider_response.body')
            [tool_call] = raw_body['choices'][0]['message']['tool_calls']
            function = wire['body']['tools'][0]['function']
            if (reply['logical_request_id'] != call['logical_request_id']
                    or reply['provider_envelope'] != raw_body or tool_call['function']['name'] != function['name']
                    or tool_call['function']['arguments'] != reply['wire_arguments']):
                raise ValueError('accepted oncology candidate does not match the original provider response')
            raw = json_object(reply['wire_arguments'])
            wire_schema = function['parameters']
            Draft202012Validator(wire_schema).validate(raw)
            originals = raw['specialty_details'].get('episodes', [])
            episodes = output['specialty_details']['episodes']
            bindings = [{'p_refs': row['p_refs'], 'response_p_refs': [item['p_refs'] for item in row.get('responses', [])]}
                        for row in originals]
            if (candidate['status'] == 'accepted' and candidate['value'] == raw and originals
                    and not ledger['tool_operations']
                    and bindings == [{'p_refs': row['p_refs'], 'response_p_refs': [item['p_refs'] for item in row['responses']]}
                                     for row in episodes]):
                result.update(status='VERIFIED', episode_sources=bindings, output_sha256=digest(output))
        if file_digests(source, plan['ancestor_files']) != plan['ancestor_files']:
            raise ValueError('the original oncology archive was modified')
    except BaseException as exc:
        result.update(status='NOT_VERIFIED', failure=f'{type(exc).__name__}: {exc}')
        run.abort('failed', result['failure'])
        raise
    finally:
        settle(run, destination, result, previous=summary)
    print(run.run_dir, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('original_root', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--execute', action='store_true')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--review-after-length', action='store_true',
                        help='use destination as the frozen prior run and create its single -review sibling')
    mode.add_argument('--oncology-after-review', action='store_true',
                      help='use destination as the preexisting revision directory and its -review sibling as the budget receipt')
    args = parser.parse_args()
    os.umask(0o077)
    if args.review_after_length:
        if not args.execute:
            parser.error('--review-after-length requires explicit --execute')
        continue_review(args.original_root.resolve(), args.destination.resolve())
    elif args.oncology_after_review:
        if args.execute:
            execute_oncology(args.original_root.resolve(), args.destination.resolve())
        else:
            plan, _, _, _ = oncology_plan(args.original_root.resolve(), args.destination.resolve())
            print(json.dumps(plan, indent=2, ensure_ascii=False))
    elif args.execute:
        execute(args.original_root.resolve(), args.destination.resolve())
    else:
        print(json.dumps(preflight(args.original_root.resolve()), indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
