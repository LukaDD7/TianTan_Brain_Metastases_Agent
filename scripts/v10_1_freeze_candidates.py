"""Index immutable local provider receipts for interface regression. Contains no case data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from collections import Counter
from copy import deepcopy
from pathlib import Path

from mdt_v10_multi.budget import repeating_reference_list
from mdt_v10_multi.transport import (decode_json, fingerprint, has_tool_name_markup, matches_structured_receipt, safe_id,
                                    structured_reply, tool_reply_fields, verify_structured_projection)


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def matches_completion(call, wire):
    # Older ledgers stored the envelope id under provider_request_id. Current
    # ledgers reserve that field for the gateway's HTTP header.
    identifier = call.get('completion_id', call.get('provider_request_id'))
    if identifier != wire['response']['id']:
        return False
    dispatch = call.get('logical_request_id')
    structured = bool(call.get('provider_receipt_sha256')) or 'structured_format' in wire or 'physical_attempt_id' in wire
    if not dispatch:
        return not structured and bool(identifier) and not wire.get('logical_request_id')
    # The first transport ledgers embedded dispatch identity in the function
    # name before the wire projection gained its own identity and hash.
    legacy_dispatch = 'provider_envelope_sha256' not in call and 'logical_request_id' not in wire
    wire_identity_matches = wire.get('logical_request_id') == dispatch or (legacy_dispatch and bool(identifier))
    expected_fn = wire.get('expected_function')
    fn_matches = isinstance(expected_fn, str) and bool(expected_fn) and (
        expected_fn.endswith('_' + dispatch) or not legacy_dispatch or expected_fn == wire.get('returned_function')
    )
    attempts = call.get('transport_attempts', [])
    if (not wire_identity_matches or not fn_matches
            or not attempts or call.get('transport_status') != 'COMPLETED'):
        return False
    last = attempts[-1]
    if (last['status'] != 'COMPLETED' or not last['response_received'] or last['outcome_unknown']
            or last['completion_id'] != identifier or wire['finish_reason'] != call['finish_reason']):
        return False
    envelope = wire.get('provider_envelope')
    if structured:
        if (not matches_structured_receipt(call, wire, last)
                or not isinstance(envelope, dict) or safe_id(envelope.get('id')) != identifier):
            return False
        legacy_dispatch = False
    if legacy_dispatch:
        return (last.get('finish_reason') == call['finish_reason']
                and isinstance(envelope, dict) and safe_id(envelope.get('id')) == identifier)
    envelope_hash = call.get('provider_envelope_sha256')
    return envelope_hash is not None and fingerprint(envelope) == envelope_hash


def argument_sha(wire):
    raw = wire['wire_arguments']
    if isinstance(raw, str):
        return hashlib.sha256(raw.encode()).hexdigest()
    return fingerprint(raw) if 'structured_format' in wire and raw is not None else None


def archived_arguments(wire):
    """Recover the value recorded by the adapter that wrote the receipt."""
    raw = wire['wire_arguments']
    envelope = wire.get('provider_envelope')
    if 'structured_format' in wire or 'physical_attempt_id' in wire:
        if not isinstance(envelope, dict):
            raise ValueError('invalid archived Provider envelope receipt')
        reply = structured_reply(envelope, wire['expected_function'])
        if (not verify_structured_projection(wire, reply)
                or wire.get('invalid_envelope') and envelope):
            raise ValueError('saved structured projection differs from the Provider envelope receipt')
        return reply.value

    try:
        submitted = decode_json(raw) if isinstance(raw, str) else raw
    except (ValueError, RecursionError):
        submitted = None
    finish = wire.get('finish_reason')
    usable_finish = finish in {'tool_calls', 'stop'}
    if envelope is not None:
        if not isinstance(envelope, dict):
            raise ValueError('invalid archived Provider envelope receipt')
        message, function, ambiguous, observed_finish = tool_reply_fields(envelope)
        name, expected = function.get('name'), wire['expected_function']
        matched = not ambiguous and name == expected
        malformed = not ambiguous and not matched and usable_finish and has_tool_name_markup(expected, name)
        returned = wire.get('returned_function')
        flags = {
            'invalid_arguments': matched and not isinstance(submitted, dict),
            'unexpected_tool_call': ambiguous or not matched and message.get('tool_calls') not in (None, []),
            'malformed_tool_name': malformed,
        }
        repeated = wire.get('repeating_reference_list')
        if (observed_finish != finish or fingerprint(function.get('arguments')) != fingerprint(raw)
                or returned not in (None, safe_id(name)) or matched and returned != expected
                or any(bool(wire.get(flag)) != observed for flag, observed in flags.items())
                or wire.get('invalid_envelope') and envelope
                or repeated and (not (matched or malformed)
                                 or repeated != repeating_reference_list(submitted if submitted is not None else raw))):
            raise ValueError('saved tool call projection differs from the Provider envelope receipt')
        unusable = not usable_finish or not matched or not isinstance(submitted, dict)
        if wire.get('source_references_collapsed'):
            if unusable or not repeated:
                raise ValueError('reference normalization lacks a completed legacy submission')
            submitted = deepcopy(submitted)
            repeating_reference_list(submitted, collapse=True)
        elif repeated:
            unusable = True
    else:
        # Legacy receipts can predate the complete Provider envelope.
        unusable = (not usable_finish or wire.get('returned_function') != wire.get('expected_function')
                    or not isinstance(submitted, dict))
    return None if unusable else submitted


def verify_arguments(candidate, wire):
    submitted = archived_arguments(wire)
    value = candidate['value']
    if value is None:
        if candidate['status'] != 'rejected' or not candidate['error'] or submitted is not None:
            raise ValueError('empty candidate lacks an unusable wire response receipt')
        return
    if submitted is None:
        raise ValueError('parsed candidate lacks a usable wire response receipt')
    if not isinstance(submitted, dict) or not isinstance(value, dict):
        raise ValueError('archived wire arguments and parsed candidate must be objects')
    legacy_identity_field = all(name not in wire for name in ('logical_request_id', 'provider_envelope',
                                                              'expected_function', 'returned_function'))
    if legacy_identity_field and 'execution_id' in submitted and 'execution_id' not in value:
        # Receipts from before function-name binding stored authenticated arguments separately.
        if not isinstance(submitted['execution_id'], str):
            raise ValueError('invalid archived execution identity')
        submitted = {name: item for name, item in submitted.items() if name != 'execution_id'}
    if json.dumps(submitted, sort_keys=True) != json.dumps(value, sort_keys=True):
        raise ValueError('parsed original differs from wire arguments')


def content_ranges(value, prefix=()):
    if isinstance(value, dict):
        for name, child in value.items():
            path = (*prefix, name)
            if isinstance(child, list):
                yield '/'.join(path), len(child)
            elif isinstance(child, dict):
                yield from content_ranges(child, path)


def role_directories(run, stages):
    occurrences = Counter()
    for role in stages:
        stage = role['stage']
        occurrences[stage] += 1
        occurrence = occurrences[stage]
        root = run / 'roles' / stage
        yield occurrence, root if occurrence == 1 else root / f'round_{occurrence:03d}'


def entries(run, stages=None):
    ledger = read(run / 'execution.json')
    for role, (_, folder) in zip(ledger['stages'], role_directories(run, ledger['stages']), strict=True):
        stage = role['stage']
        if not role['call_indices'] or (stages and stage not in stages):
            continue
        if read(folder / 'record.json') != role:
            raise ValueError('role receipt does not match the execution ledger')
        candidates, wires = (folder / name for name in ('candidates.json', 'provider_outputs.json'))
        answered = []
        for number in role['call_indices']:
            if type(number) is not int or not 1 <= number <= len(ledger['model_calls']):
                raise ValueError('call does not belong to the indexed stage')
            call = ledger['model_calls'][number - 1]
            if call['stage'] != stage or call.get('draft_sha256') != role.get('draft_sha256'):
                raise ValueError('call does not belong to the indexed stage')
            if call['status'] == 'failed' and call.get('transport_status') in {'TRANSPORT_FAILED', 'OUTCOME_UNKNOWN'}:
                continue  # The failure remains in the ledger and has no reply to freeze.
            answered.append((number, call))
        for (call_number, call), candidate, wire in zip(answered, read(candidates), read(wires), strict=True):
            if not (call['stage'] == candidate['stage'] == wire['stage'] == stage
                    and call['attempt'] == candidate['attempt']
                    and (not call.get('logical_request_id') or
                         wire.get('logical_request_id') == call['logical_request_id'] or
                         wire['expected_function'].endswith('_' + call['logical_request_id']))
                    and matches_completion(call, wire)):
                raise ValueError('receipt does not match local dispatch')
            verify_arguments(candidate, wire)
            yield dict(run=str(run.resolve()), commit=ledger['commit'], source=ledger['source_sha256'],
                       input=ledger['input_sha256'], stage=stage, attempt=call['attempt'],
                       call_number=call_number, call=call, original_error=candidate['error'],
                       original_status=candidate['status'], content_ranges=dict(content_ranges(candidate['value'])),
                       provider_file_sha256=sha(wires), candidate_file_sha256=sha(candidates),
                       wire_sha256=argument_sha(wire))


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
