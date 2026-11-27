"""Conservative snapshot recovery with Windows handles and isolated cache fixtures."""

import ctypes
import hmac
import os
from pathlib import Path
import subprocess
import sys

import pytest

from amika.avatar import recovery
from amika.avatar.model import ModelDescriptor
from amika.avatar.snapshot import SnapshotLease, _read_pin


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows ownership/deletion handles")


def _transform(operation, contents):
    key = b"deterministic test authentication only"
    if operation == "protect":
        return hmac.digest(key, contents, "sha256") + contents
    signature, plain = contents[:32], contents[32:]
    if not hmac.compare_digest(signature, hmac.digest(key, plain, "sha256")):
        raise ValueError("Fixture authentication failed")
    return plain


def _lease(root, *, name="a" * 32):
    directory = root / ("amika-avatar-" + name)
    names = ("asset-0000.moc3", "asset-0001.png", "snapshot.model3.json", "manifest.json")
    descriptor = ModelDescriptor(directory / names[-2],
        tuple(directory / name for name in names[:-2]), (), (), (), (), "{}")
    return SnapshotLease(descriptor, (), directory, root, names)


@pytest.fixture
def lease(tmp_path, monkeypatch):
    monkeypatch.setattr(recovery, "_transform", _transform)
    monkeypatch.setattr(recovery, "_owner_state", lambda _: "live")
    return _lease(tmp_path / "cache")


@pytest.fixture
def owner():
    return recovery.process_identity()


def _marker(lease):
    return lease._cache_root / recovery._journal(lease._directory.name)


def _stage(lease, owner, *, data=b"private partial fixture"):
    recovery.register_snapshot_owner(lease, owner)
    lease._directory.mkdir()
    assert recovery.claim_snapshot_directory(lease, owner)
    target = lease._directory / lease.known_files[0]
    with target.open("xb") as output:
        assert recovery.claim_snapshot_file(lease, target.name, output, owner)
        output.write(data)
    return target


def _dead(monkeypatch):
    monkeypatch.setattr(recovery, "_owner_state", lambda _: "dead")


def test_registration_is_durable_before_directory_and_preexisting_targets_rejected(lease, owner):
    recovery.register_snapshot_owner(lease, owner)
    assert _marker(lease).is_file() and not lease._directory.exists()
    decoded = recovery._decode(_marker(lease).read_bytes(), lease._cache_root, _marker(lease).name)
    assert decoded == (lease._directory.name, lease.known_files, owner, None, {})
    with pytest.raises(recovery.RecoveryError):
        recovery.register_snapshot_owner(lease, owner)
    another = _lease(lease._cache_root, name="b" * 32)
    another._directory.mkdir()
    with pytest.raises(recovery.RecoveryError, match="snapshot_exists"):
        recovery.register_snapshot_owner(another, owner)
    assert not _marker(another).exists()


@pytest.mark.parametrize("state", ["live", "unknown"])
def test_live_and_unknown_owners_preserve_private_partial_snapshot(lease, owner, monkeypatch, state):
    target = _stage(lease, owner)
    monkeypatch.setattr(recovery, "_owner_state", lambda _: state)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.scanned == 1 and report.failed == 0 and report.recovered == 0
    assert getattr(report, "live" if state == "live" else "preserved") == 1
    assert target.read_bytes() == b"private partial fixture" and _marker(lease).exists()


def test_partial_without_manifest_and_registration_without_mkdir_are_recovered(lease, owner, monkeypatch):
    _stage(lease, owner)
    empty = _lease(lease._cache_root, name="b" * 32)
    recovery.register_snapshot_owner(empty, owner)
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 2 and report.removed_files == 1 and report.failed == 0
    assert list(lease._cache_root.iterdir()) == []


def test_import_backup_is_authenticated_and_recovered_without_becoming_an_asset(lease, owner, monkeypatch):
    lease.known_files = (*lease.known_files[:-2], "original-model3.json", *lease.known_files[-2:])
    _stage(lease, owner)
    backup = lease._directory / "original-model3.json"
    with backup.open("xb") as output:
        assert recovery.claim_snapshot_file(lease, backup.name, output, owner)
        output.write(b'{"Version":3,"original":"selected metadata"}')
    decoded = recovery._decode(_marker(lease).read_bytes(), lease._cache_root, _marker(lease).name)
    assert decoded[1] == lease.known_files and backup.name in decoded[-1]
    assert all(path.name != backup.name for path in lease.descriptor.references)
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 1 and report.removed_files == 2 and report.failed == 0
    assert list(lease._cache_root.iterdir()) == []


