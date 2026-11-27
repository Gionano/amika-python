"""Explicit private-avatar import fixtures; no providers, devices or private assets."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
from threading import Event
import zipfile
import zlib

import pytest

from amika.avatar import import_store as implementation
from amika.avatar.import_recovery import ImportJournal, recover_imports
from amika.avatar.import_store import (
    AvatarImportError, admit_imported_avatar, discover_avatar, import_avatar,
)
from amika.avatar.model import validate_model
from amika.avatar.recovery import RecoveryError, _Node


def png(width=2, height=2):
    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\x00" + b"\xff\x00\x00\xff" * width) * height))
            + chunk(b"IEND", b""))


def model(root, name="avatar", *, texture="textures/body.png"):
    root.mkdir(parents=True, exist_ok=True)
    files = {"avatar.moc3": b"MOC3 fixture", "textures/body.png": png(),
             "avatar.physics3.json": b'{ "PhysicsSettings": [{"Output": [{"Destination": '
             b'{"Id": "ParamBodyAngleX"}, "Weight": 100}]}] }',
             "motions/idle.motion3.json": b'{"Version":3}',
             "expressions/happy.exp3.json": b'{"Parameters":[]}',
             "sounds/idle.wav": b"RIFF deterministic fixture"}
    for relative, raw in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    metadata = {"Version": 3, "FileReferences": {"Moc": "avatar.moc3", "Textures": [texture],
        "Physics": "avatar.physics3.json", "Expressions": [{"Name": "happy", "File": "expressions/happy.exp3.json"}],
        "Motions": {"Idle": [{"File": "motions/idle.motion3.json", "Sound": "sounds/idle.wav"}]}},
        "Groups": [{"Target": "Parameter", "Name": "LipSync", "Ids": ["ParamMouthOpenY"]}]}
    selected = root / (name + ".model3.json")
    selected.write_bytes(b"\xef\xbb\xbf" + json.dumps(metadata, indent=2).encode())
    return selected


def archive(root, output, *, compression=zipfile.ZIP_DEFLATED):
    with zipfile.ZipFile(output, "w", compression=compression) as target:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                target.write(path, path.relative_to(root).as_posix())
    return output


def source_hashes(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


_CRASH_IMPORT = """
import os
from pathlib import Path
import sys
from amika.avatar.import_store import ImportJournal, import_avatar

data, source, mode = sys.argv[1:]
original_claim = ImportJournal.claim_file

def claim(journal, name, stream):
    if name == 'content/textures/body.png' and mode == 'unclaimed':
        os._exit(23)
    original_claim(journal, name, stream)
    if (name, mode) in (('content/textures/body.png', 'partial'), ('receipt.json', 'torn_receipt')):
        stream.write(b'partial texture bytes' if mode == 'partial' else b'{"version":1,')
        stream.flush()
        os.fsync(stream.fileno())
        os._exit(23)

if mode == 'published':
    ImportJournal.commit = lambda journal: os._exit(23)
elif mode == 'complete':
    ImportJournal.remove = lambda journal: os._exit(23)
else:
    ImportJournal.claim_file = claim
