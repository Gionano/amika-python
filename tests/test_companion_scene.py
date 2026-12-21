from concurrent.futures import CancelledError
import os
from threading import Event, get_ident
import time

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from amika.core.paths import AppPaths
from amika.ui import scene_background
from amika.ui.companion_scene import CompanionScene
from amika.ui.scene_pacing import ScenePacing


@pytest.fixture(scope='module')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


@pytest.fixture
def scene(tmp_path, app):
    widget = CompanionScene(AppPaths(tmp_path / 'profile'))
    widget.resize(320, 200)
    widget.show()
    try:
        yield widget
    finally:
        assert widget.shutdown()
        widget.close()
        widget.deleteLater()
        app.processEvents()


def until(app, condition):
    deadline = time.monotonic() + 5
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.003)
    assert condition()


def jpeg(color, width=64, height=32):
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    output = QBuffer()
    assert output.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(output, 'JPEG', 95)
    return bytes(output.data())


def test_scene_composites_centered_avatar_alpha_and_clears_it(scene):
    image = QImage(40, 80, QImage.Format.Format_RGBA8888)
    image.fill(QColor(0, 0, 0, 0))
    for x in range(20, 40):
        for y in range(80):
            image.setPixelColor(x, y, QColor(255, 0, 0, 128))
    scene.set_avatar_frame(image)
    rendered = scene.grab().toImage()
    assert rendered.pixelColor(95, 80) == QColor('#1a1a2e')
    blended = rendered.pixelColor(180, 80)
    assert 139 <= blended.red() <= 142 and 12 <= blended.green() <= 14
    assert rendered.pixelColor(270, 80) == QColor('#1a1a2e')
    scene.set_avatar_frame(None)
    assert scene.grab().toImage().pixelColor(180, 80) == QColor('#1a1a2e')


def test_paint_observer_sees_only_the_frame_that_reaches_the_scene(scene, app):
    scene.hide()
    app.processEvents()
    observed = []
    scene.painted_frame_observer = lambda image: observed.append(image.pixelColor(0, 0))
    frame = QImage(64, 64, QImage.Format.Format_RGBA8888)
    frame.fill(QColor('red'))
    scene.set_avatar_frame(frame)
    frame.fill(QColor('blue'))
    scene.set_avatar_frame(frame)
    app.processEvents()
    assert not observed

    scene.show()
    until(app, lambda: bool(observed))
    assert all(color == QColor('blue') for color in observed)


def test_scene_pacing_counts_distinct_frame_images_and_sampled_content_changes():
    now = 0.0
    pacing = ScenePacing(warmup_ms=0, clock=lambda: now)
    first = QImage(64, 64, QImage.Format.Format_RGBA8888)
    first.fill(QColor('red'))
    pacing.observe(first)
    assert pacing.report()['sampled_content_changes'] == 0
    now = .008
    pacing.observe(QImage(first))
    now = .010
    pacing.observe(first.copy())
    now = .040
    changed = first.copy()
    changed.fill(QColor('blue'))
    pacing.observe(changed)
    now = .200
    pacing.observe(changed)

    result = pacing.report()
    assert result['painted_frames'] == 3
    assert result['sampled_content_changes'] == 1
    assert result['sample_span_s'] == pytest.approx(.040)
    assert result['fps'] == pytest.approx(50)
    assert result['interval_p50_ms'] == pytest.approx(20)
    assert result['interval_p95_ms'] == pytest.approx(30)
    assert result['observation_s'] == pytest.approx(.200)
    assert result['observation_fps'] == pytest.approx(15)
    assert result['warmup_ms'] == 0


def test_explicit_jpeg_survives_restart_and_failed_replace(scene, tmp_path, app):
    source = tmp_path / 'first.jpg'
    source.write_bytes(jpeg('red'))
    directory = tmp_path / 'profile' / 'scene'
    errors = []
    scene.background_error.connect(errors.append)
    assert scene.import_background(source)
    until(app, lambda: scene.has_background)
    assert (directory / 'background.jpg').read_bytes() == source.read_bytes()
    previous = source.read_bytes()
    source.write_bytes(jpeg('blue'))
    assert scene.import_background(source)
    until(app, lambda: scene._import is None)
    assert (directory / 'background.previous.jpg').read_bytes() == previous
    source.write_bytes(b'Even a file named .jpg must actually be a JPEG.')
    assert scene.import_background(source)
    until(app, lambda: bool(errors))
    assert str(source) not in errors[0]
    assert (directory / 'background.previous.jpg').read_bytes() == previous
    source.unlink()
    restored = CompanionScene(AppPaths(tmp_path / 'profile'))
    try:
        until(app, lambda: restored.has_background)
        assert restored.grab().toImage().pixelColor(12, 12).blue() > 245
    finally:
        assert restored.shutdown()
        restored.deleteLater()


