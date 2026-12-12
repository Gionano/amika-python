"""Paired avatar settings and explicit imports with controlled worker events."""

from copy import deepcopy
from concurrent.futures import Future
from uuid import uuid4
from types import SimpleNamespace
import time

import pytest
from PySide6.QtCore import QObject, Signal, QEvent
from PySide6.QtWidgets import QApplication

from amika.core.paths import AppPaths
from amika.settings.schema import empty_settings
from amika.ui.setup_window import SetupWindow


class ManualAvatarRuntime(QObject):
    event = Signal(object)

    def __init__(self, parent=None, *, root, **kwargs):
        super().__init__(parent)
        self.root = root
        self.calls = []
        self.busy = self.closed = False
        self.work_pending = False
        self.clean = True
        self.pending_save = None
        self.cancel_calls = 0
        self.shutdown_calls = []
        self.retained_owners = []

    def submit(self, operation, **payload):
        request_id = str(uuid4())
        self.calls.append((operation, deepcopy(payload), request_id))
        self.busy = True
        self.work_pending = True
        if operation == 'save':
            self.pending_save = request_id
        return request_id

    def complete(self, snapshot=None, status='ok', code='OK', *, request_id=None):
        operation, _, last = next((item for item in self.calls if item[2] == request_id), self.calls[-1])
        request_id = request_id or last
        if status != 'timeout':
            self.work_pending = False
            self.busy = bool(self.retained_owners)
            if self.pending_save == request_id:
                self.pending_save = None
        self.event.emit(dict(request_id=request_id, operation=operation, status=status,
                             value=deepcopy(snapshot), code=code))

    def tick(self):
        pass

    def cancel(self):
        self.cancel_calls += 1
        return self.pending_save is None

    def shutdown(self, timeout=0):
        self.closed = True
        self.shutdown_calls.append(timeout)
        return self.clean and not self.busy


def avatar_snapshot(root, *, avatar='', renderer=None, revision='a' * 64, completed=()):
    return dict(avatar_path=avatar, renderer=renderer or {'backend': 'legacy'}, revision=revision,
                progress=dict(schemaVersion=1, language='id', avatarPath=avatar,
                              completedSteps=list(completed)))


class ManualSettingsRuntime:
    def __init__(self, paths):
        self.calls = []
        self.halted = False

    def submit(self, operation, payload=None):
        future = Future()
        self.calls.append((operation, payload, future))
        return future

    def cancel_test(self):
        pass

    def close(self, timeout=0):
        return all(future.done() for _, _, future in self.calls)

    def shutdown(self, timeout=0):
        return self.close()


@pytest.fixture(scope='module')
def qt_app():
    return QApplication.instance() or QApplication(['paired-setup-avatar-tests'])


@pytest.fixture
def create_setup(tmp_path, qt_app):
    owners = []

    def create(*, loaded=True, pair=None, generic_progress=None, **options):
        paths = AppPaths(tmp_path / str(len(owners))).ensure()
        window = SetupWindow(paths, runtime_factory=ManualSettingsRuntime,
                             avatar_runtime_factory=ManualAvatarRuntime, **options)
        owners.append(window)
        state = dict(schemaVersion=1, language='id', avatarPath='', completedSteps=[])
        state.update(generic_progress or {})
        settings = dict(document=empty_settings(), progress=state,
                        remaining=tuple(step for step in window._setup_steps() if step not in state['completedSteps']))
        window.settings_runtime.calls[-1][2].set_result(settings)
        window._poll_settings()
        if loaded:
            window.avatar_settings_runtime.complete(pair or avatar_snapshot(paths.root))
        return window

    yield create
    for window in owners:
        window.close()
        runtime = window.avatar_settings_runtime
        runtime.retained_owners.clear()
        runtime.clean = True
        if runtime.work_pending:
            op, payload, _ = runtime.calls[-1]
            value = avatar_snapshot(window.paths.root, avatar=payload.get('model_path', ''))
            runtime.complete(value)
        for _, _, future in window.settings_runtime.calls:
            if not future.done():
                future.set_result({})
        assert window.shutdown_avatar_loading(0)
        window.deleteLater()
    qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.parametrize('target', ['warning', 'page_title'])
