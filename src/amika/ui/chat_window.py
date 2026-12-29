"""Native typed chat with one owned worker and bounded polled stream updates."""

from dataclasses import dataclass, field
from copy import deepcopy
import time
import weakref
from uuid import uuid4

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel, QPushButton,
                               QSystemTrayIcon, QToolButton, QWidget)

from amika.avatar.caption_text import caption_text
from amika.conversation.text_chat import (MAX_CONTEXT_BYTES, MAX_CONTEXT_TURNS,
    MAX_INPUT_BYTES, StreamMailbox, StreamUpdate, TextChatService, chat_command, configured_registry,
    proactive_command, vision_commentary_command, text_bytes)
from amika.core.worker import AsyncWorker, WorkerBusy
from amika.providers import ProviderError
from amika.providers.errors import MESSAGES
from . import ICON_DIR
from .chat_workspace import ChatSidebar, MessageBubble, MessageComposer
from .companion_scene import CompanionScene
from .scene_binding import SceneBinding
from .speech_playback import SpeechPlayback
from .conversation_automation import ConversationAutomation
from .voice_input import VoiceInput
from .hearing import HandsFree
from .tray import ChatTray, _active_avatar, avatar_hotkey_handlers


LABELS = {
    "en": {"title": "Amika", "you": "You", "send": "Send", "stop": "Stop",
        "clear": "New chat", "ready": "Ready", "replying": "Amika is replying…",
        "stopping": "Stopping…", "cancelled": "Reply stopped", "completed": "Reply complete",
        "input": "Write a message…",
        "invalid": "Enter a message of at most 32 KiB.", "busy": "Wait for the current reply to finish.",
        "internal": "Chat could not continue. Close chat and retry.",
        "cleanup": "Chat cleanup could not be confirmed. Close chat and retry."},
    "id": {"title": "Amika", "you": "Kamu", "send": "Kirim", "stop": "Hentikan",
        "clear": "Chat baru", "ready": "Siap", "replying": "Amika sedang membalas…",
        "stopping": "Menghentikan…", "cancelled": "Balasan dihentikan", "completed": "Balasan selesai",
        "input": "Ketik pesan…",
        "invalid": "Masukkan pesan hingga 32 KiB.", "busy": "Tunggu balasan saat ini selesai.",
        "internal": "Chat tidak dapat dilanjutkan. Tutup chat lalu coba lagi.",
        "cleanup": "Pembersihan chat belum dapat dipastikan. Tutup chat lalu coba lagi."},
}
for _language, _silent, _partial in (
        ('en', 'No reply needed', 'Reply delivered; a conversation stage could not finish.'),
        ('id', 'Tidak perlu balasan', 'Balasan diterima; satu tahap percakapan belum selesai.')):
    LABELS[_language].update({'silent': _silent, 'partial': _partial})
LABELS['en'].update({'voice': 'Voice',
    'voice_failed': 'Reply complete; voice could not finish.', 'muted': 'Reply complete; voice muted.'})
LABELS['id'].update({'voice': 'Suara',
    'voice_failed': 'Balasan selesai; suara belum selesai.', 'muted': 'Balasan selesai; suara dibisukan.'})
_CAPTION_UNBOUND = object()
ID_ERRORS = {
    "AUTH": "Kredensial penyedia ditolak.", "RATE_LIMIT": "Batas permintaan penyedia tercapai.",
    "SERVER": "Layanan penyedia tidak tersedia.", "NETWORK": "Koneksi penyedia gagal.",
    "TIMEOUT": "Batas waktu penyedia berakhir.", "BAD_REQUEST": "Permintaan atau pengaturan penyedia tidak valid.",
    "BAD_RESPONSE": "Respons penyedia tidak valid.", "UNSUPPORTED": "Penyedia tidak mendukung chat ini.",
    "UNCONFIGURED": "Atur penyedia chat terlebih dahulu.",
}


@dataclass
class _Turn:
    command: object
    mailbox: StreamMailbox
    future: object
    user_text: str
    bubble: MessageBubble
    sequence: int = 0
    text: str = ""
    terminal: StreamUpdate | None = None
    metadata: list = field(default_factory=list, repr=False)
    parts: dict = field(default_factory=dict, repr=False)
    caption_part: str | None = None
    caption_proxy: object = field(default=_CAPTION_UNBOUND, repr=False)


