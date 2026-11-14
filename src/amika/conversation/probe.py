"""Explicit native Qt/provider-fixture check, with no normal user state or network."""

import asyncio
import json
from pathlib import Path
from threading import Event, get_ident
import time

import httpx
from PySide6.QtWidgets import QApplication

from amika.avatar.physics import _pin_cache
from amika.core.paths import AppPaths
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from amika.ui.chat_window import ChatWindow
from amika.conversation.prompts import SURFACE_SYSTEM_PROMPT, WAIFU_SYSTEM_PROMPT


def _selection(data, report):
    base = Path.cwd().resolve() / '.local'
    for value in (data, report):
        if '..' in value.parts or '\0' in str(value):
            raise ValueError('Choose fresh repository-local chat diagnostic paths.')
    data, report = data.absolute(), report.absolute()
    if (not data.is_relative_to(base) or data == base or not report.is_relative_to(data)
            or report.suffix.lower() != '.json' or data.exists() or report.exists()):
        raise ValueError('Choose a new .local data directory and a report inside it.')
    with _pin_cache(data.parent, create=True):
        data.mkdir(exist_ok=False)
    return data, report


def run_chat_probe(data, report):
    data, report = _selection(data, report)
    app = QApplication.instance() or QApplication(['amika-chat-probe'])
    gui_thread = get_ident()
    requests, clients, streams, provider_threads = [], [], [], []
    gates = [Event() for _ in range(4)]
    checks = {}
    document = empty_settings()
    document['profiles']['fixture'] = {'adapter': 'openaiCompatible', 'baseUrl': 'https://provider.test/v1',
        'flags': {'supportsJsonMode': True}}
    document['slots']['llm'] = {'profile': 'fixture', 'model': 'fixture-model'}

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, phase, stage):
            self.phase, self.stage, self.closed = phase, stage, False
            streams.append(self)

        async def __aiter__(self):
            if self.stage == 'surface':
                payload = json.dumps({'status': 'ok', 'mode': 'say+think', 'segments': [
                    {'register': 'casual', 'emotion': 'sayang', 'text': f'Fixture reaction {self.phase}. Extra ignored.'}]})
                for index in range(0, len(payload), 7):
                    event = {'choices': [{'delta': {'content': payload[index:index + 7]}}]}
                    yield ('data: ' + json.dumps(event) + '\n\n').encode('utf-8')
                yield b'data: [DONE]\n\n'
                return
            prefix = ('{"segments":[{"register":"serious","emotion":"kagum",'
                '"speechEmotion":"excited","text":"Fixture reaction ' + str(self.phase)
                + '. Fixture reply ' + str(self.phase) + '. [un')
            for index in range(0, len(prefix), 7):
                event = {'choices': [{'delta': {'content': prefix[index:index + 7]}}]}
                yield ('data: ' + json.dumps(event) + '\n\n').encode('utf-8')
            while not gates[self.phase].is_set():
                await asyncio.sleep(.005)
            tail = ('known]é \\ud83d\\ude0a"},{"emotion":"sayang","text":"All set."}],'
                '"reflectionRequest":"Keep this private."}')
            for char in tail:
                event = {'choices': [{'delta': {'content': char}}]}
                yield ('data: ' + json.dumps(event) + '\n\n').encode('utf-8')
            yield b'data: [DONE]\n\n'

        async def aclose(self):
            self.closed = True

    async def handle(request, phase):
        body = json.loads(request.content)
        stage = 'surface' if body.get('max_tokens') == 256 else 'deep'
        requests.append({'phase': phase, 'stage': stage, 'body': body})
        provider_threads.append(get_ident())
        if phase == 2:
            return httpx.Response(401, content=b'private fixture key and vendor response')
        return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Bytes(phase, stage))

    class OwnedRegistry:
        def __init__(self):
            phase = len(clients)
            async def fixture_handle(request):
                return await handle(request, phase)
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(fixture_handle))
            clients.append(self.client)
            self.registry = ProviderRegistry(document, None, client=self.client)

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

    deadline = time.monotonic() + 20
    def wait(predicate):
        while not predicate():
            if time.monotonic() >= deadline:
                raise RuntimeError('The bounded native chat fixture did not settle.')
            app.processEvents()
            time.sleep(.002)
        app.processEvents()

    window = None
    result = {'valid': False, 'checks': checks, 'provider_fixture': True,
        'real_provider_contacted': False, 'physical_audio_verified': False,
        'full_conversation_parity': False, 'release_accepted': False}
    try:
        window = ChatWindow(AppPaths(data), registry_factory=OwnedRegistry)
        window.show()
        app.processEvents()
        checks['opening_is_lazy'] = not requests and not data.joinpath('settings.json').exists()
        window.input.setPlainText('First fixture question')
        assert window.send()
        wait(lambda: window._active is not None and window._active.text == 'Fixture reaction 0. Fixture reply 0. ')
        checks['native_streamed_bubble'] = window._bubbles[-1].body.toPlainText() == 'Fixture reply 0. '
        checks['separate_owned_parts'] = (len(window._active.parts) == 2
            and window._bubbles[-2].body.toPlainText() == 'Fixture reaction 0.')
        checks['early_owned_sentence'] = any(event['type'] == 'sentence' and event['text'] == 'Fixture reply 0.'
            and event['emotion'] == 'kagum' and event['register'] == 'serious'
            for event in window._active.metadata)
        gates[0].set()
        wait(lambda: window.active_turn is None)
        checks['completed_context'] = len(window._history) == 2
        events = window._bubbles[-1].reply_events
        checks['structured_unicode_and_tag_isolation'] = (
            window._history[-1]['content'] == 'Fixture reaction 0. Fixture reply 0. é 😊 All set.'
            and 'unknown' not in window._history[-1]['content'])
        checks['private_reflection_not_displayed'] = (any(
            event.get('reflectionRequest') == 'Keep this private.' for event in events)
            and 'private' not in window._history[-1]['content'])
        checks['sentence_metadata_without_speech_ack'] = (len([
            event for event in events if event['type'] == 'sentence']) == 4
            and all('speechEmotion' not in event for event in events))
        window.input.setPlainText('Cancelled fixture question')
        assert window.send()
        wait(lambda: window._active is not None and window._active.text == 'Fixture reaction 1. Fixture reply 1. ')
        assert window.cancel()
        wait(lambda: window.active_turn is None)
        checks['owned_cancel'] = (len(window._history) == 2 and all(stream.closed for stream in streams if stream.phase == 1)
            and window.status.text() == window.labels['cancelled'] and not window._bubbles[-1].reply_events)
        checks['surface_inheritance_and_context'] = (requests[0]['body']['model'] == 'fixture-model'
            and len(requests[3]['body']['messages']) == 4)
        checks['persona_and_json_request'] = (requests[0]['body']['messages'][0]['content'].startswith(SURFACE_SYSTEM_PROMPT)
            and requests[1]['body']['messages'][0]['content'].startswith(WAIFU_SYSTEM_PROMPT)
            and all(request['body'].get('response_format') == {'type': 'json_object'} for request in requests))
        checks['continuation_context_without_duplicate_user'] = (
            'Fixture reaction 0.' in requests[1]['body']['messages'][0]['content']
            and requests[1]['body']['messages'][1:] == [{'role': 'user', 'content': 'First fixture question'}])
        checks['duplicate_opening_removed'] = (window._history[-1]['content'].count('Fixture reaction 0.') == 1
            and 'Extra ignored' not in window._history[-1]['content'])
        window.input.setPlainText('Failed fixture question')
        assert window.send()
        wait(lambda: window.active_turn is None)
        checks['safe_visible_error'] = ('credentials' in window.status.text()
            and 'private' not in window.status.text() and len(window._history) == 2)
        checks['fresh_chat'] = window.clear_chat() and not window._history
        window.input.setPlainText('Closing fixture question')
        assert window.send()
        wait(lambda: window._active is not None and window._active.text == 'Fixture reaction 3. Fixture reply 3. ')
        window.close()
        wait(lambda: window._worker_closed)
        checks['close_cancels_owned_work'] = streams[-1].closed and not window._history
        checks['provider_io_off_gui'] = bool(provider_threads) and all(
            thread != gui_thread for thread in provider_threads)
        checks['all_http_owners_closed'] = (len(clients) == 4
            and all(client.is_closed for client in clients) and all(stream.closed for stream in streams))
        checks['exact_stage_request_count'] = len(requests) == 8 and len(streams) == 6
        result['valid'] = all(checks.values())
    except (Exception, AssertionError):
        result['code'] = 'chat_fixture_failed'
    finally:
        if window is not None:
            result['owned_worker_stopped'] = window.shutdown(timeout=3)
            result['native_window_closed'] = not window.isVisible()
            result['valid'] = result['valid'] and result['owned_worker_stopped']
        with _pin_cache(report.parent, create=True):
            with report.open('x', encoding='utf-8') as output:
                json.dump(result, output, indent=2)
    return result
