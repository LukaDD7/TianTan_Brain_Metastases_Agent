"""One model-list request and one function call, without case data or retries."""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import httpx
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = ROOT / 'private'
GATEWAY_BASE = 'https://keystar.dpdns.org/v1'
RECEIPT = PRIVATE / 'v10_2_overnight_pilot' / 'gateway_probe_minimax_m4.json'
sys.path.insert(0, str(ROOT))

from mdt_v10.pipeline import atomic_write_text
from mdt_v10_multi.budget import MINIMAX_M4, MultiConfig, StageBoyue
from mdt_v10_multi.fields import WireModel
from mdt_v10_multi.transport import decode_json, safe_id, structured_reply


class GatewayProbe(WireModel):
    result: Literal['ready']


def request(client, method, url, api_key, *, body=None):
    start = time.monotonic()
    try:
        response = client.request(method, url, json=body)
    except httpx.HTTPError as exc:
        return {'transport_error': type(exc).__name__, 'seconds': time.monotonic() - start}, {}
    receipt = {'http_status': response.status_code, 'seconds': time.monotonic() - start}
    for header in ('x-request-id', 'request-id'):
        if value := safe_id(response.headers.get(header), api_key):
            receipt[header] = value
    try:
        value = decode_json(response.content)
    except (ValueError, RecursionError):
        return receipt, {}
    return receipt, value if isinstance(value, dict) else {}


def probe():
    key = os.environ.get('KEYSTAR_API_KEY')
    if not key and os.environ.get('BOYU_API_BASE', '').rstrip('/') == GATEWAY_BASE:
        key = os.environ.get('BOYU_API_KEY')
    adapter = StageBoyue(MultiConfig(api_base=GATEWAY_BASE, model_name=MINIMAX_M4,
                                    max_output_tokens=32_768, reasoning_effort='low'), api_key=key)
    prompt = adapter.prepare_request_prompt('Call the registered tool once with result "ready".')
    body = adapter._body(GatewayProbe, prompt)
    name = body['tools'][0]['function']['name']
    headers = {'Authorization': f'Bearer {key}'} if key else {}
    with httpx.Client(headers=headers, follow_redirects=False,
                      timeout=httpx.Timeout(45, connect=15), transport=httpx.HTTPTransport(retries=0)) as client:
        models, listing = request(client, 'GET', GATEWAY_BASE + '/models', key)
        post, envelope = request(client, 'POST', adapter.url, key, body=body)
    rows = listing.get('data')
    models['listed_exact_model_id'] = isinstance(rows, list) and any(
        isinstance(row, dict) and row.get('id') == MINIMAX_M4 for row in rows)
    reply = structured_reply(envelope, name)
    structured_valid = False
    if reply.value is not None and reply.name == name:
        try:
            GatewayProbe.model_validate(reply.value)
            structured_valid = True
        except ValidationError:
            pass
    error = envelope.get('error')
    message = error.get('message', '') if isinstance(error, dict) else ''
    message = message.casefold() if isinstance(message, str) else ''
    post.update(model=safe_id(envelope.get('model'), key),
                completion_id=safe_id(envelope.get('id'), key),
                tool_choice=body['tool_choice'], temperature=body['temperature'],
                max_tokens=body['max_tokens'], reasoning_effort=body['reasoning_effort'],
                finish_reason=reply.finish, structured_format=reply.format, structured_error=reply.error,
                exact_function_name=reply.name == name, structured_valid=structured_valid,
                error_code=safe_id(error.get('code'), key) if isinstance(error, dict) else None,
                error_mentions_auto_tool_choice='tool_choice' in message and 'auto' in message)
    usage = envelope.get('usage')
    post['usage'] = {key: usage[key] for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')
                     if isinstance(usage, dict) and type(usage.get(key)) is int and usage[key] >= 0}
    passed = (200 <= models.get('http_status', 0) < 300 and 200 <= post.get('http_status', 0) < 300
              and models['listed_exact_model_id'] and post['model'] == MINIMAX_M4 and structured_valid)
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'api_base': GATEWAY_BASE,
            'authentication': 'configured' if key else 'anonymous', 'model_id': MINIMAX_M4,
            'models': models, 'completion': post, 'passed': passed,
            'tool_choice_compatibility': {'explicit_function': 'verified' if passed else 'unverified',
                                          'auto': 'not_tested'}}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, default=RECEIPT)
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if PRIVATE.is_symlink() or not out.is_relative_to(PRIVATE) or out == PRIVATE:
        parser.error('the receipt must be written inside the repository private directory')
    if out.exists():
        parser.error('the receipt already exists; choose a new path for a separately authorized probe')
    receipt = probe()
    atomic_write_text(out, json.dumps(receipt, indent=2) + '\n')
    print(out)
    return 0 if receipt['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
