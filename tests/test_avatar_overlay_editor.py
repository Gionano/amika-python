"""Edit gestures and proportional bounds on a Qt overlay fixture."""

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

from amika.avatar.overlay_editor import EditableOverlay, resize_bounds


def test_resize_uses_reference_ratio_and_allows_edge_crossing():
    origin = (-950, 90, 420, 640)
    area = (-1200, 40, 1200, 900)
    assert resize_bounds(origin, 63, 96, 1, 1, area) == (-950, 90, 483, 736)
    assert resize_bounds(origin, -63, -96, -1, -1, area) == (-1013, -6, 483, 736)
    assert resize_bounds(origin, -350, 0, 1, 0, area)[2:] == (260, 396)
    assert resize_bounds(origin, 1000, 1000, 1, 1, area) == (-950, 90, 590, 899)


def _gesture(window, point, delta):
    local = QPointF(*point)
    initial = QPointF(window.mapToGlobal(local.toPoint()))
    moved = initial + QPointF(*delta)
    left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
    events = ((window.mousePressEvent, QEvent.Type.MouseButtonPress, initial, left, left),
              (window.mouseMoveEvent, QEvent.Type.MouseMove, moved, none, left),
              (window.mouseReleaseEvent, QEvent.Type.MouseButtonRelease, moved, left, none))
    for handler, kind, global_position, button, buttons in events:
        handler(QMouseEvent(kind, local, local, global_position, button, buttons,
                            Qt.KeyboardModifier.NoModifier))


def test_edit_mode_gates_gestures_and_emits_completed_bounds_once():
    app = QApplication.instance() or QApplication([])
    window = EditableOverlay()
    window.setGeometry(65, 80, 420, 640)
    window._work_area = lambda point=None: (0, 0, 1200, 900)
    saved = []
    window.drag_finished.connect(lambda: saved.append(window._bounds()))
    try:
        _gesture(window, (200, 21), (70, 28))
        assert not saved and window._bounds() == (65, 80, 420, 640)
        window.set_edit_mode(True)
        _gesture(window, (200, 21), (70, 28))
        _gesture(window, (415, 635), (42, 64))
        assert saved == [(135, 108, 420, 640), (135, 108, 462, 704)]
        # Dragging past screen edges stays where dropped (no snap-back).
        _gesture(window, (200, 200), (-300, 400))
        assert saved[-1] == (-165, 508, 462, 704)
        window.set_edit_mode(False)
        _gesture(window, (200, 21), (70, 28))
        assert len(saved) == 3
        window.reset_bounds()
        assert saved[-1] == (764, 244, 420, 640)
    finally:
        window.close()
        app.processEvents()
