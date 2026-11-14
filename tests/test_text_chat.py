"""Deterministic text-stream ownership; no configured providers or device I/O."""

import asyncio
from copy import deepcopy
import json

import httpx
import pytest

from amika.conversation.text_chat import (MAX_CONTEXT_BYTES, MAX_INPUT_BYTES,
    MAX_REPLY_BYTES, MAX_METADATA_BYTES, MAX_METADATA_EVENTS, StreamMailbox, chat_command, command_messages, stream_chat)
from amika.providers import ProviderError, ProviderRegistry
from amika.settings.schema import empty_settings


def command(text="Hello"):
    return chat_command("turn-one", 1, [{"role": "user", "content": text}])


class Provider:
    def __init__(self, events=(), failure=None):
        self.events, self.failure = events, failure
        self.requests = []
        self.closed = False

    async def stream(self, request):
        self.requests.append(request)
        try:
            for event in self.events:
                yield event
            if self.failure:
                raise self.failure
        finally:
            self.closed = True


class Registry:
    def __init__(self, provider, *, code="UNCONFIGURED", cleanup_error=False):
        self.provider, self.code, self.cleanup_error = provider, code, cleanup_error
        self.slots = []
        self.closed = False

    def get(self, slot):
        self.slots.append(slot)
        return self.provider if slot == 'llm' else None

    def status(self, slot):
        return {"code": self.code}

    async def aclose(self):
        self.closed = True
        if self.cleanup_error:
            raise RuntimeError("private-key private-provider-address")


def run(registry, selected=None):
    selected = selected or command()
    mailbox = StreamMailbox(selected)
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    return mailbox, mailbox.drain()


def test_command_captures_immutable_history_and_hides_dialogue_from_repr():
    values = [{"role": "user", "content": "private input"}]
    captured = chat_command("turn", 1, values)
    values[0]["content"] = "changed"
    assert command_messages(captured) == [{"role": "user", "content": "private input"}]
    assert "private input" not in repr(captured)
    with pytest.raises(TypeError):
        captured.payload["messages"][0]["content"] = "mutable"


@pytest.mark.parametrize("text", ["", "  ", "\0", "\ud800", "a" * (MAX_INPUT_BYTES + 1)])
def test_invalid_input_rejects_before_provider_admission(text):
    with pytest.raises(ProviderError):
        command(text)


@pytest.mark.parametrize("values", [[], [{"role": "system", "content": "override"}],
    [{"role": "user", "content": "u"}, {"role": "assistant", "content": "a"}],
    [{"role": "user", "content": "u", "extra": "private"}],
    [{"role": "user", "content": "u"}, {"role": "user", "content": "u"},
        {"role": "user", "content": "u"}]])
def test_context_admits_only_completed_alternating_pairs_and_current_user(values):
    with pytest.raises(ProviderError):
        chat_command("turn", 1, values)


def test_context_has_a_total_budget_independent_of_message_limits():
    values = []
    for _ in range(5):
        values.extend(({'role': 'user', 'content': 'u'},
            {'role': 'assistant', 'content': 'a' * MAX_REPLY_BYTES}))
    values.append({'role': 'user', 'content': 'u'})
    assert sum(len(item['content']) for item in values) > MAX_CONTEXT_BYTES
    with pytest.raises(ProviderError):
        chat_command("turn", 1, values)


def test_fast_stream_coalesces_without_losing_final_text_or_repeating_terminal():
    mailbox = StreamMailbox(command())
    for _ in range(2000):
        assert mailbox.publish("x")
    mailbox.finish("completed")
    update = mailbox.drain()
    assert update.delta == "x" * 2000 and update.sequence == 1
    assert update.state == "completed" and mailbox.drain() is None
    assert "x" * 20 not in repr(update)
    assert not mailbox.publish("late")


def test_draining_does_not_reset_the_whole_reply_budget():
    mailbox = StreamMailbox(command())
    mailbox.publish("a" * MAX_REPLY_BYTES)
    assert len(mailbox.drain().delta) == MAX_REPLY_BYTES
    with pytest.raises(ProviderError) as caught:
        mailbox.publish("b")
    assert caught.value.code == "BAD_RESPONSE"


def test_metadata_is_immutable_hidden_coalesced_and_cancelled_with_unpresented_text():
    mailbox = StreamMailbox(command())
    event = {'type': 'sentence', 'text': 'private speech', 'emotion': 'sayang'}
    assert mailbox.publish_metadata(event)
    event['text'] = 'changed'
    update = mailbox.drain()
    assert update.delta == '' and update.metadata[0]['text'] == 'private speech'
    assert 'private' not in repr(update)
    with pytest.raises(TypeError):
        update.metadata[0]['text'] = 'mutable'
    mailbox.publish_metadata(event)
    mailbox.publish('undelivered')
    mailbox.finish('completed')
    mailbox.cancel()
    final = mailbox.drain()
    assert not final.delta and not final.metadata and final.state == 'cancelled'


