"""Deterministic signatures, bounded wire admission and source-specific scoring."""

from dataclasses import FrozenInstanceError, replace
import math

import pytest

from amika.vision.contracts import CaptureFrame, SIGNATURE_SIZES, VisionSignature
from amika.vision.vision_signature import compare_signatures, create_signature, normalize_signature


def signature(source='screen', value=30):
    width, height = SIGNATURE_SIZES[source]
    return VisionSignature(1, width, height, bytes([value]) * (width * height))


def test_reference_luma_coefficients_use_half_up_rounding_and_ignore_alpha():
    rgba = bytes([255, 0, 0, 0, 0, 255, 0, 1, 0, 0, 255, 200, 255, 255, 255, 255])
    result = create_signature(rgba * (128 * 72 // 4), 128, 72)
    assert result.luma[:4] == bytes([77, 149, 29, 255])
    assert len(result.luma) == 128 * 72


def test_signature_copies_mutable_rgba_without_retaining_capture_buffer():
    rgba = bytearray([20, 20, 20, 255] * (64 * 48))
    result = create_signature(rgba, 64, 48)
    rgba[0] = 255
    assert result.luma == bytes([20]) * (64 * 48)
    assert 'luma' not in repr(result)
    with pytest.raises(FrozenInstanceError):
        result.version = 2


@pytest.mark.parametrize('rgba,width,height', [(b'', 128, 72), ([], 128, 72),
    (b'x' * (128 * 72 * 4), True, 72), (b'x' * (128 * 72 * 4), 128, 71),
    (memoryview(bytearray(128 * 72 * 4)).cast('I'), 128, 72)])
def test_wrong_pixel_dimensions_or_element_shapes_are_rejected(rgba, width, height):
    with pytest.raises(ValueError):
        create_signature(rgba, width, height)


def test_explicit_wire_signature_is_bounded_and_copied_to_bytes():
    pixels = [10] * (128 * 72)
    result = normalize_signature({'version': 1, 'width': 128, 'height': 72, 'luma': pixels})
    pixels[0] = 99
    assert result == signature(value=10)
    assert normalize_signature(result) is result


@pytest.mark.parametrize('changes', [{'version': True}, {'version': 2}, {'width': True},
    {'width': 4096}, {'height': 4096}, {'luma': [True] * (128 * 72)},
    {'luma': [256] * (128 * 72)}, {'luma': [1.5] * (128 * 72)}, {'luma': b''},
    {'unexpected': 1}])
def test_malformed_wire_signatures_are_not_normalized(changes):
    document = {'version': 1, 'width': 128, 'height': 72, 'luma': [1] * (128 * 72), **changes}
    assert normalize_signature(document) is None


def test_missing_or_source_mismatched_signature_requires_inference():
    assert compare_signatures(None, signature()).changed
    assert compare_signatures(signature('webcam'), signature(), 'screen').score is None
    assert compare_signatures(signature(), signature(), 'webcam').changed


def test_screen_small_local_change_is_detected_even_when_global_average_is_low():
    previous = signature(value=10)
    changed = bytearray(previous.luma)
    for y in range(12):
        for x in range(16):
            changed[y * 128 + x] = 13
    result = compare_signatures(previous, replace(previous, luma=bytes(changed)))
    assert result.changed and result.tile_score == 3
    assert result.global_score == 3 / 48


def test_screen_change_just_below_threshold_is_unchanged():
    result = compare_signatures(signature(value=10), signature(value=12))
    assert not result.changed and result.score == 2
    assert compare_signatures(signature(value=10), signature(value=13)).changed


def test_webcam_uniform_autoexposure_and_sensor_noise_do_not_trigger_inference():
    before = signature('webcam', 50)
    after = signature('webcam', 70)
    result = compare_signatures(before, after, 'webcam')
    assert not result.changed and result.score == 0 and result.exposure_delta == 20
    pixels = bytes(48 if index % 2 else 52 for index in range(64 * 48))
    assert compare_signatures(before, replace(before, luma=pixels), 'webcam').score == 0


def test_webcam_exposure_compensation_is_capped_and_global_motion_is_detected():
    result = compare_signatures(signature('webcam', 10), signature('webcam', 50), 'webcam')
    assert result.changed and result.score == 13 and result.exposure_delta == 40
    before = signature('webcam', 50)
    pixels = bytes(40 if index % 2 else 60 for index in range(64 * 48))
    assert compare_signatures(before, replace(before, luma=pixels), 'webcam').score == 8


@pytest.mark.parametrize('threshold', [None, True, -1, 0, math.nan, math.inf, 10**1000])
def test_invalid_optional_threshold_uses_source_default(threshold):
    assert compare_signatures(signature(value=10), signature(value=13), threshold=threshold).changed


def test_custom_threshold_and_invalid_source():
    assert not compare_signatures(signature(value=10), signature(value=13), threshold=4).changed
    with pytest.raises(ValueError):
        compare_signatures(signature(), signature(), 'camera')


def test_frame_identity_and_payload_are_immutable_and_hidden():
    image = b'private JPEG pixels'
    frame = CaptureFrame('screen', 'source-id', 1, 1, 1000, image, signature())
    assert 'private' not in repr(frame) and 'signature=' not in repr(frame)
    with pytest.raises(FrozenInstanceError):
        frame.sequence = 2


@pytest.mark.parametrize('changes', [{'source': 'camera'}, {'session_id': ''}, {'session_id': 'x' * 129},
    {'session_id': ' source'}, {'session_id': 'source\nsecret'}, {'generation': True},
    {'generation': -1}, {'sequence': True}, {'sequence': 0}, {'sequence': 1 << 53},
    {'captured_at_ms': math.inf}, {'captured_at_ms': math.nan}, {'captured_at_ms': True},
    {'captured_at_ms': -1}, {'image': b''}, {'image': bytearray(b'jpeg')},
    {'signature': signature('webcam')}])
def test_malformed_frames_fail_before_queue_admission(changes):
    values = {'source': 'screen', 'session_id': 'source-id', 'generation': 1, 'sequence': 1,
              'captured_at_ms': 1000, 'image': b'jpeg', 'signature': signature(), **changes}
    with pytest.raises(ValueError):
        CaptureFrame(**values)


def test_image_admission_checks_exact_byte_limit(monkeypatch):
    monkeypatch.setattr('amika.vision.contracts.MAX_IMAGE_BYTES', 4)
    CaptureFrame('screen', 'id', 1, 1, 0, b'jpeg', signature())
    with pytest.raises(ValueError):
        CaptureFrame('screen', 'id', 1, 1, 0, b'jpeg!', signature())
