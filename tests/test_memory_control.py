"""Native opt-in, review and cleanup ownership with deterministic runtime futures."""

from concurrent.futures import Future
from threading import get_ident
from types import SimpleNamespace
import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QCheckBox, QWidget

from amika.ui.memory_control import MemoryControl, _runtime
from amika.ui.probe_cleanup import dispose_probe_roots


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class Error(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__('private-provider-description-and-key')


class Runtime:
    def __init__(self):
        self.requests = []
        self.ready = self.halted = False
        self.retained_owners = []
        self.invalidations = 0
        self.close_calls = []
        self.shutdown_calls = []
        self.stopped = False

    def submit(self, operation, payload):
        future = Future()
        self.requests.append((operation, dict(payload), future))
        return future

    def complete(self, value=None, error=None):
        future = self.requests[-1][2]
        if error is not None:
            future.set_exception(error)
        else:
            if self.requests[-1][0] in ('open', 'recover_locks'):
                self.ready = True
            future.set_result(value)

    def invalidate(self):
        self.invalidations += 1

    def close(self, timeout=0):
        self.close_calls.append(timeout)
        return self.stopped

    def shutdown(self, timeout=3):
        self.shutdown_calls.append(timeout)
        return self.stopped


def test_managed_option_requires_trusted_selected_device_and_preserves_manual_provider(monkeypatch, tmp_path):
    from amika.memory import runtime
    from amika.setup import engine_install, engine_manifest, engine_store

    launches = []
    plan = SimpleNamespace(variant='cpu')
    manifest = SimpleNamespace(contracts=(SimpleNamespace(engine='bge', variant='cpu'),))
    paths = SimpleNamespace(root=tmp_path)
    cancelled = object()

    class Store:
        def __init__(self, root):
            assert root == tmp_path

        def selected_plan(self, engine, **kwargs):
            assert engine == 'bge' and kwargs == {'manifest': manifest, 'cancel': cancelled}
            return plan

    class Installer:
        def __init__(self, store):
            assert isinstance(store, Store)

        def start_bge_installation(self, selected, **kwargs):
            launches.append(selected)
            assert kwargs == {'manifest': manifest, 'cancel': cancelled}
            return self

    monkeypatch.setattr(runtime, 'MemoryRuntime', lambda *_args, managed_bge_factory: managed_bge_factory)
    monkeypatch.setattr(engine_manifest, 'load_default_manifest', lambda: manifest)
    monkeypatch.setattr(engine_store, 'EngineInstallStore', Store)
    monkeypatch.setattr(engine_install, 'EngineInstaller', Installer)

    assert _runtime(paths, None, {}) is None
    assert _runtime(paths, None, {'memory': {'managedEmbedding': True},
        'slots': {'memoryEmbedding': {'profile': 'manual', 'model': 'bge-m3-d768'}}}) is None
    cuda = _runtime(paths, None, {'memory': {'managedEmbedding': True, 'embeddingDevice': 'cuda'}})
    assert cuda(cancelled) is None
    cpu = _runtime(paths, None, {'memory': {'managedEmbedding': True, 'embeddingDevice': 'cpu'}})
    assert not launches and isinstance(cpu(cancelled), Installer) and launches == [plan]


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['native-memory-controls'])


@pytest.fixture
def control(app, tmp_path):
    gui_thread, destroyed = get_ident(), []
    window = QWidget()
    window.language = 'en'
    window.paths = tmp_path
    window._service = SimpleNamespace(registry_factory=lambda: None)
    window.voice_checkbox = QCheckBox(window)
    owners = []

    def factory(paths, registry):
        assert paths == tmp_path and registry is window._service.registry_factory
        runtime = Runtime()
        owners.append(runtime)
        return runtime

    value = MemoryControl(window, runtime_factory=factory)
    for widget in (value.checkbox, value.button, value.recover_button, value.status):
        widget.setParent(window)
    window.destroyed.connect(lambda *_: destroyed.append(('window', get_ident())))
    window.voice_checkbox.destroyed.connect(lambda *_: destroyed.append(('voice', get_ident())))
    yield value, owners
    for runtime in owners:
        runtime.stopped = True
        runtime.halted = False
        runtime.retained_owners.clear()
        for _, _, future in runtime.requests:
            if not future.done():
                future.cancel()
    # The fixture's inert backend has now supplied its explicit stop proof.
    value.retained_owners.clear()
    value.halted = False
    clean = value.shutdown()
    assert dispose_probe_roots((window,), cleanup_confirmed=clean, application=app)
    assert {name for name, _ in destroyed} == {'window', 'voice'}
    assert all(thread == gui_thread for _, thread in destroyed)


