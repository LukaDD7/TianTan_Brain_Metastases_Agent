"""Compare sequential and two-at-a-time specialist dispatch on a fixed archive snapshot."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mdt_v10_multi.development import RunArchive
from mdt_v10_multi.evidence import EvidenceAccess
from mdt_v10_multi.budget import MultiConfig, StageBoyue
from mdt_v10_multi.models import Foundation, Preparation, SPECIALTY_MODELS, SpecialistRun
from mdt_v10_multi.pipeline import Run
from mdt_v10.pipeline import parse_source_spans
from mdt_v10.models import EvidenceItem, SourceSpan


GROUPS = {
    'foundation': ('imaging', 'primary_oncology', 'molecular_pathology'),
    'local': ('neurosurgery', 'radiation'),
}


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')


def _required_role(archive: RunArchive, stage: str, schema):
    output, record = archive.role(stage, schema)
    if output is None or record is None:
        raise ValueError(f'required archived {stage} output is missing')
    if record.role != stage or record.stage != stage:
        raise ValueError(f'archived {stage} role identity does not match its execution record')
    if record.execution_status != 'completed' or record.candidate_integrity != 'full':
        raise ValueError(f'archived {stage} output was not fully accepted')
    if record.output_sha256 is None:
        raise ValueError(f'archived {stage} output has no execution-ledger hash')
    return output, record


def _accepted_status(record):
    accepted = record.execution_status == 'completed' and record.candidate_integrity == 'full'
    status = ('completed' if accepted else
              'partial' if record.execution_status == 'completed' else 'failed')
    return status, accepted


def _load_snapshot(source: Path):
    archive = RunArchive(source.resolve())
    spans = [SourceSpan.model_validate(row) for row in archive.source('sources/patient.json')]
    characters = ['\n'] * max(row.end for row in spans)
    for row in spans:
        if row.end - row.start != len(row.text):
            raise ValueError('archived patient span offsets do not match their original text')
        characters[row.start:row.end] = row.text
    patient_text = ''.join(characters)
    parsed_spans = [row.model_dump(mode='json') for row in parse_source_spans(patient_text)]
    if parsed_spans != [row.model_dump(mode='json') for row in spans]:
        raise ValueError('fixed patient reconstruction does not reproduce the archived source spans')
    patient = patient_text.encode('utf-8')
    prepared, _ = _required_role(archive, 'prepare', Preparation)
    evidence = [EvidenceItem.model_validate(row) for row in archive.source('sources/evidence.json')]
    retrieval = [EvidenceAccess.model_validate(row) for row in archive.source('sources/retrieval.json')]
    specialists = []
    for role in Foundation:
        opinion, record = _required_role(archive, role, SPECIALTY_MODELS[role])
        specialists.append(SpecialistRun(record=record, opinion=opinion))
    return archive, patient, prepared, evidence, retrieval, specialists


def _role_task(source, output, config, snapshot, role, *, group):
    archive, patient, prepared, evidence, retrieval, specialists = snapshot
    run = Run(config, output, StageBoyue(config), input_bytes=patient,
              clinical_as_of=archive.execution['clinical_as_of'],
              knowledge_cutoff=archive.execution['knowledge_cutoff'])
    run.grouped_molecular = True
    run.retrieval.registry.restore(evidence)
    run.retrieval.records = [row.model_copy(deep=True) for row in retrieval]
    if group == 'local':
        upstream = tuple(row for row in specialists if row.record.role in Foundation)
    else:
        upstream = ()
    visible_evidence = run.retrieval.view(role, upstream)
    visible_manifest = {
        'input_sha256': run.input_sha256,
        'patient_span_sha256': {
            row.id: __import__('hashlib').sha256(json.dumps(
                row.model_dump(mode='json'), ensure_ascii=False, sort_keys=True,
                separators=(',', ':')).encode()).hexdigest() for row in run.spans},
        'visible_evidence_ids': [row.id for row in visible_evidence],
        'visible_evidence_hashes': {row.id: row.content_sha256 for row in visible_evidence},
        'upstream_opinion_hashes': {row.record.role: row.record.output_sha256 for row in upstream},
        'active_evidence': config.active_evidence,
    }
    run.specialists = list(upstream)
    run.specialist(role, prepared, upstream)
    record = run.specialists[-1].record
    provider_calls = [row.model_dump(mode='json') for row in run.budget.calls]
    status, accepted = _accepted_status(record)
    return {
        'role': role,
        'status': status,
        'run_dir': str(run.run_dir),
        'record': record.model_dump(mode='json'),
        'provider_calls': provider_calls,
        'manifest': visible_manifest,
        'accepted': accepted,
    }


def _failed_role_result(output: Path, role: str, error: Exception) -> dict:
    result = {
        'role': role,
        'status': 'failed',
        'run_dir': None,
        'record': None,
        'provider_calls': [],
        'manifest': None,
        'accepted': False,
        'error': {'type': type(error).__name__},
    }
    role_dir = output / role
    execution_paths = sorted(role_dir.glob('*/execution.json'), key=lambda path: path.stat().st_mtime)
    if not execution_paths:
        return result

    execution_path = execution_paths[-1]
    result['run_dir'] = str(execution_path.parent)
    try:
        archive = RunArchive(execution_path.parent)
        result['provider_calls'] = archive.execution.get('model_calls', [])
        records = [row for row in archive.execution.get('stages', []) if row.get('stage') == role]
        if records:
            raw_record = records[-1]
            if raw_record.get('role') != role:
                raise ValueError('archived role identity does not match its requested worker')
            _, record = archive.role_output(f'roles/{role}', raw_record, SPECIALTY_MODELS[role])
            result['record'] = record.model_dump(mode='json')
    except Exception as capture_error:
        result['partial_capture_error'] = type(capture_error).__name__
    return result


def _safe_role_task(source, output, config, snapshot, role, *, group):
    try:
        return _role_task(source, output / role, config, snapshot, role, group=group)
    except Exception as error:
        return _failed_role_result(output, role, error)


def _usage_total(request_rows: list[dict], key: str):
    if not request_rows:
        return 0
    values = [row.get(key) for row in request_rows]
    return sum(values) if all(type(value) is int and value >= 0 for value in values) else None


def run_group(source: Path, output: Path, *, group: str, mode: str, concurrency: int) -> dict:
    if mode not in {'sequential', 'parallel'}:
        raise ValueError('mode must be sequential or parallel')
    if concurrency != 2:
        raise ValueError('this component probe fixes the maximum parallelism at 2')
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    roles = GROUPS[group]
    started = time.monotonic()
    summary = {
        'source_run_id': None,
        'source_run_path': str(source.resolve()),
        'source_input_sha256': None,
        'source_commit': None,
        'group': group,
        'mode': mode,
        'concurrency': 1 if mode == 'sequential' else 2,
        'fixed_evidence': True,
        'active_evidence': False,
        'role_count': len(roles),
        'completed_roles': 0,
        'accepted_roles': 0,
        'failed_roles': 0,
        'provider_requests': 0,
        'reported_input_tokens': 0,
        'reported_output_tokens': 0,
        'elapsed_seconds': 0,
        'results': [],
        'status': 'failed',
        'clinical_correctness': 'REQUIRES CLINICAL REVIEW',
    }
    try:
        snapshot = _load_snapshot(source)
    except Exception as error:
        summary['snapshot_error'] = {'type': type(error).__name__}
        summary['elapsed_seconds'] = time.monotonic() - started
        _write(output / 'component_summary.json', summary)
        return summary

    archive = snapshot[0]
    summary.update(
        source_run_id=archive.execution.get('run_id'),
        source_input_sha256=archive.execution.get('input_sha256'),
        source_commit=archive.execution.get('commit'),
    )
    archived = archive.execution.get('configuration', {})
    config = MultiConfig(
        model_name=archived.get('model_name', 'kimi-k3.1-pro'),
        reasoning_effort='low',
        guideline_manifest=archived.get('guideline_manifest', str(ROOT / 'mdt_v10/guidelines.json')),
        external_tools=[], active_evidence=False, budget_mode='observe',
        upstream_interface='focused', chair_interface='semantic', chair_projection=True,
        max_model_requests=8, max_physical_requests=12, max_recovery_requests=6,
        max_input_tokens=240_000, max_total_output_tokens=96_000, max_total_tokens=336_000,
        max_request_input_tokens=100_000, max_output_tokens=16_000,
        request_timeout_seconds=600, wall_time_seconds=900, finalize_reserve_seconds=10,
        max_transport_retries=0, allow_pharmacy_delta=False,
    )
    if mode == 'sequential':
        results = [_safe_role_task(source, output, config, snapshot, role, group=group) for role in roles]
    else:
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix='track-a-specialist') as executor:
            futures = [executor.submit(_safe_role_task, source, output, config, snapshot, role, group=group)
                       for role in roles]
            results = []
            for role, future in zip(roles, futures):
                try:
                    results.append(future.result())
                except Exception as error:
                    results.append(_failed_role_result(output, role, error))
    request_rows = [call for result in results for call in result.get('provider_calls', [])]
    summary.update(
        completed_roles=sum(row['status'] == 'completed' for row in results),
        accepted_roles=sum(row['accepted'] for row in results),
        failed_roles=sum(row['status'] == 'failed' for row in results),
        provider_requests=len(request_rows),
        reported_input_tokens=_usage_total(request_rows, 'input_tokens'),
        reported_output_tokens=_usage_total(request_rows, 'output_tokens'),
        elapsed_seconds=time.monotonic() - started,
        results=results,
    )
    summary['status'] = ('completed' if summary['failed_roles'] == 0
                         and summary['accepted_roles'] == summary['role_count'] else 'partial')
    _write(output / 'component_summary.json', summary)
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-run', required=True, type=Path)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--group', choices=GROUPS, required=True)
    parser.add_argument('--mode', choices=('sequential', 'parallel'), required=True)
    parser.add_argument('--concurrency', type=int, choices=(2,), default=2)
    args = parser.parse_args(argv)
    os.umask(0o077)
    summary = run_group(args.source_run, args.out, group=args.group, mode=args.mode,
                        concurrency=args.concurrency)
    print(json.dumps({key: summary[key] for key in ('mode', 'group', 'accepted_roles', 'role_count',
                                                       'provider_requests', 'reported_input_tokens',
                                                       'reported_output_tokens', 'elapsed_seconds')}, ensure_ascii=False))
    return 0 if summary['status'] == 'completed' and summary['accepted_roles'] == summary['role_count'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
