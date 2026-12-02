"""Bounded authored emotion banks above copied parameter values.

Only explicitly supplied documents are admitted. No files, models, devices or
providers are discovered here. Comic symbols expose timeline data only; native
SVG presentation remains a separate integration task.
"""

from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
import json
import math
import random
import re
from types import MappingProxyType
from urllib.parse import unquote

from .bank_motion import compile_motion, sample_motion, weighted_choice
from .native_motion import ParameterRange


BANK_MAPPING = MappingProxyType({
    "netral": "neutral", "malu": "shy", "sayang": "affectionate", "jahil": "playful",
    "senang": "happy", "kagum": "happy", "sedih": "sad", "marah": "angry",
    "jengkel": "angry", "kesal": "angry", "terkejut": "surprised",
    "bingung": "neutral", "penasaran": "neutral",
})
BANK_DEFAULTS = MappingProxyType({
    "enabled": "on", "poseStrength": 1, "speechBlendWeight": .35,
    "comicEnabled": "on", "symbolSize": 1, "symbolDurationMs": 1500,
    "symbolCooldownMs": 4000,
})
MOTION_CHANNELS = (
    "ParamAngleX", "ParamAngleY", "ParamAngleZ", "ParamBodyAngleX",
    "ParamBodyAngleY", "ParamBodyAngleZ", "ParamEyeBallX", "ParamEyeBallY",
    "ParamBrowLY", "ParamBrowRY", "ParamBrowLAngle", "ParamBrowRAngle",
)
POSE_CHANNELS = MappingProxyType({
    "ParamAngleX": "headX", "ParamAngleY": "headY", "ParamAngleZ": "headZ",
    "ParamEyeBallX": "eyeX", "ParamEyeBallY": "eyeY", "ParamBrowLY": "browL",
    "ParamBrowRY": "browR", "ParamBodyAngleX": "bodyX", "ParamBodyAngleY": "bodyY",
    "ParamBodyAngleZ": "bodyZ",
})
MAX_BANKS = 32
MAX_ASSETS = 256
MAX_ITEMS = 512
MAX_FACE_PARAMETERS = 256
MAX_CUES = 512
MAX_CLOCK = 1_000_000_000.
MAX_BUNDLE_CURVES = 8192
MAX_BUNDLE_ENCODED_VALUES = 458752
MAX_BUNDLE_FACE_PARAMETERS = 8192
_TOKEN = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
_PATH = re.compile(r"^[a-zA-Z0-9_./-]{1,240}$")
_BUNDLE_ADMITTED = object()


class BankBundleError(ValueError):
    """An explicit bundle, cue, or parameter frame cannot be safely admitted."""


def _number(value, *, limit=1_000_000_000.):
    if type(value) not in (int, float):
        raise BankBundleError("Bank values must be finite numbers.")
    try:
        value = float(value)
    except OverflowError:
        raise BankBundleError("Bank values exceed their numeric limit.") from None
    if not math.isfinite(value) or abs(value) > limit:
        raise BankBundleError("Bank values exceed their numeric limit.")
    return value


def _clock(value):
    value = _number(value, limit=MAX_CLOCK)
    if value < 0:
        raise BankBundleError("Bank clocks must be nonnegative.")
    return value


def _token(value):
    if type(value) is not str or not _TOKEN.fullmatch(value):
        raise BankBundleError("Bank identities must be bounded ASCII tokens.")
    return value


def _identifier(value):
    if type(value) is not str or not value or "\x00" in value or len(value) > 256:
        raise BankBundleError("Bank parameter identities must be bounded strings.")
    try:
        if len(value.encode("utf-8")) > 256:
            raise BankBundleError("Bank parameter identities exceed their byte limit.")
    except UnicodeError:
        raise BankBundleError("Bank parameter identities must be UTF-8.") from None
    return value


def _asset_path(value, suffix):
    if (type(value) is not str or not _PATH.fullmatch(value)
            or value.startswith("/") or any(p in ("", ".", "..") for p in value.split("/"))
            or not value.endswith(suffix)):
        raise BankBundleError("Bank assets require contained relative paths.")
    return value


