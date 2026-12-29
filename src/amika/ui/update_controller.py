"""Qt lifecycle and user consent for restarting a running companion."""

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QMessageBox,
                               QPlainTextEdit, QVBoxLayout)

from amika.updates.service import Approval, Snapshot, UpdateWorker
from .preferences_controls import label
from .preferences_theme import PreferencesTheme
from .update_controls import UpdatePopup


def restart_status(owner):
    """Never discard an editor draft or interrupt component installation."""
    chats = tuple(chat for chat in owner._chat_owners if not chat._closing)
    editors = [page for parent in (owner, *chats) for page in parent._settings_owners
               if not page.closed]
    if (any(owner._step_dirty.values()) or owner._avatar_dirty
            or any(form.dirty for form in owner.optional_forms.forms.values())
            or any(form.dirty for page in editors for form in page.forms.forms.values())
            or any(chat.input.toPlainText().strip() for chat in chats)):
        return 'draft'
    if (owner._settings_pending is not None or owner._start_request is not None
            or owner._avatar_requests or owner._launch_pending
            or any(chat.memory.busy or chat._settings_load_runtime is not None for chat in chats)
            or any(page.busy for page in editors)
            or any(engine.runtime.work_pending for parent in (owner, *editors)
                   for engine in parent._engine_owners)):
        return 'busy'
    if (owner.test_future is not None or any(chat._active is not None or chat.pap.busy
            or not chat.speech.settled or chat.automation._job is not None
            or not chat.vision.settings_settled
            or chat.voice_input.busy or chat.hearing.busy or chat.hearing.listening
            or chat.chat_vision.busy or chat.vision_commentary.busy for chat in chats)):
        return 'interrupt'
    return 'idle'


def _prompt(owner, language, state):
    en = language == 'en'
    title = 'Restart Amika' if en else 'Mulai ulang Amika'
    parent = QApplication.activeWindow() or owner.chat_window or owner
    if state == 'draft':
        QMessageBox.information(parent, title, (
            'Save or discard your settings drafts and finish any unsent message before restarting.'
            if en else 'Simpan atau batalkan draf pengaturan dan selesaikan pesan sebelum memulai ulang.'))
        return False
    if state == 'busy':
        QMessageBox.information(parent, title, (
            'Wait for setup, file operations and local engine work to finish, then retry.'
            if en else 'Tunggu penyiapan, operasi berkas, dan proses mesin lokal selesai lalu coba lagi.'))
        return False
    if state == 'interrupt':
        buttons = QMessageBox.StandardButton
        return QMessageBox.question(parent, title, (
            'Restarting stops active conversations, audio, vision and photo generation. Restart now?'
            if en else 'Mulai ulang menghentikan percakapan, audio, penglihatan, dan pembuatan foto. '
            'Mulai ulang sekarang?'), buttons.Yes | buttons.No, buttons.No) == buttons.Yes
    return True


class UpdateController(QObject):
    changed = Signal()

    def __init__(self, owner, channel, helper, *, worker=None):
        super().__init__(owner)
        self.owner = owner
        self.worker = worker or UpdateWorker(owner.paths.root, channel, helper)
        self.view = Snapshot()
        self.popup = UpdatePopup()
        self.popup.card.action.connect(self.action)
        self.popup.dismissed.connect(lambda: self.action('dismiss'))
        self._authorized = False
        self._interrupt_allowed = False
        self._prompting = False
        self._ready = False
        self._notice = 0
        self._display = None
        self._notes = None
        self.timer = QTimer(self)
        self.timer.setInterval(120)
        self.timer.timeout.connect(self.tick)
        owner.launch_window_ready.connect(self.gui_ready)
        QApplication.instance().amika_updates = self
        self.worker.start()
        self.timer.start()

    def gui_ready(self, window):
        if window.isVisible() and not self._ready:
            self._ready = True
            self.worker.send('gui_ready')

    def _appearance(self):
        chat = self.owner.chat_window
        doc = getattr(chat, '_settings_document', None) or {}
        language = getattr(chat, 'language', None) or self.owner.language
        return language, doc.get('ui', {}).get('theme', self.owner.theme.mode)

    def tick(self):
        if self.owner._closing or self._prompting:
            return
        view = self.worker.snapshot
        changed = view != self.view
        self.view = view
        if changed:
            self.changed.emit()
        if not self._ready:
            return
        if view.state == 'restarting' and not self._authorized:
            self._restart()
            return
        if view.state in ('idle', 'current', 'confirmed', 'disabled'):
            self.popup.hide()
        show = self._notice != view.notice
        self._notice = view.notice
        if show or self.popup.isVisible():
            appearance = self._appearance()
            if changed or show or appearance != self._display:
                self.popup.present(view, *appearance)
                self._display = appearance
            else:
                self.popup.reposition()

    def _confirm(self, *, final=False):
        self._prompting = True
        try:
            state = restart_status(self.owner)
            if final and state == 'interrupt' and self._interrupt_allowed:
                return True
            allowed = _prompt(self.owner, self._appearance()[0], state)
            if not allowed or self.owner._closing:
                return False
            self._interrupt_allowed = state == 'interrupt'
            # A modal prompt runs a nested event loop. Recheck for new unsaved work.
            return restart_status(self.owner) in (('idle', 'interrupt') if self._interrupt_allowed
                                                  else ('idle',))
        finally:
            self._prompting = False

    def action(self, command, value=None):
        if self.owner._closing or self._prompting:
            return
        if command in ('dismiss', 'later'):
            self.popup.hide()
            if self.view.state in ('available', 'ready', 'paused'):
                self.worker.send('later', self.view.release)
        elif command == 'notes':
            self._release_notes()
        elif command == 'install':
            if (self.view.state == 'ready' and self.view.can_install and self._confirm()):
                self.worker.send('install', Approval(self.view.release, self._appearance()[0]))
        elif command in ('pause', 'cancel', 'download', 'resume', 'retry'):
            self.worker.send(command, self.view.release)
        else:
            self.worker.send(command, True if command == 'check' else value)

    def _restart(self):
        if not self._confirm(final=True):
            self.worker.send('abort')
            return
        self._authorized = True
        self.popup.hide()
        if self.owner.close():
            QApplication.quit()
        else:
            self._authorized = False
            self.worker.send('abort')

    def _release_notes(self):
        release = self.view.release
        if not release:
            return
        if self._notes is not None:
            self._notes.close()
        language, mode = self._appearance()
        dialog = self._notes = QDialog(self.owner.chat_window or self.owner)
        dialog.setWindowTitle("What's new" if language == 'en' else 'Yang baru')
        dialog.resize(480, 340)
        dialog.theme = PreferencesTheme(dialog, mode)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label('Amika ' + release.version, 'heading'))
        text = QPlainTextEdit()
        text.setReadOnly(True)
        text.setPlainText('\n\n'.join('• ' + line for line in release.notes(language)))
        layout.addWidget(text)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText(
            'Close' if language == 'en' else 'Tutup')
        buttons.rejected.connect(dialog.close)
        layout.addWidget(buttons)
        dialog.show()

    def shutdown(self, cleaned):
        self.timer.stop()
        self.popup.hide()
        self.popup.deleteLater()
        QApplication.instance().amika_updates = None
        stopped = self.worker.shutdown()
        if self.worker.helper:
            commit = self._authorized and stopped and cleaned
            delivered = self.worker.helper.finish(commit)
            if self._authorized and not (commit and delivered):
                from amika.updates.helper import show_error
                show_error('busy' if not commit else 'handoff', self.owner.language)
            return stopped and delivered and (not self._authorized or commit)
        return stopped and not self._authorized
