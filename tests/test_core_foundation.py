import asyncio
from contextlib import contextmanager
import errno
from pathlib import Path
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from amika.core import AppPaths, Command, Supervisor, ServiceState, files
from amika.core import AsyncWorker, WorkerBusy
from amika.core.files import StorageError, atomic_write, read_bounded, writer_lock
from amika.core.lifecycle import StartupError


def test_application_paths_reject_escape_and_symlink(tmp_path):
    paths = AppPaths(tmp_path / "state").ensure()
    assert paths.settings_file == paths.root / "settings.json"
    with pytest.raises(ValueError):
        paths.child("../outside")
    with pytest.raises(ValueError):
        paths.child(str(tmp_path / "outside"))
    assert paths.child("cache/download.part").is_relative_to(paths.root)


def test_atomic_write_and_bounded_read(tmp_path):
    path = tmp_path / "nested/state.json"
    assert read_bounded(path, 16) is None
    atomic_write(path, b"first")
    atomic_write(path, b"replacement")
    assert read_bounded(path, 16) == b"replacement"
    with pytest.raises(StorageError, match="size limit"):
        read_bounded(path, 3)
    assert list(path.parent.glob("*.tmp-*")) == []


@pytest.mark.parametrize("operation", ("open", "write", "flush", "close"))
def test_atomic_write_reports_temporary_stream_errors(tmp_path, monkeypatch, operation):
    path = tmp_path / "state.json"
    path.write_bytes(b"original")
    original_open = Path.open
    error = OSError(errno.ENOSPC, "fixture private error", str(path))

    @contextmanager
    def open_temporary(temporary, *args, **kwargs):
        if operation == "open":
            raise error
        with original_open(temporary, *args, **kwargs) as stream:
            intercepted = Mock(wraps=stream)
            if operation in ("write", "flush"):
                getattr(intercepted, operation).side_effect = error
            yield intercepted
        if operation == "close":
            raise error

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "open", open_temporary)
        with pytest.raises(StorageError) as caught:
            atomic_write(path, b"replacement")

    assert caught.value.code == "STORAGE"
    assert caught.value.operation == operation
    assert caught.value.os_code == ("OS", errno.ENOSPC)
    assert str(caught.value) == "Application storage is unavailable."
    assert path.read_bytes() == b"original"
    assert list(tmp_path.glob("*.tmp-*")) == []


@pytest.mark.parametrize("operation", ("fsync", "replace"))
def test_atomic_write_reports_fsync_and_replace_separately(tmp_path, monkeypatch, operation):
    path = tmp_path / "state.json"
    path.write_bytes(b"original")

    def fail(*args, **kwargs):
        error = OSError(errno.EACCES, "fixture private error", str(path))
        error.winerror = 32
        raise error

    monkeypatch.setattr("amika.core.files.os.fsync" if operation == "fsync" else "amika.core.files._replace", fail)
    with pytest.raises(StorageError) as caught:
        atomic_write(path, b"replacement")

    assert caught.value.operation == operation
    assert caught.value.os_code == ("Windows", 32)
    assert "private" not in str(caught.value)
    assert path.read_bytes() == b"original"
    assert list(tmp_path.glob("*.tmp-*")) == []


def test_storage_error_ignores_unrecognized_stage_and_invalid_os_codes():
    error = OSError("fixture private error")
    error.winerror = True
    error.errno = -1
    storage = StorageError(operation="private fixture string", os_error=error)
    assert storage.operation is None
    assert storage.os_code is None


def test_atomic_write_retries_the_same_file_through_windows_sharing_conflict(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_bytes(b"previous")
    elapsed, attempts = 0.0, []
    original_os = files.os

    def sleep(seconds):
        nonlocal elapsed
        elapsed += seconds

    def replace(temporary, target):
        attempts.append(temporary)
        if elapsed < .4:
            error = PermissionError(errno.EACCES, "fixture sharing violation")
            error.winerror = 32
            raise error
        original_os.replace(temporary, target)

    monkeypatch.setattr(files, "os", SimpleNamespace(name="nt", replace=replace, fsync=original_os.fsync))
    monkeypatch.setattr(files, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=sleep))
    atomic_write(path, b"updated", sharing_wait=1.25)

    assert .4 <= elapsed < 1.25
    assert len(attempts) > 9 and len(set(attempts)) == 1
    assert path.read_bytes() == b"updated" and list(tmp_path.iterdir()) == [path]


def test_writer_lock_never_reclaims_unknown_writer(tmp_path):
    path = tmp_path / "state"
    with writer_lock(path):
        with pytest.raises(StorageError) as caught:
            with writer_lock(path):
                pytest.fail("Second writer acquired lock")
        assert caught.value.code == "LOCK_BUSY"
    with writer_lock(path):
        pass


def test_command_snapshot_is_deeply_immutable_and_repr_private():
    payload = {"draft": {"apiKey": "fake-key"}, "items": [1, 2]}
    command = Command("save", "request-1", payload=payload)
    payload["draft"]["apiKey"] = "changed"
    assert command.payload["draft"]["apiKey"] == "fake-key"
    assert command.payload["items"] == (1, 2)
    with pytest.raises(TypeError):
        command.payload["draft"]["apiKey"] = "mutated"
    assert "fake-key" not in repr(command)


