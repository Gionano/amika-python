"""Native opt-in vision monitor, sharing source ownership across chat windows."""

from concurrent.futures import ThreadPoolExecutor, wait
import time
from uuid import uuid4
import weakref

from PySide6.QtCore import QBuffer, QIODevice, QSignalBlocker, Qt, QTimer
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout,
                              QLabel, QLineEdit, QPushButton, QScrollArea, QSpinBox, QVBoxLayout, QWidget)

from amika.desktop.capture import MAX_DIMENSION, set_capture_exclusion
from amika.settings.schema import SettingsError, vision_options
from amika.settings.service import SettingsService
from amika.vision.camera_inventory import CameraInventoryWorker, camera_fingerprint
from amika.vision.contracts import MAX_IMAGE_BYTES, MAX_JPEG_HEIGHT, MAX_JPEG_WIDTH
from amika.vision.session import VisionSession


def _preview(image):
    """Read dimensions before allocating a bounded GUI preview."""
    if type(image) is not bytes or not 1 <= len(image) <= MAX_IMAGE_BYTES:
        return None
    buffer = QBuffer()
    buffer.setData(image)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b'jpeg')
    size = reader.size()
    if not 1 <= size.width() <= MAX_JPEG_WIDTH or not 1 <= size.height() <= MAX_JPEG_HEIGHT:
        return None
    decoded = reader.read()
    return None if decoded.isNull() else QPixmap.fromImage(decoded)