def test_metadata_budgets_apply_to_entire_turn_even_when_gui_drains_each_event():
    mailbox = StreamMailbox(command())
    for _ in range(MAX_METADATA_EVENTS):
        mailbox.publish_metadata({'type': 'emotion', 'emotion': 'netral'})
        mailbox.drain()
    with pytest.raises(ProviderError):
        mailbox.publish_metadata({'type': 'emotion', 'emotion': 'netral'})
    with pytest.raises(ProviderError):
        StreamMailbox(command()).publish_metadata({'type': 'sentence', 'text': 'a' * MAX_METADATA_BYTES})


def test_options_preserve_native_speech_metadata_without_calling_any_tts_provider():
    class VoiceRegistry(Registry):
        def reply_options(self):
            return {'tts_available': True, 'tts_params': {'expression': {'segmentPauseMs': 240}}}
    raw = '{"segments":[{"register":"serious","emotion":"kagum","speechEmotion":"excited","text":"First!"},'
    raw += '{"register":"intimate","emotion":"sayang","speechEmotion":"calm","text":"Second."}]}'
    provider = Provider([*({'type': 'text', 'delta': char} for char in raw), {'type': 'done'}])
    registry = VoiceRegistry(provider)
    _, update = run(registry)
    sentences = [event for event in update.metadata if event['type'] == 'sentence']
    assert update.state == 'completed' and update.delta == 'First! Second.'
    assert [(event['register'], event['speechEmotion'], event['pauseBeforeMs']) for event in sentences] == [
        ('serious', 'excited', 0), ('intimate', 'calm', 40)]
    assert provider.requests[0]['json'] is True and registry.slots == ['surface', 'llm']


def test_real_registry_reply_options_are_detached_and_make_no_network_request():
    document = empty_settings()
    document['profiles']['voice'] = {'adapter': 'fishAudio', 'baseUrl': 'wss://provider.test'}
    document['slots']['tts'] = {'profile': 'voice', 'model': 'fixture',
        'params': {'expression': {'selection': 'mapped'}}}
    async def handle(request):
        pytest.fail('Options must not contact a provider')
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            registry = ProviderRegistry(document, None, client=client,
                ws_connect=lambda *args, **kwargs: pytest.fail('Options opened a websocket'))
            options = registry.reply_options()
            assert options == {'tts_available': True, 'tts_params': {'expression': {'selection': 'mapped'}}}
            options['tts_params']['expression']['selection'] = 'native'
            assert registry.reply_options()['tts_params']['expression']['selection'] == 'mapped'
            await registry.aclose()
    asyncio.run(check())


def test_full_reply_budget_allows_bounded_part_sentence_and_completion_metadata():
    _, update = run(Registry(Provider([{'type': 'text', 'delta': 'a' * MAX_REPLY_BYTES}, {'type': 'done'}])))
    assert update.state == 'completed' and len(update.delta) == MAX_REPLY_BYTES


def test_unconfirmed_stage_cleanup_prevents_main_request_and_retains_raw_owner():
    class BrokenStream:
        def __aiter__(self):
            return self
        async def __anext__(self):
            raise StopAsyncIteration
        async def aclose(self):
            raise RuntimeError('private cleanup details')
    owner = BrokenStream()
    class BrokenProvider:
        def stream(self, request):
            return owner
    class BrokenRegistry(Registry):
        def get(self, slot):
            self.slots.append(slot)
            if slot == 'llm':
                pytest.fail('Main request after unconfirmed surface cleanup')
            return BrokenProvider()
    registry = BrokenRegistry(None)
    mailbox, update = run(registry)
    assert update.code == 'CLEANUP' and not mailbox.cleanup_confirmed
    assert owner in mailbox.retained_owners and registry.closed


def test_mailbox_delivery_failure_retains_nested_provider_that_fails_close():
    class BrokenStream:
        def __aiter__(self):
            return self
        async def __anext__(self):
            return {'type': 'text', 'delta': '{"mode":"say","segments":[{"text":"Hello!"}]}'}
        async def aclose(self):
            raise RuntimeError('private cleanup')
    owner = BrokenStream()
    class BrokenProvider:
        def stream(self, request):
            return owner
    class BrokenRegistry(Registry):
        def get(self, slot):
            return BrokenProvider()
    class FullMailbox(StreamMailbox):
        def publish_metadata(self, event):
            raise ProviderError('BAD_RESPONSE')
    selected = command()
    mailbox = FullMailbox(selected)
    registry = BrokenRegistry(None)
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().code == 'CLEANUP' and mailbox.retained_owners == [owner]
    assert not mailbox.cleanup_confirmed and registry.closed


def test_cancel_discards_unpresented_text_and_wins_pending_completion():
    mailbox = StreamMailbox(command())
    mailbox.publish("unpresented")
    mailbox.finish("completed")
    assert mailbox.cancel()
    assert not mailbox.publish("late")
    final = mailbox.drain()
    assert final.delta == "" and final.state == "cancelled"
    assert not mailbox.cancel() and mailbox.drain() is None


