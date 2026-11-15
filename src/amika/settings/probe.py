"""Fresh native settings/DPAPI diagnostic with explicit HTTP and avatar fixtures."""

import asyncio
from copy import deepcopy
import json
import struct
import zipfile
import zlib
from pathlib import Path
from threading import Event, Thread, get_ident
import time
from types import SimpleNamespace

import httpx
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.avatar.file_worker import AvatarFileResult
from amika.avatar.physics import _pin_cache
from amika.avatar.settings_runtime import AvatarSettingsRuntime
from amika.conversation.probe import _selection
from amika.core.paths import AppPaths
from amika.providers.registry import ProviderRegistry
from amika.setup.progress import SetupProgress
from amika.ui.probe_cleanup import dispose_probe_roots
from amika.ui.settings_window import SettingsWindow
from amika.ui.setup_window import SetupWindow
from .runtime import SettingsRuntime
from .secrets import SecretStore
from .service import SettingsService


_KEYS = ('settings-private-initial', 'settings-private-replacement', 'settings-private-test')
_URLS = tuple('https://settings-' + name + '.invalid/v1' for name in ('first', 'second', 'third'))
_CHECKS = (
    'opening_has_no_provider_or_device_work', 'required_language_checkpoint',
    'draft_credentials_remain_private', 'explicit_required_provider_test',
    'real_dpapi_required_chat', 'optional_skip_checkpoint', 'restart_earliest_unfinished_step',
    'optional_save_preserves_other_features', 'optional_restart_without_asset_discovery',
    'independent_dirty_form_version', 'stale_form_conflict_preserves_draft',
    'selected_reload_preserves_other_drafts', 'origin_change_requires_explicit_secret_action',
    'origin_replacement_is_dpapi_bound', 'explicit_origin_secret_deletion',
    'explicit_editor_test_never_saves_draft', 'edited_test_retires_late_provider_result',
    'close_cancels_actual_provider_owners', 'storage_and_provider_io_off_gui',
    'public_settings_exclude_credentials', 'status_excludes_private_values',
    'existing_chat_receives_committed_privacy',
    'native_forms_and_avatar_fixture_only', 'all_native_windows_and_workers_closed',
    'all_http_owners_closed_once', 'report_excludes_private_values',
    'avatar_folder_candidates_are_explicit', 'avatar_managed_copy_is_inactive',
    'avatar_save_preserves_provider_drafts', 'avatar_invalid_save_preserves_active',
    'avatar_zip_ambiguity_requires_selection', 'avatar_zip_import_preserves_metadata',
    'avatar_io_off_gui',
)