def _mapping(value):
    if not isinstance(value, Mapping):
        raise BankBundleError("Bank data requires mappings.")
    return value


def _items(value):
    if type(value) not in (list, tuple) or len(value) > MAX_ITEMS:
        raise BankBundleError("Bank item lists exceed their budget.")
    return value


def _freeze(value):
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, (tuple, list)):
        return tuple(_freeze(item) for item in value)
    return value


def _catalogue(parameters):
    if not isinstance(parameters, Mapping) or len(parameters) > 8192:
        raise BankBundleError("A bounded Core parameter catalogue is required.")
    result = {}
    for identity, bounds in parameters.items():
        identity = _identifier(identity)
        try:
            result[identity] = ParameterRange(bounds.minimum, bounds.maximum, bounds.default)
        except (AttributeError, ValueError):
            raise BankBundleError("Core ranges require valid minimum/maximum/default.") from None
    return MappingProxyType(result)


def _reaction(value):
    value = _mapping(value)
    duration = _number(value.get("duration", .6), limit=3600)
    if duration <= 0:
        raise BankBundleError("Reactions require positive durations.")
    companions = _mapping(value.get("companions", {}))
    if len(companions) > 32:
        raise BankBundleError("Reaction companions exceed their budget.")
    return {"parameter": _identifier(value.get("parameter")),
            "peak": _number(value.get("peak")), "duration": duration,
            "companions": {_identifier(key): _number(item) for key, item in companions.items()}}


def _config(config):
    config = _mapping(config)
    if type(config.get("version")) is not int or config["version"] != 1:
        raise BankBundleError("Unsupported bank version.")
    banks = _mapping(config.get("banks"))
    if len(banks) > MAX_BANKS or not (set(BANK_MAPPING.values()) | {"__idle__"}) <= set(banks):
        raise BankBundleError("Required authored banks are missing or exceed their budget.")
    result, refs, identities, count = {}, [], {}, 0
    for name, bank in banks.items():
        _token(name)
        bank = _mapping(bank)
        compiled = {"expressions": [], "motions": []}
        for category, suffix in (("expressions", ".exp3.json"), ("motions", ".motion3.json")):
            items = _items(bank.get(category))
            count += len(items)
            if count > MAX_ITEMS:
                raise BankBundleError("Aggregate bank items exceed their budget.")
            local = set()
            for item in items:
                item = _mapping(item)
                identity = _token(item.get("id"))
                filename = _asset_path(item.get("file"), suffix)
                weight = _number(item.get("weight"), limit=1_000_000)
                if weight < 0 or identity in local:
                    raise BankBundleError("Bank item weights must be nonnegative and identities unique.")
                local.add(identity)
                previous = identities.get((category, identity))
                if previous is not None and previous != filename:
                    raise BankBundleError("Bank identities cannot select different documents.")
                identities[category, identity] = filename
                entry = {"id": identity, "file": filename, "weight": weight}
                if category == "motions":
                    duration = _number(item.get("duration"), limit=3600)
                    if duration <= 0:
                        raise BankBundleError("Bank motions require positive duration.")
                    entry["duration"] = duration
                else:
                    if "holdMs" in item:
                        hold = _number(item["holdMs"], limit=3_600_000)
                        if hold < 0:
                            raise BankBundleError("Expression hold times must be nonnegative.")
                        entry["holdMs"] = hold
                    if "fallback" in item:
                        entry["fallback"] = _token(item["fallback"])
                    if "cue" in item:
                        entry["cue"] = _reaction(item["cue"])
                refs.append(filename)
                compiled[category].append(entry)
        if name != "__idle__" and not compiled["expressions"]:
            raise BankBundleError("Emotion banks require an expression fallback.")
        expression_ids = {item["id"] for item in compiled["expressions"]}
        if any("fallback" in item and item["fallback"] not in expression_ids
               for item in compiled["expressions"]):
            raise BankBundleError("Expression fallbacks must belong to their emotion bank.")
        result[name] = compiled
    references = tuple(dict.fromkeys(refs))
    if len(references) > MAX_ASSETS:
        raise BankBundleError("Aggregate bank assets exceed their budget.")
    if "neutral" not in {item["id"] for item in result["neutral"]["expressions"]}:
        raise BankBundleError("A neutral expression document is required.")
    return result, references


