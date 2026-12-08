"""Native caption layout uses plain text and owns a renewable expiry timer."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from amika.avatar.caption_text import admit_caption, caption_text
from amika.avatar.caption_widget import OverlayCaption


def test_caption_text_is_bounded_at_unicode_boundaries():
    assert caption_text('  <b>Hello</b>\n\0world  ') == '<b>Hello</b> world'
    text = caption_text('🐈' * 700)
    assert admit_caption(text) == '…' + '🐈' * 383
    with pytest.raises(ValueError):
        admit_caption('\ud800')


def test_caption_wraps_to_latest_lines_and_expires():
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.resize(136, 98)
    label = OverlayCaption(parent)
    try:
        label.set_caption(('old word 🐈 ' * 20) + '<b>latest</b>')
        assert not label.isHidden() and ''.join(label.text().splitlines()).endswith('<b>latest</b>')
        assert 1 <= len(label.text().splitlines()) <= 3
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert label.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        assert label._timer.interval() == 6500 and label._timer.isActive()
        label._timer.timeout.emit()
        assert label.isHidden() and label.text() == '' and not label._timer.isActive()
    finally:
        parent.close()
        app.processEvents()
