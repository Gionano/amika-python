from contextlib import contextmanager
import ctypes
import json
import os
from pathlib import Path
import pickle
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from amika.avatar.model import ModelValidationError, validate_model
from amika.avatar import physics as implementation
from amika.avatar.physics import PreparedModel, prepare_body_physics, prepare_model_physics


def physics(*outputs):
    return {"PhysicsSettings": [{"Output": [
        {"Destination": {"Target": "Parameter", "Id": name}, "Weight": weight}
        for name, weight in outputs]}]}


def weights(value):
    return [item["Weight"] for item in value["PhysicsSettings"][0]["Output"]]


def test_only_first_scanned_output_alias_with_a_real_head_is_adjusted():
    source = physics(("ParamBodyAngleX", 100), ("ParamBodyX", 100),
                     ("ParamBodyAngleY", 100), ("Hair", 80))
    prepared, selected = prepare_body_physics(source, [
        "ParamBodyAngleX", "ParamBodyX", "ParamAngleX", "ParamBodyAngleY", "Hair"])
    assert selected == ("ParamBodyAngleX",)
    assert weights(prepared) == [35, 100, 100, 80]
    assert weights(source) == [100, 100, 100, 80]


def test_alias_fallback_requires_physics_output_and_updates_every_matching_rig():
    source = physics(("ParamBodyX", 40), ("ParamBodyX", 80), ("ParamBodyAngleZ", 60))
    prepared, selected = prepare_body_physics(source, [
        "ParamBodyAngleX", "ParamBodyX", "ParamAngleX", "ParamBodyAngleZ", "ParamAngleZ"])
    assert selected == ("ParamBodyX", "ParamBodyAngleZ")
    assert weights(prepared) == [14, 28, 21]


@pytest.mark.parametrize("weight,expected", [
    (120, 35), (-5, 0), (50, 17.5), ("50", 35), (True, 35), (None, 35), (float("nan"), 35),
])
def test_weight_finite_fallback_and_clamp_match_javascript_number_semantics(weight, expected):
    prepared, _ = prepare_body_physics(
        physics(("ParamBodyAngleX", weight)), ["ParamBodyAngleX", "ParamAngleX"])
    assert weights(prepared) == [expected]


def model(tmp_path):
    folder = tmp_path / "selected"
    folder.mkdir()
    (folder / "avatar.moc3").write_bytes(b"MOC3fixture")
    (folder / "texture.png").write_bytes(b"texture")
    (folder / "avatar.physics3.json").write_text(
        json.dumps(physics(("ParamBodyAngleX", 100))), encoding="utf-8")
    path = folder / "avatar.model3.json"
    path.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"], "Physics": "avatar.physics3.json"}}))
    return path


def test_generated_physics_uses_validated_snapshot_and_cleans_only_owned_file(tmp_path):
    path = model(tmp_path)
    descriptor = validate_model(path)
    source = descriptor.physics_path
    source.write_text(json.dumps(physics(("ParamBodyAngleX", 1))))
    before = {item.name: item.read_bytes() for item in path.parent.iterdir()}
    lease = prepare_model_physics(descriptor, ["ParamBodyAngleX", "ParamAngleX"], tmp_path / "cache")
    prepared = lease.descriptor
    target = prepared.physics_path
    assert target.is_relative_to(tmp_path / "cache")
    assert weights(json.loads(target.read_text())) == [35]
    assert prepared.path == path
    assert json.loads(prepared.model_json)["FileReferences"]["Physics"] == target.as_posix()
    assert prepared.references[0] == descriptor.references[0]
    assert list(target.parent.iterdir()) == [target]
    assert lease.close() and lease.close()
    assert not target.exists()
    assert before == {item.name: item.read_bytes() for item in path.parent.iterdir()}


def test_no_matching_head_requires_no_generated_files(tmp_path):
    descriptor = validate_model(model(tmp_path))
    cache = tmp_path / "cache"
    lease = prepare_model_physics(descriptor, ["ParamBodyAngleX"], cache)
    assert lease.descriptor is descriptor
    assert not cache.exists()
    assert lease.close()