import_avatar(Path(data), Path(source), 'Witch.model3.json')
"""


def _crash_import(tmp_path, mode, *, use_zip=False):
    folder = tmp_path / "selected"
    model(folder, name="Witch")
    source = archive(folder, tmp_path / "witch.zip") if use_zip else folder
    data = tmp_path / "data"
    result = subprocess.run(
        [sys.executable, "-B", "-c", _CRASH_IMPORT, str(data), str(source), mode],
        env={**os.environ, "PYTHONPATH": str(Path(implementation.__file__).resolve().parents[2])},
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert result.returncode == 23, result.stderr
    store = data / "avatar-imports"
    marker, = store.glob("*.import-owner")
    directory = store / marker.stem
    assert directory.is_dir()
    return data, marker, directory


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and deletion handles")
@pytest.mark.parametrize("use_zip", [False, True])
def test_dead_import_removes_claimed_partial_files_and_torn_journal_tail(tmp_path, use_zip):
    data, marker, directory = _crash_import(tmp_path, "partial", use_zip=use_zip)
    assert (directory / "content/textures/body.png").read_bytes() == b"partial texture bytes"
    unsigned = marker.parent / ("f" * 32)
    unsigned.mkdir()
    (unsigned / "keep.txt").write_bytes(b"unowned import data")
    with marker.open("ab") as stream:
        stream.write(struct.pack("<I", 512) + b"interrupted frame")
    report = recover_imports(data)
    assert report.recovered == 1 and not marker.exists() and not directory.exists()
    assert (unsigned / "keep.txt").read_bytes() == b"unowned import data"
    assert recover_imports(data).recovered == 0


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and deletion handles")
@pytest.mark.parametrize("mode", ["published", "complete"])
def test_dead_import_keeps_flushed_receipt_on_either_side_of_completion_frame(tmp_path, mode):
    data, marker, directory = _crash_import(tmp_path, mode, use_zip=True)
    selected = directory / "content/Witch.model3.json"
    before = admit_imported_avatar(data, selected)
    assert before is not None
    report = recover_imports(data)
    assert report.complete == 1 and report.recovered == 0 and not marker.exists()
    assert admit_imported_avatar(data, selected) == before
    assert not (data / "setup-progress.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and deletion handles")
def test_dead_import_removes_incomplete_receipt_and_its_claimed_assets(tmp_path):
    data, marker, directory = _crash_import(tmp_path, "torn_receipt")
    assert (directory / "receipt.json").read_bytes() == b'{"version":1,'
    assert (directory / "original-model3.json").is_file()
    assert recover_imports(data).recovered == 1
    assert not marker.exists() and not directory.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and deletion handles")
@pytest.mark.parametrize("interference", ["foreign", "replacement", "unclaimed", "bad_journal"])
def test_dead_import_preserves_tree_when_ownership_cannot_be_proven(tmp_path, interference):
    mode = "unclaimed" if interference == "unclaimed" else "partial"
    data, marker, directory = _crash_import(tmp_path, mode)
    target = directory / "content/textures/body.png"
    if interference == "foreign":
        (directory / "content/textures/foreign.txt").write_bytes(b"unowned data")
    elif interference == "replacement":
        target.rename(tmp_path / "original-partial.png")
        target.write_bytes(b"replacement data")
    elif interference == "bad_journal":
        raw = marker.read_bytes()
        marker.write_bytes(raw[:-1] + bytes([raw[-1] ^ 0xff]))
    before = source_hashes(directory)
    report = recover_imports(data)
    assert report.preserved == 1 and report.recovered == 0 and marker.exists()
    assert source_hashes(directory) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and deletion handles")
def test_recovery_ignores_live_import_owner(tmp_path):
    store = tmp_path / "avatar-imports"
    store.mkdir()
    directory = store / ("a" * 32)
    journal = ImportJournal(store, directory, "content/Witch.model3.json")
    directory.mkdir()
    journal.claim_directory("")
    report = recover_imports(tmp_path)
    assert report.live == 1 and report.recovered == 0
    assert journal.path.exists() and directory.is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI and deletion handles")
def test_failed_journal_append_removes_its_own_torn_frame_on_live_cleanup(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    selected = model(source, name="Witch")
    original = _Node.append

    def fail_after_short_write(node, frame, offset, **kwargs):
        original(node, frame[:7], offset, **kwargs)
        raise RecoveryError()

    monkeypatch.setattr(_Node, "append", fail_after_short_write)
    data = tmp_path / "data"
    with pytest.raises(AvatarImportError) as error:
        import_avatar(data, source, selected.name)
    assert error.value.code == "storage" and not error.value.retained_owners
    assert not list((data / "avatar-imports").iterdir())


@pytest.mark.parametrize("kind", ["folder", "zip-stored", "zip-deflated"])
def test_explicit_import_preserves_vendor_bytes_physics_and_private_source(tmp_path, kind):
    folder = tmp_path / "selected"
    selected = model(folder / "package")
    (folder / "unselected.txt").write_bytes(b"not an avatar dependency")
    before = source_hashes(folder)
    source = folder if kind == "folder" else archive(folder, tmp_path / "model.zip",
        compression=zipfile.ZIP_STORED if kind == "zip-stored" else zipfile.ZIP_DEFLATED)
    discovery = discover_avatar(source)
    assert discovery == {"source": str(source), "kind": "folder" if kind == "folder" else "zip",
                         "candidates": ["package/avatar.model3.json"]}
    data = tmp_path / "data"
    result = import_avatar(data, source, discovery["candidates"][0])
    imported = Path(result["model_path"])
    assert imported.parent.parent == data / "avatar-imports" / result["import_id"]
    assert imported.read_bytes() == selected.read_bytes()
    assert (imported.parent.parent / implementation.BACKUP_NAME).read_bytes() == selected.read_bytes()
    assert source_hashes(folder) == before
    descriptor = validate_model(imported)
    assert descriptor.physics_path.read_bytes() == (selected.parent / "avatar.physics3.json").read_bytes()
    receipt_raw = (imported.parent.parent / "receipt.json").read_bytes()
    receipt = json.loads(receipt_raw)
    assert result["receipt_sha256"] == hashlib.sha256(receipt_raw).hexdigest()
    assert receipt["model"] == "content/avatar.model3.json" and receipt["texture_pixels"] == 4
    assert result["file_count"] == len(receipt["files"]) + 1
    assert result["total_bytes"] == sum(row["size"] for row in receipt["files"]) + len(receipt_raw)
    for row in receipt["files"]:
        raw = (imported.parent.parent / row["name"]).read_bytes()
        assert len(raw) == row["size"] and hashlib.sha256(raw).hexdigest() == row["sha256"]
    assert not (imported.parent / "unselected.txt").exists()
    assert not (data / "setup-progress.json").exists()
    assert not (data / "avatar-renderer.json").exists()
    assert not list((data / "avatar-imports").glob(".stage-*"))
    assert not list((data / "avatar-imports").glob("*.import-owner"))


def test_discovery_preserves_ambiguity_and_import_requires_the_explicit_candidate(tmp_path):
    source = tmp_path / "selected"
    model(source / "first")
    model(source / "second")
    assert discover_avatar(source)["candidates"] == ["first/avatar.model3.json", "second/avatar.model3.json"]
    for candidate in (None, "", "avatar.model3.json", "first/missing.model3.json"):
        with pytest.raises(AvatarImportError):
            import_avatar(tmp_path / "data", source, candidate)
    assert not (tmp_path / "data").exists()
    result = import_avatar(tmp_path / "data", source, "second/avatar.model3.json")
    assert Path(result["model_path"]).is_file()


@pytest.mark.parametrize("name", ["../outside", "/absolute", "C:/drive", "file:stream",
    "CON.txt", "aux", "COM1.bin", "LPT².txt", "trailing.", "trailing ", "folder//file",
    "folder/./file", "folder/../file", "folder\\file", "wild*card", "question?", "nul\x00name"])
def test_zip_rejects_windows_paths_and_aliases_before_copy(tmp_path, name):
    source = tmp_path / "selected"
    model(source)
    target = archive(source, tmp_path / "model.zip")
    # ZipFile truncates NUL names on writing. Exercise lexical admission directly.
    if "\0" in name:
        with pytest.raises(AvatarImportError):
            implementation._relative(name)
        return
    with zipfile.ZipFile(target, "a") as output:
        output.writestr(name, b"unsafe unrelated entry")
    if "\\" in name:
        # On Windows ZipInfo normalizes backslashes on writing; patch both
        # headers so this remains an actual malicious archive input.
        target.write_bytes(target.read_bytes().replace(name.replace("\\", "/").encode(), name.encode()))
    with pytest.raises(AvatarImportError):
        discover_avatar(target)
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize("names", [("Other.txt", "other.txt"), ("same", "same/file"),
                                   ("Dir/a", "dir/b"), ("duplicate", "duplicate")])
def test_archive_rejects_colliding_directory_file_and_case_aliases(tmp_path, names):
    target = tmp_path / "model.zip"
    with zipfile.ZipFile(target, "w") as output:
        output.writestr("avatar.model3.json", b"{}")
        for name in names:
            with pytest.warns(UserWarning) if name == names[0] and names[0] == names[-1] and name in output.namelist() else _no_warning():
                output.writestr(name, b"fixture")
    with pytest.raises(AvatarImportError):
        discover_avatar(target)


@contextmanager
def _no_warning():
    yield


@pytest.mark.parametrize("mode", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFSOCK])
def test_archive_rejects_nonregular_nodes(tmp_path, mode):
    source = tmp_path / "model.zip"
    with zipfile.ZipFile(source, "w") as output:
        info = zipfile.ZipInfo("avatar.model3.json")
        info.create_system = 3
        info.external_attr = (mode | 0o644) << 16
        output.writestr(info, b"target")
    with pytest.raises(AvatarImportError):
        discover_avatar(source)


def test_archive_rejects_unreviewed_compression_and_bombs(tmp_path):
    selected = tmp_path / "selected"
    model(selected)
    source = archive(selected, tmp_path / "bzip.zip", compression=zipfile.ZIP_BZIP2)
    with pytest.raises(AvatarImportError):
        discover_avatar(source)
    bomb = archive(selected, tmp_path / "bomb.zip")
    with zipfile.ZipFile(bomb, "a", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("bomb.bin", b"0" * (2 * 1024 * 1024))
    with pytest.raises(AvatarImportError):
        discover_avatar(bomb)


def test_archive_encryption_and_central_count_are_checked_before_zipfile_allocation(tmp_path, monkeypatch):
    selected = tmp_path / "selected"
    model(selected)
    source = archive(selected, tmp_path / "model.zip")
    raw = bytearray(source.read_bytes())
    central = raw.find(b"PK\x01\x02")
    flags = struct.unpack_from("<H", raw, central + 8)[0]
    struct.pack_into("<H", raw, central + 8, flags | 1)
    source.write_bytes(raw)
    with pytest.raises(AvatarImportError):
        discover_avatar(source)
    raw = bytearray(archive(selected, tmp_path / "large.zip").read_bytes())
    eocd = raw.rfind(b"PK\x05\x06")
    struct.pack_into("<HH", raw, eocd + 8, implementation.MAX_ENTRIES + 1, implementation.MAX_ENTRIES + 1)
    source.write_bytes(raw)
    def forbidden(*args, **kwargs):
        pytest.fail("ZipFile allocated an unbounded central directory")
    monkeypatch.setattr(implementation.zipfile, "ZipFile", forbidden)
    with pytest.raises(AvatarImportError):
        discover_avatar(source)


@pytest.mark.parametrize("reference", ["../textures/body.png", "textures/body.png.", "textures\\..\\body.png",
                                       "C:/texture.png", "texture.png:stream"])
def test_model_reference_admission_is_stricter_than_source_discovery(tmp_path, reference):
    selected = model(tmp_path / "selected", texture=reference)
    assert discover_avatar(selected.parent)["candidates"] == [selected.name]
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", selected.parent, selected.name)
    root = tmp_path / "data/avatar-imports"
    assert not root.exists() or not list(root.iterdir())


def test_folder_hardlinks_are_rejected_even_when_unselected(tmp_path):
    source = tmp_path / "selected"
    model(source)
    os.link(source / "avatar.moc3", source / "other-link.moc3")
    with pytest.raises(AvatarImportError):
        discover_avatar(source)


def test_source_replacement_after_scan_is_rejected_and_active_selection_untouched(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    selected = model(source)
    data = tmp_path / "data"
    data.mkdir()
    active = data / "setup-progress.json"
    active.write_bytes(b"preserved active choice")
    original = implementation._read_entry
    def replace_source(container, entry, limit, cancelled):
        raw = original(container, entry, limit, cancelled)
        (source / "avatar.moc3").write_bytes(b"replacement after discovery")
        return raw
    monkeypatch.setattr(implementation, "_read_entry", replace_source)
    with pytest.raises(AvatarImportError):
        import_avatar(data, source, selected.name)
    assert active.read_bytes() == b"preserved active choice"
    assert not list((data / "avatar-imports").iterdir())


def test_copy_budgets_texture_dimensions_and_multiplicity_are_enforced(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    selected = model(source)
    monkeypatch.setattr(implementation, "MAX_TOTAL_BYTES", 64)
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, selected.name)
    assert not list((tmp_path / "data/avatar-imports").iterdir())
    monkeypatch.setattr(implementation, "MAX_TOTAL_BYTES", 512 * 1024 * 1024)
    (source / "textures/body.png").write_bytes(png(width=8193, height=1))
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, selected.name)
    (source / "textures/body.png").write_bytes(png())
    raw = json.loads(selected.read_text(encoding="utf-8-sig"))
    raw["FileReferences"]["Textures"] *= 3
    selected.write_text(json.dumps(raw))
    monkeypatch.setattr(implementation, "MAX_TOTAL_TEXTURE_PIXELS", 8)
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, selected.name)
    assert not list((tmp_path / "data/avatar-imports").iterdir())


def test_cancel_before_creation_and_during_copy_removes_only_owned_stage(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    selected = model(source)
    cancelled = Event()
    cancelled.set()
    with pytest.raises(AvatarImportError) as error:
        discover_avatar(source, cancelled=cancelled)
    assert error.value.code == "cancelled"
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, selected.name, cancelled=cancelled)
    assert not (tmp_path / "data").exists()
    cancelled.clear()
    original = implementation._copy
    def cancel_after_copy(*args, **kwargs):
        result = original(*args, **kwargs)
        cancelled.set()
        return result
    monkeypatch.setattr(implementation, "_copy", cancel_after_copy)
    with pytest.raises(AvatarImportError) as error:
        import_avatar(tmp_path / "data", source, selected.name, cancelled=cancelled)
    assert error.value.code == "cancelled" and not error.value.retained_owners
    assert not list((tmp_path / "data/avatar-imports").iterdir())


@pytest.mark.parametrize("interference", ["changed-file", "unknown-file"])
def test_unknown_stage_bytes_retain_actual_cleanup_owner_until_explicit_retry(tmp_path, monkeypatch, interference):
    source = tmp_path / "selected"
    selected = model(source)
    original = implementation._copy
    captured = {}
    def interrupt(container, entry, owner, target_name, **kwargs):
        original(container, entry, owner, target_name, **kwargs)
        target = owner.directory / target_name
        captured["original"] = target.read_bytes()
        captured["target"] = target
        if interference == "changed-file":
            target.write_bytes(b"unfamiliar changed bytes")
        else:
            (owner.directory / "unknown.txt").write_bytes(b"unfamiliar file")
        raise RuntimeError("deterministic interrupted publication")
    monkeypatch.setattr(implementation, "_copy", interrupt)
    with pytest.raises(AvatarImportError) as error:
        import_avatar(tmp_path / "data", source, selected.name)
    assert error.value.code == "cleanup"
    owner, = error.value.retained_owners
    assert owner.directory.exists() and not owner.retry_cleanup()
    if owner.journal is not None:
        assert owner.journal.path.is_file()
    if interference == "changed-file":
        assert captured["target"].read_bytes() == b"unfamiliar changed bytes"
        captured["target"].write_bytes(captured["original"])
    else:
        assert (owner.directory / "unknown.txt").read_bytes() == b"unfamiliar file"
        (owner.directory / "unknown.txt").unlink()
    assert owner.retry_cleanup()
    assert not owner.directory.exists()
    if owner.journal is not None:
        assert not owner.journal.path.exists()


def test_cancellation_after_publication_keeps_inactive_durable_import(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    selected = model(source)
    cancelled = Event()
    original = implementation._copy
    def publish(container, entry, owner, target_name, **kwargs):
        result = original(container, entry, owner, target_name, **kwargs)
        if target_name == implementation.RECEIPT_NAME:
            cancelled.set()
        return result
    monkeypatch.setattr(implementation, "_copy", publish)
    data = tmp_path / "data"
    result = import_avatar(data, source, selected.name, cancelled=cancelled)
    assert cancelled.is_set() and Path(result["model_path"]).is_file()
    assert not (data / "setup-progress.json").exists()


@pytest.mark.parametrize("field", ["duplicate", "nonfinite", "legacy", "bad-physics"])
def test_invalid_metadata_never_publishes_a_permanent_import(tmp_path, field):
    source = tmp_path / "selected"
    selected = model(source)
    raw = selected.read_bytes()
    if field == "duplicate":
        raw = raw.replace(b'"Version": 3', b'"Version": 3, "Version": 3', 1)
    elif field == "nonfinite":
        raw = raw.replace(b'"Version": 3', b'"Version": 3, "Layout": {"Width": NaN}', 1)
    elif field == "legacy":
        raw = raw.replace(b'"Version": 3', b'"Version": 3, "model": "../other.moc"', 1)
    else:
        (source / "avatar.physics3.json").write_bytes(b"not valid physics JSON")
    selected.write_bytes(raw)
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, selected.name)
    root = tmp_path / "data/avatar-imports"
    assert not root.exists() or not list(root.iterdir())


@pytest.mark.parametrize("bound", ["entries", "candidates", "central-bytes", "file-bytes", "metadata-bytes"])
def test_catalogue_and_byte_admission_bounds_precede_publication(tmp_path, monkeypatch, bound):
    source = tmp_path / "selected"
    selected = model(source)
    if bound == "entries":
        monkeypatch.setattr(implementation, "MAX_ENTRIES", 2)
    elif bound == "candidates":
        model(source, name="second")
        monkeypatch.setattr(implementation, "MAX_CANDIDATES", 1)
    elif bound == "central-bytes":
        source = archive(source, tmp_path / "model.zip")
        monkeypatch.setattr(implementation, "MAX_CENTRAL_BYTES", 16)
    elif bound == "file-bytes":
        monkeypatch.setattr(implementation, "MAX_FILE_BYTES", 4)
    else:
        monkeypatch.setattr(implementation, "MAX_JSON_BYTES", 4)
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, selected.name)
    root = tmp_path / "data/avatar-imports"
    assert not root.exists() or not list(root.iterdir())


def test_metadata_replaced_after_copy_is_not_published(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    selected = model(source)
    original = implementation._copy
    replaced = False
    def replace_metadata(*args, **kwargs):
        nonlocal replaced
        result = original(*args, **kwargs)
        if not replaced:
            selected.write_bytes(selected.read_bytes() + b"\n")
            replaced = True
        return result
    monkeypatch.setattr(implementation, "_copy", replace_metadata)
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, selected.name)
    assert not list((tmp_path / "data/avatar-imports").iterdir())


def test_forged_zip_declared_size_cannot_admit_unchecked_decompressed_bytes(tmp_path):
    selected = tmp_path / "selected"
    model(selected)
    source = archive(selected, tmp_path / "model.zip")
    raw = bytearray(source.read_bytes())
    central = 0
    while True:
        central = raw.find(b"PK\x01\x02", central)
        if central < 0:
            pytest.fail("Fixture has no model central entry")
        name_length = struct.unpack_from("<H", raw, central + 28)[0]
        name = bytes(raw[central + 46:central + 46 + name_length])
        if name.endswith(b".model3.json"):
            local_at = struct.unpack_from("<L", raw, central + 42)[0]
            struct.pack_into("<L", raw, central + 24, 8)
            struct.pack_into("<L", raw, local_at + 22, 8)
            break
        central += 4
    source.write_bytes(raw)
    with pytest.raises(AvatarImportError):
        import_avatar(tmp_path / "data", source, "avatar.model3.json")
    root = tmp_path / "data/avatar-imports"
    assert not root.exists() or not list(root.iterdir())


def test_folder_and_data_root_reparse_admission_does_not_follow_symlink(tmp_path):
    selected = tmp_path / "selected"
    model(selected)
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(selected, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires Windows permission on this host")
    before = source_hashes(selected)
    with pytest.raises(AvatarImportError):
        discover_avatar(alias)
    with pytest.raises(AvatarImportError):
        import_avatar(alias, selected, "avatar.model3.json")
    assert source_hashes(selected) == before


def test_partial_write_cancellation_preserves_verified_prefix_cleanup(tmp_path, monkeypatch):
    source = tmp_path / "selected"
    selected = model(source)
    cancelled = Event()
    original = implementation._Folder.open
    class CancellingStream:
        def __init__(self, stream):
            self.stream = stream
            self.calls = 0
        def read(self, size):
            self.calls += 1
            if self.calls == 2:
                cancelled.set()
            return self.stream.read(min(4, size))
    @contextmanager
    def cancel_midasset(container, entry):
        with original(container, entry) as stream:
            yield CancellingStream(stream) if entry.name.endswith(".moc3") else stream
    monkeypatch.setattr(implementation._Folder, "open", cancel_midasset)
    with pytest.raises(AvatarImportError) as error:
        import_avatar(tmp_path / "data", source, selected.name, cancelled=cancelled)
    assert error.value.code == "cancelled" and not error.value.retained_owners
    assert not list((tmp_path / "data/avatar-imports").iterdir())


def complete_import(tmp_path):
    source = tmp_path / "selected"
    selected = model(source)
    data = tmp_path / "data"
    result = import_avatar(data, source, selected.name)
    return data, result, Path(result["model_path"]).parent.parent


def test_complete_import_admission_revalidates_exact_result_without_mutation(tmp_path):
    data, result, directory = complete_import(tmp_path)
    before = source_hashes(directory)
    assert admit_imported_avatar(data, result["model_path"]) == result
    assert source_hashes(directory) == before


def test_external_and_empty_paths_are_not_inspected_as_managed_imports(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("External selected path was inspected by managed admission")
    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "lstat", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    data = tmp_path / "data"
    assert admit_imported_avatar(data, "") is None
    assert admit_imported_avatar(data, tmp_path / "external/avatar.model3.json") is None
    assert admit_imported_avatar(data, data / "avatar-imports-other/fixture.model3.json") is None


@pytest.mark.parametrize("shape", ["root", "invalid-id", "wrong-area", "deep-model", "traversal"])
def test_malformed_managed_paths_cannot_fall_back_to_external_selection(tmp_path, shape):
    data = tmp_path / "data"
    root = data / "avatar-imports"
    import_id = "a" * 32
    paths = {"root": root, "invalid-id": root / "not-an-import/content/avatar.model3.json",
             "wrong-area": root / import_id / "other/avatar.model3.json",
             "deep-model": root / import_id / "content/nested/avatar.model3.json",
             "traversal": root / import_id / "content/../avatar.model3.json"}
    with pytest.raises(AvatarImportError) as error:
        admit_imported_avatar(data, paths[shape])
    assert error.value.code == "invalid_model" and not data.exists()


@pytest.mark.parametrize("publication", ["content-only", "with-backup", "partial-receipt"])
def test_incomplete_managed_publication_is_rejected_with_all_bytes_preserved(tmp_path, publication):
    data = tmp_path / "data"
    directory = data / "avatar-imports" / ("b" * 32)
    selected = model(directory / "content")
    if publication != "content-only":
        (directory / implementation.BACKUP_NAME).write_bytes(selected.read_bytes())
    if publication == "partial-receipt":
        (directory / implementation.RECEIPT_NAME).write_bytes(b'{"version":1,"files":[')
    validate_model(selected)  # Complete model bytes alone are insufficient.
    before = source_hashes(directory)
    with pytest.raises(AvatarImportError) as error:
        admit_imported_avatar(data, selected)
    assert error.value.code == "invalid_model" and not error.value.retained_owners
    assert source_hashes(directory) == before


@pytest.mark.parametrize("changed", ["receipt", "backup", "model", "moc", "texture", "physics",
                                     "unknown-file", "unknown-directory", "missing-backup", "missing-asset"])
def test_changed_or_unknown_managed_contents_are_rejected_and_preserved(tmp_path, changed):
    data, result, directory = complete_import(tmp_path)
    changes = {"receipt": directory / "receipt.json", "backup": directory / implementation.BACKUP_NAME,
               "model": Path(result["model_path"]), "moc": directory / "content/avatar.moc3",
               "texture": directory / "content/textures/body.png",
               "physics": directory / "content/avatar.physics3.json"}
    if changed in changes:
        path = changes[changed]
        path.write_bytes(path.read_bytes() + b"altered")
    elif changed == "unknown-file":
        (directory / "content/unknown.txt").write_bytes(b"preserve unknown bytes")
    elif changed == "unknown-directory":
        (directory / "unknown-directory").mkdir()
    elif changed == "missing-backup":
        (directory / implementation.BACKUP_NAME).unlink()
    else:
        (directory / "content/avatar.moc3").unlink()
    before = source_hashes(directory)
    with pytest.raises(AvatarImportError):
        admit_imported_avatar(data, result["model_path"])
    assert source_hashes(directory) == before and directory.is_dir()
    if changed == "unknown-directory":
        assert (directory / "unknown-directory").is_dir()


@pytest.mark.parametrize("invalid", ["extra-field", "duplicate-field", "bad-version", "wrong-id",
    "wrong-model", "repeated-file", "aliased-file", "traversal-file", "bad-size", "bad-hash",
    "extra-row-field", "false-pixels", "missing-model-row", "missing-backup-row"])
def test_receipt_shape_and_ownership_cannot_be_forged_into_admission(tmp_path, invalid):
    data, result, directory = complete_import(tmp_path)
    receipt_path = directory / implementation.RECEIPT_NAME
    receipt = json.loads(receipt_path.read_bytes())
    if invalid == "extra-field":
        receipt["ignored"] = True
    elif invalid == "duplicate-field":
        receipt_path.write_bytes(receipt_path.read_bytes().replace(b'"version":1', b'"version":1,"version":1'))
    elif invalid == "bad-version":
        receipt["version"] = True
    elif invalid == "wrong-id":
        receipt["import_id"] = "c" * 32
    elif invalid == "wrong-model":
        receipt["model"] = "content/another.model3.json"
    elif invalid == "repeated-file":
        receipt["files"].append(dict(receipt["files"][0]))
    elif invalid == "aliased-file":
        row = dict(receipt["files"][0])
        row["name"] = row["name"].upper()
        receipt["files"].append(row)
    elif invalid == "traversal-file":
        receipt["files"][0]["name"] = "content/../../outside"
    elif invalid == "bad-size":
        receipt["files"][0]["size"] = True
    elif invalid == "bad-hash":
        receipt["files"][0]["sha256"] = "0" * 64
    elif invalid == "extra-row-field":
        receipt["files"][0]["ignored"] = "extra"
    elif invalid == "false-pixels":
        receipt["texture_pixels"] = 5
    elif invalid == "missing-model-row":
        receipt["files"] = [row for row in receipt["files"] if row["name"] != receipt["model"]]
    else:
        receipt["files"] = [row for row in receipt["files"] if row["name"] != implementation.BACKUP_NAME]
    if invalid != "duplicate-field":
        receipt_path.write_text(json.dumps(receipt))
    before = source_hashes(directory)
    with pytest.raises(AvatarImportError):
        admit_imported_avatar(data, result["model_path"])
    assert source_hashes(directory) == before


def test_receipt_and_backup_agreement_is_required_even_for_valid_model_bytes(tmp_path):
    data, result, directory = complete_import(tmp_path)
    backup = directory / implementation.BACKUP_NAME
    backup.write_bytes(backup.read_bytes() + b"\n")
    receipt_path = directory / implementation.RECEIPT_NAME
    receipt = json.loads(receipt_path.read_bytes())
    row = next(row for row in receipt["files"] if row["name"] == implementation.BACKUP_NAME)
    row.update(size=backup.stat().st_size, sha256=hashlib.sha256(backup.read_bytes()).hexdigest())
    receipt_path.write_text(json.dumps(receipt))
    before = source_hashes(directory)
    with pytest.raises(AvatarImportError):
        admit_imported_avatar(data, result["model_path"])
    assert source_hashes(directory) == before


def test_all_import_file_pins_remain_held_until_final_admission(tmp_path, monkeypatch):
    data, result, directory = complete_import(tmp_path)
    original = implementation.validate_model
    checked = []
    def check_pins(path):
        if os.name == "nt":
            for target in (Path(path), directory / implementation.BACKUP_NAME,
                           directory / "receipt.json", directory / "content/avatar.moc3"):
                with pytest.raises(OSError):
                    target.write_bytes(b"replacement while pin should remain held")
                checked.append(target)
        return original(path)
    monkeypatch.setattr(implementation, "validate_model", check_pins)
    before = source_hashes(directory)
    assert admit_imported_avatar(data, result["model_path"]) == result
    assert os.name != "nt" or len(checked) == 4
    assert source_hashes(directory) == before


def test_managed_hardlinks_are_rejected_without_deleting_either_alias(tmp_path):
    data, result, directory = complete_import(tmp_path)
    target = directory / "content/avatar.moc3"
    outside = tmp_path / "external-moc-link"
    os.link(target, outside)
    before = target.read_bytes()
    with pytest.raises(AvatarImportError):
        admit_imported_avatar(data, result["model_path"])
    assert outside.read_bytes() == target.read_bytes() == before


def test_unknown_file_added_during_verification_is_preserved_and_fences_admission(tmp_path, monkeypatch):
    data, result, directory = complete_import(tmp_path)
    original = implementation.validate_model
    unexpected = directory / "content/late-unknown.txt"
    def add_unknown(path):
        descriptor = original(path)
        unexpected.write_bytes(b"preserve a concurrent unfamiliar file")
        return descriptor
    monkeypatch.setattr(implementation, "validate_model", add_unknown)
    with pytest.raises(AvatarImportError):
        admit_imported_avatar(data, result["model_path"])
    assert unexpected.read_bytes() == b"preserve a concurrent unfamiliar file"
    assert Path(result["model_path"]).is_file()
