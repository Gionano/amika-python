"""Authored bank behavior with explicitly supplied synthetic JSON only."""

from collections.abc import Mapping
from copy import deepcopy
import math

import pytest

from amika.audio.clock import PlaybackClock
from amika.avatar.emotion_banks import (
    BANK_MAPPING, BankBundleError, ComicTimeline, EmotionBankController, EmotionBundle,
    authored_idle_clips, bank_references, cue_identity, is_witch_model,
    parse_emotion_bundle,
)
from amika.avatar.native_motion import ParameterRange
from amika.avatar.playback_events import PlaybackEventMirror, playback_event
from amika.avatar.speech_motion import SpeechMotionController


def fixture_documents():
    config = {"version": 1, "banks": {}}
    documents = {}
    neutral = {"ParamEyeLOpen": 1, "ParamEyeROpen": 1, "Param59": 0, "Param60": 0,
               "ParamMouthOpenY": 0, "Param46": 0, "ParamMissing": 0}

    def expression(identity, values, **options):
        filename = f"expressions/{identity}.exp3.json"
        documents[filename] = {"Type": "Live2D Expression", "Parameters": [
            {"Id": name, "Value": value, "Blend": "Overwrite"} for name, value in values.items()]}
        return {"id": identity, "file": filename, "weight": 1, **options}

    def motion(identity, value=20, duration=1):
        filename = f"motions/{identity}.motion3.json"
        documents[filename] = {"Meta": {"Duration": duration}, "Curves": [
            {"Target": "Parameter", "Id": "ParamAngleX", "Segments": [0, value, 0, duration, value]},
            {"Target": "Parameter", "Id": "ParamBodyAngleX", "Segments": [0, 5, 0, duration, 5]},
            {"Target": "Parameter", "Id": "ParamEyeBallX", "Segments": [0, .5, 0, duration, .5]},
        ]}
        return {"id": identity, "file": filename, "weight": 1, "duration": duration}

    neutral_item = expression("neutral", neutral)
    for name in dict.fromkeys(BANK_MAPPING.values()):
        config["banks"][name] = {"expressions": [deepcopy(neutral_item)],
                                 "motions": [motion(name + "-one"), motion(name + "-two", -20)]}
    config["banks"]["happy"]["expressions"] = [expression("smile", {"Param59": 1}),
        expression("stars", {"Param60": 1}, holdMs=200, fallback="smile")]
    config["banks"]["angry"]["expressions"] = [
        expression("furrowed-brows", {"ParamEyeLOpen": .5}),
        expression("cheek-puff", {"ParamEyeLOpen": .2})]
    config["banks"]["playful"]["expressions"] = [expression("tongue", {"Param46": 1},
        cue={"parameter": "Param46", "peak": .7, "duration": .6,
             "companions": {"ParamMouthOpenY": .28}})]
    config["banks"]["surprised"]["motions"].append(motion("curious-tilt", 12))
    config["banks"]["__idle__"] = {"expressions": [], "motions": [motion("idle", 10)]}
    effects = {"version": 1, "effects": {"happy": {"file": "effects/sunshine.svg", "sizeScale": 1}}}
    return config, effects, documents


def parameters():
    return {"ParamAngleX": ParameterRange(-30, 30, 0),
            "ParamBodyAngleX": ParameterRange(-10, 10, 1),
            "ParamEyeBallX": ParameterRange(-1, 1, 0),
            "ParamEyeLOpen": ParameterRange(0, 1, 1),
            "ParamEyeROpen": ParameterRange(0, 1, 1),
            "Param59": ParameterRange(0, 1, 0), "Param60": ParameterRange(0, 1, 0),
            "ParamMouthOpenY": ParameterRange(0, 1, 0), "Param46": ParameterRange(0, 1, 0)}