def test_setup_text_contrast_with_dark_system_palette(create_setup, qt_app, target):
    from PySide6.QtGui import QColor, QPalette
    from PySide6.QtWidgets import QLabel, QMessageBox

    def luminance(color):
        rgb = (color.redF(), color.greenF(), color.blueF())
        linear = (v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb)
        return sum(v * weight for v, weight in zip(linear, (0.2126, 0.7152, 0.0722)))

    original = qt_app.palette()
    dark = QPalette(original)
    for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base):
        dark.setColor(role, QColor('#2d2d2d'))
    dark.setColor(QPalette.ColorRole.WindowText, QColor('white'))
    qt_app.setPalette(dark)
    try:
        window = create_setup()
        if target == 'warning':
            surface = QMessageBox(window._avatar_page)
            surface.setIcon(QMessageBox.Icon.Warning)
            surface.setText('Choose an accessible local model and its assets.')
            text = surface.text()
        else:
            surface = window
            surface.show()
            text = window.currentPage().title()
        image = surface.grab().toImage().scaled(surface.size())
        label = next(child for child in surface.findChildren(QLabel)
                     if child.text() == text and child.isVisibleTo(surface))
        background = image.pixelColor(label.mapTo(surface, label.rect().topRight()))
        foreground = label.palette().color(label.foregroundRole())
        low, high = sorted((luminance(foreground), luminance(background)))
        assert (high + 0.05) / (low + 0.05) >= 4.5, (foreground.name(), background.name())
    finally:
        qt_app.setPalette(original)


def test_initial_avatar_read_waits_for_provider_settings_and_reads_one_pair(tmp_path, qt_app):
    window = SetupWindow(AppPaths(tmp_path), runtime_factory=ManualSettingsRuntime,
                         avatar_runtime_factory=ManualAvatarRuntime)
    assert window.avatar_settings_runtime.calls == []
    assert window.renderer_preferences is None and window.avatar_path.text() == ''
    window.settings_runtime.calls[-1][2].set_result(dict(document=empty_settings(),
        progress=dict(schemaVersion=1, language='id', avatarPath='C:/wrong/mixed.model3.json', completedSteps=[]),
        remaining=window._setup_steps()))
    window._poll_settings()
    assert [op for op, _, _ in window.avatar_settings_runtime.calls] == ['load']
    assert window.avatar_path.text() == ''
    paired = avatar_snapshot(tmp_path, avatar=str(tmp_path / 'paired.model3.json'))
    window.avatar_settings_runtime.complete(paired)
    assert window.avatar_path.text() == paired['avatar_path']
    window.close()
    assert window.shutdown_avatar_loading(0)
    window.deleteLater()
    qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_save_submits_single_paired_compare_and_swap(create_setup):
    window = create_setup()
    path = str(window.paths.root / 'selected.model3.json')
    window.avatar_path.setText(path)
    assert window._save_avatar() is False
    operation, payload, _ = window.avatar_settings_runtime.calls[-1]
    assert operation == 'save' and payload == dict(model_path=path, renderer={'backend': 'legacy'}, expected='a' * 64)
    assert [op for op, _, _ in window.avatar_settings_runtime.calls] == ['load', 'save']
    assert window.avatar_session is None and window.playback_player.worker is None


def test_setup_software_renderer_round_trip_through_avatar_save(create_setup):
    window = create_setup()
    path = str(window.paths.root / 'Witch.model3.json')
    software = {'backend': 'legacy', 'graphics': 'software'}
    window.avatar_path.setText(path)
    window.renderer_choice.setCurrentIndex(window.renderer_choice.findData('software'))
    assert not window.core_dll.isEnabled()
    assert window._save_avatar() is False
    operation, payload, _ = window.avatar_settings_runtime.calls[-1]
    assert operation == 'save' and payload['renderer'] == software
    saved = avatar_snapshot(window.paths.root, avatar=path, renderer=software, revision='b' * 64)
    window.avatar_settings_runtime.complete(saved)
    reopened = create_setup(pair=saved)
    assert reopened.renderer_choice.currentData() == 'software'
    assert reopened._renderer_draft() == software


