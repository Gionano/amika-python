"""Passive SVG admission, copied-frame layout and native Qt paint fixtures."""

from dataclasses import FrozenInstanceError, replace
import hashlib
import math
from threading import Thread
from types import SimpleNamespace

import pytest

from amika.avatar import native_comics as comics
from amika.avatar.native_comics import (
    ComicFrame, NativeComicError, NativeComics, SvgValidationError,
    project_head_anchor, validate_svg,
)


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128"><title>Fixture</title><circle cx="64" cy="64" r="48" fill="#ff0000"/></svg>'
MATRIX = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
BOUNDS = {"minX": -.5, "maxX": .5, "minY": -.2, "maxY": .65}


def document(body, root='width="128" height="128" viewBox="0 0 128 128"'):
    return f'<svg xmlns="http://www.w3.org/2000/svg" {root}>{body}</svg>'.encode()


def fixture(*, options=None, renderer_factory=None, symbols=("happy", "playful")):
    options = {} if options is None else options
    return NativeComics({name: {"file": f"effects/{name}.svg", "sizeScale": .8}
        for name in symbols}, {name: SVG for name in symbols}, lambda: options,
        renderer_factory=renderer_factory)


def frame(renderer, time=.1, delta=.1, **settings):
    return renderer.prepare_frame(time, delta, MATRIX, BOUNDS, (420, 620), **settings)


def test_passive_document_metadata_is_immutable_and_source_bytes_unchanged():
    admitted = validate_svg(SVG)
    assert admitted.data is SVG
    assert admitted.width == admitted.height == 128
    assert admitted.view_box == (0., 0., 128., 128.)
    assert admitted.sha256 == hashlib.sha256(SVG).hexdigest()
    with pytest.raises(FrozenInstanceError):
        admitted.width = 1


@pytest.mark.parametrize("body", [
    '<path d="M47 19v20q0 8-8 8H19 M81 19v20q0 8 8 8h20" stroke="#ffffff" stroke-width="17"/>',
    '<path d="M65 13c-5 26-32 45-32 70a32 32 0 0 0 64 0c0-25-26-44-32-70z" fill="#68d6f1"/>',
    '<path d="m53 19 10 29 29 10-29 10-10 29-10-29-29-10 29-10z"/>',
    '<g transform="translate(1, 2) rotate(20 3 4) scale(.5)" opacity=".5"><rect x="2" y="3" width="4" height="5" rx="1"/></g>',
    '<polyline points="0 0 1 1 2 0"/><polygon points="0 0 1 1 2 0"/>',
    '<ellipse cx="64" cy="64" rx="32" ry="48"/><line x1="0" y1="0" x2="10" y2="10"/>',
])
def test_authored_passive_geometry_and_transform_conventions_are_supported(body):
    assert validate_svg(document(body)).width == 128


@pytest.mark.parametrize("data", [b'', bytearray(SVG), SVG + b'\0', b'\xff',
    b'<!DOCTYPE svg [<!ENTITY file SYSTEM "file:///secrets">]><svg width="128" height="128">&file;</svg>',
    b'<?xml-stylesheet href="https://host/style.css"?><svg width="128" height="128"/>',
    b'<?xml version="1.0" encoding="UTF-16"?><svg width="128" height="128"/>',
    b'<svg xmlns="urn:unsupported" width="128" height="128"/>',
    document('<script>alert(1)</script>'), document('<foreignObject/>'),
    document('<image href="https://host/image.png"/>'),
    document('<use href="#asset"/>'), document('<path d="M0 0L1 1" onload="alert(1)"/>'),
    document('<path d="M0 0L1 1" fill="url(file:///secret)"/>'),
    document('<path d="M0 0L1 1" style="fill:red"/>'),
    document('<animate attributeName="opacity"/>'), document('<filter/>'),
    document('<svg width="128" height="128"/>'),
    document('<title><image href="file:///x"/></title>'),
    document('<text>Unsupported text rendering</text>'), document('mixed text'),
    document('<path d="M0 0L1 1"/>tail'),
    document('<path d="M0 0L1 1" xmlns:x="http://www.w3.org/1999/xlink" x:href="#a"/>'),
])
def test_unsafe_or_unsupported_svg_rejects_before_native_parser(data):
    with pytest.raises(SvgValidationError):
        validate_svg(data)


