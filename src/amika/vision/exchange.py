"""One bounded worker-to-GUI inspection request; no native ownership or Qt."""

import asyncio
from dataclasses import dataclass, field
from threading import Lock
from uuid import uuid4

from amika.conversation.reply_parser import utf16_length
from amika.providers import ProviderError
from .contracts import finite, valid_counter, valid_identity


MAX_INSPECTION_SECONDS = 45.0
_TARGET_SOURCES = {'screen': ('screen',), 'webcam': ('webcam',),
                   'both': ('screen', 'webcam')}
_CANCELLED = object()


def _identity(value):
    if not valid_identity(value):
        return False
    try:
        value.encode('utf-8')
    except UnicodeError:
        return False
    return True


def _question(value):
    if type(value) is not str or len(value) > 600:
        return False
    try:
        value.encode('utf-8')
        return utf16_length(value) <= 600 and not any(
            ord(char) < 32 or ord(char) == 127 for char in value)
    except UnicodeError:
        return False


@dataclass(frozen=True)
class InspectionRequest:
    request_id: str
    turn_id: str
    generation: int
    sources: tuple[str, ...]
    question: str = field(repr=False)

    def __post_init__(self):
        if (not _identity(self.request_id) or not _identity(self.turn_id)
                or not valid_counter(self.generation, minimum=1)
                or type(self.sources) is not tuple or self.sources not in _TARGET_SOURCES.values()
                or not _question(self.question)):
            raise ValueError('A bounded turn-bound inspection request is required.')


def _is_cancelled(cancel_event):
    if cancel_event is None:
        return False
    try:
        value = cancel_event.is_set()
    except Exception:
        raise ProviderError('BAD_REQUEST') from None
    if type(value) is not bool:
        raise ProviderError('BAD_REQUEST')
    return value


class VisionExchange:
    """A turn may publish one request and accept only its exact delivered object.

    Settled means this Python exchange has no waiter. The GUI must separately
    retain its actual capture/provider owners until their cleanup is confirmed.
    Neither cancelling a future nor completing this exchange releases them.
    """

    def __init__(self, turn_id, generation):
        if not _identity(turn_id) or not valid_counter(generation, minimum=1):
            raise ValueError('A bounded native turn identity is required.')
        self.turn_id, self.generation = turn_id, generation
        self._lock = Lock()
        self._loop = None
        self._request = self._waiter = self._response = None
        self._cancelled = self._used = self._active = self._delivered = False

    def bind(self):
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._loop is not None and self._loop is not loop:
                raise RuntimeError('Bind the vision exchange on its owning worker loop.')
            self._loop = loop

    @property
    def pending(self):
        with self._lock:
            return self._active and self._response is None and not self._cancelled

    @property
    def settled(self):
        with self._lock:
            return not self._active

    def take_request(self):
        with self._lock:
            if (not self._active or self._cancelled or self._delivered
                    or self._response is not None):
                return None
            self._delivered = True
            return self._request

    def _post(self, callback, *args):
        loop = self._loop
        if loop is None or loop.is_closed():
            return False
        try:
            loop.call_soon_threadsafe(callback, *args)
        except RuntimeError:
            return False
        return True

    def _deliver(self, request):
        # asyncio future methods run exclusively on the bound worker loop.
        with self._lock:
            if (self._active and not self._cancelled and request is self._request
                    and self._response is not None and not self._waiter.done()):
                self._waiter.set_result(self._response)

    def complete(self, request, context):
        with self._lock:
            if (not self._active or self._cancelled or not self._delivered
                    or request is not self._request or self._response is not None):
                return False
        try:
            from .visual_context import normalize_visual_context
            admitted = normalize_visual_context(context)
            if admitted['requested'] is not True or tuple(
                    value['source'] for value in admitted['sources']) != request.sources:
                return False
        except Exception:
            return False
        with self._lock:
            if (not self._active or self._cancelled or not self._delivered
                    or request is not self._request or self._response is not None):
                return False
            self._response = admitted
        if self._post(self._deliver, request):
            return True
        with self._lock:
            if request is self._request and self._response is admitted:
                self._response = None
        return False

    def _wake_cancel(self):
        with self._lock:
            if self._active and self._waiter is not None and not self._waiter.done():
                self._waiter.set_result(_CANCELLED)

    def cancel(self):
        with self._lock:
            changed = not self._cancelled
            self._cancelled = True
            self._response = None
        self._post(self._wake_cancel)
        return changed

    async def inspect(self, decision, *, cancel_event=None, timeout=MAX_INSPECTION_SECONDS):
        self.bind()
        target = getattr(decision, 'target', None)
        sources, question = getattr(decision, 'sources', None), getattr(decision, 'question', None)
        if (type(target) is not str or target not in _TARGET_SOURCES
                or type(sources) is not tuple or sources != _TARGET_SOURCES[target]
                or not _question(question) or not finite(timeout) or timeout <= 0):
            raise ProviderError('BAD_REQUEST')
        timeout = min(float(timeout), MAX_INSPECTION_SECONDS)
        loop = asyncio.get_running_loop()
        waiter = loop.create_future()
        request = InspectionRequest(uuid4().hex, self.turn_id, self.generation, sources, question)
        initially_cancelled = _is_cancelled(cancel_event)
        with self._lock:
            if self._cancelled or initially_cancelled:
                raise ProviderError('ABORTED')
            if self._used:
                raise ProviderError('BAD_REQUEST')
            self._used = self._active = True
            self._delivered = False
            self._request, self._waiter, self._response = request, waiter, None
        deadline = loop.time() + timeout
        try:
            while True:
                with self._lock:
                    cancelled = self._cancelled
                if cancelled or _is_cancelled(cancel_event):
                    raise ProviderError('ABORTED')
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise ProviderError('TIMEOUT')
                done, _ = await asyncio.wait((waiter,), timeout=min(.01, remaining))
                if waiter in done:
                    with self._lock:
                        cancelled = self._cancelled
                    if cancelled or _is_cancelled(cancel_event) or waiter.result() is _CANCELLED:
                        raise ProviderError('ABORTED')
                    if loop.time() >= deadline:
                        raise ProviderError('TIMEOUT')
                    return waiter.result()
        finally:
            with self._lock:
                if request is self._request:
                    self._request = self._waiter = self._response = None
                    self._active = self._delivered = False
            if not waiter.done():
                waiter.cancel()
