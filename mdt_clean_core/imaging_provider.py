"""Small, auditable transport for the project's Boyue chat endpoint."""

from __future__ import annotations

from base64 import b64encode
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
import time

import httpx

from .sources import read_json


BASE_URL = "https://apicz.boyuerichdata.com/v1"


def wire_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def wire_value(raw):
    value = read_json(raw)
    wire_json(value).encode("utf-8")
    return value


def saved_body(data):
    try:
        return {"body": data.decode("utf-8")}
    except UnicodeDecodeError:
        return {"body_base64": b64encode(data).decode("ascii")}


class ChatFailure(Exception):
    pass


def retry_delay(header):
    if header is None:
        return 2
    if header.isascii() and header.isdecimal() and len(header) <= 9:
        return int(header)
    try:
        when = parsedate_to_datetime(header)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, (when - datetime.now(timezone.utc)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return None


class Boyue:
    def __init__(self, client: httpx.Client):
        config = os.getenv("BOYU_API_BASE", "").rstrip("/")
        key = os.getenv("BOYU_API_KEY")
        if config != BASE_URL or not key:
            raise ValueError("需要项目 Boyue HTTPS 端点和 BOYU_API_KEY")
        self.client = client
        self.headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}

    def complete(self, body, record, *, turn):
        # This exact JSON string is both recorded before dispatch and sent as UTF-8.
        payload = wire_json(body)
        duplicate_possible = False
        for attempt in (1, 2):
            record("request", turn=turn, attempt=attempt, body=payload, duplicate_possible=duplicate_possible)
            started = time.monotonic()
            event = dict(turn=turn, attempt=attempt)
            data = bytearray()
            try:
                with self.client.stream("POST", BASE_URL + "/chat/completions", headers=self.headers,
                                        content=payload.encode("utf-8"), follow_redirects=False) as response:
                    event.update(http_status=response.status_code, gateway_request_id=response.headers.get("x-request-id"),
                                 retry_after=response.headers.get("retry-after"))
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
            except httpx.RequestError as exc:
                connect_failure = "http_status" not in event and isinstance(
                    exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
                status = "connect_failed" if connect_failure else "outcome_unknown"
                if "http_status" in event:
                    event.update(saved_body(data), partial_body=True)
                record("response", **event, elapsed_s=time.monotonic() - started,
                       error=type(exc).__name__, status=status)
                if connect_failure and attempt == 1:
                    time.sleep(2)
                    continue
                raise ChatFailure(status) from None

            event.update(saved_body(data), elapsed_s=time.monotonic() - started)
            try:
                result = wire_value(event["body"]) if "body" in event else None
            except (ValueError, RecursionError):
                result = None
            if isinstance(result, dict):
                event.update(completion_id=result.get("id"), model=result.get("model"), usage=result.get("usage"))
            record("response", **event)
            if not response.is_success:
                if attempt == 1 and response.status_code in (429, 503):
                    delay = retry_delay(event["retry_after"])
                    if delay is not None and delay <= 30:
                        duplicate_possible = response.status_code == 503
                        time.sleep(delay)
                        continue
                raise ChatFailure(f"http_{response.status_code}")
            if not isinstance(result, dict) or result.get("error"):
                raise ChatFailure("invalid_provider_response")
            return result
