"""Native companion chat sidebar and its message, keyboard and scrolling behavior."""

import math

from PySide6.QtCore import QPointF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QGuiApplication, QIcon, QPainter, QPen, QPixmap,
                           QPolygonF, QTextCursor, QTextOption)
from PySide6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton,
    QScrollArea, QSizePolicy, QStackedWidget, QTextEdit, QToolButton, QVBoxLayout, QWidget)


SIDEBAR_STYLE = """
QWidget#chatSidebar, QWidget#transcriptContent, QWidget#chatEmpty,
QScrollArea, QWidget#sectionContent {
    background-color: #F7F4FC; color: #30283D; border: none;
}
QLabel, QCheckBox { background-color: transparent; color: #30283D; }
QLabel#chatTitle { font-size: 20px; font-weight: 650; }
QLabel#micState, QLabel#author, QLabel#inputHelp { color: #6F637D; font-size: 11px; }
QLabel#author { font-weight: 600; }
QLabel#emptyTitle { font-size: 18px; font-weight: 600; }
QLabel#emptyHint, QWidget#sectionContent QLabel { color: #6F637D; font-size: 13px; }
QFrame#assistantBubble { background-color: #FFFFFF; border-radius: 14px;
    border-bottom-left-radius: 4px; }
QFrame#userBubble { background-color: #F0EAF8; border-radius: 14px;
    border-bottom-right-radius: 4px; }
QTextEdit#bubbleText {
    color: #30283D; background: transparent; border: none; padding: 0;
    font-size: 14px; selection-background-color: #DED2F7; selection-color: #30283D;
}
QPushButton, QToolButton#settingsGear {
    background-color: #FFFFFF; color: #6D4BC3; border: 1px solid #DDD3EA;
    border-radius: 10px; padding: 5px 11px; min-height: 22px;
}
QPushButton:hover, QToolButton#settingsGear:hover { background-color: #F0EAF8; border-color: #6D4BC3; }
QPushButton:focus, QToolButton:focus, QCheckBox:focus { border: 2px solid #6D4BC3; }
QPushButton#shareScreen[sharing="true"] { color: #205F71; background-color: #E6F3F6; border-color: #77A5B1; }
QPushButton#shareScreen, QPushButton#sendMessage, QPushButton#stopMessage {
    min-height: 30px; padding: 6px 9px;
}
QPushButton#sendMessage, QPushButton#stopMessage {
    background-color: #6D4BC3; color: #FFFFFF; border: 1px solid #6D4BC3; font-weight: 600;
}
QPushButton#sendMessage:hover, QPushButton#stopMessage:hover { background-color: #5936AC; }
QPushButton#sendMessage:focus, QPushButton#stopMessage:focus { border: 2px solid #30283D; }
QPushButton:disabled, QPushButton#sendMessage:disabled, QToolButton#settingsGear:disabled {
    color: #6F637D; background-color: #F0EAF8; border: 1px solid #DDD3EA;
}
QToolButton#foldButton { color: #6F637D; background: transparent; border: 1px solid transparent;
    border-radius: 5px; padding: 2px 4px; font-size: 12px; }
QToolButton#foldButton:hover { background-color: #F0EAF8; }
QToolButton#foldButton:focus { border-color: #6D4BC3; }
QFrame#chatDivider { background-color: #DDD3EA; border: 0; }
QPlainTextEdit#messageInput { background-color: #FFFFFF; color: #30283D;
    placeholder-text-color: #6F637D; border: 1px solid #DDD3EA; border-radius: 12px;
    padding: 5px 7px; font-size: 14px; selection-background-color: #DED2F7; selection-color: #30283D; }
QPlainTextEdit#messageInput:focus { border-color: #6D4BC3; }
QLabel#chatAlert { color: #782644; background-color: #FCEEF1; padding: 6px 9px; border-radius: 8px; }
QScrollBar:vertical { background: transparent; width: 7px; margin: 1px; }
QScrollBar::handle:vertical { background-color: #B5A1D6; min-height: 22px; border-radius: 3px; }
"""


