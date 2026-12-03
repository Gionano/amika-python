"""Authored speech gestures evaluated on the caller's playback clock.

The reference's six poses, rhythm thresholds, global scheduling separation and
same-speech gesture tails are preserved. This module schedules no audio and
acknowledges no playback. The owning playback adapter admits cue identities.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import math
from random import random
from types import MappingProxyType


MAX_CUES = 128
MAX_ENVELOPE = 180_000
MAX_EVENTS = 16_384
MAX_TOTAL_ENVELOPE = 360_000
MAX_TOTAL_EVENTS = 32_768
MAX_TOTAL_GESTURES = 4096
MAX_PCM_SAMPLES = 16_000_000
MAX_SECONDS = 3600.0
MAX_CLOCK = 1_000_000_000.0
FACE_KEYS = ("headX", "headY", "headZ", "eyeX", "eyeY", "browL", "browR")
BODY_KEYS = ("bodyX", "bodyY", "bodyZ")
POSE_KEYS = FACE_KEYS + BODY_KEYS
GESTURES = ("singleNod", "doubleNod", "leftTilt", "rightTilt", "glance", "recenterLean")
MOTION_PROFILES = MappingProxyType({
    "netral": (1, 1, (4, 1, 2, 2, 1, 2)),
    "senang": (1.15, 1.1, (3, 3, 2, 2, 1, 2)),
    "terkejut": (1.25, 1.2, (3, 3, 1, 1, 1, 2)),
    "marah": (1.2, 1.15, (5, 3, 1, 1, 1, 2)),
    "bingung": (.85, .85, (1, 1, 4, 4, 3, 1)),
    "jengkel": (.9, 1, (3, 1, 2, 2, 3, 2)),
    "malu": (.55, .8, (2, 1, 3, 3, 4, 2)),
    "kesal": (.65, .9, (3, 1, 2, 2, 3, 3)),
    "sedih": (.5, .75, (3, 1, 2, 2, 3, 3)),
    "kagum": (1.2, 1.15, (3, 4, 2, 2, 1, 2)),
    "sayang": (.8, .85, (3, 1, 3, 3, 1, 3)),
    "jahil": (1.15, 1.1, (2, 3, 4, 4, 2, 2)),
    "penasaran": (.95, .9, (2, 1, 4, 4, 3, 2)),
})


class SpeechMotionError(ValueError):
    """Speech input exceeds its finite, bounded controller contract."""


def _number(value, limit=MAX_CLOCK):
    if type(value) not in (int, float):
        raise SpeechMotionError("Speech values must be finite numbers.")
    try:
        result = float(value)
    except OverflowError:
        raise SpeechMotionError("Speech value exceeds its numeric limit.") from None
    if not math.isfinite(result) or abs(result) > limit:
        raise SpeechMotionError("Speech value exceeds its numeric limit.")
    return result


def _clamp(value, lower, upper):
    return max(lower, min(upper, value))


def baseline_pose():
    return {key: 0.0 for key in POSE_KEYS}


def _sequence(value, maximum):
    if (not isinstance(value, Sequence) or isinstance(value, (str, bytes, bytearray))
            or len(value) > maximum):
        raise SpeechMotionError("A bounded numeric sequence is required.")
    return value


def _event(time, kind, strength):
    return MappingProxyType({"time": time, "kind": kind, "strength": strength})


def _rhythm(step, envelope, events):
    return MappingProxyType({"step": step, "envelope": tuple(envelope), "events": tuple(events)})


def analyze_speech_rhythm(channels, sample_rate):
    """Analyze explicitly supplied planar PCM without device/provider access.

    Channels are equally sized numeric sequences. The 20 ms RMS bins use the
    reference's 95th percentile and retain its single-onset/pause behavior.
    PCM analysis belongs in the existing worker, never on Qt's GUI thread.
    """
    channels = _sequence(channels, 8)
    if not channels:
        raise SpeechMotionError("PCM requires at least one channel.")
    rate = _number(sample_rate, 384_000)
    if rate <= 0:
        raise SpeechMotionError("PCM sample rate must be positive.")
    length = len(_sequence(channels[0], MAX_PCM_SAMPLES))
    if length * len(channels) > MAX_PCM_SAMPLES or length / rate > MAX_SECONDS:
        raise SpeechMotionError("PCM analysis exceeds its sample/duration budget.")
    step = .02
    size = max(1, math.floor(rate * step + .5))
    bins = (length + size - 1) // size
    if bins > MAX_ENVELOPE:
        raise SpeechMotionError("PCM analysis exceeds its rhythm budget.")
    admitted = []
    for channel in channels:
        channel = _sequence(channel, MAX_PCM_SAMPLES)
        if len(channel) != length:
            raise SpeechMotionError("PCM channels must have equal lengths.")
        admitted.append(tuple(_number(value, 1_000_000) for value in channel))
    raw = []
    for start in range(0, length, size):
        end = min(length, start + size)
        total = sum(value * value for channel in admitted for value in channel[start:end])
        raw.append(math.sqrt(total / ((end - start) * len(admitted))))
    ordered = sorted(raw)
    reference = ordered[math.floor(len(raw) * .95)] if raw else 0
    envelope = tuple(_clamp(value / reference, 0, 1) if reference > .001 else 0 for value in raw)
    events, last_peak, silence_start, voiced = [], -math.inf, None, False
    for index, energy in enumerate(envelope):
        time = index * step
        following = envelope[index + 1] if index + 1 < len(envelope) else 0
        previous = envelope[index - 1] if index else 0
        if energy > .12:
            if not voiced:
                events.append(_event(time, "onset", energy))
            voiced, silence_start = True, None
        elif voiced:
            if silence_start is None:
                silence_start = time
            if time - silence_start >= .22 and following > .12:
                events.append(_event(silence_start + .16, "pause", .35))
        floor = min(envelope[max(0, index - 10):index + 1])
        if (energy >= .45 and energy >= previous and energy > following
                and energy - floor > .15 and time - last_peak >= .45):
            events.append(_event(time, "emphasis", energy))
            last_peak = time
        if len(events) > MAX_EVENTS:
            raise SpeechMotionError("PCM analysis exceeds its event budget.")
    return _rhythm(step, envelope, sorted(events, key=lambda item: item["time"]))


def _admit_rhythm(value):
    if not isinstance(value, Mapping) or len(value) > 8:
        raise SpeechMotionError("Speech cue requires bounded rhythm data.")
    step = _number(value.get("step"), MAX_SECONDS)
    if step <= 0 or 1 / step > MAX_CLOCK:
        raise SpeechMotionError("Rhythm step must be positive and bounded.")
    envelope = _sequence(value.get("envelope"), MAX_ENVELOPE)
    if not envelope or len(envelope) * step > MAX_SECONDS:
        raise SpeechMotionError("Speech cue requires a bounded nonempty envelope.")
    envelope = tuple(_number(item, 1) for item in envelope)
    if any(item < 0 for item in envelope):
        raise SpeechMotionError("Rhythm envelope must be normalized.")
    events = _sequence(value.get("events", ()), MAX_EVENTS)
    admitted = []
    for item in events:
        if not isinstance(item, Mapping) or len(item) > 8:
            raise SpeechMotionError("Rhythm events must be bounded mappings.")
        time = _number(item.get("time"), MAX_SECONDS)
        strength = _number(item.get("strength", .6), 1)
        kind = item.get("kind", "sustain")
        if (not isinstance(kind, str) or len(kind) > 32 or time < 0 or strength < 0):
            raise SpeechMotionError("Invalid rhythm event.")
        admitted.append(_event(time, kind, strength))
    return _rhythm(step, envelope, admitted)


def validate_speech_cue(cue):
    """Return an owned, immutable cue or raise before controller mutation.

    This validates a cue's values; controller queue capacity and duplicates are
    checked separately. Reserved authored fields cannot be supplied by callers.
    """
    if not isinstance(cue, Mapping) or len(cue) > 32:
        raise SpeechMotionError("Speech cue must be a bounded mapping.")
    speech_id = cue.get("speechId")
    if type(speech_id) is not str or not speech_id or len(speech_id) > 256 or "\x00" in speech_id:
        raise SpeechMotionError("Speech cue requires a bounded ID.")
    start, end = _number(cue.get("startAt")), _number(cue.get("endAt"))
    if start < 0 or end <= start or end - start > MAX_SECONDS:
        raise SpeechMotionError("Speech cue requires ordered bounded times.")
    rhythm = _admit_rhythm(cue.get("rhythm"))
    admitted = {}
    for key, value in cue.items():
        if (type(key) is not str or not key or len(key) > 64 or "\x00" in key
                or key in {"gestures", "bodyStart", "faceStart"}):
            raise SpeechMotionError("Invalid speech cue metadata key.")
        if key == "rhythm":
            continue
        if value is None or type(value) is bool:
            admitted[key] = value
        elif type(value) is str and len(value) <= 2048 and "\x00" not in value:
            admitted[key] = value
        elif type(value) in (int, float):
            _number(value)
            admitted[key] = value
        else:
            raise SpeechMotionError("Speech cue metadata must contain bounded scalars.")
    emotion = admitted.get("emotion")
    emotion = emotion if emotion in MOTION_PROFILES else "netral"
    admitted.update(speechId=speech_id, startAt=start, endAt=end, emotion=emotion, rhythm=rhythm)
    return MappingProxyType(admitted)


def energy_at(rhythm, time):
    if time < 0:
        return 0.0
    index = time / rhythm["step"]
    left = math.floor(index)
    fraction = index - left
    envelope = rhythm["envelope"]
    first = envelope[left] if left < len(envelope) else 0
    second = envelope[left + 1] if left + 1 < len(envelope) else 0
    return first * (1 - fraction) + second * fraction


def _body(x=0, y=0, z=0):
    return dict(zip(BODY_KEYS, (x, y, z)))


def _face(x=0, y=0, z=0, eye_x=0, eye_y=0, brow=0):
    return dict(zip(FACE_KEYS, (x, y, z, eye_x, eye_y, brow, brow)))


def _frames(kind, side, strength, origin, *, body):
    direction = -1 if kind == "leftTilt" else 1 if kind == "rightTilt" else side
    keys = BODY_KEYS if body else FACE_KEYS
    if body:
        if kind in ("singleNod", "doubleNod"):
            peak, hold, settled = (_body(direction * .6, -.8, direction * .2),
                _body(direction * .5, -.55, direction * .2), _body(direction * .18, -.1, direction * .1))
        elif kind in ("leftTilt", "rightTilt"):
            peak, hold, settled = (_body(direction * .85, -.45, direction * 1.1),
                _body(direction * .7, -.3, direction), _body(direction * .25, -.06, direction * .3))
        elif kind == "glance":
            peak, hold, settled = (_body(direction * 1.1, -.45, direction * .38),
                _body(direction, -.3, direction * .35), _body(direction * .3, -.05, direction * .12))
        else:
            peak, hold, settled = (_body(direction * .85, direction * .5, -direction * .55),
                _body(direction * .65, direction * .3, -direction * .4), _body())
        anticipation = _body(-direction * .1, .08, -direction * .08)
        first = {key: origin[key] + anticipation[key] * strength for key in keys}
    else:
        if kind in ("singleNod", "doubleNod"):
            peak, hold, settled = (_face(direction * 3, -9, direction * 2, direction * .06, -.18, .1),
                _face(direction * 2.5, -5, direction * 1.5, direction * .04, -.1, .06),
                _face(direction * 1.5, -1.2, direction * .8, direction * .03, -.02, .02))
        elif kind in ("leftTilt", "rightTilt"):
            peak, hold, settled = (_face(direction * 6, -5, direction * 10, direction * .28, -.08, .1),
                _face(direction * 5, -3.5, direction * 8, direction * .2, -.04, .06),
                _face(direction * 3, -.6, direction * 3, direction * .1, 0, .02))
        elif kind == "glance":
            peak, hold, settled = (_face(direction * 12, -4, direction * 3, direction * .45, -.15, .08),
                _face(direction * 10, -3, direction * 2.5, direction * .28, -.08, .05),
                _face(direction * 3, -.7, direction * 1.3, direction * .1, -.02, .02))
        else:
            peak, hold, settled = (_face(-direction * 5, direction * 3.5, -direction * 5, -direction * .12, 0, .06),
                _face(-direction * 3, direction * 2, -direction * 3, -direction * .06, 0, .03), _face())
        first = dict(origin, headY=origin["headY"] + .3 * strength,
            eyeX=origin["eyeX"] + peak["eyeX"] * .12 * strength,
            eyeY=origin["eyeY"] + peak["eyeY"] * .12 * strength)
    def scaled(pose):
        return MappingProxyType({key: pose[key] * strength for key in keys})
    middle = [(.48, scaled(peak)), (.68, scaled(hold))]
    if kind == "doubleNod":
        if body:
            p1, p2, p3 = (_body(direction * .35, -.6, direction * .18),
                _body(direction * .4, -.25, direction * .2), _body(direction * .45, -.8, direction * .24))
        else:
            p1, p2, p3 = (peak, _face(direction * 2.5, -2, direction * 1.5, direction * .04, -.02, .04),
                _face(direction * 3.5, -10, direction * 2.5, direction * .06, -.18, .1))
        middle = [(.32, scaled(p1)), (.46, scaled(p2)), (.66, scaled(p3)), (.8, scaled(hold))]
    return ((0., MappingProxyType(dict(origin))), (.12, MappingProxyType(first)), *middle, (1., scaled(settled)))


def _sample(frames, phase, keys):
    for index in range(1, len(frames)):
        end, target = frames[index]
        if phase > end:
            continue
        start, origin = frames[index - 1]
        position = _clamp((phase - start) / (end - start), 0, 1)
        ease = position * position * (3 - 2 * position)
        return {key: origin[key] + (target[key] - origin[key]) * ease for key in keys}
    return dict(frames[-1][1])


@dataclass(frozen=True)
class _Gesture:
    kind: str
    start: float
    duration: float
    side: int
    strength: float
    body_frames: tuple
    face_frames: tuple

    def sample(self, time):
        phase = _clamp((time - self.start) / self.duration, 0, 1)
        pose = _sample(self.face_frames, phase, FACE_KEYS)
        gaze = _sample(self.face_frames, _clamp(phase + .08 / self.duration, 0, 1), FACE_KEYS)
        pose.update(eyeX=gaze["eyeX"], eyeY=gaze["eyeY"])
        body_phase = _clamp((time - self.start - .12) / (self.duration - .12), 0, 1)
        pose.update(_sample(self.body_frames, body_phase, BODY_KEYS))
        return pose


class SpeechMotionController:
    """Queue immutable cues and compose the original smoothed speech pose.

    Explicit deltas retain the reference's bounded 100 ms integration. Repeated
    playback timestamps freeze smoothing while a cue is active. After playback
    ends an explicit rendering delta can settle the pose to zero. ``enabled``
    suppresses movement while retaining active-cue metadata for other layers.
    """

    def __init__(self, *, random_source=random, frequency=1, smoothing_ms=140):
        if not callable(random_source):
            raise SpeechMotionError("Speech randomness must be callable.")
        self.random_source = random_source
        self.frequency = _clamp(_number(frequency), 0, 2)
        self.smoothing_ms = _clamp(_number(smoothing_ms), 40, 600)
        self._cues = []
        self.pose = baseline_pose()
        self.last_kind = None
        self.last_gesture_end = self.last_gesture_start = -math.inf
        self.last_time = None
        self.last_body_pose, self.last_face_pose = _body(), _face()
        self.last_speech_gesture = self.last_speech_id = None

    @property
    def cues(self):
        return tuple(self._cues)

    def _random(self):
        value = _number(self.random_source(), 1)
        if not 0 <= value <= 1:
            raise SpeechMotionError("Random source must return a value from zero to one.")
        return value

    def _gesture_ready(self, time, last_start, last_end):
        return time >= last_end + .04 and time - last_start >= max(.75, .95 / self.frequency)

    def _make_gesture(self, emotion, time, kind, strength, body, face, previous_kind):
        amplitude, pace, weights = MOTION_PROFILES[emotion]
        adjusted = [0 if gesture == previous_kind else weight * (3 if kind == "pause" and i >= 4 else 1)
            for i, (gesture, weight) in enumerate(zip(GESTURES, weights))]
        pick = self._random() * sum(adjusted)
        chosen = next(i for i, weight in enumerate(adjusted) if weight > 0)
        for index, weight in enumerate(adjusted):
            pick -= weight
            if pick < 0:
                chosen = index
                break
        gesture = GESTURES[chosen]
        duration = _clamp((.95 + self._random() * .6) / pace, .9, 1.9)
        side = -1 if self._random() < .5 else 1
        amount = amplitude * (.65 + strength * .35)
        return _Gesture(gesture, time, duration, side, amount,
            _frames(gesture, side, amount, body, body=True),
            _frames(gesture, side, amount, face, body=False))

    def queue(self, cue):
        try:
            if len(self._cues) >= MAX_CUES:
                return False
            admitted = dict(validate_speech_cue(cue))
        except SpeechMotionError:
            return False
        speech_id, start, end, rhythm = (admitted[key] for key in ("speechId", "startAt", "endAt", "rhythm"))
        if (len(rhythm["envelope"]) + sum(len(item["rhythm"]["envelope"]) for item in self._cues) > MAX_TOTAL_ENVELOPE
                or len(rhythm["events"]) + sum(len(item["rhythm"]["events"]) for item in self._cues) > MAX_TOTAL_EVENTS):
            return False
        if any(item["speechId"] == speech_id and item["startAt"] == start for item in self._cues):
            return False
        emotion = admitted["emotion"]
        body = dict(self.last_body_pose) if self.last_speech_id == speech_id else _body()
        face = dict(self.last_face_pose) if self.last_speech_id == speech_id else _face()
        tail = self.last_speech_gesture if self.last_speech_id == speech_id else None
        body_start, face_start = MappingProxyType(dict(body)), MappingProxyType(dict(face))
        last_start, last_end, last_kind = self.last_gesture_start, self.last_gesture_end, self.last_kind
        gestures = []
        existing_gestures = sum(len(item["gestures"]) for item in self._cues)
        if self.frequency > 0:
            if tail is not None and tail.start < start < tail.start + tail.duration:
                gestures.append(tail)
            if existing_gestures + len(gestures) > MAX_TOTAL_GESTURES:
                return False
            events = list(rhythm["events"])
            for index in range(math.ceil((end - start) / .25)):
                time = index * .25
                if energy_at(rhythm, time) > .2:
                    events.append(_event(time, "sustain", .6))
            events.sort(key=lambda item: item["time"])
            for event in events:
                when = start + event["time"]
                if when >= end - .15 or when < start or not self._gesture_ready(when, last_start, last_end):
                    continue
                gesture = self._make_gesture(emotion, when, event["kind"], event["strength"], body, face, last_kind)
                gestures.append(gesture)
                if existing_gestures + len(gestures) > MAX_TOTAL_GESTURES:
                    return False
                body, face, tail = dict(gesture.body_frames[-1][1]), dict(gesture.face_frames[-1][1]), gesture
                last_start, last_end, last_kind = when, when + gesture.duration, gesture.kind
        admitted.update(speechId=speech_id, startAt=start, endAt=end, emotion=emotion,
            rhythm=rhythm, gestures=tuple(gestures), bodyStart=body_start, faceStart=face_start)
        self._cues.append(MappingProxyType(admitted))
        self._cues.sort(key=lambda item: item["startAt"])
        self.last_body_pose, self.last_face_pose = body, face
        self.last_speech_gesture, self.last_speech_id = tail, speech_id
        self.last_gesture_start, self.last_gesture_end, self.last_kind = last_start, last_end, last_kind
        return True

    def observe_progressive_voice(self, time, level):
        """Start a gesture on a voiced device position and carry it across PCM refills."""
        if (self.frequency == 0 or level <= .12
                or not self._gesture_ready(time, self.last_gesture_start, self.last_gesture_end)):
            return
        cue = self._cue_at(time)
        if (cue is None or not cue.get("progressive")
                or sum(len(item["gestures"]) for item in self._cues) >= MAX_TOTAL_GESTURES):
            return
        gesture = self._make_gesture(cue["emotion"], time, "sustain", level,
            self.last_body_pose, self.last_face_pose, self.last_kind)
        self._cues[self._cues.index(cue)] = MappingProxyType({**cue, "gestures": (*cue["gestures"], gesture)})
        self.last_body_pose, self.last_face_pose = dict(gesture.body_frames[-1][1]), dict(gesture.face_frames[-1][1])
        self.last_speech_gesture, self.last_speech_id = gesture, cue["speechId"]
        self.last_gesture_start, self.last_gesture_end, self.last_kind = time, time + gesture.duration, gesture.kind

    def cancel(self, speech_id=None):
        if speech_id is not None and (type(speech_id) is not str or not speech_id or len(speech_id) > 256):
            raise SpeechMotionError("Cancellation requires a bounded speech ID.")
        remaining = [cue for cue in self._cues if cue["speechId"] != speech_id] if speech_id else []
        if speech_id and len(remaining) == len(self._cues) and speech_id != self.last_speech_id:
            return
        self._cues = remaining
        last = remaining[-1] if remaining else None
        gesture = last["gestures"][-1] if last and last["gestures"] else None
        self.last_body_pose = dict(gesture.body_frames[-1][1] if gesture else last["bodyStart"] if last else _body())
        self.last_face_pose = dict(gesture.face_frames[-1][1] if gesture else last["faceStart"] if last else _face())
        self.last_speech_gesture, self.last_speech_id = gesture, last["speechId"] if last else None
        gestures = [gesture for cue in remaining for gesture in cue["gestures"]]
        self.last_gesture_end = max((gesture.start + gesture.duration for gesture in gestures), default=-math.inf)
        self.last_gesture_start = max((gesture.start for gesture in gestures), default=-math.inf)

    def reset(self):
        self.cancel()
        self.pose = baseline_pose()
        self.last_kind = self.last_time = None

    def _cue_at(self, time):
        return next((cue for cue in self._cues if cue["startAt"] <= time < cue["endAt"]), None)

    @staticmethod
    def _gesture_at(cue, time):
        return next((gesture for gesture in cue["gestures"] if gesture.start <= time < gesture.start + gesture.duration), None) if cue else None

    def update(self, now_seconds, delta_seconds=None, *, enabled=True, strength=1):
        time = _number(now_seconds)
        if time < 0 or type(enabled) is not bool:
            raise SpeechMotionError("Speech requires a nonnegative clock and Boolean enablement.")
        if self.last_time is not None and time < self.last_time:
            raise SpeechMotionError("Playback clock may not move backwards; reset before replacement.")
        delta = (0 if self.last_time is None else time - self.last_time) if delta_seconds is None else _number(delta_seconds)
        if delta < 0:
            raise SpeechMotionError("Speech delta may not be negative.")
        delta = _clamp(delta, 0, .1)
        amount = _clamp(_number(strength), 0, 2)
        cue = self._cue_at(time)
        motion_enabled = enabled and self.frequency != 0
        gesture = self._gesture_at(cue, time) if motion_enabled else None
        if self.last_time == time and cue:
            delta = 0
        smoothing = self.smoothing_ms / 1000
        pose = dict(self.pose)
        steps = math.ceil(delta * 120)
        for index in range(steps):
            step_delta = delta / steps
            sample_time = time - delta + (index + .5) * step_delta
            sampled_cue = self._cue_at(sample_time)
            sampled_gesture = self._gesture_at(sampled_cue, sample_time) if motion_enabled else None
            target = sampled_gesture.sample(sample_time) if sampled_gesture else baseline_pose()
            if sampled_cue and sampled_gesture is None and motion_enabled:
                previous = next((item for item in reversed(sampled_cue["gestures"]) if item.start + item.duration <= sample_time), None)
                target.update(previous.body_frames[-1][1] if previous else sampled_cue["bodyStart"])
                target.update(previous.face_frames[-1][1] if previous else sampled_cue["faceStart"])
            alpha = 1 - math.exp(-step_delta / (smoothing if sampled_gesture else max(smoothing, .24)))
            for key in pose:
                gain = 3.5 if key.startswith("head") else 3 if key.startswith("body") else 1
                pose[key] += (target[key] * amount * gain - pose[key]) * alpha
        self.pose, self.last_time = pose, time
        self._cues = [item for item in self._cues if item["endAt"] > time]
        return {**pose, "active": cue is not None, "cue": cue, "emotion": cue["emotion"] if cue else "netral",
            "gesture": gesture.kind if gesture else None, "energy": energy_at(cue["rhythm"], time - cue["startAt"]) if cue else 0.0}