def run_settings_probe(data_dir, report_path):
    """Return and exclusively publish a value-free report beneath fresh .local data."""
    data, report = _selection(Path(data_dir), Path(report_path))
    app = QApplication.instance() or QApplication(['amika-settings-probe'])
    gui_thread = get_ident()
    paths = AppPaths(data)
    checks = dict.fromkeys(_CHECKS, False)
    windows, runtimes, clients, registries, streams, file_tasks = [], [], [], [], [], []
    storage_threads, provider_threads, requests = [], [], []
    avatar_threads, avatar_runtimes = [], []
    held_entered, held_release = Event(), Event()
    stage = 'opening'
    result = {'valid': False, 'checks': checks, 'provider_fixture': True,
              'real_provider_contacted': False, 'avatar_validation_fixture': True,
              'chat_document_propagation_fixture': True,
              'avatar_rendering_verified': False, 'physical_device_verified': False,
              'full_feature_parity': False, 'migration_accepted': False, 'release_accepted': False}

    class Service(SettingsService):
        def read(self):
            storage_threads.append(get_ident())
            return super().read()

        def save_form(self, *args):
            storage_threads.append(get_ident())
            return super().save_form(*args)

        def preview_form(self, *args):
            storage_threads.append(get_ident())
            return super().preview_form(*args)

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, held):
            self.held, self.closed = held, False
            streams.append(self)

        async def __aiter__(self):
            if self.held:
                held_entered.set()
                while not held_release.is_set():
                    await asyncio.sleep(.005)
            event = {'choices': [{'delta': {'content': 'Fixture connection verified.'}}]}
            yield ('data: ' + json.dumps(event) + '\n\n').encode()
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            self.closed = True

    class Registry:
        def __init__(self, document, resolver):
            self.phase, self.closed = len(registries), False
            self.close_calls = 0
            registries.append(self)

            async def handle(request):
                provider_threads.append(get_ident())
                requests.append({'phase': self.phase,
                                 'authorized': request.headers.get('authorization') ==
                                 'Bearer ' + (_KEYS[0] if self.phase == 0 else _KEYS[2])})
                return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                                      stream=Bytes(self.phase >= 2))

            self.client = httpx.AsyncClient(transport=httpx.MockTransport(handle), trust_env=False)
            clients.append(self.client)
            self.registry = ProviderRegistry(document, resolver, client=self.client)

        def get(self, slot):
            return self.registry.get(slot)

        def status(self, slot):
            return self.registry.status(slot)

        async def aclose(self):
            self.close_calls += 1
            await self.registry.aclose()
            await self.client.aclose()
            self.closed = True

    def runtime_factory(selected):
        owner = SettingsRuntime(selected, service_factory=Service, registry_factory=Registry)
        runtimes.append(owner)
        return owner

    def avatar_runtime_factory(parent, *, root):
        from amika.avatar.import_store import discover_avatar, import_avatar
        from amika.avatar.selection_store import read_avatar_settings, save_avatar_settings

        def tracked(function):
            def perform(*args, **kwargs):
                avatar_threads.append(get_ident())
                return function(*args, **kwargs)
            return perform

        owner = AvatarSettingsRuntime(parent, root=root, discover=tracked(discover_avatar),
            importer=tracked(import_avatar), reader=tracked(read_avatar_settings),
            saver=tracked(save_avatar_settings))
        avatar_runtimes.append(owner)
        return owner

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

        def save(self, selection):
            self.saved.emit(deepcopy(selection))

        def cancel(self):
            pass

        def close(self):
            self.closed = True

        def shutdown(self, timeout):
            self.closed = True
            return True

    class AvatarTask:
        """Fixture validation only; an actual owned thread persists its checkpoint."""
        def __init__(self, operation, args, *, timeout):
            self.result = None
            self.cancelled = Event()
            file_tasks.append(self)

            def perform():
                try:
                    selected = Path(args[1] if operation == 'setup_avatar_save' else args[0])
                    if operation == 'setup_avatar_save' and not self.cancelled.is_set():
                        SetupProgress(AppPaths(args[0])).complete('avatar', avatarPath=str(selected))
                    self.result = AvatarFileResult(True, 'ok', SimpleNamespace(path=selected))
                except Exception:
                    self.result = AvatarFileResult(False, 'worker_failed', None)

            self.thread = Thread(target=perform, name='AmikaSettingsAvatarFixture', daemon=True)
            self.thread.start()

        @property
        def stopped(self):
            return not self.thread.is_alive()

        def poll(self):
            return self.stopped

        def cancel(self):
            self.cancelled.set()

        def close(self, timeout=3):
            self.thread.join(timeout)
            return self.stopped

    class ChatOwner:
        """Observe committed document delivery without starting chat or capture."""
        def __init__(self):
            self.applied = []
            self._closing = False

        def apply_settings(self, document):
            self.applied.append(deepcopy(document))

        request_settings_apply = apply_settings

        def close(self):
            self._closing = True

        def shutdown(self, timeout):
            self.close()
            return True

    def pump():
        app.processEvents()
        for window in windows:
            if isinstance(window, SettingsWindow):
                if not window.closed:
                    window.tick()
            elif not window._closing:
                window._poll_settings()
                window._poll_avatar_save()
                window._poll_resume_avatar()

    def wait(predicate):
        deadline = time.monotonic() + 20
        while not predicate():
            if time.monotonic() >= deadline:
                raise RuntimeError('The native settings fixture did not settle.')
            pump()
            time.sleep(.002)
        pump()

    def wizard():
        window = SetupWindow(paths, runtime_factory=runtime_factory,
                             preferences_factory=Preferences, filetask_factory=AvatarTask,
                             avatar_runtime_factory=avatar_runtime_factory)
        windows.append(window)
        window.show()
        wait(lambda: window._settings_ready and window._settings_pending is None
             and not window.avatar_runtime.busy)
        return window

    def finish_step(window, step, *, skip=False):
        previous = window.document['version']
        window._save_optional(step, advance=False, skip=skip)
        wait(lambda: window._settings_pending is None and window.document['version'] > previous)

    def select(window, step):
        window.tabs.setCurrentIndex(window._steps.index(step))
        return window.forms.form(step)

    def save_form(window):
        assert window.save_selected()
        wait(lambda: window._pending is None)

    try:
        first = wizard()
        checks['opening_has_no_provider_or_device_work'] = (not registries and not requests
            and first.avatar_session is None and first.playback_player.worker is None)
        first.language_choice.setCurrentIndex(first.language_choice.findData('en'))
        first.next()
        wait(lambda: first.currentId() == first._avatar_page_id)
        checks['required_language_checkpoint'] = (first.document['ui']['language'] == 'en'
            and first.state['language'] == 'en' and 'language' in first.state['completedSteps'])
        avatar_source = data / 'fixture-avatar'
        with _pin_cache(data, create=True):
            avatar_source.mkdir()
            avatar_path = avatar_source / 'Witch.model3.json'
            metadata = b'{"Version":3,"FileReferences":{"Moc":"fixture.moc3","Textures":["texture.png"]}}'
            avatar_path.write_bytes(metadata)
            (avatar_source / 'fixture.moc3').write_bytes(b'fixture-moc-data')
            def chunk(kind, contents):
                return struct.pack('!I', len(contents)) + kind + contents + struct.pack('!I', zlib.crc32(kind + contents))
            png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('!IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
                   + chunk(b'IDAT', zlib.compress(b'\0\0\0\0\xff')) + chunk(b'IEND', b''))
            (avatar_source / 'texture.png').write_bytes(png)
        first.avatar_path.setText(str(avatar_path))
        first.next()
        wait(lambda: first.currentId() == first._chat_page_id)
        stage = 'required_chat'
        first.base_url.setText(_URLS[0])
        first.chat_model.setText('settings-fixture-model')
        first.api_key.setText(_KEYS[0])
        checks['draft_credentials_remain_private'] = (not paths.secrets_file.exists() and not requests)
        assert first._test_provider()
        wait(lambda: first.test_future is None)
        checks['explicit_required_provider_test'] = (len(requests) == 1
            and requests[0]['authorized'] and 'succeeded' in first.test_status.text())
        first.next()
        wait(lambda: first.currentId() == first._optional_page_ids['voice'])
        secrets = SecretStore(paths)
        origin = _URLS[0].removesuffix('/v1')
        checks['real_dpapi_required_chat'] = (secrets.get('setup-chat', origin) == {'apiKey': _KEYS[0]}
            and json.loads(paths.secrets_file.read_text())['backend'] == 'windows-dpapi'
            and all(key.encode() not in paths.secrets_file.read_bytes() for key in _KEYS)
            and first.api_key.text() == '')
        finish_step(first, 'voice', skip=True)
        first.next()
        wait(lambda: first.currentId() == first._optional_page_ids['hearing'])
        finish_step(first, 'hearing', skip=True)
        checks['optional_skip_checkpoint'] = (all(step in first.state['completedSteps']
            for step in ('voice', 'hearing')) and not first.document['preferences']['voiceEnabled']
            and not first.document['preferences']['pttEnabled'])
        first.close()
        assert first.shutdown_avatar_loading(3)
        stage = 'restart'
        second = wizard()
        wait(lambda: second.currentId() == second._optional_page_ids['vision'])
        checks['restart_earliest_unfinished_step'] = ('vision' not in second.state['completedSteps']
            and second.language == 'en' and second.chat_model.text() == 'settings-fixture-model'
            and second.avatar_session is None and second.playback_player.worker is None)
        finish_step(second, 'vision', skip=True)
        second.next()
        wait(lambda: second.currentId() == second._optional_page_ids['pap'])
        pap = second.optional_forms.form('pap')
        selected_paths = (data / 'private-selected-card.json', data / 'private-selected-reference.png')
        pap.files['cardPath'].setText(str(selected_paths[0]))
        pap.files['referencePath'].setText(str(selected_paths[1]))
        pap.preset.setCurrentIndex(pap.preset.findData('hemat'))
        pap.daily_limit.setValue(7)
        finish_step(second, 'pap')
        second.next()
        wait(lambda: second.currentId() == second._optional_page_ids['memory'])
        memory = second.optional_forms.form('memory')
        memory.checkboxes['memoryEnabled'].setChecked(True)
        writer = memory.slots['memoryWriter']
        writer.mode.setCurrentIndex(writer.mode.findData('follow'))
        memory.embedding_device.setCurrentIndex(memory.embedding_device.findData('cpu'))
        finish_step(second, 'memory')
        second.next()
        wait(lambda: second.currentId() == second._optional_page_ids['privacy'])
        chat_owner = ChatOwner()
        second._chat_owners.append(chat_owner)
        second.optional_forms.form('privacy').checkboxes['cameraCaptureAllowed'].setChecked(True)
        finish_step(second, 'privacy')
        checks['optional_save_preserves_other_features'] = (second.document['preferences']['memoryEnabled']
            and not second.document['preferences']['papEnabled']
            and second.document['images']['preset'] == 'hemat'
            and second.document['images']['dailyLimit'] == 7 and len(requests) == 1)
        stage = 'editor_drafts'
        editor = SettingsWindow(paths, language='en', runtime_factory=runtime_factory,
                                avatar_runtime_factory=avatar_runtime_factory)
        editor.saved.connect(second._settings_editor_saved)
        windows.append(editor)
        editor.show()
        wait(lambda: editor.ready and not editor.busy and editor._avatar_ready)
        checks['optional_restart_without_asset_discovery'] = (editor.document['preferences']['memoryEnabled']
            and editor.document['memory']['embeddingDevice'] == 'cpu'
            and editor.document['images']['cardPath'] == str(selected_paths[0])
            and not any(path.exists() for path in selected_paths) and avatar_path.is_file() and len(requests) == 1)
        memory = editor.forms.form('memory')
        captured = editor._versions['memory']
        memory.checkboxes['memoryEnabled'].setChecked(False)
        privacy = select(editor, 'privacy')
        privacy.checkboxes['cameraCaptureAllowed'].setChecked(False)
        save_form(editor)
        checks['existing_chat_receives_committed_privacy'] = (len(chat_owner.applied) >= 2
            and chat_owner.applied[0]['preferences']['cameraCaptureAllowed']
            and not chat_owner.applied[-1]['preferences']['cameraCaptureAllowed']
            and chat_owner.applied[-1]['version'] == editor.document['version'])
        checks['independent_dirty_form_version'] = (memory.dirty
            and not memory.checkboxes['memoryEnabled'].isChecked()
            and editor._versions['memory'] == captured
            and editor._versions['privacy'] == editor.document['version'])
        select(editor, 'memory')
        before = paths.settings_file.read_bytes()
        save_form(editor)
        checks['stale_form_conflict_preserves_draft'] = ('changed' in editor.status.text()
            and memory.dirty and paths.settings_file.read_bytes() == before)
        voice = editor.forms.form('voice')
        voice.checkboxes['automaticConversationEnabled'].setChecked(True)
        assert editor.reload_selected()
        wait(lambda: editor._pending is None)
        checks['selected_reload_preserves_other_drafts'] = (not memory.dirty
            and memory.checkboxes['memoryEnabled'].isChecked() and voice.dirty
            and voice.checkboxes['automaticConversationEnabled'].isChecked())
        select(editor, 'voice')
        assert editor.discard_selected()
        stage = 'avatar_imports'
        avatar = select(editor, 'avatar')
        avatar.source_path.setText(str(avatar_source))
        assert editor.discover_avatar(str(avatar_source))
        wait(lambda: not editor.busy)
        checks['avatar_folder_candidates_are_explicit'] = (avatar.candidates.count() == 1
            and avatar.candidates.currentData() == 'Witch.model3.json')
        original_selection = deepcopy(editor._avatar_snapshot)
        assert editor.import_avatar(str(avatar_source), 'Witch.model3.json')
        wait(lambda: not editor.busy)
        managed_path = Path(avatar.values()['model_path'])
        checks['avatar_managed_copy_is_inactive'] = (managed_path.is_file()
            and managed_path != avatar_path and editor._avatar_snapshot == original_selection
            and managed_path.read_bytes() == metadata)
        voice.checkboxes['automaticConversationEnabled'].setChecked(True)
        public_before, voice_revision = paths.settings_file.read_bytes(), voice.revision
        assert editor.save_selected()
        wait(lambda: not editor.busy)
        checks['avatar_save_preserves_provider_drafts'] = (editor._avatar_snapshot['avatar_path'] == str(managed_path)
            and voice.dirty and voice.revision == voice_revision and paths.settings_file.read_bytes() == public_before)
        before_pair = paths.child('setup-progress.json').read_bytes(), paths.child('avatar-renderer.json').read_bytes()
        avatar.model_path.setText(str(data / 'missing.model3.json'))
        assert editor.save_selected()
        wait(lambda: not editor.busy)
        checks['avatar_invalid_save_preserves_active'] = (before_pair == (
            paths.child('setup-progress.json').read_bytes(), paths.child('avatar-renderer.json').read_bytes())
            and avatar.dirty and editor._avatar_snapshot['avatar_path'] == str(managed_path))
        assert editor.discard_selected()
        archive = data / 'fixture-avatars.zip'
        with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED) as output:
            for prefix in ('first', 'second'):
                for name in ('Witch.model3.json', 'fixture.moc3', 'texture.png'):
                    output.write(avatar_source / name, prefix + '/' + name)
        avatar.source_kind.setCurrentIndex(avatar.source_kind.findData('zip'))
        avatar.source_path.setText(str(archive))
        assert editor.discover_avatar(str(archive))
        wait(lambda: not editor.busy)
        checks['avatar_zip_ambiguity_requires_selection'] = (sum(
            avatar.candidates.itemData(index) is not None for index in range(avatar.candidates.count())) == 2
            and avatar.candidates.currentData() is None and not avatar.import_button.isEnabled())
        assert editor.import_avatar(str(archive), 'second/Witch.model3.json')
        wait(lambda: not editor.busy)
        copied = Path(avatar.values()['model_path'])
        checks['avatar_zip_import_preserves_metadata'] = (copied.read_bytes() == metadata
            and copied.parent.joinpath('fixture.moc3').read_bytes() == b'fixture-moc-data'
            and editor._avatar_snapshot['avatar_path'] == str(managed_path))
        assert editor.discard_selected()
        select(editor, 'voice')
        assert editor.discard_selected()
        stage = 'secret_origins'
        providers = select(editor, 'providers')

        def edit_origin(url, *, key='', delete=False):
            providers.edit_profile.setChecked(True)
            providers.profile_choice.setCurrentIndex(providers.profile_choice.findData('setup-chat'))
            providers.provider_editor.base_url.setText(url)
            providers.provider_editor.api_key.setText(key)
            providers.provider_editor.delete_key.setChecked(delete)

        edit_origin(_URLS[1])
        before = paths.settings_file.read_bytes(), paths.secrets_file.read_bytes()
        save_form(editor)
        checks['origin_change_requires_explicit_secret_action'] = ('credential' in editor.status.text()
            and before == (paths.settings_file.read_bytes(), paths.secrets_file.read_bytes())
            and secrets.get('setup-chat', origin) == {'apiKey': _KEYS[0]})
        providers.provider_editor.api_key.setText(_KEYS[1])
        save_form(editor)
        checks['origin_replacement_is_dpapi_bound'] = (secrets.get('setup-chat', origin) is None
            and secrets.get('setup-chat', _URLS[1].removesuffix('/v1')) == {'apiKey': _KEYS[1]}
            and providers.provider_editor.api_key.text() == '')
        edit_origin(_URLS[2], delete=True)
        save_form(editor)
        checks['explicit_origin_secret_deletion'] = (secrets.get('setup-chat', _URLS[1].removesuffix('/v1')) is None
            and secrets.get('setup-chat', _URLS[2].removesuffix('/v1')) is None)
        stage = 'provider_tests'
        llm = providers.slots['llm']
        llm.mode.setCurrentIndex(llm.mode.findData('edit'))
        llm.api_key.setText(_KEYS[2])
        before = paths.settings_file.read_bytes(), paths.secrets_file.read_bytes()
        assert len(requests) == 1 and editor.test_selected()
        wait(lambda: editor._pending is None)
        checks['explicit_editor_test_never_saves_draft'] = (len(requests) == 2
            and requests[-1]['authorized'] and 'succeeded' in editor.status.text()
            and before == (paths.settings_file.read_bytes(), paths.secrets_file.read_bytes()))
        assert editor.test_selected()
        wait(held_entered.is_set)
        llm.model.setText('cancelled-private-draft-model')
        wait(lambda: editor._pending is None)
        checks['edited_test_retires_late_provider_result'] = (len(requests) == 3
            and streams[-1].closed and 'succeeded' not in editor.status.text())
        held_entered.clear()
        assert editor.test_selected()
        wait(held_entered.is_set)
        editor.close()
        assert editor.shutdown(3)
        checks['close_cancels_actual_provider_owners'] = (len(requests) == 4
            and streams[-1].closed and all(registry.closed for registry in registries)
            and all(client.is_closed for client in clients))
        checks['avatar_io_off_gui'] = bool(avatar_threads) and all(identity != gui_thread for identity in avatar_threads)
        checks['storage_and_provider_io_off_gui'] = (bool(storage_threads) and bool(provider_threads)
            and all(identity != gui_thread for identity in storage_threads + provider_threads))
        statuses = [first.settings_status.text(), first.test_status.text(), second.settings_status.text(),
                    editor.status.text()]
        public = paths.settings_file.read_bytes()
        checks['public_settings_exclude_credentials'] = all(key.encode() not in public for key in _KEYS)
        checks['status_excludes_private_values'] = all(value not in text for text in statuses
            for value in (*_KEYS, *_URLS, *(str(path) for path in (*selected_paths, avatar_path))))
        checks['native_forms_and_avatar_fixture_only'] = (len(windows) == 3
            and all(window.avatar_session is None and window.playback_player.worker is None
                    for window in (first, second)) and all(task.stopped for task in file_tasks))
    except (Exception, AssertionError):
        result.update(code='settings_fixture_failed', failed_stage=stage)
    finally:
        held_release.set()
        stopped = []
        for window in windows:
            try:
                if isinstance(window, SettingsWindow):
                    stopped.append(window.shutdown(3))
                else:
                    window.close()
                    stopped.append(window.shutdown_avatar_loading(3))
            except Exception:
                stopped.append(False)
        for task in file_tasks:
            try:
                task.close(3)
            except Exception:
                stopped.append(False)
        checks['all_native_windows_and_workers_closed'] = (bool(stopped) and all(stopped)
            and all(not window.isVisible() for window in windows)
            and all(task.stopped for task in file_tasks)
            and all(not owner.busy and not owner.retained_owners for owner in avatar_runtimes)
            and all(owner._worker is not None and not owner._worker._thread.is_alive()
                    and not owner.retained_owners for owner in runtimes))
        checks['all_http_owners_closed_once'] = (len(registries) == 4
            and all(registry.closed and registry.close_calls == 1 for registry in registries)
            and all(client.is_closed for client in clients) and all(stream.closed for stream in streams))
        result['counts'] = {'windows': len(windows), 'workers': len(runtimes) + len(avatar_runtimes),
                            'requests': len(requests), 'registries': len(registries), 'streams': len(streams)}
        result['owned_worker_stopped'] = checks['all_native_windows_and_workers_closed']
        result['native_window_closed'] = all(not window.isVisible() for window in windows)
        result['owned_workers_stopped'] = result['owned_worker_stopped']
        result['native_windows_closed'] = result['native_window_closed']
        checks['report_excludes_private_values'] = all(value not in json.dumps(result) for value in
            (*_KEYS, *_URLS, str(data), str(report)))
        result['valid'] = 'code' not in result and all(checks.values())
        # Capture status, visibility and all native getters before invalidation.
        result['native_roots_disposed'] = dispose_probe_roots(windows,
            cleanup_confirmed=checks['all_native_windows_and_workers_closed']
                and all(registry.closed for registry in registries)
                and all(client.is_closed for client in clients)
                and all(stream.closed for stream in streams), application=app)
        result['valid'] = result['valid'] and result['native_roots_disposed']
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
