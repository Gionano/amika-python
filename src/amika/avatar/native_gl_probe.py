"""Explicit source/frozen official-Core rendering feasibility in an owned child."""

from contextlib import ExitStack
import hashlib
import math
from pathlib import Path
import re
import time

from .file_worker import FileWireError, receive_frame, send_frame
from .native_core_probe import (NativeCoreProbeResult, NativeCoreProbeTask, _decode, _encode,
    _linear_motion, _pose_parameter, _read_request, _request)


FIELDS = frozenset({"core_version", "parameter_count", "drawable_count", "offscreen_count",
    "frames", "evaluated_generations", "frame_sha256", "vertex_sha256", "alpha_zero",
    "alpha_partial", "alpha_opaque", "width", "height", "device_pixel_ratio",
    "draw_calls", "mask_passes", "framebuffer_restored", "capture_affinity_applied",
    "gl_resources_closed", "model_closed", "native_rendering_verified",
    "full_animation_parity", "physical_capture_verified", "mixed_dpi_verified", "screenshot_saved"})
ANIMATION_FIELDS = frozenset({"animation_components_verified", "controller_evaluations",
    "model_motion_count", "synthetic_motion_count", "model_expression_count",
    "ignored_expression_parameters", "physics_settings", "physics_changed_parameters",
    "body_physics_parameters", "authored_motion_evaluated", "authored_evaluations",
    "scripted_speech_cues", "authored_bank_loaded", "device_playback_coupled",
    "blink_parameters", "breath_parameters", "mouth_parameter_available"})


def _repository():
    from .crash_fixture import _repository as repository
    return repository()


def _path_only(value, suffix=None):
    if (type(value) is not str or not value or "\0" in value
            or len(value.encode("utf-8")) > 32768):
        raise FileWireError("invalid_request")
    path = Path(value)
    if (not path.is_absolute() or ".." in path.parts
            or (suffix and path.suffix.casefold() != suffix)):
        raise FileWireError("invalid_request")
    return path


def _local(value, suffix=None):
    path = _path_only(value, suffix)
    if not path.is_relative_to(_repository() / ".local") or path.resolve() != path:
        raise FileWireError("invalid_request")
    return path


def _gl_request(args, shaders, screenshot, *, animate=False):
    if type(animate) is not bool:
        raise FileWireError("invalid_request")
    value = _request(*args)
    value["shaders"] = str(_path_only(str(shaders)))
    value["screenshot"] = None if screenshot is None else str(_path_only(str(screenshot), ".png"))
    if animate:
        value["animate"] = True
    return value


