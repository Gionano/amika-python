"""Clock, repaint and native ownership fixtures; no selected DLL or devices."""

from contextlib import contextmanager
from dataclasses import replace
import math
import os
from threading import Thread
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from amika.audio.clock import PlaybackClock
from amika.avatar import core_window as implementation
from amika.avatar.core_window import CoreAvatarOverlay, CoreFrameDriver, CoreWindowError
from amika.avatar.emotion_banks import BANK_MAPPING, parse_emotion_bundle
from amika.avatar.native_animation import AnimationController
from amika.avatar.native_core import DrawableSnapshot
from amika.avatar.native_gl import TexturePixels
from amika.avatar.native_motion import ParameterRange
from amika.avatar.playback_events import playback_event


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class CoreModel:
    def __init__(self, events=None):
        self.parameter_catalogue = {"p": ParameterRange(-1, 1, 0)}
        self.parts = (SimpleNamespace(id="part"),)
        self.values = {"p": 0.}
        self.opacities = {"part": 1.}
        self.generation = 0
        self.offscreen_count = 0
        self.events = [] if events is None else events
        self.close_failure = False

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
        self.generation += 1
        self.events.append(("evaluate", self.generation))

    def drawables(self):
        return (DrawableSnapshot(0, "draw", 0, 0, 1, 1., 0,
            ((-1., -1.), (1., -1.), (1., 1.), (-1., 1.)),
            ((0., 0.), (1., 0.), (1., 1.), (0., 1.)), (0, 1, 2, 0, 2, 3), ()),)

    def close(self):
        self.events.append("model-close")
        if self.close_failure:
            raise RuntimeError("fixture close failure")


def driver(times, *, inputs=None, observer=None):
    core = CoreModel()
    iterator = iter(times)
    value = CoreFrameDriver(AnimationController(core), clock=lambda: next(iterator),
        inputs=inputs, observer=observer)
    return core, value


def test_first_frame_evaluates_once_and_plateau_does_not_advance():
    observations = []
    core, value = driver([100, 100, 100.016], observer=lambda *args: observations.append(args))
    first = value.advance()
    assert first.generation == 1
    assert value.advance() is None
    assert value.frame is first
    assert core.generation == value.evaluations == 1
    assert value.advance().generation == 2
    assert observations[0][1:] == (0, 0, 0)
    assert observations[1][1:] == pytest.approx((.016, .016, .016))


def test_stall_uses_bounded_animation_delta_and_preserves_separate_wall_elapsed():
    observations = []
    core, value = driver([100, 101, 105, 105.016],
        observer=lambda *args: observations.append(args))
    for _ in range(4):
        value.advance()
    assert value.animation_time == pytest.approx(.116)
    assert value.wall_time == pytest.approx(5.016)
    assert [args[2] for args in observations] == pytest.approx([0, .05, .05, .016])
    assert core.generation == value.evaluations == 4


@pytest.mark.parametrize("elapsed, expected", [
    (1 / 60, 1 / 60), (.049, .049), (.05, .05), (.051, .05), (300, .05)])
def test_frame_cap_preserves_normal_ticks_and_bounds_stalls(elapsed, expected):
    inputs, observations = [], []
    core, value = driver([0, elapsed, elapsed],
        inputs=lambda *args: inputs.append(args) or {},
        observer=lambda *args: observations.append(args))
    value.advance()
    frame = value.advance()
    assert value.advance() is None
    assert value.frame is frame
    assert inputs == [(0, 0, 0), (expected, expected, elapsed)]
    assert observations[-1][1:] == (expected, expected, elapsed)
    assert value.animation_time == expected and value.wall_time == elapsed
    assert core.generation == value.evaluations == 2


def test_device_clock_plateau_does_not_stop_gui_core_frames():
    core, value = driver([0, .02, .04], inputs=lambda *a: {"speech_time": 0})
    for _ in range(3):
        value.advance()
    assert core.generation == 3
    assert value.animation_time == .04


@pytest.mark.parametrize("bad", [True, -1, math.nan, math.inf, 10**1000, "clock"])
def test_invalid_initial_clock_does_not_evaluate_core(bad):
    core, value = driver([bad])
    with pytest.raises(CoreWindowError):
        value.advance()
    assert core.generation == value.evaluations == 0


