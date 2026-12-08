"""Bounded plain reply text for the native avatar caption command."""


CAPTION_CHARS = 384
CAPTION_TIMEOUT_MS = 6500


def _controls(text):
    return any(char < ' ' or '\x7f' <= char <= '\x9f' for char in text)


def caption_text(value):
    """Keep the visible tail of a stream while coalescing whitespace."""
    if type(value) is not str:
        return ''
    trimmed = len(value) > CAPTION_CHARS * 4
    tail = value[-CAPTION_CHARS * 4:]
    tail = ''.join(' ' if char < ' ' or '\x7f' <= char <= '\x9f' else char for char in tail)
    tail = ' '.join(tail.split())
    if not tail:
        return ''
    if trimmed or len(tail) > CAPTION_CHARS:
        tail = '…' + tail[-(CAPTION_CHARS - 1):].lstrip()
    return tail


def admit_caption(value):
    if type(value) is not str or len(value) > CAPTION_CHARS or _controls(value):
        raise ValueError('Invalid avatar caption.')
    value.encode('utf-8')  # Reject surrogate code points before crossing IPC.
    return value
