"""Explicit, single-window native frame witnesses using consumed PCM fixtures.

Preparation precedes Qt startup. Captures consume already evaluated frames;
publication follows native disposal. No provider or physical device is opened.
"""

from contextlib import ExitStack
from dataclasses import replace
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time

from amika.audio.clock import PlaybackClock
from .frame_scenarios import FRAME_HZ, FRAME_STEPS, PAUSE_MS, SAMPLE_RATE, VOICE_FRAMES
from .playback_events import playback_event
from .renderer_selection import renderer_selection


def _json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _digest(value):
    return hashlib.sha256(_json_bytes(value)).hexdigest()


def _pose_digest(pose):
    # The cue retains immutable controller gesture objects. Witness the entire
    # sampled pose/state without serializing those private controller handles.
    return _digest({name: value for name, value in pose.items() if name != "cue"})


def _error_code(error, fallback):
    value = str(error)
    return value if isinstance(error, RuntimeError) and re.fullmatch(r"[a-z_]{1,64}", value) else fallback


def _storage(value):
    from .crash_fixture import _repository
    raw = Path(value)
    path = Path(os.path.abspath(raw))
    if (".." in raw.parts or "\0" in str(raw)
            or not path.is_relative_to(_repository() / ".local")
            or path.resolve() != path):
        raise ValueError("Frame evidence must remain inside repository .local.")
    return path


def _arguments(selected_path, selection, data_dir, output, seed, timeout):
    if (type(seed) is not int or not 0 <= seed <= 0xffffffff
            or type(timeout) not in (int, float) or not 5 <= timeout <= 300
            or not math.isfinite(timeout)):
        raise ValueError("Invalid frame seed or timeout.")
    selected = renderer_selection(selection)
    if (selected["backend"] != "native-core" or selected["bank_directory"] is None
            or selected["framing"] != {"profile": "witch", "body_mode": "full", "show_wings": True}):
        raise ValueError("Frame checks require explicit native Witch and bank selections.")
    model = Path(selected_path)
    if not model.is_absolute() or ".." in model.parts or "\0" in str(model):
        raise ValueError("An explicit absolute model path is required.")
    root, destination = _storage(data_dir), _storage(output)
    if (destination.exists() or root.exists() or destination == root
            or destination.is_relative_to(root) or root.is_relative_to(destination)):
        raise ValueError("Choose separate, new diagnostic data and output directories.")
    return model, selected, root, destination


class _PlaybackFixture:
    def __init__(self, window):
        self.window, self.clock = window, PlaybackClock()
        self.identity = None
        self.sequence = self.segments = 0
        self.acknowledged = False
        self.cancelled = False
        self.premature_acknowledgments = 0

    def _send(self, operation, wall, **kwargs):
        self.sequence += 1
        event = playback_event(operation, self.clock, self.identity,
            model_session=1, sequence=self.sequence, **kwargs)
        if not self.window.handle_playback_event(event, wall_time=wall):
            raise RuntimeError("fixture_event_rejected")

    def apply(self, step, wall):
        if step.operation == "begin":
            self.segments += 1
            self.identity = self.clock.begin("frame-turn", f"frame-speech-{self.segments}",
                f"frame-segment-{self.segments}", sample_rate=SAMPLE_RATE,
                voice_frames=VOICE_FRAMES, pause_before_ms=PAUSE_MS, pause_after_ms=PAUSE_MS)
            self.clock.generation_ended(self.identity)
            self._send("begin", wall, cue={"emotion": "senang",
                "rhythm": {"step": .02, "envelope": [.7] * 50, "events": []}})
        elif step.operation in ("position", "drain"):
            self.clock.advance(self.identity, step.frames, drained=step.operation == "drain")
            self._send("position", wall)
            result = self.clock.acknowledge(self.identity)
            if step.operation == "drain":
                if result is None or not result.played:
                    raise RuntimeError("fixture_drain_unacknowledged")
                self._send("finish", wall, result=result)
                self.acknowledged = True
            elif result is not None:
                self.premature_acknowledgments += 1
                raise RuntimeError("fixture_premature_acknowledgment")
        elif step.operation == "cancel":
            result = self.clock.invalidate("muted", muted=True)
            if result is None or result.played:
                raise RuntimeError("fixture_cancel_unowned")
            self._send("cancel", wall, reason="muted")
            self.cancelled = True


