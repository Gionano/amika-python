"""Synthetic native pixels and malformed JPEG admission; no screen/camera I/O."""

from dataclasses import FrozenInstanceError
from random import Random

from PySide6.QtGui import QColor, QImage
import pytest

from amika.desktop.capture import DesktopCrop
from amika.vision.image import encode_image, image_dimensions, jpeg_dimensions, validate_jpeg


def solid(width=4, height=3, color=(60, 100, 180)):
    value = QImage(width, height, QImage.Format.Format_RGB888)
    value.fill(QColor(*color))
    return value


@pytest.mark.parametrize('source,size', [('screen', (128, 72)), ('webcam', (64, 48))])
@pytest.mark.parametrize('color,luma', [((255, 0, 0), 77), ((0, 255, 0), 149),
                                      ((0, 0, 255), 29), ((100, 100, 100), 100)])
def test_native_luma_matches_browser_integer_rounding_and_source_sizes(source, size, color, luma):
    jpeg, signature = encode_image(solid(color=color), source)
    assert jpeg_dimensions(jpeg) == (4, 3)
    assert signature.version == 1 and (signature.width, signature.height) == size
    assert signature.luma == bytes([luma]) * (size[0] * size[1])
    assert type(jpeg) is bytes and type(signature.luma) is bytes
    assert 'luma=' not in repr(signature)
    with pytest.raises(FrozenInstanceError):
        signature.version = 2


@pytest.mark.parametrize('width,height,expected', [(1800, 1200, (1080, 720)),
    (800, 1600, (360, 720)), (2560, 1000, (1280, 500)), (40, 80, (40, 80))])
def test_jpeg_preserves_aspect_and_small_images_never_scale_up(width, height, expected):
    jpeg, _ = encode_image(solid(width, height), 'screen')
    assert jpeg_dimensions(jpeg) == expected
    assert validate_jpeg(jpeg) is jpeg


def test_saved_image_size_and_quality_preserve_source_signatures():
    pixels = Random(7).randbytes(1280 * 720 * 3)
    source = QImage(pixels, 1280, 720, 1280 * 3, QImage.Format.Format_RGB888)
    low, low_signature = encode_image(source, 'screen', max_width=640, quality=30)
    high, high_signature = encode_image(source, 'screen', max_width=640, quality=100)
    _, default_signature = encode_image(source, 'screen')
    assert jpeg_dimensions(low) == jpeg_dimensions(high) == (640, 360)
    assert len(low) < len(high) and low_signature == high_signature == default_signature


@pytest.mark.parametrize('options', [{'max_width': 1920}, {'max_width': 639},
                                     {'quality': 101}, {'quality': True}])
def test_jpeg_options_cannot_exceed_native_bounds(options):
    with pytest.raises(ValueError):
        encode_image(solid(), 'screen', **options)


def test_bgra_reserved_alpha_does_not_make_the_desktop_black():
    raw = DesktopCrop((-80, -30, 2, 2), 2, 2, bytes([0, 0, 255, 0]) * 4)
    jpeg, signature = encode_image(raw, 'screen')
    assert signature.luma == bytes([77]) * (128 * 72)
    decoded = QImage.fromData(jpeg)
    assert decoded.pixelColor(0, 0).red() >= 250


@pytest.mark.parametrize('dimensions', [(0, 1), (1, 0), (-1, 1), (4097, 1),
    (4096, 4096), (True, 2), (1.0, 2), (1, '2')])
def test_dimensions_are_rejected_before_native_conversion(dimensions):
    with pytest.raises(ValueError):
        image_dimensions(*dimensions)


@pytest.mark.parametrize('raw', [None, b'encoded', QImage(),
    DesktopCrop((0, 0, 2, 2), 2, 2, b'\0' * 4),
    DesktopCrop((0, 0, 2, 3), 2, 2, b'\0' * 16),
    DesktopCrop((0, 0, 2, 2), 2, 2, bytearray(16))])
def test_missing_or_mismatched_native_pixels_are_rejected(raw):
    with pytest.raises(ValueError):
        encode_image(raw, 'screen')


def test_oversized_native_image_metadata_is_rejected():
    with pytest.raises(ValueError):
        encode_image(solid(4097, 1), 'screen')


@pytest.mark.parametrize('source', [None, [], True, 'camera', 'SCREEN'])
def test_only_exact_sources_are_admitted(source):
    with pytest.raises(ValueError):
        encode_image(solid(), source)


def jpeg_header(width=4, height=3, marker=0xc0):
    frame = bytes([8]) + height.to_bytes(2, 'big') + width.to_bytes(2, 'big') + b'\x01\x01\x11\x00'
    return b'\xff\xd8\xff' + bytes([marker]) + b'\x00\x0b' + frame + b'\xff\xda\x00\x08\x01\x01\x00\x00\x3f\x00\x01\xff\xd9'


@pytest.mark.parametrize('data', [None, bytearray(b'\xff\xd8\xff\xd9'), b'', b'not-jpeg',
    b'\xff\xd8\xff\xd9', b'\xff\xd8\x00\x01\xff\xd9',
    b'\xff\xd8\xff\xe0\x00\x01\xff\xd9',
    b'\xff\xd8\xff\xe0\xff\xff\xff\xd9',
    b'\xff\xd8\xff\xd0\xff\xd9', b'\xff\xd8\xff\x00\xff\xd9',
    jpeg_header(4097, 1), jpeg_header(4096, 4096), jpeg_header(0, 1),
    jpeg_header(marker=0xc3), jpeg_header()[:-2],
    b'\xff\xd8\xff\xda\x00\x06\x00\x00\x00\x00\xff\xd9'])
def test_malformed_or_oversized_jpeg_headers_never_reach_decoder(data):
    with pytest.raises(ValueError):
        jpeg_dimensions(data)


@pytest.mark.parametrize('marker', [0xc0, 0xc1, 0xc2])
def test_supported_eight_bit_jpeg_dimensions_are_read_without_decoding(marker):
    assert jpeg_dimensions(jpeg_header(1280, 720, marker)) == (1280, 720)


def test_jpeg_byte_budget_rejects_before_header_walk():
    with pytest.raises(ValueError):
        jpeg_dimensions(b'\xff\xd8' + b'\0' * (8 * 1024 * 1024) + b'\xff\xd9')