@pytest.mark.parametrize("body", ['<path d="M0 0L1"/>', '<path d="L0 0"/>',
    '<path d="M0 0A1 1 0 2 0 3 3"/>', '<path d="M0 0A-1 1 0 0 0 3 3"/>',
    '<path d="M0 0Z1 1"/>', '<path d="M0 0B1 1"/>', '<path d="M0 0L1e999 1"/>',
    '<path d="M0 0" transform="scale(1,2,3)"/>',
    '<circle r="-1"/>', '<circle r="1" opacity="2"/>',
    '<polygon points="1 2 3"/>'])
def test_malformed_numeric_geometry_does_not_reach_qt(body):
    with pytest.raises(SvgValidationError):
        validate_svg(document(body))


@pytest.mark.parametrize("root", ['width="0" height="128"', 'width="4097" height="128"',
    'width="128"', 'width="128" height="128" viewBox="0 0 0 128"',
    'width="128%" height="128"', 'width="128" height="128" preserveAspectRatio="defer none"'])
def test_root_dimension_limits_are_explicit(root):
    with pytest.raises(SvgValidationError):
        validate_svg(document('', root))


@pytest.mark.parametrize('aspect', ['', 'preserveAspectRatio="xMidYMid meet"',
    'preserveAspectRatio="xMinYMin"', 'preserveAspectRatio="xMaxYMax slice"'])
def test_differing_intrinsic_and_viewbox_ratios_require_explicit_stretch(aspect):
    with pytest.raises(SvgValidationError, match='Differing SVG viewport ratios'):
        validate_svg(document('', f'width="200" height="100" viewBox="0 0 100 100" {aspect}'))


def test_explicit_none_preserves_intentional_intrinsic_viewbox_stretch():
    source = document('<rect width="100" height="100" fill="red"/>',
        'width="200" height="100" viewBox="0 0 100 100" preserveAspectRatio="none"')
    admitted = validate_svg(source)
    assert admitted.width == 200 and admitted.height == 100
    assert admitted.view_box == (0., 0., 100., 100.)


def test_svg_byte_tree_depth_and_numeric_work_limits(monkeypatch):
    monkeypatch.setattr(comics, "MAX_SVG_BYTES", 10)
    with pytest.raises(SvgValidationError):
        validate_svg(SVG)
    monkeypatch.setattr(comics, "MAX_SVG_BYTES", 256 * 1024)
    monkeypatch.setattr(comics, "MAX_SVG_ELEMENTS", 2)
    with pytest.raises(SvgValidationError):
        validate_svg(SVG)
    monkeypatch.setattr(comics, "MAX_SVG_ELEMENTS", 512)
    with pytest.raises(SvgValidationError):
        validate_svg(document('<g>' * 16 + '<circle r="1"/>' + '</g>' * 16))
    monkeypatch.setattr(comics, "MAX_SVG_NUMBERS", 4)
    with pytest.raises(SvgValidationError):
        validate_svg(SVG)


def test_validation_accepts_utf8_xml_declaration_and_never_imports_native_qt(monkeypatch):
    import builtins
    original = builtins.__import__
    def imported(name, *args, **kwargs):
        assert not name.startswith('PySide6')
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, '__import__', imported)
    assert validate_svg(b'<?xml version="1.0" encoding="UTF-8"?>' + SVG).data.endswith(SVG)


def test_reference_head_projection_includes_parameter_bias_and_viewport_offset():
    x, y, size = project_head_anchor(MATRIX, BOUNDS,
        {"ParamAngleX": 20, "ParamAngleY": 10, "ParamBodyAngleX": -10}, (5, 7, 420, 620), 2)
    assert x == pytest.approx(5 + (1 + .12 + .04 - .01) * 210)
    assert y == pytest.approx(7 + (1 - (.65 - .85 * .21 + .08 + .01)) * 310)
    assert size == pytest.approx(49.6)


