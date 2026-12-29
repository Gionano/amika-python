"""Native settings drafts with worker-owned storage and explicit provider checks."""

from copy import deepcopy
import time

from PySide6.QtCore import QSignalBlocker, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QPushButton,
                              QScrollArea, QSizePolicy, QStackedWidget, QTabWidget, QVBoxLayout, QWidget)

from amika.settings.schema import SettingsError, empty_settings, validate_document

from .preferences_controls import Card, PreferenceCombo, Segments, label, prepare_page, vector_icon
from .preferences_theme import PreferencesTheme
from .settings_navigation import InformationPage, PAGES, SettingsNavigation


TEST_SLOTS = {'language': (), 'avatar': (), 'personality': (), 'voice': ('tts', 'surface', 'reflection', 'router'), 'hearing': ('stt',),
              'vision': ('vision', 'visionFilter'), 'pap': ('planner',),
              'memory': ('memoryWriter', 'memoryEmbedding'), 'privacy': (),
              'providers': ('llm', 'surface', 'reflection', 'router', 'planner', 'vision',
                            'visionFilter', 'stt', 'tts', 'memoryWriter', 'memoryEmbedding')}
FORM_TITLES = {'language': ('Language', 'Bahasa'), 'avatar': ('Avatar', 'Avatar'), 'personality': ('Personality', 'Kepribadian'), 'voice': ('Voice', 'Suara'),
               'hearing': ('Hearing', 'Pendengaran'), 'vision': ('Vision', 'Penglihatan'),
               'pap': ('Photos / PAP', 'Foto / PAP'), 'memory': ('Memory', 'Memori'),
               'privacy': ('Privacy', 'Privasi'), 'providers': ('Providers', 'Penyedia')}


def settings_runtime(paths):
    from amika.settings.runtime import SettingsRuntime
    return SettingsRuntime(paths)


def avatar_settings_runtime(parent, *, root):
    from amika.avatar.settings_runtime import AvatarSettingsRuntime
    return AvatarSettingsRuntime(parent, root=root)


def _settings_write_failure_text(failure, language):
    phase, operation, os_code = failure
    index = 0 if language == 'en' else 1
    phase_labels = {
        'prepare_journal': ('preparing the save journal', 'menyiapkan jurnal penyimpanan'),
        'commit_journal': ('committing the save journal', 'menyelesaikan jurnal penyimpanan'),
        'settings': ('updating the settings file', 'memperbarui berkas pengaturan'),
        'credentials': ('updating the encrypted credentials', 'memperbarui kredensial terenkripsi'),
        'storage': ('accessing local storage', 'mengakses penyimpanan lokal'),
    }
    operation_labels = {
        'mkdir': ('create folder', 'buat folder'),
        'open': ('open temporary file', 'buka berkas sementara'),
        'write': ('write temporary file', 'tulis berkas sementara'),
        'flush': ('flush temporary file', 'tulis buffer ke berkas sementara'),
        'fsync': ('sync temporary file', 'sinkronkan berkas sementara'),
        'close': ('close temporary file', 'tutup berkas sementara'),
        'replace': ('rename temporary file', 'ganti nama berkas sementara'),
        'read': ('read file', 'baca berkas'),
        'lock': ('acquire file lock', 'ambil kunci berkas'),
    }
    action = phase_labels[phase][index]
    message = (f'Settings save failed while {action}' if index == 0
               else f'Gagal menyimpan pengaturan saat {action}')
    details = []
    if operation is not None:
        details.append(operation_labels[operation][index])
    if os_code is not None:
        system, number = os_code
        details.append(f'{system} error {number}' if index == 0 else f'galat {system} {number}')
    return f"{message} ({', '.join(details)})." if details else f'{message}.'