def test_editor_notice_rereads_current_pair_and_preserves_dirty_compare_token(create_setup):
    window = create_setup()
    window.avatar_path.setText(str(window.paths.root / 'draft.model3.json'))
    stale = avatar_snapshot(window.paths.root, avatar='C:/delayed/old.model3.json', revision='b' * 64)
    window._avatar_editor_saved(stale)
    assert window.avatar_settings_runtime.calls[-1][0] == 'load'
    assert window._avatar_snapshot['revision'] == 'a' * 64
    current = avatar_snapshot(window.paths.root, avatar=str(window.paths.root / 'current.model3.json'), revision='c' * 64)
    window.avatar_settings_runtime.complete(current)
    assert window.avatar_path.text().endswith('draft.model3.json') and window._avatar_expected == 'a' * 64
    assert window._avatar_snapshot['revision'] == 'c' * 64


def test_delayed_editor_notice_after_newer_save_cannot_replace_pair_from_notification(create_setup):
    window = create_setup()
    path = str(window.paths.root / 'new.model3.json')
    window.avatar_path.setText(path)
    window._save_avatar()
    saved = avatar_snapshot(window.paths.root, avatar=path, revision='c' * 64, completed=('avatar',))
    window.avatar_settings_runtime.complete(saved)
    stale = avatar_snapshot(window.paths.root, avatar='C:/old/model.model3.json', revision='b' * 64)
    window._avatar_editor_saved(stale)
    assert window.avatar_path.text() == path and window._avatar_snapshot['revision'] == 'c' * 64
    window.avatar_settings_runtime.complete(saved)
    assert window.avatar_path.text() == path and window._avatar_expected == 'c' * 64


def test_editor_refresh_waits_for_admitted_save_without_replaying_it(create_setup):
    window = create_setup()
    path = str(window.paths.root / 'selected.model3.json')
    window.avatar_path.setText(path)
    window._save_avatar()
    request_id = window.avatar_settings_runtime.pending_save
    window._avatar_editor_saved(avatar_snapshot(window.paths.root, revision='b' * 64))
    assert [op for op, _, _ in window.avatar_settings_runtime.calls] == ['load', 'save']
    window.avatar_settings_runtime.complete(avatar_snapshot(window.paths.root, avatar=path, revision='c' * 64), request_id=request_id)
    assert [op for op, _, _ in window.avatar_settings_runtime.calls] == ['load', 'save', 'load']


def test_timed_out_closed_save_stays_owned_and_reconciles_once(create_setup):
    window = create_setup()
    path = str(window.paths.root / 'selected.model3.json')
    window.avatar_path.setText(path)
    window._save_avatar()
    runtime = window.avatar_settings_runtime
    request_id = runtime.pending_save
    runtime.complete(None, status='timeout', code='TIMEOUT', request_id=request_id)
    assert window._avatar_save is not None and runtime.pending_save == request_id
    window.reject()
    assert not window.shutdown_avatar_loading(0) and runtime.cancel_calls == 0
    saved = avatar_snapshot(window.paths.root, avatar=path, revision='b' * 64)
    runtime.complete(saved, request_id=request_id)
    assert window._avatar_snapshot == saved and window.shutdown_avatar_loading(0)
    assert len([op for op, _, _ in runtime.calls if op == 'save']) == 1


def test_retained_import_cleanup_can_recover_while_busy(create_setup):
    window = create_setup()
    runtime = window.avatar_settings_runtime
    runtime.retained_owners.append(object())
    runtime.busy = True
    runtime.work_pending = False
    window._avatar_buttons()
    assert window.avatar_recover_button.isEnabled() and not window.avatar_reload_button.isEnabled()
    assert window._recover_avatar_settings()
    assert runtime.calls[-1][0] == 'recover'
    runtime.retained_owners.clear()
    runtime.complete(avatar_snapshot(window.paths.root))
    assert not runtime.busy


@pytest.mark.parametrize(('kind', 'name'), [('folder', 'selected'), ('zip', 'selected.zip')])
def test_discovery_requires_explicit_candidate_selection_and_import_does_not_save(create_setup, kind, name):
    window = create_setup()
    source = window.paths.root / name
    window._discover_avatar_source(source.as_posix())
    window.avatar_settings_runtime.complete(dict(source=str(source), kind=kind,
        candidates=['one/a.model3.json', 'two/b.model3.json']))
    assert window.avatar_candidates.count() == 3
    assert window.avatar_candidates.currentData() is None and not window._import_avatar_candidate()
    window.avatar_candidates.setCurrentIndex(2)
    assert window._import_avatar_candidate()
    operation, payload, _ = window.avatar_settings_runtime.calls[-1]
    assert operation == 'import' and payload == dict(source=source.as_posix(), candidate='two/b.model3.json')
    imported = str(window.paths.root / 'imports' / 'model.model3.json')
    window.avatar_settings_runtime.complete(dict(model_path=imported, import_id='fixture', file_count=2,
        total_bytes=10, receipt_sha256='b' * 64))
    assert window.avatar_path.text() == imported and window._avatar_dirty
    assert window._avatar_expected == 'a' * 64 and window.avatar_session is None
    assert [op for op, _, _ in window.avatar_settings_runtime.calls] == ['load', 'discover', 'import']


