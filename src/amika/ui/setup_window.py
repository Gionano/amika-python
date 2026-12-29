"""Native setup with worker-owned persistence and independent feature drafts."""

from copy import deepcopy
import os
from pathlib import Path
import time

from PySide6.QtCore import QEvent, QTimer, Signal, Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QFileDialog, QFormLayout,
                              QFrame, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
                              QScrollArea, QVBoxLayout, QWidget, QWizard, QWizardPage)

from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.avatar.renderer_selection import compatibility_selection, renderer_selection as admit_renderer
from amika.conversation.proactive import ProactiveConversation
from amika.settings.forms import resume_steps
from amika.settings.service import SettingsService
from amika.settings.schema import SettingsError, endpoint, empty_settings
from amika.setup.progress import REQUIRED_SETUP_STEPS, SetupProgress
from amika.ui.avatar_playback import AvatarPlaybackRelay
from amika.ui.settings_window import (SettingsWindow, safe_settings_error, settings_runtime,
                                      provider_test_text, TEST_SLOTS)
from amika.ui.preferences_controls import PreferenceCombo, PreferenceSwitch
from amika.ui.preferences_theme import PreferencesTheme

LABELS = {
    "id": {"title": "Penyiapan Amika — prototipe", "language": "Bahasa", "avatar": "Avatar",
           "chat": "Penyedia obrolan", "choose": "Pilih model Witch…", "save": "Simpan penyiapan",
           "inspect": "Uji avatar", "note": "Prototipe ini menyimpan bahasa, avatar, dan penyedia obrolan. Suara, penglihatan, Memori, dan Foto / PAP masih dalam migrasi.",
           "key": "Kunci API (kosongkan untuk mempertahankan)", "model": "Model obrolan", "url": "Alamat penyedia",
           "renderer": "Perender avatar", "legacy": "Otomatis (GPU atau CPU)", "native": "Native Core",
           "software": "CPU (perangkat lunak)",
           "dll": "Core DLL", "hash": "SHA256 Core yang ditinjau", "shaders": "Folder shader resmi",
           "bank": "Folder bank animasi (opsional)", "profile": "Profil avatar",
           "witch": "Witch", "body": "Tampilan tubuh", "full": "Penuh", "half": "Setengah",
           "wings": "Tampilkan sayap jika didukung model", "folder": "Pilih folder…",
           "saving": "Menyimpan pilihan perender dan memeriksa avatar…",
           "renderer_loading": "Membaca pilihan perender tersimpan…",
           "renderer_failed": "Pilihan perender tidak dapat dibaca atau disimpan. Pertahankan berkas tersimpan dan pilih ulang secara eksplisit."},
    "en": {"title": "Amika Setup — prototype", "language": "Language", "avatar": "Avatar",
           "chat": "Chat provider", "choose": "Choose Witch model…", "save": "Save setup",
           "inspect": "Test avatar", "note": "This prototype saves language, avatar, and chat provider settings. Voice, vision, Memory, and Photo / PAP are still being migrated.",
           "key": "API key (leave empty to keep)", "model": "Chat model", "url": "Provider address",
           "renderer": "Avatar renderer", "legacy": "Automatic (GPU or CPU)", "native": "Native Core",
           "software": "CPU (software)",
           "dll": "Core DLL", "hash": "Reviewed Core SHA256", "shaders": "Official shader folder",
           "bank": "Animation bank folder (optional)", "profile": "Avatar profile",
           "witch": "Witch", "body": "Body framing", "full": "Full", "half": "Half",
           "wings": "Show wings when supported by the model", "folder": "Choose folder…",
           "saving": "Saving the renderer selection and checking the avatar…",
           "renderer_loading": "Reading the saved renderer selection…",
           "renderer_failed": "Renderer preferences could not be read or saved. Preserve the saved file and explicitly select again."},
}

START_ERRORS = {
    'START_PREREQUISITES': ('Complete the required setup steps before starting.',
                            'Selesaikan langkah penyiapan sebelum memulai.'),
    'CONFLICT': ('Saved settings changed. Wait for them to reload and retry.',
                 'Pengaturan tersimpan berubah. Tunggu hingga dimuat ulang, lalu coba lagi.'),
    'PROVIDER': ('The saved chat provider is unavailable. Check Chat settings and retry.',
                 'Penyedia chat tersimpan tidak tersedia. Periksa pengaturan Chat, lalu coba lagi.'),
    'AVATAR': ('Witch could not start. Check the saved avatar and retry.',
               'Witch gagal dimulai. Periksa avatar tersimpan, lalu coba lagi.'),
    'CHAT': ('Chat could not start. Retry when the previous chat is closed.',
             'Chat gagal dimulai. Coba lagi setelah chat sebelumnya ditutup.'),
    'RECEIPT': ('The startup checkpoint could not be saved. Retry Start Amika.',
                'Tahap penyiapan belum tersimpan. Coba mulai Amika lagi.'),
    'FAILED': ('Amika could not start. Check the saved settings and retry.',
               'Amika gagal dimulai. Periksa pengaturan tersimpan, lalu coba lagi.'),
}


class _Page(QWizardPage):
    def __init__(self, title, save):
        super().__init__()
        self.setTitle(title)
        self.save = save

    def validatePage(self):
        try:
            if self.save() is False:
                return False
        except (ValueError, RuntimeError) as error:
            if isinstance(error, SettingsError) and error.code == "CONFLICT":
                selected = QMessageBox.warning(self, "Amika", "Settings changed. Reload the saved form before retrying.",
                                               QMessageBox.StandardButton.Reset | QMessageBox.StandardButton.Cancel)
                if selected == QMessageBox.StandardButton.Reset:
                    self.wizard().reload_settings()
                return False
            # Validated service exceptions are value-free; never display raw provider payloads.
            QMessageBox.warning(self, "Amika", str(error))
            return False
        return True


