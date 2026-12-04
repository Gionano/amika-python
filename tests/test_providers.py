"""Deterministic HTTP/WS fixtures; no live providers or credentials are contacted."""

import asyncio
from contextlib import aclosing
from copy import deepcopy
import json
import math
import time
from types import SimpleNamespace

import httpx
import msgpack
import pytest

from amika.providers import ProviderError, ProviderRegistry
from amika.providers import transport as provider_transport
from amika.providers.transport import checked_headers, checked_url
from amika.providers.tts import NoRedirectConnect
from amika.settings.schema import empty_settings


class Secrets:
    def __init__(self, value=None):
        self.value = value or {}
        self.requests = []

    def profile_secrets(self, profile_id, profile, slot):
        self.requests.append((profile_id, profile["baseUrl"], slot))
        return deepcopy(self.value)


class Chunks(httpx.AsyncByteStream):
    def __init__(self, *chunks, delay=0, failure=None):
        self.chunks, self.delay, self.failure = chunks, delay, failure
        self.closed = False

    async def __aiter__(self):
        for chunk in self.chunks:
            if self.delay:
                await asyncio.sleep(self.delay)
            yield chunk
        if self.failure:
            raise self.failure

    async def aclose(self):
        self.closed = True


def config(adapter="openaiCompatible", *, profile=None, model="model-a", params=None, slot="llm"):
    document = empty_settings()
    base = "wss://provider.test/v1/tts" if adapter == "fishAudio" else "http://127.0.0.1:8011" if adapter == "localEmbedding" else "https://provider.test/v1"
    document["profiles"]["provider"] = {"adapter": adapter, "baseUrl": base, **(profile or {})}
    document["slots"][slot] = {"profile": "provider", "model": model, "params": params or {}}
    return document


def sse_response(*values, stream=None):
    raw = "".join("data: " + (value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)) + "\n\n" for value in values).encode("utf8")
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=stream or Chunks(raw))


OPEN_TEXT = {"choices": [{"delta": {"content": "Hello"}}]}


def test_openai_stream_usage_completion_reason_and_no_reasoning_leak():
    async def check():
        sent = []
        response = sse_response({"choices": [{"delta": {"reasoning_content": "private"}}]}, OPEN_TEXT,
            {"choices": [{"delta": {}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}, "[DONE]")

        async def handler(request):
            sent.append(json.loads(request.content))
            assert request.headers["Authorization"] == "Bearer dummy-key"
            return response

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ProviderRegistry(config(profile={"apiKeyEnv": "PROVIDER_KEY"}), Secrets({"apiKey": "dummy-key"}), client=client)
            result = await registry.get("llm").complete({"messages": [{"role": "user", "content": "hello"}], "json": True})
            assert result == {"text": "Hello", "inputTokens": 3, "outputTokens": 2, "finishReason": "stop"}
            assert sent[0]["messages"][-1]["content"].startswith("Return exactly one valid JSON")
            assert "private" not in str(result)
    asyncio.run(check())


def test_fragmented_utf8_and_multiline_sse_data():
    async def check():
        content = ("data: " + json.dumps({"choices": [{"delta": {"content": "こんにちは"}}]}, ensure_ascii=False) + "\n\ndata: [DONE]\n\n").encode("utf8")
        stream = Chunks(*(content[i:i + 1] for i in range(len(content))))
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse_response(stream=stream))) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            result = await provider.complete({"messages": [{"role": "user", "content": "hi"}]})
            assert result["text"] == "こんにちは"
            assert stream.closed
    asyncio.run(check())


