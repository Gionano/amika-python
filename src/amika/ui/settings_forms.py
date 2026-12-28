"""Independent native settings drafts with no storage or provider side effects."""

from copy import deepcopy
import json

from PySide6.QtCore import QObject, QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog,
                              QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                              QSlider, QSpinBox, QVBoxLayout, QWidget)

from .preferences_controls import (Card, Disclosure, PreferenceCombo, PreferenceSwitch, Segments,
                                   form_layout, prepare_page)

from amika.desktop.capture import MAX_DIMENSION
from amika.providers.registry import CAPABILITIES, SLOT_CAPABILITIES
from amika.providers.adapters import deep_merge
from amika.providers.tts import FISH_AUDIO_WS_URL, LEGACY_FISH_AUDIO_WS_URL
from amika.settings.schema import (ADAPTER_NAMES, FOLLOW_LLM_SLOTS, SETTINGS_LIMIT,
                                   SLOT_NAMES, VISION_ANALYSIS_FIELDS, VISION_IMAGE_FIELDS,
                                   SettingsError, endpoint, identifier, validate_profile,
                                   validate_slot, vision_options)


STEP_PREFERENCES = {
    'voice': ('voiceEnabled', 'automaticConversationEnabled'),
    'hearing': ('pttEnabled', 'handsFreeEnabled'),
    'vision': ('visionEnabled', 'visionCommentaryEnabled'),
    'pap': ('papEnabled',), 'memory': ('memoryEnabled',),
    'privacy': ('screenCaptureAllowed', 'cameraCaptureAllowed'), 'providers': (),
}
STEP_SLOTS = {
    'voice': ('tts', 'surface', 'reflection', 'router'), 'hearing': ('stt',),
    'vision': ('vision', 'visionFilter'), 'pap': ('planner',),
    'memory': ('memoryWriter', 'memoryEmbedding'), 'privacy': (), 'providers': SLOT_NAMES,
}
PREFERENCE_LABELS = {
    'voiceEnabled': ('Spoken replies', 'Balasan bersuara'),
    'automaticConversationEnabled': ('Automatic conversation', 'Percakapan otomatis'),
    'pttEnabled': ('Push to talk', 'Tekan untuk bicara'),
    'handsFreeEnabled': ('Hands-free hearing', 'Pendengaran tanpa tombol'),
    'visionEnabled': ('Vision', 'Penglihatan'),
    'visionCommentaryEnabled': ('Visual commentary', 'Komentar visual'),
    'papEnabled': ('Photos / PAP', 'Foto / PAP'),
    'memoryEnabled': ('Evidence-backed memory', 'Memori berbasis bukti'),
    'screenCaptureAllowed': ('Allow screen capture when requested', 'Izinkan tangkapan layar saat diminta'),
    'cameraCaptureAllowed': ('Allow camera capture when requested', 'Izinkan tangkapan kamera saat diminta'),
}
VISION_CONTROL_LABELS = {
    'minInferenceIntervalMs': ('Minimum time between analyses (ms)', 'Jeda minimum antar analisis (ms)'),
    'freshnessMs': ('Maximum image age (ms)', 'Usia maksimum gambar (ms)'),
    'screenChangeThreshold': ('Screen change threshold', 'Ambang perubahan layar'),
    'webcamChangeThreshold': ('Camera change threshold', 'Ambang perubahan kamera'),
    'screenMaxWidth': ('Maximum screen image width (px)', 'Lebar maksimum gambar layar (px)'),
    'screenJpegQuality': ('Screen JPEG quality (%)', 'Kualitas JPEG layar (%)'),
    'webcamJpegQuality': ('Camera JPEG quality (%)', 'Kualitas JPEG kamera (%)'),
}
VISION_CONTROL_STEPS = {'minInferenceIntervalMs': 500, 'freshnessMs': 1000,
                        'screenMaxWidth': 160, 'screenJpegQuality': 5, 'webcamJpegQuality': 5}
SLOT_LABELS = {
    'llm': ('Chat', 'Obrolan'), 'surface': ('Surface reply', 'Balasan permukaan'),
    'reflection': ('Reflection', 'Refleksi'), 'router': ('Conversation router', 'Perute percakapan'),
    'planner': ('Photo planner', 'Perencana foto'), 'vision': ('Vision provider', 'Penyedia penglihatan'),
    'visionFilter': ('Vision filter', 'Filter penglihatan'), 'stt': ('Speech recognition', 'Pengenalan ucapan'),
    'tts': ('Speech synthesis', 'Sintesis ucapan'), 'memoryWriter': ('Memory writer', 'Penulis memori'),
    'memoryEmbedding': ('Memory embedding', 'Embedding memori'),
}
DEFAULT_URLS = {'openaiCompatible': 'https://api.openai.com/v1',
                'anthropicNative': 'https://api.anthropic.com/v1',
                'fishAudio': FISH_AUDIO_WS_URL, 'elevenLabs': 'https://api.elevenlabs.io',
                'localEmbedding': 'http://127.0.0.1:8002'}
_TRANSLATIONS = {}


def _text(language, english, indonesian):
    _TRANSLATIONS[english] = (english, indonesian)
    _TRANSLATIONS[indonesian] = (english, indonesian)
    return indonesian if language == 'id' else english


def _object(raw):
    """Parse public JSON without duplicate fields, nonfinite values or raw errors."""
    try:
        if len(raw.encode('utf-8')) > SETTINGS_LIMIT:
            raise ValueError()
        def pairs(items):
            result = {}
            for key, value in items:
                if key in result:
                    raise ValueError()
                result[key] = value
            return result
        value = json.loads(raw or '{}', object_pairs_hook=pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if type(value) is not dict:
            raise ValueError()
        return value
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise SettingsError() from None


def _json(value):
    return json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)


def _merge(target, addition):
    for key, entries in addition.items():
        result = target.setdefault(key, {})
        for name, value in entries.items():
            if name in result and result[name] != value:
                raise SettingsError()
            result[name] = deepcopy(value)