def test_background_crop_is_centered_and_fills_the_scene(scene, tmp_path, app):
    source = QImage(600, 100, QImage.Format.Format_RGB32)
    source.fill(QColor('red'))
    for x in range(200, 400):
        for y in range(100):
            source.setPixelColor(x, y, QColor('green'))
    selected = tmp_path / 'strip.jpg'
    assert source.save(str(selected), 'JPEG', 100)
    assert scene.import_background(selected)
    until(app, lambda: scene.has_background)
    rendered = scene.grab().toImage()
    for x, y in ((0, 0), (319, 199), (2, 195)):
        color = rendered.pixelColor(x, y)
        assert color.green() >= 120 and color.red() <= 10


def test_unused_scene_only_reads_the_managed_file(tmp_path, app):
    profile = tmp_path / 'profile'
    profile.mkdir()
    (profile / 'unrelated.jpg').write_bytes(jpeg('green'))
    widget = CompanionScene(AppPaths(profile))
    try:
        until(app, lambda: widget._restore is None)
        assert not widget.has_background
        assert {node.name for node in profile.iterdir()} == {'unrelated.jpg'}
    finally:
        assert widget.shutdown()
        widget.deleteLater()


def test_rejects_oversized_dimensions_before_decoding_or_writing(tmp_path):
    selected = tmp_path / 'wide.jpg'
    selected.write_bytes(jpeg('red', 4097, 1))
    directory = tmp_path / 'profile' / 'scene'
    with pytest.raises(ValueError, match='dimensions'):
        scene_background.import_background(directory, selected, Event())
    assert not directory.exists()


def test_unsafe_file_or_backup_leaves_previous_bytes(tmp_path):
    directory = tmp_path / 'scene'
    external = tmp_path / 'external.jpg'
    external.write_bytes(jpeg('orange'))
    source = tmp_path / 'source.jpg'
    os.link(external, source)
    with pytest.raises((ValueError, RuntimeError, OSError)):
        scene_background.import_background(directory, source, Event())
    source.unlink()
    first = jpeg('red')
    source.write_bytes(first)
    scene_background.import_background(directory, source, Event())
    source.write_bytes(jpeg('blue'))
    os.link(external, directory / 'background.previous.jpg')
    with pytest.raises((ValueError, RuntimeError, OSError)):
        scene_background.import_background(directory, source, Event())
    assert (directory / 'background.jpg').read_bytes() == first
    assert external.read_bytes() == jpeg('orange')


def test_linked_source_and_managed_directories_are_rejected(tmp_path):
    target = tmp_path / 'real'
    target.mkdir()
    (target / 'image.jpg').write_bytes(jpeg('blue'))
    linked = tmp_path / 'linked'
    if os.name == 'nt':
        from _winapi import CreateJunction
        CreateJunction(str(target), str(linked))
    else:
        linked.symlink_to(target, target_is_directory=True)
    try:
        with pytest.raises((ValueError, RuntimeError, OSError)):
            scene_background.import_background(tmp_path / 'scene', linked / 'image.jpg', Event())
        with pytest.raises((ValueError, RuntimeError, OSError)):
            scene_background.import_background(linked, target / 'image.jpg', Event())
        assert {p.name for p in target.iterdir()} == {'image.jpg'}
    finally:
        if os.name == 'nt':
            linked.rmdir()
        else:
            linked.unlink()


def test_close_fences_slow_import_and_reports_pending_worker(scene, tmp_path, app, monkeypatch):
    entered, release = Event(), Event()
    owner = get_ident()
    threads = []
    def slow_import(directory, selected, cancelled):
        threads.append(get_ident())
        entered.set()
        assert release.wait(5)
        assert cancelled.is_set()
        raise CancelledError()
    monkeypatch.setattr(scene_background, 'import_background', slow_import)
    selected = tmp_path / 'fixture.jpg'
    assert scene.import_background(selected)
    until(app, entered.is_set)
    try:
        assert threads != [owner]
        assert not scene.import_background(selected)
        assert not scene.shutdown(timeout=0)
        assert not scene.import_background(selected)
    finally:
        release.set()
    assert scene.shutdown(timeout=3)


