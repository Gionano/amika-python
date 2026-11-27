"""Native photo controls fence stale futures and retain retiring workers."""

from concurrent.futures import Future
import os
from types import SimpleNamespace
import time

import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QFileDialog, QWidget

from amika.ui.pap_control import PapControl, PapDialog


os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')


class Runtime:
    def __init__(self):
        self.ready = self.halted = self.stopped = False
        self.requests = []
        self.retained_owners = []
        self.close_calls = []
        self.value = {'configured': True, 'jobs': [], 'halted': False, 'autoCloseSeconds': 0}
    def submit(self, operation, payload=None):
        future = Future()
        self.requests.append((operation, payload, future))
        if operation == 'snapshot':
            future.set_result(self.value)
        return future
    def complete(self, value=None, error=None):
        operation, payload, future = next(item for item in reversed(self.requests) if not item[2].done())
        if error is not None:
            future.set_exception(error)
        else:
            if operation == 'configure':
                self.ready = True
            future.set_result(value)
    def close(self, timeout=0):
        self.close_calls.append(timeout)
        return self.stopped


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['native-photo-controls'])


@pytest.fixture
def fixture(app, tmp_path):
    chat = QWidget()
    chat.language = 'en'
    chat.paths = tmp_path
    chat._closing = False
    chat._service = SimpleNamespace(registry_factory=lambda: None)
    owners = []
    def factory(paths, registry):
        assert paths == chat.paths and registry is chat._service.registry_factory
        value = Runtime()
        owners.append(value)
        return value
    control = PapControl(chat, runtime_factory=factory)
    yield control, owners
    for runtime in owners:
        runtime.stopped = True
        for operation, payload, future in runtime.requests:
            if not future.done():
                future.cancel()
    control.shutdown(.2)
    if control.dialog:
        control.dialog.deleteLater()
    for widget in (control.checkbox, control.button, control.status, chat):
        widget.deleteLater()
    app.processEvents()


def ready(fixture):
    control, owners = fixture
    control.checkbox.setChecked(True)
    dialog = control.open_dialog()
    assert dialog.configure({'card_path': 'selected.json', 'reference_path': 'selected.png'})
    owner = owners[-1]
    owner.complete(owner.value)
    control.tick()
    control.tick()
    return control, owner, dialog


def test_default_off_and_enable_does_not_open_provider_or_files(fixture):
    control, owners = fixture
    assert not control.enabled and not control.ready and control.settled
    assert not owners and not control.button.isEnabled()
    control.checkbox.setChecked(True)
    assert control.enabled and not control.ready and control.button.isEnabled()
    assert owners[0].requests == []
    dialog = control.open_dialog()
    assert isinstance(dialog, PapDialog)
    assert dialog.apply_button.isEnabled() and not dialog.request_button.isEnabled()
    assert not control.request('pap') and owners[0].requests == []


def test_folder_action_before_provider_configuration(fixture):
    control, owners = fixture
    control.checkbox.setChecked(True)
    dialog = control.open_dialog()
    assert dialog.folder_button.isEnabled()
    assert not dialog.save_button.isEnabled() and not dialog.copy_button.isEnabled()
    dialog.folder_button.click()
    assert owners[0].requests[-1][:2] == ('open_gallery', {})
    owners[0].complete(True)
    control.tick()
    assert 'Photo folder opened.' in dialog.result_status.text()


def test_apply_precedes_request_and_turn_identity_stays_separate(fixture):
    control, owner, dialog = ready(fixture)
    assert control.ready and dialog.request_button.isEnabled()
    assert control.request('pap at the cafe', 'actual-turn')
    operation, payload, future = owner.requests[-1]
    assert operation == 'request' and payload == {'text': 'pap at the cafe', 'turn_id': 'actual-turn'}
    assert control.busy and not control.settled
    owner.complete('job-id')
    control.tick()
    assert control.cancel('job-id')
    assert owner.requests[-1][:2] == ('cancel', {'job_id': 'job-id'})


