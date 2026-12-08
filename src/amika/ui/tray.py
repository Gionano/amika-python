"""Native notification-area commands for the active companion window."""

from concurrent.futures import ThreadPoolExecutor

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QPolygon
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon


def _tray_icon():
    """Draw the Amika crystal at native notification-area sizes."""
    icon = QIcon()
    for size in (16, 24, 32, 48):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 16, size / 16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor('#286eb4'))
        painter.drawEllipse(1, 1, 14, 14)
        painter.setBrush(QColor('#5fcdff'))
        painter.drawPolygon(QPolygon([QPoint(8, 1), QPoint(15, 8), QPoint(8, 15), QPoint(1, 8)]))
        painter.setBrush(QColor('#d2f5ff'))
        painter.drawPolygon(QPolygon([QPoint(8, 4), QPoint(12, 8), QPoint(8, 12), QPoint(4, 8)]))
        painter.end()
        icon.addPixmap(pixmap)
    return icon


def _active_avatar(session):
    if session is None or session.closed or session.is_suspended:
        return None
    return session.window


def avatar_hotkey_handlers(session):
    def toggle(command):
        window = _active_avatar(session())
        state = getattr(window, 'presentation', None)
        if state is None:
            return
        visible, click_through = state
        if command == 'visibility':
            window.set_presentation(visible=not visible, click_through=click_through)
        elif visible:
            window.set_presentation(visible=True, click_through=click_through, edit_mode=not window.edit_mode)

    return {'visibility': lambda: toggle('visibility'), 'edit': lambda: toggle('edit')}


def _action_label(name, shortcut):
    return f'{name}\t{shortcut}' if shortcut else name


class AvatarTrayActions:
    def __init__(self, menu, session, language, shortcut=lambda _: ''):
        self.menu, self.session, self.language = menu, session, language
        self.shortcut = shortcut
        self.visibility = menu.addAction('')
        self.edit = menu.addAction('')
        self.click_through = menu.addAction('')
        self.reset = menu.addAction('')
        self.visibility.setCheckable(True)
        self.edit.setCheckable(True)
        self.click_through.setCheckable(True)
        self.visibility.triggered.connect(self._set_visibility)
        self.edit.triggered.connect(self._set_edit)
        self.click_through.triggered.connect(self._set_click_through)
        self.reset.triggered.connect(self._reset_bounds)
        menu.aboutToShow.connect(self.refresh)
        self.refresh()

    def _window(self):
        return _active_avatar(self.session())

    def refresh(self):
        english = self.language() == 'en'
        self.menu.setTitle('Witch avatar' if english else 'Avatar Witch')
        self.visibility.setText(_action_label('Show Witch' if english else 'Tampilkan Witch',
                                              self.shortcut('visibility')))
        self.edit.setText(_action_label('Edit position and size' if english else 'Ubah posisi dan ukuran',
                                        self.shortcut('edit')))
        self.click_through.setText('Click-through' if english else 'Tembus klik')
        self.reset.setText('Reset position and size' if english else 'Atur ulang posisi dan ukuran')
        window = self._window()
        state = getattr(window, 'presentation', None)
        visible, click_through = state if state is not None else (False, False)
        available = state is not None and not window.presentation_pending
        editing = state is not None and window.edit_mode
        self.visibility.setEnabled(available)
        self.visibility.setChecked(visible)
        self.edit.setEnabled(available and visible)
        self.edit.setChecked(editing)
        self.click_through.setEnabled(available and visible and not editing)
        self.click_through.setChecked(click_through and not editing)
        self.reset.setEnabled(available and visible)

    def _set_visibility(self, visible):
        window = self._window()
        state = getattr(window, 'presentation', None)
        if state is not None:
            window.set_presentation(visible=visible, click_through=state[1])
        self.refresh()

    def _set_click_through(self, enabled):
        window = self._window()
        state = getattr(window, 'presentation', None)
        if state is not None and state[0] and not window.edit_mode:
            window.set_presentation(visible=True, click_through=enabled)
        self.refresh()

    def _set_edit(self, enabled):
        window = self._window()
        state = getattr(window, 'presentation', None)
        if state is not None and state[0]:
            window.set_presentation(visible=True, click_through=state[1], edit_mode=enabled)
        self.refresh()

    def _reset_bounds(self):
        window = self._window()
        state = getattr(window, 'presentation', None)
        if state is not None and state[0]:
            window.set_presentation(visible=True, click_through=state[1], reset_bounds=True)
        self.refresh()


def show_avatar_tray(app, session):
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return None
    tray = QSystemTrayIcon(_tray_icon(), app)
    tray.setToolTip('Amika')
    menu = QMenu()
    tray.avatar_actions = AvatarTrayActions(menu, lambda: session, lambda: 'en')
    menu.addSeparator()
    menu.addAction('Exit', app.quit)
    tray.setContextMenu(menu)
    tray.show()
    return tray


