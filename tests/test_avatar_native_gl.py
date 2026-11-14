"""Deterministic GL state/resource fixtures; no Core, window, or GPU context."""

from dataclasses import replace
import ctypes
import struct
from threading import Thread

from OpenGL import GL
import pytest

from amika.avatar.native_core import BufferedDrawableSnapshot, DrawableSnapshot
from amika.avatar.native_gl import (NativeGLRenderer, NativeGLError, TexturePixels,
                                    SHADERS, _State, _ENABLES, _INT_STATE)


MATRIX = (1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1., 0., 0., 0., 0., 1.)
VIEWPORT = (2, 4, 420, 620)


class FakeGL:
    def __init__(self):
        self.ints = {key: 0 for key in _INT_STATE}
        self.ints.update({GL.GL_DRAW_FRAMEBUFFER_BINDING: 41,
            GL.GL_READ_FRAMEBUFFER_BINDING: 42, GL.GL_CURRENT_PROGRAM: 0,
            GL.GL_VERTEX_ARRAY_BINDING: 43, GL.GL_ARRAY_BUFFER_BINDING: 44,
            GL.GL_ELEMENT_ARRAY_BUFFER_BINDING: 45, GL.GL_ACTIVE_TEXTURE: GL.GL_TEXTURE3,
            GL.GL_BLEND_SRC_RGB: GL.GL_SRC_ALPHA, GL.GL_BLEND_DST_RGB: GL.GL_ONE,
            GL.GL_BLEND_SRC_ALPHA: GL.GL_ZERO, GL.GL_BLEND_DST_ALPHA: GL.GL_ONE,
            GL.GL_BLEND_EQUATION_RGB: GL.GL_FUNC_REVERSE_SUBTRACT,
            GL.GL_BLEND_EQUATION_ALPHA: GL.GL_FUNC_SUBTRACT,
            GL.GL_CULL_FACE_MODE: GL.GL_FRONT, GL.GL_FRONT_FACE: GL.GL_CW,
            GL.GL_UNPACK_ALIGNMENT: 8, GL.GL_UNPACK_ROW_LENGTH: 8,
            GL.GL_UNPACK_SKIP_ROWS: 3, GL.GL_UNPACK_SKIP_PIXELS: 4,
            GL.GL_PIXEL_UNPACK_BUFFER_BINDING: 46})
        self.viewport = (7, 8, 91, 92)
        self.clear = (.1, .2, .3, .4)
        self.color_mask = (False, True, False, True)
        self.enabled = {key: bool(i % 2) for i, key in enumerate(_ENABLES)}
        self.textures = {0: 47, 1: 48, 3: 49}
        self.samplers = {0: 51, 1: 52}
        self.elements = {43: 45, 0: 79}
        self.next_id = 100
        self.resources = {kind: set() for kind in ("Program", "Shader", "Texture", "Framebuffer", "VertexArray", "Buffer")}
        self.calls = []
        self.draws = []
        self.vertex_data = b""
        self.element_data = b""
        self.attribute_pointers = {}
        self.attribute_calls = []
        self.version = b"2.1 fixture"
        self.buffer_uploads = []
        self.compiled = self.linked = True
        self.complete = True
        self.fail_delete = set()
        self.raise_draw = False
        self.uniforms = []

    def _new(self, kind):
        self.next_id += 1
        self.resources[kind].add(self.next_id)
        return self.next_id

    def glGetIntegerv(self, key):
        if key == GL.GL_VIEWPORT:
            return self.viewport
        if key == GL.GL_TEXTURE_BINDING_2D:
            return self.textures.get(self.ints[GL.GL_ACTIVE_TEXTURE] - GL.GL_TEXTURE0, 0)
        return self.ints[key]

    def glGetFloatv(self, key):
        return self.clear

    def glGetBooleanv(self, key):
        return self.color_mask

    def glGetIntegeri_v(self, key, unit):
        return self.samplers[unit]

    def glIsEnabled(self, key):
        return self.enabled[key]

    def glEnable(self, key):
        self.enabled[key] = True

    def glDisable(self, key):
        self.enabled[key] = False

    def glActiveTexture(self, unit):
        self.ints[GL.GL_ACTIVE_TEXTURE] = unit

    def glBindTexture(self, target, value):
        self.textures[self.ints[GL.GL_ACTIVE_TEXTURE] - GL.GL_TEXTURE0] = value

    def glBindSampler(self, unit, value):
        self.samplers[unit] = value

    def glBindFramebuffer(self, target, value):
        if target in (GL.GL_FRAMEBUFFER, GL.GL_DRAW_FRAMEBUFFER):
            self.ints[GL.GL_DRAW_FRAMEBUFFER_BINDING] = value
        if target in (GL.GL_FRAMEBUFFER, GL.GL_READ_FRAMEBUFFER):
            self.ints[GL.GL_READ_FRAMEBUFFER_BINDING] = value

    def glBindVertexArray(self, value):
        self.elements[self.ints[GL.GL_VERTEX_ARRAY_BINDING]] = self.ints[GL.GL_ELEMENT_ARRAY_BUFFER_BINDING]
        self.ints[GL.GL_VERTEX_ARRAY_BINDING] = value
        self.ints[GL.GL_ELEMENT_ARRAY_BUFFER_BINDING] = self.elements.get(value, 0)

    def glBindBuffer(self, target, value):
        key = {GL.GL_ARRAY_BUFFER: GL.GL_ARRAY_BUFFER_BINDING,
               GL.GL_ELEMENT_ARRAY_BUFFER: GL.GL_ELEMENT_ARRAY_BUFFER_BINDING,
               GL.GL_PIXEL_UNPACK_BUFFER: GL.GL_PIXEL_UNPACK_BUFFER_BINDING}[target]
        self.ints[key] = value
        if target == GL.GL_ELEMENT_ARRAY_BUFFER:
            self.elements[self.ints[GL.GL_VERTEX_ARRAY_BINDING]] = value

    def glPixelStorei(self, key, value):
        self.ints[key] = value

    def glViewport(self, *value):
        self.viewport = value

    def glUseProgram(self, value):
        self.ints[GL.GL_CURRENT_PROGRAM] = value

    def glBlendFuncSeparate(self, *values):
        for key, value in zip((GL.GL_BLEND_SRC_RGB, GL.GL_BLEND_DST_RGB,
                               GL.GL_BLEND_SRC_ALPHA, GL.GL_BLEND_DST_ALPHA), values):
            self.ints[key] = value

    def glBlendEquationSeparate(self, rgb, alpha):
        self.ints[GL.GL_BLEND_EQUATION_RGB] = rgb
        self.ints[GL.GL_BLEND_EQUATION_ALPHA] = alpha

    def glFrontFace(self, value):
        self.ints[GL.GL_FRONT_FACE] = value

    def glCullFace(self, value):
        self.ints[GL.GL_CULL_FACE_MODE] = value

    def glClearColor(self, *value):
        self.clear = value

    def glColorMask(self, *value):
        self.color_mask = value

    def glGetError(self):
        return GL.GL_NO_ERROR

    def glGetShaderiv(self, *args):
        return self.compiled

    def glGetProgramiv(self, *args):
        return self.linked

    def glGetAttribLocation(self, program, key):
        return 0 if key == "a_position" else 1

    def glGetUniformLocation(self, program, key):
        return 10 + len(key)

    def glUniform4f(self, *args):
        self.uniforms.append(args)

    def glUniformMatrix4fv(self, *args):
        self.uniforms.append(args)

    def glCheckFramebufferStatus(self, *args):
        return GL.GL_FRAMEBUFFER_COMPLETE if self.complete else GL.GL_FRAMEBUFFER_INCOMPLETE_ATTACHMENT

    def glBufferData(self, target, size, data, mode):
        self.buffer_uploads.append((target, size, data))
        if target == GL.GL_ARRAY_BUFFER:
            self.vertex_data = data
        elif target == GL.GL_ELEMENT_ARRAY_BUFFER:
            self.element_data = data

    def glVertexAttribPointer(self, location, size, kind, normalized, stride, pointer):
        self.attribute_pointers[location] = (stride, pointer.value or 0)
        self.attribute_calls.append((location, stride, pointer.value or 0))

    def glGetString(self, name):
        assert name == GL.GL_VERSION
        return self.version

    def glClear(self, *args):
        self.calls.append(("clear", self.clear, self.ints[GL.GL_DRAW_FRAMEBUFFER_BINDING]))

    def glTexImage2D(self, *args):
        self.calls.append(("upload", args[3], args[4], args[-1], self.ints[GL.GL_UNPACK_ALIGNMENT],
                           self.ints[GL.GL_PIXEL_UNPACK_BUFFER_BINDING]))

    def glDrawElements(self, *args):
        self._draw_elements(args, 0, False)

    def glDrawElementsBaseVertex(self, *args):
        self._draw_elements(args, args[4], True)

    def _draw_elements(self, args, base_vertex, used_base_vertex):
        if self.raise_draw:
            raise RuntimeError("fixture draw failure")
        element_offset = args[3].value or 0
        first_index = struct.unpack_from("H", self.element_data, element_offset)[0]
        position_location = self.glGetAttribLocation(self.ints[GL.GL_CURRENT_PROGRAM], "a_position")
        stride, vertex_offset = self.attribute_pointers[position_location]
        self.draws.append({"program": self.ints[GL.GL_CURRENT_PROGRAM],
            "x": struct.unpack_from("f", self.vertex_data,
                                    vertex_offset + (first_index + base_vertex) * stride)[0],
            "base_vertex": base_vertex, "used_base_vertex": used_base_vertex,
            "element_offset": element_offset,
            "texture0": self.textures[0],
            "fbo": self.ints[GL.GL_DRAW_FRAMEBUFFER_BINDING],
            "viewport": self.viewport, "blend": tuple(self.ints[key] for key in (
                GL.GL_BLEND_SRC_RGB, GL.GL_BLEND_DST_RGB, GL.GL_BLEND_SRC_ALPHA, GL.GL_BLEND_DST_ALPHA))})

    def __getattr__(self, name):
        if name.startswith("glGen"):
            kind = {"Textures": "Texture", "Buffers": "Buffer", "Framebuffers": "Framebuffer", "VertexArrays": "VertexArray"}[name[5:]]
            return lambda count: self._new(kind)
        if name.startswith("glCreate"):
            return lambda *args: self._new(name[8:])
        if name.startswith("glDelete"):
            kind = {"Textures": "Texture", "Buffers": "Buffer", "Framebuffers": "Framebuffer", "VertexArrays": "VertexArray"}.get(name[8:], name[8:])

            def delete(*args):
                values = args[1] if len(args) == 2 else (args[0],)
                for value in values:
                    if value in self.fail_delete:
                        raise RuntimeError("fixture delete failure")
                    self.resources[kind].discard(value)
            return delete
        if name.startswith("glIs"):
            return lambda value: value in self.resources[name[4:]]
        return lambda *args: None


