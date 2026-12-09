"""Replay original transport replies against reconstructed requests."""

from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from .imaging_provider import ChatFailure, wire_json, wire_value


class RecordedProvider:
    """Replay original responses while requiring the runner to rebuild every request."""

    def __init__(self, events):
        self.events = deque(event for event in events if event["event"] in {"request", "response"})

    @staticmethod
    def retry_allowed(response, status, following_request=None):
        if status == "connect_failed":
            return ("http_status" not in response
                    and response.get("error") in {"ConnectError", "ConnectTimeout", "PoolTimeout"})
        if status not in {"http_429", "http_503"}:
            return False
        header = response["retry_after"]
        if header is None:
            return True
        if header.isascii() and header.isdecimal() and len(header) <= 9:
            return int(header) <= 30
        try:
            deadline = parsedate_to_datetime(header)
            if deadline.tzinfo is None:
                deadline = deadline.replace(tzinfo=timezone.utc)
            response_at = datetime.fromisoformat(response["at"])
            if following_request is None:
                return (deadline - response_at).total_seconds() <= 30
            # The policy clock is sampled after recording the response. That
            # sample cannot be reconstructed exactly from the saved trace.
            retry_at = datetime.fromisoformat(following_request["at"])
            return retry_at >= max(response_at, deadline)
        except (ValueError, TypeError, OverflowError):
            return False

    def complete(self, body, record, *, turn):
        attempt = 0
        duplicate_possible = False
        while True:
            attempt += 1
            if len(self.events) < 2:
                raise ValueError("Recorded Provider request or response is missing")
            request = self.events.popleft()
            response = self.events.popleft()
            if ((request["event"], request["turn"], request["attempt"]) != ("request", turn, attempt)
                    or (response["event"], response["turn"], response["attempt"]) != ("response", turn, attempt)
                    or request["body"] != wire_json(body)
                    or request["duplicate_possible"] is not duplicate_possible):
                raise ValueError("Recorded Provider call does not match rebuilt request")
            for event in (request, response):
                record(event["event"], **{key: value for key, value in event.items()
                                         if key not in ("event", "at")})

            if "error" in response:
                status = "connect_failed" if self.retry_allowed(response, "connect_failed") else "outcome_unknown"
                if response["status"] != status:
                    raise ValueError("Recorded transport status contradicts the observed error")
            else:
                try:
                    payload = wire_value(response["body"]) if "body" in response else None
                except (ValueError, RecursionError):
                    payload = None
                if isinstance(payload, dict):
                    for field, key in (("completion_id", "id"), ("model", "model"), ("usage", "usage")):
                        if field not in response or response[field] != payload.get(key):
                            raise ValueError(f"Recorded Provider {field} differs from response body")
                elif any(field in response for field in ("completion_id", "model", "usage")):
                    raise ValueError("Recorded Provider summary lacks a parsed response body")
                if not 200 <= response["http_status"] < 300:
                    status = f'http_{response["http_status"]}'
                elif isinstance(payload, dict) and not payload.get("error"):
                    return payload
                else:
                    status = "invalid_provider_response"

            next_request = self.events[0] if self.events else None
            retry_request = (next_request if next_request and next_request["event"] == "request"
                             and (next_request["turn"], next_request["attempt"]) == (turn, 2) else None)
            if attempt == 1 and self.retry_allowed(response, status, retry_request):
                duplicate_possible = status == "http_503"
                continue
            raise ChatFailure(status)

    def check_exhausted(self):
        if self.events:
            raise ValueError("Unexpected request or response after replay completed")