def test_import_backup_cannot_be_claimed_as_a_model_asset(lease, owner):
    from dataclasses import replace
    lease.known_files = (*lease.known_files[:-2], "original-model3.json", *lease.known_files[-2:])
    lease.descriptor = replace(lease.descriptor,
        references=(*lease.descriptor.references, lease._directory / "original-model3.json"))
    with pytest.raises(recovery.RecoveryError, match="unsafe_snapshot"):
        recovery.register_snapshot_owner(lease, owner)
    assert not _marker(lease).exists()


def test_import_backup_replacement_preserves_snapshot_for_manual_recovery(lease, owner, monkeypatch):
    lease.known_files = (*lease.known_files[:-2], "original-model3.json", *lease.known_files[-2:])
    _stage(lease, owner)
    backup = lease._directory / "original-model3.json"
    with backup.open("xb") as output:
        assert recovery.claim_snapshot_file(lease, backup.name, output, owner)
        output.write(b"original")
    retained = lease._cache_root / "retained-original.json"
    backup.rename(retained)
    backup.write_bytes(b"unrelated replacement")
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 0 and _marker(lease).exists()
    assert backup.read_bytes() == b"unrelated replacement" and retained.read_bytes() == b"original"


def test_replaced_directory_identity_preserves_foreign_same_uuid(lease, owner, monkeypatch):
    _stage(lease, owner)
    original = lease._directory
    backup = lease._cache_root / "selected-backup"
    original.rename(backup)
    original.mkdir()
    (original / lease.known_files[0]).write_bytes(b"foreign replacement")
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 0 and report.failed == 0
    assert (original / lease.known_files[0]).read_bytes() == b"foreign replacement"
    assert _marker(lease).exists() and (backup / lease.known_files[0]).exists()


def test_replaced_known_file_preserves_entire_directory(lease, owner, monkeypatch):
    target = _stage(lease, owner)
    backup = lease._cache_root / "selected-backup.moc3"
    target.rename(backup)
    target.write_bytes(b"foreign replacement")
    second = lease._directory / lease.known_files[1]
    with second.open("xb") as output:
        recovery.claim_snapshot_file(lease, second.name, output, owner)
        output.write(b"another owned file")
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 0 and report.removed_files == 0 and report.failed == 0
    assert target.read_bytes() == b"foreign replacement" and second.exists()
    assert _marker(lease).exists()


@pytest.mark.parametrize("kind", ["nonempty", "extra_file", "extra_directory",
                                  "known_directory", "hardlink"])
def test_unadmitted_nodes_preserve_every_owned_file(lease, owner, monkeypatch, kind):
    target = _stage(lease, owner)
    if kind == "nonempty":
        (lease._directory / lease.known_files[1]).write_bytes(b"unclaimed private bytes")
    elif kind == "extra_file":
        (lease._directory / "unrelated.txt").write_bytes(b"foreign")
    elif kind == "extra_directory":
        (lease._directory / "unrelated").mkdir()
    elif kind == "known_directory":
        (lease._directory / lease.known_files[1]).mkdir()
    else:
        os.link(target, lease._cache_root / "foreign-hardlink")
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 0 and report.removed_files == 0 and report.failed == 0
    assert target.read_bytes() == b"private partial fixture" and _marker(lease).exists()


def test_unclaimed_empty_file_is_recovered_in_create_before_claim_window(lease, owner, monkeypatch):
    _stage(lease, owner)
    (lease._directory / lease.known_files[1]).touch()
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 1 and report.removed_files == 2
    assert not lease._directory.exists()


def test_reparse_file_preserves_owned_file_and_link_target(lease, owner, monkeypatch):
    target = _stage(lease, owner)
    foreign = lease._cache_root / "selected-target"
    foreign.write_bytes(b"foreign")
    try:
        os.symlink(foreign, lease._directory / lease.known_files[1])
    except OSError as error:
        pytest.skip(f"Windows symbolic link permission unavailable: {error.winerror}")
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 0 and report.removed_files == 0
    assert target.exists() and foreign.read_bytes() == b"foreign"


@pytest.mark.parametrize("tampering", ["plaintext", "ciphertext", "root", "filename", "chain"])
def test_untrusted_journals_preserve_private_snapshot(lease, owner, monkeypatch, tampering):
    target = _stage(lease, owner)
    marker = _marker(lease)
    contents = marker.read_bytes()
    if tampering == "plaintext":
        contents = recovery._MAGIC + b'{"owner":"forged"}'
    elif tampering == "ciphertext":
        contents = contents[:40] + bytes([contents[40] ^ 1]) + contents[41:]
    elif tampering == "root":
        contents = recovery._encode_record(lease._cache_root / "other", lease._directory.name,
                                           lease.known_files, owner)
    elif tampering == "filename":
        contents = recovery._encode_record(lease._cache_root, "amika-avatar-" + "b" * 32,
                                           lease.known_files, owner)
    else:
        contents += recovery._frame({"kind": "amika-avatar-claim", "sequence": 3,
            "previous": "0" * 64, "claim": lease.known_files[1], "identity": [1, 2, 3]})
    marker.write_bytes(contents)
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.preserved == 1 and report.failed == 0 and report.recovered == 0
    assert target.exists() and marker.exists()


