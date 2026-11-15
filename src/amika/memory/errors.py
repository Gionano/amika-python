"""Bounded memory errors; never expose dialogue, selected paths or providers."""

import re


class MemoryError(RuntimeError):
    def __init__(self, code='MEMORY_STORAGE', status=503, *, retained_owners=()):
        self.code = code if type(code) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}', code) else 'MEMORY_STORAGE'
        self.status = status if type(status) is int and 100 <= status <= 599 else 503
        self.retained_owners = tuple(retained_owners)
        super().__init__('Memory operation failed: ' + self.code)
