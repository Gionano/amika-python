"""Final TTS text/tag preparation; streaming conversation parsing is separate."""

import math
import re
import unicodedata

from .adapters import deep_merge
from .errors import ProviderError


FISH_EMOTION_NAMES = tuple("happy sad angry excited calm nervous confident surprised satisfied delighted scared worried upset frustrated depressed empathetic embarrassed disgusted moved proud relaxed grateful curious sarcastic disdainful unhappy anxious hysterical indifferent uncertain doubtful confused disappointed regretful guilty ashamed jealous envious hopeful optimistic pessimistic nostalgic lonely bored contemptuous sympathetic compassionate determined resigned".split())
FISH_EMOTIONS = frozenset(FISH_EMOTION_NAMES)
AVATAR_TAGS = {"senang": "[happy]", "terkejut": "[surprised]", "marah": "[angry]", "bingung": "[confused]",
    "jengkel": "[frustrated]", "malu": "[embarrassed]", "kesal": "[upset]", "sedih": "[sad]",
    "kagum": "[excited]", "sayang": "[empathetic]", "jahil": "[sarcastic]", "penasaran": "[curious]", "netral": "[calm] [warm]"}
LEGACY_TAGS = FISH_EMOTIONS | frozenset("shy neutral warm laughs sigh pause whisper chuckle emphasis break".split()) | AVATAR_TAGS.keys()
ELEVEN_MODELS = ("eleven_flash_v2_5", "eleven_turbo_v2_5", "eleven_multilingual_v2", "eleven_v3")
ELEVEN_AVATAR_TAGS = {"senang": "excited", "kagum": "excited", "terkejut": "surprised", "marah": "angry",
    "bingung": "curious", "penasaran": "curious", "jengkel": "frustrated", "kesal": "frustrated",
    "sedih": "sad", "sayang": "warmly", "malu": "whispers", "jahil": "mischievously", "netral": ""}
ELEVEN_NATIVE_TAGS = {"happy": "excited", "excited": "excited", "amazed": "excited", "surprised": "surprised", "angry": "angry",
    "confused": "curious", "curious": "curious", "frustrated": "frustrated", "upset": "frustrated", "annoyed": "frustrated",
    "sad": "sad", "affectionate": "warmly", "empathetic": "warmly", "compassionate": "warmly", "sympathetic": "warmly", "warm": "warmly",
    "shy": "whispers", "embarrassed": "whispers", "playful": "mischievously", "mischievous": "mischievously", "sarcastic": "mischievously",
    "calm": "", "neutral": ""}


def sentences(text):
    result, start, delimiter = [], 0, None
    index = 0
    while index < len(text):
        char = text[index]
        if char in "[(":
            delimiter = "]" if char == "[" else ")"
        if delimiter:
            if char == delimiter:
                delimiter = None
        elif char in ".!?…\n" and not (char == "." and index > 0 and index + 1 < len(text) and text[index - 1].isdigit() and text[index + 1].isdigit()):
            while index + 1 < len(text) and text[index + 1] in ".!?…\n":
                index += 1
            if index + 1 == len(text) or text[index + 1].isspace():
                sentence = text[start:index + 1].strip()
                if sentence:
                    result.append(sentence)
                start = index + 1
        index += 1
    if text[start:].strip():
        result.append(text[start:].strip())
    return result


def strip_tags(text, params=None):
    params = params or {}
    text = re.sub(r"!?\[([^\]]*)\]\((?:https?://|www\.)[^)]*\)", r"\1", text, flags=re.I)
    inline = params.get("inlineTags", {})
    allowed = set(inline.get("allowList", ())) if inline.get("enabled") else set()
    mapped = params.get("expression", {}).get("emotionTagMap", AVATAR_TAGS)
    custom = {tag.strip().lower() for tags in mapped.values()
              for tag in re.findall(r"\[([^\]]+)\]", " ".join(tags) if isinstance(tags, list) else tags)}

    def remove(match):
        opening, content = match.group(1), match.group(2)
        name = content.strip().lower()
        if name in allowed:
            return f"[{name}]"
        if opening == "[" or name in LEGACY_TAGS or name in custom:
            return ""
        return match.group(0)

    return re.sub(r"([\[(])([^\[\]()]*)(?:\]|\))", remove, text)


