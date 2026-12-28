"""Native optional-engine plans with exact, explicit license/download acceptance."""

from copy import deepcopy

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QFileDialog, QHBoxLayout, QLabel,
                              QProgressBar, QPushButton, QSizePolicy, QTextEdit, QVBoxLayout, QWidget)

from .engine_widgets import EngineChoice, LicenseList, NAMES, TransferView, size_text
from .preferences_controls import Card, Disclosure, PreferenceCombo, label, role, vector_icon
from amika.setup.engine_runtime import EngineSettingsRuntimeError, plan_snapshot
from amika.setup.engine_storage import parse_engine_storage_path


_BLOCKERS = {
    'COMFYUI_BOOTSTRAP_UNAVAILABLE': ('Managed ComfyUI environment setup is currently unavailable.',
                                     'Penyiapan lingkungan ComfyUI terkelola belum tersedia.'),
    'MEMORY_BOOTSTRAP_UNAVAILABLE': ('Managed memory environment setup is currently unavailable.',
                                    'Penyiapan lingkungan memori terkelola belum tersedia.'),
    'MANAGED_CPYTHON_CATALOG_REQUIRED': ('A pinned separate CPython distribution is required.',
                                        'Distribusi CPython terpisah yang dipatok diperlukan.'),
    'MEMORY_PACKAGE_CATALOG_REQUIRED': ('Pinned memory packages and hashes are required.',
                                       'Paket memori dan hash yang dipatok diperlukan.'),
    'MEMORY_MODEL_CATALOG_REQUIRED': ('Pinned BGE model files and hashes are required.',
                                     'Berkas model BGE dan hash yang dipatok diperlukan.'),
    'MEMORY_SERVICE_CATALOG_REQUIRED': ('An admitted memory service catalog is required.',
                                       'Katalog layanan memori yang divalidasi diperlukan.'),
    'COMFYUI_DEPENDENCY_CATALOG_REQUIRED': ('Pinned ComfyUI node dependencies are required.',
                                           'Dependensi node ComfyUI yang dipatok diperlukan.'),
    'WINDOWS_REQUIRED': ('Windows is required.', 'Windows diperlukan.'),
    'WINDOWS_X64_REQUIRED': ('Windows x64 is required.', 'Windows x64 diperlukan.'),
    'WINDOWS_BUILD_UNVERIFIED': ('The Windows build could not be verified.',
                                'Build Windows belum dapat diverifikasi.'),
    'WINDOWS_BUILD_UNSUPPORTED': ('Windows 10 build 19041 or later is required.',
                                 'Windows 10 build 19041 atau lebih baru diperlukan.'),
    'NVIDIA_GPU_REQUIRED': ('This variant requires an NVIDIA GPU.',
                            'Varian ini membutuhkan GPU NVIDIA.'),
    'DISK_SPACE_UNVERIFIED': ('Free disk space could not be verified.',
                              'Ruang disk bebas belum dapat diverifikasi.'),
    'INSUFFICIENT_DISK': ('There is insufficient free disk space.',
                         'Ruang disk bebas tidak mencukupi.'),
    'CUDA_RUNTIME_LIBRARY_REQUIRED': ('Pinned CUDA runtime libraries are required.',
                                      'Pustaka runtime CUDA yang dipatok diperlukan.'),
}


