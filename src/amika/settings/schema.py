"""Version-1 settings validation ported from the reference application's schema.

No developer-file layers are read implicitly. Public documents reject credentials.
"""

from copy import deepcopy
import ipaddress
import json
import math
from pathlib import Path, PureWindowsPath
import re
from urllib.parse import urlsplit

from amika.vision.contracts import (DEFAULT_JPEG_QUALITY, MAX_JPEG_QUALITY, MAX_JPEG_WIDTH,
                                    MIN_JPEG_QUALITY, MIN_JPEG_WIDTH)

SETTINGS_LIMIT = 64 * 1024
SLOT_NAMES = ("llm", "surface", "reflection", "router", "planner", "vision", "visionFilter", "stt", "tts", "memoryWriter", "memoryEmbedding")
ADAPTER_NAMES = ("openaiCompatible", "anthropicNative", "fishAudio", "elevenLabs", "localEmbedding")
FOLLOW_LLM_SLOTS = ("planner", "visionFilter", "surface", "reflection", "memoryWriter")
FLAGS = ("supportsImages", "supportsStt", "supportsVerboseStt", "supportsJsonMode", "supportsStreamUsage")
CAPABILITIES = ("llm", "images", "jsonMode", "stt", "tts", "embeddings")
PREFERENCE_FIELDS = ("voiceEnabled", "pttEnabled", "handsFreeEnabled", "automaticConversationEnabled",
                     "visionEnabled", "visionCommentaryEnabled", "memoryEnabled", "papEnabled",
                     "screenCaptureAllowed", "cameraCaptureAllowed")
IMAGE_PATH_FIELDS = ("cardPath", "referencePath", "workflowPath", "mappingPath")
IMAGE_NATIVE_FIELDS = ("allowLan", *IMAGE_PATH_FIELDS, "dailyLimit", "cooldownMs", "maxQueue")
DEFAULT_SCREEN_REGION = (0, 0, 1280, 720)
VISION_ANALYSIS_FIELDS = {
    "minInferenceIntervalMs": (2000, 2000, 10000),
    "freshnessMs": (5000, 2000, 5000),
    "screenChangeThreshold": (3.0, 1.0, 20.0),
    "webcamChangeThreshold": (5.0, 1.0, 25.0),
}
VISION_IMAGE_FIELDS = {
    "screenMaxWidth": (MAX_JPEG_WIDTH, MIN_JPEG_WIDTH, MAX_JPEG_WIDTH),
    "screenJpegQuality": (DEFAULT_JPEG_QUALITY, MIN_JPEG_QUALITY, MAX_JPEG_QUALITY),
    "webcamJpegQuality": (DEFAULT_JPEG_QUALITY, MIN_JPEG_QUALITY, MAX_JPEG_QUALITY),
}
_VISION_FIELDS = {**VISION_ANALYSIS_FIELDS, **VISION_IMAGE_FIELDS}
PROFILE_FIELDS = ("id", "adapter", "baseUrl", "apiKeyEnv", "flags", "headerNames", "bodyExtras", "omitParams", "capabilities", "anthropicVersion", "defaultMaxTokens", "models")
MODEL_FIELDS = ("flags", "capabilities", "bodyExtras", "omitParams", "anthropicVersion", "defaultMaxTokens")
PARAMS = ("temperature", "maxTokens", "json", "language", "prompt", "voice", "format", "bodyExtras", "omitParams", "topP", "latency", "progressivePlayback", "prosody", "expression", "inlineTags", "speechStyle", "debug", "elevenLabs")
UNSAFE_KEYS = {"__proto__", "constructor", "prototype", "safety", "moderation", "selfiemoderation", "persona", "personality", "system", "instructions", "messages", "tools", "toolchoice"}
EMOTIONS = set("terkejut marah bingung jengkel malu kesal sedih kagum sayang jahil penasaran netral senang shy neutral happy sad angry excited calm nervous confident surprised satisfied delighted scared worried upset frustrated depressed empathetic embarrassed disgusted moved proud relaxed grateful curious sarcastic disdainful unhappy anxious hysterical indifferent uncertain doubtful confused disappointed regretful guilty ashamed jealous envious hopeful optimistic pessimistic nostalgic lonely bored contemptuous sympathetic compassionate determined resigned".split())


