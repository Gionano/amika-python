"""Owned Qt overlay for the explicitly selected native Core renderer.

Asset work stays in the renderer child. GUI timer ticks evaluate Core once;
painting and framebuffer capture consume the last immutable evaluated frame.
"""

from collections.abc import Mapping
from contextlib import ExitStack
from copy import deepcopy
import math
from threading import current_thread
import time

from OpenGL import GL
from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QOpenGLContext, QPainter, QSurfaceFormat
from PySide6.QtOpenGLWidgets import QOpenGLWidget

from .core_assets import prepare_core_animation, read_core_assets
from .native_core import NativeCore, REQUIRED_EXPORTS
from .native_core_admission import pin_admitted_core
from .native_gl import NativeGLRenderer
from .native_shaders import pin_shaders
from .overlay import exclude_from_capture


class CoreWindowError(RuntimeError):
    """A Core frame or window cannot safely continue."""


def _clock_value(value):
    if type(value) not in (int, float):
        raise CoreWindowError("The frame clock requires finite numeric values.")
    try:
        value = float(value)
    except OverflowError:
        raise CoreWindowError("The frame clock exceeds its limit.") from None
    if not math.isfinite(value) or not 0 <= value <= 1e12:
        raise CoreWindowError("The frame clock exceeds its limit.")
    return value


class CoreFrameDriver:
    """One owned animation clock, independent of repaint and device position."""

    def __init__(self, controller, *, clock=time.monotonic, inputs=None, observer=None):
        if not callable(clock) or (inputs is not None and not callable(inputs)):
            raise CoreWindowError("Frame clocks and inputs require callables.")
        if observer is not None and not callable(observer):
            raise CoreWindowError("A frame observer requires a callable.")
        self.controller = controller
        self.clock, self.inputs, self.observer = clock, inputs, observer
        self._thread = current_thread()
        self._previous = None
        self._origin = None
        self.animation_time = 0.0
        self.wall_time = 0.0
        self.frame = None
        self.evaluations = 0
        self.retired = False

    def advance(self):
        if self.retired or current_thread() is not self._thread:
            raise CoreWindowError("The frame driver is retired or owned by another thread.")
        wall = _clock_value(self.clock())
        if self._previous is not None and wall < self._previous:
            raise CoreWindowError("The frame clock moved backwards.")
        if self._previous is not None and wall == self._previous:
            return None
        # Match the reference frame cap without advancing the consumed-PCM clock.
        delta = 0.0 if self._previous is None else min(.05, wall - self._previous)
        now = self.animation_time + delta
        origin = wall if self._origin is None else self._origin
        elapsed = wall - origin
        try:
            options = {} if self.inputs is None else self.inputs(now, delta, elapsed)
            if not isinstance(options, Mapping):
                raise CoreWindowError("Frame inputs require a mapping.")
            frame = self.controller.evaluate(now, delta, **options)
            self.evaluations += 1
            if self.observer is not None:
                self.observer(frame, now, delta, elapsed)
        except Exception:
            self.retired = True
            raise
        self._previous, self._origin = wall, origin
        self.animation_time, self.wall_time = now, elapsed
        self.frame = frame
        return frame