def test_backwards_wall_clock_preserves_last_published_frame():
    core, value = driver([100, 99])
    first = value.advance()
    with pytest.raises(CoreWindowError, match="backwards"):
        value.advance()
    assert value.frame is first
    assert core.generation == 1


def test_inputs_failure_retires_driver_without_publishing_or_calling_core():
    def fail(*args):
        raise RuntimeError("fixture input failure")
    core, value = driver([0, 1], inputs=fail)
    with pytest.raises(RuntimeError):
        value.advance()
    assert value.retired and value.frame is None and core.generation == 0
    with pytest.raises(CoreWindowError, match="retired"):
        value.advance()


def test_observer_failure_retires_and_never_publishes_partial_frame():
    def fail(*args):
        raise RuntimeError("fixture framing failure")
    core, value = driver([0, 1], observer=fail)
    with pytest.raises(RuntimeError):
        value.advance()
    assert value.retired and value.frame is None and core.generation == value.evaluations == 1
    with pytest.raises(CoreWindowError, match="retired"):
        value.advance()
    assert core.generation == 1


def test_frame_driver_rejects_other_thread_without_mutation():
    core, value = driver([0])
    failures = []
    def run():
        try:
            value.advance()
        except CoreWindowError as error:
            failures.append(error)
    thread = Thread(target=run)
    thread.start()
    thread.join(1)
    assert len(failures) == 1 and core.generation == 0
    assert value.advance().generation == 1


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(["amika-core-window-tests"])


@pytest.fixture
def window(app, monkeypatch, tmp_path):
    events = []
    @contextmanager
    def core_pin(*args):
        events.append("core-pin")
        try:
            yield None
        finally:
            events.append("core-unpin")
    @contextmanager
    def shader_pin(*args):
        events.append("shader-pin")
        try:
            yield {}
        finally:
            events.append("shader-unpin")
    monkeypatch.setattr(implementation, "pin_admitted_core", core_pin)
    monkeypatch.setattr(implementation, "pin_shaders", shader_pin)
    metadata = {"FileReferences": {"Moc": "asset-0000.moc3", "Textures": ["asset-0001.png"]}}
    assets = SimpleNamespace(metadata=metadata, moc=b"MOC3fixture",
        textures=(TexturePixels(1, 1, b"\xff\xff\xff\xff"),), animation_documents={})
    monkeypatch.setattr(implementation, "read_core_assets", lambda lease: assets)
    model = CoreModel(events)
    def load(path):
        events.append("load-dll")
        return SimpleNamespace(version=0x06000001, create_model=lambda moc: model)
    monkeypatch.setattr(implementation, "NativeCore", SimpleNamespace(from_dll=load))
    context = SimpleNamespace(isValid=lambda: True,
        aboutToBeDestroyed=SimpleNamespace(connect=lambda callback: None))
    gl_names = ("glBindFramebuffer", "glViewport", "glClearColor", "glClear")
    for name in gl_names:
        monkeypatch.setattr(implementation.GL, name, lambda *args: None)
    monkeypatch.setattr(implementation.GL, "glGetError", lambda: 0)
    class Renderer:
        def __init__(self, *args, **kwargs):
            self.close_success = True
            self.drawn = []
            events.append("renderer-create")
        def draw(self, drawables, *args, **kwargs):
            self.drawn.append(tuple(drawables))
            events.append("draw")
        def close(self):
            events.append("renderer-close")
            return self.close_success
    monkeypatch.setattr(implementation, "NativeGLRenderer", Renderer)
    lease = SimpleNamespace(descriptor=SimpleNamespace(), body_parameters=())
    value = CoreAvatarOverlay(lease, dll=tmp_path / "core.dll", sha256="a"*64,
        shaders=tmp_path, capture_exclusion=False)
    monkeypatch.setattr(value, "context", lambda: context)
    monkeypatch.setattr(value, "makeCurrent", lambda: events.append("make-current"))
    monkeypatch.setattr(value, "doneCurrent", lambda: events.append("done-current"))
    monkeypatch.setattr(value, "update", lambda: events.append("request-repaint"))
    monkeypatch.setattr(implementation.QOpenGLContext, "currentContext", lambda: context)
    yield SimpleNamespace(window=value, model=model, context=context, events=events)
    value._timer.stop()
    model.close_failure = False
    if value.renderer is not None:
        value.renderer.close_success = True
    context.isValid = lambda: True
    value.close()


