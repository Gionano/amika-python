"""Python drawing of immutable evaluated Cubism geometry with official shaders.

The SDK shader sources keep their Live2D notices and are supplied by the reviewed
shader loader. This independently authored renderer uses full-frame clipping
surfaces rather than translating the SDK's packed-mask renderer. Enhanced blend
modes and offscreen objects fail admission; Core evaluation is never performed.
"""

from dataclasses import dataclass
import ctypes
import math
import re
import threading
from types import MappingProxyType

import numpy as np
from OpenGL import GL

from .native_core import (BufferedDrawableSnapshot, DrawableSnapshot,
                          native_drawable_layout)


SHADERS = frozenset({"VertShaderSrc.vert", "FragShaderSrc.frag",
    "VertShaderSrcMasked.vert", "FragShaderSrcMask.frag",
    "FragShaderSrcMaskInverted.frag", "VertShaderSrcSetupMask.vert",
    "FragShaderSrcSetupMask.frag"})
MAX_TEXTURES = 64
MAX_TEXTURE_PIXELS = 128 * 1024 * 1024
MAX_DIMENSION = 8192
MAX_FRAME_PIXELS = 16 * 1024 * 1024
MAX_DRAWABLES = 4096
MAX_VERTICES = 1048576
MAX_INDICES = 4194304
MAX_MASK_SOURCES = 65536
_ENABLES = (GL.GL_BLEND, GL.GL_CULL_FACE, GL.GL_DEPTH_TEST, GL.GL_STENCIL_TEST,
            GL.GL_SCISSOR_TEST, GL.GL_FRAMEBUFFER_SRGB, GL.GL_RASTERIZER_DISCARD,
            GL.GL_SAMPLE_ALPHA_TO_COVERAGE, GL.GL_SAMPLE_COVERAGE)
_INT_STATE = (GL.GL_DRAW_FRAMEBUFFER_BINDING, GL.GL_READ_FRAMEBUFFER_BINDING,
    GL.GL_CURRENT_PROGRAM, GL.GL_VERTEX_ARRAY_BINDING, GL.GL_ARRAY_BUFFER_BINDING,
    GL.GL_ELEMENT_ARRAY_BUFFER_BINDING, GL.GL_ACTIVE_TEXTURE,
    GL.GL_BLEND_SRC_RGB, GL.GL_BLEND_DST_RGB, GL.GL_BLEND_SRC_ALPHA, GL.GL_BLEND_DST_ALPHA,
    GL.GL_BLEND_EQUATION_RGB, GL.GL_BLEND_EQUATION_ALPHA, GL.GL_CULL_FACE_MODE,
    GL.GL_FRONT_FACE, GL.GL_UNPACK_ALIGNMENT, GL.GL_UNPACK_ROW_LENGTH,
    GL.GL_UNPACK_SKIP_ROWS, GL.GL_UNPACK_SKIP_PIXELS, GL.GL_PIXEL_UNPACK_BUFFER_BINDING)


class NativeGLError(RuntimeError):
    def __init__(self, code, *, owner=None):
        self.code = code
        self.owner = owner
        super().__init__(code)


def _integer(value, minimum, maximum):
    if type(value) is not int or not minimum <= value <= maximum:
        raise NativeGLError("invalid_render_input")
    return value


