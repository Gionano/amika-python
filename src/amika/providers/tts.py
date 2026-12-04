"""Fish MessagePack streaming and non-replayed ElevenLabs MP3 streaming."""

import asyncio
from urllib.parse import quote

import msgpack
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus, WebSocketException

from .adapters import Adapter, request_snapshot
from .errors import ProviderCleanupError, ProviderError
from .speech_text import ELEVEN_MODELS, eleven_params, eleven_text, fish_params, fish_text, valid_voice
from .transport import checked_headers, checked_url, response_bytes


FISH_AUDIO_WS_URL = "wss://api.fish.audio/v1/tts/live"
LEGACY_FISH_AUDIO_WS_URL = "wss://api.fish.audio/v1/tts"
FISH_PCM_SAMPLE_RATE = 44100


class NoRedirectConnect(connect):
    def process_redirect(self, exc):
        if isinstance(exc, InvalidStatus) and 300 <= exc.response.status_code < 400:
            return ProviderError("BAD_REQUEST")
        return exc


class ElevenLabs(Adapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_retries = 0  # synthesis may already have consumed credits

    def stream(self, request):
        return self._stream(request_snapshot(request))

    async def _stream(self, request):
        self.require("tts")
        request = request_snapshot(request)
        voice = request.get("voice", self._params.get("voice"))
        if not isinstance(request.get("text"), str) or self.model not in ELEVEN_MODELS or not valid_voice(voice) or request.get("format", self._params.get("format", "mp3")) != "mp3":
            raise ProviderError("BAD_REQUEST")
        params = eleven_params(self._params.get("elevenLabs"), request.get("elevenLabs"), self.model)
        text = eleven_text(request, params, self.model)
        if not text:
            return

        async def operation(clock):
            if not self._credentials.get("apiKey"):
                raise ProviderError("AUTH")
            headers = {**self.headers(), "xi-api-key": self._credentials["apiKey"], "Content-Type": "application/json", "Accept": "audio/mpeg"}
            voice_settings = {"stability": params["stability"]} if self.model == "eleven_v3" else {
                "stability": params["stability"], "similarity_boost": params["similarityBoost"], "speed": params["speed"], "style": 0, "use_speaker_boost": False}
            base = self._profile["baseUrl"]
            url = base.rstrip("/") + "/text-to-speech/" + quote(voice, safe="") + "/stream?output_format=mp3_44100_128"
            response = await self.transport.request(base, url, headers=headers, json={"text": text, "model_id": self.model, "voice_settings": voice_settings})
            try:
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type not in ("audio/mpeg", "audio/mp3", "application/octet-stream"):
                    raise ProviderError("BAD_RESPONSE")
                has_audio = False
                async for data in response_bytes(response, clock, maximum=64 * 1024 * 1024):
                    has_audio = True
                    yield {"type": "audio", "data": data, "format": "mp3"}
                if not has_audio:
                    raise ProviderError("BAD_RESPONSE")
            except (Exception, asyncio.CancelledError) as error:
                # httpx also closes at natural byte-stream exhaustion and marks
                # is_closed before invoking the transport's actual close.
                if response.is_closed and not isinstance(error, ProviderError):
                    raise ProviderCleanupError(response) from None
                raise
            finally:
                try:
                    await response.aclose()
                except (Exception, asyncio.CancelledError):
                    raise ProviderCleanupError(response) from None

        runner = self.run(operation, request, strict_cleanup=True)
        try:
            async for event in runner:
                yield event
        finally:
            await runner.aclose()

    async def complete(self, request):
        raise ProviderError("UNSUPPORTED")


class FishAudio(Adapter):
    def __init__(self, *args, ws_connect=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._ws_connect = ws_connect or NoRedirectConnect

    def stream(self, request):
        return self._stream(request_snapshot(request))

    async def _stream(self, request):
        self.require("tts")
        request = request_snapshot(request)
        progressive = request.get("progressivePlayback", False)
        if (not isinstance(request.get("text"), str) or type(request.get("sentenceIndex", 0)) is not int
                or request.get("sentenceIndex", 0) < 0 or type(progressive) is not bool):
            raise ProviderError("BAD_REQUEST")
        params = fish_params(self._params, request)
        audio_format = "pcm" if progressive else params.get("format", "mp3")
        voice = params.get("voice", "")  # absent voice intentionally uses provider default
        if not isinstance(voice, str):
            raise ProviderError("BAD_REQUEST")
        text = fish_text(request, params)
        if not text:
            return

        async def operation(clock):
            base = self._profile["baseUrl"]
            # Earlier settings used the REST path on the Fish Audio WebSocket origin.
            live_url = FISH_AUDIO_WS_URL if base == LEGACY_FISH_AUDIO_WS_URL else base
            endpoint = checked_url(base, live_url, websocket=True)
            headers = self.headers()
            if self._credentials.get("apiKey"):
                headers["Authorization"] = "Bearer " + self._credentials["apiKey"]
            headers["model"] = self.model
            checked_headers(headers)
            try:
                session = self._ws_connect(endpoint, additional_headers=headers, proxy=None,
                    open_timeout=None, close_timeout=1, max_size=2 * 1024 * 1024, max_queue=16)
                websocket = await session.__aenter__()
                try:
                    start = {"text": "", "reference_id": voice, "format": audio_format, "latency": params["latency"],
                             "temperature": params["temperature"], "top_p": params["topP"], "prosody": params["prosody"]}
                    if progressive:
                        start["sample_rate"] = FISH_PCM_SAMPLE_RATE
                    for value in ({"event": "start", "request": start}, {"event": "text", "text": text}, {"event": "flush"}, {"event": "stop"}):
                        await websocket.send(msgpack.packb(value, use_bin_type=True))
                    has_audio = False
                    async for raw in websocket:
                        clock.touch()
                        if not isinstance(raw, bytes):
                            raise ProviderError("BAD_RESPONSE")
                        try:
                            message = msgpack.unpackb(raw, raw=False)
                        except (ValueError, msgpack.exceptions.UnpackException):
                            raise ProviderError("BAD_RESPONSE") from None
                        if not isinstance(message, dict):
                            raise ProviderError("BAD_RESPONSE")
                        if message.get("event") == "audio":
                            if not isinstance(message.get("audio"), bytes):
                                raise ProviderError("BAD_RESPONSE")
                            if message["audio"]:
                                has_audio = True
                                event = {"type": "audio", "data": message["audio"], "format": audio_format}
                                if progressive:
                                    event["sampleRate"] = FISH_PCM_SAMPLE_RATE
                                yield event
                        elif message.get("event") == "finish":
                            if message.get("reason") == "error":
                                raise ProviderError("SERVER")
                            if not has_audio:
                                raise ProviderError("BAD_RESPONSE")
                            return
                    raise ProviderError("NETWORK")
                finally:
                    try:
                        await session.__aexit__(None, None, None)
                    except (Exception, asyncio.CancelledError):
                        raise ProviderCleanupError(session) from None
            except InvalidStatus as error:
                status = error.response.status_code
                raise ProviderError("AUTH" if status in (401, 403) else "RATE_LIMIT" if status == 429 else "SERVER" if status >= 500 else "BAD_REQUEST") from None
            except WebSocketException:
                raise ProviderError("NETWORK") from None

        runner = self.run(operation, request, strict_cleanup=True)
        try:
            async for event in runner:
                yield event
        finally:
            await runner.aclose()

    async def complete(self, request):
        raise ProviderError("UNSUPPORTED")
