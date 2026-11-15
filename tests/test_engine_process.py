"""Owned engine trees and bounded output, using synthetic commands only."""

import ctypes as C
from dataclasses import FrozenInstanceError
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

import pytest

from amika.setup import engine_process as engines


class Backend:
    def __init__(self, *, finish=True, output=(b"hello", b""), failure=None):
        self.calls = []
        self.finish = finish
        self.failure = failure
        self.live = False
        self.assigned = False
        self.descendants = 0
        self.close_allowed = True
        self.stop_allowed = True
        self.exit = 0
        self.reads = {}
        for name, content in zip(("stdout_read", "stderr_read"), output):
            self.reads[name] = queue.Queue()
            for offset in range(0, len(content), 65536):
                self.reads[name].put(content[offset:offset + 65536])
            self.reads[name].put(b"")

    def stage(self, stage):
        self.calls.append(stage)
        if self.failure == stage:
            raise engines.EngineProcessError(stage)
        if self.failure == stage + "_exception":
            raise OSError("private engine credential fixture")

    def protect_parent(self):
        self.stage("lifetime_unavailable")

    def create_job(self, handles):
        self.stage("job_create")
        handles["job"] = "job"
        self.stage("job_configure")

    def spawn_suspended(self, command, handles):
        self.stage("spawn")
        handles.update({name: name for name in (
            "process", "thread", "stdout_read", "stdout_write", "stderr_read",
            "stderr_write", "stdin")})
        self.live = True

    def assign(self, handles):
        self.stage("job_assign")
        self.assigned = True
        self.stage("job_verify")

    def resume(self, thread):
        self.stage("resume")

    def wait(self, handle, milliseconds):
        assert handle == "process"
        if milliseconds and self.finish:
            self.live = False
        if milliseconds and self.live:
            time.sleep(milliseconds / 1000)
        return not self.live

    def exit_code(self, handle):
        assert handle == "process" and not self.live
        return self.exit

    def active_count(self, handle):
        assert handle == "job"
        return int(self.live and self.assigned) + self.descendants

    def terminate_job(self, handle):
        self.calls.append(("terminate_job", handle))
        if self.stop_allowed:
            self.descendants = 0
            if self.assigned:
                self.live = False
        return self.stop_allowed

    def terminate_process(self, handle):
        self.calls.append(("terminate_process", handle))
        if self.stop_allowed:
            self.live = False
        return self.stop_allowed

    def read(self, handle):
        return self.reads[handle].get()

    def close(self, handle):
        self.calls.append(("close", handle))
        return self.close_allowed


@pytest.fixture
def command(tmp_path):
    executable = tmp_path / "synthetic.exe"
    executable.write_bytes(b"fixture, never executed by fake backend")
    return engines.ProcessCommand(executable, ("hello world", "--option=-1"), tmp_path,
                                  {"SystemRoot": "C:\\Windows", "fixture": "explicit"})


@pytest.fixture(autouse=True)
def no_leaked_fixture_owners():
    before = set(engines.retained_process_owners())
    yield
    for owner in set(engines.retained_process_owners()) - before:
        if isinstance(owner._backend, Backend):
            owner._backend.stop_allowed = owner._backend.close_allowed = True
        assert owner.stop(), "test must release its exact retained owners"


def test_suspended_assignment_precedes_resume_and_only_command_job_is_closed(command):
    backend = Backend(output=(b"stdout", b"stderr"))
    result = engines.run_owned_command(command, timeout_seconds=1, backend=backend)
    assert result == engines.CommandResult(0, b"stdout", b"stderr")
    assert backend.calls.index("spawn") < backend.calls.index("job_assign")
    assert backend.calls.index("job_verify") < backend.calls.index("resume")
    assert backend.calls.index(("close", "stdin")) < backend.calls.index("resume")
    assert backend.calls[-1] == ("close", "job")
    assert not engines.retained_process_owners()
    assert ("terminate_process", "process") not in backend.calls


@pytest.mark.parametrize("stage", ["lifetime_unavailable", "job_create", "job_configure",
    "spawn", "job_assign", "job_assign_exception", "job_verify", "resume", "resume_exception"])
def test_failed_spawn_never_loses_exact_handles_or_resumes_before_admission(command, stage):
    backend = Backend(failure=stage, finish=False)
    with pytest.raises(engines.EngineProcessError) as caught:
        engines.start_owned_process(command, backend=backend)
    error = caught.value
    assert error.owner is not None and not error.owner.cleanup_pending
    assert "private" not in str(error)
    if "process" in [call[1] for call in backend.calls if isinstance(call, tuple)]:
        assert not backend.live
    if stage in ("job_assign", "job_assign_exception"):
        assert "resume" not in backend.calls
        assert ("terminate_process", "process") in backend.calls
    assert not engines.retained_process_owners()