def drawable(index=0, *, order=None, mode=0, masks=(), inverted=False, visible=True):
    return DrawableSnapshot(index, f"d{index}", 0, 4 | (8 if inverted else 0),
        1 if visible else 0, 1., index if order is None else order,
        ((float(index), 0.), (float(index) + .1, 0.), (float(index), .1)),
        ((0., 0.), (1., 0.), (0., 1.)), (0, 1, 2), masks, blend_mode=mode)


def renderer(gl=None, **kwargs):
    gl = gl or FakeGL()
    shaders = {name: "fixture shader source" for name in SHADERS}
    return NativeGLRenderer((TexturePixels(1, 1, b"\xff\xff\xff\xff"),), shaders,
                            gl=gl, context_check=kwargs.pop("context_check", lambda: True), **kwargs), gl


def state(gl):
    return vars(_State(gl))


def test_initialization_uploads_straight_rgba_without_cpu_flip_and_restores_state():
    gl = FakeGL()
    before = state(gl)
    render, _ = renderer(gl)
    assert state(gl) == before
    assert gl.calls[0] == ("upload", 1, 1, b"\xff\xff\xff\xff", 1, 0)
    assert render.close() and state(gl) == before
    assert all(not values for values in gl.resources.values())


def test_core_order_and_compatible_blend_modes_preserve_caller_state():
    render, gl = renderer()
    before = state(gl)
    frame = render.draw((drawable(0, order=2), drawable(1, order=0, mode=1),
                         drawable(2, order=1, mode=2)), MATRIX, 72, VIEWPORT)
    assert [d["x"] for d in gl.draws] == [1., 2., 0.]
    assert all(d["fbo"] == 72 and d["viewport"] == VIEWPORT for d in gl.draws)
    assert gl.draws[0]["blend"] == (GL.GL_ONE, GL.GL_ONE, GL.GL_ZERO, GL.GL_ONE)
    assert gl.draws[1]["blend"] == (GL.GL_DST_COLOR, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ZERO, GL.GL_ONE)
    assert gl.draws[2]["blend"] == (GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA, GL.GL_ONE, GL.GL_ONE_MINUS_SRC_ALPHA)
    assert frame.drawables_drawn == frame.triangles == 3
    assert frame.normal_drawables == frame.additive_drawables == frame.multiply_drawables == 1
    assert state(gl) == before and render.close()


@pytest.mark.parametrize("inverted", [False, True])
def test_mask_sources_are_drawn_even_hidden_and_use_separate_full_frame_target(inverted):
    render, gl = renderer()
    before = state(gl)
    frame = render.draw((drawable(0, visible=False), drawable(1, masks=(0,), inverted=inverted)),
                        MATRIX, 72, VIEWPORT)
    assert len(gl.draws) == 2 and gl.draws[0]["program"] == render._programs["mask"]
    assert gl.draws[0]["fbo"] == render._mask_fbo and gl.draws[0]["viewport"] == (0, 0, 420, 620)
    assert gl.draws[0]["blend"] == (GL.GL_ZERO, GL.GL_ONE_MINUS_SRC_COLOR, GL.GL_ZERO, GL.GL_ONE_MINUS_SRC_ALPHA)
    assert gl.draws[1]["fbo"] == 72
    assert gl.draws[1]["program"] == render._programs["inverted" if inverted else "masked"]
    assert frame.mask_passes == frame.masked_drawables == 1
    assert frame.inverted_drawables == int(inverted)
    assert ("clear", (1., 1., 1., 1.), render._mask_fbo) in gl.calls
    assert state(gl) == before and render.close()


def test_model_opacity_multiplies_foreground_alpha_without_changing_mask_setup():
    render, gl = renderer()
    before = state(gl)
    frame = render.draw((drawable(0, visible=False),
        replace(drawable(1, masks=(0,)), opacity=.5)), MATRIX, 72, VIEWPORT,
        model_opacity=.4)
    assert frame.mask_passes == frame.drawables_drawn == 1
    assert (render._locations["mask"]["u_baseColor"], -1., -1., 1., 1.) in gl.uniforms
    foreground = [value for value in gl.uniforms if len(value) == 5
        and value[0] == render._locations["masked"]["u_baseColor"]
        and value[1:4] == (1., 1., 1.)]
    assert foreground[-1][-1] == pytest.approx(.2)
    assert state(gl) == before and render.close()


@pytest.mark.parametrize("opacity", [True, -1, 1.01, float("nan"), float("inf"), "0.5"])
def test_invalid_model_opacity_refuses_drawing_before_gl_state_mutation(opacity):
    render, gl = renderer()
    before = state(gl)
    with pytest.raises(NativeGLError):
        render.draw((drawable(),), MATRIX, 72, VIEWPORT, model_opacity=opacity)
    assert not gl.draws and state(gl) == before and render.close()