def bank_references(config):
    """Validate and enumerate only caller-selected expression/motion references."""
    return _config(config)[1]


@dataclass(frozen=True)
class EmotionBundle:
    banks: Mapping
    effects: Mapping
    expressions: Mapping
    motions: Mapping
    _admission: object = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        if self._admission is not _BUNDLE_ADMITTED or any(
                not isinstance(value, MappingProxyType)
                for value in (self.banks, self.effects, self.expressions, self.motions)):
            raise BankBundleError("Bundles must be produced by explicit document admission.")


def _document_budget(banks, documents):
    """Check aggregate unique-document sizes before constructing any curves."""
    categories = {item["file"]: category for bank in banks.values()
                  for category in ("expressions", "motions") for item in bank[category]}
    curves = encoded = parameters = 0
    for filename, category in categories.items():
        doc = _mapping(documents[filename])
        if category == "expressions":
            entries = _items(doc.get("Parameters"))
            parameters += len(entries)
            if len(entries) > MAX_FACE_PARAMETERS or parameters > MAX_BUNDLE_FACE_PARAMETERS:
                raise BankBundleError("Aggregate face parameters exceed their budget.")
        else:
            entries = doc.get("Curves", [])
            if type(entries) not in (tuple, list):
                raise BankBundleError("Bank motion curves require a bounded sequence.")
            curves += len(entries)
            if curves > MAX_BUNDLE_CURVES:
                raise BankBundleError("Aggregate bank curves exceed their budget.")
            for curve in entries:
                curve = _mapping(curve)
                if curve.get("Target") != "Parameter":
                    continue
                data = curve.get("Segments")
                if type(data) not in (tuple, list):
                    raise BankBundleError("Bank motion segments require a bounded sequence.")
                encoded += len(data)
                if encoded > MAX_BUNDLE_ENCODED_VALUES:
                    raise BankBundleError("Aggregate encoded bank data exceed their budget.")


def parse_emotion_bundle(config, effects, documents):
    """Admit immutable selected bank JSON; the caller owns bounded file reads."""
    banks, references = _config(config)
    effects = _mapping(effects)
    if type(effects.get("version")) is not int or effects["version"] != 1:
        raise BankBundleError("Unsupported effect version.")
    effect_items = _mapping(effects.get("effects"))
    if len(effect_items) > MAX_BANKS:
        raise BankBundleError("Bank effects exceed their budget.")
    admitted_effects = {}
    for identity, item in effect_items.items():
        _token(identity)
        item = _mapping(item)
        filename = item.get("file")
        if type(filename) is not str or not re.fullmatch(r"effects/[a-z-]+\.svg", filename):
            raise BankBundleError("Symbols require contained authored SVG paths.")
        scale = _number(item.get("sizeScale", 1), limit=10)
        if scale <= 0:
            raise BankBundleError("Symbol scales must be positive.")
        admitted_effects[identity] = {"file": filename, "sizeScale": scale}
    if (not isinstance(documents, Mapping) or len(documents) > MAX_ASSETS
            or len(documents) != len(references) or set(documents) != set(references)):
        raise BankBundleError("Selected documents must exactly match admitted references.")
    _document_budget(banks, documents)
    expressions, motions = {}, {}
    expression_files, motion_files = {}, {}
    for bank in banks.values():
        for item in bank["expressions"]:
            if item["file"] in expression_files:
                expressions[item["id"]] = expression_files[item["file"]]
                continue
            doc = _mapping(documents[item["file"]])
            entries = _items(doc.get("Parameters"))
            if doc.get("Type") != "Live2D Expression" or len(entries) > MAX_FACE_PARAMETERS:
                raise BankBundleError("Invalid authored bank expression.")
            parameters, seen = [], set()
            for entry in entries:
                entry = _mapping(entry)
                identity = _identifier(entry.get("Id"))
                if identity in seen or entry.get("Blend") != "Overwrite":
                    raise BankBundleError("Bank expressions require unique overwrite parameters.")
                seen.add(identity)
                parameters.append({"Id": identity, "Value": _number(entry.get("Value")),
                                   "Blend": "Overwrite"})
            expressions[item["id"]] = {"Parameters": parameters}
            expression_files[item["file"]] = expressions[item["id"]]
        for item in bank["motions"]:
            motion = motion_files.get(item["file"])
            if motion is None:
                motion = compile_motion(documents[item["file"]])
                motion_files[item["file"]] = motion
            if not math.isclose(motion.duration, item["duration"], rel_tol=1e-7, abs_tol=1e-7):
                raise BankBundleError("Bank and motion durations must agree.")
            motions[item["id"]] = motion
    neutral_ids = {entry["Id"] for entry in expressions["neutral"]["Parameters"]}
    if any(not {entry["Id"] for entry in expression["Parameters"]} <= neutral_ids
           for expression in expressions.values()):
        raise BankBundleError("The neutral expression must cover all authored face channels.")
    return EmotionBundle(_freeze(banks), _freeze(admitted_effects), _freeze(expressions),
                         MappingProxyType(motions), _BUNDLE_ADMITTED)


