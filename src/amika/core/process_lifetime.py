"""Windows process-tree lifetime protection, established before owned spawn.

One unnamed, non-inheritable job handle belongs to the current process. Future
children inherit its job association atomically through CreateProcess. The OS
closes the handle on process exit and terminates surviving job members.

There is deliberately no close, destructor, or atexit callback: closing the last
handle while its owning process is a member would terminate that process too.
"""

import ctypes as C
from dataclasses import dataclass, field
import os
import threading


HANDLE_FLAG_INHERIT = 0x1
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_STAGES = frozenset({"unsupported_platform", "api", "identity", "job_create",
                     "job_inheritance", "job_configure", "job_assign", "job_verify", "job_cleanup"})


class ProcessLifetimeError(RuntimeError):
    """A bounded diagnostic without native exception text or process handles."""

    code = "ownership_failed"

    def __init__(self, stage):
        self.stage = stage if isinstance(stage, str) and stage in _STAGES else "api"
        super().__init__("Owned-process lifetime protection is unavailable.")


@dataclass(frozen=True)
class ProcessLifetimeStatus:
    owner_pid: int
    owner_created_100ns: int
    protected: bool
    handle_inheritable: bool = False


class _FileTime(C.Structure):
    _fields_ = [("low", C.c_uint32), ("high", C.c_uint32)]


class _BasicLimitInformation(C.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", C.c_int64),
        ("PerJobUserTimeLimit", C.c_int64),
        ("LimitFlags", C.c_uint32),
        ("MinimumWorkingSetSize", C.c_size_t),
        ("MaximumWorkingSetSize", C.c_size_t),
        ("ActiveProcessLimit", C.c_uint32),
        ("Affinity", C.c_size_t),
        ("PriorityClass", C.c_uint32),
        ("SchedulingClass", C.c_uint32),
    ]


class _IoCounters(C.Structure):
    _fields_ = [(name, C.c_uint64) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
    )]


class _ExtendedLimitInformation(C.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", C.c_size_t),
        ("JobMemoryLimit", C.c_size_t),
        ("PeakProcessMemoryUsed", C.c_size_t),
        ("PeakJobMemoryUsed", C.c_size_t),
    ]


@dataclass
class _Owner:
    api: object = field(repr=False)
    handle: object = field(repr=False)
    pid: int
    created: int
    verified: bool = False

    def status(self):
        return ProcessLifetimeStatus(self.pid, self.created, self.verified)


_lock = threading.Lock()
_owner = None
_unassigned = None


def _kernel32():
    api = C.WinDLL("kernel32", use_last_error=True)
    handle, dword, boolean = C.c_void_p, C.c_uint32, C.c_int32
    api.GetCurrentProcess.argtypes = []
    api.GetCurrentProcess.restype = handle
    api.GetProcessTimes.argtypes = [handle, *([C.POINTER(_FileTime)] * 4)]
    api.GetProcessTimes.restype = boolean
    api.CreateJobObjectW.argtypes = [C.c_void_p, C.c_wchar_p]
    api.CreateJobObjectW.restype = handle
    api.SetHandleInformation.argtypes = [handle, dword, dword]
    api.SetHandleInformation.restype = boolean
    api.GetHandleInformation.argtypes = [handle, C.POINTER(dword)]
    api.GetHandleInformation.restype = boolean
    api.SetInformationJobObject.argtypes = [handle, C.c_int32, C.c_void_p, dword]
    api.SetInformationJobObject.restype = boolean
    api.AssignProcessToJobObject.argtypes = [handle, handle]
    api.AssignProcessToJobObject.restype = boolean
    api.IsProcessInJob.argtypes = [handle, handle, C.POINTER(boolean)]
    api.IsProcessInJob.restype = boolean
    api.CloseHandle.argtypes = [handle]
    api.CloseHandle.restype = boolean
    return api


def _creation_time(api, process):
    created, ended, kernel, user = (_FileTime() for _ in range(4))
    if not api.GetProcessTimes(process, C.byref(created), C.byref(ended),
                               C.byref(kernel), C.byref(user)):
        raise ProcessLifetimeError("identity")
    value = (created.high << 32) | created.low
    if value <= 0:
        raise ProcessLifetimeError("identity")
    return value


def _verify(owner):
    inside = C.c_int32()
    try:
        succeeded = owner.api.IsProcessInJob(
            owner.api.GetCurrentProcess(), owner.handle, C.byref(inside))
    except Exception:
        raise ProcessLifetimeError("job_verify") from None
    if not succeeded or not inside.value:
        raise ProcessLifetimeError("job_verify")
    owner.verified = True
    return owner.status()


def _close_unassigned(api, handle):
    """Only jobs known not to contain the caller may be closed here."""
    global _unassigned
    _unassigned = (api, handle)
    try:
        succeeded = api.CloseHandle(handle)
    except Exception:
        succeeded = False
    if not succeeded:
        raise ProcessLifetimeError("job_cleanup")
    _unassigned = None


def ensure_process_lifetime() -> ProcessLifetimeStatus:
    """Protect future worker/descendant creation before calling Process.start.

    Failure prevents spawn. A post-assignment verification failure retains the
    handle and can retry verification; it never closes a job containing us.
    """
    global _owner
    if os.name != "nt":
        raise ProcessLifetimeError("unsupported_platform")
    with _lock:
        if _owner is not None:
            if _owner.pid != os.getpid():
                raise ProcessLifetimeError("identity")
            return _owner.status() if _owner.verified else _verify(_owner)
        if _unassigned is not None:
            _close_unassigned(*_unassigned)
        api = handle = None
        stage = "api"
        assignment_started = False
        try:
            api = _kernel32()
            process = api.GetCurrentProcess()
            stage = "identity"
            created = _creation_time(api, process)
            stage = "job_create"
            handle = api.CreateJobObjectW(None, None)
            if not handle:
                raise ProcessLifetimeError(stage)
            stage = "job_inheritance"
            flags = C.c_uint32()
            if (not api.SetHandleInformation(handle, HANDLE_FLAG_INHERIT, 0)
                    or not api.GetHandleInformation(handle, C.byref(flags))
                    or flags.value & HANDLE_FLAG_INHERIT):
                raise ProcessLifetimeError(stage)
            stage = "job_configure"
            limits = _ExtendedLimitInformation()
            limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not api.SetInformationJobObject(handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                              C.byref(limits), C.sizeof(limits)):
                raise ProcessLifetimeError(stage)
            stage = "job_assign"
            assignment_started = True
            assigned = api.AssignProcessToJobObject(handle, process)
            assignment_started = False
            if not assigned:
                raise ProcessLifetimeError(stage)
            # Publish retained ownership immediately after successful assignment.
            # Closing this handle from here onward could kill the current process.
            _owner = _Owner(api, handle, os.getpid(), created)
            return _verify(_owner)
        except ProcessLifetimeError:
            if handle and _owner is None:
                _close_unassigned(api, handle)
            raise
        except Exception:
            if handle and _owner is None:
                if assignment_started:
                    # A native-call exception has uncertain assignment outcome.
                    # Retain it until exit and permit only membership verification.
                    _owner = _Owner(api, handle, os.getpid(), created)
                else:
                    _close_unassigned(api, handle)
            raise ProcessLifetimeError(stage) from None


def process_lifetime_status() -> ProcessLifetimeStatus | None:
    """Inspect current-process protection without creating or closing a job."""
    with _lock:
        return _owner.status() if _owner is not None and _owner.pid == os.getpid() else None