def _finite(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise NativeGLError("invalid_render_input")
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        raise NativeGLError("invalid_render_input") from None
    if not math.isfinite(result) or abs(result) > 1000000:
        raise NativeGLError("invalid_render_input")
    return result


@dataclass(frozen=True)
class TexturePixels:
    width: int
    height: int
    rgba: bytes

    def __post_init__(self):
        _integer(self.width, 1, MAX_DIMENSION)
        _integer(self.height, 1, MAX_DIMENSION)
        if (type(self.rgba) is not bytes or len(self.rgba) != self.width * self.height * 4
                or self.width * self.height > MAX_TEXTURE_PIXELS):
            raise NativeGLError("invalid_texture")


@dataclass(frozen=True)
class RenderStats:
    drawables_drawn: int
    mask_passes: int
    masked_drawables: int
    inverted_drawables: int
    normal_drawables: int
    additive_drawables: int
    multiply_drawables: int
    triangles: int
    framebuffer: int
    viewport: tuple[int, int, int, int]
    state_restored: bool = True


@dataclass(frozen=True)
class _PackedFrame:
    drawables: tuple
    ordered: tuple
    vertices: bytes
    indices: bytes
    meshes: tuple
    limits: tuple
    native: bool


class _DrawState:
    """Shadow only this draw's writes; caller/Qt state is never assumed."""

    def __init__(self, gl, calls=None):
        self.gl = gl
        self.calls = gl if calls is None else calls
        self.program = self.framebuffer = self.viewport = self.blend = self.cull = None
        self.active_texture = None
        self.textures, self.samplers, self.attributes, self.uniforms = {}, {}, {}, {}
        self.enabled_attributes = set()

    def target(self, framebuffer, viewport):
        if framebuffer != self.framebuffer:
            self.gl.glBindFramebuffer(GL.GL_FRAMEBUFFER, framebuffer)
            self.framebuffer = framebuffer
        if viewport != self.viewport:
            self.gl.glViewport(*viewport)
            self.viewport = viewport

    def blending(self, value):
        if value != self.blend:
            self.gl.glBlendFuncSeparate(*value)
            self.blend = value

    def texture(self, unit, value):
        if self.textures.get(unit) != value:
            active = GL.GL_TEXTURE0 + unit
            if active != self.active_texture:
                self.gl.glActiveTexture(active)
                self.active_texture = active
            self.gl.glBindTexture(GL.GL_TEXTURE_2D, value)
            self.textures[unit] = value
        if self.samplers.get(unit) != 0:
            self.gl.glBindSampler(unit, 0)
            self.samplers[unit] = 0

    def uniform(self, program, location, method, value):
        key = (program, location)
        if self.uniforms.get(key) != value:
            if method == "matrix":
                self.calls.glUniformMatrix4fv(location, 1, GL.GL_FALSE, value)
            elif method == "integer":
                self.calls.glUniform1i(location, value)
            else:
                self.calls.glUniform4f(location, *(float(part) for part in value))
            self.uniforms[key] = value


def _scalar(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(value[0])


def _base_vertex_function(gl):
    """Use the desktop core entry point only on a proven GL 3.2+ context."""
    try:
        version = gl.glGetString(GL.GL_VERSION)
        if type(version) is bytes:
            version = version.decode("ascii")
        if type(version) is not str:
            return None
        match = re.match(r"^([1-9][0-9]*)\.([0-9]+)(?:[. ]|$)", version)
        if match is None or tuple(int(part) for part in match.groups()) < (3, 2):
            return None
        function = getattr(gl, "glDrawElementsBaseVertex", None)
        # PyOpenGL exposes unresolved entry points as callable objects whose
        # truth value is false. Availability is local to this owned context.
        return function if callable(function) and bool(function) else None
    except (AttributeError, TypeError, ValueError, UnicodeError):
        return None


def _drawing_calls(gl):
    if gl is GL:
        from .native_gl_calls import create_qt_gl_calls
        calls = create_qt_gl_calls()
        if calls is not None:
            return calls
    return gl


class _State:
    """Snapshot only the state touched by upload/drawing/owned cleanup."""

    def __init__(self, gl):
        self.ints = {key: _scalar(gl.glGetIntegerv(key)) for key in _INT_STATE}
        self.viewport = tuple(int(v) for v in gl.glGetIntegerv(GL.GL_VIEWPORT))
        self.color = tuple(float(v) for v in gl.glGetFloatv(GL.GL_COLOR_CLEAR_VALUE))
        self.color_mask = tuple(bool(v) for v in gl.glGetBooleanv(GL.GL_COLOR_WRITEMASK))
        self.enabled = {key: bool(gl.glIsEnabled(key)) for key in _ENABLES}
        self.textures = {}
        self.samplers = {}
        try:
            for unit in (0, 1):
                gl.glActiveTexture(GL.GL_TEXTURE0 + unit)
                self.textures[unit] = _scalar(gl.glGetIntegerv(GL.GL_TEXTURE_BINDING_2D))
                self.samplers[unit] = _scalar(gl.glGetIntegeri_v(GL.GL_SAMPLER_BINDING, unit))
        finally:
            gl.glActiveTexture(self.ints[GL.GL_ACTIVE_TEXTURE])

    def restore(self, gl):
        gl.glBindFramebuffer(GL.GL_DRAW_FRAMEBUFFER, self.ints[GL.GL_DRAW_FRAMEBUFFER_BINDING])
        gl.glBindFramebuffer(GL.GL_READ_FRAMEBUFFER, self.ints[GL.GL_READ_FRAMEBUFFER_BINDING])
        gl.glViewport(*self.viewport)
        gl.glUseProgram(self.ints[GL.GL_CURRENT_PROGRAM])
        gl.glBindVertexArray(self.ints[GL.GL_VERTEX_ARRAY_BINDING])
        gl.glBindBuffer(GL.GL_ARRAY_BUFFER, self.ints[GL.GL_ARRAY_BUFFER_BINDING])
        # Element binding is VAO state; bind only on the saved owning VAO.
        gl.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, self.ints[GL.GL_ELEMENT_ARRAY_BUFFER_BINDING])
        gl.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, self.ints[GL.GL_PIXEL_UNPACK_BUFFER_BINDING])
        for key in (GL.GL_UNPACK_ALIGNMENT, GL.GL_UNPACK_ROW_LENGTH,
                    GL.GL_UNPACK_SKIP_ROWS, GL.GL_UNPACK_SKIP_PIXELS):
            gl.glPixelStorei(key, self.ints[key])
        for unit in (0, 1):
            gl.glActiveTexture(GL.GL_TEXTURE0 + unit)
            gl.glBindTexture(GL.GL_TEXTURE_2D, self.textures[unit])
            gl.glBindSampler(unit, self.samplers[unit])
        gl.glActiveTexture(self.ints[GL.GL_ACTIVE_TEXTURE])
        gl.glBlendFuncSeparate(*(self.ints[key] for key in (
            GL.GL_BLEND_SRC_RGB, GL.GL_BLEND_DST_RGB, GL.GL_BLEND_SRC_ALPHA, GL.GL_BLEND_DST_ALPHA)))
        gl.glBlendEquationSeparate(self.ints[GL.GL_BLEND_EQUATION_RGB], self.ints[GL.GL_BLEND_EQUATION_ALPHA])
        gl.glCullFace(self.ints[GL.GL_CULL_FACE_MODE])
        gl.glFrontFace(self.ints[GL.GL_FRONT_FACE])
        gl.glClearColor(*self.color)
        gl.glColorMask(*self.color_mask)
        for key, value in self.enabled.items():
            (gl.glEnable if value else gl.glDisable)(key)