def is_witch_model(path):
    """Recognize only an explicit model path; this function reads no files."""
    if type(path) is not str or len(path) > 32768 or re.search(r"%(?![0-9a-fA-F]{2})", path):
        return False
    try:
        return "魔女" in unquote(path, errors="strict").replace("\\", "/").split("/")
    except UnicodeError:
        return False


def _cue(cue):
    cue = _mapping(cue)
    speech_id = _identifier(cue.get("speechId"))
    start, end = _clock(cue.get("startAt")), _clock(cue.get("endAt"))
    if not start < end or end - start > 3600:
        raise BankBundleError("Speech cues require positive bounded duration.")
    result = {"speechId": speech_id, "startAt": start, "endAt": end}
    for name in ("segmentId", "stage", "partId"):
        value = cue.get(name)
        if value is not None:
            if type(value) is str:
                _identifier(value)
            elif type(value) is not int or not 0 <= value <= 1_000_000_000:
                raise BankBundleError("Cue identities require bounded strings or integers.")
        result[name] = value
    emotion = cue.get("emotion")
    result["emotion"] = emotion if type(emotion) is str and emotion in BANK_MAPPING else "netral"
    if cue.get("progressive") is True:
        result["progressive"] = True
    return result


def cue_identity(cue):
    cue = _cue(cue)
    return json.dumps([cue[key] for key in (
        "speechId", "segmentId", "stage", "partId", "startAt", "endAt")],
        ensure_ascii=False, separators=(",", ":"))


def _options(provider):
    supplied = provider()
    supplied = _mapping(supplied)
    result = dict(BANK_DEFAULTS)
    for name in ("enabled", "comicEnabled"):
        value = supplied.get(name, result[name])
        if value not in ("on", "off"):
            raise BankBundleError("Bank switches must be on or off.")
        result[name] = value
    for name, maximum in (("poseStrength", 2), ("speechBlendWeight", 1),
                          ("symbolSize", 10), ("symbolDurationMs", 3_600_000),
                          ("symbolCooldownMs", 3_600_000)):
        value = _number(supplied.get(name, result[name]))
        result[name] = min(maximum, max(0., value))
    return result


@dataclass(frozen=True)
class AuthoredIdleClip:
    name: str
    duration: float
    weight: float
    _motion: object
    _parameters: Mapping

    def sample(self, time):
        pose = {}
        for identity, value in sample_motion(self._motion, time).items():
            key, parameter = POSE_CHANNELS.get(identity), self._parameters.get(identity)
            if key is None or parameter is None:
                continue
            span = parameter.maximum - parameter.minimum
            if key.startswith("body"):
                pose[key] = (value - parameter.default) / 5
            elif span > 0:
                pose[key] = (value - parameter.default) * (60 if key.startswith("head") else 2) / span
        return pose


