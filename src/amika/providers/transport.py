"""Shared no-redirect transport, byte-clock deadlines, retry and SSE parsing."""

import asyncio
import codecs
import json
import math
import random
import re
import time

import httpx

from amika.settings.schema import SettingsError, endpoint
from .errors import ProviderCleanupError, ProviderError, http_error


def checked_url(base: str, request: str | None = None, *, websocket=False) -> str:
    try:
        origin = endpoint(base, websocket=websocket)
        candidate = request or base
        if not isinstance(candidate, str) or re.search(r"[\s\\#]", candidate):
            raise ValueError()
        if endpoint(candidate.split("?", 1)[0], websocket=websocket) != origin:
            raise ValueError()
        return candidate
    except (SettingsError, ValueError):
        raise ProviderError("BAD_REQUEST") from None


def checked_headers(headers) -> dict[str, str]:
    try:
        values = dict(headers or {})
        for name, value in values.items():
            if not isinstance(name, str) or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9a-zA-Z-]+", name) or name.lower() in ("host", ":authority"):
                raise ValueError()
            if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f]", value):
                raise ValueError()
        return values
    except (TypeError, ValueError):
        raise ProviderError("BAD_REQUEST") from None


def timeout_limits(values=None):
    limits = {"firstByteMs": 120000, "idleMs": 120000, "totalMs": 120000}
    for key, value in (values or {}).items():
        if key not in limits or type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ProviderError("BAD_REQUEST")
        limits[key] = value
    return limits


class ByteClock:
    def __init__(self, limits, total_deadline):
        self.limits = limits
        self.total_deadline = total_deadline
        self.started = self.last_byte = time.perf_counter()
        self.received = False
        self.changed = asyncio.Event()

    def touch(self):
        # Buffered bytes observed after a stall must not revive an expired
        # first-byte or idle deadline before the waiting task can check it.
        if self.remaining() == 0:
            raise ProviderError("TIMEOUT")
        self.received = True
        self.last_byte = time.perf_counter()
        self.changed.set()

    def remaining(self):
        deadlines = [self.total_deadline] if self.total_deadline else []
        value = self.limits["idleMs" if self.received else "firstByteMs"]
        if value:
            deadlines.append((self.last_byte if self.received else self.started) + value / 1000.0)
        return max(0.0, min(deadlines) - time.perf_counter()) if deadlines else None


def _observe(task):
    if not task.cancelled():
        task.exception()


async def bounded_wait(awaitable, clock, cancel_event=None, *, abandoned_iterator=None, strict_cleanup=False):
    task = asyncio.ensure_future(awaitable)
    cancelled = asyncio.create_task(cancel_event.wait()) if cancel_event is not None else None
    changed = None
    try:
        while True:
            clock.changed.clear()
            if cancel_event is not None and cancel_event.is_set():
                raise ProviderError("ABORTED")
            if clock.remaining() == 0:
                raise ProviderError("TIMEOUT")
            changed = asyncio.create_task(clock.changed.wait())
            done, _ = await asyncio.wait([task, changed, *([cancelled] if cancelled else [])],
                                         timeout=clock.remaining(), return_when=asyncio.FIRST_COMPLETED)
            if cancel_event is not None and cancel_event.is_set():
                raise ProviderError("ABORTED")
            # Completion and timer wakeups can become ready together, or the
            # parser can finish during an event-loop stall. Expiry still wins.
            if clock.remaining() == 0:
                raise ProviderError("TIMEOUT")
            if task in done:
                return await task
            changed.cancel()
            if changed not in done:
                # CPython 3.11 on Windows uses a coarse loop clock. Its timer
                # may wake before the high-resolution deadline actually passed.
                if clock.remaining() == 0:
                    raise ProviderError("TIMEOUT")
    finally:
        if cancelled:
            cancelled.cancel()
        if changed:
            changed.cancel()
        if task.done():
            # Expiry/cancellation may win over a completed failed pull. Retrieve
            # its exception without forwarding vendor data or logging it.
            _observe(task)
        else:
            # Do not await a transport that ignores cancellation. Its result is
            # observed but cannot escape back into the completed caller.
            task.add_done_callback(_observe)
            if abandoned_iterator is not None:
                def close_late(_):
                    # A transport can swallow cancellation and produce a late
                    # response. Once its pending pull settles, close its owning
                    # generator so the response/socket cannot remain open.
                    cleanup = asyncio.create_task(abandoned_iterator.aclose())
                    cleanup.add_done_callback(_observe)
                task.add_done_callback(close_late)
            task.cancel()
            if strict_cleanup:
                settled, _ = await asyncio.wait([task], timeout=1.0)
                if not settled:
                    raise ProviderCleanupError(abandoned_iterator or task)
        if strict_cleanup and task.done() and not task.cancelled():
            error = task.exception()
            if isinstance(error, ProviderCleanupError):
                raise error