def controller(random_value=0, get_options=lambda: {}):
    return EmotionBankController(parse_emotion_bundle(*fixture_documents()),
                                 parameters=parameters(), random_source=lambda: random_value,
                                 get_options=get_options)


def cue(speech="s", start=0, end=1, emotion="senang", segment=1):
    return {"speechId": speech, "segmentId": segment, "stage": "surface", "partId": 0,
            "startAt": start, "endAt": end, "emotion": emotion}


def values(ctrl):
    return {name: parameter.default for name, parameter in ctrl.parameters.items()}


def test_bundle_owns_immutable_data_and_only_supplied_references():
    config, effects, documents = fixture_documents()
    expected = bank_references(config)
    bundle = parse_emotion_bundle(config, effects, documents)
    assert set(expected) == set(documents)
    config["banks"]["happy"]["expressions"][0]["id"] = "changed"
    documents["expressions/neutral.exp3.json"]["Parameters"].clear()
    assert bundle.banks["happy"]["expressions"][0]["id"] == "smile"
    assert len(bundle.expressions["neutral"]["Parameters"]) == 7
    with pytest.raises(TypeError):
        bundle.expressions["neutral"]["Parameters"][0]["Value"] = 2


def test_unadmitted_mutable_bundle_cannot_bypass_document_validation():
    with pytest.raises(BankBundleError):
        EmotionBundle({}, {}, {}, {})


class WideMapping(Mapping):
    def __init__(self, length):
        self.length = length

    def __len__(self):
        return self.length

    def __iter__(self):
        raise AssertionError("An oversized mapping must not be iterated.")

    def __getitem__(self, name):
        raise AssertionError("An oversized mapping must not be read.")


def test_oversized_bank_and_document_mappings_reject_before_iteration():
    config, effects, documents = fixture_documents()
    with pytest.raises(BankBundleError):
        parse_emotion_bundle({"version": 1, "banks": WideMapping(33)}, effects, documents)
    with pytest.raises(BankBundleError):
        parse_emotion_bundle(config, effects, WideMapping(257))


def test_shared_motion_documents_compile_once_across_multiple_banks(monkeypatch):
    import amika.avatar.emotion_banks as module
    config, effects, documents = fixture_documents()
    shared = config["banks"]["neutral"]["motions"][0]
    for bank in config["banks"].values():
        bank["motions"] = [dict(shared)]
    documents = {name: documents[name] for name in bank_references(config)}
    original, calls = module.compile_motion, []

    def counting_compile(document):
        calls.append(document)
        return original(document)

    monkeypatch.setattr(module, "compile_motion", counting_compile)
    bundle = parse_emotion_bundle(config, effects, documents)
    assert len(calls) == 1 and len(bundle.motions) == 1


def test_aggregate_encoded_data_budget_rejects_before_any_compilation(monkeypatch):
    import amika.avatar.emotion_banks as module
    monkeypatch.setattr(module, "MAX_BUNDLE_ENCODED_VALUES", 1)

    def uncalled_compile(_):
        raise AssertionError("Aggregate budgets must reject before constructing curves.")

    monkeypatch.setattr(module, "compile_motion", uncalled_compile)
    with pytest.raises(BankBundleError):
        parse_emotion_bundle(*fixture_documents())


@pytest.mark.parametrize("filename", ["../escape.exp3.json", "/root.exp3.json", "x//a.exp3.json",
    "x/./a.exp3.json", "x/../../a.exp3.json", "C:/a.exp3.json", "x\\a.exp3.json",
    "%2e%2e/a.exp3.json", "x/a.exp3.json?query"])
def test_bundle_rejects_path_escapes(filename):
    config, effects, documents = fixture_documents()
    config["banks"]["neutral"]["expressions"][0]["file"] = filename
    with pytest.raises(BankBundleError):
        parse_emotion_bundle(config, effects, documents)


@pytest.mark.parametrize("problem", ["missing", "extra", "duration", "fallback", "duplicate",
    "blend", "nan", "neutral-coverage", "effects", "version", "too-many"])
