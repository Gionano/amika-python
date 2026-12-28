"""Controlled native settings futures; no provider, device or storage reads."""

from concurrent.futures import Future
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import time

import pytest
from PySide6.QtCore import QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.core.paths import AppPaths
from amika.settings.runtime import SettingsRuntimeError
from amika.settings.schema import SettingsError, empty_settings
from amika.ui.settings_window import SettingsWindow
from amika.ui.setup_window import SetupWindow
from test_chat_preferences import app as app, chats as chats, until as chat_until
from test_setup_avatar_settings import ManualAvatarRuntime, avatar_snapshot


STEPS = ('language', 'avatar', 'chat', 'voice', 'hearing', 'vision', 'pap', 'memory', 'privacy', 'start')


def snapshot(version=0, *, preferences=None, completed=(), avatar=''):
    document = empty_settings()
    document['version'] = version
    if preferences is not None:
        document['preferences'] = deepcopy(preferences)
    progress = dict(schemaVersion=1, language=document['ui']['language'], avatarPath=avatar,
                    completedSteps=list(completed))
    return dict(document=document, progress=progress,
                remaining=tuple(step for step in STEPS if step not in completed))


class ManualRuntime:
    def __init__(self, paths):
        self.paths = paths
        self.calls = []
        self.halted = False
        self.cancel_calls = 0
        self.close_calls = []
        self.shutdown_calls = []
        self.clean = True
        self.close_error = self.shutdown_error = False
        self.retained_owners = []

    @property
    def busy(self):
        return any(not future.done() for _, _, future in self.calls)

    def submit(self, operation, payload=None):
        future = Future()
        self.calls.append((operation, deepcopy(payload), future))
        return future

    def complete(self, value):
        self.calls[-1][2].set_result(deepcopy(value))

    def fail(self, error):
        self.calls[-1][2].set_exception(error)

    def cancel_test(self):
        self.cancel_calls += 1

    def close(self, timeout=0):
        self.close_calls.append(timeout)
        if self.close_error:
            raise RuntimeError('fixture cleanup failure')
        return self.clean and not self.busy

    def shutdown(self, timeout):
        self.shutdown_calls.append(timeout)
        if self.shutdown_error:
            raise RuntimeError('fixture cleanup failure')
        return self.clean and not self.busy


class Preferences(QObject):
    loaded = Signal(object)
    saved = Signal(object)
    prepared = Signal(object)
    failed = Signal(str)

    def __init__(self, root, parent):
        super().__init__(parent)
        self.closed = False

    def read(self):
        self.loaded.emit({'backend': 'legacy'})

    def cancel(self):
        pass

    def close(self):
        self.closed = True

    def shutdown(self, timeout):
        return True


@pytest.fixture(scope='module')
def qt_app():
    return QApplication.instance() or QApplication(['amika-settings-wizard-tests'])


@pytest.fixture
def windows(tmp_path, qt_app):
    owners = []

    def create(kind='dialog', *, loaded=True, value=None, **kwargs):
        paths = AppPaths(tmp_path / str(len(owners))).ensure()
        if kind == 'dialog':
            window = SettingsWindow(paths, runtime_factory=ManualRuntime,
                                    avatar_runtime_factory=ManualAvatarRuntime, **kwargs)
        else:
            window = SetupWindow(paths, runtime_factory=ManualRuntime,
                                 preferences_factory=Preferences,
                                 avatar_runtime_factory=ManualAvatarRuntime, **kwargs)
        owners.append(window)
        if loaded:
            received = value or snapshot()
            window.runtime.complete(received) if kind == 'dialog' else window.settings_runtime.complete(received)
            window.tick() if kind == 'dialog' else window._poll_settings()
            if window.avatar_runtime.busy:
                window.avatar_runtime.complete(avatar_snapshot(paths.root,
                    avatar=received['progress']['avatarPath'], completed=received['progress']['completedSteps']))
        return window

    yield create
    for window in owners:
        runtime = window.runtime if isinstance(window, SettingsWindow) else window.settings_runtime
        for _, _, future in runtime.calls:
            if not future.done():
                future.set_result(snapshot())
        runtime.clean = True
        runtime.close_error = runtime.shutdown_error = False
        if window.avatar_runtime.busy:
            window.avatar_runtime.complete(avatar_snapshot(window.paths.root))
        window.close()
        assert window.shutdown(0) if isinstance(window, SettingsWindow) else window.shutdown_avatar_loading(0)
        window.deleteLater()
    qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def select(window, step):
    window.tabs.setCurrentIndex(window._steps.index(step))
    return window.forms.form(step)