def _secrets_not_public(value):
    def strings(item):
        if isinstance(item, str):
            return [item]
        if isinstance(item, dict):
            return [text for key, child in item.items() for text in [key, *strings(child)]]
        if isinstance(item, list):
            return [text for child in item for text in strings(child)]
        return []
    def secret_values(item):
        if isinstance(item, str):
            return [item]
        if isinstance(item, dict):
            return [text for child in item.values() for text in secret_values(child)]
        return []
    secrets = [text for record in value.get('secrets', {}).values()
               for text in secret_values(record.get('values', {}))]
    public = strings({key: child for key, child in value.items() if key != 'secrets'})
    if any(secret and secret in text for secret in secrets for text in public):
        raise SettingsError()


def _supports(profile, slot):
    return any(_profile_supports(candidate, slot) for candidate in
               (profile, *(deep_merge(profile, model) for model in profile.get('models', {}).values())))


def _profile_supports(profile, slot):
    adapter = profile.get('adapter')
    if adapter not in CAPABILITIES:
        return False
    capability = SLOT_CAPABILITIES[slot]
    actual = dict(CAPABILITIES[adapter])
    for key, flag in (('images', 'supportsImages'), ('stt', 'supportsStt'), ('jsonMode', 'supportsJsonMode')):
        if flag in profile.get('flags', {}):
            actual[key] = profile['flags'][flag]
    actual.update(profile.get('capabilities', {}))
    if slot == 'stt':
        return adapter == 'openaiCompatible' and actual.get('stt', False)
    if slot == 'vision':
        return adapter in ('openaiCompatible', 'anthropicNative') and actual.get('llm') and actual.get('images')
    return bool(CAPABILITIES[adapter].get(capability) and actual.get(capability))


class ProviderEditor(QGroupBox):
    """One explicitly edited provider; secret values never enter public JSON."""

    changed = Signal()

    def __init__(self, parent, language='en', *, adapters=ADAPTER_NAMES, title=None):
        super().__init__(title or _text(language, 'Provider', 'Penyedia'), parent)
        self.language = language
        self.profile_id = QLineEdit()
        self.adapter = PreferenceCombo()
        for name in adapters:
            self.adapter.addItem(name, name)
        self.base_url = QLineEdit(DEFAULT_URLS[self.adapter.currentData()])
        self.extra = QPlainTextEdit('{}')
        self.extra.setMaximumHeight(110)
        self.api_key = QLineEdit()
        self.api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.delete_key = QCheckBox(_text(language, 'Delete saved credential', 'Hapus kredensial tersimpan'))
        layout = form_layout(self)
        for title, field in ((('Profile ID', 'ID profil'), self.profile_id),
                             (('Adapter', 'Adaptor'), self.adapter),
                             (('Provider URL', 'Alamat penyedia'), self.base_url),
                             (('API key (blank keeps saved)', 'Kunci API (kosong mempertahankan)'), self.api_key)):
            layout.addRow(_text(language, *title), field)
        self.advanced = Disclosure(_text(language, 'Advanced profile settings', 'Pengaturan profil lanjutan'))
        self.advanced.body.addWidget(QLabel(_text(language, 'Advanced profile JSON', 'JSON profil lanjutan')))
        self.advanced.body.addWidget(self.extra)
        self.advanced.body.addWidget(self.delete_key)
        layout.addRow(self.advanced)
        for field in (self.profile_id, self.base_url, self.api_key):
            field.textChanged.connect(self.changed)
        self.adapter.currentIndexChanged.connect(self._adapter_changed)
        self.extra.textChanged.connect(self.changed)
        self.delete_key.toggled.connect(self.changed)

    def _adapter_changed(self, *_):
        current_url = self.base_url.text()
        if current_url in DEFAULT_URLS.values() or current_url == LEGACY_FISH_AUDIO_WS_URL:
            self.base_url.setText(DEFAULT_URLS[self.adapter.currentData()])
        self.changed.emit()

    def load(self, name, profile=None):
        profile = deepcopy(profile or {'adapter': self.adapter.itemData(0),
                                        'baseUrl': DEFAULT_URLS[self.adapter.itemData(0)]})
        self.profile_id.setText(name)
        index = self.adapter.findData(profile.get('adapter'))
        self.adapter.setCurrentIndex(max(0, index))
        self.base_url.setText(profile.get('baseUrl', DEFAULT_URLS[self.adapter.currentData()]))
        self.extra.setPlainText(_json({key: value for key, value in profile.items()
                                      if key not in ('id', 'adapter', 'baseUrl')}))
        self.clear_secrets()

    def values(self):
        name = self.profile_id.text().strip()
        identifier(name)
        extra = _object(self.extra.toPlainText())
        if set(extra) & {'id', 'adapter', 'baseUrl'}:
            raise SettingsError()
        profile = {**extra, 'adapter': self.adapter.currentData(), 'baseUrl': self.base_url.text().strip()}
        profile, _ = validate_profile(profile)
        result = {'profiles': {name: profile}}
        key = self.api_key.text()
        if key and self.delete_key.isChecked():
            raise SettingsError()
        if key or self.delete_key.isChecked():
            origin = endpoint(profile['baseUrl'], websocket=profile['adapter'] == 'fishAudio')
            result['secrets'] = {name: {'origin': origin, **({'values': {'apiKey': key}} if key else {'delete': True})}}
        _secrets_not_public(result)
        return result

    def clear_secrets(self):
        self.api_key.clear()
        self.delete_key.setChecked(False)