def test_failed_assignment_cleanup_retains_handles_and_lease_until_retry(command):
    class Lease:
        closed = False
        def close(self):
            self.closed = True

    lease = Lease()
    backend = Backend(failure="job_assign", finish=False)
    backend.close_allowed = False
    with pytest.raises(engines.EngineProcessError) as caught:
        engines.start_owned_process(command, backend=backend, retained_resources=(lease,))
    owner = caught.value.owner
    assert owner.cleanup_pending and not owner.active and not lease.closed
    assert owner in engines.retained_process_owners()
    assert owner._handles["process"] == "process"
    backend.close_allowed = True
    assert owner.stop() and not owner.cleanup_pending and lease.closed


def test_descendant_death_is_required_even_after_successful_root_exit(command):
    backend = Backend()
    owner = engines.start_owned_process(command, backend=backend)
    backend.live = False
    backend.descendants = 1
    backend.stop_allowed = False
    assert owner.active and not owner.stop(.02)
    assert owner.cleanup_pending and "job" in owner._handles
    backend.stop_allowed = True
    assert owner.stop() and not owner.active


@pytest.mark.parametrize("reason", ["cancelled", "deadline"])
def test_cancel_or_deadline_stops_command_and_never_returns_success(command, reason):
    backend = Backend(finish=False)
    cancellation = threading.Event()
    owner = engines.start_owned_process(command, backend=backend)
    if reason == "cancelled":
        cancellation.set()
    with pytest.raises(engines.EngineProcessError) as caught:
        owner.run(.025, cancellation)
    assert caught.value.code == reason and caught.value.owner is owner
    assert not owner.cleanup_pending and not backend.live


def test_pre_cancelled_command_does_not_spawn(command):
    backend = Backend()
    with pytest.raises(engines.EngineProcessError) as caught:
        engines.run_owned_command(command, timeout_seconds=1, cancel=lambda: True, backend=backend)
    assert caught.value.code == "cancelled" and not backend.calls


def test_pre_cancelled_admission_releases_transferred_lease_without_native_backend(command):
    class Lease:
        released = False
        def close(self):
            self.released = True

    lease = Lease()
    with pytest.raises(engines.EngineProcessError) as caught:
        engines.run_owned_command(command, timeout_seconds=1, cancel=lambda: True,
                                  retained_resources=(lease,))
    assert caught.value.code == "cancelled" and lease.released
    assert caught.value.owner is not None and not caught.value.owner.cleanup_pending


def test_cancel_after_assignment_never_resumes_engine_code(command):
    cancellation = threading.Event()
    class CancellingBackend(Backend):
        def assign(self, handles):
            super().assign(handles)
            cancellation.set()

    backend = CancellingBackend(finish=False)
    with pytest.raises(engines.EngineProcessError) as caught:
        engines.start_owned_process(command, backend=backend, cancel=cancellation)
    assert caught.value.code == "cancelled" and "resume" not in backend.calls
    assert not backend.live and not caught.value.owner.cleanup_pending


def test_spawn_time_belongs_to_command_deadline_and_late_child_is_never_resumed(command):
    class DelayedBackend(Backend):
        def spawn_suspended(self, command, handles):
            super().spawn_suspended(command, handles)
            time.sleep(.03)

    backend = DelayedBackend(finish=False)
    with pytest.raises(engines.EngineProcessError) as caught:
        engines.run_owned_command(command, timeout_seconds=.01, backend=backend)
    assert caught.value.code == "deadline" and "resume" not in backend.calls
    assert not backend.live and not caught.value.owner.cleanup_pending


def test_unconfirmed_pipe_reader_retains_read_handles_until_explicit_retry(command):
    backend = Backend()
    backend.reads["stdout_read"] = queue.Queue()
    owner = engines.start_owned_process(command, backend=backend)
    backend.live = False
    assert not owner.stop(.02) and owner.cleanup_pending and not owner.active
    assert ("close", "stdout_read") not in backend.calls
    backend.reads["stdout_read"].put(b"")
    assert owner.stop() and ("close", "stdout_read") in backend.calls