class ChatWindow(QWidget):
    """Opening chat never reads credentials or contacts a provider; Send does."""

    def __init__(self, paths, parent=None, *, language="en", registry_factory=None,
                 worker_factory=AsyncWorker, player=None, relay=None,
                 conversation_policy=None, automation_clock=time.monotonic, capture_factory=None,
                 listening_factory=None, vision_session_factory=None, vision_monitor_factory=None,
                 memory_runtime_factory=None, pap_runtime_factory=None, settings_document=None,
                 settings_window_factory=None, show_tray=False, avatar_session=None,
                 windows_startup=None, scene_factory=CompanionScene, exit_owner=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.paths = paths
        self.language = language if language in LABELS else "en"
        self.labels = LABELS[self.language]
        self.setWindowTitle(self.labels["title"])
        self.setWindowIcon(QIcon(str(ICON_DIR / 'icon.png')))
        self.setObjectName("amikaWindow")
        from .theme import APP_STYLESHEET
        self.setStyleSheet(APP_STYLESHEET)
        available = self.screen().availableGeometry()
        self.resize(min(1280, max(320, available.width() - 24)),
                    min(780, max(320, available.height() - 52)))
        self._closing = False
        self.tray = None
        self.shortcuts = None
        self._worker_closed = False
        self._halted = False
        self._failed_mailboxes = []
        self._generation = 0
        self._active = None
        self._avatar_session = avatar_session
        self._caption_proxy = None
        self._history = []
        self._bubbles = []
        self._settings_document = self._settings_pending = None
        self._settings_revision = 0
        self._settings_load_runtime = self._settings_load_future = None
        self._settings_load_closing = False
        self._settings_window_factory = settings_window_factory
        self.settings_window = None
        self._settings_owners = []
        self.speech = SpeechPlayback(self, player=player, relay=relay)
        self._service = TextChatService(registry_factory or (lambda: configured_registry(paths)), evidence_paths=paths)

        self.input = MessageComposer()
        self.input.setPlaceholderText(self.labels["input"])
        self.send_button = QPushButton(self.labels["send"])
        self.stop_button = QPushButton(self.labels["stop"])
        self.clear_button = QPushButton(self.labels["clear"])
        self.settings_button = QToolButton()
        self.settings_button.setText('Settings' if self.language == 'en' else 'Pengaturan')
        self.settings_button.clicked.connect(self.open_settings)
        self.voice_checkbox = QCheckBox(self.labels['voice'])
        self.voice_checkbox.toggled.connect(self._voice_changed)
        self.automation = ConversationAutomation(self, self._service.registry_factory,
            policy=conversation_policy, clock=automation_clock)
        self.voice_input = VoiceInput(self, self._service.registry_factory, clock=automation_clock,
            **({'capture_factory': capture_factory} if capture_factory is not None else {}))
        self.hearing = HandsFree(self, clock=automation_clock,
            **({'listening_factory': listening_factory} if listening_factory is not None else {}))
        from .vision_monitor import VisionControl
        vision_options = {}
        if vision_session_factory is not None:
            vision_options['session_factory'] = vision_session_factory
        if vision_monitor_factory is not None:
            vision_options['monitor_factory'] = vision_monitor_factory
        self.vision = VisionControl(self, self._service.registry_factory, **vision_options)
        from .chat_vision import ChatVision
        self.chat_vision = ChatVision(self)
        from .vision_commentary import VisionCommentary
        self.vision_commentary = VisionCommentary(self)
        from .memory_control import MemoryControl
        self.memory = MemoryControl(self, runtime_factory=memory_runtime_factory)
        from .pap_control import PapControl
        self.pap = PapControl(self, runtime_factory=pap_runtime_factory)
        self.status = QLabel(self.labels["ready"])
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.scene = scene_factory(self.paths, self, language=self.language)
        self.sidebar = ChatSidebar(self)
        self.sidebar.setFixedWidth(max(280, self.width() // 5))
        layout.addWidget(self.scene, 1)
        layout.addWidget(self.sidebar)
        self.scene_binding = SceneBinding(self, self.scene, avatar_session)
        self.scene.background_error.connect(self.sidebar.show_error)
        self.scene_binding.status_message.connect(self.sidebar.show_error)
        self.input.submitted.connect(self.send_button.click)
        self.setFocusProxy(self.input)
        self.input.setFocus(Qt.FocusReason.OtherFocusReason)
        self.input.textChanged.connect(self._input_activity)
        self.send_button.clicked.connect(self.send)
        self.stop_button.clicked.connect(self.cancel)
        self.clear_button.clicked.connect(self.clear_chat)
        self._timer = QTimer(self)
        self._timer.setInterval(20)
        self._timer.timeout.connect(self._poll)

        self._worker = worker_factory(self._service.handle, capacity=1).start()
        policy = self.automation.policy
        if not hasattr(policy, '_settings_peers'):
            policy._settings_peers = weakref.WeakSet()
            policy._settings_retired_peers = []
        policy._settings_peers.add(self)
        self._timer.start()
        self._buttons()
        if settings_document is not None:
            self.apply_settings(settings_document)
        if show_tray:
            from amika.desktop.shortcuts import register_desktop_shortcuts
            handlers = {'microphone': lambda: self.set_microphone_muted(not self.microphone_muted)}
            if avatar_session is not None:
                handlers.update(avatar_hotkey_handlers(lambda: None if self._closing else avatar_session(),
                                                       scene_binding=self.scene_binding))
            self.shortcuts = register_desktop_shortcuts(QApplication.instance(), handlers,
                                                        data_root=self.paths.root)
            if QSystemTrayIcon.isSystemTrayAvailable():
                self.tray = ChatTray(self, avatar_session, windows_startup, exit_owner=exit_owner)

    @property
    def active_turn(self):
        return self._active.command.command_id if self._active is not None else None

    def resizeEvent(self, event):
        if hasattr(self, 'sidebar'):
            self.sidebar.setFixedWidth(max(280, event.size().width() // 5))
        super().resizeEvent(event)

    def _show_error(self, text):
        self.status.setText(text)
        self.sidebar.show_error(text)

    def shortcut_label(self, command):
        return self.shortcuts.label(command) if self.shortcuts is not None else ''

    @property
    def microphone_muted(self):
        return getattr(self.automation.policy, 'microphone_muted', False)

    def set_microphone_muted(self, muted):
        if self._closing or muted == self.microphone_muted:
            return
        policy = self.automation.policy
        policy.microphone_muted = muted
        peers = (peer for peer in (*policy._settings_peers, self) if not peer._closing)
        for peer in dict.fromkeys(peers):
            peer.hearing.microphone_changed(peer.voice_input.enabled)
            if muted:
                peer.voice_input.cancel()
            if not peer.voice_input.busy:
                peer.voice_input._label('ready' if peer.voice_input.enabled else 'off')
            peer._buttons()
        if self.language == 'en':
            text = 'Microphone muted.' if muted else 'Microphone unmuted.'
        else:
            text = 'Mikrofon dibisukan.' if muted else 'Pembisuan mikrofon dilepas.'
        self._display_caption(self._caption_avatar(), text)

    def _buttons(self):
        input_busy = hasattr(self, 'voice_input') and self.voice_input.busy
        input_busy = input_busy or hasattr(self, 'hearing') and self.hearing.busy
        input_busy = input_busy or hasattr(self, 'chat_vision') and self.chat_vision.busy
        input_busy = input_busy or hasattr(self, 'vision_commentary') and self.vision_commentary.busy
        idle = (self._active is None and not input_busy and not self._closing and not self._halted
                and not self._settings_waiting)
        self.send_button.setEnabled(idle)
        self.clear_button.setEnabled(idle)
        self.stop_button.setEnabled(not self._closing and (input_busy or self._active is not None
            and not self._active.mailbox.is_set() or self.pap.busy))
        self.stop_button.setVisible(self.stop_button.isEnabled())
        self.send_button.setVisible(not self.stop_button.isEnabled())
        if hasattr(self, 'voice_input'):
            self.voice_input._buttons()
        available = not self._closing and not self._halted
        self.voice_checkbox.setEnabled(available and not self.speech.halted)
        for feature in (self.automation, self.hearing, self.vision_commentary):
            feature.checkbox.setEnabled(available and not feature.closed and not feature.halted)
        self.settings_button.setEnabled(not self._closing and not self._halted)
        if self._settings_waiting:
            for control in (self.voice_checkbox, self.automation.checkbox, self.voice_input.checkbox,
                            self.hearing.checkbox, self.vision_commentary.checkbox, self.memory.checkbox,
                            self.pap.checkbox, self.voice_input.button, self.vision.button,
                            self.memory.button, self.memory.recover_button, self.pap.button):
                control.setEnabled(False)
        if self.tray is not None:
            self.tray.refresh()
        self.sidebar.update_state()

    @property
    def _settings_waiting(self):
        shared = getattr(self.automation.policy, '_settings_target_document', None)
        return (self._settings_pending is not None or self._settings_load_runtime is not None
                or shared is not None and self._settings_document != shared)

    def load_saved_settings(self, runtime_factory=None):
        """Explicit startup read, owned off-thread until loader cleanup finishes."""
        if self._closing or self._halted or self._settings_load_runtime is not None:
            return False
        if runtime_factory is None:
            from amika.settings.runtime import SettingsRuntime
            runtime_factory = SettingsRuntime
        try:
            runtime = runtime_factory(self.paths)
            self._settings_load_runtime = runtime
            self._settings_load_closing = False
            self._settings_load_future = runtime.submit('load')
        except Exception:
            self._settings_load_closing = True
            self._show_error(self.labels['internal'])
            self._buttons()
            return False
        self._retire_settings_work(retire_shared=False)
        self.status.setText('Loading saved settings…' if self.language == 'en'
                            else 'Membaca pengaturan tersimpan…')
        self._buttons()
        return True

    def _poll_settings_load(self):
        runtime = self._settings_load_runtime
        if runtime is None:
            return
        future = self._settings_load_future
        if future is not None and future.done():
            self._settings_load_future = None
            self._settings_load_closing = True
            try:
                value = future.result()
                if not self._closing:
                    self.apply_settings(value['document'])
            except BaseException:
                if not self._closing:
                    self._show_error(self.labels['internal'])
        if self._closing or self._settings_load_closing:
            try:
                clean = runtime.close(timeout=0)
            except BaseException:
                clean = False
                self._halted = True
            if clean:
                self._settings_load_runtime = self._settings_load_future = None
                self._settings_load_closing = False
            elif getattr(runtime, 'halted', False):
                self._show_error(self.labels['cleanup'])

    def apply_settings(self, document):
        """Admit a selected settings snapshot; old work retires before replacement."""
        return self._apply_settings(document)

    def apply_vision_defaults(self, document):
        """Adopt a saved monitor selection without interrupting current capture or chat."""
        return self._apply_settings(document, vision_edit='defaults')

    def apply_capture_permissions(self, document):
        """Revoke individual sources after a confirmed Privacy form save."""
        return self._apply_settings(document, vision_edit='privacy')

    def _apply_settings(self, document, *, vision_edit=None):
        from amika.settings.schema import validate_document, SettingsError
        from amika.settings.forms import form_preferences
        try:
            selected = validate_document(document, persisted=vision_edit is not None or 'version' in document)
            preferences = form_preferences(selected)
            photo_selection = self.pap.selection_from_settings(selected)
        except (SettingsError, ValueError, TypeError):
            self._show_error(self.labels['internal'])
            return False
        if self._closing or self._halted:
            return False
        previous = (self._settings_pending['document'] if self._settings_pending is not None
                    else self._settings_document)
        policy = self.automation.policy
        shared = getattr(policy, '_settings_target_document', None)
        if shared is None:
            shared = getattr(policy, '_settings_document', None)
        if shared is not None and (previous is None or shared.get('version', 0) > previous.get('version', 0)):
            previous = shared
        if previous is not None:
            version, last = selected.get('version', 0), previous.get('version', 0)
            if version < last or version == last and selected != previous:
                return False
            if selected == previous and (self._settings_document == selected
                    or self._settings_pending is not None and self._settings_pending['document'] == selected):
                return True
        current_shared = getattr(policy, '_settings_document', None) == selected
        peers = tuple(peer for peer in policy._settings_peers if not peer._closing) if not current_shared else (self,)
        if vision_edit and self._adopt_vision_edit(selected, preferences, peers, vision_edit):
            return True
        # Publish the latest admission before any peer can restore older privacy.
        policy._settings_target_document = deepcopy(selected)
        # Phase one is plain state: all admissions precede Qt cancellation signals.
        for peer in peers:
            peer._settings_revision += 1
            peer._settings_pending = dict(document=deepcopy(selected), preferences=deepcopy(preferences),
                photo_selection=deepcopy(photo_selection), revision=peer._settings_revision)
            if peer._active is not None:
                peer._active.invalidated = True
                peer._active.mailbox.mute_voice()
                peer._active.mailbox.cancel()
        session = self.vision.session
        if session is not None and not current_shared:
            session._native_settings_pending = True
        # Phase two may invoke reentrant slots; every producer already sees a fence.
        policy._settings_retirement_depth = getattr(policy, '_settings_retirement_depth', 0) + 1
        try:
            for peer in peers:
                peer._retire_settings_work(retire_shared=not current_shared)
                peer._buttons()
        finally:
            policy._settings_retirement_depth -= 1
        self.status.setText('Waiting for settings cleanup…' if self.language == 'en'
                            else 'Menunggu pembersihan pengaturan…')
        self._advance_settings()
        self._buttons()
        return True

    request_settings_apply = apply_settings

    def _adopt_vision_edit(self, selected, preferences, peers, edit):
        policy = self.automation.policy
        previous = getattr(policy, '_settings_document', None)
        # A skipped version may include a credentials edit absent from the public document.
        if (previous is None or 'version' not in previous or selected['version'] != previous['version'] + 1
                or getattr(policy, '_settings_retirement_depth', 0)
                or any(peer._halted or peer._settings_waiting or peer._settings_document != previous
                       for peer in peers)):
            return False
        section, fields = (('preferences', ('screenCaptureAllowed', 'cameraCaptureAllowed')) if edit == 'privacy'
                           else ('vision', ('screenRegion', 'cameraFingerprint')))
        saved = selected.get(section, {})
        values = {key: saved[key] for key in fields if key in saved}
        if selected != {**previous, 'version': selected['version'], section: {**previous.get(section, {}), **values}}:
            return False

        session = self.vision.session
        if session is not None and session._native_settings_pending:
            return False
        policy._settings_target_document = deepcopy(selected)
        policy._settings_document = deepcopy(selected)
        for peer in peers:
            peer._settings_document = deepcopy(selected)
            peer._settings_revision += 1
        if edit == 'privacy':
            for peer in peers:
                peer.vision.set_permissions(preferences['visionEnabled'], preferences['screenCaptureAllowed'],
                                            preferences['cameraCaptureAllowed'])
                peer._buttons()
            for monitor in tuple(getattr(session, '_native_monitors', ())):
                monitor.saved_defaults(selected)
        elif session is not None and not session.closed:
            session.update_selection_defaults(values)
        return True

    def _retire_settings_work(self, *, retire_shared=True):
        # Disable autonomous producers before muting/cancelling can tick them.
        self.automation.checkbox.setChecked(False)
        self.vision_commentary.checkbox.setChecked(False)
        if self._active is not None:
            self._active.invalidated = True
            self._active.mailbox.cancel()
        self.cancel()
        self.speech.cancel('settings_changed')
        self.voice_checkbox.setChecked(False)
        self.hearing.checkbox.setChecked(False)
        self.voice_input.checkbox.setChecked(False)
        self.memory.checkbox.setChecked(False)
        self.pap.checkbox.setChecked(False)
        if retire_shared:
            self.vision.retire_settings()
        else:
            for monitor in self.vision.monitors:
                monitor.close()

    def _settings_resources_clean(self, *, owned_only=False):
        return (not self._halted and self._active is None and not self._failed_mailboxes
                and self.speech.settled and not self.speech.halted
                and (owned_only and not self.speech._owns_player or self.speech.player.clock.identity is None
                     and all(owner.stopped for owner in self.speech.player.retired))
                and self.voice_input.settled and self.hearing.settled
                and self.chat_vision.settled and self.vision_commentary.settled
                and self.automation._job is None and not self.automation.retained_owners
                and not self.automation.halted and self.memory.settled and self.pap.settled
                and self._settings_load_runtime is None
                and not any(getattr(owner, 'closed', False) for owner in self._settings_owners)
                and (self.vision.settled if owned_only else self.vision.settings_settled)
                and (not self._closing or self._worker_closed and self.automation.worker_closed
                     and self.voice_input.worker_closed))

    def _prune_settings_peers(self):
        policy = self.automation.policy
        for peer in tuple(policy._settings_retired_peers):
            if peer._settings_resources_clean(owned_only=True):
                policy._settings_retired_peers.remove(peer)
                policy._settings_peers.discard(peer)

    def _observe_shared_settings(self):
        self._prune_settings_peers()
        if self._closing or self._halted:
            return
        policy = self.automation.policy
        if getattr(policy, '_settings_retirement_depth', 0):
            return
        shared = getattr(policy, '_settings_target_document', None)
        if shared is None:
            shared = getattr(policy, '_settings_document', None)
        current = self._settings_pending['document'] if self._settings_pending is not None else self._settings_document
        if shared is not None and (current is None or shared.get('version', 0) > current.get('version', 0)):
            self.apply_settings(shared)

    def _advance_settings(self):
        pending = self._settings_pending
        if pending is None or self._closing or self._halted:
            return
        document = pending['document']
        policy = self.automation.policy
        if getattr(policy, '_settings_retirement_depth', 0):
            return
        shared = getattr(policy, '_settings_target_document', None)
        if shared is not None and document.get('version', 0) < shared.get('version', 0):
            self.apply_settings(shared)
            return
        self._prune_settings_peers()
        current_shared = getattr(policy, '_settings_document', None) == document
        if current_shared:
            if not self._settings_resources_clean(owned_only=True):
                return
            changes = [(self, pending)]
        else:
            changes = []
            for peer in tuple(policy._settings_peers):
                if peer._closing:
                    if not peer._settings_resources_clean(owned_only=True):
                        return
                    continue
                candidate = peer._settings_pending
                if candidate is None or candidate['document'] != document or not peer._settings_resources_clean():
                    return
                changes.append((peer, candidate))
            policy._settings_document = deepcopy(document)
        # Mark every peer committed before feature callbacks can start new work.
        for peer, candidate in changes:
            peer._settings_document = deepcopy(document)
            peer._settings_pending = None
        if not current_shared and self.vision.session is not None:
            self.vision.session._native_settings_pending = False
        for peer, candidate in changes:
            peer._install_settings(document, candidate['preferences'], candidate['photo_selection'])
            peer._buttons()

    def _install_settings(self, document, preferences, photo_selection):
        self._settings_document = deepcopy(document)
        self.language = document.get('ui', {}).get('language', self.language)
        self.labels = LABELS[self.language]
        self.setWindowTitle(self.labels['title'])
        for control, key in ((self.send_button, 'send'), (self.stop_button, 'stop'),
                             (self.clear_button, 'clear'), (self.voice_checkbox, 'voice')):
            control.setText(self.labels[key])
        self.settings_button.setText('Settings' if self.language == 'en' else 'Pengaturan')
        self.input.setPlaceholderText(self.labels['input'])
        self.sidebar.set_language(self.language)
        self.scene.set_language(self.language)
        for bubble in self._bubbles:
            if bubble.user:
                bubble.speaker.setText(self.labels['you'])
                bubble.body.setAccessibleName(self.labels['you'])
        english = self.language == 'en'
        for control, en, id_ in (
                (self.automation.checkbox, 'Automatic conversation', 'Percakapan otomatis'),
                (self.voice_input.checkbox, 'Microphone', 'Mikrofon'),
                (self.voice_input.button, 'Hold to talk', 'Tahan untuk bicara'),
                (self.hearing.checkbox, 'Hands-free', 'Bicara otomatis'),
                (self.vision.button, 'Vision monitor', 'Monitor penglihatan'),
                (self.vision_commentary.checkbox, 'Visual commentary', 'Komentar visual'),
                (self.memory.checkbox, 'Memory', 'Memori'),
                (self.memory.button, 'Manage memory', 'Kelola memori'),
                (self.memory.recover_button, 'Recover storage', 'Pulihkan penyimpanan'),
                (self.pap.checkbox, 'Photos / PAP', 'Foto / PAP'),
                (self.pap.button, 'Take a photo', 'Ambil foto')):
            control.setText(en if english else id_)
        self._service.vision_router = None
        self.automation._ready = False
        self.automation._next_discovery = 0
        self.automation.available = {'reflection': False, 'llm': False, 'tts': False}
        self.vision.configure(document)
        self.vision.set_permissions(preferences['visionEnabled'], preferences['screenCaptureAllowed'],
                                    preferences['cameraCaptureAllowed'])
        self.voice_checkbox.setChecked(preferences['voiceEnabled'])
        self.voice_input.checkbox.setChecked(preferences['pttEnabled'])
        self.hearing.checkbox.setChecked(preferences['pttEnabled'] and preferences['handsFreeEnabled'])
        self.automation.checkbox.setChecked(preferences['voiceEnabled']
                                            and preferences['automaticConversationEnabled'])
        self.vision_commentary.checkbox.setChecked(preferences['voiceEnabled']
            and preferences['visionEnabled'] and preferences['visionCommentaryEnabled'])
        self.memory.checkbox.setChecked(preferences['memoryEnabled'])
        self.voice_input._label('ready' if self.voice_input.checkbox.isChecked() else 'off')
        self.hearing._label('waiting' if self.hearing.enabled else 'off')
        self.vision_commentary._label('ready' if self.vision_commentary.enabled else 'off')
        if not self.memory.enabled:
            self.memory._label('off')
        if preferences['papEnabled']:
            self.pap.apply_saved_selection(photo_selection)
        self.status.setText('Saved settings applied.' if self.language == 'en'
                            else 'Pengaturan tersimpan diterapkan.')

    def open_settings(self):
        if self._closing or self._halted:
            return None
        if self._settings_load_runtime is not None:
            self._show_error(self.labels['busy'])
            return None
        self._poll_settings_windows()
        if any(getattr(owner, 'closed', False) for owner in self._settings_owners):
            self._show_error(self.labels['cleanup'])
            return None
        if self.settings_window is None or getattr(self.settings_window, 'closed', False):
            factory = self._settings_window_factory
            if factory is None:
                from .settings_window import SettingsWindow
                factory = SettingsWindow
            owner = factory(self.paths, parent=self, language=self.language)
            if hasattr(owner, 'privacy_saved'):
                owner.privacy_saved.connect(self.apply_capture_permissions)
            owner.saved.connect(self.apply_settings)
            self.settings_window = owner
            self._settings_owners.append(owner)
        if self.settings_window.isMinimized():
            self.settings_window.showNormal()
        else:
            self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()
        return self.settings_window

    def _poll_settings_windows(self):
        for owner in tuple(self._settings_owners):
            if not getattr(owner, 'closed', False):
                continue
            try:
                clean = owner.shutdown(timeout=0)
            except BaseException:
                clean = False
            if clean:
                self._settings_owners.remove(owner)
                if self.settings_window is owner:
                    self.settings_window = None
                owner.deleteLater()

    def _bubble(self, speaker, text=""):
        bubble = MessageBubble(speaker, text, user=speaker == self.labels['you'])
        self._bubbles.append(bubble)
        self.sidebar.pages.setCurrentWidget(self.sidebar.log)
        self.sidebar.log.add_message(bubble)
        # Failed/cancelled display rows cannot grow the transcript without limit.
        while len(self._bubbles) > 2 * MAX_CONTEXT_TURNS + 2:
            retired = self._bubbles.pop(0)
            self.sidebar.log.remove_message(retired)
        return bubble

    def send(self):
        if self.hearing.busy:
            self.hearing.pause()
            return False
        if self.voice_input.busy:
            self.voice_input.cancel()
            return False
        return self._send_text(self.input.toPlainText().strip())

    def _send_text(self, text, *, turn_id=None, generation=None):
        if (self._closing or self._halted or self._settings_waiting
                or self._active is not None or self.voice_input.busy
                or self.chat_vision.busy or self.vision_commentary.busy):
            return False
        self.hearing.pause()
        try:
            text_bytes(text, MAX_INPUT_BYTES)
            if not text:
                raise ProviderError("BAD_REQUEST")
            if generation is not None and generation != self._generation + 1:
                return False
            if self.pap.enabled:
                from amika.pap.intent import detect_selfie_intent
                if detect_selfie_intent(text):
                    if not self.pap.ready:
                        self.pap.open_dialog()
                        return False
                    accepted = self.pap.request(text, turn_id=turn_id or uuid4().hex)
                    if accepted:
                        self.input.clear()
                        self.automation.user_activity(active=False)
                        self.pap.open_dialog()
                    return accepted
            self.automation.user_activity(active=False)
            messages = [*self._history, {"role": "user", "content": text}]
            while sum(len(item["content"].encode("utf-8")) for item in messages) > MAX_CONTEXT_BYTES:
                del messages[:2]
            if generation is not None and generation != self._generation + 1:
                return False
            guidance = self.automation.guidance()
            command = chat_command(turn_id or uuid4().hex, self._generation + 1, messages,
                voice=self.voice_checkbox.isChecked(), guidance=guidance,
                guidance_deadline=self.automation.guidance_deadline(guidance),
                vision=self.chat_vision.snapshot(text))
            mailbox = StreamMailbox(command)
            self.chat_vision.attach(command, mailbox)
            self._service.mailbox = mailbox
            self._attach_memory(command, mailbox)
            future = self._worker.submit(command)
        except ProviderError:
            self._show_error(self.labels["invalid"])
            return False
        except WorkerBusy:
            self.chat_vision.cancel()
            self._show_error(self.labels["busy"])
            return False
        except Exception:
            self.chat_vision.cancel()
            self._show_error(self.labels["internal"])
            return False
        self._generation = command.generation
        self._bubble(self.labels["you"], text)
        self._active = _Turn(command, mailbox, future, text, self._bubble("Amika"))
        self.automation.turn_started(self._active)
        previous = self.input.blockSignals(True)
        self.input.clear()
        self.input.blockSignals(previous)
        self.sidebar.show_error('')
        self.status.setText(self.labels["replying"])
        self._buttons()
        return True

    def _input_activity(self):
        self.automation.user_activity(active=bool(self.input.toPlainText().strip()))
        self.voice_input.cancel()
        self.hearing.pause()
        if self._active is not None and (self.chat_vision.busy
                or self._active.mailbox.vision_context_published and self._active.mailbox.vision_dependencies
                or self._active.mailbox.guidance_consumed and getattr(self._active, 'guidance_visual_leases', ())):
            self._active.invalidated = True
            self._active.mailbox.cancel()
            self.chat_vision.cancel()
            self.speech.cancel('typing')

    def _start_proactive(self, attempt, decision, vision_lease=None):
        if (self._closing or self._halted or self._settings_waiting
                or self._active is not None or self.input.toPlainText().strip()
                or not self.automation.enabled or not self.voice_checkbox.isChecked()
                or self.voice_input.busy
                or self.hearing.busy
                or self.chat_vision.busy
                or self.vision_commentary.busy
                or not self.automation.policy.current(attempt)):
            return False
        try:
            guidance = self.automation.guidance()
            deadline = self.automation.guidance_deadline(guidance)
            if vision_lease is not None:
                deadline = min(deadline, vision_lease.deadline) if deadline is not None else vision_lease.deadline
            command = proactive_command(uuid4().hex, self._generation + 1, self._history,
                reason=attempt.reason, topic=decision['topic'], cue=decision['cue'],
                guidance=guidance, guidance_deadline=deadline)
            mailbox = StreamMailbox(command)
            self._service.mailbox = mailbox
            self._attach_memory(command, mailbox)
            future = self._worker.submit(command)
        except (ProviderError, RuntimeError):
            return False
        self._generation = command.generation
        self._active = _Turn(command, mailbox, future, '', self._bubble('Amika'))
        self.automation.turn_started(self._active, attempt)
        self._active.reflection_vision_lease = vision_lease
        self.status.setText(self.labels['replying'])
        self._buttons()
        return True

    def _start_vision_commentary(self, ticket, decision, tts_available):
        if (self._active is not None or self._closing or self._halted or self._settings_waiting
                or not self.vision_commentary.enabled or self.voice_input.busy
                or self.hearing.busy or self.chat_vision.busy or self.input.toPlainText().strip()):
            return False
        self.hearing.pause()
        if not self.hearing.settled:
            return False
        policy, session_id = self.automation.policy, self.automation.session_id
        identity = uuid4().hex
        attempt = policy.start_vision(session_id, self.automation.clock(), identity,
            identity + ':speech', tts_available=tts_available, voice_ready=self.voice_checkbox.isChecked())
        if attempt is None:
            return False
        try:
            command = vision_commentary_command(identity, self._generation + 1,
                decision['text'], decision['emotion'], decision.get('speechEmotion'))
            mailbox = StreamMailbox(command)
            self._service.mailbox = mailbox
            self._attach_memory(command, mailbox)
            future = self._worker.submit(command)
        except (ProviderError, RuntimeError):
            policy.fail(attempt, 'speech_failed')
            return False
        self._generation = command.generation
        self._active = _Turn(command, mailbox, future, '', self._bubble('Amika'))
        self._active.vision_ticket = ticket
        self.automation.turn_started(self._active, attempt)
        self.status.setText(self.labels['replying'])
        self._buttons()
        return True

    def cancel(self):
        self._clear_caption()
        photo_cancelled = self.pap.cancel() if self.pap.busy else False
        hearing_cancelled = self.hearing.busy or self.hearing.listening
        self.hearing.pause()
        input_cancelled = self.voice_input.cancel()
        self.chat_vision.cancel()
        self.vision_commentary.cancel()
        if self._active is None:
            return input_cancelled or hearing_cancelled or photo_cancelled
        cancelled = self._active.mailbox.cancel()
        self.speech.cancel()
        self.automation.user_activity(active=bool(self.input.toPlainText().strip()))
        self.status.setText(self.labels["stopping"])
        self._buttons()
        return cancelled

    def _voice_changed(self, enabled):
        if not enabled and hasattr(self, 'vision_commentary'):
            self.vision_commentary.cancel()
        if not enabled and self._active is not None:
            self._active.mailbox.mute_voice()
            self.speech.cancel('muted', muted=True)
        self.automation.tick()

    def _retire_visual_guidance(self, turn):
        if turn is not None and getattr(turn, 'guidance_visual_leases', ()):
            from amika.vision.context_lease import context_current
            if not all(context_current(lease) for lease in turn.guidance_visual_leases):
                if turn.mailbox.invalidate_guidance():
                    turn.invalidated = True
                    self.speech.cancel('vision_changed')

    def _attach_memory(self, command, mailbox):
        if not self.memory.ready:
            return
        from amika.memory.speech_memory import capture_speech_context
        runtime = self.memory.runtime
        origin = ('vision' if command.operation == 'vision_commentary' else
                  'proactive' if command.operation == 'proactive_chat' else 'conversation')
        messages = command.payload.get('messages', ())
        text = messages[-1]['content'] if origin == 'conversation' and messages else ''
        mailbox.memory_runtime = runtime
        mailbox.memory_context = runtime.capture_context()
        mailbox.memory_speech_context = capture_speech_context(runtime.manager,
            self.automation.session_id, command.command_id, text, origin)

    def _retire_memory(self, turn):
        if turn is not None and turn.mailbox.memory_consumed and turn.mailbox.is_set():
            turn.invalidated = True
            self.speech.cancel('memory_changed')

    def _caption_avatar(self):
        return _active_avatar(self._avatar_session()) if self._avatar_session is not None else None

    def _clear_caption(self):
        if self._caption_proxy is not None and self._caption_proxy is self._caption_avatar():
            self._caption_proxy.set_caption('')
        self._caption_proxy = None

    def _display_caption(self, proxy, text):
        show = getattr(proxy, 'set_caption', None)
        if callable(show) and show(text) is not False:
            self._caption_proxy = proxy

    def _show_caption(self, turn, text):
        if self._avatar_session is None or not (text := caption_text(text)):
            return
        proxy = self._caption_avatar()
        if turn.caption_proxy is _CAPTION_UNBOUND:
            turn.caption_proxy = proxy
        if proxy is not None and proxy is turn.caption_proxy:
            self._display_caption(proxy, text)

    def _accept(self, update):
        turn = self._active
        self._retire_visual_guidance(turn)
        self._retire_memory(turn)
        if (self._closing or type(update) is not StreamUpdate or turn is None
                or (update.turn_id, update.generation) != (turn.command.command_id, turn.command.generation)
                or update.sequence <= turn.sequence or turn.terminal is not None):
            return False
        turn.sequence = update.sequence
        caption = None
        if update.delta and not turn.mailbox.is_set() and not getattr(turn, 'invalidated', False):
            if not turn.parts and not any(event['type'] == 'reply_part' for event in update.metadata):
                turn.bubble.append(update.delta)
                caption = turn.bubble.body.toPlainText()
            turn.text += update.delta
        if not turn.mailbox.is_set() and not getattr(turn, 'invalidated', False):
            for packet in update.audio:
                self.speech.submit(packet, turn.mailbox)
            for event in update.metadata:
                if event['type'] == 'voice_cancel':
                    self.speech.cancel(event.get('code', 'cancelled'))
                if event['type'] != 'reply_part':
                    continue
                part_id = event['partId']
                if event['status'] == 'start' and part_id not in turn.parts:
                    turn.parts[part_id] = turn.bubble if not turn.parts else self._bubble('Amika')
                bubble = turn.parts.get(part_id)
                if bubble is not None and event['status'] == 'delta':
                    bubble.append(event['text'])
                    turn.caption_part = part_id
                if bubble is not None and part_id == turn.caption_part and event['status'] in ('delta', 'done'):
                    caption = bubble.body.toPlainText()
            turn.metadata.extend(update.metadata)
            if update.state in ('streaming', 'completed') and caption is not None:
                self._show_caption(turn, caption)
        else:
            turn.metadata.clear()
            self._clear_caption()
        if update.state not in ('streaming', 'completed'):
            self._clear_caption()
        if update.state != "streaming":
            turn.terminal = update
        self.automation.guidance_used(turn)
        return True

    def _poll(self):
        self._observe_shared_settings()
        self._poll_settings_load()
        self._poll_settings_windows()
        self.pap.tick()
        self.memory.tick()
        if self.memory.runtime is not None and self.memory.enabled:
            self.memory.runtime.tick()
        self._retire_memory(self._active)
        self.vision.tick()
        self.automation.validate_vision_context()
        self.chat_vision.tick()
        self.vision_commentary.tick()
        if self.chat_vision.halted:
            self._halted = True
            self._show_error(self.labels['cleanup'])
        self.hearing.tick()
        self.voice_input.tick()
        turn = self._active
        self.automation.validate_vision_context()
        if (turn is not None and turn.command.operation in ('proactive_chat', 'vision_commentary')
                and not self.automation.policy.current(getattr(turn, 'proactive_attempt', None))):
            turn.invalidated = True
            turn.mailbox.cancel()
            self.speech.cancel('conversation_changed')
        self.speech.poll()
        if self.speech.halted:
            self._halted = True
            self._show_error(self.labels['cleanup'])
        if self.memory.runtime is not None and self.memory.runtime.halted:
            self._halted = True
            self._show_error(self.labels['cleanup'])
        turn = self._active
        if turn is not None and not self._closing:
            if turn.mailbox.is_set() or getattr(turn, 'invalidated', False):
                self._clear_caption()
            update = turn.mailbox.drain()
            if update is not None:
                self._accept(update)
            if turn.future.done():
                try:
                    turn.future.result()
                except BaseException:
                    if turn.terminal is None:
                        turn.terminal = StreamUpdate(turn.command.command_id,
                            turn.command.generation, turn.sequence + 1, "", "failed", "INTERNAL")
                if turn.terminal is not None and not self.speech.owns_turn(turn.command.command_id):
                    final = turn.terminal
                    if final.state != 'completed' or turn.mailbox.cleanup_confirmed is False:
                        self._clear_caption()
                    if final.code == "CLEANUP" or self.speech.halted or turn.mailbox.cleanup_confirmed is False:
                        self._halted = True
                        self._failed_mailboxes.append(turn.mailbox)
                        self._show_error(self.labels["cleanup"])
                    elif turn.mailbox.is_set() or getattr(turn, 'invalidated', False):
                        self.status.setText(self.labels["cancelled"])
                    elif (final.state == 'completed' and turn.command.operation == 'vision_commentary'
                            and not any(event['type'] == 'speech_done' and event.get('played') is True
                                        for event in turn.metadata)):
                        self._show_error(self.labels['voice_failed'])
                    elif final.state == "completed":
                        for bubble in turn.parts.values():
                            bubble.reply_events = tuple(turn.metadata)
                        if turn.text.strip():
                            if turn.command.operation not in ('proactive_chat', 'vision_commentary'):
                                self._history.append({"role": "user", "content": turn.user_text})
                            self._history.append({"role": "assistant", "content": turn.text.strip()})
                        elif not turn.parts:
                            self.sidebar.log.remove_message(turn.bubble)
                            self._bubbles.remove(turn.bubble)
                            if not self._bubbles:
                                self.sidebar.pages.setCurrentIndex(0)
                        while (len(self._history) > MAX_CONTEXT_TURNS * 2 or
                                sum(len(item["content"].encode("utf-8")) for item in self._history)
                                > MAX_CONTEXT_BYTES - MAX_INPUT_BYTES):
                            del self._history[:2]
                        label = ('muted' if turn.mailbox.voice_muted
                            else 'voice_failed' if any(event['type'] == 'speech_error' for event in turn.metadata)
                            else 'partial' if any(event['type'] == 'stage_error' for event in turn.metadata)
                            else 'silent' if not turn.text.strip() else 'completed')
                        if label in ('partial', 'voice_failed'):
                            self._show_error(self.labels[label])
                        else:
                            self.status.setText(self.labels[label])
                    else:
                        errors = ID_ERRORS if self.language == "id" else MESSAGES
                        self._show_error(errors.get(final.code, self.labels[
                            "cleanup" if final.code == "CLEANUP" else "internal"]))
                    if (turn.command.operation != 'proactive_chat' and final.state != "completed"
                            and not self.input.toPlainText().strip()):
                        self.input.setPlainText(turn.user_text)
                    self.automation.completed(turn, final)
                    self.chat_vision.finish(turn.mailbox)
                    self._active = None
                    self._buttons()
        if self._closing:
            if not self._worker_closed:
                self._worker_closed = self._worker.close(timeout=0)
            self._retain_turn_cleanup()
            if (self._worker_closed and self.speech.settled and self.automation.worker_closed
                    and self.voice_input.worker_closed and self.voice_input.settled and self.hearing.settled
                    and self.vision.settled and self.chat_vision.settled and self.vision_commentary.settled
                    and self.memory.settled and self.pap.settled and not self._settings_owners
                    and self._settings_load_runtime is None):
                self._active = None
                self._timer.stop()
                self._prune_settings_peers()
        self.automation.tick()
        self._advance_settings()
        self._buttons()

    def _retain_turn_cleanup(self):
        turn = self._active
        if turn is not None and (turn.mailbox.cleanup_confirmed is False or turn.mailbox.retained_owners):
            if not any(turn.mailbox is previous for previous in self._failed_mailboxes):
                self._failed_mailboxes.append(turn.mailbox)
            self._halted = True
            self._show_error(self.labels['cleanup'])

    def clear_chat(self):
        if self.hearing.busy:
            self.hearing.pause()
            return False
        self.hearing.pause()
        if self.voice_input.busy:
            self.voice_input.cancel()
            return False
        if (self._active is not None or self._closing or self._settings_waiting
                or self.chat_vision.busy or self.vision_commentary.busy):
            return False
        self._generation += 1
        self._clear_caption()
        self.automation.user_activity(active=bool(self.input.toPlainText().strip()))
        self._history.clear()
        self._service.vision_router = None
        for bubble in self._bubbles:
            self.sidebar.log.remove_message(bubble)
        self._bubbles.clear()
        self.sidebar.log.jump_to_latest()
        self.sidebar.pages.setCurrentIndex(0)
        self.sidebar.show_error('')
        self.status.setText(self.labels["ready"])
        return True

    def closeEvent(self, event):
        self._closing = True
        self.scene_binding.close()
        self.scene.begin_close()
        self._clear_caption()
        if self.shortcuts is not None:
            self.shortcuts.close()
            self.shortcuts = None
        if self.tray is not None:
            self.tray.close()
        retired = self.automation.policy._settings_retired_peers
        if all(self is not peer for peer in retired):
            retired.append(self)
        self._settings_pending = None
        self._settings_load_closing = True
        self._poll_settings_load()
        for owner in self._settings_owners:
            owner.close()
        if self._active is not None:
            self._active.mailbox.cancel()
        self.chat_vision.cancel()
        self.vision_commentary.close()
        self.memory.close()
        self.pap.close()
        self.speech.close()
        self.hearing.close()
        self.vision.close()
        self.voice_input.close()
        self.automation.close()
        self._buttons()
        event.accept()

    def shutdown(self, timeout=3.0):
        """Join owned cleanup after GUI exit; keep this owner on failure."""
        deadline = time.monotonic() + max(0.0, timeout)
        self.close()
        self._worker_closed = self._worker.close(timeout=max(0.0, deadline - time.monotonic()))
        self._retain_turn_cleanup()
        audio_clean = self.speech.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        hearing_clean = self.hearing.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        input_clean = self.voice_input.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        vision_clean = self.vision.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        commentary_clean = self.vision_commentary.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        memory_clean = self.memory.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        pap_clean = self.pap.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        scene_clean = self.scene.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        self.chat_vision.tick()
        automation_clean = self.automation.shutdown(timeout=max(0.0, deadline - time.monotonic()))
        settings_clean = True
        if self._settings_load_runtime is not None:
            try:
                settings_clean = self._settings_load_runtime.shutdown(timeout=max(0.0, deadline - time.monotonic()))
            except BaseException:
                settings_clean = False
            self._poll_settings_load()
        for owner in self._settings_owners:
            try:
                settings_clean = owner.shutdown(timeout=max(0.0, deadline - time.monotonic())) and settings_clean
            except BaseException:
                settings_clean = False
        self._poll_settings_windows()
        self._prune_settings_peers()
        if (self._worker_closed and self.speech.settled and self.automation.worker_closed
                and self.voice_input.worker_closed and self.voice_input.settled and self.hearing.settled
                and self.vision.settled and self.chat_vision.settled and self.vision_commentary.settled
                and self.memory.settled and self.pap.settled and settings_clean and not self._settings_owners
                and self._settings_load_runtime is None):
            self._active = None
            self._timer.stop()
        return (self._worker_closed and audio_clean and automation_clean and input_clean and hearing_clean and vision_clean
            and self.chat_vision.settled and commentary_clean and memory_clean and pap_clean and scene_clean
            and settings_clean and not self._settings_owners and self._settings_load_runtime is None
            and not self._failed_mailboxes)