def _drawable_digest(drawables):
    from .native_core import native_drawable_buffers
    digest = hashlib.sha256()
    for drawable in drawables:
        scalar = {key: getattr(drawable, key) for key in (
            "index", "id", "texture_index", "constant_flags", "dynamic_flags", "opacity",
            "render_order", "masks", "blend_mode", "multiply_color", "screen_color", "parent_part_index")}
        encoded = _json_bytes(scalar)
        digest.update(len(encoded).to_bytes(8, "little"))
        digest.update(encoded)
        buffers = native_drawable_buffers(drawable)
        if buffers is None:
            raise RuntimeError("unadmitted_drawable_capture")
        for buffer in buffers:
            digest.update(len(buffer).to_bytes(8, "little"))
            digest.update(buffer)
    return digest.hexdigest()


def _capture(window):
    from PySide6.QtCore import QBuffer, QIODevice
    from PySide6.QtGui import QImage
    image = window.grabFramebuffer()
    if image.isNull() or not 1 <= image.width() <= 2048 or not 1 <= image.height() <= 2048:
        raise RuntimeError("invalid_framebuffer")
    rgba = image.convertToFormat(QImage.Format.Format_RGBA8888)
    pixels = bytes(rgba.constBits())
    if len(pixels) != rgba.width() * rgba.height() * 4:
        raise RuntimeError("invalid_rgba_capture")
    buffer = QBuffer()
    if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
        raise RuntimeError("frame_encoding_failed")
    try:
        if not rgba.save(buffer, "PNG"):
            raise RuntimeError("frame_encoding_failed")
        png = bytes(buffer.data())
    finally:
        buffer.close()
    if not 0 < len(png) <= 4 * 1024 * 1024:
        raise RuntimeError("frame_encoding_exceeded")
    alphas = pixels[3::4]
    zero, opaque = alphas.count(0), alphas.count(255)
    alpha_counts = {"zero": zero, "partial": len(alphas) - zero - opaque, "opaque": opaque}
    if zero == len(alphas) or zero == 0:
        raise RuntimeError("invalid_transparent_overlay")
    return hashlib.sha256(pixels).hexdigest(), png, [rgba.width(), rgba.height()], alpha_counts


def _frame_record(window, step):
    driver, model = window._driver, window.model
    frame = driver.frame
    before = driver.evaluations, model.generation
    buffered, png, physical_size, alpha_counts = _capture(window)
    eager = model.drawables()
    drawable_hash = _drawable_digest(frame.drawables)
    if _drawable_digest(eager) != drawable_hash:
        raise RuntimeError("eager_drawables_differ")
    driver.frame = replace(frame, drawables=eager)
    try:
        eager_hash, _, eager_size, eager_alphas = _capture(window)
    finally:
        driver.frame = frame
    if window.render_error:
        raise RuntimeError(window.render_error)
    after = driver.evaluations, model.generation
    pose = frame.authored_pose
    matrix = window._framing.matrix(frame, *physical_size,
        body_pose=None if pose is None else pose.render_body)
    comic = window._comics.reproject_frame(matrix, window._framing.speech_bounds,
        (window.width(), window.height()), values=frame.parameters, frame=window._comic_frame)
    record = {"label": step.label, "tick": step.tick, "generation": frame.generation,
        "speech_time": frame.speech_time, **{key: window._playback_sample[key]
            for key in ("voice_position", "speaking")},
        "parameter_sha256": _digest(dict(frame.parameters)),
        "part_sha256": _digest(dict(frame.part_opacities)), "drawable_sha256": drawable_hash,
        "projection": list(matrix), "model_opacity": frame.model_opacity,
        "comic": {key: getattr(comic, key) for key in ("symbol", "alpha", "x", "y", "size")},
        "rgba_sha256": buffered, "eager_rgba_sha256": eager_hash,
        "evaluation_unchanged": before[0] == after[0],
        "capture_generation_unchanged": before[1] == after[1] == frame.generation,
        "logical_size": [window.width(), window.height()], "physical_size": physical_size,
        "alpha_counts": alpha_counts,
        "framing": window._framing.report(),
        "comic_active": window._comics.timeline.current is not None,
        "speech_pose_sha256": _pose_digest(pose.speech),
        "render_body_sha256": _pose_digest(pose.render_body)}
    if (buffered != eager_hash or physical_size != eager_size or alpha_counts != eager_alphas
            or not record["evaluation_unchanged"] or not record["capture_generation_unchanged"]):
        raise RuntimeError("capture_changed_evaluated_frame")
    return record, png


