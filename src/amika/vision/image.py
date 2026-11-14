"""Bounded native visual image admission, signatures and in-memory JPEGs."""

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage

from amika.desktop.capture import DesktopCrop
from .contracts import VisionSignature


MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_DIMENSION = 4096
MAX_PIXELS = 4 * 1024 * 1024
SIGNATURE_SIZES = {'screen': (128, 72), 'webcam': (64, 48)}


def image_dimensions(width, height):
    if (type(width) is not int or type(height) is not int
            or not 1 <= width <= MAX_DIMENSION or not 1 <= height <= MAX_DIMENSION
            or width * height > MAX_PIXELS):
        raise ValueError('Visual image dimensions exceed the capture budget')
    return width, height


def jpeg_dimensions(data):
    """Validate bounded JPEG headers without decoding or allocating image pixels."""
    if (type(data) is not bytes or not 4 <= len(data) <= MAX_IMAGE_BYTES
            or data[:2] != b'\xff\xd8' or data[-2:] != b'\xff\xd9'):
        raise ValueError('A bounded complete JPEG is required')
    offset, dimensions = 2, None
    while offset < len(data) - 2:
        if data[offset] != 0xff:
            raise ValueError('Malformed JPEG marker')
        while offset < len(data) and data[offset] == 0xff:
            offset += 1
        if offset >= len(data):
            raise ValueError('Truncated JPEG marker')
        marker = data[offset]
        offset += 1
        if marker in (0, 0xd8, 0xd9) or 0xd0 <= marker <= 0xd7:
            raise ValueError('Unexpected JPEG marker')
        if offset + 2 > len(data):
            raise ValueError('Truncated JPEG segment')
        length = int.from_bytes(data[offset:offset + 2], 'big')
        if length < 2 or offset + length > len(data) - 2:
            raise ValueError('Malformed JPEG segment length')
        if 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
            if marker not in (0xc0, 0xc1, 0xc2) or dimensions is not None or length < 8:
                raise ValueError('Unsupported JPEG frame header')
            precision = data[offset + 2]
            height = int.from_bytes(data[offset + 3:offset + 5], 'big')
            width = int.from_bytes(data[offset + 5:offset + 7], 'big')
            components = data[offset + 7]
            if precision != 8 or components not in (1, 3) or length != 8 + 3 * components:
                raise ValueError('Unsupported JPEG component layout')
            dimensions = image_dimensions(width, height)
        if marker == 0xda:
            if dimensions is None or length < 6:
                raise ValueError('JPEG scan precedes its frame header')
            return dimensions
        offset += length
    raise ValueError('JPEG has no complete scan header')


def validate_jpeg(data):
    jpeg_dimensions(data)
    return data


def _qimage(raw):
    if type(raw) is DesktopCrop:
        width, height = image_dimensions(raw.width, raw.height)
        if (type(raw.bgra) is not bytes or len(raw.bgra) != width * height * 4
                or type(raw.bounds) is not tuple or len(raw.bounds) != 4
                or raw.bounds[2:] != (width, height)):
            raise ValueError('Desktop pixels do not match their bounded dimensions')
        # GDI's reserved alpha byte may be zero. RGB32 treats captured RGB as
        # opaque, avoiding transparent interpolation that destroys the colors.
        image = QImage(raw.bgra, width, height, width * 4, QImage.Format.Format_RGB32).copy()
    elif isinstance(raw, QImage):
        if raw.isNull():
            raise ValueError('Empty capture image')
        image_dimensions(raw.width(), raw.height())
        image = raw
    else:
        raise ValueError('Capture requires native pixels, not an encoded image')
    return image.convertToFormat(QImage.Format.Format_RGB888)


def encode_image(raw, source):
    """Encode one bounded capture on its native owner thread; create no files."""
    if type(source) is not str or source not in SIGNATURE_SIZES:
        raise ValueError('Choose the screen or webcam source')
    image = _qimage(raw)
    width, height = SIGNATURE_SIZES[source]
    scaled = image.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
    pixels = scaled.constBits()
    stride = scaled.bytesPerLine()
    luma = bytearray(width * height)
    for y in range(height):
        for x in range(width):
            offset = y * stride + x * 3
            luma[y * width + x] = (pixels[offset] * 77 + pixels[offset + 1] * 150
                                   + pixels[offset + 2] * 29 + 128) // 256
    signature = VisionSignature(1, width, height, bytes(luma))
    preview = image.scaled(1280, 720, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation)
    # Avoid scaling small images up just to encode a larger duplicate.
    if image.width() <= 1280 and image.height() <= 720:
        preview = image
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError('JPEG buffer is unavailable')
    try:
        if not preview.save(buffer, 'JPEG', 80):
            raise ValueError('Capture cannot be encoded as JPEG')
    finally:
        buffer.close()
    encoded = bytes(data)
    validate_jpeg(encoded)
    return encoded, signature
