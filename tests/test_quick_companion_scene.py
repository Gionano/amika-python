import os
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPointF, QSizeF, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtWidgets import QApplication

from amika.avatar.scene_frames import SCENE_FRAME_INTERVAL_NS
from amika.ui import quick_companion_scene as quick_scene


@pytest.fixture(scope='module')
def app():
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    return QApplication.instance() or QApplication([])


def test_drag_clamps_center_and_keeps_relative_position_on_resize(app):
    parent = QQuickItem()
    parent.setSize(QSizeF(600, 440))
    item = quick_scene._AvatarItem(parent, None)
    item.resize_to_parent()
    initial = item.position()
    assert initial.x() + item.width() / 2 == pytest.approx(300)
    assert initial.y() == pytest.approx(11)

    item.set_draggable(True)
    item.mousePressEvent(SimpleNamespace(position=lambda: QPointF(90, 90), accept=lambda: None))
    item.mouseMoveEvent(SimpleNamespace(position=lambda: QPointF(1400, 50), accept=lambda: None))
    item.mouseReleaseEvent(SimpleNamespace(accept=lambda: None))
    assert item.cursor().shape() == Qt.CursorShape.OpenHandCursor
    assert item.x() + item.width() / 2 == pytest.approx(600)
    previous_center_ratio = (item.y() + item.height() / 2) / parent.height()

    parent.setSize(QSizeF(740, 590))
    item.resize_to_parent()
    assert item.x() + item.width() / 2 == pytest.approx(740)
    assert (item.y() + item.height() / 2) / parent.height() == pytest.approx(previous_center_ratio)

    reopened = quick_scene._AvatarItem(parent, None)
    reopened.resize_to_parent()
    assert reopened.x() + reopened.width() / 2 == pytest.approx(370)
    assert reopened.y() == pytest.approx(14.75)


def test_scene_timer_ignores_early_callbacks_and_skips_missed_frames(monkeypatch):
    now = 1_000_000_000
    monkeypatch.setattr(quick_scene, 'monotonic_ns', lambda: now)
    requests, delays = [], []
    pane = SimpleNamespace(
        _active=True, _deadline_ns=None, isVisible=lambda: True,
        window=lambda: SimpleNamespace(isMinimized=lambda: False),
        _avatar_item=SimpleNamespace(frame_request=0, update=lambda: requests.append(now)),
        _frame_timer=SimpleNamespace(start=delays.append),
    )
    tick = quick_scene.QuickCompanionScene._tick
    tick(pane)
    first_deadline = pane._deadline_ns
    assert first_deadline == now + SCENE_FRAME_INTERVAL_NS

    now = first_deadline - 1000
    tick(pane)
    assert pane._avatar_item.frame_request == 1
    assert delays[-1] == 1

    now = first_deadline + 4 * SCENE_FRAME_INTERVAL_NS
    tick(pane)
    assert len(requests) == pane._avatar_item.frame_request == 2
    assert pane._deadline_ns == now + SCENE_FRAME_INTERVAL_NS