class SettingsError(RuntimeError):
    def __init__(self, code="INVALID_SETTINGS"):
        self.code = code
        super().__init__({"INVALID_SETTINGS": "Settings do not match the supported schema.",
                          "CONFLICT": "Settings changed. Reload and retry.",
                          "STORAGE": "Settings storage is unavailable.",
                          "SECRET_STORAGE": "Secret storage is unavailable or could not be decrypted.",
                          "READ_ONLY": "Secret storage requires Windows DPAPI.",
                          "TOO_LARGE": "Settings exceed the size limit.",
                          "ORIGIN_CHANGE": "Changing the origin requires replacement credentials or explicit deletion.",
                          "NOT_FOUND": "The settings entry does not exist.",
                          "IN_USE": "A provider slot still uses this profile."}.get(code, "Settings operation failed."))


def invalid():
    raise SettingsError()


def object_fields(value, allowed):
    if type(value) is not dict or set(value) - set(allowed):
        invalid()
    return value


def bounded(value, maximum=SETTINGS_LIMIT):
    try:
        data = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
    except (TypeError, ValueError, RecursionError):
        invalid()
    if len(data) > maximum:
        raise SettingsError("TOO_LARGE")
    return value


def credential_name(value):
    return bool(re.search(r"key|token|secret|password|passwd|authorization|credential|cookie", value, re.I))


def looks_like_secret(value):
    return isinstance(value, str) and bool(re.search(r"\bBearer\s+\S+|\b(?:sk-|gsk_|gh[pousr]_|github_pat_|hf_|AIza)[a-z0-9_-]{12,}", value, re.I))


def text(value, maximum=512):
    if not isinstance(value, str) or len(value) > maximum or re.search(r"[\x00-\x1f\x7f]", value) or looks_like_secret(value) or re.search(r"\\\\|\$\{LOCAL\}|file://|(?:^|[\s\"'=(])(?:[a-z]:[\\/]|~[\\/]|/(?!/)[^\s])", value, re.I):
        invalid()
    return value


def identifier(value):
    text(value, 64)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", value) or value.lower() in UNSAFE_KEYS:
        invalid()
    return value


def header_name(value):
    text(value, 80)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*", value) or value.lower() == "host":
        invalid()
    return value.lower()


def _strings(value, validator=text):
    if not isinstance(value, list) or len(value) > 32:
        invalid()
    for item in value:
        validator(item)


def _booleans(value, fields):
    object_fields(value, fields)
    if any(type(item) is not bool for item in value.values()):
        invalid()


def _number(value, low, high, *, integer=False):
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value) or (integer and int(value) != value):
        invalid()


def _number_fields(value, limits):
    object_fields(value, limits)
    for name, item in value.items():
        _number(item, *limits[name])


def _omitted(value):
    text(value, 80)
    normalized = re.sub(r"[_-]", "", value).lower()
    if normalized in UNSAFE_KEYS or re.search(r"safety|moderat|persona|systemprompt", normalized):
        invalid()