def normalize(text):
    text = re.sub(r"(?:https?://|www\.)[^\s<>]+", "", text, flags=re.I)
    text = re.sub(r"^[ \t]{0,3}#{1,6}[ \t]+", "", text, flags=re.M)
    text = re.sub(r"[*`_~]", "", text)
    text = "".join(" " if char in "\r\n\t" else "" if unicodedata.category(char) in ("Cc", "Cf", "So") or char == "\ufe0f" else char for char in text)
    return re.sub(r"\s+", " ", text).strip()


def fish_text(request, params):
    expression = {"selection": "native", "emotionTagMap": AVATAR_TAGS, "tagPlacement": "every-sentence", "maxTagsPerSentence": 2,
                  **params.get("expression", {})}
    params = {**params, "expression": expression}
    text = strip_tags(request["text"], params)
    tag_count = min(2, max(0, expression.get("maxTagsPerSentence", 2)))
    result, offset = [], 0
    for sentence in sentences(text):
        inline = re.findall(r"\[[^\]]*\]", sentence)
        spoken = normalize(re.sub(r"\[[^\]]*\]", "", sentence))
        if not any(char.isalnum() for char in spoken):
            continue
        emotion = request.get("emotion", "netral")
        emotion = {"shy": "malu", "neutral": "netral"}.get(emotion, emotion)
        speech = request.get("speechEmotion")
        tag = f"[{speech}]" if expression.get("selection") == "native" and speech in FISH_EMOTIONS else expression["emotionTagMap"].get(emotion, f"[{emotion}]" if emotion in FISH_EMOTIONS else "")
        if expression.get("tagPlacement") == "first-only" and request.get("sentenceIndex", 0) + offset:
            tag = ""
        offset += 1
        if request.get("tag") is not None:
            tag = request["tag"]
        tags = re.findall(r"\[[^\[\]\r\n]+\]", " ".join(tag) if isinstance(tag, list) else tag)
        prefix = " ".join([*tags, *inline][:tag_count])
        result.append((prefix + " " + spoken).strip())
    return " ".join(result)


def eleven_params(params, overrides, model):
    values = {"stability": 0.5, "similarityBoost": 0.75, "speed": 1.0, "emotionTags": True}
    for incoming in (params or {}, overrides or {}):
        if not isinstance(incoming, dict) or set(incoming) - set(values):
            raise ProviderError("BAD_REQUEST")
        values.update(incoming)
    for key, lower, upper in (("stability", 0, 1), ("similarityBoost", 0, 1), ("speed", 0.7, 1.2)):
        value = values[key]
        if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
            raise ProviderError("BAD_REQUEST")
    if type(values["emotionTags"]) is not bool or model == "eleven_v3" and values["stability"] not in (0, 0.5, 1):
        raise ProviderError("BAD_REQUEST")
    return values


def eleven_text(request, params, model):
    spoken = normalize(strip_tags(request["text"]))
    if not any(char.isalnum() for char in spoken):
        return ""
    tag = ELEVEN_NATIVE_TAGS.get(request.get("speechEmotion"), ELEVEN_AVATAR_TAGS.get(request.get("emotion", "netral"), ELEVEN_NATIVE_TAGS.get(request.get("emotion"), ""))) if model == "eleven_v3" and params["emotionTags"] else ""
    return " ".join(f"[{tag}] {sentence}" for sentence in sentences(spoken)) if tag else spoken


def valid_voice(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= 256 and value.strip() == value and value not in (".", "..") and not re.search(r"[\x00-\x1f\x7f<>]|^(?:REPLACE_WITH_|ISI_DENGAN)", value, re.I)


def fish_params(params, request):
    overrides = {key: value for key, value in request.items() if key in ("voice", "format", "temperature", "topP", "latency", "prosody", "expression", "inlineTags", "speechStyle")}
    values = deep_merge({"temperature": 0.8, "topP": 0.7, "latency": "balanced", "prosody": {"speed": 1, "volume": 0}}, params, overrides)
    for field, lower, upper in (("temperature", 0, 2), ("topP", 0, 1)):
        value = values[field]
        if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper or field == "topP" and value == 0:
            raise ProviderError("BAD_REQUEST")
    for field, lower, upper in (("speed", 0.5, 2), ("volume", -20, 20)):
        value = values.get("prosody", {}).get(field)
        if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
            raise ProviderError("BAD_REQUEST")
    if values["latency"] not in ("normal", "balanced", "low") or values.get("format", "mp3") not in ("mp3", "wav", "pcm", "opus"):
        raise ProviderError("BAD_REQUEST")
    return values