def _icon(kind):
    """Draw the reference's small outlined crystal and settings glyphs at high DPI."""
    pixmap = QPixmap(72, 72)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.scale(3, 3)
    painter.setPen(QPen(QColor("#6D4BC3"), 1.7, Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    if kind == 'crystal':
        points = [(12, 2), (20, 9), (12, 22), (4, 9)]
        painter.drawPolygon(QPolygonF([QPointF(*point) for point in points]))
        painter.drawLine(4, 9, 20, 9)
        painter.drawPolyline(QPolygonF([QPointF(*point) for point in
            ((12, 2), (9, 9), (12, 22), (15, 9), (12, 2))]))
    else:
        points = [(9, 3), (15, 3), (16, 6), (19, 7), (21, 12), (19, 17),
                  (16, 18), (15, 21), (9, 21), (8, 18), (5, 17), (3, 12), (5, 7), (8, 6)]
        painter.drawPolygon(QPolygonF([QPointF(*point) for point in points]))
        painter.drawEllipse(QPointF(12, 12), 3, 3)
    painter.end()
    pixmap.setDevicePixelRatio(3)
    return QIcon(pixmap)


class MessageComposer(QPlainTextEdit):
    submitted = Signal()

    def __init__(self):
        super().__init__()
        self.setObjectName("messageInput")
        self.setTabChangesFocus(True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(64)
        self._preedit = False
        self.document().documentLayout().documentSizeChanged.connect(self._fit_height)

    def _fit_height(self, _size):
        # QPlainTextDocumentLayout measures document height in blocks, not pixels.
        lines = max(1, self.document().lineCount())
        height = lines * self.fontMetrics().lineSpacing() + 20
        self.setFixedHeight(max(64, min(140, height)))

    def inputMethodEvent(self, event):
        self._preedit = bool(event.preeditString())
        super().inputMethodEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._preedit = False

    def keyPressEvent(self, event):
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if enter and self._preedit:
            QGuiApplication.inputMethod().commit()
            event.accept()
            return
        if enter and event.modifiers() in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.KeypadModifier):
            if not event.isAutoRepeat() and self.toPlainText().strip():
                self.submitted.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _MessageText(QTextEdit):
    def wheelEvent(self, event):
        # The transcript owns vertical scrolling even when the pointer is over a reply.
        event.ignore()


class MessageBubble(QFrame):
    changed = Signal()

    def __init__(self, speaker, text, *, user):
        super().__init__()
        self.user = user
        self.reply_events = ()
        self._available_width = 200
        self.setObjectName('userBubble' if user else 'assistantBubble')
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 9, 12, 10)
        layout.setSpacing(3)
        self.speaker = QLabel(speaker)
        self.speaker.setObjectName('author')
        self.speaker.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.speaker)
        self.body = _MessageText()
        self.body.setObjectName('bubbleText')
        self.body.setAccessibleName(speaker)
        self.body.setReadOnly(True)
        self.body.setAcceptRichText(False)
        self.body.setUndoRedoEnabled(False)
        self.body.setTabChangesFocus(True)
        self.body.setFrameShape(QFrame.Shape.NoFrame)
        self.body.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.body.setLineWrapMode(QTextEdit.LineWrapMode.FixedPixelWidth)
        self.body.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.body.document().setDocumentMargin(0)
        self.body.setPlainText(text)
        layout.addWidget(self.body)

    def fit(self, available):
        self._available_width = max(32, available)
        inner = self._available_width - 24
        self.body.setLineWrapColumnOrWidth(inner)
        document = self.body.document()
        width = min(inner, max(self.speaker.sizeHint().width(), math.ceil(document.idealWidth())))
        self.setFixedWidth(width + 24)
        self.body.setLineWrapColumnOrWidth(width)
        self.body.setFixedHeight(max(self.body.fontMetrics().height(), math.ceil(document.size().height())))

    def append(self, delta):
        # A separate cursor preserves a reader's selection while a reply streams.
        cursor = QTextCursor(self.body.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(delta)
        self.fit(self._available_width)
        self.changed.emit()


class Transcript(QScrollArea):
    unread = Signal(bool)

    def __init__(self):
        super().__init__()
        self.setObjectName('chatLog')
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        content = QWidget()
        content.setObjectName('transcriptContent')
        self.rows = QVBoxLayout(content)
        self.rows.setContentsMargins(2, 7, 2, 8)
        self.rows.setSpacing(12)
        self.rows.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.setWidget(content)
        self._following = True
        self.verticalScrollBar().valueChanged.connect(self._position)
        self.verticalScrollBar().rangeChanged.connect(self._range)

    def _range(self, _minimum, maximum):
        if self._following:
            self.verticalScrollBar().setValue(maximum)

    def _position(self, value):
        self._following = self.verticalScrollBar().maximum() - value <= 48
        if self._following:
            self.unread.emit(False)

    def jump_to_latest(self):
        self._following = True
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())
        self.unread.emit(False)

    def _changed(self):
        if not self._following:
            self.unread.emit(True)

    def add_message(self, bubble):
        alignment = Qt.AlignmentFlag.AlignRight if bubble.user else Qt.AlignmentFlag.AlignLeft
        self.rows.addWidget(bubble, 0, alignment)
        bubble.ensurePolished()
        bubble.fit(self.viewport().width() - 4)
        bubble.changed.connect(self._changed)
        self._changed()

    def remove_message(self, bubble):
        self.rows.removeWidget(bubble)
        bubble.hide()
        bubble.deleteLater()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'rows'):
            for i in range(self.rows.count()):
                self.rows.itemAt(i).widget().fit(self.viewport().width() - 4)


