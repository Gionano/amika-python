"""Native setup renderer drafts at the paired persistence boundary."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from amika.ui.setup_window import _Page
from test_setup_avatar_settings import (create_setup as create_setup, qt_app as qt_app,
                                       avatar_snapshot)


def native(root):
    return dict(backend='native-core', core_dll=str(root / 'Core.dll'), core_sha256='a' * 64,
                shader_dir=str(root / 'shaders'), bank_directory=None, bank=None,
                framing=dict(profile='witch', show_wings=False, body_mode='half'))


def bank_native(root):
    from amika.avatar.bank_assets import BankFile, BankSelection, _manifest_hash, bank_selection_to_wire
    files = tuple(BankFile(name, 2, 'b' * 64) for name in ('banks.json', 'effects.json'))
    bank = BankSelection(root / 'bank', files, _manifest_hash(files))
    result = native(root)
    result.update(bank_directory=str(bank.directory), bank=bank_selection_to_wire(bank))
    return result


def test_native_pair_populates_controls_without_starting_device(create_setup):
    window = create_setup(loaded=False)
    selected = native(window.paths.root)
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, renderer=selected))
    assert window._renderer_draft() == selected and not window._avatar_dirty
    assert window.avatar_session is None and window.playback_player.worker is None
    assert window.playback_player.clock.identity is None and not window.playback_player.retired


def test_setup_exposes_only_witch_character_profile(create_setup):
    window = create_setup(loaded=False)
    assert window.avatar_profile.count() == 1
    assert window.avatar_profile.currentData() == 'witch'
    assert window.avatar_profile.currentText() == 'Witch'


def test_saved_standard_profile_requires_save_before_automatic_resume(create_setup):
    window = create_setup(loaded=False, generic_progress=dict(completedSteps=['language', 'avatar']))
    selected = native(window.paths.root)
    selected['framing']['profile'] = 'standard'
    saved = avatar_snapshot(window.paths.root, avatar=str(window.paths.root / 'Witch.model3.json'),
                            renderer=selected, completed=('language', 'avatar'))
    before = deepcopy(saved)
    window.avatar_runtime.complete(saved)
    assert window._avatar_dirty and window._renderer_dirty
    assert window._renderer_draft()['framing']['profile'] == 'witch'
    assert window._avatar_snapshot['renderer']['framing']['profile'] == 'standard'
    assert not window._resume_avatar_pending
    assert [operation for operation, _, _ in window.avatar_runtime.calls] == ['load']
    assert window._avatar_expected == saved['revision'] and saved == before
    assert window._save_avatar() is False
    operation, payload, _ = window.avatar_runtime.calls[-1]
    assert operation == 'save' and payload['renderer']['framing']['profile'] == 'witch'


def test_late_initial_pair_does_not_replace_edited_renderer(create_setup):
    window = create_setup(loaded=False)
    window.renderer_choice.setCurrentIndex(1)
    window.core_dll.setText(str(window.paths.root / 'explicit.dll'))
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, renderer=native(window.paths.root)))
    assert window.core_dll.text().endswith('explicit.dll')
    assert window._avatar_dirty and window._avatar_expected == 'a' * 64


def test_initial_pair_failure_requires_recovery_before_save_or_test(create_setup):
    window = create_setup(loaded=False)
    window.avatar_path.setText(str(window.paths.root / 'model.model3.json'))
    assert window._save_avatar() is False
    window._test_avatar()
    assert window.avatar_session is None and not window.inspect_button.isEnabled()
    window.avatar_runtime.complete(None, status='failed', code='RECOVERY_REQUIRED')
    window.renderer_choice.activated.emit(0)
    assert not window._avatar_pair_ready and window._save_avatar() is False
    assert window._recover_avatar_settings()
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root))
    assert window._avatar_pair_ready and window.inspect_button.isEnabled()


def test_explicit_cli_selection_still_learns_paired_revision(create_setup):
    window = create_setup(loaded=False)
    selected = native(window.paths.root)
    # Constructing another fixture supplies the explicit selection before any load.
    explicit = create_setup(renderer_selection=selected)
    assert explicit._renderer_draft() == selected and explicit._avatar_dirty
    assert explicit._avatar_expected == 'a' * 64 and explicit._avatar_pair_ready


def test_bank_manifest_is_preserved_until_explicit_refresh(create_setup, monkeypatch):
    window = create_setup(loaded=False)
    selected = bank_native(window.paths.root)
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, renderer=selected))
    window.show_wings.setChecked(True)
    assert window._renderer_draft()['bank'] == selected['bank']
    monkeypatch.setattr('amika.ui.setup_window.QFileDialog.getExistingDirectory',
                        lambda *args: selected['bank_directory'])
    window._choose_renderer_folder(window.bank_directory)
    assert window._renderer_draft()['bank'] is None and window._avatar_expected == 'a' * 64


def test_native_bank_validation_and_pair_save_have_one_worker_request(create_setup):
    window = create_setup(loaded=False)
    selected = bank_native(window.paths.root)
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, renderer=selected))
    path = str(window.paths.root / 'witch.model3.json')
    window.avatar_path.setText(path)
    window._save_avatar()
    operation, payload, _ = window.avatar_runtime.calls[-1]
    assert operation == 'save' and payload['renderer'] == selected
    assert payload['model_path'] == path and payload['expected'] == 'a' * 64
    assert [op for op, _, _ in window.avatar_runtime.calls] == ['load', 'save']


def test_invalid_renderer_draft_never_submits_or_retires_active_avatar(create_setup):
    window = create_setup()
    active = object()
    window.avatar_session = SimpleNamespace(window=active, loader=SimpleNamespace(cancel=lambda: None),
                                           close=lambda: None, shutdown=lambda timeout: True)
    window.avatar_path.setText(str(window.paths.root / 'model.model3.json'))
    window.renderer_choice.setCurrentIndex(1)
    with pytest.raises(ValueError):
        window._save_avatar()
    assert [op for op, _, _ in window.avatar_runtime.calls] == ['load']
    assert window.avatar_session.window is active


@pytest.mark.parametrize('edit', ['avatar', 'empty_avatar', 'renderer'])
def test_newer_draft_survives_previous_committed_pair_without_advancing(create_setup, qt_app, edit):
    window = create_setup()
    window.setStartId(window._avatar_page_id)
    window.restart()
    path = str(window.paths.root / 'model.model3.json')
    window.avatar_path.setText(path)
    window._save_avatar()
    if edit == 'avatar':
        window.avatar_path.setText(str(window.paths.root / 'new.model3.json'))
    elif edit == 'empty_avatar':
        window.avatar_path.clear()
    else:
        window.renderer_choice.setCurrentIndex(1)
    draft = window.avatar_path.text()
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, avatar=path, revision='b' * 64,
                                                   completed=('avatar',)))
    qt_app.processEvents()
    assert window.currentId() == window._avatar_page_id and window.avatar_path.text() == draft
    assert window._avatar_dirty and window._avatar_expected == 'a' * 64
    assert window._avatar_snapshot['revision'] == 'b' * 64 and window._avatar_save_done is None


def test_wizard_advances_only_after_paired_save_completion(create_setup, qt_app):
    window = create_setup()
    window.setStartId(window._avatar_page_id)
    window.restart()
    path = str(window.paths.root / 'model.model3.json')
    window.avatar_path.setText(path)
    window.next()
    assert window.currentId() == window._avatar_page_id
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, avatar=path, revision='b' * 64,
                                                   completed=('avatar',)))
    qt_app.processEvents()
    assert window.currentId() == window._chat_page_id
    assert len([op for op, _, _ in window.avatar_runtime.calls if op == 'save']) == 1


def test_deferred_pair_advance_is_fenced_to_original_navigation(create_setup, qt_app):
    window = create_setup()
    window.setStartId(window._avatar_page_id)
    window.restart()
    path = str(window.paths.root / 'model.model3.json')
    window.avatar_path.setText(path)
    window.next()
    window.setStartId(0)
    window.restart()
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, avatar=path, revision='b' * 64))
    qt_app.processEvents()
    assert window.currentId() == 0


@pytest.mark.parametrize('edit', [None, 'avatar', 'renderer', 'navigation'])
def test_saved_pair_resume_validates_saved_assets_and_fences_edits(create_setup, edit):
    window = create_setup(loaded=False, generic_progress=dict(completedSteps=['language', 'avatar']))
    path = str(window.paths.root / 'witch.model3.json')
    selected = bank_native(window.paths.root)
    window.avatar_runtime.complete(avatar_snapshot(window.paths.root, avatar=path, renderer=selected,
                                                   completed=('language', 'avatar')))
    operation, payload, _ = window.avatar_runtime.calls[-1]
    assert operation == 'validate' and payload == dict(model_path=path, renderer=selected)
    if edit == 'avatar':
        window.avatar_path.setText(str(window.paths.root / 'changed.model3.json'))
    elif edit == 'renderer':
        window.body_mode.setCurrentIndex(0)
    elif edit == 'navigation':
        window.setStartId(0)
        window.restart()
    window.avatar_runtime.complete(dict(model_path=path, renderer=deepcopy(selected), reference_count=4,
                                       expression_count=2, motion_group_count=1))
    assert window.startId() == (2 if edit is None else 0 if edit == 'navigation' else 1)
    assert window.avatar_session is None and window.playback_player.worker is None


def test_failed_compare_and_swap_preserves_draft_until_explicit_reload(create_setup):
    window = create_setup()
    path = str(window.paths.root / 'model.model3.json')
    window.avatar_path.setText(path)
    window._save_avatar()
    window.avatar_runtime.complete(None, status='failed', code='CONFLICT')
    assert window.avatar_path.text() == path and window._avatar_expected == 'a' * 64
    assert window._avatar_dirty and window._reload_avatar_settings()
    newer = avatar_snapshot(window.paths.root, avatar=str(window.paths.root / 'other.model3.json'), revision='b' * 64)
    window.avatar_runtime.complete(newer)
    assert window.avatar_path.text() == newer['avatar_path'] and window._avatar_expected == 'b' * 64
    assert not window._avatar_dirty


def test_page_respects_deferred_save():
    page = _Page('fixture', lambda: False)
    assert page.validatePage() is False
    page.save = lambda: None
    assert page.validatePage() is True
