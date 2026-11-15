"""Avatar draft admission and durable notifications with controlled workers."""

from copy import deepcopy

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

from amika.core.paths import AppPaths
from amika.ui.settings_window import SettingsWindow
from test_settings_wizard import ManualRuntime, snapshot
from test_setup_avatar_settings import ManualAvatarRuntime, avatar_snapshot


@pytest.fixture
def editor(tmp_path):
    app = QApplication.instance() or QApplication(['avatar-settings-editor-tests'])
    window = SettingsWindow(AppPaths(tmp_path), runtime_factory=ManualRuntime,
                            avatar_runtime_factory=ManualAvatarRuntime)
    window.runtime.complete(snapshot())
    window.tick()
    window.avatar_runtime.complete(avatar_snapshot(tmp_path))
    window.tabs.setCurrentIndex(window._steps.index('avatar'))
    yield window
    for _, _, future in window.runtime.calls:
        if not future.done():
            future.set_result(snapshot())
    if window.avatar_runtime.busy:
        window.avatar_runtime.complete(avatar_snapshot(tmp_path))
    window.runtime.clean = window.avatar_runtime.clean = True
    assert window.shutdown(0)
    window.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_avatar_initial_load_is_independent_from_public_settings(editor):
    assert editor._avatar_ready and editor.avatar_form.backend.currentData() == 'legacy'
    assert editor._versions['voice'] == 0
    assert editor.avatar_runtime.calls[0][0] == 'load'
    assert editor.test_button.text() == 'Validate selected avatar'
    assert editor.test_slot.count() == 0


def test_avatar_save_preserves_dirty_provider_form_and_uses_pair_token(editor):
    voice = editor.forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    revision, public = voice.revision, deepcopy(editor.document)
    editor.avatar_form.model_path.setText(str(editor.paths.root / 'selected.model3.json'))
    assert editor.save_selected()
    operation, payload, _ = editor.avatar_runtime.calls[-1]
    assert operation == 'save' and payload['expected'] == 'a' * 64
    assert payload['model_path'].endswith('selected.model3.json')
    editor.avatar_runtime.complete(avatar_snapshot(editor.paths.root, avatar=payload['model_path'], revision='b' * 64))
    assert editor.document == public and voice.dirty and voice.revision == revision
    assert editor._versions['voice'] == 0 and editor._avatar_version == 'b' * 64
    assert not editor.avatar_form.dirty


def test_newer_avatar_draft_survives_submitted_save(editor):
    form = editor.avatar_form
    form.model_path.setText(str(editor.paths.root / 'first.model3.json'))
    assert editor.save_selected()
    form.model_path.setText(str(editor.paths.root / 'second.model3.json'))
    editor.avatar_runtime.complete(avatar_snapshot(editor.paths.root,
        avatar=str(editor.paths.root / 'first.model3.json'), revision='b' * 64))
    assert form.dirty and form.model_path.text().endswith('second.model3.json')
    assert editor._avatar_version == 'a' * 64
    assert 'Newer drafts' in editor.status.text()


def test_conflict_preserves_avatar_draft_until_selected_reload(editor):
    editor.avatar_form.model_path.setText(str(editor.paths.root / 'draft.model3.json'))
    assert editor.save_selected()
    editor.avatar_runtime.complete(None, status='failed', code='CONFLICT')
    assert editor.avatar_form.dirty and 'changed' in editor.status.text()
    voice = editor.forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    assert editor.reload_selected()
    editor.avatar_runtime.complete(avatar_snapshot(editor.paths.root,
        avatar=str(editor.paths.root / 'external.model3.json'), revision='c' * 64))
    assert not editor.avatar_form.dirty and voice.dirty
    assert editor._avatar_version == 'c' * 64


@pytest.mark.parametrize('operation', ('discover', 'import', 'validate'))
def test_edited_avatar_fences_late_worker_results(editor, operation):
    source = str(editor.paths.root / 'source')
    form = editor.avatar_form
    form.source_path.setText(source)
    if operation == 'discover':
        assert editor.discover_avatar(source)
        result = dict(source=source, kind='folder', candidates=['fixture.model3.json'])
    elif operation == 'import':
        assert editor.import_avatar(source, 'fixture.model3.json')
        result = dict(model_path=str(editor.paths.root / 'copied.model3.json'), import_id='a' * 32,
                      file_count=3, total_bytes=100, receipt_sha256='b' * 64)
    else:
        form.model_path.setText(str(editor.paths.root / 'fixture.model3.json'))
        assert editor.validate_avatar()
        result = dict(renderer={'backend': 'legacy'})
    form.model_path.setText(str(editor.paths.root / 'newer.model3.json'))
    editor.avatar_runtime.complete(result)
    assert form.model_path.text().endswith('newer.model3.json')
    assert editor.avatar_runtime.cancel_calls >= 1
    assert 'passed validation' not in editor.status.text()


def test_import_updates_draft_without_saving_selection(editor):
    source = str(editor.paths.root / 'source')
    editor.avatar_form.source_path.setText(source)
    assert editor.import_avatar(source, 'fixture.model3.json')
    editor.avatar_runtime.complete(dict(model_path=str(editor.paths.root / 'managed.model3.json'),
        import_id='a' * 32, file_count=3, total_bytes=100, receipt_sha256='b' * 64))
    assert editor.avatar_form.dirty and editor._avatar_snapshot['avatar_path'] == ''
    assert [call[0] for call in editor.avatar_runtime.calls] == ['load', 'import']
    assert 'Save this draft' in editor.status.text()


def test_closed_timed_out_save_emits_durable_pair_once_without_replay(editor):
    accepted = []
    editor.avatar_saved.connect(accepted.append)
    editor.avatar_form.model_path.setText(str(editor.paths.root / 'selected.model3.json'))
    assert editor.save_selected()
    request_id = editor.avatar_runtime.calls[-1][2]
    editor.avatar_runtime.complete(status='timeout', code='TIMEOUT')
    assert editor.busy and not editor.save_button.isEnabled()
    editor.close()
    assert not editor.shutdown(0)
    committed = avatar_snapshot(editor.paths.root, avatar=str(editor.paths.root / 'selected.model3.json'),
                                revision='b' * 64)
    editor.avatar_runtime.complete(committed, request_id=request_id)
    editor.avatar_runtime.complete(committed, request_id=request_id)
    assert accepted == [committed] and editor.shutdown(0)
    assert [call[0] for call in editor.avatar_runtime.calls] == ['load', 'save']


def test_language_change_preserves_avatar_draft_and_token(editor):
    editor.avatar_form.model_path.setText(str(editor.paths.root / 'draft.model3.json'))
    revision = editor.avatar_form.revision
    editor.set_language('id')
    assert editor.avatar_form.dirty and editor.avatar_form.revision == revision
    assert editor._avatar_version == 'a' * 64
    assert editor.test_button.text() == 'Validasi avatar terpilih'


def test_recovery_is_available_for_retained_cleanup_without_replaying_import(editor):
    owner = object()
    editor.avatar_runtime.retained_owners.append(owner)
    editor.avatar_runtime.busy = True
    editor.avatar_runtime.work_pending = False
    editor.tick()
    assert not editor.save_button.isEnabled() and editor.retry_button.isEnabled()
    assert editor.retry_cleanup()
    assert editor.avatar_runtime.calls[-1][0] == 'recover'
    editor.avatar_runtime.retained_owners.clear()
    editor.avatar_runtime.complete(avatar_snapshot(editor.paths.root))
    assert editor.save_button.isEnabled()
    assert [call[0] for call in editor.avatar_runtime.calls] == ['load', 'recover']
