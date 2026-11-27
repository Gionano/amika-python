"""Production snapshot/worker ownership integration; no native SDK or real AI devices."""

import json
import os
import struct
import zlib

import pytest

from amika.avatar import file_worker, recovery, snapshot
from amika.avatar.model import validate_model


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and file ownership")


def _png():
    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", 2, 2, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + b"\xff\x00\x00\xff" * 2) * 2))
            + chunk(b"IEND", b""))


@pytest.fixture
def descriptor(tmp_path):
    selected = tmp_path / "explicitly-selected"
    selected.mkdir()
    (selected / "avatar.moc3").write_bytes(b"MOC3 private selected fixture")
    (selected / "texture.png").write_bytes(_png())
    (selected / "avatar.physics3.json").write_text(json.dumps({"PhysicsSettings": [{
        "Output": [{"Destination": {"Target": "Parameter", "Id": "ParamBodyAngleX"},
                    "Weight": 100}]}]}), encoding="utf-8")
    path = selected / "avatar.model3.json"
    path.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"], "Physics": "avatar.physics3.json"}}),
        encoding="utf-8")
    return validate_model(path)


def _reservation(descriptor, tmp_path):
    root = tmp_path / "cache"
    directory = root / ("amika-avatar-" + "e" * 32)
    return snapshot.snapshot_placeholder(descriptor, root, directory)


def _marker(lease):
    return lease._cache_root / (lease._directory.name + ".owner")


def _task(operation, args):
    task = file_worker.AvatarFileTask(operation, args, timeout=15.0)
    try:
        assert task.wait(15.0), "The isolated file worker did not finish"
        return task.result
    finally:
        assert task.close(timeout=3.0) and task.stopped


def _ready(descriptor, tmp_path):
    placeholder = _reservation(descriptor, tmp_path)
    result = _task("snapshot", (descriptor, ("ParamBodyAngleX", "ParamAngleX"),
                               placeholder._cache_root, placeholder._directory))
    assert result.valid, result.code
    return result.value


def test_production_staging_registers_and_claims_every_empty_output_before_writes(
        descriptor, tmp_path, monkeypatch):
    owner = recovery.process_identity()
    placeholder = _reservation(descriptor, tmp_path)
    source_bytes = {path: path.read_bytes() for path in descriptor.references}
    events = []
    register = recovery.register_snapshot_owner
    claim_directory = recovery.claim_snapshot_directory
    claim_file = recovery.claim_snapshot_file

    def registered(lease, actual_owner):
        assert actual_owner == owner and not lease._directory.exists()
        register(lease, actual_owner)
        assert _marker(lease).is_file()
        events.append("registration")

    def directory_claimed(lease, actual_owner):
        assert list(lease._directory.iterdir()) == []
        result = claim_directory(lease, actual_owner)
        events.append("directory")
        return result

    def file_claimed(lease, name, output, actual_owner):
        assert output.tell() == 0 and os.fstat(output.fileno()).st_size == 0
        result = claim_file(lease, name, output, actual_owner)
        events.append(name)
        return result

    monkeypatch.setattr(recovery, "register_snapshot_owner", registered)
    monkeypatch.setattr(recovery, "claim_snapshot_directory", directory_claimed)
    monkeypatch.setattr(recovery, "claim_snapshot_file", file_claimed)
    lease = snapshot.snapshot(descriptor, ("ParamBodyAngleX", "ParamAngleX"),
                              placeholder._cache_root, placeholder._directory, owner=owner)
    try:
        assert events == ["registration", "directory", *lease.known_files]
        assert lease.journal_required and lease.body_parameters == ("ParamBodyAngleX",)
        record = recovery._decode(_marker(lease).read_bytes(), lease._cache_root, _marker(lease).name)
        assert record[2] == owner and set(record[4]) == set(lease.known_files)
        assert {path: path.read_bytes() for path in descriptor.references} == source_bytes
    finally:
        assert recovery.cleanup_owned_snapshot(lease, owner)


def test_real_snapshot_worker_journal_belongs_to_actual_parent_and_cleanup_removes_it(
        descriptor, tmp_path):
    lease = _ready(descriptor, tmp_path)
    directory, marker = lease._directory, _marker(lease)
    try:
        record = recovery._decode(marker.read_bytes(), lease._cache_root, marker.name)
        assert lease.journal_required and record[2] == recovery.process_identity()
        assert set(record[4]) == set(lease.known_files)
        result = _task("recover", (lease._cache_root,))
        assert result.valid and result.value == recovery.RecoveryReport(scanned=1, live=1)
    finally:
        assert lease.close(timeout=5.0)
    assert not directory.exists() and not marker.exists()
    assert descriptor.path.is_file() and all(path.is_file() for path in descriptor.references)


def test_failed_snapshot_output_keeps_authenticated_partial_lease_for_cleanup(descriptor, tmp_path):
    (descriptor.path.parent / "texture.png").write_bytes(b"invalid texture fixture")
    placeholder = _reservation(descriptor, tmp_path)
    placeholder.journal_required = True
    result = _task("snapshot", (descriptor, (), placeholder._cache_root, placeholder._directory))
    assert not result.valid and result.code == "invalid_model"
    marker, directory = _marker(placeholder), placeholder._directory
    try:
        assert marker.is_file() and directory.is_dir()
        record = recovery._decode(marker.read_bytes(), placeholder._cache_root, marker.name)
        assert record[2] == recovery.process_identity()
        assert set(path.name for path in directory.iterdir()) <= set(record[4])
        assert not (directory / "manifest.json").exists()
    finally:
        assert placeholder.close(timeout=5.0)
    assert not directory.exists() and not marker.exists() and descriptor.path.is_file()