def test_native_read_failure_cannot_become_successful_command_result(command):
    class FailedReader(Backend):
        def read(self, handle):
            raise OSError("private log fixture text")

    owner = engines.start_owned_process(command, backend=FailedReader())
    with pytest.raises(engines.EngineProcessError) as caught:
        owner.run(1)
    assert caught.value.code == "output_read" and "private" not in str(caught.value)
    assert not owner.cleanup_pending


def test_concurrent_explicit_stop_cannot_reuse_closed_handle_or_publish_success(command):
    backend = Backend(finish=False)
    owner = engines.start_owned_process(command, backend=backend)
    result = queue.Queue()
    def run():
        try:
            result.put(owner.run(1))
        except engines.EngineProcessError as error:
            result.put(error)

    thread = threading.Thread(target=run)
    thread.start()
    assert owner.stop()
    thread.join(2)
    assert not thread.is_alive()
    error = result.get_nowait()
    assert isinstance(error, engines.EngineProcessError) and error.code == "cancelled"
    assert not owner.cleanup_pending


def test_signalled_handle_exit_code_259_is_valid_exit_not_liveness(command):
    backend = Backend()
    backend.exit = 259
    assert engines.run_owned_command(command, timeout_seconds=1, backend=backend).exit_code == 259


class InterruptionBackend(Backend):
    def __init__(self, phase, interruption, *, cleanup_fails=False):
        super().__init__()
        self.phase, self.interruption = phase, interruption
        self.interrupt_pending, self.cleanup_fails, self.resumed = True, cleanup_fails, False

    def interrupt(self, phase):
        if self.phase == phase and self.interrupt_pending:
            self.interrupt_pending = False
            raise self.interruption("private interruption fixture")

    def spawn_suspended(self, command, handles):
        super().spawn_suspended(command, handles)
        self.interrupt("spawn")

    def assign(self, handles):
        super().assign(handles)
        self.interrupt("assign")

    def resume(self, thread):
        super().resume(thread)
        self.resumed = True
        self.interrupt("resume")

    def wait(self, handle, milliseconds):
        if milliseconds:
            self.interrupt("wait")
        return super().wait(handle, milliseconds)

    def read(self, handle):
        if handle == "stdout_read":
            self.interrupt("read")
        return super().read(handle)

    def close(self, handle):
        if handle == "stdout_read":
            self.interrupt("close")
        if handle == "stdout_write":
            self.interrupt("startup_close")
        return super().close(handle)

    def terminate_job(self, handle):
        if self.cleanup_fails:
            raise self.interruption("private uncertain cleanup fixture")
        return super().terminate_job(handle)


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("phase", ["spawn", "assign", "resume", "wait", "read", "close",
                                    "startup_close", "cancel"])
@pytest.mark.parametrize("cleanup_fails", [False, True])
def test_every_interrupted_command_exit_keeps_concrete_owner_and_pins_until_proof(
        command, interruption, phase, cleanup_fails):
    backend = InterruptionBackend(phase, interruption, cleanup_fails=cleanup_fails)
    class Lease:
        closed = False
        def close(self):
            assert not backend.live and backend.descendants == 0
            self.closed = True
            return True

    lease = Lease()
    def cancellation():
        if backend.resumed:
            backend.interrupt("cancel")
        return False

    owner = None
    try:
        with pytest.raises(engines.EngineProcessError) as caught:
            engines.run_owned_command(command, timeout_seconds=1, backend=backend,
                                      cancel=cancellation, retained_resources=(lease,))
        error, owner = caught.value, caught.value.owner
        assert owner is not None and "private" not in str(error)
        assert not owner._starting
        if cleanup_fails or phase == "close":
            assert owner.cleanup_pending and not lease.closed
            assert owner in engines.retained_process_owners()
        else:
            assert not owner.cleanup_pending and lease.closed and not backend.live
        if cleanup_fails:
            assert backend.live or phase == "close"
            assert owner._resources == [lease]
    finally:
        backend.cleanup_fails, backend.interrupt_pending = False, False
        if owner is not None:
            assert owner.stop() and lease.closed


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("hook", ["startup_return", "runner"])
def test_public_runner_boundary_keeps_owner_when_called_hook_is_interrupted(
        command, monkeypatch, interruption, hook):
    backend = InterruptionBackend("none", interruption, cleanup_fails=True)
    class Lease:
        closed = False
        def close(self):
            assert not backend.live
            self.closed = True

    lease = Lease()
    if hook == "startup_return":
        original = engines._start_owner
        def interrupt(*args):
            original(*args)
            raise interruption("private returning spawn interruption")
        monkeypatch.setattr(engines, "_start_owner", interrupt)
    else:
        def interrupt(*args):
            raise interruption("private runner interruption")
        monkeypatch.setattr(engines.OwnedEngineProcess, "run", interrupt)
    owner = None
    try:
        with pytest.raises(engines.EngineProcessError) as caught:
            engines.run_owned_command(command, timeout_seconds=1, backend=backend,
                                      retained_resources=(lease,))
        owner = caught.value.owner
        assert caught.value.code == "interrupted" and owner is not None
        assert owner.cleanup_pending and not lease.closed and backend.live
        assert owner in engines.retained_process_owners()
    finally:
        backend.cleanup_fails = False
        if owner is not None:
            assert owner.stop() and lease.closed


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_final_cancel_callback_interruption_cannot_publish_success(command, interruption):
    backend = Backend()
    def cancellation():
        if not backend.live:
            raise interruption("private final callback")
        return False
    owner = engines.start_owned_process(command, backend=backend)
    with pytest.raises(engines.EngineProcessError) as caught:
        owner.run(1, cancellation)
    assert caught.value.code == "cancelled" and caught.value.owner is owner
    assert not owner.cleanup_pending