class SlotEditor(QGroupBox):
    """Select a saved profile or explicitly edit the provider for one native slot."""

    changed = Signal()
    _PROFILE_ADAPTER_ROLE = Qt.ItemDataRole.UserRole + 1

    def __init__(self, slot, parent, language='en'):
        super().__init__(_text(language, *SLOT_LABELS[slot]), parent)
        self.slot = slot
        self.language = language
        self.mode = PreferenceCombo()
        self.mode._localized_choices = True
        choices = [(('Keep current configuration', 'Pertahankan konfigurasi'), 'unchanged'),
                   (('Use saved provider', 'Gunakan penyedia tersimpan'), 'saved'),
                   (('Edit provider', 'Ubah penyedia'), 'edit')]
        if slot in FOLLOW_LLM_SLOTS:
            choices.append((('Follow chat provider', 'Ikuti penyedia obrolan'), 'follow'))
        choices.append((('Disable slot', 'Nonaktifkan slot'), 'disabled'))
        for title, value in choices:
            self.mode.addItem(_text(language, *title), value)
        self.profile = PreferenceCombo()
        required = SLOT_CAPABILITIES[slot]
        adapters = ('openaiCompatible', 'anthropicNative') if slot == 'vision' else (
            ('openaiCompatible',) if slot == 'stt' else tuple(name for name in ADAPTER_NAMES if CAPABILITIES[name].get(required)))
        self.provider = ProviderEditor(self, language, adapters=adapters)
        self.profile_id, self.adapter, self.base_url = self.provider.profile_id, self.provider.adapter, self.provider.base_url
        self.api_key, self.delete_key = self.provider.api_key, self.provider.delete_key
        self.model = QLineEdit()
        self.params, self.timeouts = QPlainTextEdit('{}'), QPlainTextEdit('{}')
        self.params.setMaximumHeight(100)
        self.timeouts.setMaximumHeight(75)
        self.fields = form = form_layout()
        form.addRow(_text(language, 'Configuration', 'Konfigurasi'), self.mode)
        form.addRow(_text(language, 'Saved provider', 'Penyedia tersimpan'), self.profile)
        form.addRow(_text(language, 'Model', 'Model'), self.model)
        self.progressive_playback = None
        if slot == 'tts':
            self.progressive_playback = PreferenceSwitch(_text(language, 'Start playback earlier', 'Putar audio lebih awal'))
            form.addRow(self.progressive_playback)
            self.progressive_playback.toggled.connect(self._set_progressive_playback)
            self.profile.currentIndexChanged.connect(self._sync_progressive_playback)
            self.adapter.currentIndexChanged.connect(self._sync_progressive_playback)
            self.params.textChanged.connect(self._sync_progressive_playback)
        self.advanced = Disclosure(_text(language, 'Advanced options', 'Opsi lanjutan'))
        advanced_form = form_layout()
        advanced_form.addRow(_text(language, 'Parameters JSON', 'JSON parameter'), self.params)
        advanced_form.addRow(_text(language, 'Timeouts JSON (ms)', 'JSON batas waktu (ms)'), self.timeouts)
        self.advanced.body.addLayout(advanced_form)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.provider)
        layout.addWidget(self.advanced)
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.profile.currentIndexChanged.connect(self.changed)
        self.model.textChanged.connect(self.changed)
        self.params.textChanged.connect(self.changed)
        self.timeouts.textChanged.connect(self.changed)
        self.provider.changed.connect(self.changed)
        self._mode_changed()

    def _mode_changed(self, *_):
        mode = self.mode.currentData()
        self.profile.setEnabled(mode == 'saved')
        self.fields.setRowVisible(self.profile, mode == 'saved')
        self.fields.setRowVisible(self.model, mode in ('saved', 'edit'))
        self.advanced.setVisible(mode in ('saved', 'edit'))
        self.provider.setVisible(mode == 'edit')
        self.provider.setEnabled(mode == 'edit')
        for field in (self.model, self.params, self.timeouts):
            field.setEnabled(mode in ('saved', 'edit'))
        self._sync_progressive_playback()
        self.changed.emit()

    def _sync_progressive_playback(self, *_):
        checkbox = self.progressive_playback
        if checkbox is None:
            return
        mode = self.mode.currentData()
        adapter = (self.adapter.currentData() if mode == 'edit'
                   else self.profile.currentData(self._PROFILE_ADAPTER_ROLE))
        visible = adapter == 'fishAudio' and mode in ('unchanged', 'saved', 'edit')
        checkbox.setVisible(visible)
        value = None
        if visible:
            try:
                value = _object(self.params.toPlainText()).get('progressivePlayback', False)
            except SettingsError:
                pass
        with QSignalBlocker(checkbox):
            checkbox.setChecked(value is True)
        checkbox.setEnabled(mode in ('saved', 'edit') and type(value) is bool)

    def _set_progressive_playback(self, enabled):
        if not self.progressive_playback.isEnabled():
            return
        try:
            params = _object(self.params.toPlainText())
            params['progressivePlayback'] = enabled
            draft = _json(params)
        except (SettingsError, ValueError):
            self._sync_progressive_playback()
            return
        self.params.setPlainText(draft)

    def load(self, document):
        profiles = document.get('profiles', {})
        value = document.get('slots', {}).get(self.slot) or {}
        configured = profiles.get(value.get('profile')) or {}
        self.profile.clear()
        self.profile.addItem(_text(self.language, 'Select provider', 'Pilih penyedia'), None)
        for name, profile in profiles.items():
            if profile and _supports(profile, self.slot):
                self.profile.addItem(name, name)
                if self.progressive_playback is not None:
                    self.profile.setItemData(self.profile.count() - 1, profile['adapter'], self._PROFILE_ADAPTER_ROLE)
        selected = self.profile.findData(value.get('profile'))
        self.profile.setCurrentIndex(max(0, selected))
        default = {'adapter': self.adapter.itemData(0), 'baseUrl': DEFAULT_URLS[self.adapter.itemData(0)]}
        if self.slot == 'stt':
            default['flags'] = {'supportsStt': True}
        elif self.slot == 'vision' and default['adapter'] == 'openaiCompatible':
            default['flags'] = {'supportsImages': True}
        self.provider.load(value.get('profile', 'setup-' + self.slot), configured or default)
        self.model.setText(value.get('model', ''))
        self.params.setPlainText(_json(value.get('params', {})))
        self.timeouts.setPlainText(_json(value.get('timeouts', {})))
        self.mode.setCurrentIndex(self.mode.findData('unchanged'))
        self._mode_changed()

    def values(self):
        mode = self.mode.currentData()
        if mode == 'unchanged':
            return {}
        if mode in ('follow', 'disabled'):
            return {'slots': {self.slot: {'followLlm': True} if mode == 'follow' else None}}
        result = self.provider.values() if mode == 'edit' else {}
        name = self.provider.profile_id.text().strip() if mode == 'edit' else self.profile.currentData()
        slot = {'profile': name, 'model': self.model.text().strip()}
        for key, widget in (('params', self.params), ('timeouts', self.timeouts)):
            parsed = _object(widget.toPlainText())
            if parsed:
                slot[key] = parsed
        checked, _ = validate_slot(slot)
        result['slots'] = {self.slot: checked}
        _secrets_not_public(result)
        return result

    def clear_secrets(self):
        self.provider.clear_secrets()


