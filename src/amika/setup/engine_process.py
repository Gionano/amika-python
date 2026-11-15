"""Handle-owned optional-engine commands; call only from an I/O worker.

Each command has a separate Windows Job. The app-wide lifetime Job is never
closed here. A suspended child joins its command Job before any engine code
runs. Failed cleanup retains the exact handles and supplied file leases for
explicit retry. Process IDs are used only to attest connected loopback peers.
"""

from __future__ import annotations

import ctypes as C
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import threading
import time
from types import MappingProxyType
from typing import Callable, Mapping

from amika.core import process_lifetime


_TAIL_BYTES = 16_384
_MAX_OUTPUT = 64 * 1024 * 1024
_WAIT_TIMEOUT = 258
_ERROR_BROKEN_PIPE = 109
_CREATE_SUSPENDED = 0x4
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x400
_EXTENDED_STARTUPINFO_PRESENT = 0x80000
_HANDLE_LIST = 0x20002
_STARTF_USESTDHANDLES = 0x100
_CODES = frozenset({
    "invalid_command", "unsupported_platform", "lifetime_unavailable", "job_create",
    "job_configure", "job_verify", "pipe_create", "pipe_inheritance", "spawn",
    "job_assign", "resume", "wait", "output_read", "output_limit", "cancelled",
    "deadline", "cleanup_pending", "resource_release", "interrupted", "api",
})
_retained_lock = threading.Lock()
_retained: dict[int, OwnedEngineProcess] = {}


class EngineProcessError(RuntimeError):
    """Safe public diagnostic; inspect ``owner`` for retained cleanup work."""

    def __init__(self, code: str, owner: OwnedEngineProcess | None = None):
        self.code = code if code in _CODES else "api"
        self.owner = owner
        super().__init__(f"Managed engine command failed ({self.code}).")


def _failure_code(error):
    if isinstance(error, EngineProcessError):
        return error.code
    return "api" if isinstance(error, Exception) else "interrupted"


@dataclass(frozen=True)
class ProcessCommand:
    executable: Path
    arguments: tuple[str, ...]
    cwd: Path
    environment: Mapping[str, str] = field(repr=False)

    def __post_init__(self):
        # No ambient environment, shell, executable discovery, or frozen-pip
        # fallback. These reads belong on the same worker as the eventual spawn.
        try:
            executable, cwd = Path(self.executable), Path(self.cwd)
            if (not executable.is_absolute() or not cwd.is_absolute()
                    or not isinstance(self.arguments, tuple) or len(self.arguments) > 4096):
                raise ValueError
            if not all(isinstance(arg, str) and "\0" not in arg for arg in self.arguments):
                raise ValueError
            if not isinstance(self.environment, Mapping) or len(self.environment) > 1024:
                raise ValueError
            environment = dict(self.environment)
            folded = set()
            for key, value in environment.items():
                if (not isinstance(key, str) or not key or "=" in key or "\0" in key
                        or not isinstance(value, str) or "\0" in value
                        or key.casefold() in folded):
                    raise ValueError
                folded.add(key.casefold())
            if len(subprocess.list2cmdline([str(executable), *self.arguments])) > 32766:
                raise ValueError
            if sum(len(key) + len(value) + 2 for key, value in environment.items()) > 32766:
                raise ValueError
            _plain_path(executable, directory=False)
            _plain_path(cwd, directory=True)
            if getattr(sys, "frozen", False) and os.path.samefile(executable, sys.executable):
                raise ValueError
        except Exception:
            raise EngineProcessError("invalid_command") from None
        object.__setattr__(self, "executable", executable)
        object.__setattr__(self, "cwd", cwd)
        object.__setattr__(self, "environment", MappingProxyType(environment))


def _plain_path(path: Path, *, directory: bool):
    for part in [path, *path.parents]:
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError
    info = path.lstat()
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: bytes
    stderr: bytes


class _SecurityAttributes(C.Structure):
    _fields_ = [("length", C.c_uint32), ("descriptor", C.c_void_p), ("inherit", C.c_int32)]


