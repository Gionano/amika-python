"""Private-copy and file-pin fixtures; no native SDK, providers, or devices."""

from contextlib import contextmanager
import ctypes
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
from threading import Event, Thread
import time
from types import SimpleNamespace
import zlib

import pytest

from amika.avatar import snapshot as implementation
from amika.avatar.model import ModelValidationError, validate_model


def _stall_after_one_snapshot_file(channel, operation):
    from amika.avatar import file_worker
    descriptor, parameters, root, directory = file_worker._decode_request(
        file_worker.receive_frame(channel), operation)
    lease = implementation.snapshot_placeholder(descriptor, root, directory)
    directory.mkdir(parents=True)
    (directory / lease.known_files[0]).write_bytes(b"cancelled child partial asset")
    while True:
        time.sleep(1.0)


def png(width=2, height=2):
    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + b"\xff\x00\x00\xff" * width) * height))
            + chunk(b"IEND", b""))


@pytest.fixture
def descriptor(tmp_path):
    root = tmp_path / "selected"
    root.mkdir()
    files = {"avatar.moc3": b"MOC3 deterministic fixture", "texture.png": png(),
        "avatar.physics3.json": json.dumps({"PhysicsSettings": [{"Output": [
            {"Destination": {"Target": "Parameter", "Id": "ParamBodyAngleX"}, "Weight": 100}]}]}).encode(),
        "avatar.pose3.json": b'{"Version":3}', "display.cdi3.json": b'{"Version":3}',
        "user.userdata3.json": b'{"Version":3}', "expressions/happy.exp3.json": b'{"Parameters":[]}',
        "motions/idle.motion3.json": b'{"Version":3}', "sounds/idle.wav": b"RIFF deterministic fixture"}
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    model = root / "avatar.model3.json"
    model.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"], "Physics": "avatar.physics3.json",
        "Pose": "avatar.pose3.json", "DisplayInfo": "display.cdi3.json", "UserData": "user.userdata3.json",
        "Expressions": [{"Name": "happy", "File": "expressions/happy.exp3.json"}],
        "Motions": {"Idle": [{"File": "motions/idle.motion3.json", "Sound": "sounds/idle.wav"}],
                    "Tap": [{"File": "motions/idle.motion3.json"}]}},
        "Groups": [{"Target": "Parameter", "Name": "LipSync", "Ids": ["ParamMouthOpenY"]}]}),
        encoding="utf-8")
    return validate_model(model)


def reservation(descriptor, tmp_path):
    root = tmp_path / "cache"
    owned = root / ("amika-avatar-" + "a" * 32)
    return implementation.snapshot_placeholder(descriptor, root, owned)


def ready(descriptor, tmp_path, *, parameters=("ParamBodyAngleX", "ParamAngleX")):
    lease = reservation(descriptor, tmp_path)
    return implementation.snapshot(descriptor, parameters, lease._cache_root, lease._directory)