class FormWidget(QWidget):
    """One form owns its loaded values, revision and unsubmitted secrets."""

    changed = Signal(int)

    def __init__(self, step, parent=None, language='en'):
        super().__init__(parent)
        if step not in STEP_PREFERENCES:
            raise ValueError('Unknown native settings form.')
        self.step, self.language = step, language
        self.revision = 0
        self._dirty, self._loading = False, False
        self._document = {}
        self.checkboxes, self.slots, self.files = {}, {}, {}
        layout = QVBoxLayout(self)
        general = Card()
        layout.addWidget(general)
        for key in STEP_PREFERENCES[step]:
            widget = PreferenceSwitch(_text(language, *PREFERENCE_LABELS[key]))
            widget.setObjectName(key)
            self.checkboxes[key] = widget
            widget.toggled.connect(self._edited)
            general.body.addWidget(widget)
        if step in ('voice', 'hearing', 'vision'):
            if step == 'vision':
                hint = ('Start the camera or share your screen in Vision Monitor. Configure a vision provider for image analysis.',
                        'Aktifkan kamera atau bagikan layar di Monitor penglihatan. Atur penyedia penglihatan untuk analisis gambar.')
            else:
                hint = ('Saving does not start audio or capture. Provider checks are explicit.',
                        'Menyimpan tidak memulai audio atau tangkapan. Uji penyedia dilakukan secara eksplisit.')
            label = QLabel(_text(language, *hint))
            label.setWordWrap(True)
            label.setProperty('role', 'hint')
            general.body.addWidget(label)
        if step == 'pap':
            self._build_pap(layout)
        if step == 'vision':
            self._build_vision(layout)
        if step == 'memory':
            self.managed_embedding = PreferenceSwitch(_text(language, 'Use managed embedding when installed',
                                                     'Gunakan embedding terkelola setelah terpasang'))
            self.embedding_device = PreferenceCombo()
            for value in ('auto', 'cpu', 'cuda'):
                self.embedding_device.addItem(value, value)
            general.body.addWidget(self.managed_embedding)
            form = form_layout()
            form.addRow(_text(language, 'Embedding device', 'Perangkat embedding'), self.embedding_device)
            general.body.addLayout(form)
            self.managed_embedding.toggled.connect(self._edited)
            self.embedding_device.currentIndexChanged.connect(self._edited)
            note = QLabel(_text(language, 'This selection installs no engine or model.', 'Pilihan ini tidak memasang mesin atau model.'))
            note.setWordWrap(True)
            note.setProperty('role', 'subtle')
            general.body.addWidget(note)
        if step == 'providers':
            self.edit_profile = PreferenceSwitch(_text(language, 'Edit standalone provider', 'Ubah penyedia mandiri'))
            self.profile_choice = PreferenceCombo()
            self.provider_editor = ProviderEditor(self, language)
            general.body.addWidget(self.edit_profile)
            general.body.addWidget(self.profile_choice)
            general.body.addWidget(self.provider_editor)
            self.profile_choice.hide()
            self.provider_editor.hide()
            self.edit_profile.toggled.connect(self._standalone_enabled)
            self.profile_choice.currentIndexChanged.connect(self._standalone_selected)
            self.provider_editor.changed.connect(self._edited)
            self.provider_editor.setEnabled(False)
        for slot in STEP_SLOTS[step]:
            widget = SlotEditor(slot, self, language)
            widget.setObjectName('slot_' + slot)
            self.slots[slot] = widget
            widget.changed.connect(self._edited)
            layout.addWidget(widget)
        layout.addStretch()
        prepare_page(self)
        self.load({})

    @property
    def dirty(self):
        return self._dirty

    @property
    def enabled(self):
        return any(widget.isChecked() for widget in self.checkboxes.values())

    @property
    def draft_revision(self):
        return self.revision

    def snapshot(self):
        return {'step': self.step, 'revision': self.revision, 'dirty': self.dirty}

    def set_language(self, language):
        if language not in ('id', 'en'):
            raise ValueError('Unsupported form language.')
        loading, self._loading = self._loading, True
        try:
            self.language = language
            for widget in self.findChildren(QWidget):
                if isinstance(widget, (SlotEditor, ProviderEditor)):
                    widget.language = language
                if isinstance(widget, QGroupBox):
                    pair = _TRANSLATIONS.get(widget.title())
                    if pair:
                        widget.setTitle(_text(language, *pair))
                elif isinstance(widget, (QLabel, QPushButton, QCheckBox)):
                    pair = _TRANSLATIONS.get(widget.text())
                    if pair:
                        widget.setText(_text(language, *pair))
                elif isinstance(widget, QComboBox):
                    for index in range(widget.count()):
                        if widget.itemData(index) is None or getattr(widget, '_localized_choices', False):
                            pair = _TRANSLATIONS.get(widget.itemText(index))
                            if pair:
                                widget.setItemText(index, _text(language, *pair))
            if self.step == 'vision':
                self._populate_camera_choices(self.preferred_camera.currentData())
        finally:
            self._loading = loading

    def _edited(self, *_):
        if not self._loading:
            self.revision += 1
            self._dirty = True
            self.changed.emit(self.revision)

    def _build_vision(self, layout):
        camera_card = Card()
        camera_form = form_layout()
        self._camera_choices = None
        self.preferred_camera = PreferenceCombo()
        self.preferred_camera.currentIndexChanged.connect(self._edited)
        self.find_cameras = QPushButton(_text(self.language, 'Find cameras', 'Cari kamera'))
        self.camera_status = QLabel()
        self.camera_status.setWordWrap(True)
        camera_form.addRow(_text(self.language, 'Preferred camera', 'Kamera pilihan'), self.preferred_camera)
        camera_form.addRow(self.find_cameras)
        camera_form.addRow(self.camera_status)
        camera_card.body.addLayout(camera_form)
        layout.addWidget(camera_card)
        self.vision_advanced = Disclosure(_text(self.language, 'Advanced capture settings', 'Pengaturan tangkapan lanjutan'))
        layout.addWidget(self.vision_advanced)
        layout = self.vision_advanced.body

        region_group = QGroupBox(_text(self.language, 'Default screen region (physical pixels)',
                                      'Area layar bawaan (piksel fisik)'))
        region_form = form_layout(region_group)
        self.screen_region = []
        for index, label in enumerate((('Left', 'Kiri'), ('Top', 'Atas'),
                                       ('Width', 'Lebar'), ('Height', 'Tinggi'))):
            spin = QSpinBox()
            minimum, maximum = (-(1 << 31), (1 << 31) - 1) if index < 2 else (1, MAX_DIMENSION)
            spin.setRange(minimum, maximum)
            spin.valueChanged.connect(self._edited)
            self.screen_region.append(spin)
            region_form.addRow(_text(self.language, *label), spin)
        layout.addWidget(region_group)

        self.vision_controls = {}
        self._build_vision_controls(layout, ('Continuous analysis', 'Analisis berkelanjutan'),
                                    VISION_ANALYSIS_FIELDS)
        self._build_vision_controls(layout, ('Image size and quality', 'Ukuran dan kualitas gambar'),
                                    VISION_IMAGE_FIELDS)

    def _populate_camera_choices(self, preferred):
        combo = self.preferred_camera
        with QSignalBlocker(combo):
            combo.clear()
            combo.addItem(_text(self.language, 'No preferred camera', 'Tanpa kamera pilihan'))
            for label, fingerprint in self._camera_choices or ():
                combo.addItem(label, fingerprint)
            if preferred is None:
                return
            index = combo.findData(preferred)
            if index < 0:
                label = (('Saved camera', 'Kamera tersimpan') if self._camera_choices is None else
                         ('Preferred camera unavailable', 'Kamera pilihan tidak tersedia'))
                combo.addItem(_text(self.language, *label), preferred)
                index = combo.count() - 1
            combo.setCurrentIndex(index)

    def set_camera_choices(self, choices):
        self._camera_choices = choices
        self._populate_camera_choices(self.preferred_camera.currentData())
        if choices is None:
            self.camera_status.setText(_text(self.language, 'Camera discovery failed. Try again.',
                                             'Pencarian kamera gagal. Coba lagi.'))
        elif not choices:
            self.camera_status.setText(_text(self.language, 'No cameras found.', 'Tidak ada kamera ditemukan.'))
        else:
            self.camera_status.clear()

    def _build_vision_controls(self, layout, title, fields):
        group = QGroupBox(_text(self.language, *title))
        form = form_layout(group)
        for key, (default, low, high) in fields.items():
            if type(default) is float:
                spin = QDoubleSpinBox()
                spin.setDecimals(1)
                spin.setSingleStep(0.5)
            else:
                spin = QSpinBox()
                spin.setSingleStep(VISION_CONTROL_STEPS[key])
            spin.setRange(low, high)
            spin.valueChanged.connect(self._edited)
            self.vision_controls[key] = spin
            title = _text(self.language, *VISION_CONTROL_LABELS[key])
            if key in ('screenJpegQuality', 'webcamJpegQuality'):
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setObjectName(key + 'Slider')
                slider.setRange(low, high)
                slider.setValue(spin.value())
                slider.setSingleStep(spin.singleStep())
                slider.setAccessibleName(title)
                spin.valueChanged.connect(slider.setValue)
                slider.valueChanged.connect(spin.setValue)
                row = QHBoxLayout()
                row.addWidget(slider, 1)
                row.addWidget(spin)
                form.addRow(title, row)
            else:
                form.addRow(title, spin)
        layout.addWidget(group)

    def _build_pap(self, layout):
        self.provider = PreferenceCombo()
        self.provider._localized_choices = True
        for title, value in ((('Local auto', 'Lokal otomatis'), 'auto'),
                             (('External ComfyUI', 'ComfyUI eksternal'), 'comfyui'),
                             (('Managed ComfyUI', 'ComfyUI terkelola'), 'comfyui-managed'),
                             (('sd.cpp', 'sd.cpp'), 'sdcpp'), (('Cloudflare', 'Cloudflare'), 'cloud')):
            self.provider.addItem(_text(self.language, *title), value)
        self.preset = PreferenceCombo()
        for value in ('cepat', 'kualitas', 'hemat'):
            self.preset.addItem(value, value)
        self.comfy_url = QLineEdit('http://127.0.0.1:8000')
        self.allow_lan = PreferenceSwitch(_text(self.language, 'Allow selected LAN endpoint', 'Izinkan alamat LAN terpilih'))
        self.daily_limit, self.cooldown_ms, self.max_queue = QSpinBox(), QSpinBox(), QSpinBox()
        for widget, high, value in ((self.daily_limit, 10000, 20), (self.cooldown_ms, 86400000, 60000), (self.max_queue, 32, 1)):
            widget.setRange(0, high)
            widget.setValue(value)
            widget.valueChanged.connect(self._edited)
        basic = Card()
        layout.addWidget(basic)
        form = form_layout()
        basic.body.addLayout(form)
        for title, field in ((('Provider', 'Penyedia'), self.provider), (('Preset', 'Preset'), self.preset),
                             (('ComfyUI URL', 'Alamat ComfyUI'), self.comfy_url),
                             (('Daily limit', 'Batas harian'), self.daily_limit),
                             (('Cooldown (ms)', 'Jeda foto (ms)'), self.cooldown_ms),
                             (('Queued jobs', 'Pekerjaan antrean'), self.max_queue)):
            form.addRow(_text(self.language, *title), field)
        form.addRow(self.allow_lan)
        self.file_options = Disclosure(_text(self.language, 'Model and workflow files', 'Berkas model dan alur kerja'))
        basic.body.addWidget(self.file_options)
        form = form_layout()
        self.file_options.body.addLayout(form)
        for key, title in (('cardPath', ('Character card JSON', 'JSON kartu karakter')),
                           ('referencePath', ('Reference image', 'Gambar referensi')),
                           ('workflowPath', ('Workflow JSON', 'JSON alur kerja')),
                           ('mappingPath', ('Mapping JSON', 'JSON pemetaan'))):
            field, button = QLineEdit(), QPushButton(_text(self.language, 'Choose…', 'Pilih…'))
            self.files[key] = field
            button.clicked.connect(lambda checked=False, name=key: self.choose_file(name))
            field.textChanged.connect(self._edited)
            row = QHBoxLayout()
            row.addWidget(field, 1)
            row.addWidget(button)
            form.addRow(_text(self.language, *title), row)
        self.cloud_options = Disclosure(_text(self.language, 'Cloudflare settings', 'Pengaturan Cloudflare'))
        basic.body.addWidget(self.cloud_options)
        form = form_layout()
        self.cloud_options.body.addLayout(form)
        self.cloud_account = QLineEdit()
        self.cloud_token = QLineEdit()
        self.cloud_token.setEchoMode(QLineEdit.EchoMode.Password)
        self.delete_cloud_token = QCheckBox(_text(self.language, 'Delete saved Cloudflare token', 'Hapus token Cloudflare tersimpan'))
        form.addRow(_text(self.language, 'Cloudflare account', 'Akun Cloudflare'), self.cloud_account)
        form.addRow(_text(self.language, 'Cloudflare token (blank keeps saved)', 'Token Cloudflare (kosong mempertahankan)'), self.cloud_token)
        form.addRow(self.delete_cloud_token)
        note = QLabel(_text(self.language, 'Managed engines are not installed by saving. Cloud is selected explicitly.',
                             'Menyimpan tidak memasang mesin terkelola. Cloud dipilih secara eksplisit.'))
        note.setWordWrap(True)
        note.setProperty('role', 'subtle')
        basic.body.addWidget(note)
        self.provider.currentIndexChanged.connect(self._show_cloud_options)
        for widget in (self.provider, self.preset):
            widget.currentIndexChanged.connect(self._edited)
        for widget in (self.comfy_url, self.cloud_account, self.cloud_token):
            widget.textChanged.connect(self._edited)
        self.allow_lan.toggled.connect(self._edited)
        self.delete_cloud_token.toggled.connect(self._edited)

    def _show_cloud_options(self, *_):
        if self.provider.currentData() == 'cloud':
            self.cloud_options.toggle.setChecked(True)

    def choose_file(self, key):
        pattern = 'Images (*.png *.jpg *.jpeg *.webp)' if key == 'referencePath' else 'JSON (*.json)'
        selected, _ = QFileDialog.getOpenFileName(self, _text(self.language, 'Select photo data', 'Pilih data foto'), '', pattern)
        if selected:
            self.files[key].setText(selected)

    def _standalone_enabled(self, enabled):
        self.provider_editor.setVisible(enabled)
        self.profile_choice.setVisible(enabled)
        self.provider_editor.setEnabled(enabled)
        self._edited()

    def _standalone_selected(self, *_):
        selected = self.profile_choice.currentData()
        self.provider_editor.load(selected or '', self._document.get('profiles', {}).get(selected))
        self._edited()

    def load(self, document):
        self._loading = True
        try:
            self._document = deepcopy(document)
            for key, checkbox in self.checkboxes.items():
                checkbox.setChecked(document.get('preferences', {}).get(key, False))
            for slot in self.slots.values():
                slot.load(document)
            if self.step == 'pap':
                images = document.get('images', {})
                for key, widget, default in (('provider', self.provider, 'auto'), ('preset', self.preset, 'cepat')):
                    widget.setCurrentIndex(max(0, widget.findData(images.get(key, default))))
                self.comfy_url.setText(images.get('comfyuiUrl', 'http://127.0.0.1:8000'))
                self.allow_lan.setChecked(images.get('allowLan', False))
                for key, default, widget in (('dailyLimit', 20, self.daily_limit), ('cooldownMs', 60000, self.cooldown_ms), ('maxQueue', 1, self.max_queue)):
                    widget.setValue(images.get(key, default))
                for key, widget in self.files.items():
                    widget.setText(images.get(key, ''))
                self.cloud_account.setText(images.get('cloud', {}).get('accountId', ''))
            elif self.step == 'vision':
                options = vision_options(document.get('vision', {}))
                self._populate_camera_choices(options['cameraFingerprint'])
                for widget, value in zip(self.screen_region, options['screenRegion']):
                    widget.setValue(value)
                for key, widget in self.vision_controls.items():
                    widget.setValue(options[key] if isinstance(widget, QDoubleSpinBox) else int(options[key]))
            elif self.step == 'memory':
                self.managed_embedding.setChecked(document.get('memory', {}).get('managedEmbedding', False))
                self.embedding_device.setCurrentIndex(max(0, self.embedding_device.findData(document.get('memory', {}).get('embeddingDevice', 'auto'))))
            elif self.step == 'providers':
                self.profile_choice.clear()
                self.profile_choice.addItem(_text(self.language, 'New provider', 'Penyedia baru'), None)
                for name, profile in document.get('profiles', {}).items():
                    if profile is not None:
                        self.profile_choice.addItem(name, name)
                self.edit_profile.setChecked(False)
                self._standalone_selected()
                self.provider_editor.setEnabled(False)
            self.clear_secrets()
        finally:
            self._loading = False
            self.revision += 1
            self._dirty = False

    def values(self):
        result = {'preferences': {key: checkbox.isChecked() for key, checkbox in self.checkboxes.items()}} if self.checkboxes else {}
        for slot in self.slots.values():
            _merge(result, slot.values())
        if self.step == 'pap':
            images = deepcopy(self._document.get('images', {}))
            images.update({'provider': self.provider.currentData(), 'preset': self.preset.currentData(),
                           'comfyuiUrl': self.comfy_url.text().strip(), 'allowLan': self.allow_lan.isChecked(),
                           'dailyLimit': self.daily_limit.value(), 'cooldownMs': self.cooldown_ms.value(),
                           'maxQueue': self.max_queue.value(), **{key: field.text().strip() for key, field in self.files.items()}})
            account, token = self.cloud_account.text().strip(), self.cloud_token.text()
            if account or images.get('cloud') is not None or self.provider.currentData() == 'cloud':
                images['cloud'] = {'accountId': account, 'model': '@cf/black-forest-labs/flux-2-klein-9b'}
            result['images'] = images
            if token and self.delete_cloud_token.isChecked():
                raise SettingsError()
            if token or self.delete_cloud_token.isChecked():
                result['secrets'] = {'pap-cloudflare': {'origin': 'https://api.cloudflare.com',
                    **({'values': {'apiKey': token}} if token else {'delete': True})}}
        elif self.step == 'vision':
            result['vision'] = {'screenRegion': [widget.value() for widget in self.screen_region],
                                **{key: widget.value() for key, widget in self.vision_controls.items()}}
            preferred = self.preferred_camera.currentData()
            if preferred is not None or 'cameraFingerprint' in self._document.get('vision', {}):
                result['vision']['cameraFingerprint'] = preferred
        elif self.step == 'memory':
            memory = deepcopy(self._document.get('memory', {}))
            memory.update({'managedEmbedding': self.managed_embedding.isChecked(), 'embeddingDevice': self.embedding_device.currentData()})
            result['memory'] = memory
        elif self.step == 'providers' and self.edit_profile.isChecked():
            _merge(result, self.provider_editor.values())
        _secrets_not_public(result)
        return deepcopy(result)

    def skip_values(self):
        if self.step not in ('voice', 'hearing', 'vision', 'pap', 'memory'):
            raise ValueError('This settings form is not optional.')
        return {'preferences': {key: False for key in STEP_PREFERENCES[self.step]}}

    def skip(self):
        values = self.skip_values()
        for checkbox in self.checkboxes.values():
            checkbox.setChecked(False)
        self.clear_secrets()
        return values

    def clear_secrets(self):
        for slot in self.slots.values():
            slot.clear_secrets()
        if self.step == 'pap':
            self.cloud_token.clear()
            self.delete_cloud_token.setChecked(False)
        elif self.step == 'providers':
            self.provider_editor.clear_secrets()