def test_immutable_profile_model_override_inheritance_and_credentials_snapshot():
    async def check():
        document = config(profile={"models": {"model-a": {"flags": {"supportsJsonMode": True}, "bodyExtras": {"model_parameter": 1}}}})
        document["slots"]["surface"] = {"followLlm": True}
        secrets = Secrets({"apiKey": "old"})
        sent = []

        async def handler(request):
            sent.append((request.headers["Authorization"], json.loads(request.content)))
            return sse_response(OPEN_TEXT, "[DONE]")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ProviderRegistry(document, secrets, client=client)
            provider = registry.get("surface")
            secrets.value["apiKey"] = "changed"
            document["profiles"]["provider"]["baseUrl"] = "https://other.test"
            document["slots"]["llm"]["model"] = "changed"
            await provider.complete({"messages": [{"role": "user", "content": "hello"}], "json": True})
            assert sent[0][0] == "Bearer old"
            assert sent[0][1]["model"] == "model-a"
            assert sent[0][1]["response_format"] == {"type": "json_object"}
            assert sent[0][1]["model_parameter"] == 1
            with pytest.raises(TypeError):
                provider.capabilities["llm"] = False
    asyncio.run(check())


@pytest.mark.parametrize("url", ["http://public.test/v1", "https://user:secret@provider.test", "https://provider.test/?key=x", "http://169.254.169.254", "https://metadata.google.internal", "http://[fe80::1]"])
def test_unsafe_base_urls_do_not_echo_configuration(url):
    with pytest.raises(ProviderError) as error:
        checked_url(url)
    assert url not in str(error.value)
    assert error.value.code == "BAD_REQUEST"


def test_cross_origin_request_and_virtual_host_headers_fail_closed():
    with pytest.raises(ProviderError):
        checked_url("https://provider.test/v1", "https://other.test/v1")
    for headers in ({"Host": "other.test"}, {":authority": "other.test"}, {"X-Test": "safe\r\nHost: other.test"}):
        with pytest.raises(ProviderError):
            checked_headers(headers)


def test_http_redirect_is_never_followed_even_with_redirecting_client_default():
    async def check():
        targets = []

        async def handler(request):
            targets.append(str(request.url))
            return httpx.Response(302, headers={"location": "https://other.test/steal"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            with pytest.raises(ProviderError) as error:
                await provider.complete({"messages": [{"role": "user", "content": "private dialogue"}]})
            assert error.value.code == "BAD_REQUEST"
            assert len(targets) == 1
            assert "private" not in str(error.value)
    asyncio.run(check())


def test_pre_output_server_error_retries_but_any_emitted_event_prohibits_replay():
    async def check():
        attempts = 0

        async def handler(request):
            nonlocal attempts
            attempts += 1
            return httpx.Response(503) if attempts == 1 else sse_response(OPEN_TEXT, "[DONE]")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            assert (await provider.complete({"messages": [{"role": "user", "content": "hello"}]}))["text"] == "Hello"
            assert attempts == 2

        for first in (OPEN_TEXT, {"choices": [], "usage": {"prompt_tokens": 5}}):
            attempts = 0

            async def failed(_):
                nonlocal attempts
                attempts += 1
                raw = ("data: " + json.dumps(first) + "\n\n").encode()
                return sse_response(stream=Chunks(raw, failure=httpx.ReadError("vendor-secret-error")))

            async with httpx.AsyncClient(transport=httpx.MockTransport(failed)) as client:
                provider = ProviderRegistry(config(), None, client=client).get("llm")
                with pytest.raises(ProviderError) as error:
                    await provider.complete({"messages": [{"role": "user", "content": "hello"}]})
                assert error.value.code == "NETWORK" and attempts == 1
                assert "vendor-secret" not in str(error.value)
    asyncio.run(check())


def test_missing_stream_completion_is_rejected_without_retry():
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse_response(OPEN_TEXT))) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            with pytest.raises(ProviderError) as error:
                await provider.complete({"messages": [{"role": "user", "content": "hi"}]})
            assert error.value.code == "BAD_RESPONSE"
    asyncio.run(check())


def test_first_byte_deadline_bounds_transport_and_explicit_cancel_rejects_late_work():
    async def check():
        async def delayed(_):
            await asyncio.sleep(0.2)
            return sse_response(OPEN_TEXT, "[DONE]")

        async with httpx.AsyncClient(transport=httpx.MockTransport(delayed)) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            started = time.monotonic()
            with pytest.raises(ProviderError) as error:
                await provider.complete({"messages": [{"role": "user", "content": "hi"}], "timeouts": {"firstByteMs": 15}})
            assert error.value.code == "TIMEOUT"
            assert time.monotonic() - started < 0.15
            cancel = asyncio.Event()
            result = asyncio.create_task(provider.complete({"messages": [{"role": "user", "content": "hi"}], "cancel_event": cancel}))
            await asyncio.sleep(0.01)
            cancel.set()
            with pytest.raises(ProviderError) as error:
                await result
            assert error.value.code == "ABORTED"
    asyncio.run(check())


