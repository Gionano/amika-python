"""Cooperative startup/readiness/retry/shutdown for application-owned services."""

import asyncio
from dataclasses import dataclass
from enum import Enum
from typing import Awaitable, Callable

from .messages import Event


class ServiceState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    READY = "ready"
    FAILED = "failed"
    STOPPING = "stopping"


@dataclass
class _Service:
    name: str
    start: Callable[[], Awaitable[None]]
    stop: Callable[[], Awaitable[None]]
    required: bool
    owned: bool
    state: ServiceState = ServiceState.STOPPED
    touched: bool = False


class StartupError(RuntimeError):
    def __init__(self, component):
        self.component = component
        super().__init__("A required service did not become ready.")


class Supervisor:
    def __init__(self, emit: Callable[[Event], None] | None = None, *, timeout=10.0):
        self._services: dict[str, _Service] = {}
        self._emit = emit or (lambda event: None)
        self._timeout = timeout
        self._lock = asyncio.Lock()
        self._generation = 0
        self._closing = False

    def register(self, name, start, stop, *, required=True, owned=True):
        if name in self._services:
            raise ValueError("Service is already registered.")
        self._services[name] = _Service(name, start, stop, required, owned)

    @property
    def states(self):
        return {name: item.state for name, item in self._services.items()}

    def _state(self, service, state, code=None):
        service.state = state
        self._emit(Event(service.name, state.value, self._generation, code))

    async def _stop(self, service):
        if not service.owned or not service.touched:
            self._state(service, ServiceState.STOPPED)
            return
        self._state(service, ServiceState.STOPPING)
        try:
            await asyncio.wait_for(service.stop(), self._timeout)
        except Exception:
            self._state(service, ServiceState.FAILED, "STOP_FAILED")
        else:
            service.touched = False
            self._state(service, ServiceState.STOPPED)

    async def start(self):
        async with self._lock:
            self._closing = False
            self._generation += 1
            try:
                for service in self._services.values():
                    if service.state is ServiceState.READY:
                        continue
                    if service.touched:
                        await self._stop(service)
                        if service.touched:
                            raise StartupError(service.name)
                    self._state(service, ServiceState.STARTING)
                    service.touched = True
                    try:
                        await asyncio.wait_for(service.start(), self._timeout)
                    except asyncio.CancelledError:
                        raise
                    except Exception:
                        self._state(service, ServiceState.FAILED, "START_FAILED")
                        await self._stop(service)
                        self._state(service, ServiceState.FAILED, "START_FAILED")
                        if service.required:
                            raise StartupError(service.name) from None
                    else:
                        self._state(service, ServiceState.READY)
            except BaseException:
                for service in reversed(list(self._services.values())):
                    await self._stop(service)
                raise

    async def shutdown(self):
        async with self._lock:
            self._closing = True
            self._generation += 1
            for service in reversed(list(self._services.values())):
                await self._stop(service)
