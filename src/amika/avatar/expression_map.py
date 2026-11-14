"""Original Indonesian emotion vocabulary, separate from manual costume toggles."""

from types import MappingProxyType


EMOTION_MAP = MappingProxyType({
    "senang": MappingProxyType({"expression": "星星眼", "intensity": "tinggi"}),
    "terkejut": MappingProxyType({"expression": "惊讶", "intensity": "tinggi"}),
    "marah": MappingProxyType({"expression": "生气", "intensity": "tinggi"}),
    "bingung": MappingProxyType({"expression": "疑惑", "intensity": "sedang"}),
    "jengkel": MappingProxyType({"expression": "白眼", "intensity": "sedang"}),
    "malu": MappingProxyType({"expression": "脸红", "intensity": "rendah"}),
    "kesal": MappingProxyType({"expression": "脸黑", "intensity": "rendah"}),
    "sedih": MappingProxyType({"expression": "流泪", "intensity": "rendah"}),
    "kagum": MappingProxyType({"expression": "星星眼", "intensity": "tinggi"}),
    "sayang": MappingProxyType({"expression": "爱心眼", "intensity": "sedang"}),
    "jahil": MappingProxyType({"expression": "舌头", "intensity": "tinggi"}),
    "penasaran": MappingProxyType({"expression": "←歪嘴", "intensity": "sedang"}),
    "netral": MappingProxyType({"expression": None, "intensity": "sedang"}),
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
