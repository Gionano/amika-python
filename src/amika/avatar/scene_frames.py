"""Two shared RGBA slots for a single renderer and its native scene consumer."""

from dataclasses import dataclass, field

from .frame_ready import FrameReadyEvent


DEFAULT_SCENE_WIDTH = 690
DEFAULT_SCENE_HEIGHT = 1024
MAX_SCENE_WIDTH = 1536
MAX_SCENE_HEIGHT = 2048
SCENE_FRAME_INTERVAL_NS = 1_000_000_000 // 60
_SLOT_BYTES = MAX_SCENE_WIDTH * MAX_SCENE_HEIGHT * 4
_MAX_SEQUENCE = (1 << 53) - 1


def next_scene_frame_ns(deadline_ns, now_ns):
    """Advance from the scheduled start, skipping slots missed by a slow frame."""
    slots = (now_ns - deadline_ns) // SCENE_FRAME_INTERVAL_NS + 1
    return deadline_ns + slots * SCENE_FRAME_INTERVAL_NS


def scene_tick_delay_ms(deadline_ns, now_ns):
    """Let Qt process events between samples and keep polling controls while paused."""
    if deadline_ns is None:
        return 20
    return max(1, (deadline_ns - now_ns + 999_999) // 1_000_000)


@dataclass(frozen=True, slots=True)
class SceneFrame:
    model_session: int
    sequence: int
    width: int
    height: int
    rgba: bytes = field(repr=False)


class SceneFrameBuffer:
    """The renderer writes the spare slot, then publishes its one-byte index.

    Locks protect the dimensions, sequence and pixels of each slot together.
    Both processes try once and skip a busy slot. Dropping either process
    releases its mapping handles; no participant waits on an abandoned lock.
    """

    def __init__(self, context, model_session):
        if type(model_session) is not int or not 1 <= model_session <= 0x7fffffff:
            raise ValueError("Invalid scene model session.")
        self.model_session = model_session
        self._locks = tuple(context.Lock() for _ in range(2))
        self._pixels = tuple(context.RawArray("B", _SLOT_BYTES) for _ in range(2))
        self._headers = tuple(context.RawArray("Q", 4) for _ in range(2))
        self._latest = context.RawValue("B", 0)
        self._streaming = context.RawValue("B", 1)
        self._sequence = 0  # Only the renderer advances this process-local counter.
        self._frame_ready = FrameReadyEvent()

    @property
    def frame_ready_handle(self):
        """Qt may borrow this handle while retaining this frame buffer."""
        return self._frame_ready.handle

    @property
    def streaming(self):
        return bool(self._streaming.value)

    def set_streaming(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Invalid scene streaming state.")
        self._streaming.value = int(enabled)

    def publish(self, width, height, rgba):
        if (type(width) is not int or type(height) is not int
                or not 1 <= width <= MAX_SCENE_WIDTH or not 1 <= height <= MAX_SCENE_HEIGHT):
            raise ValueError("Invalid scene frame dimensions.")
        source = memoryview(rgba).cast("B")
        if source.nbytes != width * height * 4 or self._sequence >= _MAX_SEQUENCE:
            raise ValueError("Invalid scene frame.")
        slot = 1 - self._latest.value
        if not self._locks[slot].acquire(False):
            return 0
        try:
            memoryview(self._pixels[slot]).cast("B")[:source.nbytes] = source
            self._sequence += 1
            self._headers[slot][:] = self.model_session, self._sequence, width, height
            self._latest.value = slot
        finally:
            self._locks[slot].release()
        self._frame_ready.notify()
        return self._sequence

    def read(self, after=0):
        if type(after) is not int or not 0 <= after <= _MAX_SEQUENCE:
            raise ValueError("Invalid scene sequence.")
        slot = self._latest.value
        if not self._locks[slot].acquire(False):
            return None
        try:
            session, sequence, width, height = self._headers[slot]
            if (session != self.model_session or not after < sequence <= _MAX_SEQUENCE
                    or not 1 <= width <= MAX_SCENE_WIDTH or not 1 <= height <= MAX_SCENE_HEIGHT):
                return None
            rgba = bytes(memoryview(self._pixels[slot]).cast("B")[:width * height * 4])
            return SceneFrame(session, sequence, width, height, rgba)
        finally:
            self._locks[slot].release()
