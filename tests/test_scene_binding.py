import os
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QWidget

from amika.ui.scene_binding import SceneBinding


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class Session(QObject):
    scene_frame_changed = Signal()
    presentation_target_changed = Signal(str)

    def __init__(self):
        super().__init__()
        self.presentation_target = "scene"
        self.frame = QImage(2, 2, QImage.Format.Format_RGBA8888)
        self.frame.fill(0xff551144)

    def scene_image(self):
        return self.frame


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_scene_binding_retires_old_frames_and_verifies_native_affinity(app):
    window = QWidget()
    window.language = "en"
    frames = []
    calls = []
    current = Session()
    scene = SimpleNamespace(set_avatar_frame=frames.append)

    def set_affinity(hwnd, enabled):
        calls.append((hwnd, enabled))
        return SimpleNamespace(applied=True)

    binding = SceneBinding(window, scene, lambda: current, affinity_factory=set_affinity)
    try:
        assert frames == [current.frame]
        assert calls == []
        window.show()
        app.processEvents()
        assert calls == [(int(window.winId()), True)]
        assert binding.affinity.applied

        current.presentation_target = "desktop"
        current.presentation_target_changed.emit("desktop")
        assert frames[-1] is None

        retired, current = current, Session()
        binding.bind()
        assert frames[-1] is current.frame
        marker = len(frames)
        retired.scene_frame_changed.emit()
        assert len(frames) == marker
        current.scene_frame_changed.emit()
        assert len(frames) == marker + 1
        assert len(calls) == 1
    finally:
        binding.close()
        window.close()
    assert frames[-1] is None


def test_failed_affinity_retries_when_scene_window_is_shown_again(app):
    window = QWidget()
    window.language = "en"
    session = Session()
    calls = []

    def set_affinity(hwnd, enabled):
        calls.append((hwnd, enabled))
        return SimpleNamespace(applied=len(calls) > 1)

    binding = SceneBinding(window, SimpleNamespace(set_avatar_frame=lambda _image: None),
                           lambda: session, affinity_factory=set_affinity)
    try:
        window.show()
        app.processEvents()
        assert not binding.affinity.applied
        session.scene_frame_changed.emit()
        assert len(calls) == 1
        window.hide()
        window.show()
        app.processEvents()
        assert len(calls) == 2 and binding.affinity.applied
    finally:
        binding.close()
        window.close()


def test_scene_binding_forwards_desired_scene_size_updates(app):
    class SizeScene(QObject):
        scene_size_changed = Signal(int, int)

        def __init__(self):
            super().__init__()
            self.frames = []

        def set_avatar_frame(self, image):
            self.frames.append(image)

        def desired_scene_size(self):
            return 1035, 1536

    window = QWidget()
    window.language = "en"
    session = Session()
    sizes = []
    session.set_scene_size = lambda w, h: sizes.append((w, h))
    scene = SizeScene()
    binding = SceneBinding(window, scene, lambda: session, affinity_factory=lambda _h, _e: SimpleNamespace(applied=True))
    try:
        assert sizes == [(1035, 1536)]
        scene.scene_size_changed.emit(1200, 1780)
        assert sizes == [(1035, 1536), (1200, 1780)]
    finally:
        binding.close()
        window.close()
    scene.scene_size_changed.emit(800, 1100)
    assert sizes == [(1035, 1536), (1200, 1780)]
