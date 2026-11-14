"""Worker-only provider discovery and private reflection command dispatch."""

import asyncio
from dataclasses import dataclass, field
from threading import Event

from amika.core.messages import freeze
from .reflection import decide


class Cancellation:
    def __init__(self):
        self.event = Event()

    def is_set(self):
        return self.event.is_set()

    def cancel(self):
        self.event.set()

    async def wait(self):
        while not self.is_set():
            await asyncio.sleep(.01)


@dataclass(frozen=True)
class ReadinessResult:
    command_id: str
    generation: int
    available: object = field(repr=False)
    state: str = 'completed'
    code: str | None = None
    retained_owners: tuple = field(default=(), repr=False)


class ReflectionService:
    """The bound worker handler owns only Python state, never a window."""

    def __init__(self, registry_factory):
        self.registry_factory = registry_factory
        self.cancellation = None
        self.retained_owners = []
        self.cleanup_failed = False

    def _record(self, result):
        if result.code == 'CLEANUP':
            self.cleanup_failed = True
            for owner in result.retained_owners:
                if not any(owner is previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)
        return result

    async def handle(self, command):
        if command.operation == 'reflection':
            return self._record(await decide(command, self.registry_factory, self.cancellation))
        registry = None
        owners = []
        available = freeze({'reflection': False, 'llm': False, 'tts': False})
        state, code = 'failed', 'INTERNAL'
        try:
            if command.operation != 'reflection_readiness' or command.payload:
                raise ValueError()
            if self.cancellation.is_set():
                state, code = 'cancelled', 'ABORTED'
            else:
                registry = self.registry_factory()
                available = freeze({slot: registry.get(slot) is not None for slot in available})
                state, code = 'completed', None
        except Exception:
            pass
        finally:
            if registry is not None:
                try:
                    await registry.aclose()
                except (Exception, asyncio.CancelledError):
                    owners.append(registry)
                    state, code = 'failed', 'CLEANUP'
        return self._record(ReadinessResult(command.command_id, command.generation, available, state, code, tuple(owners)))
