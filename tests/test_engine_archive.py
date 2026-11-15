import io
import hashlib
import ctypes
import os
import stat
from types import SimpleNamespace
import zipfile

import pytest

from amika.setup.engine_archive import (EngineArchiveExtractor,
    AdmittedExtractor, ArchiveOwnership, delete_empty_owned, directory_identity,
    parse_seven_listing, verify_zip_content, zip_members)
from amika.setup.engine_store import EngineInstallError, file_record


def archive(tmp_path, files):
    output = tmp_path / "archive.zip"
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as source:
        for name, data in files:
            entry = zipfile.ZipInfo(name)
            entry.filename = name
            source.writestr(entry, data)
    return output


def test_zip_preflight_extract_and_cleanup_known_tree(tmp_path):
    source = archive(tmp_path, [("release/bin/tool.exe", b"tool"), ("release/empty/", b"")])
    destination, owner = EngineArchiveExtractor().extract(source, tmp_path / "stage")
    assert (destination / "release/bin/tool.exe").read_bytes() == b"tool"
    assert owner.retry_cleanup() and not destination.exists()
    assert source.exists()


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/escape", "x\\escape",
    "x/CON.txt", "x/trailing.", "x/trailing ", "x/ADS:secret", "x//double", "x/./dot"])
def test_zip_escape_preflight_never_writes_member(tmp_path, name):
    source = archive(tmp_path, [(name, b"unsafe")])
    with pytest.raises(EngineInstallError):
        EngineArchiveExtractor().extract(source, tmp_path / "stage")
    assert not (tmp_path / "stage").exists()
    assert source.exists()


@pytest.mark.parametrize("names", [["A/file", "a/file"], ["x", "x/y"], ["x/file", "x/file"],
                                  ["K/file", "K/file"]])
def test_zip_windows_alias_and_file_directory_collisions(tmp_path, names):
    with pytest.warns(UserWarning) if names[0] == names[1] else _nothing():
        source = archive(tmp_path, [(name, b"data") for name in names])
    with pytest.raises(EngineInstallError, match="archive_alias"):
        zip_members(source)


def _nothing():
    from contextlib import nullcontext
    return nullcontext()


def test_zip_symlink_rejected(tmp_path):
    source = tmp_path / "archive.zip"
    with zipfile.ZipFile(source, "w") as output:
        entry = zipfile.ZipInfo("link")
        entry.create_system = 3
        entry.external_attr = (stat.S_IFLNK | 0o777) << 16
        output.writestr(entry, "target")
    with pytest.raises(EngineInstallError, match="archive_member"):
        zip_members(source)


def test_cleanup_refuses_unknown_or_changed_bytes(tmp_path):
    source = archive(tmp_path, [("tool.exe", b"tool")])
    destination, owner = EngineArchiveExtractor().extract(source, tmp_path / "stage")
    (destination / "unknown").write_bytes(b"preserve")
    assert not owner.retry_cleanup()
    assert (destination / "tool.exe").read_bytes() == b"tool"
    (destination / "unknown").unlink()
    (destination / "tool.exe").write_bytes(b"edit")
    assert not owner.retry_cleanup()
    assert (destination / "tool.exe").read_bytes() == b"edit"


def test_zip_original_content_rejects_forged_file_hash_receipt(tmp_path):
    source = archive(tmp_path, [("release/tool.exe", b"tool")])
    destination, _ = EngineArchiveExtractor().extract(source, tmp_path / "stage")
    expected = {"runtime/tool.exe": file_record(destination / "release/tool.exe")}
    verify_zip_content(source, expected, prefix="runtime", unwrap=True)
    expected["runtime/tool.exe"]["sha256"] = "a" * 64
    with pytest.raises(EngineInstallError, match="archive_provenance_changed"):
        verify_zip_content(source, expected, prefix="runtime", unwrap=True)


def test_unsupported_or_unadmitted_extractor_never_runs(tmp_path):
    source = tmp_path / "archive.7z"
    source.write_bytes(b"fixture")
    with pytest.raises(EngineInstallError, match="admitted_extractor_required"):
        EngineArchiveExtractor().extract(source, tmp_path / "stage", archive_kind="7z")
    assert not (tmp_path / "stage").exists()


