"""Reusable, keyboard-operable controls for Amika's native preferences."""

from functools import lru_cache

from PySide6.QtCore import QEasingCurve, QRect, QRectF, QSize, Qt, QVariantAnimation
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QFormLayout, QFrame,
                              QHBoxLayout, QLabel, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from .preferences_theme import DARK, LIGHT


# Paths use a 24-unit grid. Qt renders a fresh pixmap for each supported pixel ratio.
_PATHS = {
    'language': 'M3 6h18M3 18h18M7 3v6m10 6v6M12 12h9M3 12h4M9 9v6',
    'providers': 'M4 7h16v13H4zM8 7V4h8v3M8 12h.1M12 12h.1M16 12h.1M8 16h8',
    'personality': 'M12 20 4 12C-1 5 7 1 12 7C17 1 25 5 20 12Z',
    'voice': 'M3 10v4m4-8v12m5-15v18m5-14v10m4-7v4',
    'hearing': 'M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0m-7 7v3m-3 0h6',
    'memory': 'M6 4h14v16H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2M4 17h16M9 4v13m3-9h5',
    'vision': 'M2 12Q12-3 22 12Q12 27 2 12ZM15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0',
    'pap': 'M3 4h18v16H3zM3 17l5-5 4 4 4-5 5 6M10 8a1.5 1.5 0 1 1-3 0a1.5 1.5 0 0 1 3 0',
    'engines': 'M6 6h12v12H6zM9 3v3m6-3v3M9 18v3m6-3v3M3 9h3m-3 6h3m12-6h3m-3 6h3M10 10h4v4h-4z',
    'avatar': 'M16 8a4 4 0 1 1-8 0a4 4 0 1 1 8 0M4 21a8 7 0 0 1 16 0',
    'privacy': 'M12 3 4 6v5q0 6 8 10 8-4 8-10V6zM9 12l2 2 4-5',
    'desktop': 'M3 4h18v13H3zM8 21h8m-4-4v4',
    'updates': 'M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v9m-3-3 3 3 3-3',
    'update_close': 'M6 6l12 12M6 18L18 6',
    'about': 'M21 12a9 9 0 1 1-18 0a9 9 0 1 1 18 0M12 11v5m0-9v.4',
    'search': 'M17 10a7 7 0 1 1-14 0a7 7 0 1 1 14 0M15 15l6 6',
    'folder': 'M3 6q0-2 2-2h5l3 3h6q2 0 2 2v9q0 2-2 2H5q-2 0-2-2zM3 10h18',
    'right': 'M9 5l7 7-7 7', 'down': 'M5 9l7 7 7-7',
    'check': 'M4 12l5 5 11-11', 'download': 'M12 3v12m-5-5 5 5 5-5M4 16v4h16v-4',
    'sun': 'M17 12a5 5 0 1 1-10 0a5 5 0 1 1 10 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l1 1m14 14 1 1M4 20l1-1M19 5l1-1',
    'moon': 'M20 15A9 9 0 0 1 9 4a9 9 0 1 0 11 11Z',
    'sdcpp': 'M14 2 4 14h7l-1 8 10-12h-7Z',
    'comfyui': 'M12 3 2 8l10 5 10-5zM2 12l10 5 10-5M2 16l10 5 10-5',
    'bge': 'M4 6a8 3 0 0 1 16 0a8 3 0 0 1-16 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0',
}


@lru_cache(maxsize=100)
def vector_icon(name, color='#8B5CF6', size=18):
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
           f'stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
           f'<path d="{_PATHS[name]}"/></svg>')
    renderer = QSvgRenderer(svg.encode('ascii'))
    result = QIcon()
    for scale in (1, 1.25, 1.5, 2, 3):
        pixels = round(size * scale)
        pixmap = QPixmap(pixels, pixels)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            renderer.render(painter)
        pixmap.setDevicePixelRatio(scale)
        result.addPixmap(pixmap)
    return result


def label(text='', role='subtle', *, wrap=True):
    widget = QLabel()
    widget.setProperty('role', role)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setWordWrap(wrap)
    widget.setText(text)
    return widget


def role(widget, name):
    if widget.property('role') != name:
        widget.setProperty('role', name)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


def form_layout(parent=None):
    form = QFormLayout(parent)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    form.setVerticalSpacing(10)
    form.setHorizontalSpacing(16)
    return form


def prepare_page(widget):
    layout = widget.layout()
    layout.setContentsMargins(0, 0, 8, 8)
    layout.setSpacing(12)
    for combo in widget.findChildren(QComboBox):
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(10)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)


