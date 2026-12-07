"""A coalescing Windows event shared by a renderer and its Qt consumer."""

from multiprocessing import context, util
import sys

if sys.platform == "win32":
    import _overlapped
    import _winapi


class FrameReadyEvent:
    """Each process owns a handle, retained for the lifetime of its frame buffer."""

    def __init__(self):
        handle = 0
        if sys.platform == "win32":
            handle = _overlapped.CreateEvent(None, False, False, None)
        self._adopt(handle)

    def _adopt(self, handle):
        self.handle = handle
        if handle:
            util.Finalize(self, _winapi.CloseHandle, (handle,), exitpriority=0)

    def __getstate__(self):
        if not self.handle:
            return 0
        context.assert_spawning(self)
        # Put the duplicate directly in the new child. Windows also reclaims it
        # if the child exits before it can unpickle this object.
        return context.get_spawning_popen().duplicate_for_child(self.handle)

    def __setstate__(self, handle):
        self._adopt(handle)

    def notify(self):
        if self.handle:
            _overlapped.SetEvent(self.handle)