def test_bundle_rejects_incomplete_or_unsafe_documents(problem):
    config, effects, documents = fixture_documents()
    if problem == "missing":
        documents.pop(next(iter(documents)))
    elif problem == "extra":
        documents["unselected.json"] = {}
    elif problem == "duration":
        config["banks"]["happy"]["motions"][0]["duration"] = 2
    elif problem == "fallback":
        config["banks"]["happy"]["expressions"][1]["fallback"] = "missing"
    elif problem == "duplicate":
        documents["expressions/smile.exp3.json"]["Parameters"] *= 2
    elif problem == "blend":
        documents["expressions/smile.exp3.json"]["Parameters"][0]["Blend"] = "Add"
    elif problem == "nan":
        documents["expressions/smile.exp3.json"]["Parameters"][0]["Value"] = math.nan
    elif problem == "neutral-coverage":
        documents["expressions/smile.exp3.json"]["Parameters"][0]["Id"] = "ParamUncovered"
    elif problem == "effects":
        effects["effects"]["happy"]["file"] = "effects/../steal.svg"
    elif problem == "version":
        config["version"] = True
    else:
        config["banks"]["__idle__"]["motions"] *= 513
    with pytest.raises(BankBundleError):
        parse_emotion_bundle(config, effects, documents)


@pytest.mark.parametrize("problem", [None, {}, {"speechId": "s"},
    cue(start=2, end=1), cue(start=math.nan), cue(end=math.inf), cue(end=4000),
    {**cue(), "speechId": ""}, {**cue(), "stage": []}])
def test_invalid_cues_do_not_enter_owned_queue(problem):
    ctrl = controller()
    assert not ctrl.queue(problem)
    assert not ctrl.cues and not ctrl.seen


def test_cue_deduplication_uses_full_playback_segment_identity():
    ctrl = controller()
    item = cue()
    assert ctrl.queue(item)
    item["emotion"] = "marah"
    assert not ctrl.queue(item)
    assert ctrl.queue(cue(segment=2))
    assert cue_identity(cue()) != cue_identity(cue(segment=2))
    assert ctrl.cues[0]["emotion"] == "senang"


def test_cancelling_another_speech_preserves_surviving_pose_trajectory():
    cancelled, control = controller(), controller()
    for ctrl in (cancelled, control):
        ctrl.queue(cue())
        ctrl.update(0, .1)
    cancelled.queue(cue("other", start=2, end=3))
    cancelled.cancel("other")
    assert not cancelled.queue(cue("other", start=2, end=3))
    for index in range(1, 7):
        assert cancelled.update(index / 10, .1) == control.update(index / 10, .1)
        assert cancelled.offsets == control.offsets
        assert cancelled.face == control.face


def test_cancelled_active_speech_cannot_reappear_from_late_segments():
    ctrl = controller()
    ctrl.queue(cue())
    ctrl.update(.1, .1)
    ctrl.cancel("s")
    assert ctrl.active_cue is None and ctrl.motion is None and ctrl.expression is None
    assert not ctrl.queue(cue(segment=2))
    assert ctrl.update(.2, .1)["event"] is None


def test_same_tone_preserves_motion_until_it_finishes_but_reselects_face():
    ctrl = controller()
    ctrl.queue(cue(end=.3))
    ctrl.queue(cue(start=.3, end=.8, segment=2))
    first = ctrl.update(.1, .1)
    motion = ctrl.motion
    second = ctrl.update(.3, .1)
    assert first["event"]["segmentId"] == 1 and second["event"]["segmentId"] == 2
    assert ctrl.motion is motion