def endpoint(value, *, websocket=False):
    """Return canonical origin, rejecting insecure public and metadata endpoints."""
    if not isinstance(value, str) or not re.match(r"^[a-z]+://", value, re.I) or re.search(r"[\s\\?#]", value):
        invalid()
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or "").rstrip(".").lower()
        port = parsed.port
    except ValueError:
        invalid()
    if parsed.scheme not in (("ws", "wss") if websocket else ("http", "https")) or parsed.username or parsed.password or not host:
        invalid()
    local = host == "localhost"
    blocked = host in {"metadata.google.internal", "metadata.goog", "instance-data", "instance-data.ec2.internal"}
    try:
        address = ipaddress.ip_address(host)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        blocked |= address.is_link_local or str(address) in {"100.100.100.200", "168.63.129.16", "192.0.0.192", "fd00:ec2::254"}
        if isinstance(address, ipaddress.IPv4Address):
            local |= any(address in ipaddress.ip_network(net) for net in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
        else:
            local |= address == ipaddress.ip_address("::1") or address in ipaddress.ip_network("fc00::/7")
        host = str(address)
    except ValueError:
        # Hostnames must be valid DNS names, not ambiguous numeric IP encodings.
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", host) or re.fullmatch(r"[0-9.]+|0x[0-9a-f]+", host):
            invalid()
    if blocked or parsed.scheme in ("http", "ws") and not local:
        invalid()
    authority = f"[{host}]" if ":" in host else host
    if port is not None and port != (443 if parsed.scheme in ("https", "wss") else 80):
        authority += f":{port}"
    return f"{parsed.scheme}://{authority}"


def split_extras(value=None, *, allow_secrets=False, depth=0):
    if value is None:
        return None, {}
    if type(value) is not dict or depth > 6 or len(value) > 64:
        invalid()
    public, secrets = {}, {}
    for key, item in value.items():
        normalized = re.sub(r"[_-]", "", key).lower()
        if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]{0,63}", key) or normalized in UNSAFE_KEYS or re.search(r"safety|moderat|persona|systemprompt", normalized):
            invalid()
        if credential_name(key) or looks_like_secret(item):
            if not allow_secrets or not isinstance(item, str) or not item or len(item) > 8192:
                invalid()
            secrets[key] = item
        elif type(item) is dict:
            child, hidden = split_extras(item, allow_secrets=allow_secrets, depth=depth + 1)
            if child:
                public[key] = child
            if hidden:
                secrets[key] = hidden
        elif item is None or type(item) is bool or type(item) in (int, float) and math.isfinite(item):
            public[key] = item
        elif isinstance(item, str):
            public[key] = text(item, 2048)
        else:
            invalid()
    return public, secrets


def validate_profile(value, *, allow_secrets=False):
    object_fields(value, PROFILE_FIELDS)
    if value.get("adapter") not in ADAPTER_NAMES:
        invalid()
    origin = endpoint(value.get("baseUrl"), websocket=value["adapter"] == "fishAudio")
    if value["adapter"] == "localEmbedding" and urlsplit(origin).hostname not in ("localhost", "127.0.0.1", "::1"):
        invalid()
    if "id" in value:
        identifier(value["id"])
    if value.get("apiKeyEnv") is not None and (not isinstance(value["apiKeyEnv"], str) or not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,79}", value["apiKeyEnv"])):
        invalid()
    for key, names in (("flags", FLAGS), ("capabilities", CAPABILITIES)):
        if key in value:
            _booleans(value[key], names)
    if "headerNames" in value:
        _strings(value["headerNames"], header_name)
    if "omitParams" in value:
        _strings(value["omitParams"], _omitted)
    if "anthropicVersion" in value and (not isinstance(value["anthropicVersion"], str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value["anthropicVersion"])):
        invalid()
    if "defaultMaxTokens" in value:
        _number(value["defaultMaxTokens"], 1, 1_000_000)
    if "models" in value:
        if type(value["models"]) is not dict or len(value["models"]) > 32:
            invalid()
        for model, override in value["models"].items():
            if not text(model, 256).strip() or model in UNSAFE_KEYS:
                invalid()
            object_fields(override, MODEL_FIELDS)
            validate_profile({"adapter": value["adapter"], "baseUrl": value["baseUrl"], **override})
    result = deepcopy(value)
    extras, secrets = split_extras(value.get("bodyExtras"), allow_secrets=allow_secrets)
    if "bodyExtras" in value:
        result["bodyExtras"] = extras
    if "headerNames" in value:
        result["headerNames"] = list(dict.fromkeys(map(header_name, value["headerNames"])))
    return bounded(result), secrets


