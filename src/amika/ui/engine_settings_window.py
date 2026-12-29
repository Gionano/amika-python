"""Independent optional-engine review window with retained cleanup ownership."""

import time

from PySide6.QtCore import QObject, QSignalBlocker, QThreadPool, QTimer, Signal
from PySide6.QtWidgets import QApplication, QDialog, QHBoxLayout, QPushButton, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from amika.setup.installer_handoff import (ComponentExit, InstallerHandoff, clear_installer_handoff,
                                           component_exit)
from .engine_widgets import NAMES
from .preferences_controls import Card, PreferenceCombo, label, role
from .preferences_theme import PreferencesTheme


_RESULTS = {
    'installed': ('Installed and verified', 'Terpasang dan terverifikasi'),
    'skipped': ('Skipped', 'Dilewati'),
    'blocked': ('Blocked by setup requirements', 'Persyaratan belum terpenuhi'),
    'incomplete': ('Incomplete', 'Belum selesai'),
    'failed': ('Failed', 'Gagal'),
}


class EngineSettingsWindow(QDialog):
    settings_saved = Signal(object)

    def __init__(self, paths, parent=None, *, language='en', runtime_factory=None,
                 form_factory=None, handoff: InstallerHandoff | None = None, installer_only=False):
        super().__init__(parent)
        from amika.setup.engine_runtime import EngineSettingsRuntime
        from .engine_settings_form import EngineSettingsForm

        app = QApplication.instance()
        selection = getattr(app, 'deferred_components', None)
        if handoff is None and not installer_only and selection and selection[0] == paths.root:
            handoff = selection[1]
            app.deferred_components = None
        self.runtime = (runtime_factory or EngineSettingsRuntime)(root=paths.root)
        self._root, self._handoff = paths.root, handoff
        self._cleanup = None
        if hasattr(self.runtime, 'settings_saved'):
            self.runtime.settings_saved.connect(self.settings_saved)
        if isinstance(self.runtime, QObject):
            self.runtime.setParent(self)
        self.form = (form_factory or EngineSettingsForm)(runtime=self.runtime,
                                                        language=language, parent=self)
        self._closed = False
        self.retained_owners = []
        if installer_only and handoff is None:
            raise ValueError('A component selection is required.')
        self.installer_only = installer_only
        self._results = {}
        self._summary_accepted = False
        self._cleanup_failed = False
        self._language = language
        self.theme = PreferencesTheme(self, getattr(getattr(parent, 'theme', None), 'mode', 'system'))
        available = self.screen().availableGeometry()
        self.resize(min(834, available.width() - 32), min(820, available.height() - 56))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 16, 16)
        layout.setSpacing(12)
        header = QHBoxLayout()
        self.heading = label(role='heading')
        header.addWidget(self.heading, 1)
        if handoff is not None:
            self.language_choice = PreferenceCombo()
            self.language_choice.setObjectName('componentLanguage')
            self.language_choice.addItem('English', 'en')
            self.language_choice.addItem('Bahasa Indonesia', 'id')
            self.language_choice.setCurrentIndex(self.language_choice.findData(language))
            self.language_choice.currentIndexChanged.connect(
                lambda: self.set_language(self.language_choice.currentData()))
            header.addWidget(self.language_choice)
        layout.addLayout(header)
        self.banner = label()
        layout.addWidget(self.banner)
        self.pages = QStackedWidget()
        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(self.form)
        self.pages.addWidget(self.scroll)
        layout.addWidget(self.pages, 1)
        actions = QHBoxLayout()
        self.next_button = QPushButton()
        self.next_button.setObjectName('nextComponent')
        self.next_button.clicked.connect(self._next_component)
        actions.addWidget(self.next_button)
        self.next_button.setVisible(handoff is not None and len(handoff.engines) > 1)
        self.back_button = QPushButton()
        self.back_button.clicked.connect(self._back)
        actions.addWidget(self.back_button)
        self.back_button.hide()
        actions.addStretch()
        self.continue_button = QPushButton()
        self.continue_button.setObjectName('componentContinue')
        self.continue_button.setAutoDefault(False)
        if installer_only:
            self.continue_button.setProperty('variant', 'primary')
            self.continue_button.clicked.connect(self._continue)
            self._build_summary()
        else:
            self.continue_button.clicked.connect(self.close)
        actions.addWidget(self.continue_button)
        layout.addLayout(actions)
        self.set_language(language)
        if hasattr(self.form, 'outcome_changed'):
            self.form.outcome_changed.connect(self._outcome)
            self.form.storage_changed.connect(self._results.clear)
            self.form.action_requested.connect(self._reveal)
        if handoff is not None:
            self.form.action_requested.connect(self._sync_actions)
            self.runtime.event.connect(self._sync_actions)
            self.form.poll_timer.timeout.connect(self._sync_actions)
            if not self.form.apply_handoff(handoff):
                self._outcome(handoff.engines[0], 'failed')

    def _reveal(self, operation, *_):
        if operation in ('install', 'recover', 'inspect'):
            QTimer.singleShot(0, self, lambda: self.scroll.ensureWidgetVisible(self.form.status, 0, 80))

    def set_language(self, language):
        self._language = language
        en = language == 'en'
        if getattr(self.form, 'language', language) != language:
            self.form.set_language(language)
        if self._handoff is None:
            self.setWindowTitle('Local engines' if en else 'Mesin lokal')
            self.banner.setText('Choose an engine to review hardware, storage and downloads.' if en else
                                'Pilih mesin untuk meninjau perangkat, penyimpanan, dan unduhan.')
            self.continue_button.setText('Close' if en else 'Tutup')
        else:
            self.setWindowTitle('Component setup' if en else 'Penyiapan komponen')
            with QSignalBlocker(self.language_choice):
                self.language_choice.setCurrentIndex(self.language_choice.findData(language))
            self.language_choice.setAccessibleName('Language' if en else 'Bahasa')
            selection = ' + '.join(NAMES[key] for key in self._handoff.engines)
            self._selection_text = (f'Selected in Setup — {selection}. Review and approve each download separately.'
                                    if en else f'Dipilih saat pemasangan — {selection}. Tinjau dan setujui setiap unduhan secara terpisah.')
            self.next_button.setText('Review next component' if en else 'Tinjau komponen berikutnya')
            self.back_button.setText('Back to review' if en else 'Kembali ke tinjauan')
            if self.installer_only:
                self.continue_button.setText('View summary' if en else 'Lihat ringkasan')
            else:
                self.continue_button.setText('Continue to Amika' if en else 'Lanjut ke Amika')
            self._sync_actions()
        self.heading.setText(self.windowTitle())
        if self.pages.currentIndex() == 1:
            self._render_summary()

    def _outcome(self, engine, state):
        if self._closed or self._handoff is None or engine not in self._handoff.engines:
            return
        if state in ('installed', 'blocked', 'failed'):
            self._results[engine] = state
        elif state in ('installing', 'paused', 'pending'):
            self._results[engine] = 'incomplete'
        elif state == 'absent' and self._results.get(engine) == 'installed':
            self._results.pop(engine)
        elif state in ('absent', 'selected') and self._results.get(engine) == 'blocked':
            self._results.pop(engine)

    def component_results(self, *, preview=False):
        missing = 'skipped' if self._summary_accepted or preview else 'incomplete'
        return {key: self._results.get(key, missing) for key in self._handoff.engines}

    def exit_code(self):
        if self._cleanup_failed:
            return ComponentExit.FAILED
        return component_exit(self.component_results())

    def _build_summary(self):
        summary = QWidget()
        layout = QVBoxLayout(summary)
        layout.setContentsMargins(0, 0, 8, 0)
        self.result_labels = {}
        for key in self._handoff.engines:
            card = Card()
            card.body.addWidget(label(NAMES[key], 'title'))
            self.result_labels[key] = label()
            card.body.addWidget(self.result_labels[key])
            layout.addWidget(card)
        self.summary_note = label()
        layout.addWidget(self.summary_note)
        layout.addStretch()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(summary)
        self.pages.addWidget(scroll)

    def _continue(self):
        if self._leave_blocked() or self.runtime.work_pending:
            return
        if self.pages.currentIndex() == 0:
            self.pages.setCurrentIndex(1)
            self._render_summary()
        else:
            self._summary_accepted = True
            self.accept()

    def _render_summary(self):
        en = self._language == 'en'
        self.heading.setText('Installation summary' if en else 'Ringkasan pemasangan')
        self.banner.setText('Amika core is installed.' if en else 'Inti Amika sudah terpasang.')
        for key, result in self.component_results(preview=True).items():
            widget = self.result_labels[key]
            widget.setText(_RESULTS[result][0 if en else 1])
            role(widget, 'positive' if result == 'installed' else
                 'subtle' if result == 'skipped' else 'warning')
        self.summary_note.setText('You can verify files or resume setup in Settings → Local engines.' if en else
                                  'Verifikasi berkas atau lanjutkan penyiapan di Pengaturan → Mesin lokal.')
        self.next_button.hide()
        self.back_button.show()
        self.continue_button.setText('Return to installer' if en else 'Kembali ke pemasang')

    def _back(self):
        self.pages.setCurrentIndex(0)
        self.back_button.hide()
        self.next_button.setVisible(len(self._handoff.engines) > 1)
        self.set_language(self._language)

    def _leave_blocked(self):
        return (not self._closed and self._handoff is not None
                and self.runtime.active_operation in ('install', 'save_storage'))

    def _sync_actions(self, *_):
        if self._closed:
            return
        blocked = self._leave_blocked()
        self.continue_button.setEnabled(not blocked and not (self.installer_only and self.runtime.work_pending))
        if self.pages.currentIndex() == 1:
            return
        if len(self._handoff.engines) > 1:
            self.next_button.setEnabled(not self.runtime.busy)
        message = ('Wait for completion or choose Cancel work before continuing.'
                   if self.form.language == 'en' else
                   'Tunggu hingga selesai atau pilih Batalkan pekerjaan sebelum melanjutkan.')
        self.banner.setText(message if blocked else self._selection_text)

    def _next_component(self):
        if not self.runtime.busy:
            engines = self._handoff.engines
            current = self.form.engine.currentData()
            index = engines.index(current) + 1 if current in engines else 0
            other = engines[index % len(engines)]
            self.form.apply_handoff(InstallerHandoff((other,), self._handoff.sdcpp_variant))

    @property
    def closed(self):
        return self._closed

    def done(self, result):
        if self._leave_blocked():
            return
        self._close_runtime()
        super().done(result)

    def closeEvent(self, event):
        if self._leave_blocked():
            event.ignore()
            return
        self._close_runtime()
        super().closeEvent(event)

    def _close_runtime(self):
        if self._closed:
            return
        self._closed = True
        clear_selection = self._handoff is not None and (
            not self.installer_only or self.exit_code() == ComponentExit.INSTALLED
            or self._summary_accepted and self.exit_code() == ComponentExit.SKIPPED)
        if clear_selection:
            root, handoff = self._root, self._handoff

            def clear():
                try:
                    clear_installer_handoff(root, expected=handoff)
                except OSError:
                    self._cleanup_failed = True

            self._cleanup = QThreadPool(self)
            self._cleanup.start(clear)
        try:
            self.form.close_runtime()
            clean = self.runtime.close()
        except Exception:
            clean = False
        if not clean and all(owner is not self.runtime for owner in self.retained_owners):
            self.retained_owners.append(self.runtime)
        elif clean and isinstance(self.runtime, QObject):
            self.runtime.setParent(self)

    def shutdown(self, timeout=3):
        self._close_runtime()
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
        if self._cleanup is not None:
            clean = self._cleanup.waitForDone(int(max(0, deadline - time.monotonic()) * 1000)) and clean
        return bool(clean) and not self._cleanup_failed
