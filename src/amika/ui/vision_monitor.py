"""Native opt-in vision monitor, sharing source ownership across chat windows."""

from uuid import uuid4
import weakref

from PySide6.QtCore import QBuffer, QIODevice, Qt, QTimer
from PySide6.QtGui import QImageReader, QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout,
                              QLabel, QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget)

from amika.desktop.capture import set_capture_exclusion
from amika.vision.camera_inventory import CameraInventoryWorker
from amika.vision.session import VisionSession


def _preview(image):
    """Read dimensions before allocating a bounded GUI preview."""
    if type(image) is not bytes or not 1 <= len(image) <= 8 * 1024 * 1024:
        return None
    buffer = QBuffer()
    buffer.setData(image)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer, b'jpeg')
    size = reader.size()
    if not 1 <= size.width() <= 1280 or not 1 <= size.height() <= 720:
        return None
    decoded = reader.read()
    return None if decoded.isNull() else QPixmap.fromImage(decoded)


class VisionMonitor(QWidget):
    def __init__(self, session, *, language='en', parent=None,
                 affinity_factory=set_capture_exclusion, camera_inventory=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.session, self.language = session, language
        self.identity = uuid4().hex
        self.closed = False
        self.affinity_factory, self.camera_inventory = affinity_factory, camera_inventory
        self.affinity = None
        self.inventory = None
        self._preview_ids = {}
        self._allowed_sources = getattr(session, '_native_allowed_sources', frozenset(('screen', 'webcam')))
        if not hasattr(session, '_native_monitors'):
            session._native_monitors = weakref.WeakSet()
        session._native_monitors.add(self)
        self.setWindowTitle('Vision monitor' if language == 'en' else 'Monitor penglihatan')
        self.resize(740, 720)
        layout = QVBoxLayout(self)
        notice = QLabel('Choose a screen region or camera. Images are sent to your configured vision provider.'
            if language == 'en' else 'Pilih area layar atau kamera. Gambar dikirim ke penyedia vision yang diatur.')
        notice.setWordWrap(True)
        layout.addWidget(notice)
        self.affinity_label = QLabel()
        self.affinity_label.setWordWrap(True)
        layout.addWidget(self.affinity_label)
        self.controls, self.previews, self.statuses, self.descriptions = {}, {}, {}, {}
        screen = QGroupBox('Screen' if language == 'en' else 'Layar')
        screen_layout = QGridLayout(screen)
        self.region = []
        for column, (label, default, minimum, maximum) in enumerate((
                ('Left', 0, -32768, 32767), ('Top', 0, -32768, 32767),
                ('Width', 1280, 1, 4096), ('Height', 720, 1, 4096))):
            spin = QSpinBox()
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
        enabled = QCheckBox('Continuous' if self.language == 'en' else 'Berkelanjutan')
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
        description.setTextFormat(Qt.TextFormat.PlainText)
        description.setWordWrap(True)
        layout.addWidget(status, start + 2, 0, 1, 4)
        layout.addWidget(description, start + 3, 0, 1, 4)
        self.controls[name] = {'enabled': enabled, 'inspect': inspect}
        self.previews[name], self.statuses[name], self.descriptions[name] = preview, status, description

    def selection(self, source):
        return tuple(spin.value() for spin in self.region) if source == 'screen' else self.cameras.currentData()

    def permitted(self, source):
        return (source in self._allowed_sources
                and not getattr(self.session, '_native_settings_pending', False)
                and source in getattr(self.session, '_native_allowed_sources', ('screen', 'webcam')))

    def set_permissions(self, allowed_sources):
        self._allowed_sources = frozenset(allowed_sources)
        for source in self.controls:
            if not self.permitted(source):
                self.session.cancel_inspection(source)
                self.session.set_source(source, False)
                self.previews[source].clear()
                self.descriptions[source].clear()
        if not self.permitted('webcam'):
            if self.inventory is not None:
                self.inventory.cancel()
            self.cameras.clear()
        self.refresh_cameras.setEnabled(self.permitted('webcam') and self.inventory is None)
        self.refresh()

    def _toggle(self, source, enabled):
        if self.closed or enabled and not self.permitted(source):
            return
        if not self.session.set_source(source, enabled, self.selection(source)):
            self.controls[source]['enabled'].blockSignals(True)
            self.controls[source]['enabled'].setChecked(False)
            self.controls[source]['enabled'].blockSignals(False)
        self.refresh()

    def _changed(self, source):
        if not self.permitted(source):
            self.session.cancel_inspection(source)
            self.session.set_source(source, False)
            return
        self.session.cancel_inspection(source)
        if self.controls[source]['enabled'].isChecked():
            self.session.set_source(source, True, self.selection(source))

    def _cameras(self):
        # Enumeration is explicit metadata discovery; it does not start a camera.
        if self.closed or not self.permitted('webcam') or self.inventory is not None:
            return
        self.session.cancel_inspection('webcam')
        if self.controls['webcam']['enabled'].isChecked():
            self.controls['webcam']['enabled'].setChecked(False)
        self.refresh_cameras.setEnabled(False)
        self.inventory = CameraInventoryWorker(self.camera_inventory)

    @property
    def settled(self):
        return self.inventory is None or self.inventory.stopped

    def tick(self):
        if self.inventory is not None and self.inventory.stopped:
            result = self.inventory.result
            self.inventory = None
            if not self.closed and self.permitted('webcam'):
                self.cameras.clear()
                if result is not None and result[0] is True:
                    for label, identity in result[1]:
                        self.cameras.addItem(label, identity)
                self.refresh_cameras.setEnabled(True)

    def inspect(self, source):
        if self.closed or not self.permitted(source):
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
        self.affinity_label.setText('Monitor capture exclusion is enabled.' if applied
            else 'Monitor capture exclusion is unavailable. Keep this monitor outside the captured region.')
        self.timer.start()
        self.refresh()

    def refresh(self):
        self.tick()
        if self.closed:
            return
        for name, state in self.session.sources.items():
            slot = self.session.slots[name]
            permitted = self.permitted(name)
            if permitted and slot['selection'] is not None:
                if name == 'screen':
                    for spin, value in zip(self.region, slot['selection']):
                        spin.blockSignals(True)
                        spin.setValue(value)
                        spin.blockSignals(False)
                else:
                    self.cameras.blockSignals(True)
                    index = self.cameras.findData(slot['selection'])
                    if index < 0:
                        self.cameras.addItem('Selected camera', slot['selection'])
                        index = self.cameras.count() - 1
                    self.cameras.setCurrentIndex(index)
                    self.cameras.blockSignals(False)
            control = self.controls[name]['enabled']
            control.blockSignals(True)
            control.setChecked(slot['selection'] is not None)
            control.blockSignals(False)
            control.setEnabled(not self.session.halted and permitted)
            self.controls[name]['inspect'].setEnabled(not self.session.halted and permitted)
            status = ('cleanup' if self.session.halted else 'failed' if slot['error']
                      else state.snapshot()['freshness'])
            messages = {'cleanup': 'Capture cleanup needs attention. Close Amika and retry.',
                'failed': 'Vision is unavailable. Check the selected source and vision provider, then retry.',
                'off': 'Continuous vision is off.', 'expired': 'Waiting for a fresh image.',
                'waiting': 'Waiting for a description.', 'recent': 'Recent observation; the scene has changed.',
                'current': 'Current observation.'}
            self.statuses[name].setText(messages[status] if permitted else
                ('Capture is disabled in Settings.' if self.language == 'en'
                 else 'Pengambilan gambar dinonaktifkan di Pengaturan.'))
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
            result = slot['result']
            text = ('Fresh inspection: ' + result.description if result is not None and result.state == 'completed'
                    else state.context() or '')
            self.descriptions[name].setText(text)

    def closeEvent(self, event):
        if not self.closed:
            self.closed = True
            self.timer.stop()
            if self.inventory is not None:
                self.inventory.cancel()
            self.session.remove_monitor(self.identity)
            for preview in self.previews.values():
                preview.clear()
            for description in self.descriptions.values():
                description.clear()
        event.accept()


class VisionControl:
    """A chat owns its monitors; the policy retains the shared native session."""

    def __init__(self, window, registry_factory, *, session_factory=VisionSession,
                 monitor_factory=VisionMonitor):
        self.window, self.registry_factory = window, registry_factory
        self.session_factory, self.monitor_factory = session_factory, monitor_factory
        self.monitors = []
        self.closed = False
        self.enabled = True
        self._allowed_sources = frozenset(('screen', 'webcam'))
        self.button = QPushButton('Vision monitor' if window.language == 'en' else 'Monitor penglihatan')
        self.button.clicked.connect(self.open)

    @property
    def session(self):
        return getattr(self.window.automation.policy, 'vision_session', None)

    @property
    def settled(self):
        return (all(monitor.settled for monitor in self.monitors)
                and (self.session is None or self.session.presence.active or self.session.settled))

    @property
    def settings_settled(self):
        session = self.session
        monitors = getattr(session, '_native_monitors', self.monitors) if session is not None else self.monitors
        return (all(monitor.settled for monitor in monitors)
                and (session is None or session.settled and not session.halted))

    def tick(self):
        for monitor in self.monitors:
            monitor.tick()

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
        if (self.closed or not self.enabled or self.window._closing
                or getattr(self.window, '_settings_waiting', False)):
            return None
        session = self.session
        if session is None or session.closed and session.settled:
            session = self.session_factory(self.registry_factory)
            session.set_allowed_sources(getattr(self.window.automation.policy,
                                                '_native_allowed_sources', self._allowed_sources))
            self.window.automation.policy.vision_session = session
        if session.closed or session.halted:
            return None
        for monitor in tuple(self.monitors):
            if monitor.closed and monitor.settled:
                self.monitors.remove(monitor)
                monitor.deleteLater()
        if len(self.monitors) >= 8:
            return None
        monitor = self.monitor_factory(session, language=self.window.language)
        permissions = getattr(monitor, 'set_permissions', None)
        if permissions is not None:
            permissions(getattr(self.window.automation.policy, '_native_allowed_sources', self._allowed_sources))
        self.monitors.append(monitor)
        monitor.show()
        return monitor

    def close(self):
        self.closed = True
        self.button.setEnabled(False)
        for monitor in self.monitors:
            monitor.close()

    def shutdown(self, timeout=3):
        import time
        deadline = time.monotonic() + max(0, timeout)
        self.close()
        for monitor in self.monitors:
            if monitor.inventory is not None:
                monitor.inventory.close(timeout=max(0, deadline - time.monotonic()))
                monitor.tick()
        if self.session is None or self.session.presence.active:
            return all(monitor.settled for monitor in self.monitors)
        return (self.session.shutdown(max(0, deadline - time.monotonic()))
                and all(monitor.settled for monitor in self.monitors))