def test_external_absolute_physics_reference_still_rejected(tmp_path):
    path = model(tmp_path)
    document = json.loads(path.read_text())
    document["FileReferences"]["Physics"] = str(path.parent / "avatar.physics3.json")
    path.write_text(json.dumps(document))
    with pytest.raises(ModelValidationError):
        validate_model(path)


def test_parent_selected_directory_is_exclusively_owned_and_cleaned(tmp_path):
    descriptor = validate_model(model(tmp_path))
    root = tmp_path / "cache"
    directory = root / ("amika-physics-" + "a" * 32)
    lease = prepare_model_physics(descriptor, ["ParamBodyAngleX", "ParamAngleX"], root,
                                  owned_directory=directory)
    assert lease._directory == directory
    assert lease._cache_root == root
    assert lease.descriptor.physics_path == directory / "prepared.physics3.json"
    assert lease.close()
    assert not directory.exists()
    assert root.is_dir()
    assert descriptor.physics_path.is_file()


def test_existing_parent_selected_directory_is_not_overwritten(tmp_path):
    descriptor = validate_model(model(tmp_path))
    root = tmp_path / "cache"
    directory = root / ("amika-physics-" + "b" * 32)
    directory.mkdir(parents=True)
    existing = directory / "prepared.physics3.json"
    existing.write_text("preserve-owned-input", encoding="utf-8")
    with pytest.raises(FileExistsError):
        prepare_model_physics(descriptor, ["ParamBodyAngleX", "ParamAngleX"], root,
                              owned_directory=directory)
    assert existing.read_text(encoding="utf-8") == "preserve-owned-input"


@pytest.mark.parametrize("invalid", [
    "relative-root", "relative-directory", "outside-cache", "nested-directory",
    "unsafe-name", "noncanonical-root", "noncanonical-directory",
])
def test_parent_selected_directory_rejects_unsafe_ownership_before_writes(tmp_path, invalid):
    descriptor = validate_model(model(tmp_path))
    root = tmp_path / "cache"
    directory = root / ("amika-physics-" + "c" * 32)
    if invalid == "relative-root":
        root = Path("relative-cache")
    elif invalid == "relative-directory":
        directory = Path("amika-physics-" + "c" * 32)
    elif invalid == "outside-cache":
        directory = tmp_path / directory.name
    elif invalid == "nested-directory":
        directory = root / "nested" / directory.name
    elif invalid == "unsafe-name":
        directory = root / "selected-model"
    elif invalid == "noncanonical-root":
        root = tmp_path / "other" / ".." / "cache"
        directory = root / directory.name
    else:
        directory = root / "other" / ".." / directory.name
    with pytest.raises(ModelValidationError, match="owned physics directory"):
        prepare_model_physics(descriptor, ["ParamBodyAngleX", "ParamAngleX"], root,
                              owned_directory=directory)
    assert not (tmp_path / "cache").exists()


def test_close_keeps_unexpected_cache_files_and_retries_after_removal(tmp_path):
    descriptor = validate_model(model(tmp_path))
    root = tmp_path / "cache"
    directory = root / ("amika-physics-" + "d" * 32)
    lease = prepare_model_physics(descriptor, ["ParamBodyAngleX", "ParamAngleX"], root,
                                  owned_directory=directory)
    unexpected = directory / "unrelated.txt"
    unexpected.write_text("keep", encoding="utf-8")
    assert not lease.close()
    assert lease._directory == directory
    assert unexpected.read_text(encoding="utf-8") == "keep"
    unexpected.unlink()
    assert lease.close()
    assert not directory.exists()


class _CleanupTask:
    def __init__(self, *, stopped=True, valid=True, value=True):
        self.stopped = stopped
        self.result = SimpleNamespace(valid=valid, code="ready" if valid else "cancelled", value=value)
        self.waits = []
        self.closes = []

    def wait(self, timeout):
        self.waits.append(timeout)

    def close(self, timeout):
        self.closes.append(timeout)
        return self.stopped


def cleanup_factory(monkeypatch, tasks):
    calls = []

    def create(operation, args, *, timeout):
        calls.append((operation, args, timeout))
        return tasks[len(calls) - 1]

    monkeypatch.setitem(sys.modules, "amika.avatar.file_worker",
                        SimpleNamespace(AvatarFileTask=create))
    return calls