def enable(control):
    value, owners = control
    value.checkbox.setChecked(True)
    runtime = owners[-1]
    runtime.complete({'revision': 3})
    value.tick()
    assert value.ready
    return value, runtime


def review(control):
    value, runtime = enable(control)
    dialog = value.show_dialog()
    runtime.complete({'revision': 3,
        'events': [{'id': 'original', 'userText': 'My favorite game is Celeste.',
                    'assistantText': 'That is a thoughtful game.', 'origin': 'conversation'}],
        'facts': [{'id': 'fact_preference', 'text': 'user: favorite_game Celeste', 'sourceIds': ['original']}],
        'jobs': [{'id': 'job_extract', 'state': 'failed'}]})
    value.tick()
    return value, runtime, dialog


def counts(**changes):
    return {'events': 1, 'facts': 1, 'episodes': 0, 'jobs': 1, 'vectors': 2, **changes}


def test_opening_chat_memory_controls_reads_nothing_and_voice_is_independent(control):
    value, owners = control
    value.tick()
    assert owners == [] and value.runtime is None
    assert not value.checkbox.isChecked() and not value.button.isEnabled()
    assert not value.recover_button.isEnabled() and value.recover_button.isHidden()
    assert not value.recover_storage() and owners == []
    assert not value.window.voice_checkbox.isChecked()
    value.checkbox.setChecked(True)
    runtime = owners[0]
    assert runtime.requests[0][:2] == ('open', {})
    assert value.busy and not value.ready and not value.button.isEnabled()
    runtime.complete({'revision': 0})
    value.tick()
    assert value.ready and value.button.isEnabled() and not value.busy
    assert not value.window.voice_checkbox.isChecked()


def test_disable_retires_pending_open_before_reenable_and_late_result_cannot_restore_context(control):
    value, owners = control
    value.checkbox.setChecked(True)
    runtime = owners[0]
    value.checkbox.setChecked(False)
    assert runtime.invalidations == 1 and value.runtime is None
    assert value.busy and not value.checkbox.isEnabled()
    value.checkbox.setChecked(True)
    assert not value.checkbox.isChecked() and len(owners) == 1
    runtime.complete({'revision': 3})
    value.tick()
    assert not value.ready and value.busy and not value.checkbox.isChecked()
    assert runtime in value._retiring
    runtime.stopped = True
    value.tick()
    assert value.settled and value.checkbox.isEnabled()
    value.checkbox.setChecked(True)
    assert len(owners) == 2 and owners[-1] is value.runtime


def test_failed_cleanup_retains_runtime_and_real_owner_without_exposing_vendor_data(control):
    value, runtime = enable(control)
    owner = object()
    runtime.retained_owners.append(owner)
    runtime.halted = True
    value.tick()
    assert runtime.invalidations == 1
    assert value.halted and not value.ready and not value.checkbox.isChecked()
    assert owner in value.retained_owners and runtime in value.retained_owners
    value.close()
    runtime.stopped = True
    value.tick()
    assert value.busy and runtime in value._retiring and not value.shutdown(timeout=0)
    assert 'private-provider' not in value.status.text()


