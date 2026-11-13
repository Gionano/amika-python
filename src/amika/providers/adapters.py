"""Canonical OpenAI-compatible, Anthropic, STT and local embedding operations."""

from copy import deepcopy
import hashlib
import json
import math
import re
from urllib.parse import urlsplit

from .errors import ProviderError
from .transport import bounded_json, checked_headers, checked_url, close_response, resilient_stream, sse


def deep_merge(*values):
    result = {}
    for value in values:
        for key, item in (value if isinstance(value, dict) else {}).items():
            result[key] = deep_merge(result.get(key), item) if isinstance(item, dict) else deepcopy(item)
    return result


def request_snapshot(request):
    if not isinstance(request, dict):
        raise ProviderError("BAD_REQUEST")
    return {key: value if key == "cancel_event" else deepcopy(value) for key, value in request.items()}


def messages_input(value):
    if not isinstance(value, list) or not value or len(value) > 256:
        raise ProviderError("BAD_REQUEST")
    result = deepcopy(value)
    for message in result:
        if not isinstance(message, dict) or message.get("role") not in ("system", "user", "assistant"):
            raise ProviderError("BAD_REQUEST")
        content = message.get("content")
        if isinstance(content, str):
            continue
        if not isinstance(content, list):
            raise ProviderError("BAD_REQUEST")
        for part in content:
            if not isinstance(part, dict) or not (part.get("type") == "text" and isinstance(part.get("text"), str) or
                part.get("type") == "image" and isinstance(part.get("base64"), str) and
                isinstance(part.get("mime"), str) and re.fullmatch(r"image/[a-z0-9.+-]+", part["mime"], re.I)):
                raise ProviderError("BAD_REQUEST")
    try:
        if len(json.dumps(result).encode("utf8")) > 16 * 1024 * 1024:
            raise ProviderError("BAD_REQUEST")
    except (TypeError, ValueError):
        raise ProviderError("BAD_REQUEST") from None
    return result


def event_json(value):
    try:
        result = json.loads(value)
    except (ValueError, TypeError):
        raise ProviderError("BAD_RESPONSE") from None
    if not isinstance(result, dict):
        raise ProviderError("BAD_RESPONSE")
    return result


def finite(value):
    return type(value) in (float, int) and math.isfinite(value)


class Adapter:
    def __init__(self, profile, model, params, timeouts, credentials, capabilities, transport):
        self._profile, self._model = deepcopy(profile), model
        self._params, self._timeouts = deepcopy(params or {}), deepcopy(timeouts or {})
        self._credentials = deepcopy(credentials or {})
        self.capabilities, self.transport = capabilities, transport
        self.max_retries = 2

    @property
    def model(self):
        return self._model

    @property
    def params_snapshot(self):
        """Detached operation parameters; credentials are never part of this view."""
        return deepcopy(self._params)

    def require(self, capability):
        if not self.capabilities.get(capability):
            raise ProviderError("UNSUPPORTED")

    def headers(self):
        if self._profile.get("apiKeyEnv") and not self._credentials.get("apiKey"):
            raise ProviderError("AUTH")
        return checked_headers(self._credentials.get("headers"))

    def extras(self):
        return deep_merge(self._profile.get("bodyExtras"), self._credentials.get("bodyExtras"),
                          self._params.get("bodyExtras"), self._credentials.get("slotBodyExtras"))

    def run(self, factory, request, *, strict_cleanup=False):
        return resilient_stream(factory, timeouts={**self._timeouts, **request.get("timeouts", {})},
                                cancel_event=request.get("cancel_event"), max_retries=self.max_retries,
                                strict_cleanup=strict_cleanup or request.get('_nativeCleanup') is True)

    async def complete(self, request):
        result = {"text": ""}
        async for event in self.stream(request):
            if event["type"] == "text":
                result["text"] += event["delta"]
            elif event["type"] == "usage":
                for key in ("inputTokens", "outputTokens"):
                    if key in event:
                        result[key] = event[key]
            elif event["type"] == "done" and "finishReason" in event:
                result["finishReason"] = event["finishReason"]
        return result