def test_strict_seven_listing_bounds_names_links_duplicates_and_sizes():
    header = "Path = source.7z\nType = 7z\n----------\n"
    valid = "Path = release/tool.exe\nSize = 4\nFolder = -\nAttributes = A\nEncrypted = -\n"
    assert parse_seven_listing(header + valid) == (("release/tool.exe", False, 4),)
    for changed in (valid.replace("release/tool.exe", "../escape"), valid + "Hard Link = target\n",
                    valid.replace("Size = 4", "Size = 99999999999999999999"),
                    valid.replace("Encrypted = -", "Encrypted = +"),
                    valid + "Path = duplicate\n", "incomplete"):
        with pytest.raises(EngineInstallError):
            parse_seven_listing(header + changed)


def test_zip_central_directory_is_bounded_before_decoder(tmp_path):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as output:
        output.writestr("file", b"data")
    raw = bytearray(data.getvalue())
    index = raw.rfind(b"PK\x05\x06")
    raw[index + 12:index + 16] = (33 * 1024**2).to_bytes(4, "little")
    source = tmp_path / "archive.zip"
    source.write_bytes(raw)
    with pytest.raises(EngineInstallError, match="archive_directory"):
        zip_members(source)


def test_seven_uses_only_admitted_executable_and_verifies_exact_listing_tree(tmp_path):
    tool = tmp_path / "7zr.exe"
    tool.write_bytes(b"synthetic tool")
    source = tmp_path / "source.7z"
    source.write_bytes(b"synthetic archive")
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        assert command.executable == tool
        if command.arguments[0] == "l":
            return SimpleNamespace(exit_code=0, stdout=b"Path = source.7z\n----------\n"
                b"Path = release/tool.exe\nSize = 4\nFolder = -\nAttributes = A\nEncrypted = -\n")
        (command.cwd / "release").mkdir()
        (command.cwd / "release/tool.exe").write_bytes(b"tool")
        for resource in kwargs["retained_resources"]:
            resource.close()
        return SimpleNamespace(exit_code=0, stdout=b"")

    extractor = EngineArchiveExtractor(runner=runner,
        extractor=AdmittedExtractor(tool, hashlib.sha256(tool.read_bytes()).hexdigest(), tool.stat().st_size))
    destination, owner = extractor.extract(source, tmp_path / "stage", archive_kind="7z")
    assert (destination / "release/tool.exe").read_bytes() == b"tool"
    assert len(calls) == 2 and owner.retry_cleanup()


def test_zip_expansion_bomb_is_rejected_before_extraction(tmp_path):
    source = tmp_path / "bomb.zip"
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as output:
        output.writestr("bomb", b"\0" * (2 * 1024**2))
    with pytest.raises(EngineInstallError, match="archive_member"):
        zip_members(source)


def test_empty_directory_same_handle_delete_preserves_replacement(tmp_path):
    owned = tmp_path / "owned"
    owned.mkdir()
    identity = directory_identity(owned)
    original = tmp_path / "original"
    owned.rename(original)
    owned.mkdir()
    with pytest.raises(EngineInstallError, match="cleanup_changed"):
        delete_empty_owned(owned, identity)
    assert owned.is_dir() and original.is_dir()


def test_archive_root_replacement_at_final_delete_is_preserved(tmp_path, monkeypatch):
    from amika.setup import engine_archive
    source = archive(tmp_path, [("tool.exe", b"tool")])
    root, owner = EngineArchiveExtractor().extract(source, tmp_path / "stage")
    original = engine_archive.delete_empty_owned
    saved = tmp_path / "original-stage"

    def swapped(path, identity):
        if path == root:
            root.rename(saved)
            root.mkdir()
        return original(path, identity)

    monkeypatch.setattr(engine_archive, "delete_empty_owned", swapped)
    assert not owner.retry_cleanup()
    assert root.is_dir() and saved.is_dir()


@pytest.mark.skipif(os.name != "nt", reason="Windows delete-handle ownership")
def test_failed_directory_close_is_retained_until_confirmed_cleanup(tmp_path, monkeypatch):
    from amika.setup import engine_archive
    root = tmp_path / "stage"
    root.mkdir()
    owner = ArchiveOwnership(root)
    original = engine_archive._directory_api
    fail = True

    def api_factory():
        nonlocal fail
        api = original()

        def close(handle):
            nonlocal fail
            if fail:
                fail = False
                return False
            return api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=api.CreateFileW,
            GetFileInformationByHandle=api.GetFileInformationByHandle,
            SetFileInformationByHandle=ctypes.WinDLL("kernel32", use_last_error=True).SetFileInformationByHandle,
            CloseHandle=close)

    monkeypatch.setattr(engine_archive, "_directory_api", api_factory)
    assert not owner.retry_cleanup()
    assert len(owner.pending_handles) == 1
    assert owner.retry_cleanup()
    assert not root.exists()
