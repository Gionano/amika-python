import ctypes
from types import SimpleNamespace
from threading import Thread

import OpenGL
from OpenGL import GL
import pytest

from amika.avatar import native_gl_calls as calls

_REAL_BIND_DRAW_CALLS = calls._bind_draw_calls


@pytest.fixture
def qt(monkeypatch):
    context = SimpleNamespace(valid=True, version=(3, 3), profile="compatibility")
    context.isValid = lambda: context.valid
    context.format = lambda: SimpleNamespace(
        version=lambda: context.version, profile=lambda: context.profile)
    state = SimpleNamespace(current=context, initialized=True, calls=[], profiles=[], error=0)
    api = SimpleNamespace(currentContext=lambda: state.current)

    class Functions:
        def initializeOpenGLFunctions(self):
            state.calls.append(("initialize",))
            return state.initialized

        def glGetError(self):
            state.calls.append(("glGetError",))
            error, state.error = state.error, 0
            return error

    functions = Functions()
    for method in calls._METHODS:
        setattr(functions, method, lambda *args, name=method: state.calls.append((name, *args)))
    def draw_calls(selected):
        def base(mode, count, index_type, offset, vertex):
            state.calls.append(("glDrawElementsBaseVertex", mode, count, index_type,
                                offset.value or 0, vertex))
        def draw(mode, count, index_type, offset):
            state.calls.append(("glDrawElements", mode, count, index_type, offset.value or 0))
        return {"glDrawElementsBaseVertex": base, "glDrawElements": draw}
    monkeypatch.setattr(calls, "_bind_draw_calls", draw_calls)

    class Profile:
        def setVersion(self, major, minor):
            self.version = major, minor

        def setProfile(self, profile):
            self.profile = profile

    def get(profile, selected):
        state.profiles.append((profile.version, profile.profile, selected))
        return functions

    factory = SimpleNamespace(get=get)
    monkeypatch.setattr(calls, "_qt_api", lambda: (api, "compatibility", factory, Profile))
    state.context, state.functions, state.factory, state.api = context, functions, factory, api
    return state


def test_factory_retains_exact_current_initialized_compatibility_functions(qt):
    value = calls.create_qt_gl_calls()
    assert value is not None
    assert value._context is qt.context and value._functions is qt.functions
    assert qt.profiles == [((3, 3), "compatibility", qt.context)]
    assert qt.calls == [("initialize",)]


@pytest.mark.parametrize("version", [(3, 2), (2, 1)])
def test_old_context_falls_back_without_function_initialization(qt, version):
    qt.context.version = version
    assert calls.create_qt_gl_calls() is None
    assert not qt.calls and not qt.profiles


@pytest.mark.parametrize("profile", ["core", "none"])
def test_noncompatibility_profile_falls_back(qt, profile):
    qt.context.profile = profile
    assert calls.create_qt_gl_calls() is None
    assert not qt.calls


@pytest.mark.parametrize("state", ["absent", "invalid"])
def test_missing_current_context_falls_back(qt, state):
    if state == "absent":
        qt.current = None
    else:
        qt.context.valid = False
    assert calls.create_qt_gl_calls() is None
    assert not qt.calls


@pytest.mark.parametrize("state", ["no_functions", "initialization_failed", "missing_method",
                                    "context_changed", "context_invalid", "raises"])
def test_failed_acquisition_falls_back_without_gl_error_consumption(qt, state):
    qt.error = 0x0502
    if state == "no_functions":
        qt.factory.get = lambda *args: None
    elif state == "initialization_failed":
        qt.initialized = False
    elif state == "missing_method":
        qt.functions.glUniform4f = None
    elif state == "context_changed":
        def initialize():
            qt.current = SimpleNamespace()
            return True
        qt.functions.initializeOpenGLFunctions = initialize
    elif state == "context_invalid":
        def initialize():
            qt.context.valid = False
            return True
        qt.functions.initializeOpenGLFunctions = initialize
    else:
        def get(*args):
            raise RuntimeError("fixture acquisition error")
        qt.factory.get = get
    assert calls.create_qt_gl_calls() is None
    assert qt.error == 0x0502
    assert not any(item[0] == "glGetError" for item in qt.calls)


def test_missing_qt_api_falls_back(monkeypatch):
    def missing():
        raise ImportError("fixture unavailable")
    monkeypatch.setattr(calls, "_qt_api", missing)
    assert calls.create_qt_gl_calls() is None


def test_draw_offsets_use_the_exact_native_void_pointer_signature(qt):
    value = calls.create_qt_gl_calls()
    value.glDrawElementsBaseVertex(GL.GL_TRIANGLES, 6, GL.GL_UNSIGNED_SHORT, ctypes.c_void_p(12), 4)
    value.glDrawElements(GL.GL_TRIANGLES, 3, GL.GL_UNSIGNED_SHORT, ctypes.c_void_p())
    value.glEnableVertexAttribArray(1)
    assert qt.calls[1:] == [
        ("glDrawElementsBaseVertex", 4, 6, 0x1403, 12, 4),
        ("glDrawElements", 4, 3, 0x1403, 0),
        ("glEnableVertexAttribArray", 1)]
    assert not hasattr(value, "glVertexAttribPointer")


