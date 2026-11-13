"""Explicit abrupt-exit diagnostics; never launched during ordinary startup."""

from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import uuid

from amika.core.process_lifetime import ensure_process_lifetime
from .file_worker import AvatarFileTask
from .model import ModelDescriptor
from .recovery import OwnerIdentity, process_identity
from .snapshot import snapshot_placeholder


REPOSITORY = Path(__file__).resolve().parents[3]
MAX_MARKER_BYTES = 64 * 1024
READY_SECONDS = 60
LIFETIME_SECONDS = 110
_NAME = re.compile(r"amika-avatar-[0-9a-f]{32}")
_NONCE = re.compile(r"[0-9a-f]{32}")
_STAGES = frozenset({"bootstrap", "partial", "renderer"})


class FixtureError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _repository():
    if not getattr(sys, "frozen", False):
        return REPOSITORY
    executable = Path(sys.executable)
    if (not executable.is_absolute() or ".." in executable.parts
            or executable.name.casefold() != "amika.exe"
            or executable.parent.name.casefold() != "amika"
            or executable.parent.parent.name.casefold() != "dist"
            or executable.resolve(strict=True) != executable):
        raise FixtureError("invalid_frozen_fixture_layout")
    # This hidden diagnostic is confined to the repository's directory bundle,
    # where source checks and ignored evidence accompany dist/Amika/Amika.exe.
    return executable.parents[2]


