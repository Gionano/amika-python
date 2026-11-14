"""Reference frame ordering and device-time separation on copied Core fixtures."""

from types import SimpleNamespace
import math

import pytest

from amika.avatar.authored_animation import AuthoredAnimation
from amika.avatar.native_animation import AnimationController, AnimationError
from amika.avatar.native_expression import parse_expression
from amika.avatar.native_motion import ParameterRange, parse_motion
from amika.avatar.expression_map import EMOTION_MAP
from amika.avatar.emotion_banks import BANK_MAPPING, EmotionBankController, parse_emotion_bundle
from amika.audio.clock import PlaybackClock
from amika.avatar.playback_motion import PlaybackMotionBridge
from amika.avatar.authored_motion_tracks import AuthoredMotionTracks


class Core:
    def __init__(self):
        self.parameter_catalogue = {name: ParameterRange(-30, 30, 0) for name in (
            "ParamAngleX", "ParamAngleY", "ParamAngleZ", "ParamBodyAngleX")}
        self.parameter_catalogue.update({name: ParameterRange(0, 1, 1) for name in (
            "ParamEyeLOpen", "ParamEyeROpen")})
        self.parameter_catalogue.update({"ParamMouthOpenY": ParameterRange(0, 1, 0),
            "ParamBreath": ParameterRange(0, 1, .5)})
        self.parts = (SimpleNamespace(id="leg"),)
        self.values = {name: bounds.default for name, bounds in self.parameter_catalogue.items()}
        self.opacities = {"leg": 1}
        self.generation = 0
        self.updates = 0

    def parameter_values(self):
        return dict(self.values)

    def part_opacities(self):
        return dict(self.opacities)

    def set_parameter(self, name, value):
        self.values[name] = value
        return True

    def set_part_opacity(self, name, value):
        self.opacities[name] = value
        return True

    def update(self):
        self.updates += 1
        self.generation += 1

    def drawables(self):
        return (self.generation,)


def configured():
    core = Core()
    authored = AuthoredAnimation(core.parameter_catalogue, seed=29,
        physics_body_ids=("ParamBodyAngleX",), physics_output_ids=("ParamBodyAngleX",))
    controller = AnimationController(core, authored=authored)
    return core, authored, controller


def cue():
    return {"speechId": "speech", "segmentId": "a", "startAt": 0, "endAt": 1,
        "emotion": "senang", "rhythm": {"step": .02, "envelope": [.8] * 50,
            "events": [{"time": .1, "kind": "stress", "strength": 1}]}}


def bank_fixture(catalogue, options):
    neutral = {"id": "neutral", "file": "expressions/neutral.exp3.json", "weight": 1}
    happy = {"id": "happy", "file": "expressions/happy.exp3.json", "weight": 1}
    motion = {"id": "sway", "file": "motions/sway.motion3.json", "duration": 1, "weight": 1}
    banks = {name: {"expressions": [happy if name == "happy" else neutral],
        "motions": [motion]} for name in set(BANK_MAPPING.values())}
    banks["__idle__"] = {"expressions": [], "motions": [motion]}
    documents = {neutral["file"]: {"Type": "Live2D Expression", "Parameters": [
        {"Id": name, "Value": 1, "Blend": "Overwrite"}
        for name in ("ParamEyeLOpen", "ParamEyeROpen")]},
        happy["file"]: {"Type": "Live2D Expression", "Parameters": [
            {"Id": "ParamEyeLOpen", "Value": .5, "Blend": "Overwrite"}]},
        motion["file"]: {"Meta": {"Duration": 1}, "Curves": [
            {"Target": "Parameter", "Id": "ParamAngleX", "Segments": [0, 5, 0, 1, 5]}]}}
    bundle = parse_emotion_bundle({"version": 1, "banks": banks},
        {"version": 1, "effects": {}}, documents)
    return EmotionBankController(bundle, parameters=catalogue, random_source=lambda: .3,
        get_options=lambda: options)


