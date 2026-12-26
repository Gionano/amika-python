"""Explicit native memory controls; all storage and provider work stays off Qt."""

from collections.abc import Mapping
import json
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QDialog, QFileDialog,
    QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton,
    QVBoxLayout)


def _runtime(paths, registry_factory, document):
    from amika.memory.runtime import MemoryRuntime
    from amika.settings.service import resolve_slot

    memory = document.get('memory', {})
    manual = resolve_slot(document, 'memoryEmbedding')
    managed = memory.get('managedEmbedding') is True and not (manual and manual.get('profile'))
    device = memory.get('embeddingDevice', 'auto')

    def start(cancel):
        from amika.setup.engine_install import EngineInstaller
        from amika.setup.engine_manifest import load_default_manifest
        from amika.setup.engine_store import EngineInstallStore
        from amika.setup.engine_storage import resolve_engine_storage_root

        manifest = load_default_manifest()
        variant = {'cpu': 'cpu', 'cuda': 'cu128'}.get(device)
        if not any(item.engine == 'bge' and variant in (None, item.variant) for item in manifest.contracts):
            return None
        store = EngineInstallStore(resolve_engine_storage_root(paths.root))
        plan = store.selected_plan('bge', manifest=manifest, cancel=cancel)
        if plan is not None and variant in (None, plan.variant):
            return EngineInstaller(store).start_bge_installation(plan, manifest=manifest, cancel=cancel)
        return None

    return MemoryRuntime(paths, registry_factory, managed_bge_factory=start if managed else None)