def test_task_cancellation_propagates_and_closes_response_body():
    async def check():
        stream = Chunks(b": heartbeat\n\n", delay=0.03)

        async def hanging_bytes():
            yield b": heartbeat\n\n"
            await asyncio.sleep(10)
        stream.__class__ = type("HangingChunks", (Chunks,), {"__aiter__": lambda self: hanging_bytes()})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse_response(stream=stream))) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            task = asyncio.create_task(provider.complete({"messages": [{"role": "user", "content": "hi"}]}))
            await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
            assert stream.closed
    asyncio.run(check())


def test_anthropic_system_image_blocks_text_usage_and_stop():
    async def check():
        sent = []

        async def handler(request):
            sent.append(json.loads(request.content))
            assert str(request.url) == "https://provider.test/v1/messages"
            return sse_response({"type": "message_start", "message": {"usage": {"input_tokens": 3}}},
                {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "private"}},
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "answer"}},
                {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 2}}, {"type": "message_stop"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ProviderRegistry(config("anthropicNative"), None, client=client).get("llm")
            result = await provider.complete({"messages": [{"role": "system", "content": "system"}, {"role": "user", "content": [{"type": "image", "mime": "image/png", "base64": "AA=="}]}]})
            assert result == {"text": "answer", "inputTokens": 3, "outputTokens": 2, "finishReason": "end_turn"}
            assert sent[0]["system"] == [{"type": "text", "text": "system"}]
            assert sent[0]["messages"][0]["content"][0]["source"]["media_type"] == "image/png"
    asyncio.run(check())


def test_stt_multipart_and_confidence_fields():
    async def check():
        async def handler(request):
            assert b'name="file"' in request.content
            assert b"audio-fixture" in request.content
            return httpx.Response(200, json={"text": "heard", "duration": 1.5, "segments": [{"text": "heard", "no_speech_prob": 0.1, "avg_logprob": -0.2, "compression_ratio": 1.2}]})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ProviderRegistry(config(profile={"flags": {"supportsStt": True, "supportsVerboseStt": True}}, slot="stt"), None, client=client).get("stt")
            result = await provider.transcribe({"audio": b"audio-fixture", "mime": "audio/wav", "filename": "audio.wav"})
            assert result["durationMs"] == 1500
            assert result["segments"][0]["noSpeechProb"] == 0.1
    asyncio.run(check())


def test_embedding_vector_normalization_revision_and_loopback_isolation():
    async def check():
        async def handler(request):
            assert str(request.url) == "http://127.0.0.1:8011/embed"
            assert json.loads(request.content)["task_type"] == "query"
            return httpx.Response(200, json={"model": "bge-m3-d768", "dims": 768, "embeddings": [[2.0] * 768], "revision": "a" * 40})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ProviderRegistry(config("localEmbedding", model="bge-m3-d768", slot="memoryEmbedding"), None, client=client)
            result = await registry.get("memoryEmbedding").embed({"texts": ["original evidence"], "taskType": "query"})
            assert math.isclose(sum(v * v for v in result["vectors"][0]), 1.0)
            assert result["revision"] == "a" * 40
            invalid = config("localEmbedding", profile={"baseUrl": "http://127.0.0.1:8011/wrong"}, model="bge-m3-d768", slot="memoryEmbedding")
            assert ProviderRegistry(invalid, None, client=client).status("memoryEmbedding") == {"available": False, "code": "BAD_REQUEST"}
    asyncio.run(check())


def test_embedding_zero_norm_and_wrong_model_are_rejected():
    async def check():
        for body in ({"model": "bge-m3-d768", "dims": 768, "embeddings": [[0.0] * 768]}, {"model": "remote", "dims": 768, "embeddings": [[1.0] * 768]}):
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))) as client:
                provider = ProviderRegistry(config("localEmbedding", model="bge-m3-d768", slot="memoryEmbedding"), None, client=client).get("memoryEmbedding")
                with pytest.raises(ProviderError) as error:
                    await provider.embed({"texts": ["evidence"]})
                assert error.value.code == "BAD_RESPONSE"
    asyncio.run(check())