def test_authored_controllers_evaluate_once_and_never_enter_saved_idle_state():
    core, authored, controller = configured()
    assert authored.speech.queue(cue())
    before = dict(core.values)
    first = controller.evaluate(.1, .1, mouth_level=.8, part_overrides={"leg": 0})
    assert first.parameters["ParamMouthOpenY"] == pytest.approx(.8 * (1 - math.exp(-1.4)))
    assert first.authored_pose.speech["active"]
    assert core.updates == authored.evaluations == 1
    assert controller._saved_parameters == before
    assert first.part_opacities == {"leg": 0}
    controller.evaluate(.2, .1, mouth_level=.8)
    assert core.updates == authored.evaluations == 2
    assert controller._saved_parameters == before
    assert core.opacities == {"leg": 1}
    with pytest.raises(TypeError):
        first.authored_pose.render_body["bodyX"] = 1


def test_frozen_speech_time_keeps_voice_position_while_gui_breath_and_core_advance():
    core, authored, controller = configured()
    authored.speech.queue(cue())
    first = controller.evaluate(.1, .1, speech_time=0)
    second = controller.evaluate(.2, .1, speech_time=0)
    assert core.updates == 2
    assert second.parameters["ParamAngleY"] != first.parameters["ParamAngleY"]
    assert authored._last_speech_time == 0
    assert controller._last_time == .2


def test_consumed_pcm_bridge_drives_native_cues_without_acknowledging_a_deadline():
    core, authored, controller = configured()
    clock = PlaybackClock()
    token = clock.begin("turn", "speech", "one", sample_rate=1000, voice_frames=1000,
        pause_before_ms=200, pause_after_ms=200)
    bridge = PlaybackMotionBridge(authored.speech)
    assert bridge.begin(clock, token, {"emotion": "senang", "rhythm": cue()["rhythm"]},
        model_session=1, wall_time=0)
    clock.advance(token, 100)
    sample = bridge.sample(clock, token, model_session=1, wall_time=.1)
    first = controller.evaluate(.1, .1, speech_time=sample.time)
    assert not first.authored_pose.speech["active"]
    assert not sample.speaking
    clock.advance(token, 700)
    sample = bridge.sample(clock, token, model_session=1, wall_time=.2)
    assert sample.voice_position == .5
    assert controller.evaluate(.2, .1, speech_time=sample.time).authored_pose.speech["active"]
    clock.generation_ended(token)
    clock.advance(token, 1200)
    sample = bridge.sample(clock, token, model_session=1, wall_time=.3)
    assert sample.voice_position == 1
    assert clock.acknowledge(token) is None  # Final device pause/drain still owns the turn.
    controller.evaluate(.3, .1, speech_time=sample.time)
    result = clock.invalidate("mute", muted=True)
    assert bridge.finish(clock, result, model_session=1, wall_time=.4)
    assert bridge.sample(clock, token, model_session=1, wall_time=.5) is None
    assert core.updates == 3


@pytest.mark.parametrize("options", [{"speech_time": -.1}, {"mouth_level": float("nan")},
    {"speech_time": float("inf")}, {"offsets": {"missing": 1}},
    {"part_overrides": {"leg": 2}}])
def test_rejected_frame_does_not_advance_authored_state(options):
    core, authored, controller = configured()
    with pytest.raises(ValueError):
        controller.evaluate(.1, .1, **options)
    assert authored.evaluations == core.updates == 0
    assert controller.evaluate(.1, .1).generation == 1


def test_backwards_device_time_rejects_without_retiring_or_advancing_gui_frame():
    core, authored, controller = configured()
    controller.evaluate(.1, .1, speech_time=2)
    with pytest.raises(ValueError):
        controller.evaluate(.2, .1, speech_time=1)
    assert core.updates == authored.evaluations == 1
    assert controller.evaluate(.2, .1, speech_time=2).generation == 2