def test_anchor_clamps_icon_size_and_complete_box_at_each_viewport_edge():
    matrix = list(MATRIX)
    matrix[12], matrix[13] = -10, 10
    assert project_head_anchor(matrix, BOUNDS, {}, (420, 620), 100) == (70, 70, 140)
    matrix[12], matrix[13] = 10, -10
    assert project_head_anchor(matrix, BOUNDS, {}, (420, 620), 100) == (350, 550, 140)
    assert project_head_anchor(MATRIX, BOUNDS, {}, (64, 64), 0)[2] == 20


@pytest.mark.parametrize("settings", [([1] * 15, BOUNDS, {}, (420, 620)),
    (MATRIX, {}, {}, (420, 620)), (MATRIX, BOUNDS, {"ParamAngleX": math.nan}, (420, 620)),
    (MATRIX, BOUNDS, {}, (1, 2)), (MATRIX, BOUNDS, {}, (True, 620))])
def test_invalid_copied_projection_data_rejects(settings):
    with pytest.raises(NativeComicError):
        project_head_anchor(*settings)


def test_comic_cooldown_clear_tail_and_zero_delta_repaint_do_not_reschedule():
    renderer = fixture(options={"symbolDurationMs": 1000})
    assert renderer.trigger({"emotion": "senang"}, 0)
    first = frame(renderer, 0, 0)
    assert first.symbol == 'happy' and first.alpha == 0
    full = frame(renderer, .18, .18)
    assert full.alpha == 1
    assert not renderer.trigger({"emotion": "senang"}, .2)
    renderer.clear()
    tail = frame(renderer, .27, .09)
    assert tail.symbol == 'happy' and tail.alpha == pytest.approx(.5)
    assert frame(renderer, .36, .09).symbol is None
    assert renderer.trigger({"emotion": "kagum"}, .4)
    assert frame(renderer, .5, .1).symbol == 'playful'
    renderer.reset()
    assert renderer.trigger({"emotion": "senang"}, 0)


def test_disabled_and_missing_symbols_clear_without_forgetting_cooldown():
    options = {"comicEnabled": "on"}
    renderer = fixture(options=options, symbols=("happy",))
    assert not renderer.trigger({"emotion": "jahil"}, 0)
    assert not renderer.trigger({"emotion": "jahil"}, .1)
    assert renderer.trigger({"emotion": "senang"}, .2)
    assert frame(renderer, .38, .18).alpha == 1
    options['comicEnabled'] = 'off'
    tail = frame(renderer, .47, .09)
    assert tail.alpha == pytest.approx(.5)
    assert tail.symbol == 'happy'
    assert not renderer.trigger({"emotion": "senang"}, .5)


def test_expired_tail_uses_default_size_scale_matching_original_image_layout():
    renderer = fixture(options={"symbolDurationMs": 200})
    renderer.trigger({"emotion": "senang"}, 0)
    assert frame(renderer, .18, .18).size == 20  # Effect scale .8 clamps below minimum.
    tail = frame(renderer, .21, .03)
    assert tail.symbol == 'happy'
    assert tail.size == pytest.approx(24.8)  # No current effect: original falls back to scale one.


def test_bad_layout_and_options_do_not_advance_the_timeline():
    options = {}
    renderer = fixture(options=options)
    renderer.trigger({"emotion": "senang"}, 0)
    with pytest.raises(NativeComicError):
        renderer.prepare_frame(.1, .1, MATRIX, {}, (420, 620))
    assert renderer.timeline.alpha == 0
    options['symbolSize'] = math.nan
    with pytest.raises(ValueError):
        frame(renderer)
    assert renderer.timeline.alpha == 0
    options.clear()
    assert frame(renderer).alpha == pytest.approx(.1 / .18)