def safe_settings_error(error, language='en'):
    from amika.settings.runtime import SettingsRuntimeError

    if isinstance(error, SettingsError):
        if language == 'en':
            return str(SettingsError(error.code))
        return {'CONFLICT': 'Pengaturan berubah. Muat ulang formulir ini sebelum mencoba lagi.',
                'ORIGIN_CHANGE': 'Ganti kredensial atau pilih penghapusan sebelum mengubah alamat.',
                'SECRET_STORAGE': 'Kredensial tidak dapat dibaca atau disimpan.',
                'STORAGE': 'Penyimpanan pengaturan belum tersedia.'}.get(
                    error.code, 'Pengaturan tidak dapat disimpan. Periksa formulir dan coba lagi.')
    if isinstance(error, SettingsRuntimeError):
        if error.code == 'STORAGE' and error.write_failure is not None:
            return _settings_write_failure_text(error.write_failure, language)
        if language == 'en':
            return str(SettingsRuntimeError(error.code))
        return {'TIMEOUT': 'Operasi pengaturan masih dihentikan. Coba pembersihan lagi.',
                'CLEANUP': 'Pembersihan pengaturan belum selesai. Tunggu dan coba pembersihan lagi.',
                'CLOSED': 'Pengaturan sudah ditutup.',
                'BUSY': 'Operasi pengaturan masih berjalan. Tunggu dan coba lagi.',
                'LOCK_BUSY': 'Operasi lain sedang menggunakan berkas pengaturan. Tunggu sebentar, lalu simpan lagi.',
                'STORAGE': 'Penyimpanan pengaturan belum tersedia. Periksa akses lalu coba lagi.'}.get(
                    error.code, 'Pengaturan belum selesai. Pertahankan formulir dan coba lagi.')
    return ('Settings could not finish. Preserve the draft and retry.' if language == 'en' else
            'Pengaturan belum selesai. Pertahankan formulir dan coba lagi.')


def provider_test_text(value, language='en'):
    if value.get('code') == 'UNSUPPORTED':
        return ('This slot does not support a settings test.' if language == 'en' else
                'Slot ini tidak mendukung uji pengaturan.')
    if value.get('available') is True:
        return 'Connection succeeded.' if language == 'en' else 'Koneksi berhasil.'
    return ('Connection failed. Check this form and retry.' if language == 'en' else
            'Koneksi gagal. Periksa formulir ini dan coba lagi.')


class LanguageForm(QWidget):
    """A language draft shares the optional forms' revision and reload contract."""

    changed = Signal(int)
    appearance_changed = Signal(str)

    def __init__(self, parent, language='en'):
        super().__init__(parent)
        self.step, self.revision, self.dirty = 'language', 0, False
        layout = QVBoxLayout(self)
        language_card = Card()
        self.label = label(role='title')
        self.language_choice = PreferenceCombo()
        self.language_choice.setObjectName('displayLanguage')
        self.language_choice.addItem('Bahasa Indonesia', 'id')
        self.language_choice.addItem('English', 'en')
        language_card.body.addWidget(self.label)
        language_card.body.addWidget(self.language_choice)
        layout.addWidget(language_card)
        appearance = Card()
        self.appearance = label(role='title')
        appearance.body.addWidget(self.appearance)
        self.theme_choice = PreferenceCombo()
        self._has_theme = False
        for value in ('system', 'light', 'dark'):
            self.theme_choice.addItem(value, value)
        self.themes = Segments(self.theme_choice, ('System', 'Light', 'Dark'))
        for i, icon in enumerate(('desktop', 'sun', 'moon')):
            self.themes.group.button(i).setIcon(vector_icon(icon))
        self.theme_note = label()
        appearance.body.addWidget(self.themes)
        appearance.body.addWidget(self.theme_note)
        layout.addWidget(appearance)
        layout.addStretch()
        self.language_choice.currentIndexChanged.connect(self._edited)
        self.theme_choice.currentIndexChanged.connect(self._edited)
        self.theme_choice.currentIndexChanged.connect(
            lambda: self.appearance_changed.emit(self.theme_choice.currentData()))
        self.set_language(language)
        prepare_page(self)

    def _edited(self, *_):
        self.revision += 1
        self.dirty = True
        self.changed.emit(self.revision)

    def load(self, document):
        language = document.get('ui', {}).get('language', 'id')
        if language not in ('id', 'en'):
            raise SettingsError()
        previous = self.language_choice.blockSignals(True)
        try:
            self.language_choice.setCurrentIndex(self.language_choice.findData(language))
        finally:
            self.language_choice.blockSignals(previous)
        self._has_theme = 'theme' in document.get('ui', {})
        theme = document.get('ui', {}).get('theme', 'system')
        with QSignalBlocker(self.theme_choice):
            self.theme_choice.setCurrentIndex(self.theme_choice.findData(theme))
        self.themes.sync()
        self.appearance_changed.emit(theme)
        self.revision += 1
        self.dirty = False

    def values(self):
        ui = {'language': self.language_choice.currentData()}
        theme = self.theme_choice.currentData()
        if self._has_theme or theme != 'system':
            ui['theme'] = theme
        return {'ui': ui}

    def clear_secrets(self):
        pass

    def set_language(self, language):
        self.setWindowTitle('Language' if language == 'en' else 'Bahasa')
        self.label.setText('Display language' if language == 'en' else 'Bahasa tampilan')
        self.language_choice.setAccessibleName(self.label.text())
        en = language == 'en'
        self.appearance.setText('Appearance' if en else 'Tampilan')
        self.themes.translate(('System', 'Light', 'Dark') if en else ('Sistem', 'Terang', 'Gelap'))
        self.theme_note.setText('System follows your Windows color mode.' if en else
                                'Sistem mengikuti mode warna Windows.')

    def snapshot(self):
        return dict(step=self.step, revision=self.revision, dirty=self.dirty)


