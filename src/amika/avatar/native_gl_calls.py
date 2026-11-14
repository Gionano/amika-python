"""Owned native draw entry points and optional Qt uniform calls.

These functions belong to one current Qt context and GUI thread. They never
alter PyOpenGL configuration or consume GL errors: the renderer's explicit
upload, draw and restoration checks remain responsible for error admission.
"""

import ctypes
import math
import threading


MAX_VERTICES = 1_048_576
MAX_INDICES = 4_194_304
_METHODS = ("glEnableVertexAttribArray", "glUniform1i", "glUniform4f", "glUniformMatrix4fv")
_DRAW_METHODS = ("glDrawElementsBaseVertex", "glDrawElements")


class NativeGLCallsError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _integer(value, minimum, maximum):
    # PyOpenGL's named constants are int subclasses, not exact Python ints.
    if isinstance(value, bool) or not isinstance(value, int):
        raise NativeGLCallsError("invalid_gl_call")
    try:
        value = int(value)
    except (TypeError, ValueError, OverflowError):
        raise NativeGLCallsError("invalid_gl_call") from None
    if not minimum <= value <= maximum:
        raise NativeGLCallsError("invalid_gl_call")
    return value


def _number(value):
    if type(value) not in (int, float):
        raise NativeGLCallsError("invalid_gl_call")
    try:
        value = float(value)
    except OverflowError:
        raise NativeGLCallsError("invalid_gl_call") from None
    if not math.isfinite(value) or abs(value) > 1_000_000:
        raise NativeGLCallsError("invalid_gl_call")
    return value


def _offset(value, maximum, alignment):
    if type(value) is ctypes.c_void_p:
        value = 0 if value.value is None else value.value
    value = _integer(value, 0, maximum)
    if value % alignment:
        raise NativeGLCallsError("invalid_gl_call")
    return value


def _qt_api():
    from PySide6.QtGui import QOpenGLContext, QSurfaceFormat
    from PySide6.QtOpenGL import QOpenGLVersionFunctionsFactory, QOpenGLVersionProfile
    return (QOpenGLContext, QSurfaceFormat.OpenGLContextProfile.CompatibilityProfile,
            QOpenGLVersionFunctionsFactory, QOpenGLVersionProfile)


