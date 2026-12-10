"""Cross-component source equations on explicit copied Core/device fixtures."""

import math
import struct
from types import SimpleNamespace

import pytest

from amika.audio.clock import PlaybackClock
from amika.avatar.authored_animation import AuthoredAnimation
from amika.avatar.native_animation import AnimationController
from amika.avatar.native_expression import parse_expression
from amika.avatar.native_framing import NativeFraming
from amika.avatar.native_motion import ParameterRange
from amika.avatar.native_physics import parse_physics
from amika.avatar.playback_events import PlaybackEventMirror, playback_event
from amika.avatar.playback_motion import PlaybackMotionBridge
from amika.avatar.speech_motion import baseline_pose
from test_avatar_authored_animation import Core, bank_fixture, cue
from test_avatar_native_physics import document as physics_document


def rest_frame():
    return SimpleNamespace(drawables=(SimpleNamespace(
        id="rest", vertices=((-1., -2.), (3., 4.)), opacity=1., dynamic_flags=1),))


def float32(value):
    return struct.unpack("<f", struct.pack("<f", value))[0]


def test_held_consumed_voice_freezes_unsettled_speech_and_bank_but_not_gui_body():
    core = Core()
    core.parameter_catalogue["ParamBreath"] = ParameterRange(0, 1, 0)
    core.values["ParamBreath"] = 0
    banks = bank_fixture(core.parameter_catalogue, {"enabled": "on"})
    authored = AuthoredAnimation(core.parameter_catalogue, banks=banks, seed=29,
        physics_body_ids=("ParamBodyAngleX",), physics_output_ids=("ParamBodyAngleX",))
    controller = AnimationController(core, authored=authored)
    framing = NativeFraming(core.parameter_catalogue, profile="witch")
    framing.capture_rest_bounds(rest_frame())
    clock = PlaybackClock()
    token = clock.begin("turn", "speech", "segment", sample_rate=1000, voice_frames=1000,
        pause_before_ms=200, pause_after_ms=200)
    bridge = PlaybackMotionBridge(authored.speech, banks)
    assert bridge.begin(clock, token, {"emotion": "senang", "rhythm": cue()["rhythm"]},
        model_session=1, wall_time=0)
    clock.advance(token, 600)
    sample = bridge.sample(clock, token, model_session=1, wall_time=.1)
    assert sample.voice_position == .4 and sample.speaking
    first = controller.evaluate(.1, .1, speech_time=sample.time)
    assert first.speech_time == sample.time == .4
    first_bank_clock = banks.clock
    first_bank_face, first_bank_offsets = dict(banks.face), dict(banks.offsets)
    first_body_offsets = dict(authored.body.offsets)
    projection = framing.matrix(first, 420, 620)
    assert first.authored_pose.speech["active"]
    assert any(abs(first.authored_pose.speech[key]) > 0 for key in baseline_pose())

    # SpeechMotion.js freezes integration even before the current target settles.
    # BodyMotion.js and Cubism breath still receive each GUI frame's delta.
    for index in range(2, 12):
        sample = bridge.sample(clock, token, model_session=1, wall_time=index / 10)
        current = controller.evaluate(index / 10, .1, speech_time=sample.time)
        assert current.speech_time == first.speech_time
        assert sample.time == .4 and sample.voice_position == .4 and sample.speaking
        assert current.authored_pose.speech == first.authored_pose.speech
        assert banks.clock == first_bank_clock
        assert banks.face == first_bank_face and banks.offsets == first_bank_offsets
        assert framing.matrix(current, 420, 620) == projection

    assert core.updates == authored.evaluations == 11
    assert authored.breath.elapsed == pytest.approx(1.1)
    assert current.parameters["ParamBreath"] != first.parameters["ParamBreath"]
    assert authored.body.offsets != first_body_offsets
    assert current.parameters["ParamBodyAngleX"] != first.parameters["ParamBodyAngleX"]
    assert clock.processed_frames == 600
    assert clock.acknowledge(token) is None

    # Independent reference fit: stable rest extents plus .016/.022/.010 margins.
    aspect = 420 / 620
    scale_y = min(1.84 / 6.032, 1.84 / 4.032 * aspect)
    expected = tuple(float32(value) for value in (
        scale_y / aspect, 0, 0, 0, 0, scale_y, 0, 0, 0, 0, 1, 0,
        -scale_y / aspect, -scale_y * 1.006, 0, 1))
    assert projection == expected