class SettingsWindow(QDialog):
    """A save never rebases another dirty draft or implicitly contacts a provider."""

    # An accepted durable snapshot notification also covers explicit reads and
    # recovered admitted saves; it does not imply that this dialog wrote a file.
    saved = Signal(object)
    privacy_saved = Signal(object)
    avatar_saved = Signal(object)

    def __init__(self, paths, parent=None, *, language='en', runtime_factory=None,
                 avatar_runtime_factory=None, engine_window_factory=None):
        super().__init__(parent)
        from .settings_forms import PersonalityForm, SettingsForms
        from .avatar_settings_form import AvatarSettingsForm
        self.paths, self.language = paths, language
        self._engine_window_factory = engine_window_factory
        self.engine_window = None
        self._engine_owners = []
        self.runtime = (runtime_factory or settings_runtime)(paths)
        self.document = empty_settings()
        self.forms = SettingsForms(self, language=language)
        self.vision_form = self.forms.form('vision')
        self.vision_form.find_cameras.clicked.connect(self._discover_cameras)
        self.avatar_form = AvatarSettingsForm(self, language=language)
        self.personality_form = PersonalityForm(self, language=language)
        self.forms.forms = {'language': LanguageForm(self, language), 'avatar': self.avatar_form,
                            'personality': self.personality_form, **self.forms.forms}
        self._steps = tuple(self.forms.forms)
        self._settings_steps = tuple(step for step in self._steps if step != 'avatar')
        self._versions = dict.fromkeys(self._steps, 0)
        self._pending = None
        self._ready = self._closing = False
        self._avatar_ready = False
        self._avatar_snapshot = self._avatar_version = None
        self._avatar_pending = None
        self._avatar_requests = {}
        self._avatar_initial_started = False
        self.avatar_runtime = (avatar_runtime_factory or avatar_settings_runtime)(self, root=paths.root)
        self.avatar_runtime.event.connect(self._avatar_event)
        self.retained_owners = []
        self.setWindowTitle(self.text('Amika Settings', 'Pengaturan Amika'))
        self.theme = PreferencesTheme(self)
        self.forms.form('language').appearance_changed.connect(self._apply_theme)
        available = self.screen().availableGeometry()
        self.resize(min(1040, available.width() - 32), min(760, available.height() - 56))
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.navigation = SettingsNavigation(self, language)
        self.search = self.navigation.search
        self.engines_button = self.navigation.buttons['engines']
        self.navigation.selected.connect(self._navigate)
        outer.addWidget(self.navigation)
        self.theme.changed.connect(self._update_icons)
        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(0)
        outer.addLayout(content, 1)
        layout = QVBoxLayout()
        layout.setContentsMargins(24, 20, 16, 8)
        layout.setSpacing(8)
        content.addLayout(layout, 1)
        self.heading = label(role='heading')
        self.description = label()
        layout.addWidget(self.heading)
        layout.addWidget(self.description)
        layout.addSpacing(8)
        self.pages = QStackedWidget()
        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()
        self.tabs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Expanding)
        self.tabs.setDocumentMode(True)
        self.tabs.setObjectName('settingsForms')
        for step, form in self.forms.forms.items():
            scroll = QScrollArea()
            scroll.setObjectName('page_' + step)
            scroll.setWidgetResizable(True)
            scroll.setWidget(form)
            self.tabs.addTab(scroll, self.text(*FORM_TITLES[step]))
        self.pages.addWidget(self.tabs)
        self.info = {}
        from .update_controls import UpdatesPage
        for key in ('desktop', 'updates', 'about'):
            page = UpdatesPage(language) if key == 'updates' else InformationPage(key, parent, language)
            self.info[key] = page
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setWidget(page)
            self.pages.addWidget(scroll)
        self._page = 'language'
        layout.addWidget(self.pages, 1)
        self.tests = QWidget()
        test_row = QHBoxLayout(self.tests)
        test_row.setContentsMargins(0, 0, 8, 8)
        test_row.setSpacing(8)
        self.test_slot = PreferenceCombo()
        self.test_button = QPushButton()
        test_row.addWidget(self.test_slot)
        test_row.addWidget(self.test_button)
        test_row.addStretch()
        layout.addWidget(self.tests)
        footer = QFrame()
        footer.setObjectName('preferencesFooter')
        actions = QVBoxLayout(footer)
        actions.setContentsMargins(24, 10, 24, 14)
        actions.setSpacing(8)
        self.status = label(self.text('Loading saved settings…', 'Membaca pengaturan tersimpan…'))
        self.status.setObjectName('settingsStatus')
        actions.addWidget(self.status)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.save_button = QPushButton()
        self.reload_button = QPushButton()
        self.cancel_button = QPushButton()
        self.close_button = QPushButton()
        self.retry_button = QPushButton()
        self.save_button.setProperty('variant', 'primary')
        self.reload_button.setProperty('variant', 'subtle')
        self.retry_button.setProperty('variant', 'subtle')
        self.close_button.setProperty('variant', 'subtle')
        row.addWidget(self.reload_button)
        row.addWidget(self.retry_button)
        row.addStretch()
        row.addWidget(self.close_button)
        row.addWidget(self.cancel_button)
        row.addWidget(self.save_button)
        actions.addLayout(row)
        content.addWidget(footer)
        for key in ('save', 'cancel', 'reload', 'retry', 'close', 'test'):
            button = getattr(self, key + '_button')
            button.setObjectName('settings_' + key)
            button.setAutoDefault(False)
        self._translate_actions()
        self.save_button.clicked.connect(self.save_selected)
        self.reload_button.clicked.connect(self.reload_selected)
        self.cancel_button.clicked.connect(self.discard_selected)
        self.close_button.clicked.connect(self.close)
        self.test_button.clicked.connect(self.test_selected)
        self.retry_button.clicked.connect(self.retry_cleanup)
        self.avatar_form.discover_requested.connect(self.discover_avatar)
        self.avatar_form.import_requested.connect(self.import_avatar)
        self.avatar_form.validate_requested.connect(self.validate_avatar)
        for step, form in self.forms.forms.items():
            form.changed.connect(lambda revision, current=step: self._form_changed(current))
        self.tabs.currentChanged.connect(self._tab_changed)
        self.timer = QTimer(self)
        self.timer.setInterval(15)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self._tab_changed()
        self._submit('load', None, initial=True)

    def text(self, english, indonesian):
        return english if self.language == 'en' else indonesian

    def set_language(self, language):
        if language not in ('id', 'en'):
            raise SettingsError()
        self.language = language
        self.setWindowTitle(self.text('Amika Settings', 'Pengaturan Amika'))
        self._translate_actions()
        self.navigation.set_language(language)
        self._update_heading()
        for page in self.info.values():
            page.set_language(language)
        if self.engine_window is not None and not self.engine_window.closed:
            if hasattr(self.engine_window, 'set_language'):
                self.engine_window.set_language(language)
        self.forms.set_language(language)
        for index, step in enumerate(self._steps):
            self.tabs.setTabText(index, self.text(*FORM_TITLES[step]))
        from .settings_forms import SLOT_LABELS
        for index in range(self.test_slot.count()):
            self.test_slot.setItemText(index, self.text(*SLOT_LABELS[self.test_slot.itemData(index)]))
        self._buttons()

    def _translate_actions(self):
        for button, english, indonesian in (
                (self.save_button, 'Save changes', 'Simpan perubahan'),
                (self.reload_button, 'Reload', 'Muat ulang'),
                (self.cancel_button, 'Cancel', 'Batal'),
                (self.close_button, 'Close', 'Tutup'),
                (self.retry_button, 'Retry cleanup', 'Ulangi pembersihan')):
            button.setText(self.text(english, indonesian))
        self.cancel_button.setToolTip(self.text('Discard changes on this page', 'Buang perubahan di halaman ini'))
        self.test_slot.setAccessibleName(self.text('Provider to test', 'Penyedia yang diuji'))

    def _apply_theme(self, mode):
        self.theme.set_mode(mode)
        if self.engine_window is not None and not self.engine_window.closed:
            if hasattr(self.engine_window, 'theme'):
                self.engine_window.theme.set_mode(mode)

    def _update_icons(self):
        self.navigation.update_icons(self.theme.colors)

    def _update_heading(self):
        title, description, _ = PAGES[self._page]
        self.heading.setText(self.text(*title))
        self.description.setText(self.text(*description))

    def _navigate(self, page):
        if page == 'engines':
            self.open_engines()
            return
        if page in self.info:
            if self._pending is not None and self._pending['operation'] == 'test':
                self._form_changed(self._pending['step'])
            self._page = page
            self.pages.setCurrentIndex(1 + tuple(self.info).index(page))
            if self.info[page].tray is not None:
                self.info[page].tray.refresh()
            self._update_heading()
            self._update_icons()
            self._buttons()
            return
        index = self._steps.index(page)
        if index == self.tabs.currentIndex() and self._page != page:
            self._tab_changed()
        else:
            self.tabs.setCurrentIndex(index)
        query = self.search.text().strip().casefold()
        if query and page == 'vision' and query not in ('camera', 'kamera', 'vision'):
            self.vision_form.vision_advanced.toggle.setChecked(True)
        if query and page == 'pap':
            form = self.forms.form('pap')
            if query in ('account', 'akun', 'cloudflare', 'token'):
                form.cloud_options.toggle.setChecked(True)
            elif query in ('workflow', 'alur', 'reference', 'referensi', 'json', 'files', 'berkas'):
                form.file_options.toggle.setChecked(True)

    def open_engines(self):
        if self._closing:
            return False
        for owner in tuple(self._engine_owners):
            if not owner.closed:
                continue
            try:
                clean = owner.shutdown(timeout=0)
            except Exception:
                clean = False
            if not clean:
                self.status.setText(self.text('Local engine cleanup is pending. Retry after it stops.',
                                              'Pembersihan mesin lokal belum selesai. Coba setelah berhenti.'))
                return False
            self._engine_owners.remove(owner)
            owner.deleteLater()
        if self.engine_window is None or self.engine_window.closed:
            from .engine_settings_window import EngineSettingsWindow
            factory = self._engine_window_factory or EngineSettingsWindow
            self.engine_window = factory(self.paths, self, language=self.language)
            if hasattr(self.engine_window, 'settings_saved'):
                self.engine_window.settings_saved.connect(self._engine_storage_saved)
            self._engine_owners.append(self.engine_window)
        self.engine_window.show()
        self.engine_window.raise_()
        self.engine_window.activateWindow()
        return True

    def _engine_storage_saved(self, document):
        if self._closing or document['version'] <= self.document['version']:
            return
        self.document = deepcopy(document)
        self._refresh_clean_forms(document)
        self.saved.emit(deepcopy(document))

    def _refresh_clean_forms(self, document, *, skip=None):
        for step in self._settings_steps:
            form = self.forms.form(step)
            if step != skip and not form.dirty:
                form.load(document)
                self._versions[step] = document['version']

    @property
    def ready(self):
        return self._ready and not self._closing and not getattr(self.runtime, 'halted', False)

    @property
    def closed(self):
        return self._closing

    @property
    def busy(self):
        return (self._pending is not None or self._avatar_pending is not None
                or bool(getattr(self.runtime, 'busy', False)) or self.avatar_runtime.busy)

    def selected_step(self):
        return self._steps[self.tabs.currentIndex()]

    def _tab_changed(self, *_):
        self.pages.setCurrentWidget(self.tabs)
        self._page = self.selected_step()
        self.navigation.activate(self._page)
        self._update_heading()
        self._update_icons()
        if self._pending is not None and self._pending['operation'] == 'test':
            self._form_changed(self._pending['step'])
        self.test_slot.clear()
        from .settings_forms import SLOT_LABELS
        for slot in TEST_SLOTS[self.selected_step()]:
            self.test_slot.addItem(self.text(*SLOT_LABELS[slot]), slot)
        self._buttons()

    def _buttons(self):
        editing = self._page not in self.info
        for widget in (self.save_button, self.cancel_button, self.reload_button, self.retry_button):
            widget.setVisible(editing)
        avatar = self.selected_step() == 'avatar'
        self.tests.setVisible(editing and (avatar or self.test_slot.count() > 0))
        active = self.ready and not self.busy and (not avatar or self._avatar_ready)
        self.save_button.setEnabled(active and editing)
        self.reload_button.setEnabled(not self._closing and not self.busy)
        self.cancel_button.setEnabled(active and editing)
        self.test_button.setText(self.text('Validate selected avatar', 'Validasi avatar terpilih') if avatar
                                 else self.text('Test selected provider', 'Uji penyedia terpilih'))
        self.test_button.setEnabled(active and (avatar or self.test_slot.count() > 0))
        self.test_slot.setVisible(self.test_slot.count() > 0)
        self.test_button.setVisible(avatar or self.test_slot.count() > 0)
        self.close_button.setEnabled(not self._closing)
        recovering_avatar = (avatar and self._pending is None and self._avatar_pending is None
                             and not getattr(self.avatar_runtime, 'work_pending', self.avatar_runtime.busy))
        self.retry_button.setEnabled(not self._closing and (not self.busy or recovering_avatar))
        self.vision_form.find_cameras.setEnabled(self.ready and not self.busy)
        self.avatar_form.set_busy(self._closing or self.busy)

    def _form_changed(self, step):
        if step == 'avatar' and self._avatar_pending is not None:
            if self._avatar_pending['operation'] in ('discover', 'import', 'validate'):
                self._avatar_pending['invalidated'] = True
                self.avatar_runtime.cancel()
        if self._pending is not None and self._pending['operation'] == 'test' and self._pending['step'] == step:
            self._pending['invalidated'] = True
            cancel = getattr(self.runtime, 'cancel_test', None)
            if cancel is not None:
                try:
                    cancel()
                except Exception:
                    self.status.setText(safe_settings_error(SettingsError(), self.language))

    def _submit(self, operation, payload, *, initial=False):
        if (self._closing or self._pending is not None or self._avatar_pending is not None
                or self.avatar_runtime.busy):
            return False
        step = self.selected_step()
        form = self.forms.form(step)
        try:
            future = self.runtime.submit(operation, payload)
        except Exception as error:
            self.status.setText(safe_settings_error(error, self.language))
            return False
        self._pending = {'future': future, 'operation': operation, 'step': step,
                         'revision': form.revision, 'initial': initial}
        if operation == 'save' and payload['step'] == 'privacy':
            self._pending['privacy_version'] = payload['expected_version'] + 1
        self._buttons()
        return True

    def _discover_cameras(self):
        if self.ready and not self.busy and self.selected_step() == 'vision':
            if self._submit('discover_cameras', None):
                self.vision_form.camera_status.clear()

    def save_selected(self):
        if not self.ready:
            return False
        step = self.selected_step()
        if step == 'avatar':
            try:
                return self._submit_avatar('save', **self.avatar_form.values(), expected=self._avatar_version)
            except Exception:
                self._avatar_failure('invalid_request')
                return False
        try:
            payload = {'step': step, 'values': deepcopy(self.forms.form(step).values()),
                       'expected_version': self._versions[step], 'complete': False}
        except Exception as error:
            self.status.setText(safe_settings_error(error, self.language))
            return False
        self.status.setText(self.text('Saving this form…', 'Menyimpan formulir ini…'))
        return self._submit('save', payload)

    def reload_selected(self):
        if self.selected_step() == 'avatar':
            return self._submit_avatar('load')
        self.status.setText(self.text('Reloading this form…', 'Memuat ulang formulir ini…'))
        return self._submit('load', None)

    def discard_selected(self):
        if not self.ready or self.busy:
            return False
        step = self.selected_step()
        if step == 'avatar':
            if self._avatar_snapshot is None:
                return False
            self.avatar_form.load(deepcopy(self._avatar_snapshot))
            self._avatar_version = self._avatar_snapshot['revision']
            self.status.setText(self.text('Draft discarded.', 'Perubahan formulir dibuang.'))
            return True
        self.forms.reload_selected(step, self.document)
        self._versions[step] = self.document['version']
        self.status.setText(self.text('Draft discarded.', 'Perubahan formulir dibuang.'))
        return True

    def test_selected(self):
        if self.selected_step() == 'avatar':
            return self.validate_avatar()
        if not self.ready or not self.test_slot.currentData():
            return False
        try:
            values = deepcopy(self.forms.form(self.selected_step()).values())
        except Exception as error:
            self.status.setText(safe_settings_error(error, self.language))
            return False
        self.status.setText(self.text('Testing selected provider…', 'Menguji penyedia terpilih…'))
        step = self.selected_step()
        return self._submit('test', {'slot': self.test_slot.currentData(), 'values': values,
                                     'step': step, 'expected_version': self._versions[step]})

    def tick(self):
        self.avatar_runtime.tick()
        request = self._pending
        if request is None or not request['future'].done():
            self._start_avatar_load()
            self._buttons()
            return
        self._pending = None
        try:
            value = request['future'].result()
            form = self.forms.form(request['step'])
            current = form.revision == request['revision']
            if request['operation'] == 'test':
                if (not self._closing and current and not request.get('invalidated')
                        and self.selected_step() == request['step']):
                    self.status.setText(provider_test_text(value, self.language))
                return
            if request['operation'] == 'discover_cameras':
                if not self._closing:
                    form.set_camera_choices(value)
                return
            document = validate_document(value['document'], persisted=True)
            if document['version'] < self.document['version']:
                return
            if (self._ready and document['version'] == self.document['version']
                    and document != self.document):
                raise SettingsError('CONFLICT')
            was_ready = self._ready
            self.document = deepcopy(document)
            self._ready = True
            # A new settings revision must belong to the submitted Privacy save.
            if request.get('privacy_version') == document['version']:
                self.privacy_saved.emit(deepcopy(document))
            self.saved.emit(deepcopy(document))
            if self._closing:
                return
            if request['operation'] == 'retry_cleanup':
                self._refresh_clean_forms(document)
                self.status.setText(self.text('Cleanup completed. Drafts were preserved.',
                                              'Pembersihan selesai. Perubahan formulir dipertahankan.'))
                return
            if request['operation'] == 'save':
                if request['step'] == 'language' and current:
                    self.set_language(document['ui']['language'])
            if request['initial'] or not was_ready:
                self._refresh_clean_forms(document)
            else:
                if current:
                    form.load(document)
                    self._versions[request['step']] = document['version']
                self._refresh_clean_forms(document, skip=request['step'])
            self.status.setText(self.text('Settings are saved.' if current else
                'The submitted settings are saved. Newer drafts were preserved.',
                'Pengaturan tersimpan.' if current else
                'Pengaturan yang dikirim tersimpan. Perubahan formulir terbaru dipertahankan.'))
        except BaseException as error:
            if not self._closing:
                self.status.setText(safe_settings_error(error, self.language))
        finally:
            self._start_avatar_load()
            self._buttons()

    def _start_avatar_load(self):
        if (self._ready and not self._closing and not self._avatar_initial_started
                and self._pending is None):
            self._avatar_initial_started = True
            self._submit_avatar('load', initial=True)

    def retry_cleanup(self):
        if self.selected_step() == 'avatar':
            return self._submit_avatar('recover')
        return self._submit('retry_cleanup', None)

    def discover_avatar(self, source):
        return self._submit_avatar('discover', source=source)

    def import_avatar(self, source, candidate):
        return self._submit_avatar('import', source=source, candidate=candidate)

    def validate_avatar(self):
        try:
            return self._submit_avatar('validate', **self.avatar_form.values())
        except Exception:
            self._avatar_failure('invalid_request')
            return False

    def _submit_avatar(self, operation, *, initial=False, **payload):
        work_pending = getattr(self.avatar_runtime, 'work_pending', self.avatar_runtime.busy)
        if (self._closing or self._pending is not None or self._avatar_pending is not None
                or (work_pending if operation == 'recover' else self.avatar_runtime.busy)):
            return False
        if operation == 'save' and (not self._avatar_ready or self._avatar_version is None):
            return False
        try:
            request_id = self.avatar_runtime.submit(operation, **deepcopy(payload))
        except Exception:
            self._avatar_failure('invalid_request')
            return False
        request = {'request_id': request_id, 'operation': operation, 'initial': initial,
                   'revision': self.avatar_form.revision}
        self._avatar_pending = request
        self._avatar_requests[request_id] = request
        self.status.setText(self.text('Checking avatar files…', 'Memeriksa berkas avatar…'))
        self._buttons()
        return True

    def _avatar_failure(self, code):
        if self._closing:
            return
        if str(code).upper() == 'CONFLICT':
            self.status.setText(self.text('Avatar settings changed. Reload this draft before saving.',
                                         'Pengaturan avatar berubah. Muat ulang formulir sebelum menyimpan.'))
        else:
            self.status.setText(self.text('Avatar operation could not finish. Preserve the draft and retry cleanup.',
                                         'Operasi avatar belum selesai. Pertahankan formulir dan coba pembersihan.'))

    def _avatar_event(self, event):
        request = self._avatar_requests.get(event.get('request_id'))
        if request is None or event.get('operation') != request['operation']:
            return
        if self._avatar_pending is request:
            self._avatar_pending = None
        operation, status = request['operation'], event.get('status')
        # Timed out or closed saves still own their admitted mutation. Keep the
        # request so its eventual durable snapshot can reach the host once.
        if operation != 'save' or status not in ('timeout', 'cancelled'):
            self._avatar_requests.pop(request['request_id'], None)
        current = self.avatar_form.revision == request['revision'] and not request.get('invalidated')
        try:
            if status != 'ok':
                self._avatar_failure(event.get('code'))
                return
            value = event['value']
            if operation in ('load', 'recover', 'save'):
                from amika.avatar.renderer_selection import renderer_selection
                if (type(value) is not dict or set(value) != {'avatar_path', 'renderer', 'revision', 'progress'}
                        or type(value['avatar_path']) is not str or len(value['avatar_path']) > 4096
                        or type(value['revision']) is not str or len(value['revision']) != 64):
                    raise ValueError()
                renderer_selection(value['renderer'])
                self._avatar_snapshot = deepcopy(value)
                self._avatar_ready = True
                self.avatar_saved.emit(deepcopy(value))
                if self._closing:
                    return
                if current and (not request['initial'] or not self.avatar_form.dirty):
                    self.avatar_form.load(deepcopy(value))
                    self._avatar_version = value['revision']
                elif self._avatar_version is None:
                    self._avatar_version = value['revision']
                if request['initial']:
                    self.status.setText(self.text('Settings loaded.', 'Pengaturan dimuat.'))
                    return
                self.status.setText(self.text('Avatar selection is saved. Newer drafts were preserved.' if not current
                                             else 'Avatar selection is saved.',
                                             'Pilihan avatar tersimpan. Perubahan terbaru dipertahankan.' if not current
                                             else 'Pilihan avatar tersimpan.'))
            elif self._closing or not current:
                return
            elif operation == 'discover':
                self.avatar_form.set_candidates(value)
                self.status.setText(self.text('Choose a model to import.', 'Pilih model untuk diimpor.'))
            elif operation == 'import':
                self.avatar_form.set_imported(value)
                self.status.setText(self.text('Avatar files were copied and validated. Save this draft to select them.',
                                             'Berkas avatar disalin dan divalidasi. Simpan formulir untuk memilihnya.'))
            elif operation == 'validate':
                self.status.setText(self.text('Avatar files and renderer inputs passed validation. Rendering needs an avatar test.',
                                             'Berkas avatar dan renderer lolos validasi. Tampilan memerlukan uji avatar.'))
        except Exception:
            self._avatar_failure('worker_protocol')
        finally:
            self._buttons()

    def closeEvent(self, event):
        self._closing = True
        for owner in self._engine_owners:
            try:
                owner.close()
            except Exception:
                if all(owner is not held for held in self.retained_owners):
                    self.retained_owners.append(owner)
        self.timer.stop()
        try:
            cancel = getattr(self.runtime, 'cancel_test', None)
            if cancel is not None:
                cancel()
            if not self.runtime.close(timeout=0) and all(self.runtime is not owner for owner in self.retained_owners):
                self.retained_owners.append(self.runtime)
        except Exception:
            if all(self.runtime is not owner for owner in self.retained_owners):
                self.retained_owners.append(self.runtime)
        self.forms.clear_secrets()
        try:
            if not self.avatar_runtime.shutdown(timeout=0):
                self.retained_owners.append(self.avatar_runtime)
        except Exception:
            self.retained_owners.append(self.avatar_runtime)
        event.accept()

    def shutdown(self, timeout=3):
        self.close()
        started = time.monotonic()
        for owner in self._engine_owners:
            try:
                engine_clean = owner.shutdown(timeout=max(0, timeout - (time.monotonic() - started)))
            except Exception:
                engine_clean = False
            if engine_clean:
                self.retained_owners = [held for held in self.retained_owners if held is not owner]
            elif all(owner is not held for held in self.retained_owners):
                self.retained_owners.append(owner)
        try:
            clean = self.runtime.shutdown(timeout=max(0, timeout - (time.monotonic() - started)))
        except Exception:
            clean = False
        # Hosts poll closed owners for cleanup. Consume the admitted result on
        # that GUI-thread poll before the owner can be released.
        self.tick()
        try:
            avatar_clean = self.avatar_runtime.shutdown(timeout=max(0, timeout - (time.monotonic() - started)))
        except Exception:
            avatar_clean = False
        if avatar_clean:
            self.retained_owners = [owner for owner in self.retained_owners if owner is not self.avatar_runtime]
        elif all(self.avatar_runtime is not owner for owner in self.retained_owners):
            self.retained_owners.append(self.avatar_runtime)
        if not clean and all(self.runtime is not owner for owner in self.retained_owners):
            self.retained_owners.append(self.runtime)
        elif clean:
            self.retained_owners = [owner for owner in self.retained_owners if owner is not self.runtime]
        return bool(clean) and not self.retained_owners
