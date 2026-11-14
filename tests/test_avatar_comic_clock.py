"""Shared speech/comic clock regressions using mocked Core, GL and passive SVGs."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from amika.avatar import core_window as implementation
from amika.avatar.native_comics import NativeComics, project_head_anchor
from test_avatar_core_window import app as app, window as window


SVG = b'<svg width="128" height="128"><circle cx="64" cy="64" r="32"/></svg>'


@pytest.fixture
def comic_window(window, monkeypatch):
    value = window.window
    value.initializeGL()
    value._timer.stop()
    assert value.render_error is None
    value.paintGL()
    value._playback.close(wall_time=value._driver.wall_time)

    class Playback:
        time = .25

        def __init__(self):
            self.samples = []

        def sample(self, *, wall_time):
            self.samples.append(wall_time)
            return SimpleNamespace(time=self.time, voice_position=.25,
                speaking=True, mouth_level=.7)

        def close(self, *, wall_time):
            return True

    svg_targets = []

    class SvgRenderer:
        def isValid(self):
            return True

        def render(self, painter, rect):
            window.events.append("svg-paint")
            svg_targets.append((rect.x(), rect.y(), rect.width(), rect.height()))

    class Painter:
        def __init__(self, owner):
            pass

        def isActive(self):
            return True

        def save(self):
            pass

        def setOpacity(self, opacity):
            assert 0 < opacity <= 1

        def restore(self):
            pass

        def end(self):
            window.events.append("painter-end")

    monkeypatch.setattr(implementation, "QPainter", Painter)
    value._playback = playback = Playback()
    value._comics = NativeComics({"happy": {"sizeScale": 1}}, {"happy": SVG},
        renderer_factory=lambda data: SvgRenderer())
    authored = value._animation.controller.authored
    original_begin = authored.begin
    state = SimpleNamespace(cue={"emotion": "senang"})

    def begin(time, delta):
        original_begin(time, delta)
        # Retain the controller's actual frame publication and proof path.
        authored.pose = replace(authored.pose, bank_event=state.cue)
        state.cue = None

    monkeypatch.setattr(authored, "begin", begin)
    value._driver.clock = lambda: value._driver._previous + 1

    def tick(speech_time=None, cue=None):
        if speech_time is not None:
            playback.time = speech_time
        if cue is not None:
            state.cue = cue
        previous_evaluations = value._driver.evaluations
        previous_samples = len(playback.samples)
        value._tick()
        assert value.render_error is None
        assert value._driver.evaluations == previous_evaluations + 1
        assert len(playback.samples) == previous_samples + 1
        frame = value._driver.frame
        value.paintGL()
        assert value.render_error is None
        assert len(playback.samples) == previous_samples + 1
        return frame

    return SimpleNamespace(value=value, model=window.model, playback=playback,
        tick=tick, events=window.events, svg_targets=svg_targets)


def test_sampled_speech_plateau_preserves_comic_while_gui_frames_advance(comic_window):
    fixture = comic_window
    value = fixture.value
    first = fixture.tick()
    assert first.speech_time == .25
    assert value._comics.timeline.current["end"] == 1.75
    assert value._comic_events == 1
    for _ in range(5):
        frame = fixture.tick()
        assert frame.speech_time == .25
        assert value._comics.timeline.current["end"] == 1.75
        assert value._comic_frame.symbol == "happy"
    assert value._driver.wall_time == 6
    assert value._driver.animation_time == pytest.approx(.3)
    assert value._comics.timeline.alpha == 1
    assert value._comic_events == 1
    assert len(fixture.playback.samples) == value._driver.evaluations - 1


def test_sampled_speech_resumption_expires_comic_and_preserves_fade_tail(comic_window):
    fixture = comic_window
    value = fixture.value
    for _ in range(4):
        fixture.tick()
    assert value._comic_frame.alpha == 1
    frame = fixture.tick(1.75)
    assert frame.speech_time == 1.75
    assert value._comics.timeline.current is None
    assert value._comic_frame.symbol == "happy"
    assert value._comic_frame.alpha == pytest.approx(1 - .05 / .18)
    for _ in range(3):
        fixture.tick()
    assert value._comic_frame.alpha == 0
    assert value._comic_frame.symbol is None
    assert value._comic_events == 1


def test_repaint_does_not_resample_or_advance_speech_comic_state(comic_window):
    fixture = comic_window
    value = fixture.value
    frame = fixture.tick()
    comic_frame = value._comic_frame
    current = value._comics.timeline.current
    generation = fixture.model.generation
    evaluations = value._driver.evaluations
    samples = tuple(fixture.playback.samples)
    painted = fixture.events.count("svg-paint")
    for _ in range(4):
        value.paintGL()
    assert value.render_error is None
    assert value._driver.frame is frame
    assert value._comic_frame is comic_frame
    assert value._comics.timeline.current is current
    assert value._comics.timeline.alpha == comic_frame.alpha
    assert fixture.model.generation == generation
    assert value._driver.evaluations == evaluations
    assert tuple(fixture.playback.samples) == samples
    assert fixture.events.count("svg-paint") == painted + 4
    assert value._comic_events == 1


def test_comic_cooldown_uses_the_same_admitted_speech_clock(comic_window):
    fixture = comic_window
    value = fixture.value
    fixture.tick()
    for _ in range(6):
        fixture.tick()
    assert value._driver.wall_time == 7
    assert value._comics.timeline.last["senang"] == .25
    fixture.tick(4.249, {"emotion": "senang"})
    assert value._comic_events == 1
    assert value._comics.timeline.last["senang"] == .25
    assert value._comics.timeline.current is None
    frame = fixture.tick(4.25, {"emotion": "senang"})
    assert frame.speech_time == 4.25
    assert value._comic_events == 2
    assert value._comics.timeline.last["senang"] == 4.25
    assert value._comics.timeline.current["end"] == 5.75
    assert value._comic_frame.symbol == "happy"


def test_resize_repaint_projects_comic_with_actual_core_framebuffer_matrix(
        comic_window, monkeypatch):
    fixture = comic_window
    value = fixture.value
    draw_calls = []
    original_draw = value.renderer.draw

    def draw(drawables, matrix, framebuffer, viewport, **kwargs):
        draw_calls.append((matrix, viewport))
        return original_draw(drawables, matrix, framebuffer, viewport, **kwargs)

    monkeypatch.setattr(value.renderer, "draw", draw)
    monkeypatch.setattr(value, "devicePixelRatioF", lambda: 1.25)
    value.resize(521, 713)
    frame = fixture.tick()
    prepared = value._comic_frame
    current = value._comics.timeline.current
    generation, evaluations = fixture.model.generation, value._driver.evaluations
    samples = tuple(fixture.playback.samples)
    for logical, ratio in (((521, 713), 1.25), ((641, 811), 1.5)):
        value.resize(*logical)
        monkeypatch.setattr(value, "devicePixelRatioF", lambda: ratio)
        value.paintGL()
        assert value.render_error is None
        matrix, viewport = draw_calls[-1]
        assert viewport == (0, 0, *(round(dimension * ratio) for dimension in logical))
        expected = project_head_anchor(matrix, value._framing.speech_bounds,
            frame.parameters, logical, prepared._anchor_scale)
        left, top, width, height = fixture.svg_targets[-1]
        assert (left + width / 2, top + height / 2, width) == pytest.approx(expected)
        assert width == height
        assert value._comic_frame is prepared
        assert value._comics._frame is prepared
        assert value._comics.timeline.current is current
        assert value._comics.timeline.alpha == prepared.alpha
        assert fixture.model.generation == generation
        assert value._driver.evaluations == evaluations
        assert tuple(fixture.playback.samples) == samples