def test_startup_owner_is_retained_but_recovery_cannot_release_inflight_pins(command):
    class ObservedBackend(Backend):
        def spawn_suspended(self, command, handles):
            super().spawn_suspended(command, handles)
            owners = engines.retained_process_owners()
            assert len(owners) == 1 and owners[0]._starting
            assert owners[0].stop(.01) is False
            assert not lease.closed
    backend = ObservedBackend()
    class Lease:
        closed = False
        def close(self):
            assert not backend.live
            self.closed = True
    lease = Lease()
    with pytest.raises(engines.EngineProcessError) as caught:
        engines.start_owned_process(command, backend=backend, retained_resources=(lease,))
    assert caught.value.code == "cancelled" and lease.closed and "resume" not in backend.calls


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_interrupted_stop_and_resource_release_have_explicit_retryable_ownership(command, interruption):
    backend = Backend(finish=False)
    class Lease:
        closed = False
        interrupt = True
        def close(self):
            assert not backend.live
            if self.interrupt:
                raise interruption("private lease release")
            self.closed = True
    lease = Lease()
    owner = engines.start_owned_process(command, backend=backend, retained_resources=(lease,))
    assert owner.stop(.05) is False and owner.cleanup_pending
    assert not lease.closed and not backend.live and not owner._handles
    assert owner in engines.retained_process_owners()
    lease.interrupt = False
    assert owner.stop() and lease.closed


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("phase", ["wait", "active_count", "exit_code", "terminate_process"])
def test_interrupted_native_stop_proof_cannot_release_pins(command, interruption, phase):
    class ProofBackend(Backend):
        interrupt_pending = False
        def interrupt(self, name):
            if self.interrupt_pending and phase == name:
                self.interrupt_pending = False
                raise interruption("private stop proof")
        def wait(self, *args):
            self.interrupt("wait")
            return super().wait(*args)
        def active_count(self, *args):
            self.interrupt("active_count")
            return super().active_count(*args)
        def exit_code(self, *args):
            self.interrupt("exit_code")
            return super().exit_code(*args)
        def terminate_process(self, *args):
            self.interrupt("terminate_process")
            return super().terminate_process(*args)
    backend = ProofBackend(finish=False)
    class Lease:
        closed = False
        def close(self):
            assert not backend.live
            self.closed = True
    lease = Lease()
    owner = engines.start_owned_process(command, backend=backend, retained_resources=(lease,))
    # A partially admitted/exceptional native assignment can leave the exact
    # suspended root outside this command Job; stop must still retain its handle.
    if phase == "terminate_process":
        backend.assigned = False
    backend.interrupt_pending = True
    assert owner.stop(.05) is False and owner.cleanup_pending and not lease.closed
    assert owner._resources == [lease] and owner in engines.retained_process_owners()
    assert owner.stop() and lease.closed


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_public_start_interruption_carries_retained_concrete_owner(command, interruption):
    backend = InterruptionBackend("assign", interruption, cleanup_fails=True)
    class Lease:
        closed = False
        def close(self):
            assert not backend.live
            self.closed = True
    lease = Lease()
    owner = None
    try:
        with pytest.raises(engines.EngineProcessError) as caught:
            engines.start_owned_process(command, backend=backend, retained_resources=(lease,))
        owner = caught.value.owner
        assert caught.value.code == "interrupted" and owner.cleanup_pending
        assert not lease.closed and backend.live and owner in engines.retained_process_owners()
    finally:
        backend.cleanup_fails = False
        if owner is not None:
            assert owner.stop() and lease.closed


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_native_pipe_out_parameters_survive_an_interrupted_call(command, interruption):
    class API:
        def CreatePipe(self, reader, writer, *args):
            C.cast(reader, C.POINTER(C.c_void_p)).contents.value = 101
            C.cast(writer, C.POINTER(C.c_void_p)).contents.value = 102
            raise interruption("native pipe return fixture")
    backend = engines.WindowsProcessBackend.__new__(engines.WindowsProcessBackend)
    backend.api = API()
    handles = {}
    with pytest.raises(interruption):
        backend.spawn_suspended(command, handles)
    assert handles == {"stdout_read": 101, "stdout_write": 102}


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_native_process_out_parameters_survive_interrupted_spawn(command, interruption):
    class API:
        deleted = False
        def CreatePipe(self, reader, writer, *args):
            C.cast(reader, C.POINTER(C.c_void_p)).contents.value = 101
            C.cast(writer, C.POINTER(C.c_void_p)).contents.value = 102
            return True
        def SetHandleInformation(self, *args):
            return True
        def GetHandleInformation(self, handle, flags):
            C.cast(flags, C.POINTER(C.c_uint32)).contents.value = 0
            return True
        def CreateFileW(self, *args):
            return 103
        def InitializeProcThreadAttributeList(self, attributes, count, flags, size):
            C.cast(size, C.POINTER(C.c_size_t)).contents.value = 64
            return attributes is not None
        def UpdateProcThreadAttribute(self, *args):
            return True
        def CreateProcessW(self, *args):
            info = C.cast(args[-1], C.POINTER(engines._ProcessInformation)).contents
            info.process, info.thread = 501, 502
            raise interruption("native process return fixture")
        def DeleteProcThreadAttributeList(self, *args):
            self.deleted = True
    backend = engines.WindowsProcessBackend.__new__(engines.WindowsProcessBackend)
    backend.api = API()
    handles = {}
    with pytest.raises(interruption):
        backend.spawn_suspended(command, handles)
    assert handles["process"] == 501 and handles["thread"] == 502 and backend.api.deleted