class _StartupInfo(C.Structure):
    _fields_ = [
        ("cb", C.c_uint32), ("reserved", C.c_wchar_p), ("desktop", C.c_wchar_p),
        ("title", C.c_wchar_p), ("x", C.c_uint32), ("y", C.c_uint32),
        ("x_size", C.c_uint32), ("y_size", C.c_uint32), ("x_chars", C.c_uint32),
        ("y_chars", C.c_uint32), ("fill", C.c_uint32), ("flags", C.c_uint32),
        ("show", C.c_uint16), ("reserved_size", C.c_uint16),
        ("reserved_bytes", C.POINTER(C.c_byte)), ("stdin", C.c_void_p),
        ("stdout", C.c_void_p), ("stderr", C.c_void_p),
    ]


class _StartupInfoEx(C.Structure):
    _fields_ = [("startup", _StartupInfo), ("attributes", C.c_void_p)]


class _ProcessInformation(C.Structure):
    _fields_ = [("process", C.c_void_p), ("thread", C.c_void_p),
               ("process_id", C.c_uint32), ("thread_id", C.c_uint32)]


class _Accounting(C.Structure):
    _fields_ = [("user", C.c_int64), ("kernel", C.c_int64),
               ("period_user", C.c_int64), ("period_kernel", C.c_int64),
               ("faults", C.c_uint32), ("total", C.c_uint32),
               ("active", C.c_uint32), ("terminated", C.c_uint32)]


class _TcpOwnerRow(C.Structure):
    _fields_ = [(name, C.c_uint32) for name in
                ("state", "local_addr", "local_port", "remote_addr", "remote_port", "pid")]


def _tcp_peer_pid(local, peer):
    """Match the connected socket's reverse tuple in the IPv4 owner table."""
    if local[0] != "127.0.0.1" or peer[0] != "127.0.0.1":
        return None
    address = int.from_bytes(socket.inet_aton("127.0.0.1"), sys.byteorder)
    client_port, server_port = socket.htons(local[1]), socket.htons(peer[1])
    get_table = C.WinDLL("iphlpapi").GetExtendedTcpTable
    get_table.argtypes = [C.c_void_p, C.POINTER(C.c_uint32), C.c_int32, C.c_uint32, C.c_int32, C.c_uint32]
    get_table.restype = C.c_uint32
    size = C.c_uint32()
    table = None
    for _ in range(3):
        # TCP_TABLE_OWNER_PID_CONNECTIONS includes the PID of each connection.
        result = get_table(table, C.byref(size), False, socket.AF_INET, 4, 0)
        if result == 0 and table is not None:
            count = C.c_uint32.from_buffer(table).value
            offset = C.sizeof(C.c_uint32)
            if count > (C.sizeof(table) - offset) // C.sizeof(_TcpOwnerRow):
                return None
            for row in (_TcpOwnerRow * count).from_buffer(table, offset):
                if (row.state == 5 and row.local_addr == row.remote_addr == address
                        and (row.local_port & 0xffff) == server_port
                        and (row.remote_port & 0xffff) == client_port):
                    return row.pid or None
            return None
        if result != 122 or not 4 <= size.value <= 16 * 1024 * 1024:
            return None
        table = C.create_string_buffer(size.value)
    return None


def _api():
    api = process_lifetime._kernel32()
    handle, dword, boolean = C.c_void_p, C.c_uint32, C.c_int32
    signatures = {
        "CreatePipe": ([C.POINTER(handle), C.POINTER(handle),
                        C.POINTER(_SecurityAttributes), dword], boolean),
        "CreateFileW": ([C.c_wchar_p, dword, dword, C.POINTER(_SecurityAttributes),
                         dword, dword, handle], handle),
        "InitializeProcThreadAttributeList": ([handle, dword, dword,
                                                C.POINTER(C.c_size_t)], boolean),
        "UpdateProcThreadAttribute": ([handle, dword, C.c_size_t, handle,
                                       C.c_size_t, handle, handle], boolean),
        "DeleteProcThreadAttributeList": ([handle], None),
        "CreateProcessW": ([C.c_wchar_p, C.c_wchar_p, handle, handle, boolean,
                            dword, handle, C.c_wchar_p, C.POINTER(_StartupInfoEx),
                            C.POINTER(_ProcessInformation)], boolean),
        "ResumeThread": ([handle], dword),
        "WaitForSingleObject": ([handle, dword], dword),
        "GetProcessId": ([handle], dword),
        "GetExitCodeProcess": ([handle, C.POINTER(dword)], boolean),
        "TerminateProcess": ([handle, dword], boolean),
        "TerminateJobObject": ([handle, dword], boolean),
        "QueryInformationJobObject": ([handle, C.c_int32, handle, dword, handle], boolean),
        "ReadFile": ([handle, handle, dword, C.POINTER(dword), handle], boolean),
    }
    for name, (arguments, result) in signatures.items():
        function = getattr(api, name)
        function.argtypes, function.restype = arguments, result
    return api