class CoreAvatarOverlay(QOpenGLWidget):
    """One pinned Core/model, one Qt context and one timer-owned frame driver."""

    ready = Signal()
    failed = Signal(str)
    lease_released = Signal(object)
    closed = Signal()
    animation_events = Signal(object)

    def __init__(self, lease, *, dll, sha256, shaders, bank_bundle=None,
                 symbol_sources=None, model_session=1, prototype_motion=False,
                 framing_options=None, capture_exclusion=True, animation_seed=None,
                 frame_clock=time.monotonic):
        if type(model_session) is not int or not 1 <= model_session <= 0x7fffffff:
            raise ValueError("A positive model session is required.")
        if type(prototype_motion) is not bool or type(capture_exclusion) is not bool:
            raise ValueError("Native renderer switches must be boolean.")
        if framing_options is not None and not isinstance(framing_options, Mapping):
            raise ValueError("Overlay framing options require a mapping.")
        if (animation_seed is not None and (type(animation_seed) is not int
                or not 0 <= animation_seed <= 0xffffffff)) or not callable(frame_clock):
            raise ValueError("Diagnostic animation seeds and frame clocks require explicit valid inputs.")
        super().__init__()
        self.setWindowTitle("Amika — native avatar")
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint |
            Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        surface = QSurfaceFormat()
        surface.setVersion(3, 3)
        surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile)
        surface.setAlphaBufferSize(8)
        surface.setSamples(0)
        self.setFormat(surface)
        self.resize(420, 620)
        self._thread = current_thread()
        self._closing = False
        self._owns_sdk = False
        self._current_lease = lease
        self.descriptor = lease.descriptor
        self._dll = dll
        self._pins = ExitStack()
        self._sources = None
        self._assets = None
        self._animation = None
        self._driver = None
        self._frame_pending = False
        self._framing = None
        self._comics = None
        self._comic_frame = None
        self._playback = None
        self._playback_event_count = 0
        self._playback_sample = {"speaking": False, "voice_position": 0., "mouth_level": 0.}
        self._comic_events = 0
        self._bank_bundle = bank_bundle
        self._symbol_sources = {} if symbol_sources is None else symbol_sources
        self._framing_options = dict(framing_options or {})
        self._model_session = model_session
        self._animation_seed, self._frame_clock = animation_seed, frame_clock
        self.prototype_motion = prototype_motion
        self.core = self.model = self.renderer = None
        self.frame_count = self.total_frame_count = 0
        self._unique_frames = 0
        self._last_painted_generation = None
        self._render_started = self._render_stopped = None
        self.model_generation = model_session
        self.switch_failures = 0
        self.switch_error = None
        self.render_error = self.resource_cleanup_error = None
        self.renderer_reference_clear = False
        self._l2d = None
        self._drag = None
        self._samples = []
        self._parameter_count = self._part_count = self._drawable_count = 0
        self._expression_names = ()
        self._selected_expression = None
        self._expression_clearing = False
        self._expression_token = None
        self._expression_started = 0.
        self._expression_state = {}
        self._motion_tokens = {}
        self._motion_event_frame = None
        self._motion_event_sequence = 0
        self._motion_event_count = 0
        self._motion_callback_error_count = 0
        self._virtual_parameter_ids = self._virtual_part_ids = ()
        self._virtual_state_sample = {"parameters": {}, "parts": {}}
        self._motion_group_report = {}
        self._physics_outputs = self._body_parameters = ()
        self._core_version = 0
        self._authored_evaluations = 0
        self._rest_evaluations = 0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.capture_status = {"requested": False, "applied": False,
            "physical_capture_verified": False}
        if capture_exclusion:
            self.capture_status = exclude_from_capture(int(self.winId()))
        try:
            # Native allocation starts only in initializeGL, after the caller
            # owns this window. Constructor failures have no orphaned model.
            self._pins.enter_context(pin_admitted_core(dll, sha256, REQUIRED_EXPORTS))
            self._sources = self._pins.enter_context(pin_shaders(shaders))
            self._assets = read_core_assets(lease)
        except Exception:
            self._pins.close()
            raise

    def initializeGL(self):
        if self._closing or self.render_error:
            return
        try:
            context = self.context()
            if context is None or not context.isValid():
                raise CoreWindowError("The native rendering context is unavailable.")
            context.aboutToBeDestroyed.connect(self._context_about_to_destroy)
            self.core = NativeCore.from_dll(self._dll)
            self.model = self.core.create_model(self._assets.moc)
            self._owns_sdk = True
            self._core_version = self.core.version
            if self.model.offscreen_count:
                raise CoreWindowError("The selected model requires unsupported offscreen rendering.")
            self._animation = prepare_core_animation(self.model, self._assets.metadata,
                self._assets.animation_documents,
                preprocessed_body_parameters=self._current_lease.body_parameters,
                banks=self._bank_bundle, seed=self._animation_seed,
                virtual_state=True, emit_motion_notifications=True)
            self._expression_names = self._animation.expression_names
            self._parameter_count = len(self.model.parameter_catalogue)
            self._part_count = len(self.model.parts)
            self._physics_outputs = self._animation.physics_output_ids
            self._body_parameters = self._animation.body_parameters
            self._virtual_parameter_ids = self._animation.virtual_parameter_ids
            self._virtual_part_ids = self._animation.virtual_part_ids
            self._motion_group_report = {name: len(motions)
                for name, motions in self._animation.motion_groups.items()}
            from .native_framing import NativeFraming
            self._framing = NativeFraming(self._animation.controller.parameters,
                tuple(part.id for part in self.model.parts),
                expression_names=self._expression_names, **self._framing_options)
            self._prepare_rest_presets()
            if self._framing.profile == "witch":
                self._animation.controller.enable_buffered_drawables()
            from .playback_events import PlaybackEventMirror
            authored = self._animation.controller.authored
            self._playback = PlaybackEventMirror(authored.speech, authored.banks,
                model_session=self._model_session)
            if self._bank_bundle is not None:
                from .native_comics import NativeComics
                self._comics = NativeComics(self._bank_bundle.effects, self._symbol_sources)
                self._comics.prepare_renderers()
                if authored.banks is not None:
                    authored.banks.on_clear = self._comics.clear
            try:
                self.renderer = NativeGLRenderer(self._assets.textures, self._sources,
                    context_check=lambda: QOpenGLContext.currentContext() == context
                        and context.isValid())
            except Exception as error:
                self.renderer = getattr(error, "owner", None)
                raise
            self._assets = None  # GPU uploads and compiled assets own their data now.
            self._driver = CoreFrameDriver(self._animation.controller,
                clock=self._frame_clock, inputs=self._frame_inputs, observer=self._frame_observed)
            self._driver.advance()
            self._timer.start()
            self.ready.emit()
        except Exception as error:
            self._fail(error)

    def _prepare_rest_presets(self):
        """Evaluate only explicit neutral Core poses before any authored tick."""
        parameters = dict(self.model.parameter_values())
        parts = dict(self.model.part_opacities())
        if (set(parameters) != set(self._animation.controller.parameters)
                or set(parts) != set(self._animation.controller.parts)):
            raise CoreWindowError("The neutral pose requires the complete Core catalogue.")
        original = self._framing.show_wings, self._framing.body_mode
        frames = {}

        def apply(parameter_values, part_values):
            for name, value in parameter_values.items():
                if not self.model.set_parameter(name, value):
                    raise CoreWindowError("The neutral parameter catalogue changed.")
            for name, value in part_values.items():
                if not self.model.set_part_opacity(name, value):
                    raise CoreWindowError("The neutral part catalogue changed.")

        try:
            for body_mode in ("full", "half"):
                for show_wings in (True, False):
                    self._framing.configure(show_wings=show_wings, body_mode=body_mode)
                    overrides = self._framing.parameter_overrides
                    part_overrides = self._framing.part_overrides
                    key = tuple(overrides.items()), tuple(part_overrides.items())
                    if key not in frames:
                        apply(parameters, parts)
                        apply(overrides, part_overrides)
                        self.model.update()
                        self._rest_evaluations += 1
                        frame = self.model.drawables()
                        if type(frame) is not tuple:
                            raise CoreWindowError("Neutral Core drawables must be immutable.")
                        frames[key] = frame
                    frame = frames[key]
                    self._framing.capture_rest_bounds(frame)
                    if show_wings and body_mode == "full":
                        self._framing.capture_speech_bounds(frame)
        finally:
            self._framing.configure(show_wings=original[0], body_mode=original[1])
            apply(parameters, parts)

    def _frame_inputs(self, now, delta, elapsed):
        sample = self._playback.sample(wall_time=elapsed)
        self._playback_sample = {"speaking": sample.speaking,
            "voice_position": sample.voice_position, "mouth_level": sample.mouth_level}
        options = {"speech_time": sample.time, "mouth_level": sample.mouth_level,
            "speaking": sample.speaking,
            "overrides": dict(self._framing.parameter_overrides),
            "part_overrides": self._framing.part_overrides}
        if self.prototype_motion:
            # An explicit development preview remains separate from real speech.
            if "ParamAngleX" in self._animation.controller.parameters:
                options["overrides"]["ParamAngleX"] = math.sin(now * 1.8) * 20
            options["mouth_level"] = max(0.0, math.sin(now * 6)) * .75
        return options

    def _frame_observed(self, frame, now, delta, elapsed):
        self._drawable_count = len(frame.drawables)
        self._motion_event_frame = frame if frame.motion_notifications else None
        self._virtual_state_sample = {
            "parameters": {name: frame.parameters[name] for name in self._virtual_parameter_ids[:32]},
            "parts": {name: frame.part_opacities[name] for name in self._virtual_part_ids[:32]}}
        if self._expression_clearing:
            self._expression_state = {"name": "neutral", "controller_owned": False,
                "cleared": self._animation.controller.expressions.is_clear,
                "evaluated_generation": frame.generation, "presented": False,
                "authored_evaluations": self._driver.evaluations,
                "elapsed_seconds": max(0., now - self._expression_started),
                "fade_in_seconds": 0., "parameter_count": 0,
                "skipped_parameter_count": 0, "parameter_sample": {}}
        elif self._selected_expression is not None:
            expression = self._animation.expressions[self._selected_expression]
            self._expression_state = {
                "name": self._selected_expression,
                "controller_owned": (self._animation.controller.expressions.current_token
                    == self._expression_token),
                "evaluated_generation": frame.generation,
                "presented": False,
                "authored_evaluations": self._driver.evaluations,
                "elapsed_seconds": max(0., now - self._expression_started),
                "fade_in_seconds": expression.fade_in,
                "parameter_count": len(expression.values),
                "skipped_parameter_count": len(expression.skipped_parameters),
                # These are final composed frame values. Authored bank face
                # controls may overwrite shared expression IDs later in the
                # pipeline; ownership alone does not prove visual parity.
                "parameter_sample": {value.id: frame.parameters[value.id]
                    for value in expression.values[:32]}}
        if self._comics is not None:
            pose = frame.authored_pose
            if pose is not None and pose.bank_event is not None:
                if self._comics.trigger(pose.bank_event, frame.speech_time):
                    self._comic_events += 1
            ratio = self.devicePixelRatioF()
            matrix = self._framing.matrix(frame, round(self.width() * ratio), round(self.height() * ratio),
                body_pose=None if pose is None else pose.render_body)
            self._comic_frame = self._comics.prepare_frame(frame.speech_time, delta, matrix,
                self._framing.speech_bounds, (self.width(), self.height()), values=frame.parameters)
        if self._driver.evaluations in (1, 30, 60, 120, 180):
            self._samples.append({"frame": frame.generation,
                "mouth": {name: frame.parameters[name]
                    for name in ("ParamMouthOpenY",) if name in frame.parameters},
                "physics": {name: frame.parameters[name] for name in self._physics_outputs[:12]
                    if name in frame.parameters}})

    def _tick(self):
        if self._closing or self.render_error or self._driver is None:
            return
        try:
            if not self.check_context():
                return
            if self._frame_pending:
                return
            if self._driver.advance() is not None:
                self._frame_pending = True
                self.update()
        except Exception as error:
            self._fail(error)

    def paintGL(self):
        if self.render_error or self.renderer is None or self._driver is None:
            return
        frame = self._driver.frame
        if frame is None:
            return
        try:
            if not self.check_context(current=True):
                return
            ratio = self.devicePixelRatioF()
            width, height = round(self.width() * ratio), round(self.height() * ratio)
            framebuffer = int(self.defaultFramebufferObject())
            GL.glBindFramebuffer(GL.GL_FRAMEBUFFER, framebuffer)
            GL.glViewport(0, 0, width, height)
            GL.glClearColor(0., 0., 0., 0.)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
            pose = frame.authored_pose
            matrix = self._framing.matrix(frame, width, height,
                body_pose=None if pose is None else pose.render_body)
            self.renderer.draw(frame.drawables, matrix, framebuffer, (0, 0, width, height),
                offscreen_count=self.model.offscreen_count, model_opacity=frame.model_opacity)
            if self._comics is not None and self._comic_frame is not None:
                comic_frame = self._comics.reproject_frame(matrix, self._framing.speech_bounds,
                    (self.width(), self.height()), values=frame.parameters, frame=self._comic_frame)
                painter = QPainter(self)
                try:
                    self._comics.paint(painter, comic_frame)
                finally:
                    painter.end()
            if GL.glGetError() != GL.GL_NO_ERROR:
                raise CoreWindowError("The native renderer returned an OpenGL error.")
            self.frame_count += 1
            self.total_frame_count += 1
            self._frame_pending = False
            if self._expression_state.get("evaluated_generation") == frame.generation:
                self._expression_state["presented"] = True
            if frame.generation != self._last_painted_generation:
                stamp = time.monotonic()
                if self._render_started is None:
                    self._render_started = stamp
                self._last_painted_generation = frame.generation
                self._unique_frames += 1
            if self._motion_event_frame is frame:
                self._motion_event_frame = None
                animation, driver = self._animation, self._driver
                failures = animation.controller.dispatch_motion_notifications(frame)
                if (self._closing or self.render_error or self._animation is not animation
                        or self._driver is not driver or driver.retired):
                    return
                self._motion_callback_error_count += failures.count("motion_callback_failed")
                notifications = animation.controller.motions.last_dispatched_notifications
                if notifications:
                    from .animation_events import notifications_to_batch
                    batch = notifications_to_batch(notifications, model_session=self._model_session,
                        frame_generation=frame.generation, sequence=self._motion_event_sequence + 1)
                    self._motion_event_sequence += 1
                    self._motion_event_count += len(notifications)
                    self.animation_events.emit(batch)
        except Exception as error:
            self._fail(error)

    def resizeGL(self, width, height):
        # The viewport/matrix is selected during paint. Resizing is not a tick.
        pass

    def expression_names(self):
        return self._expression_names

    def set_expression(self, expression):
        if (self._driver is None or self.render_error or self._closing
                or current_thread() is not self._thread):
            raise RuntimeError("The native model is not ready.")
        from .expression_map import expression_selection
        expression = expression_selection(expression)
        if expression is not None and expression not in self._animation.expressions:
            raise ValueError("Expression is not in the selected model catalogue.")
        if expression is None:
            self._animation.controller.expressions.stop(self._driver.animation_time)
            token = None
        else:
            token = self._animation.controller.expressions.start(
                self._animation.expressions[expression], self._driver.animation_time)
        self._selected_expression = expression
        self._expression_clearing = expression is None
        self._expression_token = token
        self._expression_started = self._driver.animation_time
        self._expression_state = {}
        self.update()

    def start_motion(self, group, index=0, track="action", loop=None, weight=1.):
        """Start only an admitted selected-model motion on its independent track."""
        if (self._driver is None or self.render_error or self._closing
                or current_thread() is not self._thread):
            raise RuntimeError("The native model is not ready.")
        from .animation_events import motion_start_options
        options = motion_start_options({"model_session": self._model_session,
            "group": group, "index": index, "track": track, "loop": loop, "weight": weight})
        if (type(group) is not str or group not in self._animation.motion_groups
                or type(index) is not int or not 0 <= index < len(self._animation.motion_groups[group])
                or type(track) is not str or track not in ("idle", "action")
                or loop is not None and type(loop) is not bool):
            raise ValueError("Motion is not in the selected model catalogue.")
        motions = self._animation.controller.motions
        now = self._driver.animation_time
        token = (motions.start_idle if track == "idle" else motions.start_action)(
            self._animation.motion_groups[group][index], now,
            loop=(track == "idle") if loop is None else loop, weight=options["weight"])
        self._motion_tokens = {key: owned for key, owned in self._motion_tokens.items()
            if motions.owns_token(owned, now)}
        self._motion_tokens[(token.track, token.generation)] = token
        self.update()
        return token

    def cancel_motion(self, track, generation, fade_out=0.):
        if (self._driver is None or self.render_error or self._closing
                or current_thread() is not self._thread):
            raise RuntimeError("The native model is not ready.")
        from .animation_events import motion_cancel_options
        options = motion_cancel_options({"model_session": self._model_session,
            "track": track, "generation": generation, "fade_out": fade_out})
        if (type(track) is not str or track not in ("idle", "action")
                or type(generation) is not int or not 1 <= generation <= 0x7fffffff):
            raise ValueError("Cancellation requires an owned motion handle.")
        token = self._motion_tokens.get((track, generation))
        if token is None:
            return False
        motions = self._animation.controller.motions
        now = self._driver.animation_time
        accepted = motions.cancel(token, now, fade_out=options["fade_out"])
        self._motion_tokens = {key: owned for key, owned in self._motion_tokens.items()
            if motions.owns_token(owned, now)}
        return accepted

    def configure_overlay(self, **options):
        if self._framing is None or self.render_error or self._closing:
            raise RuntimeError("The native model is not ready.")
        self._framing.configure(**options)

    def handle_playback_event(self, event, *, wall_time=None):
        if self._playback is None or self._driver is None or self.render_error or self._closing:
            raise RuntimeError("The native model is not ready.")
        wall_time = (time.monotonic() - self._driver._origin) if wall_time is None else wall_time
        accepted = self._playback.handle(event, wall_time=wall_time)
        if accepted:
            self._playback_event_count += 1
        return accepted

    def report(self):
        endpoint = time.monotonic() if self._render_stopped is None else self._render_stopped
        elapsed = (0. if self._render_started is None else
            max(0., endpoint - self._render_started))
        return {"frames": self.frame_count, "total_frames": self.total_frame_count,
            "unique_rendered_frames": self._unique_frames,
            "render_elapsed_seconds": elapsed,
            "unique_rendered_fps": (self._unique_frames - 1) / elapsed if elapsed > 0 else 0.,
            "model_generation": self.model_generation, "switch_failures": self.switch_failures,
            "switch_error_type": self.switch_error,
            "resource_cleanup_error_type": self.resource_cleanup_error,
            "error_type": self.render_error, "device_pixel_ratio": self.devicePixelRatioF(),
            "logical_size": [self.width(), self.height()],
            "framebuffer": int(self.defaultFramebufferObject()),
            "alpha_buffer_bits": self.format().alphaBufferSize(),
            "capture_exclusion": self.capture_status, "parameter_count": self._parameter_count,
            "part_count": self._part_count,
            "drawable_count": self._drawable_count, "expression_count": len(self._expression_names),
            "expression_state": deepcopy(self._expression_state),
            "native_framing": {} if self._framing is None else self._framing.report(),
            "motion_event_count": self._motion_event_count,
            "motion_callback_error_count": self._motion_callback_error_count,
            "virtual_parameter_count": len(self._virtual_parameter_ids),
            "virtual_part_count": len(self._virtual_part_ids),
            "virtual_state_sample": deepcopy(self._virtual_state_sample),
            "motion_groups": self._motion_group_report,
            "physics_output_count": len(self._physics_outputs),
            "prepared_body_parameter_count": len(self._body_parameters),
            "samples": list(self._samples), "full_animation_parity": False,
            "multi_monitor_dpi_verified": False, "renderer_backend": "native-core",
            "core_version": self._core_version,
            "rest_pose_evaluations": self._rest_evaluations,
            "authored_evaluations": (self._authored_evaluations if self._driver is None
                else self._driver.evaluations),
            "device_playback_coupled": False,
            "playback_event_count": self._playback_event_count,
            "playback_sample": dict(self._playback_sample),
            "bank_loaded": self._bank_bundle is not None, "comic_events": self._comic_events,
            "bank_comic_options": "defaults", "bank_comic_options_configurable": False}

    def _fail(self, error):
        code = "memory_exhausted" if isinstance(error, MemoryError) else (
            getattr(error, "code", type(error).__name__))
        self.render_error = self.render_error or code
        self._timer.stop()
        self.failed.emit("native_core_failed")

    def check_context(self, *, current=False):
        if self._closing or self.render_error == "context_lost":
            return False
        try:
            context = self.context()
            valid = context is not None and context.isValid()
            if current:
                valid = valid and QOpenGLContext.currentContext() == context
        except RuntimeError:
            valid = False
        if not valid and self._owns_sdk:
            self._context_about_to_destroy()
        return bool(valid)

    def _context_about_to_destroy(self):
        if self._closing or self.render_error:
            return
        self._timer.stop()
        self.render_error = "context_lost"
        self._dispose_native()
        self.failed.emit("context_lost")

    def _dispose_native(self):
        self._timer.stop()
        if self._render_stopped is None:
            self._render_stopped = time.monotonic()
        self._playback_sample = {**self._playback_sample, "speaking": False, "mouth_level": 0.}
        if self._driver is not None:
            self._authored_evaluations = self._driver.evaluations
            self._driver.retired = True
            try:
                self._driver.controller.retire()
            except Exception as error:
                self.resource_cleanup_error = self.resource_cleanup_error or type(error).__name__
        self._motion_event_frame = None
        self._motion_tokens.clear()
        if self._playback is not None:
            try:
                wall = 0 if self._driver is None or self._driver._origin is None else max(
                    self._driver.wall_time, time.monotonic() - self._driver._origin)
                self._playback.close(wall_time=wall)
                self._playback = None
            except Exception as error:
                self.resource_cleanup_error = self.resource_cleanup_error or type(error).__name__
        if self._comics is not None:
            try:
                self._comics.close()
            except Exception as error:
                self.resource_cleanup_error = self.resource_cleanup_error or type(error).__name__
        current = False
        try:
            if self.renderer is not None:
                self.makeCurrent()
                context = self.context()
                current = (context is not None and context.isValid()
                    and QOpenGLContext.currentContext() == context)
                if not current:
                    self.resource_cleanup_error = self.resource_cleanup_error or "ContextUnavailable"
                    return
                if not self.renderer.close():
                    self.resource_cleanup_error = self.resource_cleanup_error or "NativeGLCleanupError"
                    return
                self.renderer = None
            if self.model is not None:
                self.model.close()
                self.model = None
            self.core = None
            self._animation = self._driver = self._comic_frame = self._comics = None
            self._sources = self._assets = None
            self._pins.close()
            self._owns_sdk = False
            self.renderer_reference_clear = True
        except Exception as error:
            self.resource_cleanup_error = self.resource_cleanup_error or type(error).__name__
        finally:
            if current:
                self.doneCurrent()

    def native_dispose(self):
        self._dispose_native()
        return not self._owns_sdk and self.resource_cleanup_error is None

    def closeEvent(self, event):
        self._closing = True
        self._dispose_native()
        super().closeEvent(event)
        if not self._owns_sdk and self._current_lease is not None:
            lease, self._current_lease = self._current_lease, None
            self.lease_released.emit(lease)
        self.closed.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = event.globalPosition().toPoint() - self.frameGeometry().topLeft()

    def mouseMoveEvent(self, event):
        if self._drag is not None:
            self.move(event.globalPosition().toPoint() - self._drag)

    def mouseReleaseEvent(self, event):
        self._drag = None
