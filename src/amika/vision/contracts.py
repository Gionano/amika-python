"""Immutable, bounded native vision identities and frames."""

from dataclasses import dataclass, field
import math
from types import MappingProxyType


SOURCES = ('screen', 'webcam')
SIGNATURE_SIZES = MappingProxyType({'screen': (128, 72), 'webcam': (64, 48)})
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_DIMENSION = 4096
MAX_PIXELS = 4 * 1024 * 1024
MIN_JPEG_WIDTH, MAX_JPEG_WIDTH, MAX_JPEG_HEIGHT = 640, 1280, 720
MIN_JPEG_QUALITY, DEFAULT_JPEG_QUALITY, MAX_JPEG_QUALITY = 30, 80, 100
MAX_COUNTER = (1 << 53) - 1
MAX_DESCRIPTION_BYTES = 8192


def finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def valid_identity(value):
    return (type(value) is str and 0 < len(value) <= 128 and value == value.strip()
            and not any(ord(char) < 32 or ord(char) == 127 for char in value))


def valid_counter(value, *, minimum=0):
    return type(value) is int and minimum <= value <= MAX_COUNTER


@dataclass(frozen=True)
class VisionSignature:
    version: int
    width: int
    height: int
    luma: bytes = field(repr=False)

    def __post_init__(self):
        if not valid_signature(self):
            raise ValueError('A bounded source-sized vision signature is required.')


def valid_signature(value, source=None):
    return (type(value) is VisionSignature and type(value.version) is int and value.version == 1
            and type(value.width) is int and type(value.height) is int
            and (value.width, value.height) in SIGNATURE_SIZES.values()
            and (source is None or source in SOURCES and
                 (value.width, value.height) == SIGNATURE_SIZES[source])
            and type(value.luma) is bytes and len(value.luma) == value.width * value.height)


@dataclass(frozen=True)
class CaptureFrame:
    source: str
    session_id: str
    generation: int
    sequence: int
    captured_at_ms: float
    image: bytes = field(repr=False)
    signature: VisionSignature = field(repr=False)

    def __post_init__(self):
        if not valid_frame(self):
            raise ValueError('A bounded source-bound vision frame is required.')


def valid_frame(value):
    # JPEG encoding and decoded dimensions are admitted by the native backend.
    return (type(value) is CaptureFrame and value.source in SOURCES
            and valid_identity(value.session_id) and valid_counter(value.generation)
            and valid_counter(value.sequence, minimum=1)
            and finite(value.captured_at_ms) and value.captured_at_ms >= 0
            and type(value.image) is bytes and 0 < len(value.image) <= MAX_IMAGE_BYTES
            and valid_signature(value.signature, value.source))