def test_late_import_cannot_replace_newer_model_draft(create_setup):
    window = create_setup()
    source = str(window.paths.root / 'folder')
    window._discover_avatar_source(source)
    window.avatar_settings_runtime.complete(dict(source=source, kind='folder', candidates=['a.model3.json']))
    window.avatar_candidates.setCurrentIndex(1)
    window._import_avatar_candidate()
    draft = str(window.paths.root / 'newer.model3.json')
    window.avatar_path.setText(draft)
    window.avatar_settings_runtime.complete(dict(model_path=str(window.paths.root / 'imported.model3.json')))
    assert window.avatar_path.text() == draft


def test_provider_write_is_blocked_while_paired_avatar_work_owns_storage(create_setup):
    window = create_setup(loaded=False)
    assert window._save_language() is False and len(window.settings_runtime.calls) == 1
    window.avatar_settings_runtime.complete(avatar_snapshot(window.paths.root))
    window._save_language()
    assert len(window.settings_runtime.calls) == 2


@pytest.mark.parametrize('change', ['model', 'close'])
def test_preview_admission_cannot_load_after_edit_or_close(create_setup, monkeypatch, change):
    def forbidden(*args, **kwargs):
        raise AssertionError('Stale preview must not construct a native avatar session')
    monkeypatch.setattr('amika.ui.avatar_loader.AvatarSession', forbidden)
    window = create_setup()
    path = str(window.paths.root / 'model.model3.json')
    window.avatar_path.setText(path)
    window._test_avatar()
    operation, payload, _ = window.avatar_runtime.calls[-1]
    assert operation == 'validate' and payload['model_path'] == path and window.avatar_session is None
    if change == 'model':
        window.avatar_path.setText(str(window.paths.root / 'new.model3.json'))
    else:
        window.reject()
    window.avatar_runtime.complete(dict(model_path=path, renderer=payload['renderer'], reference_count=1,
                                        expression_count=0, motion_group_count=0))
    assert window.avatar_session is None


def test_incomplete_managed_import_preview_is_rejected_before_file_validation_or_active_replacement(
        tmp_path, qt_app, monkeypatch):
    validated = []
    monkeypatch.setattr('amika.avatar.file_worker._validate_selection_model',
                        lambda *args: validated.append(args))
    paths = AppPaths(tmp_path).ensure()
    pending = paths.root / 'avatar-imports' / ('f' * 32)
    pending.mkdir(parents=True)
    model = pending / 'model.model3.json'
    model.write_text('{"Version":3,"FileReferences":{}}', encoding='utf-8')
    window = SetupWindow(paths, runtime_factory=ManualSettingsRuntime)
    window.settings_runtime.calls[-1][2].set_result(dict(document=empty_settings(),
        progress=dict(schemaVersion=1, language='id', avatarPath='', completedSteps=[]),
        remaining=window._setup_steps()))
    window._poll_settings()

    def until(predicate):
        deadline = time.monotonic() + 5
        while not predicate():
            qt_app.processEvents()
            window._poll_settings()
            assert time.monotonic() < deadline, window.renderer_status.text()
            time.sleep(.002)

    until(lambda: window._avatar_pair_ready and not window.avatar_runtime.busy)
    active = object()
    loaded = []
    session = SimpleNamespace(window=active, loader=SimpleNamespace(cancel=lambda: None),
        load=loaded.append, set_renderer_selection=lambda value: None,
        close=lambda: None, shutdown=lambda timeout: True)
    window.avatar_session = session
    try:
        window.avatar_path.setText(str(model))
        window._test_avatar()
        until(lambda: not window.avatar_runtime.busy)
        assert window.avatar_session is session and session.window is active
        assert not loaded and not validated and window.avatar_status.text()
    finally:
        window.close()
        assert window.shutdown_avatar_loading(3)
        window.deleteLater()
        qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