def validate_tts_params(params):
    if "elevenLabs" in params:
        voice = params["elevenLabs"]
        object_fields(voice, ("stability", "similarityBoost", "speed", "emotionTags"))
        for key, limits in (("stability", (0, 1)), ("similarityBoost", (0, 1)), ("speed", (0.7, 1.2))):
            if key in voice:
                _number(voice[key], *limits)
        if "emotionTags" in voice and type(voice["emotionTags"]) is not bool:
            invalid()
    if "topP" in params:
        _number(params["topP"], 0, 1)
        if params["topP"] == 0:
            invalid()
    if "format" in params and params["format"] not in ("mp3", "wav", "pcm", "opus"):
        invalid()
    if "latency" in params and params["latency"] not in ("normal", "balanced", "low"):
        invalid()
    for key in ("debug", "progressivePlayback"):
        if key in params and type(params[key]) is not bool:
            invalid()
    if "prosody" in params:
        _number_fields(params["prosody"], {"speed": (0.5, 2), "volume": (-20, 20)})
    if "speechStyle" in params:
        _booleans(params["speechStyle"], ("enabled",))
    if "inlineTags" in params:
        inline = object_fields(params["inlineTags"], ("enabled", "allowList", "maxPerSentence"))
        if "enabled" in inline and type(inline["enabled"]) is not bool:
            invalid()
        if "maxPerSentence" in inline:
            _number(inline["maxPerSentence"], 0, 2, integer=True)
        if "allowList" in inline:
            _strings(inline["allowList"], lambda v: text(v, 80) if re.fullmatch(r"[a-z][a-z0-9 _-]*", v) else invalid())
    if "expression" in params:
        exp = object_fields(params["expression"], ("selection", "emotionTagMap", "tagPlacement", "maxTagsPerSentence", "mergeShortSentences", "earlyFirstSentence", "segmentPauseMs", "sentencePauseMs"))
        for name, choices in (("selection", ("native", "mapped")), ("tagPlacement", ("every-sentence", "first-only"))):
            if name in exp and exp[name] not in choices:
                invalid()
        for name, high in (("maxTagsPerSentence", 2), ("segmentPauseMs", 400), ("sentencePauseMs", 400)):
            if name in exp:
                _number(exp[name], 0, high, integer=True)
        if "earlyFirstSentence" in exp and type(exp["earlyFirstSentence"]) is not bool:
            invalid()
        if "mergeShortSentences" in exp:
            merge = object_fields(exp["mergeShortSentences"], ("enabled", "minChars", "maxChars"))
            if "enabled" in merge and type(merge["enabled"]) is not bool:
                invalid()
            for name, high in (("minChars", 1000), ("maxChars", 4000)):
                if name in merge:
                    _number(merge[name], 1, high, integer=True)
            if merge.get("maxChars", 180) < merge.get("minChars", 25):
                invalid()
        if "emotionTagMap" in exp:
            object_fields(exp["emotionTagMap"], EMOTIONS)
            for tags in exp["emotionTagMap"].values():
                values = tags if isinstance(tags, list) else [tags]
                if len(values) > 8:
                    invalid()
                for tag in values:
                    text(tag, 256)
                    if not re.fullmatch(r"(?:\[[^\[\]\x00-\x1f\x7f]{1,80}\]\s*)+", tag):
                        invalid()


def validate_slot(value, *, allow_secrets=False):
    if value is None:
        return None, {}
    if type(value) is dict and value.get("followLlm") is True:
        object_fields(value, ("followLlm",))
        return {"followLlm": True}, {}
    object_fields(value, ("profile", "model", "params", "timeouts"))
    identifier(value.get("profile"))
    if not text(value.get("model"), 256).strip() or value["model"].startswith("REPLACE_WITH_"):
        invalid()
    params = object_fields(value.get("params", {}), PARAMS)
    for key, limits in (("temperature", (0, 2)), ("maxTokens", (1, 1_000_000))):
        if params.get(key) is not None:
            _number(params[key], *limits)
    validate_tts_params(params)
    if value["model"] == "eleven_v3" and "stability" in params.get("elevenLabs", {}) and params["elevenLabs"]["stability"] not in (0, 0.5, 1):
        invalid()
    if "json" in params and type(params["json"]) is not bool:
        invalid()
    for key in ("language", "prompt", "voice", "format"):
        if key in params:
            text(params[key], 2048 if key == "prompt" else 256)
    if params.get("omitParams") is not None:
        _strings(params["omitParams"], _omitted)
    result = deepcopy(value)
    extras, secrets = split_extras(params.get("bodyExtras"), allow_secrets=allow_secrets)
    if "bodyExtras" in params:
        result["params"]["bodyExtras"] = extras
    if "timeouts" in value:
        _number_fields(value["timeouts"], {"firstByteMs": (0, 300_000), "idleMs": (0, 300_000), "totalMs": (0, 300_000)})
    return bounded(result), secrets


