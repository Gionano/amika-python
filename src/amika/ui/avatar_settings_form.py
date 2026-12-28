"""Lexical native avatar drafts; discovery, import and validation belong to workers."""

from copy import deepcopy
import ntpath
from pathlib import PureWindowsPath
import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QFileDialog, QGroupBox,
                              QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget)

from amika.avatar.renderer_selection import compatibility_selection, renderer_selection

from .preferences_controls import Disclosure, PreferenceCombo, PreferenceSwitch, form_layout, prepare_page


_HASH = re.compile(r'[a-f0-9]{64}\Z')
_STATUS = {
    'source': ('Choose an absolute source path.', 'Pilih alamat sumber absolut.'),
    'candidate': ('Choose a discovered model before importing.', 'Pilih model yang ditemukan sebelum mengimpor.'),
    'model': ('Choose a model and complete the renderer fields before validating.',
              'Pilih model dan lengkapi bidang perender sebelum memvalidasi.'),
    'discovered': ('Choose one of the {0} discovered models.', 'Pilih satu dari {0} model yang ditemukan.'),
    'empty': ('No model candidate was found in this selection.', 'Tidak ada kandidat model dalam pilihan ini.'),
    'witch_profile': ('The Witch profile is selected in this draft. Save it before starting.',
                      'Profil Witch dipilih dalam perubahan ini. Simpan sebelum memulai.'),
    'imported': ('Imported {0} files ({1} bytes). Save this selection to apply it.',
                 'Mengimpor {0} berkas ({1} byte). Simpan pilihan ini untuk menerapkannya.'),
}


def _canonical_path(value):
    value = value.strip()
    return ntpath.normcase(ntpath.normpath(value)) if value else ''


def _path(value, *, model=False):
    if (type(value) is not str or not value.strip() or '\0' in value
            or len(value) > 32768 or any(0xd800 <= ord(char) <= 0xdfff for char in value)):
        raise ValueError('An absolute selected path is required.')
    value = value.strip()
    path = PureWindowsPath(value)
    if not path.is_absolute() or '..' in path.parts or model and not value.lower().endswith('.model3.json'):
        raise ValueError('An absolute selected path is required.')
    return str(path)


def _candidate(value):
    if (type(value) is not str or not value or '\0' in value or len(value) > 4096
            or any(0xd800 <= ord(char) <= 0xdfff for char in value)):
        raise ValueError('Invalid discovered model candidate.')
    path = PureWindowsPath(value)
    if (path.drive or path.root or '..' in path.parts or any(':' in part for part in path.parts)
            or not value.lower().endswith('.model3.json')):
        raise ValueError('Invalid discovered model candidate.')
    return value