def _bind_draw_calls(context):
    """Bind published Windows APIENTRY functions to this retained Qt context.

    PySide's void-pointer wrappers do not preserve VBO/IBO offsets on the
    verified host. Only these two functions bypass that converter; their
    exact ABI uses 32-bit GL integers and a pointer-sized owned-buffer offset.
    """
    api_entry = getattr(ctypes, "WINFUNCTYPE", None)
    if api_entry is None:
        return None
    maximum_address = (1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1
    prototypes = {
        "glDrawElementsBaseVertex": api_entry(None, ctypes.c_uint32, ctypes.c_int32,
            ctypes.c_uint32, ctypes.c_void_p, ctypes.c_int32),
        "glDrawElements": api_entry(None, ctypes.c_uint32, ctypes.c_int32,
            ctypes.c_uint32, ctypes.c_void_p),
    }
    bound = {}
    for name, prototype in prototypes.items():
        address = context.getProcAddress(name.encode("ascii"))
        # Windows resolver failure also uses the sentinel values 1, 2, 3, -1.
        if type(address) is not int or not 3 < address < maximum_address:
            return None
        bound[name] = prototype(address)
    return bound


class QtGLCalls:
    """Retained Qt/Windows function tables; they own no window or GL resource."""

    def __init__(self, context_api, context, functions, draw_calls):
        self._context_api, self._context = context_api, context
        self._functions = functions
        self._methods = {name: getattr(functions, name) for name in _METHODS}
        self._methods.update(draw_calls)
        self._thread = threading.current_thread()
        self._closed = False

    def _ensure_owner(self):
        if self._closed:
            raise NativeGLCallsError("calls_closed")
        if threading.current_thread() is not self._thread:
            raise NativeGLCallsError("wrong_thread")
        try:
            valid = (self._context.isValid()
                     and self._context_api.currentContext() == self._context)
        except Exception:
            valid = False
        if not valid:
            raise NativeGLCallsError("context_unavailable")

    def glDrawElementsBaseVertex(self, mode, count, index_type, indices, basevertex):
        mode = _integer(mode, 4, 4)  # GL_TRIANGLES
        count = _integer(count, 0, MAX_INDICES)
        index_type = _integer(index_type, 0x1403, 0x1403)  # GL_UNSIGNED_SHORT
        indices = _offset(indices, MAX_INDICES * 2, 2)
        basevertex = _integer(basevertex, 0, MAX_VERTICES)
        if indices // 2 + count > MAX_INDICES or (count and basevertex == MAX_VERTICES):
            raise NativeGLCallsError("invalid_gl_call")
        self._ensure_owner()
        self._methods["glDrawElementsBaseVertex"](
            mode, count, index_type, ctypes.c_void_p(indices), basevertex)

    def glDrawElements(self, mode, count, index_type, indices):
        mode = _integer(mode, 4, 4)
        count = _integer(count, 0, MAX_INDICES)
        index_type = _integer(index_type, 0x1403, 0x1403)
        indices = _offset(indices, MAX_INDICES * 2, 2)
        if indices // 2 + count > MAX_INDICES:
            raise NativeGLCallsError("invalid_gl_call")
        self._ensure_owner()
        self._methods["glDrawElements"](mode, count, index_type, ctypes.c_void_p(indices))

    def glEnableVertexAttribArray(self, index):
        index = _integer(index, 0, 0x7fffffff)
        self._ensure_owner()
        self._methods["glEnableVertexAttribArray"](index)

    def glUniform1i(self, location, value):
        location = _integer(location, 0, 0x7fffffff)
        value = _integer(value, 0, 1)  # The renderer binds its two texture units.
        self._ensure_owner()
        self._methods["glUniform1i"](location, value)

    def glUniform4f(self, location, first, second, third, fourth):
        location = _integer(location, 0, 0x7fffffff)
        values = tuple(_number(value) for value in (first, second, third, fourth))
        self._ensure_owner()
        self._methods["glUniform4f"](location, *values)

    def glUniformMatrix4fv(self, location, count, transpose, values):
        location = _integer(location, 0, 0x7fffffff)
        count = _integer(count, 1, 1)
        transpose = _integer(transpose, 0, 0)
        if type(values) not in (tuple, list) or len(values) != 16:
            raise NativeGLCallsError("invalid_gl_call")
        values = tuple(_number(value) for value in values)
        self._ensure_owner()
        self._methods["glUniformMatrix4fv"](location, count, transpose, values)

    def close(self):
        if threading.current_thread() is not self._thread:
            raise NativeGLCallsError("wrong_thread")
        self._closed = True
        self._methods.clear()
        self._functions = self._context = None


def create_qt_gl_calls():
    """Return owned Windows/Qt GL 3.3 compatibility calls, or safe fallback.

    Acquiring a table does not create a context, consume errors or allocate GL
    resources. A missing/unsupported Qt entry point keeps the existing renderer.
    """
    try:
        context_api, compatibility, factory, profile_type = _qt_api()
        context = context_api.currentContext()
        if context is None or not context.isValid():
            return None
        actual = context.format()
        if actual.version() < (3, 3) or actual.profile() != compatibility:
            return None
        profile = profile_type()
        profile.setVersion(3, 3)
        profile.setProfile(compatibility)
        functions = factory.get(profile, context)
        if (functions is None or functions.initializeOpenGLFunctions() is not True
                or any(not callable(getattr(functions, name, None)) for name in _METHODS)
                or not context.isValid() or context_api.currentContext() != context):
            return None
        draw_calls = _bind_draw_calls(context)
        if (draw_calls is None or set(draw_calls) != set(_DRAW_METHODS)
                or any(not callable(value) for value in draw_calls.values())
                or not context.isValid() or context_api.currentContext() != context):
            return None
        return QtGLCalls(context_api, context, functions, draw_calls)
    except Exception:
        return None