def authored_idle_clips(bundle, parameters):
    from .idle_motion import IdleClip
    parameters = _catalogue(parameters)
    result = []
    for item in bundle.banks["__idle__"]["motions"]:
        sampler = AuthoredIdleClip(item["id"], item["duration"], item["weight"],
                                  bundle.motions[item["id"]], parameters)
        result.append(IdleClip(item["id"], item["duration"], item["weight"], sample=sampler.sample))
    return tuple(result)


class EmotionBankController:
    """One owned authored pose, blink-preserving face and post-speech reactions."""

    def __init__(self, bundle, *, parameters=None, random_source=random.random,
                 get_options=lambda: {}):
        if not isinstance(bundle, EmotionBundle):
            raise BankBundleError("An admitted emotion bundle is required.")
        if not callable(random_source) or not callable(get_options):
            raise BankBundleError("Bank randomness and options must be callable.")
        self.bundle = bundle
        self.parameters = _catalogue({} if parameters is None else parameters)
        self.random_source, self.get_options = random_source, get_options
        self.on_clear = None
        self.reset()

    def reset(self):
        self.cues, self.seen, self.cancelled = [], OrderedDict(), OrderedDict()
        self.last_motions, self.face, self.offsets = {}, {}, {}
        self.clock, self.last_audio_time = 0., None
        self.emotion, self.expression, self.motion = "netral", None, None
        self.active_cue, self.pending_reaction, self.reaction = None, None, None
        self.expression_until, self.last_end = math.inf, -math.inf
        self._enabled_snapshot = False

    @property
    def enabled_snapshot(self):
        """Last admitted frame's bank switch; false until the first update.

        The caller uses this same snapshot to gate bank face/offset/reaction
        composition and manual expression selection without rereading options.
        """
        return self._enabled_snapshot

    def queue(self, cue):
        try:
            admitted = _cue(cue)
        except BankBundleError:
            return False
        identity = cue_identity(admitted)
        if (admitted["speechId"] in self.cancelled or identity in self.seen
                or len(self.cues) >= MAX_CUES):
            return False
        self.seen[identity] = None
        if len(self.seen) > 2048:
            self.seen.popitem(last=False)
        admitted["id"] = identity
        self.cues.append(admitted)
        self.cues.sort(key=lambda item: item["startAt"])
        return True

    def select(self, emotion, time):
        time = _clock(time)
        previous = self.emotion
        selected_emotion = emotion if type(emotion) is str and emotion in BANK_MAPPING else "netral"
        bank_id = BANK_MAPPING[selected_emotion]
        bank = self.bundle.banks[bank_id]
        expressions = bank["expressions"]
        if selected_emotion in ("jengkel", "kesal"):
            expressions = tuple(item for item in expressions if item["id"] == "furrowed-brows")
        expression = weighted_choice(expressions, random_source=self.random_source) or bank["expressions"][0]
        motion = self.motion
        if selected_emotion != previous or not motion or self.clock >= motion["end"]:
            candidates = bank["motions"]
            if selected_emotion in ("bingung", "penasaran"):
                candidates = tuple(item for item in self.bundle.banks["surprised"]["motions"]
                                   if item["id"] == "curious-tilt")
            item = weighted_choice(candidates, self.last_motions.get(bank_id), self.random_source)
            if item is not None:
                motion = {"item": item, "start": self.clock, "end": self.clock + item["duration"]}
                self.last_motions[bank_id] = item["id"]
        self.emotion, self.expression, self.motion = selected_emotion, expression, motion
        hold = expression.get("holdMs", 0)
        self.expression_until = time + hold / 1000 if hold else math.inf
        self.pending_reaction = expression.get("cue")

    def cancel(self, speech_id=None):
        if speech_id is not None:
            _identifier(speech_id)
        identities = [speech_id] if speech_id is not None else [cue["speechId"] for cue in self.cues]
        # An active cue can have been pruned on the immediately preceding frame.
        if speech_id is None and self.active_cue is not None:
            identities.append(self.active_cue["speechId"])
        for identity in identities:
            self.cancelled[identity] = None
            if len(self.cancelled) > 512:
                self.cancelled.popitem(last=False)
        self.cues = [cue for cue in self.cues if cue["speechId"] != speech_id] \
            if speech_id is not None else []
        if speech_id is not None and (not self.active_cue or self.active_cue["speechId"] != speech_id):
            return
        self.active_cue, self.pending_reaction, self.reaction = None, None, None
        self.motion, self.expression, self.emotion, self.last_end = None, None, "netral", -math.inf
        if self.on_clear is not None:
            self.on_clear()

    def update(self, time, delta):
        time, delta = _clock(time), _number(delta, limit=.25)
        if delta < 0 or self.last_audio_time is not None and time < self.last_audio_time:
            raise BankBundleError("Bank frames require nonnegative deltas and a nondecreasing clock.")
        options = _options(self.get_options)
        self._enabled_snapshot = options["enabled"] == "on"
        if options["enabled"] == "off":
            self.cancel()
            return {"voiced": False, "event": None, "motionActive": False}
        cue = next((cue for cue in self.cues if cue["startAt"] <= time < cue["endAt"]), None)
        voiced = cue is not None
        dt = 0 if voiced and time == self.last_audio_time else min(delta, .1)
        self.last_audio_time, self.clock = time, self.clock + dt
        event = None
        previous = self.active_cue
        if cue is not None and (previous is None or cue["id"] != previous["id"]):
            continuation = (previous is not None and cue.get("progressive")
                and previous.get("progressive") and previous["endAt"] == cue["startAt"]
                and all(cue[field] == previous[field] for field in ("speechId", "segmentId",
                    "stage", "partId", "emotion")))
            if not continuation:
                self.select(cue["emotion"], time)
                event = {**cue, "emotion": self.emotion, "bankId": BANK_MAPPING[self.emotion]}
            self.active_cue = cue
        if cue is not None:
            self.last_end, self.reaction = cue["endAt"], None
        next_start = min((cue["startAt"] for cue in self.cues if cue["startAt"] > time), default=math.inf)
        if not voiced and self.pending_reaction is not None and time >= self.last_end:
            duration = min(.6, self.pending_reaction["duration"], next_start - time)
            if duration >= .15:
                self.reaction = {**self.pending_reaction, "start": time, "end": time + duration}
            self.pending_reaction = None
        if self.reaction is not None and time >= self.reaction["end"]:
            self.reaction = None
        if self.expression is not None and time >= self.expression_until:
            fallback = next((item for item in self.bundle.banks[BANK_MAPPING[self.emotion]]["expressions"]
                             if item["id"] == self.expression.get("fallback")), None)
            self.expression = fallback or self.bundle.banks["neutral"]["expressions"][0]
            self.expression_until = math.inf
        if not voiced and next_start - time > .4 and time >= self.last_end + .4:
            self.motion = None
        if not voiced and next_start == math.inf and time >= self.last_end + .6 and self.active_cue:
            self.active_cue, self.expression, self.motion, self.emotion = None, None, None, "netral"
            if self.on_clear is not None:
                self.on_clear()
        targets = sample_motion(self.bundle.motions[self.motion["item"]["id"]],
                                self.clock - self.motion["start"]) if self.motion else {}
        weight = options["poseStrength"] * (options["speechBlendWeight"] if voiced else 1)
        if self.emotion in ("jengkel", "kesal"):
            weight *= .55
        alpha = 1 - math.exp(-dt / .12)
        for identity in MOTION_CHANNELS:
            parameter = self.parameters.get(identity)
            value = (targets[identity] - parameter.default) * weight \
                if parameter is not None and identity in targets else 0
            current = self.offsets.get(identity, 0)
            self.offsets[identity] = current + (value - current) * alpha
        neutral = self.bundle.expressions["neutral"]["Parameters"]
        doc = self.bundle.expressions.get(self.expression["id"] if self.expression else "neutral",
                                          self.bundle.expressions["neutral"])["Parameters"]
        values = {entry["Id"]: entry["Value"] for entry in doc}
        for entry in neutral:
            identity, target = entry["Id"], values.get(entry["Id"], entry["Value"])
            parameter = self.parameters.get(identity)
            current = self.face.get(identity, parameter.default if parameter else 0)
            self.face[identity] = 0 if identity in ("Param59", "Param60") and target == 0 \
                else current + (target - current) * alpha
        self.cues = [cue for cue in self.cues if cue["endAt"] > time]
        return {"voiced": voiced, "event": event,
                "motionActive": bool(self.motion and self.clock < self.motion["end"])}

    def _values(self, values):
        if not isinstance(values, Mapping) or set(values) != set(self.parameters):
            raise BankBundleError("Bank composition requires the complete Core parameter frame.")
        return {identity: self.parameters[identity].clamp(_number(value))
                for identity, value in values.items()}

    def apply_face(self, values, blink=None):
        result = self._values(values)
        blink = {} if blink is None else _mapping(blink)
        blink = {_identifier(key): _number(value) for key, value in blink.items()}
        for identity, value in self.face.items():
            parameter = self.parameters.get(identity)
            if identity in ("ParamMouthOpenY", "Param46") or parameter is None:
                continue
            target = value * blink.get(identity, 1) if identity.endswith("Open") else value
            result[identity] = parameter.clamp(target)
        return result

    def apply_offsets(self, values):
        result = self._values(values)
        for identity, offset in self.offsets.items():
            if identity in self.parameters:
                result[identity] = self.parameters[identity].clamp(result[identity] + offset)
        return result

    def apply_reaction(self, values, time):
        time, result = _clock(time), self._values(values)
        tongue = self.parameters.get("Param46")
        if tongue is not None:
            result["Param46"] = tongue.default
        reaction = self.reaction
        if reaction is None or not reaction["start"] <= time < reaction["end"]:
            return result
        amount = math.sin(math.pi * (time - reaction["start"]) / (reaction["end"] - reaction["start"]))
        peaks = {reaction["parameter"]: reaction["peak"], **reaction["companions"]}
        for identity, peak in peaks.items():
            parameter = self.parameters.get(identity)
            if parameter is not None:
                result[identity] = parameter.clamp(parameter.default + (peak - parameter.default) * amount)
        return result