def test_supervisor_required_failure_cleans_partially_started_owned_services():
    async def scenario():
        calls = []

        async def start_ok():
            calls.append("start-ok")

        async def start_fail():
            calls.append("start-fail")
            raise RuntimeError("fixture private error")

        async def stop_ok():
            calls.append("stop-ok")

        async def stop_fail():
            calls.append("stop-fail")

        events = []
        supervisor = Supervisor(events.append)
        supervisor.register("ok", start_ok, stop_ok)
        supervisor.register("fail", start_fail, stop_fail)
        with pytest.raises(StartupError) as caught:
            await supervisor.start()
        assert caught.value.component == "fail"
        assert calls == ["start-ok", "start-fail", "stop-fail", "stop-ok"]
        assert all(value is ServiceState.STOPPED for value in supervisor.states.values())
        assert "private error" not in repr(events)

    asyncio.run(scenario())


def test_supervisor_retry_and_external_service_shutdown():
    async def scenario():
        attempts = 0
        external_stops = 0

        async def start():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("unavailable")

        async def stop():
            pass

        async def check_external():
            pass

        async def stop_external():
            nonlocal external_stops
            external_stops += 1

        supervisor = Supervisor()
        supervisor.register("owned", start, stop)
        supervisor.register("external", check_external, stop_external, owned=False)
        with pytest.raises(StartupError):
            await supervisor.start()
        await supervisor.start()
        assert supervisor.states["owned"] is ServiceState.READY
        await supervisor.shutdown()
        assert attempts == 2
        assert external_stops == 0

    asyncio.run(scenario())


def test_supervisor_start_cancel_cleans_owned_partial_start():
    async def scenario():
        entered = asyncio.Event()
        stopped = []

        async def start():
            entered.set()
            await asyncio.Event().wait()

        async def stop():
            stopped.append(True)

        supervisor = Supervisor()
        supervisor.register("fixture", start, stop)
        task = asyncio.create_task(supervisor.start())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped == [True]
        assert supervisor.states["fixture"] is ServiceState.STOPPED

    asyncio.run(scenario())


def test_supervisor_optional_failure_does_not_block_required_readiness():
    async def scenario():
        async def failed():
            raise RuntimeError("fixture")

        async def no_op():
            pass

        supervisor = Supervisor()
        supervisor.register("optional", failed, no_op, required=False)
        supervisor.register("chat", no_op, no_op)
        await supervisor.start()
        assert supervisor.states == {"optional": ServiceState.FAILED, "chat": ServiceState.READY}
        await supervisor.shutdown()

    asyncio.run(scenario())


def test_bounded_worker_rejects_overflow_and_cooperatively_cleans_cancelled_work():
    entered = threading.Event()
    cleaned = threading.Event()

    async def handler(command):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    worker = AsyncWorker(handler, capacity=1).start()
    try:
        first = worker.submit(Command("fixture", "one"))
        assert entered.wait(2)
        with pytest.raises(WorkerBusy):
            worker.submit(Command("fixture", "two"))
        assert worker.close()
        assert first.cancelled()
        assert cleaned.wait(2)
        with pytest.raises(RuntimeError):
            worker.submit(Command("fixture", "late"))
    finally:
        if worker._thread.is_alive():
            worker.close()


def test_worker_runs_io_off_owning_thread_and_returns_without_logging_private_errors():
    owner = threading.get_ident()

    async def handler(command):
        return threading.get_ident()

    worker = AsyncWorker(handler).start()
    try:
        assert worker.submit(Command("fixture", "one")).result(2) != owner
    finally:
        assert worker.close()


def test_worker_does_not_report_shutdown_while_owned_thread_io_still_runs():
    entered = threading.Event()
    release = threading.Event()

    def blocking_io():
        entered.set()
        release.wait(5)

    async def handler(command):
        await asyncio.to_thread(blocking_io)

    worker = AsyncWorker(handler).start()
    worker.submit(Command("fixture", "io"))
    try:
        assert entered.wait(2)
        assert worker.close(timeout=0.02) is False
        release.set()
        assert worker.close(timeout=2)
        assert worker.close()  # Idempotent after full shutdown.
    finally:
        release.set()
        if worker._thread.is_alive():
            worker.close()


def test_nonblocking_gui_shutdown_polls_stop_the_owned_loop_once(monkeypatch):
    entered = threading.Event()
    async def handler(command):
        entered.set()
        await asyncio.Event().wait()
    worker = AsyncWorker(handler).start()
    stop_calls = []
    original = worker._loop.call_soon_threadsafe
    def schedule(callback, *args, **kwargs):
        if callback == worker._loop.stop:
            stop_calls.append(callback)
        return original(callback, *args, **kwargs)
    monkeypatch.setattr(worker._loop, "call_soon_threadsafe", schedule)
    worker.submit(Command("fixture", "one"))
    assert entered.wait(2)
    try:
        for _ in range(2000):
            if worker.close(timeout=0):
                break
            threading.Event().wait(.001)
        assert not worker._thread.is_alive()
        assert len(stop_calls) == 1
        assert worker.close(timeout=0)
    finally:
        worker.close()
