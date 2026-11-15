"""One optional, generation-fenced lookup shared by native reply stages."""

from .errors import MemoryError
from .retrieval import render_bundle


async def recall_conversation(manager, user_message, history=(), *, cancel_event=None, bundle=None):
    if cancel_event is not None and cancel_event.is_set():
        raise MemoryError('ABORTED', 499)
    try:
        result = await manager.query(user_message, history=history, cancel_event=cancel_event) if bundle is None else bundle
        if cancel_event is not None and cancel_event.is_set():
            raise MemoryError('ABORTED', 499)
        if result is not None and not manager.bundle_current(result):
            raise MemoryError('MEMORY_STALE', 409)
        return result
    except MemoryError as error:
        if error.code in ('ABORTED', 'MEMORY_STALE', 'CLEANUP'):
            raise
        return None


def render_conversation_memory(manager, bundle, role='llm'):
    if bundle is None or not manager.bundle_current(bundle):
        return ''
    try:
        return render_bundle(bundle, budget_chars=2000 if role == 'surface' else 3600)
    except (MemoryError, TypeError, ValueError, KeyError):
        return ''