def test_blink_then_expression_then_wing_breath_mouth_offsets_body_physics_parts():
    core, authored, controller = configured()
    order = []
    def component(label, field, value):
        def apply(values, *args):
            order.append(label)
            return {**values, field: value}
        return apply
    authored.apply_blink = component("blink", "ParamEyeLOpen", .8)
    expression = parse_expression({"FadeInTime": 0, "Parameters": [
        {"Id": "ParamEyeLOpen", "Value": .5, "Blend": "Multiply"}]}, controller.parameters)
    controller.expressions.start(expression, 0)
    def face(values, blink):
        order.append("face")
        assert values["ParamEyeLOpen"] == pytest.approx(.4)
        assert blink["ParamEyeLOpen"] == .8
        return values
    authored.apply_face = face
    def breath(values, *args):
        order.append("breath-mouth")
        assert values["ParamAngleX"] == 3
        return {**values, "ParamAngleX": 4}
    authored.apply_breath_mouth = breath
    authored.apply_offsets = component("authored-offsets", "ParamAngleX", 5)
    def physics(values, delta):
        order.append("physics")
        assert values["ParamAngleX"] == 6
        assert delta == .1
        return {**values, "ParamAngleX": 7}
    controller.physics = SimpleNamespace(evaluate=physics)
    frame = controller.evaluate(.1, .1, overrides={"ParamAngleX": 3},
        offsets={"ParamAngleX": 1}, part_overrides={"leg": 0})
    assert order == ["blink", "face", "breath-mouth", "authored-offsets", "physics"]
    assert frame.parameters["ParamAngleX"] == 7
    assert frame.part_opacities["leg"] == 0
    assert core.updates == 1


def test_failed_authored_component_retires_native_owner_without_publishing():
    core, authored, controller = configured()
    def fail(*args):
        raise RuntimeError("fixture component failed")
    authored.apply_offsets = fail
    with pytest.raises(RuntimeError):
        controller.evaluate(.1, .1)
    assert core.updates == 0
    with pytest.raises(AnimationError, match="retired"):
        controller.evaluate(.2, .1)


def test_wrong_model_catalogue_cannot_be_attached():
    authored = AuthoredAnimation({"other": ParameterRange(-1, 1, 0)}, seed=1)
    with pytest.raises(AnimationError):
        AnimationController(Core(), authored=authored)


def test_speech_emotion_selects_explicit_expression_then_neutral_clears_it():
    core = Core()
    expression = parse_expression({"FadeInTime": 0, "Parameters": [
        {"Id": "ParamEyeLOpen", "Value": .3, "Blend": "Overwrite"}]}, core.parameter_catalogue)
    authored = AuthoredAnimation(core.parameter_catalogue, seed=1,
        expression_assets={EMOTION_MAP["senang"]["expression"]: expression})
    controller = AnimationController(core, authored=authored)
    authored.speech.queue(cue())
    assert controller.evaluate(.1, .1).parameters["ParamEyeLOpen"] == pytest.approx(.3)
    assert authored.current_emotion == "senang"
    assert controller.expressions.current_token is not None
    for index in range(2, 11):
        controller.evaluate(index / 10, .1)
    assert authored.current_emotion == "netral"
    assert controller.expressions.current_token is None
    assert core.updates == 10


def test_recorded_idle_and_talking_lifecycle_runs_before_single_core_evaluation():
    core = Core()
    def motion(value):
        return parse_motion({"Version": 3, "Meta": {"Duration": 1, "Fps": 30,
            "Loop": False, "CurveCount": 1, "TotalSegmentCount": 1, "TotalPointCount": 2},
            "Curves": [{"Target": "Parameter", "Id": "ParamAngleX",
                "Segments": [0, value, 0, 1, value]}]}, core.parameter_catalogue, parts=("leg",))
    recorded = AuthoredMotionTracks(motion(3), motion(6))
    authored = AuthoredAnimation(core.parameter_catalogue, seed=2, recorded_motions=recorded)
    controller = AnimationController(core, authored=authored)
    assert authored.model_idle_available
    controller.evaluate(.1, .1, speaking=True)
    idle = controller.motions.current_token("idle", .1)
    talking = controller.motions.current_token("action", .1)
    assert idle is not None and talking is not None
    assert controller.motions.loop_fade_in is True  # Owned loops override their own entry only.
    controller.evaluate(.2, .1, speaking=False)
    assert controller.motions.current_token("idle", .2) == idle
    assert controller.motions.current_token("action", .2) is None
    assert not controller.motions.is_finished("action", .2)
    # Querying future completion neither advances nor composes a frame.
    assert controller.motions.is_finished("action", .7)
    assert controller.motions._last_time == .2
    assert core.updates == 2