class WindowsProcessBackend:
    """Native adapter; tests may inject the same small method contract."""

    def __init__(self):
        if os.name != "nt":
            raise EngineProcessError("unsupported_platform")
        self.api = _api()

    def protect_parent(self):
        try:
            if not process_lifetime.ensure_process_lifetime().protected:
                raise ValueError
        except BaseException as error:
            raise EngineProcessError("lifetime_unavailable" if isinstance(error, Exception)
                                     else "interrupted") from None

    def create_job(self, handles):
        job = self.api.CreateJobObjectW(None, None)
        if not job:
            raise EngineProcessError("job_create")
        handles["job"] = job
        flags = C.c_uint32()
        if (not self.api.SetHandleInformation(job, 1, 0)
                or not self.api.GetHandleInformation(job, C.byref(flags)) or flags.value & 1):
            raise EngineProcessError("job_configure")
        limits = process_lifetime._ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = 0x2000
        if not self.api.SetInformationJobObject(job, 9, C.byref(limits), C.sizeof(limits)):
            raise EngineProcessError("job_configure")
        inside = C.c_int32()
        if (not self.api.IsProcessInJob(self.api.GetCurrentProcess(), job, C.byref(inside))
                or inside.value):
            raise EngineProcessError("job_verify")

    def spawn_suspended(self, command, handles):
        security = _SecurityAttributes(C.sizeof(_SecurityAttributes), None, True)
        for name in ("stdout", "stderr"):
            reader, writer = C.c_void_p(), C.c_void_p()
            try:
                created = self.api.CreatePipe(C.byref(reader), C.byref(writer),
                                              C.byref(security), 0)
            finally:
                # Out parameters remain inspectable if the call is interrupted
                # after the OS allocates handles but before Python sees return.
                if reader.value:
                    handles[f"{name}_read"] = reader.value
                if writer.value:
                    handles[f"{name}_write"] = writer.value
            if not created:
                raise EngineProcessError("pipe_create")
            flags = C.c_uint32()
            if (not self.api.SetHandleInformation(reader, 1, 0)
                    or not self.api.GetHandleInformation(reader, C.byref(flags))
                    or flags.value & 1):
                raise EngineProcessError("pipe_inheritance")
        stdin = self.api.CreateFileW("NUL", 0x80000000, 3, C.byref(security), 3, 0x80, None)
        if stdin in (None, C.c_void_p(-1).value):
            raise EngineProcessError("pipe_create")
        handles["stdin"] = stdin
        size = C.c_size_t()
        self.api.InitializeProcThreadAttributeList(None, 1, 0, C.byref(size))
        if not 0 < size.value <= 1024 * 1024:
            raise EngineProcessError("spawn")
        attributes = C.create_string_buffer(size.value)
        information = _ProcessInformation()
        initialized = False
        try:
            if not self.api.InitializeProcThreadAttributeList(attributes, 1, 0, C.byref(size)):
                raise EngineProcessError("spawn")
            initialized = True
            inherited = (C.c_void_p * 3)(stdin, handles["stdout_write"], handles["stderr_write"])
            if not self.api.UpdateProcThreadAttribute(attributes, 0, _HANDLE_LIST,
                    inherited, C.sizeof(inherited), None, None):
                raise EngineProcessError("spawn")
            startup = _StartupInfoEx()
            startup.startup.cb = C.sizeof(_StartupInfoEx)
            startup.startup.flags = _STARTF_USESTDHANDLES
            startup.startup.stdin, startup.startup.stdout, startup.startup.stderr = inherited
            startup.attributes = C.cast(attributes, C.c_void_p)
            text = C.create_unicode_buffer(subprocess.list2cmdline(
                [str(command.executable), *command.arguments]))
            pairs = sorted(command.environment.items(), key=lambda pair: pair[0].casefold())
            environment = C.create_unicode_buffer(
                "\0".join(f"{key}={value}" for key, value in pairs) + "\0\0")
            flags = (_CREATE_SUSPENDED | _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT
                     | _EXTENDED_STARTUPINFO_PRESENT)
            if not self.api.CreateProcessW(str(command.executable), text, None, None, True,
                    flags, environment, str(command.cwd), C.byref(startup), C.byref(information)):
                raise EngineProcessError("spawn")
            # Publish exact handles immediately. IDs deliberately leave this scope.
            handles["process"], handles["thread"] = information.process, information.thread
        finally:
            # A successful native spawn may be followed by an interruption in
            # the return boundary. Never discard its suspended process handles.
            if information.process:
                handles["process"] = information.process
            if information.thread:
                handles["thread"] = information.thread
            if initialized:
                self.api.DeleteProcThreadAttributeList(attributes)

    def assign(self, handles):
        if not self.api.AssignProcessToJobObject(handles["job"], handles["process"]):
            raise EngineProcessError("job_assign")
        inside = C.c_int32()
        if (not self.api.IsProcessInJob(handles["process"], handles["job"], C.byref(inside))
                or not inside.value):
            raise EngineProcessError("job_verify")

    def resume(self, handle):
        # One initial suspend count is expected. Other results fail admission.
        if self.api.ResumeThread(handle) != 1:
            raise EngineProcessError("resume")

    def wait(self, handle, milliseconds):
        result = self.api.WaitForSingleObject(handle, milliseconds)
        if result not in (0, _WAIT_TIMEOUT):
            raise EngineProcessError("wait")
        return result == 0

    def exit_code(self, handle):
        code = C.c_uint32()
        if not self.api.GetExitCodeProcess(handle, C.byref(code)):
            raise EngineProcessError("wait")
        # Exit code 259 is legal after a signalled handle; never use it as liveness.
        return int(code.value)

    def owns_tcp_peer(self, handle, local, peer):
        pid = self.process_id(handle)
        return bool(pid and _tcp_peer_pid(local, peer) == pid)

    def process_id(self, handle):
        return self.api.GetProcessId(handle)

    def active_count(self, job):
        accounting = _Accounting()
        if not self.api.QueryInformationJobObject(job, 1, C.byref(accounting),
                                                 C.sizeof(accounting), None):
            raise EngineProcessError("wait")
        return int(accounting.active)

    def terminate_job(self, handle):
        return bool(self.api.TerminateJobObject(handle, 1))

    def terminate_process(self, handle):
        return bool(self.api.TerminateProcess(handle, 1))

    def read(self, handle):
        buffer, read = C.create_string_buffer(64 * 1024), C.c_uint32()
        if not self.api.ReadFile(handle, buffer, len(buffer), C.byref(read), None):
            if C.get_last_error() == _ERROR_BROKEN_PIPE:
                return b""
            raise EngineProcessError("output_read")
        return buffer.raw[:read.value]

    def close(self, handle):
        return bool(self.api.CloseHandle(handle))