def cleanup_lease(tmp_path):
    descriptor = validate_model(model(tmp_path))
    root = tmp_path / "cache"
    return PreparedModel(descriptor, (), root / ("amika-physics-" + "e" * 32), root)


def test_public_close_uses_only_controller_and_lexical_paths(tmp_path, monkeypatch):
    lease = cleanup_lease(tmp_path)
    task = _CleanupTask()
    calls = cleanup_factory(monkeypatch, [task])

    def forbidden(*args, **kwargs):
        raise AssertionError("Public close must not perform filesystem operations")

    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "exists", forbidden)
    monkeypatch.setattr(Path, "unlink", forbidden)
    monkeypatch.setattr(Path, "rmdir", forbidden)
    assert lease.close(timeout=0.25)
    assert calls[0][:2] == ("cleanup", (lease,))
    assert 0 <= task.waits[0] <= 0.25
    assert 0 <= task.closes[0] <= 0.25
    assert lease._directory is None
    assert lease.close(timeout=0)
    assert len(calls) == 1


def test_unreaped_cleanup_task_is_retained_for_bounded_retry(tmp_path, monkeypatch):
    lease = cleanup_lease(tmp_path)
    task = _CleanupTask(stopped=False)
    calls = cleanup_factory(monkeypatch, [task])
    assert not lease.close(timeout=0.125)
    assert lease._cleanup_task is task
    assert lease._directory is not None
    task.stopped = True
    assert lease.close(timeout=0.125)
    assert len(calls) == 1
    assert len(task.waits) == len(task.closes) == 2
    assert lease._directory is None
    assert lease._cleanup_task is None


def test_cancelled_cleanup_cannot_publish_late_success_and_allows_fresh_retry(tmp_path, monkeypatch):
    lease = cleanup_lease(tmp_path)
    cancelled = _CleanupTask(valid=False, value=True)
    successful = _CleanupTask()
    calls = cleanup_factory(monkeypatch, [cancelled, successful])
    assert not lease.close(timeout=0.25)
    assert lease._directory is not None
    assert lease._cleanup_task is None
    assert lease.close(timeout=0.25)
    assert len(calls) == 2
    assert lease._directory is None


def test_concurrent_close_is_bounded_and_keeps_one_owned_cleanup_task(tmp_path, monkeypatch):
    lease = cleanup_lease(tmp_path)
    entered, resume = threading.Event(), threading.Event()
    task = _CleanupTask()
    calls = cleanup_factory(monkeypatch, [task])
    outcomes = []

    def wait(timeout):
        entered.set()
        assert resume.wait(timeout)

    task.wait = wait
    owner = threading.Thread(target=lambda: outcomes.append(lease.close(timeout=2.0)))
    owner.start()
    try:
        assert entered.wait(1.0)
        assert not lease.close(timeout=0)
        started = time.monotonic()
        assert not lease.close(timeout=0.02)
        assert time.monotonic() - started < 0.5
        assert len(calls) == 1
        assert lease._cleanup_task is task
    finally:
        resume.set()
        owner.join(timeout=2.0)
    assert not owner.is_alive()
    assert outcomes == [True]
    assert lease._directory is None
    assert lease._cleanup_task is None
    assert lease.close(timeout=0)


def test_serialized_lease_recreates_lock_without_cleanup_controller(tmp_path):
    lease = cleanup_lease(tmp_path)
    lease._cleanup_task = _CleanupTask()
    cloned = pickle.loads(pickle.dumps(lease))
    assert cloned._cleanup_task is None
    assert cloned._cleanup_lock is not lease._cleanup_lock
    assert cloned._cleanup_lock.acquire(blocking=False)
    cloned._cleanup_lock.release()
    assert cloned._directory == lease._directory


def test_cleanup_cannot_claim_directory_outside_recorded_cache(tmp_path, monkeypatch):
    lease = cleanup_lease(tmp_path)
    calls = cleanup_factory(monkeypatch, [])
    lease._directory = tmp_path / "selected"
    assert not lease.close()
    assert not calls
    assert (tmp_path / "selected" / "avatar.model3.json").is_file()


