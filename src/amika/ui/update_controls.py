"""Native update status, actions and notification shared by the desktop and Settings."""

from math import ceil

from PySide6.QtCore import QRect, Qt, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QProgressBar, QPushButton,
                               QScrollArea, QSizePolicy, QVBoxLayout, QWidget)

from amika import __version__
from amika.updates.service import Snapshot
from .preferences_controls import Card, PreferenceSwitch, label, role, vector_icon
from .preferences_theme import PreferencesTheme

_ACTIONS = {
    'check': ('Check for updates', 'Periksa pembaruan'),
    'notes': ("What's new", 'Yang baru'),
    'later': ('Later', 'Nanti'),
    'download': ('Update', 'Perbarui'),
    'pause': ('Pause', 'Jeda'),
    'resume': ('Resume', 'Lanjutkan'),
    'cancel': ('Cancel', 'Batalkan'),
    'retry': ('Retry', 'Coba lagi'),
    'install': ('Restart && Update', 'Mulai ulang && perbarui'),
}
_TITLES = {
    'loading': ('Starting updater…', 'Menyiapkan pembaruan…'),
    'idle': ('Check for a new version', 'Periksa versi baru'),
    'checking': ('Checking for updates…', 'Memeriksa pembaruan…'),
    'current': ('Amika is up to date', 'Amika sudah versi terbaru'),
    'confirmed': ('Amika was updated', 'Amika berhasil diperbarui'),
    'available': ('Amika update available', 'Pembaruan Amika tersedia'),
    'downloading': ('Downloading Amika', 'Mengunduh Amika'),
    'paused': ('Download paused', 'Unduhan dijeda'),
    'verifying': ('Verifying installer…', 'Memverifikasi penginstal…'),
    'ready': ('Ready to update', 'Siap diperbarui'),
    'preparing': ('Preparing to restart…', 'Menyiapkan mulai ulang…'),
    'restarting': ('Restarting Amika…', 'Memulai ulang Amika…'),
    'failed': ('Update interrupted', 'Pembaruan terhenti'),
    'disabled': ('Updates unavailable', 'Pembaruan tidak tersedia'),
}
_ERRORS = {
    'network': ('Connection failed. Check your network and retry.',
                'Koneksi gagal. Periksa jaringan lalu coba lagi.'),
    'signature': ('Could not verify this release. Try checking again later.',
                  'Rilis ini tidak dapat diverifikasi. Periksa lagi nanti.'),
    'manifest': ('This release is incompatible with Amika.', 'Rilis ini tidak kompatibel dengan Amika.'),
    'channel': ('This update channel is unavailable.', 'Saluran pembaruan ini tidak tersedia.'),
    'downgrade': ('An older release was rejected.', 'Rilis yang lebih lama ditolak.'),
    'integrity': ('The installer was damaged and removed. Download it again.',
                  'Penginstal rusak dan dihapus. Unduh lagi.'),
    'publisher': ('The Windows publisher could not be verified.', 'Penerbit Windows tidak dapat diverifikasi.'),
    'handoff': ('Run Amika Setup manually to repair the updater.',
                'Jalankan Amika Setup secara manual untuk memperbaiki pembaruan.'),
    'busy': ('Close the other Amika window and reopen Amika.',
             'Tutup jendela Amika lainnya lalu buka kembali Amika.'),
    'interrupted': ('The last installation did not finish. Retry or run Setup manually.',
                    'Instalasi sebelumnya belum selesai. Coba lagi atau jalankan Setup secara manual.'),
    'disk_full': ('Free up disk space, then retry.', 'Kosongkan ruang disk, lalu coba lagi.'),
    'disabled': ('Updates run in the installed Windows app.', 'Pembaruan tersedia di aplikasi Windows terinstal.'),
    'storage': ('Cannot use the update folder. Check free space and permissions.',
                'Folder pembaruan tidak tersedia. Periksa ruang disk dan izin.'),
}


def _mb(size):
    return f'{size / 1_000_000:.1f} MB'


