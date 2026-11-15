"""Explicit native memory fixture; no saved providers, models or device access."""

import asyncio
import json
from pathlib import Path
from threading import Event, get_ident
import time

import httpx
import msgpack
from PySide6.QtWidgets import QApplication, QFileDialog

from amika.audio.wasapi import RenderSnapshot
from amika.audio.wasapi_player import WasapiPcmPlayer
from amika.audio.wasapi_worker import PlaybackOutcome
from amika.avatar.physics import _pin_cache
from amika.conversation.automation_probe import _wav
from amika.conversation.probe import _selection
from amika.core.paths import AppPaths
from amika.memory.memory_manager import MemoryManager
from amika.memory.runtime import MemoryRuntime
from amika.memory.speech_memory import capture_speech_context
from amika.memory.store import MemoryStore
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from amika.ui.chat_window import ChatWindow
from amika.ui.probe_cleanup import dispose_probe_roots


_USER = 'Karakter favoritku Hikari.'
_CORRECTION = 'Sekarang karakter favoritku Rina, bukan Hikari.'
_QUERY = 'Karakter favoritku siapa?'
_REACTION = 'Aku mendengar pernyataanmu.'
_ANSWER = 'Aku senang membicarakan karakter favoritmu.'


def run_memory_probe(data, report):
    """Run only against newly selected repository-local fixture storage."""
    data, report = _selection(Path(data), Path(report))
    app = QApplication.instance() or QApplication(['amika-memory-probe'])
    gui_thread = get_ident()
    now, phase, stage = [1000.], ['opening'], ['opening']
    requests, clients, streams, sockets, devices, windows, players = ([] for _ in range(7))
    gates, checks, io_threads = {}, {}, []
    deadline = time.monotonic() + 40
    audio = _wav()
    document = empty_settings()
    document['profiles']['fixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1', 'flags': {'supportsJsonMode': True}}
    document['profiles']['voice'] = {'adapter': 'fishAudio', 'baseUrl': 'wss://voice.test/v1/tts'}
    document['profiles']['embedding'] = {'adapter': 'localEmbedding',
        'baseUrl': 'http://127.0.0.1:8011'}
    for slot in ('llm', 'surface', 'memoryWriter'):
        document['slots'][slot] = {'profile': 'fixture', 'model': 'fixture-' + slot}
    document['slots']['tts'] = {'profile': 'voice', 'model': 'fixture-voice',
        'params': {'format': 'wav', 'expression': {'mergeShortSentences': {'enabled': False}}}}
    document['slots']['memoryEmbedding'] = {'profile': 'embedding', 'model': 'bge-m3-d768'}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, text, *, sse=False, gate=None):
            self.text, self.sse, self.gate, self.closed = text, sse, gate, False
            streams.append(self)

        async def __aiter__(self):
            while self.gate is not None and not self.gate.is_set():
                await asyncio.sleep(.002)
            if not self.sse:
                yield self.text.encode('utf-8')
                return
            for index in range(0, len(self.text), 17):
                event = {'choices': [{'delta': {'content': self.text[index:index + 17]}}]}
                yield ('data: ' + json.dumps(event) + '\n\n').encode('utf-8')
                await asyncio.sleep(0)
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            self.closed = True

    class Socket:
        def __init__(self):
            self.closed, self.sent = False, []
            sockets.append(self)

        async def __aenter__(self):
            io_threads.append(get_ident())
            return self

        async def __aexit__(self, *args):
            self.closed = True

        async def send(self, raw):
            self.sent.append(msgpack.unpackb(raw, raw=False))

        async def __aiter__(self):
            for index in range(0, len(audio), 137):
                yield msgpack.packb({'event': 'audio', 'audio': audio[index:index + 137]}, use_bin_type=True)
                await asyncio.sleep(0)
            yield msgpack.packb({'event': 'finish', 'reason': 'stop'}, use_bin_type=True)

    class Registry:
        def __init__(self):
            async def handle(request):
                io_threads.append(get_ident())
                body = json.loads(request.content) if request.content else {}
                if request.url.path == '/health':
                    slot = 'embedding-health'
                    payload = {'ok': True, 'tag': 'bge-m3-d768', 'model': 'BAAI/bge-m3',
                        'dims': 768, 'device': 'cpu', 'revision': 'a' * 40}
                    response = Bytes(json.dumps(payload))
                elif request.url.path == '/embed':
                    slot = 'embedding-' + body['task_type']
                    if phase[0] == 'keyword-fallback' and body['task_type'] == 'query':
                        requests.append({'phase': phase[0], 'slot': slot, 'body': body})
                        return httpx.Response(503, content=b'private fixture failure')
                    payload = {'model': 'bge-m3-d768', 'dims': 768, 'revision': 'a' * 40,
                        'embeddings': [[1.] + [0.] * 767 for _ in body['texts']]}
                    response = Bytes(json.dumps(payload), gate=gates.get((phase[0], slot)))
                else:
                    slot = body['model'].removeprefix('fixture-')
                    if slot == 'memoryWriter':
                        originals = json.loads(body['messages'][-1]['content'])
                        facts = []
                        for event in originals['events']:
                            text = event['speakers']['user']
                            if text not in (_USER, _CORRECTION):
                                continue
                            fact = {'subject': 'user', 'predicate': 'favorite_character',
                                'value': 'Rina' if text == _CORRECTION else 'Hikari',
                                'category': 'preference', 'sourceIds': [event['id']],
                                'quotes': [{'eventId': event['id'], 'speaker': 'user',
                                    'text': 'A fabricated quotation.' if phase[0] == 'invalid-writer' else text}]}
                            if text == _CORRECTION:
                                fact['supersedes'] = [row['id'] for row in originals['existingFacts']
                                    if row.get('value') == 'Hikari']
                            facts.append(fact)
                        payload = {'facts': facts}
                    elif slot == 'surface':
                        payload = {'status': 'ok', 'mode': 'say+think', 'segments': [
                            {'register': 'casual', 'emotion': 'netral', 'text': _REACTION}]}
                    else:
                        payload = {'segments': [{'register': 'serious', 'emotion': 'netral',
                            'text': _REACTION + ' ' + _ANSWER}]}
                    response = Bytes(json.dumps(payload), sse=True)
                requests.append({'phase': phase[0], 'slot': slot, 'body': body})
                return httpx.Response(200, headers={'content-type':
                    'text/event-stream' if response.sse else 'application/json'}, stream=response)
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
            clients.append(self.client)
            self.registry = ProviderRegistry(document, None, client=self.client,
                                            ws_connect=lambda *args, **kwargs: Socket())

        def get(self, slot):
            return self.registry.get(slot)

        def status(self, slot):
            return self.registry.status(slot)

        def reply_options(self):
            return self.registry.reply_options()

        async def aclose(self):
            try:
                await self.registry.aclose()
            finally:
                await self.client.aclose()

    class Device:
        def __init__(self, pcm, rate, channels):
            self.pcm, self.rate, self.channels = pcm, rate, channels
            self.latest = self.result = None
            self.cancelled = self.stopped = False
            devices.append(self)

        def consumed(self):
            frames = len(self.pcm) // (2 * self.channels)
            self.latest = RenderSnapshot(frames, frames, len(self.pcm),
                self.rate * self.channels * 2, 0, True)
            self.stopped = True
            self.result = PlaybackOutcome(True, 'played', self.latest)

        def cancel(self):
            self.cancelled = True

        def close(self, timeout=0):
            self.cancel()
            if timeout > 0:
                self.stopped = True
                self.result = self.result or PlaybackOutcome(False, 'cancelled', self.latest)
            return self.stopped

    class FixtureRuntime(MemoryRuntime):
        def tick(self):
            # The native Process due jobs control owns this fixture's schedule.
            pass

    def memory_factory(paths, registry_factory):
        return FixtureRuntime(paths, registry_factory, manager_factory=lambda: MemoryManager(
            MemoryStore(paths, now=lambda: now[0]), registry_factory, now=lambda: now[0]))

    def pump():
        app.processEvents()
        for window in windows:
            window._poll()
        for player in players:
            player._poll()
        app.processEvents()

    def wait(predicate):
        while not predicate():
            if time.monotonic() >= deadline:
                raise RuntimeError('The bounded native memory fixture did not settle.')
            pump()
            time.sleep(.002)
        pump()

    def open_window(name):
        player = WasapiPcmPlayer(worker_factory=Device)
        players.append(player)
        window = ChatWindow(AppPaths(data / name), registry_factory=Registry, player=player,
            memory_runtime_factory=memory_factory)
        windows.append(window)
        window.show()
        pump()
        return window, player

    def enable(window):
        window.memory.checkbox.setChecked(True)
        wait(lambda: not window.memory.busy)
        if not window.memory.ready:
            raise RuntimeError('Explicit native memory enablement failed.')

    def command(window, operation, values=None):
        future = window.memory.runtime.submit(operation, values or {})
        wait(future.done)
        return future.result()

    def status(window):
        return command(window, 'status')

    def send(window, text):
        window.input.setPlainText(text)
        if not window.send():
            raise RuntimeError('The native fixture turn was refused.')

    def play(window, player):
        while window.active_turn is not None:
            if time.monotonic() >= deadline:
                raise RuntimeError('The bounded fixture speech did not settle.')
            pump()
            if player.worker is not None and not player.worker.stopped:
                player.worker.consumed()
                player._poll()
            time.sleep(.002)
        pump()

    def process(window):
        for _ in range(32):
            value = command(window, 'process')
            if not value.get('processed'):
                return value
        raise RuntimeError('The bounded fixture job batch did not settle.')

    def dialog(window):
        opened = window.memory.show_dialog()
        if opened is None:
            raise RuntimeError('Native memory review could not open.')
        wait(lambda: not window.memory.busy and opened.revision is not None)
        return opened

    def clear_memory(window, opened):
        opened.clear_button.click()
        wait(lambda: not window.memory.busy and opened._preview is not None)
        previous = window.memory.runtime.capture_context()
        opened.confirm_button.click()
        retired = not window.memory.runtime.current(previous)
        wait(lambda: not window.memory.busy and opened._preview is None)
        return retired

    result = {'valid': False, 'checks': checks, 'provider_fixture': True, 'device_fixture': True,
        'real_provider_contacted': False, 'physical_audio_verified': False,
        'managed_embedding_verified': False, 'full_feature_parity': False, 'release_accepted': False}
    try:
        window, player = open_window('primary')
        checks['opening_is_lazy_and_memory_is_independent_default_off'] = (
            not window.memory.checkbox.isChecked() and window.memory.runtime is None
            and not requests and not (data / 'primary/memory-v2').exists())
        stage[0] = 'text-only'
        enable(window)
        send(window, _USER)
        wait(lambda: window.active_turn is None)
        checks['text_only_reply_does_not_archive_dialogue'] = not status(window)['events']
        window.clear_chat()
        window.voice_checkbox.setChecked(True)
        stage[0] = 'played-archive'
        phase[0] = 'played-archive'
        send(window, _USER)
        wait(lambda: player.worker is not None)
        checks['memory_waits_for_consumed_pcm_and_native_cleanup'] = (
            not status(window)['events'] and not player.worker.stopped)
        packet, token = window.speech.packet, window.speech.token
        malformed = {'context': capture_speech_context(window.memory.runtime.manager, 'fixture',
                packet.turn_id, _USER), 'turnId': packet.turn_id, 'speechId': packet.speech_id,
            'origin': 'conversation', 'cleanupConfirmed': True, 'generationState': 'completed',
            'summary': {'type': 'speech_done', 'played': True, 'playedSegments': 1, 'reason': 'played'},
            'sentences': [{'text': _REACTION, 'packet': packet, 'playbackIdentity': token,
                'evidence': {'turnId': packet.turn_id, 'speechId': packet.speech_id,
                    'segmentId': packet.segment_id, 'requestId': packet.request_id,
                    'partId': packet.cue['partId'], 'stage': packet.cue['stage'],
                    'generation': token.generation, 'mute_revision': token.mute_revision,
                    'sample_rate': packet.sample_rate, 'voice_frames': len(packet.pcm) // 2,
                    'before_frames': 0, 'after_frames': 0, 'processed_frames': 0,
                    'generation_ended': True, 'drained': True, 'owned': False}}]}
        checks['forged_unconsumed_packet_cannot_archive'] = (
            command(window, 'archive_playback', {'record': malformed}) is False)
        play(window, player)
        stored = status(window)
        original = stored['events'][0]
        checks['combined_surface_deep_archive_uses_original_user_and_clean_spoken_text'] = (
            len(stored['events']) == 1 and original['userText'] == _USER
            and original['assistantText'] == _REACTION + ' ' + _ANSWER
            and original['origin'] == 'conversation' and len(sockets) == 2)
        checks['display_receipt_remains_diagnostic_without_assumed_memory'] = (
            json.loads((data / 'primary/speech-playback.json').read_text())['memoryExtracted'] is False)

        stage[0] = 'durable-retry'
        phase[0] = 'invalid-writer'
        now[0] += 120001
        process(window)
        failed = status(window)
        checks['invalid_literal_evidence_fails_durably_without_fact'] = (
            not failed['facts'] and any(job['state'] == 'failed' for job in failed['jobs']))
        opened = dialog(window)
        opened.retry_button.click()
        wait(lambda: not window.memory.busy)
        phase[0] = 'initial-facts'
        process(window)
        extracted = status(window)
        fact = next(row for row in extracted['facts'] if row['value'] == 'Hikari')
        checks['native_retry_extracts_literal_quote_and_rebuildable_vectors'] = (
            fact['sourceIds'] == [original['id']] and fact['quotes'][0]['text'] == _USER
            and fact['status'] == 'active' and extracted['embedding'] is not None)
        stage[0] = 'shared-recall'
        window.voice_checkbox.setChecked(False)
        window.clear_chat()
        phase[0] = 'shared-recall'
        before = len([row for row in requests if row['slot'] == 'embedding-query'])
        send(window, _QUERY)
        wait(lambda: window.active_turn is None)
        recalled = [row for row in requests if row['phase'] == 'shared-recall'
                    and row['slot'] in ('surface', 'llm')]
        checks['one_shared_recall_supplies_both_native_reply_stages'] = (
            len(recalled) == 2 and all(_USER in row['body']['messages'][0]['content'] for row in recalled)
            and len([row for row in requests if row['slot'] == 'embedding-query']) - before == 1)

        stage[0] = 'correction'
        window.clear_chat()
        window.voice_checkbox.setChecked(True)
        phase[0] = 'correction'
        now[0] += 1000
        send(window, _CORRECTION)
        play(window, player)
        now[0] += 120001
        process(window)
        corrected = status(window)
        checks['new_literal_correction_supersedes_only_supported_old_fact'] = (
            any(row['value'] == 'Rina' and row['status'] == 'active'
                and row['quotes'][0]['text'] == _CORRECTION for row in corrected['facts'])
            and any(row['value'] == 'Hikari' and row['status'] == 'superseded' for row in corrected['facts']))
        stage[0] = 'keyword-fallback'
        phase[0] = 'keyword-fallback'
        window.voice_checkbox.setChecked(False)
        window.clear_chat()
        send(window, _QUERY)
        wait(lambda: window.active_turn is None)
        fallback = [row for row in requests if row['phase'] == 'keyword-fallback'
                    and row['slot'] in ('surface', 'llm')]
        checks['embedding_failure_keeps_keyword_correction_context'] = (
            len(fallback) == 2 and all(_CORRECTION in row['body']['messages'][0]['content'] for row in fallback))

        stage[0] = 'revision-preview'
        phase[0] = 'revision-preview'
        opened.refresh()
        wait(lambda: not window.memory.busy)
        opened.clear_button.click()
        wait(lambda: not window.memory.busy and opened._preview is not None)
        old_preview = dict(opened._preview)
        command(window, 'rebuild')
        opened.confirm_button.click()
        wait(lambda: not window.memory.busy)
        after_conflict = status(window)
        checks['reviewed_revision_race_preserves_originals_and_resets_preview'] = (
            len(after_conflict['events']) == 2 and opened._preview is None
            and after_conflict['revision'] > old_preview['expected_revision'])
        process(window)
        checks['explicit_rebuild_finishes_owned_vector_job'] = any(
            job['type'] == 'reindex' and job['state'] == 'complete' for job in status(window)['jobs'])
        opened.refresh()
        wait(lambda: not window.memory.busy)
        retired = clear_memory(window, opened)
        cleared = status(window)
        checks['native_clear_preview_rotates_generation_and_forgets_reviewed_scope'] = (
            retired and not cleared['events'] and not cleared['facts'] and not cleared['jobs'])
        window.close()
        wait(lambda: window.memory.settled and window._worker_closed)
        stage[0] = 'explicit-import'
        window, player = open_window('explicit-import')
        enable(window)
        opened = dialog(window)
        legacy = data / 'selected-legacy.json'
        raw = b'{"profile":{"userName":"Legacy fixture","facts":["Unverified legacy detail"]}}\n'
        legacy.write_bytes(raw)
        original_picker = QFileDialog.getOpenFileName
        try:
            QFileDialog.getOpenFileName = lambda *args, **kwargs: (str(legacy), 'JSON (*.json)')
            opened.import_button.click()
        finally:
            QFileDialog.getOpenFileName = original_picker
        wait(lambda: not window.memory.busy)
        imported = status(window)
        checks['explicit_native_import_keeps_exact_backup_and_unverified_provenance'] = (
            (data / 'explicit-import/memory-v2/legacy-backup.json').read_bytes() == raw
            and bool(imported['facts']) and all(row['origin'] == 'legacy' and not row['quotes']
                                        for row in imported['facts']))
        window.close()
        wait(lambda: window.memory.settled and window._worker_closed)

        stage[0] = 'forget-playback'
        phase[0] = 'forget-playback'
        window, player = open_window('forget-playback')
        enable(window)
        window.voice_checkbox.setChecked(True)
        send(window, _USER)
        play(window, player)
        window.clear_chat()
        send(window, _QUERY)
        wait(lambda: player.worker is not None and window._active.mailbox.memory_consumed)
        turn, owned_device = window._active, player.worker
        opened = dialog(window)
        retired = clear_memory(window, opened)
        wait(lambda: owned_device.cancelled)
        checks['forgetting_consumed_context_retains_pending_playback_cleanup'] = (
            retired and turn.mailbox.is_set() and not owned_device.stopped and not window._history)
        owned_device.close(timeout=1)
        pump()
        wait(lambda: window.active_turn is None)
        checks['forgotten_playback_cannot_commit_late_history_or_memory'] = (
            not window._history and not status(window)['events'] and turn.invalidated)
        window.close()
        wait(lambda: window.memory.settled and window._worker_closed)

        stage[0] = 'forget-query'
        phase[0] = 'forget-query-seed'
        window, player = open_window('forget-query')
        enable(window)
        window.voice_checkbox.setChecked(True)
        send(window, _USER)
        play(window, player)
        now[0] += 120001
        process(window)
        window.clear_chat()
        window.voice_checkbox.setChecked(False)
        opened = dialog(window)
        opened.clear_button.click()
        wait(lambda: not window.memory.busy and opened._preview is not None)
        phase[0] = 'forget-query'
        query_gate = gates[('forget-query', 'embedding-query')] = Event()
        send(window, _QUERY)
        wait(lambda: any(row['phase'] == 'forget-query' and row['slot'] == 'embedding-query' for row in requests))
        previous = window.memory.runtime.capture_context()
        opened.confirm_button.click()
        retired = not window.memory.runtime.current(previous)
        wait(lambda: not window.memory.busy and opened._preview is None)
        query_gate.set()
        wait(lambda: window.active_turn is None)
        late = [row for row in requests if row['phase'] == 'forget-query' and row['slot'] in ('surface', 'llm')]
        query_fences = {'retired': retired, 'cache_empty': not window.memory.runtime.manager.query_cache,
            'originals_empty': not status(window)['events'],
            'provider_context_empty': all(_USER not in row['body']['messages'][0]['content'] for row in late)}
        checks['forgetting_pending_query_rejects_late_bundle_cache_and_provider_context'] = (
            all(query_fences.values()))
        if not all(query_fences.values()):
            result['failed_query_fences'] = query_fences
        checks['all_provider_io_runs_off_native_gui_thread'] = (
            bool(io_threads) and all(thread != gui_thread for thread in io_threads))
        result['valid'] = bool(checks) and all(checks.values())
    except (Exception, AssertionError):
        result['code'] = 'memory_fixture_failed'
        result['failed_stage'] = stage[0]
    finally:
        for gate in gates.values():
            gate.set()
        clean = True
        for window in windows:
            try:
                clean = window.shutdown(timeout=3) and clean
            except Exception:
                clean = False
        for device in devices:
            if not device.stopped:
                try:
                    clean = device.close(timeout=1) and clean
                except Exception:
                    clean = False
        for player in players:
            try:
                clean = player.close(timeout=1) and clean
            except Exception:
                clean = False
        app.processEvents()
        checks['all_native_memory_chat_provider_and_device_owners_closed'] = (
            clean and all(device.stopped for device in devices)
            and all(client.is_closed for client in clients) and all(stream.closed for stream in streams)
            and all(socket.closed for socket in sockets)
            and all(window._worker_closed and window.memory.settled for window in windows))
        result.update(owned_workers_stopped=clean, native_windows_closed=all(not window.isVisible() for window in windows),
            writer_requests=sum(row['slot'] == 'memoryWriter' for row in requests),
            query_embedding_requests=sum(row['slot'] == 'embedding-query' for row in requests),
            document_embedding_requests=sum(row['slot'] == 'embedding-document' for row in requests),
            reply_stage_requests=sum(row['slot'] in ('surface', 'llm') for row in requests),
            speech_requests=len(sockets), playback_sessions=len(devices))
        result['valid'] = result['valid'] and all(checks.values())
        # These players were deliberately unparented to retain independent clock
        # ownership. Dispose them and the window trees only after every getter.
        result['native_roots_disposed'] = dispose_probe_roots((*windows, *players),
            cleanup_confirmed=checks['all_native_memory_chat_provider_and_device_owners_closed'],
            application=app)
        result['valid'] = result['valid'] and result['native_roots_disposed']
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
