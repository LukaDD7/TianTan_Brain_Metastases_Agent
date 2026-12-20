"""Run the five prespecified held-out arms with a common blind evaluator."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import fcntl
import json
from contextlib import contextmanager
from pathlib import Path

from mdt_v10.boyue import LIVE_PROVIDERS, load_local_env

from ..budget import MINIMAX_M4
from ..pipeline import _source_hashes, digest, run_mdt
from .case_rag import load_index
from .cohort import load_evidence, load_manifest, read_case, read_json, verify_seal, write_json
from .estimates import ARMS, dry_budget
from .guardrails import load_memory_pack
from .receipts import StudyRun, completed_path, no_reused_dispatches, require, study_config, summarize_runs


@contextmanager
def locked_directory(directory):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def run_job(directory, *, case, patient, snapshot, config, pack=None, rag_index=None,
            single=False, blind=False, resume=False):
    with locked_directory(directory):
        existing = completed_path(directory, resume=resume)
        require(resume or existing is None, 'existing study job; supply --resume')
        require(resume or not any(directory.glob('*/execution.json')), 'existing study attempts; supply --resume')
        if existing is not None and resume:
            previous = read_json(existing / 'execution.json')
            require(previous['source_sha256'] == digest(_source_hashes()),
                    'cannot resume a case/arm under a different runtime source fingerprint')
        if existing is None:
            result = run_mdt(patient, config, output_root=directory, frozen_evidence=snapshot,
                             single_model=single, blind_review=blind)
            existing = result.run_dir
        checked = StudyRun(existing, case=case, patient=patient, snapshot=snapshot, memory_mode=config.memory_mode,
                           pack=pack, rag_index=rag_index, disable_auditor=config.disable_auditor,
                           single=single, blind=blind, provider=config.provider, model_name=config.model_name,
                           reasoning_effort=config.reasoning_effort,
                           request_timeout_seconds=config.request_timeout_seconds,
                           max_transport_retries=config.max_transport_retries)
        write_json(directory / 'run.json', {'run_id': existing.name, 'input_sha256': case.input_sha256})
        return checked


def arm_config(arm, pack_path, index_path, **route):
    return study_config(mode={'audited_mdt_audit_memory': 'audit_memory',
                              'audited_mdt_naive_rag': 'naive_case_rag'}.get(arm, 'none'),
                        pack=pack_path if arm == ARMS[4] else None, index=index_path if arm == ARMS[3] else None,
                        disable_auditor=arm in ARMS[:2], **route)


def study_cases(manifest, split, case_dir, evidence_dir):
    cases = manifest.select(split)
    return [(case, read_case(case_dir, case), load_evidence(evidence_dir, case)) for case in cases]


def approved_pack(path, manifest):
    outside_dev = [case.input_sha256 for case in manifest.cases if case.split != 'DEV_EVOLUTION']
    pack = load_memory_pack(path, outside_dev)
    record = read_json(path.parent / 'round_result.json')
    require(record.get('status') == 'PROMOTED' and record.get('round') == pack.evolution_round
            and record.get('promoted_pack_sha256') == pack.pack_sha256
            and record.get('manifest_sha256') == manifest.manifest_sha256 and pack.entries,
            'Arm 4 requires a pack promoted on the assigned cohort')
    require(sorted(pack.dev_case_sha256s) == sorted(case.input_sha256 for case in manifest.select('DEV_EVOLUTION')),
            'promoted pack lineage differs from the assigned DEV split')
    return pack


def experiment_context(manifest_path, case_dir, evidence_dir, pack_path, index_path, *,
                       provider='boyue', model_name=MINIMAX_M4, reasoning_effort='low',
                       request_timeout_seconds=480, max_transport_retries=0):
    manifest = load_manifest(manifest_path)
    pack = approved_pack(pack_path, manifest)
    from .evolution import verify_round
    require(verify_round(pack_path.parent)['status'] == 'PROMOTED', 'Arm 4 requires a verified VAL promotion')
    index, indexed_cohort = load_index(index_path)
    require(indexed_cohort.manifest_sha256 == manifest.manifest_sha256, 'case-RAG index uses a different cohort')
    cases = study_cases(manifest, 'TEST_HELD_OUT', case_dir, evidence_dir)
    plan = {
        'provider': provider, 'model_name': model_name, 'reasoning_effort': reasoning_effort,
        'request_timeout_seconds': request_timeout_seconds, 'max_transport_retries': max_transport_retries,
        'manifest': str(manifest_path.resolve()), 'manifest_sha256': manifest.manifest_sha256,
        'case_dir': str(case_dir.resolve()), 'evidence_dir': str(evidence_dir.resolve()),
        'pack': str(pack_path.resolve()), 'memory_pack_sha256': pack.pack_sha256,
        'case_rag_index': str(index_path.resolve()), 'case_rag_index_sha256': index.index_sha256,
        'arms': list(ARMS),
        'cases': [{'case_id': case.case_id, 'input_sha256': case.input_sha256,
                   'evidence_snapshot_sha256': snapshot.snapshot_sha256} for case, _, snapshot in cases],
    }
    return plan, pack, index, cases


def run_experiment(*, manifest, case_dir, evidence_dir, pack, index, out, resume,
                   provider='boyue', model_name=MINIMAX_M4, reasoning_effort='low',
                   request_timeout_seconds=480, max_transport_retries=0, workers=1):
    route = {'provider': provider, 'model_name': model_name, 'reasoning_effort': reasoning_effort,
             'request_timeout_seconds': request_timeout_seconds, 'max_transport_retries': max_transport_retries}
    plan, memory, rag, cases = experiment_context(manifest, case_dir, evidence_dir, pack, index, **route)
    with locked_directory(out):
        plan_path = out / 'experiment_manifest.json'
        if plan_path.exists():
            require(resume and read_json(plan_path) == plan, 'experiment manifest differs or --resume is absent')
        else:
            require(not any(out.glob('*/*/*/execution.json')), 'study directories already exist without a manifest')
            write_json(plan_path, plan)
        runs = {arm: [] for arm in ARMS}
        workers = max(1, workers)
        # Run arm-major so concurrent workers share identical arm-level prompts/tools for provider prompt caching.
        for arm in ARMS:
            cfg = arm_config(arm, pack, index, **route)
            arm_pack = memory if arm == ARMS[4] else None
            arm_rag = rag if arm == ARMS[3] else None
            is_single = arm == ARMS[0]
            if workers > 1 and len(cases) > 1:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(run_job, out / case.case_id / arm, case=case, patient=patient,
                                           snapshot=snapshot, config=cfg, pack=arm_pack, rag_index=arm_rag,
                                           single=is_single, blind=True, resume=resume)
                               for case, patient, snapshot in cases]
                    runs[arm] = [future.result() for future in futures]
            else:
                runs[arm] = [run_job(out / case.case_id / arm, case=case, patient=patient, snapshot=snapshot,
                                     config=cfg, pack=arm_pack, rag_index=arm_rag,
                                     single=is_single, blind=True, resume=resume)
                             for case, patient, snapshot in cases]
        metrics = experiment_metrics(runs)
        write_json(out / 'experiment_results.json', metrics)
    return metrics


def experiment_metrics(runs):
    all_runs = [run for group in runs.values() for run in group]
    no_reused_dispatches(all_runs)
    require(len({run.execution['source_sha256'] for run in all_runs}) == 1,
            'experiment mixed runtime source fingerprints')
    return {arm: summarize_runs(group, blind=True) for arm, group in runs.items()}


def verify_experiment(out):
    saved = read_json(out / 'experiment_manifest.json')
    route = {'provider': saved.get('provider', 'boyue'), 'model_name': saved.get('model_name', MINIMAX_M4),
             'reasoning_effort': saved.get('reasoning_effort', 'low'),
             'request_timeout_seconds': saved.get('request_timeout_seconds', 480),
             'max_transport_retries': saved.get('max_transport_retries', 0)}
    plan, memory, rag, cases = experiment_context(Path(saved['manifest']), Path(saved['case_dir']),
                                                  Path(saved['evidence_dir']), Path(saved['pack']),
                                                  Path(saved['case_rag_index']), **route)
    require(saved == plan, 'experiment manifest identity or frozen source changed')
    assignments = {(case.case_id, arm) for case, _, _ in cases for arm in ARMS}
    actual_jobs = [*out.glob('*/*/run.json'), *out.glob('*/*/*/execution.json')]
    require({tuple(path.relative_to(out).parts[:2]) for path in actual_jobs} == assignments,
            'experiment directory contains missing or unassigned case/arm receipts')
    runs = {arm: [] for arm in ARMS}
    for case, patient, snapshot in cases:
        for arm in ARMS:
            path = completed_path(out / case.case_id / arm)
            require(path is not None, 'missing final experiment case/arm receipt')
            config = arm_config(arm, None, None, **route)
            runs[arm].append(StudyRun(path, case=case, patient=patient, snapshot=snapshot, memory_mode=config.memory_mode,
                                      pack=memory if arm == ARMS[4] else None,
                                      rag_index=rag if arm == ARMS[3] else None,
                                      disable_auditor=config.disable_auditor, single=arm == ARMS[0], blind=True,
                                      **route))
    metrics = experiment_metrics(runs)
    require(metrics == read_json(out / 'experiment_results.json'), 'experiment metrics differ from the strict scan')
    return metrics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path)
    parser.add_argument('--case-dir', type=Path)
    parser.add_argument('--evidence-dir', type=Path)
    parser.add_argument('--memory-pack', type=Path)
    parser.add_argument('--case-rag-index', type=Path)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--provider', choices=sorted(LIVE_PROVIDERS), default='boyue')
    parser.add_argument('--model', default=MINIMAX_M4)
    parser.add_argument('--reasoning-effort', choices=('low', 'high', 'max'), default='low')
    parser.add_argument('--request-timeout-seconds', type=float, default=480)
    parser.add_argument('--max-transport-retries', type=int, default=6)
    parser.add_argument('--workers', type=int, default=1)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--test-count', type=int, default=15)
    args = parser.parse_args(argv)
    if args.dry_run:
        count = len(load_manifest(args.manifest).select('TEST_HELD_OUT')) if args.manifest else args.test_count
        if count < 1:
            parser.error('--test-count must be positive')
        result = dry_budget(test=count, include_evolution=False)
        if args.out is not None:
            write_json(args.out / 'dry_run.json', result)
    else:
        if any(value is None for value in (args.manifest, args.case_dir, args.evidence_dir, args.memory_pack,
                                          args.case_rag_index, args.out)):
            parser.error('a real experiment requires the manifest, original case directory, evidence, promoted pack, RAG index and output directory')
        load_local_env()
        result = run_experiment(manifest=args.manifest, case_dir=args.case_dir, evidence_dir=args.evidence_dir,
                                pack=args.memory_pack, index=args.case_rag_index, out=args.out, resume=args.resume,
                                provider=args.provider, model_name=args.model, reasoning_effort=args.reasoning_effort,
                                request_timeout_seconds=args.request_timeout_seconds,
                                max_transport_retries=args.max_transport_retries, workers=max(1, args.workers))
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