def test_constructors_submit_load_without_direct_storage_or_provider_reads(windows, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Qt constructor must not read storage or providers')
    monkeypatch.setattr('amika.settings.service.SettingsService.read', forbidden)
    monkeypatch.setattr('amika.setup.progress.SetupProgress.read', forbidden)
    monkeypatch.setattr('amika.providers.registry.ProviderRegistry.__init__', forbidden)
    dialog = windows(loaded=False)
    wizard = windows('wizard', loaded=False)
    assert [call[0] for call in dialog.runtime.calls] == ['load']
    assert [call[0] for call in wizard.settings_runtime.calls] == ['load']
    assert not dialog.ready and not wizard._settings_ready
    assert wizard.avatar_session is None and wizard.playback_player.worker is None


def test_setup_page_order_contains_durable_optional_steps(windows):
    wizard = windows('wizard')
    assert wizard._setup_steps() == STEPS
    assert wizard.pageIds() == list(range(len(STEPS)))
    assert tuple(wizard._optional_page_ids) == ('voice', 'hearing', 'vision', 'pap', 'memory', 'privacy')


def test_short_setup_window_scrolls_to_active_step_and_keeps_status_reachable(windows, qt_app):
    wizard = windows('wizard')
    wizard.resize(840, 440)
    wizard.show()
    qt_app.processEvents()
    wizard.setStartId(wizard._summary_page_id)
    wizard.restart()
    qt_app.processEvents()
    active = wizard._step_labels['start']
    viewport = wizard._steps_scroll.viewport()
    assert active.property('stepState') == 'active'
    assert viewport.rect().contains(active.mapTo(viewport, active.rect().center()))
    retry = wizard.retry_settings_button
    assert retry.isVisible() and retry.parentWidget().rect().contains(retry.geometry())
    assert retry.height() >= retry.minimumSizeHint().height()


def test_bilingual_search_and_theme_preview_preserve_unsaved_drafts(windows):
    dialog = windows()
    language = select(dialog, 'language')
    language.theme_choice.setCurrentIndex(language.theme_choice.findData('dark'))
    assert dialog.property('darkTheme') and language.dirty
    assert language.values()['ui']['theme'] == 'dark'
    dialog.search.setText('Mikrofon')
    assert not dialog.navigation.buttons['hearing'].isHidden()
    assert dialog.navigation.buttons['personality'].isHidden()
    dialog.search.returnPressed.emit()
    assert dialog.selected_step() == 'hearing'
    dialog.search.setText('cloudflare')
    dialog.search.returnPressed.emit()
    assert dialog.selected_step() == 'pap' and dialog.forms.form('pap').cloud_options.toggle.isChecked()
    dialog.search.setText('no-such-category')
    assert not dialog.navigation.empty.isHidden()
    dialog.search.clear()
    dialog.navigation.buttons['language'].click()
    assert language.dirty and language.values()['ui']['theme'] == 'dark'
    assert dialog.discard_selected() and not language.dirty
    assert dialog.theme.mode == 'system' and 'theme' not in language.values()['ui']
    assert [op for op, *_ in dialog.runtime.calls] == ['load']


def test_settings_language_commit_translates_controls_without_erasing_other_drafts(windows):
    dialog = windows()
    assert dialog._steps == ('language', 'avatar', 'personality', 'voice', 'hearing', 'vision', 'pap', 'memory', 'privacy', 'providers')
    voice = dialog.forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    revision = voice.revision
    language = select(dialog, 'language')
    language.language_choice.setCurrentIndex(1)
    assert dialog.save_selected()
    _, payload, _ = dialog.runtime.calls[-1]
    assert payload == dict(step='language', values={'ui': {'language': 'en'}}, expected_version=0, complete=False)
    value = snapshot(1)
    value['document']['ui']['language'] = 'en'
    dialog.runtime.complete(value)
    dialog.tick()
    assert dialog.language == 'en' and dialog.save_button.text() == 'Save changes'
    assert voice.dirty and voice.revision == revision and dialog._versions['voice'] == 0
    assert dialog.test_slot.count() == 0
    dialog.set_language('id')
    assert dialog.tabs.tabText(0) == 'Bahasa' and dialog.save_button.text() == 'Simpan perubahan'
    assert voice.dirty and voice.revision == revision


def test_personality_save_discard_and_reset_reach_open_chat_only_on_commit(windows):
    wizard, dialog = windows('wizard'), windows()
    received = []
    wizard._chat_owners.append(SimpleNamespace(apply_settings=received.append))
    dialog.saved.connect(wizard._settings_editor_saved)
    try:
        form = select(dialog, 'personality')
        form.mode_choice.setCurrentIndex(form.mode_choice.findData('structured'))
        form.character_name.setText('Mina')
        dialog.set_language('id')
        assert dialog.tabs.tabText(dialog.tabs.currentIndex()) == 'Kepribadian'
        assert form.dirty and form.character_name.text() == 'Mina'
        dialog.discard_selected()
        assert not form.dirty and form.mode_choice.currentData() == 'default'
        assert not received

        form.mode_choice.setCurrentIndex(form.mode_choice.findData('custom'))
        form.custom_system_prompt.setPlainText('Mina.\nKeep it short.')
        form.custom_surface_prompt.setPlainText('Mina here.')
        for version, expected in enumerate(({
                'mode': 'custom', 'customSystemPrompt': 'Mina.\nKeep it short.',
                'customSurfacePrompt': 'Mina here.'}, {'mode': 'default'}), start=1):
            if version == 2:
                form.reset_button.click()
            assert dialog.save_selected()
            _, payload, _ = dialog.runtime.calls[-1]
            assert payload == dict(step='personality', values={'personality': expected},
                                   expected_version=version - 1, complete=False)
            assert len(received) == version - 1
            value = snapshot(version)
            value['document']['personality'] = expected
            dialog.runtime.complete(value)
            dialog.tick()
            assert received[-1]['personality'] == expected and not form.dirty
    finally:
        wizard._chat_owners.clear()


def test_setup_language_translation_preserves_renderer_draft_revision(windows):
    wizard = windows('wizard')
    revision = wizard._renderer_revision
    wizard.language_choice.setCurrentIndex(1)
    assert wizard.renderer_choice.itemText(0) == 'Automatic (GPU or CPU)'
    assert wizard.renderer_choice.itemText(2) == 'CPU (software)'
    assert wizard._avatar_choose_button.text() == 'Choose Witch model…'
    assert wizard._renderer_revision == revision


def test_language_draft_changed_during_save_is_preserved(windows):
    dialog = windows()
    language = select(dialog, 'language')
    language.language_choice.setCurrentIndex(1)
    dialog.save_selected()
    language.language_choice.setCurrentIndex(0)
    value = snapshot(1)
    value['document']['ui']['language'] = 'en'
    dialog.runtime.complete(value)
    dialog.tick()
    assert language.dirty and language.language_choice.currentData() == 'id'
    assert dialog.document['ui']['language'] == 'en' and dialog._versions['language'] == 0


def test_initial_load_preserves_edits_entered_before_completion(windows):
    wizard = windows('wizard', loaded=False)
    wizard.chat_model.setText('new draft')
    wizard.optional_forms.form('privacy').checkboxes['cameraCaptureAllowed'].setChecked(True)
    wizard.settings_runtime.complete(snapshot(4))
    wizard._poll_settings()
    assert wizard.chat_model.text() == 'new draft'
    assert wizard._step_versions['chat'] == 0 and wizard.draft_version == 4
    assert wizard.optional_forms.form('privacy').dirty
    assert wizard._step_versions['privacy'] == 0
    assert wizard._step_versions['vision'] == 4


def test_language_checkpoint_advances_only_after_matching_commit(windows, qt_app):
    wizard = windows('wizard')
    wizard.restart()
    wizard.language_choice.setCurrentIndex(1)
    wizard.next()
    assert wizard.currentId() == 0
    operation, payload, future = wizard.settings_runtime.calls[-1]
    assert operation == 'save' and payload == dict(step='language', values={'ui': {'language': 'en'}},
                                                 expected_version=0, complete=True)
    value = snapshot(1, completed=('language',))
    value['document']['ui']['language'] = value['progress']['language'] = 'en'
    future.set_result(value)
    wizard._poll_settings()
    qt_app.processEvents()
    assert wizard.currentId() == 1 and wizard.draft_version == 1
    assert len(wizard.settings_runtime.calls) == 2


def test_late_language_commit_preserves_newer_draft_and_navigation(windows, qt_app):
    wizard = windows('wizard')
    wizard.restart()
    wizard.language_choice.setCurrentIndex(1)
    wizard.next()
    wizard.language_choice.setCurrentIndex(0)
    value = snapshot(1, completed=('language',))
    value['document']['ui']['language'] = value['progress']['language'] = 'en'
    wizard.settings_runtime.complete(value)
    wizard._poll_settings()
    qt_app.processEvents()
    assert wizard.currentId() == 0 and wizard.draft_version == 1
    assert wizard.language_choice.currentData() == 'id'
    assert wizard._step_versions['language'] == 0 and wizard._step_dirty['language']


def test_dialog_save_does_not_rebase_another_dirty_form(windows):
    dialog = windows()
    voice = dialog.forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    privacy = select(dialog, 'privacy')
    privacy.checkboxes['cameraCaptureAllowed'].setChecked(True)
    assert dialog.save_selected()
    dialog.runtime.complete(snapshot(1, preferences={'cameraCaptureAllowed': True}))
    dialog.tick()
    assert voice.dirty and voice.checkboxes['voiceEnabled'].isChecked()
    assert dialog._versions['voice'] == 0 and dialog._versions['privacy'] == 1
    assert dialog._versions['vision'] == 1 and not privacy.dirty


@pytest.mark.parametrize('edit_during_save', [False, True])
def test_privacy_commit_emits_before_generic_save_and_preserves_newer_drafts(windows, edit_during_save):
    dialog = windows(value=snapshot(4))
    form = select(dialog, 'privacy')
    accepted = []
    dialog.privacy_saved.connect(lambda document: accepted.append(('privacy', document)))
    dialog.saved.connect(lambda document: accepted.append(('saved', document)))
    form.checkboxes['cameraCaptureAllowed'].setChecked(True)
    assert dialog.save_selected() and dialog.runtime.calls[-1][1]['expected_version'] == 4
    if edit_during_save:
        form.checkboxes['screenCaptureAllowed'].setChecked(True)
    committed = snapshot(5, preferences={'cameraCaptureAllowed': True})
    dialog.runtime.complete(committed)
    dialog.tick()
    assert accepted == [('privacy', committed['document']), ('saved', committed['document'])]
    assert form.dirty == form.checkboxes['screenCaptureAllowed'].isChecked() == edit_during_save
    assert dialog._versions['privacy'] == (4 if edit_during_save else 5)


def test_superseding_document_is_not_a_commit_of_the_submitted_privacy_draft(windows):
    dialog = windows(value=snapshot(4))
    privacy_notifications = []
    saved = []
    dialog.privacy_saved.connect(privacy_notifications.append)
    dialog.saved.connect(lambda document: saved.append(document['version']))
    privacy = select(dialog, 'privacy')
    privacy.checkboxes['cameraCaptureAllowed'].setChecked(True)
    select(dialog, 'voice').checkboxes['voiceEnabled'].setChecked(True)
    assert dialog.save_selected()
    select(dialog, 'privacy')
    dialog.runtime.complete(snapshot(5, preferences={'voiceEnabled': True}))
    dialog.tick()
    assert saved == [5] and privacy_notifications == [] and privacy.dirty
    assert dialog.save_selected() and dialog.runtime.calls[-1][1]['expected_version'] == 4
    dialog.runtime.complete(snapshot(6, preferences={'voiceEnabled': True, 'cameraCaptureAllowed': True}))
    dialog.tick()
    assert saved == [5, 6] and privacy_notifications == []


def test_privacy_save_returning_the_same_version_does_not_signal_a_commit(windows):
    current = snapshot(4)
    dialog = windows(value=current)
    accepted = []
    dialog.privacy_saved.connect(accepted.append)
    select(dialog, 'privacy')
    assert dialog.save_selected()
    dialog.runtime.complete(current)
    dialog.tick()
    assert accepted == []


def test_conflict_keeps_draft_until_selected_reload(windows):
    dialog = windows()
    form = select(dialog, 'privacy')
    privacy_notifications = []
    dialog.privacy_saved.connect(privacy_notifications.append)
    form.checkboxes['cameraCaptureAllowed'].setChecked(True)
    dialog.save_selected()
    dialog.runtime.fail(SettingsError('CONFLICT'))
    dialog.tick()
    assert form.dirty and form.checkboxes['cameraCaptureAllowed'].isChecked()
    assert 'changed' in dialog.status.text()
    dialog.reload_selected()
    dialog.runtime.complete(snapshot(2, preferences={'screenCaptureAllowed': True}))
    dialog.tick()
    assert not form.dirty and dialog._versions['privacy'] == 2
    assert not form.checkboxes['cameraCaptureAllowed'].isChecked()
    assert form.checkboxes['screenCaptureAllowed'].isChecked()
    assert privacy_notifications == []


def test_busy_settings_save_reports_safe_message_and_keeps_voice_draft(windows):
    dialog = windows()
    form = select(dialog, 'voice')
    form.checkboxes['voiceEnabled'].setChecked(True)
    assert dialog.save_selected()
    error = SettingsRuntimeError('LOCK_BUSY')
    error.args = ('private fixture storage details',)
    dialog.runtime.fail(error)
    dialog.tick()
    assert dialog.status.text() == 'Another settings operation is using the files. Wait a moment, then save again.'
    assert form.dirty and form.checkboxes['voiceEnabled'].isChecked()
    assert dialog.save_selected() and dialog.runtime.calls[-1][1]['expected_version'] == 0
    dialog.runtime.complete({'document': snapshot(1, preferences={'voiceEnabled': True})['document']})
    dialog.tick()
    assert dialog.status.text() == 'Settings are saved.'
    assert not form.dirty and form.checkboxes['voiceEnabled'].isChecked()


def test_late_selected_reload_preserves_edits_after_request(windows):
    dialog = windows()
    form = select(dialog, 'privacy')
    dialog.reload_selected()
    form.checkboxes['cameraCaptureAllowed'].setChecked(True)
    dialog.runtime.complete(snapshot(3))
    dialog.tick()
    assert form.dirty and form.checkboxes['cameraCaptureAllowed'].isChecked()
    assert dialog.document['version'] == 3 and dialog._versions['privacy'] == 0


@pytest.mark.parametrize('operation', ['initial', 'reload', 'retry_cleanup'])
def test_accepted_durable_reads_notify_host_and_preserve_independent_drafts(windows, operation):
    dialog = windows(loaded=operation != 'initial')
    notifications = []
    privacy_notifications = []
    dialog.saved.connect(notifications.append)
    dialog.privacy_saved.connect(privacy_notifications.append)
    voice = dialog.forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    revision = voice.revision
    if operation == 'reload':
        select(dialog, 'privacy')
        dialog.reload_selected()
    elif operation == 'retry_cleanup':
        dialog._submit('retry_cleanup', None)
    value = snapshot(1, preferences={'cameraCaptureAllowed': True})
    dialog.runtime.complete(value)
    dialog.tick()
    assert notifications == [value['document']] and privacy_notifications == []
    assert voice.dirty and voice.revision == revision and dialog._versions['voice'] == 0
    assert dialog.document['version'] == 1


@pytest.mark.parametrize('result', ['failed', 'invalid', 'stale', 'conflicting_version', 'provider'])
def test_failed_invalid_stale_or_provider_results_never_notify_host(windows, result):
    dialog = windows(value=snapshot(4))
    notifications = []
    dialog.saved.connect(notifications.append)
    if result == 'provider':
        select(dialog, 'voice')
        dialog.test_selected()
        dialog.runtime.complete({'available': True})
    else:
        dialog.reload_selected()
        if result == 'failed':
            dialog.runtime.fail(SettingsError('STORAGE'))
        else:
            value = snapshot(3 if result == 'stale' else 4 if result == 'conflicting_version' else 5)
            if result == 'invalid':
                value['document']['secrets'] = {'private': 'fixture credential'}
            elif result == 'conflicting_version':
                value['document']['preferences'] = {'cameraCaptureAllowed': True}
            dialog.runtime.complete(value)
    dialog.tick()
    assert notifications == [] and dialog.document['version'] == 4


@pytest.mark.parametrize('kind', ['dialog', 'wizard'])
@pytest.mark.parametrize('language', ['en', 'id'])
def test_unsupported_provider_check_has_fixed_truthful_message(windows, kind, language):
    window = windows(kind)
    if kind == 'dialog':
        window.set_language(language)
        select(window, 'voice')
        assert window.test_selected()
        runtime = window.runtime
    else:
        window.language_choice.setCurrentIndex(1 if language == 'en' else 0)
        assert window._test_optional('voice')
        runtime = window.settings_runtime
    runtime.complete({'available': False, 'code': 'UNSUPPORTED'})
    window.tick() if kind == 'dialog' else window._poll_settings()
    status = window.status if kind == 'dialog' else window.settings_status
    assert status.text() == ('This slot does not support a settings test.' if language == 'en'
                             else 'Slot ini tidak mendukung uji pengaturan.')
    assert [operation for operation, _, _ in runtime.calls] == ['load', 'test']


@pytest.mark.parametrize('kind', ['dialog', 'wizard'])
def test_retry_after_failed_initial_load_fills_clean_forms_and_preserves_dirty_ones(windows, kind):
    window = windows(kind, loaded=False)
    runtime = window.runtime if kind == 'dialog' else window.settings_runtime
    forms = window.forms if kind == 'dialog' else window.optional_forms
    runtime.fail(SettingsError('STORAGE'))
    window.tick() if kind == 'dialog' else window._poll_settings()
    forms.form('privacy').checkboxes['cameraCaptureAllowed'].setChecked(True)
    if kind == 'dialog':
        window._submit('retry_cleanup', None)
    else:
        window._retry_settings_cleanup()
    runtime.complete(snapshot(4, preferences={'memoryEnabled': True}))
    window.tick() if kind == 'dialog' else window._poll_settings()
    assert forms.form('privacy').dirty
    assert forms.form('privacy').checkboxes['cameraCaptureAllowed'].isChecked()
    assert forms.form('memory').checkboxes['memoryEnabled'].isChecked()
    assert not forms.form('memory').dirty


def test_optional_skip_disables_only_its_feature_and_saves_checkpoint(windows):
    wizard = windows('wizard', value=snapshot(preferences={'papEnabled': True, 'memoryEnabled': True}))
    wizard._save_optional('pap', advance=False, skip=True)
    operation, payload, _ = wizard.settings_runtime.calls[-1]
    assert operation == 'save' and payload['step'] == 'pap' and payload['complete']
    assert payload['values'] == {'preferences': {'papEnabled': False}}
    wizard.settings_runtime.complete(snapshot(1, preferences={'papEnabled': False, 'memoryEnabled': True},
                                             completed=('pap',)))
    wizard._poll_settings()
    assert wizard.state['completedSteps'] == ['pap']
    assert wizard.optional_forms.form('memory').checkboxes['memoryEnabled'].isChecked()


@pytest.mark.parametrize('kind', ['dialog', 'wizard'])
def test_vision_options_save_and_reopen_in_native_forms(windows, kind):
    window = windows(kind)
    form = select(window, 'vision') if kind == 'dialog' else window.optional_forms.form('vision')
    runtime = window.runtime if kind == 'dialog' else window.settings_runtime
    poll = window.tick if kind == 'dialog' else window._poll_settings
    cameras = (('Camera A', 'a1' * 32), ('Camera B', 'b2' * 32))
    assert [operation for operation, _, _ in runtime.calls] == ['load']
    form.find_cameras.click()
    assert runtime.calls[-1][:2] == ('discover_cameras', None)
    assert not form.find_cameras.isEnabled()
    runtime.complete(cameras)
    poll()
    assert form.preferred_camera.currentData() is None and not form.dirty
    form.preferred_camera.setCurrentIndex(form.preferred_camera.findData(cameras[1][1]))
    form.screen_region[0].setValue(-1920)
    form.screen_region[2].setValue(640)
    form.vision_controls['minInferenceIntervalMs'].setValue(6500)
    form.vision_controls['webcamJpegQuality'].setValue(60)
    if kind == 'dialog':
        window.save_selected()
    else:
        window._save_optional('vision', advance=False)
    operation, payload, _ = runtime.calls[-1]
    assert operation == 'save' and payload['step'] == 'vision'
    options = payload['values']['vision']
    assert options['screenRegion'] == [-1920, 0, 640, 720]
    assert options['minInferenceIntervalMs'] == 6500 and options['webcamJpegQuality'] == 60
    assert options['cameraFingerprint'] == cameras[1][1]
    saved = snapshot(1, completed=('vision',))
    saved['document']['vision'] = options
    runtime.complete(saved)
    poll()
    reopened = windows(kind, value=saved)
    form = select(reopened, 'vision') if kind == 'dialog' else reopened.optional_forms.form('vision')
    assert form.values()['vision'] == options and not form.dirty
    assert form.preferred_camera.count() == 2
    runtime = reopened.runtime if kind == 'dialog' else reopened.settings_runtime
    assert [operation for operation, _, _ in runtime.calls] == ['load']
    form.find_cameras.click()
    runtime.complete(cameras[::-1])
    reopened.tick() if kind == 'dialog' else reopened._poll_settings()
    assert form.preferred_camera.currentText() == 'Camera B' and not form.dirty
    form.preferred_camera.setCurrentIndex(0)
    assert form.values()['vision']['cameraFingerprint'] is None and form.dirty


@pytest.mark.parametrize('kind', ['dialog', 'wizard'])
def test_explicit_optional_provider_test_carries_form_and_version(windows, kind):
    window = windows(kind, value=snapshot(7))
    if kind == 'dialog':
        select(window, 'vision')
        assert window.test_selected()
        runtime = window.runtime
    else:
        assert window._test_optional('vision')
        runtime = window.settings_runtime
    operation, payload, _ = runtime.calls[-1]
    assert operation == 'test' and payload['step'] == 'vision' and payload['expected_version'] == 7
    assert payload['slot'] == 'vision' and 'preferences' in payload['values']


@pytest.mark.parametrize('change', ['edit', 'tabs'])
def test_cancelled_dialog_test_rejects_late_result_even_after_returning_to_tab(windows, change):
    dialog = windows()
    form = select(dialog, 'voice')
    dialog.test_selected()
    if change == 'edit':
        form.checkboxes['voiceEnabled'].setChecked(True)
    else:
        select(dialog, 'privacy')
        select(dialog, 'voice')
    assert dialog.runtime.cancel_calls
    dialog.runtime.complete({'available': True})
    dialog.tick()
    assert 'succeeded' not in dialog.status.text()


def test_wizard_provider_test_rejects_late_result_after_form_change(windows):
    wizard = windows('wizard')
    wizard._test_optional('vision')
    wizard.optional_forms.form('vision').checkboxes['visionEnabled'].setChecked(True)
    assert wizard.settings_runtime.cancel_calls
    wizard.settings_runtime.complete({'available': True})
    wizard._poll_settings()
    assert wizard.test_status.text() == ''
    assert 'berhasil' not in wizard.settings_status.text()


def test_optional_provider_result_is_visible_on_current_optional_page(windows):
    wizard = windows('wizard')
    wizard.setStartId(wizard._optional_page_ids['vision'])
    wizard.restart()
    assert wizard._test_optional('vision')
    assert wizard.settings_status.text() == 'Menguji…'
    wizard.settings_runtime.complete({'available': True})
    wizard._poll_settings()
    assert wizard.settings_status.text() == 'Koneksi berhasil.'


def test_closed_pending_save_remains_owned_until_commit_and_cleanup_proof(windows):
    dialog = windows()
    notifications = []
    dialog.saved.connect(notifications.append)
    select(dialog, 'privacy').checkboxes['cameraCaptureAllowed'].setChecked(True)
    dialog.save_selected()
    future = dialog.runtime.calls[-1][2]
    started = time.monotonic()
    dialog.close()
    assert time.monotonic() - started < .2
    assert not future.cancelled() and not future.done() and dialog.runtime in dialog.retained_owners
    assert dialog.runtime.close_calls == [0] and not dialog.shutdown(0)
    dialog.runtime.complete(snapshot(1, preferences={'cameraCaptureAllowed': True}))
    assert dialog.shutdown(0) and not dialog.retained_owners
    assert future.result()['document']['version'] == 1
    assert notifications == [future.result()['document']]
    assert dialog.shutdown(0) and len(notifications) == 1


def test_failed_cleanup_keeps_runtime_reachable_for_actual_retry(windows):
    dialog = windows()
    dialog.runtime.close_error = dialog.runtime.shutdown_error = True
    dialog.close()
    assert dialog.runtime in dialog.retained_owners and not dialog.shutdown(0)
    dialog.runtime.close_error = dialog.runtime.shutdown_error = False
    assert dialog.shutdown(0) and not dialog.retained_owners


def test_wizard_close_failure_keeps_runtime_and_continues_other_cleanup(windows):
    wizard = windows('wizard')
    runtime = wizard.settings_runtime
    runtime.close_error = runtime.shutdown_error = True
    wizard.reject()
    assert wizard._closing and wizard.renderer_preferences.closed
    assert wizard.settings_runtime is runtime and not wizard.shutdown_avatar_loading(0)
    runtime.close_error = runtime.shutdown_error = False
    assert wizard.shutdown_avatar_loading(0)


def test_saved_chat_profile_and_advanced_slot_fields_survive_required_form_edit(windows):
    value = snapshot(8)
    profile = dict(id='custom-chat', adapter='openaiCompatible', baseUrl='http://127.0.0.1:8000/v1',
                   headers={'X-Fixture': 'yes'}, params={'temperature': .4})
    slot = dict(profile='custom-chat', model='fixture-old', params={'max_tokens': 55},
                timeouts={'totalMs': 1200})
    value['document']['profiles']['custom-chat'] = profile
    value['document']['slots']['llm'] = slot
    wizard = windows('wizard', value=value)
    assert wizard.chat_profile_id.text() == 'custom-chat'
    wizard.chat_model.setText('fixture-new')
    wizard._save_chat()
    _, payload, _ = wizard.settings_runtime.calls[-1]
    assert payload['expected_version'] == 8
    assert payload['values']['profiles'] == {'custom-chat': profile}
    assert payload['values']['slots']['llm'] == {**slot, 'model': 'fixture-new'}
    assert 'secrets' not in payload['values']


def test_restart_revalidates_saved_avatar_then_resumes_first_unfinished_optional_step(windows):
    completed = ('language', 'avatar', 'chat', 'voice', 'hearing')
    path = str(Path.cwd() / '.local' / 'settings-avatar-fixture.model3.json')
    wizard = windows('wizard', value=snapshot(2, completed=completed, avatar=path))
    operation, payload, _ = wizard.avatar_runtime.calls[-1]
    assert wizard.startId() == 1 and operation == 'validate' and payload['model_path'] == path
    wizard.avatar_runtime.complete(dict(model_path=path, renderer={'backend': 'legacy'},
        reference_count=1, expression_count=0, motion_group_count=0))
    wizard._poll_resume_avatar()
    assert wizard.startId() == STEPS.index('vision')
    assert wizard.avatar_session is None and wizard.playback_player.worker is None


def test_external_editor_commit_refreshes_clean_forms_and_preserves_dirty_versions(windows):
    wizard = windows('wizard')
    voice = wizard.optional_forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    document = snapshot(3, preferences={'memoryEnabled': True})['document']
    wizard._settings_editor_saved(document)
    assert wizard.draft_version == 3 and wizard._step_versions['voice'] == 0
    assert voice.dirty and voice.checkboxes['voiceEnabled'].isChecked()
    assert wizard._step_versions['memory'] == 3
    assert wizard.optional_forms.form('memory').checkboxes['memoryEnabled'].isChecked()


def test_older_save_completion_cannot_regress_newer_editor_document(windows):
    wizard = windows('wizard')
    wizard._save_optional('privacy', advance=False)
    wizard._settings_editor_saved(snapshot(3, preferences={'memoryEnabled': True})['document'])
    wizard.settings_runtime.complete(snapshot(1))
    wizard._poll_settings()
    assert wizard.draft_version == 3 and wizard.document['preferences']['memoryEnabled']


@pytest.mark.parametrize('source', ['editor', 'save', 'reload', 'retry_cleanup',
                                    'editor_reload', 'editor_retry', 'closed_editor_save'])
def test_committed_privacy_reaches_existing_chat_and_waits_for_capture_exit(chats, app, windows, source):
    initial = snapshot(1, preferences={'visionEnabled': True, 'screenCaptureAllowed': True})
    wizard = windows('wizard', value=initial)
    chat = chats.make(settings_document=deepcopy(wizard.document), conversation_policy=wizard.conversation_policy)
    second = chats.make(settings_document=deepcopy(wizard.document), conversation_policy=wizard.conversation_policy)
    wizard.chat_window = chat
    wizard._chat_owners.extend((chat, second))
    voice = wizard.optional_forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    voice_revision = voice.revision
    monitor = chat.vision.open()
    session = monitor.session
    other_monitor = second.vision.open()
    assert other_monitor.session is session
    monitor.controls['screen']['enabled'].setChecked(True)
    session.tick()
    capture = chats.captures[-1]
    committed = snapshot(2, preferences={'visionEnabled': True})
    try:
        if source == 'editor':
            wizard._settings_editor_saved(committed['document'])
        elif source in ('editor_reload', 'editor_retry', 'closed_editor_save'):
            editor = windows(value=initial)
            editor.saved.connect(wizard._settings_editor_saved)
            if source == 'editor_reload':
                select(editor, 'privacy')
                editor.reload_selected()
            elif source == 'editor_retry':
                editor._submit('retry_cleanup', None)
            else:
                select(editor, 'privacy').checkboxes['screenCaptureAllowed'].setChecked(False)
                editor.save_selected()
                editor.close()
            editor.runtime.complete(committed)
            if source == 'closed_editor_save':
                assert editor.shutdown(0)
            else:
                editor.tick()
        else:
            if source == 'save':
                wizard.optional_forms.form('privacy').checkboxes['screenCaptureAllowed'].setChecked(False)
                wizard._save_optional('privacy', advance=False)
            elif source == 'reload':
                wizard.reload_settings('privacy')
                wizard.optional_forms.form('privacy').checkboxes['cameraCaptureAllowed'].setChecked(True)
            else:
                wizard._retry_settings_cleanup()
            wizard.settings_runtime.complete(committed)
            wizard._poll_settings()
        assert wizard.document['version'] == 2
        assert capture.cancelled and not capture.stopped
        assert session._native_allowed_sources == frozenset()
        assert session.inspect('screen', (0, 0, 64, 48)) is None
        assert monitor.closed and other_monitor.closed
        for owner in (chat, second):
            assert owner._settings_pending['document']['version'] == 2
            assert owner._settings_document['version'] == 1
            assert not owner.send_button.isEnabled()
        assert voice.dirty and voice.revision == voice_revision and wizard._step_versions['voice'] == 1
        if source == 'reload':
            privacy = wizard.optional_forms.form('privacy')
            assert privacy.dirty and privacy.checkboxes['cameraCaptureAllowed'].isChecked()
            assert wizard._step_versions['privacy'] == 1
        capture.stop()
        chat_until(lambda: all(owner._settings_pending is None for owner in (chat, second)), chats.windows, app)
        for owner in (chat, second):
            assert owner._settings_document['version'] == 2
            assert owner.vision._allowed_sources == frozenset()
        assert len(chats.captures) == 1 and not chats.registry_calls
    finally:
        capture.stop()
        for owner in (chat, second):
            assert owner.shutdown()
            wizard._chat_owners.remove(owner)


def test_committed_settings_broadcast_preserves_owner_fences_and_newer_drafts(windows):
    wizard = windows('wizard', value=snapshot(1))
    calls = [[], []]

    def first(document):
        calls[0].append(deepcopy(document))
        document['version'] = 99
        raise RuntimeError('retained fixture owner')

    owners = [SimpleNamespace(apply_settings=first),
              SimpleNamespace(apply_settings=lambda document: calls[1].append(document))]
    wizard._chat_owners.extend(owners)
    try:
        wizard._save_optional('privacy', advance=False)
        wizard._settings_editor_saved(snapshot(3, preferences={'screenCaptureAllowed': False})['document'])
        wizard.settings_runtime.complete(snapshot(2, preferences={'screenCaptureAllowed': True}))
        wizard._poll_settings()
        assert [value['version'] for value in calls[0]] == [3]
        assert [value['version'] for value in calls[1]] == [3]
        assert wizard.document['version'] == 3 and wizard._chat_owners == owners
    finally:
        wizard._chat_owners.clear()


def test_discard_selected_preserves_other_form_drafts(windows):
    dialog = windows()
    voice = dialog.forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    privacy = select(dialog, 'privacy')
    privacy.checkboxes['cameraCaptureAllowed'].setChecked(True)
    assert dialog.discard_selected()
    assert not privacy.dirty and not privacy.checkboxes['cameraCaptureAllowed'].isChecked()
    assert voice.dirty and voice.checkboxes['voiceEnabled'].isChecked()
