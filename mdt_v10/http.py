"""One HTTP request, verified TLS, no retries, bounded body and total deadline."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar

import httpx


# Opt-in caller-local instrumentation. Evidence HTTP and V10.0 use the original one-shot path.
observation = ContextVar("http_observation", default=None)


class HTTPRequestError(RuntimeError):
    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code


def request(method: str, url: str, *, timeout_seconds: float, **kwargs) -> httpx.Response:
    async def send():
        observed = observation.get()
        if observed:
            observer, error_capture, credential, response_capture = observed
            kwargs["extensions"] = {**kwargs.get("extensions", {}), "trace": observer.trace}
        transport = httpx.AsyncHTTPTransport(retries=0)
        async with httpx.AsyncClient(
            transport=transport, timeout=timeout_seconds, follow_redirects=False,
        ) as client:
            async with client.stream(method, url, **kwargs) as response:
                if observed:
                    observer.headers(response, credential)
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
            return await asyncio.wait_for(send(), timeout=timeout_seconds)
        except (asyncio.TimeoutError, httpx.TimeoutException) as exc:
            raise TimeoutError("HTTP total request deadline exceeded") from exc
        except httpx.RequestError as exc:
            raise HTTPRequestError(f"HTTP transport failed: {type(exc).__name__}") from exc

    return asyncio.run(bounded())