class _Fold:
    def __init__(self, widgets):
        self.button = QToolButton()
        self.button.setObjectName('foldButton')
        self.button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.button.setCheckable(True)
        self.button.setArrowType(Qt.ArrowType.RightArrow)
        self.panel = QScrollArea()
        self.panel.setWidgetResizable(True)
        self.panel.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.panel.setFrameShape(QFrame.Shape.NoFrame)
        self.panel.setMinimumHeight(0)
        self.panel.setMaximumHeight(160)
        content = QWidget()
        content.setObjectName('sectionContent')
        layout = QVBoxLayout(content)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(2, 2, 8, 4)
        layout.setSpacing(5)
        for widget in widgets:
            layout.addWidget(widget)
        self.panel.setWidget(content)
        self.panel.hide()
        self.button.toggled.connect(self._toggle)

    def _toggle(self, expanded):
        self.button.setArrowType(Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow)
        self.panel.setVisible(expanded)


class ChatSidebar(QWidget):
    def __init__(self, chat):
        super().__init__(chat)
        self.setObjectName('chatSidebar')
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(SIDEBAR_STYLE)
        self.chat = chat
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(8)
        header = QHBoxLayout()
        header.setSpacing(7)
        crystal = QLabel()
        crystal.setPixmap(_icon('crystal').pixmap(QSize(24, 24)))
        title = QLabel('Amika')
        title.setObjectName('chatTitle')
        self.mic_dot = QLabel('●')
        self.mic = QLabel()
        self.mic.setObjectName('micState')
        header.addWidget(crystal)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.mic_dot)
        header.addWidget(self.mic)
        layout.addLayout(header)

        actions = QHBoxLayout()
        self.share = QPushButton()
        self.share.setObjectName('shareScreen')
        self.share.setMinimumHeight(40)
        self.share.clicked.connect(self._open_vision)
        actions.addWidget(self.share, 1)
        chat.settings_button.setObjectName('settingsGear')
        chat.settings_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        chat.settings_button.setIcon(_icon('settings'))
        chat.settings_button.setIconSize(QSize(23, 23))
        chat.settings_button.setFixedSize(42, 42)
        actions.addWidget(chat.settings_button)
        layout.addLayout(actions)
        self.alert = QLabel()
        self.alert.setObjectName('chatAlert')
        self.alert.setWordWrap(True)
        self.alert.setTextFormat(Qt.TextFormat.PlainText)
        self.alert.hide()
        layout.addWidget(self.alert)

        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        empty = QWidget()
        empty.setObjectName('chatEmpty')
        empty_layout = QVBoxLayout(empty)
        empty_layout.setContentsMargins(0, 0, 0, 0)
        empty_layout.setSpacing(4)
        empty_layout.addStretch()
        self.empty_title, self.empty_hint = QLabel(), QLabel()
        for widget, name in ((self.empty_title, 'emptyTitle'), (self.empty_hint, 'emptyHint')):
            widget.setObjectName(name)
            widget.setAlignment(Qt.AlignmentFlag.AlignCenter)
            widget.setWordWrap(True)
            empty_layout.addWidget(widget)
        empty_layout.addStretch()
        self.pages.addWidget(empty)
        self.log = Transcript()
        self.pages.addWidget(self.log)
        layout.addWidget(self.pages, 1)
        self.new_messages = QPushButton()
        self.new_messages.clicked.connect(self.log.jump_to_latest)
        self.log.unread.connect(self.new_messages.setVisible)
        self.new_messages.hide()
        layout.addWidget(self.new_messages, 0, Qt.AlignmentFlag.AlignHCenter)

        divider = QFrame()
        divider.setObjectName('chatDivider')
        divider.setFixedHeight(1)
        layout.addWidget(divider)
        self.background_button = QPushButton()
        self.background_button.clicked.connect(chat.scene.choose_background)
        self.activity = _Fold((chat.status, chat.voice_input.status, chat.hearing.status,
            chat.automation.status, chat.vision_commentary.status, chat.memory.status, chat.pap.status))
        self.controls = _Fold((chat.voice_checkbox, chat.voice_input.checkbox, chat.voice_input.button,
            chat.hearing.checkbox, chat.automation.checkbox, chat.vision_commentary.checkbox,
            chat.vision.button, chat.memory.checkbox, chat.memory.button, chat.memory.recover_button,
            chat.pap.checkbox, chat.pap.button, self.background_button, chat.clear_button))
        fold_row = QHBoxLayout()
        fold_row.addWidget(self.activity.button)
        fold_row.addStretch()
        fold_row.addWidget(self.controls.button)
        layout.addLayout(fold_row)
        layout.addWidget(self.activity.panel)
        layout.addWidget(self.controls.panel)
        self.activity.button.toggled.connect(lambda on: self.controls.button.setChecked(False) if on else None)
        self.controls.button.toggled.connect(lambda on: self.activity.button.setChecked(False) if on else None)

        compose = QHBoxLayout()
        compose.setSpacing(7)
        compose.addWidget(chat.input, 1)
        for button, name in ((chat.send_button, 'sendMessage'), (chat.stop_button, 'stopMessage')):
            button.setObjectName(name)
            button.setMinimumHeight(42)
            compose.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
        layout.addLayout(compose)
        self.help = QLabel()
        self.help.setObjectName('inputHelp')
        self.help.setWordWrap(True)
        layout.addWidget(self.help)
        self._indicator = None
        self.set_language(chat.language)

    def _open_vision(self):
        for monitor in reversed(self.chat.vision.monitors):
            if not monitor.closed:
                if monitor.isMinimized():
                    monitor.showNormal()
                monitor.raise_()
                monitor.activateWindow()
                return
        self.chat.vision.button.click()

    def set_language(self, language):
        english = language == 'en'
        self.empty_title.setText('Say hi to Amika.' if english else 'Sapa Amika.')
        self.empty_hint.setText('Speak or type to get started.' if english else 'Bicara atau ketik untuk memulai.')
        self.log.setAccessibleName('Conversation' if english else 'Percakapan')
        self.new_messages.setText('New messages' if english else 'Pesan baru')
        self.controls.button.setText('Controls' if english else 'Kontrol')
        self.activity.button.setText('Activity' if english else 'Aktivitas')
        self.help.setText('Enter to send · Shift+Enter for a new line' if english
                          else 'Enter untuk kirim · Shift+Enter untuk baris baru')
        self.background_button.setText('Choose scene background…' if english else 'Pilih latar adegan…')
        self.chat.settings_button.setAccessibleName(self.chat.settings_button.text())
        self.chat.settings_button.setToolTip(self.chat.settings_button.text())
        self.share.setToolTip('Open Vision monitor' if english else 'Buka monitor penglihatan')
        self.share.setAccessibleDescription(self.share.toolTip())
        self.chat.input.setAccessibleName('Message for Amika' if english else 'Pesan untuk Amika')
        self.chat.input.setAccessibleDescription(self.help.text())
        self._indicator = None
        self.update_state()

    def update_state(self):
        chat = self.chat
        english = chat.language == 'en'
        voice, hearing = chat.voice_input, chat.hearing
        if chat.microphone_muted:
            state = ('Mic muted', 'Mik dibisukan', '#6F637D')
        elif hearing.failed or hearing.halted or voice.halted:
            state = ('Mic unavailable', 'Mik bermasalah', '#A0344C')
        elif not chat.speech.settled:
            state = ('Speaking', 'Berbicara', '#24798E')
        elif voice._job and voice._job['stage'] == 'stt':
            state = ('Transcribing', 'Mentranskripsi', '#95630E')
        elif (voice._job and voice._job['stage'] == 'capture') or hearing.busy:
            state = ('Recording', 'Merekam', '#BE344F')
        elif hearing.listening:
            state = ('Listening', 'Mendengarkan', '#247C56')
        elif voice.enabled:
            state = ('Mic ready', 'Mik siap', '#247C56')
        else:
            state = ('Mic off', 'Mik nonaktif', '#6F637D')
        if state != self._indicator:
            self._indicator = state
            self.mic.setText(state[0 if english else 1])
            self.mic_dot.setStyleSheet(f'color: {state[2]};')
        self._update_vision()

    def _update_vision(self):
        vision = self.chat.vision
        session = vision.session
        screen = session is not None and session.source_is_live('screen')
        camera = session is not None and session.source_is_live('webcam')
        english = self.chat.language == 'en'
        if screen and camera:
            label = 'Screen active\nCamera active' if english else 'Layar aktif\nKamera aktif'
        elif screen:
            label = 'Screen active' if english else 'Layar aktif'
        elif camera:
            label = 'Camera active' if english else 'Kamera aktif'
        elif vision._allowed_sources == {'webcam'}:
            label = 'Camera' if english else 'Kamera'
        else:
            label = 'Share screen' if english else 'Bagikan layar'
        if self.share.text() != label:
            self.share.setText(label)
            self.share.setAccessibleName(label.replace('\n', ', '))
            self.share.setProperty('sharing', screen or camera)
            self.share.style().unpolish(self.share)
            self.share.style().polish(self.share)
        self.share.setEnabled(vision.button.isEnabled() and bool(vision._allowed_sources))

    def show_error(self, text):
        if self.alert.text() != text:
            self.alert.setText(text)
            self.alert.setVisible(bool(text))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'help'):
            short = self.height() < 500
            self.layout().setContentsMargins(12 if short else 16, 8 if short else 16,
                                            12 if short else 16, 8 if short else 12)
            self.layout().setSpacing(4 if short else 8)
            for fold in (self.activity, self.controls):
                fold.panel.setMaximumHeight(max(52, min(190, self.height() // 4)))
            self.help.setVisible(not short)