def selected_path(value):
    """Admit a previously selected path without inspecting its filesystem."""
    if (not isinstance(value, str) or len(value) > 4096
            or re.search(r"[\x00-\x1f\x7f]", value) or looks_like_secret(value)):
        invalid()
    if not value:
        return value
    local, windows = Path(value), PureWindowsPath(value)
    components = value.replace('\\', '/').split('/')
    ordinary = [part for part in components if part and part != windows.drive]
    if (value.startswith(('\\\\', '//')) or '${LOCAL}' in value or 'file://' in value.lower()
            or '..' in components
            or any(':' in part or part.endswith((' ', '.'))
                   or re.fullmatch(r'(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', part, re.I)
                   for part in ordinary)
            or not (local.is_absolute() or windows.is_absolute())
            or local == Path(local.anchor) or windows == PureWindowsPath(windows.anchor)):
        invalid()
    return value


def validate_images(value):
    object_fields(value, ("provider", "preset", "comfyuiUrl", "variant", "cloud", *IMAGE_NATIVE_FIELDS))
    for key, choices in (("provider", ("auto", "comfyui", "comfyui-managed", "sdcpp", "cloud")), ("preset", ("cepat", "kualitas", "hemat")), ("variant", ("auto", "cuda12", "vulkan"))):
        if key in value and value[key] not in choices:
            invalid()
    if "comfyuiUrl" in value:
        text(value["comfyuiUrl"], 2048)
        endpoint(value["comfyuiUrl"])
    if "cloud" in value:
        cloud = object_fields(value["cloud"], ("accountId", "model"))
        if "accountId" in cloud and (not isinstance(cloud["accountId"], str) or cloud["accountId"] and not re.fullmatch(r"[a-f0-9]{32}", cloud["accountId"], re.I)):
            invalid()
        if "model" in cloud and cloud["model"] != "@cf/black-forest-labs/flux-2-klein-9b":
            invalid()
    for field in IMAGE_PATH_FIELDS:
        if field in value:
            selected_path(value[field])
    # Preserve legacy version-1 image documents. New native selections use the
    # real pure configuration admission, without model/provider/file discovery.
    if set(value) & set(IMAGE_NATIVE_FIELDS) or value.get('provider') == 'auto':
        from amika.pap.config import PapConfig
        from amika.pap.contracts import PapError
        native = {key: item for key, item in value.items()
                  if key not in (*IMAGE_PATH_FIELDS, 'variant', 'cloud', 'comfyuiUrl')}
        if 'comfyuiUrl' in value:
            native['comfyUrl'] = value['comfyuiUrl']
        try:
            PapConfig.from_mapping(native)
        except PapError:
            invalid()


PERSONALITY_MODES = ("default", "structured", "custom")
_PERSONALITY_LIMITS = {
    "characterName": 64,
    "userNickname": 64,
    "relationship": 256,
    "description": 1500,
    "speakingStyle": 1000,
    "interests": 500,
    "customInstructions": 1500,
    "customSystemPrompt": 8000,
    "customSurfacePrompt": 2000,
}
PERSONALITY_FIELDS = ("mode", *_PERSONALITY_LIMITS)
_MULTILINE_PERSONALITY_FIELDS = {
    "description", "speakingStyle", "customInstructions", "customSystemPrompt", "customSurfacePrompt",
}