class OwnedEngineProcess:
    """Retains one command's native handles until all cleanup is confirmed."""

    def __init__(self, backend, max_output_bytes, retained_resources):
        self._backend = backend
        self._handles = {}
        self._threads = []
        self._resources = list(retained_resources)
        self._state_lock = threading.Lock()
        self._cleanup_lock = threading.Lock()
        self._run_lock = threading.Lock()
        self._output = {"stdout": bytearray(), "stderr": bytearray()}
        self._tails = {"stdout": bytearray(), "stderr": bytearray()}
        self._limit = max_output_bytes
        self._output_count = 0
        self._read_error = None
        self._overflow = False
        self._clean = False
        self._stop_requested = False
        self._exit = None
        self._starting = True
        # Transfer pins before the first callback/native operation. Recovery may
        # inspect this owner while startup is in flight, but cannot close it yet.
        self._retain()

    def _retain(self):
        with _retained_lock:
            if not self._clean:
                _retained[id(self)] = self

    @property
    def cleanup_pending(self):
        return not self._clean

    @property
    def running(self):
        """Whether the service root is running, separately from its owned tree."""
        with self._cleanup_lock:
            process = self._handles.get("process")
            if self._clean or self._stop_requested or process is None:
                return False
            try:
                return not self._backend.wait(process, 0)
            except Exception:
                return False

    def identity(self):
        """Capture the identity of the exact live root retained by this Job."""
        from amika.avatar.recovery import process_identity

        with self._cleanup_lock:
            handle = self._handles.get("process")
            if (not handle or self._clean or self._starting or self._stop_requested
                    or self._backend.wait(handle, 0)):
                raise EngineProcessError("wait")
            pid = self._backend.process_id(handle)
            identity = process_identity(pid)
            if self._backend.wait(handle, 0):
                raise EngineProcessError("wait")
            return identity

    def owns_tcp_peer(self, local, peer):
        """Check the exact connected peer against the retained live root handle."""
        with self._cleanup_lock:
            process = self._handles.get("process")
            if self._clean or self._starting or self._stop_requested or process is None:
                return False
            try:
                return (not self._backend.wait(process, 0)
                        and self._backend.owns_tcp_peer(process, local, peer)
                        and not self._stop_requested and not self._backend.wait(process, 0))
            except Exception:
                return False

    @property
    def active(self):
        with self._cleanup_lock:
            process = self._handles.get("process")
            job = self._handles.get("job")
            if self._clean:
                return False
            try:
                return bool((process and not self._backend.wait(process, 0))
                            or (job and self._backend.active_count(job)))
            except BaseException:
                return True  # Uncertain native state must continue to own admission.

    @property
    def log_tail(self):
        with self._state_lock:
            return bytes(self._tails["stdout"]), bytes(self._tails["stderr"])

    def retain_resource(self, resource):
        """Attach a held pin/lease. Its release must be retryable on failure."""
        with self._cleanup_lock:
            if self._clean:
                raise EngineProcessError("resource_release", self)
            self._resources.append(resource)

    def _drain(self, name, handle):
        try:
            while chunk := self._backend.read(handle):
                if not isinstance(chunk, bytes) or len(chunk) > 64 * 1024:
                    raise EngineProcessError("output_read")
                with self._state_lock:
                    self._tails[name].extend(chunk)
                    del self._tails[name][:-_TAIL_BYTES]
                    if self._limit is not None:
                        remaining = max(0, self._limit - self._output_count)
                        self._output[name].extend(chunk[:remaining])
                        self._output_count += len(chunk)
                        self._overflow |= self._output_count > self._limit
        except BaseException as error:
            with self._state_lock:
                self._read_error = "output_read" if isinstance(error, Exception) else "interrupted"

    def _start(self, command, cancel=None, deadline=None):
        _admit_start(cancel, deadline, self)
        self._backend.protect_parent()
        self._backend.create_job(self._handles)
        _admit_start(cancel, deadline, self)
        self._backend.spawn_suspended(command, self._handles)
        self._backend.assign(self._handles)
        # Parent copies of child-only handles close before execution begins.
        for name in ("stdout_write", "stderr_write", "stdin"):
            self._close_one(name)
        for name in ("stdout", "stderr"):
            thread = threading.Thread(target=self._drain,
                args=(name, self._handles[f"{name}_read"]), daemon=True,
                name=f"AmikaEngine-{name}")
            self._threads.append(thread)
            thread.start()
        _admit_start(cancel, deadline, self)
        self._backend.resume(self._handles["thread"])
        self._close_one("thread")

    def _close_one(self, name):
        handle = self._handles.get(name)
        if handle is not None:
            if not self._backend.close(handle):
                raise EngineProcessError("cleanup_pending", self)
            del self._handles[name]

    def stop(self, timeout_seconds=5.0):
        """Stop only this command tree; retain every unconfirmed cleanup owner."""
        try:
            _seconds(timeout_seconds, maximum=60)
        except BaseException as error:
            self._retain()
            raise EngineProcessError(_failure_code(error), self) from None
        self._stop_requested = True
        return self._stop(timeout_seconds)

    def _stop(self, timeout_seconds=5.0):
        try:
            timeout = _seconds(timeout_seconds, maximum=60)
            deadline = time.monotonic() + timeout
            with self._cleanup_lock:
                if self._clean:
                    return True
                if self._starting:
                    return False
                process, job = self._handles.get("process"), self._handles.get("job")
                # An assignment failure may leave the suspended root outside the
                # command Job. Terminate it only through its retained handle.
                if job:
                    self._backend.terminate_job(job)
                if process and not self._backend.wait(process, 0):
                    self._backend.terminate_process(process)
                while ((process and not self._backend.wait(process, 0))
                       or (job and self._backend.active_count(job))):
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(min(.01, max(0, deadline - time.monotonic())))
                if process and self._exit is None:
                    self._exit = self._backend.exit_code(process)
                for name in ("stdout_write", "stderr_write", "stdin", "thread"):
                    self._close_one(name)
                for thread in self._threads:
                    if thread.ident is not None:
                        thread.join(max(0, deadline - time.monotonic()))
                if any(thread.is_alive() for thread in self._threads):
                    return False
                # Closing a synchronous read handle while its reader is blocked
                # is unsafe. Reader completion is required before handle release.
                for name in ("stdout_read", "stderr_read", "process", "job"):
                    self._close_one(name)
                while self._resources:
                    resource = self._resources[0]
                    release = getattr(resource, "close", None) or getattr(resource, "release", None)
                    if not callable(release) or release() is False:
                        return False
                    self._resources.pop(0)
                with _retained_lock:
                    _retained.pop(id(self), None)
                self._clean = True
                return True
        except BaseException:
            # Any interruption before all native/reader proof is uncertain.
            # Keep handles and remaining leases; an explicit retry owns them.
            self._retain()
            return False

    def run(self, timeout_seconds, cancel=None):
        acquired = False
        try:
            if not self._run_lock.acquire(blocking=False):
                raise EngineProcessError("api", self)
            acquired = True
            return self._run(timeout_seconds, cancel)
        except BaseException as error:
            if acquired and not (isinstance(error, EngineProcessError) and error.owner is self):
                self._stop()
            self._retain()
            raise EngineProcessError(_failure_code(error), self) from None
        finally:
            if acquired:
                self._run_lock.release()

    def _run(self, timeout_seconds, cancel):
        try:
            timeout = _seconds(timeout_seconds, maximum=86400)
        except EngineProcessError as error:
            self._stop()
            raise EngineProcessError(error.code, self) from None
        deadline = time.monotonic() + timeout
        code = None
        try:
            while True:
                # Cancel/deadline win over a simultaneous completed child; no
                # caller may publish a late generation as successful.
                if self._stop_requested or _cancelled(cancel):
                    code = "cancelled"
                    break
                if time.monotonic() >= deadline:
                    code = "deadline"
                    break
                with self._state_lock:
                    code = self._read_error or ("output_limit" if self._overflow else None)
                if code:
                    break
                # Keep exact handle use serialized with close/retry. A caller
                # stopping this owner cannot make the runner query a recycled
                # native handle or accept that stop as successful generation.
                with self._cleanup_lock:
                    process = self._handles.get("process")
                    if process is None or self._clean:
                        code = "cancelled"
                        break
                    if self._backend.wait(process, 10):
                        self._exit = self._backend.exit_code(process)
                        break
        except EngineProcessError as error:
            code = error.code
        except BaseException as error:
            code = _failure_code(error)
        cleaned = self._stop()
        # Complete drain can discover overflow or an I/O failure after root exit.
        with self._state_lock:
            code = code or self._read_error or ("output_limit" if self._overflow else None)
            stdout, stderr = bytes(self._output["stdout"]), bytes(self._output["stderr"])
        if self._stop_requested or _cancelled(cancel):
            code = "cancelled"
        elif time.monotonic() >= deadline:
            code = code or "deadline"
        if code or not cleaned:
            raise EngineProcessError(code or "cleanup_pending", self)
        return CommandResult(self._exit, stdout, stderr)