class EngineSettingsForm(QWidget):
    """The form owns only lexical choices; the runtime owns all I/O and actual work."""

    action_requested = Signal(str, object)
    outcome_changed = Signal(str, str)
    storage_changed = Signal()

    def __init__(self, parent=None, *, runtime=None, language='en'):
        super().__init__(parent)
        self.runtime, self.language = runtime, 'id' if language == 'id' else 'en'
        self._closed = False
        self.revision, self.plan, self._request = 0, None, None
        self._local_paths = ()
        self.storage_dir = None
        self._free_bytes = None
        self._storage_checked = False
        self._last_status, self._labels = None, []
        self._progress = None
        self._pause_requested = False
        self._state = 'unknown'
        self._handoff = None
        self._total_bytes = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 8)
        layout.setSpacing(12)
        self._build_storage(layout)
        self.engine = PreferenceCombo(self)
        self.engine.hide()
        self.choices_group = QButtonGroup(self)
        self.cards = {}
        choices = QHBoxLayout()
        choices.setSpacing(10)
        for index, (key, name) in enumerate(NAMES.items()):
            self.engine.addItem(name, key)
            card = EngineChoice(key)
            self.cards[key] = card
            self.choices_group.addButton(card.button, index)
            choices.addWidget(card, 1)
        self.choices_group.idClicked.connect(self._choose_engine)
        layout.addLayout(choices)
        review = Card()
        layout.addWidget(review)
        self._build_review(review.body)
        self._build_approval(review.body)
        self._build_actions(review.body)
        self.note = label()
        self._label(self.note, 'Each engine has its own environment. Verification checks files and receipts.',
                    'Setiap mesin memiliki lingkungan sendiri. Verifikasi memeriksa berkas dan tanda terima.')
        layout.addWidget(self.note)
        layout.addStretch()
        self.engine.currentIndexChanged.connect(self._engine_changed)
        self.variant.currentIndexChanged.connect(self._edited)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(50)
        self.poll_timer.timeout.connect(self._poll)
        if runtime is not None:
            runtime.event.connect(self._event)
        self.set_language(self.language)

    def _build_storage(self, layout):
        card = Card()
        layout.addWidget(card)
        row = QHBoxLayout()
        title = label(role='title')
        self._label(title, 'Model storage', 'Penyimpanan model')
        row.addWidget(title, 1)
        self.choose_storage_button = QPushButton()
        self.choose_storage_button.setIcon(vector_icon('folder'))
        self.choose_storage_button.setObjectName('chooseModelFolder')
        self.default_storage_button = QPushButton()
        self.default_storage_button.setProperty('variant', 'subtle')
        self.save_storage_button = QPushButton()
        self._label(self.choose_storage_button, 'Edit', 'Ubah')
        self._label(self.default_storage_button, 'Use default', 'Gunakan bawaan')
        self._label(self.save_storage_button, 'Save folder', 'Simpan folder')
        self.choose_storage_button.clicked.connect(self._choose_storage)
        self.default_storage_button.clicked.connect(lambda: self.set_storage_dir(None))
        self.save_storage_button.clicked.connect(lambda: self._request_action('save_storage', {}))
        for button in (self.default_storage_button, self.choose_storage_button, self.save_storage_button):
            row.addWidget(button)
        card.body.addLayout(row)
        self.storage_path_label = label()
        self.storage_path_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.storage_path_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        card.body.addWidget(self.storage_path_label)
        self.space_bar = QProgressBar()
        self.space_bar.setObjectName('modelDiskUse')
        self.space_bar.setTextVisible(False)
        self.space_bar.hide()
        card.body.addWidget(self.space_bar)
        self.storage_hint = label()
        self._label(self.storage_hint, 'Saving or installing uses this folder for all engines. Existing files stay in place.',
                    'Simpan atau pasang untuk memakai folder ini bagi semua mesin. Berkas lama tetap di tempatnya.')
        card.body.addWidget(self.storage_hint)

    def _build_review(self, layout):
        self.variant = PreferenceCombo()
        self.variant.setObjectName('engineBackend')
        for name, value in (('Automatic', 'auto'), ('CUDA 12', 'cuda12'), ('Vulkan', 'vulkan'),
                            ('CPU', 'cpu'), ('CUDA 12.8', 'cu128')):
            self.variant.addItem(name, value)
        row = QHBoxLayout()
        self.current_title = label(role='title')
        row.addWidget(self.current_title, 1)
        self.backend_label = label('Backend', wrap=False)
        self.backend_label.setBuddy(self.variant)
        row.addWidget(self.backend_label)
        row.addWidget(self.variant)
        self.plan_button = QPushButton()
        self.plan_button.setObjectName('reviewEngine')
        self.plan_button.clicked.connect(self.request_plan)
        row.addWidget(self.plan_button)
        layout.addLayout(row)
        self.local_options = Disclosure('')
        self._label(self.local_options.toggle, 'Reuse local models', 'Gunakan model lokal')
        local_row = QHBoxLayout()
        self.local_models_button, self.clear_local_models_button = QPushButton(), QPushButton()
        self._label(self.local_models_button, 'Add local model files', 'Tambah berkas model lokal')
        self._label(self.clear_local_models_button, 'Clear selection', 'Hapus pilihan')
        self.local_models_button.clicked.connect(self._select_local_models)
        self.clear_local_models_button.clicked.connect(self._clear_local_models)
        self.local_model_count = QLabel()
        for widget in (self.local_models_button, self.clear_local_models_button, self.local_model_count):
            local_row.addWidget(widget)
        local_row.addStretch()
        self.local_options.body.addLayout(local_row)
        layout.addWidget(self.local_options)
        self.sizes = QWidget()
        stats = QHBoxLayout(self.sizes)
        stats.setContentsMargins(0, 4, 0, 4)
        self.download_size, self.required_size = label(role='metric'), label(role='metric')
        for value, en, ind in ((self.download_size, 'Download', 'Unduhan'),
                               (self.required_size, 'Free space needed', 'Ruang yang diperlukan')):
            column = QVBoxLayout()
            column.setSpacing(2)
            caption = label()
            self._label(caption, en, ind)
            column.addWidget(caption)
            column.addWidget(value)
            stats.addLayout(column, 1)
        layout.addWidget(self.sizes)
        self.blocker = label(role='warning')
        layout.addWidget(self.blocker)
        self.file_options = Disclosure('')
        self._label(self.file_options.toggle, 'Component details', 'Rincian komponen')
        self.summary = QTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setAcceptRichText(False)
        self.summary.setFixedHeight(190)
        self.file_options.body.addWidget(self.summary)
        layout.addWidget(self.file_options)
        self.license_options = Disclosure('')
        self.license_options.toggle.setObjectName('viewLicenses')
        self.license_area = LicenseList()
        self.license_options.body.addWidget(self.license_area)
        layout.addWidget(self.license_options)

    def _build_approval(self, layout):
        self.license_consent = QCheckBox()
        self.license_consent.setObjectName('acceptPlanLicenses')
        self.download_consent = QCheckBox()
        self.download_consent.setObjectName('approveDownloads')
        self._label(self.download_consent, 'I approve downloading the reviewed components.',
                    'Saya menyetujui pengunduhan komponen yang ditinjau.')
        for box in (self.license_consent, self.download_consent):
            box.toggled.connect(self._buttons)
            layout.addWidget(box)
        self.transfer = TransferView()
        layout.addWidget(self.transfer)
        self.status = label()
        self.status.setObjectName('engineStatus')
        layout.addWidget(self.status)

    def _build_actions(self, layout):
        buttons = QHBoxLayout()
        self.install_button, self.inspect_button = QPushButton(), QPushButton()
        self.recover_button, self.cancel_button = QPushButton(), QPushButton()
        self.pause_button = QPushButton()
        self.install_button.setProperty('variant', 'primary')
        self.recover_button.setProperty('variant', 'subtle')
        self._label(self.inspect_button, 'Verify files', 'Verifikasi berkas')
        self._label(self.recover_button, 'Recover work', 'Pulihkan pekerjaan')
        self._label(self.cancel_button, 'Cancel', 'Batalkan')
        self._label(self.pause_button, 'Pause', 'Jeda')
        for action, button, callback in (
                ('recover', self.recover_button, self.request_recovery),
                ('inspect', self.inspect_button, self.request_inspect),
                ('pause', self.pause_button, self.pause), ('cancel', self.cancel_button, self.cancel),
                ('install', self.install_button, self.request_install)):
            if button is self.pause_button:
                buttons.addStretch()
            button.setObjectName('engine_' + action)
            button.setAutoDefault(False)
            button.clicked.connect(callback)
            buttons.addWidget(button)
        layout.addLayout(buttons)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._storage_checked and hasattr(self.runtime, 'storage_root'):
            QTimer.singleShot(0, self, self._initial_storage)

    def _initial_storage(self):
        if (not self._storage_checked and not self._closed and self.isVisible()
                and not self.runtime.busy and self.plan is None and self._request is None):
            self._request_action('storage', {})

    def _render_storage(self):
        en = self.language == 'en'
        path = self.storage_dir or ('Amika data folder' if en else 'Folder data Amika')
        space = ''
        if self._free_bytes is not None:
            suffix = 'available' if en else 'tersedia'
            space = f'   ·   {self._free_bytes / 1024**3:.1f} GiB {suffix}'
        self.storage_path_label.setText(path + space)
        self.storage_path_label.setToolTip(path)
        usable = bool(self._total_bytes and self._free_bytes is not None)
        self.space_bar.setVisible(usable)
        if usable:
            self.space_bar.setValue(max(0, min(100, round(100 * (1 - self._free_bytes / self._total_bytes)))))
            self.space_bar.setAccessibleName('Disk usage' if en else 'Penggunaan disk')

    def _choose_storage(self):
        title = 'Choose model storage folder' if self.language == 'en' else 'Pilih folder penyimpanan model'
        path = QFileDialog.getExistingDirectory(self, title, self.storage_dir or '',
            QFileDialog.Option.ShowDirsOnly | QFileDialog.Option.DontResolveSymlinks)
        if path:
            self.set_storage_dir(path)

    def set_storage_dir(self, path, *, preview=True):
        if self._closed or self._request is not None or self.runtime is not None and self.runtime.busy:
            return False
        try:
            selected = str(parse_engine_storage_path(str(path))) if path is not None else None
            if self.runtime is not None:
                self.runtime.set_storage_root(selected)
                selected = str(self.runtime.storage_root)
        except (ValueError, EngineSettingsRuntimeError):
            self._set_status('UNSAFE_PATH')
            return False
        self.storage_dir, self._free_bytes, self._storage_checked = selected, None, False
        self._total_bytes = None
        for key, card in self.cards.items():
            card.render(self.language, 'unavailable' if key == 'bge' else 'unknown')
        self.storage_changed.emit()
        self._edited()
        self._render_storage()
        if preview and self.runtime is not None:
            return self._request_action('storage', {})
        return True

    def apply_handoff(self, handoff):
        """The installer may suggest a review. All consent belongs to this dialog."""
        if self._closed or self._request is not None or self.runtime is not None and self.runtime.busy:
            return False
        if self._handoff is None:
            self._handoff = handoff
        engine = handoff.engines[0]
        self.engine.setCurrentIndex(self.engine.findData(engine))
        variant = handoff.sdcpp_variant if engine == 'sdcpp' else 'auto'
        self.variant.setCurrentIndex(self.variant.findData(variant))
        self._clear_plan()
        if handoff.storage_dir is not None and not self.set_storage_dir(handoff.storage_dir, preview=False):
            return False
        return self.request_plan()

    def _label(self, widget, english, indonesian):
        self._labels.append((widget, english, indonesian))
        widget.setText(indonesian if self.language == 'id' else english)

    def set_language(self, language):
        self.language = 'id' if language == 'id' else 'en'
        for widget, english, indonesian in self._labels:
            widget.setText(indonesian if self.language == 'id' else english)
        self.variant.setItemText(0, 'Otomatis' if self.language == 'id' else 'Automatic')
        self.engine.setItemText(2, 'Memori BGE' if self.language == 'id' else 'BGE memory')
        for card in self.cards.values():
            card.render(self.language)
        self.variant.setAccessibleName('Backend' if self.language == 'en' else 'Perangkat')
        self.backend_label.setText(self.variant.accessibleName())
        if self._progress is not None:
            self.transfer.render(self._progress, self.plan or {}, self.language)
        self._render_storage()
        if self.plan is not None:
            self._render_licenses()
            self._render_plan()
        self._render_status()
        self._buttons()

    def _choose_engine(self, index):
        if self._closed or self._request is not None or self.runtime is not None and self.runtime.busy:
            return
        self.engine.setCurrentIndex(index)
        if self.engine.currentData() == 'sdcpp' and self._handoff is not None:
            self.variant.setCurrentIndex(self.variant.findData(self._handoff.sdcpp_variant))
        self.request_plan()

    def choices(self):
        return {'engine': self.engine.currentData(), 'variant': self.variant.currentData()}

    def _engine_changed(self, *_):
        previous = self.variant.blockSignals(True)
        self.variant.setCurrentIndex(0)
        self.variant.blockSignals(previous)
        self._edited()

    def _edited(self, *_):
        self.revision += 1
        self._clear_plan()
        self._set_status('review')
        self._buttons()

    def _select_local_models(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, 'Pilih berkas model ComfyUI' if self.language == 'id' else 'Select ComfyUI model files',
            '', 'ComfyUI (*.gguf *.safetensors);;All files (*)')
        selected = tuple(dict.fromkeys((*self._local_paths, *paths)))
        if len(selected) > 3:
            self._set_status('LOCAL_MODEL_LIMIT')
        elif selected != self._local_paths:
            self._local_paths = selected
            self._edited()

    def _clear_local_models(self):
        self._local_paths = ()
        self._edited()

    def _clear_plan(self):
        self.plan = None
        self.summary.clear()
        self.download_consent.setChecked(False)
        self.license_consent.setChecked(False)
        self.license_area.clear()
        for panel in (self.license_options, self.file_options):
            panel.toggle.setChecked(False)
        self.blocker.clear()
        self._state = 'unknown'
        self._progress = None
        self._pause_requested = False
        self.transfer.hide()

    def _set_state(self, state):
        self._state = state
        key = self.engine.currentData()
        self.cards[key].render(self.language, 'unavailable' if key == 'bge' and state == 'blocked' else state)
        self.outcome_changed.emit(key, state)

    def _set_status(self, code, value=None):
        self._last_status = (code, value)
        self._render_status()

    def _render_status(self):
        if self._last_status is None:
            self.status.clear()
            self.status.hide()
            return
        code, value = self._last_status
        words = {
            'folder_saved': ('Model storage folder saved.', 'Folder penyimpanan model tersimpan.'),
            'UNSAFE_PATH': ('Choose an available local folder without links.',
                            'Pilih folder lokal yang tersedia tanpa tautan.'),
            'review': ('Review the selected engine before installation.',
                       'Tinjau mesin terpilih sebelum memasang.'),
            'working': ('Checking hardware and files…', 'Memeriksa perangkat dan berkas…'),
            'recover_review': ('Checking interrupted work and restoring its reviewed plan.',
                               'Memeriksa pekerjaan terhenti dan memulihkan rencana yang ditinjau.'),
            'recovered_review': ('Interrupted work was checked. Review this plan and approve its downloads again before installation.',
                                 'Pekerjaan terhenti telah diperiksa. Tinjau rencana ini dan setujui kembali unduhannya sebelum memasang.'),
            'recovered_blocked': ('Interrupted work was checked. Setup blockers prevent installation; verification and recovery remain available.',
                                  'Pekerjaan terhenti telah diperiksa. Hambatan penyiapan menghalangi pemasangan; verifikasi dan pemulihan tetap tersedia.'),
            'plan': ('Review every file and license before approving downloads.',
                     'Tinjau setiap berkas dan lisensi sebelum menyetujui unduhan.'),
            'blocked': ('This plan has blockers; installation is unavailable.',
                        'Rencana ini memiliki hambatan; pemasangan belum tersedia.'),
            'installed': ('Installed files and receipts were verified. Engine startup is a separate check.',
                          'Berkas terpasang dan tanda terima diverifikasi. Startup mesin diperiksa terpisah.'),
            'NOT_INSTALLED': ('No admitted installation was found.',
                              'Pemasangan yang tervalidasi belum ditemukan.'),
            'CANCELLED': ('Work was cancelled. Wait for worker exit, then verify or recover.',
                          'Pekerjaan dibatalkan. Tunggu pekerja berhenti, lalu verifikasi atau pulihkan.'),
            'TIMEOUT': ('Work exceeded its deadline. Wait for worker exit, then verify or recover.',
                        'Pekerjaan melampaui batas waktu. Tunggu pekerja berhenti, lalu verifikasi atau pulihkan.'),
            'CLEANUP': ('Cleanup still owns resources. Retry recovery after active work ends.',
                        'Pembersihan masih memiliki sumber daya. Coba pemulihan setelah pekerjaan aktif berakhir.'),
            'STALE_PLAN': ('Review the original engine variant and catalog before retrying recovery.',
                           'Tinjau varian mesin dan katalog asli sebelum mencoba pemulihan.'),
            'PLAN_BLOCKED': ('Current hardware blocks installation. Verification and recovery remain available.',
                             'Perangkat saat ini menghalangi pemasangan. Verifikasi dan pemulihan tetap tersedia.'),
            'INSUFFICIENT_DISK': ('Free disk space changed. Review the plan again before installation.',
                                  'Ruang disk bebas berubah. Tinjau kembali rencana sebelum memasang.'),
            'LOCAL_MODEL_LIMIT': ('Select up to three ComfyUI model files.',
                                  'Pilih hingga tiga berkas model ComfyUI.'),
            'LOCAL_MODEL_MISMATCH': ('A local file differs from the reviewed catalog. Check your selection.',
                                     'Berkas lokal berbeda dari katalog. Periksa pilihan Anda.'),
            'LOCAL_MODELS_REQUIRED': ('Add the local files for this interrupted install and review again.',
                                      'Tambahkan berkas lokal untuk pemasangan terhenti lalu tinjau kembali.'),
            'LOCAL_MODELS_UNAVAILABLE': ('This catalog does not support local ComfyUI model reuse.',
                                         'Katalog ini tidak mendukung penggunaan ulang model lokal ComfyUI.'),
            'LOCK_BUSY': ('Another engine operation owns this work. Wait for it to finish, then retry recovery.',
                          'Operasi mesin lain masih memiliki pekerjaan ini. Tunggu hingga selesai, lalu coba pemulihan.'),
            'LOCK_UNKNOWN': ('Recovery could not verify lock ownership. Existing files were preserved.',
                             'Pemulihan belum dapat memverifikasi pemilik kunci. Berkas yang ada dipertahankan.'),
            'FAILED': ('Engine work failed. Review the plan or retry recovery.',
                       'Pekerjaan mesin gagal. Tinjau rencana atau coba pemulihan.'),
            'PAUSED': ('Paused. Resume to check the saved bytes and continue.',
                       'Dijeda. Lanjutkan untuk memeriksa dan meneruskan unduhan.'),
            'DOWNLOAD_INTERRUPTED': ('Download interrupted. Check your connection and retry. Verified progress is kept.',
                                     'Unduhan terhenti. Periksa koneksi dan coba lagi. Progres terverifikasi tetap tersimpan.'),
            'RESUME_REJECTED': ('The server could not resume this file safely. The partial copy is preserved. Retry later.',
                                'Server tidak dapat melanjutkan dengan aman. Berkas sebagian tetap tersimpan. Coba lagi nanti.'),
            'HASH_MISMATCH': ('Checksum mismatch. Installation stopped. Check the component details and retry with a clean folder.',
                              'Checksum tidak sesuai. Pemasangan dihentikan. Periksa rincian dan coba lagi di folder bersih.'),
            'SIZE_MISMATCH': ('Unexpected download size. Check your connection and retry.',
                              'Ukuran unduhan berbeda. Periksa koneksi lalu coba lagi.'),
            'CACHE_CHANGED': ('A reviewed file changed. Review the plan again before installing.',
                              'Berkas yang ditinjau berubah. Tinjau kembali sebelum memasang.'),
            'progress': ('', ''),
        }
        pair = words.get(code, words['FAILED'])
        self.status.setText(pair[1 if self.language == 'id' else 0])
        self.status.setVisible(bool(self.status.text()))
        role(self.status, 'positive' if code == 'installed' else
             'warning' if code.isupper() and code not in ('PAUSED', 'NOT_INSTALLED') else 'subtle')

    def _buttons(self, *_):
        key = self.engine.currentData()
        en = self.language == 'en'
        reviewed = self.plan is not None
        work = self.runtime.work_pending if self.runtime is not None else self._request is not None
        busy = self.runtime.busy if self.runtime is not None else work
        operation = self._request['operation'] if self._request else None
        active = not self._closed and not busy
        editing = not self._closed and not work
        can_approve = editing and reviewed and self.plan['ready'] and self._state != 'installed'
        for name, card in self.cards.items():
            card.button.setEnabled(editing)
            card.setVisible(self._handoff is None or name in self._handoff.engines)
        self.cards[key].button.setChecked(True)
        self.current_title.setText(self.cards[key].button.text())
        self.choose_storage_button.setEnabled(active)
        self.default_storage_button.setEnabled(active)
        changed = getattr(self.runtime, 'storage_changed', False)
        self.save_storage_button.setEnabled(active and self._storage_checked and changed)
        self.save_storage_button.setVisible(changed)
        self.storage_hint.setVisible(changed)
        count = len(self._local_paths)
        self.local_options.setVisible(key == 'comfyui')
        self.local_model_count.setText(f'{count}/3')
        self.local_models_button.setEnabled(editing and key == 'comfyui' and count < 3)
        self.clear_local_models_button.setEnabled(editing and key == 'comfyui' and count > 0)
        self.engine.setEnabled(editing)
        self.variant.setVisible(key in ('sdcpp', 'bge'))
        self.backend_label.setVisible(key in ('sdcpp', 'bge'))
        self.variant.setEnabled(editing and key in ('sdcpp', 'bge'))
        for index in range(self.variant.count()):
            value = self.variant.itemData(index)
            allowed = value == 'auto' or value in ({'cuda12', 'vulkan'} if key == 'sdcpp' else {'cpu', 'cu128'})
            self.variant.model().item(index).setEnabled(allowed)
            self.variant.view().setRowHidden(index, not allowed)
        self.plan_button.setText(('Review again' if en else 'Tinjau ulang') if reviewed else
                                 ('Review setup' if en else 'Tinjau penyiapan'))
        self.plan_button.setEnabled(active)
        self.sizes.setVisible(reviewed and bool(self.plan['components']))
        self.file_options.setVisible(reviewed)
        self.blocker.setVisible(reviewed and bool(self.blocker.text()))
        licenses = reviewed and bool(self.plan['licenses'])
        self.license_options.setVisible(licenses)
        self.license_consent.setVisible(licenses and self._state != 'installed')
        self.download_consent.setVisible(reviewed and self._state != 'installed')
        self.license_consent.setEnabled(can_approve and licenses)
        self.download_consent.setEnabled(can_approve)
        accepted = self.download_consent.isChecked() and (not licenses or self.license_consent.isChecked())
        self.install_button.setEnabled(active and can_approve and accepted)
        self.install_button.setVisible(reviewed and self._state != 'installed' and not work)
        if self._state in ('paused', 'pending'):
            install = 'Resume' if en else 'Lanjutkan'
        elif self._state == 'failed':
            install = 'Retry' if en else 'Coba lagi'
        elif reviewed and not self.plan['download_bytes']:
            install = 'Install' if en else 'Pasang'
        else:
            install = 'Download && Install' if en else 'Unduh && Pasang'
        self.install_button.setText(install)
        self.inspect_button.setEnabled(active and reviewed)
        self.inspect_button.setVisible(reviewed and not work and self._state != 'absent')
        self.recover_button.setEnabled(editing)
        self.recover_button.setVisible(not work and (not reviewed or self._state in ('pending', 'failed', 'paused', 'blocked')
                                                  or bool(getattr(self.runtime, 'retained_owners', ()))))
        self.cancel_button.setVisible(work)
        self.cancel_button.setEnabled(not self._closed and work and operation not in (None, 'cleanup'))
        pause = operation == 'install' and self._progress is not None and self._progress.get('phase') == 'downloading'
        self.pause_button.setVisible(pause)
        self.pause_button.setEnabled(not self._closed and pause and not self._pause_requested)

    def _poll(self):
        if (self.runtime is not None and not self.runtime.work_pending
                and self.runtime.retained_owners and self._last_status is not None
                and self._last_status[0] in ('CANCELLED', 'TIMEOUT', 'PAUSED')):
            self._set_status('CLEANUP')
        self._buttons()
        if self.runtime is None or not self.runtime.work_pending:
            self.poll_timer.stop()

    def _request_action(self, operation, payload):
        if self._closed:
            return False
        public_payload = {key: value for key, value in payload.items() if key != 'local_paths'}
        if self.runtime is None:
            if self._request is not None:
                return False
            self._request = {'id': None, 'operation': operation, 'revision': self.revision,
                             'choices': self.choices()}
            self.action_requested.emit(operation, deepcopy(public_payload))
            self._set_status('recover_review' if operation == 'recover_review' else 'working')
            self._buttons()
            return True
        try:
            request = self.runtime.submit(operation, **payload)
        except EngineSettingsRuntimeError as error:
            self._set_status(error.code)
            self._buttons()
            return False
        self._request = {'id': request, 'operation': operation, 'revision': self.revision,
                         'choices': self.choices()}
        self.action_requested.emit(operation, deepcopy(public_payload))
        self._set_status('recover_review' if operation == 'recover_review' else 'working')
        self.poll_timer.start()
        self._buttons()
        return True

    def request_plan(self):
        if self.runtime is not None and self.runtime.busy:
            return False
        self._clear_plan()
        payload = self.choices()
        if self.runtime is not None and payload['engine'] == 'comfyui' and self._local_paths:
            payload['local_paths'] = self._local_paths
        return self._request_action('plan', payload)

    def request_install(self):
        if (self._closed or self._request is not None or self.runtime is not None and self.runtime.busy
                or self.plan is None or self.plan.get('ready') is not True):
            return False
        if (self._state == 'installed' or not self.download_consent.isChecked()
                or self.plan['licenses'] and not self.license_consent.isChecked()):
            return False
        self._pause_requested = False
        payload = {'plan_digest': self.plan['digest'],
                   'accepted_license_keys': tuple(item['key'] for item in self.plan['licenses']),
                   'download_consent': True}
        if not self._request_action('install', payload):
            return False
        self._set_state('installing')
        self._show_progress({'phase': 'preparing', 'total_bytes': self.plan['download_bytes']})
        return True

    def request_inspect(self):
        return self.plan is not None and self._request_action(
            'inspect', {'plan_digest': self.plan['digest']})

    def request_recovery(self):
        if self.runtime is not None and self.runtime.work_pending:
            return False
        if self.plan is None and self.runtime is not None and self.runtime.retained_owners:
            return self._request_action('cleanup', {})
        if self.plan is None:
            return self._request_action('recover_review', self.choices())
        return self.plan is not None and self._request_action(
            'recover', {'plan_digest': self.plan['digest']})

    def pause(self):
        if (self._pause_requested or not self._request or self._request['operation'] != 'install'
                or not self._progress or self._progress.get('phase') != 'downloading'):
            return False
        self._pause_requested = True
        if not self.cancel():
            self._pause_requested = False
            return False
        self._buttons()
        return True

    def cancel(self):
        return self.runtime.cancel() if self.runtime is not None else False

    def set_plan(self, value):
        """Accept only a plain reviewed runtime projection for the current selection."""
        if (self._closed or type(value) is not dict or value.get('kind') != 'plan'
                or value.get('engine') != self.engine.currentData()
                or self.variant.currentData() != 'auto'
                and value.get('variant') != self.variant.currentData()
                or type(value.get('ready')) is not bool):
            return False
        try:
            normalized = plan_snapshot(value)
        except (ValueError, TypeError, EngineSettingsRuntimeError):
            return False
        if normalized != value:
            return False
        self._clear_plan()
        self.plan = deepcopy(value)
        self._render_licenses()
        self._render_plan()
        state = value.get('installation_state', 'absent')
        self._set_state(state if value['ready'] else 'blocked')
        self._set_status('plan' if value['ready'] else 'blocked')
        self._buttons()
        return True

    def _render_licenses(self):
        items = self.plan['licenses']
        count = len(items)
        if self.language == 'en':
            title = f'View all licenses ({count})'
            accept = 'I accept all applicable licenses and third-party terms.'
        else:
            title = f'Lihat semua lisensi ({count})'
            accept = 'Saya menerima semua lisensi dan ketentuan pihak ketiga.'
        self.license_options.toggle.setText(title)
        self.license_consent.setText(accept)
        self.license_area.render(items, self.language)

    def _render_plan(self):
        plan = self.plan
        if plan is None:
            self.summary.clear()
            return
        hardware = plan['hardware']
        self.download_size.setText(size_text(plan['download_bytes']))
        self.required_size.setText(size_text(max(0, plan['required_bytes'] - plan.get('local_credit_bytes', 0))))
        en = self.language == 'en'
        sizes = (f"{plan['download_bytes'] / 1024**3:.1f} GiB " + ('download' if en else 'unduhan') +
                 f"  ·  {plan['required_bytes'] / 1024**3:.1f} GiB " +
                 ('free space required' if en else 'ruang kosong diperlukan'))
        lines = [f"{plan['engine']} / {plan['variant'] or 'auto'}  ·  {sizes}",
                 f"Plan SHA256: {plan['digest']}",
                 f"Catalog SHA256: {plan['manifest_digest']}",
                 f"Windows: {hardware['windows_build']}  {hardware['arch']}  GPU: {hardware['gpu_vendor']}",
                 (f"Download: {plan['download_bytes']} bytes; required free: {plan['required_bytes']} bytes; "
                  f"available: {hardware['free_bytes']} bytes" if self.language == 'en' else
                  f"Unduhan: {plan['download_bytes']} byte; ruang bebas: {plan['required_bytes']} byte; tersedia: {hardware['free_bytes']} byte")]
        if plan['restored']:
            current = plan['review_hardware']
            lines.extend(('Recovered the original reviewed plan; hardware above is its saved evidence.'
                          if self.language == 'en' else
                          'Rencana asli yang ditinjau dipulihkan; perangkat di atas adalah bukti tersimpan.',
                          ('Current review: ' if self.language == 'en' else 'Tinjauan saat ini: ') +
                          f"Windows {current['windows_build']} / {current['arch']} / "
                          f"GPU {current['gpu_vendor']} / free {current['free_bytes']} bytes"))
        if plan.get('local_credit_bytes'):
            lines.append(f"{plan['local_credit_bytes']} bytes of verified models already copied"
                         if self.language == 'en' else
                         f"{plan['local_credit_bytes']} byte model terverifikasi sudah disalin")
        cached = set(plan.get('cached_component_ids', ()))
        if cached:
            reused = sum(item['size_bytes'] for item in plan['components'] if item['id'] in cached)
            lines.append(('Verified cache reuse' if en else 'Cache terverifikasi') + f' · {size_text(reused)}')
        for component in plan['components']:
            lines.extend((f"{component['name']} ({component['id']}) — {component['size_bytes']} bytes",
                          f"{component['role']}: {component['destination']}",
                          f"SHA256: {component['sha256']}"))
            if component['id'] in cached:
                lines.append('Verified cache' if en else 'Cache terverifikasi')
            if component['id'] in plan.get('local_model_ids', ()):
                lines.append('Berkas lokal' if self.language == 'id' else 'Local file')
        blockers = list(dict.fromkeys(plan['blockers'] + plan['review_blockers']))
        if blockers:
            if 'INSUFFICIENT_DISK' in blockers:
                self.blocker.setText('Choose a folder with more free space, then review again.' if en else
                                     'Pilih folder dengan ruang lebih besar lalu tinjau ulang.')
            elif plan['engine'] == 'bge':
                self.blocker.setText('BGE needs a compatible catalog. Check back after an update.' if en else
                                     'BGE memerlukan katalog yang kompatibel. Periksa lagi setelah pembaruan.')
            else:
                self.blocker.setText(_BLOCKERS.get(blockers[0], (blockers[0],) * 2)[0 if en else 1])
            lines.append('Blockers:' if self.language == 'en' else 'Hambatan:')
            for code in blockers:
                pair = _BLOCKERS.get(code, (code, code))
                lines.append(pair[1 if self.language == 'id' else 0])
        for license in plan['licenses']:
            if 'bundled_terms' in license:
                lines.extend(('', license['name'], license['bundled_terms']))
        self.summary.setPlainText('\n'.join(lines))

    def _show_checked_storage(self, free):
        if hasattr(self.runtime, 'storage_root'):
            self.storage_dir = str(self.runtime.storage_root)
        self._free_bytes = free
        self._storage_checked = True
        self._render_storage()

    def _show_progress(self, value):
        self._progress = value
        self.transfer.render(value, self.plan or {}, self.language)
        self._buttons()

    def _event(self, event):
        if self._closed:
            return
        request = self._request
        if (request is None or type(event) is not dict or event.get('request_id') != request['id']
                or event.get('operation') != request['operation']):
            return
        current = request['revision'] == self.revision and request['choices'] == self.choices()
        if event.get('status') == 'progress':
            value = event.get('value')
            if current and isinstance(value, dict):
                self._show_progress(value)
                self._set_status('progress')
            return
        self._request = None
        if current:
            self.transfer.hide()
            progress, self._progress = self._progress, None
            operation = request['operation']
            value = event.get('value') or {}
            if event.get('status') == 'ok' and type(value) is dict:
                self._completed(operation, value)
            else:
                code = event.get('code', 'FAILED')
                if code == 'CANCELLED' and self._pause_requested:
                    self._set_state('paused')
                    self._show_progress({**(progress or {}), 'phase': 'paused'})
                    code = 'PAUSED'
                elif operation not in ('storage', 'save_storage'):
                    self._set_state('pending' if code == 'CANCELLED' else 'failed')
                self._set_status(code)
            self._pause_requested = False
        self._buttons()

    def _completed(self, operation, value):
        if operation in ('plan', 'recover_review'):
            if not self.set_plan(value):
                self._set_state('failed')
                self._set_status('FAILED')
                return
            self._show_checked_storage(self.plan['review_hardware']['free_bytes'])
            if operation == 'recover_review':
                self._set_status('recovered_review' if value['ready'] else 'recovered_blocked')
        elif operation in ('storage', 'save_storage'):
            free = value.get('free_bytes')
            if type(free) is int and free >= 0:
                total = value.get('total_bytes')
                self._total_bytes = total if type(total) is int and total >= free else None
                self._show_checked_storage(free)
                self._set_status('folder_saved' if operation == 'save_storage' else 'review')
            else:
                self._set_status('FAILED')
        elif operation == 'cleanup':
            self._set_status('review')
        elif (self.plan is None or value.get('kind') != 'installation'
              or value.get('digest') != self.plan['digest'] or value.get('engine') != self.plan['engine']
              or value.get('operation') != operation or type(value.get('installed')) is not bool):
            self._set_state('failed')
            self._set_status('FAILED')
        elif value['installed']:
            self._set_state('installed')
            self._set_status('installed')
            self._show_progress({'phase': 'complete'})
        else:
            self._set_state('pending' if operation == 'recover' else 'absent')
            self._set_status('NOT_INSTALLED')

    def close_runtime(self):
        self._close_form()
        return self.runtime.close() if self.runtime is not None else True

    def shutdown(self, timeout=1.):
        self._close_form()
        return self.runtime.shutdown(timeout) if self.runtime is not None else True

    def _close_form(self):
        self.poll_timer.stop()
        if not self._closed:
            self._closed = True
            self.revision += 1
            self._request = None
            self._local_paths = ()
            self._clear_plan()
        self._buttons()