def test_adjacent_mask_sets_reuse_surface_and_resize_reallocates():
    render, gl = renderer()
    values = (drawable(0, visible=False), drawable(1, masks=(0,)), drawable(2, masks=(0,)))
    assert render.draw(values, MATRIX, 72, VIEWPORT).mask_passes == 1
    assert render._mask_size == (420, 620)
    first = render._mask_texture
    render.draw(values, MATRIX, 72, (0, 0, 240, 320))
    assert render._mask_size == (240, 320) and render._mask_texture == first
    assert render.close()


@pytest.mark.parametrize("changed,code", [
    ({"offscreen_count": 1}, "unsupported_offscreen"),
    ({"drawables": (drawable(mode=3),)}, "unsupported_blend"),
    ({"drawables": (drawable(mode=0x100),)}, "unsupported_blend"),
    ({"drawables": (replace(drawable(), texture_index=1),)}, "invalid_render_input"),
    ({"drawables": (replace(drawable(), indices=(0, 1, 3)),)}, "invalid_render_input"),
    ({"drawables": (replace(drawable(), masks=(1,)),)}, "invalid_render_input"),
    ({"drawables": (replace(drawable(), vertices=[]),)}, "invalid_render_input"),
    ({"drawables": (replace(drawable(), opacity=float("nan")),)}, "invalid_render_input"),
    ({"drawables": (replace(drawable(), multiply_color=(1., 1., float("inf"), 1.)),)}, "invalid_render_input"),
    ({"matrix": MATRIX[:-1] + (0.,)}, "unsupported_projection"),
    ({"viewport": (0, 0, 8192, 8192)}, "invalid_render_input"),
])
def test_invalid_or_unsupported_frame_fails_before_drawing(changed, code):
    render, gl = renderer()
    before = state(gl)
    values = {"drawables": (drawable(),), "matrix": MATRIX, "framebuffer": 72,
              "viewport": VIEWPORT, "offscreen_count": 0}
    values.update(changed)
    with pytest.raises(NativeGLError) as error:
        render.draw(**values)
    assert error.value.code == code and not gl.draws and state(gl) == before
    assert render.close()


def test_draw_failure_restores_state_and_owned_resources_remain_closeable():
    render, gl = renderer()
    before = state(gl)
    gl.raise_draw = True
    with pytest.raises(RuntimeError, match="fixture draw"):
        render.draw((drawable(),), MATRIX, 72, VIEWPORT)
    assert state(gl) == before and render.close()


def test_incomplete_mask_framebuffer_refuses_draw_and_retains_cleanup_ownership():
    render, gl = renderer()
    before = state(gl)
    gl.complete = False
    with pytest.raises(NativeGLError) as error:
        render.draw((drawable(0), drawable(1, masks=(0,))), MATRIX, 72, VIEWPORT)
    assert error.value.code == "mask_framebuffer" and state(gl) == before
    assert render.close()


@pytest.mark.parametrize("failure", ["compiled", "linked"])
def test_shader_failure_disposes_partial_allocations_and_restores_state(failure):
    gl = FakeGL()
    before = state(gl)
    setattr(gl, failure, False)
    with pytest.raises(NativeGLError) as error:
        renderer(gl)
    assert error.value.code == ("shader_compile" if failure == "compiled" else "shader_link")
    assert error.value.owner is None and state(gl) == before
    assert all(not values for values in gl.resources.values())


@pytest.mark.parametrize("stage", ["helper", "upload", "shader"])
def test_initialization_memory_exhaustion_is_bounded_and_confirms_partial_cleanup(monkeypatch, stage):
    from amika.avatar import native_gl
    gl = FakeGL()
    before = state(gl)
    def exhausted(*args):
        raise MemoryError("private fixture payload " * 1000)
    if stage == "helper":
        monkeypatch.setattr(native_gl, "_drawing_calls", exhausted)
    else:
        helper = HotCallSpy(gl)
        monkeypatch.setattr(native_gl, "_drawing_calls", lambda value: helper)
        monkeypatch.setattr(gl, "glTexImage2D" if stage == "upload" else "glShaderSource", exhausted)
    with pytest.raises(NativeGLError) as error:
        renderer(gl)
    assert error.value.code == "memory_exhausted" and error.value.owner is None
    assert str(error.value) == "memory_exhausted" and error.value.args == ("memory_exhausted",)
    assert error.value.__suppress_context__
    assert state(gl) == before and all(not values for values in gl.resources.values())
    if stage != "helper":
        assert helper.closed


@pytest.mark.parametrize("stage", ["upload", "shader"])
@pytest.mark.parametrize("failed_cleanup", ["resource", "helper"])
def test_initialization_memory_exhaustion_keeps_owner_until_cleanup_retry(
        monkeypatch, stage, failed_cleanup):
    from amika.avatar import native_gl
    gl = FakeGL()
    before = state(gl)
    helper = HotCallSpy(gl)
    monkeypatch.setattr(native_gl, "_drawing_calls", lambda value: helper)
    if failed_cleanup == "helper":
        helper.close_failures = 1
    def exhausted(*args):
        if failed_cleanup == "resource":
            gl.fail_delete.add(min(gl.resources["Buffer"]))
        raise MemoryError("fixture allocation pressure")
    monkeypatch.setattr(gl, "glTexImage2D" if stage == "upload" else "glShaderSource", exhausted)
    with pytest.raises(NativeGLError) as error:
        renderer(gl)
    assert error.value.code == "memory_exhausted" and state(gl) == before
    owner = error.value.owner
    assert owner is not None and owner._calls is helper and not helper.closed
    if failed_cleanup == "resource":
        assert owner._vbo in gl.resources["Buffer"]
    else:
        assert all(not values for values in gl.resources.values())
    gl.fail_delete.clear()
    assert owner.close() and owner.close() and helper.closed
    assert owner._calls is gl and state(gl) == before
    assert all(not values for values in gl.resources.values())


def test_initialization_memory_error_subclass_has_the_same_safe_classification(monkeypatch):
    class AllocationError(MemoryError):
        pass
    gl = FakeGL()
    def exhausted(*args):
        raise AllocationError("fixture allocation")
    monkeypatch.setattr(gl, "glShaderSource", exhausted)
    with pytest.raises(NativeGLError) as error:
        renderer(gl)
    assert error.value.code == "memory_exhausted" and error.value.owner is None
    assert all(not values for values in gl.resources.values())


def test_state_restoration_failure_after_memory_exhaustion_still_keeps_retry_owner(monkeypatch):
    gl = FakeGL()
    viewport = gl.glViewport
    attempts = [1]
    def exhausted(*args):
        raise MemoryError("fixture allocation")
    def fail_once(*args):
        if attempts[0]:
            attempts[0] -= 1
            raise RuntimeError("fixture restoration failure")
        viewport(*args)
    monkeypatch.setattr(gl, "glTexImage2D", exhausted)
    monkeypatch.setattr(gl, "glViewport", fail_once)
    with pytest.raises(NativeGLError) as error:
        renderer(gl)
    assert error.value.code == "state_restore_failed"
    assert error.value.owner is not None and error.value.owner.close()
    assert all(not values for values in gl.resources.values())


def test_failed_owned_resource_deletion_retains_handle_for_explicit_retry():
    render, gl = renderer()
    value = render._vbo
    gl.fail_delete.add(value)
    assert not render.close() and render._vbo == value and value in gl.resources["Buffer"]
    gl.fail_delete.clear()
    assert render.close() and render.close() and render._vbo == 0
    with pytest.raises(NativeGLError) as error:
        render.draw((drawable(),), MATRIX, 72, VIEWPORT)
    assert error.value.code == "renderer_closed"