@pytest.mark.parametrize('code', ['CONFLICT', 'REVISION_CONFLICT'])
def test_reviewed_delete_preserves_preview_revision_and_rejects_changed_storage(control, code):
    value, runtime, dialog = review(control)
    assert dialog.items.count() == 3
    dialog.items.item(0).setSelected(True)
    assert 'My favorite game is Celeste.' in dialog.detail.toPlainText()
    assert dialog.preview(False)
    assert runtime.requests[-1][:2] == ('preview_delete', {'ids': ['original'], 'kind': 'event', 'clear': False})
    runtime.complete({'revision': 3, 'counts': counts()})
    value.tick()
    assert dialog.confirm_button.isEnabled()
    assert 'vectors: 2' in dialog.message.text()
    assert dialog.confirm_forget()
    assert runtime.invalidations == 1
    assert runtime.requests[-1][:2] == ('forget',
        {'ids': ['original'], 'kind': 'event', 'clear': False, 'expected_revision': 3})
    runtime.complete(error=Error(code))
    value.tick()
    assert not dialog.confirm_button.isEnabled() and dialog._preview is None
    assert 'Memory changed' in dialog.message.text()
    assert 'private-provider' not in dialog.message.text()


def test_changing_selection_cancels_reviewed_delete_and_clear_requires_its_own_preview(control):
    value, runtime, dialog = review(control)
    dialog.items.item(0).setSelected(True)
    dialog.preview(False)
    runtime.complete({'revision': 3, 'counts': counts()})
    value.tick()
    dialog.items.item(1).setSelected(True)
    assert not dialog.confirm_forget() and not dialog.confirm_button.isEnabled()
    assert not dialog.preview_button.isEnabled() and not dialog.preview(False)
    assert dialog.preview(True)
    assert runtime.requests[-1][:2] == ('preview_delete', {'ids': [], 'kind': 'event', 'clear': True})
    runtime.complete({'revision': 4, 'counts': counts(events=4, facts=6, jobs=8)})
    value.tick()
    assert dialog.confirm_forget()
    assert runtime.requests[-1][1] == {'ids': [], 'kind': 'event', 'clear': True, 'expected_revision': 4}


def test_fact_review_uses_fact_kind_and_does_not_send_fact_ids_as_originals(control):
    value, runtime, dialog = review(control)
    dialog.items.item(1).setSelected(True)
    assert dialog.preview(False)
    assert runtime.requests[-1][:2] == ('preview_delete',
        {'ids': ['fact_preference'], 'kind': 'fact', 'clear': False})
    runtime.complete({'revision': 3, 'counts': counts()})
    value.tick()
    assert dialog.confirm_forget()
    assert runtime.requests[-1][1] == {'ids': ['fact_preference'], 'kind': 'fact',
        'clear': False, 'expected_revision': 3}


@pytest.mark.parametrize('document', [
    {'revision': True, 'counts': counts()},
    {'revision': -1, 'counts': counts()},
    {'revision': 3, 'counts': {'events': 1}},
    {'revision': 3, 'counts': counts(vectors=-1)},
])
def test_invalid_preview_cannot_authorize_memory_deletion(control, document):
    value, runtime, dialog = review(control)
    dialog.items.item(0).setSelected(True)
    dialog.preview(False)
    runtime.complete(document)
    value.tick()
    assert not dialog.confirm_forget() and dialog._preview is None
    assert not any(operation == 'forget' for operation, _, _ in runtime.requests)


def test_import_selection_is_explicit_and_passed_only_to_async_validation(control, monkeypatch, tmp_path):
    value, runtime, dialog = review(control)
    selected = tmp_path / 'user-selected-legacy.json'
    selected.write_text('{"profile":{"facts":["Legacy only"]}}', encoding='utf-8')
    paths = iter(['', str(selected)])
    monkeypatch.setattr('amika.ui.memory_control.QFileDialog.getOpenFileName', lambda *args: (next(paths), 'JSON'))
    previous = len(runtime.requests)
    assert not dialog.import_selected() and len(runtime.requests) == previous
    assert dialog.import_selected()
    assert runtime.requests[-1][:2] == ('import', {'path': str(selected), 'expected_revision': 3})
    assert value.busy
    assert selected.read_text(encoding='utf-8').startswith('{"profile"')
    runtime.complete(error=Error('LEGACY_MEMORY_CORRUPT'))
    value.tick()
    assert 'could not be validated' in dialog.message.text()
    assert 'private-provider' not in dialog.message.text()