def test_placeholder_rewrites_every_reference_and_knows_cleanup_names_without_filesystem_reads(
        descriptor, tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Placeholder performed filesystem work")

    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "mkdir", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    lease = reservation(descriptor, tmp_path)
    assert not lease.manifest_json
    assert lease.descriptor.path == lease._directory / "snapshot.model3.json"
    assert len(lease.known_files) == len(descriptor.references) + 2
    assert lease.known_files[-2:] == ("snapshot.model3.json", "manifest.json")
    assert lease.descriptor.references == tuple(lease._directory / name for name in lease.known_files[:-2])
    refs = json.loads(lease.descriptor.model_json)["FileReferences"]
    assert refs["Moc"] == "asset-0000.moc3" and refs["Textures"] == ["asset-0001.png"]
    assert refs["Physics"] == "asset-0002.json" and refs["Pose"] == "asset-0003.json"
    assert refs["DisplayInfo"] == "asset-0004.json" and refs["UserData"] == "asset-0005.json"
    assert refs["Expressions"][0]["File"] == "asset-0006.json"
    assert refs["Motions"]["Idle"][0] == {"File": "asset-0007.json", "Sound": "asset-0008.wav"}
    assert refs["Motions"]["Tap"][0]["File"] == "asset-0007.json"


def test_ready_snapshot_copies_unique_assets_once_preserves_torso_transform_and_verifies_manifest(
        descriptor, tmp_path, monkeypatch):
    copied = []
    original = implementation._copy_asset

    def copy(source, target, **settings):
        copied.append(source)
        return original(source, target, **settings)

    monkeypatch.setattr(implementation, "_copy_asset", copy)
    lease = ready(descriptor, tmp_path)
    try:
        assert copied == [path for path in descriptor.references if path != descriptor.physics_path]
        assert len(set(copied)) == len(copied)
        assert lease.body_parameters == ("ParamBodyAngleX",)
        assert json.loads(lease.descriptor.physics_json)["PhysicsSettings"][0]["Output"][0]["Weight"] == 35
        assert lease.descriptor.expressions == descriptor.expressions
        assert lease.descriptor.motion_groups == descriptor.motion_groups
        assert all(path.parent == lease._directory for path in lease.descriptor.references)
        manifest = json.loads(lease.manifest_json)
        assert descriptor.path.as_posix() not in lease.manifest_json
        for entry in manifest["files"]:
            data = (lease._directory / entry["name"]).read_bytes()
            assert len(data) == entry["size"] and hashlib.sha256(data).hexdigest() == entry["sha256"]
        with implementation.pin_snapshot(lease) as pinned:
            assert pinned is lease
    finally:
        assert lease._close_local()


def test_vendor_consumed_json_preserves_validated_field_order_while_manifest_is_sorted(
        descriptor, tmp_path):
    lease = ready(descriptor, tmp_path)
    try:
        source_model = json.loads(descriptor.model_json)
        model = json.loads(lease.descriptor.model_json)
        assert list(model) == list(source_model)
        assert list(model["FileReferences"]) == list(source_model["FileReferences"])
        source_physics = json.loads(descriptor.physics_json)
        physics = json.loads(lease.descriptor.physics_json)
        assert list(physics) == list(source_physics)
        assert list(physics["PhysicsSettings"][0]["Output"][0]) == list(
            source_physics["PhysicsSettings"][0]["Output"][0])
        assert lease.descriptor.path.read_text(encoding="utf-8") == lease.descriptor.model_json
        manifest = json.loads(lease.manifest_json)
        assert list(manifest) == sorted(manifest)
        assert all(list(entry) == sorted(entry) for entry in manifest["files"])
    finally:
        assert lease._close_local()


def test_original_assets_and_metadata_can_change_after_snapshot_without_changing_native_inputs(
        descriptor, tmp_path):
    lease = ready(descriptor, tmp_path)
    before = {path: path.read_bytes() for path in lease.descriptor.references}
    try:
        descriptor.references[0].write_bytes(b"changed original MOC")
        descriptor.references[1].write_bytes(b"changed original texture")
        descriptor.path.write_text('{"Version":3,"FileReferences":{"Moc":"outside"}}', encoding="utf-8")
        descriptor.physics_path.unlink()
        with implementation.pin_snapshot(lease):
            assert before == {path: path.read_bytes() for path in lease.descriptor.references}
        assert not set(descriptor.references) & set(lease.descriptor.references)
    finally:
        assert lease._close_local()


def test_physics_copy_uses_validated_snapshot_even_if_source_physics_changes(descriptor, tmp_path):
    descriptor.physics_path.write_text('{"PhysicsSettings":[]}', encoding="utf-8")
    lease = ready(descriptor, tmp_path)
    try:
        assert lease.body_parameters == ("ParamBodyAngleX",)
        assert json.loads(lease.descriptor.physics_path.read_text(encoding="utf-8"))["PhysicsSettings"][0]["Output"][0]["Weight"] == 35
    finally:
        assert lease._close_local()


def test_without_matching_head_physics_is_still_private_and_unchanged(descriptor, tmp_path):
    lease = ready(descriptor, tmp_path, parameters=("ParamBodyAngleX",))
    try:
        assert not lease.body_parameters
        assert json.loads(lease.descriptor.physics_json) == json.loads(descriptor.physics_json)
        assert lease.descriptor.physics_path.parent == lease._directory
        with implementation.pin_snapshot(lease):
            pass
    finally:
        assert lease._close_local()


@pytest.mark.parametrize("which", ["moc", "texture", "model", "manifest", "physics"])
def test_private_corruption_or_missing_assets_are_rejected_before_renderer_admission(
        descriptor, tmp_path, which):
    lease = ready(descriptor, tmp_path)
    targets = {"moc": lease.descriptor.references[0], "texture": lease.descriptor.references[1],
        "model": lease.descriptor.path, "manifest": lease._directory / "manifest.json",
        "physics": lease.descriptor.physics_path}
    try:
        if which == "texture":
            targets[which].unlink()
        else:
            targets[which].write_bytes(b"corrupted private data")
        with pytest.raises((ModelValidationError, OSError)):
            with implementation.pin_snapshot(lease):
                pytest.fail("Corrupt snapshot reached the renderer")
    finally:
        assert lease._close_local()


def test_rewriting_disk_manifest_cannot_authorize_modified_assets(descriptor, tmp_path):
    lease = ready(descriptor, tmp_path)
    try:
        target = lease.descriptor.references[0]
        target.write_bytes(b"altered MOC")
        manifest = json.loads(lease.manifest_json)
        manifest["files"][0].update(size=target.stat().st_size,
                                    sha256=hashlib.sha256(target.read_bytes()).hexdigest())
        (lease._directory / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ModelValidationError, match="manifest changed"):
            with implementation.pin_snapshot(lease):
                pytest.fail("Untrusted rewritten manifest was admitted")
    finally:
        assert lease._close_local()


def test_missing_original_copy_input_leaves_known_partial_files_cleanable(descriptor, tmp_path):
    placeholder = reservation(descriptor, tmp_path)
    descriptor.references[-1].unlink()
    with pytest.raises(OSError):
        implementation.snapshot(descriptor, (), placeholder._cache_root, placeholder._directory)
    assert placeholder._directory.is_dir()
    assert (placeholder._directory / placeholder.known_files[0]).is_file()
    assert placeholder._close_local() and placeholder._directory is None


def test_source_fstat_change_during_copy_is_rejected_and_partial_files_remain_owned(
        descriptor, tmp_path, monkeypatch):
    source = descriptor.references[0]
    original = implementation._read_pin
    placeholder = reservation(descriptor, tmp_path)

    class MutatingReader:
        def __init__(self, stream):
            self.stream = stream
            self.changed = False

        def fileno(self):
            return self.stream.fileno()

        def read(self, size):
            data = self.stream.read(size)
            if data and not self.changed:
                self.changed = True
                with source.open("ab") as writer:
                    writer.write(b"source changed during copy")
            return data

    @contextmanager
    def pin(path, **settings):
        if path == source:
            with path.open("rb") as stream:
                yield MutatingReader(stream)
        else:
            with original(path, **settings) as stream:
                yield stream

    monkeypatch.setattr(implementation, "_read_pin", pin)
    with pytest.raises(ModelValidationError, match="while it was copied"):
        implementation.snapshot(descriptor, (), placeholder._cache_root, placeholder._directory)
    assert placeholder._close_local()


def test_target_hash_mismatch_is_rejected_after_copy(descriptor, tmp_path, monkeypatch):
    original = implementation._read_pin
    placeholder = reservation(descriptor, tmp_path)
    corrupted = []

    @contextmanager
    def pin(path, **settings):
        if settings.get("snapshot_file") and path.name == "asset-0000.moc3" and not corrupted:
            path.write_bytes(b"different copied MOC")
            corrupted.append(path)
        with original(path, **settings) as stream:
            yield stream

    monkeypatch.setattr(implementation, "_read_pin", pin)
    with pytest.raises(ModelValidationError, match="copy verification failed"):
        implementation.snapshot(descriptor, (), placeholder._cache_root, placeholder._directory)
    assert corrupted and placeholder._close_local()


@pytest.mark.parametrize("kind", ["file_bytes", "total_bytes", "dimension", "pixels"])
def test_asset_byte_and_texture_limits_reject_before_native_admission(descriptor, tmp_path, monkeypatch, kind):
    placeholder = reservation(descriptor, tmp_path)
    if kind == "file_bytes":
        monkeypatch.setattr(implementation, "MAX_FILE_BYTES", 4)
    elif kind == "total_bytes":
        monkeypatch.setattr(implementation, "MAX_TOTAL_BYTES", 30)
    elif kind == "dimension":
        descriptor.references[1].write_bytes(png(8193, 2))
    else:
        monkeypatch.setattr(implementation, "MAX_TOTAL_TEXTURE_PIXELS", 3)
    with pytest.raises(ModelValidationError):
        implementation.snapshot(descriptor, (), placeholder._cache_root, placeholder._directory)
    assert placeholder._close_local()


def test_duplicate_texture_slots_count_toward_total_pixel_budget(descriptor, tmp_path, monkeypatch):
    metadata = json.loads(descriptor.model_json)
    metadata["FileReferences"]["Textures"] *= 2
    duplicate = replace(descriptor, model_json=json.dumps(metadata))
    placeholder = reservation(duplicate, tmp_path)
    monkeypatch.setattr(implementation, "MAX_TOTAL_TEXTURE_PIXELS", 7)
    with pytest.raises(ModelValidationError, match="aggregate pixel"):
        implementation.snapshot(duplicate, (), placeholder._cache_root, placeholder._directory)
    assert placeholder._close_local()


def test_two_required_texture_headers_fit_the_bounded_128_mipixel_budget(descriptor, tmp_path):
    # Header admission only; native image decoding remains a separate gate.
    def header(width, height):
        data = bytearray(png())
        data[16:24] = struct.pack("!II", width, height)
        data[29:33] = struct.pack("!I", zlib.crc32(data[12:29]))
        return bytes(data)

    descriptor.references[1].write_bytes(header(8192, 8192))
    second = descriptor.path.parent / "texture_01.png"
    second.write_bytes(header(4096, 8192))
    metadata = json.loads(descriptor.model_json)
    metadata["FileReferences"]["Textures"].append(second.name)
    descriptor.path.write_text(json.dumps(metadata), encoding="utf-8")
    expanded = validate_model(descriptor.path)
    lease = ready(expanded, tmp_path)
    try:
        assert implementation.MAX_TOTAL_TEXTURE_PIXELS == 128 * 1024 * 1024
        with implementation.pin_snapshot(lease):
            pass
    finally:
        assert lease._close_local()


def test_partial_cleanup_uses_known_names_only_and_keeps_unknown_files(descriptor, tmp_path, monkeypatch):
    lease = reservation(descriptor, tmp_path)
    directory = lease._directory
    directory.mkdir(parents=True)
    for name in lease.known_files[:3]:
        (directory / name).write_bytes(b"killed child partial output")
    unknown = directory / "unowned.keep"
    unknown.write_bytes(b"preserve")
    monkeypatch.setattr(Path, "iterdir", lambda *args: pytest.fail("Cleanup enumerated files"))
    assert not lease._close_local()
    assert lease._directory == directory and unknown.read_bytes() == b"preserve"
    assert all(not (directory / name).exists() for name in lease.known_files)
    unknown.unlink()
    assert lease._close_local()


@pytest.mark.parametrize("field", ["external_model_ref", "missing_physics_descriptor", "placeholder"])
def test_pin_rejects_inconsistent_descriptor_and_placeholder(descriptor, tmp_path, field):
    lease = reservation(descriptor, tmp_path) if field == "placeholder" else ready(descriptor, tmp_path)
    try:
        if field == "external_model_ref":
            metadata = json.loads(lease.descriptor.model_json)
            metadata["FileReferences"]["Moc"] = descriptor.references[0].as_posix()
            lease.descriptor = replace(lease.descriptor, model_json=json.dumps(metadata))
        elif field == "missing_physics_descriptor":
            lease.descriptor = replace(lease.descriptor, physics_json=None, physics_path=None)
        with pytest.raises(ModelValidationError):
            with implementation.pin_snapshot(lease):
                pytest.fail("Inconsistent snapshot reached the renderer")
    finally:
        assert lease._close_local()


def test_windows_read_pins_deny_asset_write_delete_and_directory_rename_during_context(descriptor, tmp_path):
    if os.name != "nt":
        pytest.skip("Windows file sharing primitive")
    lease = ready(descriptor, tmp_path)
    directory = lease._directory
    target = lease.descriptor.references[0]
    try:
        with implementation.pin_snapshot(lease):
            assert target.read_bytes().startswith(b"MOC3")
            for action in (lambda: target.write_bytes(b"changed"), target.unlink,
                           lambda: directory.rename(directory.with_name(directory.name + "-moved"))):
                with pytest.raises(OSError) as failure:
                    action()
                assert failure.value.errno == 13 and failure.value.winerror in (None, 32)
        target.write_bytes(b"writes allowed after renderer pins close")
    finally:
        assert lease._close_local()


def test_cleanup_refuses_snapshot_directory_reparse_and_preserves_target(descriptor, tmp_path):
    lease = reservation(descriptor, tmp_path)
    directory = lease._directory
    lease._cache_root.mkdir()
    external = tmp_path / "outside-cache"
    external.mkdir()
    target = external / lease.known_files[0]
    target.write_bytes(b"preserve outside target")
    try:
        directory.symlink_to(external, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("Directory symlinks unavailable")
        command = Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe"
        result = subprocess.run([str(command), "/c", "mklink", "/J", str(directory), str(external)],
                                capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            pytest.skip("Directory junction creation unavailable")
    try:
        assert not lease._close_local() and target.read_bytes() == b"preserve outside target"
    finally:
        if directory.is_symlink():
            directory.unlink()
        else:
            directory.rmdir()


def test_public_cleanup_is_bounded_controller_work_without_filesystem_operations(
        descriptor, tmp_path, monkeypatch):
    from amika.avatar import file_worker
    lease = reservation(descriptor, tmp_path)
    calls = []

    class Task:
        stopped = True
        result = SimpleNamespace(valid=True, value=True)

        def __init__(self, operation, args, *, timeout):
            calls.append((operation, args, timeout))

        def wait(self, timeout):
            assert 0 <= timeout <= 0.201

        def close(self, timeout):
            assert 0 <= timeout <= 0.201
            return True

    def forbidden(*args, **kwargs):
        pytest.fail("Public lease cleanup performed filesystem I/O")

    monkeypatch.setattr(file_worker, "AvatarFileTask", Task)
    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "unlink", forbidden)
    monkeypatch.setattr(Path, "rmdir", forbidden)
    assert lease.close(timeout=0.2)
    assert calls[0][0] == "cleanup_snapshot" and calls[0][1] == (lease,)
    assert lease._directory is None


def test_contended_public_cleanup_respects_zero_budget_without_duplicate_task(descriptor, tmp_path):
    lease = reservation(descriptor, tmp_path)
    done, outcomes = Event(), []

    def close():
        outcomes.append(lease.close(timeout=0))
        done.set()

    lease._cleanup_lock.acquire()
    caller = Thread(target=close, daemon=False)
    try:
        caller.start()
        assert done.wait(0.5) and outcomes == [False] and lease._cleanup_task is None
    finally:
        lease._cleanup_lock.release()
        caller.join(1)
        assert not caller.is_alive() and lease._close_local()


def test_real_snapshot_worker_roundtrip_and_public_cleanup_keep_sources_unchanged(descriptor, tmp_path):
    from amika.avatar import file_worker
    before = {path: path.read_bytes() for path in descriptor.references}
    placeholder = reservation(descriptor, tmp_path)
    task = file_worker.AvatarFileTask("snapshot", (descriptor, ("ParamBodyAngleX", "ParamAngleX"),
        placeholder._cache_root, placeholder._directory), timeout=10.0)
    lease = None
    try:
        assert task.wait(5.0) and task.stopped
        assert task.result.valid and task.result.code == "ok"
        lease = task.result.value
        assert isinstance(lease, implementation.SnapshotLease)
        assert lease.known_files == placeholder.known_files and lease.manifest_json
        with implementation.pin_snapshot(lease):
            pass
        directory = lease._directory
        assert lease.close(timeout=5.0) and not directory.exists()
        assert before == {path: path.read_bytes() for path in descriptor.references}
    finally:
        assert task.close(timeout=3.0)
        if lease is not None:
            assert lease.close(timeout=5.0)
        else:
            assert placeholder._close_local()


def test_real_cancelled_child_partial_files_are_cleaned_by_preallocated_placeholder(descriptor, tmp_path):
    from amika.avatar import file_worker
    placeholder = reservation(descriptor, tmp_path)
    directory = placeholder._directory
    target = directory / placeholder.known_files[0]
    task = file_worker.AvatarFileTask("snapshot", (descriptor, (), placeholder._cache_root, directory),
        timeout=10.0, worker_target=_stall_after_one_snapshot_file)
    try:
        deadline = time.monotonic() + 5.0
        while not target.exists():
            assert time.monotonic() < deadline and not task.poll()
            Event().wait(0.005)
        task.cancel()
        assert task.wait(3.0) and task.stopped
        assert not task.result.valid and task.result.code == "cancelled" and task.result.value is None
        assert target.read_bytes() == b"cancelled child partial asset"
        assert placeholder.close(timeout=5.0) and not directory.exists()
    finally:
        assert task.close(timeout=3.0)
        assert placeholder.close(timeout=5.0)


def test_windows_read_api_requests_no_write_or_delete_sharing(monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows file handle conversion")
    events = []
    # Native sharing behavior is verified separately; this admission fixture
    # rejects a reparse handle before its conversion into a real CRT stream.
    def create(path, access, sharing, security, disposition, flags, template):
        events.append((access, sharing, disposition, flags))
        return 101

    def information(handle, pointer):
        ctypes.cast(pointer, ctypes.POINTER(implementation._DirectoryInformation)).contents.attributes = 0x400
        return True

    api = SimpleNamespace(CreateFileW=create, GetFileInformationByHandle=information,
                          CloseHandle=lambda handle: events.append(("close", handle)) or True)
    monkeypatch.setattr(implementation, "_file_api", lambda: api)
    monkeypatch.setattr(implementation, "os", SimpleNamespace(name="nt"))
    with pytest.raises(ModelValidationError, match="file node"):
        with implementation._read_pin(Path("fixture")):
            pytest.fail("A reparse file was admitted")
    assert events == [(0x80000000, 0x1, 3, 0x00200000), ("close", 101)]