def test_wrong_thread_and_invalid_context_cannot_issue_gl_calls_or_dispose():
    available = [True]
    render, gl = renderer(context_check=lambda: available[0])
    errors = []

    def wrong_thread():
        try:
            render.draw((drawable(),), MATRIX, 72, VIEWPORT)
        except NativeGLError as error:
            errors.append(error.code)
        assert not render.close()

    thread = Thread(target=wrong_thread)
    thread.start()
    thread.join()
    assert errors == ["wrong_thread"] and not gl.draws
    available[0] = False
    assert not render.close()
    with pytest.raises(NativeGLError) as error:
        render.draw((drawable(),), MATRIX, 72, VIEWPORT)
    assert error.value.code == "context_unavailable"
    available[0] = True
    assert render.close()


@pytest.mark.parametrize("width,height,pixels", [(0, 1, b""), (True, 1, b"aaaa"),
    (1, 1, bytearray(b"aaaa")), (2, 2, b"aaaa"), (8193, 1, b"")])
def test_texture_pixels_are_immutable_exact_bounded_rgba(width, height, pixels):
    with pytest.raises(NativeGLError):
        TexturePixels(width, height, pixels)


def test_constructor_restore_failure_exposes_owner_for_retry():
    gl = FakeGL()
    original = gl.glViewport
    remaining = [1]

    def once(*args):
        if remaining[0]:
            remaining[0] -= 1
            raise RuntimeError("fixture restore failure")
        original(*args)

    gl.glViewport = once
    with pytest.raises(NativeGLError) as error:
        renderer(gl)
    assert error.value.code == "state_restore_failed"
    owner = error.value.owner
    assert owner is not None and owner._textures
    assert owner.close() and all(not values for values in gl.resources.values())


def test_cleanup_retry_releases_already_deleted_program_and_shader_ids():
    render, gl = renderer()
    gl.resources["Program"].clear()
    gl.resources["Shader"].clear()

    def cannot_delete_missing(value):
        raise RuntimeError("must inspect deferred deletion first")

    gl.glDeleteProgram = cannot_delete_missing
    gl.glDeleteShader = cannot_delete_missing
    assert render.close() and not render._programs and not render._shaders


def test_close_detaches_own_bindings_without_recreating_deleted_objects():
    render, gl = renderer()
    render.draw((drawable(0), drawable(1, masks=(0,))), MATRIX, 72, VIEWPORT)
    program = render._programs["masked"]
    gl.glUseProgram(program)
    gl.glBindVertexArray(render._vao)
    gl.glBindBuffer(GL.GL_ARRAY_BUFFER, render._vbo)
    gl.glBindBuffer(GL.GL_ELEMENT_ARRAY_BUFFER, render._ibo)
    gl.glActiveTexture(GL.GL_TEXTURE0)
    gl.glBindTexture(GL.GL_TEXTURE_2D, render._textures[0])
    gl.glActiveTexture(GL.GL_TEXTURE1)
    gl.glBindTexture(GL.GL_TEXTURE_2D, render._mask_texture)
    gl.glBindFramebuffer(GL.GL_FRAMEBUFFER, render._mask_fbo)
    assert render.close()
    assert gl.ints[GL.GL_CURRENT_PROGRAM] == gl.ints[GL.GL_VERTEX_ARRAY_BINDING] == 0
    assert gl.ints[GL.GL_DRAW_FRAMEBUFFER_BINDING] == gl.ints[GL.GL_READ_FRAMEBUFFER_BINDING] == 0
    assert gl.ints[GL.GL_ARRAY_BUFFER_BINDING] == 0
    assert gl.ints[GL.GL_ELEMENT_ARRAY_BUFFER_BINDING] == gl.elements[0] == 79
    assert gl.textures[0] == gl.textures[1] == 0
    assert all(not values for values in gl.resources.values())


def test_close_capture_failure_retains_resource_owner_and_returns_false():
    render, gl = renderer()
    original = gl.glGetIntegerv
    gl.glGetIntegerv = lambda key: (_ for _ in ()).throw(RuntimeError("fixture capture failure"))
    assert not render.close() and render._textures
    gl.glGetIntegerv = original
    assert render.close()