@pytest.mark.parametrize("invalid", ["parent-component", "unsafe-name", "noncanonical-cache"])
def test_malformed_lease_is_rejected_before_cleanup_worker_or_path_operations(
        tmp_path, monkeypatch, invalid):
    lease = cleanup_lease(tmp_path)
    external = tmp_path / "prepared.physics3.json"
    external.write_text("preserve-parent", encoding="utf-8")
    if invalid == "parent-component":
        lease._directory = lease._cache_root / ".."
        assert lease._directory.parent == lease._cache_root
    elif invalid == "unsafe-name":
        lease._directory = lease._cache_root / "selected-model"
    else:
        lease._cache_root = tmp_path / "other" / ".." / "cache"
        lease._directory = lease._cache_root / ("amika-physics-" + "e" * 32)
    calls = cleanup_factory(monkeypatch, [])
    assert not lease.close()
    assert not lease._close_local()
    assert not calls
    assert external.read_text(encoding="utf-8") == "preserve-parent"


def directory_api(monkeypatch, *, attributes=0x10):
    events = []

    def create(path, access, sharing, security, disposition, flags, template):
        events.append(("open", path, access, sharing, disposition, flags))
        return 101

    def information(handle, pointer):
        ctypes.cast(pointer, ctypes.POINTER(implementation._DirectoryInformation)).contents.attributes = attributes
        return True

    monkeypatch.setattr(implementation, "_directory_api", lambda: SimpleNamespace(
        CreateFileW=create, GetFileInformationByHandle=information,
        CloseHandle=lambda handle: events.append(("close", handle)) or True))
    return events


def test_windows_directory_pin_blocks_rename_sharing_and_checks_node(tmp_path, monkeypatch):
    events = directory_api(monkeypatch)
    with implementation._windows_directory(tmp_path):
        assert events == [("open", str(tmp_path), 0x81, 0x1, 3, 0x02200000)]
    assert events[-1] == ("close", 101)
    assert not events[0][3] & 0x4  # FILE_SHARE_DELETE would permit directory replacement.
    assert not events[0][3] & 0x2  # FILE_SHARE_WRITE would permit in-place reparse writes.


@pytest.mark.skipif(os.name != "nt", reason="Windows directory sharing primitive")
def test_real_windows_pin_allows_child_io_but_denies_directory_write_and_rename(tmp_path):
    directory = tmp_path / ("amika-physics-" + "a" * 32)
    directory.mkdir()
    api = implementation._directory_api()
    with implementation._windows_directory(directory):
        target = directory / "prepared.physics3.json"
        target.write_text("fixture", encoding="utf-8")
        target.unlink()
        competing = api.CreateFileW(str(directory), 0x40000000, 0x3, None, 3, 0x02200000, None)
        denied = competing is None or competing == ctypes.c_void_p(-1).value
        error = ctypes.get_last_error()
        if not denied:
            api.CloseHandle(competing)
        assert denied and error == 32
        renamed = directory.with_name(directory.name + "-moved")
        try:
            directory.rename(renamed)
        except OSError as failure:
            assert failure.winerror == 32
        else:
            renamed.rename(directory)
            pytest.fail("The pinned directory must not be renamed")
    directory.rmdir()


def test_windows_reparse_node_is_rejected_before_file_operations(tmp_path, monkeypatch):
    events = directory_api(monkeypatch, attributes=0x410)
    reached = []
    with pytest.raises(ModelValidationError, match="reparse points"):
        with implementation._windows_directory(tmp_path):
            reached.append("file-operation")
    assert reached == []
    assert events[-1] == ("close", 101)


@pytest.mark.skipif(os.name != "nt", reason="Windows directory sharing primitive")
def test_renderer_ancestry_pin_allows_atomic_settings_updates_without_moving_directories(tmp_path):
    from amika.core.files import atomic_write

    data = tmp_path / "data"
    cache = data / "cache" / "avatar-prepared"
    cache.mkdir(parents=True)
    progress = data / "setup-progress.json"
    atomic_write(progress, b"old")
    with implementation._pin_cache(cache, writable_ancestors=True):
        atomic_write(progress, b"new")
        for directory in (data, cache):
            moved = directory.with_name(directory.name + "-moved")
            with pytest.raises(OSError) as denied:
                directory.rename(moved)
            assert denied.value.winerror == 32
    assert progress.read_bytes() == b"new"