def _scenario_checks(frames, fixture):
    by_label = {frame["label"]: frame for frame in frames}
    if set(by_label) != {step.label for step in FRAME_STEPS}:
        return {"complete": False}
    voice, stalled = by_label["voice"], by_label["stalled"]
    return {"complete": True,
        "held_pcm_speech_pose": all(voice[key] == stalled[key] for key in
            ("speech_time", "voice_position", "speech_pose_sha256")),
        "held_comic_expiry": voice["comic_active"] and stalled["comic_active"]
            and voice["comic"]["symbol"] == stalled["comic"]["symbol"]
            and stalled["comic"]["alpha"] > 0,
        "gui_core_advanced": stalled["generation"] > voice["generation"]
            and stalled["drawable_sha256"] != voice["drawable_sha256"],
        "pending_unvoiced": not by_label["pending"]["speaking"] and not by_label["leading"]["speaking"],
        "active_voice": voice["speaking"] and stalled["speaking"],
        "drain_acknowledged": fixture.acknowledged and fixture.premature_acknowledgments == 0,
        "mute_fenced": fixture.cancelled and not by_label["muted"]["comic_active"]
            and not by_label["muted"]["speaking"] and not by_label["after-mute"]["speaking"]
            and by_label["after-mute"]["comic"]["symbol"] is None,
        "body_modes": by_label["half"]["framing"]["body_mode"] == "half"
            and by_label["full"]["framing"]["body_mode"] == "full"
            and by_label["half"]["part_sha256"] != by_label["full"]["part_sha256"],
        "comic_observed": any(frame["comic"]["symbol"] is not None
            and frame["comic"]["alpha"] > 0 for frame in frames)}


def _publish(output, report, images):
    from .physics import _pin_cache
    encoded = _json_bytes(report)
    if len(encoded) > 512 * 1024 or len(images) > len(FRAME_STEPS):
        raise ValueError("Frame report exceeded its publication bound.")
    with _pin_cache(output.parent, create=True):
        output.mkdir(exist_ok=False)
        with _pin_cache(output):
            for label, png in images.items():
                if label not in {step.label for step in FRAME_STEPS} or not 0 < len(png) <= 4 * 1024 * 1024:
                    raise ValueError("Invalid frame image publication.")
                with (output / (label + ".png")).open("xb") as stream:
                    stream.write(png)
            with (output / "report.json").open("xb") as stream:
                stream.write(encoded)