def test_disable_fences_delayed_configuration_and_blocks_replacement(fixture):
    control, owners = fixture
    control.checkbox.setChecked(True)
    owner = owners[0]
    assert control.configure({'card_path': 'selected.json', 'reference_path': 'selected.png'})
    control.checkbox.setChecked(False)
    assert control.runtime is None and control.busy
    assert owner.close_calls and all(value == 0 for value in owner.close_calls)
    owner.complete(owner.value)
    control.tick()
    assert not control.ready and not control.last_snapshot['configured']
    assert not control.checkbox.isEnabled()
    owner.stopped = True
    control.tick()
    assert control.settled
    control.checkbox.setChecked(True)
    assert len(owners) == 2


def test_confirmed_runtime_close_releases_retained_recovery_owners(fixture):
    control, owner, dialog = ready(fixture)
    owner.halted = True
    proof = object()
    owner.retained_owners = [proof]
    control.checkbox.setChecked(False)
    assert control.halted and control.retained_owners == [owner, proof]
    assert not control.checkbox.isEnabled()
    owner.stopped = True
    control.tick()
    assert control.settled and control.checkbox.isEnabled()
    assert not control.halted and not control.retained_owners


def test_arbitrary_failure_details_never_reach_status(fixture):
    control, owners = fixture
    control.checkbox.setChecked(True)
    assert control.configure({})
    owners[0].complete(error=RuntimeError('private-path-and-api-key'))
    control.tick()
    assert 'private' not in control.status.text()
    assert control.status.text() == 'The photo could not be completed.'


def test_uncertain_restart_is_visible_and_has_no_confirmation_shortcut(fixture):
    control, owner, dialog = ready(fixture)
    value = {**owner.value, 'configured': False, 'halted': True,
             'jobs': [{'id': 'restarted', 'state': 'uncertain', 'error': 'UNCERTAIN', 'output': None}]}
    owner.ready, owner.halted = False, True
    control._receive_snapshot(value)
    assert not control.ready and not control.settled
    assert 'reconciliation' in control.status.text()
    assert not dialog.apply_button.isEnabled() and not dialog.request_button.isEnabled()
    assert dialog.cleanup_button.isEnabled()
    assert all(operation != 'reconcile' for operation, payload, future in owner.requests)
    assert control.retry_cleanup()
    assert owner.requests[-1][0] == 'retry_cleanup'


def test_owned_thumbnail_and_auto_hide_leave_other_jobs_running(fixture):
    control, owner, dialog = ready(fixture)
    value = {**owner.value, 'autoCloseSeconds': 1, 'jobs': [
        {'id': 'done', 'state': 'ready', 'output': {'token': 'a' * 32 + '.png'}, 'etaSeconds': 2,
         'caption': 'A native photo caption.', 'emotion': 'sayang'},
        {'id': 'active', 'state': 'generating', 'output': None,
         'progress': {'percentage': 50}, 'etaSeconds': None}]}
    owner.value = value
    control._receive_snapshot(value)
    assert '50%' in dialog.jobs.item(1).text() and 'ETA unknown' in dialog.jobs.item(1).text()
    assert 'ETA 2s' in dialog.jobs.item(0).text()
    assert dialog.result_status.text() == 'A native photo caption.\nEmotion: sayang'
    assert owner.requests[-1][:2] == ('read_image', {'token': 'a' * 32 + '.png'})
    image = QImage(16, 16, QImage.Format.Format_RGB888)
    image.fill(0x209040)
    owner.complete(image)
    control.tick()
    assert dialog.image.pixmap() is not None
    dialog._auto_hide_at = time.monotonic() - 1
    dialog.tick()
    assert dialog.isVisible()
    dialog.snapshot = {**value, 'jobs': value['jobs'][:1]}
    dialog.tick()
    assert not dialog.isVisible()
    assert all(operation != 'cancel' for operation, payload, future in owner.requests)


def test_manual_window_close_requests_cancellation_without_join(fixture):
    control, owner, dialog = ready(fixture)
    dialog.close()
    assert owner.requests[-1][:2] == ('cancel', {'job_id': None})
    assert owner.close_calls == []
    assert not control.shutdown(0)
    assert owner in control.retained_owners and not control.checkbox.isEnabled()
    assert all(value == 0 for value in owner.close_calls)