def test_elevenlabs_v3_tags_audio_and_no_replay_after_server_failure():
    async def check():
        sent, attempts = [], 0

        async def handler(request):
            sent.append(json.loads(request.content))
            assert request.headers["xi-api-key"] == "dummy-key"
            assert "/voice%2Fid/stream?" in str(request.url)
            return httpx.Response(200, headers={"content-type": "audio/mpeg"}, stream=Chunks(b"mp3-data"))

        document = config("elevenLabs", model="eleven_v3", params={"voice": "voice/id"}, slot="tts")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ProviderRegistry(document, Secrets({"apiKey": "dummy-key"}), client=client).get("tts")
            events = [event async for event in provider.stream({"text": "Hello. Again!", "emotion": "senang"})]
            assert events == [{"type": "audio", "data": b"mp3-data", "format": "mp3"}]
            assert sent[0]["text"] == "[excited] Hello. [excited] Again!"
            assert sent[0]["voice_settings"] == {"stability": 0.5}

        async def failed(_):
            nonlocal attempts
            attempts += 1
            return httpx.Response(503, text="secret vendor body")

        async with httpx.AsyncClient(transport=httpx.MockTransport(failed)) as client:
            provider = ProviderRegistry(document, Secrets({"apiKey": "dummy-key"}), client=client).get("tts")
            with pytest.raises(ProviderError):
                _ = [event async for event in provider.stream({"text": "hello"})]
            assert attempts == 1
    asyncio.run(check())


class FakeWs:
    def __init__(self, messages):
        self.messages, self.sent, self.closed = list(messages), [], False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def send(self, payload):
        self.sent.append(msgpack.unpackb(payload, raw=False))

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.messages:
            raise StopAsyncIteration
        return msgpack.packb(self.messages.pop(0), use_bin_type=True)


@pytest.mark.parametrize(("base_url", "websocket_url"), (
    ("wss://api.fish.audio/v1/tts", "wss://api.fish.audio/v1/tts/live"),
    ("wss://api.fish.audio/v1/tts/live", "wss://api.fish.audio/v1/tts/live"),
    ("wss://provider.test/v1/tts", "wss://provider.test/v1/tts"),
))
def test_fish_messagepack_protocol_native_emotion_and_cleanup(base_url, websocket_url):
    async def check():
        socket = FakeWs([{"event": "audio", "audio": b"audio"}, {"event": "finish", "reason": "stop"}])
        options = []

        def connect(uri, **kwargs):
            options.append((uri, kwargs))
            return socket

        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
            settings = config("fishAudio", profile={"baseUrl": base_url}, slot="tts", model="s3-pro",
                              params={"voice": "fixture-voice"})
            credentials = Secrets({"apiKey": "fixture-key"})
            provider = ProviderRegistry(settings, credentials, client=client, ws_connect=connect).get("tts")
            events = [event async for event in provider.stream({"text": "Hello.", "speechEmotion": "happy"})]
            assert events == [{"type": "audio", "data": b"audio", "format": "mp3"}]
            assert [item["event"] for item in socket.sent] == ["start", "text", "flush", "stop"]
            assert socket.sent[0]["request"]["reference_id"] == "fixture-voice"
            assert socket.sent[0]["request"]["format"] == "mp3"
            assert "sample_rate" not in socket.sent[0]["request"]
            assert socket.sent[1]["text"] == "[happy] Hello."
            assert len(options) == 1
            uri, kwargs = options[0]
            assert uri == websocket_url
            assert kwargs["additional_headers"]["Authorization"] == "Bearer fixture-key"
            assert kwargs["additional_headers"]["model"] == "s3-pro"
            assert kwargs["proxy"] is None and socket.closed
            assert credentials.requests == [("provider", base_url, "tts")]
    asyncio.run(check())