@pytest.mark.parametrize("cut", [1, 2, 10, 50])
def test_torn_final_claim_retains_prior_owned_nonempty_file(lease, owner, monkeypatch, cut):
    _stage(lease, owner)
    marker = _marker(lease)
    before = marker.read_bytes()
    extra = lease._directory / lease.known_files[1]
    with extra.open("xb") as output:
        recovery.claim_snapshot_file(lease, extra.name, output, owner)
    after = marker.read_bytes()
    marker.write_bytes(after[:-cut])
    assert len(after) - cut > len(before)
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 1 and report.removed_files == 2 and report.failed == 0
    assert not lease._directory.exists() and not marker.exists()


def test_torn_claim_with_unclaimed_nonempty_file_preserves_everything(lease, owner, monkeypatch):
    target = _stage(lease, owner)
    marker = _marker(lease)
    extra = lease._directory / lease.known_files[1]
    with extra.open("xb") as output:
        recovery.claim_snapshot_file(lease, extra.name, output, owner)
        output.write(b"uncertain bytes")
    contents = marker.read_bytes()
    marker.write_bytes(contents[:-1])
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 0 and report.removed_files == 0 and report.preserved == 1
    assert target.exists() and extra.exists()


def test_actual_dpapi_torn_last_claim_recovers_previously_claimed_bytes(lease, owner, monkeypatch):
    monkeypatch.setattr(recovery, "_transform", recovery.dpapi)
    _stage(lease, owner)
    marker = _marker(lease)
    extra = lease._directory / lease.known_files[1]
    with extra.open("xb") as output:
        recovery.claim_snapshot_file(lease, extra.name, output, owner)
    contents = marker.read_bytes()
    marker.write_bytes(contents[:-10])
    _dead(monkeypatch)
    report = recovery.recover_snapshots(lease._cache_root)
    assert report.recovered == 1 and report.removed_files == 2 and report.failed == 0


def test_maximum_catalogue_fits_bounded_real_dpapi_journal(tmp_path):
    root = tmp_path / "format-only-cache"
    name = "amika-avatar-" + "d" * 32
    names = (*tuple(f"asset-{index:04d}.abcdefghijklmnop" for index in range(recovery.MAX_FILES)),
             "snapshot.model3.json", "manifest.json")
    base = recovery._encode_record(root, name, names, recovery.process_identity())
    largest_claim = recovery._frame({"kind": "amika-avatar-claim",
        "sequence": recovery.MAX_FILES + 3, "previous": "f" * 64,
        "claim": names[0], "identity": [2**32 - 1, 2**64 - 1, 2**64 - 1]})
    assert len(base) + len(largest_claim) * (len(names) + 1) <= recovery.MAX_JOURNAL_BYTES


def test_exclusive_marker_lock_serializes_competing_recovery(lease, owner, monkeypatch):
    _stage(lease, owner)
    _dead(monkeypatch)
    with recovery._pin_cache(lease._cache_root):
        with recovery._node(_marker(lease), exclusive=True, limit=recovery.MAX_JOURNAL_BYTES):
            report = recovery.recover_snapshots(lease._cache_root)
    assert report.preserved == 1 and report.recovered == 0
    assert recovery.recover_snapshots(lease._cache_root).recovered == 1


def test_active_renderer_read_pin_preserves_snapshot_until_retry(lease, owner, monkeypatch):
    target = _stage(lease, owner)
    _dead(monkeypatch)
    with _read_pin(target, snapshot_file=True):
        report = recovery.recover_snapshots(lease._cache_root)
    assert report.preserved == 1 and report.removed_files == 0 and target.exists()
    assert recovery.recover_snapshots(lease._cache_root).recovered == 1


def test_cleanup_requires_current_owner_and_removes_marker_atomically(lease, owner):
    target = _stage(lease, owner)
    other = recovery.OwnerIdentity(owner.pid, owner.created + 1)
    with pytest.raises(recovery.RecoveryError, match="owner_mismatch"):
        recovery.cleanup_owned_snapshot(lease, other)
    assert target.exists()
    directory, marker = lease._directory, _marker(lease)
    assert recovery.cleanup_owned_snapshot(lease, owner)
    assert lease._directory is None and not directory.exists() and not marker.exists()