def _gl_response(payload, *, require_animation=False):
    value = _decode(payload)
    if (set(value) != {"valid", "code", "evidence"} or type(value["valid"]) is not bool
            or type(value["code"]) is not str or type(value["evidence"]) is not dict):
        raise FileWireError()
    if not value["valid"]:
        from .native_core_probe import CODES
        if value["code"] not in CODES or value["code"] == "ok" or value["evidence"]:
            raise FileWireError()
        return NativeCoreProbeResult(False, value["code"])
    evidence = value["evidence"]
    fields = FIELDS | ANIMATION_FIELDS if require_animation else FIELDS
    if value["code"] != "ok" or set(evidence) != fields:
        raise FileWireError()
    if require_animation:
        if (evidence["animation_components_verified"] is not True
                or evidence["authored_motion_evaluated"] is not True
                or evidence["authored_bank_loaded"] is not False
                or evidence["device_playback_coupled"] is not False
                or type(evidence["mouth_parameter_available"]) is not bool):
            raise FileWireError()
        for key, maximum in (("controller_evaluations", 500), ("model_motion_count", 64),
                ("synthetic_motion_count", 2), ("model_expression_count", 64),
                ("ignored_expression_parameters", 131072), ("physics_settings", 4096),
                ("body_physics_parameters", 3),
                ("physics_changed_parameters", 16384), ("authored_evaluations", 61),
                ("scripted_speech_cues", 1), ("blink_parameters", 64), ("breath_parameters", 4)):
            if type(evidence[key]) is not int or not 0 <= evidence[key] <= maximum:
                raise FileWireError()
        if (evidence["controller_evaluations"] != 61 or evidence["authored_evaluations"] != 61
                or evidence["scripted_speech_cues"] != 1):
            raise FileWireError()
    for key, maximum in (("core_version", 0xffffffff), ("parameter_count", 16384),
        ("drawable_count", 4096), ("offscreen_count", 4096), ("frames", 500),
        ("width", 8192), ("height", 8192), ("draw_calls", 2000000), ("mask_passes", 65536),
        ("alpha_zero", 64 * 1024 * 1024), ("alpha_partial", 64 * 1024 * 1024),
        ("alpha_opaque", 64 * 1024 * 1024)):
        if type(evidence[key]) is not int or not 0 <= evidence[key] <= maximum:
            raise FileWireError()
    if (evidence["core_version"] != 0x06000001 or evidence["offscreen_count"] != 0
            or evidence["frames"] < 3
            or min(evidence[k] for k in ("drawable_count", "parameter_count", "width", "height", "draw_calls")) <= 0
            or evidence["alpha_zero"] == 0 or evidence["alpha_partial"] + evidence["alpha_opaque"] == 0
            or sum(evidence[k] for k in ("alpha_zero", "alpha_partial", "alpha_opaque")) != evidence["width"] * evidence["height"]):
        raise FileWireError()
    if require_animation and (
            evidence["physics_changed_parameters"] > evidence["parameter_count"]
            or (evidence["physics_settings"] == 0 and evidence["physics_changed_parameters"] != 0)
            or (evidence["physics_settings"] == 0 and evidence["body_physics_parameters"] != 0)
            or evidence["model_motion_count"] + evidence["synthetic_motion_count"] < 2
            or (evidence["model_expression_count"] == 0 and evidence["ignored_expression_parameters"] != 0)):
        raise FileWireError()
    if require_animation and (evidence["blink_parameters"] > evidence["parameter_count"]
            or evidence["breath_parameters"] > evidence["parameter_count"]):
        raise FileWireError()
    ratio = evidence["device_pixel_ratio"]
    if type(ratio) not in (float, int) or not math.isfinite(ratio) or not .25 <= ratio <= 8:
        raise FileWireError()
    if evidence["width"] != round(420 * ratio) or evidence["height"] != round(620 * ratio):
        raise FileWireError()
    for key in ("frame_sha256", "vertex_sha256"):
        hashes = evidence[key]
        if (type(hashes) is not list or len(hashes) != 3
                or any(type(v) is not str or re.fullmatch(r"[0-9a-f]{64}", v) is None for v in hashes)
                or len(set(hashes)) < 2):
            raise FileWireError()
    generations = evidence["evaluated_generations"]
    if (type(generations) is not list or len(generations) != 3
            or any(type(v) is not int or not 1 <= v <= 1000 for v in generations)
            or not generations[0] < generations[1] < generations[2]
            or generations[-1] > evidence["controller_evaluations" if require_animation else "frames"]):
        raise FileWireError()
    if require_animation and generations != [1, 31, 61]:
        raise FileWireError()
    for key in ("framebuffer_restored", "gl_resources_closed", "model_closed", "native_rendering_verified"):
        if evidence[key] is not True:
            raise FileWireError()
    for key in ("full_animation_parity", "physical_capture_verified", "mixed_dpi_verified"):
        if evidence[key] is not False:
            raise FileWireError()
    if any(type(evidence[k]) is not bool for k in ("capture_affinity_applied", "screenshot_saved")):
        raise FileWireError()
    return NativeCoreProbeResult(True, "ok", evidence)


