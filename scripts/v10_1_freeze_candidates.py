"""Index immutable local provider receipts for interface regression. Contains no case data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def matches_completion(call, wire):
    # Older ledgers stored the envelope id under provider_request_id. Current
    # ledgers reserve that field for the gateway's HTTP header.
    identifier = call.get('completion_id', call.get('provider_request_id'))
    return bool(identifier and identifier == wire['response']['id'])


def content_ranges(value, prefix=()):
    if isinstance(value, dict):
        for name, child in value.items():
            path = (*prefix, name)
            if isinstance(child, list):
                yield '/'.join(path), len(child)
            elif isinstance(child, dict):
                yield from content_ranges(child, path)


def entries(run, stages=None):
    ledger = read(run / 'execution.json')
    for role in ledger['stages']:
        stage = role['stage']
        if not role['call_indices'] or (stages and stage not in stages):
            continue
        folder = run / 'roles' / stage
        candidates, wires = (folder / name for name in ('candidates.json', 'provider_outputs.json'))
        answered = []
        for number in role['call_indices']:
            call = ledger['model_calls'][number - 1]
            if number < 1 or call['stage'] != stage:
                raise ValueError('call does not belong to the indexed stage')
            if call['status'] == 'failed' and call.get('transport_status') in {'TRANSPORT_FAILED', 'OUTCOME_UNKNOWN'}:
                continue  # The failure remains in the ledger and has no reply to freeze.
            answered.append((number, call))
        for (call_number, call), candidate, wire in zip(answered, read(candidates), read(wires), strict=True):
            if not (call['stage'] == candidate['stage'] == wire['stage'] == stage
                    and call['attempt'] == candidate['attempt']
                    and (not call.get('logical_request_id') or
                         wire['expected_function'].endswith('_' + call['logical_request_id']))
                    and matches_completion(call, wire)):
                raise ValueError('receipt does not match local dispatch')
            raw = wire['wire_arguments']
            arguments = json.loads(raw) if isinstance(raw, str) else raw
            if {k: v for k, v in arguments.items() if k != 'execution_id'} != candidate['value']:
                raise ValueError('parsed original differs from wire arguments')
            yield dict(run=str(run.resolve()), commit=ledger['commit'], source=ledger['source_sha256'],
                       input=ledger['input_sha256'], stage=stage, attempt=call['attempt'],
                       call_number=call_number, call=call, original_error=candidate['error'],
                       original_status=candidate['status'], content_ranges=dict(content_ranges(candidate['value'])),
                       provider_file_sha256=sha(wires), candidate_file_sha256=sha(candidates),
                       wire_sha256=hashlib.sha256(raw.encode()).hexdigest() if isinstance(raw, str) else None)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--formal', type=Path, nargs='+', required=True, help='frozen, local run directories')
    ap.add_argument('--re-review', type=Path, required=True)
    ap.add_argument('--ten-replay', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    os.umask(0o077)
    rows = [row for run in args.formal for row in entries(run)]
    probes = read(args.ten_replay)
    for run, case in zip(args.formal, probes['cases'].values(), strict=True):
        for stage, verified in case['verified_stage_requests'].items():
            for record in verified:
                row, = [r for r in rows if r['run'] == str(run.resolve()) and r['stage'] == stage
                        and r['attempt'] == record['attempt']]
                if not record['wire_candidate_matched'] or not record['original_prompt_and_schema_matched']:
                    raise ValueError('original key candidate bounds not verified')
                row['frozen_replay'] = record
    rows += list(entries(args.re_review, {'re_review'}))
    args.out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with args.out.open('x') as writer:
        json.dump(rows, writer, ensure_ascii=False, indent=2)
    print(f'Indexed {len(rows)} original replies including {sum("frozen_replay" in r for r in rows)} frozen replays.')


if __name__ == '__main__':
    main()
