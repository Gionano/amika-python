"""Native engine review drafts, exact consent and stale result admission."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_manifest import EngineComponent, make_manifest
from amika.setup.engine_plan import build_engine_plan
from amika.setup.engine_runtime import EngineSettingsRuntimeError, plan_snapshot
from amika.ui.engine_settings_form import EngineSettingsForm
from test_engine_catalog import bundled_catalog_fixture


def wire(engine='sdcpp', variant=None):
    chosen = variant or 'vulkan' if engine == 'sdcpp' else ''
    roles = ('runtime', 'diffusion', 'vae', 'text_encoder') if engine == 'sdcpp' else (
        'runtime', 'node', 'package', 'diffusion', 'vae', 'text_encoder')
    if chosen == 'cuda12':
        roles += ('runtime_library',)
    components = tuple(EngineComponent(role, role, f'https://example.test/{role}', 'a' * 64,
                       5, 'MIT', 'https://example.test/license', 'file', role + '.bin',
                       True, (engine,), role, variant=chosen if role in ('runtime', 'runtime_library') else '',
                       version='1.0') for role in roles)
    return plan_snapshot(build_engine_plan(make_manifest(components), engine,
                         EngineHardware(gpu_vendor='nvidia' if chosen == 'cuda12' else 'unknown',
                                        free_bytes=10**12), variant=variant))


class Runtime(QObject):
    event = Signal(object)

    def __init__(self):
        super().__init__()
        self.busy = self.work_pending = False
        self.calls, self.closed, self.retained_owners = [], False, ()

    def submit(self, operation, **payload):
        if self.work_pending or self.busy and operation not in ('recover', 'cleanup'):
            raise EngineSettingsRuntimeError('BUSY')
        self.calls.append((operation, deepcopy(payload)))
        self.busy = self.work_pending = True
        return str(len(self.calls))

    def cancel(self):
        return True

    def close(self):
        self.closed = True
        return not self.busy

    def shutdown(self, timeout):
        return self.close()

    def complete(self, status='ok', value=None, code='OK', *, still_pending=False):
        self.busy = self.work_pending = still_pending
        operation, _ = self.calls[-1]
        self.event.emit({'request_id': str(len(self.calls)), 'operation': operation,
                         'status': status, 'value': value, 'code': code})


@pytest.fixture
def form():
    application = QApplication.instance() or QApplication([])
    runtime = Runtime()
    widget = EngineSettingsForm(runtime=runtime)
    assert widget.choices() == {'engine': 'comfyui', 'variant': 'auto'}
    widget.engine.setCurrentIndex(widget.engine.findData('sdcpp'))
    yield widget
    widget.close_runtime()
    widget.deleteLater()
    runtime.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    application.processEvents()


def accept(widget):
    widget.license_consent.setChecked(True)
    widget.download_consent.setChecked(True)


def test_constructor_and_lexical_review_never_do_filesystem_work(form, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Native form performed I/O')
    with monkeypatch.context() as patch:
        for method in ('open', 'read_text', 'stat', 'exists', 'resolve', 'is_dir'):
            patch.setattr(Path, method, forbidden)
        assert form.runtime.calls == []
        assert form.choices() == {'engine': 'sdcpp', 'variant': 'auto'}
        assert form.set_plan(wire())
        assert not form.install_button.isEnabled()
        form.set_language('id')
        assert 'Unduhan:' in form.summary.toPlainText()
    assert form.runtime.calls == []


def test_local_selection_invalidates_review_and_only_sends_paths_to_worker(form, monkeypatch):
    from amika.ui.engine_settings_form import QFileDialog

    form.engine.setCurrentIndex(form.engine.findData('comfyui'))
    assert form.set_plan(wire('comfyui'))
    accept(form)
    path = 'D:/opt-in/model.gguf'
    monkeypatch.setattr(QFileDialog, 'getOpenFileNames', lambda *args: ([path], ''))
    form.local_models_button.click()
    assert form.plan is None and not form.download_consent.isChecked()
    events = []
    form.action_requested.connect(lambda operation, payload: events.append((operation, payload)))
    assert form.request_plan()
    assert form.runtime.calls[-1] == ('plan', {**form.choices(), 'local_paths': (path,)})
    assert events == [('plan', form.choices())]


def test_install_requires_exact_license_and_download_consents_for_current_digest(form):
    value = wire()
    assert form.set_plan(value)
    assert not form.request_install()
    form.download_consent.setChecked(True)
    assert not form.request_install()
    accept(form)
    assert form.install_button.isEnabled() and form.request_install()
    operation, payload = form.runtime.calls[-1]
    assert operation == 'install' and payload == {
        'plan_digest': value['digest'], 'accepted_license_keys': tuple(
            item['key'] for item in value['licenses']), 'download_consent': True}
    assert not form.install_button.isEnabled() and form.cancel_button.isEnabled()


def test_pause_waits_for_worker_then_resumes_the_same_approved_plan(form):
    assert form.set_plan(wire())
    accept(form)
    assert form.request_install() and not form.pause()
    first = form.runtime.calls[-1]
    form.runtime.event.emit(dict(request_id='1', operation='install', status='progress',
        value=dict(phase='downloading', component_id='runtime', downloaded_bytes=5, total_bytes=20,
                   bytes_per_second=3, eta_seconds=5)))
    assert form.transfer.bar.value() == 25 and '00:05' in form.transfer.details.text()
    assert form.pause_button.isEnabled() and form.pause()
    assert not form.pause_button.isEnabled() and not form.pause() and not form.request_install()
    form.runtime.complete('cancelled', code='CANCELLED')
    assert form.transfer.phase.text().startswith('Paused') and form.transfer.bar.value() == 25
    assert form.install_button.text() == 'Resume' and form.request_install()
    assert form.runtime.calls == [first, first]
    form.runtime.complete('failed', code='FAILED')
    assert form.install_button.text() == 'Retry'
    assert form.request_plan() and not form.download_consent.isChecked()
    assert not form.license_consent.isChecked() and not form.request_install()


def test_bundled_terms_show_the_reviewed_text_and_reject_altered_projection(form):
    terms = 'Exact fixture terms\r\nSecond line.\r\n'
    raw = terms.encode('utf-8')
    contract, components = bundled_catalog_fixture(terms_sha256=sha256(raw).hexdigest(),
                                                   terms_size=len(raw))
    manifest = make_manifest(components, schema_version=4, contracts=(contract,))
    plan = build_engine_plan(manifest, 'bge', EngineHardware(free_bytes=10**12), 'cpu')
    form.engine.setCurrentIndex(form.engine.findData('bge'))
    value = plan_snapshot(plan, bundled_terms=terms)
    assert form.set_plan(value)
    assert 'Exact fixture terms\nSecond line.' in form.summary.toPlainText()
    assert 'Exact fixture terms' in form.license_area.toPlainText()
    assert form.license_area.isReadOnly() and not form.license_options.toggle.isChecked()
    accept(form)
    assert not form.install_button.isEnabled()
    modified = deepcopy(value)
    next(item for item in modified['licenses'] if 'bundled_terms' in item)['bundled_terms'] += '!'
    assert not form.set_plan(modified)


def test_every_review_resets_consent_even_for_the_same_digest(form):
    value = wire()
    assert form.set_plan(value)
    accept(form)
    assert form.install_button.isEnabled()
    assert form.set_plan(value)
    assert not form.download_consent.isChecked()
    assert not form.license_consent.isChecked()
    assert not form.install_button.isEnabled()


def test_engine_variant_edits_invalidate_review_and_exact_acceptance(form):
    assert form.set_plan(wire())
    accept(form)
    form.engine.setCurrentIndex(form.engine.findData('comfyui'))
    assert form.plan is None and not form.download_consent.isChecked()
    form.engine.setCurrentIndex(form.engine.findData('sdcpp'))
    assert form.variant.currentData() == 'auto' and form.variant.isEnabled()
    assert not form.install_button.isEnabled()
    form.variant.setCurrentIndex(form.variant.findData('vulkan'))
    assert form.request_plan()
    assert form.runtime.calls[-1] == ('plan', {'engine': 'sdcpp', 'variant': 'vulkan'})


def test_stale_plan_completion_never_replaces_new_selection(form):
    assert form.request_plan()
    form.engine.setCurrentIndex(form.engine.findData('bge'))
    form.runtime.complete(value=wire())
    assert form.plan is None and form.engine.currentData() == 'bge'
    assert not form.install_button.isEnabled()


def test_cancelled_install_retains_busy_buttons_then_allows_recovery(form):
    assert form.set_plan(wire())
    accept(form)
    assert form.request_install()
    form.runtime.complete('cancelled', code='CANCELLED', still_pending=True)
    assert not form.recover_button.isEnabled() and not form.inspect_button.isEnabled()
    assert 'worker exit' in form.status.text()
    form.runtime.work_pending = False
    form.runtime.busy = True
    form._poll()
    assert form.recover_button.isEnabled() and not form.inspect_button.isEnabled()
    assert form.request_recovery()
    assert form.runtime.calls[-1][0] == 'recover'


def test_blocked_bge_plan_shows_separate_interpreter_gate_and_cannot_install(form):
    form.engine.setCurrentIndex(form.engine.findData('bge'))
    value = wire('bge')
    assert form.set_plan(value)
    accept(form)
    assert 'separate CPython' in form.summary.toPlainText()
    assert not form.request_install() and not form.install_button.isEnabled()
    assert form.inspect_button.isEnabled()


@pytest.mark.parametrize('engine,roles,blocker,english,indonesian', [
    ('comfyui', ('runtime', 'node', 'package', 'diffusion', 'vae', 'text_encoder'),
     'COMFYUI_BOOTSTRAP_UNAVAILABLE',
     'Managed ComfyUI environment setup is currently unavailable.',
     'Penyiapan lingkungan ComfyUI terkelola belum tersedia.'),
    ('bge', ('interpreter', 'package', 'embedding', 'service'),
     'MEMORY_BOOTSTRAP_UNAVAILABLE',
     'Managed memory environment setup is currently unavailable.',
     'Penyiapan lingkungan memori terkelola belum tersedia.'),
])
def test_all_catalog_role_labels_cannot_enable_unimplemented_installation(
        form, engine, roles, blocker, english, indonesian):
    components = tuple(EngineComponent(role, role, f'https://example.test/{role}', 'a' * 64,
                       5, 'MIT', 'https://example.test/license', 'file', role + '.bin',
                       True, (engine,), role, version='1.0') for role in roles)
    plan = build_engine_plan(make_manifest(components), engine, EngineHardware(free_bytes=10**12))
    value = plan_snapshot(plan)
    assert value['blockers'] == [blocker]
    form.engine.setCurrentIndex(form.engine.findData(engine))
    assert form.set_plan(value)
    accept(form)
    assert english in form.summary.toPlainText()
    assert not form.install_button.isEnabled() and not form.request_install()
    assert form.inspect_button.isEnabled() and form.recover_button.isEnabled()
    form.set_language('id')
    assert indonesian in form.summary.toPlainText()
    assert not form.install_button.isEnabled() and not form.request_install()
    assert not form.runtime.calls


def test_admitted_installation_has_no_startup_or_device_acceptance_claim(form):
    assert form.set_plan(wire())
    accept(form)
    assert form.request_install()
    form.runtime.complete(value={'kind': 'installation', 'installed': True, 'engine': 'sdcpp',
                                 'operation': 'install', 'digest': form.plan['digest']})
    assert 'files and receipts were verified' in form.status.text()
    assert 'startup is a separate check' in form.status.text()
    assert form.runtime.calls[-1][0] == 'install'


@pytest.mark.parametrize('change', [
    lambda value: value.update(ready=False),
    lambda value: value['licenses'][0].update(url='https://user:password@example.test/'),
    lambda value: value.update(digest='bad'),
    lambda value: value.update(extra='private'),
])
def test_public_form_rejects_malformed_or_spoofed_review_projection(form, change):
    value = wire()
    change(value)
    assert not form.set_plan(value)
    assert form.plan is None and not form.install_button.isEnabled()


def test_unknown_request_events_cannot_publish_a_plan(form):
    assert form.request_plan()
    form.runtime.event.emit({'request_id': 'unknown', 'operation': 'plan',
                             'status': 'ok', 'value': wire(), 'code': 'OK'})
    assert form.plan is None
    form.runtime.complete(value=wire())
    assert form.plan is not None and not form.download_consent.isChecked()


def test_uncertain_hardware_cleanup_remains_available_without_reviewed_plan(form):
    assert form.plan is None
    form.runtime.retained_owners = (object(),)
    form.runtime.busy, form.runtime.work_pending = True, False
    form._poll()
    assert form.recover_button.isEnabled() and not form.plan_button.isEnabled()
    assert form.request_recovery()
    assert form.runtime.calls[-1] == ('cleanup', {})
    form.runtime.retained_owners = ()
    form.runtime.complete()
    assert form.plan_button.isEnabled() and form.recover_button.isEnabled()
    assert form.request_recovery()
    assert form.runtime.calls[-1] == ('recover_review', {'engine': 'sdcpp', 'variant': 'auto'})


def test_recovered_plan_displays_saved_and_current_hardware_separately(form):
    value = wire()
    value['restored'] = True
    value['review_hardware']['free_bytes'] -= 1024
    assert form.set_plan(value)
    text = form.summary.toPlainText()
    assert 'saved evidence' in text and 'Current review:' in text
    assert str(value['hardware']['free_bytes']) in text
    assert str(value['review_hardware']['free_bytes']) in text


def test_current_hardware_blockers_only_disable_install_of_recovered_plan(form):
    value = wire()
    value['restored'], value['ready'] = True, False
    value['review_blockers'] = ['NVIDIA_GPU_REQUIRED']
    value['review_hardware']['gpu_vendor'] = 'any'
    assert form.set_plan(value)
    accept(form)
    assert not form.install_button.isEnabled()
    assert form.inspect_button.isEnabled() and form.recover_button.isEnabled()
    assert 'requires an NVIDIA GPU' in form.summary.toPlainText()


def test_idle_recovery_without_plan_restores_review_and_clears_all_consents(form):
    assert form.plan is None and form.recover_button.isEnabled()
    assert not form.inspect_button.isEnabled() and not form.install_button.isEnabled()
    assert form.request_recovery()
    assert form.runtime.calls == [('recover_review', {'engine': 'sdcpp', 'variant': 'auto'})]
    assert 'restoring its reviewed plan' in form.status.text()
    value = wire()
    value['restored'] = True
    value['review_hardware']['free_bytes'] -= 1024
    form.runtime.complete(value=value)
    assert form.plan['digest'] == value['digest']
    assert not form.download_consent.isChecked()
    assert not form.license_consent.isChecked()
    assert not form.install_button.isEnabled() and form.inspect_button.isEnabled()
    assert 'approve its downloads again' in form.status.text()
    form.set_language('id')
    assert 'setujui kembali unduhannya' in form.status.text()
    assert form.runtime.calls[-1][0] == 'recover_review'


def test_recovered_cuda_review_preserves_original_variant_and_current_blockers(form):
    assert form.request_recovery()
    value = wire('sdcpp', 'cuda12')
    value['restored'], value['ready'] = True, False
    value['review_hardware']['gpu_vendor'] = 'any'
    value['review_hardware']['free_bytes'] -= 1024
    value['review_blockers'] = ['NVIDIA_GPU_REQUIRED']
    form.runtime.complete(value=value)
    assert form.plan['digest'] == value['digest'] and form.plan['variant'] == 'cuda12'
    assert not form.install_button.isEnabled()
    assert form.inspect_button.isEnabled() and form.recover_button.isEnabled()
    assert 'verification and recovery remain available' in form.status.text()
    form.set_language('id')
    assert 'verifikasi dan pemulihan tetap tersedia' in form.status.text()


def test_recovery_respects_explicit_current_variant_choice(form):
    form.variant.setCurrentIndex(form.variant.findData('vulkan'))
    assert form.request_recovery()
    assert form.runtime.calls[-1] == ('recover_review', {'engine': 'sdcpp', 'variant': 'vulkan'})


def test_stale_recovery_completion_cannot_rebase_new_engine_selection(form):
    assert form.request_recovery()
    form.engine.setCurrentIndex(form.engine.findData('bge'))
    form.runtime.complete(value=wire())
    assert form.plan is None and form.engine.currentData() == 'bge'
    assert not form.install_button.isEnabled() and form.recover_button.isEnabled()


@pytest.mark.parametrize('method', ['close_runtime', 'shutdown'])
def test_closed_form_rejects_queued_matching_recovery_success(form, method):
    assert form.request_recovery()
    request = deepcopy(form._request)
    getattr(form, method)()
    form.runtime.complete(value=wire())
    assert form._request is None and form.revision > request['revision'] and form.plan is None
    assert not form.set_plan(wire()) and not form.request_recovery()
    for button in (form.plan_button, form.install_button, form.inspect_button,
                   form.recover_button, form.cancel_button):
        assert not button.isEnabled()
    assert form.runtime.calls == [('recover_review', {'engine': 'sdcpp', 'variant': 'auto'})]


@pytest.mark.parametrize('code,english,indonesian', [
    ('LOCK_BUSY', 'Another engine operation owns this work.', 'Operasi mesin lain masih memiliki pekerjaan ini.'),
    ('LOCK_UNKNOWN', 'Existing files were preserved.', 'Berkas yang ada dipertahankan.'),
])
def test_recovery_lock_failure_is_safe_translated_and_retryable(form, code, english, indonesian):
    assert form.request_recovery()
    form.runtime.complete('failed', code=code)
    assert english in form.status.text() and form.plan is None
    assert form.recover_button.isEnabled() and not form.install_button.isEnabled()
    form.set_language('id')
    assert indonesian in form.status.text()