def test_retry_targets_only_selected_jobs_and_views_are_plain_text(control):
    value, runtime, dialog = review(control)
    dialog.items.item(0).setSelected(True)
    dialog.items.item(2).setSelected(True)
    dialog.retry_button.click()
    assert runtime.requests[-1][:2] == ('retry', {'ids': ['job_extract']})
    runtime.complete({'revision': 4})
    value.tick()
    assert runtime.requests[-1][0] == 'status'
    runtime.complete({'revision': 4, 'events': [{'id': 'safe_original', 'assistantText': '<b>Literal dialogue</b>'}],
                      'facts': [], 'jobs': []})
    value.tick()
    dialog.items.item(0).setSelected(True)
    assert '<b>Literal dialogue</b>' in dialog.detail.toPlainText()
    assert dialog.detail.isReadOnly() and dialog.message.textFormat() == Qt.TextFormat.PlainText


def test_shutdown_keeps_blocked_owner_and_only_releases_after_confirmed_stop(control):
    value, runtime = enable(control)
    assert not value.shutdown(timeout=0)
    assert value.closed and runtime in value._retiring
    assert runtime.close_calls and all(timeout == 0 for timeout in runtime.close_calls)
    assert runtime.shutdown_calls == [0]
    runtime.stopped = True
    value.tick()
    assert value.settled and not value._retiring


@pytest.mark.parametrize('code', ['LOCK_BUSY', 'LOCK_UNKNOWN'])
def test_initial_failed_open_exposes_explicit_checked_storage_recovery(control, code):
    value, owners = control
    value.checkbox.setChecked(True)
    runtime = owners[0]
    runtime.complete(error=Error(code))
    value.tick()
    assert not value.ready and not value.button.isEnabled()
    assert value.runtime is runtime and value.checkbox.isChecked()
    assert value.can_recover and value.recover_button.isEnabled()
    assert not value.recover_button.isHidden()
    assert 'private-provider' not in value.status.text()
    value.recover_button.click()
    assert runtime.requests[-1][:2] == ('recover_locks', {})
    assert len(owners) == 1 and value.busy and not value.recover_button.isEnabled()
    runtime.complete({'ready': True, 'revision': 0, 'recovered': True})
    value.tick()
    assert value.ready and value.button.isEnabled() and not value.busy
    assert not value.can_recover and value.recover_button.isHidden()
    assert runtime.invalidations == 0
    assert [operation for operation, _, _ in runtime.requests] == ['open', 'recover_locks']


@pytest.mark.parametrize('code', ['LOCK_BUSY', 'LOCK_UNKNOWN'])
def test_live_or_unknown_lock_recovery_failure_keeps_memory_unopened_and_does_not_retry(control, code):
    value, owners = control
    value.checkbox.setChecked(True)
    runtime = owners[0]
    runtime.complete(error=Error(code))
    value.tick()
    assert value.recover_storage()
    runtime.complete(error=Error(code))
    value.tick()
    assert not value.ready and not value.button.isEnabled()
    assert value.runtime is runtime and len(owners) == 1
    assert value.can_recover and value.recover_button.isEnabled()
    assert runtime.invalidations == 0 and not runtime.close_calls
    assert [operation for operation, _, _ in runtime.requests] == ['open', 'recover_locks']
    value.tick()
    assert len(runtime.requests) == 2
    assert 'private-provider' not in value.status.text()


def test_storage_recovery_cannot_replace_native_cleanup_or_reopen_disabled_memory(control):
    value, owners = control
    value.checkbox.setChecked(True)
    runtime = owners[0]
    runtime.complete(error=Error('LOCK_BUSY'))
    value.tick()
    value.checkbox.setChecked(False)
    assert value.runtime is None and runtime in value._retiring
    assert not value.can_recover and not value.recover_storage()
    assert value.recover_button.isHidden() and value.busy
    assert len(owners) == 1 and len(runtime.requests) == 1
    runtime.halted = True
    value.tick()
    assert value.halted and not value.recover_storage()
    assert not value.recover_button.isEnabled() and runtime in value.retained_owners