def test_avatar_drag_clamps_scales_proportionally_and_resets(scene, app):
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent

    scene.resize(400, 300)
    avatar = QImage(690, 1024, QImage.Format.Format_RGBA8888)
    avatar.fill(QColor(180, 120, 220, 255))
    scene.set_avatar_frame(avatar)
    initial = scene._avatar_bounds()
    start = initial.center()
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress, start, start,
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    scene.mousePressEvent(press)
    target = QPointF(340, 240)
    move = QMouseEvent(
        QEvent.Type.MouseMove, target, target,
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    )
    scene.mouseMoveEvent(move)
    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease, target, target,
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    )
    scene.mouseReleaseEvent(release)
    moved = scene._avatar_bounds()
    assert abs(moved.center().x() - 340) < 1.5
    assert abs(moved.center().y() - 240) < 1.5

    # Clamps to [0, 1] when dragged past the scene edges.
    scene.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress, moved.center(), moved.center(),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    scene.mouseMoveEvent(QMouseEvent(
        QEvent.Type.MouseMove, QPointF(9999, -9999), QPointF(9999, -9999),
        Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
    ))
    scene.mouseReleaseEvent(QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(9999, -9999), QPointF(9999, -9999),
        Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
    ))
    assert scene._avatar_center == QPointF(1.0, 0.0)

    # Stays proportional on resize.
    scene.resize(800, 600)
    resized = scene._avatar_bounds()
    assert abs(resized.center().x() - 800) < 1.5
    assert abs(resized.center().y() - 0) < 1.5

    # Reset restores the default centered half-body framing.
    scene.reset_avatar_position()
    assert scene._avatar_center is None
    assert abs(scene._avatar_bounds().center().x() - 400) < 1.5


def test_desired_scene_size_scales_with_dpi_and_bounds(scene, monkeypatch):
    from amika.avatar.scene_frames import (
        DEFAULT_SCENE_HEIGHT, DEFAULT_SCENE_WIDTH, MAX_SCENE_HEIGHT, MAX_SCENE_WIDTH,
    )

    scene.resize(900, 700)
    monkeypatch.setattr(scene, "devicePixelRatioF", lambda: 1.0)
    w1, h1 = scene.desired_scene_size()
    assert (w1, h1) == (DEFAULT_SCENE_WIDTH, DEFAULT_SCENE_HEIGHT)

    monkeypatch.setattr(scene, "devicePixelRatioF", lambda: 1.5)
    w2, h2 = scene.desired_scene_size()
    assert DEFAULT_SCENE_WIDTH < w2 <= MAX_SCENE_WIDTH
    assert DEFAULT_SCENE_HEIGHT < h2 <= MAX_SCENE_HEIGHT

    monkeypatch.setattr(scene, "devicePixelRatioF", lambda: 8.0)
    assert scene.desired_scene_size() == (MAX_SCENE_WIDTH, MAX_SCENE_HEIGHT)


def test_avatar_wheel_zoom_scales_bounds_scene_size_and_resets(scene, monkeypatch):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from amika.ui.companion_scene import MAX_AVATAR_ZOOM, MIN_AVATAR_ZOOM

    scene.resize(600, 500)
    monkeypatch.setattr(scene, "devicePixelRatioF", lambda: 1.0)
    avatar = QImage(690, 1024, QImage.Format.Format_RGBA8888)
    avatar.fill(QColor(180, 120, 220, 255))
    scene.set_avatar_frame(avatar)

    def wheel(angle_y):
        event = QWheelEvent(
            QPointF(300, 250), QPointF(300, 250), QPoint(0, 0), QPoint(0, angle_y),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
        scene.wheelEvent(event)

    base = scene._avatar_bounds()
    base_size = scene.desired_scene_size()

    wheel(240)
    zoomed_in = scene._avatar_bounds()
    assert zoomed_in.width() > base.width() and zoomed_in.height() > base.height()
    assert scene.desired_scene_size()[1] >= base_size[1]

    wheel(-480)
    zoomed_out = scene._avatar_bounds()
    assert zoomed_out.width() < base.width() and zoomed_out.height() < base.height()

    for _ in range(30):
        wheel(240)
    assert scene._avatar_zoom == MAX_AVATAR_ZOOM
    for _ in range(40):
        wheel(-240)
    assert scene._avatar_zoom == MIN_AVATAR_ZOOM

    scene.reset_avatar_position()
    assert scene._avatar_zoom == 1.0
    assert abs(scene._avatar_bounds().width() - base.width()) < 0.5