def fit_matrix(drawables, width, height):
    if any(type(v) is not int or not 1 <= v <= 8192 for v in (width, height)):
        raise FileWireError("native_render_failed")
    points = [p for d in drawables if d.opacity > 0 for p in d.vertices]
    if not points or min(width, height) <= 0:
        raise FileWireError("native_render_failed")
    left, right = min(p[0] for p in points), max(p[0] for p in points)
    bottom, top = min(p[1] for p in points), max(p[1] for p in points)
    if not all(math.isfinite(v) for v in (left, right, bottom, top)) or right <= left or top <= bottom:
        raise FileWireError("native_render_failed")
    extent_x, extent_y = right - left, top - bottom
    if not all(math.isfinite(v) and v > 0 for v in (extent_x, extent_y)):
        raise FileWireError("native_render_failed")
    scale = .9 * min(width / extent_x, height / extent_y)
    sx, sy = 2 * scale / width, 2 * scale / height
    matrix = (sx, 0., 0., 0., 0., sy, 0., 0., 0., 0., 1., 0.,
              -(left + right) * .5 * sx, -(bottom + top) * .5 * sy, 0., 1.)
    if not all(math.isfinite(v) for v in matrix) or min(sx, sy) <= 0:
        raise FileWireError("native_render_failed")
    return matrix


def _render_failure(error):
    """Only a fixed ASCII error code enters the console diagnostic."""
    import sys
    import traceback
    code = getattr(error, "code", "native_render_failed")
    if type(code) is not str or re.fullmatch(r"[a-z_]{1,64}", code) is None:
        code = "native_render_failed"
    print("Native Core rendering check: " + code, file=sys.stderr, flush=True)
    for frame in traceback.extract_tb(error.__traceback__)[-3:]:
        filename = Path(frame.filename).name
        if filename in {"native_gl.py", "native_gl_probe.py", "native_core.py",
                "native_motion.py", "native_expression.py", "native_physics.py",
                "native_animation.py", "native_animation_probe.py"}:
            print(f"  {filename}:{frame.lineno}", file=sys.stderr, flush=True)
    return "unsupported_rendering" if code in {
        "unsupported_offscreen", "unsupported_blend", "unsupported_projection",
        "unsupported_blend_mode"} else "native_render_failed"