class StartupTrayAction:
    def __init__(self, menu, tray, startup):
        self.tray, self.startup = tray, startup
        self.action = menu.addAction('')
        self.action.setCheckable(True)
        self.action.triggered.connect(self._set_registered)
        menu.aboutToShow.connect(self._read)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='amika-startup')
        self._timer = QTimer(menu, interval=20)
        self._timer.timeout.connect(self._poll)
        self._future = None
        self._registered = None
        self._unavailable = False
        self._closed = False

    def refresh(self):
        english = self.tray.chat.language == 'en'
        label = 'Start with Windows' if english else 'Mulai bersama Windows'
        if self._unavailable:
            label += ' (unavailable)' if english else ' (tidak tersedia)'
        self.action.setText(label)
        self.action.setChecked(self._registered is True)
        self.action.setEnabled(not self._closed and not self.tray.chat._closing
                               and self._future is None and self._registered is not None)

    def _read(self):
        if not self._closed and self._future is None:
            self._start(self._read_registration)

    def _set_registered(self, enabled):
        if self.action.isEnabled():
            self._start(self._write_registration, enabled)

    def _read_registration(self):
        try:
            return self.startup.registered(), False
        except OSError:
            return None, False

    def _write_registration(self, enabled):
        try:
            registered = self.startup.set_registered(enabled)
            return registered, registered != enabled
        except OSError:
            return self._read_registration()[0], True

    def _start(self, operation, *args):
        self._future = self._executor.submit(operation, *args)
        self.refresh()
        self._timer.start()

    def _poll(self):
        if self._future is None or not self._future.done():
            return
        self._timer.stop()
        self._registered, update_failed = self._future.result()
        self._future = None
        self._unavailable = self._registered is None
        self.refresh()
        if update_failed:
            english = self.tray.chat.language == 'en'
            self.tray.showMessage('Amika', 'Could not update Windows startup.' if english
                                  else 'Pengaturan mulai bersama Windows gagal diubah.',
                                  QSystemTrayIcon.MessageIcon.Warning)

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        self._future = None
        self._executor.shutdown(wait=False)


class ChatTray(QSystemTrayIcon):
    def __init__(self, chat, avatar_session=None, windows_startup=None):
        super().__init__(_tray_icon(), chat)
        self.chat = chat
        self.setToolTip('Amika')
        menu = QMenu(chat)
        self.settings_action = menu.addAction(chat.settings_button.text())
        self.vision_action = menu.addAction(chat.vision.button.text())
        self.photo_action = menu.addAction(chat.pap.checkbox.text())
        self.microphone_action = menu.addAction('')
        self.microphone_action.setCheckable(True)
        self.microphone_action.triggered.connect(chat.set_microphone_muted)
        self.avatar_actions = None
        if avatar_session is not None:
            self.avatar_actions = AvatarTrayActions(menu.addMenu(''),
                lambda: None if chat._closing else avatar_session(), lambda: chat.language,
                chat.shortcut_label)
        menu.addSeparator()
        self.startup_action = (StartupTrayAction(menu, self, windows_startup)
                               if windows_startup is not None else None)
        self.exit_action = menu.addAction('Exit')
        self.exit_action.triggered.connect(self._request_exit)
        self._commands = ((self.settings_action, chat.settings_button),
                          (self.vision_action, chat.vision.button),
                          (self.photo_action, chat.pap.button))
        for action, button in self._commands:
            action.triggered.connect(button.click)
            button.installEventFilter(self)
        menu.aboutToShow.connect(self.refresh)
        self.setContextMenu(menu)
        self.refresh()
        self.show()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.EnabledChange:
            self.refresh()
        return super().eventFilter(watched, event)

    def refresh(self):
        chat = self.chat
        self.settings_action.setText(chat.settings_button.text())
        self.vision_action.setText(chat.vision.button.text())
        self.photo_action.setText(chat.pap.checkbox.text())
        self.microphone_action.setText(_action_label(
            'Mute microphone' if chat.language == 'en' else 'Bisukan mikrofon', chat.shortcut_label('microphone')))
        self.microphone_action.setEnabled(not chat._closing)
        self.microphone_action.setChecked(chat.microphone_muted)
        self.exit_action.setText('Exit' if chat.language == 'en' else 'Keluar')
        for action, button in self._commands:
            enabled = not chat._closing and button.isEnabled()
            if action is self.settings_action:
                enabled = enabled and chat._settings_load_runtime is None
            action.setEnabled(enabled)
        self.exit_action.setEnabled(not chat._closing)
        if self.avatar_actions is not None:
            self.avatar_actions.refresh()
        if self.startup_action is not None:
            self.startup_action.refresh()

    def _request_exit(self):
        if self.chat._closing:
            return
        owner = (self.chat.parentWidget() or self.chat).window()
        if owner.close():
            QApplication.quit()

    def close(self):
        if self.startup_action is not None:
            self.startup_action.close()
        self.refresh()
        self.hide()
        self.contextMenu().hide()