def test_progressive_reply_keeps_one_bank_selection_when_pcm_stalls_and_refills():
    bank = controller(random_value=.99)
    speech = SpeechMotionController(random_source=lambda: .5)
    mirror = PlaybackEventMirror(speech, bank)
    clock = PlaybackClock()
    token = clock.begin("turn", "speech", "sentence", sample_rate=1000, voice_frames=200,
                        pause_after_ms=100, progressive=True)

    def handle(operation, sequence, wall, **values):
        event = playback_event(operation, clock, token, model_session=1, sequence=sequence,
                               progressive=True, **values)
        assert mirror.handle(event, wall_time=wall)

    def render(wall):
        sample = mirror.sample(wall_time=wall)
        speech.update(sample.time, .02)
        return sample, bank.update(sample.time, .02)

    handle("begin", 1, 0, cue={"emotion": "senang", "stage": "surface", "partId": "one"})
    clock.advance(token, 100)
    handle("position", 2, .1, mouth_level=.8)
    first, cue_started = render(.1)
    assert first.mouth_level == .8 and cue_started["event"]["emotion"] == "senang"
    assert bank.expression["id"] == "stars"

    clock.advance(token, 200)
    handle("position", 3, .2, mouth_level=.8)
    stalled, held = render(.2)
    assert stalled.voice_position == .2 and stalled.mouth_level == 0
    assert held["voiced"] and held["event"] is None
    assert render(.5) == (stalled, held)

    clock.grow(token, 600)
    clock.advance(token, 250)
    handle("position", 4, .6, mouth_level=.7)
    resumed, continued = render(.6)
    assert resumed.mouth_level == .7
    assert continued["voiced"] and continued["event"] is None
    clock.advance(token, 400)
    handle("position", 5, .75, mouth_level=.4)
    render(.75)
    assert bank.expression["id"] == "smile"

    clock.generation_ended(token)
    clock.advance(token, 700, drained=True)
    handle("finish", 6, .95, result=clock.acknowledge(token))
    finished, settled = render(.95)
    assert finished.time == .6 and finished.mouth_level == 0
    assert not settled["voiced"] and settled["event"] is None


def test_repeated_acknowledged_audio_timestamp_freezes_voiced_motion():
    ctrl = controller()
    ctrl.queue(cue())
    ctrl.update(.1, .1)
    clock, offsets, face = ctrl.clock, dict(ctrl.offsets), dict(ctrl.face)
    assert ctrl.update(.1, .1)["event"] is None
    assert (ctrl.clock, ctrl.offsets, ctrl.face) == (clock, offsets, face)


def test_expression_hold_falls_back_and_exclusive_switch_clears_immediately():
    ctrl = controller(random_value=.99)
    ctrl.queue(cue())
    ctrl.update(.1, .1)
    assert ctrl.expression["id"] == "stars" and ctrl.face["Param60"] > 0
    ctrl.update(.30001, .1)
    assert ctrl.expression["id"] == "smile"
    assert ctrl.face["Param60"] == 0 and ctrl.face["Param59"] > 0


def test_jengkel_selects_furrowed_face_and_reduces_pose_weight():
    normal, annoyed = controller(random_value=.99), controller(random_value=.99)
    for ctrl, emotion in ((normal, "marah"), (annoyed, "jengkel")):
        ctrl.queue(cue(emotion=emotion))
        ctrl.update(.1, .1)
    assert normal.expression["id"] == "cheek-puff"
    assert annoyed.expression["id"] == "furrowed-brows"
    assert annoyed.offsets["ParamAngleX"] == pytest.approx(normal.offsets["ParamAngleX"] * .55)


@pytest.mark.parametrize("emotion", ["bingung", "penasaran"])
def test_curious_tones_use_neutral_face_and_curiosity_motion(emotion):
    ctrl = controller()
    ctrl.queue(cue(emotion=emotion))
    result = ctrl.update(.1, .1)
    assert result["event"]["bankId"] == "neutral"
    assert ctrl.expression["id"] == "neutral" and ctrl.motion["item"]["id"] == "curious-tilt"