class VisionMonitor(QWidget):
    def __init__(self, session, *, language='en', parent=None,
                 affinity_factory=set_capture_exclusion, camera_inventory=None,
                 save_defaults=None, settings_version=0):
        super().__init__(parent, Qt.WindowType.Window)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)
        self.session, self.language = session, language
        self.identity = uuid4().hex
        self.closed = False
        self.affinity_factory, self.camera_inventory = affinity_factory, camera_inventory
        self.affinity = None
        self.inventory = None
        self._camera_start_revision = None
        self._discard_discovery = False
        self._save_defaults = save_defaults
        self._settings_version = settings_version
        self._saved_region = tuple(session.default_screen_region)
        self._saved_camera = session.preferred_camera_fingerprint
        self._saving = self._conflicted = False
        self._preview_ids = {}
        self._allowed_sources = getattr(session, '_native_allowed_sources', frozenset(('screen', 'webcam')))
        if not hasattr(session, '_native_monitors'):
            session._native_monitors = weakref.WeakSet()
        session._native_monitors.add(self)
        self.setWindowTitle('Vision monitor' if language == 'en' else 'Monitor penglihatan')
        self.setObjectName("amikaWindow")
        from .theme import APP_STYLESHEET
        self.setStyleSheet(APP_STYLESHEET)
        available = self.screen().availableGeometry()
        self.resize(min(760, available.width() - 24), min(740, available.height() - 52))
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 14)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        notice = QLabel('Enabled sources stay on after closing this window. Continuous Vision sends scene changes '
            'to your vision provider. Inspect now sends one image.' if language == 'en' else
            'Sumber yang diaktifkan tetap menyala setelah jendela ditutup. Penglihatan berkelanjutan mengirim '
            'perubahan gambar ke penyedia vision. Lihat sekarang mengirim satu gambar.')
        notice.setWordWrap(True)
        notice.setProperty("role", "hint")
        layout.addWidget(notice)
        self.affinity_label = QLabel()
        self.affinity_label.setWordWrap(True)
        layout.addWidget(self.affinity_label)
        self.continuous_vision = QCheckBox('Continuous Vision' if language == 'en' else 'Penglihatan berkelanjutan')
        self.continuous_vision.toggled.connect(self._toggle_analysis)
        layout.addWidget(self.continuous_vision)
        self.controls, self.previews, self.statuses, self.descriptions = {}, {}, {}, {}
        screen = QGroupBox('Screen' if language == 'en' else 'Layar')
        screen_layout = QGridLayout(screen)
        self.region = []
        labels = ('Left', 'Top', 'Width', 'Height') if language == 'en' else ('Kiri', 'Atas', 'Lebar', 'Tinggi')
        for column, (label, default) in enumerate(zip(labels, session.default_screen_region)):
            spin = QSpinBox()
            minimum, maximum = (-(1 << 31), (1 << 31) - 1) if column < 2 else (1, MAX_DIMENSION)
            spin.setRange(minimum, maximum)
            spin.setValue(default)
            self.region.append(spin)
            screen_layout.addWidget(QLabel(label), 0, column)
            screen_layout.addWidget(spin, 1, column)
        self._source_widgets('screen', screen_layout, 2)
        layout.addWidget(screen)
        camera = QGroupBox('Camera' if language == 'en' else 'Kamera')
        camera_layout = QGridLayout(camera)
        self.cameras = QComboBox()
        self._camera_placeholder()
        self.refresh_cameras = QPushButton('Choose camera' if language == 'en' else 'Pilih kamera')
        self.refresh_cameras.clicked.connect(self._cameras)
        camera_layout.addWidget(self.cameras, 0, 0, 1, 3)
        camera_layout.addWidget(self.refresh_cameras, 0, 3)
        self._source_widgets('webcam', camera_layout, 1)
        layout.addWidget(camera)
        row = QHBoxLayout()
        self.question = QLineEdit()
        self.question.setMaxLength(600)
        self.question.setPlaceholderText('Question for fresh inspection (optional)'
            if language == 'en' else 'Pertanyaan untuk pengamatan baru (opsional)')
        row.addWidget(self.question)
        layout.addLayout(row)
        footer = QHBoxLayout()
        self.save_status = QLabel('Apply saves the screen region and preferred camera.'
            if language == 'en' else 'Terapkan untuk menyimpan area layar dan kamera pilihan.')
        self.save_status.setWordWrap(True)
        self.save_status.setTextFormat(Qt.TextFormat.PlainText)
        footer.addWidget(self.save_status, 1)
        self.apply_button = QPushButton('Apply' if language == 'en' else 'Terapkan')
        self.apply_button.setProperty('variant', 'primary')
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._apply)
        footer.addWidget(self.apply_button)
        self.close_button = QPushButton('Close' if language == 'en' else 'Tutup')
        self.close_button.clicked.connect(self.close)
        footer.addWidget(self.close_button)
        outer.addLayout(footer)
        for name in self.controls:
            self.controls[name]['enabled'].toggled.connect(lambda enabled, source=name: self._toggle(source, enabled))
            self.controls[name]['inspect'].clicked.connect(lambda checked=False, source=name: self.inspect(source))
        for spin in self.region:
            spin.valueChanged.connect(lambda value: self._changed('screen'))
        self.cameras.currentIndexChanged.connect(lambda value: self._changed('webcam'))
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.refresh)

    def _source_widgets(self, name, layout, start):
        labels = ('Share screen', 'Bagikan layar') if name == 'screen' else ('Camera', 'Kamera')
        enabled = QCheckBox(labels[0 if self.language == 'en' else 1])
        inspect = QPushButton('Inspect now' if self.language == 'en' else 'Lihat sekarang')
        layout.addWidget(enabled, start, 0, 1, 2)
        layout.addWidget(inspect, start, 2, 1, 2)
        preview = QLabel()
        preview.setMinimumSize(240, 100)
        preview.setMaximumHeight(160)
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(preview, start + 1, 0, 1, 4)
        status, description = QLabel(), QLabel()
        status.setTextFormat(Qt.TextFormat.PlainText)
        status.setWordWrap(True)
        description.setTextFormat(Qt.TextFormat.PlainText)
        description.setWordWrap(True)
        layout.addWidget(status, start + 2, 0, 1, 4)
        layout.addWidget(description, start + 3, 0, 1, 4)
        self.controls[name] = {'enabled': enabled, 'inspect': inspect}
        self.previews[name], self.statuses[name], self.descriptions[name] = preview, status, description

    def selection(self, source):
        return tuple(spin.value() for spin in self.region) if source == 'screen' else self.cameras.currentData()

    def _camera_placeholder(self):
        if self._saved_camera and self.permitted('webcam'):
            text = 'Preferred camera saved' if self.language == 'en' else 'Kamera pilihan tersimpan'
        else:
            text = 'Choose a camera' if self.language == 'en' else 'Pilih kamera'
        self.cameras.setPlaceholderText(text)

    def _changes(self):
        changes = {}
        region = self.selection('screen')
        if self.permitted('screen') and region != self._saved_region:
            changes['screenRegion'] = list(region)
        identity = self.selection('webcam')
        if self.permitted('webcam') and identity is not None:
            fingerprint = camera_fingerprint(identity)
            if fingerprint != self._saved_camera:
                changes['cameraFingerprint'] = fingerprint
        return changes

    def _update_apply(self):
        self.apply_button.setEnabled(self._save_defaults is not None and not self.closed
            and not self._saving and not self._conflicted and self.inventory is None and bool(self._changes()))

    def _apply(self):
        if not self.apply_button.isEnabled():
            return
        changes = self._changes()
        if changes and self._save_defaults(self, changes, self._settings_version):
            self._saving = True
            self.save_status.setText('Saving…' if self.language == 'en' else 'Menyimpan…')
            self._update_apply()

    def saved_defaults(self, document, *, submitted=False):
        if self.closed or self._conflicted or not submitted and self._changes():
            return
        options = vision_options(document.get('vision', {}))
        self._settings_version = document['version']
        self._saved_region = options['screenRegion']
        self._saved_camera = options['cameraFingerprint']
        if submitted:
            self._saving = False
            message = 'Vision settings saved.' if self.language == 'en' else 'Pengaturan penglihatan tersimpan.'
            if self._changes():
                message = ('Saved. Apply again to save your latest edits.' if self.language == 'en'
                           else 'Tersimpan. Tekan Terapkan lagi untuk menyimpan perubahan terbaru.')
            self.save_status.setText(message)
        else:
            if self.session.slots['screen']['selection'] is None:
                for spin, value in zip(self.region, self._saved_region):
                    with QSignalBlocker(spin):
                        spin.setValue(value)
            if self.cameras.count() and self.session.slots['webcam']['selection'] is None:
                choices = [(self.cameras.itemText(i), self.cameras.itemData(i))
                           for i in range(self.cameras.count())]
                self._show_camera_inventory((True, choices), self._saved_camera)
            elif self.inventory is None and not self.cameras.count():
                self._camera_placeholder()
        self._update_apply()

    def permitted(self, source):
        return (source in self._allowed_sources
                and not getattr(self.session, '_native_settings_pending', False)
                and source in getattr(self.session, '_native_allowed_sources', ('screen', 'webcam')))

    def set_permissions(self, allowed_sources):
        self._allowed_sources = frozenset(allowed_sources)
        if self.closed:
            return
        for source in self.controls:
            if not self.permitted(source):
                self.session.cancel_inspection(source)
                self.session.set_source(source, False)
                self.previews[source].clear()
                self.descriptions[source].clear()
        if not self.permitted('webcam'):
            self._cancel_discovery()
            with QSignalBlocker(self.cameras):
                self.cameras.clear()
        self.refresh()

    def _toggle_analysis(self, enabled):
        if not self.closed and (not enabled or any(self.permitted(name) for name in self.controls)):
            self.session.set_continuous_vision(enabled)
        self.refresh()

    def _set_source(self, source, enabled):
        selection = self.selection(source)
        if self.session.set_source(source, enabled, selection) and source == 'webcam' and enabled:
            self.session._native_camera_label = (selection, self.cameras.currentText())

    def _toggle(self, source, enabled):
        if self.closed or enabled and not self.permitted(source):
            return
        if source == 'webcam':
            if not enabled and self._camera_start_revision is not None:
                self._cancel_discovery()
            if enabled and (not self._selection_ready(source) or self.session.slots[source]['error']):
                self._camera_start_revision = self.session.slots[source]['selection_revision']
                if self.inventory is None and self.cameras.count() and not self.session.slots[source]['error']:
                    self.cameras.showPopup()
                else:
                    self._cameras()
                self.refresh()
                return
        self._set_source(source, enabled)
        self.refresh()

    def _changed(self, source):
        self._update_apply()
        if not self._saving and not self._conflicted and self._save_defaults is not None:
            if self.apply_button.isEnabled():
                message = 'Unsaved changes.' if self.language == 'en' else 'Perubahan belum disimpan.'
            else:
                message = 'No changes to save.' if self.language == 'en' else 'Semua perubahan sudah tersimpan.'
            self.save_status.setText(message)
        if not self.permitted(source):
            self.session.cancel_inspection(source)
            self.session.set_source(source, False)
            return
        self.session.cancel_inspection(source)
        if source == 'webcam' and self._camera_start_revision is not None:
            self._start_chosen_camera()
        elif self.session.slots[source]['selection'] is not None:
            self._set_source(source, True)
        if source == 'webcam':
            self.refresh()

    def _selection_ready(self, source):
        return source != 'webcam' or (self.inventory is None and self.selection(source) is not None)

    def _cancel_discovery(self):
        self._camera_start_revision = None
        if self.inventory is not None:
            self._discard_discovery = True
            self.inventory.cancel()
        self.cameras.hidePopup()

    def _start_chosen_camera(self):
        revision = self._camera_start_revision
        if revision != self.session.slots['webcam']['selection_revision']:
            self._camera_start_revision = None
        elif self._selection_ready('webcam') and self.permitted('webcam'):
            self._camera_start_revision = None
            self._set_source('webcam', True)

    def _cameras(self):
        if self.closed or not self.permitted('webcam') or self.inventory is not None:
            return
        self._discard_discovery = False
        self.refresh_cameras.setEnabled(False)
        self.inventory = CameraInventoryWorker(self.camera_inventory)
        self.cameras.setPlaceholderText('Looking for cameras…' if self.language == 'en' else 'Mencari kamera…')
        self.refresh()

    @property
    def settled(self):
        return self.inventory is None or self.inventory.stopped

    def tick(self):
        if self.inventory is not None and self.inventory.stopped:
            result = self.inventory.result
            self.inventory = None
            if not self.closed and self.permitted('webcam'):
                self.refresh_cameras.setEnabled(True)
                self.cameras.setEnabled(True)
                if self._discard_discovery:
                    self._camera_placeholder()
                    if self._camera_start_revision is not None:
                        self._cameras()
                    return
                selected = self.session.slots['webcam']['selection'] or self.selection('webcam')
                preferred = camera_fingerprint(selected) if selected is not None else self._saved_camera
                self._show_camera_inventory(result, preferred)
                if self._camera_start_revision is not None:
                    self._start_chosen_camera()
                    if self._camera_start_revision is not None:
                        if self.cameras.count():
                            self.cameras.showPopup()
                        else:
                            self._camera_start_revision = None

    def _show_camera_inventory(self, result, preferred):
        english = self.language == 'en'
        with QSignalBlocker(self.cameras):
            self.cameras.clear()
            if result is None or result[0] is not True:
                placeholder = 'Camera discovery failed' if english else 'Pencarian kamera gagal'
            else:
                index = 0 if not preferred and len(result[1]) == 1 else -1
                for position, (label, identity) in enumerate(result[1]):
                    self.cameras.addItem(label, identity)
                    if preferred and camera_fingerprint(identity) == preferred:
                        index = position
                if preferred and index < 0:
                    placeholder = 'Preferred camera unavailable' if english else 'Kamera pilihan tidak tersedia'
                elif result[1]:
                    placeholder = 'Choose a camera' if english else 'Pilih kamera'
                else:
                    placeholder = 'No cameras found' if english else 'Tidak ada kamera ditemukan'
                self.cameras.setCurrentIndex(index)
            self.cameras.setPlaceholderText(placeholder)
        self._update_apply()

    def inspect(self, source):
        if self.closed or not self.permitted(source) or not self._selection_ready(source):
            return None
        identity = self.session.inspect(source, self.selection(source),
            question=self.question.text(), monitor_id=self.identity)
        self.refresh()
        return identity

    def showEvent(self, event):
        super().showEvent(event)
        if self.closed:
            return
        if not self.session.add_monitor(self.identity):
            return
        try:
            self.affinity = self.affinity_factory(int(self.winId()), True)
            applied = bool(self.affinity.applied)
        except Exception:
            applied = False
        if applied:
            affinity_status = ('Monitor capture exclusion is enabled.' if self.language == 'en' else
                               'Jendela monitor dikecualikan dari tangkapan layar.')
        else:
            affinity_status = ('Monitor capture exclusion is unavailable. Keep this monitor outside the captured region.'
                               if self.language == 'en' else
                               'Jendela monitor bisa ikut tertangkap. Pindahkan monitor ke luar area tangkapan.')
        self.affinity_label.setText(affinity_status)
        self.timer.start()
        self.refresh()

    def _source_status(self, name, slot):
        english = self.language == 'en'
        if not self.permitted(name):
            return ('Capture is disabled in Settings.' if english else
                    'Pengambilan gambar dinonaktifkan di Pengaturan.')
        if self.session.halted:
            return ('Capture cleanup needs attention. Restart Amika.' if english else
                    'Mulai ulang Amika untuk memulihkan tangkapan.')
        if name == 'webcam' and self._camera_start_revision is not None:
            if self.inventory is not None:
                return 'Looking for cameras…' if english else 'Mencari kamera…'
            return 'Choose a camera to start.' if english else 'Pilih kamera untuk memulai.'
        if slot['error']:
            if name == 'screen':
                return ('Screen capture failed. Check the region and try again.' if english else
                        'Tangkapan layar gagal. Periksa area lalu coba lagi.')
            return ('Camera unavailable. Choose a camera and try again.' if english else
                    'Kamera tidak tersedia. Pilih kamera lalu coba lagi.')
        if self.session.source_is_live(name):
            if name == 'screen':
                return 'Screen active' if english else 'Layar aktif'
            return 'Camera active' if english else 'Kamera aktif'
        if slot['selection'] is not None:
            if name == 'screen':
                return 'Starting screen capture…' if english else 'Memulai tangkapan layar…'
            return 'Starting camera…' if english else 'Memulai kamera…'
        if name == 'screen':
            return 'Screen sharing off' if english else 'Berbagi layar nonaktif'
        return 'Camera off' if english else 'Kamera nonaktif'

    def _description(self, slot, state):
        english = self.language == 'en'
        if slot['analysis_error']:
            if slot['analysis_error'] == 'UNCONFIGURED':
                return ('Analysis unavailable. Choose a vision provider in Settings.' if english else
                        'Analisis tidak tersedia. Pilih penyedia vision di Pengaturan.')
            return ('Analysis failed. Check your vision provider and retry.' if english else
                    'Analisis gagal. Periksa penyedia vision lalu coba lagi.')
        result = slot['result']
        if result is not None and result.state == 'completed':
            return ('Fresh inspection: ' if english else 'Pengamatan baru: ') + result.description
        return state.context() or ''

    def refresh(self):
        self.tick()
        if self.closed:
            return
        with QSignalBlocker(self.continuous_vision):
            self.continuous_vision.setChecked(self.session.continuous_vision)
        self.continuous_vision.setEnabled(not self.session.halted
                                          and any(self.permitted(name) for name in self.controls))
        webcam = self.session.slots['webcam']
        if self._camera_start_revision != webcam['selection_revision']:
            self._camera_start_revision = None
        available = self.permitted('webcam') and not self.session.halted and self.inventory is None
        self.cameras.setEnabled(available)
        self.refresh_cameras.setEnabled(available)
        for name, state in self.session.sources.items():
            slot = self.session.slots[name]
            permitted = self.permitted(name)
            if permitted and slot['selection'] is not None:
                if name == 'screen':
                    for spin, value in zip(self.region, slot['selection']):
                        with QSignalBlocker(spin):
                            spin.setValue(value)
                else:
                    with QSignalBlocker(self.cameras):
                        selected = slot['selection']
                        if self.selection('webcam') != selected:
                            index = next((i for i in range(self.cameras.count())
                                          if self.cameras.itemData(i) == selected), -1)
                            if index < 0:
                                previous, label = getattr(self.session, '_native_camera_label', (None, ''))
                                if previous != selected:
                                    label = 'Selected camera' if self.language == 'en' else 'Kamera terpilih'
                                self.cameras.addItem(label, selected)
                                index = self.cameras.count() - 1
                            self.cameras.setCurrentIndex(index)
            control = self.controls[name]['enabled']
            pending_camera = name == 'webcam' and self._camera_start_revision is not None
            with QSignalBlocker(control):
                control.setChecked(slot['selection'] is not None or pending_camera)
            ready = not self.session.halted and permitted
            control.setEnabled(ready)
            self.controls[name]['inspect'].setEnabled(ready and self._selection_ready(name))
            self.statuses[name].setText(self._source_status(name, slot))
            if not permitted:
                self._preview_ids.pop(name, None)
                self.previews[name].clear()
                self.descriptions[name].clear()
                continue
            frame = state.latest
            identity = (frame.session_id, frame.generation, frame.sequence) if frame is not None else None
            if identity != self._preview_ids.get(name):
                self._preview_ids[name] = identity
                self.previews[name].clear()
                if frame is not None and state.is_fresh(frame):
                    pixmap = _preview(frame.image)
                    if pixmap is not None:
                        self.previews[name].setPixmap(pixmap.scaled(640, 150,
                            Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            if frame is not None and not state.is_fresh(frame):
                self.previews[name].clear()
            self.descriptions[name].setText(self._description(slot, state))
        self._update_apply()

    def closeEvent(self, event):
        if not self.closed:
            self.closed = True
            self.timer.stop()
            self._cancel_discovery()
            self.session.remove_monitor(self.identity)
            for preview in self.previews.values():
                preview.clear()
            for description in self.descriptions.values():
                description.clear()
        event.accept()


def _write_defaults(paths, changes, version):
    service = SettingsService(paths)
    try:
        return True, service.save_form('vision', {'vision': changes}, version)
    except SettingsError as error:
        if error.code != 'CONFLICT':
            raise
        return False, service.read()


class VisionControl:
    """A chat owns its monitors; the policy retains the shared native session."""

    def __init__(self, window, registry_factory, *, session_factory=VisionSession,
                 monitor_factory=VisionMonitor):
        self.window, self.registry_factory = window, registry_factory
        self.session_factory, self.monitor_factory = session_factory, monitor_factory
        self.monitors = []
        self.closed = False
        self._closing_session = None
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix='amika-vision-settings')
        self._save = None
        self.enabled = True
        self._allowed_sources = frozenset(('screen', 'webcam'))
        self.button = QPushButton('Vision monitor' if window.language == 'en' else 'Monitor penglihatan')
        self.button.clicked.connect(self.open)

    @property
    def session(self):
        return getattr(self.window.automation.policy, 'vision_session', None)

    @property
    def settled(self):
        return (self._save is None and all(monitor.settled for monitor in self.monitors)
                and (self._closing_session is None or self._closing_session.settled))

    @property
    def settings_settled(self):
        session = self.session
        monitors = getattr(session, '_native_monitors', self.monitors) if session is not None else self.monitors
        return (self._save is None and all(monitor.settled for monitor in monitors)
                and (session is None or session.settled and not session.halted))

    def tick(self):
        self._finish_save()
        for monitor in self.monitors:
            monitor.tick()

    def _save_defaults(self, monitor, changes, version):
        if self.closed or monitor.closed or self.window._settings_waiting:
            return False
        if self._save is not None:
            monitor.save_status.setText('Another save is in progress. Try again shortly.'
                if monitor.language == 'en' else 'Penyimpanan sedang berlangsung. Coba lagi sebentar.')
            return False
        future = self._writer.submit(_write_defaults, self.window.paths, changes, version)
        self._save = monitor, future
        return True

    def _finish_save(self):
        if self._save is None or not self._save[1].done():
            return
        monitor, future = self._save
        self._save = None
        window = self.window
        if window._closing:
            window = next((peer for peer in window.automation.policy._settings_peers
                           if not peer._closing), None)
        if window is None:
            return
        english = monitor.language == 'en'
        try:
            saved, document = future.result()
        except Exception:
            message = ('Could not save Vision settings. Check the settings and retry.' if english else
                       'Pengaturan penglihatan gagal disimpan. Periksa pengaturan dan coba lagi.')
        else:
            accepted = window.apply_vision_defaults(document) if saved else window.apply_settings(document)
            if saved and accepted:
                for peer in tuple(monitor.session._native_monitors):
                    peer.saved_defaults(document, submitted=peer is monitor)
                return
            monitor._conflicted = True
            message = ('Settings changed. Reopen Vision monitor to load the saved choices.' if english else
                       'Pengaturan berubah. Buka kembali monitor untuk memuat pilihan tersimpan.')
        monitor._saving = False
        if monitor.closed:
            window._show_error(message)
        else:
            monitor.save_status.setText(message)
            monitor._update_apply()

    def configure(self, document):
        session = self.session
        if session is not None and not session.closed:
            session.configure(document.get('vision', {}))

    def set_permissions(self, enabled, screen, camera):
        if not all(type(value) is bool for value in (enabled, screen, camera)):
            raise ValueError('Invalid capture permissions.')
        self.enabled = enabled
        self._allowed_sources = frozenset(source for source, permitted in
                                          (('screen', screen), ('webcam', camera)) if enabled and permitted)
        self.window.automation.policy._native_allowed_sources = self._allowed_sources
        self.button.setEnabled(enabled and not self.closed)
        session = self.session
        if session is not None:
            session.set_allowed_sources(self._allowed_sources)
        monitors = getattr(session, '_native_monitors', self.monitors) if session is not None else self.monitors
        for monitor in monitors:
            monitor.set_permissions(self._allowed_sources)

    def retire_settings(self):
        # A saved provider change invalidates prior frames as well as captures.
        self.set_permissions(False, False, False)
        for monitor in self.monitors:
            monitor.close()

    def open(self):
        self.tick()
        if (self.closed or not self.enabled or self.window._closing
                or getattr(self.window, '_settings_waiting', False)):
            return None
        session = self.session
        if session is None or session.closed and session.settled:
            policy = self.window.automation.policy
            session = self.session_factory(self.registry_factory)
            document = getattr(policy, '_settings_document', None) or {}
            session.configure(document.get('vision', {}))
            session.set_allowed_sources(getattr(policy, '_native_allowed_sources', self._allowed_sources))
            policy.vision_session = session
        if session.closed or session.halted:
            return None
        for monitor in tuple(self.monitors):
            if monitor.closed and monitor.settled:
                self.monitors.remove(monitor)
                monitor.session._native_monitors.discard(monitor)
                monitor.deleteLater()
        if len(self.monitors) >= 8:
            return None
        version = (self.window._settings_document or {}).get('version', 0)
        monitor = self.monitor_factory(session, parent=self.window, language=self.window.language,
                                       save_defaults=self._save_defaults, settings_version=version)
        permissions = getattr(monitor, 'set_permissions', None)
        if permissions is not None:
            permissions(getattr(self.window.automation.policy, '_native_allowed_sources', self._allowed_sources))
        self.monitors.append(monitor)
        monitor.show()
        return monitor

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.button.setEnabled(False)
        for monitor in self.monitors:
            monitor.close()
        peers = self.window.automation.policy._settings_peers
        if not any(peer is not self.window and not peer._closing for peer in peers):
            self._closing_session = self.session
            if self._closing_session is not None:
                self._closing_session.close()
        self._writer.shutdown(wait=False)

    def shutdown(self, timeout=3):
        deadline = time.monotonic() + max(0, timeout)
        self.close()
        if self._save is not None:
            wait((self._save[1],), timeout=max(0, deadline - time.monotonic()))
            self._finish_save()
        if self._save is None:
            self._writer.shutdown(wait=True)
        for monitor in self.monitors:
            if monitor.inventory is not None:
                monitor.inventory.close(timeout=max(0, deadline - time.monotonic()))
                monitor.tick()
        session_clean = (self._closing_session is None
                         or self._closing_session.shutdown(max(0, deadline - time.monotonic())))
        return session_clean and self._save is None and all(monitor.settled for monitor in self.monitors)