class SetupWindow(QWizard):
    provider_test_finished = Signal(int, object)
    launch_window_ready = Signal(object)

    def __init__(self, paths, *, renderer_selection=None,
                 preferences_factory=None, filetask_factory=None, avatar_runtime_factory=None,
                 player_factory=WasapiPcmPlayer, relay_factory=AvatarPlaybackRelay,
                 runtime_factory=None, settings_window_factory=SettingsWindow,
                 engine_window_factory=None, windows_startup=None):
        super().__init__()
        self.paths = paths
        self._windows_startup = windows_startup
        self.settings = SettingsService(paths)
        self.progress = SetupProgress(paths)
        # References are inert. All state, DPAPI and filesystem work belongs to
        # settings_runtime; an untouched setup window has no provider request.
        self.state = {"schemaVersion": 1, "language": "id", "avatarPath": "", "completedSteps": []}
        self.settings_runtime = (runtime_factory or settings_runtime)(paths)
        self._settings_window_factory = settings_window_factory
        self.settings_window = None
        self._settings_owners = []
        self._engine_window_factory = engine_window_factory
        self.engine_window = None
        self._engine_owners = []
        self._engine_buttons = []
        self._settings_pending = None
        self._settings_ready = False
        self._settings_applying = False
        self._settings_save_done = {}
        self._launch_pending = False
        self._launch_resuming = False
        self._start_request = None
        self._start_retry = False
        self._step_revisions = dict.fromkeys(('language', 'chat'), 0)
        self._step_dirty = dict.fromkeys(('language', 'chat'), False)
        self._step_versions = dict.fromkeys(('language', 'chat'), 0)
        self._chat_profile_id = 'setup-chat'
        self._chat_profile = {}
        self._chat_slot = {}
        self._explicit_renderer = renderer_selection is not None
        self._avatar_snapshot = None
        self._avatar_expected = None
        self._avatar_pair_ready = False
        self._avatar_applying = False
        self._avatar_dirty = renderer_selection is not None
        self._avatar_requests = {}
        self._avatar_import_revision = 0
        self._avatar_initial_pending = True
        self._avatar_refresh_pending = False
        self._avatar_test_pending = False
        self.language = self.state["language"]
        self.labels = LABELS[self.language]
        self.setWindowTitle(self.labels["title"])
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.setMinimumSize(720, 420)
        available = self.screen().availableGeometry()
        self.resize(min(1000, available.width() - 32), min(720, available.height() - 56))
        self.theme = PreferencesTheme(self)
        for wizard_btn in (QWizard.WizardButton.NextButton, QWizard.WizardButton.FinishButton):
            btn = self.button(wizard_btn)
            if btn is not None:
                btn.setProperty("variant", "primary")
        self.avatar_window = None
        self.chat_window = None
        self._chat_owners = []
        self.avatar_session = None
        self.test_worker = None
        self.test_future = None
        self.test_generation = 0
        self._closing = False
        self._renderer_dirty = renderer_selection is not None
        self._renderer_read_pending = True
        self._renderer_read_failed = False
        self._bank_revision = 0
        self._applying_renderer = False
        self._renderer_revision = 0
        self._saved_renderer = None
        self._avatar_save = None
        self._avatar_save_done = None
        self._avatar_save_task = None
        self._resume_avatar_pending = False
        self._resume_avatar_request = None
        self._resume_avatar_task = None
        self._resume_navigation_revision = 0
        self._avatar_filetask_factory = filetask_factory
        self._playback_proxy = None
        self.playback_player = player_factory(self)
        self.conversation_policy = ProactiveConversation()
        self.playback_relay = relay_factory(self.playback_player, parent=self)
        self.playback_relay.failed.connect(self._playback_failed)
        self._avatar_save_timer = QTimer(self)
        self._avatar_save_timer.setInterval(15)
        self._avatar_save_timer.timeout.connect(self._poll_avatar_save)
        self._resume_avatar_timer = QTimer(self)
        self._resume_avatar_timer.setInterval(15)
        self._resume_avatar_timer.timeout.connect(self._poll_resume_avatar)
        self.provider_test_finished.connect(self._show_provider_test)
        self.document = empty_settings()
        self.draft_version = self.document["version"]

        language_page = _Page(self.labels["language"], self._save_language)
        self._language_page = language_page
        layout = QVBoxLayout(language_page)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)
        lang_card = QFrame()
        lang_card.setObjectName("setupCard")
        lang_card_layout = QVBoxLayout(lang_card)
        lang_card_layout.setContentsMargins(18, 18, 18, 18)
        lang_card_layout.setSpacing(12)
        note = QLabel(self.labels["note"])
        note.setWordWrap(True)
        note.setProperty("role", "hint")
        self._language_note = note
        lang_card_layout.addWidget(note)
        self.language_choice = PreferenceCombo()
        self.language_choice.addItem("Bahasa Indonesia", "id")
        self.language_choice.addItem("English", "en")
        self.language_choice.setCurrentIndex(0 if self.language == "id" else 1)
        lang_card_layout.addWidget(self.language_choice)
        layout.addWidget(lang_card)
        layout.addStretch()
        self.addPage(language_page)

        avatar_page = _Page(self.labels["avatar"], self._save_avatar)
        avatar_layout = QVBoxLayout(avatar_page)
        avatar_layout.setContentsMargins(16, 12, 16, 12)
        avatar_layout.setSpacing(10)
        avatar_scroll = QScrollArea()
        avatar_scroll.setFrameShape(QFrame.Shape.NoFrame)
        avatar_scroll.setWidgetResizable(True)
        avatar_fields = QWidget()
        form = QFormLayout(avatar_fields)
        form.setContentsMargins(4, 4, 12, 4)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        avatar_scroll.setWidget(avatar_fields)
        avatar_layout.addWidget(avatar_scroll)
        self.avatar_path = QLineEdit(self.state["avatarPath"])
        self.avatar_path.textChanged.connect(self._invalidate_avatar_test)
        form.addRow(self.labels["avatar"], self.avatar_path)
        choose = QPushButton(self.labels["choose"])
        self._avatar_choose_button = choose
        choose.clicked.connect(self._choose_avatar)
        form.addRow("", choose)
        self.avatar_source = QLineEdit()
        self.avatar_source.setReadOnly(True)
        self.avatar_candidates = PreferenceCombo()
        self.avatar_folder_button = QPushButton('Import folder…')
        self.avatar_zip_button = QPushButton('Import ZIP…')
        self.avatar_import_button = QPushButton('Import selected model')
        self.avatar_import_button.setProperty("variant", "primary")
        self.avatar_reload_button = QPushButton('Reload saved avatar')
        self.avatar_recover_button = QPushButton('Retry avatar recovery')
        self.avatar_import_note = QLabel('Import checks assets. Test avatar rendering separately.')
        self.avatar_import_note.setWordWrap(True)
        self.avatar_import_note.setProperty("role", "hint")
        form.addRow(self.avatar_source)
        import_row = QHBoxLayout()
        import_row.setSpacing(8)
        import_row.addWidget(self.avatar_folder_button)
        import_row.addWidget(self.avatar_zip_button)
        import_row.addWidget(self.avatar_import_button)
        import_row.addStretch()
        form.addRow(import_row)
        form.addRow(self.avatar_candidates)
        recovery_row = QHBoxLayout()
        recovery_row.setSpacing(8)
        recovery_row.addWidget(self.avatar_reload_button)
        recovery_row.addWidget(self.avatar_recover_button)
        recovery_row.addStretch()
        form.addRow(recovery_row)
        form.addRow(self.avatar_import_note)
        self.avatar_folder_button.clicked.connect(lambda: self._choose_avatar_import('folder'))
        self.avatar_zip_button.clicked.connect(lambda: self._choose_avatar_import('zip'))
        self.avatar_import_button.clicked.connect(self._import_avatar_candidate)
        self.avatar_reload_button.clicked.connect(self._reload_avatar_settings)
        self.avatar_recover_button.clicked.connect(self._recover_avatar_settings)
        self.avatar_candidates.currentIndexChanged.connect(self._avatar_buttons)
        self._build_renderer_form(form)
        self._avatar_page = avatar_page
        self._avatar_page_id = self.addPage(avatar_page)

        chat_page = _Page(self.labels["chat"], self._save_chat)
        chat_outer = QVBoxLayout(chat_page)
        chat_outer.setContentsMargins(20, 16, 20, 16)
        chat_outer.setSpacing(12)
        chat_card = QFrame()
        chat_card.setObjectName("setupCard")
        form = QFormLayout(chat_card)
        form.setContentsMargins(18, 18, 18, 18)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(8)
        form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapAllRows)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self._chat_page = chat_page
        self._chat_form = form
        profile = {}
        slot = self.document["slots"].get("llm") or {}
        self.adapter = PreferenceCombo()
        self.adapter.addItem("OpenAI compatible", "openaiCompatible")
        self.adapter.addItem("Anthropic", "anthropicNative")
        self.adapter.setCurrentIndex(1 if profile.get("adapter") == "anthropicNative" else 0)
        self.base_url = QLineEdit(profile.get("baseUrl", "https://api.openai.com/v1"))
        self.chat_model = QLineEdit(slot.get("model", ""))
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Adapter", self.adapter)
        form.addRow(self.labels["url"], self.base_url)
        form.addRow(self.labels["model"], self.chat_model)
        form.addRow(self.labels["key"], self.api_key)
        self.chat_profile_id = QLineEdit('setup-chat')
        self.delete_chat_key = QCheckBox('Delete saved credential')
        form.addRow('Profile ID', self.chat_profile_id)
        form.addRow("", self.delete_chat_key)
        self.test_button = QPushButton("Uji koneksi" if self.language == "id" else "Test connection")
        self.test_button.setProperty("variant", "primary")
        self.test_status = QLabel("")
        self.test_status.setWordWrap(True)
        self.test_button.clicked.connect(self._test_provider)
        self.base_url.textChanged.connect(self._invalidate_provider_test)
        self.chat_model.textChanged.connect(self._invalidate_provider_test)
        self.api_key.textChanged.connect(self._invalidate_provider_test)
        self.adapter.currentIndexChanged.connect(self._invalidate_provider_test)
        self.chat_profile_id.textChanged.connect(self._invalidate_provider_test)
        self.delete_chat_key.toggled.connect(self._invalidate_provider_test)
        test_row = QHBoxLayout()
        test_row.setSpacing(10)
        test_row.addWidget(self.test_button)
        test_row.addWidget(self.test_status, 1)
        form.addRow("", test_row)
        chat_outer.addWidget(chat_card)
        chat_outer.addStretch()
        self._chat_page_id = self.addPage(chat_page)

        from .settings_forms import SettingsForms
        optional_steps = ('voice', 'hearing', 'vision', 'pap', 'memory', 'privacy')
        self.optional_forms = SettingsForms(self, language=self.language, steps=optional_steps)
        self.optional_forms.form('vision').find_cameras.clicked.connect(self._discover_cameras)
        self._optional_page_ids = {}
        self._optional_actions = {}
        for step in optional_steps:
            optional = _Page(step, lambda current=step: self._save_optional(current))
            self._optional_page_ids[step] = self.addPage(optional)
            optional_layout = QVBoxLayout(optional)
            optional_layout.setContentsMargins(16, 12, 16, 12)
            optional_layout.setSpacing(10)
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setWidgetResizable(True)
            scroll.setWidget(self.optional_forms.form(step))
            optional_layout.addWidget(scroll, 1)
            action_bar = QFrame()
            action_bar.setObjectName("actionBar")
            bar_layout = QVBoxLayout(action_bar)
            bar_layout.setContentsMargins(12, 10, 12, 10)
            bar_layout.setSpacing(8)
            self.optional_forms.form(step).changed.connect(
                lambda revision, current=step: self._optional_draft_changed(current))
            save = QPushButton('Save this form')
            save.setProperty("variant", "primary")
            discard = QPushButton('Discard this draft')
            discard.setProperty("variant", "subtle")
            reload = QPushButton('Reload this form')
            skip = QPushButton('Skip this feature')
            skip.setProperty("variant", "subtle")
            test = QPushButton('Test selected provider')
            slots = PreferenceCombo()
            for slot in TEST_SLOTS[step]:
                slots.addItem(slot, slot)
            tools_row = QHBoxLayout()
            tools_row.setSpacing(8)
            tools_row.addWidget(slots)
            tools_row.addWidget(test)
            if step in ('pap', 'memory'):
                engines = QPushButton('Manage local engines…')
                engines.clicked.connect(self.open_engines)
                tools_row.addWidget(engines)
                self._engine_buttons.append(engines)
            tools_row.addStretch()
            if TEST_SLOTS[step] or step in ('pap', 'memory'):
                bar_layout.addLayout(tools_row)
            form_row = QHBoxLayout()
            form_row.setSpacing(8)
            form_row.addWidget(save)
            form_row.addWidget(reload)
            form_row.addWidget(discard)
            form_row.addStretch()
            form_row.addWidget(skip)
            bar_layout.addLayout(form_row)
            optional_layout.addWidget(action_bar)
            save.clicked.connect(lambda checked=False, current=step: self._save_optional(current, advance=False))
            discard.clicked.connect(lambda checked=False, current=step: self._discard_optional(current))
            reload.clicked.connect(lambda checked=False, current=step: self.reload_settings(current))
            skip.clicked.connect(lambda checked=False, current=step: self._save_optional(current, skip=True))
            test.clicked.connect(lambda checked=False, current=step: self._test_optional(current))
            skip.setVisible(step != 'privacy')
            test.setVisible(bool(TEST_SLOTS[step]))
            slots.setVisible(bool(TEST_SLOTS[step]))
            self._optional_actions[step] = {'save': save, 'discard': discard, 'reload': reload,
                                            'skip': skip, 'test': test, 'slots': slots}
            self._step_versions[step] = 0

        summary = _Page('Amika', self._start_companion)
        summary.setTitle("Amika")
        layout = QVBoxLayout(summary)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)
        summary_card = QFrame()
        summary_card.setObjectName("setupCard")
        summary_card_layout = QVBoxLayout(summary_card)
        summary_card_layout.setContentsMargins(18, 18, 18, 18)
        summary_card_layout.setSpacing(14)
        label = QLabel()
        label.setWordWrap(True)
        label.setProperty("role", "hint")
        self._summary_label = label
        summary_card_layout.addWidget(label)
        summary_actions = QHBoxLayout()
        summary_actions.setSpacing(10)
        self.chat_button = QPushButton()
        self.chat_button.clicked.connect(self._open_chat_without_avatar)
        summary_actions.addWidget(self.chat_button)
        self.settings_button = QPushButton('Settings')
        self.settings_button.clicked.connect(self._open_settings)
        summary_actions.addWidget(self.settings_button)
        self.inspect_button = QPushButton(self.labels["inspect"])
        self.inspect_button.clicked.connect(self._test_avatar)
        self.inspect_button.setEnabled(not self._renderer_read_pending)
        summary_actions.addWidget(self.inspect_button)
        summary_actions.addStretch()
        summary_card_layout.addLayout(summary_actions)
        self.avatar_status = QLabel("")
        self.avatar_status.setWordWrap(True)
        summary_card_layout.addWidget(self.avatar_status)
        layout.addWidget(summary_card)
        layout.addStretch()
        self._summary_page_id = self.addPage(summary)

        self.settings_status = QLabel('Loading saved settings…')
        self.settings_status.setObjectName("settingsStatusLabel")
        self.settings_status.setTextFormat(Qt.TextFormat.PlainText)
        self.settings_status.setWordWrap(True)
        self.settings_status.setMaximumWidth(216)
        self._settings_side = side = QWidget(self)
        side.setObjectName("setupSidebar")
        side.setFixedWidth(244)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(16, 20, 16, 16)
        side_layout.setSpacing(4)
        self._sidebar_brand = QLabel("Amika")
        self._sidebar_brand.setObjectName("sidebarBrand")
        self._sidebar_subtitle = QLabel("Penyiapan")
        self._sidebar_subtitle.setObjectName("sidebarSubtitle")
        side_layout.addWidget(self._sidebar_brand)
        side_layout.addWidget(self._sidebar_subtitle)
        # Keep the status and recovery action reachable on short, scaled displays.
        self._steps_scroll = QScrollArea()
        self._steps_scroll.setWidgetResizable(True)
        self._steps_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        step_panel = QWidget()
        step_list = QVBoxLayout(step_panel)
        step_list.setContentsMargins(0, 0, 0, 0)
        step_list.setSpacing(4)
        self._steps_scroll.setWidget(step_panel)
        side_layout.addWidget(self._steps_scroll, 1)
        self._step_labels = {}
        for index, step in enumerate(self._setup_steps(), 1):
            step_label = QLabel(f"{index}. {step}")
            step_label.setProperty("stepItem", True)
            step_label.setProperty("stepState", "pending")
            step_list.addWidget(step_label)
            self._step_labels[step] = step_label
        step_list.addStretch()
        status_card = QFrame()
        status_card.setObjectName("sidebarStatusCard")
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(10, 10, 10, 10)
        status_layout.setSpacing(8)
        status_layout.addWidget(self.settings_status)
        self.retry_settings_button = QPushButton('Retry cleanup')
        self.retry_settings_button.setProperty("variant", "subtle")
        self.retry_settings_button.clicked.connect(self._retry_settings_cleanup)
        status_layout.addWidget(self.retry_settings_button)
        side_layout.addWidget(status_card)
        self.setSideWidget(side)
        self.finished.connect(self._close_avatar)
        self.currentIdChanged.connect(self._resume_navigation_changed)
        self.language_choice.currentIndexChanged.connect(self._invalidate_resume_avatar_check)
        self.language_choice.currentIndexChanged.connect(self._language_draft_changed)
        self.adapter.currentIndexChanged.connect(self._invalidate_resume_avatar_check)
        for field in (self.base_url, self.chat_model, self.api_key):
            field.textChanged.connect(self._invalidate_resume_avatar_check)
        self._resume_completed = set()
        self.setStartId(0)
        # Compatibility owners supplied by older fixtures are inert. Production
        # model/renderer reads and writes use only the paired avatar runtime.
        self.renderer_preferences = preferences_factory(paths.root, self) if preferences_factory else None
        if renderer_selection is not None:
            self._saved_renderer = admit_renderer(renderer_selection)
            self._apply_renderer(self._saved_renderer)
        if avatar_runtime_factory is None:
            from amika.avatar.settings_runtime import AvatarSettingsRuntime
            avatar_runtime_factory = AvatarSettingsRuntime
        self.avatar_settings_runtime = avatar_runtime_factory(self, root=paths.root)
        self.avatar_runtime = self.avatar_settings_runtime
        self.avatar_settings_runtime.event.connect(self._avatar_settings_event)
        self.renderer_status.setText(self.labels['renderer_loading'])
        self._settings_timer = QTimer(self)
        self._settings_timer.setInterval(15)
        self._settings_timer.timeout.connect(self._poll_settings)
        self._settings_timer.start()
        self._translate_settings()
        self._submit_settings('load', None, initial=True)

    def _build_renderer_form(self, form):
        self._renderer_form = form
        self._renderer_chooser_buttons = {}
        self.renderer_choice = PreferenceCombo()
        self.renderer_choice.addItem(self.labels["legacy"], "legacy")
        self.renderer_choice.addItem(self.labels["native"], "native-core")
        self.renderer_choice.addItem(self.labels["software"], "software")
        form.addRow(self.labels["renderer"], self.renderer_choice)
        self.core_dll = QLineEdit()
        self.core_sha256 = QLineEdit()
        self.shader_directory = QLineEdit()
        self.bank_directory = QLineEdit()
        self.avatar_profile = PreferenceCombo()
        self.avatar_profile.addItem(self.labels["witch"], "witch")
        self.body_mode = PreferenceCombo()
        self.body_mode.addItem(self.labels["full"], "full")
        self.body_mode.addItem(self.labels["half"], "half")
        self.show_wings = PreferenceSwitch(self.labels["wings"])
        self.show_wings.setChecked(True)
        self._native_fields = [self.core_dll, self.core_sha256, self.shader_directory,
                               self.bank_directory, self.avatar_profile, self.body_mode,
                               self.show_wings]
        for label, field in (("dll", self.core_dll), ("hash", self.core_sha256),
                             ("shaders", self.shader_directory), ("bank", self.bank_directory),
                             ("profile", self.avatar_profile), ("body", self.body_mode)):
            form.addRow(self.labels[label], field)
            if field is self.core_dll:
                button = QPushButton(self.labels["choose"])
                button.clicked.connect(self._choose_core)
            elif field in (self.shader_directory, self.bank_directory):
                button = QPushButton(self.labels["folder"])
                button.clicked.connect(lambda _checked=False, target=field: self._choose_renderer_folder(target))
            else:
                continue
            self._native_fields.append(button)
            self._renderer_chooser_buttons[button] = 'choose' if field is self.core_dll else 'folder'
            form.addRow(button)
        form.addRow(self.show_wings)
        self.renderer_status = QLabel("")
        self.renderer_status.setWordWrap(True)
        form.addRow(self.renderer_status)
        self.renderer_choice.currentIndexChanged.connect(self._renderer_changed)
        self.renderer_choice.activated.connect(self._renderer_changed)
        for field in (self.core_dll, self.core_sha256, self.shader_directory, self.bank_directory):
            field.textChanged.connect(self._renderer_changed)
        self.avatar_profile.currentIndexChanged.connect(self._renderer_changed)
        self.body_mode.currentIndexChanged.connect(self._renderer_changed)
        self.show_wings.toggled.connect(self._renderer_changed)
        self._enable_renderer_fields()

    def _enable_renderer_fields(self):
        enabled = self.renderer_choice.currentData() == "native-core"
        for field in self._native_fields:
            field.setEnabled(enabled)
            self._renderer_form.setRowVisible(field, enabled)

    def _choose_core(self):
        selected, _ = QFileDialog.getOpenFileName(self, self.labels["dll"], "", "Core DLL (*.dll)")
        if selected:
            self.core_dll.setText(selected)

    def _choose_renderer_folder(self, field):
        selected = QFileDialog.getExistingDirectory(self, self.labels["folder"])
        if selected:
            # Choosing again explicitly refreshes the manifest even for the same folder.
            if field is self.bank_directory:
                self._bank_revision += 1
                self._saved_renderer = None
                self._renderer_changed()
            field.setText(selected)

    def _renderer_changed(self, *_):
        self._enable_renderer_fields()
        if self._applying_renderer or self._avatar_applying or self._closing:
            return
        self._avatar_dirty = True
        self._renderer_dirty = True
        self._avatar_save_done = None
        if self.renderer_preferences is not None:
            self.renderer_preferences.cancel()
        self.renderer_status.clear()
        self._invalidate_avatar_test()

    def _apply_renderer(self, selection):
        self._applying_renderer = True
        try:
            mode = selection.get("graphics", selection["backend"])
            self.renderer_choice.setCurrentIndex(self.renderer_choice.findData(mode))
            if selection["backend"] == "native-core":
                self.core_dll.setText(selection["core_dll"])
                self.core_sha256.setText(selection["core_sha256"])
                self.shader_directory.setText(selection["shader_dir"])
                self.bank_directory.setText(selection["bank_directory"] or "")
                self.avatar_profile.setCurrentIndex(0)
                self.body_mode.setCurrentIndex(1 if selection["framing"]["body_mode"] == "half" else 0)
                self.show_wings.setChecked(selection["framing"]["show_wings"])
            self._enable_renderer_fields()
        finally:
            self._applying_renderer = False

    def _renderer_draft(self):
        mode = self.renderer_choice.currentData()
        if mode != "native-core":
            return compatibility_selection(mode)
        bank_directory = self.bank_directory.text().strip() or None
        bank = None
        if (self._saved_renderer is not None and self._saved_renderer["backend"] == "native-core"
                and self._saved_renderer["bank_directory"] == bank_directory):
            bank = self._saved_renderer["bank"]
        return admit_renderer({"backend": "native-core", "core_dll": self.core_dll.text().strip(),
            "core_sha256": self.core_sha256.text().strip(), "shader_dir": self.shader_directory.text().strip(),
            "bank_directory": bank_directory, "bank": bank,
            "framing": {"profile": self.avatar_profile.currentData(),
                        "show_wings": self.show_wings.isChecked(), "body_mode": self.body_mode.currentData()}})

    def _avatar_buttons(self, *_):
        runtime = getattr(self, 'avatar_settings_runtime', None)
        idle = (runtime is not None and not runtime.busy and not self._closing
                and self._settings_ready and self._settings_pending is None and self.test_future is None)
        for button in (self.avatar_folder_button, self.avatar_zip_button,
                       self.avatar_reload_button, self.avatar_recover_button):
            button.setEnabled(idle)
        self.avatar_recover_button.setEnabled(runtime is not None and not self._closing and self._settings_ready
            and self._settings_pending is None and self.test_future is None
            and not getattr(runtime, 'work_pending', runtime.busy))
        self.avatar_import_button.setEnabled(idle and bool(self.avatar_candidates.currentData()))
        self.inspect_button.setEnabled(idle and self._avatar_pair_ready
                                       and not self._renderer_read_failed
                                       and self._start_request is None
                                       and not getattr(self, '_avatar_test_pending', False))

    def _submit_avatar_settings(self, operation, *, initial=False, replace=False, purpose=None, **payload):
        if (self._closing or self._settings_pending is not None or not self._settings_ready
                or self.test_future is not None
                or operation != 'recover' and self.avatar_settings_runtime.busy
                or operation == 'recover' and getattr(self.avatar_settings_runtime, 'work_pending',
                                                      self.avatar_settings_runtime.busy)):
            return False
        request = dict(operation=operation, initial=initial, replace=replace, purpose=purpose,
                       revision=self._renderer_revision, bank_revision=self._bank_revision,
                       path=payload.get('model_path', self.avatar_path.text().strip()), page=self.currentId(),
                       navigation=self._resume_navigation_revision,
                       baseline=self._avatar_snapshot['revision'] if self._avatar_snapshot else None,
                       import_revision=self._avatar_import_revision, payload=deepcopy(payload))
        try:
            request_id = self.avatar_settings_runtime.submit(operation, **payload)
        except Exception:
            self.renderer_status.setText('Avatar work could not start. Retry recovery.' if self.language == 'en'
                                         else 'Pekerjaan avatar belum dimulai. Coba pemulihan lagi.')
            return False
        self._avatar_requests[request_id] = request
        if operation == 'save':
            self._avatar_save = request
        if operation in ('load', 'recover'):
            self._renderer_read_pending = True
        self._avatar_buttons()
        self._settings_buttons()
        return request_id

    def _start_avatar_settings_load(self):
        if self._avatar_initial_pending and self._settings_ready and self._settings_pending is None:
            if self._submit_avatar_settings('load', initial=True):
                self._avatar_initial_pending = False

    def _start_avatar_refresh(self):
        if self._avatar_refresh_pending and self._avatar_pair_ready:
            if self._submit_avatar_settings('load', purpose='refresh'):
                self._avatar_refresh_pending = False

    def _reload_avatar_settings(self):
        return self._submit_avatar_settings('load', replace=True)

    def _recover_avatar_settings(self):
        return self._submit_avatar_settings('recover')

    def _choose_avatar_import(self, kind):
        if kind == 'folder':
            source = QFileDialog.getExistingDirectory(self, 'Select avatar folder' if self.language == 'en'
                                                       else 'Pilih folder avatar')
        else:
            source, _ = QFileDialog.getOpenFileName(self, 'Select avatar ZIP' if self.language == 'en'
                                                    else 'Pilih ZIP avatar', '', 'ZIP (*.zip)')
        if source:
            self._discover_avatar_source(source)

    def _discover_avatar_source(self, source):
        self._avatar_import_revision += 1
        self.avatar_source.setText(source)
        self.avatar_candidates.clear()
        return self._submit_avatar_settings('discover', source=source)

    def _import_avatar_candidate(self):
        candidate = self.avatar_candidates.currentData()
        if not candidate:
            return False
        return self._submit_avatar_settings('import', source=self.avatar_source.text(), candidate=candidate)

    def _accept_avatar_snapshot(self, value, request=None):
        if (type(value) is not dict or set(value) != {'avatar_path', 'renderer', 'revision', 'progress'}
                or not isinstance(value['avatar_path'], str) or len(value['avatar_path']) > 4096
                or '\0' in value['avatar_path'] or not isinstance(value['revision'], str)
                or len(value['revision']) != 64 or any(c not in '0123456789abcdef' for c in value['revision'])
                or type(value['progress']) is not dict or value['progress'].get('avatarPath') != value['avatar_path']):
            raise ValueError('Invalid paired avatar snapshot.')
        selected = admit_renderer(value['renderer'])
        if (request and self._avatar_snapshot is not None
                and request['baseline'] != self._avatar_snapshot['revision']
                and value['revision'] != self._avatar_snapshot['revision']):
            return False
        first = not self._avatar_pair_ready
        current = request is not None and request['revision'] == self._renderer_revision
        replace = bool(request and request['replace'] and current)
        self._avatar_snapshot = deepcopy(value)
        self._avatar_pair_ready = True
        self._renderer_read_pending = self._renderer_read_failed = False
        if first or not self._avatar_dirty or replace:
            self._avatar_expected = value['revision']
        load_draft = (not self._avatar_dirty or replace
                      or first and not self.avatar_path.text() and self._explicit_renderer)
        if load_draft and not self._closing:
            self._avatar_applying = True
            try:
                self.avatar_path.setText(value['avatar_path'])
                if not (first and self._explicit_renderer):
                    self._saved_renderer = selected
                    self._apply_renderer(selected)
                    self._avatar_dirty = self._renderer_dirty = self._renderer_draft() != selected
            finally:
                self._avatar_applying = False
        self.state['avatarPath'] = value['avatar_path']
        done = set(self.state.get('completedSteps', ()))
        if 'avatar' in value['progress'].get('completedSteps', ()):
            done.add('avatar')
        else:
            done.discard('avatar')
        self.state['completedSteps'] = [step for step in self._setup_steps() if step in done]
        if (request and request['operation'] == 'save' and current and not self._closing):
            self._avatar_expected = value['revision']
            self._avatar_applying = True
            try:
                self.avatar_path.setText(value['avatar_path'])
                self._saved_renderer = selected
                self._apply_renderer(selected)
                self._avatar_dirty = self._renderer_dirty = self._renderer_draft() != selected
            finally:
                self._avatar_applying = False
            self._avatar_save_done = self._renderer_revision
            QTimer.singleShot(0, lambda pending=request: self._advance_avatar_save(pending))
        if first and not self._closing:
            self._resume_avatar_pending = ('avatar' in done and not self._explicit_renderer
                                           and not self._avatar_dirty)
            self._start_resume_avatar_check()
        return True

    def _avatar_settings_event(self, event):
        if type(event) is not dict:
            return
        request_id = event.get('request_id')
        request = self._avatar_requests.get(request_id)
        if request is None or event.get('operation') != request['operation']:
            return
        status, operation = event.get('status'), request['operation']
        if status != 'ok':
            if operation == 'validate' and request['purpose'] == 'start' and self._start_request:
                self._fail_start('AVATAR')
            elif operation == 'validate' and request['purpose'] == 'preview':
                self._avatar_test_pending = False
                if not self._closing:
                    self.avatar_status.setText('Avatar assets could not be admitted. Retry recovery or select a valid model.'
                        if self.language == 'en' else 'Aset avatar tidak dapat diterima. Coba pemulihan atau pilih model yang valid.')
            if operation in ('load', 'recover'):
                self._renderer_read_pending = False
                self._renderer_read_failed = True
            if not self._closing:
                code = event.get('code')
                text = ('Avatar settings changed. Reload this draft before saving.' if code == 'CONFLICT' else
                        'Avatar save is pending. Wait for reconciliation before retrying.' if
                        operation == 'save' and getattr(self.avatar_settings_runtime, 'pending_save', None) == request_id else
                        'Avatar work could not finish. Preserve the draft and retry recovery.')
                self.renderer_status.setText(text if self.language == 'en' else
                    'Pengaturan avatar belum selesai. Pertahankan perubahan dan coba pemulihan atau muat ulang.')
            if getattr(self.avatar_settings_runtime, 'pending_save', None) != request_id:
                self._avatar_requests.pop(request_id, None)
                if operation == 'save':
                    self._avatar_save = None
            self._avatar_buttons()
            self._settings_buttons()
            return
        self._avatar_requests.pop(request_id, None)
        value = event.get('value')
        try:
            if operation in ('load', 'recover', 'save'):
                self._accept_avatar_snapshot(value, request)
                if operation == 'save':
                    self._avatar_save = None
                if not self._closing:
                    if (self._renderer_dirty and value['renderer']['backend'] == 'native-core'
                            and value['renderer']['framing']['profile'] != 'witch'):
                        self.renderer_status.setText('The Witch profile is selected in this draft. Save it before starting.'
                            if self.language == 'en' else 'Profil Witch dipilih dalam perubahan ini. Simpan sebelum memulai.')
                    else:
                        self.renderer_status.setText('Avatar selection is saved. Rendering is tested separately.'
                            if self.language == 'en' else 'Pilihan avatar tersimpan. Perenderan diuji secara terpisah.')
            elif (not self._closing and (operation == 'validate'
                  or request['import_revision'] == self._avatar_import_revision)):
                if operation == 'discover':
                    candidates = value['candidates']
                    source = value.get('source')
                    if (type(source) is not str or Path(source) != Path(request['payload']['source'])
                            or not isinstance(candidates, (list, tuple))
                            or not candidates or len(candidates) > 64 or any(not isinstance(item, str) for item in candidates)):
                        raise ValueError()
                    self.avatar_candidates.clear()
                    self.avatar_candidates.addItem('Select a model' if self.language == 'en' else 'Pilih model', None)
                    for candidate in candidates:
                        self.avatar_candidates.addItem(candidate, candidate)
                    self.renderer_status.setText('Select a model explicitly before importing.' if self.language == 'en'
                                                 else 'Pilih model secara eksplisit sebelum mengimpor.')
                elif (operation == 'import' and request['revision'] == self._renderer_revision
                      and request['baseline'] == self._avatar_snapshot['revision']):
                    if not isinstance(value.get('model_path'), str) or not os.path.isabs(value['model_path']):
                        raise ValueError()
                    self.avatar_path.setText(value['model_path'])
                    self.renderer_status.setText('Imported assets checked. Save the draft and test rendering separately.'
                        if self.language == 'en' else 'Aset impor diperiksa. Simpan perubahan dan uji perenderan secara terpisah.')
                elif operation == 'validate' and request['purpose'] == 'resume':
                    self._finish_resume_avatar(request, value)
                elif operation == 'validate' and request['purpose'] in ('preview', 'start'):
                    self._load_validated_avatar(request, value)
        except (ValueError, KeyError, TypeError):
            if operation == 'validate' and request['purpose'] == 'start' and self._start_request:
                self._fail_start('AVATAR')
            elif operation == 'validate' and request['purpose'] == 'preview':
                self._avatar_test_pending = False
            if not self._closing:
                self.renderer_status.setText('Avatar result could not be admitted. Retry recovery.' if self.language == 'en'
                                             else 'Hasil avatar tidak dapat diterima. Coba pemulihan lagi.')
        self._avatar_buttons()
        self._settings_buttons()
        self._start_avatar_refresh()

    def _avatar_editor_saved(self, snapshot):
        # Hash revisions cannot order an editor's delayed notification. Read
        # the current durable pair after all admitted work has retired.
        if not self._closing:
            self._avatar_refresh_pending = True
            if self._start_request:
                self._fail_start('CONFLICT')
            self._start_avatar_refresh()

    def _avatar_path_draft(self):
        value = self.avatar_path.text().strip()
        if not value or '\0' in value:
            raise ValueError('Choose an accessible local model and its assets.')
        return os.path.abspath(value)

    def _avatar_request_current(self, request):
        try:
            return (request['revision'] == self._renderer_revision
                    and request['bank_revision'] == self._bank_revision
                    and request['path'] == self._avatar_path_draft())
        except ValueError:
            return False

    def _advance_avatar_save(self, request):
        if (not self._closing and request['page'] == self.currentId() == self._avatar_page_id
                and request['navigation'] == self._resume_navigation_revision
                and self._avatar_save_done == self._renderer_revision == request['revision']):
            self.next()

    def _start_resume_avatar_check(self):
        if (not self._resume_avatar_pending or self._closing or self._avatar_dirty
                or not self._avatar_pair_ready or not self._settings_ready
                or self._launch_pending and not self._launch_resuming):
            return
        try:
            request_id = self._submit_avatar_settings('validate', purpose='resume',
                model_path=self._avatar_path_draft(), renderer=self._renderer_draft())
        except ValueError:
            return
        if request_id:
            self._resume_avatar_pending = False

    def _finish_resume_avatar(self, request, value):
        initial_entry = (request['page'] == -1 and self.currentId() == self._avatar_page_id
                         and self._resume_navigation_revision == request['navigation'] + 1)
        if (not self._avatar_request_current(request)
                or value.get('model_path') != request['path']
                or request['navigation'] != self._resume_navigation_revision and not initial_entry):
            return
        done = self._resume_completed | {'avatar'}
        target = next((i for i, step in enumerate(self._setup_steps()) if step not in done), self._summary_page_id)
        self.setStartId(target)
        if self.currentId() == self._avatar_page_id and (request['page'] == self._avatar_page_id or initial_entry):
            self.restart()

    def _poll_avatar_save(self):
        self.avatar_settings_runtime.tick()

    def _poll_resume_avatar(self):
        self.avatar_settings_runtime.tick()

    def _resume_navigation_changed(self, _page):
        self._resume_navigation_revision += 1
        if (self.test_future is not None and self.currentId() != self._provider_request['page']):
            self._fence_provider_test()
        self._settings_buttons()
        self._update_step_sidebar()

    def _update_step_sidebar(self):
        if not hasattr(self, '_step_labels'):
            return
        english = self.language == 'en'
        self._sidebar_subtitle.setText('Setup Wizard' if english else 'Penyiapan')
        names = {
            'language': ('Language', 'Bahasa'),
            'avatar': ('Avatar', 'Avatar'),
            'chat': ('Chat provider', 'Penyedia obrolan'),
            'voice': ('Voice', 'Suara'),
            'hearing': ('Hearing', 'Pendengaran'),
            'vision': ('Vision', 'Penglihatan'),
            'pap': ('Photos / PAP', 'Foto / PAP'),
            'memory': ('Memory', 'Memori'),
            'privacy': ('Privacy', 'Privasi'),
            'start': ('Start Amika', 'Mulai Amika'),
        }
        page_steps = {0: 'language', self._avatar_page_id: 'avatar', self._chat_page_id: 'chat',
                      self._summary_page_id: 'start'}
        for step, pid in self._optional_page_ids.items():
            page_steps[pid] = step
        current_step = page_steps.get(self.currentId(), 'language')
        completed = set(self.state.get('completedSteps') or ()) | set(getattr(self, '_resume_completed', ()))
        for index, step in enumerate(self._setup_steps(), 1):
            label = self._step_labels[step]
            title = names[step][0 if english else 1]
            if step == current_step:
                state = 'active'
                prefix = f"{index}. "
            elif step in completed:
                state = 'done'
                prefix = "✓ "
            else:
                state = 'pending'
                prefix = f"{index}. "
            label.setText(f"{prefix}{title}")
            if label.property("stepState") != state:
                label.setProperty("stepState", state)
                label.style().unpolish(label)
                label.style().polish(label)
        self._steps_scroll.ensureWidgetVisible(self._step_labels[current_step], 0, 4)

    def _invalidate_resume_avatar_check(self, *_):
        if self._avatar_applying:
            return
        self._resume_avatar_pending = False
        self._resume_avatar_request = None

    @staticmethod
    def _setup_steps():
        return ('language', 'avatar', 'chat', 'voice', 'hearing', 'vision', 'pap', 'memory', 'privacy', 'start')

    def _language_draft_changed(self, *_):
        if self._settings_applying:
            return
        self._step_revisions['language'] += 1
        self._step_dirty['language'] = True
        self.language = self.language_choice.currentData()
        self.labels = LABELS[self.language]
        self._translate_settings()

    def _translate_settings(self):
        english = self.language == 'en'
        self.setWindowTitle('Amika Setup' if english else 'Penyiapan Amika')
        self._language_page.setTitle(self.labels['language'])
        self._avatar_page.setTitle(self.labels['avatar'])
        self._chat_page.setTitle(self.labels['chat'])
        self._language_note.setText('Save each step to resume later. Optional features can be skipped and edited in Settings.'
            if english else 'Simpan setiap langkah untuk melanjutkan nanti. Fitur opsional dapat dilewati dan diatur di Pengaturan.')
        self._summary_label.setText('Start Amika opens Witch and chat with your saved settings.'
            if english else 'Mulai Amika membuka Witch dan chat dengan pengaturan tersimpan.')
        self.chat_button.setText('Open chat without avatar' if english else 'Buka chat tanpa avatar')
        self.settings_button.setText('Settings' if english else 'Pengaturan')
        self.inspect_button.setText(self.labels['inspect'])
        self.test_button.setText('Test connection' if english else 'Uji koneksi')
        self.delete_chat_key.setText('Delete saved credential' if english else 'Hapus kredensial tersimpan')
        self.retry_settings_button.setText('Retry cleanup' if english else 'Coba pembersihan lagi')
        for button in self._engine_buttons:
            button.setText('Manage local engines…' if english else 'Kelola mesin lokal…')
        for button, texts in ((self.avatar_folder_button, ('Import folder…', 'Impor folder…')),
                              (self.avatar_zip_button, ('Import ZIP…', 'Impor ZIP…')),
                              (self.avatar_import_button, ('Import selected model', 'Impor model terpilih')),
                              (self.avatar_reload_button, ('Reload saved avatar', 'Muat ulang avatar tersimpan')),
                              (self.avatar_recover_button, ('Retry avatar recovery', 'Coba pemulihan avatar'))):
            button.setText(texts[0 if english else 1])
        self.avatar_import_note.setText('Import checks assets. Test avatar rendering separately.' if english
                                       else 'Impor memeriksa aset. Uji perenderan avatar secara terpisah.')
        self._avatar_choose_button.setText(self.labels['choose'])
        for field, key in ((self.avatar_path, 'avatar'), (self.renderer_choice, 'renderer'),
                           (self.core_dll, 'dll'), (self.core_sha256, 'hash'),
                           (self.shader_directory, 'shaders'), (self.bank_directory, 'bank'),
                           (self.avatar_profile, 'profile'), (self.body_mode, 'body')):
            label = self._renderer_form.labelForField(field)
            if label is not None:
                label.setText(self.labels[key])
        for choice, keys in ((self.renderer_choice, ('legacy', 'native', 'software')),
                             (self.avatar_profile, ('witch',)), (self.body_mode, ('full', 'half'))):
            for index, key in enumerate(keys):
                choice.setItemText(index, self.labels[key])
        self.show_wings.setText(self.labels['wings'])
        for button, key in self._renderer_chooser_buttons.items():
            button.setText(self.labels[key])
        for field, english_label, indonesian_label in ((self.adapter, 'Adapter', 'Adaptor'),
                                                      (self.chat_profile_id, 'Profile ID', 'ID profil')):
            label = self._chat_form.labelForField(field)
            if label is not None:
                label.setText(english_label if english else indonesian_label)
        for field, key in ((self.base_url, 'url'), (self.chat_model, 'model'), (self.api_key, 'key')):
            label = self._chat_form.labelForField(field)
            if label is not None:
                label.setText(self.labels[key])
        titles = {'voice': ('Voice', 'Suara'), 'hearing': ('Hearing', 'Pendengaran'),
                  'vision': ('Vision', 'Penglihatan'), 'pap': ('Photos / PAP', 'Foto / PAP'),
                  'memory': ('Memory', 'Memori'), 'privacy': ('Privacy', 'Privasi')}
        for step, actions in self._optional_actions.items():
            self.page(self._optional_page_ids[step]).setTitle(titles[step][0 if english else 1])
            for name, texts in {'save': ('Save this form', 'Simpan formulir ini'),
                               'discard': ('Discard this draft', 'Buang perubahan formulir ini'),
                               'reload': ('Reload this form', 'Muat ulang formulir ini'),
                               'skip': ('Skip this feature', 'Lewati fitur ini'),
                               'test': ('Test selected provider', 'Uji penyedia terpilih')}.items():
                actions[name].setText(texts[0 if english else 1])
            from .settings_forms import SLOT_LABELS
            for index in range(actions['slots'].count()):
                slot = actions['slots'].itemData(index)
                actions['slots'].setItemText(index, SLOT_LABELS[slot][0 if english else 1])
        translate = getattr(self.optional_forms, 'set_language', None)
        if translate is not None:
            translate(self.language)
        self._set_start_button_text()
        self.setButtonText(QWizard.WizardButton.NextButton, 'Next' if english else 'Berikutnya')
        self.setButtonText(QWizard.WizardButton.BackButton, 'Back' if english else 'Kembali')
        self.setButtonText(QWizard.WizardButton.CancelButton, 'Close' if english else 'Tutup')
        self._update_step_sidebar()

    def _settings_buttons(self):
        if not hasattr(self, '_optional_actions'):
            return
        active = (self._settings_ready and self._settings_pending is None and self.test_future is None
                  and self._start_request is None
                  and not self._closing and not getattr(self.settings_runtime, 'halted', False)
                  and not getattr(getattr(self, 'avatar_settings_runtime', None), 'busy', False))
        for name in (QWizard.WizardButton.NextButton, QWizard.WizardButton.BackButton):
            self.button(name).setEnabled(active)
        self.button(QWizard.WizardButton.FinishButton).setEnabled(active and not self._avatar_test_pending)
        for step, actions in self._optional_actions.items():
            for name in ('save', 'discard', 'skip', 'test'):
                actions[name].setEnabled(active)
            actions['reload'].setEnabled(self._settings_pending is None and not self._closing)
        self.test_button.setEnabled(active and self.test_future is None)
        self.chat_button.setEnabled(active)
        self.settings_button.setEnabled(active)
        self.optional_forms.form('vision').find_cameras.setEnabled(active)
        self.retry_settings_button.setEnabled(self._settings_pending is None and not self._closing)
        self._avatar_buttons()

    def _step_revision(self, step):
        if step in self._optional_page_ids:
            return self.optional_forms.form(step).revision
        return self._step_revisions.get(step, 0)

    def _submit_settings(self, operation, payload, *, step=None, initial=False, advance=False):
        if (self._closing or self._settings_pending is not None
                or getattr(self.avatar_settings_runtime, 'busy', False)):
            return False
        try:
            future = self.settings_runtime.submit(operation, payload)
        except Exception as error:
            self.settings_status.setText(safe_settings_error(error, self.language))
            return False
        self._settings_pending = {'future': future, 'operation': operation, 'step': step,
                                  'revision': self._step_revision(step), 'initial': initial,
                                  'advance': advance, 'page': self.currentId(),
                                  'navigation': self._resume_navigation_revision}
        if operation == 'save' and step == 'privacy':
            self._settings_pending['privacy_version'] = payload['expected_version'] + 1
        self._settings_buttons()
        return True

    def _load_chat_form(self, document):
        slot = document['slots'].get('llm') or {}
        identifier = slot.get('profile', 'setup-chat')
        profile = document['profiles'].get(identifier) or {}
        self._chat_profile_id, self._chat_profile, self._chat_slot = identifier, deepcopy(profile), deepcopy(slot)
        self.chat_profile_id.setText(identifier)
        self.adapter.setCurrentIndex(1 if profile.get('adapter') == 'anthropicNative' else 0)
        self.base_url.setText(profile.get('baseUrl', 'https://api.openai.com/v1'))
        self.chat_model.setText(slot.get('model', ''))
        self.api_key.clear()
        self.delete_chat_key.setChecked(False)
        self._step_dirty['chat'] = False
        self._step_versions['chat'] = document['version']

    def _accept_settings(self, value, request):
        document, state = value['document'], value['progress']
        if not isinstance(document, dict) or type(document.get('version')) is not int:
            raise SettingsError()
        if document['version'] < self.draft_version:
            return
        if not self._settings_ready:
            request['initial'] = True
        self.document, self.state = deepcopy(document), deepcopy(state)
        self.theme.set_mode(document.get('ui', {}).get('theme', 'system'))
        if self._avatar_snapshot is not None:
            self.state['avatarPath'] = self._avatar_snapshot['avatar_path']
        self.draft_version = document['version']
        self._settings_ready = True
        chat_refresh = self._apply_settings_to_chats(document,
            privacy_save=document['version'] == request.get('privacy_version'))
        step = request.get('step')
        current = self._step_revision(step) == request['revision']
        self._settings_applying = True
        try:
            for required in ('language', 'chat'):
                should_load = (request['initial'] and not self._step_dirty[required]
                               or required == step and current
                               or required != step and not self._step_dirty[required])
                if not should_load:
                    continue
                if required == 'language':
                    language = document.get('ui', {}).get('language', 'id')
                    self.language_choice.setCurrentIndex(1 if language == 'en' else 0)
                    self.language, self.labels = language, LABELS[language]
                    self._step_dirty[required] = False
                    self._step_versions[required] = document['version']
                else:
                    self._load_chat_form(document)
            for name in self._optional_page_ids:
                form = self.optional_forms.form(name)
                if not form.dirty or name == step and current:
                    form.load(document)
                    self._step_versions[name] = document['version']
            self._step_versions['start'] = document['version']
        finally:
            self._settings_applying = False
        self._translate_settings()
        if request['initial']:
            remaining = set(value.get('remaining', self._setup_steps()))
            done = set(self._setup_steps()) - remaining
            self._resume_avatar_pending = (self._avatar_pair_ready and not self._avatar_dirty
                and 'avatar' in self._avatar_snapshot['progress'].get('completedSteps', ())
                and not self._explicit_renderer)
            done.discard('avatar')
            self._resume_completed = done
            target = next((index for index, name in enumerate(self._setup_steps()) if name not in done),
                          self._summary_page_id)
            initial_entry = (request['page'] == -1 and self.currentId() == 0
                             and self._resume_navigation_revision == request['navigation'] + 1)
            if request['navigation'] == self._resume_navigation_revision or initial_entry:
                self.setStartId(target)
                if self.currentId() >= 0:
                    self.restart()
            if not self._renderer_read_pending and not self._renderer_read_failed:
                self._start_resume_avatar_check()
        if request['operation'] == 'save' and current:
            request['accepted_revision'] = self._step_revision(step)
            self._settings_save_done[step] = request['accepted_revision']
            if request['advance']:
                QTimer.singleShot(0, lambda pending=request: self._advance_settings(pending))
        if chat_refresh:
            self.settings_status.setText('Settings are saved.' if self.language == 'en' else 'Pengaturan tersimpan.')
        else:
            self.settings_status.setText('Settings are saved. Existing chat cleanup needs retry.' if self.language == 'en'
                                        else 'Pengaturan tersimpan. Pembersihan chat yang terbuka perlu dicoba lagi.')
        self._start_avatar_settings_load()

    def _apply_settings_to_chats(self, document, *, privacy_save=False):
        """Committed snapshots enter every chat's normal cancellation/cleanup gate."""
        clean = True
        for owner in tuple(self._chat_owners):
            try:
                if privacy_save and hasattr(owner, 'apply_capture_permissions'):
                    owner.apply_capture_permissions(deepcopy(document))
                else:
                    owner.apply_settings(deepcopy(document))
            except Exception:
                # Keep the chat reachable; one failure cannot withhold privacy
                # revocation from another owner sharing its vision session.
                clean = False
        return clean

    def _poll_settings(self):
        request = self._settings_pending
        if request is not None and request['future'].done():
            self._settings_pending = None
            try:
                value = request['future'].result()
                if not self._closing:
                    operation = request['operation']
                    if operation == 'prepare_start':
                        self._validate_start_avatar(value)
                    elif operation == 'complete_start':
                        self._show_started_companion(value)
                    elif operation == 'discover_cameras':
                        self.optional_forms.form('vision').set_camera_choices(value)
                    else:
                        self._accept_settings(value, request)
                    if operation == 'retry_cleanup':
                        self.settings_status.setText('Cleanup completed. Drafts were preserved.'
                            if self.language == 'en' else 'Pembersihan selesai. Perubahan formulir dipertahankan.')
            except BaseException as error:
                if not self._closing:
                    operation = request['operation']
                    if operation in ('prepare_start', 'complete_start'):
                        code = getattr(error, 'code', None)
                        self._fail_start(code if code in START_ERRORS else
                                         'RECEIPT' if operation == 'complete_start' else 'FAILED')
                    else:
                        self.settings_status.setText(safe_settings_error(error, self.language))
        if self.test_future is not None and self.test_future.done():
            future, self.test_future = self.test_future, None
            try:
                value = future.result()
            except BaseException as error:
                value = {'available': False, 'code': getattr(error, 'code', 'FAILED')}
            request = self._provider_request
            if (request['revision'] == self._step_revision(request['step'])
                    and request['page'] == self.currentId()):
                self._show_provider_test(self._provider_request_generation, value)
        start = self._start_request
        if (start and start['generation'] is not None
                and start['generation'] != self.avatar_session.generation):
            self._fail_start('AVATAR')
        self._settings_buttons()
        self.avatar_settings_runtime.tick()
        self._start_avatar_settings_load()
        self._start_avatar_refresh()
        self._advance_launch()
        self._start_resume_avatar_check()

    def _advance_settings(self, request):
        if (self._closing or request['page'] != self.currentId()
                or request['navigation'] != self._resume_navigation_revision
                or request.get('accepted_revision', request['revision']) != self._step_revision(request['step'])):
            return
        if request['page'] < 0 or self._setup_steps()[request['page']] != request['step']:
            return
        self.next()

    def _save_settings_step(self, step, values, *, advance=True):
        if (not self._settings_ready or self._settings_pending is not None or self._closing
                or self.test_future is not None or getattr(self.settings_runtime, 'halted', False)
                or self.avatar_settings_runtime.busy):
            return False
        revision = self._step_revision(step)
        if advance and self._settings_save_done.get(step) == revision:
            self._settings_save_done.pop(step)
            return True
        self.settings_status.setText('Saving this step…' if self.language == 'en' else 'Menyimpan langkah ini…')
        payload = {'step': step, 'values': deepcopy(values),
                   'expected_version': self._step_versions[step], 'complete': True}
        self._submit_settings('save', payload, step=step, advance=advance)
        return False

    def _save_language(self):
        return self._save_settings_step('language', {'ui': {'language': self.language_choice.currentData()}})

    def _save_optional(self, step, *, advance=True, skip=False):
        form = self.optional_forms.form(step)
        try:
            values = form.skip_values() if skip else form.values()
        except Exception as error:
            self.settings_status.setText(safe_settings_error(error, self.language))
            return False
        return self._save_settings_step(step, values, advance=advance)

    def _discover_cameras(self):
        if self._settings_ready and self.test_future is None and self._start_request is None:
            if self._submit_settings('discover_cameras', None, step='vision'):
                self.optional_forms.form('vision').camera_status.clear()

    def _discard_optional(self, step):
        if self._settings_pending is not None or not self._settings_ready:
            return False
        self.optional_forms.reload_selected(step, self.document)
        self._step_versions[step] = self.document['version']
        self.settings_status.setText('Draft discarded.' if self.language == 'en' else 'Perubahan formulir dibuang.')
        return True

    def _set_start_button_text(self):
        english = self.language == 'en'
        if self._start_retry:
            label = 'Retry Start Amika' if english else 'Coba mulai Amika lagi'
        else:
            label = 'Start Amika' if english else 'Mulai Amika'
        self.setButtonText(QWizard.WizardButton.FinishButton, label)

    def open_from_launcher(self):
        """Choose the first visible surface after reading the saved setup."""
        if self._closing or self._launch_pending or self.isVisible() or self.chat_window is not None:
            return
        self._launch_pending = True
        self._advance_launch()

    def _advance_launch(self):
        if (not self._launch_pending or self._closing or self._start_request is not None
                or self._settings_pending is not None):
            return
        if not self._settings_ready or self._renderer_read_failed:
            self._show_setup_at_launch()
            return
        if self._launch_resuming:
            if not any(request['purpose'] == 'resume' for request in self._avatar_requests.values()):
                self._show_setup_at_launch()
            return
        if self.avatar_settings_runtime.busy:
            return
        if not self._avatar_pair_ready:
            if self._avatar_initial_pending:
                self._show_setup_at_launch()
            return
        remaining = resume_steps(self.document, self._avatar_snapshot['progress'])
        if not self._explicit_renderer and REQUIRED_SETUP_STEPS.isdisjoint(remaining):
            self._resume_avatar_pending = False
            self.setStartId(self._summary_page_id)
            self.restart()
            self._start_companion()
            if self._launch_pending and self._start_request is None:
                self._fail_start('FAILED')
            return
        steps = self._setup_steps()
        target = steps.index(remaining[0]) if remaining else self._summary_page_id
        if self._explicit_renderer:
            target = min(target, self._avatar_page_id)
        self.setStartId(target)
        if target > self._avatar_page_id and self._resume_avatar_pending:
            self._resume_completed = set(steps).difference(remaining, {'avatar'})
            self.setStartId(self._avatar_page_id)
            self._launch_resuming = True
            self._start_resume_avatar_check()
            if not self._resume_avatar_pending:
                return
        self._show_setup_at_launch()

    def _show_setup_at_launch(self):
        self.show()
        self._finish_launch(self)

    def _finish_launch(self, window):
        if self._launch_pending:
            self._launch_pending = self._launch_resuming = False
            self.launch_window_ready.emit(window)

    def _fail_start(self, code):
        if self._closing:
            return
        start, self._start_request = self._start_request, None
        if start is not None:
            if self.chat_window is not None and not self.chat_window.isVisible():
                self.chat_window.close()
            if self._launch_pending and start['generation'] is not None:
                self.avatar_session.loader.cancel()
                close = getattr(self.avatar_session.window, 'close', None)
                if self.avatar_session.presentation_target == 'scene' and close is not None:
                    close()
                    self.avatar_window = None
        self._start_retry = True
        self.avatar_status.setText(START_ERRORS[code][0 if self.language == 'en' else 1])
        self._set_start_button_text()
        if code == 'CONFLICT':
            self._avatar_refresh_pending = True
            self._submit_settings('load', None)
        self._settings_buttons()
        if self._launch_pending:
            self._show_setup_at_launch()

    def _start_companion(self):
        if (self.currentId() != self._summary_page_id or self._closing or self._start_request
                or not self._settings_ready or self._settings_pending is not None
                or self.test_future is not None or self._avatar_test_pending):
            return False
        if not self._avatar_pair_ready or self._renderer_read_failed or not self._avatar_snapshot['avatar_path']:
            self._fail_start('AVATAR')
            return False
        if self.avatar_session is not None and getattr(self.avatar_session, 'is_suspended', False):
            self._fail_start('AVATAR')
            return False
        payload = {'expected_version': self.document['version'],
                   'expected_avatar': self._avatar_snapshot['revision']}
        self._start_request = {'payload': payload, 'generation': None}
        self._start_retry = False
        self._set_start_button_text()
        self.avatar_status.setText('Checking saved setup…' if self.language == 'en'
                                   else 'Memeriksa penyiapan tersimpan…')
        if not self._submit_settings('prepare_start', payload):
            self._fail_start('FAILED')
        return False

    def _start_is_current(self):
        if self._start_request is None or self._closing:
            return False
        payload = self._start_request['payload']
        return (self.currentId() == self._summary_page_id
                and self.document['version'] == payload['expected_version']
                and self._avatar_snapshot['revision'] == payload['expected_avatar']
                and not self._avatar_refresh_pending)

    def _validate_start_avatar(self, available):
        if self._start_request is None:
            return
        if not self._start_is_current():
            self._fail_start('CONFLICT')
        elif available is not True:
            self._fail_start('PROVIDER')
        elif not self._submit_avatar_settings('validate', purpose='start',
                                              model_path=self._avatar_snapshot['avatar_path'],
                                              renderer=self._avatar_snapshot['renderer']):
            self._fail_start('AVATAR')

    def _show_started_companion(self, progress):
        if self._start_request is None:
            return
        if not self._start_is_current():
            self._fail_start('CONFLICT')
            return
        if (self.avatar_session.generation != self._start_request['generation']
                or self.avatar_session.window is None or self.chat_window is None
                or self.chat_window._closing or self.avatar_session.presentation_target != 'scene'
                or self.avatar_session.scene_image().isNull()):
            self._fail_start('FAILED')
            return
        self.state = progress
        self._start_request = None
        self.avatar_status.setText('Amika is ready.' if self.language == 'en' else 'Amika siap.')
        self._present_chat()

    def _present_chat(self):
        chat = self.chat_window
        chat.installEventFilter(self)
        if not chat.isVisible():
            bounds = chat.frameGeometry()
            bounds.moveCenter(chat.screen().availableGeometry().center())
            chat.move(bounds.topLeft())
        self.hide()
        chat.show()
        chat.raise_()
        chat.activateWindow()
        self._finish_launch(chat)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.Close and watched is self.chat_window
                and not self._closing):
            QTimer.singleShot(0, self._close_started_companion)
        return super().eventFilter(watched, event)

    def _close_started_companion(self):
        if not self._closing and self.chat_window._closing and self.close():
            QApplication.quit()

    def reload_settings(self, step=None):
        if step is None:
            step = self._setup_steps()[max(0, self.currentId())]
        self._fence_provider_test()
        return self._submit_settings('load', None, step=step)

    def _retry_settings_cleanup(self):
        return self._submit_settings('retry_cleanup', None)

    def _choose_avatar(self):
        selected, _ = QFileDialog.getOpenFileName(self, self.labels["choose"], "", "Witch (Witch.model3.json witch.model3.json 魔女.model3.json)")
        if selected:
            self.avatar_path.setText(selected)

    def _save_avatar(self):
        if not self._avatar_pair_ready or self._renderer_read_failed:
            return False
        if self._avatar_save_done == self._renderer_revision:
            self._avatar_save_done = None
            return True
        if self._avatar_save is not None:
            return False
        self.renderer_status.setText('Saving the paired avatar selection.' if self.language == 'en'
                                     else 'Menyimpan pasangan pilihan avatar.')
        self._submit_avatar_settings('save', model_path=self._avatar_path_draft(),
                                     renderer=self._renderer_draft(), expected=self._avatar_expected)
        return False

    def _save_chat(self):
        if not self.chat_model.text().strip():
            raise ValueError("Choose a chat model before saving.")
        return self._save_settings_step('chat', self._chat_values())

    def _chat_values(self):
        if self.api_key.text() and self.delete_chat_key.isChecked():
            raise SettingsError()
        identifier = self.chat_profile_id.text().strip()
        profile = {**deepcopy(self._chat_profile), 'adapter': self.adapter.currentData(),
                   'baseUrl': self.base_url.text().strip()}
        if 'id' in profile:
            profile['id'] = identifier
        slot = {**deepcopy(self._chat_slot), 'profile': identifier,
                'model': self.chat_model.text().strip()}
        values = {'profiles': {identifier: profile}, 'slots': {'llm': slot}}
        if self.api_key.text() or self.delete_chat_key.isChecked():
            update = {'origin': endpoint(profile['baseUrl'])}
            if self.api_key.text():
                update['values'] = {'apiKey': self.api_key.text()}
            else:
                update['delete'] = True
            values['secrets'] = {identifier: update}
        return values

    def _test_provider(self):
        try:
            values = self._chat_values()
        except Exception as error:
            self.test_status.setText(safe_settings_error(error, self.language))
            return False
        return self._test_settings_slot('llm', values, step='chat')

    def _test_optional(self, step):
        actions = self._optional_actions[step]
        try:
            values = self.optional_forms.form(step).values()
        except Exception as error:
            self.settings_status.setText(safe_settings_error(error, self.language))
            return False
        return self._test_settings_slot(actions['slots'].currentData(), values, step=step)

    def _test_settings_slot(self, slot, values, *, step):
        if not self._settings_ready or self._settings_pending is not None or self.test_future is not None:
            return False
        self.test_generation += 1
        self._provider_request_generation = self.test_generation
        self._provider_request = {'step': step, 'revision': self._step_revision(step), 'page': self.currentId()}
        try:
            self.test_future = self.settings_runtime.submit('test', {
                'slot': slot, 'values': deepcopy(values), 'step': step,
                'expected_version': self._step_versions[step]})
        except Exception as error:
            target = self.test_status if step == 'chat' else self.settings_status
            target.setText(safe_settings_error(error, self.language))
            return False
        target = self.test_status if step == 'chat' else self.settings_status
        target.setText('Testing…' if self.language == 'en' else 'Menguji…')
        self._settings_buttons()
        return True

    def _invalidate_provider_test(self, *_args):
        if not self._settings_applying:
            self._step_revisions['chat'] += 1
            self._step_dirty['chat'] = True
        self._fence_provider_test()

    def _optional_draft_changed(self, step):
        if self.test_future is not None and self._provider_request['step'] == step:
            self._fence_provider_test()

    def _fence_provider_test(self):
        self.test_generation += 1
        if self.test_future is not None:
            cancel = getattr(self.settings_runtime, 'cancel_test', None)
            if cancel is not None:
                try:
                    cancel()
                except Exception:
                    self.settings_status.setText(safe_settings_error(SettingsError(), self.language))
        self.test_status.clear()
        if self.test_future is not None and self._provider_request['step'] != 'chat':
            self.settings_status.clear()

    def _show_provider_test(self, generation, value):
        if self._closing or generation != self.test_generation:
            return
        self.test_future = None
        self.test_button.setEnabled(True)
        request = getattr(self, '_provider_request', {'step': 'chat'})
        target = self.test_status if request['step'] == 'chat' else self.settings_status
        target.setText(provider_test_text(value, self.language))

    def _open_settings(self):
        if self._closing or not self._settings_ready:
            return False
        for owner in tuple(self._settings_owners):
            if not owner.closed:
                continue
            try:
                clean = owner.shutdown(timeout=0)
            except Exception:
                clean = False
            if not clean:
                self.settings_status.setText('Previous settings cleanup is pending.' if self.language == 'en'
                                             else 'Pembersihan pengaturan sebelumnya belum selesai.')
                return False
            self._settings_owners.remove(owner)
            owner.deleteLater()
        if self.settings_window is None or self.settings_window.closed:
            self.settings_window = self._settings_window_factory(self.paths, self, language=self.language)
            if hasattr(self.settings_window, 'privacy_saved'):
                self.settings_window.privacy_saved.connect(
                    lambda document: self._settings_editor_saved(document, privacy_save=True))
            self.settings_window.saved.connect(self._settings_editor_saved)
            if hasattr(self.settings_window, 'avatar_saved'):
                self.settings_window.avatar_saved.connect(self._avatar_editor_saved)
            self._settings_owners.append(self.settings_window)
        self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()
        return True

    def _settings_editor_saved(self, document, *, privacy_save=False):
        if self._closing:
            return
        if isinstance(document, dict) and type(document.get('version')) is int and document['version'] > self.draft_version:
            self._accept_settings({'document': document, 'progress': self.state}, {
                'step': None, 'revision': 0, 'initial': False, 'operation': 'editor',
                'privacy_version': document['version'] if privacy_save else None,
                'advance': False, 'page': self.currentId(), 'navigation': self._resume_navigation_revision})
            # Dirty wizard drafts retain their captured version. A later Save
            # must conflict until the user explicitly reloads that form.
            self.settings_status.setText('Settings changed. Reload the affected wizard form before saving.'
                if self.language == 'en' else 'Pengaturan berubah. Muat ulang formulir penyiapan sebelum menyimpan.')

    def _open_chat_without_avatar(self):
        if self._open_chat(show=False, with_avatar=False):
            if self.avatar_session is not None:
                self.avatar_session.close()
            self._present_chat()

    def _open_chat(self, *, show=True, with_avatar=True):
        from amika.ui.chat_window import ChatWindow
        if self._closing or not self._settings_ready:
            return
        slot = self.document.get('slots', {}).get('llm') or {}
        if not slot.get('model') or not self.document['profiles'].get(slot.get('profile')):
            self.avatar_status.setText('Configure and save Chat before starting.' if self.language == 'en'
                                       else 'Atur dan simpan penyedia Chat sebelum memulai.')
            return
        for owner in tuple(self._chat_owners):
            if owner._closing and not owner.memory.settled:
                self.avatar_status.setText("The previous chat's memory cleanup is pending. Wait and retry.")
                return
            if owner._closing:
                try:
                    clean = owner.shutdown(timeout=0)
                except Exception:
                    clean = False
                if not clean:
                    self.avatar_status.setText('Previous chat cleanup is pending. Wait and retry.' if self.language == 'en'
                                               else 'Pembersihan chat sebelumnya belum selesai. Tunggu dan coba lagi.')
                    return
                self._chat_owners.remove(owner)
                owner.deleteLater()
        if self.chat_window is None or self.chat_window._closing:
            try:
                # A hidden owner suppresses Chat's Windows taskbar button. Keep
                # lifecycle ownership in _chat_owners without a transient parent.
                self.chat_window = ChatWindow(self.paths, exit_owner=self, language=self.language,
                    player=self.playback_player, relay=self.playback_relay,
                    conversation_policy=self.conversation_policy, settings_document=self.document,
                    show_tray=True, avatar_session=(lambda: self.avatar_session) if with_avatar else None,
                    windows_startup=self._windows_startup)
                self._chat_owners.append(self.chat_window)
                self.destroyed.connect(self.chat_window.deleteLater)
            except Exception:
                self.avatar_status.setText("Amika could not open. Close setup and retry." if self.language == 'en'
                                           else "Amika gagal dibuka. Tutup penyiapan dan coba lagi.")
                return
        self.chat_window.scene_binding.bind()
        if show:
            self._present_chat()
        return True

    def _test_avatar(self):
        if self._closing or self._start_request:
            return
        if self._renderer_read_pending or self._renderer_read_failed:
            if self._renderer_read_pending:
                self.renderer_status.setText(self.labels["renderer_loading"])
            return
        if (self.avatar_session is not None and self.avatar_session.window is None
                and any(not value.process.stopped for value in
                        getattr(self.avatar_session, "_retired", ()))):
            self.inspect_button.setEnabled(True)
            self.avatar_status.setText("The previous avatar is still stopping. Retry shortly.")
            return
        try:
            request_id = self._submit_avatar_settings('validate', purpose='preview',
                model_path=self._avatar_path_draft(), renderer=self._renderer_draft())
        except (ValueError, RuntimeError, OSError):
            request_id = False
        if request_id:
            self._avatar_test_pending = True
            self.avatar_status.setText('Checking selected avatar assets.' if self.language == 'en'
                                       else 'Memeriksa aset avatar terpilih.')
            self._avatar_buttons()

    def _load_validated_avatar(self, request, value):
        starting = request['purpose'] == 'start'
        if starting and not self._start_is_current():
            if self._start_request:
                self._fail_start('CONFLICT')
            return
        if (self._closing or not starting and not self._avatar_request_current(request)
                or value.get('model_path') != request['path']
                or request['baseline'] != self._avatar_snapshot['revision']):
            self._avatar_test_pending = False
            if starting:
                self._fail_start('AVATAR')
            return
        selected = admit_renderer(value['renderer'])
        expected = request['payload']['renderer']
        if (set(selected) != set(expected)
                or any(selected[key] != expected[key] for key in expected if key != 'bank')
                or expected.get('bank') is not None and selected.get('bank') != expected['bank']):
            raise ValueError('Avatar validation changed the selected renderer.')
        try:
            if self.avatar_session is None:
                from amika.ui.avatar_loader import AvatarSession
                self.avatar_session = AvatarSession(self.paths.child('cache/avatar-prepared'), self,
                    renderer_settings=self.paths.root, placement_path=self.paths.avatar_placement_file)
                self.avatar_session.ready.connect(self._avatar_ready)
                self.avatar_session.failed.connect(self._avatar_failed)
            self.avatar_session.set_renderer_selection(selected)
            self.inspect_button.setEnabled(False)
            if starting:
                if getattr(self.avatar_session, 'is_suspended', False):
                    self._fail_start('AVATAR')
                    return
                self._start_request['generation'] = self.avatar_session.generation + 1
            else:
                self._avatar_test_pending = True
            self.avatar_status.setText('Loading avatar.' if self.language == 'en' else 'Memuat avatar.')
            self.avatar_session.load(request['path'], presentation_target='scene' if starting else 'desktop')
        except (ValueError, RuntimeError, OSError):
            self._avatar_test_pending = False
            if starting:
                self._fail_start('AVATAR')
            else:
                self.avatar_status.setText('The selected avatar could not be loaded. Select a valid local model and retry.')

    def _avatar_ready(self, generation):
        if self._closing or generation != self.avatar_session.generation:
            return
        self.avatar_window = self.avatar_session.window
        self._avatar_test_pending = False
        proxy = self.avatar_window
        if callable(getattr(proxy, "send_playback_event", None)):
            self.playback_relay.attach_avatar(proxy, model_session=generation)
            self._playback_proxy = proxy
        elif self._playback_proxy is not None:
            self.playback_relay.attach_avatar(None, model_session=generation)
            self._playback_proxy = None
        self.inspect_button.setEnabled(True)
        self.avatar_status.setText("Avatar siap." if self.language == "id" else "Avatar ready.")
        start = self._start_request
        if (start is not None and start['generation'] == generation
                and self._settings_pending is None):
            if not self._start_is_current():
                self._fail_start('CONFLICT')
            elif (proxy is None or self.avatar_session.presentation_target != 'scene'
                  or self.avatar_session.scene_image().isNull()):
                self._fail_start('AVATAR')
            elif not self._open_chat(show=False):
                self._fail_start('CHAT')
            elif not self._submit_settings('complete_start', start['payload']):
                self._fail_start('RECEIPT')

    def _avatar_failed(self, generation, code):
        if self._closing or generation != self.avatar_session.generation:
            return
        self.avatar_window = self.avatar_session.window
        self._avatar_test_pending = False
        self.inspect_button.setEnabled(True)
        if self._start_request and self._start_request['generation'] == generation:
            self._fail_start('AVATAR')
            return
        self.avatar_status.setText("The selected avatar could not be loaded. Select a valid local model and retry. (" + code + ")")

    def _invalidate_avatar_test(self, *_):
        if self._avatar_applying or self._applying_renderer or self._closing:
            return
        self._avatar_dirty = True
        self._renderer_revision += 1
        self._avatar_save_done = None
        self._avatar_test_pending = False
        self._invalidate_resume_avatar_check()
        if self.avatar_session is not None:
            self.avatar_session.loader.cancel()
            self.inspect_button.setEnabled(True)
            self.avatar_status.clear()

    def _playback_failed(self, code):
        proxy = self._playback_proxy
        if (self._closing or proxy is None or self.avatar_session is None
                or proxy is not self.avatar_session.window
                or self.playback_relay.model_session != getattr(proxy, "model_session", None)):
            return
        proxy.retire_playback(code)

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
                self.settings_status.setText('Local engine cleanup is pending. Retry after it stops.'
                    if self.language == 'en' else
                    'Pembersihan mesin lokal belum selesai. Coba setelah berhenti.')
                return False
            self._engine_owners.remove(owner)
            owner.deleteLater()
        if self.engine_window is None or self.engine_window.closed:
            from .engine_settings_window import EngineSettingsWindow
            factory = self._engine_window_factory or EngineSettingsWindow
            self.engine_window = factory(self.paths, self, language=self.language)
            if hasattr(self.engine_window, 'settings_saved'):
                self.engine_window.settings_saved.connect(self._settings_editor_saved)
            self._engine_owners.append(self.engine_window)
        self.engine_window.show()
        self.engine_window.raise_()
        self.engine_window.activateWindow()
        return True

    def closeEvent(self, event):
        super().closeEvent(event)
        if event.isAccepted():
            self._close_avatar()

    def _close_avatar(self):
        if self._closing:
            return
        self._closing = True
        self._start_request = None
        for owner in self._engine_owners:
            try:
                owner.close()
            except Exception:
                self.settings_status.setText('Local engine cleanup is pending.' if self.language == 'en'
                                             else 'Pembersihan mesin lokal belum selesai.')
        for chat in self._chat_owners:
            chat.close()
        for settings in self._settings_owners:
            try:
                settings.close()
            except Exception:
                self.settings_status.setText('Settings cleanup is pending.' if self.language == 'en'
                                             else 'Pembersihan pengaturan belum selesai.')
        self._fence_provider_test()
        try:
            self.settings_runtime.close(timeout=0)
        except Exception:
            self.settings_status.setText('Settings cleanup is pending.' if self.language == 'en'
                                         else 'Pembersihan pengaturan belum selesai.')
        self._settings_timer.stop()
        self.api_key.clear()
        self.optional_forms.clear_secrets()
        self.playback_relay.close()
        self._playback_proxy = None
        self.playback_player.cancel("shutdown")
        if self.renderer_preferences is not None:
            self.renderer_preferences.close()
        try:
            self.avatar_settings_runtime.shutdown(timeout=0)
        except Exception:
            pass
        self._avatar_save_timer.stop()
        self._resume_avatar_timer.stop()
        if self.avatar_session is not None:
            self.avatar_session.close()
        self.avatar_window = None

    def shutdown_avatar_loading(self, timeout=3.0):
        """Join preparation cleanup after the application GUI loop has exited."""
        deadline = time.monotonic() + max(0.0, timeout)
        self._close_avatar()
        clean = True
        for owner in self._engine_owners:
            try:
                clean = owner.shutdown(timeout=max(0.0, deadline - time.monotonic())) and clean
            except Exception:
                clean = False
        for settings in self._settings_owners:
            try:
                clean = settings.shutdown(timeout=max(0.0, deadline - time.monotonic())) and clean
            except Exception:
                clean = False
        for chat in self._chat_owners:
            clean = chat.shutdown(timeout=max(0.0, deadline - time.monotonic())) and clean
        if self.test_worker:
            clean = self.test_worker.close(timeout=max(0.0, deadline - time.monotonic())) and clean
        if self.renderer_preferences is not None:
            clean = self.renderer_preferences.shutdown(max(0.0, deadline - time.monotonic())) and clean
        try:
            clean = self.avatar_settings_runtime.shutdown(timeout=max(0.0, deadline - time.monotonic())) and clean
        except Exception:
            clean = False
        if self.avatar_session is not None:
            clean = self.avatar_session.shutdown(max(0.0, deadline - time.monotonic())) and clean
        close_player = getattr(self.playback_player, 'close', None)
        if close_player is not None:
            clean = close_player(timeout=max(0.0, deadline - time.monotonic())) and clean
        try:
            clean = self.settings_runtime.shutdown(timeout=max(0.0, deadline - time.monotonic())) and clean
        except Exception:
            clean = False
        return clean
