"""One HTTP request with verified TLS and an optional total deadline."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar

import httpx


# Instrumentation and the logical request's inactivity window are caller-local.
observation = ContextVar("http_observation", default=None)
inactivity = ContextVar("http_inactivity", default=None)
CONNECT_TIMEOUT_SECONDS = 30.0
IDLE_TIMEOUT_SECONDS = 900.0


def timeout_settings(total):
    if total is not None:
        return dict.fromkeys(('connect', 'read', 'write', 'pool', 'total'), total)
    return {'connect': CONNECT_TIMEOUT_SECONDS, 'read': IDLE_TIMEOUT_SECONDS, 'write': IDLE_TIMEOUT_SECONDS,
            'pool': CONNECT_TIMEOUT_SECONDS, 'total': None}


class HTTPRequestError(RuntimeError):
    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class HTTPInactivityError(TimeoutError):
    pass


DEFAULT_USER_AGENT = "openai-python/1.60.0"


def request(method: str, url: str, *, timeout_seconds: float | None, **kwargs) -> httpx.Response:
    raw_headers = httpx.Headers(kwargs.get("headers"))
    if "user-agent" not in raw_headers:
        raw_headers["User-Agent"] = DEFAULT_USER_AGENT
    if "accept" not in raw_headers:
        raw_headers["Accept"] = "application/json"
    kwargs["headers"] = dict(raw_headers)

    async def send(progress=None, refresh=None):
        observed = observation.get()
        if observed:
            observer, error_capture, credential, response_capture = observed
            if credential is None:
                headers = httpx.Headers(kwargs.get('headers'))
                authorization = headers.get('Authorization', '')
                credential = (authorization[7:] if authorization.startswith('Bearer ')
                              else headers.get('api-key')
                              or httpx.QueryParams(kwargs.get('params') or kwargs.get('data')).get('api_key'))

            async def trace(event, info):
                await observer.trace(event, info)
                if refresh is not None:
                    refresh()

            kwargs["extensions"] = {**kwargs.get("extensions", {}), "trace": trace}
        transport = httpx.AsyncHTTPTransport(retries=0)
        settings = timeout_settings(timeout_seconds)
        timeout = httpx.Timeout(**{key: value for key, value in settings.items() if key != 'total'})
        async with httpx.AsyncClient(
            transport=transport, timeout=timeout, follow_redirects=False,
        ) as client:
            async with client.stream(method, url, **kwargs) as response:
                if observed:
                    observer.headers(response, credential)
                    if refresh is not None:
                        refresh()
                if not 200 <= response.status_code < 300:
                    # Only the fixed synthetic diagnostic can opt in to a bounded error body.
                    if observed and error_capture is not None:
                        sample = bytearray()
                        async for chunk in response.aiter_bytes():
                            room = 65536 - len(sample)
                            sample.extend(chunk[:room])
                            if len(chunk) > room:
                                error_capture(response.status_code, bytes(sample), truncated=True)
                                break
                        else:
                            observer.response_received = True
                            observer.mark("RESPONSE_BODY_RECEIVED")
                            error_capture(response.status_code, bytes(sample), truncated=False)
                    # Do not log response bodies, credentials or query strings.
                    raise HTTPRequestError(f"HTTP {response.status_code} from {response.url.host}", status_code=response.status_code)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if progress is not None:
                        progress.received(len(body))
                        refresh()
                    if len(body) > 8 * 1024 * 1024:
                        raise HTTPRequestError("HTTP response exceeds 8 MiB")
                if observed and response_capture is not None:
                    observer.response_received = True
                    observer.mark("RESPONSE_BODY_RECEIVED")
                    response_capture(response.status_code, bytes(body), truncated=False)
                # aiter_bytes() already decoded Content-Encoding. Preserve only headers
                # that still describe these bytes, preventing a second gzip decode.
                headers = {k: v for k, v in response.headers.items() if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}}
                return httpx.Response(response.status_code, headers=headers, content=bytes(body))

    async def bounded():
        try:
            async with asyncio.timeout(timeout_seconds):
                progress = inactivity.get()
                if progress is None:
                    return await send()
                progress.start_attempt()
                try:
                    async with asyncio.timeout(None) as watchdog:
                        loop = asyncio.get_running_loop()

                        def refresh():
                            if not watchdog.expired():
                                watchdog.reschedule(loop.time() + max(0, progress.remaining(active=True)))

                        refresh()
                        return await send(progress, refresh)
                except asyncio.TimeoutError as exc:
                    raise HTTPInactivityError("HTTP request made no transport progress") from exc
        except HTTPInactivityError:
            raise
        except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
            raise TimeoutError("HTTP total request deadline exceeded") from exc
        except httpx.RequestError as exc:
            raise HTTPRequestError(f"HTTP transport failed: {type(exc).__name__}") from exc

    return asyncio.run(bounded())