def test_scalar_and_matrix_uniforms_preserve_values(qt):
    value = calls.create_qt_gl_calls()
    matrix = tuple(float(i % 5 == 0) for i in range(16))
    value.glUniform1i(3, 1)
    value.glUniform4f(4, -1., 0., .5, 1.)
    value.glUniformMatrix4fv(5, 1, GL.GL_FALSE, list(matrix))
    assert qt.calls[1:] == [("glUniform1i", 3, 1), ("glUniform4f", 4, -1., 0., .5, 1.),
                            ("glUniformMatrix4fv", 5, 1, 0, matrix)]


@pytest.mark.parametrize("method,args", [
    ("glDrawElements", (4, -1, 0x1403, 0)),
    ("glDrawElements", (4, True, 0x1403, 0)),
    ("glDrawElements", (4, 3, 0x1403, 1)),
    ("glDrawElements", (4, 3, 0x1403, -2)),
    ("glDrawElements", (4, 3, 0x1403, ctypes.c_void_p(-2))),
    ("glDrawElements", (4, calls.MAX_INDICES + 1, 0x1403, 0)),
    ("glDrawElements", (4, 3, 0x1403, calls.MAX_INDICES * 2)),
    ("glDrawElements", (5, 3, 0x1403, 0)),
    ("glDrawElements", (4, 3, 0x1405, 0)),
    ("glDrawElementsBaseVertex", (4, 3, 0x1403, 0, -1)),
    ("glDrawElementsBaseVertex", (4, 3, 0x1403, 0, calls.MAX_VERTICES)),
    ("glEnableVertexAttribArray", (-1,)),
    ("glUniform1i", (0, 2)),
    ("glUniform4f", (0, 0., 0., float("nan"), 1.)),
    ("glUniform4f", (0, 0., 0., float("inf"), 1.)),
    ("glUniform4f", (0, 0., 0., True, 1.)),
    ("glUniformMatrix4fv", (0, 1, 0, (1.,) * 15)),
    ("glUniformMatrix4fv", (0, 1, 0, (float("nan"),) * 16)),
    ("glUniformMatrix4fv", (0, 1, 1, (1.,) * 16)),
    ("glUniformMatrix4fv", (0, 2, 0, (1.,) * 16)),
])
def test_invalid_hot_call_never_reaches_qt(qt, method, args):
    value = calls.create_qt_gl_calls()
    with pytest.raises(calls.NativeGLCallsError, match="invalid_gl_call"):
        getattr(value, method)(*args)
    assert qt.calls == [("initialize",)]


@pytest.mark.parametrize("state", ["replaced", "invalid", "raises"])
def test_context_is_rechecked_before_each_native_call(qt, state):
    value = calls.create_qt_gl_calls()
    if state == "replaced":
        qt.current = SimpleNamespace()
    elif state == "invalid":
        qt.context.valid = False
    else:
        def invalid():
            raise RuntimeError("fixture dead context")
        qt.context.isValid = invalid
    with pytest.raises(calls.NativeGLCallsError, match="context_unavailable"):
        value.glDrawElements(4, 3, 0x1403, 0)
    assert qt.calls == [("initialize",)]


def test_wrong_thread_and_retired_table_never_call_qt(qt):
    value = calls.create_qt_gl_calls()
    failures = []
    def call():
        try:
            value.glDrawElements(4, 3, 0x1403, 0)
        except calls.NativeGLCallsError as error:
            failures.append(error.code)
        try:
            value.close()
        except calls.NativeGLCallsError as error:
            failures.append(error.code)
    thread = Thread(target=call)
    thread.start()
    thread.join(timeout=2)
    assert not thread.is_alive() and failures == ["wrong_thread", "wrong_thread"]
    value.close()
    value.close()
    assert value._functions is None and value._context is None
    with pytest.raises(calls.NativeGLCallsError, match="calls_closed"):
        value.glUniform1i(0, 0)
    assert qt.calls == [("initialize",)]


def test_errors_remain_pending_for_the_renderers_explicit_check(qt):
    value = calls.create_qt_gl_calls()
    qt.error = 0x0500
    value.glDrawElements(4, 3, 0x1403, 0)
    assert qt.error == 0x0500
    assert not any(item[0] == "glGetError" for item in qt.calls)
    assert qt.functions.glGetError() == 0x0500
    assert qt.functions.glGetError() == 0


def test_factory_and_calls_preserve_global_pyopengl_error_configuration(qt):
    checking = OpenGL.ERROR_CHECKING
    draw, uniform = GL.glDrawElements, GL.glUniform4f
    value = calls.create_qt_gl_calls()
    value.glDrawElements(4, 3, 0x1403, 0)
    value.glUniform4f(0, 1., 1., 1., 1.)
    value.close()
    assert OpenGL.ERROR_CHECKING is checking
    assert GL.glDrawElements is draw and GL.glUniform4f is uniform