def test_cache_creation_pins_all_existing_ancestors_before_mkdir(tmp_path, monkeypatch):
    root = tmp_path / "cache"
    active, events = [], []
    original_mkdir = Path.mkdir

    @contextmanager
    def pin(path):
        if path == root and not root.exists():
            raise FileNotFoundError("fixture missing cache")
        active.append(path)
        events.append(("pin", path))
        try:
            yield
        finally:
            assert active.pop() == path
            events.append(("unpin", path))

    def mkdir(path, *args, **kwargs):
        if path == root:
            assert active == list(reversed(root.parents))
            events.append(("mkdir", path))
        return original_mkdir(path, *args, **kwargs)

    monkeypatch.setattr(implementation, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(implementation, "_windows_directory", pin)
    monkeypatch.setattr(Path, "mkdir", mkdir)
    with implementation._pin_cache(root, create=True):
        assert active == [*reversed(root.parents), root]
    assert active == []
    assert events[-1] == ("unpin", root.parents[-1])


def test_cleanup_unlinks_under_owned_pin_and_rmdir_under_ancestry_pins(tmp_path, monkeypatch):
    descriptor = validate_model(model(tmp_path))
    root = tmp_path / "cache"
    lease = prepare_model_physics(descriptor, ["ParamBodyAngleX", "ParamAngleX"], root)
    directory = lease._directory
    active = set()
    events = []
    original_unlink, original_rmdir = Path.unlink, Path.rmdir

    @contextmanager
    def cache_pin(path, **kwargs):
        assert path == root
        active.add("ancestry")
        events.append("pin-ancestry")
        try:
            yield
        finally:
            active.remove("ancestry")
            events.append("unpin-ancestry")

    @contextmanager
    def owned_pin(path):
        assert path == directory and active == {"ancestry"}
        active.add("owned")
        events.append("pin-owned")
        try:
            yield
        finally:
            active.remove("owned")
            events.append("unpin-owned")

    def unlink(path, *args, **kwargs):
        assert active == {"ancestry", "owned"}
        events.append("unlink")
        return original_unlink(path, *args, **kwargs)

    def rmdir(path, *args, **kwargs):
        assert active == {"ancestry"}
        events.append("rmdir")
        return original_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(implementation, "_pin_cache", cache_pin)
    monkeypatch.setattr(implementation, "_pin_directory", owned_pin)
    monkeypatch.setattr(Path, "unlink", unlink)
    monkeypatch.setattr(Path, "rmdir", rmdir)
    assert lease._close_local()
    assert events == ["pin-ancestry", "pin-owned", "unlink", "unpin-owned", "rmdir",
                      "unpin-ancestry"]


def test_cleanup_rejects_static_directory_reparse_without_touching_target(tmp_path):
    descriptor = validate_model(model(tmp_path))
    root = tmp_path / "cache"
    root.mkdir()
    external = tmp_path / "outside-cache"
    external.mkdir()
    external_file = external / "prepared.physics3.json"
    external_file.write_text("preserve-target", encoding="utf-8")
    directory = root / ("amika-physics-" + "f" * 32)
    try:
        directory.symlink_to(external, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("The host does not grant directory symlink creation")
        # Junction creation does not require Windows symlink privilege. Both
        # fixed argument paths belong to this isolated repository fixture.
        command = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
        created = subprocess.run([str(command), "/c", "mklink", "/J", str(directory), str(external)],
            capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        if created.returncode:
            pytest.skip("The host does not grant directory reparse creation")
    try:
        lease = PreparedModel(descriptor, (), directory, root)
        assert not lease._close_local()
        assert external_file.read_text(encoding="utf-8") == "preserve-target"
        assert directory.is_dir()
    finally:
        if directory.is_symlink():
            directory.unlink()
        else:
            directory.rmdir()  # Remove only this junction node, never its target.