def _error(view, en):
    if view.error in ('space', 'install_space'):
        size = _mb(view.required)
        drive = ('installation' if view.error == 'install_space' else 'download') if en else (
            'instalasi' if view.error == 'install_space' else 'unduhan')
        return (f'Allow {size} of free space on the {drive} drive.' if en else
                f'Sediakan ruang kosong {size} di drive {drive}.')
    if view.error in ('length', 'incomplete', 'range'):
        return ('Download incomplete. Retry to resume.' if en else
                'Unduhan belum selesai. Coba lagi untuk melanjutkan.')
    return _ERRORS.get(view.error, _ERRORS['storage'])[0 if en else 1]


def _actions(view, popup):
    state = view.state
    if state in ('available', 'ready'):
        primary = 'download' if state == 'available' else 'install'
        return ['notes', 'later' if popup else 'check', primary]
    if state == 'downloading':
        return ['cancel', 'pause']
    if state == 'paused':
        return ['cancel', 'resume']
    if state == 'failed':
        return ['cancel', 'check', 'retry'] if view.retry == 'download' else ['retry']
    return ['check'] if state in ('idle', 'current', 'confirmed') else []


class UpdateCard(Card):
    action = Signal(str)

    def __init__(self, *, popup=False):
        super().__init__()
        self.popup = popup
        top = QHBoxLayout()
        self.icon = label(wrap=False)
        self.icon.setPixmap(vector_icon('updates', size=20).pixmap(20, 20))
        top.addWidget(self.icon)
        self.title = label(role='title')
        top.addWidget(self.title, 1)
        self.close_button = QPushButton()
        self.close_button.setIcon(vector_icon('update_close', '#888599', 15))
        self.close_button.setProperty('variant', 'subtle')
        self.close_button.setFixedWidth(36)
        self.close_button.setAutoDefault(False)
        self.close_button.setVisible(popup)
        self.close_button.clicked.connect(lambda: self.action.emit('dismiss'))
        top.addWidget(self.close_button)
        self.body.addLayout(top)
        self.subtitle = label(role='section')
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.details = label()
        self.message = label()
        for widget in (self.subtitle, self.progress, self.details, self.message):
            self.body.addWidget(widget)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(6)
        self.actions.addStretch()
        self.buttons = []
        for _ in range(3):
            button = QPushButton()
            button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False, b=button: self.action.emit(b.property('command')))
            self.actions.addWidget(button)
            self.buttons.append(button)
        self.body.addLayout(self.actions)

    def render(self, view, language):
        en, index = language == 'en', int(language != 'en')
        state, release = view.state, view.release
        self.title.setText(_TITLES[state][index])
        self.close_button.setAccessibleName('Dismiss update' if en else 'Tutup pembaruan')
        transferring = release is not None and state in ('downloading', 'paused', 'verifying')
        self.progress.setVisible(transferring)
        details = message = ''
        self.subtitle.setVisible(bool(release))
        if release:
            self.subtitle.setText(f'Amika {release.version}   ·   {_mb(release.size)}')
            if transferring:
                percent = min(100, 100 * view.received // release.size)
                self.progress.setValue(percent)
                self.progress.setAccessibleName(f'{percent}%')
                details = f'{percent}%   ·   {_mb(view.received)} / {_mb(release.size)}'
                if view.rate:
                    remaining = ceil(max(0, release.size - view.received) / view.rate)
                    message = (f'{_mb(view.rate)}/s   ·   {remaining} s remaining' if en else
                               f'{_mb(view.rate)}/dtk   ·   tersisa {remaining} dtk')
            elif state in ('available', 'ready'):
                metrics = self.details.fontMetrics()
                details = '\n'.join('•  ' + metrics.elidedText(line, Qt.TextElideMode.ElideRight,
                                    305 if self.popup else 420) for line in release.notes(language)[:2])
        if view.error:
            message = _error(view, en)
        elif state == 'ready':
            message = (('Amika will reopen after installation.' if en else
                        'Amika akan dibuka kembali setelah instalasi.') if view.can_install else
                       _ERRORS['handoff'][index])
        self.details.setText(details)
        self.details.setVisible(bool(details))
        self.message.setText(message)
        role(self.message, 'warning' if view.error and state != 'disabled' else 'subtle')
        self.message.setVisible(bool(message))
        actions = _actions(view, self.popup)
        for i, button in enumerate(self.buttons):
            button.setVisible(i < len(actions))
            if i >= len(actions):
                continue
            command = actions[i]
            button.setProperty('command', command)
            button.setEnabled(command != 'install' or view.can_install)
            button.setText(_ACTIONS[command][index])
            variant = 'primary' if i == len(actions) - 1 else 'subtle' if command == 'notes' else ''
            if button.property('variant') != variant:
                button.setProperty('variant', variant)
                button.style().unpolish(button)
                button.style().polish(button)


class UpdatesPage(QWidget):
    tray = None

    def __init__(self, language, controller=None):
        super().__init__()
        self.controller = controller or getattr(QApplication.instance(), 'amika_updates', None)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 8)
        layout.setSpacing(12)
        self.current = label(role='section')
        layout.addWidget(self.current)
        self.card = UpdateCard()
        layout.addWidget(self.card)
        options = Card()
        layout.addWidget(options)
        self.auto_check = PreferenceSwitch()
        self.auto_download = PreferenceSwitch()
        self.note = label()
        for widget in (self.auto_check, self.auto_download, self.note):
            options.body.addWidget(widget)
        layout.addStretch()
        if self.controller is not None:
            self.card.action.connect(self.controller.action)
            self.auto_check.clicked.connect(lambda state: self.controller.action('auto_check', state))
            self.auto_download.clicked.connect(lambda state: self.controller.action('auto_download', state))
            self.controller.changed.connect(self.render)
        self.set_language(language)

    def set_language(self, language):
        self.language = language
        en = language == 'en'
        self.current.setText(('Current version  ·  ' if en else 'Versi saat ini  ·  ') + __version__)
        self.auto_check.setText('Check automatically every 6 hours' if en else 'Periksa otomatis setiap 6 jam')
        self.auto_download.setText('Download updates automatically' if en else 'Unduh pembaruan otomatis')
        self.note.setText('Changes take effect immediately. Amika always asks before restarting.' if en else
                          'Perubahan langsung berlaku. Amika selalu meminta izin sebelum memulai ulang.')
        self.render()

    def render(self):
        view = self.controller.view if self.controller else Snapshot(state='disabled', error='disabled')
        self.card.render(view, self.language)
        for button, checked in ((self.auto_check, view.prefs.auto_check),
                                (self.auto_download, view.prefs.auto_download)):
            button.setChecked(checked)
            button.setEnabled(view.state not in ('loading', 'disabled', 'preparing', 'restarting'))


