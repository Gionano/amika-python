"""Provider slots preserve validated immutable operation snapshots."""

from copy import deepcopy
from types import MappingProxyType

from amika.settings.schema import SettingsError, validate_document
from amika.settings.service import resolve_slot
from .adapters import AnthropicNative, LocalEmbedding, OpenAiCompatible, deep_merge
from .errors import ProviderError
from .speech_text import ELEVEN_MODELS, valid_voice
from .transport import HttpTransport, checked_headers, checked_url
from .tts import ElevenLabs, FishAudio


CAPABILITIES = {
    "openaiCompatible": {"llm": True, "images": False, "jsonMode": False, "stt": False, "tts": False},
    "anthropicNative": {"llm": True, "images": True, "jsonMode": False, "stt": False, "tts": False},
    "fishAudio": {"llm": False, "images": False, "jsonMode": False, "stt": False, "tts": True},
    "elevenLabs": {"llm": False, "images": False, "jsonMode": False, "stt": False, "tts": True},
    "localEmbedding": {"llm": False, "images": False, "jsonMode": False, "stt": False, "tts": False, "embeddings": True},
}
SLOT_CAPABILITIES = {"llm": "llm", "surface": "llm", "reflection": "llm", "router": "llm", "planner": "llm", "visionFilter": "llm", "memoryWriter": "llm", "vision": "images", "stt": "stt", "tts": "tts", "memoryEmbedding": "embeddings"}
ADAPTERS = {"openaiCompatible": OpenAiCompatible, "anthropicNative": AnthropicNative,
            "fishAudio": FishAudio, "elevenLabs": ElevenLabs, "localEmbedding": LocalEmbedding}


class _ProviderSlots:
    """Validate and resolve the same adapter configuration with or without I/O."""

    def __init__(self, document, credential_resolver):
        try:
            self._document = validate_document(document, persisted="version" in document)
        except (SettingsError, TypeError):
            raise ProviderError("BAD_REQUEST") from None
        self._resolver = credential_resolver
        self._transport = self._ws_connect = None
        self._instances = {}
        self._problems = {}

    def _build(self, slot):
        try:
            selected = resolve_slot(self._document, slot)
            if not selected or not selected.get("profile"):
                raise ProviderError("UNCONFIGURED")
            source = self._document["profiles"].get(selected["profile"])
            if not source:
                raise ProviderError("UNCONFIGURED")
            profile = deep_merge(source, source.get("models", {}).get(selected["model"]))
            adapter = profile["adapter"]
            capabilities = {**CAPABILITIES[adapter]}
            for name, flag in (("images", "supportsImages"), ("jsonMode", "supportsJsonMode"), ("stt", "supportsStt")):
                if flag in profile.get("flags", {}):
                    capabilities[name] = profile["flags"][flag]
            capabilities.update(profile.get("capabilities", {}))
            required = SLOT_CAPABILITIES[slot]
            operation = "llm" if slot == "vision" else required
            implemented = adapter == "openaiCompatible" if operation == "stt" else CAPABILITIES[adapter].get(operation)
            if not implemented or not capabilities.get(required) or slot == "vision" and not capabilities.get("llm"):
                raise ProviderError("UNSUPPORTED")
            checked_url(profile["baseUrl"], websocket=adapter == "fishAudio")
            credentials = self._resolver.profile_secrets(selected["profile"], deepcopy(profile), slot) if self._resolver is not None else {}
            if not isinstance(credentials, dict):
                raise ProviderError("AUTH")
            checked_headers(credentials.get("headers"))
            if profile.get("apiKeyEnv") and not credentials.get("apiKey") or adapter == "elevenLabs" and not credentials.get("apiKey"):
                raise ProviderError("AUTH")
            params = selected.get("params", {})
            if adapter == "elevenLabs" and (selected["model"] not in ELEVEN_MODELS or not valid_voice(params.get("voice")) or params.get("format", "mp3") != "mp3"):
                raise ProviderError("BAD_REQUEST")
            kwargs = {"ws_connect": self._ws_connect} if adapter == "fishAudio" else {}
            return ADAPTERS[adapter](profile, selected["model"], params, selected.get("timeouts", {}),
                                    deepcopy(credentials), MappingProxyType(capabilities), self._transport, **kwargs)
        except ProviderError:
            raise
        except Exception:
            raise ProviderError("BAD_REQUEST") from None

    def get(self, slot):
        if slot not in self._instances and slot not in self._problems:
            try:
                self._instances[slot] = self._build(slot)
            except ProviderError as error:
                self._problems[slot] = error.code
        return self._instances.get(slot)


def configured_slot_available(document, credential_resolver, slot):
    """Check local prerequisites without opening a network client or exposing an adapter."""
    return _ProviderSlots(document, credential_resolver).get(slot) is not None


class ProviderRegistry(_ProviderSlots):
    def __init__(self, document, credential_resolver, *, client=None, ws_connect=None):
        super().__init__(document, credential_resolver)
        self._transport = HttpTransport(client)
        self._ws_connect = ws_connect

    def status(self, slot):
        provider = self.get(slot)
        return {"available": provider is not None, "code": None if provider else self._problems.get(slot, "UNCONFIGURED")}

    def reply_options(self):
        """Inspect configured voice capability and personality without making a TTS request."""
        provider = self.get('tts')
        options = {'tts_available': provider is not None,
                   'tts_params': provider.params_snapshot if provider is not None else {}}
        if 'personality' in self._document:
            options['personality'] = deepcopy(self._document['personality'])
        return options

    async def test_slot(self, slot="llm"):
        """Explicit user-triggered bounded request; never runs during discovery."""
        provider = self.get(slot)
        if provider is None:
            raise ProviderError(self._problems.get(slot, "UNCONFIGURED"))
        if slot == "memoryEmbedding":
            await provider.health()
        elif SLOT_CAPABILITIES.get(slot) in ("llm", "images"):
            await provider.complete({"messages": [{"role": "user", "content": "hi"}], "maxTokens": 8,
                                     "timeouts": {"firstByteMs": 10000, "idleMs": 10000, "totalMs": 10000}})
        else:
            raise ProviderError("UNSUPPORTED")
        return {"available": True, "code": None}

    async def aclose(self):
        await self._transport.close()
