"""Native optional-engine plans with exact, explicit license/download acceptance."""

from copy import deepcopy

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QHBoxLayout, QLabel, QPushButton,
                              QScrollArea, QTextEdit, QVBoxLayout, QWidget)

from amika.setup.engine_runtime import EngineSettingsRuntimeError, plan_snapshot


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

    def __init__(self, parent=None, *, runtime=None, language='en'):
        super().__init__(parent)
        self.runtime, self.language = runtime, 'id' if language == 'id' else 'en'
        self._closed = False
        self.revision, self.plan, self._request = 0, None, None
        self._local_paths = ()
        self._last_status, self._labels, self._licenses = None, [], []
        layout = QVBoxLayout(self)
        self.engine = QComboBox()
        for name, value in (('ComfyUI', 'comfyui'), ('sd.cpp', 'sdcpp'), ('BGE memory', 'bge')):
            self.engine.addItem(name, value)
        self.variant = QComboBox()
        for name, value in (('Automatic', 'auto'), ('CUDA 12', 'cuda12'), ('Vulkan', 'vulkan'),
                            ('CPU', 'cpu'), ('CUDA 12.8', 'cu128')):
            self.variant.addItem(name, value)
        row = QHBoxLayout()
        row.addWidget(self.engine)
        row.addWidget(self.variant)
        layout.addLayout(row)
        local_row = QHBoxLayout()
        self.local_models_button, self.clear_local_models_button = QPushButton(), QPushButton()
        self._label(self.local_models_button, 'Add local model files', 'Tambah berkas model lokal')
        self._label(self.clear_local_models_button, 'Clear selection', 'Hapus pilihan')
        self.local_models_button.clicked.connect(self._select_local_models)
        self.clear_local_models_button.clicked.connect(self._clear_local_models)
        self.local_model_count = QLabel()
        for widget in (self.local_models_button, self.clear_local_models_button, self.local_model_count):
            local_row.addWidget(widget)
        layout.addLayout(local_row)
        self.plan_button = QPushButton()
        self._label(self.plan_button, 'Review hardware and downloads', 'Tinjau perangkat dan unduhan')
        self.plan_button.clicked.connect(self.request_plan)
        layout.addWidget(self.plan_button)
        self.summary = QTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setAcceptRichText(False)
        self.summary.setMinimumHeight(190)
        layout.addWidget(self.summary)
        self.license_area = QScrollArea()
        self.license_area.setWidgetResizable(True)
        self.license_widget = QWidget()
        self.license_layout = QVBoxLayout(self.license_widget)
        self.license_area.setWidget(self.license_widget)
        self.license_area.setMinimumHeight(100)
        layout.addWidget(self.license_area)
        self.download_consent = QCheckBox()
        self._label(self.download_consent, 'I approve downloading the exact reviewed files.',
                    'Saya menyetujui pengunduhan berkas yang ditinjau secara tepat.')
        self.download_consent.toggled.connect(self._buttons)
        layout.addWidget(self.download_consent)
        buttons = QHBoxLayout()
        self.install_button, self.inspect_button = QPushButton(), QPushButton()
        self.recover_button, self.cancel_button = QPushButton(), QPushButton()
        self._label(self.install_button, 'Install reviewed plan', 'Pasang rencana yang ditinjau')
        self._label(self.inspect_button, 'Verify installed files', 'Verifikasi berkas terpasang')
        self._label(self.recover_button, 'Recover interrupted work', 'Pulihkan pekerjaan terhenti')
        self._label(self.cancel_button, 'Cancel work', 'Batalkan pekerjaan')
        for button, callback in ((self.install_button, self.request_install),
                                 (self.inspect_button, self.request_inspect),
                                 (self.recover_button, self.request_recovery),
                                 (self.cancel_button, self.cancel)):
            button.clicked.connect(callback)
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self._label(self.note,
                    'Installed files are verified separately from engine startup and device acceptance. Optional engines use separate environments.',
                    'Berkas terpasang diverifikasi terpisah dari startup mesin dan penerimaan perangkat. Mesin opsional memakai lingkungan terpisah.')
        layout.addWidget(self.note)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.engine.currentIndexChanged.connect(self._engine_changed)
        self.variant.currentIndexChanged.connect(self._edited)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(50)
        self.poll_timer.timeout.connect(self._poll)
        if runtime is not None:
            runtime.event.connect(self._event)
        self._buttons()

    def _label(self, widget, english, indonesian):
        self._labels.append((widget, english, indonesian))
        widget.setText(indonesian if self.language == 'id' else english)

    def set_language(self, language):
        self.language = 'id' if language == 'id' else 'en'
        for widget, english, indonesian in self._labels:
            widget.setText(indonesian if self.language == 'id' else english)
        self.variant.setItemText(0, 'Otomatis' if self.language == 'id' else 'Automatic')
        self.engine.setItemText(2, 'Memori BGE' if self.language == 'id' else 'BGE memory')
        if self.plan is not None:
            self._render_licenses()
            self._render_plan()
        self._render_status()
        self._buttons()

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
        self._licenses = []
        while self.license_layout.count():
            widget = self.license_layout.takeAt(0).widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _set_status(self, code, value=None):
        self._last_status = (code, value)
        self._render_status()

    def _render_status(self):
        if self._last_status is None:
            self.status.clear()
            return
        code, value = self._last_status
        words = {
            'review': ('Review the selected engine before installation.',
                       'Tinjau mesin terpilih sebelum memasang.'),
            'working': ('Engine work is running.', 'Pekerjaan mesin sedang berjalan.'),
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
            'progress': ('{0}: {1} / {2} bytes', '{0}: {1} / {2} byte'),
        }
        pair = words.get(code, words['FAILED'])
        text = pair[1 if self.language == 'id' else 0]
        if code == 'progress':
            text = text.format(value.get('phase', 'working'), value.get('downloaded_bytes', 0),
                               value.get('total_bytes', 0))
        self.status.setText(text)

    def _buttons(self, *_):
        comfyui = self.engine.currentData() == 'comfyui'
        count = len(self._local_paths)
        for widget in (self.local_models_button, self.clear_local_models_button, self.local_model_count):
            widget.setVisible(comfyui)
        self.local_model_count.setText(f'{count}/3')
        if self._closed:
            for field in (self.engine, self.variant, self.plan_button, self.install_button,
                          self.inspect_button, self.recover_button, self.cancel_button,
                          self.download_consent, self.local_models_button, self.clear_local_models_button):
                field.setEnabled(False)
            for _, checkbox in self._licenses:
                checkbox.setEnabled(False)
            return
        work = self.runtime.work_pending if self.runtime is not None else self._request is not None
        busy = self.runtime.busy if self.runtime is not None else work
        reviewed = self.plan is not None
        self.local_models_button.setEnabled(not work and comfyui and count < 3)
        self.clear_local_models_button.setEnabled(not work and comfyui and count > 0)
        self.engine.setEnabled(not work)
        self.variant.setEnabled(not work and self.engine.currentData() in ('sdcpp', 'bge'))
        for index in range(self.variant.count()):
            value = self.variant.itemData(index)
            allowed = value == 'auto' or value in ({'cuda12', 'vulkan'} if
                self.engine.currentData() == 'sdcpp' else {'cpu', 'cu128'} if
                self.engine.currentData() == 'bge' else set())
            self.variant.model().item(index).setEnabled(allowed)
        self.plan_button.setEnabled(not busy)
        accepted = reviewed and self.download_consent.isChecked() and all(
            checkbox.isChecked() for _, checkbox in self._licenses)
        self.install_button.setEnabled(not busy and accepted and self.plan.get('ready') is True)
        self.inspect_button.setEnabled(not busy and reviewed)
        self.recover_button.setEnabled(not work)
        self.cancel_button.setEnabled(work)
        self.download_consent.setEnabled(not work and reviewed)
        for _, checkbox in self._licenses:
            checkbox.setEnabled(not work)

    def _poll(self):
        if (self.runtime is not None and not self.runtime.work_pending
                and self.runtime.retained_owners and self._last_status is not None
                and self._last_status[0] in ('CANCELLED', 'TIMEOUT')):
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
        if self.plan is None or self.plan.get('ready') is not True:
            return False
        if not self.download_consent.isChecked() or not all(
                box.isChecked() for _, box in self._licenses):
            return False
        return self._request_action('install', {'plan_digest': self.plan['digest'],
            'accepted_license_keys': tuple(key for key, _ in self._licenses), 'download_consent': True})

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
        for item in self.plan['licenses']:
            checkbox = QCheckBox()
            checkbox.setChecked(False)
            checkbox.toggled.connect(self._buttons)
            self.license_layout.addWidget(checkbox)
            self._licenses.append((item['key'], checkbox))
        self._render_licenses()
        self._render_plan()
        self._set_status('plan' if value['ready'] else 'blocked')
        self._buttons()
        return True

    def _render_licenses(self):
        if self.plan is None:
            return
        labels = {item['key']: item for item in self.plan['licenses']}
        for key, checkbox in self._licenses:
            item = labels[key]
            prefix = 'Saya menerima lisensi ini' if self.language == 'id' else 'I accept this license'
            source = ('Teks lisensi ada di ringkasan' if self.language == 'id' else
                      'License text is in the summary') if 'bundled_terms' in item else item['url']
            checkbox.setText(f"{prefix}: {item['name']}\n{source}")

    def _render_plan(self):
        plan = self.plan
        if plan is None:
            self.summary.clear()
            return
        hardware = plan['hardware']
        lines = [f"{plan['engine']} / {plan['variant'] or 'auto'}",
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
        for component in plan['components']:
            lines.extend((f"{component['name']} ({component['id']}) — {component['size_bytes']} bytes",
                          f"{component['role']}: {component['destination']}",
                          f"SHA256: {component['sha256']}"))
            if component['id'] in plan.get('local_model_ids', ()):
                lines.append('Berkas lokal' if self.language == 'id' else 'Local file')
        blockers = list(dict.fromkeys(plan['blockers'] + plan['review_blockers']))
        if blockers:
            lines.append('Blockers:' if self.language == 'en' else 'Hambatan:')
            for code in blockers:
                pair = _BLOCKERS.get(code, (code, code))
                lines.append(pair[1 if self.language == 'id' else 0])
        for license in plan['licenses']:
            if 'bundled_terms' in license:
                lines.extend(('', license['name'], license['bundled_terms']))
        self.summary.setPlainText('\n'.join(lines))

    def _event(self, event):
        if self._closed:
            return
        request = self._request
        if (request is None or type(event) is not dict or event.get('request_id') != request['id']
                or event.get('operation') != request['operation']):
            return
        current = request['revision'] == self.revision and request['choices'] == self.choices()
        if event.get('status') == 'progress':
            if current:
                self._set_status('progress', event.get('value') or {})
            return
        self._request = None
        if current:
            if event.get('status') == 'ok':
                value = event.get('value') or {}
                if request['operation'] in ('plan', 'recover_review'):
                    if not self.set_plan(value):
                        self._set_status('FAILED')
                    elif request['operation'] == 'recover_review':
                        self._set_status('recovered_review' if value['ready'] else 'recovered_blocked')
                elif request['operation'] == 'cleanup':
                    self._set_status('review')
                else:
                    self._set_status('installed' if value.get('installed') is True else 'NOT_INSTALLED')
            else:
                self._set_status(event.get('code', 'FAILED'))
        self._buttons()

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