class OpenAiCompatible(Adapter):
    def auth_headers(self):
        values = self.headers()
        if self._credentials.get("apiKey"):
            values["Authorization"] = "Bearer " + self._credentials["apiKey"]
        return values

    def stream(self, request):
        return self._stream(request_snapshot(request))

    async def _stream(self, request):
        self.require("llm")
        request = request_snapshot(request)

        async def operation(clock):
            params = {**self._params, **request}
            messages = messages_input(request.get("messages"))
            if params.get("json") and not self.capabilities.get("jsonMode"):
                messages.append({"role": "system", "content": "Return exactly one valid JSON object without markdown."})
            for message in messages:
                if isinstance(message["content"], list):
                    blocks = []
                    for part in message["content"]:
                        if part["type"] == "text":
                            blocks.append(part)
                        else:
                            self.require("images")
                            blocks.append({"type": "image_url", "image_url": {
                                "url": f"data:{part['mime']};base64,{part['base64']}"}})
                    message["content"] = blocks
            body = {**self.extras(), "model": self.model, "messages": messages, "stream": True}
            for source, target in (("temperature", "temperature"), ("maxTokens", "max_tokens")):
                if params.get(source) is not None:
                    body[target] = params[source]
            if params.get("json") and self.capabilities.get("jsonMode"):
                body["response_format"] = {"type": "json_object"}
            if self._profile.get("flags", {}).get("supportsStreamUsage"):
                body["stream_options"] = {"include_usage": True}
            for name in [*self._profile.get("omitParams", []), *self._params.get("omitParams", [])]:
                body.pop(name, None)
            base = self._profile["baseUrl"]
            response = await self.transport.request(base, base.rstrip("/") + "/chat/completions",
                headers={**self.auth_headers(), "Content-Type": "application/json"}, json=body)
            finished, reason = False, None
            try:
                async for raw in sse(response, clock, strict_cleanup=request.get('_nativeCleanup') is True):
                    if raw.strip() == "[DONE]":
                        finished = True
                        break
                    data = event_json(raw)
                    if not isinstance(data.get("choices"), list):
                        raise ProviderError("BAD_RESPONSE")
                    choice = data["choices"][0] if data["choices"] else {}
                    if not isinstance(choice, dict):
                        raise ProviderError("BAD_RESPONSE")
                    delta = choice.get("delta", {})
                    if not isinstance(delta, dict):
                        raise ProviderError("BAD_RESPONSE")
                    text = delta.get("content")
                    if text is not None and not isinstance(text, str):
                        raise ProviderError("BAD_RESPONSE")
                    # reasoning_content/tool vendor payloads never become chat speech.
                    if text:
                        yield {"type": "text", "delta": text}
                    if choice.get("finish_reason") is not None:
                        reason, finished = choice["finish_reason"], True
                    usage = data.get("usage")
                    if isinstance(usage, dict):
                        event = {"type": "usage"}
                        for source, target in (("prompt_tokens", "inputTokens"), ("completion_tokens", "outputTokens")):
                            if finite(usage.get(source)):
                                event[target] = usage[source]
                        if len(event) > 1:
                            yield event
                if not finished:
                    raise ProviderError("BAD_RESPONSE")
                yield {"type": "done", **({"finishReason": reason} if reason is not None else {})}
            finally:
                await close_response(response, strict_cleanup=request.get('_nativeCleanup') is True)

        runner = self.run(operation, request)
        try:
            async for event in runner:
                yield event
        finally:
            await runner.aclose()

    async def transcribe(self, request):
        self.require("stt")
        request = request_snapshot(request)
        native = request.get('_nativeCleanup') is True
        if not isinstance(request.get("audio"), bytes) or not isinstance(request.get("filename"), str) or not isinstance(request.get("mime"), str):
            raise ProviderError("BAD_REQUEST")
        if native and (len(request['audio']) > 1024 * 1024 or request['mime'] != 'audio/wav'
                or request['filename'] != 'audio.wav'):
            raise ProviderError('BAD_REQUEST')

        async def operation(clock):
            body = {"model": self.model, "response_format": "verbose_json" if self._profile.get("flags", {}).get("supportsVerboseStt") else "json"}
            for key in ("language", "prompt"):
                value = request.get(key, self._params.get(key))
                if value:
                    body[key] = value
            base = self._profile["baseUrl"]
            response = await self.transport.request(base, base.rstrip("/") + "/audio/transcriptions",
                headers=self.auth_headers(), data=body,
                files={"file": (request["filename"], request["audio"], request["mime"])})
            try:
                if native:
                    from .transport import response_bytes
                    chunks = [part async for part in response_bytes(response, clock,
                        maximum=256 * 1024, strict_cleanup=True)]
                    try:
                        data = json.loads(b''.join(chunks).decode('utf-8'),
                            parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
                    except (ValueError, UnicodeError, RecursionError):
                        raise ProviderError('BAD_RESPONSE') from None
                else:
                    data = await bounded_json(response, clock)
                if not isinstance(data, dict) or not isinstance(data.get("text"), str):
                    raise ProviderError("BAD_RESPONSE")
                if native:
                    try:
                        if len(data['text'].encode('utf-8')) > 32768 or '\0' in data['text']:
                            raise ValueError()
                    except (ValueError, UnicodeError):
                        raise ProviderError('BAD_RESPONSE') from None
                result = {"text": data["text"]}
                if isinstance(data.get("segments"), list):
                    if native and len(data['segments']) > 128:
                        raise ProviderError('BAD_RESPONSE')
                    normalized = []
                    segment_bytes = 0
                    for segment in data["segments"]:
                        if not isinstance(segment, dict):
                            raise ProviderError("BAD_RESPONSE")
                        item = {"text": segment.get("text", "") if isinstance(segment.get("text", ""), str) else ""}
                        if native:
                            if type(segment.get('text', '')) is not str or '\0' in item['text']:
                                raise ProviderError('BAD_RESPONSE')
                            try:
                                segment_bytes += len(item['text'].encode('utf-8'))
                            except UnicodeError:
                                raise ProviderError('BAD_RESPONSE') from None
                            if segment_bytes > 32768:
                                raise ProviderError('BAD_RESPONSE')
                        for source, target in (("no_speech_prob", "noSpeechProb"), ("avg_logprob", "avgLogprob"), ("compression_ratio", "compressionRatio")):
                            if finite(segment.get(source)):
                                item[target] = segment[source]
                        normalized.append(item)
                    result["segments"] = normalized
                elif native and 'segments' in data and data['segments'] is not None:
                    raise ProviderError('BAD_RESPONSE')
                if finite(data.get("duration")):
                    result["durationMs"] = data["duration"] * 1000
                yield result
            finally:
                await close_response(response, strict_cleanup=native)

        runner = self.run(operation, request)
        try:
            async for result in runner:
                return result
        finally:
            await runner.aclose()


class AnthropicNative(Adapter):
    def stream(self, request):
        return self._stream(request_snapshot(request))

    async def _stream(self, request):
        self.require("llm")
        request = request_snapshot(request)

        async def operation(clock):
            params = {**self._params, **request}
            messages = messages_input(request.get("messages"))
            if params.get("json"):
                messages.append({"role": "system", "content": "Return exactly one valid JSON object without markdown."})

            def blocks(content):
                if isinstance(content, str):
                    return [{"type": "text", "text": content}]
                result = []
                for part in content:
                    if part["type"] == "text":
                        result.append(part)
                    else:
                        self.require("images")
                        result.append({"type": "image", "source": {"type": "base64", "media_type": part["mime"], "data": part["base64"]}})
                return result

            system = [block for message in messages if message["role"] == "system" for block in blocks(message["content"])]
            if any(block["type"] != "text" for block in system):
                raise ProviderError("BAD_REQUEST")
            body = {**self.extras(), "model": self.model, "max_tokens": params.get("maxTokens", self._profile.get("defaultMaxTokens", 1024)),
                    "stream": True, "messages": [{"role": m["role"], "content": blocks(m["content"])} for m in messages if m["role"] != "system"]}
            if system:
                body["system"] = system
            if params.get("temperature") is not None:
                body["temperature"] = params["temperature"]
            headers = {**self.headers(), "Content-Type": "application/json", "anthropic-version": self._profile.get("anthropicVersion", "2023-06-01")}
            if self._credentials.get("apiKey"):
                headers["x-api-key"] = self._credentials["apiKey"]
            base = self._profile["baseUrl"].rstrip("/")
            response = await self.transport.request(base, base + ("" if base.endswith("/v1") else "/v1") + "/messages", headers=headers, json=body)
            stopped, reason = False, None
            try:
                async for raw in sse(response, clock, strict_cleanup=request.get('_nativeCleanup') is True):
                    data = event_json(raw)
                    if not isinstance(data.get("type"), str):
                        raise ProviderError("BAD_RESPONSE")
                    if data["type"] == "error":
                        code = {"authentication_error": "AUTH", "permission_error": "AUTH", "rate_limit_error": "RATE_LIMIT",
                                "overloaded_error": "SERVER", "api_error": "SERVER", "invalid_request_error": "BAD_REQUEST"}.get(data.get("error", {}).get("type"), "BAD_RESPONSE")
                        raise ProviderError(code)
                    if data["type"] == "content_block_start" and data.get("content_block", {}).get("type") == "text":
                        text = data["content_block"].get("text")
                        if text:
                            if not isinstance(text, str):
                                raise ProviderError("BAD_RESPONSE")
                            yield {"type": "text", "delta": text}
                    if data["type"] == "content_block_delta" and data.get("delta", {}).get("type") == "text_delta":
                        text = data["delta"].get("text")
                        if not isinstance(text, str):
                            raise ProviderError("BAD_RESPONSE")
                        if text:
                            yield {"type": "text", "delta": text}
                    usage = data.get("message", {}).get("usage") if data["type"] == "message_start" else data.get("usage") if data["type"] == "message_delta" else None
                    if isinstance(usage, dict):
                        event = {"type": "usage"}
                        for source, target in (("input_tokens", "inputTokens"), ("output_tokens", "outputTokens")):
                            if finite(usage.get(source)):
                                event[target] = usage[source]
                        if len(event) > 1:
                            yield event
                    if data["type"] == "message_delta" and data.get("delta", {}).get("stop_reason") is not None:
                        reason = data["delta"]["stop_reason"]
                    if data["type"] == "message_stop":
                        stopped = True
                        break
                if not stopped:
                    raise ProviderError("BAD_RESPONSE")
                yield {"type": "done", **({"finishReason": reason} if reason is not None else {})}
            finally:
                await close_response(response, strict_cleanup=request.get('_nativeCleanup') is True)

        runner = self.run(operation, request)
        try:
            async for event in runner:
                yield event
        finally:
            await runner.aclose()


class LocalEmbedding(Adapter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.max_retries = 0
        base = self._profile["baseUrl"]
        parsed = urlsplit(checked_url(base))
        if parsed.hostname not in ("127.0.0.1", "localhost", "::1") or parsed.path not in ("", "/") or self.model != "bge-m3-d768":
            raise ProviderError("BAD_REQUEST")

    async def embed(self, request):
        self.require("embeddings")
        request = request_snapshot(request)
        texts, task = request.get("texts"), request.get("taskType", "document")
        if not isinstance(texts, list) or not 1 <= len(texts) <= 8 or any(not isinstance(t, str) or not t.strip() or len(t) > 20000 for t in texts) or task not in ("query", "document"):
            raise ProviderError("BAD_REQUEST")
        ceiling = 300 if task == "query" else 60000
        limits = request.get("timeouts", {})
        if not isinstance(limits, dict) or set(limits) - {"firstByteMs", "idleMs", "totalMs"} or any(not finite(v) or v < 0 for v in limits.values()):
            raise ProviderError("BAD_REQUEST")
        request["timeouts"] = {name: min(ceiling, max(1, limits.get(name, ceiling))) for name in ("firstByteMs", "idleMs", "totalMs")}

        async def operation(clock):
            base = self._profile["baseUrl"].rstrip("/")
            response = await self.transport.request(base, base + "/embed", headers={"Content-Type": "application/json"}, json={"texts": texts, "task_type": task})
            try:
                data = await bounded_json(response, clock, strict_cleanup=True)
                if not isinstance(data, dict) or data.get("model") != self.model or data.get("dims") != 768 or not isinstance(data.get("embeddings"), list) or len(data["embeddings"]) != len(texts):
                    raise ProviderError("BAD_RESPONSE")
                vectors = []
                for vector in data["embeddings"]:
                    if not isinstance(vector, list) or len(vector) != 768 or any(not finite(v) for v in vector):
                        raise ProviderError("BAD_RESPONSE")
                    norm = math.sqrt(sum(v * v for v in vector))
                    if not math.isfinite(norm) or norm <= 0:
                        raise ProviderError("BAD_RESPONSE")
                    vectors.append([v / norm for v in vector])
                revision = data.get("revision")
                if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision)):
                    raise ProviderError("BAD_RESPONSE")
                yield {"model": self.model, "dimensions": 768, "vectors": vectors,
                       **({"revision": revision} if revision else {})}
            finally:
                await close_response(response, strict_cleanup=True)

        runner = self.run(operation, request, strict_cleanup=True)
        try:
            async for result in runner:
                return result
        finally:
            await runner.aclose()

    async def health(self, request=None):
        request = request_snapshot(request or {})
        limits = request.get("timeouts", {})
        if not isinstance(limits, dict) or set(limits) - {"firstByteMs", "idleMs", "totalMs"} or any(not finite(v) or v < 0 for v in limits.values()):
            raise ProviderError("BAD_REQUEST")
        request["timeouts"] = {name: max(1, limits.get(name, 1000)) for name in ("firstByteMs", "idleMs", "totalMs")}

        async def operation(clock):
            base = self._profile["baseUrl"].rstrip("/")
            response = await self.transport.request(base, base + "/health")
            try:
                data = await bounded_json(response, clock, strict_cleanup=True)
                if not isinstance(data, dict) or data.get("ok") is not True or data.get("tag") != self.model or data.get("model") != "BAAI/bge-m3" or data.get("dims") != 768 or data.get("device") not in ("cpu", "cuda"):
                    raise ProviderError("BAD_RESPONSE")
                revision = data.get("revision")
                if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{40}", revision)):
                    raise ProviderError("BAD_RESPONSE")
                yield {"ok": True, "model": self.model, "dimensions": 768, "device": data["device"], "revision": revision}
            finally:
                await close_response(response, strict_cleanup=True)

        runner = self.run(operation, request, strict_cleanup=True)
        try:
            async for result in runner:
                return result
        finally:
            await runner.aclose()

    async def embedding_identity(self, request=None):
        """Explicit health discovery pins an immutable model revision for memory."""
        status = await self.health(request)
        revision = status.get('revision')
        if not isinstance(revision, str) or not re.fullmatch(r'[a-f0-9]{40}', revision):
            raise ProviderError('BAD_RESPONSE')
        source = json.dumps({'adapter': 'localEmbedding',
            'origin': checked_url(self._profile['baseUrl']).rstrip('/'),
            'model': self.model, 'dimensions': 768}, sort_keys=True).encode('utf-8')
        return {'model': self.model, 'dimension': 768, 'embeddingRevision': revision,
            'providerFingerprint': hashlib.sha256(source).hexdigest()}