def _seconds(value, *, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EngineProcessError("invalid_command")
    if not math.isfinite(value) or not 0 < value <= maximum:
        raise EngineProcessError("invalid_command")
    return float(value)


def _cancelled(cancel):
    if cancel is None:
        return False
    try:
        return bool(cancel.is_set()) if isinstance(cancel, threading.Event) else bool(cancel())
    except BaseException:
        return True


def _admit_start(cancel, deadline, owner):
    if owner._stop_requested or _cancelled(cancel):
        raise EngineProcessError("cancelled", owner)
    if deadline is not None and time.monotonic() >= deadline:
        raise EngineProcessError("deadline", owner)


def _validate_start(command, max_output_bytes, deadline):
    if (not isinstance(command, ProcessCommand)
            or (max_output_bytes is not None and (isinstance(max_output_bytes, bool)
                or not isinstance(max_output_bytes, int) or not 1 <= max_output_bytes <= _MAX_OUTPUT))
            or (deadline is not None and (isinstance(deadline, bool)
                or not isinstance(deadline, (int, float)) or not math.isfinite(deadline)))):
        raise EngineProcessError("invalid_command")


def _start_owner(owner, command, backend, cancel, deadline):
    try:
        try:
            _admit_start(cancel, deadline, owner)
            owner._backend = backend if backend is not None else WindowsProcessBackend()
            owner._start(command, cancel, deadline)
        finally:
            owner._starting = False
    except BaseException as error:
        code = _failure_code(error)
        owner._retain()
        owner._stop()
        raise EngineProcessError(code, owner) from None
    return owner


def start_owned_process(command: ProcessCommand, *, backend=None,
                        max_output_bytes: int | None = 1024 * 1024,
                        retained_resources=(), cancel=None,
                        deadline: float | None = None, on_owner=None) -> OwnedEngineProcess:
    """Create an owned command. ``None`` capture retains only bounded log tails."""
    _validate_start(command, max_output_bytes, deadline)
    owner = OwnedEngineProcess(backend, max_output_bytes, retained_resources)
    try:
        if on_owner is not None:
            on_owner(owner)
        return _start_owner(owner, command, backend, cancel, deadline)
    except BaseException as error:
        owner._starting = False
        if not (isinstance(error, EngineProcessError) and error.owner is owner):
            owner._stop()
        owner._retain()
        raise EngineProcessError(_failure_code(error), owner) from None


def run_owned_command(command: ProcessCommand, *, timeout_seconds: float,
                      cancel: threading.Event | Callable[[], bool] | None = None,
                      max_output_bytes: int = 1024 * 1024, backend=None,
                      retained_resources=()) -> CommandResult:
    """Bounded worker command, suitable for pinned extractors and engine CLIs."""
    timeout = _seconds(timeout_seconds, maximum=86400)
    deadline = time.monotonic() + timeout
    _validate_start(command, max_output_bytes, deadline)
    # Create the concrete owner in this public boundary before calling any
    # startup/runner hook. An interruption at a returning spawn call must not
    # leave the bootstrap holding pins without knowing their new process owner.
    owner = OwnedEngineProcess(backend, max_output_bytes, retained_resources)
    try:
        _start_owner(owner, command, backend, cancel, deadline)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            owner._stop()
            raise EngineProcessError("deadline", owner)
        return owner.run(remaining, cancel)
    except BaseException as error:
        owner._starting = False
        if not (isinstance(error, EngineProcessError) and error.owner is owner):
            owner._stop()
        owner._retain()
        raise EngineProcessError(_failure_code(error), owner) from None


def retained_process_owners() -> tuple[OwnedEngineProcess, ...]:
    """Explicit recovery inventory, with no discovery of preexisting processes."""
    with _retained_lock:
        return tuple(_retained.values())
