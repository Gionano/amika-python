"""Job setup fixtures and real disposable Windows process trees; no devices."""

import ctypes as C
from dataclasses import FrozenInstanceError, asdict
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from amika.core import process_lifetime as lifetime


class Kernel:
    def __init__(self):
        self.calls = []
        self.failure = None
        self.inherited = False
        self.inside = True
        self.close_allowed = True
        self.next_handle = 410

    def GetCurrentProcess(self):
        return -1

    def GetProcessTimes(self, process, created, *other):
        self.calls.append("identity")
        value = C.cast(created, C.POINTER(lifetime._FileTime)).contents
        value.low, value.high = 123, 456
        return self.failure != "identity"

    def CreateJobObjectW(self, security, name):
        self.calls.append(("create", security, name))
        self.next_handle += 1
        return 0 if self.failure == "job_create" else self.next_handle

    def SetHandleInformation(self, handle, mask, flags):
        self.calls.append(("inheritance", handle, mask, flags))
        return self.failure != "job_inheritance"

    def GetHandleInformation(self, handle, flags):
        C.cast(flags, C.POINTER(C.c_uint32)).contents.value = int(self.inherited)
        return self.failure != "handle_query"

    def SetInformationJobObject(self, handle, kind, pointer, size):
        flags = C.cast(pointer, C.POINTER(lifetime._ExtendedLimitInformation)).contents
        self.calls.append(("configure", handle, kind, size,
                           flags.BasicLimitInformation.LimitFlags))
        return self.failure != "job_configure"

    def AssignProcessToJobObject(self, handle, process):
        self.calls.append(("assign", handle, process))
        if self.failure == "assignment_exception":
            raise OSError("private native fixture text")
        return self.failure != "job_assign"

    def IsProcessInJob(self, process, handle, inside):
        self.calls.append(("verify", handle))
        C.cast(inside, C.POINTER(C.c_int32)).contents.value = int(self.inside)
        return self.failure != "job_verify"

    def CloseHandle(self, handle):
        self.calls.append(("close", handle))
        return self.close_allowed


@pytest.fixture
def kernel(monkeypatch):
    fixture = Kernel()
    monkeypatch.setattr(lifetime.os, "name", "nt")
    monkeypatch.setattr(lifetime, "_kernel32", lambda: fixture)
    monkeypatch.setattr(lifetime, "_owner", None)
    monkeypatch.setattr(lifetime, "_unassigned", None)
    return fixture


def closed(kernel):
    return [call for call in kernel.calls if isinstance(call, tuple) and call[0] == "close"]


def test_setup_is_unnamed_noninheritable_verified_and_retained(kernel):
    assert lifetime.process_lifetime_status() is None
    status = lifetime.ensure_process_lifetime()
    assert asdict(status) == {"owner_pid": os.getpid(),
        "owner_created_100ns": (456 << 32) | 123, "protected": True,
        "handle_inheritable": False}
    assert kernel.calls == ["identity", ("create", None, None),
        ("inheritance", 411, 1, 0), ("configure", 411, 9, 144, 0x2000),
        ("assign", 411, -1), ("verify", 411)]
    assert not closed(kernel)
    assert lifetime.process_lifetime_status() == status
    assert lifetime.ensure_process_lifetime() == status
    assert len(kernel.calls) == 6
    with pytest.raises(FrozenInstanceError):
        status.protected = False


def test_concurrent_setup_creates_only_one_owned_job(kernel):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: lifetime.ensure_process_lifetime(), range(32)))
    assert all(value == results[0] for value in results)
    assert sum(isinstance(call, tuple) and call[0] == "create" for call in kernel.calls) == 1
    assert not closed(kernel)


@pytest.mark.parametrize("failure,stage,has_handle", [
    ("identity", "identity", False), ("job_create", "job_create", False),
    ("job_inheritance", "job_inheritance", True),
    ("handle_query", "job_inheritance", True), ("job_configure", "job_configure", True),
    ("job_assign", "job_assign", True),
])
def test_failed_setup_closes_only_unassigned_jobs_and_never_claims_protection(
        kernel, failure, stage, has_handle):
    kernel.failure = failure
    with pytest.raises(lifetime.ProcessLifetimeError) as caught:
        lifetime.ensure_process_lifetime()
    assert caught.value.code == "ownership_failed" and caught.value.stage == stage
    assert "private" not in str(caught.value)
    assert closed(kernel) == ([("close", 411)] if has_handle else [])
    assert lifetime.process_lifetime_status() is None
    assert lifetime._unassigned is None


def test_inheritable_job_cannot_be_assigned(kernel):
    kernel.inherited = True
    with pytest.raises(lifetime.ProcessLifetimeError) as caught:
        lifetime.ensure_process_lifetime()
    assert caught.value.stage == "job_inheritance"
    assert closed(kernel) == [("close", 411)]
    assert not any(isinstance(call, tuple) and call[0] == "assign" for call in kernel.calls)