def test_fish_progressive_pcm_is_emitted_before_provider_finish():
    async def check():
        socket = FakeWs([{"event": "audio", "audio": b"\x01\x00"}, {"event": "finish", "reason": "stop"}])
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
            settings = config("fishAudio", slot="tts", params={"format": "mp3"})
            provider = ProviderRegistry(settings, Secrets(), client=client,
                                        ws_connect=lambda *_args, **_kwargs: socket).get("tts")
            stream = provider.stream({"text": "Hello.", "progressivePlayback": True})
            async with aclosing(stream):
                assert await anext(stream) == {"type": "audio", "data": b"\x01\x00", "format": "pcm", "sampleRate": 44100}
                assert socket.messages == [{"event": "finish", "reason": "stop"}]
                assert not socket.closed
            assert socket.sent[0]["request"]["format"] == "pcm"
            assert socket.sent[0]["request"]["sample_rate"] == 44100
            assert socket.closed
    asyncio.run(check())


def test_fish_redirect_hook_refuses_redirect_without_connecting():
    from websockets.exceptions import InvalidStatus
    from websockets.http11 import Response
    from websockets.datastructures import Headers

    error = InvalidStatus(Response(302, "Found", Headers({"Location": "wss://other.test"})))
    connector = NoRedirectConnect("wss://provider.test")
    assert isinstance(connector.process_redirect(error), ProviderError)


def test_capability_checks_unconfigured_slots_and_explicit_test_slot():
    async def check():
        calls = 0

        async def handler(_):
            nonlocal calls
            calls += 1
            return sse_response(OPEN_TEXT, "[DONE]")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            registry = ProviderRegistry(config(), None, client=client)
            assert registry.status("stt") == {"available": False, "code": "UNCONFIGURED"}
            assert registry.status("llm")["available"] is True
            assert calls == 0
            assert await registry.test_slot() == {"available": True, "code": None}
            assert calls == 1
            disabled = config(profile={"capabilities": {"llm": False}})
            assert ProviderRegistry(disabled, None, client=client).status("llm") == {"available": False, "code": "UNSUPPORTED"}
    asyncio.run(check())


def test_consumer_stop_closes_stream_immediately_without_replay():
    async def check():
        stream = Chunks(("data: " + json.dumps(OPEN_TEXT) + "\n\ndata: [DONE]\n\n").encode())
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse_response(stream=stream))) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            events = provider.stream({"messages": [{"role": "user", "content": "hello"}]})
            assert (await anext(events))["delta"] == "Hello"
            await events.aclose()
            assert stream.closed
    asyncio.run(check())


def test_stream_request_snapshot_is_captured_before_first_pull():
    async def check():
        bodies = []

        async def handler(request):
            bodies.append(json.loads(request.content))
            return sse_response(OPEN_TEXT, "[DONE]")

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            request = {"messages": [{"role": "user", "content": "original"}]}
            events = provider.stream(request)
            request["messages"][0]["content"] = "changed"
            _ = [event async for event in events]
            assert bodies[0]["messages"][0]["content"] == "original"
            with pytest.raises(AttributeError):
                provider.model = "changed"
    asyncio.run(check())


def test_raw_heartbeat_bytes_reset_idle_deadline_but_not_total_deadline():
    async def check():
        class Heartbeats(Chunks):
            async def __aiter__(self):
                for _ in range(20):
                    yield b": heartbeat\n\n"
                    await asyncio.sleep(0.03)

        stream = Heartbeats()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse_response(stream=stream))) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            started = time.monotonic()
            with pytest.raises(ProviderError) as error:
                await provider.complete({"messages": [{"role": "user", "content": "hello"}],
                    "timeouts": {"firstByteMs": 40, "idleMs": 80, "totalMs": 120}})
            assert error.value.code == "TIMEOUT"
            assert 0.09 <= time.monotonic() - started < 0.3
            await asyncio.sleep(0.04)  # allow cancelled body pull to unwind
            assert stream.closed
    asyncio.run(check())


