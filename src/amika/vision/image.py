"""Bounded native visual image admission, signatures and in-memory JPEGs."""

from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage

from amika.desktop.capture import DesktopCrop
from .contracts import (DEFAULT_JPEG_QUALITY, MAX_DIMENSION, MAX_IMAGE_BYTES, MAX_JPEG_HEIGHT,
                        MAX_JPEG_QUALITY, MAX_JPEG_WIDTH, MAX_PIXELS, MIN_JPEG_QUALITY,
                        MIN_JPEG_WIDTH, SIGNATURE_SIZES, VisionSignature)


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


def camera_image(frame):
    """Convert a bounded native frame without Qt's NV12 conversion pool."""
    from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat

    width, height = image_dimensions(frame.width(), frame.height())
    surface = frame.surfaceFormat()
    space = QVideoFrameFormat.ColorSpace
    colorspaces = {space.ColorSpace_Undefined: None,
                   space.ColorSpace_BT601: 'ITU601', space.ColorSpace_BT709: 'ITU709'}
    if (frame.pixelFormat() != QVideoFrameFormat.PixelFormat.Format_NV12
            or frame.handleType() != QVideoFrame.HandleType.NoHandle
            or surface.colorSpace() not in colorspaces):
        return frame.toImage()

    # Qt's NV12 toImage() starts a private GUI thread pool on Windows. On
    # affected systems the pool can hang in Qt teardown after capture stops.
    from av import VideoFrame
    from av.video.reformatter import VideoReformatter

    nv12 = VideoFrame(width, height, 'nv12')
    if not frame.map(QVideoFrame.MapMode.ReadOnly):
        raise ValueError('Camera pixels could not be mapped')
    try:
        if frame.planeCount() != 2:
            raise ValueError('NV12 camera frames require two planes')
        for index, plane in enumerate(nv12.planes):
            row_bytes = plane.width * (2 if index else 1)
            stride = frame.bytesPerLine(index)
            source = memoryview(frame.bits(index))
            if stride < row_bytes or source.nbytes < (plane.height - 1) * stride + row_bytes:
                raise ValueError('Invalid NV12 camera plane')
            target = memoryview(plane)
            for row in range(plane.height):
                start = row * plane.line_size
                target[start:start + row_bytes] = source[row * stride:row * stride + row_bytes]
    finally:
        frame.unmap()
    color_range = QVideoFrameFormat.ColorRange
    ranges = {color_range.ColorRange_Video: 'MPEG', color_range.ColorRange_Full: 'JPEG'}
    rgb = VideoReformatter().reformat(nv12, format='rgb24',
        src_colorspace=colorspaces[surface.colorSpace()],
        src_color_range=ranges.get(surface.colorRange()), dst_color_range='JPEG')
    plane = rgb.planes[0]
    return QImage(bytes(plane), width, height, plane.line_size, QImage.Format.Format_RGB888).copy()


def validate_jpeg_options(max_width, quality):
    if (type(max_width) is not int or not MIN_JPEG_WIDTH <= max_width <= MAX_JPEG_WIDTH
            or type(quality) is not int or not MIN_JPEG_QUALITY <= quality <= MAX_JPEG_QUALITY):
        raise ValueError('JPEG width or quality exceeds the supported range')


def encode_image(raw, source, *, max_width=MAX_JPEG_WIDTH, quality=DEFAULT_JPEG_QUALITY):
    """Encode one bounded capture on its native owner thread; create no files."""
    if type(source) is not str or source not in SIGNATURE_SIZES:
        raise ValueError('Choose the screen or webcam source')
    validate_jpeg_options(max_width, quality)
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
    if image.width() > max_width or image.height() > MAX_JPEG_HEIGHT:
        image = image.scaled(max_width, MAX_JPEG_HEIGHT, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
    data = QByteArray()
    buffer = QBuffer(data)
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise ValueError('JPEG buffer is unavailable')
    try:
        if not image.save(buffer, 'JPEG', quality):
            raise ValueError('Capture cannot be encoded as JPEG')
    finally:
        buffer.close()
    encoded = bytes(data)
    validate_jpeg(encoded)
    return encoded, signature
