"""Explicit native Foto/PAP selection, progress and owned image previews."""

import math
from pathlib import Path
import time

from PySide6.QtCore import QPoint, QSignalBlocker, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap, QPolygon
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog,
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMenu, QPushButton, QSystemTrayIcon, QVBoxLayout)

from amika.pap.contracts import PapError


def _runtime(paths, registry_factory):
    from amika.pap.runtime import PapRuntime
    return PapRuntime(paths, registry_factory)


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


class PapControl:
    def __init__(self, chat, *, runtime_factory=None):
        self.window = chat
        self._factory = runtime_factory or _runtime
        self.runtime = None
        self.dialog = None
        self.tray = self.tray_action = None
        self._pending = []
        self._snapshot_future = None
        self._next_snapshot = 0.
        self._configured_once = False
        self._retiring = []
        self._retirement_owners = {}
        self.retained_owners = []
        self.last_snapshot = {'jobs': [], 'configured': False}
        self.closed = self.halted = False
        self.checkbox = QCheckBox(self.text('Photos / PAP', 'Foto / PAP'))
        self.checkbox.setChecked(False)
        self.button = QPushButton(self.text('Take a photo', 'Ambil foto'))
        self.status = QLabel(self.text('Photos are off.', 'Foto nonaktif.'))
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.checkbox.toggled.connect(self._toggle)
        self.button.clicked.connect(self.open_dialog)
        self._buttons()

    def text(self, english, indonesian):
        return english if self.window.language == 'en' else indonesian

    def show_tray(self):
        if self.closed or self.tray is not None or not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray = QSystemTrayIcon(_tray_icon(), self.window)
        self.tray.setToolTip('Amika')
        menu = QMenu(self.window)
        self.tray_action = menu.addAction(self.checkbox.text())
        self.tray_action.triggered.connect(self.open_dialog)
        menu.aboutToShow.connect(self._update_tray_action)
        self.tray.setContextMenu(menu)
        self._update_tray_action()
        self.tray.show()

    @staticmethod
    def selection_from_settings(document):
        """Map already selected public paths; validation/reads stay in the worker."""
        images = document.get('images', {})
        if not images.get('cardPath') or not images.get('referencePath'):
            return None
        selected = {'provider': images.get('provider', 'auto'), 'preset': images.get('preset', 'cepat'),
                    'comfyUrl': images.get('comfyuiUrl', 'http://127.0.0.1:8000'),
                    'allowLan': images.get('allowLan', False)}
        for stored, native in (('cardPath', 'card_path'), ('referencePath', 'reference_path'),
                               ('workflowPath', 'workflow_path'), ('mappingPath', 'mapping_path')):
            if images.get(stored):
                selected[native] = images[stored]
        for name in ('dailyLimit', 'cooldownMs', 'maxQueue'):
            if name in images:
                selected[name] = images[name]
        return selected

    def apply_saved_selection(self, selection):
        if self.closed or self.halted or self._retiring or self._pending:
            return False
        if selection is None:
            self.status.setText(self.text('Select a character and reference in Settings.',
                                          'Pilih karakter dan referensi di Pengaturan.'))
            return False
        self.checkbox.setChecked(True)
        return self.configure(selection)

    @property
    def enabled(self):
        return (self.checkbox.isChecked() and not self.closed and not self.halted
                and not getattr(self.window, '_settings_waiting', False))

    @property
    def ready(self):
        return self.enabled and self.runtime is not None and self.runtime.ready

    @property
    def busy(self):
        return bool(self._pending or self._retiring or self.halted
            or self.last_snapshot.get('activeJobId') is not None
            or self.last_snapshot.get('retainedOwnerCount', 0) > 0 or any(
            job.get('state') not in ('ready', 'failed', 'cancelled', 'uncertain')
            for job in self.last_snapshot.get('jobs', ())))

    @property
    def settled(self):
        return not self.busy and not self.last_snapshot.get('halted', False)

    def _buttons(self):
        self.checkbox.setEnabled(not self.closed and not self.halted and not self._retiring)
        self.button.setEnabled(self._can_open_dialog)
        self._update_tray_action()
        if self.dialog is not None:
            self.dialog.update_buttons()

    @property
    def _can_open_dialog(self):
        return self.enabled and not self._retiring

    def _update_tray_action(self):
        if self.tray_action is not None:
            self.tray_action.setText(self.checkbox.text())
            self.tray_action.setEnabled(self._can_open_dialog)

    def _unchecked(self):
        old = self.checkbox.blockSignals(True)
        self.checkbox.setChecked(False)
        self.checkbox.blockSignals(old)

    def _retain_runtime(self, runtime):
        claims = self._retirement_owners.setdefault(id(runtime), [])
        for owner in (runtime, *getattr(runtime, 'retained_owners', ())):
            if all(owner is not item for item in claims):
                claims.append(owner)
            if all(owner is not item for item in self.retained_owners):
                self.retained_owners.append(owner)
        self.halted = True
        self._unchecked()
        self.status.setText(str(PapError('CLEANUP')))

    def _toggle(self, enabled):
        if not enabled:
            self._retire()
            if self.dialog is not None:
                self.dialog.hide()
            self.tick()
            return
        if self.closed or self.halted or self._retiring:
            self._unchecked()
        elif self.runtime is None:
            try:
                # Construction does not read settings, selected files or old state.
                self.runtime = self._factory(self.window.paths, self.window._service.registry_factory)
                self.status.setText(self.text('Select a character and reference, then Apply.',
                                              'Pilih karakter dan referensi, lalu Terapkan.'))
            except Exception:
                self._unchecked()
                self.status.setText(str(PapError('FAILED')))
        self._buttons()

    def _retire(self):
        if self.runtime is not None:
            runtime, self.runtime = self.runtime, None
            self._retiring.append(runtime)
            self.status.setText(self.text('Waiting for photo cleanup…', 'Menunggu pembersihan foto…'))
        self.last_snapshot = {'jobs': [], 'configured': False}
        self._configured_once = False
        self._snapshot_future = None
        if self.dialog is not None:
            self.dialog.receive_snapshot(self.last_snapshot)

    def open_dialog(self):
        if not self._can_open_dialog:
            return None
        if self.dialog is None:
            self.dialog = PapDialog(self)
        if self.dialog.isMinimized():
            self.dialog.showNormal()
        else:
            self.dialog.show()
        self.dialog.receive_snapshot(self.last_snapshot)
        self.dialog.raise_()
        self.dialog.activateWindow()
        return self.dialog

    show_dialog = open_dialog

    def _submit(self, operation, payload=None, callback=None, *, on_error=None):
        if not self.enabled or self.runtime is None or self._retiring:
            return False
        if operation not in ('cancel', 'read_image', 'retry_cleanup') and self._pending:
            return False
        if len(self._pending) >= 4:
            return False
        runtime = self.runtime
        try:
            future = runtime.submit(operation, payload)
        except Exception as error:
            error = error if isinstance(error, PapError) else PapError('FAILED')
            if on_error is not None:
                on_error(error)
            else:
                self.status.setText(str(error))
            self._buttons()
            return False
        self._pending.append((runtime, future, callback, on_error))
        self._buttons()
        return True

    def configure(self, selection):
        self.status.setText(self.text('Validating selected photo configuration…',
                                      'Memvalidasi konfigurasi foto yang dipilih…'))
        return self._submit('configure', selection, self._receive_snapshot)

    apply_selection = configure

    def request(self, text, turn_id=''):
        if not self.ready:
            return False
        if self.dialog is not None:
            self.dialog._auto_hide_at = None
        return self._submit('request', {'text': text, 'turn_id': turn_id},
                            lambda result: setattr(self, '_next_snapshot', 0.))

    def cancel(self, job_id=None):
        return self._submit('cancel', {'job_id': job_id},
                            lambda result: setattr(self, '_next_snapshot', 0.))

    def retry_cleanup(self):
        return self._submit('retry_cleanup', callback=self._receive_snapshot)

    def open_gallery(self, callback=None, *, on_error=None):
        return self._submit('open_gallery', {}, callback, on_error=on_error)

    def _receive_snapshot(self, value):
        if not isinstance(value, dict):
            self.status.setText(str(PapError('FAILED')))
            return
        self.last_snapshot = value
        self._configured_once = True
        if value.get('halted'):
            uncertain = any(job.get('state') == 'uncertain' for job in value.get('jobs', ()))
            self.status.setText(str(PapError('UNCERTAIN' if uncertain else 'CLEANUP')))
        elif value.get('configured'):
            self.status.setText(self.text('Photos are ready.', 'Foto siap.'))
        if self.dialog is not None:
            self.dialog.receive_snapshot(value)

    def tick(self):
        for item in tuple(self._pending):
            runtime, future, callback, on_error = item
            if not future.done():
                continue
            self._pending.remove(item)
            try:
                value = future.result()
                if runtime is self.runtime and self.enabled and callback is not None:
                    callback(value)
            except BaseException as error:
                if runtime is self.runtime and self.enabled:
                    error = error if isinstance(error, PapError) else PapError('FAILED')
                    if on_error is not None:
                        on_error(error)
                    else:
                        self.status.setText(str(error))
        if self._snapshot_future is not None and self._snapshot_future.done():
            future, self._snapshot_future = self._snapshot_future, None
            try:
                self._receive_snapshot(future.result())
            except BaseException as error:
                self.status.setText(str(error) if isinstance(error, PapError) else str(PapError('FAILED')))
        if (self.enabled and self.runtime is not None and self._configured_once
                and not self._pending and self._snapshot_future is None and time.monotonic() >= self._next_snapshot):
            self._next_snapshot = time.monotonic() + .15
            try:
                self._snapshot_future = self.runtime.submit('snapshot')
            except Exception:
                self.status.setText(str(PapError('CLEANUP')))
        for runtime in tuple(self._retiring):
            try:
                stopped = runtime.close(timeout=0)
            except BaseException:
                stopped = False
                self._retain_runtime(runtime)
            if stopped:
                self._retiring.remove(runtime)
                if self._retirement_owners.pop(id(runtime), None):
                    remaining = [owner for claims in self._retirement_owners.values() for owner in claims]
                    self.retained_owners[:] = [owner for owner in self.retained_owners
                                               if any(owner is other for other in remaining)]
                    self.halted = bool(self.retained_owners)
            elif getattr(runtime, 'halted', False):
                self._retain_runtime(runtime)
        if not self.enabled and not self._retiring and not self.halted:
            self.status.setText(self.text('Photos are off.', 'Foto nonaktif.'))
        if self.dialog is not None:
            self.dialog.tick()
        self._buttons()

    def close(self):
        if not self.closed:
            self.closed = True
            if self.tray is not None:
                self.tray.hide()
                self.tray.contextMenu().hide()
            self._unchecked()
            self._retire()
            if self.dialog is not None:
                self.dialog.hide()
        self.tick()
        return not self._retiring and not self.retained_owners

    def shutdown(self, timeout=3):
        self.close()
        deadline = time.monotonic() + max(0, timeout)
        while self._retiring:
            self.tick()
            if time.monotonic() >= deadline:
                for runtime in self._retiring:
                    self._retain_runtime(runtime)
                return False
            time.sleep(.01)
        return not self.retained_owners