def test_banks_multiply_blink_skip_mouth_and_disable_stale_face_on_transition():
    core = Core()
    options = {"enabled": "on"}
    banks = bank_fixture(core.parameter_catalogue, options)
    authored = AuthoredAnimation(core.parameter_catalogue, banks=banks, seed=1)
    assert len(authored.idle.bank) == 16  # Explicit bank idle extends the fifteen local clips.
    controller = AnimationController(core, authored=authored)
    authored.speech.queue(cue())
    assert banks.queue(cue())
    authored.apply_blink = lambda values, delta: {**values, "ParamEyeLOpen": .8}
    first = controller.evaluate(.1, .1, mouth_level=.7)
    expected_face = (1 + (.5 - 1) * (1 - math.exp(-.1 / .12))) * .8
    assert first.parameters["ParamEyeLOpen"] == pytest.approx(expected_face)
    assert first.parameters["ParamMouthOpenY"] == pytest.approx(.7 * (1 - math.exp(-1.4)))
    assert authored.current_emotion == "senang"
    assert controller.expressions.current_token is None
    options["enabled"] = "off"
    second = controller.evaluate(.2, .1)
    assert not banks.enabled_snapshot
    assert second.parameters["ParamEyeLOpen"] == .8


@pytest.mark.parametrize("model_idle,bank_motion,enabled", [(False, False, True),
    (True, False, False), (False, True, False), (True, True, False)])
def test_model_idle_and_active_bank_own_posture_while_idle_fades(model_idle, bank_motion, enabled):
    core, authored, controller = configured()
    authored.model_idle_available = model_idle
    authored.banks = SimpleNamespace(update=lambda *a: {"motionActive": bank_motion},
        apply_face=lambda values, *a: values, apply_offsets=lambda values: values,
        apply_reaction=lambda values, *a: values)
    calls = []
    original = authored.idle.update
    def update(delta, **options):
        calls.append((delta, options))
        return original(delta, **options)
    authored.idle.update = update
    controller.evaluate(.1, .1)
    assert calls[0][1]["enabled"] is enabled
    assert calls[0][0] == .1


@pytest.mark.parametrize("seed", [True, -1, 2**32, 1.5, "one"])
def test_deterministic_seed_is_explicit_and_bounded(seed):
    with pytest.raises(ValueError):
        AuthoredAnimation(Core().parameter_catalogue, seed=seed)


def test_authored_faces_prepare_ranges_once_and_preserve_full_fresh_frames(monkeypatch):
    from amika.avatar import face_motion
    original = face_motion.ParameterRange
    constructed = []
    def recorded(*args):
        constructed.append(args)
        return original(*args)
    monkeypatch.setattr(face_motion, "ParameterRange", recorded)
    core, authored, controller = configured()
    assert len(constructed) == len(core.parameter_catalogue)
    count = len(constructed)
    for index in range(1, 5):
        snapshot = controller.evaluate(index / 10, .1, mouth_level=.8)
        assert set(snapshot.parameters) == set(core.parameter_catalogue)
        assert all(bounds.minimum <= snapshot.parameters[name] <= bounds.maximum
            for name, bounds in core.parameter_catalogue.items())
    assert len(constructed) == count
    assert authored.blink.elapsed == authored.breath.elapsed == .4
    assert core.updates == 4


def test_owned_authored_offsets_reuse_prepared_catalogue_during_complete_frame_composition(monkeypatch):
    from amika.avatar import authored_catalogue
    core, authored, controller = configured()
    def forbidden(*args):
        raise AssertionError("Offset frame composition must reuse its prepared catalogue.")
    monkeypatch.setattr(authored_catalogue, "_motion_catalogue", forbidden)
    authored.speech.queue(cue())
    for index in range(1, 5):
        snapshot = controller.evaluate(index / 10, .1, mouth_level=.8)
        assert set(snapshot.parameters) == set(core.parameter_catalogue)
        assert all(bounds.minimum <= snapshot.parameters[name] <= bounds.maximum
            for name, bounds in core.parameter_catalogue.items())
    assert core.updates == authored.evaluations == 4