def test_native_call_exception_is_not_swallowed(qt):
    def fail(*args):
        raise RuntimeError("fixture Qt failure")
    qt.functions.glUniform1i = fail
    value = calls.create_qt_gl_calls()
    with pytest.raises(RuntimeError, match="fixture Qt failure"):
        value.glUniform1i(0, 0)


def test_reentrant_integer_conversion_cannot_use_changed_context(qt):
    value = calls.create_qt_gl_calls()
    class ReplacingInt(int):
        def __int__(self):
            qt.current = SimpleNamespace()
            return 3
    with pytest.raises(calls.NativeGLCallsError, match="context_unavailable"):
        value.glDrawElements(4, ReplacingInt(3), 0x1403, 0)
    assert qt.calls == [("initialize",)]


@pytest.mark.parametrize("method,args,index,converted", [
    ("glDrawElements", (4, 3, 0x1403, 0), 0, 5),
    ("glDrawElements", (4, 3, 0x1403, 0), 1, -1),
    ("glDrawElements", (4, 3, 0x1403, 0), 2, 0x1405),
    ("glDrawElements", (4, 3, 0x1403, 0), 3, -2),
    ("glDrawElements", (4, 3, 0x1403, 0), 3, calls.MAX_INDICES * 2 + 2),
    ("glDrawElementsBaseVertex", (4, 3, 0x1403, 0, 0), 4, -1),
    ("glDrawElementsBaseVertex", (4, 3, 0x1403, 0, 0), 4, calls.MAX_VERTICES + 1),
    ("glUniform1i", (0, 0), 0, -1),
])
def test_integer_subclass_is_range_checked_after_conversion(qt, method, args, index, converted):
    value = calls.create_qt_gl_calls()
    class ConvertedInt(int):
        def __int__(self):
            return converted
    arguments = list(args)
    arguments[index] = ConvertedInt(arguments[index])
    with pytest.raises(calls.NativeGLCallsError, match="invalid_gl_call"):
        getattr(value, method)(*arguments)
    assert qt.calls == [("initialize",)]


@pytest.mark.skipif(not hasattr(ctypes, "WINFUNCTYPE"), reason="Windows APIENTRY only")
def test_native_draw_bindings_use_exact_integer_and_pointer_abi():
    received = []
    base_type = ctypes.WINFUNCTYPE(None, ctypes.c_uint32, ctypes.c_int32,
                                  ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int32)
    draw_type = ctypes.WINFUNCTYPE(None, ctypes.c_uint32, ctypes.c_int32,
                                  ctypes.c_uint32, ctypes.c_void_p)
    base = base_type(lambda *args: received.append(("base", *args)))
    draw = draw_type(lambda *args: received.append(("draw", *args)))
    functions = {b"glDrawElementsBaseVertex": base, b"glDrawElements": draw}
    context = SimpleNamespace(getProcAddress=lambda name:
        ctypes.cast(functions[name], ctypes.c_void_p).value)
    bound = _REAL_BIND_DRAW_CALLS(context)
    assert set(bound) == {"glDrawElementsBaseVertex", "glDrawElements"}
    assert bound["glDrawElementsBaseVertex"].argtypes == (
        ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int32)
    assert bound["glDrawElements"].argtypes == (
        ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32, ctypes.c_void_p)
    assert bound["glDrawElements"].restype is None
    bound["glDrawElements"](4, 3, 0x1403, ctypes.c_void_p())
    bound["glDrawElementsBaseVertex"](4, 6, 0x1403, ctypes.c_void_p(12), 9)
    assert received == [("draw", 4, 3, 0x1403, None), ("base", 4, 6, 0x1403, 12, 9)]


@pytest.mark.parametrize("address", [None, True, "123", 4.5, -1, 0, 1, 2, 3,
    (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1])
def test_native_resolver_rejects_unresolved_or_sentinel_addresses(address):
    context = SimpleNamespace(getProcAddress=lambda name: address)
    assert _REAL_BIND_DRAW_CALLS(context) is None


def test_nonwindows_api_entry_falls_back_without_resolving_functions(monkeypatch):
    monkeypatch.delattr(ctypes, "WINFUNCTYPE", raising=False)
    looked_up = []
    context = SimpleNamespace(getProcAddress=lambda name: looked_up.append(name))
    assert _REAL_BIND_DRAW_CALLS(context) is None
    assert not looked_up


@pytest.mark.parametrize("mapping", [None, {}, {"glDrawElements": lambda: None},
    {"glDrawElements": None, "glDrawElementsBaseVertex": lambda: None}])
def test_factory_keeps_existing_route_when_native_draw_binding_is_incomplete(qt, monkeypatch, mapping):
    monkeypatch.setattr(calls, "_bind_draw_calls", lambda context: mapping)
    assert calls.create_qt_gl_calls() is None
    assert qt.calls == [("initialize",)]


def test_context_changed_during_native_resolution_never_publishes_table(qt, monkeypatch):
    def bind(context):
        qt.current = SimpleNamespace()
        return {"glDrawElements": lambda *args: None,
                "glDrawElementsBaseVertex": lambda *args: None}
    monkeypatch.setattr(calls, "_bind_draw_calls", bind)
    assert calls.create_qt_gl_calls() is None
    assert qt.calls == [("initialize",)]