def test_combined_output_cap_and_tail_are_bounded_without_accepting_truncation(command):
    backend = Backend(output=(b"a" * 100_000, b"b" * 100_000))
    owner = engines.start_owned_process(command, backend=backend, max_output_bytes=80_000)
    with pytest.raises(engines.EngineProcessError) as caught:
        owner.run(1)
    assert caught.value.code == "output_limit" and not owner.cleanup_pending
    assert sum(len(value) for value in owner._output.values()) == 80_000
    assert owner.log_tail == (b"a" * 16_384, b"b" * 16_384)


def test_long_running_mode_keeps_tail_only_and_cleans_before_return(command):
    backend = Backend(output=(b"x" * 500_000, b"error tail"))
    owner = engines.start_owned_process(command, backend=backend, max_output_bytes=None)
    assert owner.run(1) == engines.CommandResult(0, b"", b"")
    assert owner.log_tail == (b"x" * 16_384, b"error tail")


def test_failed_lease_release_retains_recoverable_cleanup_without_claiming_work(command):
    class Lease:
        allowed = False
        calls = 0
        def release(self):
            self.calls += 1
            return self.allowed

    lease = Lease()
    backend = Backend()
    owner = engines.start_owned_process(command, backend=backend, retained_resources=(lease,))
    with pytest.raises(engines.EngineProcessError) as caught:
        owner.run(1)
    assert caught.value.code == "cleanup_pending"
    assert owner.cleanup_pending and not owner.active and lease.calls == 1
    assert not owner._handles
    lease.allowed = True
    assert owner.stop() and lease.calls == 2


@pytest.mark.parametrize("field,value", [
    ("executable", Path("relative.exe")), ("cwd", Path("relative")),
    ("arguments", ["list disallowed"]), ("arguments", ("nul\0argument",)),
    ("arguments", ("a" * 32767,)), ("environment", {"Path": "x", "PATH": "y"}),
    ("environment", {"bad=key": "x"}), ("environment", {"key": "nul\0value"}),
])
def test_command_rejects_ambient_or_ambiguous_inputs(command, field, value):
    fields = {"executable": command.executable, "arguments": command.arguments,
              "cwd": command.cwd, "environment": command.environment}
    fields[field] = value
    with pytest.raises(engines.EngineProcessError, match="invalid_command"):
        engines.ProcessCommand(**fields)


