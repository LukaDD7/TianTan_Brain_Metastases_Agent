"""Compare the standalone evidence planner with an adaptive specialist turn."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Literal

from pydantic import Field, create_model

from mdt_v10.llm import OutputValidationError

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mdt_v10.models import StrictModel
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.development import RunArchive
from mdt_v10_multi.fields import HANDOFF, OUTPUT, STAGES, evidence_handoff
from mdt_v10_multi.interface import LocalReferences
from mdt_v10_multi.models import EvidencePlan, EvidenceQuery, Preparation, SPECIALTY_MODELS, SpecialistRun
from mdt_v10_multi.pipeline import PROMPTS, Run, compact, digest, specialist_validator
from mdt_v10_multi.validation import validate_refs
from scripts.v10_1_parallel_component_probe import _load_snapshot


ROLE = 'primary_oncology'


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')


def _turn_schema():
    return create_model(
        'AdaptivePrimaryOncologyTurn',
        __base__=StrictModel,
        evidence_sufficiency=(
            Literal['sufficient', 'need_targeted_source'],
            Field(description='Whether the currently visible evidence is sufficient for this oncology assessment.'),
        ),
        assessment=(
            SPECIALTY_MODELS[ROLE] | None,
            Field(default=None, description='The complete specialist assessment when evidence is sufficient.'),
        ),
        queries=(
            list[EvidenceQuery],
            Field(default_factory=list, max_length=12,
                  description='Targeted source requests when additional evidence is needed.'),
        ),
    )


def _validate_turn(turn, *, run, catalog, providers, validate_opinion):
    if turn.evidence_sufficiency == 'sufficient':
        if turn.assessment is None or turn.queries:
            raise OutputValidationError('A sufficient evidence decision requires an assessment and no retrieval requests.')
        turn.assessment = validate_opinion(turn.assessment)
        return turn

    if turn.assessment is not None or not turn.queries:
        raise OutputValidationError('A targeted-source request requires queries and no final assessment.')
    plan = EvidencePlan(queries=turn.queries)
    run.retrieval.validate_queries(plan.queries, catalog)
    patient_ids = {row.id for row in run.spans}
    evidence_ids = {row.id for row in run.retrieval.view(ROLE, ())}
    validate_refs(plan, patient_ids, evidence_ids)
    if any(query.provider not in providers for query in plan.queries):
        raise OutputValidationError('Choose a source provider available to this specialist turn.')
    return turn


def _config(archive: RunArchive) -> MultiConfig:
    archived = archive.execution.get('configuration', {})
    manifest = Path(archived.get('guideline_manifest', ROOT / 'mdt_v10/guidelines.json'))
    if not manifest.is_file():
        manifest = ROOT / 'mdt_v10/guidelines.json'
    return MultiConfig(
        model_name=archived.get('model_name', 'kimi-k3.1-pro'),
        reasoning_effort=archived.get('reasoning_effort', 'low'),
        guideline_manifest=str(manifest),
        external_tools=[],
        active_evidence=True,
        budget_mode='observe',
        upstream_interface='focused',
        chair_interface='semantic',
        chair_projection=True,
        max_model_requests=8,
        max_physical_requests=12,
        max_recovery_requests=6,
        max_input_tokens=240_000,
        max_total_output_tokens=96_000,
        max_total_tokens=336_000,
        max_request_input_tokens=100_000,
        max_output_tokens=16_000,
        request_timeout_seconds=600,
        wall_time_seconds=900,
        finalize_reserve_seconds=10,
        max_transport_retries=0,
        allow_pharmacy_delta=False,
    )


def _create_run(archive, patient, prepared, evidence, retrieval, output: Path):
    config = _config(archive)
    run = Run(
        config,
        output,
        StageBoyue(config),
        input_bytes=patient,
        clinical_as_of=archive.execution.get('clinical_as_of'),
        knowledge_cutoff=archive.execution.get('knowledge_cutoff'),
    )
    run.retrieval.registry.restore(evidence)
    run.retrieval.records = [row.model_copy(deep=True) for row in retrieval]
    run.evidence = [row.model_copy(deep=True) for row in evidence]
    run.grouped_molecular = True
    run.write('sources/patient.json', archive.source('sources/patient.json'))
    run.write('sources/evidence.json', evidence)
    run.write('sources/retrieval.json', retrieval)
    return run


def _call_receipt(run):
    calls = [row.model_dump(mode='json') for row in run.budget.calls]
    return {
        'provider_calls': calls,
        'provider_request_count': len(calls),
        'reported_input_tokens': (sum(row['input_tokens'] for row in calls)
                                  if calls and all(row['input_tokens'] is not None for row in calls)
                                  else 0 if not calls else None),
        'reported_output_tokens': (sum(row['output_tokens'] for row in calls)
                                   if calls and all(row['output_tokens'] is not None for row in calls)
                                   else 0 if not calls else None),
        'tool_operations': [row.model_dump(mode='json') for row in run.budget.tool_operations],
    }


def _run_arm(source: Path, output: Path, snapshot, *, arm: str) -> dict:
    archive, patient, prepared, evidence, retrieval, _ = snapshot
    run = _create_run(archive, patient, prepared, evidence, retrieval, output)
    baseline_retrieval_count = len(run.retrieval.records)
    visible_evidence = run.retrieval.view(ROLE, ())
    visible_manifest = {
        'input_sha256': run.input_sha256,
        'patient_span_hashes': {
            row.id: hashlib.sha256(json.dumps(
                row.model_dump(mode='json'), ensure_ascii=False, sort_keys=True,
                separators=(',', ':')).encode()).hexdigest() for row in run.spans
        },
        'visible_evidence_ids': [row.id for row in visible_evidence],
        'visible_evidence_hashes': {row.id: row.content_sha256 for row in visible_evidence},
    }
    started = time.monotonic()
    status = 'failed'
    error_type = None
    decision = None
    result = None
    try:
        catalog = run.retrieval.load_catalog()
        upstream = ()
        if arm == 'standalone_planner':
            run.specialist(ROLE, prepared, upstream)
            specialist = run.specialists[-1]
            result = {'record': specialist.record, 'opinion': specialist.opinion}
            decision = 'planner_then_assessment'
        else:
            result = _adaptive_specialist(run, prepared, catalog)
            decision = result['decision']

        record = result['record']
        status = ('completed' if record.execution_status == 'completed'
                  and record.candidate_integrity == 'full' and result.get('opinion') is not None else 'partial')
    except Exception as error:
        error_type = type(error).__name__
        if run.stages:
            status = 'partial'

    new_records = run.retrieval.records[baseline_retrieval_count:]
    new_evidence_ids = sorted({ref for row in new_records for ref in row.e_refs})
    new_evidence = {row.id: row for row in run.retrieval.registry.items if row.id in new_evidence_ids}
    receipt = {
        'arm': arm,
        'status': status,
        'error_type': error_type,
        'source_run_id': archive.execution.get('run_id'),
        'source_run_path': str(source.resolve()),
        'source_commit': archive.execution.get('commit'),
        'run_id': run.run_dir.name,
        'run_dir': str(run.run_dir),
        'input_sha256': run.input_sha256,
        'stage_records': [row.model_dump(mode='json') for row in run.stages],
        'fixed_role': ROLE,
        'fixed_evidence': True,
        'active_evidence': True,
        'visible_manifest': visible_manifest,
        'available_providers': [*run.config.external_tools,
                                *(['guideline'] if run.retrieval.catalog else [])],
        'guideline_manifest_sha256': hashlib.sha256(
            Path(run.config.guideline_manifest).read_bytes()).hexdigest(),
        'catalog_ids': [row['corpus_id'] for row in run.retrieval.catalog],
        'baseline_retrieval_records': baseline_retrieval_count,
        'new_retrieval_events': [
            {'role': row.role, 'provider': row.provider, 'outcome': row.outcome,
             'evidence_count': len(row.e_refs), 'tool_indices': row.tool_indices}
            for row in new_records
        ],
        'new_evidence_ids': new_evidence_ids,
        'new_evidence_hashes': {identifier: new_evidence[identifier].content_sha256
                                for identifier in new_evidence_ids if identifier in new_evidence},
        'decision': decision,
        'elapsed_seconds': time.monotonic() - started,
        'record': result['record'].model_dump(mode='json') if result else None,
        'assessment_sha256': digest(result['opinion']) if result and result.get('opinion') is not None else None,
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
        **_call_receipt(run),
    }
    run.write('component_probe.json', receipt)
    run.checkpoint('component_probe')
    return receipt


def _adaptive_specialist(run, prepared: Preparation, catalog) -> dict:
    evidence = run.retrieval.view(ROLE, ())
    refs = LocalReferences()
    providers = ['guideline'] if catalog else []
    payload = {
        **run.context(evidence=evidence),
        'role': ROLE,
        'role_task': ROLE,
        'available_guidelines': catalog,
        'available_providers': providers,
        'upstream_isolated_items': [item.notice() for item in run.non_specialist_isolations()],
        'prepared': compact(prepared.model_copy(update={'evidence_tasks': []})),
        'upstream_opinions': refs.specialist_view(()),
        'retrieval_coverage': run.retrieval.coverage(ROLE),
    }
    if not providers:
        run.specialist(ROLE, prepared, ())
        specialist = run.specialists[-1]
        return {
            'decision': 'no_provider_standard_specialist',
            'record': specialist.record,
            'opinion': specialist.opinion,
        }
    catalog_text = '\n'.join(f"- {row['corpus_id']}: {row['title']}" for row in catalog)
    instruction = (PROMPTS / 'roles/primary_oncology.md').read_text(encoding='utf-8').rstrip()
    instruction += (
        '\n\n### Evidence sufficiency for this component experiment\n'
        'Use the complete patient record and readable evidence windows in the request. Decide whether they are '
        'sufficient to deliver the oncology assessment. If sufficient, set evidence_sufficiency to "sufficient", '
        'put the complete result in assessment, and leave queries empty. If a specific additional source could '
        'materially change the assessment, set evidence_sufficiency to "need_targeted_source", leave assessment '
        'null, and return the smallest relevant query set. The Runtime will retrieve those sources and request '
        'your completed assessment afterward. Do not treat empty, duplicate, or uncited retrieval results as '
        'proof that a question has no value. Use only available_providers and available_guidelines in the request. '
        'Guideline requests should use a focused clinical query and a listed corpus ID.\n'
        f'Local guideline corpora\n{catalog_text or "None available."}'
    )
    prompt_path = run.run_dir / 'adaptive_primary_oncology_prompt.md'
    prompt_path.write_text(instruction + '\n', encoding='utf-8')
    validate_opinion = specialist_validator(ROLE, (), evidence)

    def check(turn):
        return _validate_turn(
            turn, run=run, catalog=catalog, providers=providers, validate_opinion=validate_opinion,
        )

    turn_model = _turn_schema()
    planner_stage = 'supplement_evidence'
    original_stage_model = STAGES[planner_stage]
    OUTPUT[turn_model] = ('evidence_sufficiency', 'assessment', 'queries')
    HANDOFF[turn_model] = ('evidence_sufficiency', 'assessment', 'queries')
    STAGES[planner_stage] = turn_model
    try:
        turn, record = run.generate(
            planner_stage, ROLE, turn_model, prompt_path, payload, check=check, refs=refs,
        )
    finally:
        STAGES[planner_stage] = original_stage_model
        OUTPUT.pop(turn_model)
        HANDOFF.pop(turn_model)
    if turn is None:
        return {'decision': 'incomplete', 'record': record, 'opinion': None}
    if turn.evidence_sufficiency == 'sufficient':
        opinion = turn.assessment
        specialist = SpecialistRun(record=record, opinion=opinion)
        run.specialists.append(specialist)
        return {'decision': 'sufficient_no_retrieval', 'record': record, 'opinion': opinion}

    run.retrieval.supplement(ROLE, ROLE, EvidencePlan(queries=turn.queries))
    run.evidence = run.retrieval.registry.items
    refreshed_evidence = run.retrieval.view(ROLE, ())
    payload.update(
        evidence=[evidence_handoff(row) for row in refreshed_evidence],
        retrieval_coverage=run.retrieval.coverage(ROLE),
    )
    final_validator = specialist_validator(ROLE, (), refreshed_evidence)
    opinion, final_record = run.generate(
        ROLE, ROLE, SPECIALTY_MODELS[ROLE], 'roles/primary_oncology.md', payload,
        check=final_validator,
    )
    if opinion is not None:
        run.specialists.append(SpecialistRun(record=final_record, opinion=opinion))
    return {'decision': 'targeted_retrieval_then_assessment', 'record': final_record, 'opinion': opinion}


def run_experiment(source: Path, output: Path) -> dict:
    snapshot = _load_snapshot(source)
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    archive, patient, prepared, evidence, retrieval, _ = snapshot
    arms = {}
    for arm in ('standalone_planner', 'adaptive_specialist'):
        arms[arm] = _run_arm(source, output / arm, snapshot, arm=arm)
    summary = {
        'source_run_id': archive.execution.get('run_id'),
        'source_input_sha256': archive.execution.get('input_sha256'),
        'source_commit': archive.execution.get('commit'),
        'patient_sha256': hashlib.sha256(patient).hexdigest(),
        'patient_span_count': len(archive.source('sources/patient.json')),
        'initial_evidence_count': len(evidence),
        'initial_retrieval_count': len(retrieval),
        'prepared_sha256': digest(prepared),
        'fixed_role': ROLE,
        'fixed_upstream_roles': [],
        'arms': arms,
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
    }
    _write(output / 'adaptive_supplement_summary.json', summary)
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args(argv)
    os.umask(0o077)
    summary = run_experiment(args.source_run, args.out)
    print(json.dumps({
        'fixed_role': summary['fixed_role'],
        'source_run_id': summary['source_run_id'],
        'standalone_planner_requests': summary['arms']['standalone_planner']['provider_request_count'],
        'adaptive_specialist_requests': summary['arms']['adaptive_specialist']['provider_request_count'],
        'standalone_planner_status': summary['arms']['standalone_planner']['status'],
        'adaptive_specialist_status': summary['arms']['adaptive_specialist']['status'],
    }, ensure_ascii=False))
    return 0 if all(arm['status'] == 'completed' for arm in summary['arms'].values()) else 2


if __name__ == '__main__':
    raise SystemExit(main())
