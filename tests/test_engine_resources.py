"""Offline authored-resource fixtures; no optional module or service execution."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, replace
import hashlib
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import struct
import sys
import threading
from types import SimpleNamespace

import pytest

from amika.setup import engine_resources as resources
from amika.setup.engine_resources import (EngineResourceError, EngineResourceIdentity,
    export_resource, read_resource, resource_identity)


def worker(function, *args, **kwargs):
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(function, *args, **kwargs).result(timeout=10)


@pytest.fixture
def selected(tmp_path, monkeypatch):
    source = tmp_path / "source.py"
    raw = b"raise RuntimeError('an authored resource must never be imported')\n" * 2048
    source.write_bytes(raw)
    root = tmp_path / "exports"
    root.mkdir()
    monkeypatch.setattr(resources, "_resource_path", lambda identifier: source)
    identity = EngineResourceIdentity("bge-service", hashlib.sha256(raw).hexdigest(), len(raw))
    return source, raw, identity, root


def exported(selected, *, cancel=None):
    _, _, identity, root = selected
    return worker(export_resource, identity, data_root=root, target_relative="service.py", cancel=cancel)


def test_fixed_source_and_frozen_registry_paths_without_fallback(monkeypatch, tmp_path):
    monkeypatch.delattr(sys, "frozen", raising=False)
    base = Path(resources.__file__).absolute().parent.parent
    assert resources._resource_path("bge-service") == base / "memory/embedding/service.py"
    assert resources._resource_path("environment-verifier") == base / "setup/engine_verify.py"
    assert resources._resource_path("amika-license") == base.parents[1] / "LICENSE"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert resources._resource_path("bge-service") == tmp_path / "assets/managed-runtime/service.py"
    assert resources._resource_path("environment-verifier") == tmp_path / "assets/managed-runtime/engine_verify.py"
    assert resources._resource_path("amika-license") == tmp_path / "LICENSE"
    with pytest.raises(EngineResourceError, match="resource-unavailable"):
        worker(resource_identity, "bge-service")
    monkeypatch.delattr(sys, "_MEIPASS")
    with pytest.raises(EngineResourceError, match="resource-unavailable"):
        worker(resource_identity, "bge-service")


@pytest.mark.parametrize("identifier", ["service", "../service.py", "https://example.invalid/code.py",
    "bge-service.py", "environment-verifier.py", "BGE-SERVICE", "", None, ["bge-service"]])
def test_unregistered_identifiers_fail_before_path_resolution(monkeypatch, identifier):
    monkeypatch.setattr(resources, "_resource_path", lambda _: pytest.fail("Unknown ID reached disk"))
    with pytest.raises(EngineResourceError, match="resource-identity"):
        worker(resource_identity, identifier)


@pytest.mark.parametrize("field,value", [("id", "arbitrary-code"), ("sha256", "A" * 64),
    ("sha256", "unknown"), ("size_bytes", True), ("size_bytes", 0),
    ("size_bytes", resources.MAX_RESOURCE_BYTES + 1)])
def test_invalid_expected_identity_fails_before_disk(selected, monkeypatch, field, value):
    monkeypatch.setattr(resources, "_open", lambda *a, **k: pytest.fail("Invalid identity reached disk"))
    with pytest.raises(EngineResourceError, match="resource-identity"):
        worker(read_resource, replace(selected[2], **{field: value}))


def test_exact_bound_bytes_are_immutable_and_never_imported(selected, monkeypatch):
    import builtins

    original = builtins.__import__
    blocked = ("torch", "transformers", "tokenizers", "huggingface_hub",
               "amika.memory.embedding.service", "amika.setup.engine_verify")

    def no_optional(name, *args, **kwargs):
        if name.startswith(blocked):
            pytest.fail("Resource bytes were imported")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", no_optional)
    _, raw, expected, _ = selected
    identity = worker(resource_identity, expected.id)
    assert identity == expected and worker(read_resource, identity) == raw
    with pytest.raises(FrozenInstanceError):
        identity.sha256 = "0" * 64
    assert not resources._owners


@pytest.mark.parametrize("mutation", ["size", "digest", "source-bytes", "other-fixed-id"])
def test_stale_expected_bytes_cannot_export(selected, mutation):
    source, raw, identity, root = selected
    if mutation == "size":
        identity = replace(identity, size_bytes=identity.size_bytes + 1)
    elif mutation == "digest":
        identity = replace(identity, sha256="0" * 64)
    elif mutation == "source-bytes":
        source.write_bytes(raw.replace(b"raise", b"print", 1))
    else:
        # The private resolver remains fixed per ID even when the caller has a
        # perfectly valid digest for some other resource's bytes.
        identity = replace(identity, id="environment-verifier", sha256="0" * 64)
    with pytest.raises(EngineResourceError, match="resource-changed"):
        worker(export_resource, identity, data_root=root, target_relative="service.py")
    assert not list(root.iterdir()) and not resources._owners


@pytest.mark.parametrize("relative", ["../service.py", "a/../../service.py", "/service.py",
    "C:/service.py", "C:service.py", "a\\service.py", "a//service.py", "./service.py",
    "service.py.", "service.py ", "CON.py", "nul", "COM1.py", "LPT\u00b2.txt", "a:stream",
    "a?b", "\x00name", "\uff0e\uff0e/service.py", "\uff23\uff2f\uff2e.py", "a/", "", "\ud800.py"])
def test_windows_target_aliases_and_traversal_fail_before_read(selected, monkeypatch, relative):
    monkeypatch.setattr(resources, "read_resource", lambda *a, **k: pytest.fail("Unsafe target read"))
    with pytest.raises(EngineResourceError, match="resource-path"):
        worker(export_resource, selected[2], data_root=selected[3], target_relative=relative)


def test_explicit_root_and_existing_parents_required(selected):
    identity, root = selected[2:]
    with pytest.raises(EngineResourceError, match="resource-path"):
        worker(export_resource, identity, data_root=Path("relative"), target_relative="service.py")
    with pytest.raises(EngineResourceError):
        worker(export_resource, identity, data_root=root, target_relative="missing/service.py")
    assert not list(root.iterdir()) and not resources._owners


@pytest.mark.parametrize("root", [None, 123, "", "C:relative", "C:/bad./root", "C:/CON/root",
                                 "C:/folder/./root", "C:/folder/../root"])
def test_invalid_explicit_roots_fail_before_source_read(selected, monkeypatch, root):
    monkeypatch.setattr(resources, "read_resource", lambda *a, **k: pytest.fail("Unsafe root reached read"))
    with pytest.raises(EngineResourceError, match="resource-path"):
        worker(export_resource, selected[2], data_root=root, target_relative="service.py")


def test_exclusive_fresh_export_retains_bytes_then_cleans_exact_target(selected):
    result = exported(selected)
    try:
        assert result.path.read_bytes() == selected[1]
        assert result.identity == selected[2] and result.owner.cleanup_pending
        assert resources._owners[id(result.owner)] is result.owner
        worker(result.assert_identity)
        with pytest.raises(EngineResourceError, match="resource-target-unavailable"):
            exported(selected)
        with pytest.raises(FrozenInstanceError):
            result.path = selected[0]
    finally:
        worker(result.owner.close)
    assert not result.path.exists() and not result.owner.cleanup_pending
    assert not resources._owners


def test_existing_unknown_target_bytes_survive(selected):
    target = selected[3] / "service.py"
    target.write_bytes(b"unrelated")
    with pytest.raises(EngineResourceError, match="resource-target-unavailable"):
        exported(selected)
    assert target.read_bytes() == b"unrelated" and not resources._owners


def test_cancel_before_read_or_creation_has_no_io(selected, monkeypatch):
    monkeypatch.setattr(resources, "_open", lambda *a, **k: pytest.fail("Cancelled I/O opened"))
    with pytest.raises(EngineResourceError, match="resource-cancelled"):
        exported(selected, cancel=lambda: True)
    assert not list(selected[3].iterdir())


@pytest.mark.parametrize("size", [0, resources.MAX_RESOURCE_BYTES + 1])
def test_bounded_empty_and_oversize_resources_are_unavailable(selected, size):
    selected[0].write_bytes(b"x" * size)
    with pytest.raises(EngineResourceError, match="resource-limit"):
        worker(resource_identity, "bge-service")
    assert not resources._owners


def test_hardlinked_source_is_rejected_without_executing(selected):
    alias = selected[0].with_name("linked-source.py")
    os.link(selected[0], alias)
    try:
        with pytest.raises(EngineResourceError, match="resource-path"):
            worker(resource_identity, "bge-service")
    finally:
        alias.unlink()
    assert not resources._owners


def test_both_registered_resources_rebind_distinct_source_and_frozen_bytes(tmp_path, monkeypatch):
    source_root = tmp_path / "source" / "amika"
    monkeypatch.setattr(resources, "__file__", str(source_root / "setup/engine_resources.py"))
    monkeypatch.delattr(sys, "frozen", raising=False)
    fixtures = (("bge-service", "memory/embedding/service.py", "service.py", b"inert service"),
                ("environment-verifier", "setup/engine_verify.py", "engine_verify.py", b"inert verifier"))
    identities = {}
    for identifier, source, _, raw in fixtures:
        path = source_root / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
        identities[identifier] = worker(resource_identity, identifier)
        assert worker(read_resource, identities[identifier]) == raw
    frozen_root = tmp_path / "frozen"
    runtime = frozen_root / "assets/managed-runtime"
    runtime.mkdir(parents=True)
    for _, _, filename, raw in fixtures:
        (runtime / filename).write_bytes(raw)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(frozen_root), raising=False)
    for identifier, _, filename, raw in fixtures:
        assert worker(resource_identity, identifier) == identities[identifier]
        assert worker(read_resource, identities[identifier]) == raw
        result = worker(export_resource, identities[identifier], data_root=tmp_path,
                        target_relative=filename)
        try:
            assert result.path.read_bytes() == raw
            worker(result.assert_identity)
        finally:
            worker(result.owner.close)
    forged = replace(identities["bge-service"], id="environment-verifier")
    with pytest.raises(EngineResourceError, match="resource-changed"):
        worker(read_resource, forged)


def native_api(api, **overrides):
    names = ("CreateFileW", "GetFileInformationByHandle", "GetFinalPathNameByHandleW", "ReadFile",
             "WriteFile", "FlushFileBuffers", "SetFilePointerEx", "SetFileInformationByHandle", "CloseHandle")
    return SimpleNamespace(**{name: overrides.get(name, getattr(api, name)) for name in names})


def junction_buffer(target):
    substitute = ("\\??\\" + str(target)).encode("utf-16-le")
    display = str(target).encode("utf-16-le")
    paths = substitute + b"\0\0" + display + b"\0\0"
    return struct.pack("<IHHHHHH", 0xA0000003, len(paths) + 8, 0,
                       0, len(substitute), len(substitute) + 2, len(display)) + paths


def set_junction(path, target):
    api = resources._resource_api()
    api.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID]
    api.DeviceIoControl.restype = wintypes.BOOL
    handle = api.CreateFileW(str(path), 0x40000000, 0x3, None, 3, 0x02200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        return False
    try:
        raw = junction_buffer(target)
        buffer, count = ctypes.create_string_buffer(raw), wintypes.DWORD()
        return bool(api.DeviceIoControl(handle, 0x900A4, buffer, len(raw), None, 0,
                                        ctypes.byref(count), None))
    finally:
        assert api.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="Native Windows reparse admission")
@pytest.mark.parametrize("kind", ["source-ancestor", "target-ancestor"])
def test_native_junction_ancestry_is_rejected_without_touching_destination(selected, monkeypatch, kind):
    link = selected[0].parent / "junction"
    link.mkdir()
    assert set_junction(link, selected[0].parent if kind == "source-ancestor" else selected[3])
    try:
        if kind == "source-ancestor":
            monkeypatch.setattr(resources, "_resource_path", lambda _: link / selected[0].name)
            with pytest.raises(EngineResourceError, match="resource-path"):
                worker(resource_identity, "bge-service")
        else:
            with pytest.raises(EngineResourceError, match="resource-path"):
                worker(export_resource, selected[2], data_root=link, target_relative="service.py")
        assert selected[0].read_bytes() == selected[1] and not list(selected[3].iterdir())
    finally:
        link.rmdir()
    assert not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows path aliases")
def test_native_short_aliases_and_device_roots_fail_before_export(selected, monkeypatch):
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.GetShortPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    api.GetShortPathNameW.restype = wintypes.DWORD
    short = ctypes.create_unicode_buffer(4097)
    assert 0 < api.GetShortPathNameW(str(selected[0]), short, len(short)) < len(short)
    if short.value.casefold() != str(selected[0]).casefold():
        monkeypatch.setattr(resources, "_resource_path", lambda _: Path(short.value))
        with pytest.raises(EngineResourceError, match="resource-path"):
            worker(resource_identity, "bge-service")
    with pytest.raises(EngineResourceError, match="resource-path"):
        worker(export_resource, selected[2], data_root="\\\\?\\" + str(selected[3]),
               target_relative="service.py")
    assert not list(selected[3].iterdir()) and not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows ancestry protection")
def test_live_native_pins_reject_in_place_junction_conversion(selected):
    destination = selected[3] / "unrelated"
    destination.mkdir()
    source = worker(resources._open, selected[0])
    try:
        assert not set_junction(selected[0].parent, destination)
    finally:
        worker(source.close)
    result = exported(selected)
    try:
        assert not set_junction(selected[3], destination)
        worker(result.assert_identity)
    finally:
        worker(result.owner.close)
    assert not result.path.exists() and not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows close ownership")
@pytest.mark.parametrize("failed", ["source", "directory"])
def test_native_source_close_failures_retain_exact_handles_and_never_replay_close(
        selected, monkeypatch, failed):
    api = resources._resource_api()
    allow = threading.Event()
    denied, closed = set(), []

    def create(path, *args):
        handle = api.CreateFileW(path, *args)
        if path == str(selected[0] if failed == "source" else selected[0].parent):
            denied.add(handle)
        return handle

    def close(handle):
        if handle in denied and not allow.is_set():
            return False
        assert handle not in closed, "Already-closed native handle was replayed"
        succeeded = api.CloseHandle(handle)
        if succeeded:
            closed.append(handle)
        return succeeded

    monkeypatch.setattr(resources, "_resource_api", lambda: native_api(api, CreateFileW=create, CloseHandle=close))
    with pytest.raises(EngineResourceError, match="resource-cleanup") as caught:
        worker(read_resource, selected[2])
    owner, = caught.value.retained_owners
    assert owner.cleanup_pending and owner.pins
    assert (owner.handle is not None) == (failed == "source")
    assert resources._owners[id(owner)] is owner and not worker(owner.retry_cleanup)
    allow.set()
    assert worker(owner.retry_cleanup) and not owner.cleanup_pending
    final_closes = list(closed)
    assert worker(owner.retry_cleanup) and closed == final_closes
    assert selected[0].read_bytes() == selected[1] and not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows cancellation ownership")
@pytest.mark.parametrize("partial,blocked", [(False, False), (True, False), (False, True)])
def test_native_partial_or_cancelled_export_retains_provable_partial_cleanup(
        selected, monkeypatch, partial, blocked):
    api = resources._resource_api()
    cancelled, allow = threading.Event(), threading.Event()
    target = selected[3] / "service.py"

    def write(handle, buffer, size, count, overlapped):
        succeeded = api.WriteFile(handle, buffer, size // 2 if partial else size, count, overlapped)
        cancelled.set()
        return False if partial else succeeded

    def close(handle):
        if blocked and cancelled.is_set() and not allow.is_set():
            return False
        return api.CloseHandle(handle)

    monkeypatch.setattr(resources, "_resource_api", lambda: native_api(api, WriteFile=write, CloseHandle=close))
    with pytest.raises(EngineResourceError, match="resource-cleanup" if blocked else
                       "resource-write" if partial else "resource-cancelled") as caught:
        exported(selected, cancel=cancelled)
    if blocked:
        owner, = caught.value.retained_owners
        assert owner.cleanup_pending and owner.node is not None and owner.handle is not None
        assert target.read_bytes() == selected[1][:resources.CHUNK_BYTES]
        assert not worker(owner.retry_cleanup)
        allow.set()
        assert worker(owner.retry_cleanup)
    assert not target.exists() and not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows source read ownership")
def test_native_cancelled_resource_read_closes_without_export(selected, monkeypatch):
    api = resources._resource_api()
    cancelled = threading.Event()

    def read(*args):
        succeeded = api.ReadFile(*args)
        cancelled.set()
        return succeeded

    monkeypatch.setattr(resources, "_resource_api", lambda: native_api(api, ReadFile=read))
    with pytest.raises(EngineResourceError, match="resource-cancelled"):
        exported(selected, cancel=cancelled)
    assert not list(selected[3].iterdir()) and not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows cleanup close ownership")
@pytest.mark.parametrize("failed", ["execution", "deletion", "directory"])
def test_native_export_cleanup_close_failure_retains_phase_and_never_replays_deletion(
        selected, monkeypatch, failed):
    api = resources._resource_api()
    allow, armed = threading.Event(), threading.Event()
    executions, deletions, directories, closed = set(), set(), set(), []
    disposition_calls = []

    def create(path, access, *args):
        handle = api.CreateFileW(path, access, *args)
        if path == str(selected[3] / "service.py"):
            (deletions if access == 0x80000000 | 0x10000 else executions).add(handle)
        if path == str(selected[3]):
            directories.add(handle)
        # Windows may reuse the just-closed execution handle value for cleanup.
        if handle in closed:
            closed.remove(handle)
        return handle

    def close(handle):
        denied = executions if failed == "execution" else deletions if failed == "deletion" else directories
        if armed.is_set() and handle in denied and not allow.is_set():
            return False
        assert handle not in closed, "Already-closed native handle was replayed"
        succeeded = api.CloseHandle(handle)
        if succeeded:
            closed.append(handle)
        return succeeded

    def dispose(handle, *args):
        disposition_calls.append(handle)
        return api.SetFileInformationByHandle(handle, *args)

    monkeypatch.setattr(resources, "_resource_api", lambda: native_api(api, CreateFileW=create,
                         CloseHandle=close, SetFileInformationByHandle=dispose))
    result = exported(selected)
    armed.set()
    with pytest.raises(EngineResourceError, match="resource-cleanup") as caught:
        worker(result.owner.close)
    assert caught.value.retained_owners == (result.owner,)
    assert result.owner.cleanup_pending and not worker(result.owner.retry_cleanup)
    assert result.owner.delete_pending == (failed != "execution")
    assert len(disposition_calls) == (0 if failed == "execution" else 1)
    allow.set()
    assert worker(result.owner.retry_cleanup)
    assert len(disposition_calls) == 1 and not result.path.exists()
    final_closes = list(closed)
    assert worker(result.owner.retry_cleanup) and closed == final_closes
    assert not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows cleanup admission")
def test_native_failed_disposition_retains_cleanup_handle_and_rejects_further_execution(
        selected, monkeypatch):
    api = resources._resource_api()
    allow = threading.Event()

    def dispose(*args):
        return api.SetFileInformationByHandle(*args) if allow.is_set() else False

    monkeypatch.setattr(resources, "_resource_api", lambda: native_api(api, SetFileInformationByHandle=dispose))
    result = exported(selected)
    assert not worker(result.owner.retry_cleanup)
    assert result.owner.handle is not None and result.owner.cleanup_mode
    assert result.owner.cleanup_pending and not result.owner.delete_pending
    with pytest.raises(EngineResourceError, match="resource-unavailable"):
        worker(result.assert_identity)
    allow.set()
    assert worker(result.owner.retry_cleanup) and not result.path.exists()
    assert not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows pathname substitution")
@pytest.mark.parametrize("same_bytes", [False, True])
def test_native_cleanup_transition_preserves_replaced_node_even_with_identical_bytes(
        selected, monkeypatch, same_bytes):
    api = resources._resource_api()
    target = selected[3] / "service.py"
    moved = selected[3] / "actual-owned.py"
    unknown = selected[1] if same_bytes else b"unrelated replacement"
    execution = set()
    armed = threading.Event()
    replaced = threading.Event()

    def create(path, access, *args):
        handle = api.CreateFileW(path, access, *args)
        if path == str(target) and access == 0x80000000 | 0x40000000:
            execution.add(handle)
        return handle

    def close(handle):
        succeeded = api.CloseHandle(handle)
        if succeeded and handle in execution and armed.is_set() and not replaced.is_set():
            target.rename(moved)
            target.write_bytes(unknown)
            replaced.set()
        return succeeded

    monkeypatch.setattr(resources, "_resource_api", lambda: native_api(api, CreateFileW=create, CloseHandle=close))
    result = exported(selected)
    armed.set()
    assert not worker(result.owner.retry_cleanup) and result.owner.cleanup_pending
    assert target.read_bytes() == unknown and moved.read_bytes() == selected[1]
    assert not worker(result.owner.retry_cleanup) and target.read_bytes() == unknown
    with pytest.raises(EngineResourceError, match="resource-unavailable"):
        worker(result.assert_identity)
    preserved = target.with_name("preserved-unknown.py")
    target.rename(preserved)
    moved.rename(target)
    assert worker(result.owner.retry_cleanup) and not target.exists()
    assert preserved.read_bytes() == unknown and not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows hardlink mutation")
def test_native_hardlink_after_export_blocks_admission_and_cleanup(selected):
    result = exported(selected)
    alias = result.path.with_name("unknown-link.py")
    try:
        try:
            os.link(result.path, alias)
        except OSError:
            # A denied link creation is also safe, but this host's NTFS normally
            # permits it; no release claim depends on this outcome.
            return
        with pytest.raises(EngineResourceError, match="resource-path"):
            worker(result.assert_identity)
        assert not worker(result.owner.retry_cleanup)
        assert result.path.read_bytes() == selected[1] and alias.read_bytes() == selected[1]
    finally:
        if alias.exists():
            alias.unlink()
        worker(result.owner.close)
    assert not result.path.exists() and not resources._owners


@pytest.mark.parametrize("kind", ["source", "target-ancestor"])
def test_symlink_source_or_target_ancestor_is_rejected(selected, monkeypatch, kind):
    link = selected[0].parent / ("source-link.py" if kind == "source" else "root-link")
    try:
        os.symlink(selected[0] if kind == "source" else selected[3], link,
                   target_is_directory=kind != "source")
    except OSError:
        pytest.skip("Windows symlink privilege is unavailable")
    try:
        if kind == "source":
            monkeypatch.setattr(resources, "_resource_path", lambda _: link)
            with pytest.raises(EngineResourceError, match="resource-path"):
                worker(resource_identity, "bge-service")
        else:
            with pytest.raises(EngineResourceError, match="resource-path"):
                worker(export_resource, selected[2], data_root=link, target_relative="service.py")
        assert not list(selected[3].iterdir()) and selected[0].read_bytes() == selected[1]
    finally:
        link.rmdir() if kind != "source" else link.unlink()
    assert not resources._owners


@pytest.mark.skipif(os.name != "nt", reason="Native Windows sharing and cleanup")
def test_native_export_is_readable_by_host_python_child(selected):
    result = exported(selected)
    try:
        code = "from pathlib import Path; import sys; print(len(Path(sys.argv[1]).read_bytes()))"
        child = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(result.path)],
                               capture_output=True, text=True, timeout=10, check=False)
        assert child.returncode == 0, child.stderr
        assert child.stdout.strip() == str(len(selected[1]))
        worker(result.assert_identity)
    finally:
        worker(result.owner.close)


def test_headless_host_cli_allows_main_thread_resource_read_without_importing_qt():
    source_root = Path(resources.__file__).absolute().parents[2]
    code = ("import sys; sys.path.insert(0, sys.argv[1]); "
            "from amika.setup.engine_resources import resource_identity; "
            "print(resource_identity('bge-service').id); "
            "print('PySide6.QtCore' in sys.modules); "
            "print('amika.memory.embedding.service' in sys.modules)")
    child = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(source_root)],
                           capture_output=True, text=True, timeout=10, check=False)
    assert child.returncode == 0, child.stderr
    assert child.stdout.splitlines() == ["bge-service", "False", "False"]


@pytest.mark.skipif(os.name != "nt", reason="Native Windows sharing and cleanup")
def test_native_source_and_export_block_write_delete_and_parent_replacement(selected):
    owner = worker(resources._open, selected[0])
    try:
        with pytest.raises(OSError):
            selected[0].write_bytes(b"unrelated")
        with pytest.raises(OSError):
            selected[0].rename(selected[0].with_name("moved.py"))
    finally:
        worker(owner.close)
    result = exported(selected)
    try:
        with pytest.raises(OSError):
            result.path.write_bytes(b"unrelated")
        with pytest.raises(OSError):
            result.path.rename(result.path.with_name("moved.py"))
        with pytest.raises(OSError):
            selected[3].rename(selected[3].with_name("moved-root"))
        unknown = selected[3] / "unknown.txt"
        unknown.write_bytes(b"preserve")
        unknown.rename(selected[3] / "renamed.txt")
        worker(result.assert_identity)
    finally:
        worker(result.owner.close)
    assert (selected[3] / "renamed.txt").read_bytes() == b"preserve"


def test_qt_guard_rejects_actual_gui_thread_and_permits_worker(selected):
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication.instance() or QCoreApplication([])
    assert app is not None
    with pytest.raises(EngineResourceError, match="resource-gui-thread"):
        resource_identity("bge-service")
    assert worker(resource_identity, "bge-service") == selected[2]