class MemoryControl:
    """One polled control request, with exact retired runtime ownership."""

    def __init__(self, window, *, runtime_factory=None):
        self.window = window
        self._factory = runtime_factory
        self.runtime = None
        self._pending = None
        self._storage_problem = None
        self._retiring = []
        self.retained_owners = []
        self._dialog = None
        self.closed = self.halted = False
        self.checkbox = QCheckBox(self.text('Memory', 'Memori'))
        self.checkbox.setChecked(False)
        self.button = QPushButton(self.text('Manage memory', 'Kelola memori'))
        self.recover_button = QPushButton(self.text('Recover storage', 'Pulihkan penyimpanan'))
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.checkbox.toggled.connect(self._toggle)
        self.button.clicked.connect(self.show_dialog)
        self.recover_button.clicked.connect(self.recover_storage)
        self._label('off')
        self._buttons()

    def text(self, english, indonesian):
        return english if self.window.language == 'en' else indonesian

    @property
    def enabled(self):
        return (self.checkbox.isChecked() and not self.closed and not self.halted
                and not getattr(self.window, '_settings_waiting', False))

    @property
    def ready(self):
        return (self.enabled and self.runtime is not None and self.runtime.ready
                and not getattr(self.runtime, 'halted', False)
                and not getattr(self.runtime, 'retained_owners', ()))

    @property
    def busy(self):
        return self.halted or self._pending is not None or bool(self._retiring)

    @property
    def settled(self):
        return not self.busy

    @property
    def can_recover(self):
        return (self.enabled and self._storage_problem in ('LOCK_BUSY', 'LOCK_UNKNOWN')
                and self.runtime is not None and self._pending is None and not self._retiring
                and not getattr(self.runtime, 'halted', False)
                and not getattr(self.runtime, 'retained_owners', ()))

    def _label(self, code):
        labels = {
            'off': ('Memory is off.', 'Memori nonaktif.'),
            'opening': ('Opening explicitly enabled memory…', 'Membuka memori yang diaktifkan…'),
            'ready': ('Memory is ready.', 'Memori siap.'),
            'working': ('Memory operation is running…', 'Operasi memori sedang berlangsung…'),
            'stopping': ('Waiting for memory cleanup…', 'Menunggu pembersihan memori…'),
            'cleanup': ('Memory cleanup failed. Close chat and retry.',
                        'Pembersihan memori gagal. Tutup chat lalu coba lagi.'),
            'changed': ('Memory changed. Refresh and preview again.',
                        'Memori berubah. Muat ulang lalu tinjau lagi.'),
            'invalid': ('The selected memory data could not be validated.',
                        'Data memori yang dipilih tidak dapat divalidasi.'),
            'failed': ('Memory operation failed. Review status and retry.',
                       'Operasi memori gagal. Tinjau status lalu coba lagi.'),
            'locked': ('Memory storage is locked. Recover storage checks whether the writer has stopped.',
                       'Penyimpanan memori terkunci. Pulihkan penyimpanan memeriksa apakah penulis telah berhenti.'),
        }
        self.status.setText(self.text(*labels[code]))

    def _buttons(self):
        self.checkbox.setEnabled(not self.closed and not self.halted and not self._retiring)
        self.button.setEnabled(self.ready and self._pending is None)
        self.recover_button.setVisible(self._storage_problem is not None)
        self.recover_button.setEnabled(self.can_recover)
        if self._dialog is not None:
            self._dialog.update_buttons()

    def _unchecked(self):
        previous = self.checkbox.blockSignals(True)
        self.checkbox.setChecked(False)
        self.checkbox.blockSignals(previous)

    def _retain(self, owner):
        if not any(owner is item for item in self.retained_owners):
            self.retained_owners.append(owner)
        if not self.halted and self.runtime is not None:
            self.runtime.invalidate()
        self.halted = True
        self._storage_problem = None
        self._unchecked()
        self._label('cleanup')

    def _observe_runtime(self, runtime):
        for owner in tuple(getattr(runtime, 'retained_owners', ())):
            self._retain(owner)
        if getattr(runtime, 'halted', False):
            self._retain(runtime)

    def _retire(self):
        self._storage_problem = None
        runtime, self.runtime = self.runtime, None
        if runtime is None:
            return
        runtime.invalidate()
        if not any(runtime is owner for owner in self._retiring):
            self._retiring.append(runtime)
        self._label('stopping')

    def _toggle(self, enabled):
        if not enabled:
            self._retire()
            if self._dialog is not None:
                self._dialog.reset_preview()
                self._dialog.hide()
            self.tick()
            return
        if self.closed or self.halted or self._retiring or self._pending is not None:
            self._unchecked()
            self._buttons()
            return
        try:
            self._storage_problem = None
            paths, registry = self.window.paths, self.window._service.registry_factory
            if self._factory is None:
                document = getattr(self.window, '_settings_document', None) or {}
                self.runtime = _runtime(paths, registry, document)
            else:
                self.runtime = self._factory(paths, registry)
            self._submit('open')
        except Exception:
            self._unchecked()
            if self.runtime is not None:
                self._retire()
            self._label('failed')
        self._buttons()

    def _submit(self, operation, payload=None, callback=None):
        if (self.closed or self.halted or self.runtime is None or self._pending is not None
                or not self.enabled or operation not in ('open', 'recover_locks') and not self.runtime.ready):
            return False
        runtime = self.runtime
        try:
            if operation == 'forget':
                # Retirement precedes queued mutation and any provider cleanup.
                runtime.invalidate()
            future = runtime.submit(operation, payload or {})
        except Exception as error:
            self._failed(error)
            return False
        self._pending = (runtime, operation, future, callback)
        self._label('opening' if operation == 'open' else 'working')
        self._buttons()
        return True

    def _failed(self, error):
        code = getattr(error, 'code', '')
        if code in ('LOCK_BUSY', 'LOCK_UNKNOWN'):
            self._storage_problem = code
            self._label('locked')
        elif code in ('CLEANUP', 'MEMORY_CLEANUP', 'MEMORY_CLEANUP_FAILED'):
            self._retain(self.runtime if self.runtime is not None else error)
        elif code in ('CONFLICT', 'REVISION_CONFLICT', 'MEMORY_CONFLICT', 'GENERATION_CHANGED',
                      'STALE_MEMORY', 'STALE_REVISION', 'MEMORY_CHANGED', 'MEMORY_STALE',
                      'STALE_GENERATION', 'REVISION_MISMATCH'):
            self._label('changed')
        elif code in ('INVALID_MEMORY', 'MEMORY_CORRUPT', 'LEGACY_MEMORY_CORRUPT',
                      'INVALID_EVIDENCE', 'INVALID_CORRECTION'):
            self._label('invalid')
        else:
            self._label('failed')
        if self._dialog is not None:
            self._dialog.reset_preview()
            self._dialog.message.setText(self.status.text())

    def tick(self):
        if self.runtime is not None:
            self._observe_runtime(self.runtime)
        pending = self._pending
        if pending is not None and pending[2].done():
            runtime, operation, future, callback = pending
            self._pending = None
            if runtime is self.runtime and self.enabled and not self.closed:
                try:
                    value = future.result()
                    self._observe_runtime(runtime)
                    if not self.halted:
                        if operation in ('open', 'recover_locks') and runtime.ready:
                            self._storage_problem = None
                        self._label('ready' if runtime.ready else 'failed')
                        if callback is not None:
                            callback(value)
                        elif operation in ('open', 'recover_locks') and self._dialog is not None:
                            self._dialog.refresh()
                except Exception as error:
                    self._failed(error)
        for runtime in tuple(self._retiring):
            self._observe_runtime(runtime)
            try:
                closed = runtime.close(timeout=0)
            except Exception:
                self._retain(runtime)
                closed = False
            if closed and not getattr(runtime, 'halted', False) and not getattr(runtime, 'retained_owners', ()):
                self._retiring.remove(runtime)
        if not self.enabled and not self.halted:
            self._label('stopping' if self._retiring else 'off')
        self._buttons()

    def recover_storage(self):
        if not self.can_recover:
            return False
        return self._submit('recover_locks')

    def show_dialog(self):
        if not self.ready or self._pending is not None:
            return None
        if self._dialog is None:
            self._dialog = MemoryDialog(self)
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.refresh()
        return self._dialog

    def close(self):
        self.closed = True
        self._unchecked()
        self._retire()
        if self._dialog is not None:
            self._dialog.close()
        self.tick()

    def shutdown(self, timeout=3.0):
        self.close()
        deadline = time.monotonic() + max(0, timeout)
        for runtime in tuple(self._retiring):
            try:
                runtime.shutdown(timeout=max(0, deadline - time.monotonic()))
            except Exception:
                self._retain(runtime)
        self.tick()
        return self.settled


