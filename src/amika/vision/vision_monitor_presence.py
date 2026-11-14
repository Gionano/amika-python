"""Explicit native monitor presence; merely owning a session enables no capture."""

from .contracts import valid_identity


class VisionMonitorPresence:
    def __init__(self, on_change=None):
        if on_change is not None and not callable(on_change):
            raise ValueError('A monitor presence callback must be callable.')
        self.clients = {}
        self.active = False
        self.on_change = on_change

    def add(self, identity):
        if not valid_identity(identity) or identity in self.clients:
            return False
        self.clients[identity] = False
        return True

    def update(self, identity, active):
        if not valid_identity(identity) or identity not in self.clients or type(active) is not bool:
            return False
        self.clients[identity] = active
        self._refresh()
        return True

    def remove(self, identity):
        if not valid_identity(identity) or identity not in self.clients:
            return False
        del self.clients[identity]
        self._refresh()
        return True

    def _refresh(self):
        active = any(self.clients.values())
        if self.active == active:
            return
        self.active = active
        if self.on_change is not None:
            self.on_change(active)