def test_constructor_pins_assets_without_allocating_native_model(window):
    assert window.events == ["core-pin", "shader-pin"]
    assert window.window.model is None
    assert not window.window._owns_sdk


def test_initialize_owns_model_and_paint_reuses_one_evaluated_snapshot(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    assert value.render_error is None
    assert value._owns_sdk and window.model.generation == 2
    for _ in range(3):
        value.paintGL()
    assert value.frame_count == 3
    assert window.model.generation == 2 and value._driver.evaluations == 1
    assert len(value.renderer.drawn) == 3
    assert all(drawables is not None for drawables in value.renderer.drawn)
    report = value.report()
    assert report["renderer_backend"] == "native-core"
    assert report["core_version"] == 0x06000001
    assert report["authored_evaluations"] == 1
    assert report["unique_rendered_frames"] == 1
    assert report["unique_rendered_fps"] == 0
    assert report["rest_pose_evaluations"] == 1
    assert report["samples"][0]["frame"] == 2
    assert not report["full_animation_parity"] and not report["device_playback_coupled"]


def test_resize_does_not_advance_animation_or_core(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    value.resizeGL(800, 600)
    assert window.model.generation == 2


@pytest.mark.parametrize("profile", ["witch", "standard"])
def test_buffered_snapshot_opt_in_follows_neutral_setup_for_witch(window, monkeypatch, profile):
    value, model = window.window, window.model
    value._framing_options = {"profile": profile}
    original = model.drawables
    calls = []
    def buffered_drawables():
        assert value._rest_evaluations > 0
        calls.append(model.generation)
        return original()
    monkeypatch.setattr(model, "buffered_drawables", buffered_drawables, raising=False)
    value.initializeGL()
    value._timer.stop()
    assert value.render_error is None
    assert len(calls) == (1 if profile == "witch" else 0)


def test_unique_fps_includes_stalls_and_freezes_when_rendering_stops(window, monkeypatch):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    stamp = [10.]
    monkeypatch.setattr("amika.avatar.core_window.time.perf_counter", lambda: stamp[0])
    value.paintGL()
    value._driver.clock = lambda: value._driver._previous + .016
    value._tick()
    stamp[0] += .016
    value.paintGL()
    assert value.report()["unique_rendered_fps"] == pytest.approx(62.5)
    stamp[0] = 11.
    value.paintGL()
    report = value.report()
    assert report["unique_rendered_frames"] == 2
    assert report["render_elapsed_seconds"] == 1.
    assert report["unique_rendered_fps"] == 1.
    assert value.native_dispose()
    stamp[0] = 20.
    assert value.report()["render_elapsed_seconds"] == 1.
    assert value.report()["unique_rendered_fps"] == 1.


def test_coalesced_qt_updates_do_not_evaluate_unpresented_frames(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    value.paintGL()
    value._driver.clock = lambda: value._driver._previous + .016
    before = value._driver.evaluations
    for _ in range(3):
        value._tick()
    assert value._driver.evaluations == before + 1
    value.paintGL()
    value._tick()
    assert value._driver.evaluations == before + 2


def test_clean_disposal_closes_gl_then_core_then_asset_pins(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    assert value.native_dispose()
    assert not value._owns_sdk and value.renderer_reference_clear
    assert value.model is None and value.renderer is None
    assert value.report()["authored_evaluations"] == 1
    selected = [event for event in window.events if isinstance(event, str) and
        event in {"renderer-close", "model-close", "shader-unpin", "core-unpin"}]
    assert selected == ["renderer-close", "model-close", "shader-unpin", "core-unpin"]


def test_unavailable_context_retains_native_model_and_all_pins(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    window.context.isValid = lambda: False
    assert not value.native_dispose()
    assert value._owns_sdk and value.model is window.model
    assert value.renderer is not None
    assert "model-close" not in window.events and "core-unpin" not in window.events


def test_failed_gl_cleanup_retains_core_and_pins_for_owned_retry(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    value.renderer.close_success = False
    assert not value.native_dispose()
    assert value._owns_sdk and value.model is window.model
    assert "model-close" not in window.events and "core-unpin" not in window.events


def test_model_disposal_failure_keeps_pin_ownership_even_after_gl_closed(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    window.model.close_failure = True
    assert not value.native_dispose()
    assert value._owns_sdk and value.model is window.model
    assert value.renderer is None and "core-unpin" not in window.events


def test_unsupported_offscreen_model_fails_before_gl_creation_but_remains_owned(window):
    window.model.offscreen_count = 1
    window.window.initializeGL()
    assert window.window.render_error == "CoreWindowError"
    assert window.window._owns_sdk and window.window.model is window.model
    assert "renderer-create" not in window.events
    assert window.window.native_dispose()


def test_unknown_expression_rejection_keeps_the_last_evaluated_frame(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    frame = value._driver.frame
    with pytest.raises(ValueError):
        value.set_expression("absent")
    assert value._driver.frame is frame and window.model.generation == 2


def test_context_teardown_closes_owned_resources_and_reports_context_loss(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    signals = []
    value.failed.connect(signals.append)
    value._context_about_to_destroy()
    assert value.render_error == "context_lost" and not value._owns_sdk
    assert signals == ["context_lost"]
    assert value.report()["authored_evaluations"] == 1


def test_valid_expression_queues_without_evaluating_until_the_next_tick(window):
    value = window.window
    value._assets.metadata["FileReferences"]["Expressions"] = [
        {"Name": "fixture", "File": "fixture.exp3.json"}]
    value._assets.animation_documents["fixture.exp3.json"] = {"Type": "Live2D Expression",
        "FadeInTime": 0, "Parameters": [{"Id": "p", "Value": .5, "Blend": "Overwrite"}]}
    value.initializeGL()
    value._timer.stop()
    assert value.expression_names() == ("fixture",)
    value.set_expression("fixture")
    assert window.model.generation == 2
    assert value.report()["expression_state"] == {}
    value._driver.clock = lambda: value._driver._previous + .02
    value._tick()
    assert window.model.generation == 3
    assert value._driver.frame.parameters["p"] == pytest.approx(.5)
    assert value.report()["expression_state"]["presented"] is False
    value.paintGL()
    report = value.report()
    assert report["expression_state"] == {"name": "fixture", "controller_owned": True,
        "evaluated_generation": 3, "presented": True, "authored_evaluations": 2,
        "elapsed_seconds": pytest.approx(.02), "fade_in_seconds": 0., "parameter_count": 1,
        "skipped_parameter_count": 0, "parameter_sample": {"p": .5}}
    report["expression_state"]["parameter_sample"]["p"] = 0
    report["native_framing"]["rest_bounds"]["minX"] = -999
    before = value._driver.evaluations
    assert value.report()["expression_state"]["parameter_sample"]["p"] == .5
    assert value.report()["native_framing"]["rest_bounds"]["minX"] != -999
    assert value._driver.evaluations == before and window.model.generation == 3


@pytest.mark.parametrize("selection", [None, "neutral", "netral"])
def test_neutral_command_clears_current_and_outgoing_without_starting_declared_asset(window, selection):
    value = window.window
    value._assets.metadata["FileReferences"]["Expressions"] = [
        {"Name": name, "File": name + ".exp3.json"} for name in ("first", "second", "neutral")]
    for name, parameter in (("first", .5), ("second", .8), ("neutral", -.75)):
        value._assets.animation_documents[name + ".exp3.json"] = {
            "Type": "Live2D Expression", "FadeInTime": 0, "FadeOutTime": 10,
            "Parameters": [{"Id": "p", "Value": parameter, "Blend": "Overwrite"}]}
    value.initializeGL()
    value._timer.stop()
    value._driver.clock = lambda: value._driver._previous + .02
    value.set_expression("first")
    value._tick()
    value.paintGL()
    value.set_expression("second")
    controller = value._animation.controller.expressions
    token = controller.current_token
    assert not controller.is_clear and len(controller._entries) == 2
    before = value._driver.frame, window.model.generation, value._driver.evaluations
    playback, framing, motions = value._playback, value._framing, value._animation.controller.motions
    clock_state = dict(playback.clock.__dict__)
    value.set_expression(selection)
    assert controller.is_clear and controller.current_token is None
    assert not controller.cancel(token, value._driver.animation_time)
    assert (value._driver.frame, window.model.generation, value._driver.evaluations) == before
    assert value.expression_names() == ("first", "second", "neutral")
    assert (value._playback, value._framing, value._animation.controller.motions) == (playback, framing, motions)
    assert playback.clock.__dict__ == clock_state
    assert value.report()["expression_state"] == {}
    value._tick()
    assert value._driver.frame.parameters["p"] == 0
    state = value.report()["expression_state"]
    assert state["name"] == "neutral" and state["cleared"] and not state["controller_owned"]
    assert not state["presented"] and state["evaluated_generation"] > before[1]
    assert state["parameter_count"] == state["skipped_parameter_count"] == 0
    assert state["parameter_sample"] == {} and state["fade_in_seconds"] == 0
    value.paintGL()
    assert value.report()["expression_state"]["presented"] is True


def test_neutral_without_an_asset_is_idempotent_and_keeps_current_base(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    frame = value._driver.frame
    for selection in (None, "netral", "neutral"):
        value.set_expression(selection)
        assert value._animation.controller.expressions.is_clear
        assert value._driver.frame is frame
    value._driver.clock = lambda: value._driver._previous + .02
    value._tick()
    assert value._driver.frame.parameters == frame.parameters
    assert value.report()["expression_state"]["cleared"]


@pytest.mark.parametrize("selection", [True, {}, [], "", "bad\0name", "\ud800", "x" * 257])
def test_invalid_expression_command_cannot_clear_an_owned_expression(window, selection):
    value = window.window
    value._assets.metadata["FileReferences"]["Expressions"] = [{"Name": "fixture", "File": "fixture.exp3.json"}]
    value._assets.animation_documents["fixture.exp3.json"] = {
        "Parameters": [{"Id": "p", "Value": .5, "Blend": "Overwrite"}]}
    value.initializeGL()
    value._timer.stop()
    value.set_expression("fixture")
    controller = value._animation.controller.expressions
    before = controller.current_token, value._driver.frame, window.model.generation
    with pytest.raises(ValueError):
        value.set_expression(selection)
    assert (controller.current_token, value._driver.frame, window.model.generation) == before
    assert not value._expression_clearing


def test_expression_report_preserves_lost_controller_ownership_and_bounds_samples(window):
    value, model = window.window, window.model
    entries = []
    for number in range(40):
        identity = f"fixture-{number}"
        model.parameter_catalogue[identity] = ParameterRange(-1, 1, 0)
        model.values[identity] = 0.
        entries.append({"Id": identity, "Value": .5, "Blend": "Overwrite"})
    value._assets.metadata["FileReferences"]["Expressions"] = [
        {"Name": "fixture", "File": "fixture.exp3.json"}]
    value._assets.animation_documents["fixture.exp3.json"] = {"Type": "Live2D Expression",
        "FadeInTime": 0, "Parameters": entries}
    value.initializeGL()
    value._timer.stop()
    value.set_expression("fixture")
    value._animation.controller.expressions.stop(value._driver.animation_time)
    value._driver.clock = lambda: value._driver._previous + .02
    value._tick()
    evidence = value.report()["expression_state"]
    assert evidence["name"] == "fixture" and evidence["controller_owned"] is False
    assert evidence["parameter_count"] == 40 and len(evidence["parameter_sample"]) == 32
    assert set(evidence["parameter_sample"].values()) == {0.}


def test_valid_framing_change_does_not_capture_stale_geometry_on_repaint(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    bounds = dict(value._framing._rest_bounds)
    value.configure_overlay(show_wings=False, body_mode="half", config={"offsetX": .1})
    assert window.model.generation == 2
    assert ("without-wings", "half") in bounds
    value.paintGL()
    assert window.model.generation == 2
    assert value._framing._rest_bounds == bounds
    value._driver.clock = lambda: value._driver._previous + .02
    value._tick()
    assert value._framing._rest_bounds == bounds


def fixture_bank():
    expression = {"id": "neutral", "file": "expressions/neutral.exp3.json", "weight": 1}
    config = {"version": 1, "banks": {name: {"expressions": [expression], "motions": []}
        for name in dict.fromkeys(BANK_MAPPING.values())}}
    config["banks"]["__idle__"] = {"expressions": [], "motions": []}
    effects = {"version": 1, "effects": {"happy": {"file": "effects/happy.svg"}}}
    documents = {expression["file"]: {"Type": "Live2D Expression", "Parameters": [
        {"Id": "p", "Value": .5, "Blend": "Overwrite"}]}}
    return parse_emotion_bundle(config, effects, documents)


def test_consumed_playback_drives_admitted_bank_comics_and_paint_reuses_state(window, monkeypatch):
    from amika.avatar import native_comics
    events = window.events
    class SvgRenderer:
        def isValid(self):
            return True
        def render(self, painter, rect):
            events.append("svg-paint")
    class Painter:
        def __init__(self, owner):
            pass
        def isActive(self):
            return True
        def save(self):
            pass
        def restore(self):
            pass
        def setOpacity(self, opacity):
            assert opacity > 0
        def end(self):
            events.append("painter-end")
    original = native_comics.NativeComics
    monkeypatch.setattr(native_comics, "NativeComics", lambda *args, **kwargs:
        original(*args, **kwargs, renderer_factory=lambda data: SvgRenderer()))
    monkeypatch.setattr(implementation, "QPainter", Painter)
    value = window.window
    value._bank_bundle = fixture_bank()
    value._symbol_sources = {"happy": b'<svg width="128" height="128"><circle r="2"/></svg>'}
    value._frame_clock = lambda: 5.
    window.model.parameter_catalogue["ParamMouthOpenY"] = ParameterRange(0, 1, 0)
    window.model.values["ParamMouthOpenY"] = 0
    value.initializeGL()
    value._timer.stop()
    assert value.render_error is None
    banks = value._animation.controller.authored.banks
    assert banks.parameters == window.model.parameter_catalogue
    assert value.report()["bank_comic_options"] == "defaults"
    assert value._comic_events == 0

    clock = PlaybackClock()
    token = clock.begin("turn", "speech", "segment", sample_rate=1000, voice_frames=1000)
    cue = {"emotion": "senang", "rhythm": {"step": .02, "envelope": [.8] * 50,
        "events": [{"time": .1, "kind": "onset", "strength": .8}]}}
    begin = playback_event("begin", clock, token, model_session=1, sequence=1, cue=cue)
    assert value.handle_playback_event(begin)
    value._driver.clock = lambda: value._driver._previous + .02
    value._tick()
    assert value._comic_events == 0
    value.paintGL()

    clock.advance(token, 100)
    event = playback_event("position", clock, token, model_session=1, sequence=2)
    assert value.handle_playback_event(event, wall_time=value._driver.wall_time)
    assert not value.handle_playback_event(event, wall_time=value._driver.wall_time)
    value._tick()
    assert value.render_error is None
    assert value._comic_events == 1
    assert value._comic_frame.symbol == "happy" and value._comic_frame.alpha > 0
    assert value._driver.frame.parameters["p"] > 0
    assert value._driver.frame.parameters["ParamMouthOpenY"] > 0
    consumed = value._playback.clock.processed_frames
    frame = value._driver.frame
    comic_frame = value._comic_frame
    for _ in range(3):
        value.paintGL()
    assert value._driver.frame is frame and value._comic_frame is comic_frame
    assert window.model.generation == 4 and value._playback.clock.processed_frames == consumed
    report = value.report()
    assert events.count("svg-paint") == 3 and report["playback_event_count"] == 2
    assert not report["device_playback_coupled"]
    comics = value._comics
    assert value.native_dispose()
    assert comics._disposed and value.report()["authored_evaluations"] == 3


def test_frame_stall_keeps_consumed_pcm_owned_until_external_drain(window):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    value.paintGL()
    clock = PlaybackClock()
    token = clock.begin("turn", "speech", "segment", sample_rate=1000,
        voice_frames=1000, pause_after_ms=200)
    cue = {"emotion": "senang", "rhythm": {"step": .02, "envelope": [.8] * 50}}
    assert value.handle_playback_event(playback_event("begin", clock, token,
        model_session=1, sequence=1, cue=cue), wall_time=value._driver.wall_time)
    clock.advance(token, 100)
    clock.generation_ended(token)
    assert value.handle_playback_event(playback_event("position", clock, token,
        model_session=1, sequence=2), wall_time=value._driver.wall_time)
    samples = []
    original_sample = value._playback.sample

    def sample(*, wall_time):
        samples.append(wall_time)
        return original_sample(wall_time=wall_time)

    value._playback.sample = sample
    wall, animation = value._driver.wall_time, value._driver.animation_time
    for elapsed in (1, 4, .016):
        value._driver.clock = lambda: value._driver._previous + elapsed
        value._tick()
        value.paintGL()
        assert value.render_error is None
        wall += elapsed
        animation += min(.05, elapsed)
        assert samples[-1] == pytest.approx(wall)
        assert value._driver.animation_time == pytest.approx(animation)
        assert value._playback.clock.processed_frames == clock.processed_frames == 100
        assert value._playback.clock.current(token) and clock.current(token)
        assert value.report()["playback_sample"]["voice_position"] == pytest.approx(.1)
        assert value.report()["playback_sample"]["speaking"]
        assert clock.acknowledge(token) is None

    clock.advance(token, 1200)
    assert value.handle_playback_event(playback_event("position", clock, token,
        model_session=1, sequence=3), wall_time=value._driver.wall_time)
    value._tick()
    value.paintGL()
    assert value.render_error is None
    assert value.report()["playback_sample"]["voice_position"] == 1
    assert not value.report()["playback_sample"]["speaking"]
    assert value._playback.clock.current(token) and clock.acknowledge(token) is None
    assert clock.advance(token, 1200, drained=True)
    assert clock.acknowledge(token).played
    assert value.native_dispose()


def test_report_caches_fixture_playback_without_establishing_physical_device_coupling(
        window, monkeypatch):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    clock = PlaybackClock()
    token = clock.begin("turn", "speech", "segment", sample_rate=1000, voice_frames=1000)
    cue = {"emotion": "senang", "rhythm": {"step": .02, "envelope": [.8] * 50}}
    begin = playback_event("begin", clock, token, model_session=1, sequence=1, cue=cue)
    assert value.handle_playback_event(begin, wall_time=value._driver.wall_time)
    clock.advance(token, 100)
    progress = playback_event("position", clock, token, model_session=1, sequence=2)
    assert value.handle_playback_event(progress, wall_time=value._driver.wall_time)
    value._driver.clock = lambda: value._driver._previous + .02
    value._tick()
    before = value._driver.evaluations
    def unavailable_sample(**kwargs):
        raise AssertionError("Reporting must reuse the last sampled frame input.")
    monkeypatch.setattr(value._playback, "sample", unavailable_sample)
    report = value.report()
    assert report["playback_event_count"] == 2
    assert not report["device_playback_coupled"]
    assert report["playback_sample"] == {"speaking": True,
        "voice_position": pytest.approx(.1), "mouth_level": pytest.approx(.8)}
    report["playback_sample"]["mouth_level"] = 0
    assert value.report()["playback_sample"]["mouth_level"] == pytest.approx(.8)
    assert value._driver.evaluations == before and clock.processed_frames == 100
    assert value.native_dispose()
    final = value.report()
    assert final["playback_event_count"] == 2 and not final["device_playback_coupled"]
    assert final["playback_sample"] == {"speaking": False,
        "voice_position": pytest.approx(.1), "mouth_level": 0.}


def test_neutral_presets_preserve_base_and_remain_stable_during_first_speech_toggle(
        window, monkeypatch):
    value, model = window.window, window.model
    model.parameter_catalogue["Param41"] = ParameterRange(0, 1, .25)
    model.values["Param41"] = .25
    model.parts = tuple(SimpleNamespace(id=name) for name in ("part", "Part29", "Part30", "Part74"))
    model.opacities = {"part": 1., "Part29": .8, "Part30": .9, "Part74": .7}
    base_parameters, base_parts = dict(model.values), dict(model.opacities)
    value._framing_options = {"profile": "witch", "show_wings": False, "body_mode": "half"}
    value._assets.metadata["FileReferences"]["Expressions"] = [
        {"Name": "翅膀", "File": "wing.exp3.json"},
        {"Name": "speech-pose", "File": "speech.exp3.json"}]
    value._assets.animation_documents.update({
        "wing.exp3.json": {"Type": "Live2D Expression", "Parameters": [
            {"Id": "Param41", "Value": 0, "Blend": "Overwrite"}]},
        "speech.exp3.json": {"Type": "Live2D Expression", "FadeInTime": 0,
            "Parameters": [{"Id": "p", "Value": .5, "Blend": "Overwrite"}]}})
    original_drawables, original_update = model.drawables, model.update
    evaluated = []
    def drawables():
        width = 1.234567 if model.values["Param41"] < .5 else .734567
        bottom = -.823456 if model.opacities["Part29"] > 0 else -.123456
        shift = model.values["p"] * 4
        vertices = ((-width + shift, bottom), (width + shift, bottom),
            (width + shift, .987654), (-width + shift, .987654))
        return (replace(original_drawables()[0], vertices=vertices),)
    def update():
        evaluated.append((dict(model.values), dict(model.opacities)))
        original_update()
    monkeypatch.setattr(model, "drawables", drawables)
    monkeypatch.setattr(model, "update", update)
    value.initializeGL()
    value._timer.stop()
    assert value.render_error is None
    assert value._rest_evaluations == 4 and value._driver.evaluations == 1
    assert value._animation.controller._saved_parameters == base_parameters
    assert value._animation.controller._saved_parts == base_parts
    assert all(parameters["p"] == base_parameters["p"] for parameters, _ in evaluated[:4])
    assert [parameters["Param41"] for parameters, _ in evaluated[:4]] == [0, 1, 0, 1]
    assert [parts["Part29"] for _, parts in evaluated[:4]] == [.8, .8, 0, 0]
    framing = value._framing
    assert not framing.show_wings and framing.body_mode == "half"
    rest = dict(framing._rest_bounds)
    speech = dict(framing.speech_bounds)
    assert set(rest) == {(preset, mode) for preset in ("with-wings", "without-wings")
        for mode in ("full", "half")}
    assert rest["with-wings", "full"]["maxX"] == 1.2346
    assert speech["maxX"] == 1.234567 and speech["minY"] == -.823456

    clock = PlaybackClock()
    token = clock.begin("turn", "speech", "segment", sample_rate=1000, voice_frames=1000)
    cue = {"emotion": "senang", "rhythm": {"step": .02, "envelope": [.8] * 50}}
    assert value.handle_playback_event(playback_event("begin", clock, token,
        model_session=1, sequence=1, cue=cue), wall_time=value._driver.wall_time)
    clock.advance(token, 100)
    assert value.handle_playback_event(playback_event("position", clock, token,
        model_session=1, sequence=2), wall_time=value._driver.wall_time)
    value._driver.clock = lambda: value._driver._previous + .02
    value._tick()
    value.set_expression("speech-pose")
    value.paintGL()
    value._tick()
    assert value._playback_sample["speaking"]
    assert value._driver.frame.parameters["p"] == .5
    before = model.generation
    value.configure_overlay(show_wings=True, body_mode="full")
    value.resizeGL(300, 500)
    value.paintGL()
    assert model.generation == before
    value._tick()
    assert model.generation == before + 1
    assert framing._rest_bounds == rest and framing.speech_bounds == speech
    assert value._rest_evaluations == 4


def test_failed_neutral_setup_restores_base_and_never_starts_authored_clock(window, monkeypatch):
    value, model = window.window, window.model
    base = dict(model.values)
    ready = []
    value.ready.connect(lambda: ready.append(True))
    def update():
        model.values["p"] = .75
        raise RuntimeError("fixture neutral setup failure")
    monkeypatch.setattr(model, "update", update)
    value.initializeGL()
    assert not ready and value._driver is None and value._rest_evaluations == 0
    assert value._animation.controller.authored.evaluations == 0
    assert model.values == base and value._owns_sdk
    assert value.render_error == "RuntimeError" and "renderer-create" not in window.events
    assert "model-close" not in window.events and "core-unpin" not in window.events
    assert value.native_dispose()