def _qt_render(model, textures, sources, screenshot, *, animation=None):
    """Native I/O/asset preparation is complete before creating Qt here."""
    from OpenGL import GL
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QTimer, Qt
    from PySide6.QtGui import QImage, QOpenGLContext, QSurfaceFormat
    from PySide6.QtOpenGLWidgets import QOpenGLWidget
    from PySide6.QtWidgets import QApplication
    from .native_gl import NativeGLRenderer
    from .native_motion import MotionTracks, parse_motion
    from .overlay import exclude_from_capture
    from .native_core_probe import _hash_geometry

    format_ = QSurfaceFormat()
    format_.setVersion(3, 3)
    format_.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
    format_.setAlphaBufferSize(8)
    format_.setSamples(0)
    QSurfaceFormat.setDefaultFormat(format_)
    app = QApplication(["amika-native-core-rendering-probe"])
    app.setQuitOnLastWindowClosed(False)
    name, parameter = _pose_parameter(model.parameter_catalogue)
    span = parameter.maximum - parameter.minimum
    if span <= 0 or model.offscreen_count:
        raise FileWireError("unsupported_rendering")
    if animation is None:
        tracks = MotionTracks(model.parameter_catalogue)
        tracks.start_idle(parse_motion(_linear_motion(name, parameter.minimum + span * .2,
            parameter.minimum + span * .4), model.parameter_catalogue), 0.)
        token = tracks.start_action(parse_motion(_linear_motion(name, parameter.minimum + span * .6,
            parameter.minimum + span * .8), model.parameter_catalogue), 0.)
        base = model.parameter_values()
        action = tracks.compose(base, .5)
        tracks.cancel(token, .5, fade_out=0.)
        poses = (base, action.values, tracks.compose(base, .5).values)

    class Window(QOpenGLWidget):
        def __init__(self):
            super().__init__()
            self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Tool)
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setFixedSize(420, 620)
            self.setWindowTitle("Amika Native Core renderer check")
            self.renderer = None
            self.phase = self.frames = 0
            self.failure = None
            self.closed_gl = False
            self.matrix = None
            self.last_vertices = self.last_generation = self.stats = None
            self.restored = True
            self.image_hashes, self.vertex_hashes, self.generations = [], [], []
            self.png = None
            self.alpha = None

        def initializeGL(self):
            try:
                context = self.context()
                if context is None or not context.isValid():
                    raise RuntimeError()
                self.renderer = NativeGLRenderer(textures, sources,
                    context_check=lambda: QOpenGLContext.currentContext() == context and context.isValid())
                context.aboutToBeDestroyed.connect(self.cleanup)
            except Exception as error:
                self.renderer = getattr(error, "owner", self.renderer)
                self.failure = _render_failure(error)

        def paintGL(self):
            if self.failure or self.renderer is None:
                return
            try:
                width, height = round(self.width() * self.devicePixelRatioF()), round(self.height() * self.devicePixelRatioF())
                framebuffer = int(self.defaultFramebufferObject())
                GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, framebuffer)
                GL.glViewport(0, 0, width, height)
                GL.glClearColor(0., 0., 0., 0.)
                GL.glClear(GL.GL_COLOR_BUFFER_BIT)
                if animation is None:
                    for identity, value in poses[self.phase].items():
                        model.set_parameter(identity, value)
                    model.update()
                    drawables = model.drawables()
                    generation, model_opacity = model.generation, 1.0
                else:
                    # grabFramebuffer may repaint; reuse its explicit timestamp's
                    # immutable snapshot without advancing any controller/Core.
                    frame = animation[self.phase]
                    drawables = frame.drawables
                    generation, model_opacity = frame.generation, frame.model_opacity
                if self.matrix is None:
                    self.matrix = fit_matrix(drawables, width, height)
                self.stats = self.renderer.draw(drawables, self.matrix, framebuffer,
                    (0, 0, width, height), offscreen_count=model.offscreen_count,
                    model_opacity=model_opacity)
                self.restored = self.restored and self.stats.state_restored and int(GL.glGetIntegerv(GL.GL_DRAW_FRAMEBUFFER_BINDING)) == framebuffer and tuple(GL.glGetIntegerv(GL.GL_VIEWPORT)) == (0, 0, width, height)
                if GL.glGetError() != GL.GL_NO_ERROR:
                    raise RuntimeError()
                self.last_vertices = _hash_geometry({"vertices": [
                    {"index": d.index, "vertices": d.vertices} for d in drawables]})
                self.last_generation = generation
                self.frames += 1
            except Exception as error:
                self.failure = _render_failure(error)

        def cleanup(self):
            if self.renderer is None:
                return
            try:
                self.makeCurrent()
                if self.renderer.close():
                    self.closed_gl = True
                    self.renderer = None
                self.doneCurrent()
            except Exception:
                self.failure = "cleanup_failed"

        def closeEvent(self, event):
            self.cleanup()
            super().closeEvent(event)

    window = Window()
    screen = app.primaryScreen().availableGeometry()
    window.move(screen.x() + (screen.width() - window.width()) // 2,
                screen.y() + (screen.height() - window.height()) // 2)
    affinity = exclude_from_capture(int(window.winId()))
    window.show()

    def capture():
        try:
            if window.failure or window.frames == 0:
                raise RuntimeError()
            image = window.grabFramebuffer().convertToFormat(QImage.Format.Format_RGBA8888)
            if image.isNull() or window.failure:
                raise RuntimeError()
            raw = bytes(image.constBits())
            alpha = raw[3::4]
            window.alpha = (alpha.count(0), sum(0 < v < 255 for v in alpha), alpha.count(255), image.width(), image.height())
            window.image_hashes.append(hashlib.sha256(raw).hexdigest())
            window.vertex_hashes.append(window.last_vertices)
            window.generations.append(window.last_generation)
            if screenshot is not None and window.phase == (0 if animation is None else 2):
                data = QByteArray()
                buffer = QBuffer(data)
                buffer.open(QIODevice.OpenModeFlag.WriteOnly)
                if not image.save(buffer, "PNG"):
                    raise RuntimeError()
                window.png = bytes(buffer.data())
                buffer.close()
            if window.phase == 2:
                window.close()
                app.quit()
            else:
                window.phase += 1
                window.update()
                QTimer.singleShot(180, capture)
        except Exception as error:
            window.failure = window.failure or _render_failure(error)
            window.close()
            app.quit()

    QTimer.singleShot(300, capture)
    QTimer.singleShot(20000, app.quit)
    try:
        app.exec()
    finally:
        window.close()
    if window.failure or not window.closed_gl or len(window.image_hashes) != 3:
        raise FileWireError(window.failure or "native_render_failed")
    zero, partial, opaque, width, height = window.alpha
    saved = False
    if screenshot is not None:
        if (window.png is None or not window.png.startswith(b"\x89PNG\r\n\x1a\n")
                or len(window.png) > 2 * 1024 * 1024):
            raise FileWireError("native_render_failed")
        from .physics import _pin_cache
        with _pin_cache(screenshot.parent, create=True):
            with screenshot.open("xb") as output:
                output.write(window.png)
        saved = True
    # Only finite aggregate metadata leaves the owning renderer process.
    return {"core_version": 0x06000001, "parameter_count": len(model.parameter_catalogue),
        "drawable_count": len(model.drawables()), "offscreen_count": model.offscreen_count,
        "frames": window.frames, "evaluated_generations": window.generations,
        "frame_sha256": window.image_hashes, "vertex_sha256": window.vertex_hashes,
        "alpha_zero": zero, "alpha_partial": partial, "alpha_opaque": opaque,
        "width": width, "height": height, "device_pixel_ratio": window.devicePixelRatioF(),
        "draw_calls": window.stats.drawables_drawn, "mask_passes": window.stats.mask_passes,
        "framebuffer_restored": bool(window.restored), "capture_affinity_applied": affinity["applied"],
        "gl_resources_closed": window.closed_gl, "model_closed": True,
        "native_rendering_verified": True, "full_animation_parity": False,
        "physical_capture_verified": False, "mixed_dpi_verified": False, "screenshot_saved": saved}


def _run_gl_probe(channel):
    result = NativeCoreProbeResult(False, "native_render_failed")
    try:
        request = _decode(receive_frame(channel))
        animate = request.pop("animate", False)
        if type(animate) is not bool or set(request) != {"dll", "sha256", "lease", "shaders", "screenshot"}:
            raise FileWireError("invalid_request")
        shaders = _local(request.pop("shaders"))
        selected = request.pop("screenshot")
        screenshot = None if selected is None else _local(selected, ".png")
        dll, digest, lease = _read_request(_encode(request))
        from PySide6.QtGui import QImage
        from .native_core import NativeCore, REQUIRED_EXPORTS
        from .native_core_admission import pin_admitted_core
        from .native_gl import TexturePixels
        from .native_shaders import pin_shaders
        from .snapshot import pin_snapshot, _read_pin
        from .file_worker import _json
        with ExitStack() as pins:
            pins.enter_context(pin_admitted_core(dll, digest, REQUIRED_EXPORTS))
            pins.enter_context(pin_snapshot(lease))
            sources = pins.enter_context(pin_shaders(shaders))
            metadata = _json(lease.descriptor.model_json)
            texture_data = []
            for name in metadata["FileReferences"]["Textures"]:
                with _read_pin(lease._directory / name, snapshot_file=True) as source:
                    raw = source.read(64 * 1024 * 1024 + 1)
                if len(raw) > 64 * 1024 * 1024:
                    raise FileWireError("invalid_model")
                image = QImage.fromData(raw).convertToFormat(QImage.Format.Format_RGBA8888)
                if image.isNull():
                    raise FileWireError("invalid_model")
                texture_data.append(TexturePixels(image.width(), image.height(), bytes(image.constBits())))
            with _read_pin(lease._directory / metadata["FileReferences"]["Moc"], snapshot_file=True) as source:
                moc = source.read(64 * 1024 * 1024 + 1)
            core = NativeCore.from_dll(dll)
            model = core.create_model(moc)
            try:
                if animate:
                    from .native_animation_probe import read_animation_documents, prepare_animation_frames
                    documents = read_animation_documents(lease, metadata)
                    frames, animation_evidence = prepare_animation_frames(model, metadata, documents,
                        preprocessed_body_parameters=lease.body_parameters)
                    evidence = _qt_render(model, tuple(texture_data), sources, screenshot, animation=frames)
                    evidence.update(animation_evidence)
                else:
                    evidence = _qt_render(model, tuple(texture_data), sources, screenshot)
            finally:
                model.close()
            result = _gl_response(_encode({"valid": True, "code": "ok", "evidence": evidence}),
                require_animation=animate)
    except FileWireError as error:
        from .native_core_probe import CODES
        result = NativeCoreProbeResult(False, error.code if error.code in CODES else "native_render_failed")
    except Exception as error:
        result = NativeCoreProbeResult(False, _render_failure(error))
    try:
        send_frame(channel, _encode(result.to_report()), deadline=time.monotonic() + 1)
    except (FileWireError, OSError):
        pass
    finally:
        channel.close()


class NativeGLProbeTask(NativeCoreProbeTask):
    def __init__(self, dll, digest, lease, shaders, *, screenshot=None, animate=False,
                 timeout=40., worker_target=_run_gl_probe):
        if type(animate) is not bool:
            raise FileWireError("invalid_request")
        self.animate = animate
        self.shaders, self.screenshot = shaders, screenshot
        super().__init__(dll, digest, lease, timeout=timeout, worker_target=worker_target)

    def _encode_request(self, args):
        return _encode(_gl_request(args, self.shaders, self.screenshot, animate=self.animate))

    def _decode_response(self, payload):
        return _gl_response(payload, require_animation=self.animate)


def render_probe(selected_model, dll, digest, shaders, data_root, *, screenshot=None, animate=False):
    """Bounded console diagnostic; never call this blocking helper from Qt slots."""
    import uuid
    if type(animate) is not bool:
        raise FileWireError("invalid_request")
    from .file_worker import AvatarFileTask
    from .model import validate_model
    from .snapshot import snapshot_placeholder
    root = _local(str(data_root))
    dll = _local(str(dll), ".dll")
    shaders = _local(str(shaders))
    screenshot = None if screenshot is None else _local(str(screenshot), ".png")
    result = {"valid": False, "code": "invalid_model", "evidence": {},
              "workers_stopped": True, "snapshot_cleaned": True}
    lease = prepare = task = None
    try:
        descriptor = validate_model(selected_model)
        directory = root / ("amika-avatar-" + uuid.uuid4().hex)
        lease = snapshot_placeholder(descriptor, root, directory)
        lease.journal_required = True
        prepare = AvatarFileTask("snapshot", (descriptor, (), root, directory), timeout=30.)
        if not prepare.wait(31.) or not prepare.close(timeout=2.):
            raise FileWireError("cleanup_failed")
        if prepare.result is None or not prepare.result.valid:
            raise FileWireError("invalid_model")
        lease = prepare.result.value
        task = NativeGLProbeTask(dll, digest, lease, shaders, screenshot=screenshot,
            animate=animate, timeout=40.)
        if not task.wait(41.) or not task.close(timeout=2.):
            raise FileWireError("cleanup_failed")
        if task.result is None:
            raise FileWireError("worker_failed")
        result.update(task.result.to_report())
    except FileWireError as error:
        result["code"] = error.code
    except (ValueError, OSError):
        result["code"] = "invalid_model"
    finally:
        stopped = True
        for owned in (task, prepare):
            if owned is not None:
                stopped = owned.close(timeout=2.) and stopped
        cleaned = lease is None or (stopped and lease.close(timeout=3.))
        result.update(workers_stopped=stopped, snapshot_cleaned=cleaned)
        if not stopped or not cleaned:
            result.update(valid=False, code="cleanup_failed", evidence={})
    return result