def test_cancel_ignoring_late_transport_response_is_closed_after_pending_pull_settles():
    async def check():
        stream = Chunks(("data: " + json.dumps(OPEN_TEXT) + "\n\ndata: [DONE]\n\n").encode())

        async def uncooperative(_):
            try:
                await asyncio.sleep(1)
            except asyncio.CancelledError:
                await asyncio.sleep(0.04)
                return sse_response(stream=stream)

        async with httpx.AsyncClient(transport=httpx.MockTransport(uncooperative)) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            started = time.perf_counter()
            with pytest.raises(ProviderError) as error:
                await provider.complete({"messages": [{"role": "user", "content": "hello"}],
                    "timeouts": {"firstByteMs": 15}})
            assert error.value.code == "TIMEOUT"
            assert time.perf_counter() - started < 0.15
            await asyncio.sleep(0.12)
            assert stream.closed
    asyncio.run(check())


def test_idle_timeout_after_first_raw_byte_and_invalid_embedding_deadline():
    async def check():
        class Idle(Chunks):
            async def __aiter__(self):
                yield b": heartbeat\n\n"
                await asyncio.sleep(1)

        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse_response(stream=Idle()))) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            with pytest.raises(ProviderError) as error:
                await provider.complete({"messages": [{"role": "user", "content": "hello"}],
                    "timeouts": {"firstByteMs": 1000, "idleMs": 10}})
            assert error.value.code == "TIMEOUT"
            embed = ProviderRegistry(config("localEmbedding", model="bge-m3-d768", slot="memoryEmbedding"), None, client=client).get("memoryEmbedding")
            with pytest.raises(ProviderError) as error:
                await embed.embed({"texts": ["original"], "timeouts": {"totalMs": "bad"}})
            assert error.value.code == "BAD_REQUEST"
    asyncio.run(check())


@pytest.mark.parametrize("limit", ["firstByteMs", "idleMs", "totalMs"])
def test_late_buffered_bytes_cannot_reset_an_expired_deadline(monkeypatch, limit):
    now = [10.0]
    monkeypatch.setattr(provider_transport, "time", SimpleNamespace(perf_counter=lambda: now[0]))

    async def check():
        class LateBytes(Chunks):
            async def __aiter__(self):
                if limit == "idleMs":
                    yield b": heartbeat\n\n"
                # Model an event-loop stall before already-buffered bytes are
                # observed, without relying on scheduler timing or a real sleep.
                now[0] += 1
                yield ("data: " + json.dumps(OPEN_TEXT) + "\n\ndata: [DONE]\n\n").encode()

        stream = LateBytes()
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: sse_response(stream=stream))) as client:
            provider = ProviderRegistry(config(), None, client=client).get("llm")
            limits = {"firstByteMs": 0, "idleMs": 0, "totalMs": 0, limit: 10}
            events = provider.stream({"messages": [{"role": "user", "content": "hello"}], "timeouts": limits})
            try:
                with pytest.raises(ProviderError) as error:
                    await anext(events)
                assert error.value.code == "TIMEOUT"
                assert stream.closed
            finally:
                await events.aclose()
    asyncio.run(check())


def test_result_ready_after_total_deadline_is_discarded_and_closed(monkeypatch):
    now = [10.0]
    monkeypatch.setattr(provider_transport, "time", SimpleNamespace(perf_counter=lambda: now[0]))

    async def check():
        closed = False

        async def operation(clock):
            nonlocal closed
            try:
                clock.touch()
                # Parsing completes after the total deadline while the event
                # loop has not yet had a chance to dispatch its timeout wakeup.
                now[0] += 1
                yield {"type": "text", "delta": "late output"}
            finally:
                closed = True

        events = provider_transport.resilient_stream(operation, timeouts={"totalMs": 10})
        try:
            with pytest.raises(ProviderError) as error:
                await anext(events)
            assert error.value.code == "TIMEOUT"
            assert closed
        finally:
            await events.aclose()
    asyncio.run(check())
