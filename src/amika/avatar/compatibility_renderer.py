"""Cubism Compatibility drawing on the caller's current Qt OpenGL context."""

import math
from threading import Lock
import time

from OpenGL.GL import (GL_FRAMEBUFFER, GL_RENDERER, GL_VENDOR, glBindFramebuffer,
                       glGetString, glViewport)
from OpenGL.error import GLError
from PySide6.QtGui import QOpenGLContext

from .binding import CubismModel, import_binding
from .compatibility_motion import CompatibilityMotion
from .expression_map import resolve_expression
from .face_motion import MouthController
from .physics import PreparedModel
from .playback_events import PlaybackAvatarSample, PlaybackEvent, PlaybackEventMirror


_IDLE_PLAYBACK = PlaybackAvatarSample(0., 0., False, None, 0.)


def _driver_name(name):
    try:
        raw = glGetString(name)
    except GLError:
        return None
    if not raw:
        return None
    # Reports pass through the process protocol and contain no filesystem paths.
    value = raw[:256].decode('ascii', 'ignore').replace('\\', ' ').replace(':/', ' ')
    return ' '.join(value.split()) or None


class CompatibilityRenderer:
    """One native model and its playback clock, bound to one OpenGL context."""

    _active = False
    _sdk_lock = Lock()

    def __init__(self, model, *, prototype_motion=False, model_session=1):
        super().__init__()
        self._prepared_lease = model if isinstance(model, PreparedModel) else None
        self.descriptor = model.descriptor if self._prepared_lease is not None else model
        self.model = None
        self.module = None
        self.prototype_motion = prototype_motion
        self._motion = None
        self._mouth = MouthController(None)
        self._playback = PlaybackEventMirror(None, model_session=model_session)
        self._playback_sample = _IDLE_PLAYBACK
        self._playback_event_count = 0
        self._playback_emotion = 'netral'
        self._playback_expression = self._manual_expression = None
        self.pose: dict[str, float] = {}
        self.frame_count = 0
        self.total_frame_count = 0
        self.model_generation = 0
        self.switch_failures = 0
        self.switch_error = None
        self.resource_cleanup_error = None
        self.render_error = None
        self.gl_vendor = self.gl_renderer = None
        self._started = self._previous = time.perf_counter()
        self._owns_sdk = False
        self._closing = False
        self._gl_context = None
        self._samples = []

    def _current_context(self):
        context = QOpenGLContext.currentContext()
        if (context is not None and context.isValid()
                and (self._gl_context is None or context == self._gl_context)):
            return context
        return None

    def initialize(self):
        """Load the prepared model on the OpenGL context owned by the caller."""
        if self._closing or self._owns_sdk:
            raise RuntimeError('The native renderer cannot be initialized again.')
        context = self._current_context()
        if context is None:
            raise RuntimeError('The avatar OpenGL context is unavailable.')
        self._gl_context = context
        with CompatibilityRenderer._sdk_lock:
            if CompatibilityRenderer._active:
                raise RuntimeError('Close the existing native avatar before opening another.')
            self.module = import_binding()
            self.module.enableLog(False)
            self.module.init()
            CompatibilityRenderer._active = self._owns_sdk = True
        try:
            self.module.glInit()
            self.model = CubismModel(self.descriptor, self.module)
            self._motion, self._playback = self._prepare_playback(
                self.model, self._prepared_lease, self._playback.model_session)
            self.gl_vendor = _driver_name(GL_VENDOR)
            self.gl_renderer = _driver_name(GL_RENDERER)
            self._started = self._previous = time.perf_counter()
        except Exception as error:
            # A failed model constructor can retain native resources in its traceback.
            # Release it while both the context and the SDK remain available.
            error.__traceback__ = None
            self._release_native()
            raise error

    def draw(self, width, height, *, framebuffer, projection_size=None):
        """Draw into the physical framebuffer with an optional model projection size."""
        if self.model is None or self.render_error or self._closing:
            return False
        try:
            if self._current_context() is None:
                self.render_error = 'context_lost'
                return False
            now = time.perf_counter()
            elapsed = now - self._started
            delta = max(0., min(.05, now - self._previous))
            self._previous = now
            self.model.resize(*(projection_size if projection_size is not None else (width, height)))
            glBindFramebuffer(GL_FRAMEBUFFER, framebuffer)
            glViewport(0, 0, width, height)
            self.module.clearBuffer(0.0, 0.0, 0.0, 0.0)
            pose = dict(self.pose)
            playback = self._playback.sample(wall_time=elapsed)
            self._apply_playback_expression(playback.emotion)
            before_physics = None
            if self.prototype_motion:
                pose['ParamAngleX'] = math.sin(elapsed * 1.8) * 20
                mouth = max(0.0, math.sin(elapsed * 6.0)) * 0.75
                for name in self.descriptor.lip_parameters:
                    pose[name] = mouth
            else:
                self._apply_mouth_pose(pose, playback, delta)
                if self._motion is not None:
                    def before_physics(model):
                        self._motion.apply(model, playback.time, delta)
            self.model.advance(delta, pose, before_physics=before_physics)
            self._playback_sample = playback
            self.frame_count += 1
            self.total_frame_count += 1
            if self.frame_count in (1, 30, 60, 120, 180):
                physics_ids = self.descriptor.physics_outputs[:12]
                self._samples.append({'frame': self.frame_count,
                    'mouth': {name: self.model.native.GetParamValueById(name)
                              for name in self.descriptor.lip_parameters
                              if name in self.model.parameters},
                    'physics': {name: self.model.native.GetParamValueById(name)
                                for name in physics_ids if name in self.model.parameters}})
            return True
        except Exception as error:
            self.render_error = type(error).__name__
            return False

    def set_expression(self, expression: str):
        if self.model is None:
            raise RuntimeError('The native model is not ready.')
        if expression not in self.model.native.GetExpressions():
            raise ValueError('Expression is not in the selected model catalogue.')
        self.model.native.SetExpression(expression)
        self._manual_expression = expression

    def _apply_playback_expression(self, emotion):
        if emotion == self._playback_emotion:
            return
        native = self.model.native
        expression = resolve_expression(emotion, native.GetExpressions())
        self._playback_emotion = emotion
        if expression == self._playback_expression:
            return
        selected = expression if expression is not None else self._manual_expression
        if selected is None:
            native.ResetExpression()
        else:
            native.SetExpression(selected)
        self._playback_expression = expression

    def _prepare_playback(self, model, prepared, session):
        motion = None if self.prototype_motion else CompatibilityMotion(
            model, physics_body_ids=prepared.body_parameters if prepared is not None else ())
        playback = PlaybackEventMirror(None if motion is None else motion.speech, model_session=session)
        return motion, playback

    def _apply_mouth_pose(self, pose, playback, delta):
        mouth = self._mouth.sample(playback.mouth_level, delta)
        if playback.identity is None and mouth < .001:
            # Release the idle pose once the playback's residual is imperceptible.
            self._mouth.reset()
            return
        for name in self.descriptor.lip_parameters:
            parameter = self.model.parameters.get(name)
            if parameter is not None:
                pose[name] = parameter.default + (parameter.maximum - parameter.default) * mouth

    def handle_playback_event(self, event, *, wall_time=None):
        if self.model is None or self.render_error or self._closing:
            return False
        elapsed = time.perf_counter() - self._started if wall_time is None else wall_time
        accepted = self._playback.handle(event, wall_time=elapsed)
        if accepted:
            self._playback_event_count += 1
            if self._playback.identity is None:
                played = event.played if isinstance(event, PlaybackEvent) else event.get('played')
                if played is not True:
                    self._mouth.reset()
        return accepted

    def _close_playback(self):
        self._playback.close(wall_time=time.perf_counter() - self._started)
        self._playback_sample = _IDLE_PLAYBACK
        self._mouth.reset()

    def report(self) -> dict:
        playback = self._playback_sample
        return {'frames': self.frame_count, 'total_frames': self.total_frame_count,
                'model_generation': self.model_generation,
                'switch_failures': self.switch_failures, 'switch_error_type': self.switch_error,
                'resource_cleanup_error_type': self.resource_cleanup_error,
                'error_type': self.render_error, 'gl_vendor': self.gl_vendor,
                'gl_renderer': self.gl_renderer,
                'parameter_count': len(self.model.parameters) if self.model else 0,
                'drawable_count': len(self.model.native.GetDrawableIds()) if self.model else 0,
                'expression_count': len(self.model.native.GetExpressions()) if self.model else 0,
                'motion_groups': self.model.native.GetMotionGroups() if self.model else {},
                'physics_output_count': len(self.descriptor.physics_outputs),
                'prepared_body_parameter_count': len(self._prepared_lease.body_parameters)
                    if self._prepared_lease is not None else 0,
                'playback_event_count': self._playback_event_count,
                'playback_sample': {'speaking': playback.speaking, 'voice_position': playback.voice_position,
                    'mouth_level': playback.mouth_level},
                'samples': self._samples, 'full_animation_parity': False,
                'multi_monitor_dpi_verified': False}

    def close_renderer(self):
        """Release the model and SDK while their original context is current."""
        self._closing = True
        self._try_cleanup(self._close_playback)
        self._release_native()
        return self.resource_cleanup_error is None

    def _release_native(self):
        if not self._owns_sdk:
            return
        try:
            current = self._current_context()
        except RuntimeError:
            current = None
        if current is None:
            self.resource_cleanup_error = self.resource_cleanup_error or 'ContextUnavailable'
            return
        if self.model is not None:
            self._try_cleanup(self.model.close)
            self.model = None  # The destructor still has its OpenGL context.
        self._try_cleanup(self.module.glRelease)
        self._try_cleanup(self.module.dispose)
        with CompatibilityRenderer._sdk_lock:
            self._owns_sdk = CompatibilityRenderer._active = False
        self._gl_context = None

    def _try_cleanup(self, operation):
        try:
            operation()
        except Exception as error:
            self.resource_cleanup_error = type(error).__name__
            error.__traceback__ = None