def test_reprojection_preserves_admitted_scale_and_timeline_without_reading_options(monkeypatch):
    renderer = fixture(options={"symbolSize": 2})
    assert renderer.trigger({"emotion": "senang"}, 0)
    prepared = frame(renderer, .18, .18)
    current, last = renderer.timeline.current, dict(renderer.timeline.last)
    options_snapshot = renderer._options_snapshot

    def unavailable(*args, **kwargs):
        raise AssertionError("Repaint cannot read options or advance the timeline.")

    monkeypatch.setattr(renderer, "get_options", unavailable)
    monkeypatch.setattr(renderer.timeline, "update", unavailable)
    for viewport in ((521, 713), (641, 811), (23, 37, 420, 620)):
        projected = renderer.reproject_frame(MATRIX, BOUNDS, viewport,
            {"ParamAngleX": 20}, frame=prepared)
        expected = project_head_anchor(MATRIX, BOUNDS, {"ParamAngleX": 20}, viewport, 1.6)
        assert (projected.x, projected.y, projected.size) == pytest.approx(expected)
        assert projected.symbol == prepared.symbol
        assert projected.alpha == prepared.alpha
        assert projected._anchor_scale == prepared._anchor_scale == 1.6
        assert renderer._frame is prepared
        assert renderer._last_time == .18
        assert renderer.timeline.alpha == prepared.alpha
        assert renderer.timeline.current is current
        assert renderer.timeline.last == last
        assert renderer._options_snapshot is options_snapshot


def test_expired_fade_tail_reprojection_retains_default_effect_scale():
    renderer = fixture(options={"symbolDurationMs": 200, "symbolSize": 2})
    renderer.trigger({"emotion": "senang"}, 0)
    active = frame(renderer, .18, .18)
    tail = frame(renderer, .21, .03)
    assert active._anchor_scale == 1.6
    assert tail._anchor_scale == 2
    projected = renderer.reproject_frame(MATRIX, BOUNDS, (521, 713), frame=tail)
    assert projected.size == pytest.approx(713 * .04 * 2)
    assert projected.symbol == tail.symbol == "happy"
    assert projected.alpha == tail.alpha
    assert renderer.timeline.current is None
    assert renderer._last_time == .21


@pytest.mark.parametrize("ratio", [1.25, 1.5, 1.75])
def test_fractional_dpi_reprojection_uses_rounded_framebuffer_matrix_in_logical_pixels(ratio):
    from amika.avatar.native_framing import NativeFraming
    from amika.avatar.native_motion import ParameterRange

    framing = NativeFraming({"ParamBodyAngleX": ParameterRange(-30, 30, 0)}, ())
    copied_model_frame = SimpleNamespace(authored_pose=None)
    logical = (521, 713)
    physical = tuple(round(dimension * ratio) for dimension in logical)
    logical_matrix = framing.matrix(copied_model_frame, *logical)
    physical_matrix = framing.matrix(copied_model_frame, *physical)
    assert physical[0] / physical[1] != logical[0] / logical[1]
    renderer = fixture(options={"symbolSize": 2})
    renderer.trigger({"emotion": "senang"}, 0)
    prepared = renderer.prepare_frame(.18, .18, logical_matrix, BOUNDS, logical)
    projected = renderer.reproject_frame(physical_matrix, BOUNDS, logical, frame=prepared)
    # The Core NDC anchor maps into Qt's logical-pixel coordinate system.
    head_x = .12
    head_y = .65 - .85 * .21 + .08
    expected_x = (physical_matrix[0] * head_x + physical_matrix[12] + 1) * logical[0] / 2
    expected_y = (1 - physical_matrix[5] * head_y - physical_matrix[13]) * logical[1] / 2
    assert projected.x == pytest.approx(expected_x)
    assert projected.y == pytest.approx(expected_y)
    assert (projected.x, projected.y) != (prepared.x, prepared.y)
    assert renderer.timeline.alpha == prepared.alpha == 1
    assert renderer._frame is prepared