def test_streamed_speech_drives_core_torso_through_physics_and_releases_on_mute():
    body = "ParamBodyAngleX"

    def replay(level):
        core = Core()
        definition = physics_document(weight=35)
        setting = definition["PhysicsSettings"][0]
        setting["Input"][0]["Source"]["Id"] = "ParamAngleX"
        setting["Output"][0]["Destination"]["Id"] = body
        physics = parse_physics(definition, core.parameter_catalogue)
        authored = AuthoredAnimation(core.parameter_catalogue, seed=29,
            physics_body_ids=(body,), physics_output_ids=(body,))
        controller = AnimationController(core, authored=authored, physics=physics)
        mirror = PlaybackEventMirror(authored.speech)
        clock = PlaybackClock()
        token = clock.begin("turn", "speech", "stream", sample_rate=1000,
            voice_frames=120, pause_before_ms=50, progressive=True)
        sequence, wall = 0, 0.

        def send(operation, **fields):
            nonlocal sequence
            sequence += 1
            event = playback_event(operation, clock, token, model_session=1,
                sequence=sequence, progressive=True, **fields)
            assert mirror.handle(event, wall_time=wall)

        def render():
            nonlocal wall
            wall += .02
            sample = mirror.sample(wall_time=wall)
            return controller.evaluate(wall, .02, speech_time=sample.time,
                mouth_level=sample.mouth_level, speaking=sample.speaking)

        send("begin", cue={"emotion": "senang"})
        clock.advance(token, 20)
        send("position", mouth_level=0.)
        assert not render().authored_pose.speech["active"]

        frames = []
        for consumed in range(20, 2401, 20):
            if consumed > clock.voice_frames:
                assert clock.grow(token, clock.voice_frames + 120)
            clock.advance(token, clock.before_frames + consumed)
            send("position", mouth_level=level)
            frames.append(render())

        held = frames[-1]
        for _ in range(5):
            current = render()
            assert current.speech_time == held.speech_time
            assert current.authored_pose.speech == held.authored_pose.speech

        assert clock.grow(token, 2520)
        clock.advance(token, clock.before_frames + 2440)
        send("position", mouth_level=level)
        assert render().speech_time > held.speech_time
        send("finish", result=clock.invalidate("mute", muted=True))
        released = render()
        assert not released.authored_pose.speech["active"]
        assert mirror.identity is None
        for _ in range(60):
            released = render()
        assert controller.physics.step_count > 0
        assert released.parameters["ParamMouthOpenY"] < .001
        return frames, released.parameters[body]

    voiced, voiced_rest = replay(.8)
    quiet, quiet_rest = replay(0.)
    assert max(frame.parameters["ParamMouthOpenY"] for frame in voiced) > .5
    assert any(frame.authored_pose.speech["gesture"] for frame in voiced)
    assert all(frame.authored_pose.speech["gesture"] is None for frame in quiet)
    assert max(abs(talking.parameters[body] - silent.parameters[body])
        for talking, silent in zip(voiced, quiet, strict=True)) > 1
    assert voiced_rest == pytest.approx(quiet_rest, abs=.1)


def test_expression_and_bank_head_enter_physics_on_opposite_sides_of_torso_follow():
    core = Core()
    core.parameter_catalogue["ParamAngleX"] = ParameterRange(-30, 30, 6)
    core.parameter_catalogue["ParamBodyAngleX"] = ParameterRange(-30, 30, 2)
    core.values = {name: bounds.default for name, bounds in core.parameter_catalogue.items()}
    banks = bank_fixture(core.parameter_catalogue, {"enabled": "on"})
    authored = AuthoredAnimation(core.parameter_catalogue, banks=banks, seed=29,
        physics_body_ids=("ParamBodyAngleX",), physics_output_ids=("ParamBodyAngleX",))
    speech = {**baseline_pose(), "headX": 1.5, "bodyX": .2,
        "active": True, "emotion": "senang", "cue": None, "energy": .8}
    authored.speech.update = lambda time, delta: speech
    authored.idle.update = lambda delta, **options: {"headX": .5, "bodyX": .1}
    authored.tracking.sample = lambda delta, speaking: {}
    authored.apply_blink = lambda values, delta: {**values, "ParamEyeLOpen": .8}
    assert banks.queue(cue())
    controller = AnimationController(core, authored=authored)
    # Admit the enabled bank before the user selects an explicit expression.
    controller.evaluate(0, 0, speech_time=0)
    expression = parse_expression({"FadeInTime": 0, "Parameters": [
        {"Id": "ParamAngleX", "Value": 3, "Blend": "Add"},
        {"Id": "ParamBodyAngleX", "Value": 4, "Blend": "Overwrite"},
        {"Id": "ParamEyeLOpen", "Value": .5, "Blend": "Multiply"},
        {"Id": "ParamMouthOpenY", "Value": .9, "Blend": "Overwrite"},
    ]}, controller.parameters)
    token = controller.expressions.start(expression, 0)
    physics_inputs = []

    def physics(values, delta):
        physics_inputs.append(dict(values))
        assert delta == .1
        return values

    controller.physics = SimpleNamespace(evaluate=physics)
    current = controller.evaluate(.1, .1, speech_time=.1, mouth_level=.7)
    assert controller.expressions.current_token == token
    assert core.updates == 2 and len(physics_inputs) == 1

    # live2dCompanion.js adds breath and head pose before torso follow; the bank
    # offset arrives afterwards and therefore cannot feed head/default follow.
    breath_head = 2.8 * math.sin(.1 * 2 * math.pi / 6.5345)
    bank_alpha = 1 - math.exp(-.1 / .12)
    body_alpha = 1 - math.exp(-.1 / .18)
    expected_head = 6 + 3 + breath_head + 1.5 + .5 + (5 - 6) * .35 * bank_alpha
    expected_body = 4 + ((3 + breath_head + 1.5 + .5) / 3 + .2 * 5) * body_alpha + .1 * 5
    expected_eye = (1 + (.5 - 1) * bank_alpha) * .8
    expected_mouth = .7 * (1 - math.exp(-1.4))
    for name, expected in (("ParamAngleX", expected_head),
            ("ParamBodyAngleX", expected_body), ("ParamEyeLOpen", expected_eye),
            ("ParamMouthOpenY", expected_mouth)):
        assert physics_inputs[0][name] == pytest.approx(expected)
        assert current.parameters[name] == pytest.approx(expected)

    assert controller._saved_parameters["ParamAngleX"] == 6
    assert controller._saved_parameters["ParamBodyAngleX"] == 2