@pytest.mark.parametrize("failure", ["missing", "bad"])
def test_real_cleanup_preserves_existing_snapshot_on_missing_or_bad_required_journal(
        descriptor, tmp_path, failure):
    lease = _ready(descriptor, tmp_path)
    marker, directory = _marker(lease), lease._directory
    original = marker.read_bytes()
    files = {name: (directory / name).read_bytes() for name in lease.known_files}
    if failure == "missing":
        marker.unlink()
    else:
        marker.write_bytes(b"untrusted plaintext owner marker")
    try:
        assert not lease.close(timeout=5.0)
        assert lease._directory == directory
        assert {name: (directory / name).read_bytes() for name in lease.known_files} == files
        result = _task("recover", (lease._cache_root,))
        assert result.valid and result.value.recovered == 0 and result.value.preserved == 1
    finally:
        marker.write_bytes(original)
        assert lease.close(timeout=5.0)
    assert not directory.exists() and not marker.exists()


def test_real_cleanup_with_renderer_pins_preserves_all_files_until_owned_reader_closes(
        descriptor, tmp_path):
    lease = _ready(descriptor, tmp_path)
    directory, marker = lease._directory, _marker(lease)
    try:
        with snapshot.pin_snapshot(lease):
            assert not lease.close(timeout=5.0)
            assert marker.is_file() and all((directory / name).is_file() for name in lease.known_files)
        assert lease.close(timeout=5.0)
    finally:
        assert lease.close(timeout=5.0)
    assert not directory.exists() and not marker.exists()


def test_real_recovery_worker_round_trips_exact_record_limit_counts(descriptor, tmp_path):
    root = tmp_path / "bounded-recovery-cache"
    root.mkdir()
    owner = recovery.process_identity()
    stale_owner = recovery.OwnerIdentity(owner.pid, owner.created + 1)
    for index in range(recovery.MAX_RECOVERY_RECORDS + 1):
        directory = root / ("amika-avatar-" + f"{index:032x}")
        lease = snapshot.snapshot_placeholder(descriptor, root, directory)
        (root / (directory.name + ".owner")).write_bytes(recovery._encode_record(
            root, directory.name, lease.known_files, stale_owner))
    result = _task("recover", (root,))
    expected = recovery.RecoveryReport(scanned=64, recovered=64, preserved=1, failed=1)
    assert result.valid and result.value == expected
    assert len(list(root.iterdir())) == 1
    encoded = file_worker._encode(file_worker._response_data(
        "recover", file_worker.AvatarFileResult(True, "ok", expected)))
    assert file_worker._decode_result(encoded, "recover", (root,)).value == expected
    retried = _task("recover", (root,))
    assert retried.valid and retried.value == recovery.RecoveryReport(scanned=1, recovered=1)
    assert list(root.iterdir()) == []


@pytest.mark.parametrize("changes", [
    {"scanned": True}, {"preserved": -1}, {"scanned": 65},
    {"scanned": 0, "live": 1}, {"scanned": 0, "failed": 2},
    {"removed_files": 1}, {"unknown": 1},
])
def test_recovery_wire_rejects_impossible_or_untrusted_counts(changes):
    data = {name: 0 for name in recovery.RecoveryReport.__dataclass_fields__}
    data.update(changes)
    response = {"version": 1, "operation": "recover", "valid": True, "code": "ok", "value": data}
    with pytest.raises(file_worker.FileWireError):
        file_worker._decode_result(file_worker._encode(response), "recover", ())


def test_journal_registration_failure_prevents_any_private_snapshot_write(descriptor, tmp_path):
    placeholder = _reservation(descriptor, tmp_path)
    placeholder._cache_root.mkdir()
    marker = _marker(placeholder)
    marker.write_bytes(b"preexisting untrusted marker")
    with pytest.raises(recovery.RecoveryError):
        snapshot.snapshot(descriptor, (), placeholder._cache_root, placeholder._directory,
                          owner=recovery.process_identity())
    assert marker.read_bytes() == b"preexisting untrusted marker"
    assert not placeholder._directory.exists()


def test_dead_primary_identity_cannot_authorize_staging(descriptor, tmp_path):
    placeholder = _reservation(descriptor, tmp_path)
    actual = recovery.process_identity()
    stale = recovery.OwnerIdentity(actual.pid, actual.created + 1)
    with pytest.raises(recovery.RecoveryError, match="owner_unknown"):
        snapshot.snapshot(descriptor, (), placeholder._cache_root, placeholder._directory, owner=stale)
    assert not placeholder._directory.exists() and not _marker(placeholder).exists()


def test_direct_legacy_snapshot_remains_explicitly_outside_production_journaling(descriptor, tmp_path):
    placeholder = _reservation(descriptor, tmp_path)
    lease = snapshot.snapshot(descriptor, (), placeholder._cache_root, placeholder._directory)
    directory = lease._directory
    try:
        assert not lease.journal_required and not _marker(lease).exists()
        with snapshot.pin_snapshot(lease):
            assert lease.descriptor.path.is_file()
    finally:
        assert lease.close(timeout=5.0)
    assert not directory.exists()
