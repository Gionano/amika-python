"""Independent optional-engine review window with retained cleanup ownership."""

import time

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QDialog, QPushButton, QScrollArea, QVBoxLayout


class EngineSettingsWindow(QDialog):
    def __init__(self, paths, parent=None, *, language='en', runtime_factory=None,
                 form_factory=None):
        super().__init__(parent)
        from amika.setup.engine_runtime import EngineSettingsRuntime
        from .engine_settings_form import EngineSettingsForm

        self.runtime = (runtime_factory or EngineSettingsRuntime)(root=paths.root)
        if isinstance(self.runtime, QObject):
            self.runtime.setParent(self)
        self.form = (form_factory or EngineSettingsForm)(runtime=self.runtime,
                                                        language=language, parent=self)
        self._closed = False
        self.retained_owners = []
        self.setWindowTitle('Local engines' if language == 'en' else 'Mesin lokal')
        from .theme import APP_STYLESHEET
        self.setStyleSheet(APP_STYLESHEET)
        self.resize(780, 740)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.form)
        layout.addWidget(scroll, 1)
        close = QPushButton('Close' if language == 'en' else 'Tutup', self)
        close.clicked.connect(self.close)
        layout.addWidget(close)

    @property
    def closed(self):
        return self._closed

    def closeEvent(self, event):
        self._closed = True
        try:
            self.form.close_runtime()
            clean = self.runtime.close()
        except Exception:
            clean = False
        if not clean and all(owner is not self.runtime for owner in self.retained_owners):
            self.retained_owners.append(self.runtime)
        elif clean and isinstance(self.runtime, QObject):
            self.runtime.setParent(self)
        event.accept()

    def shutdown(self, timeout=3):
        self.close()
        deadline = time.monotonic() + max(0, timeout)
        try:
            clean = self.runtime.shutdown(timeout=max(0, deadline - time.monotonic()))
        except Exception:
            clean = False
        if clean:
            self.retained_owners.clear()
            if isinstance(self.runtime, QObject):
                self.runtime.setParent(self)
        elif all(owner is not self.runtime for owner in self.retained_owners):
            self.retained_owners.append(self.runtime)
        return bool(clean)