class PapDialog(QDialog):
    def __init__(self, control):
        super().__init__(control.window)
        self.control = control
        self.snapshot = control.last_snapshot
        self._manual_job_id = None
        self._preview_key = None
        self._preview_requested = False
        self._view_epoch = 0
        self._gallery_feedback = ''
        self._auto_hide_at = None
        self.setWindowTitle(control.text('Photos / PAP', 'Foto / PAP'))
        self.resize(700, 740)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.provider = QComboBox()
        for title, value in (('Local auto', 'auto'), ('External ComfyUI', 'comfyui'),
                             ('Managed ComfyUI', 'comfyui-managed'), ('sd.cpp', 'sdcpp'),
                             ('Cloudflare (explicit)', 'cloud')):
            self.provider.addItem(title, value)
        self.preset = QComboBox()
        for value in ('cepat', 'kualitas', 'hemat'):
            self.preset.addItem(value, value)
        self.comfy_url = QLineEdit('http://127.0.0.1:8000')
        self.allow_lan = QCheckBox(control.text('Allow selected LAN endpoint', 'Izinkan alamat LAN terpilih'))
        form.addRow(control.text('Provider', 'Penyedia'), self.provider)
        form.addRow(control.text('Preset', 'Preset'), self.preset)
        form.addRow('ComfyUI URL', self.comfy_url)
        form.addRow('', self.allow_lan)
        self.files = {}
        for key, title in (('card_path', 'Character card JSON'), ('reference_path', 'Reference image'),
                           ('workflow_path', 'ComfyUI workflow JSON'), ('mapping_path', 'Workflow mapping JSON')):
            row = QHBoxLayout()
            selected = QLineEdit()
            button = QPushButton(control.text('Choose…', 'Pilih…'))
            button.clicked.connect(lambda checked=False, name=key: self.choose_file(name))
            row.addWidget(selected)
            row.addWidget(button)
            form.addRow(title, row)
            self.files[key] = selected
        layout.addLayout(form)
        self.apply_button = QPushButton(control.text('Apply selection', 'Terapkan pilihan'))
        self.apply_button.clicked.connect(lambda: self.configure(self.selection()))
        layout.addWidget(self.apply_button)
        self.request_text = QLineEdit('pap dong')
        self.request_text.setPlaceholderText(control.text('Describe a photo scene', 'Jelaskan adegan foto'))
        self.request_button = QPushButton(control.text('Request photo', 'Minta foto'))
        self.request_button.clicked.connect(lambda: self.request(self.request_text.text()))
        self.request_text.returnPressed.connect(lambda: self.request(self.request_text.text()))
        row = QHBoxLayout()
        row.addWidget(self.request_text)
        row.addWidget(self.request_button)
        layout.addLayout(row)
        self.jobs = QListWidget()
        self.jobs.currentItemChanged.connect(self._select_job)
        self.jobs.itemClicked.connect(self._select_job)
        layout.addWidget(self.jobs)
        row = QHBoxLayout()
        self.cancel_button = QPushButton(control.text('Cancel selected', 'Batalkan terpilih'))
        self.cancel_all_button = QPushButton(control.text('Cancel all', 'Batalkan semua'))
        self.cleanup_button = QPushButton(control.text('Recover interrupted jobs', 'Pulihkan pekerjaan terhenti'))
        self.cancel_button.clicked.connect(self.cancel_selected)
        self.cancel_all_button.clicked.connect(lambda: self.cancel())
        self.cleanup_button.clicked.connect(control.retry_cleanup)
        for button in (self.cancel_button, self.cancel_all_button, self.cleanup_button):
            row.addWidget(button)
        layout.addLayout(row)
        row = QHBoxLayout()
        self.save_button = QPushButton(control.text('Save As…', 'Simpan sebagai…'))
        self.copy_button = QPushButton(control.text('Copy', 'Salin'))
        self.folder_button = QPushButton(control.text('Open folder', 'Buka folder'))
        for button, action in ((self.save_button, self.save_image), (self.copy_button, self.copy_image),
                               (self.folder_button, self.open_gallery)):
            button.clicked.connect(action)
            row.addWidget(button)
        layout.addLayout(row)
        self.result_status = QLabel()
        self.result_status.setTextFormat(Qt.TextFormat.PlainText)
        self.result_status.setWordWrap(True)
        layout.addWidget(self.result_status)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.image)
        self.update_buttons()

    def selection(self):
        return {'provider': self.provider.currentData(), 'preset': self.preset.currentData(),
                'comfyUrl': self.comfy_url.text(), 'allowLan': self.allow_lan.isChecked(),
                **{key: edit.text() or None for key, edit in self.files.items()}}

    def choose_file(self, key):
        pattern = 'Images (*.png *.jpg *.jpeg *.webp)' if key == 'reference_path' else 'JSON (*.json)'
        filename, _ = QFileDialog.getOpenFileName(self, self.control.text('Select photo data', 'Pilih data foto'), '', pattern)
        if filename:
            self.files[key].setText(filename)

    def configure(self, selection):
        self._reset_preview()
        for key, edit in self.files.items():
            if key in selection:
                edit.setText(str(selection[key] or ''))
        for key, widget in (('provider', self.provider), ('preset', self.preset)):
            if key in selection and widget.findData(selection[key]) >= 0:
                widget.setCurrentIndex(widget.findData(selection[key]))
        if 'comfyUrl' in selection:
            self.comfy_url.setText(selection['comfyUrl'])
        return self.control.configure(selection)

    apply_selection = configure

    def request(self, text):
        return self.control.request(text)

    def cancel(self, job_id=None):
        return self.control.cancel(job_id)

    def cancel_selected(self):
        selected = self.jobs.currentItem()
        return self.cancel(selected.data(Qt.ItemDataRole.UserRole)) if selected else False

    def update_buttons(self, *_):
        control = self.control
        changing = bool(control._pending)
        self.apply_button.setEnabled(control.enabled and not changing and not self.snapshot.get('halted', False))
        self.request_button.setEnabled(control.ready and not changing)
        self.cancel_button.setEnabled(control.enabled and self.jobs.currentItem() is not None)
        self.cancel_all_button.setEnabled(control.enabled and bool(self.snapshot.get('jobs')))
        self.cleanup_button.setEnabled(control.enabled and self.snapshot.get('halted', False) and not changing)
        gallery = control.enabled and control.runtime is not None and not changing
        self.save_button.setEnabled(gallery and self._preview_key is not None)
        self.copy_button.setEnabled(gallery and self._preview_key is not None)
        self.folder_button.setEnabled(gallery)

    @staticmethod
    def _job_label(job):
        label = str(job.get('state', 'unknown'))
        progress = job.get('progress') or {}
        percent = progress.get('percentage')
        if type(percent) in (int, float) and math.isfinite(percent):
            label += f' · {max(0, min(100, percent)):.0f}%'
        eta = job.get('etaSeconds')
        label += f' · ETA {eta:.0f}s' if type(eta) in (int, float) and math.isfinite(eta) else ' · ETA unknown'
        if job.get('error'):
            label += ' · ' + str(PapError(job['error']))
        return label

    def receive_snapshot(self, value):
        self.snapshot = value
        jobs = value.get('jobs', ())
        if self._manual_job_id not in {job.get('id') for job in jobs}:
            self._manual_job_id = None
        selected_id = self._manual_job_id
        if selected_id is None:
            selected_id = next((job.get('id') for job in reversed(jobs) if self._token(job)), None)
        with QSignalBlocker(self.jobs):
            self.jobs.clear()
            for job in jobs:
                item = QListWidgetItem(self._job_label(job))
                item.setData(Qt.ItemDataRole.UserRole, job.get('id'))
                self.jobs.addItem(item)
                if selected_id is not None and job.get('id') == selected_id:
                    self.jobs.setCurrentItem(item)
        self._show_selected()

    @staticmethod
    def _token(job):
        if job.get('state') == 'ready':
            return (job.get('output') or {}).get('token')
        return None

    def _selected_job(self):
        item = self.jobs.currentItem()
        if item is None:
            return {}
        selected_id = item.data(Qt.ItemDataRole.UserRole)
        return next((job for job in self.snapshot.get('jobs', ()) if job.get('id') == selected_id), {})

    def _select_job(self, item, *_):
        self._manual_job_id = item.data(Qt.ItemDataRole.UserRole) if item is not None else None
        self._auto_hide_at = None
        self._show_selected()

    def _reset_preview(self):
        self._view_epoch += 1
        self._preview_key = None
        self._preview_requested = False
        self._auto_hide_at = None
        self._gallery_feedback = ''
        self.image.clear()

    def _result_text(self):
        job = self._selected_job()
        caption, emotion = job.get('caption'), job.get('emotion')
        text = caption[:250] if self._token(job) and isinstance(caption, str) else ''
        if self._token(job) and isinstance(emotion, str) and emotion:
            text += ('\n' if text else '') + self.control.text('Emotion: ', 'Emosi: ') + emotion[:32]
        if self._gallery_feedback:
            text += ('\n' if text else '') + self._gallery_feedback
        self.result_status.setText(text or self.control.status.text())

    def _feedback(self, message, epoch):
        if epoch == self._view_epoch:
            self._gallery_feedback = str(message)
            self._result_text()

    def _show_selected(self):
        job = self._selected_job()
        token = self._token(job)
        key = (job.get('id'), token) if token else None
        if key != self._preview_key:
            self._reset_preview()
            self._preview_key = key
        self._result_text()
        if key is not None and self.isVisible() and not self._preview_requested:
            epoch = self._view_epoch
            def display(image):
                if epoch != self._view_epoch or not self.isVisible():
                    return
                self.image.setPixmap(QPixmap.fromImage(image))
                seconds = self.snapshot.get('autoCloseSeconds', 0)
                if self._manual_job_id is None and seconds > 0:
                    self._auto_hide_at = time.monotonic() + seconds
            self._preview_requested = self.control._submit(
                'read_image', {'token': token}, display, on_error=lambda error: self._feedback(error, epoch))
        self.update_buttons()

    def save_image(self):
        if self._preview_key is None:
            return False
        _, token = self._preview_key
        epoch = self._view_epoch
        suffix = Path(token).suffix
        file_format = {'.png': 'PNG', '.jpg': 'JPEG', '.webp': 'WebP'}.get(suffix)
        if not file_format:
            return False
        path, _ = QFileDialog.getSaveFileName(
            self, self.control.text('Save photo as', 'Simpan foto sebagai'), f'amika-photo{suffix}',
            f'{file_format} (*{suffix})', options=QFileDialog.Option.DontConfirmOverwrite)
        if not path or epoch != self._view_epoch:
            return False
        if not Path(path).suffix:
            path += suffix
        return self.control._submit('save_image', {'token': token, 'path': path},
            lambda _: self._feedback(self.control.text('Photo saved.', 'Foto disimpan.'), epoch),
            on_error=lambda error: self._feedback(error, epoch))

    def copy_image(self):
        if self._preview_key is None:
            return False
        _, token = self._preview_key
        epoch = self._view_epoch
        def copy(image):
            if epoch == self._view_epoch and self.isVisible():
                QApplication.clipboard().setImage(image)
                self._feedback(self.control.text('Photo copied.', 'Foto disalin.'), epoch)
        return self.control._submit('copy_image', {'token': token}, copy,
                                    on_error=lambda error: self._feedback(error, epoch))

    def open_gallery(self):
        epoch = self._view_epoch
        return self.control.open_gallery(
            lambda _: self._feedback(self.control.text('Photo folder opened.', 'Folder foto dibuka.'), epoch),
            on_error=lambda error: self._feedback(error, epoch))

    def tick(self):
        if self._auto_hide_at is not None and time.monotonic() >= self._auto_hide_at:
            active = any(job.get('state') not in ('ready', 'failed', 'cancelled', 'uncertain')
                         for job in self.snapshot.get('jobs', ()))
            if not active and not self.control._pending:
                self._auto_hide_at = None
                self.hide()

    def reject(self):
        self.cancel()
        self._reset_preview()
        self.hide()

    def closeEvent(self, event):
        self.cancel()
        self._reset_preview()
        event.accept()