@pytest.mark.parametrize("kind", ["foreign", "copied", "stale", "reset", "missing"])
def test_reprojection_rejects_frames_without_current_owned_preparation(kind):
    renderer = fixture()
    renderer.trigger({"emotion": "senang"}, 0)
    prepared = frame(renderer)
    if kind == "foreign":
        candidate = frame(fixture())
    elif kind == "copied":
        candidate = replace(prepared, _anchor_scale=100)
    elif kind == "stale":
        candidate = prepared
        frame(renderer, .2, .1)
    elif kind == "reset":
        candidate = prepared
        renderer.reset()
    else:
        renderer = fixture()
        candidate = None
    current = renderer._frame
    with pytest.raises(NativeComicError, match="current prepared"):
        renderer.reproject_frame(MATRIX, BOUNDS, (420, 620), frame=candidate)
    assert renderer._frame is current


@pytest.mark.parametrize("projection,bounds,viewport,values", [
    ([1] * 15, BOUNDS, (420, 620), {}),
    (MATRIX, {}, (420, 620), {}),
    (MATRIX, BOUNDS, (8193, 620), {}),
    (MATRIX, BOUNDS, (420, 620), {"ParamAngleX": math.nan}),
])
def test_reprojection_rejects_bad_layout_without_replacing_frame(
        projection, bounds, viewport, values):
    renderer = fixture()
    renderer.trigger({"emotion": "senang"}, 0)
    prepared = frame(renderer)
    current = renderer.timeline.current
    with pytest.raises(NativeComicError):
        renderer.reproject_frame(projection, bounds, viewport, values, frame=prepared)
    assert renderer._frame is prepared
    assert renderer.timeline.current is current
    assert renderer.timeline.alpha == prepared.alpha
    assert renderer._last_time == .1


def test_reprojection_rejects_other_thread_and_disposed_renderer():
    renderer = fixture()
    renderer.trigger({"emotion": "senang"}, 0)
    prepared = frame(renderer)
    failures = []

    def run():
        try:
            renderer.reproject_frame(MATRIX, BOUNDS, (420, 620), frame=prepared)
        except NativeComicError as error:
            failures.append(error)

    worker = Thread(target=run)
    worker.start()
    worker.join(1)
    assert not worker.is_alive() and len(failures) == 1
    assert renderer._frame is prepared
    assert renderer.timeline.alpha == prepared.alpha
    renderer.close()
    with pytest.raises(NativeComicError, match="disposed"):
        renderer.reproject_frame(MATRIX, BOUNDS, (420, 620), frame=prepared)


def test_native_paint_restores_caller_state_and_does_not_advance_copied_frame():
    calls = []
    class Renderer:
        def __init__(self, data):
            calls.append(('load', data))
        def isValid(self):
            return True
        def render(self, painter, rect):
            calls.append(('render', rect.x(), rect.y(), rect.width(), rect.height()))
    class Painter:
        def save(self):
            calls.append(('save',))
        def setOpacity(self, alpha):
            calls.append(('opacity', alpha))
        def restore(self):
            calls.append(('restore',))
    renderer = fixture(renderer_factory=Renderer)
    renderer.trigger({"emotion": "senang"}, 0)
    copied = frame(renderer)
    assert renderer.paint(Painter(), copied)
    assert renderer.paint(Painter(), copied)
    assert len([call for call in calls if call[0] == 'load']) == 2
    assert calls[-1] == ('restore',)
    assert renderer.timeline.alpha == copied.alpha
    assert renderer._last_time == .1


def test_native_paint_restores_after_renderer_failure_and_rejects_foreign_frames():
    class Renderer:
        def __init__(self, data):
            pass
        def isValid(self):
            return True
        def render(self, *args):
            raise RuntimeError('fixture render failed')
    calls = []
    class Painter:
        def save(self):
            calls.append('save')
        def setOpacity(self, value):
            pass
        def restore(self):
            calls.append('restore')
    renderer = fixture(renderer_factory=Renderer)
    renderer.trigger({"emotion": "senang"}, 0)
    copied = frame(renderer)
    with pytest.raises(RuntimeError):
        renderer.paint(Painter(), copied)
    assert calls == ['save', 'restore']
    with pytest.raises(NativeComicError):
        fixture().paint(Painter(), copied)
    with pytest.raises(NativeComicError):
        renderer.paint(Painter(), ComicFrame('happy', 1, 1, 1, 20, object()))