class PreferenceCombo(QComboBox):
    """Reserve the same chevron in native, high-DPI and offscreen Qt styles."""

    def paintEvent(self, event):
        super().paintEvent(event)
        colors = DARK if self.window().property('darkTheme') else LIGHT
        with QPainter(self) as painter:
            if not self.isEnabled():
                painter.setOpacity(.55)
            vector_icon('down', colors.muted, 14).paint(
                painter, self.width() - 23, (self.height() - 14) // 2, 14, 14)


class Card(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty('card', True)
        self.body = QVBoxLayout(self)
        self.body.setSpacing(8)
        self.body.setContentsMargins(16, 14, 16, 14)


class Disclosure(QWidget):
    """Keep hidden controls alive, including their unsaved draft values."""

    def __init__(self, title, parent=None, *, expanded=False):
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.toggle = QPushButton(title)
        self.toggle.setAutoDefault(False)
        self.toggle.setProperty('variant', 'disclosure')
        self.toggle.setCheckable(True)
        self.toggle.setIconSize(QSize(14, 14))
        self.content = QWidget()
        self.body = QVBoxLayout(self.content)
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(8)
        box.addWidget(self.toggle)
        box.addWidget(self.content)
        self.toggle.toggled.connect(self._expand)
        self.toggle.setChecked(expanded)
        self._expand(expanded)

    def _expand(self, opened):
        self.toggle.setIcon(vector_icon('down' if opened else 'right', size=14))
        self.content.setVisible(opened)


class Segments(QFrame):
    """A single-select button group backed by a form's existing choice model."""

    def __init__(self, choice, names, parent=None):
        super().__init__(parent)
        self.setObjectName('segmentTrack')
        self.choice = choice
        choice.setParent(self)
        choice.hide()
        self.group = QButtonGroup(self)
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(2)
        for index, name in enumerate(names):
            button = QPushButton(name)
            button.setAutoDefault(False)
            button.setCheckable(True)
            button.setObjectName('choose_' + str(choice.itemData(index)))
            button.setProperty('variant', 'segment')
            self.group.addButton(button, index)
            row.addWidget(button, 1)
        self.group.idClicked.connect(choice.setCurrentIndex)
        choice.currentIndexChanged.connect(self.sync)
        self.sync()

    def sync(self, *_):
        button = self.group.button(self.choice.currentIndex())
        if button is not None:
            button.setChecked(True)

    def translate(self, names):
        for index, name in enumerate(names):
            self.group.button(index).setText(name)


class PreferenceSwitch(QCheckBox):
    """A native checkbox with a sliding indicator, full-row hit area and focus ring."""

    def __init__(self, text='', parent=None):
        super().__init__(text, parent)
        self.position = 0.0
        self.motion = QVariantAnimation(self)
        self.motion.setDuration(170)
        self.motion.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.motion.valueChanged.connect(self._frame)
        self.toggled.connect(self._toggled)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def _frame(self, position):
        self.position = float(position)
        self.update()

    def _toggled(self, checked):
        self.motion.stop()
        if not self.isVisible():
            self._frame(float(checked))
            return
        self.motion.setStartValue(self.position)
        self.motion.setEndValue(float(checked))
        self.motion.start()

    def sizeHint(self):
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 64,
                     max(32, self.fontMetrics().height() + 10))

    def minimumSizeHint(self):
        return QSize(120, self.sizeHint().height())

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        text = self.fontMetrics().boundingRect(0, 0, max(36, width - 64), 1000,
                                               Qt.TextFlag.TextWordWrap, self.text())
        return max(32, text.height() + 10)

    def hitButton(self, point):
        return self.rect().contains(point)

    def paintEvent(self, event):
        theme = DARK if self.window().property('darkTheme') else LIGHT
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if not self.isEnabled():
                p.setOpacity(.55)
            y = (self.height() - 20) / 2
            x = self.width() - 42
            p.setPen(QColor(theme.ink))
            p.drawText(QRect(4, 0, max(1, x - 16), self.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap, self.text())
            enabled = self.isChecked()
            track = theme.accent if enabled else theme.muted
            p.setPen(QPen(QColor(track), 1.4))
            p.setBrush(QColor(track if enabled else theme.field))
            p.drawRoundedRect(QRectF(x, y, 38, 20), 10, 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor('#FFFFFF' if enabled else theme.muted))
            position = self.position if self.motion.state() == QVariantAnimation.State.Running else float(enabled)
            p.drawEllipse(QRectF(x + 4 + 18 * position, y + 4, 12, 12))
            if self.hasFocus():
                p.setPen(QPen(QColor(theme.accent_text), 1.2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawRoundedRect(QRectF(x - 3, y - 3, 44, 26), 13, 13)