class PersonalityForm(QWidget):
    """Native editor for companion personality (default, guided, or advanced prompt)."""

    changed = Signal(int)

    def __init__(self, parent=None, language='en'):
        super().__init__(parent)
        self.step = 'personality'
        self.language = language
        self.revision = 0
        self.dirty = False
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        mode_card = Card()
        layout.addWidget(mode_card)
        self.mode_label = QLabel()
        self.mode_label.setProperty('role', 'title')
        self.mode_choice = PreferenceCombo()
        self.mode_choice.addItem('', 'default')
        self.mode_choice.addItem('', 'structured')
        self.mode_choice.addItem('', 'custom')
        mode_controls = QHBoxLayout()
        self.reset_button = QPushButton()
        self.reset_button.clicked.connect(self.reset_to_default)
        mode_controls.addWidget(self.mode_label, 1)
        self.reset_button.setProperty('variant', 'subtle')
        mode_controls.addWidget(self.reset_button)
        mode_card.body.addLayout(mode_controls)
        self.segments = Segments(self.mode_choice, ('Default', 'Guided', 'Advanced'))
        mode_card.body.addWidget(self.segments)

        self.mode_hint = QLabel()
        self.mode_hint.setWordWrap(True)
        self.mode_hint.setTextFormat(Qt.TextFormat.PlainText)
        self.mode_hint.setProperty('role', 'hint')
        mode_card.body.addWidget(self.mode_hint)

        self.structured_group = QGroupBox()
        s_form = form_layout(self.structured_group)
        self.character_name = QLineEdit()
        self.character_name.setMaxLength(64)
        self.user_nickname = QLineEdit()
        self.user_nickname.setMaxLength(64)
        self.relationship = QLineEdit()
        self.relationship.setMaxLength(256)
        self.description = QPlainTextEdit()
        self.description.setFixedHeight(78)
        self.speaking_style = QPlainTextEdit()
        self.speaking_style.setFixedHeight(66)
        self.interests = QLineEdit()
        self.interests.setMaxLength(500)
        self.custom_instructions = QPlainTextEdit()
        self.custom_instructions.setFixedHeight(78)
        self._structured_labels = {
            'characterName': QLabel(),
            'userNickname': QLabel(),
            'relationship': QLabel(),
            'description': QLabel(),
            'speakingStyle': QLabel(),
            'interests': QLabel(),
            'customInstructions': QLabel(),
        }
        s_form.addRow(self._structured_labels['characterName'], self.character_name)
        s_form.addRow(self._structured_labels['userNickname'], self.user_nickname)
        s_form.addRow(self._structured_labels['relationship'], self.relationship)
        s_form.addRow(self._structured_labels['description'], self.description)
        s_form.addRow(self._structured_labels['speakingStyle'], self.speaking_style)
        s_form.addRow(self._structured_labels['interests'], self.interests)
        s_form.addRow(self._structured_labels['customInstructions'], self.custom_instructions)
        layout.addWidget(self.structured_group)

        self.custom_group = QGroupBox()
        c_form = form_layout(self.custom_group)
        self.custom_system_label = QLabel()
        self.custom_system_prompt = QPlainTextEdit()
        self.custom_system_prompt.setFixedHeight(160)
        self.custom_surface_label = QLabel()
        self.custom_surface_prompt = QPlainTextEdit()
        self.custom_surface_prompt.setFixedHeight(76)
        self.protocol_note = QLabel()
        self.protocol_note.setWordWrap(True)
        self.protocol_note.setTextFormat(Qt.TextFormat.PlainText)
        self.protocol_note.setProperty('role', 'hint')
        c_form.addRow(self.custom_system_label, self.custom_system_prompt)
        c_form.addRow(self.custom_surface_label, self.custom_surface_prompt)
        c_form.addRow(self.protocol_note)
        layout.addWidget(self.custom_group)

        layout.addStretch()

        self.mode_choice.currentIndexChanged.connect(self._mode_changed)
        for widget in (self.character_name, self.user_nickname, self.relationship, self.interests):
            widget.textChanged.connect(self._edited)
        for widget in (self.description, self.speaking_style, self.custom_instructions,
                       self.custom_system_prompt, self.custom_surface_prompt):
            widget.textChanged.connect(self._edited)
        self.set_language(language)
        prepare_page(self)
        self._sync_mode_visibility()

    def _mode_changed(self, *_):
        self._sync_mode_visibility()
        self._edited()

    def _sync_mode_visibility(self):
        self.segments.sync()
        mode = self.mode_choice.currentData() or 'default'
        self.structured_group.setVisible(mode == 'structured')
        self.custom_group.setVisible(mode == 'custom')

    def _edited(self, *_):
        self.revision += 1
        self.dirty = True
        self.changed.emit(self.revision)

    def reset_to_default(self):
        blockers = [
            QSignalBlocker(w) for w in (
                self.mode_choice, self.character_name, self.user_nickname, self.relationship,
                self.description, self.speaking_style, self.interests, self.custom_instructions,
                self.custom_system_prompt, self.custom_surface_prompt,
            )
        ]
        try:
            self.mode_choice.setCurrentIndex(self.mode_choice.findData('default'))
            for w in (self.character_name, self.user_nickname, self.relationship, self.interests):
                w.setText('')
            for w in (self.description, self.speaking_style, self.custom_instructions,
                      self.custom_system_prompt, self.custom_surface_prompt):
                w.setPlainText('')
        finally:
            del blockers
        self._sync_mode_visibility()
        self._edited()

    def load(self, document):
        data = document.get('personality') or {}
        mode = data.get('mode', 'default')
        if mode not in ('default', 'structured', 'custom'):
            raise SettingsError()
        blockers = [
            QSignalBlocker(w) for w in (
                self.mode_choice, self.character_name, self.user_nickname, self.relationship,
                self.description, self.speaking_style, self.interests, self.custom_instructions,
                self.custom_system_prompt, self.custom_surface_prompt,
            )
        ]
        try:
            self.mode_choice.setCurrentIndex(self.mode_choice.findData(mode))
            self.character_name.setText(data.get('characterName', ''))
            self.user_nickname.setText(data.get('userNickname', ''))
            self.relationship.setText(data.get('relationship', ''))
            self.description.setPlainText(data.get('description', ''))
            self.speaking_style.setPlainText(data.get('speakingStyle', ''))
            self.interests.setText(data.get('interests', ''))
            self.custom_instructions.setPlainText(data.get('customInstructions', ''))
            self.custom_system_prompt.setPlainText(data.get('customSystemPrompt', ''))
            self.custom_surface_prompt.setPlainText(data.get('customSurfacePrompt', ''))
        finally:
            del blockers
        self._sync_mode_visibility()
        self.revision += 1
        self.dirty = False

    def values(self):
        mode = self.mode_choice.currentData() or 'default'
        if mode == 'default':
            return {'personality': {'mode': 'default'}}
        if mode == 'structured':
            payload = {'mode': 'structured'}
            fields = (
                ('characterName', self.character_name.text().strip()),
                ('userNickname', self.user_nickname.text().strip()),
                ('relationship', self.relationship.text().strip()),
                ('description', self.description.toPlainText().strip()),
                ('speakingStyle', self.speaking_style.toPlainText().strip()),
                ('interests', self.interests.text().strip()),
                ('customInstructions', self.custom_instructions.toPlainText().strip()),
            )
            for key, val in fields:
                if val:
                    payload[key] = val
            return {'personality': payload}
        payload = {'mode': 'custom'}
        deep_text = self.custom_system_prompt.toPlainText().strip()
        surface_text = self.custom_surface_prompt.toPlainText().strip()
        if deep_text:
            payload['customSystemPrompt'] = deep_text
        if surface_text:
            payload['customSurfacePrompt'] = surface_text
        return {'personality': payload}

    def clear_secrets(self):
        pass

    def set_language(self, language):
        self.language = language
        en = language == 'en'
        self.setWindowTitle('Personality' if en else 'Kepribadian')
        self.mode_label.setText('Personality mode' if en else 'Mode kepribadian')
        self.segments.translate(('Default', 'Guided', 'Advanced') if en else
                                ('Bawaan', 'Terpandu', 'Lanjutan'))
        self.mode_choice.setItemText(0, 'Default Amika' if en else 'Amika bawaan')
        self.mode_choice.setItemText(1, 'Guided personality' if en else 'Kepribadian terpandu')
        self.mode_choice.setItemText(2, 'Advanced system prompt' if en else 'Prompt sistem lanjutan')
        self.mode_hint.setText(
            'Save this form to apply changes on the next reply. Default Amika restores the built-in personality.'
            if en else
            'Simpan formulir ini agar perubahan berlaku pada balasan berikutnya. Amika bawaan mengembalikan kepribadian asli.'
        )
        self.structured_group.setTitle('Guided personality' if en else 'Kepribadian terpandu')
        labels = {
            'characterName': ('Character name', 'Nama karakter'),
            'userNickname': ('Your nickname', 'Panggilan untukmu'),
            'relationship': ('Relationship', 'Hubungan'),
            'description': ('Personality traits', 'Sifat & kepribadian'),
            'speakingStyle': ('Speaking style', 'Gaya bicara'),
            'interests': ('Interests', 'Minat & hobi'),
            'customInstructions': ('Extra instructions', 'Instruksi tambahan'),
        }
        for key, (en_text, id_text) in labels.items():
            self._structured_labels[key].setText(en_text if en else id_text)
        self.custom_group.setTitle('Advanced system prompt' if en else 'Prompt sistem lanjutan')
        self.custom_system_label.setText('System prompt' if en else 'Prompt sistem')
        self.custom_surface_label.setText('Quick reaction prompt (optional)' if en else 'Prompt reaksi cepat (opsional)')
        self.protocol_note.setText(
            'Amika keeps its JSON emotion, vision, and safety protocol automatically.'
            if en else
            'Amika tetap menjaga protokol emosi JSON, vision, dan keamanan secara otomatis.'
        )
        self.reset_button.setText('Reset to default' if en else 'Kembalikan ke bawaan')

    def snapshot(self):
        return dict(step=self.step, revision=self.revision, dirty=self.dirty)


class SettingsForms(QObject):
    """Holder whose selective reload never replaces another form's unsaved draft."""

    def __init__(self, parent=None, language='en', *, steps=STEP_PREFERENCES):
        super().__init__(parent)
        self.forms = {step: FormWidget(step, parent, language) for step in steps}

    def form(self, step):
        return self.forms[step]

    def load(self, document):
        for form in self.forms.values():
            form.load(document)

    def reload_selected(self, step, document):
        self.form(step).load(document)

    def set_language(self, language):
        for form in self.forms.values():
            form.set_language(language)

    def clear_secrets(self):
        for form in self.forms.values():
            form.clear_secrets()
