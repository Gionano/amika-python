"""Original Indonesian emotion vocabulary, separate from manual costume toggles."""

from types import MappingProxyType


EMOTION_MAP = MappingProxyType({
    "senang": MappingProxyType({"expression": "bright-smile", "intensity": "tinggi"}),
    "terkejut": MappingProxyType({"expression": "wide-eyes", "intensity": "tinggi"}),
    "marah": MappingProxyType({"expression": "furrowed-brows", "intensity": "tinggi"}),
    "bingung": MappingProxyType({"expression": "small-frown", "intensity": "sedang"}),
    "jengkel": MappingProxyType({"expression": "cheek-puff", "intensity": "sedang"}),
    "malu": MappingProxyType({"expression": "shy-glance", "intensity": "rendah"}),
    "kesal": MappingProxyType({"expression": "small-frown", "intensity": "rendah"}),
    "sedih": MappingProxyType({"expression": "sad-eyes", "intensity": "rendah"}),
    "kagum": MappingProxyType({"expression": "star-eyes", "intensity": "tinggi"}),
    "sayang": MappingProxyType({"expression": "heart-eyes", "intensity": "sedang"}),
    "jahil": MappingProxyType({"expression": "tongue-tease", "intensity": "tinggi"}),
    "penasaran": MappingProxyType({"expression": "side-smile", "intensity": "sedang"}),
    "netral": MappingProxyType({"expression": None, "intensity": "sedang"}),
})
_LEGACY_EXPRESSIONS = MappingProxyType({
    "senang": "星星眼", "terkejut": "惊讶", "marah": "生气", "bingung": "疑惑",
    "jengkel": "白眼", "malu": "脸红", "kesal": "脸黑", "sedih": "流泪",
    "kagum": "星星眼", "sayang": "爱心眼", "jahil": "舌头", "penasaran": "←歪嘴",
})
VALID_EMOTIONS = tuple(EMOTION_MAP)
INTENSITY_MULTIPLIER = MappingProxyType({"tinggi": 1.6, "sedang": 1.0, "rendah": .5})
COSTUME_TOGGLES = tuple(MappingProxyType({"name": name, "label": label}) for name, label in (
    ("手柄", "Handle / Gamepad"), ("披发", "Rambut Terurai"),
    ("猫耳", "Kuping Kucing"), ("王冠", "Mahkota"),
    ("直播套装", "Outfit Live"), ("翅膀", "Sayap"),
    ("马尾", "Kuncir Kuda"), ("金钱眼", "Mata Uang"),
    ("歪嘴→", "Mulut Kanan"),
))


def resolve_emotion(emotion):
    """Unknown tones select neutral without selecting costume/accessory data."""
    return EMOTION_MAP.get(emotion, EMOTION_MAP["netral"]) if isinstance(emotion, str) \
        else EMOTION_MAP["netral"]


def resolve_expression(emotion, catalogue):
    """Select the reference sidecar or its legacy name from the admitted catalogue."""
    name = resolve_emotion(emotion)["expression"]
    if name is None or name in catalogue:
        return name
    legacy_name = _LEGACY_EXPRESSIONS[emotion]
    return legacy_name if legacy_name in catalogue else None


def expression_selection(name):
    """Admit an exact asset name; reference neutral aliases select a clear."""
    if name is None:
        return None
    if type(name) is not str or not name or "\0" in name:
        raise ValueError("Expression selection requires a bounded name or null.")
    try:
        if len(name.encode("utf-8")) > 256:
            raise ValueError("Expression selection exceeds its UTF-8 limit.")
    except UnicodeError:
        raise ValueError("Expression selection requires valid UTF-8.") from None
    return None if name in ("neutral", "netral") else name