async def resilient_stream(factory, *, timeouts=None, cancel_event=None,
                           max_retries=2, base_delay=0.25, strict_cleanup=False):
    limits = timeout_limits(timeouts)
    total_deadline = time.perf_counter() + limits["totalMs"] / 1000.0 if limits["totalMs"] else None
    emitted = False
    for attempt in range(min(2, max(0, max_retries)) + 1):
        iterator = None
        clock = ByteClock(limits, total_deadline)
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise ProviderError("ABORTED")
            iterator = factory(clock).__aiter__()
            while True:
                try:
                    event = await bounded_wait(anext(iterator), clock, cancel_event,
                        abandoned_iterator=iterator, strict_cleanup=strict_cleanup)
                except StopAsyncIteration:
                    return
                emitted = True
                yield event
        except asyncio.CancelledError:
            raise
        except ProviderCleanupError:
            raise
        except Exception as error:
            normalized = error if isinstance(error, ProviderError) else ProviderError(
                "TIMEOUT" if isinstance(error, (TimeoutError, httpx.TimeoutException)) else
                "NETWORK" if isinstance(error, (httpx.TransportError, OSError)) else "BAD_RESPONSE")
            if emitted or attempt >= min(2, max(0, max_retries)) or normalized.code not in ("RATE_LIMIT", "SERVER", "NETWORK"):
                raise normalized from None
            wait = max(normalized.retry_after, base_delay * 2**attempt * (1 + random.random() * 0.25))
            # Retry delays obey the same whole-operation deadline.
            wait_clock = ByteClock({"firstByteMs": 0, "idleMs": 0}, total_deadline)
            await bounded_wait(asyncio.sleep(wait), wait_clock, cancel_event)
        finally:
            if iterator:
                try:
                    await iterator.aclose()
                except ProviderCleanupError:
                    raise
                except (RuntimeError, GeneratorExit):
                    if strict_cleanup:
                        raise ProviderCleanupError(iterator) from None
                    # A cancelled injected transport may still be unwinding.
                    pass


async def close_response(response, *, strict_cleanup=False):
    try:
        await response.aclose()
    except (Exception, asyncio.CancelledError):
        if strict_cleanup:
            raise ProviderCleanupError(response) from None
        raise


async def response_bytes(response, clock, *, maximum=8 * 1024 * 1024, strict_cleanup=False):
    declared = response.headers.get("content-length")
    if declared and declared.isdecimal() and int(declared) > maximum:
        raise ProviderError("BAD_RESPONSE")
    size = 0
    try:
        async for chunk in response.aiter_bytes():
            if not isinstance(chunk, bytes):
                raise ProviderError("BAD_RESPONSE")
            if chunk:
                clock.touch()
                size += len(chunk)
                if size > maximum:
                    raise ProviderError("BAD_RESPONSE")
                yield chunk
    except (Exception, asyncio.CancelledError) as error:
        if strict_cleanup and response.is_closed and not isinstance(error, ProviderError):
            raise ProviderCleanupError(response) from None
        raise


async def bounded_json(response, clock, maximum=2 * 1024 * 1024, *, strict_cleanup=False):
    chunks = [part async for part in response_bytes(response, clock, maximum=maximum,
                                                  strict_cleanup=strict_cleanup)]
    try:
        return json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeError):
        raise ProviderError("BAD_RESPONSE") from None


async def sse(response, clock, *, strict_cleanup=False):
    if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "text/event-stream":
        raise ProviderError("BAD_RESPONSE")
    decoder = codecs.getincrementaldecoder("utf-8")("strict")
    buffer, fields, field_size = "", [], 0
    try:
        async for chunk in response_bytes(response, clock, strict_cleanup=strict_cleanup):
            buffer += decoder.decode(chunk)
            if len(buffer) > 1024 * 1024:
                raise ProviderError("BAD_RESPONSE")
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                line = line.rstrip("\r")
                if not line:
                    if fields:
                        yield "\n".join(fields)
                        fields.clear()
                        field_size = 0
                elif line.startswith("data:"):
                    fields.append(line[5:].lstrip(" "))
                    field_size += len(fields[-1])
                    if field_size > 1024 * 1024:
                        raise ProviderError("BAD_RESPONSE")
        buffer += decoder.decode(b"", final=True)
        if buffer.startswith("data:"):
            fields.append(buffer[5:].lstrip(" ").rstrip("\r"))
        if fields:
            yield "\n".join(fields)
    except UnicodeError:
        raise ProviderError("BAD_RESPONSE") from None


class HttpTransport:
    def __init__(self, client=None):
        self.client = client or httpx.AsyncClient(follow_redirects=False, trust_env=False, timeout=None)
        self.owned = client is None

    async def request(self, base, url, *, headers=None, **kwargs):
        target = checked_url(base, url)
        request = self.client.build_request("POST" if kwargs.get("json") is not None or kwargs.get("files") is not None else "GET",
                                           target, headers=checked_headers(headers), **kwargs)
        response = await self.client.send(request, stream=True, follow_redirects=False)
        try:
            # Fail closed even if an injected client ignores redirect refusal.
            if response.history or 300 <= response.status_code < 400 or endpoint(str(response.url).split("?", 1)[0]) != endpoint(base):
                raise ProviderError("BAD_REQUEST")
            if not 200 <= response.status_code < 300:
                raise http_error(response)
            return response
        except Exception:
            await response.aclose()
            raise

    async def close(self):
        if self.owned:
            await self.client.aclose()