def validate_personality(value):
    object_fields(value, PERSONALITY_FIELDS)
    mode = value.get("mode", "default")
    if mode not in PERSONALITY_MODES:
        invalid()
    result = {"mode": mode}
    for key, limit in _PERSONALITY_LIMITS.items():
        if key in value:
            field = value[key]
            # Preserve the editor's paragraph breaks. Apply the normal public-text
            # restrictions across lines, including path and credential checks.
            if key in _MULTILINE_PERSONALITY_FIELDS and isinstance(field, str):
                text(field.replace("\r\n", "  ").replace("\n", " "), limit)
            else:
                text(field, limit)
            result[key] = field
    return result


def validate_engines(value):
    from amika.setup.engine_storage import parse_engine_storage_path

    object_fields(value, ('storageDir',))
    if (folder := value.get('storageDir')) is not None:
        try:
            parse_engine_storage_path(folder)
        except ValueError:
            invalid()
        if looks_like_secret(folder):
            invalid()
    return deepcopy(value)


def validate_preferences(value):
    _booleans(value, PREFERENCE_FIELDS)


def validate_vision(value):
    from amika.desktop.capture import _bounds

    object_fields(value, ("screenRegion", "cameraFingerprint", *_VISION_FIELDS))
    camera = value.get("cameraFingerprint")
    if camera is not None and (type(camera) is not str or re.fullmatch(r"[0-9a-f]{64}", camera) is None):
        invalid()
    if "screenRegion" in value:
        region = value["screenRegion"]
        if type(region) is not list:
            invalid()
        try:
            _bounds(region)
        except ValueError:
            invalid()
    for key, (default, low, high) in _VISION_FIELDS.items():
        if key in value:
            item = value[key]
            _number(item, low, high, integer=type(default) is int)
            if type(default) is float and item != round(item, 1):
                invalid()


def vision_options(value):
    """Resolve defaults without changing the saved schema-1 document."""
    return {"screenRegion": tuple(value.get("screenRegion", DEFAULT_SCREEN_REGION)),
            "cameraFingerprint": value.get("cameraFingerprint"),
            **{key: value.get(key, default)
               for key, (default, _, _) in _VISION_FIELDS.items()}}


def empty_settings():
    return {"schemaVersion": 1, "version": 0, "profiles": {}, "slots": {}, "ui": {"language": "id"}}


def validate_document(value, *, persisted=False):
    bounded(value)
    object_fields(value, ("schemaVersion", "profiles", "slots", "ui", "images", "memory",
                          "preferences", "vision", "personality", "engines")
                  + (("version",) if persisted else ()))
    if type(value.get("schemaVersion")) is not int or value["schemaVersion"] != 1:
        invalid()
    if persisted:
        _number(value.get("version"), 0, 2**53 - 1, integer=True)
    if type(value.get("profiles")) is not dict or len(value["profiles"]) > 32:
        invalid()
    for profile_id, profile in value["profiles"].items():
        identifier(profile_id)
        if profile is not None:
            validate_profile(profile)
            if "id" in profile and profile["id"] != profile_id:
                invalid()
    object_fields(value.get("slots"), SLOT_NAMES)
    for name, slot in value["slots"].items():
        validate_slot(slot)
        if slot and slot.get("followLlm") and name not in FOLLOW_LLM_SLOTS:
            invalid()
    object_fields(value.get("ui"), ("language", "theme"))
    if value["ui"].get('theme', 'system') not in ('system', 'light', 'dark'):
        raise SettingsError()
    if value["ui"].get("language") not in ("id", "en"):
        invalid()
    if "images" in value:
        validate_images(value["images"])
    if "preferences" in value:
        validate_preferences(value["preferences"])
    if "vision" in value:
        validate_vision(value["vision"])
    if "personality" in value:
        validate_personality(value["personality"])
    if "engines" in value:
        validate_engines(value["engines"])
    if "memory" in value:
        memory = object_fields(value["memory"], ("managedEmbedding", "embeddingDevice"))
        if "managedEmbedding" in memory and type(memory["managedEmbedding"]) is not bool:
            invalid()
        if "embeddingDevice" in memory and memory["embeddingDevice"] not in ("auto", "cpu", "cuda"):
            invalid()
    return deepcopy(value)