class ComicTimeline:
    """Authored symbol cooldown/fades as data; does not read or render SVG files."""

    def __init__(self, get_options=lambda: {}):
        if not callable(get_options):
            raise BankBundleError("Comic options must be callable.")
        self.get_options = get_options
        self.reset()

    def trigger(self, cue, time):
        time, cue = _clock(time), _mapping(cue)
        options = _options(self.get_options)
        emotion = cue.get("emotion")
        if emotion not in BANK_MAPPING:
            emotion = "netral"
        symbol = "playful" if emotion == "kagum" else BANK_MAPPING[emotion]
        if options["comicEnabled"] == "off" or emotion in ("netral", "bingung", "penasaran"):
            self.clear()
            return False
        if time - self.last.get(emotion, -math.inf) < options["symbolCooldownMs"] / 1000:
            return False
        self.last[emotion] = time
        self.current = _freeze({"emotion": emotion, "symbol": symbol,
                                "end": time + options["symbolDurationMs"] / 1000})
        self.alpha = 0.
        return True

    def clear(self):
        self.current = None

    def reset(self):
        self.current, self.alpha, self.last = None, 0., {}

    def update(self, time, delta):
        time, delta = _clock(time), _number(delta, limit=.25)
        if delta < 0:
            raise BankBundleError("Comic frame deltas must be nonnegative.")
        options = _options(self.get_options)
        if options["comicEnabled"] == "off" or self.current and time >= self.current["end"]:
            self.clear()
        self.alpha = min(1., max(0., self.alpha + (1 if self.current else -1) * delta / .18))
        return {"current": self.current, "alpha": self.alpha}