def _paths(stage, data_dir, report, model):
    if stage not in _STAGES or ((stage == "renderer") != (model is not None)):
        raise FixtureError("invalid_fixture_arguments")
    repository = _repository()
    root, output = Path(data_dir), Path(report)
    if (not root.is_absolute() or ".." in root.parts or not output.is_absolute()
            or ".." in output.parts or root == repository
            or not root.is_relative_to(repository) or not output.is_relative_to(root)
            or root.resolve() != root or output.parent.resolve() != output.parent
            or output.is_symlink()):
        raise FixtureError("invalid_fixture_paths")
    root.mkdir(parents=True, exist_ok=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    return root, output


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise FixtureError("invalid_fixture_marker")
        result[key] = value
    return result


def _read_marker(path):
    try:
        with path.open("rb") as stream:
            contents = stream.read(MAX_MARKER_BYTES + 1)
    except (FileNotFoundError, PermissionError):
        return None
    if len(contents) > MAX_MARKER_BYTES:
        raise FixtureError("invalid_fixture_marker")
    try:
        value = json.loads(contents, object_pairs_hook=_pairs,
                           parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise FixtureError("invalid_fixture_marker") from None
    if type(value) is not dict:
        raise FixtureError("invalid_fixture_marker")
    return value


def _exclusive_write(path, payload):
    """Write through one exclusive handle when pinned ancestry blocks renames.

    Readers must treat sharing violations as pending; they cannot observe a
    partially written JSON document while this handle denies shared reads.
    """
    import ctypes
    from ctypes import wintypes
    from .recovery import _api, _DirectoryInformation

    api, deadline = _api(), time.monotonic() + 1
    while True:
        handle = api.CreateFileW(str(path), 0x80000000 | 0x40000000, 0, None, 4,
                                 0x00200000, None)  # OPEN_ALWAYS, no reparse traversal.
        if handle not in (None, ctypes.c_void_p(-1).value):
            break
        if ctypes.get_last_error() not in (32, 33) or time.monotonic() >= deadline:
            raise FixtureError("fixture_report_busy")
        time.sleep(0.01)
    try:
        info = _DirectoryInformation()
        if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                or info.attributes & (0x10 | 0x400) or info.links != 1
                or info.size_high or info.size_low > MAX_MARKER_BYTES):
            raise FixtureError("invalid_fixture_marker")
        if not api.SetFilePointerEx(handle, 0, None, 0):
            raise FixtureError("fixture_report_write_failed")
        buffer, written = ctypes.create_string_buffer(payload), wintypes.DWORD()
        if (not api.WriteFile(handle, buffer, len(payload), ctypes.byref(written), None)
                or written.value != len(payload) or not api.SetEndOfFile(handle)
                or not api.FlushFileBuffers(handle)):
            raise FixtureError("fixture_report_write_failed")
    finally:
        if not api.CloseHandle(handle):
            raise FixtureError("fixture_report_close_failed")


def _write_marker(path, value):
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    payload = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(payload) > MAX_MARKER_BYTES:
        raise FixtureError("invalid_fixture_marker")
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.replace(temporary, path)
        except PermissionError as error:
            if os.name != "nt" or error.winerror != 32:
                raise
            _exclusive_write(path, payload)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _identity(owner):
    return {"pid": owner.pid, "created_100ns": owner.created}


def _child_identity(value, owner):
    if (type(value) is not dict or set(value) != {"pid", "created_100ns"}
            or type(value["pid"]) is not int or not 0 < value["pid"] < 2**32
            or type(value["created_100ns"]) is not int
            or not owner.created <= value["created_100ns"] < 2**64
            or value["pid"] == owner.pid):
        raise FixtureError("invalid_child_identity")
    actual = process_identity(value["pid"])
    if actual != OwnerIdentity(value["pid"], value["created_100ns"]):
        raise FixtureError("child_identity_changed")
    return actual


def _crash_requested(path, nonce):
    value = _read_marker(path)
    if value is None:
        return False
    if (set(value) != {"nonce", "action"} or value.get("action") != "exit"
            or not isinstance(value.get("nonce"), str)
            or _NONCE.fullmatch(value["nonce"]) is None):
        raise FixtureError("invalid_crash_trigger")
    return value["nonce"] == nonce


def _report(stage, owner, status, nonce, phase, *, children=(), snapshot=None, evidence=None):
    value = {"phase": phase, "stage": stage, "parent": _identity(owner),
             "children": [_identity(child) for child in children],
             "job": {"protected": status.protected,
                     "handle_inheritable": status.handle_inheritable},
             "snapshot_directory": snapshot, "trigger_nonce": nonce,
             "migration_complete": False, "physical_aec_passed": False}
    if evidence is not None:
        value["evidence"] = evidence
    return value


def _hold():
    deadline = time.monotonic() + LIFETIME_SECONDS
    while time.monotonic() < deadline:
        time.sleep(0.1)
    raise FixtureError("fixture_hold_timeout")


def _bootstrap_worker(channel, operation, *, marker, nonce):
    try:
        _write_marker(Path(marker), {"stage": "bootstrap", "nonce": nonce,
                                    "child": _identity(process_identity()),
                                    "before_request_read": True})
        _hold()
    finally:
        channel.close()


class _InterruptedSource:
    def __init__(self, source, ready):
        self.source, self.ready, self.reads = source, ready, 0

    def __getattr__(self, name):
        return getattr(self.source, name)

    def read(self, size=-1):
        if self.reads:
            self.ready()
            _hold()
        self.reads += 1
        return self.source.read(size)


def _partial_worker(channel, operation, *, marker, nonce):
    from . import file_worker, snapshot

    original_copy, original_pin = snapshot._copy_asset, snapshot._read_pin

    def interrupted_copy(source, target, **settings):
        def copied():
            count = target.stat().st_size
            if count <= 0 or (target.parent / snapshot.MANIFEST_NAME).exists():
                raise FixtureError("partial_staging_unverified")
            _write_marker(Path(marker), {"stage": "partial", "nonce": nonce,
                "child": _identity(process_identity()), "snapshot": target.parent.name,
                "copied_bytes": count, "manifest_present": False,
                "claimed_before_write": settings.get("claim") is not None})

        @contextmanager
        def interrupted_pin(path, **options):
            with original_pin(path, **options) as stream:
                yield _InterruptedSource(stream, copied) if path == source else stream

        snapshot._read_pin = interrupted_pin
        try:
            return original_copy(source, target, **settings)
        finally:
            snapshot._read_pin = original_pin

    snapshot._copy_asset = interrupted_copy
    try:
        # The owning feature still decodes the request, captures the primary
        # parent identity, registers the lease, and writes authenticated claims.
        file_worker._run_file_task(channel, operation)
    finally:
        snapshot._copy_asset, snapshot._read_pin = original_copy, original_pin


@dataclass
class _FileFixture:
    stage: str
    root: Path
    owner: OwnerIdentity
    nonce: str
    task: object = None
    lease: object = None
    inputs: dict | None = None

    def start(self):
        marker = self.root / "child-ready.json"
        if marker.exists():
            raise FixtureError("fixture_marker_exists")
        if self.stage == "bootstrap":
            target = partial(_bootstrap_worker, marker=str(marker), nonce=self.nonce)
            self.task = AvatarFileTask("validate", (self.root / "never-read.model3.json",),
                                       timeout=120, worker_target=target)
            return
        from . import snapshot

        source_root = self.root / "fixture-source"
        source_root.mkdir(exist_ok=False)
        contents = {"asset.moc3": b"MOC3" + b"x" * (snapshot.CHUNK_BYTES * 2),
                    "asset.png": b"unused diagnostic texture"}
        self.inputs = {}
        for name, data in contents.items():
            path = source_root / name
            with path.open("xb") as stream:
                stream.write(data)
            self.inputs[path] = hashlib.sha256(data).hexdigest()
        metadata = json.dumps({"Version": 3, "FileReferences": {
            "Moc": "asset.moc3", "Textures": ["asset.png"]}}, separators=(",", ":"))
        descriptor = ModelDescriptor(source_root / "fixture.model3.json",
                                     tuple(self.inputs), (), (), (), (), metadata)
        cache = self.root / "cache/avatar-prepared"
        directory = cache / ("amika-avatar-" + uuid.uuid4().hex)
        self.lease = snapshot_placeholder(descriptor, cache, directory)
        self.lease.journal_required = True
        target = partial(_partial_worker, marker=str(marker), nonce=self.nonce)
        self.task = AvatarFileTask("snapshot", (descriptor, (), cache, directory),
                                   timeout=120, worker_target=target)

    def readiness(self):
        if self.task is None or self.task.poll():
            raise FixtureError("fixture_child_failed")
        value = _read_marker(self.root / "child-ready.json")
        if value is None:
            return None
        if value.get("nonce") != self.nonce or value.get("stage") != self.stage:
            raise FixtureError("invalid_fixture_marker")
        child = _child_identity(value.get("child"), self.owner)
        if self.stage == "bootstrap":
            if value.get("before_request_read") is not True:
                raise FixtureError("bootstrap_staging_unverified")
            return (child,), None, {"before_request_read": True}
        if (value.get("snapshot") != self.lease._directory.name
                or type(value.get("copied_bytes")) is not int or value["copied_bytes"] <= 0
                or value.get("manifest_present") is not False
                or value.get("claimed_before_write") is not True):
            raise FixtureError("partial_staging_unverified")
        return (child,), self.lease._directory.name, {
            "copied_bytes": value["copied_bytes"], "manifest_present": False,
            "claimed_before_write": True, "journal_required": True}

    def close(self, timeout=6):
        deadline, stopped = time.monotonic() + timeout, True
        if self.task is not None:
            stopped = self.task.close(timeout=max(0, deadline - time.monotonic()))
        if not stopped:
            return False
        if self.lease is not None and not self.lease.close(max(0, deadline - time.monotonic())):
            return False
        if self.inputs:
            parent = next(iter(self.inputs)).parent
            if set(parent.iterdir()) != set(self.inputs):
                return False
            if any(hashlib.sha256(path.read_bytes()).hexdigest() != digest
                   for path, digest in self.inputs.items()):
                return False
            for path in self.inputs:
                path.unlink()
            parent.rmdir()
        return True


def _monitor(stage, root, report, owner, status, nonce, readiness, stop=None):
    started, published = time.monotonic(), False
    while stop is None or not stop.is_set():
        elapsed = time.monotonic() - started
        if elapsed >= LIFETIME_SECONDS or (not published and elapsed >= READY_SECONDS):
            raise FixtureError("fixture_readiness_timeout" if not published else "fixture_timeout")
        value = readiness()
        if value is not None and not published:
            children, snapshot, evidence = value
            _write_marker(report, _report(stage, owner, status, nonce, "ready",
                children=children, snapshot=snapshot, evidence=evidence))
            published = True
        if published and _crash_requested(root / "crash.now", nonce):
            os._exit(73)
            raise FixtureError("fixture_exit_returned")
        time.sleep(0.01)


def _renderer_readiness(snapshot, owner, cache):
    if snapshot is None:
        return None
    value, visible, lease, process = snapshot
    if (value.get("isolated_renderer") is not True or visible is not True
            or value.get("renderer_visible") is not True
            or type(value.get("frames")) is not int or value["frames"] <= 0
            or value.get("error_type") or value.get("resource_cleanup_error_type")):
        raise FixtureError("renderer_activation_unverified")
    if (lease is None or lease._cache_root != cache or not lease.journal_required
            or _NAME.fullmatch(lease._directory.name) is None):
        raise FixtureError("renderer_snapshot_unverified")
    if process is None or not process.is_alive():
        raise FixtureError("renderer_child_failed")
    child = _child_identity(_identity(process_identity(process.pid)), owner)
    return (child,), lease._directory.name, {"frames": value["frames"],
        "activated": True, "visible": True, "isolated_renderer": True}


def _run_renderer(root, report, model, owner, status, nonce):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication
    from amika.ui.avatar_loader import AvatarSession

    if QApplication.instance() is not None:
        raise FixtureError("fixture_gui_already_exists")
    app = QApplication(["amika-parent-crash-fixture"])
    app.setQuitOnLastWindowClosed(False)
    session = AvatarSession(root / "cache/avatar-prepared")
    state = {"activated": False, "ready": None, "error": None}
    lock, stop = threading.Lock(), threading.Event()

    def activation(*unused):
        state["activated"] = True

    def failed(*unused):
        with lock:
            state["error"] = "renderer_failed"
        app.quit()

    session.ready.connect(activation)
    session.failed.connect(failed)

    def poll():
        # The Qt slot only copies pure renderer state. Filesystem/status writes,
        # Windows identity checks and trigger reads belong to the monitor thread.
        with lock:
            error = state["error"]
        if error is not None:
            app.quit()
            return
        try:
            if state["activated"] and session.window is not None:
                window = session.window
                snapshot = (window.report(), window.isVisible(),
                            window._lease, window.process._process)
                with lock:
                    state["ready"] = snapshot
        except Exception:
            with lock:
                state["error"] = "renderer_state_failed"
            app.quit()

    def readiness():
        with lock:
            value, error = state["ready"], state["error"]
        if error is not None:
            raise FixtureError(error)
        if value is None:
            return None
        return _renderer_readiness(value, owner, root / "cache/avatar-prepared")

    def monitor():
        try:
            _monitor("renderer", root, report, owner, status, nonce, readiness, stop)
        except Exception as error:
            with lock:
                state["error"] = error.code if isinstance(error, FixtureError) else "fixture_failed"

    timer = QTimer()
    timer.setInterval(20)
    timer.timeout.connect(poll)
    timer.start()
    thread = threading.Thread(target=monitor, name="amika-crash-diagnostic", daemon=False)
    thread.start()
    try:
        session.load(model)
        app.exec()
    finally:
        timer.stop()
        stop.set()
        thread.join(timeout=2)
        cleaned = session.shutdown(timeout=6)
        app.quit()
    return state["error"] or "fixture_gui_closed", cleaned and not thread.is_alive()


def run_parent_crash_fixture(stage, data_dir, report, model=None):
    """Own a bounded diagnostic process until its nonce authorizes abrupt exit."""
    try:
        root, output = _paths(stage, data_dir, report, model)
    except (FixtureError, OSError, TypeError, ValueError):
        return 2
    fixture, owner, status = None, None, None
    nonce, error_code, cleaned = uuid.uuid4().hex, "fixture_failed", False
    try:
        status = ensure_process_lifetime()
        if not status.protected or status.handle_inheritable:
            raise FixtureError("unverified_job_ownership")
        owner = OwnerIdentity(status.owner_pid, status.owner_created_100ns)
        _write_marker(output, _report(stage, owner, status, nonce, "starting"))
        if stage == "renderer":
            error_code, cleaned = _run_renderer(root, output, model, owner, status, nonce)
        else:
            fixture = _FileFixture(stage, root, owner, nonce)
            fixture.start()
            _monitor(stage, root, output, owner, status, nonce, fixture.readiness)
    except Exception as error:
        error_code = error.code if isinstance(error, FixtureError) else "fixture_failed"
    finally:
        if fixture is not None:
            try:
                cleaned = fixture.close()
            except Exception:
                cleaned = False
    if owner is not None:
        try:
            value = _report(stage, owner, status, nonce, "failed")
            value.update(error_code=error_code, owned_worker_stopped=cleaned)
            _write_marker(output, value)
        except Exception:
            pass
    return 1