def test_newest_ready_photo_caption_does_not_regress_to_older_result(fixture):
    control, owner, dialog = ready(fixture)
    newest = 'b' * 32 + '.png'
    snapshot = {**owner.value, 'jobs': [
        {'id': 'old', 'state': 'ready', 'caption': 'Old caption.',
         'output': {'token': 'a' * 32 + '.png'}},
        {'id': 'pending', 'state': 'generating', 'caption': 'Never publish this.'},
        {'id': 'newest', 'state': 'ready', 'caption': 'Newest caption.',
         'output': {'token': newest}, 'emotion': 'netral'}]}
    control._receive_snapshot(snapshot)
    control._receive_snapshot(snapshot)
    assert dialog.result_status.text() == 'Newest caption.\nEmotion: netral'
    assert [payload for operation, payload, _ in owner.requests if operation == 'read_image'] == [{'token': newest}]


def _photo(job_id, letter):
    return {'id': job_id, 'state': 'ready', 'caption': f'Caption for {job_id}.',
            'output': {'token': letter * 32 + '.png'}}


def test_history_selection_survives_polling_and_discards_stale_thumbnails(fixture):
    control, owner, dialog = ready(fixture)
    first, second, latest = _photo('first', 'a'), _photo('second', 'b'), _photo('latest', 'c')
    owner.value = {**owner.value, 'autoCloseSeconds': 30, 'jobs': [first, second]}
    control._receive_snapshot(owner.value)
    stale = owner.requests[-1][2]
    assert owner.requests[-1][:2] == ('read_image', {'token': second['output']['token']})
    dialog.jobs.setCurrentRow(0)
    selected = owner.requests[-1][2]
    assert owner.requests[-1][:2] == ('read_image', {'token': first['output']['token']})
    owner.value = {**owner.value, 'jobs': [second, first, latest]}
    control._receive_snapshot(owner.value)
    assert dialog.jobs.currentRow() == 1
    assert dialog.result_status.text() == 'Caption for first.'
    image = QImage(11, 12, QImage.Format.Format_RGB888)
    image.fill(0x209040)
    selected.set_result(image)
    control.tick()
    assert dialog.image.pixmap().width() == 11
    assert dialog._auto_hide_at is None
    stale_image = QImage(22, 23, QImage.Format.Format_RGB888)
    stale_image.fill(0x409020)
    stale.set_result(stale_image)
    control.tick()
    assert dialog.image.pixmap().width() == 11
    assert len([operation for operation, _, _ in owner.requests if operation == 'read_image']) == 2


def test_save_and_copy_use_selected_original_and_stale_copy_does_not_change_clipboard(
        fixture, monkeypatch, tmp_path):
    control, owner, dialog = ready(fixture)
    old, newest = _photo('old', 'a'), _photo('newest', 'b')
    old['output']['token'] = 'a' * 32 + '.webp'
    owner.value = {**owner.value, 'jobs': [old, newest]}
    control._receive_snapshot(owner.value)
    image = QImage(17, 18, QImage.Format.Format_RGB888)
    image.fill(0x209040)
    owner.complete(image)
    control.tick()
    dialog.jobs.setCurrentRow(0)
    owner.complete(image)
    control.tick()

    selected_path = str(tmp_path / 'export')
    choices = []
    def choose(_parent, _title, suggested, file_filter, **options):
        choices.append((suggested, file_filter, options))
        return selected_path, file_filter
    monkeypatch.setattr(QFileDialog, 'getSaveFileName', choose)
    assert dialog.save_image()
    assert owner.requests[-1][:2] == ('save_image', {
        'token': old['output']['token'], 'path': selected_path + '.webp'})
    assert choices[0][:2] == ('amika-photo.webp', 'WebP (*.webp)')
    owner.complete(True)
    control.tick()
    assert 'Photo saved.' in dialog.result_status.text()

    copied = []
    monkeypatch.setattr(QApplication, 'clipboard', lambda: SimpleNamespace(setImage=copied.append))
    assert dialog.copy_image()
    assert owner.requests[-1][:2] == ('copy_image', {'token': old['output']['token']})
    owner.complete(image)
    control.tick()
    assert copied == [image]
    assert 'Photo copied.' in dialog.result_status.text()
    assert dialog.copy_image()
    stale = owner.requests[-1][2]
    dialog.jobs.setCurrentRow(1)
    stale.set_result(image)
    control.tick()
    assert copied == [image]
    assert dialog.result_status.text() == 'Caption for newest.'