@pytest.mark.parametrize("query_succeeds", [False, True])
def test_post_assignment_verification_failure_preserves_job_and_retries_only_query(
        kernel, query_succeeds):
    kernel.failure = None if query_succeeds else "job_verify"
    kernel.inside = False
    with pytest.raises(lifetime.ProcessLifetimeError) as caught:
        lifetime.ensure_process_lifetime()
    assert caught.value.stage == "job_verify"
    assert not lifetime.process_lifetime_status().protected
    assert not closed(kernel)
    kernel.failure, kernel.inside = None, True
    assert lifetime.ensure_process_lifetime().protected
    assert sum(isinstance(call, tuple) and call[0] == "create" for call in kernel.calls) == 1
    assert not closed(kernel)


def test_uncertain_assignment_exception_retains_handle_without_a_killing_close(kernel):
    kernel.failure = "assignment_exception"
    with pytest.raises(lifetime.ProcessLifetimeError) as caught:
        lifetime.ensure_process_lifetime()
    assert caught.value.stage == "job_assign"
    assert not lifetime.process_lifetime_status().protected
    assert not closed(kernel)
    kernel.failure = None
    assert lifetime.ensure_process_lifetime().protected
    assert not closed(kernel)


def test_unassigned_close_failure_retains_one_handle_until_successful_retry(kernel):
    kernel.failure, kernel.close_allowed = "job_configure", False
    with pytest.raises(lifetime.ProcessLifetimeError) as caught:
        lifetime.ensure_process_lifetime()
    assert caught.value.stage == "job_cleanup" and lifetime._unassigned is not None
    with pytest.raises(lifetime.ProcessLifetimeError):
        lifetime.ensure_process_lifetime()
    assert sum(isinstance(call, tuple) and call[0] == "create" for call in kernel.calls) == 1
    kernel.failure, kernel.close_allowed = None, True
    assert lifetime.ensure_process_lifetime().protected
    assert lifetime._unassigned is None
    assert closed(kernel) == [("close", 411)] * 3


def test_wrong_process_identity_cannot_reuse_an_owned_parent_status(kernel, monkeypatch):
    lifetime.ensure_process_lifetime()
    monkeypatch.setattr(lifetime.os, "getpid", lambda: 777)
    assert lifetime.process_lifetime_status() is None
    with pytest.raises(lifetime.ProcessLifetimeError) as caught:
        lifetime.ensure_process_lifetime()
    assert caught.value.stage == "identity" and not closed(kernel)


def test_unsupported_platform_and_unknown_diagnostics_fail_closed(kernel, monkeypatch):
    monkeypatch.setattr(lifetime.os, "name", "posix")
    with pytest.raises(lifetime.ProcessLifetimeError) as caught:
        lifetime.ensure_process_lifetime()
    assert caught.value.stage == "unsupported_platform" and not kernel.calls
    assert lifetime.ProcessLifetimeError("private diagnostic path").stage == "api"


def test_windows_extended_limit_abi_is_not_pointer_truncated():
    assert C.sizeof(C.c_void_p) == 8
    assert C.sizeof(lifetime._FileTime) == 8
    assert C.sizeof(lifetime._BasicLimitInformation) == 64
    assert C.sizeof(lifetime._ExtendedLimitInformation) == 144
    assert lifetime._BasicLimitInformation.MinimumWorkingSetSize.offset == 24
    assert lifetime._BasicLimitInformation.Affinity.offset == 48


TREE_SCRIPT = r'''
import ctypes as C
from dataclasses import asdict
import json
import os
from pathlib import Path
import subprocess
import sys
import time

def wait_json(path):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            return json.loads(path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(.01)
    raise RuntimeError('fixture readiness timeout')

role, root = sys.argv[1], Path(sys.argv[2])
if role == 'leaf':
    (root / 'leaf.json').write_text(json.dumps({'pid': os.getpid()}))
    while True:
        time.sleep(.1)
if role == 'worker':
    from amika.core import process_lifetime as lifetime
    api = lifetime._kernel32()
    api.QueryInformationJobObject.argtypes = [C.c_void_p, C.c_int32, C.c_void_p, C.c_uint32, C.c_void_p]
    api.QueryInformationJobObject.restype = C.c_int32
    limits = lifetime._ExtendedLimitInformation()
    # The numeric value came over argv; no native job handle was inherited.
    inherited_handle = bool(api.QueryInformationJobObject(
        int(sys.argv[3]), 9, C.byref(limits), C.sizeof(limits), None))
    leaf = subprocess.Popen([sys.executable, __file__, 'leaf', str(root)],
                            close_fds=False, creationflags=0x08000000)
    ready = wait_json(root / 'leaf.json')
    (root / 'worker.json').write_text(json.dumps({'pid': os.getpid(),
        'leaf_pid': ready['pid'], 'inherited_handle': inherited_handle}))
    while True:
        time.sleep(.1)
if role == 'parent':
    from amika.core import process_lifetime as lifetime
    status = lifetime.ensure_process_lifetime()
    owner = lifetime._owner
    worker = subprocess.Popen([sys.executable, __file__, 'worker', str(root), str(owner.handle)],
                              close_fds=False, creationflags=0x08000000)
    ready = wait_json(root / 'worker.json')
    class Members(C.Structure):
        _fields_ = [('assigned', C.c_uint32), ('count', C.c_uint32), ('pids', C.c_size_t * 16)]
    owner.api.QueryInformationJobObject.argtypes = [C.c_void_p, C.c_int32, C.c_void_p, C.c_uint32, C.c_void_p]
    owner.api.QueryInformationJobObject.restype = C.c_int32
    members = Members()
    assert owner.api.QueryInformationJobObject(owner.handle, 3, C.byref(members), C.sizeof(members), None)
    flags = C.c_uint32()
    assert owner.api.GetHandleInformation(owner.handle, C.byref(flags))
    (root / 'ready.json').write_text(json.dumps({'status': asdict(status), 'worker': ready,
        'members': list(members.pids[:members.count]), 'handle_flags': flags.value}))
    while not (root / 'exit.flag').exists():
        time.sleep(.01)
    os._exit(17)
'''