def test_face_preserves_blink_and_does_not_own_mouth_or_tongue():
    ctrl = controller()
    ctrl.face.update({"ParamEyeLOpen": .6, "ParamEyeROpen": .8,
                      "ParamMouthOpenY": .8, "Param46": .7, "ParamMissing": 1})
    base = values(ctrl)
    base.update({"ParamMouthOpenY": .2, "Param46": .3})
    composed = ctrl.apply_face(base, {"ParamEyeLOpen": .25, "ParamEyeROpen": 0})
    assert composed["ParamEyeLOpen"] == pytest.approx(.15)
    assert composed["ParamEyeROpen"] == 0
    assert composed["ParamMouthOpenY"] == .2 and composed["Param46"] == .3
    assert base["ParamEyeLOpen"] == 1


def test_post_speech_tongue_reaction_uses_pause_clock_and_resets_each_frame():
    ctrl = controller()
    ctrl.queue(cue(end=.2, emotion="jahil"))
    ctrl.update(.1, .1)
    assert ctrl.reaction is None
    ctrl.update(.2, .1)
    assert ctrl.reaction["start"] == .2 and ctrl.reaction["end"] == pytest.approx(.8)
    base = values(ctrl)
    middle = ctrl.apply_reaction(base, .5)
    assert middle["Param46"] == pytest.approx(.7)
    assert middle["ParamMouthOpenY"] == pytest.approx(.28)
    assert ctrl.apply_reaction(middle, .8)["Param46"] == 0
    assert base["Param46"] == 0


def test_reaction_is_suppressed_when_next_segment_leaves_too_short_pause():
    ctrl = controller()
    ctrl.queue(cue(end=.2, emotion="jahil"))
    ctrl.queue(cue(start=.3, end=.7, segment=2))
    ctrl.update(.1, .1)
    ctrl.update(.2, .1)
    assert ctrl.pending_reaction is None and ctrl.reaction is None


def test_long_gap_clears_face_selection_after_tail_and_offsets_decay():
    ctrl = controller()
    ctrl.queue(cue(end=.2))
    ctrl.update(.1, .1)
    before = ctrl.offsets["ParamAngleX"]
    ctrl.update(.8, .1)
    assert ctrl.active_cue is None and ctrl.motion is None and ctrl.emotion == "netral"
    assert 0 < ctrl.offsets["ParamAngleX"] < before


def test_fresh_parameter_frames_prevent_offset_accumulation_and_clamp():
    ctrl = controller()
    ctrl.offsets["ParamAngleX"] = 100
    base = values(ctrl)
    assert ctrl.apply_offsets(base)["ParamAngleX"] == 30
    assert ctrl.apply_offsets(base) == ctrl.apply_offsets(base)
    assert base["ParamAngleX"] == 0
    with pytest.raises(BankBundleError):
        ctrl.apply_offsets({})


def test_idle_bank_scales_default_centered_head_body_and_gaze():
    from amika.avatar.idle_motion import IdleMotionController
    ctrl = controller()
    clip = authored_idle_clips(ctrl.bundle, ctrl.parameters)[0]
    pose = clip.sample(0)
    assert pose == {"headX": 10, "bodyX": .8, "eyeX": .5}
    locked = dict(ctrl.parameters)
    locked["ParamEyeBallX"] = ParameterRange(0, 0, 0)
    assert "eyeX" not in authored_idle_clips(ctrl.bundle, locked)[0].sample(0)
    idle = IdleMotionController(clips=authored_idle_clips(ctrl.bundle, ctrl.parameters),
                                random_source=lambda: 0)
    assert isinstance(idle.update(.1), dict)


@pytest.mark.parametrize("path,expected", [
    ("/models/魔女/model.model3.json", True),
    ("C:\\models\\魔女\\model.model3.json", True),
    ("/models/%E9%AD%94%E5%A5%B3/model.model3.json", True),
    ("/models/魔女-extra/model.model3.json", False),
    ("/models/%ZZ/魔女/model.model3.json", False),
    (None, False),
])
def test_explicit_witch_path_recognition_reads_no_model(path, expected):
    assert is_witch_model(path) is expected