def run_frame_probe(selected_path, selection, *, data_dir, output, seed=721, timeout=90.0):
    """Return deterministic native evidence, including failure and owned cleanup."""
    model_path, selected, root, destination = _arguments(
        selected_path, selection, data_dir, output, seed, timeout)
    if os.name != "nt":
        raise RuntimeError("Native frame diagnostics require Windows.")
    from .loading import AvatarLoadJob
    from .bank_assets import bank_selection_from_wire, pin_bank_assets
    from .snapshot import pin_snapshot
    from .physics import _pin_cache
    started = time.monotonic()
    report = {"valid": False, "seed": seed, "core_sha256": selected["core_sha256"],
        "logical_size": [420, 620], "frames": [], "checks": {},
        "consumed_pcm_fixture": True, "reduced_texture_acceptance": False,
        "full_animation_parity": False, "physical_audio_verified": False,
        "release_accepted": False, "owned_workers_stopped": False,
        "native_owner_closed": False, "snapshot_closed": False}
    images, lease, window, job = {}, None, None, None
    try:
        with _pin_cache(root, create=True):
            pass
        job = AvatarLoadJob(model_path, root / "cache/avatar-prepared",
            renderer_selection=selected, timeout=min(120., timeout))
        job.thread.join(timeout)
        result = job.result
        if result is None or not result.ready or not job.stopped:
            raise RuntimeError("preparation_timeout" if result is None else result.code)
        lease = job.take()
        if lease is None:
            raise RuntimeError("snapshot_transfer_failed")
        selected = job.renderer_selection
        report["owned_workers_stopped"] = job.close()
        if not report["owned_workers_stopped"]:
            raise RuntimeError("worker_cleanup_failed")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication
        from .core_window import CoreAvatarOverlay
        if QApplication.instance() is not None:
            raise RuntimeError("frame_probe_requires_fresh_application")
        now = [0.]
        with ExitStack() as pins:
            pins.enter_context(pin_snapshot(lease))
            bank = pins.enter_context(pin_bank_assets(bank_selection_from_wire(selected["bank"])))
            report["bank_digest"] = bank.selection.sha256
            # Use the admitted byte-exact source backup, not a later source read.
            from .snapshot import SOURCE_BACKUP_NAME
            report["model_sha256"] = hashlib.sha256(
                (lease.descriptor.path.parent / SOURCE_BACKUP_NAME).read_bytes()).hexdigest()
            app = QApplication([])
            app.setQuitOnLastWindowClosed(False)
            window = CoreAvatarOverlay(lease, dll=Path(selected["core_dll"]),
                sha256=selected["core_sha256"], shaders=Path(selected["shader_dir"]),
                bank_bundle=bank.bundle, symbol_sources=bank.svg_sources,
                framing_options=selected["framing"], capture_exclusion=False,
                animation_seed=seed, frame_clock=lambda: now[0])

            def close_native():
                # This callback runs before either snapshot/bank pin is released,
                # including exceptions raised before or during the event loop.
                report["native_owner_closed"] = window.native_dispose()
                window.close()
                if not report["native_owner_closed"]:
                    report["error_code"] = "native_cleanup_failed"
                    # An unavailable context may prevent GL disposal. Preserve
                    # every remaining pin until a later owned cleanup or exit.
                    window._frame_probe_retained_pins = pins.pop_all()

            pins.callback(close_native)
            fixture = _PlaybackFixture(window)
            state = {"tick": 0, "finished": False}
            steps = {step.tick: step for step in FRAME_STEPS}

            def finish(code=None):
                if state["finished"]:
                    return
                state["finished"] = True
                if code:
                    report["error_code"] = code
                window._timer.stop()
                app.quit()

            def advance():
                if state["finished"]:
                    return
                try:
                    if time.monotonic() - started >= timeout:
                        raise RuntimeError("frame_timeout")
                    tick = state["tick"]
                    now[0] = tick / FRAME_HZ
                    step = steps.get(tick)
                    if step is not None:
                        if step.operation == "expression":
                            window.set_expression("heart-eyes")
                        elif step.operation in ("half", "full"):
                            window.configure_overlay(body_mode=step.operation)
                            window.resize(*([521, 713] if step.operation == "half" else [420, 620]))
                        else:
                            fixture.apply(step, now[0])
                    before_tick = window._driver.evaluations, window.model.generation
                    window._tick()
                    expected = 0 if tick == 0 else 1
                    if ((window._driver.evaluations, window.model.generation)
                            != (before_tick[0] + expected, before_tick[1] + expected)):
                        raise RuntimeError("fixed_tick_not_evaluated")
                    # Every intermediate generation must paint before another tick.
                    if step is None:
                        image = window.grabFramebuffer()
                        if image.isNull():
                            raise RuntimeError("invalid_intermediate_framebuffer")
                    else:
                        record, png = _frame_record(window, step)
                        report["frames"].append(record)
                        images[step.label] = png
                    if window.render_error:
                        raise RuntimeError(window.render_error)
                    if tick == FRAME_STEPS[-1].tick:
                        report["checks"] = _scenario_checks(report["frames"], fixture)
                        finish()
                    else:
                        state["tick"] += 1
                        QTimer.singleShot(0, advance)
                except Exception as error:
                    finish(_error_code(error, "frame_capture_failed"))

            def ready():
                window._timer.stop()
                QTimer.singleShot(0, advance)

            window.ready.connect(ready)
            window.failed.connect(lambda code: finish(window.render_error or code))
            QTimer.singleShot(max(1, round((timeout - (time.monotonic() - started)) * 1000)),
                              lambda: finish("frame_timeout"))
            window.show()
            if not state["finished"]:
                app.exec()
    except Exception as error:
        report["error_code"] = _error_code(error, "frame_preparation_failed")
    finally:
        if window is not None and not report["native_owner_closed"]:
            report["native_owner_closed"] = window.native_dispose()
            window.close()
            if report["native_owner_closed"] and hasattr(window, "_frame_probe_retained_pins"):
                window._frame_probe_retained_pins.close()
        if job is not None:
            report["owned_workers_stopped"] = job.close()
        if lease is not None and (window is None or report["native_owner_closed"]):
            report["snapshot_closed"] = lease.close()
    report["valid"] = ("error_code" not in report and bool(report["checks"])
        and all(report["checks"].values()) and report["owned_workers_stopped"]
        and report["native_owner_closed"] and report["snapshot_closed"])
    _publish(destination, report, images)
    return report
