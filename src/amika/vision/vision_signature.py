"""Pure reference-compatible scene signatures and source change scores."""

from dataclasses import dataclass

from .contracts import SIGNATURE_SIZES, SOURCES, VisionSignature, finite, valid_signature


VISION_SIGNATURE_SIZES = SIGNATURE_SIZES


@dataclass(frozen=True)
class SignatureComparison:
    changed: bool
    score: float | None
    global_score: float | None
    tile_score: float | None
    exposure_delta: float = 0


def normalize_signature(value):
    """Validate an immutable native signature or explicitly supplied wire data."""
    if valid_signature(value):
        return value
    if type(value) is not dict or set(value) != {'version', 'width', 'height', 'luma'}:
        return None
    if (type(value['version']) is not int or value['version'] != 1
            or type(value['width']) is not int or type(value['height']) is not int
            or (value['width'], value['height']) not in SIGNATURE_SIZES.values()):
        return None
    pixels = value['luma']
    if (type(pixels) not in (bytes, list, tuple) or len(pixels) != value['width'] * value['height']
            or any(type(pixel) is not int or not 0 <= pixel <= 255 for pixel in pixels)):
        return None
    return VisionSignature(1, value['width'], value['height'], bytes(pixels))


def create_signature(rgba, width, height):
    """Convert already source-sized RGBA to luma using reference half-up rounding."""
    if (type(width) is not int or type(height) is not int
            or (width, height) not in SIGNATURE_SIZES.values()
            or type(rgba) not in (bytes, bytearray, memoryview)
            or isinstance(rgba, memoryview) and (rgba.ndim != 1 or rgba.itemsize != 1)
            or len(rgba) != width * height * 4):
        raise ValueError('Vision signature requires source-sized RGBA pixels.')
    pixels = bytes(rgba)
    luma = bytes((pixels[index] * 77 + pixels[index + 1] * 150 + pixels[index + 2] * 29 + 128) // 256
                 for index in range(0, len(pixels), 4))
    return VisionSignature(1, width, height, luma)


def compare_signatures(previous, current, source='screen', threshold=None):
    if source not in SOURCES:
        raise ValueError('Choose screen or webcam for a scene comparison.')
    before, after = normalize_signature(previous), normalize_signature(current)
    if (not valid_signature(before, source) or not valid_signature(after, source)):
        return SignatureComparison(True, None, None, None)
    length = len(after.luma)
    exposure = sum(new - old for old, new in zip(before.luma, after.luma)) / length if source == 'webcam' else 0
    compensated = max(-25, min(25, exposure))
    noise = 2 if source == 'webcam' else 0
    tiles, counts = [0.0] * 48, [0] * 48
    total = 0.0
    for index, (old, new) in enumerate(zip(before.luma, after.luma)):
        difference = max(0, abs(new - old - compensated) - noise)
        x, y = index % after.width, index // after.width
        tile = (y * 6 // after.height) * 8 + x * 8 // after.width
        tiles[tile] += difference
        counts[tile] += 1
        total += difference
    global_score = total / length
    tile_score = max(value / count for value, count in zip(tiles, counts))
    score = global_score if source == 'webcam' else tile_score
    limit = threshold if finite(threshold) and threshold > 0 else 5 if source == 'webcam' else 3
    return SignatureComparison(score >= limit, score, global_score, tile_score, exposure)