class NativeGLRenderer:
    """One GL-context/thread owner; close failures retain resources for retry."""

    def __init__(self, textures, shader_sources, *, gl=None, context_check=None):
        self.gl = gl or GL
        self._thread = threading.current_thread()
        if context_check is None:
            from PySide6.QtGui import QOpenGLContext
            context = QOpenGLContext.currentContext()
            if context is None or not context.isValid():
                raise NativeGLError("context_unavailable")
            def context_check():
                return context.isValid() and QOpenGLContext.currentContext() == context
        self._context_check = context_check
        self._closed = False
        self._textures = []
        self._programs = {}
        self._shaders = []
        self._vao = self._vbo = self._ibo = self._mask_fbo = self._mask_texture = 0
        self._mask_size = None
        self._locations = {}
        self._packed_frame = None
        self._uploaded_frame = None
        self._calls = self.gl
        self._base_vertex_draw = None
        self._ensure_context()
        if type(textures) not in (tuple, list):
            raise NativeGLError("invalid_texture")
        textures = tuple(textures)
        if (not 1 <= len(textures) <= MAX_TEXTURES
                or any(not isinstance(t, TexturePixels) for t in textures)
                or sum(t.width * t.height for t in textures) > MAX_TEXTURE_PIXELS):
            raise NativeGLError("invalid_texture")
        if (not hasattr(shader_sources, "keys") or set(shader_sources) != SHADERS
                or any(type(v) is not str or not 1 <= len(v.encode("utf-8")) <= 65536
                       for v in shader_sources.values())):
            raise NativeGLError("invalid_shaders")
        self.shader_sources = MappingProxyType(dict(shader_sources))
        state = _State(self.gl)
        try:
            self._calls = _drawing_calls(self.gl)
            if _base_vertex_function(self.gl) is not None:
                self._base_vertex_draw = self._calls.glDrawElementsBaseVertex
            self._vao = self._create("glGenVertexArrays")
            self._vbo = self._create("glGenBuffers")
            self._ibo = self._create("glGenBuffers")
            for image in textures:
                texture = self._create("glGenTextures")
                self._textures.append(texture)
                self._upload_texture(texture, image)
            pairs = {
                "normal": ("VertShaderSrc.vert", "FragShaderSrc.frag"),
                "masked": ("VertShaderSrcMasked.vert", "FragShaderSrcMask.frag"),
                "inverted": ("VertShaderSrcMasked.vert", "FragShaderSrcMaskInverted.frag"),
                "mask": ("VertShaderSrcSetupMask.vert", "FragShaderSrcSetupMask.frag"),
            }
            for name, pair in pairs.items():
                self._program(name, pair)
            self._error()
        except Exception as error:
            cleaned = self._release_resources()
            if cleaned:
                cleaned = self._release_calls()
            code = (error.code if isinstance(error, NativeGLError) else
                    "memory_exhausted" if isinstance(error, MemoryError) else "gl_initialization")
            raise NativeGLError(code, owner=None if cleaned else self) from None
        finally:
            self._restore(state)

    def _ensure_context(self):
        if threading.current_thread() is not self._thread:
            raise NativeGLError("wrong_thread")
        try:
            valid = self._context_check()
        except Exception:
            valid = False
        if not valid:
            raise NativeGLError("context_unavailable", owner=self)
        if self._closed:
            raise NativeGLError("renderer_closed")

    def _error(self):
        if self.gl.glGetError() != GL.GL_NO_ERROR:
            raise NativeGLError("gl_error")

    def _restore(self, state):
        try:
            state.restore(self.gl)
            self._error()
            restored = _State(self.gl)
            if vars(restored) != vars(state):
                raise NativeGLError("state_restore_failed", owner=self)
        except NativeGLError:
            raise NativeGLError("state_restore_failed", owner=self) from None
        except Exception:
            raise NativeGLError("state_restore_failed", owner=self) from None

    def _create(self, method):
        value = _scalar(getattr(self.gl, method)(1))
        if value <= 0:
            raise NativeGLError("gl_allocation")
        return value

    def _upload_texture(self, texture, image):
        gl = self.gl
        gl.glActiveTexture(GL.GL_TEXTURE0)
        gl.glBindTexture(GL.GL_TEXTURE_2D, texture)
        gl.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, 0)
        gl.glPixelStorei(GL.GL_UNPACK_ALIGNMENT, 1)
        for key in (GL.GL_UNPACK_ROW_LENGTH, GL.GL_UNPACK_SKIP_ROWS, GL.GL_UNPACK_SKIP_PIXELS):
            gl.glPixelStorei(key, 0)
        gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
        gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
        gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
        gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
        gl.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, image.width, image.height,
                        0, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, image.rgba)
        self._error()

    def _program(self, name, pair):
        gl = self.gl
        program = int(gl.glCreateProgram())
        if program <= 0:
            raise NativeGLError("gl_allocation")
        self._programs[name] = program
        for stage, filename in zip((GL.GL_VERTEX_SHADER, GL.GL_FRAGMENT_SHADER), pair):
            shader = int(gl.glCreateShader(stage))
            if shader <= 0:
                raise NativeGLError("gl_allocation")
            self._shaders.append(shader)
            gl.glShaderSource(shader, self.shader_sources[filename])
            gl.glCompileShader(shader)
            if not gl.glGetShaderiv(shader, GL.GL_COMPILE_STATUS):
                raise NativeGLError("shader_compile")
            gl.glAttachShader(program, shader)
        gl.glLinkProgram(program)
        if not gl.glGetProgramiv(program, GL.GL_LINK_STATUS):
            raise NativeGLError("shader_link")
        keys = ["a_position", "a_texCoord", "s_texture0", "u_baseColor"]
        keys += ["u_clipMatrix", "u_channelFlag"] if name == "mask" else ["u_matrix", "u_multiplyColor", "u_screenColor"]
        if name in ("masked", "inverted"):
            keys += ["u_clipMatrix", "u_channelFlag", "s_texture1"]
        locations = {}
        for key in keys:
            function = gl.glGetAttribLocation if key.startswith("a_") else gl.glGetUniformLocation
            locations[key] = int(function(program, key))
            if locations[key] < 0:
                raise NativeGLError("shader_interface")
        self._locations[name] = locations

    def _admit(self, drawables, matrix, framebuffer, viewport, offscreen_count):
        _integer(offscreen_count, 0, MAX_DRAWABLES)
        if offscreen_count:
            raise NativeGLError("unsupported_offscreen")
        if type(drawables) is not tuple or not 1 <= len(drawables) <= MAX_DRAWABLES:
            raise NativeGLError("invalid_render_input")
        if type(matrix) not in (tuple, list) or len(matrix) != 16:
            raise NativeGLError("invalid_render_input")
        matrix = tuple(_finite(v) for v in matrix)
        if any(matrix[i] != v for i, v in ((3, 0), (7, 0), (11, 0), (15, 1))):
            raise NativeGLError("unsupported_projection")
        _integer(framebuffer, 0, 0x7fffffff)
        if type(viewport) not in (tuple, list) or len(viewport) != 4:
            raise NativeGLError("invalid_render_input")
        viewport = tuple(_integer(v, 0 if i < 2 else 1, MAX_DIMENSION) for i, v in enumerate(viewport))
        if viewport[2] * viewport[3] > MAX_FRAME_PIXELS:
            raise NativeGLError("invalid_render_input")
        limits = (MAX_DRAWABLES, MAX_VERTICES, MAX_INDICES, MAX_MASK_SOURCES, len(self._textures))
        layouts = tuple(native_drawable_layout(d) for d in drawables)
        native = all(layout is not None for layout in layouts)
        cached = self._packed_frame
        if (cached is not None and cached.drawables is drawables and cached.native
                and cached.limits == limits and native):
            return cached, matrix, viewport
        vertices = indices = masks = 0
        geometry_counts = []
        for index, (d, layout) in enumerate(zip(drawables, layouts)):
            if layout is None:
                if isinstance(d, BufferedDrawableSnapshot):
                    raise NativeGLError("invalid_render_input")
                if not isinstance(d, DrawableSnapshot) or d.index != index:
                    raise NativeGLError("invalid_render_input")
                _integer(d.index, 0, len(drawables) - 1)
                _integer(d.texture_index, 0, len(self._textures) - 1)
                _integer(d.render_order, 0, len(drawables) - 1)
                _integer(d.constant_flags, 0, 255)
                _integer(d.dynamic_flags, 0, 255)
                _integer(d.blend_mode, 0, 0x7fffffff)
                if d.blend_mode not in (0, 1, 2):
                    raise NativeGLError("unsupported_blend")
                if not 0 <= _finite(d.opacity) <= 1:
                    raise NativeGLError("invalid_render_input")
                for color in (d.multiply_color, d.screen_color):
                    if type(color) is not tuple or len(color) != 4:
                        raise NativeGLError("invalid_render_input")
                    tuple(_finite(v) for v in color)
                if any(type(value) is not tuple for value in (d.vertices, d.uvs, d.indices, d.masks)):
                    raise NativeGLError("invalid_render_input")
                vertex_count, index_count, mask_count = len(d.vertices), len(d.indices), len(d.masks)
                if vertex_count != len(d.uvs):
                    raise NativeGLError("invalid_render_input")
            else:
                # The unchanged Core copy proves exact primitive types and
                # admitted immutable container layouts. Renderer limits remain
                # local: its textures, geometry cap and supported blend modes.
                if (d.index != index or not 0 <= d.texture_index < len(self._textures)
                        or not 0 <= d.render_order < len(drawables) or not 0 <= d.opacity <= 1):
                    raise NativeGLError("invalid_render_input")
                vertex_count, index_count, mask_ids, _ = layout
                mask_count = len(mask_ids)
            if d.blend_mode not in (0, 1, 2):
                raise NativeGLError("unsupported_blend")
            if (not 0 <= vertex_count <= 65536 or not 0 <= index_count <= MAX_INDICES
                    or index_count % 3):
                raise NativeGLError("invalid_render_input")
            geometry_counts.append((vertex_count, index_count, mask_count))
            vertices += vertex_count
            indices += index_count
            masks += mask_count
            if (vertices > MAX_VERTICES or indices > MAX_INDICES
                    or masks > MAX_MASK_SOURCES):
                raise NativeGLError("invalid_render_input")
        if sorted(d.render_order for d in drawables) != list(range(len(drawables))):
            raise NativeGLError("invalid_render_input")
        packed_vertices = np.empty((vertices, 4), dtype="<f4")
        packed_indices = np.empty(indices, dtype="<u2")
        index_vertex_counts = np.empty(indices, dtype="<u4")
        packed_masks = np.empty(masks, dtype="<i4")
        packed_colors = np.empty((len(drawables), 8), dtype="<f8")
        vertex_offset = index_offset = mask_offset = 0
        meshes = []
        for index, (d, layout, counts) in enumerate(zip(drawables, layouts, geometry_counts)):
            vertex_count, index_count, mask_count = counts
            copied = None if layout is None else layout[3]
            if copied is None:
                # Foreign DTOs retain strict Python type admission. The native
                # capability proves primitive copied types, never value bounds.
                for points in (d.vertices, d.uvs):
                    for pair in points:
                        if type(pair) is not tuple or len(pair) != 2:
                            raise NativeGLError("invalid_render_input")
                        _finite(pair[0])
                        _finite(pair[1])
                for item in d.indices:
                    _integer(item, 0, vertex_count - 1)
                for item in d.masks:
                    _integer(item, 0, len(drawables) - 1)
            try:
                if copied is None:
                    position = np.asarray(d.vertices, dtype=np.float64).reshape((-1, 2))
                    uv = np.asarray(d.uvs, dtype=np.float64).reshape((-1, 2))
                    elements = np.asarray(d.indices, dtype=np.int64)
                    mask_ids = np.asarray(d.masks, dtype=np.int64)
                else:
                    sizes = (vertex_count * 8, vertex_count * 8, index_count * 2, mask_count * 4)
                    if (type(copied) is not tuple or len(copied) != 4
                            or any(type(data) is not bytes or len(data) != size
                                   for data, size in zip(copied, sizes))):
                        raise NativeGLError("invalid_render_input")
                    position = np.frombuffer(copied[0], dtype="<f4").reshape((-1, 2))
                    uv = np.frombuffer(copied[1], dtype="<f4").reshape((-1, 2))
                    elements = np.frombuffer(copied[2], dtype="<u2")
                    mask_ids = np.frombuffer(copied[3], dtype="<i4")
            except (ValueError, TypeError, OverflowError):
                raise NativeGLError("invalid_render_input") from None
            vertex_end, index_end = vertex_offset + vertex_count, index_offset + index_count
            mask_end = mask_offset + mask_count
            packed_vertices[vertex_offset:vertex_end, :2] = position
            packed_vertices[vertex_offset:vertex_end, 2:] = uv
            packed_indices[index_offset:index_end] = elements
            index_vertex_counts[index_offset:index_end] = vertex_count
            packed_masks[mask_offset:mask_end] = mask_ids
            packed_colors[index] = d.multiply_color + d.screen_color
            meshes.append((vertex_offset * 16, index_offset * 2, index_count))
            vertex_offset, index_offset, mask_offset = vertex_end, index_end, mask_end
        # Native byte views already have primitive types; check the shared
        # position/UV payload once without rebuilding Python tuple arrays.
        if (not np.isfinite(packed_vertices).all()
                or np.any(np.abs(packed_vertices) > 1000000)
                or not np.isfinite(packed_colors).all()
                or np.any(np.abs(packed_colors) > 1000000)
                or np.any(packed_indices >= index_vertex_counts)
                or np.any(packed_masks < 0) or np.any(packed_masks >= len(drawables))):
            raise NativeGLError("invalid_render_input")
        packed = _PackedFrame(drawables, tuple(sorted(drawables, key=lambda d: d.render_order)),
            packed_vertices.tobytes(), packed_indices.tobytes(), tuple(meshes), limits, native)
        self._packed_frame = packed
        return packed, matrix, viewport

    def _mask_surface(self, width, height):
        gl = self.gl
        if self._mask_fbo == 0:
            self._mask_fbo = self._create("glGenFramebuffers")
        if self._mask_texture == 0:
            self._mask_texture = self._create("glGenTextures")
        gl.glBindFramebuffer(GL.GL_FRAMEBUFFER, self._mask_fbo)
        gl.glActiveTexture(GL.GL_TEXTURE1)
        gl.glBindTexture(GL.GL_TEXTURE_2D, self._mask_texture)
        if self._mask_size != (width, height):
            gl.glBindBuffer(GL.GL_PIXEL_UNPACK_BUFFER, 0)
            gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MIN_FILTER, GL.GL_LINEAR)
            gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_MAG_FILTER, GL.GL_LINEAR)
            gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_S, GL.GL_CLAMP_TO_EDGE)
            gl.glTexParameteri(GL.GL_TEXTURE_2D, GL.GL_TEXTURE_WRAP_T, GL.GL_CLAMP_TO_EDGE)
            gl.glTexImage2D(GL.GL_TEXTURE_2D, 0, GL.GL_RGBA8, width, height, 0,
                            GL.GL_RGBA, GL.GL_UNSIGNED_BYTE, None)
            gl.glFramebufferTexture2D(GL.GL_FRAMEBUFFER, GL.GL_COLOR_ATTACHMENT0,
                                     GL.GL_TEXTURE_2D, self._mask_texture, 0)
            if gl.glCheckFramebufferStatus(GL.GL_FRAMEBUFFER) != GL.GL_FRAMEBUFFER_COMPLETE:
                raise NativeGLError("mask_framebuffer")
            self._error()
            self._mask_size = (width, height)
        gl.glViewport(0, 0, width, height)

    def _mesh(self, drawable, name, matrix, packed, shadow, clip_matrix=None, model_opacity=1.0):
        gl = self.gl
        calls = self._calls
        vertex_offset, index_offset, count = packed.meshes[drawable.index]
        if not count:
            return
        program = self._programs[name]
        if shadow.program != program:
            gl.glUseProgram(program)
            shadow.program = program
        locations = self._locations[name]
        for key, offset in (("a_position", 0), ("a_texCoord", 8)):
            location = locations[key]
            if location not in shadow.enabled_attributes:
                gl.glEnableVertexAttribArray(location)
                shadow.enabled_attributes.add(location)
            pointer = offset if self._base_vertex_draw is not None else vertex_offset + offset
            if shadow.attributes.get(location) != pointer:
                gl.glVertexAttribPointer(location, 2, GL.GL_FLOAT, GL.GL_FALSE,
                                         16, ctypes.c_void_p(pointer))
                shadow.attributes[location] = pointer
        shadow.texture(0, self._textures[drawable.texture_index])
        shadow.uniform(program, locations["s_texture0"], "integer", 0)
        if name == "mask":
            shadow.uniform(program, locations["u_clipMatrix"], "matrix", matrix)
            shadow.uniform(program, locations["u_baseColor"], "color", (-1.0, -1.0, 1.0, 1.0))
            shadow.uniform(program, locations["u_channelFlag"], "color", (1.0, 0.0, 0.0, 0.0))
        else:
            shadow.uniform(program, locations["u_matrix"], "matrix", matrix)
            shadow.uniform(program, locations["u_baseColor"], "color",
                (1.0, 1.0, 1.0, drawable.opacity * model_opacity))
            shadow.uniform(program, locations["u_multiplyColor"], "color", drawable.multiply_color)
            shadow.uniform(program, locations["u_screenColor"], "color", drawable.screen_color)
            if clip_matrix is not None:
                shadow.texture(1, self._mask_texture)
                shadow.uniform(program, locations["s_texture1"], "integer", 1)
                shadow.uniform(program, locations["u_clipMatrix"], "matrix", clip_matrix)
                shadow.uniform(program, locations["u_channelFlag"], "color", (1.0, 0.0, 0.0, 0.0))
        cull = not bool(drawable.constant_flags & 4)
        if shadow.cull is not cull:
            (gl.glEnable if cull else gl.glDisable)(GL.GL_CULL_FACE)
            shadow.cull = cull
        pointer = ctypes.c_void_p(index_offset) if calls is gl else index_offset
        if self._base_vertex_draw is None:
            calls.glDrawElements(GL.GL_TRIANGLES, count, GL.GL_UNSIGNED_SHORT, pointer)
        else:
            self._base_vertex_draw(GL.GL_TRIANGLES, count, GL.GL_UNSIGNED_SHORT,
                                   pointer, vertex_offset // 16)

    def draw(self, drawables, matrix, framebuffer, viewport, *, offscreen_count=0,
             model_opacity=1.0):
        self._ensure_context()
        model_opacity = _finite(model_opacity)
        if not 0 <= model_opacity <= 1:
            raise NativeGLError("invalid_render_input")
        packed, matrix, viewport = self._admit(drawables, matrix, framebuffer, viewport, offscreen_count)
        gl = self.gl
        state = _State(gl)
        counts = {key: 0 for key in ("drawables_drawn", "mask_passes", "masked_drawables",
            "inverted_drawables", "normal_drawables", "additive_drawables", "multiply_drawables", "triangles")}
        clip_matrix = tuple(.5 * matrix[i] + .5 * matrix[(i // 4) * 4 + 3] if i % 4 < 2 else matrix[i]
                            for i in range(16))
        try:
            gl.glBindVertexArray(self._vao)
            gl.glBindBuffer(GL.GL_ARRAY_BUFFER, self._vbo)
            gl.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, self._ibo)
            if self._uploaded_frame is not packed:
                # Failed partial uploads must never leave an old cache claiming
                # that the owned buffers still contain the previous frame.
                self._uploaded_frame = None
                gl.glBufferData(GL.GL_ARRAY_BUFFER, len(packed.vertices), packed.vertices, GL.GL_STREAM_DRAW)
                gl.glBufferData(GL.GL_ELEMENT_ARRAY_BUFFER, len(packed.indices), packed.indices, GL.GL_STREAM_DRAW)
                self._error()
                self._uploaded_frame = packed
            for key in _ENABLES:
                gl.glDisable(key)
            gl.glEnable(GL.GL_BLEND)
            gl.glColorMask(True, True, True, True)
            gl.glBlendEquationSeparate(GL.GL_FUNC_ADD, GL.GL_FUNC_ADD)
            gl.glFrontFace(GL.GL_CCW)
            gl.glCullFace(GL.GL_BACK)
            shadow = _DrawState(gl, self._calls)
            last_mask = None
            for d in packed.ordered:
                if not d.visible or d.opacity <= 0 or not packed.meshes[d.index][2]:
                    continue
                name = "normal"
                if d.masks:
                    if d.masks != last_mask:
                        self._mask_surface(viewport[2], viewport[3])
                        # _mask_surface writes these bindings directly. Record
                        # those exact writes before foreground cache decisions.
                        shadow.framebuffer = self._mask_fbo
                        shadow.viewport = (0, 0, viewport[2], viewport[3])
                        shadow.active_texture = GL.GL_TEXTURE1
                        shadow.textures[1] = self._mask_texture
                        gl.glClearColor(1.0, 1.0, 1.0, 1.0)
                        gl.glClear(GL.GL_COLOR_BUFFER_BIT)
                        shadow.blending((GL.GL_ZERO, GL.GL_ONE_MINUS_SRC_COLOR,
                                         GL.GL_ZERO, GL.GL_ONE_MINUS_SRC_ALPHA))
                        for source in d.masks:
                            self._mesh(drawables[source], "mask", matrix, packed, shadow)
                        last_mask = d.masks
                        counts["mask_passes"] += 1
                    counts["masked_drawables"] += 1
                    name = "inverted" if d.constant_flags & 8 else "masked"
                    if name == "inverted":
                        counts["inverted_drawables"] += 1
                shadow.target(framebuffer, viewport)
                if d.blend_mode == 0:
                    shadow.blending((GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA,
                                     GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA))
                    counts["normal_drawables"] += 1
                elif d.blend_mode == 1:
                    shadow.blending((GL.GL_ONE, GL.GL_ONE, GL.GL_ZERO, GL.GL_ONE))
                    counts["additive_drawables"] += 1
                else:
                    shadow.blending((GL.GL_DST_COLOR, GL.GL_ONE_MINUS_SRC_ALPHA,
                                     GL.GL_ZERO, GL.GL_ONE))
                    counts["multiply_drawables"] += 1
                self._mesh(d, name, matrix, packed, shadow, clip_matrix if d.masks else None, model_opacity)
                counts["drawables_drawn"] += 1
                counts["triangles"] += packed.meshes[d.index][2] // 3
            self._error()
        finally:
            self._restore(state)
        return RenderStats(**counts, framebuffer=framebuffer, viewport=viewport)

    def _release_calls(self):
        if self._calls is not self.gl:
            try:
                self._calls.close()
            except Exception:
                return False
            self._calls = self.gl
        self._base_vertex_draw = None
        return True

    def _release_resources(self):
        gl = self.gl
        # Delete programs before their attached shaders; retain each failed ID.
        for name, value in tuple(self._programs.items()):
            try:
                if gl.glIsProgram(value):
                    gl.glDeleteProgram(value)
                    self._error()
                if not gl.glIsProgram(value):
                    del self._programs[name]
            except Exception:
                pass
        for value in tuple(self._shaders):
            try:
                if gl.glIsShader(value):
                    gl.glDeleteShader(value)
                    self._error()
                if not gl.glIsShader(value):
                    self._shaders.remove(value)
            except Exception:
                pass
        for value in tuple(self._textures):
            try:
                gl.glDeleteTextures(1, [value])
                self._error()
                if not gl.glIsTexture(value):
                    self._textures.remove(value)
            except Exception:
                pass
        for name, delete, inspect in (("_mask_fbo", "glDeleteFramebuffers", "glIsFramebuffer"),
            ("_mask_texture", "glDeleteTextures", "glIsTexture"),
            ("_vao", "glDeleteVertexArrays", "glIsVertexArray"),
            ("_vbo", "glDeleteBuffers", "glIsBuffer"), ("_ibo", "glDeleteBuffers", "glIsBuffer")):
            value = getattr(self, name)
            if value:
                try:
                    getattr(gl, delete)(1, [value])
                    self._error()
                    if not getattr(gl, inspect)(value):
                        setattr(self, name, 0)
                except Exception:
                    pass
        return not (self._programs or self._shaders or self._textures or self._mask_fbo
                    or self._mask_texture or self._vao or self._vbo or self._ibo)

    def _detach_owned_bindings(self, state):
        """Deletion cannot restore a saved binding to the resource being deleted.

        This matters after a previous restoration failure left our objects
        current. Other caller bindings remain exactly as captured.
        """
        owned_buffers = {self._vbo, self._ibo} - {0}
        for key in (GL.GL_ARRAY_BUFFER_BINDING, GL.GL_ELEMENT_ARRAY_BUFFER_BINDING,
                    GL.GL_PIXEL_UNPACK_BUFFER_BINDING):
            if state.ints[key] in owned_buffers:
                state.ints[key] = 0
        if self._vao and state.ints[GL.GL_VERTEX_ARRAY_BINDING] == self._vao:
            try:
                self.gl.glBindVertexArray(0)
                default_element = _scalar(self.gl.glGetIntegerv(GL.GL_ELEMENT_ARRAY_BUFFER_BINDING))
            finally:
                self.gl.glBindVertexArray(self._vao)
            state.ints[GL.GL_VERTEX_ARRAY_BINDING] = 0
            state.ints[GL.GL_ELEMENT_ARRAY_BUFFER_BINDING] = (
                0 if default_element in owned_buffers else default_element)
        if state.ints[GL.GL_CURRENT_PROGRAM] in self._programs.values():
            state.ints[GL.GL_CURRENT_PROGRAM] = 0
        for key in (GL.GL_DRAW_FRAMEBUFFER_BINDING, GL.GL_READ_FRAMEBUFFER_BINDING):
            if self._mask_fbo and state.ints[key] == self._mask_fbo:
                state.ints[key] = 0
        owned_textures = {*self._textures, self._mask_texture} - {0}
        for unit, value in state.textures.items():
            if value in owned_textures:
                state.textures[unit] = 0

    def close(self):
        if self._closed:
            return True
        try:
            self._ensure_context()
            state = _State(self.gl)
        except Exception:
            return False
        try:
            self._detach_owned_bindings(state)
            self._restore(state)
        except Exception:
            return False
        clean = False
        try:
            clean = self._release_resources()
        finally:
            try:
                self._restore(state)
            except NativeGLError:
                clean = False
        if clean:
            clean = self._release_calls()
        self._closed = clean
        if clean:
            self._packed_frame = self._uploaded_frame = None
        return clean