class MemoryDialog(QDialog):
    """Review originals and exact deletion scope before revision-fenced mutation."""

    def __init__(self, control):
        super().__init__(control.window)
        self.control = control
        self._preview = None
        self.revision = None
        self._rows = {}
        self.setWindowTitle(control.text('Memory', 'Memori'))
        self.resize(680, 620)
        layout = QVBoxLayout(self)
        self.message = QLabel(control.text('Refresh to review stored memory.',
                                          'Muat ulang untuk meninjau memori tersimpan.'))
        self.message.setTextFormat(Qt.TextFormat.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.items = QListWidget()
        self.items.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.items.itemSelectionChanged.connect(self._selection_changed)
        layout.addWidget(self.items)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(170)
        layout.addWidget(self.detail)
        operations = QHBoxLayout()
        self.refresh_button = QPushButton(control.text('Refresh', 'Muat ulang'))
        self.process_button = QPushButton(control.text('Process due jobs', 'Proses pekerjaan jatuh tempo'))
        self.retry_button = QPushButton(control.text('Retry failed jobs', 'Ulangi pekerjaan gagal'))
        self.rebuild_button = QPushButton(control.text('Rebuild vectors', 'Bangun ulang vektor'))
        self.import_button = QPushButton(control.text('Import selected legacy JSON', 'Impor JSON lama terpilih'))
        for button in (self.refresh_button, self.process_button, self.retry_button,
                       self.rebuild_button, self.import_button):
            operations.addWidget(button)
        layout.addLayout(operations)
        deletion = QHBoxLayout()
        self.preview_button = QPushButton(control.text('Preview forgetting', 'Tinjau penghapusan'))
        self.clear_button = QPushButton(control.text('Preview clear memory', 'Tinjau hapus semua memori'))
        self.confirm_button = QPushButton(control.text('Forget reviewed items', 'Hapus item yang ditinjau'))
        for button in (self.preview_button, self.clear_button, self.confirm_button):
            deletion.addWidget(button)
        layout.addLayout(deletion)
        self.refresh_button.clicked.connect(self.refresh)
        self.process_button.clicked.connect(lambda: self._mutate('process'))
        self.retry_button.clicked.connect(lambda: self._mutate('retry', {'ids': self.selected_ids('job')}))
        self.rebuild_button.clicked.connect(lambda: self._mutate('rebuild'))
        self.import_button.clicked.connect(self.import_selected)
        self.preview_button.clicked.connect(lambda: self.preview(False))
        self.clear_button.clicked.connect(lambda: self.preview(True))
        self.confirm_button.clicked.connect(self.confirm_forget)
        self.update_buttons()

    def selected_ids(self, kind=None):
        result = []
        for item in self.items.selectedItems():
            item_kind, identity = item.data(Qt.ItemDataRole.UserRole)
            if (kind is None and item_kind != 'job') or item_kind == kind:
                result.append(identity)
        return result

    def _selection_changed(self):
        self.reset_preview()
        rows = [self._rows.get(tuple(item.data(Qt.ItemDataRole.UserRole)), {})
                for item in self.items.selectedItems()]
        self.detail.setPlainText(json.dumps(rows, ensure_ascii=False, indent=2)[:65536])

    def selected_scope(self):
        rows = [item.data(Qt.ItemDataRole.UserRole) for item in self.items.selectedItems()
                if item.data(Qt.ItemDataRole.UserRole)[0] != 'job']
        kinds = {row[0] for row in rows}
        if len(kinds) != 1:
            return None
        return {'kind': kinds.pop(), 'ids': [row[1] for row in rows]}

    def reset_preview(self):
        self._preview = None
        self.update_buttons()

    def update_buttons(self):
        ready = self.control.ready and self.control._pending is None and not self.control.closed
        for button in (self.refresh_button, self.process_button, self.retry_button,
                       self.rebuild_button, self.import_button, self.clear_button):
            button.setEnabled(ready)
        self.preview_button.setEnabled(ready and self.selected_scope() is not None)
        self.confirm_button.setEnabled(ready and self._preview is not None)

    def refresh(self):
        self.reset_preview()
        return self.control._submit('status', callback=self._loaded)

    def _loaded(self, document):
        if not isinstance(document, Mapping):
            raise ValueError('Memory review result was invalid.')
        state = document.get('state', document)
        if not isinstance(state, Mapping) or type(state.get('revision')) is not int:
            raise ValueError('Memory review revision was invalid.')
        self.revision = state['revision']
        self.items.blockSignals(True)
        self.items.clear()
        self._rows.clear()
        for kind, key in (('event', 'events'), ('fact', 'facts'), ('job', 'jobs')):
            rows = document.get(key, state.get(key, ()))
            if not isinstance(rows, (list, tuple)):
                continue
            for row in rows[:4096]:
                if not isinstance(row, Mapping) or type(row.get('id')) is not str:
                    continue
                identity = row['id']
                summary = row.get('text', '') if kind == 'fact' else (
                    row.get('assistantText', '') if kind == 'event' else row.get('state', ''))
                if type(summary) is not str:
                    summary = ''
                item = QListWidgetItem(f'{kind}: {identity} — {summary[:180]}')
                item.setData(Qt.ItemDataRole.UserRole, (kind, identity))
                self.items.addItem(item)
                self._rows[(kind, identity)] = dict(row)
        self.items.blockSignals(False)
        self.detail.clear()
        self.message.setText(self.control.text(
            f'Memory revision {self.revision}. Select originals or facts to review forgetting.',
            f'Revisi memori {self.revision}. Pilih percakapan asli atau fakta untuk meninjau penghapusan.'))
        self.reset_preview()

    def preview(self, clear=False):
        scope = {'kind': 'event', 'ids': []} if clear else self.selected_scope()
        if scope is None:
            return False
        self.reset_preview()
        payload = {**scope, 'clear': clear}

        def received(document):
            if (not isinstance(document, Mapping) or type(document.get('revision')) is not int
                    or document['revision'] < 0):
                raise ValueError('Memory deletion preview was invalid.')
            names = ('events', 'facts', 'episodes', 'jobs', 'vectors')
            counts = document.get('counts')
            if (not isinstance(counts, Mapping) or any(type(counts.get(name)) is not int
                    or counts[name] < 0 for name in names)):
                raise ValueError('Memory deletion scope was invalid.')
            self._preview = {**payload, 'expected_revision': document['revision']}
            summary = ', '.join(f'{name}: {value}' for name in names
                if type(value := counts.get(name)) is int and value >= 0)
            self.message.setText(self.control.text(
                f'Reviewed revision {document["revision"]}. Forgetting includes {summary or "the selected scope"}.',
                f'Revisi yang ditinjau {document["revision"]}. Penghapusan mencakup {summary or "lingkup terpilih"}.'))
            self.update_buttons()

        return self.control._submit('preview_delete', payload, received)

    def confirm_forget(self):
        if self._preview is None or self.control._pending is not None:
            return False
        payload = dict(self._preview)
        self.reset_preview()
        return self._mutate('forget', payload)

    def _mutate(self, operation, payload=None):
        self.reset_preview()

        def finished(document):
            self.message.setText(self.control.text('Memory operation completed. Refreshing…',
                                                  'Operasi memori selesai. Memuat ulang…'))
            self.refresh()

        return self.control._submit(operation, payload, finished)

    def import_selected(self):
        if not self.control.ready or self.control._pending is not None:
            return False
        path, _ = QFileDialog.getOpenFileName(self, self.control.text(
            'Select legacy memory JSON to validate and back up',
            'Pilih JSON memori lama untuk divalidasi dan dicadangkan'), '', 'JSON (*.json)')
        if not path:
            return False
        return self._mutate('import', {'path': path, 'expected_revision': self.revision})
