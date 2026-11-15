"""Dispose confirmed native diagnostic roots on their owning Qt GUI thread."""

from PySide6.QtCore import QEvent, QObject, QThread
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid


_retained_roots = {}


def retained_probe_roots():
    """Keep unconfirmed diagnostic roots reachable for an explicit cleanup retry."""
    return tuple(_retained_roots.values())


def dispose_probe_roots(roots, *, cleanup_confirmed, application=None):
    """Call only after worker/provider/device proof and all native metrics are read.

    The caller must not use a disposed root's native methods after this returns.
    Python wrapper cycles may subsequently be collected by another thread; their
    native objects have already been destroyed on the GUI thread.
    """
    owned = []
    for root in roots:
        if not isinstance(root, QObject):
            raise TypeError('Native probe cleanup requires owned QObject roots.')
        if all(root is not previous for previous in owned):
            owned.append(root)
            if isValid(root):
                _retained_roots[id(root)] = root
    if cleanup_confirmed is not True:
        return False
    app = application or QApplication.instance()
    if app is None or QThread.currentThread() != app.thread():
        raise RuntimeError('Native probe cleanup must run on the GUI thread.')
    if any(isValid(root) and root.thread() != app.thread() for root in owned):
        return False
    for root in owned:
        if isValid(root):
            root.deleteLater()
    # processEvents alone does not guarantee DeferredDelete delivery without a
    # running outer GUI event loop, as in synchronous native diagnostics/tests.
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    for root in owned:
        if not isValid(root):
            _retained_roots.pop(id(root), None)
    return all(not isValid(root) for root in owned)