class AvatarSettingsForm(QWidget):
    """A separate model/renderer draft with explicit, version-fenced import actions."""

    changed = Signal(int)
    discover_requested = Signal(str)
    import_requested = Signal(str, str)
    validate_requested = Signal()

    def __init__(self, parent=None, language='en'):
        super().__init__(parent)
        self.language = language
        self.revision = 0
        self.saved_revision = None
        self.progress = {}
        self._loading = False
        self._busy = False
        self._labels = []
        self._status_value = None
        self._discovery = None
        self._admitted_bank = None
        self._admitted_bank_path = None
        self.last_import = None
        layout = QVBoxLayout(self)

        model_group = QGroupBox()
        self._title(model_group, 'Witch character', 'Karakter Witch')
        model_fields = form_layout(model_group)
        self.model_path = QLineEdit()
        self.avatar_path = self.model_path
        self.model_button = QPushButton()
        self._label(self.model_button, 'Choose Witch model…', 'Pilih model Witch…')
        self._row(model_fields, 'Selected model', 'Model terpilih', self.model_path)
        model_fields.addRow(self.model_button)
        self.model_button.clicked.connect(self.choose_model)
        self.model_path.textChanged.connect(self._model_edited)
        layout.addWidget(model_group)

        import_group = QGroupBox()
        self._title(import_group, 'Import an explicit selection', 'Impor pilihan eksplisit')
        import_fields = form_layout(import_group)
        self.source_kind = PreferenceCombo()
        self.source_kind.addItem('Folder', 'folder')
        self.source_kind.addItem('ZIP archive', 'zip')
        self.source_path = QLineEdit()
        self.folder_button, self.zip_button = QPushButton(), QPushButton()
        self._label(self.folder_button, 'Choose model folder…', 'Pilih folder model…')
        self._label(self.zip_button, 'Choose ZIP…', 'Pilih ZIP…')
        self.candidates = PreferenceCombo()
        self.discover_button, self.import_button = QPushButton(), QPushButton()
        self._label(self.discover_button, 'Find model candidates', 'Cari kandidat model')
        self._label(self.import_button, 'Import selected model', 'Impor model terpilih')
        self._row(import_fields, 'Source type', 'Jenis sumber', self.source_kind)
        self._row(import_fields, 'Source path', 'Alamat sumber', self.source_path)
        import_fields.addRow(self.folder_button)
        import_fields.addRow(self.zip_button)
        import_fields.addRow(self.discover_button)
        self._row(import_fields, 'Model candidate', 'Kandidat model', self.candidates)
        import_fields.addRow(self.import_button)
        self.folder_button.clicked.connect(self.choose_folder)
        self.zip_button.clicked.connect(self.choose_zip)
        self.discover_button.clicked.connect(self.request_discovery)
        self.import_button.clicked.connect(self.request_import)
        self.source_path.textChanged.connect(self._source_edited)
        self.source_kind.currentIndexChanged.connect(self._source_edited)
        self.candidates.currentIndexChanged.connect(self._edited)
        self.import_options = Disclosure('')
        self._label(self.import_options.toggle, 'Import a Witch model', 'Impor model Witch')
        self.import_options.body.addWidget(import_group)
        layout.addWidget(self.import_options)

        renderer_group = QGroupBox()
        self._title(renderer_group, 'Avatar renderer', 'Perender avatar')
        renderer_fields = form_layout(renderer_group)
        self.backend = PreferenceCombo()
        self.renderer_choice = self.backend
        self.backend.addItem('Automatic (GPU or CPU)', 'legacy')
        self.backend.addItem('Native Core', 'native-core')
        self.backend.addItem('CPU (software)', 'software')
        self.core_dll, self.core_sha256 = QLineEdit(), QLineEdit()
        self.shader_directory, self.bank_directory = QLineEdit(), QLineEdit()
        self.shader_dir = self.shader_directory
        self.avatar_profile = PreferenceCombo()
        self.avatar_profile.addItem('Witch', 'witch')
        self.body_mode = PreferenceCombo()
        self.body_mode.addItem('Full', 'full')
        self.body_mode.addItem('Half', 'half')
        self.show_wings = PreferenceSwitch()
        self.show_wings.setChecked(True)
        self._label(self.show_wings, 'Show wings when supported', 'Tampilkan sayap jika didukung')
        self.core_button, self.shader_button, self.bank_button = QPushButton(), QPushButton(), QPushButton()
        self._label(self.core_button, 'Choose Core DLL…', 'Pilih Core DLL…')
        self._label(self.shader_button, 'Choose official shader folder…', 'Pilih folder shader resmi…')
        self._label(self.bank_button, 'Choose animation bank folder…', 'Pilih folder bank animasi…')
        self._row(renderer_fields, 'Backend', 'Perender', self.backend)
        self._row(renderer_fields, 'Core DLL', 'Core DLL', self.core_dll)
        renderer_fields.addRow(self.core_button)
        self._row(renderer_fields, 'Reviewed Core SHA256', 'SHA256 Core yang ditinjau', self.core_sha256)
        self._row(renderer_fields, 'Official shader folder', 'Folder shader resmi', self.shader_directory)
        renderer_fields.addRow(self.shader_button)
        self._row(renderer_fields, 'Animation bank folder (optional)', 'Folder bank animasi (opsional)', self.bank_directory)
        renderer_fields.addRow(self.bank_button)
        self._row(renderer_fields, 'Avatar profile', 'Profil avatar', self.avatar_profile)
        self._row(renderer_fields, 'Body framing', 'Tampilan tubuh', self.body_mode)
        renderer_fields.addRow(self.show_wings)
        self._native_fields = (self.core_dll, self.core_sha256, self.shader_directory, self.bank_directory,
                               self.avatar_profile, self.body_mode, self.show_wings,
                               self.core_button, self.shader_button, self.bank_button)
        self.core_button.clicked.connect(self.choose_core)
        self.shader_button.clicked.connect(self.choose_shaders)
        self.bank_button.clicked.connect(self.choose_bank)
        self.backend.currentIndexChanged.connect(self._backend_edited)
        for field in (self.core_dll, self.core_sha256, self.shader_directory):
            field.textChanged.connect(self._edited)
        self.bank_directory.textChanged.connect(self._bank_edited)
        self.avatar_profile.currentIndexChanged.connect(self._edited)
        self.body_mode.currentIndexChanged.connect(self._edited)
        self.show_wings.toggled.connect(self._edited)
        layout.addWidget(renderer_group)

        self.validate_button = QPushButton()
        self._label(self.validate_button, 'Validate selected avatar', 'Validasi avatar terpilih')
        self.validate_button.clicked.connect(self.request_validation)
        layout.addWidget(self.validate_button)
        note = QLabel()
        note.setWordWrap(True)
        self._label(note, 'Discovery and validation use owned workers. Saving or importing does not establish native rendering or redistribution permission.',
                    'Pencarian dan validasi memakai pekerja milik aplikasi. Menyimpan atau mengimpor tidak membuktikan perenderan native atau izin distribusi.')
        note.setProperty('role', 'subtle')
        layout.addWidget(note)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        layout.addStretch()
        prepare_page(self)
        self.load({'avatar_path': '', 'renderer': {'backend': 'legacy'}, 'revision': None, 'progress': {}})
        self.set_language(language)

    @property
    def dirty(self):
        return self._canonical_values() != self._loaded_values

    @property
    def draft_revision(self):
        return self.revision

    def snapshot(self):
        return {'revision': self.revision, 'dirty': self.dirty}

    def _label(self, widget, english, indonesian):
        self._labels.append((widget, 'text', english, indonesian))
        widget.setText(indonesian if self.language == 'id' else english)

    def _title(self, widget, english, indonesian):
        self._labels.append((widget, 'title', english, indonesian))
        widget.setTitle(indonesian if self.language == 'id' else english)

    def _row(self, layout, english, indonesian, field):
        label = QLabel()
        self._label(label, english, indonesian)
        layout.addRow(label, field)

    def _set_status(self, name=None, *values):
        self._status_value = (name, values) if name else None
        text = _STATUS[name][0 if self.language == 'en' else 1].format(*values) if name else ''
        self.status.setText(text)

    def _edited(self, *_):
        if not self._loading:
            self.revision += 1
            self.changed.emit(self.revision)
            self._buttons()

    def _model_edited(self, *_):
        if not self._loading and self.last_import is not None:
            self.last_import = None
            self._set_status()
        self._edited()

    def _source_edited(self, *_):
        if not self._loading:
            self._discovery = None
            previous = self.candidates.blockSignals(True)
            self.candidates.clear()
            self.candidates.blockSignals(previous)
            self._set_status()
        self._edited()

    def _bank_edited(self, *_):
        if (not self._loading and self._admitted_bank_path is not None
                and _canonical_path(self.bank_directory.text()) != _canonical_path(self._admitted_bank_path)):
            self._admitted_bank = self._admitted_bank_path = None
        self._edited()

    def _backend_edited(self, *_):
        self._native_enabled()
        self._edited()

    def _native_enabled(self):
        native = self.backend.currentData() == 'native-core'
        for field in self._native_fields:
            field.setEnabled(native)

    def _canonical_values(self):
        mode = self.backend.currentData()
        if mode == 'native-core':
            renderer = {'backend': mode, 'core_dll': _canonical_path(self.core_dll.text()),
                        'core_sha256': self.core_sha256.text().strip().lower(),
                        'shader_dir': _canonical_path(self.shader_directory.text()),
                        'bank_directory': _canonical_path(self.bank_directory.text()) or None,
                        'bank': deepcopy(self._admitted_bank),
                        'framing': {'profile': self.avatar_profile.currentData(),
                                    'body_mode': self.body_mode.currentData(),
                                    'show_wings': self.show_wings.isChecked()}}
        else:
            renderer = compatibility_selection(mode)
        return {'model_path': _canonical_path(self.model_path.text()), 'renderer': renderer}

    def load(self, snapshot):
        if type(snapshot) is not dict:
            raise ValueError('Invalid avatar settings snapshot.')
        model = snapshot.get('avatar_path', '')
        if type(model) is not str or model and _path(model, model=True) is None:
            raise ValueError('Invalid avatar settings snapshot.')
        selected = renderer_selection(snapshot.get('renderer', {'backend': 'legacy'}))
        if type(snapshot.get('progress', {})) is not dict:
            raise ValueError('Invalid avatar settings snapshot.')
        self._loading = True
        try:
            self.saved_revision = deepcopy(snapshot.get('revision'))
            self.progress = deepcopy(snapshot.get('progress', {}))
            self.model_path.setText(model)
            mode = selected.get('graphics', selected['backend'])
            self.backend.setCurrentIndex(self.backend.findData(mode))
            self.core_dll.setText(selected.get('core_dll', ''))
            self.core_sha256.setText(selected.get('core_sha256', ''))
            self.shader_directory.setText(selected.get('shader_dir', ''))
            self.bank_directory.setText(selected.get('bank_directory') or '')
            framing = selected.get('framing', {'profile': 'witch', 'body_mode': 'full', 'show_wings': True})
            self.avatar_profile.setCurrentIndex(0)
            self.body_mode.setCurrentIndex(self.body_mode.findData(framing['body_mode']))
            self.show_wings.setChecked(framing['show_wings'])
            self._admitted_bank = deepcopy(selected.get('bank'))
            self._admitted_bank_path = selected.get('bank_directory') if self._admitted_bank is not None else None
            self.source_path.clear()
            self.source_kind.setCurrentIndex(0)
            self.candidates.clear()
            self._discovery = None
            self.last_import = None
            self._set_status()
            self._native_enabled()
            self._loaded_values = deepcopy(self._canonical_values())
            if selected['backend'] == 'native-core':
                self._loaded_values['renderer']['framing']['profile'] = framing['profile']
                if framing['profile'] != 'witch':
                    self._set_status('witch_profile')
        finally:
            self._loading = False
        self.revision += 1
        self._buttons()

    def values(self):
        model = _path(self.model_path.text(), model=True)
        mode = self.backend.currentData()
        if mode != 'native-core':
            return {'model_path': model, 'renderer': compatibility_selection(mode)}
        bank_directory = _path(self.bank_directory.text()) if self.bank_directory.text().strip() else None
        bank = None
        if (bank_directory is not None and self._admitted_bank is not None
                and _canonical_path(bank_directory) == _canonical_path(self._admitted_bank_path)):
            bank_directory, bank = self._admitted_bank_path, deepcopy(self._admitted_bank)
        selected = renderer_selection({'backend': 'native-core', 'core_dll': _path(self.core_dll.text()),
            'core_sha256': self.core_sha256.text().strip().lower(),
            'shader_dir': _path(self.shader_directory.text()), 'bank_directory': bank_directory,
            'bank': bank, 'framing': {'profile': self.avatar_profile.currentData(),
                                     'body_mode': self.body_mode.currentData(),
                                     'show_wings': self.show_wings.isChecked()}})
        return {'model_path': model, 'renderer': selected}

    def set_candidates(self, discovery):
        if (type(discovery) is not dict or type(discovery.get('source')) is not str
                or discovery.get('kind') not in ('folder', 'zip') or type(discovery.get('candidates')) is not list):
            raise ValueError('Invalid avatar discovery result.')
        if (_canonical_path(discovery['source']) != _canonical_path(self.source_path.text())
                or discovery['kind'] != self.source_kind.currentData()):
            return False
        candidates = discovery['candidates']
        if len(candidates) > 256:
            raise ValueError('Too many avatar candidates.')
        admitted = [_candidate(value) for value in candidates]
        if len({_canonical_path(value) for value in admitted}) != len(admitted):
            raise ValueError('Duplicate avatar candidates.')
        previous = self.candidates.blockSignals(True)
        try:
            self.candidates.clear()
            if len(admitted) != 1:
                self.candidates.addItem('Choose model' if self.language == 'en' else 'Pilih model', None)
            for candidate in admitted:
                self.candidates.addItem(candidate, candidate)
            self.candidates.setCurrentIndex(0)
        finally:
            self.candidates.blockSignals(previous)
        self._discovery = {'source': discovery['source'], 'kind': discovery['kind'], 'candidates': admitted}
        self._set_status('discovered', len(admitted)) if admitted else self._set_status('empty')
        self._edited()
        return True

    def set_imported(self, result):
        fields = {'model_path', 'import_id', 'file_count', 'total_bytes', 'receipt_sha256'}
        if (type(result) is not dict or not fields <= set(result)
                or type(result['import_id']) is not str or re.fullmatch(r'[A-Za-z0-9_-]{1,128}', result['import_id']) is None
                or type(result['file_count']) is not int or not 0 < result['file_count'] <= 100000
                or type(result['total_bytes']) is not int or not 0 <= result['total_bytes'] <= 2**40
                or type(result['receipt_sha256']) is not str or _HASH.fullmatch(result['receipt_sha256']) is None):
            raise ValueError('Invalid avatar import result.')
        selected = _path(result['model_path'], model=True)
        previous = self.model_path.text()
        self.model_path.setText(selected)
        if previous == selected:
            self._edited()
        self.last_import = deepcopy({key: result[key] for key in fields})
        self._set_status('imported', result['file_count'], result['total_bytes'])
        return True

    def _buttons(self):
        self.discover_button.setEnabled(not self._busy and bool(self.source_path.text().strip()))
        matched = (self._discovery is not None
                   and _canonical_path(self._discovery['source']) == _canonical_path(self.source_path.text())
                   and self._discovery['kind'] == self.source_kind.currentData())
        self.import_button.setEnabled(not self._busy and matched and self.candidates.currentData() is not None)
        self.validate_button.setEnabled(not self._busy and bool(self.model_path.text().strip()))

    def set_busy(self, busy):
        self._busy = bool(busy)
        self._buttons()

    def request_discovery(self):
        if self._busy:
            return False
        try:
            source = _path(self.source_path.text())
            if self.source_kind.currentData() == 'zip' and not source.lower().endswith('.zip'):
                raise ValueError()
        except ValueError:
            self._set_status('source')
            return False
        self.discover_requested.emit(source)
        return True

    def request_import(self):
        if self._busy:
            return False
        try:
            source = _path(self.source_path.text())
            candidate = _candidate(self.candidates.currentData())
            if (self._discovery is None or _canonical_path(source) != _canonical_path(self._discovery['source'])
                    or self.source_kind.currentData() != self._discovery['kind'] or candidate not in self._discovery['candidates']):
                raise ValueError()
        except ValueError:
            self._set_status('candidate')
            return False
        self.import_requested.emit(source, candidate)
        return True

    def request_validation(self):
        if self._busy:
            return False
        try:
            self.values()
        except ValueError:
            self._set_status('model')
            return False
        self.validate_requested.emit()
        return True

    def choose_model(self):
        selected, _ = QFileDialog.getOpenFileName(self, 'Choose Witch model' if self.language == 'en' else 'Pilih model Witch', '', 'Witch (Witch.model3.json witch.model3.json 魔女.model3.json)')
        if selected:
            self.model_path.setText(selected)

    def choose_folder(self):
        selected = QFileDialog.getExistingDirectory(self, 'Choose model folder' if self.language == 'en' else 'Pilih folder model', '')
        if selected:
            self.source_kind.setCurrentIndex(self.source_kind.findData('folder'))
            self.source_path.setText(selected)

    def choose_zip(self):
        selected, _ = QFileDialog.getOpenFileName(self, 'Choose ZIP' if self.language == 'en' else 'Pilih ZIP', '', 'ZIP (*.zip)')
        if selected:
            self.source_kind.setCurrentIndex(self.source_kind.findData('zip'))
            self.source_path.setText(selected)

    def choose_core(self):
        selected, _ = QFileDialog.getOpenFileName(self, 'Choose Core DLL' if self.language == 'en' else 'Pilih Core DLL', '', 'Core DLL (*.dll)')
        if selected:
            self.core_dll.setText(selected)

    def choose_shaders(self):
        selected = QFileDialog.getExistingDirectory(self, 'Choose official shaders' if self.language == 'en' else 'Pilih shader resmi', '')
        if selected:
            self.shader_directory.setText(selected)

    def choose_bank(self):
        selected = QFileDialog.getExistingDirectory(self, 'Choose animation bank' if self.language == 'en' else 'Pilih bank animasi', '')
        if selected:
            self._admitted_bank = self._admitted_bank_path = None
            previous = self.bank_directory.text()
            self.bank_directory.setText(selected)
            if previous == selected:
                self._edited()

    def set_language(self, language):
        if language not in ('id', 'en'):
            raise ValueError('Unsupported avatar form language.')
        loading, self._loading = self._loading, True
        try:
            self.language = language
            for widget, kind, english, indonesian in self._labels:
                if kind == 'title':
                    widget.setTitle(indonesian if language == 'id' else english)
                else:
                    widget.setText(indonesian if language == 'id' else english)
            for widget, entries in ((self.source_kind, (('Folder', 'Folder'), ('ZIP archive', 'Arsip ZIP'))),
                                     (self.backend, (('Automatic (GPU or CPU)', 'Otomatis (GPU atau CPU)'),
                                                     ('Native Core', 'Native Core'),
                                                     ('CPU (software)', 'CPU (perangkat lunak)'))),
                                     (self.avatar_profile, (('Witch', 'Witch'),)),
                                     (self.body_mode, (('Full', 'Penuh'), ('Half', 'Setengah')))):
                for index, pair in enumerate(entries):
                    widget.setItemText(index, pair[0 if language == 'en' else 1])
            for index in range(self.candidates.count()):
                if self.candidates.itemData(index) is None:
                    self.candidates.setItemText(index, 'Choose model' if language == 'en' else 'Pilih model')
            if self._status_value is not None:
                self._set_status(self._status_value[0], *self._status_value[1])
        finally:
            self._loading = loading

    def clear_secrets(self):
        pass