def test_required_missing_marker_preserves_existing_directory_but_absence_is_idempotent(lease, owner):
    lease._directory.mkdir(parents=True)
    target = lease._directory / lease.known_files[0]
    target.write_bytes(b"uncertain ownership")
    lease.journal_required = True
    assert recovery.cleanup_owned_snapshot(lease, owner) is False
    assert target.read_bytes() == b"uncertain ownership"
    target.unlink()
    lease._directory.rmdir()
    assert recovery.cleanup_owned_snapshot(lease, owner) and lease._directory is None


def test_explicit_legacy_missing_marker_cleanup_retains_compatibility(lease, owner):
    lease.journal_required = False
    lease._directory.mkdir(parents=True)
    (lease._directory / lease.known_files[0]).write_bytes(b"legacy fixture")
    assert recovery.cleanup_owned_snapshot(lease, owner)
    assert lease._directory is None


def test_required_missing_cache_is_idempotent(lease, owner):
    lease.journal_required = True
    assert not lease._cache_root.exists()
    assert recovery.cleanup_owned_snapshot(lease, owner) and lease._directory is None


def test_pinned_deletion_handles_prevent_same_name_replacement(lease, owner, monkeypatch):
    target = _stage(lease, owner)
    calls = []

    def state(_):
        calls.append(True)
        if len(calls) == 2:
            with pytest.raises(PermissionError):
                target.rename(lease._cache_root / "replacement-race")
        return "dead"

    monkeypatch.setattr(recovery, "_owner_state", state)
    report = recovery.recover_snapshots(lease._cache_root)
    assert len(calls) == 2 and report.recovered == 1 and report.removed_files == 1


def test_claim_rejects_nonempty_or_wrong_path_output_handles(lease, owner):
    recovery.register_snapshot_owner(lease, owner)
    lease._directory.mkdir()
    recovery.claim_snapshot_directory(lease, owner)
    target = lease._directory / lease.known_files[0]
    with target.open("xb") as output:
        output.write(b"premature bytes")
        output.flush()
        with pytest.raises(recovery.RecoveryError, match="unsafe_snapshot"):
            recovery.claim_snapshot_file(lease, target.name, output, owner)
    with (lease._cache_root / "selected-file").open("xb") as output:
        with pytest.raises(recovery.RecoveryError, match="unsafe_snapshot"):
            recovery.claim_snapshot_file(lease, target.name, output, owner)


def test_actual_process_identity_detects_pid_reuse_and_missing_pid():
    owner = recovery.process_identity()
    assert recovery._owner_state(owner) == "live"
    assert recovery._owner_state(recovery.OwnerIdentity(owner.pid, owner.created + 1)) == "dead"
    assert recovery._owner_state(recovery.OwnerIdentity(0xFFFFFFFE, 1)) == "dead"


def test_access_denied_process_owner_is_unknown(monkeypatch):
    class API:
        def OpenProcess(self, *args):
            ctypes.set_last_error(5)
            return None

    monkeypatch.setattr(recovery, "_api", API)
    assert recovery._owner_state(recovery.OwnerIdentity(1, 1)) == "unknown"


def test_actual_dpapi_subprocess_abrupt_exit_recovers_claimed_partial_snapshot(tmp_path):
    root = tmp_path / "crashed-cache"
    source = Path(__file__).resolve().parents[1] / "src"
    code = """
import os
from pathlib import Path
from amika.avatar import recovery
from amika.avatar.model import ModelDescriptor
from amika.avatar.snapshot import SnapshotLease
import sys
root = Path(sys.argv[1])
directory = root / ('amika-avatar-' + 'c' * 32)
names = ('asset-0000.moc3', 'snapshot.model3.json', 'manifest.json')
descriptor = ModelDescriptor(directory / names[-2], (directory / names[0],), (), (), (), (), '{}')
lease = SnapshotLease(descriptor, (), directory, root, names)
owner = recovery.process_identity()
recovery.register_snapshot_owner(lease, owner)
directory.mkdir()
recovery.claim_snapshot_directory(lease, owner)
with (directory / names[0]).open('xb') as output:
    recovery.claim_snapshot_file(lease, names[0], output, owner)
    output.write(b'actual abrupt-exit partial bytes')
    output.flush()
    os.fsync(output.fileno())
os._exit(19)
"""
    environment = {**os.environ, "PYTHONPATH": str(source)}
    result = subprocess.run([sys.executable, "-c", code, str(root)], env=environment,
                            capture_output=True, timeout=20, check=False)
    assert result.returncode == 19, result.stderr.decode("utf-8", errors="replace")
    journals = list(root.glob("*.owner"))
    assert len(journals) == 1 and b"actual abrupt-exit" not in journals[0].read_bytes()
    report = recovery.recover_snapshots(root)
    assert report.recovered == 1 and report.removed_files == 1 and report.failed == 0
    assert list(root.iterdir()) == []