@pytest.mark.parametrize("events", [[], [{"type": "text", "delta": "truncated"}],
    [{"type": "done"}], [{"type": "text", "delta": " "}, {"type": "done"}],
    [{"type": "reasoning", "delta": "private"}],
    [{"type": "text", "delta": None}],
    [{"type": "text", "delta": "a" * (MAX_REPLY_BYTES + 1)}],
    [{"type": "text", "delta": "visible"}, {"type": "done"}, {"type": "text", "delta": "late"}]])
def test_invalid_or_incomplete_stream_never_completes(events):
    provider = Provider(events)
    registry = Registry(provider)
    mailbox, update = run(registry)
    assert update.state == "failed" and update.code == "BAD_RESPONSE"
    assert provider.closed and registry.closed and mailbox.cleanup_confirmed


def test_unconfigured_main_does_not_fallback_to_another_provider():
    registry = Registry(None)
    _, update = run(registry)
    assert update.code == "UNCONFIGURED" and registry.slots == ["surface", "llm"]
    assert registry.closed


def test_provider_failure_preserves_partial_text_but_never_private_error_details():
    registry = Registry(Provider([{"type": "text", "delta": "partial"}],
        RuntimeError("private-key private-provider-address")))
    _, update = run(registry)
    assert update.delta == "partial" and update.code == "INTERNAL"
    assert "private" not in repr(update) and registry.closed


def test_cleanup_failure_retains_owner_and_cannot_report_completion():
    registry = Registry(Provider([{"type": "text", "delta": "answer"}, {"type": "done"}]),
        cleanup_error=True)
    mailbox, update = run(registry)
    assert update.state == "failed" and update.code == "CLEANUP"
    assert not mailbox.cleanup_confirmed and mailbox.retained_owners == [registry]


def test_cancel_before_worker_start_never_creates_provider():
    selected = command()
    mailbox = StreamMailbox(selected)
    mailbox.cancel()
    def forbidden():
        raise AssertionError("No provider should be created")
    asyncio.run(stream_chat(selected, mailbox, forbidden))
    assert mailbox.drain().state == "cancelled" and mailbox.cleanup_confirmed


def test_cancellation_waiter_fences_a_late_result_and_closes_both_owners():
    async def check():
        class LateProvider(Provider):
            async def stream(self, request):
                try:
                    yield {"type": "text", "delta": "first"}
                    await request["cancel_event"].wait()
                    yield {"type": "text", "delta": "late"}
                finally:
                    self.closed = True
        provider = LateProvider()
        registry = Registry(provider)
        selected = command()
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await asyncio.sleep(0)
        assert mailbox.drain().delta == "first"
        mailbox.cancel()
        await asyncio.wait_for(task, 1)
        final = mailbox.drain()
        assert final.delta == "" and final.state == "cancelled"
        assert provider.closed and registry.closed and mailbox.cleanup_confirmed
    asyncio.run(check())


def test_real_adapter_inherits_surface_and_streams_fragmented_utf8_without_reasoning():
    async def check():
        document = empty_settings()
        document['profiles']['fixture'] = {'adapter': 'openaiCompatible', 'baseUrl': 'https://provider.test/v1',
            'flags': {'supportsJsonMode': True}}
        document['slots']['llm'] = {'profile': 'fixture', 'model': 'fixture-model'}
        captured = deepcopy(document)
        sent = []
        raw = ''.join('data: ' + json.dumps(item, ensure_ascii=False) + '\n\n' for item in (
            {'choices': [{'delta': {'reasoning_content': 'private thought'}}]},
            {'choices': [{'delta': {'content': '{"mode":"say","segments":[{"emotion":"sayang","text":"Hello, '}}]},
            {'choices': [{'delta': {'content': '世界"}]}'}}]})).encode('utf-8') + b'data: [DONE]\n\n'
        class Chunks(httpx.AsyncByteStream):
            async def __aiter__(self):
                for byte in raw:
                    yield bytes([byte])
        async def handle(request):
            sent.append(json.loads(request.content))
            return httpx.Response(200, headers={'content-type': 'text/event-stream'}, stream=Chunks())
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            registry = ProviderRegistry(captured, None, client=client)
            document['slots']['llm']['model'] = 'changed'
            selected = command()
            mailbox = StreamMailbox(selected)
            await stream_chat(selected, mailbox, lambda: registry)
            update = mailbox.drain()
            assert update.state == 'completed' and update.delta == 'Hello, 世界'
            assert sent[0]['model'] == 'fixture-model'
            assert sent[0]['messages'][1:] == [{'role': 'user', 'content': 'Hello'}]
            assert 'This is the surface stage' in sent[0]['messages'][0]['content']
            assert sent[0]['response_format'] == {'type': 'json_object'}
            sentence = next(event for event in update.metadata if event['type'] == 'sentence')
            assert sentence['text'] == 'Hello, 世界' and sentence['emotion'] == 'sayang'
            assert 'private' not in update.delta and mailbox.cleanup_confirmed
    asyncio.run(check())