def test_renderer_owner_thread_close_and_immutable_frame_boundaries():
    renderer = fixture()
    renderer.trigger({"emotion": "senang"}, 0)
    copied = frame(renderer)
    with pytest.raises(FrozenInstanceError):
        copied.alpha = 1
    errors = []
    def run():
        try:
            renderer.clear()
        except NativeComicError as error:
            errors.append(error)
    worker = Thread(target=run)
    worker.start()
    worker.join(1)
    assert len(errors) == 1 and not worker.is_alive()
    assert renderer.close()
    assert renderer.close()
    assert renderer.documents == renderer.effects == {}
    with pytest.raises(NativeComicError):
        renderer.paint(None, copied)


def test_inactive_painter_rejects_before_native_svg_objects_are_created():
    from PySide6.QtGui import QPainter
    calls = []
    renderer = fixture(renderer_factory=lambda data: calls.append(data))
    renderer.trigger({'emotion': 'senang'}, 0)
    frame(renderer)
    with pytest.raises(NativeComicError, match='active painter'):
        renderer.paint(QPainter())
    assert not calls


@pytest.mark.parametrize("effects,sources", [({'happy': {}}, {}), ({1: {}}, {1: SVG}),
    ({'happy': {'sizeScale': math.inf}}, {'happy': SVG}),
    ({'happy': {'sizeScale': 11}}, {'happy': SVG})])
def test_asset_identity_and_size_budgets_reject_before_renderer_creation(effects, sources):
    with pytest.raises(ValueError):
        NativeComics(effects, sources)


def test_qt_svg_renders_admitted_bytes_to_transparent_image_without_file_io():
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    renderer = fixture(symbols=('happy',))
    renderer.prepare_renderers()
    renderer.trigger({'emotion': 'senang'}, 0)
    copied = renderer.prepare_frame(.18, .18, MATRIX, BOUNDS, (128, 128))
    image = QImage(128, 128, QImage.Format.Format_RGBA8888)
    image.fill(0)
    painter = QPainter(image)
    try:
        assert renderer.paint(painter, copied)
    finally:
        painter.end()
    assert any(bytes(image.constBits())[3::4])
    assert image.pixelColor(0, 0).alpha() == 0
    renderer.close()
    assert app is not None


@pytest.mark.parametrize('width,height,view_width,view_height,aspect,expected', [
    (200, 100, 200, 100, '', (54, 59, 73, 68)),
    (100, 200, 100, 200, '', (59, 54, 68, 73)),
    (200, 100, 100, 100, 'preserveAspectRatio="none"', (54, 59, 73, 68)),
])
def test_qt_svg_contains_non_square_intrinsic_dimensions_in_centered_icon(
        width, height, view_width, view_height, aspect, expected):
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    source = document(f'<rect width="{view_width}" height="{view_height}" fill="red"/>',
        f'width="{width}" height="{height}" viewBox="0 0 {view_width} {view_height}" {aspect}')
    renderer = NativeComics({'happy': {}}, {'happy': source})
    renderer.trigger({'emotion': 'senang'}, 0)
    copied = replace(renderer.prepare_frame(.18, .18, MATRIX, BOUNDS, (128, 128)),
        x=64., y=64., size=20.)
    image = QImage(128, 128, QImage.Format.Format_RGBA8888)
    image.fill(0)
    painter = QPainter(image)
    try:
        assert renderer.paint(painter, copied)
    finally:
        painter.end()
    pixels = [(x, y) for y in range(128) for x in range(128)
        if image.pixelColor(x, y).alpha()]
    assert (min(x for x, y in pixels), min(y for x, y in pixels),
        max(x for x, y in pixels), max(y for x, y in pixels)) == expected
    renderer.close()
    assert app is not None