def observer_api():
    api = C.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [C.c_uint32, C.c_int32, C.c_uint32]
    api.OpenProcess.restype = C.c_void_p
    api.WaitForSingleObject.argtypes = [C.c_void_p, C.c_uint32]
    api.WaitForSingleObject.restype = C.c_uint32
    api.TerminateProcess.argtypes = [C.c_void_p, C.c_uint32]
    api.TerminateProcess.restype = C.c_int32
    api.CloseHandle.argtypes = [C.c_void_p]
    api.CloseHandle.restype = C.c_int32
    return api


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Objects")
@pytest.mark.parametrize("termination", ["os_exit", "terminate"])
def test_actual_parent_death_kills_inherited_children_without_inherited_job_handle(
        tmp_path, termination):
    script = tmp_path / "process_tree.py"
    script.write_text(TREE_SCRIPT, encoding="utf-8")
    unrelated_root, owned_root = tmp_path / "unrelated", tmp_path / "owned"
    unrelated_root.mkdir()
    owned_root.mkdir()
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               PYTHONDONTWRITEBYTECODE="1")
    # Windows venv python.exe may be a redirector whose PID differs from the
    # CPython child. This tiny stdlib-only tree uses the actual interpreter.
    interpreter = getattr(sys, "_base_executable", sys.executable)
    unrelated = subprocess.Popen([interpreter, str(script), "leaf", str(unrelated_root)],
        cwd=Path(__file__).resolve().parents[1], env=env, creationflags=0x08000000)
    parent = None
    api, observed = observer_api(), []
    try:
        parent = subprocess.Popen([interpreter, str(script), "parent", str(owned_root)],
            cwd=Path(__file__).resolve().parents[1], env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, creationflags=0x08000000)
        deadline = time.monotonic() + 12
        ready_path = owned_root / "ready.json"
        while not ready_path.exists() and parent.poll() is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready_path.exists(), "owned worker fixture never became ready"
        ready = json.loads(ready_path.read_text())
        assert ready["status"]["protected"] and not ready["status"]["handle_inheritable"]
        assert ready["status"]["owner_pid"] == parent.pid
        assert ready["status"]["owner_created_100ns"] > 0
        assert ready["handle_flags"] & lifetime.HANDLE_FLAG_INHERIT == 0
        assert not ready["worker"]["inherited_handle"]
        members = {parent.pid, ready["worker"]["pid"], ready["worker"]["leaf_pid"]}
        assert members <= set(ready["members"])
        for pid in sorted(members - {parent.pid}):
            handle = api.OpenProcess(0x100000 | 0x1, False, pid)
            assert handle and api.WaitForSingleObject(handle, 0) == 258
            observed.append(handle)
        assert unrelated.poll() is None
        if termination == "os_exit":
            (owned_root / "exit.flag").write_bytes(b"exit")
            assert parent.wait(timeout=8) == 17
        else:
            parent.terminate()  # Uses the Popen object's retained exact process handle.
            parent.wait(timeout=8)
        assert all(api.WaitForSingleObject(handle, 5000) == 0 for handle in observed)
        assert unrelated.poll() is None
        parent.communicate(timeout=3)
    finally:
        if parent is not None:
            if parent.poll() is None:
                parent.terminate()
            parent.communicate(timeout=8)
        for handle in observed:
            if api.WaitForSingleObject(handle, 0) == 258:
                api.TerminateProcess(handle, 91)
                api.WaitForSingleObject(handle, 3000)
            assert api.CloseHandle(handle)
        if unrelated.poll() is None:
            unrelated.terminate()
        unrelated.wait(timeout=5)
