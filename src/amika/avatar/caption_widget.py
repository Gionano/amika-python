"""Plain, mouse-transparent caption within the owned layered avatar window."""

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontMetrics, QTextLayout, QTextOption
from PySide6.QtWidgets import QLabel

from .caption_text import CAPTION_TIMEOUT_MS


class OverlayCaption(QLabel):
    def __init__(self, parent):
        super().__init__(parent)
        self._content = ''
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMargin(7)
        self.setStyleSheet('QLabel { background-color: rgba(23, 19, 36, 235); color: white; border-radius: 7px; }')
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(lambda: self.set_caption(''))
        self.hide()

    def set_caption(self, text):
        self._content = text
        if not text:
            self._timer.stop()
            self.clear()
            self.hide()
            return
        self.place()
        self.show()
        self.raise_()
        self._timer.start(CAPTION_TIMEOUT_MS)

    def place(self):
        if not self._content:
            return
        parent = self.parentWidget()
        width = max(1, parent.width() - 16)
        spacing = QFontMetrics(self.font()).lineSpacing()
        rows = max(1, min(3, (parent.height() - 27) // max(1, spacing)))
        # Qt wraps using UTF-16 offsets so a non-BMP character cannot put the
        # line boundary at a different offset from Python's code-point index.
        encoded = self._content.encode('utf-16-le')
        layout = QTextLayout(self._content, self.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        positions = []
        layout.beginLayout()
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, width - 16))
            positions.append((line.textStart(), line.textLength()))
        layout.endLayout()
        lines = [encoded[start * 2:(start + length) * 2].decode('utf-16-le').strip()
                 for start, length in positions[-rows:]]
        self.setText('\n'.join(lines))
        height = len(lines) * spacing + 16
        self.setGeometry(8, max(0, parent.height() - height - 12), width, height)
