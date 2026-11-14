"""Frame witness ownership without native models, Qt windows or audio devices."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sys
from types import MappingProxyType, SimpleNamespace

import pytest

from amika.avatar import crash_fixture
from amika.avatar import frame_probe as probe
from amika.avatar.frame_scenarios import FRAME_HZ, FRAME_STEPS
from amika.avatar.native_animation import AnimationFrame
from amika.avatar.playback_events import PlaybackEventMirror


@pytest.fixture
def arguments(tmp_path, monkeypatch):
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    selection = {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "Standard"),
        "bank_directory": str(tmp_path / "witch-bank"), "bank": None,
        "framing": {"profile": "witch", "body_mode": "full", "show_wings": True}}
    return (tmp_path / "Witch.model3.json", selection, tmp_path / ".local/data",
            tmp_path / ".local/frames")


@pytest.mark.parametrize("seed,timeout", [(0, 5), (721, 90.), (0xffffffff, 300)])
def test_new_explicit_arguments_are_admitted_without_creation(arguments, seed, timeout):
    model, selection, root, destination = arguments
    before = deepcopy(selection)
    assert probe._arguments(model, selection, root, destination, seed, timeout) == arguments
    assert selection == before
    assert not root.exists() and not destination.exists()


@pytest.mark.parametrize("seed", [True, -1, 0x100000000, 721., "721", None])
def test_invalid_seed_rejects_before_storage(arguments, seed, monkeypatch):
    monkeypatch.setattr(probe, "_storage", lambda _: pytest.fail("Storage reached"))
    with pytest.raises(ValueError):
        probe._arguments(*arguments, seed, 90.)


@pytest.mark.parametrize("timeout", [True, 4.99, 300.01, float("nan"), float("inf"),
                                     -float("inf"), "90", None, 10**400])
def test_invalid_timeout_rejects_before_storage(arguments, timeout, monkeypatch):
    monkeypatch.setattr(probe, "_storage", lambda _: pytest.fail("Storage reached"))
    with pytest.raises(ValueError):
        probe._arguments(*arguments, 721, timeout)


@pytest.mark.parametrize("change", ["legacy", "no-bank", "standard", "half", "no-wings"])
def test_other_renderer_profiles_reject_without_storage(arguments, change, monkeypatch):
    model, selection, root, output = arguments
    if change == "legacy":
        selection = {"backend": "legacy"}
    elif change == "no-bank":
        selection["bank_directory"] = None
    elif change == "standard":
        selection["framing"]["profile"] = "standard"
    elif change == "half":
        selection["framing"]["body_mode"] = "half"
    else:
        selection["framing"]["show_wings"] = False
    monkeypatch.setattr(probe, "_storage", lambda _: pytest.fail("Storage reached"))
    with pytest.raises(ValueError):
        probe._arguments(model, selection, root, output, 721, 90.)


@pytest.mark.parametrize("kind", ["relative", "traversal", "nul"])
def test_model_requires_explicit_absolute_lexical_path(arguments, kind):
    model, selection, root, output = arguments
    value = {"relative": Path("Witch.model3.json"),
        "traversal": model.parent / "other" / ".." / model.name,
        "nul": str(model) + "\0"}[kind]
    with pytest.raises(ValueError):
        probe._arguments(value, selection, root, output, 721, 90.)
    assert not root.exists() and not output.exists()


@pytest.mark.parametrize("slot", [2, 3])
@pytest.mark.parametrize("kind", ["outside", "traversal", "nul", "existing"])
def test_data_and_output_remain_new_inside_local(arguments, slot, kind):
    values = list(arguments)
    original = values[slot]
    if kind == "outside":
        values[slot] = original.parent.parent / "outside"
    elif kind == "traversal":
        values[slot] = original.parent / "other" / ".." / original.name
    elif kind == "nul":
        values[slot] = str(original) + "\0"
    else:
        original.mkdir(parents=True)
        (original / "preserve.bin").write_bytes(b"untouched")
    with pytest.raises(ValueError):
        probe._arguments(*values, 721, 90.)
    if kind == "existing":
        assert (original / "preserve.bin").read_bytes() == b"untouched"


@pytest.mark.parametrize("relationship", ["same", "output-child", "data-child"])
def test_output_and_data_ownership_do_not_overlap(arguments, relationship):
    model, selection, root, output = arguments
    if relationship == "same":
        output = root
    elif relationship == "output-child":
        output = root / "frames"
    else:
        root = output / "data"
    with pytest.raises(ValueError):
        probe._arguments(model, selection, root, output, 721, 90.)
    assert not root.exists() and not output.exists()


class Controller:
    def __init__(self):
        self.queued, self.cancelled = [], []

    def queue(self, cue):
        self.queued.append(cue)
        return True

    def cancel(self, speech_id=None):
        self.cancelled.append(speech_id)

    def reset(self):
        self.queued.clear()


class MirrorWindow:
    def __init__(self):
        self.speech, self.banks = Controller(), Controller()
        self.mirror = PlaybackEventMirror(self.speech, self.banks, model_session=1)
        self.events = []

    def handle_playback_event(self, event, *, wall_time):
        self.events.append(event)
        return self.mirror.handle(event, wall_time=wall_time)


def _step(label):
    return next(step for step in FRAME_STEPS if step.label == label)


def _apply(fixture, label):
    step = _step(label)
    fixture.apply(step, step.tick / FRAME_HZ)
    return fixture.window.mirror.sample(wall_time=step.tick / FRAME_HZ)


def test_real_pcm_fixture_holds_owner_until_final_pause_and_external_drain():
    fixture = probe._PlaybackFixture(MirrorWindow())
    pending = _apply(fixture, "pending")
    token = fixture.identity
    assert fixture.clock.current(token)
    assert fixture.clock._generation_ended and not fixture.clock._drained
    assert not pending.speaking and pending.voice_position == 0
    leading = _apply(fixture, "leading")
    assert not leading.speaking and leading.voice_position == 0
    assert fixture.window.speech.queued == fixture.window.banks.queued == []
    voice = _apply(fixture, "voice")
    assert voice.speaking and voice.voice_position == .25
    assert len(fixture.window.speech.queued) == len(fixture.window.banks.queued) == 1
    stalled = fixture.window.mirror.sample(wall_time=_step("stalled").tick / FRAME_HZ)
    assert stalled.time == voice.time and stalled.voice_position == voice.voice_position
    assert fixture.clock.current(token) and fixture.clock.acknowledge(token) is None
    _apply(fixture, "resumed")
    final_pause = _apply(fixture, "final-pause")
    assert not final_pause.speaking and final_pause.voice_position == 1
    assert fixture.clock.current(token) and fixture.clock.acknowledge(token) is None
    _apply(fixture, "undrained")
    assert fixture.clock.processed_frames == fixture.clock.total_frames == 22400
    assert fixture.clock.current(token) and fixture.clock.acknowledge(token) is None
    assert not fixture.acknowledged and fixture.premature_acknowledgments == 0
    _apply(fixture, "drained")
    assert fixture.acknowledged and fixture.clock.identity is None
    assert fixture.window.mirror.identity is None
    assert [event.operation for event in fixture.window.events][-2:] == ["position", "finish"]
    assert fixture.window.events[-2].clock.owned
    assert not fixture.window.events[-1].clock.owned and fixture.window.events[-1].played
    assert fixture.clock.acknowledge(token) is None


def test_mute_invalidates_second_owner_and_cancels_cues_once():
    fixture = probe._PlaybackFixture(MirrorWindow())
    for label in ("pending", "voice", "drained", "cancel-pending", "cancel-voice"):
        _apply(fixture, label)
    token = fixture.identity
    before_generation, before_revision = fixture.clock.generation, fixture.clock.mute_revision
    sample = _apply(fixture, "muted")
    assert fixture.cancelled and not sample.speaking and sample.identity is None
    assert fixture.clock.generation == before_generation + 1
    assert fixture.clock.mute_revision == before_revision + 1
    assert fixture.clock.identity is None and fixture.clock.acknowledge(token) is None
    assert fixture.window.mirror.identity is None
    assert fixture.window.speech.cancelled == fixture.window.banks.cancelled == [token.speech_id]
    event = fixture.window.events[-1]
    assert event.operation == "cancel" and event.identity == token and event.reason == "muted"
    assert not event.clock.owned and event.clock.mute_revision == token.mute_revision + 1
    assert not fixture.clock.advance(token, fixture.clock.total_frames, drained=True)
    after = fixture.window.mirror.sample(wall_time=_step("after-mute").tick / FRAME_HZ)
    assert not after.speaking and len(fixture.window.speech.queued) == 2


def test_rejected_fixture_event_cannot_claim_success():
    window = MirrorWindow()
    window.handle_playback_event = lambda *a, **k: False
    fixture = probe._PlaybackFixture(window)
    with pytest.raises(RuntimeError, match="fixture_event_rejected"):
        fixture.apply(_step("pending"), _step("pending").tick / FRAME_HZ)
    assert not fixture.acknowledged and not fixture.cancelled


@dataclass(frozen=True)
class Pose:
    speech: dict
    render_body: dict


@pytest.fixture
def capture_window(monkeypatch):
    frame = AnimationFrame(9, {"ParamAngleX": 1.5}, {"PartA": .7}, .9,
        ("buffered",), authored_pose=Pose({"active": True, "bodyX": .5}, {"bodyX": .6}),
        speech_time=.25)
    driver = SimpleNamespace(frame=frame, evaluations=5)
    calls = []
    model = SimpleNamespace(generation=9)

    def drawables():
        calls.append(("drawables", model.generation))
        return ("eager",)

    model.drawables = drawables
    matrix = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
    comic = SimpleNamespace(symbol="happy", alpha=.8, x=61., y=82., size=99.)
    framing = SimpleNamespace(profile="witch", body_mode="full", show_wings=True,
        speech_bounds={"minX": -1., "maxX": 1., "minY": -1., "maxY": 1.})

    def projection(selected_frame, width, height, *, body_pose):
        assert selected_frame is frame and body_pose is frame.authored_pose.render_body
        calls.append(("projection", width, height))
        return matrix

    framing.matrix = projection
    framing.report = lambda: {"profile": "witch", "body_mode": "full", "show_wings": True}
    window = SimpleNamespace(_driver=driver, model=model, render_error=None,
        _framing=framing, _comic_frame=object(), _playback_sample={"speaking": True, "voice_position": .25},
        width=lambda: 420, height=lambda: 620)

    def reproject(selected_matrix, bounds, viewport, *, values, frame):
        assert selected_matrix is matrix and bounds is framing.speech_bounds
        assert viewport == (420, 620) and values is driver.frame.parameters
        assert frame is window._comic_frame
        return comic

    window._comics = SimpleNamespace(reproject_frame=reproject, timeline=SimpleNamespace(current=object()))
    monkeypatch.setattr(probe, "_drawable_digest", lambda _: "d" * 64)

    def capture(value):
        assert value is window
        calls.append(("capture", driver.frame.drawables))
        return "a" * 64, b"encoded-png", [630, 930], {"zero": 1, "partial": 1, "opaque": 1}

    monkeypatch.setattr(probe, "_capture", capture)
    return window, frame, calls


def test_capture_projects_physical_matrix_and_restores_exact_evaluated_frame(capture_window):
    window, frame, calls = capture_window
    record, png = probe._frame_record(window, _step("voice"))
    assert window._driver.frame is frame
    assert window._driver.evaluations == 5 and window.model.generation == 9
    assert calls == [("capture", ("buffered",)), ("drawables", 9),
        ("capture", ("eager",)), ("projection", 630, 930)]
    assert record["parameter_sha256"] == probe._digest({"ParamAngleX": 1.5})
    assert record["part_sha256"] == probe._digest({"PartA": .7})
    assert record["speech_pose_sha256"] == probe._digest(frame.authored_pose.speech)
    assert record["physical_size"] == [630, 930] and record["logical_size"] == [420, 620]
    assert record["evaluation_unchanged"] and record["capture_generation_unchanged"]
    assert record["comic_active"]
    assert record["rgba_sha256"] == record["eager_rgba_sha256"] and png == b"encoded-png"


def test_eager_drawable_difference_rejects_before_swapping_frame(capture_window, monkeypatch):
    window, frame, calls = capture_window
    monkeypatch.setattr(probe, "_drawable_digest", lambda values:
        "a" * 64 if values == ("buffered",) else "b" * 64)
    with pytest.raises(RuntimeError, match="eager_drawables_differ"):
        probe._frame_record(window, _step("voice"))
    assert window._driver.frame is frame and calls == [("capture", ("buffered",)), ("drawables", 9)]


def test_eager_capture_exception_restores_frame_identity(capture_window, monkeypatch):
    window, frame, _ = capture_window
    original = probe._capture

    def capture(value):
        if value._driver.frame is not frame:
            raise RuntimeError("capture_failure")
        return original(value)

    monkeypatch.setattr(probe, "_capture", capture)
    with pytest.raises(RuntimeError, match="capture_failure"):
        probe._frame_record(window, _step("voice"))
    assert window._driver.frame is frame


@pytest.mark.parametrize("mutation", ["evaluation", "generation", "pixels", "dimensions", "alpha"])
def test_capture_must_not_change_frame_generation_evaluation_or_pixels(capture_window, monkeypatch,
                                                                    mutation):
    window, frame, _ = capture_window

    def capture(value):
        eager = value._driver.frame is not frame
        if eager and mutation == "evaluation":
            value._driver.evaluations += 1
        elif eager and mutation == "generation":
            value.model.generation += 1
        return (("b" if eager and mutation == "pixels" else "a") * 64, b"png",
                [631, 930] if eager and mutation == "dimensions" else [630, 930],
                {"zero": 1, "partial": 2 if eager and mutation == "alpha" else 1, "opaque": 1})

    monkeypatch.setattr(probe, "_capture", capture)
    with pytest.raises(RuntimeError, match="capture_changed_evaluated_frame"):
        probe._frame_record(window, _step("voice"))
    assert window._driver.frame is frame


def test_digest_is_order_independent_but_includes_all_composed_values():
    assert probe._digest({"a": 1., "b": 2.}) == probe._digest({"b": 2., "a": 1.})
    assert probe._digest({"a": 1., "b": 2.}) != probe._digest({"a": 1., "b": 2.1})
    with pytest.raises(ValueError):
        probe._digest({"a": float("nan")})


@pytest.fixture
def sampled_speech_pose():
    from amika.avatar.speech_motion import SpeechMotionController
    controller = SpeechMotionController(random_source=lambda: .1)
    assert controller.queue({"speechId": "sampled-speech", "startAt": 0., "endAt": 1.,
        "emotion": "senang", "rhythm": {"step": .02, "envelope": [.7] * 50,
            "events": [{"time": .1, "kind": "onset", "strength": .8}]}})
    return MappingProxyType(controller.update(.25, 1 / FRAME_HZ))


def test_sampled_pose_hash_omits_immutable_cue_gesture_handle(sampled_speech_pose):
    pose = sampled_speech_pose
    assert isinstance(pose["cue"], MappingProxyType) and pose["cue"]["gestures"]
    assert hasattr(pose["cue"]["gestures"][0], "sample")
    with pytest.raises(TypeError):
        probe._digest(dict(pose))
    numeric_pose = {key: value for key, value in pose.items() if key != "cue"}
    digest = probe._pose_digest(pose)
    assert digest == probe._digest(numeric_pose)
    assert digest == probe._pose_digest({**pose, "cue": object()})
    assert digest == probe._pose_digest(numeric_pose)
    with pytest.raises(TypeError):
        probe._pose_digest({**pose, "additional_private_handle": object()})


@pytest.mark.parametrize("field", ["bodyX", "bodyY", "bodyZ", "headX", "headY", "headZ",
    "eyeX", "eyeY", "browL", "browR", "active", "emotion", "gesture", "energy"])
def test_sampled_pose_hash_retains_each_axis_and_public_state(sampled_speech_pose, field):
    pose = sampled_speech_pose
    assert field in pose
    original = pose[field]
    changed = (not original if type(original) is bool else original + .125
               if type(original) in (int, float) else "different-state")
    assert probe._pose_digest(pose) != probe._pose_digest({**pose, field: changed})


@pytest.mark.parametrize("initial_cleanup_fails", [False, True])
def test_synchronous_show_failure_skips_event_loop_and_disposes_before_pins(
        arguments, monkeypatch, initial_cleanup_fails):
    from amika.avatar import bank_assets, loading, snapshot
    model, selection, root, output = arguments
    events, active = [], set()
    prepared = output.parent / "prepared"
    prepared.mkdir(parents=True)
    source_bytes = b"byte-exact-selected-source"
    (prepared / snapshot.SOURCE_BACKUP_NAME).write_bytes(source_bytes)

    class Lease:
        descriptor = SimpleNamespace(path=prepared / "snapshot.model3.json")

        def close(self):
            assert active == set()
            events.append("lease-close")
            return True

    lease = Lease()

    class Job:
        def __init__(self, selected_path, cache_root, *, renderer_selection, timeout):
            assert selected_path == model and cache_root == root / "cache/avatar-prepared"
            assert renderer_selection == selection and timeout == 90.
            events.append("job-create")
            self.thread = SimpleNamespace(join=lambda timeout: events.append("job-join"))
            self.result = SimpleNamespace(ready=True, code="ready")
            self.stopped = True
            self.renderer_selection = {**selection, "bank": {"fixture": "explicit-bank"}}

        def take(self):
            events.append("lease-take")
            return lease

        def close(self):
            events.append("job-close")
            return True

    @contextmanager
    def pin(name):
        events.append(name + "-enter")
        active.add(name)
        try:
            yield
        finally:
            active.remove(name)
            events.append(name + "-exit")

    @contextmanager
    def selected_snapshot(value):
        assert value is lease
        with pin("snapshot"):
            yield

    bank_token = object()

    @contextmanager
    def selected_bank(value):
        assert value is bank_token
        with pin("bank"):
            yield SimpleNamespace(selection=SimpleNamespace(sha256="b" * 64),
                                  bundle=object(), svg_sources={})

    class Signal:
        def __init__(self):
            self.slots = []

        def connect(self, slot):
            self.slots.append(slot)

        def emit(self, value):
            for slot in self.slots:
                slot(value)

    class App:
        @staticmethod
        def instance():
            return None

        def __init__(self, argv):
            assert argv == [] and active == {"bank", "snapshot"}
            events.append("app-create")

        def setQuitOnLastWindowClosed(self, value):
            assert value is False

        def quit(self):
            events.append("app-quit")

        def exec(self):
            pytest.fail("Event loop reached after synchronous startup failure")

    class Window:
        def __init__(self, selected_lease, **kwargs):
            assert selected_lease is lease and active == {"bank", "snapshot"}
            assert kwargs["animation_seed"] == 721 and kwargs["frame_clock"]() == 0.
            events.append("window-create")
            self.ready, self.failed = Signal(), Signal()
            self.render_error = None
            self._timer = SimpleNamespace(stop=lambda: events.append("timer-stop"))
            self.disposals = 0

        def show(self):
            events.append("window-show")
            self.render_error = "memory_exhausted"
            self.failed.emit("texture_failed")

        def native_dispose(self):
            assert active == {"bank", "snapshot"}
            self.disposals += 1
            events.append("native-dispose")
            return not initial_cleanup_fails or self.disposals > 1

        def close(self):
            assert active == {"bank", "snapshot"}
            events.append("window-close")

    monkeypatch.setattr(loading, "AvatarLoadJob", Job)
    monkeypatch.setattr(snapshot, "pin_snapshot", selected_snapshot)
    monkeypatch.setattr(bank_assets, "bank_selection_from_wire", lambda value: bank_token)
    monkeypatch.setattr(bank_assets, "pin_bank_assets", selected_bank)
    monkeypatch.setitem(sys.modules, "PySide6.QtWidgets", SimpleNamespace(QApplication=App))
    monkeypatch.setitem(sys.modules, "PySide6.QtCore", SimpleNamespace(
        QTimer=SimpleNamespace(singleShot=lambda *args: events.append("timer-queued"))))
    monkeypatch.setitem(sys.modules, "amika.avatar.core_window", SimpleNamespace(CoreAvatarOverlay=Window))
    monkeypatch.setattr(probe, "os", SimpleNamespace(name="nt", path=probe.os.path))
    publish = probe._publish

    def publish_after_cleanup(destination, report, images):
        assert active == set() and events[-2:] == ["job-close", "lease-close"]
        assert report["frames"] == [] and images == {}
        events.append("publish")
        publish(destination, report, images)

    monkeypatch.setattr(probe, "_publish", publish_after_cleanup)
    result = probe.run_frame_probe(model, selection, data_dir=root, output=output)
    assert not result["valid"] and result["native_owner_closed"]
    assert result["owned_workers_stopped"] and result["snapshot_closed"]
    assert result["error_code"] == ("native_cleanup_failed" if initial_cleanup_fails else "memory_exhausted")
    assert result["model_sha256"] == hashlib.sha256(source_bytes).hexdigest()
    assert result["bank_digest"] == "b" * 64
    assert json.loads((output / "report.json").read_bytes()) == result
    assert events.count("job-close") == 2
    assert events.count("native-dispose") == (2 if initial_cleanup_fails else 1)
    assert events.index("native-dispose") < events.index("bank-exit") < events.index("snapshot-exit")
    assert events.index("snapshot-exit") < events.index("lease-close") < events.index("publish")
    assert not result["physical_audio_verified"] and not result["release_accepted"]


def test_unadmitted_drawable_dto_cannot_create_native_witness():
    from amika.avatar.native_core import DrawableSnapshot
    drawable = DrawableSnapshot(0, "mesh", 0, 0, 1, 1., 0,
        ((0., 0.), (1., 0.), (0., 1.)), ((0., 0.), (1., 0.), (0., 1.)), (0, 1, 2), ())
    with pytest.raises(RuntimeError, match="unadmitted_drawable_capture"):
        probe._drawable_digest((drawable,))


@pytest.mark.parametrize("error,expected", [(RuntimeError("core_failed"), "core_failed"),
    (RuntimeError("C:/private/source.model3.json"), "bounded_fallback"),
    (RuntimeError("private credential: token"), "bounded_fallback"),
    (RuntimeError("z" * 65), "bounded_fallback"),
    (RuntimeError("failed-1"), "bounded_fallback"), (ValueError("core_failed"), "bounded_fallback")])
def test_error_reports_keep_codes_and_exclude_arbitrary_exception_text(error, expected):
    assert probe._error_code(error, "bounded_fallback") == expected


def test_cpu_image_capture_preserves_rgba_alpha_and_encodes_without_gui_or_files():
    from PySide6.QtGui import QImage
    pixels = bytes([255, 0, 0, 0, 0, 255, 0, 128, 0, 0, 255, 255, 255, 255, 255, 255])
    image = QImage(pixels, 2, 2, QImage.Format.Format_RGBA8888)
    window = SimpleNamespace(grabFramebuffer=lambda: image)
    digest, png, size, alpha = probe._capture(window)
    assert digest == hashlib.sha256(pixels).hexdigest() and png.startswith(b"\x89PNG\r\n\x1a\n")
    assert size == [2, 2] and alpha == {"zero": 1, "partial": 1, "opaque": 2}


@pytest.mark.parametrize("alpha", [0, 255])
def test_capture_rejects_empty_or_background_filled_overlay(alpha):
    from PySide6.QtGui import QImage
    pixels = bytes([1, 2, 3, alpha]) * 4
    image = QImage(pixels, 2, 2, QImage.Format.Format_RGBA8888)
    window = SimpleNamespace(grabFramebuffer=lambda: image)
    with pytest.raises(RuntimeError, match="invalid_transparent_overlay"):
        probe._capture(window)


@pytest.mark.parametrize("width,height", [(0, 1), (1, 0), (2049, 1), (1, 2049)])
def test_capture_dimensions_reject_before_pixel_allocation(width, height):
    image = SimpleNamespace(isNull=lambda: False, width=lambda: width, height=lambda: height,
                            convertToFormat=lambda _: pytest.fail("Pixels allocated"))
    with pytest.raises(RuntimeError, match="invalid_framebuffer"):
        probe._capture(SimpleNamespace(grabFramebuffer=lambda: image))


def test_publication_is_exclusive_and_keeps_reference_bytes(arguments):
    model, _, _, output = arguments
    model.write_bytes(b"selected-read-only-reference")
    before = hashlib.sha256(model.read_bytes()).hexdigest()
    report = {"valid": True, "frames": [{"label": "voice"}]}
    probe._publish(output, report, {"voice": b"png"})
    assert json.loads((output / "report.json").read_bytes()) == report
    assert (output / "voice.png").read_bytes() == b"png"
    with pytest.raises(FileExistsError):
        probe._publish(output, {"valid": False}, {"voice": b"replacement"})
    assert (output / "voice.png").read_bytes() == b"png"
    assert json.loads((output / "report.json").read_bytes()) == report
    assert hashlib.sha256(model.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("images", [{"../outside": b"png"}, {"voice": b""},
                                   {"voice": b"x" * (4 * 1024 * 1024 + 1)}])
def test_invalid_image_publication_cannot_write_unselected_paths(arguments, images):
    _, _, _, output = arguments
    with pytest.raises(ValueError):
        probe._publish(output, {"valid": False}, images)
    assert not (output.parent / "outside.png").exists()
    assert not (output / "report.json").exists()
    assert not any(path.is_file() for path in output.iterdir())


def test_oversize_report_rejects_before_creating_output(arguments):
    _, _, _, output = arguments
    with pytest.raises(ValueError):
        probe._publish(output, {"invalid": "x" * (512 * 1024)}, {})
    assert not output.exists()