def popup_rect(available, width, height):
    inset = min(16, available.width() // 8, available.height() // 8)
    width = min(width, available.width() - 2 * inset)
    height = min(height, available.height() - 2 * inset)
    return QRect(available.right() + 1 - inset - width, available.top() + inset, width, height)


class UpdatePopup(QWidget):
    dismissed = Signal()

    def __init__(self):
        flags = Qt.WindowType
        super().__init__(None, flags.Tool | flags.FramelessWindowHint | flags.WindowStaysOnTopHint
                          | flags.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setWindowTitle('Amika')
        self.theme = PreferencesTheme(self)
        self.card = UpdateCard(popup=True)
        self.scroll = QScrollArea()
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.card)
        self.scroll.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.scroll)
        self._screen = None

    def reposition(self):
        screen = self._screen
        if screen not in QApplication.screens():
            screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
            self._screen = screen
        width = max(410, self.card.minimumSizeHint().width() + 12)
        height = max(self.card.sizeHint().height(), self.card.heightForWidth(width))
        self.setGeometry(popup_rect(screen.availableGeometry(), width, height + 2))

    def present(self, view, language, mode):
        self.theme.set_mode(mode)
        self.card.render(view, language)
        self.card.ensurePolished()
        self.card.layout().activate()
        if not self.isVisible():
            active = QApplication.activeWindow()
            self._screen = active.screen() if active else QApplication.screenAt(QCursor.pos())
        self.reposition()
        self.show()

    def closeEvent(self, event):
        event.accept()
        self.dismissed.emit()
