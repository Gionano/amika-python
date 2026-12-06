"""GUI-owned visual snapshots; their original expiry never slides forward."""

from dataclasses import dataclass, field
import math
import time


@dataclass(frozen=True)
class ContextLease:
    context: object = field(repr=False)
    session: object = field(repr=False)
    versions: tuple = field(repr=False)
    deadline: float


def capture_context(session):
    if session is None or session.closed or session.halted or not session.continuous_vision:
        return None
    context = session.visual_snapshot()
    if not context or not context['sources']:
        return None
    now = session.clock()
    if type(now) not in (int, float) or not math.isfinite(now):
        return None
    versions, remaining = [], []
    for item in context['sources']:
        state = session.sources[item['source']]
        candidates = [entry for entry in (state.accepted, state.recent) if entry is not None
                      and 0 <= now - entry.captured_at_ms <= state.freshness_ms]
        observation = (state.accepted if item['status'] == 'current' else
                       max(candidates, key=lambda entry: entry.generated_at_ms) if candidates else None)
        if observation is None:
            return None
        versions.append((item['source'], item['selection_id'], state.session_id,
                         state.generation, item['status'], observation.generated_at_ms))
        remaining.append(state.freshness_ms - (now - item['captured_at_ms']))
    lifetime = min(remaining)
    if not math.isfinite(lifetime) or lifetime <= 0:
        return None
    return ContextLease(context, session, tuple(versions), time.monotonic() + lifetime / 1000)


def context_current(lease):
    if lease is None:
        return True
    if time.monotonic() >= lease.deadline:
        return False
    current = capture_context(lease.session)
    return current is not None and current.versions == lease.versions
