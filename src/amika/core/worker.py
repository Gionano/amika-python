"""A bounded application-owned asyncio thread for native GUI commands."""

import asyncio
from concurrent.futures import Future, TimeoutError as FutureTimeout
import threading


class WorkerBusy(RuntimeError):
    def __init__(self):
        super().__init__("The command queue is full. Wait and retry.")


class AsyncWorker:
    def __init__(self, handler, *, capacity=32):
        if not isinstance(capacity, int) or capacity < 1:
            raise ValueError("Command capacity must be positive.")
        self._handler = handler
        self._capacity = capacity
        self._loop = None
        self._thread = None
        self._ready = threading.Event()
        self._lock = threading.RLock()
        self._pending: set[Future] = set()
        self._drained_future = None
        self._closing = False
        self._stop_requested = False

    def start(self):
        with self._lock:
            if self._thread is not None:
                raise RuntimeError("The worker has already started.")
            self._thread = threading.Thread(target=self._run, name="AmikaAsync", daemon=True)
            self._thread.start()
        if not self._ready.wait(5):
            raise RuntimeError("The background worker did not start.")
        return self

    def _run(self):
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready.set()
        try:
            loop.run_forever()
            loop.run_until_complete(loop.shutdown_asyncgens())
        finally:
            loop.close()

    def submit(self, command):
        with self._lock:
            if self._loop is None or self._closing:
                raise RuntimeError("The background worker is unavailable.")
            if len(self._pending) >= self._capacity:
                raise WorkerBusy()

            async def execute():
                return await self._handler(command)

            future = asyncio.run_coroutine_threadsafe(execute(), self._loop)
            self._pending.add(future)

            def finished(item):
                with self._lock:
                    self._pending.discard(item)

            future.add_done_callback(finished)
            return future

    def close(self, *, timeout=5):
        """Cancel and drain owned work; report failure rather than force stopping it."""
        with self._lock:
            if self._loop is None or self._thread is not None and not self._thread.is_alive():
                return True
            if threading.current_thread() is self._thread:
                raise RuntimeError("Close the worker from its owning GUI thread.")
            self._closing = True
            for future in tuple(self._pending):
                future.cancel()

        async def drain():
            tasks = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
            for task in tasks:
                if not task.cancelling():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            # Cancelling an asyncio wrapper does not stop its thread-pool I/O.
            await self._loop.shutdown_default_executor()

        if self._drained_future is None:
            self._drained_future = asyncio.run_coroutine_threadsafe(drain(), self._loop)
        try:
            self._drained_future.result(timeout=timeout)
        except FutureTimeout:
            return False
        if not self._stop_requested:
            self._stop_requested = True
            try:
                self._loop.call_soon_threadsafe(self._loop.stop)
            except RuntimeError:
                if not self._loop.is_closed():
                    raise
        self._thread.join(timeout)
        return not self._thread.is_alive()