def test_aggregate_bounds_reject_before_element_walk(monkeypatch):
    from amika.avatar import native_gl
    render, gl = renderer()
    monkeypatch.setattr(native_gl, "MAX_INDICES", 2)
    poisoned = replace(drawable(), indices=(object(), object(), object()))
    with pytest.raises(NativeGLError) as error:
        render.draw((poisoned,), MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input" and not gl.draws
    assert render.close()


def test_duplicate_mask_sources_preserve_multiplicity_and_original_order():
    render, gl = renderer()
    before = state(gl)
    # Duplicate IDs are valid Core input and can make mask count exceed the
    # drawable count; each occurrence contributes its texture alpha.
    values = (drawable(0, visible=False), drawable(1, visible=False),
              drawable(2, masks=(1, 0, 1, 1)))
    frame = render.draw(values, MATRIX, 72, VIEWPORT)
    assert frame.mask_passes == frame.masked_drawables == frame.drawables_drawn == 1
    assert [d["x"] for d in gl.draws] == [1., 0., 1., 1., 2.]
    assert all(d["program"] == render._programs["mask"] for d in gl.draws[:-1])
    assert all(d["fbo"] == render._mask_fbo for d in gl.draws[:-1])
    assert gl.draws[-1]["program"] == render._programs["masked"]
    assert gl.draws[-1]["fbo"] == 72
    assert values[2].masks == (1, 0, 1, 1)
    assert state(gl) == before and render.close()


def native_copy(value):
    """Model the local copier capability; its issuance has separate Core tests."""
    from amika.avatar import native_core
    buffers = (
        struct.pack("<" + "f" * len(value.vertices) * 2,
                    *(coordinate for pair in value.vertices for coordinate in pair)),
        struct.pack("<" + "f" * len(value.uvs) * 2,
                    *(coordinate for pair in value.uvs for coordinate in pair)),
        struct.pack("<" + "H" * len(value.indices), *value.indices),
        struct.pack("<" + "i" * len(value.masks), *value.masks),
    )
    object.__setattr__(value, "_admission", (native_core._NATIVE_COPY_TOKEN,
        tuple(getattr(value, name) for name in native_core._NATIVE_COPY_FIELDS), buffers))
    return value


def buffered_copy(value):
    """Model buffered provenance; full Core issuance has its owning regressions."""
    from amika.avatar import native_core
    value = native_copy(value)
    result = BufferedDrawableSnapshot(value.index, value.id, value.texture_index,
        value.constant_flags, value.dynamic_flags, value.opacity, value.render_order,
        len(value.vertices), len(value.indices), value.masks, value._admission[2],
        value.blend_mode, value.multiply_color, value.screen_color, value.parent_part_index)
    original = tuple(getattr(result, name) for name in native_core._BUFFERED_NATIVE_COPY_FIELDS)
    object.__setattr__(result, "_admission", (native_core._BUFFERED_NATIVE_COPY_TOKEN,
                                           original, result.buffers))
    return result


def test_native_repaint_reuses_geometry_and_uploads_but_rechecks_projection_and_caller_state():
    render, gl = renderer()
    values = (native_copy(drawable()),)
    before = state(gl)
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert len(gl.buffer_uploads) == 2
    shifted = MATRIX[:12] + (.2, .3, 0., 1.)
    render.draw(values, shifted, 73, (0, 0, 240, 320))
    assert len(gl.buffer_uploads) == 2
    assert gl.draws[-1]["fbo"] == 73 and gl.draws[-1]["viewport"] == (0, 0, 240, 320)
    assert any(value[-1] == shifted for value in gl.uniforms if len(value) == 4)
    assert state(gl) == before
    count = len(gl.draws)
    with pytest.raises(NativeGLError):
        render.draw(values, MATRIX[:-1] + (float("nan"),), 72, VIEWPORT)
    assert len(gl.draws) == count and len(gl.buffer_uploads) == 2
    assert render.close()


def test_shared_frame_buffers_keep_local_indices_vertex_offsets_order_and_mask_multiplicity():
    render, gl = renderer()
    before = state(gl)
    a = replace(drawable(0, order=2, visible=False), indices=(2, 0, 1),
        vertices=((7., 0.), (8., 0.), (9., 0.)))
    b = replace(drawable(1, order=1, visible=False),
        vertices=((11., 0.), (12., 0.), (13., 0.), (14., 0.)),
        uvs=((0., 0.), (1., 0.), (0., 1.), (1., 1.)), indices=(3, 1, 2))
    c = replace(drawable(2, order=0, masks=(1, 0, 1)), indices=(1, 0, 2))
    report = render.draw((a, b, c), MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == pytest.approx([14., 9., 14., 2.1])
    assert [value["element_offset"] for value in gl.draws] == [6, 0, 6, 12]
    assert len(gl.buffer_uploads) == 2 and report.mask_passes == 1
    assert state(gl) == before and render.close()


@pytest.mark.parametrize("changed", [
    {"vertices": ((True, 0.), (1., 0.), (0., 1.))},
    {"vertices": (("0", 0.), (1., 0.), (0., 1.))},
    {"vertices": ([0., 0.], (1., 0.), (0., 1.))},
    {"vertices": ((0.,), (1., 0.), (0., 1.))},
    {"vertices": ((float("inf"), 0.), (1., 0.), (0., 1.))},
    {"vertices": ((10 ** 500, 0.), (1., 0.), (0., 1.))},
    {"uvs": ((True, 0.), (1., 0.), (0., 1.))},
    {"indices": (0, True, 2)},
    {"indices": (0, 1., 2)},
    {"masks": (False,)},
    {"render_order": False},
    {"index": False},
])
def test_foreign_array_coercion_cannot_bypass_strict_scalar_or_tuple_admission(changed):
    render, gl = renderer()
    before = state(gl)
    with pytest.raises(NativeGLError):
        render.draw((replace(drawable(), **changed),), MATRIX, 72, VIEWPORT)
    assert not gl.draws and not gl.buffer_uploads and state(gl) == before
    assert render.close()


@pytest.mark.parametrize("field", ["vertices", "uvs"])
@pytest.mark.parametrize("value", [1000001., -1000001.])
def test_native_copy_still_checks_gl_coordinate_bounds_before_any_upload(field, value):
    render, gl = renderer()
    copied = native_copy(replace(drawable(), **{field: ((value, 0.), (1., 0.), (0., 1.))}))
    before = state(gl)
    with pytest.raises(NativeGLError):
        render.draw((copied,), MATRIX, 72, VIEWPORT)
    assert not gl.buffer_uploads and state(gl) == before and render.close()


@pytest.mark.parametrize("field", ["vertices", "uvs"])
@pytest.mark.parametrize("value", [1000000.01, -1000000.01])
def test_foreign_coordinate_bounds_are_checked_before_float32_rounding(field, value):
    render, gl = renderer()
    copied = replace(drawable(), **{field: ((value, 0.), (1., 0.), (0., 1.))})
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((copied,), MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.buffer_uploads and state(gl) == before and render.close()


def test_native_frame_packs_immutable_little_endian_byte_views_without_tuple_array_conversion(monkeypatch):
    from amika.avatar import native_gl
    render, gl = renderer()
    copied = native_copy(replace(drawable(), vertices=((-.75, .5), (2.25, -3.), (.125, 1.)),
        uvs=((.25, .75), (.5, .125), (1., 0.)), indices=(2, 0, 1)))
    values = (copied,)
    before = state(gl)

    def refuse(*args, **kwargs):
        raise AssertionError("native geometry converted from Python tuples")

    monkeypatch.setattr(native_gl.np, "asarray", refuse)
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert struct.unpack("<12f", gl.vertex_data) == (
        -.75, .5, .25, .75, 2.25, -3., .5, .125, .125, 1., 1., 0.)
    assert struct.unpack("<3H", gl.element_data) == (2, 0, 1)
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert len(gl.buffer_uploads) == 2 and state(gl) == before and render.close()


@pytest.mark.parametrize("slot,size", [(0, 23), (0, 25), (1, 23), (2, 5), (3, 4)])
def test_native_raw_buffer_length_mismatch_refuses_before_upload(monkeypatch, slot, size):
    from amika.avatar import native_gl
    render, gl = renderer()
    copied = native_copy(drawable())
    buffers = list(copied._admission[2])
    buffers[slot] = bytes(size)
    monkeypatch.setattr(native_gl, "native_drawable_layout", lambda value:
        (len(value.vertices), len(value.indices), value.masks, tuple(buffers)))
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((copied,), MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.buffer_uploads and not gl.draws and state(gl) == before and render.close()


@pytest.mark.parametrize("field,value", [
    ("vertices", ((float("nan"), 0.), (1., 0.), (0., 1.))),
    ("uvs", ((float("inf"), 0.), (1., 0.), (0., 1.))),
    ("indices", (0, 1, 3)),
    ("masks", (-1,)),
    ("masks", (1,)),
])
def test_native_raw_views_retain_finiteness_local_index_and_mask_bounds(field, value):
    render, gl = renderer()
    copied = native_copy(replace(drawable(), **{field: value}))
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((copied,), MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.buffer_uploads and not gl.draws and state(gl) == before and render.close()


def test_native_raw_views_preserve_duplicate_mask_order_and_empty_meshes():
    render, gl = renderer()
    values = tuple(native_copy(value) for value in (
        drawable(0, visible=False),
        replace(drawable(1, visible=False), vertices=(), uvs=(), indices=()),
        drawable(2, masks=(0, 1, 0)),
    ))
    before = state(gl)
    report = render.draw(values, MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == pytest.approx([0., 0., 2.])
    assert len(gl.buffer_uploads) == 2 and report.mask_passes == 1
    assert state(gl) == before and render.close()


@pytest.mark.parametrize("field,value", [
    ("vertices", ((float("nan"), 0.), (1., 0.), (0., 1.))),
    ("indices", (0, 1, 3)),
    ("masks", (1,)),
    ("opacity", True),
    ("render_order", False),
    ("texture_index", 1),
    ("constant_flags", False),
    ("dynamic_flags", True),
    ("blend_mode", True),
    ("multiply_color", [1., 1., 1., 1.]),
    ("screen_color", (False, 0., 0., 1.)),
])
def test_mutated_native_copy_cannot_reuse_admitted_frame_cache(field, value):
    render, gl = renderer()
    copied = native_copy(drawable())
    values = (copied,)
    render.draw(values, MATRIX, 72, VIEWPORT)
    count, uploads, before = len(gl.draws), len(gl.buffer_uploads), state(gl)
    object.__setattr__(copied, field, value)
    with pytest.raises(NativeGLError):
        render.draw(values, MATRIX, 72, VIEWPORT)
    assert len(gl.draws) == count and len(gl.buffer_uploads) == uploads and state(gl) == before
    assert render.close()


def test_valid_geometry_mutation_and_replace_repack_without_native_repaint_trust():
    render, gl = renderer()
    copied = native_copy(drawable())
    values = (copied,)
    render.draw(values, MATRIX, 72, VIEWPORT)
    object.__setattr__(copied, "vertices", ((8., 0.), (9., 0.), (10., 0.)))
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert gl.draws[-1]["x"] == 8. and len(gl.buffer_uploads) == 4
    newer = (replace(copied, vertices=((4., 0.), (5., 0.), (6., 0.))),)
    render.draw(newer, MATRIX, 72, VIEWPORT)
    assert gl.draws[-1]["x"] == 4. and len(gl.buffer_uploads) == 6
    assert render.close()


def test_cached_native_frame_rechecks_changed_aggregate_admission_limits(monkeypatch):
    from amika.avatar import native_gl
    render, gl = renderer()
    values = (native_copy(drawable()),)
    render.draw(values, MATRIX, 72, VIEWPORT)
    count = len(gl.draws)
    monkeypatch.setattr(native_gl, "MAX_INDICES", 2)
    with pytest.raises(NativeGLError):
        render.draw(values, MATRIX, 72, VIEWPORT)
    assert len(gl.draws) == count and render.close()


def test_partial_shared_upload_failure_requires_complete_reupload_on_retry():
    render, gl = renderer()
    first = (native_copy(drawable()),)
    render.draw(first, MATRIX, 72, VIEWPORT)
    before = state(gl)
    newer = (native_copy(replace(drawable(), vertices=((8., 0.), (9., 0.), (10., 0.)))),)
    upload = gl.glBufferData
    fail = [True]

    def partial(target, size, data, mode):
        if target == GL.GL_ELEMENT_ARRAY_BUFFER and fail[0]:
            fail[0] = False
            raise RuntimeError("fixture partial element upload")
        upload(target, size, data, mode)

    gl.glBufferData = partial
    with pytest.raises(RuntimeError, match="partial element"):
        render.draw(newer, MATRIX, 72, VIEWPORT)
    assert state(gl) == before
    uploaded = len(gl.buffer_uploads)
    render.draw(newer, MATRIX, 72, VIEWPORT)
    assert len(gl.buffer_uploads) == uploaded + 2 and gl.draws[-1]["x"] == 8.
    assert state(gl) == before and render.close()


def test_draw_shadow_state_does_not_survive_foreign_qt_style_state_changes():
    render, gl = renderer()
    values = (native_copy(drawable()),)
    render.draw(values, MATRIX, 72, VIEWPORT)
    gl.glActiveTexture(GL.GL_TEXTURE0)
    gl.glBindTexture(GL.GL_TEXTURE_2D, 900)
    gl.glBindSampler(0, 901)
    gl.glUseProgram(902)
    gl.glBlendFuncSeparate(GL.GL_ZERO, GL.GL_ONE, GL.GL_ONE, GL.GL_ZERO)
    before = state(gl)
    uniforms = len(gl.uniforms)
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert gl.draws[-1]["texture0"] == render._textures[0]
    assert len(gl.uniforms) > uniforms and len(gl.buffer_uploads) == 2
    assert state(gl) == before and render.close()


def test_packed_mesh_attributes_follow_each_linked_program_locations():
    gl = FakeGL()
    gl.glGetAttribLocation = lambda program, key: program % 4 * 2 + int(key == "a_texCoord")
    render, _ = renderer(gl)
    before = state(gl)
    values = (drawable(0), drawable(1, visible=False), drawable(2, masks=(1,)))
    report = render.draw(values, MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == [0., 1., 2.]
    assert len(gl.buffer_uploads) == 2 and report.mask_passes == 1
    assert state(gl) == before and render.close()


@pytest.mark.parametrize("version", [b"3.2", b"3.2.0 fixture", b"4.6 vendor", "4.6 vendor"])
def test_base_vertex_uses_fixed_attributes_with_local_indices_and_duplicate_masks(version):
    gl = FakeGL()
    gl.version = version
    render, _ = renderer(gl)
    before = state(gl)
    a = replace(drawable(0, order=2, visible=False), indices=(2, 0, 1),
        vertices=((7., 0.), (8., 0.), (9., 0.)))
    b = replace(drawable(1, order=1, visible=False), indices=(3, 1, 2),
        vertices=((11., 0.), (12., 0.), (13., 0.), (14., 0.)),
        uvs=((0., 0.), (1., 0.), (0., 1.), (1., 1.)))
    c = replace(drawable(2, order=0, masks=(1, 0, 1)), indices=(1, 0, 2))
    values = tuple(native_copy(value) for value in (a, b, c))
    report = render.draw(values, MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == pytest.approx([14., 9., 14., 2.1])
    assert [value["element_offset"] for value in gl.draws] == [6, 0, 6, 12]
    assert [value["base_vertex"] for value in gl.draws] == [3, 0, 3, 7]
    assert all(value["used_base_vertex"] for value in gl.draws)
    assert gl.attribute_calls == [(0, 16, 0), (1, 16, 8)]
    assert len(gl.buffer_uploads) == 2 and report.mask_passes == 1
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert len(gl.attribute_calls) == 4 and len(gl.buffer_uploads) == 2
    assert state(gl) == before and render.close()


@pytest.mark.parametrize("version", [
    b"2.1 vendor", b"3.1 vendor", b"OpenGL ES 3.2 vendor", b"4.6garbage",
    b"unknown", b"\xff", None, bytearray(b"4.6"), True,
])
def test_unproven_desktop_version_keeps_original_mesh_draw_path(version):
    gl = FakeGL()
    gl.version = version
    render, _ = renderer(gl)
    before = state(gl)
    render.draw((drawable(0), drawable(1)), MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == [0., 1.]
    assert not any(value["used_base_vertex"] for value in gl.draws)
    assert gl.attribute_calls == [(0, 16, 0), (1, 16, 8), (0, 16, 48), (1, 16, 56)]
    assert state(gl) == before and render.close()


class UnavailableBaseVertex:
    def __bool__(self):
        return False

    def __call__(self, *args):
        raise AssertionError("unresolved base-vertex entry point was called")


@pytest.mark.parametrize("function", [None, False, 123, UnavailableBaseVertex()])
def test_unavailable_base_vertex_entry_point_falls_back_without_trial_drawing(function):
    gl = FakeGL()
    gl.version = b"4.6 vendor"
    gl.glDrawElementsBaseVertex = function
    render, _ = renderer(gl)
    before = state(gl)
    render.draw((drawable(0), drawable(1)), MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == [0., 1.]
    assert not any(value["used_base_vertex"] for value in gl.draws)
    assert state(gl) == before and render.close()


def test_base_vertex_cache_handles_linked_programs_with_swapped_attribute_locations():
    gl = FakeGL()
    gl.version = b"3.3 vendor"
    gl.glGetAttribLocation = lambda program, key: (program % 2 + int(key == "a_texCoord")) % 2
    render, _ = renderer(gl)
    before = state(gl)
    values = (drawable(0), drawable(1, visible=False), drawable(2, masks=(1,)))
    report = render.draw(values, MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == [0., 1., 2.]
    assert all(value["used_base_vertex"] for value in gl.draws)
    assert all(pointer in (0, 8) for _, _, pointer in gl.attribute_calls)
    assert report.mask_passes == 1 and state(gl) == before and render.close()


def test_base_vertex_draw_failure_restores_state_and_does_not_retry_legacy_draw():
    gl = FakeGL()
    gl.version = b"3.2 vendor"
    render, _ = renderer(gl)
    before = state(gl)
    calls = []

    def failed(*args):
        calls.append("base")
        raise RuntimeError("fixture base-vertex failure")

    render._base_vertex_draw = failed
    gl.glDrawElements = lambda *args: calls.append("legacy")
    with pytest.raises(RuntimeError, match="base-vertex failure"):
        render.draw((drawable(),), MATRIX, 72, VIEWPORT)
    assert calls == ["base"] and state(gl) == before and render.close()


@pytest.mark.parametrize("bad_field,bad_value", [
    ("indices", (0, 1, 3)), ("masks", (-1,)), ("masks", (3,)),
])
def test_packed_bounds_use_each_mesh_vertex_count_and_all_mask_segments(bad_field, bad_value):
    render, gl = renderer()
    first = replace(drawable(0), vertices=((7., 0.), (8., 0.), (9., 0.), (10., 0.)),
        uvs=((0., 0.), (1., 0.), (0., 1.), (1., 1.)), indices=(3, 0, 1), masks=(2,))
    empty = replace(drawable(1), vertices=(), uvs=(), indices=())
    last = replace(drawable(2), **{bad_field: bad_value})
    values = tuple(native_copy(value) for value in (first, empty, last))
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw(values, MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.draws and not gl.buffer_uploads and state(gl) == before and render.close()


def test_packed_index_bounds_accept_full_uint16_mesh_vertex_capacity():
    gl = FakeGL()
    gl.version = b"3.2 vendor"
    render, _ = renderer(gl)
    value = native_copy(replace(drawable(), vertices=((8., 0.),) * 65536,
        uvs=((0., 0.),) * 65536, indices=(65535, 0, 1)))
    before = state(gl)
    render.draw((value,), MATRIX, 72, VIEWPORT)
    assert gl.draws[-1]["x"] == 8. and gl.draws[-1]["used_base_vertex"]
    assert len(gl.buffer_uploads) == 2 and state(gl) == before and render.close()


class HotCallSpy:
    """Only admitted hot methods exist; upload/query/state work cannot route here."""

    def __init__(self, gl):
        names = ("glDrawElementsBaseVertex", "glDrawElements", "glUniform1i",
                 "glUniform4f", "glUniformMatrix4fv")
        self.functions = {name: getattr(gl, name) for name in names}
        self.calls = []
        self.closed = False
        self.close_failures = 0
        self.after_draw = None

    def _invoke(self, name, *args):
        self.calls.append((name, args))
        converted = list(args)
        if name.startswith("glDrawElements"):
            assert type(args[3]) is int
            converted[3] = ctypes.c_void_p(args[3])
        elif name == "glUniform4f":
            assert all(type(value) is float for value in args[1:])
        self.functions[name](*converted)
        if name.startswith("glDrawElements") and self.after_draw is not None:
            self.after_draw()

    def glDrawElementsBaseVertex(self, *args):
        self._invoke("glDrawElementsBaseVertex", *args)

    def glDrawElements(self, *args):
        self._invoke("glDrawElements", *args)

    def glUniform1i(self, *args):
        self._invoke("glUniform1i", *args)

    def glUniform4f(self, *args):
        self._invoke("glUniform4f", *args)

    def glUniformMatrix4fv(self, *args):
        self._invoke("glUniformMatrix4fv", *args)

    def close(self):
        self.calls.append(("close", ()))
        if self.close_failures:
            self.close_failures -= 1
            raise RuntimeError("fixture hot-call close failure")
        self.closed = True


def test_qt_call_factory_is_only_consulted_for_real_gl_and_none_keeps_fallback(monkeypatch):
    from amika.avatar import native_gl, native_gl_calls
    fake = FakeGL()
    queried = []
    calls = object()
    monkeypatch.setattr(native_gl_calls, "create_qt_gl_calls", lambda: queried.append(True) or calls)
    assert native_gl._drawing_calls(fake) is fake and not queried
    assert native_gl._drawing_calls(GL) is calls and queried == [True]
    monkeypatch.setattr(native_gl_calls, "create_qt_gl_calls", lambda: None)
    assert native_gl._drawing_calls(GL) is GL


@pytest.mark.parametrize("version,draw_name", [
    (b"3.3 vendor", "glDrawElementsBaseVertex"), (b"3.1 vendor", "glDrawElements"),
])
def test_hot_calls_route_draw_and_uniforms_while_attributes_remain_on_gl(monkeypatch, version, draw_name):
    from amika.avatar import native_gl
    gl = FakeGL()
    gl.version = version
    calls = HotCallSpy(gl)
    monkeypatch.setattr(native_gl, "_drawing_calls", lambda gl: calls)
    render, _ = renderer(gl)
    before = state(gl)

    def refuse(*args):
        raise AssertionError("hot drawing method used PyOpenGL route")

    for name in calls.functions:
        monkeypatch.setattr(gl, name, refuse)
    values = (drawable(0), drawable(1, visible=False), drawable(2, masks=(1,)))
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == [0., 1., 2.]
    used = {name for name, _ in calls.calls}
    assert used == {draw_name, "glUniform1i", "glUniform4f", "glUniformMatrix4fv"}
    assert len(gl.attribute_calls) == (2 if draw_name == "glDrawElementsBaseVertex" else 6)
    assert len(gl.buffer_uploads) == 2 and state(gl) == before and render.close()
    assert calls.closed and render._calls is gl


def test_qt_pending_draw_errors_are_detected_by_existing_gl_fence_and_state_is_restored(monkeypatch):
    from amika.avatar import native_gl
    gl = FakeGL()
    gl.version = b"3.3 vendor"
    calls = HotCallSpy(gl)
    monkeypatch.setattr(native_gl, "_drawing_calls", lambda gl: calls)
    render, _ = renderer(gl)
    pending = []
    calls.after_draw = lambda: pending.append(GL.GL_INVALID_OPERATION)
    gl.glGetError = lambda: pending.pop(0) if pending else GL.GL_NO_ERROR
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((drawable(),), MATRIX, 72, VIEWPORT)
    assert error.value.code == "gl_error"
    assert len(gl.draws) == 1 and not pending and state(gl) == before
    assert not calls.closed and render.close() and calls.closed


def test_qt_helper_is_retained_until_gl_cleanup_and_its_own_close_are_confirmed(monkeypatch):
    from amika.avatar import native_gl
    gl = FakeGL()
    calls = HotCallSpy(gl)
    monkeypatch.setattr(native_gl, "_drawing_calls", lambda gl: calls)
    render, _ = renderer(gl)
    gl.fail_delete.add(render._vbo)
    assert not render.close() and not calls.closed and render._calls is calls
    gl.fail_delete.clear()
    calls.close_failures = 1
    assert not render.close() and not calls.closed and render._calls is calls
    assert render.close() and calls.closed and render._calls is gl
    assert render.close() and [name for name, _ in calls.calls].count("close") == 2


def test_initialization_failure_releases_qt_calls_after_confirmed_resource_cleanup(monkeypatch):
    from amika.avatar import native_gl
    gl = FakeGL()
    gl.compiled = False
    calls = HotCallSpy(gl)
    monkeypatch.setattr(native_gl, "_drawing_calls", lambda gl: calls)
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        renderer(gl)
    assert error.value.code == "shader_compile" and error.value.owner is None
    assert calls.closed and state(gl) == before
    assert all(not values for values in gl.resources.values())


def test_qt_uniform_colors_keep_existing_numeric_subclass_admission(monkeypatch):
    from amika.avatar import native_gl

    class NumericFloat(float):
        pass

    gl = FakeGL()
    calls = HotCallSpy(gl)
    monkeypatch.setattr(native_gl, "_drawing_calls", lambda gl: calls)
    render, _ = renderer(gl)
    value = replace(drawable(), multiply_color=(NumericFloat(1.), NumericFloat(.5), 1., 1.))
    render.draw((value,), MATRIX, 72, VIEWPORT)
    assert len(gl.draws) == 1 and render.close()


@pytest.mark.parametrize("field", ["multiply_color", "screen_color"])
@pytest.mark.parametrize("value", [1000000.01, -1000000.01, float("inf"), float("nan")])
def test_native_color_bulk_validation_preserves_finite_and_gl_range_limits(field, value):
    render, gl = renderer()
    copied = native_copy(replace(drawable(), **{field: (1., value, 0., 1.)}))
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((copied,), MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.draws and not gl.buffer_uploads and state(gl) == before and render.close()


def test_native_color_range_boundary_is_preserved_without_python_scalar_rescanning(monkeypatch):
    from amika.avatar import native_gl
    render, gl = renderer()
    copied = native_copy(replace(drawable(), opacity=.47,
        multiply_color=(1000000., -1000000., .23, .67)))
    calls = []
    finite = native_gl._finite

    def observed(value):
        calls.append(value)
        return finite(value)

    monkeypatch.setattr(native_gl, "_finite", observed)
    render.draw((copied,), MATRIX, 72, VIEWPORT)
    assert not any(value in (.47, 1000000., -1000000., .23, .67) for value in calls)
    assert len(gl.draws) == 1 and render.close()


def test_native_buffer_provenance_is_guarded_once_per_drawable_including_cached_repaint(monkeypatch):
    from amika.avatar import native_gl
    render, gl = renderer()
    values = (native_copy(drawable(0)), native_copy(drawable(1)))
    guarded = []
    layout = native_gl.native_drawable_layout

    def observed(value):
        guarded.append(value.index)
        return layout(value)

    monkeypatch.setattr(native_gl, "native_drawable_layout", observed)
    render.draw(values, MATRIX, 72, VIEWPORT)
    render.draw(values, MATRIX, 73, VIEWPORT)
    assert guarded == [0, 1, 0, 1] and len(gl.buffer_uploads) == 2
    assert render.close()


@pytest.mark.parametrize("changes,code", [
    ({"texture_index": 1}, "invalid_render_input"),
    ({"render_order": 1}, "invalid_render_input"),
    ({"blend_mode": 3}, "unsupported_blend"),
    ({"opacity": 1.01}, "invalid_render_input"),
])
def test_native_scalar_fast_path_keeps_renderer_specific_limits(changes, code):
    render, gl = renderer()
    copied = native_copy(replace(drawable(), **changes))
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((copied,), MATRIX, 72, VIEWPORT)
    assert error.value.code == code
    assert not gl.draws and not gl.buffer_uploads and state(gl) == before and render.close()


def test_one_failed_provenance_guard_still_uses_strict_foreign_scalar_admission():
    render, gl = renderer()
    copied = native_copy(drawable(1))
    object.__setattr__(copied, "vertices", ((False, 0.), (1., 0.), (0., 1.)))
    values = (native_copy(drawable(0)), copied)
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw(values, MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.draws and not gl.buffer_uploads and state(gl) == before and render.close()


def refuse_buffered_geometry(monkeypatch):
    def refused(value):
        raise AssertionError("buffered geometry was decoded by the renderer")

    for name in ("vertices", "uvs", "indices"):
        monkeypatch.setattr(BufferedDrawableSnapshot, name, property(refused))


def test_verified_buffered_frames_and_repaints_never_decode_geometry_properties(monkeypatch):
    refuse_buffered_geometry(monkeypatch)
    gl = FakeGL()
    gl.version = b"3.3 vendor"
    render, _ = renderer(gl)
    values = tuple(buffered_copy(value) for value in (
        drawable(0, visible=False),
        replace(drawable(1, visible=False), vertices=(), uvs=(), indices=()),
        drawable(2, masks=(0, 1, 0)),
    ))
    before = state(gl)
    report = render.draw(values, MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == [0., 0., 2.]
    assert report.triangles == report.drawables_drawn == 1 and report.mask_passes == 1
    render.draw(values, MATRIX, 73, VIEWPORT)
    assert len(gl.buffer_uploads) == 2 and state(gl) == before and render.close()


def test_buffered_native_and_foreign_tuple_paths_emit_identical_geometry_and_draw_packets(monkeypatch):
    refuse_buffered_geometry(monkeypatch)
    source = (
        replace(drawable(0, order=2, visible=False), indices=(2, 0, 1),
            vertices=((7., 0.), (8., 0.), (9., 0.))),
        replace(drawable(1, order=0, mode=1, masks=(0, 0)), indices=(1, 0, 2)),
        replace(drawable(2, order=1, mode=2, masks=(0,), inverted=True), indices=(2, 1, 0)),
    )
    packets = []
    for convert in (replace, native_copy, buffered_copy):
        gl = FakeGL()
        gl.version = b"3.3 vendor"
        render, _ = renderer(gl)
        report = render.draw(tuple(convert(value) for value in source), MATRIX, 72, VIEWPORT)
        packets.append((gl.vertex_data, gl.element_data, gl.draws, gl.uniforms, report))
        assert render.close()
    assert packets[0] == packets[1] == packets[2]


@pytest.mark.parametrize("changed", [
    {"vertex_count": 4}, {"index_count": 6}, {"texture_index": 1},
    {"masks": (0,)}, {"buffers": (b"", b"", b"", b"")},
    {"multiply_color": (1., 1., 1., .5)}, {"_admission": None},
])
def test_mutated_buffered_provenance_refuses_before_geometry_decode_or_gpu(monkeypatch, changed):
    refuse_buffered_geometry(monkeypatch)
    render, gl = renderer()
    value = buffered_copy(drawable())
    values = (value,)
    render.draw(values, MATRIX, 72, VIEWPORT)
    drawn, uploaded, before = len(gl.draws), len(gl.buffer_uploads), state(gl)
    for name, replacement in changed.items():
        object.__setattr__(value, name, replacement)
    with pytest.raises(NativeGLError) as error:
        render.draw(values, MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert len(gl.draws) == drawn and len(gl.buffer_uploads) == uploaded and state(gl) == before
    assert render.close()


def test_unproven_buffered_construction_refuses_before_lazy_geometry_or_gpu(monkeypatch):
    refuse_buffered_geometry(monkeypatch)
    render, gl = renderer()
    value = replace(buffered_copy(drawable()))
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((value,), MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.draws and not gl.buffer_uploads and state(gl) == before and render.close()


@pytest.mark.parametrize("vertex_count,index_count,buffers", [
    (4, 3, None), (3, 6, None), (-1, 3, None), (3, -3, None),
    (65537, 3, None), (3, 4, None),
    (3, 3, (bytes(23), bytes(24), bytes(6), b"")),
    (3, 3, (bytes(24), bytes(23), bytes(6), b"")),
])
def test_buffered_layout_keeps_count_caps_and_exact_vertex_uv_index_bytes(monkeypatch,
        vertex_count, index_count, buffers):
    from amika.avatar import native_core
    refuse_buffered_geometry(monkeypatch)
    render, gl = renderer()
    value = buffered_copy(drawable())
    value = replace(value, vertex_count=vertex_count, index_count=index_count,
                    buffers=value.buffers if buffers is None else buffers)
    original = tuple(getattr(value, name) for name in native_core._BUFFERED_NATIVE_COPY_FIELDS)
    object.__setattr__(value, "_admission", (native_core._BUFFERED_NATIVE_COPY_TOKEN,
                                          original, value.buffers))
    before = state(gl)
    with pytest.raises(NativeGLError) as error:
        render.draw((value,), MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert not gl.draws and not gl.buffer_uploads and state(gl) == before and render.close()


def test_mixed_buffered_and_foreign_tuples_keep_strict_foreign_admission(monkeypatch):
    refuse_buffered_geometry(monkeypatch)
    render, gl = renderer()
    values = (buffered_copy(drawable(0)), drawable(1))
    render.draw(values, MATRIX, 72, VIEWPORT)
    assert [value["x"] for value in gl.draws] == [0., 1.]
    before, drawn, uploaded = state(gl), len(gl.draws), len(gl.buffer_uploads)
    bad = (values[0], replace(values[1], vertices=((False, 0.), (1., 0.), (0., 1.))))
    with pytest.raises(NativeGLError) as error:
        render.draw(bad, MATRIX, 72, VIEWPORT)
    assert error.value.code == "invalid_render_input"
    assert state(gl) == before and len(gl.draws) == drawn and len(gl.buffer_uploads) == uploaded
    assert render.close()