def test_command_is_immutable_and_frozen_executable_cannot_bootstrap_python(command, monkeypatch):
    with pytest.raises(FrozenInstanceError):
        command.cwd = Path("other")
    with pytest.raises(TypeError):
        command.environment["secret"] = "value"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(command.executable))
    with pytest.raises(engines.EngineProcessError, match="invalid_command"):
        engines.ProcessCommand(command.executable, ("-m", "venv", "target"), command.cwd, {})


def test_native_windows_structure_sizes_are_pointer_safe():
    assert C.sizeof(engines._StartupInfo) == 104
    assert C.sizeof(engines._StartupInfoEx) == 112
    assert C.sizeof(engines._ProcessInformation) == 24
    assert C.sizeof(engines._SecurityAttributes) == 24
    assert C.sizeof(engines._Accounting) == 48


@pytest.mark.skipif(os.name != "nt", reason="Windows native owned-engine commands")
def test_real_command_preserves_unicode_separate_streams_and_nonzero_exit(tmp_path):
    script = tmp_path / "synthetic-output.py"
    script.write_text("import sys\nprint('café')\nprint('stderr', file=sys.stderr)\nsys.exit(7)\n",
                      encoding="utf-8")
    executable = Path(getattr(sys, "_base_executable", sys.executable)).resolve(strict=True)
    command = engines.ProcessCommand(executable,
        (str(script),), tmp_path, dict(os.environ, PYTHONIOENCODING="utf-8",
                                      PYTHONDONTWRITEBYTECODE="1"))
    result = engines.run_owned_command(command, timeout_seconds=10)
    assert result.exit_code == 7 and result.stdout.decode().strip() == "café"
    assert result.stderr.strip() == b"stderr"


TREE_SCRIPT = '''
import os
from pathlib import Path
import subprocess
import sys
import time
root = Path(sys.argv[2])
if sys.argv[1] == 'parent':
    subprocess.Popen([sys.executable, __file__, 'child', str(root)])
else:
    (root / 'child.pid').write_text(str(os.getpid()))
print('ready', flush=True)
while True:
    time.sleep(.05)
'''


@pytest.mark.skipif(os.name != "nt", reason="Windows native owned-engine trees")
def test_real_owned_tree_stop_leaves_unrelated_process_running(tmp_path):
    script = tmp_path / "synthetic-tree.py"
    script.write_text(TREE_SCRIPT, encoding="utf-8")
    owned_root, unrelated_root = tmp_path / "owned", tmp_path / "unrelated"
    owned_root.mkdir()
    unrelated_root.mkdir()
    executable = Path(getattr(sys, "_base_executable", sys.executable)).resolve(strict=True)
    environment = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    unrelated = subprocess.Popen([str(executable), str(script), "child", str(unrelated_root)],
        cwd=tmp_path, env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=0x08000000)
    owner, observed = None, None
    api = C.WinDLL("kernel32", use_last_error=True)
    api.OpenProcess.argtypes = [C.c_uint32, C.c_int32, C.c_uint32]
    api.OpenProcess.restype = C.c_void_p
    api.WaitForSingleObject.argtypes = [C.c_void_p, C.c_uint32]
    api.WaitForSingleObject.restype = C.c_uint32
    api.CloseHandle.argtypes = [C.c_void_p]
    api.CloseHandle.restype = C.c_int32
    try:
        command = engines.ProcessCommand(executable, (str(script), "parent", str(owned_root)),
                                          tmp_path, environment)
        owner = engines.start_owned_process(command, max_output_bytes=None)
        deadline = time.monotonic() + 8
        ready = owned_root / "child.pid"
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists()
        # Observer opens only the exact child announced by this disposable
        # fixture. Runtime cleanup never enumerates or terminates by a PID.
        observed = api.OpenProcess(0x100000, False, int(ready.read_text()))
        assert observed and api.WaitForSingleObject(observed, 0) == 258
        assert owner.active and unrelated.poll() is None
        assert owner.stop() and not owner.cleanup_pending
        assert api.WaitForSingleObject(observed, 3000) == 0
        assert unrelated.poll() is None
    finally:
        if owner is not None:
            assert owner.stop()
        if observed:
            assert api.CloseHandle(observed)
        if unrelated.poll() is None:
            unrelated.terminate()
        unrelated.wait(timeout=5)