@pytest.mark.parametrize("time,delta", [(math.nan, .1), (.1, math.inf), (.1, -.1), (.1, .3)])
def test_invalid_clock_does_not_advance_state(time, delta):
    ctrl = controller()
    with pytest.raises(BankBundleError):
        ctrl.update(time, delta)
    assert ctrl.clock == 0 and ctrl.last_audio_time is None


def test_backwards_clock_requires_reset_and_does_not_resurrect_cues():
    ctrl = controller()
    ctrl.update(.2, .1)
    with pytest.raises(BankBundleError):
        ctrl.update(.1, .1)
    assert ctrl.clock == .1
    ctrl.reset()
    assert ctrl.update(0, 0)["event"] is None


def test_disabled_banks_cancel_owned_speech_without_advancing_motion():
    ctrl = controller(get_options=lambda: {"enabled": "off"})
    ctrl.queue(cue())
    assert ctrl.update(.1, .1) == {"voiced": False, "event": None, "motionActive": False}
    assert ctrl.clock == 0 and not ctrl.queue(cue(segment=2))


def test_enabled_snapshot_gates_stale_bank_composition_without_rereading_options():
    options, calls = {}, []

    def get_options():
        calls.append(None)
        return options

    ctrl = controller(get_options=get_options)
    assert ctrl.enabled_snapshot is False
    ctrl.queue(cue())
    ctrl.update(.1, .1)
    assert ctrl.enabled_snapshot is True and len(calls) == 1
    base = values(ctrl)
    face_before = dict(ctrl.face)
    options["enabled"] = "off"
    ctrl.update(.2, .1)
    assert ctrl.enabled_snapshot is False and len(calls) == 2
    composed = ctrl.apply_face(base) if ctrl.enabled_snapshot else dict(base)
    assert composed == base and ctrl.face == face_before
    options["enabled"] = "on"
    ctrl.update(.3, .1)
    assert ctrl.enabled_snapshot is True and len(calls) == 3
    ctrl.reset()
    assert ctrl.enabled_snapshot is False


def test_invalid_options_cannot_replace_last_admitted_enabled_snapshot():
    options = {}
    ctrl = controller(get_options=lambda: options)
    ctrl.update(.1, .1)
    options["enabled"] = "invalid"
    with pytest.raises(BankBundleError):
        ctrl.update(.2, .1)
    assert ctrl.enabled_snapshot is True
    assert ctrl.last_audio_time == .1


def test_comic_timeline_cooldown_fades_and_kagum_symbol_are_owned_data():
    timeline = ComicTimeline()
    assert timeline.trigger({"emotion": "kagum"}, 0)
    state = timeline.update(.09, .09)
    assert state["current"]["symbol"] == "playful" and state["alpha"] == pytest.approx(.5)
    timeline.clear()
    assert not timeline.trigger({"emotion": "kagum"}, 1)
    assert timeline.trigger({"emotion": "senang"}, 1)
    assert timeline.update(2.5, .18) == {"current": None, "alpha": 0}
    assert timeline.trigger({"emotion": "kagum"}, 4)
    assert not timeline.trigger({"emotion": "netral"}, 4.1)
    assert timeline.current is None
    timeline.reset()
    assert timeline.trigger({"emotion": "kagum"}, 0)


def test_comic_disable_clears_current_with_bounded_alpha():
    options = {}
    timeline = ComicTimeline(lambda: options)
    timeline.trigger({"emotion": "marah"}, 0)
    timeline.update(0, .18)
    options["comicEnabled"] = "off"
    assert timeline.update(.1, .1)["current"] is None
    assert not timeline.trigger({"emotion": "marah"}, .2)
