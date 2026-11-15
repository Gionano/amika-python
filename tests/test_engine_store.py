from dataclasses import replace
import ctypes
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from amika.core.files import StorageError
from amika.setup.engine_manifest import make_manifest
from amika.setup.engine_store import (EngineInstallError, EngineInstallStore,
    delete_owned, file_record, read_json, safe_relative, validate_tree_record)
from test_engine_install import fixture, seven_fixture


@pytest.mark.parametrize("path", ["../escape", "C:/escape", "folder\\escape", "x/CON.txt", "x/LPT¹",
    "x/a.", "x/a ", "x/ADS:data", "x//double", "/root", "x/./dot"])
def test_windows_safe_paths_are_strict(path):
    with pytest.raises(EngineInstallError, match="unsafe_path"):
        safe_relative(path)


def test_root_requires_explicit_absolute_contained_path(tmp_path):
    with pytest.raises(EngineInstallError):
        EngineInstallStore("relative")
    with pytest.raises(EngineInstallError):
        EngineInstallStore(tmp_path / ".." / "escape")


def test_exact_admission_rejects_same_size_content_tamper(tmp_path):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    runtime = installed.root / "runtime/sdcpp/vulkan/bin/sd-cli.exe"
    runtime.write_bytes(b"x" * runtime.stat().st_size)
    with pytest.raises(EngineInstallError, match="installation_changed"):
        store.inspect(plan)


def test_forged_receipt_hash_cannot_admit_changed_executable(tmp_path):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    name = "runtime/sdcpp/vulkan/bin/sd-cli.exe"
    (installed.root / name).write_bytes(b"malicious executable")
    receipt = read_json(store.plan_path(plan) / "receipt.json")
    receipt["tree"]["files"][name] = file_record(installed.root / name)
    store.write_json(store.plan_path(plan) / "receipt.json", receipt, replace=True)
    with pytest.raises(EngineInstallError, match="archive_provenance_changed"):
        store.inspect(plan)


def test_raw_file_and_forged_receipt_remain_bound_to_original_digest(tmp_path):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    name = "models/vae.bin"
    (installed.root / name).write_bytes(b"malicious model")
    receipt = read_json(store.plan_path(plan) / "receipt.json")
    receipt["tree"]["files"][name] = file_record(installed.root / name)
    store.write_json(store.plan_path(plan) / "receipt.json", receipt, replace=True)
    with pytest.raises(EngineInstallError, match="archive_provenance_changed"):
        store.inspect(plan)


def test_original_cache_tamper_invalidates_receipt(tmp_path):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    installer.install(plan, acceptance, download_consent=True)
    runtime = plan.components[0]
    cache = store.path(f"downloads/{runtime.sha256}.blob")
    cache.write_bytes(b"x" * cache.stat().st_size)
    with pytest.raises(EngineInstallError, match="download_changed"):
        store.inspect(plan)


def test_runtime_lease_blocks_install_and_pins_exact_files(tmp_path):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    with store.admit(plan) as admitted:
        assert admitted == installed
        with pytest.raises(StorageError, match="Another writer"):
            installer.install(plan, acceptance, download_consent=True)
        if os.name == "nt":
            path = admitted.root / "models/vae.bin"
            with pytest.raises(OSError):
                path.write_bytes(b"malicious model")
            with pytest.raises(OSError):
                path.unlink()
    assert store.inspect(plan) == installed


def test_empty_extra_directory_rejects_complete_receipt(tmp_path):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    (installed.root / "unknown-empty").mkdir()
    with pytest.raises(EngineInstallError, match="installation_changed"):
        store.inspect(plan)
    assert (installed.root / "unknown-empty").is_dir()


def test_catalog_added_required_component_rejects_old_selection(tmp_path):
    plan, manifest, store, installer, acceptance, _ = fixture(tmp_path)
    installer.install(plan, acceptance, download_consent=True)
    component = replace(plan.components[-1], id="new-dependency", role="runtime_library",
                        destination="runtime/new-dependency.bin")
    updated = make_manifest((*manifest.components, component))
    with pytest.raises(EngineInstallError, match="catalog_changed"):
        store.selected_plan("sdcpp", manifest=updated)
    assert store.selected_plan("sdcpp", manifest=manifest) == plan


def test_unknown_selection_record_is_not_replaced_on_reuse(tmp_path):
    plan, _, store, installer, acceptance, _ = fixture(tmp_path)
    installer.install(plan, acceptance, download_consent=True)
    pointer = store.path("selected-sdcpp.json")
    pointer.write_bytes(b"preserve unknown selection")
    with pytest.raises(EngineInstallError, match="invalid_receipt"):
        installer.install(plan, acceptance, download_consent=True)
    assert pointer.read_bytes() == b"preserve unknown selection"


def test_exact_delete_rejects_unknown_bytes_without_deleting(tmp_path):
    path = tmp_path / "owned"
    path.write_bytes(b"owned")
    expected = file_record(path)
    path.write_bytes(b"other")
    with pytest.raises(EngineInstallError, match="cleanup_changed"):
        delete_owned(path, expected)
    assert path.read_bytes() == b"other"
    path.write_bytes(b"owned")
    delete_owned(path, expected)
    assert not path.exists()


def test_reset_post_hash_swap_preserves_unknown_partial_and_metadata(tmp_path, monkeypatch):
    from amika.setup import engine_download
    from test_engine_download import component, Transport
    data = b"abcdefgh"
    store = EngineInstallStore(tmp_path)
    downloader = engine_download.EngineDownloader(store, Transport())
    _, partial, metadata = downloader._paths(component(data))
    store.write_json(metadata, {"version": 1, "source": {"url": component(data).url,
        "sha256": component(data).sha256, "size_bytes": 8}, "length": 4,
        "sha256": hashlib.sha256(data[:4]).hexdigest(), "etag": None})
    partial.write_bytes(data[:4])
    original = engine_download.file_record

    def swapped(path, **kwargs):
        result = original(path, **kwargs)
        if path == partial:
            partial.write_bytes(b"evil")
            metadata.write_bytes(b"unknown metadata")
        return result

    monkeypatch.setattr(engine_download, "file_record", swapped)
    with pytest.raises(EngineInstallError, match="cleanup_changed"):
        downloader.reset_partial(component(data))
    assert partial.read_bytes() == b"evil" and metadata.read_bytes() == b"unknown metadata"


def test_receipt_alias_missing_parent_and_special_hash_rejected():
    record = {"size_bytes": 1, "sha256": "a" * 64}
    for tree in ({"files": {"x/file": record}, "directories": []},
                 {"files": {"A": record, "a": record}, "directories": []},
                 {"files": {"file": dict(record, size_bytes=True)}, "directories": []},
                 {"files": {"file": dict(record, sha256="invalid")}, "directories": []}):
        with pytest.raises(EngineInstallError):
            validate_tree_record(tree)


def test_torn_known_json_update_reconciles_without_unknown_overwrite(tmp_path):
    from amika.setup.engine_store import json_bytes
    store = EngineInstallStore(tmp_path)
    path = store.path("test.json")
    before, after = {"v": 1}, {"v": 22}
    store.write_json(path, before)
    store.write_json(path.with_name(path.name + ".transaction"),
                     {"version": 1, "before": before, "after": after})
    path.write_bytes(json_bytes(after)[:3])
    assert read_json(path) == after
    store.write_json(path, {"v": 3}, replace=True, expected=after)
    assert read_json(path) == {"v": 3}
    assert not path.with_name(path.name + ".transaction").exists()


def test_expected_json_update_rejects_different_valid_object(tmp_path):
    store = EngineInstallStore(tmp_path)
    path = store.path("test.json")
    store.write_json(path, {"v": "unknown"})
    with pytest.raises(EngineInstallError, match="metadata_changed"):
        store.write_json(path, {"v": 2}, replace=True, expected={"v": 1})
    assert read_json(path) == {"v": "unknown"}


def test_unknown_bytes_with_update_intent_are_preserved(tmp_path):
    store = EngineInstallStore(tmp_path)
    path = store.path("test.json")
    store.write_json(path, {"v": 1})
    store.write_json(path.with_name(path.name + ".transaction"),
                     {"version": 1, "before": {"v": 1}, "after": {"v": 2}})
    path.write_bytes(b"unknown metadata")
    with pytest.raises(EngineInstallError, match="metadata_changed"):
        store.finish_json(path)
    assert path.read_bytes() == b"unknown metadata"


def test_seven_receipt_and_file_recomputed_tamper_is_rejected(tmp_path):
    plan, _, store, installer, acceptance, _, runner = seven_fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    name = "runtime/sdcpp/vulkan/bin/sd-cli.exe"
    (installed.root / name).write_bytes(b"x" * (installed.root / name).stat().st_size)
    receipt = read_json(store.plan_path(plan) / "receipt.json")
    receipt["tree"]["files"][name] = file_record(installed.root / name)
    store.write_json(store.plan_path(plan) / "receipt.json", receipt, replace=True)
    before = len(runner.calls)
    with pytest.raises(EngineInstallError, match="archive_provenance_changed"):
        store.inspect(plan)
    assert len(runner.calls) == before + 2
    assert not store.path("proof.lock").exists()


def test_seven_source_bound_empty_directories_reject_forged_extra_directory(tmp_path):
    plan, _, store, installer, acceptance, _, _ = seven_fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    name = "runtime/sdcpp/vulkan/forged-empty"
    (installed.root / name).mkdir()
    receipt = read_json(store.plan_path(plan) / "receipt.json")
    receipt["tree"]["directories"] = sorted((*receipt["tree"]["directories"], name))
    store.write_json(store.plan_path(plan) / "receipt.json", receipt, replace=True)
    with pytest.raises(EngineInstallError, match="archive_provenance_changed"):
        store.inspect(plan)
    assert (installed.root / name).is_dir()


def test_seven_extractor_cache_cannot_be_forged_by_receipt(tmp_path):
    plan, _, store, installer, acceptance, _, runner = seven_fixture(tmp_path)
    installer.install(plan, acceptance, download_consent=True)
    tool = plan.components[-1]
    store.path(f"downloads/{tool.sha256}.blob").write_bytes(b"x" * tool.size_bytes)
    before = len(runner.calls)
    with pytest.raises(EngineInstallError, match="extractor_changed"):
        store.inspect(plan)
    assert len(runner.calls) == before


def test_seven_unknown_proof_byte_preserves_fence_until_exact_cleanup(tmp_path, monkeypatch):
    from amika.setup import engine_archive
    from amika.core.files import StorageError
    plan, _, store, installer, acceptance, _, runner = seven_fixture(tmp_path)
    installed = installer.install(plan, acceptance, download_consent=True)
    original = engine_archive.scan_tree
    count = 0
    unknown = None

    def injected(root, **kwargs):
        nonlocal count, unknown
        result = original(root, **kwargs)
        if "proofs" in root.parts:
            count += 1
            if count == 3:
                unknown = root / "unknown.bin"
                unknown.write_bytes(b"preserve")
        return result

    monkeypatch.setattr(engine_archive, "scan_tree", injected)
    with pytest.raises(EngineInstallError, match="proof_cleanup") as caught:
        store.inspect(plan)
    owner = caught.value.retained_owners[0]
    assert unknown.read_bytes() == b"preserve" and not owner.retry_cleanup()
    with pytest.raises(StorageError, match="Another writer"):
        EngineInstallStore(tmp_path).inspect(plan)
    unknown.unlink()
    assert owner.retry_cleanup()
    monkeypatch.setattr(engine_archive, "scan_tree", original)
    assert store.inspect(plan) == installed


@pytest.fixture
def stopped_pid(tmp_path):
    env = dict(os.environ, TEMP=str(tmp_path), TMP=str(tmp_path))
    with subprocess.Popen([sys.executable, "-c", "pass"], cwd=Path(__file__).parents[1], env=env) as process:
        assert process.wait(5) == 0
        yield process.pid


def lock_record(pid, **kwargs):
    return json.dumps(dict(format=1, pid=pid, token="a" * 32, **kwargs)).encode()


def test_explicit_recovery_repairs_stopped_owner_locks_without_touching_inert_bytes(tmp_path, stopped_pid):
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    for name in ("install.lock", "proof.lock", "install.lock.recovery", "proof.lock.recovery"):
        store.path(name).write_bytes(lock_record(stopped_pid))
    inert = store.path("proofs/inert/unknown.bin")
    inert.parent.mkdir(parents=True)
    inert.write_bytes(b"preserve inert proof")
    staging = store.path("staging/inert/unknown.bin")
    staging.parent.mkdir(parents=True)
    staging.write_bytes(b"preserve inert staging")
    assert store.recover_locks() is None
    assert inert.read_bytes() == b"preserve inert proof"
    assert staging.read_bytes() == b"preserve inert staging"
    assert not store.path("recovery.guard").exists()
    with store.locked():
        assert store.path("install.lock").exists()
    assert not store.path("install.lock").exists()


@pytest.mark.parametrize("name", ["install.lock", "proof.lock", "install.lock.recovery", "proof.lock.recovery"])
def test_live_recovery_owner_is_preserved(tmp_path, name):
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    path = store.path(name)
    path.write_bytes(lock_record(os.getpid()))
    with pytest.raises(StorageError, match="Another writer"):
        store.recover_locks()
    assert path.read_bytes() == lock_record(os.getpid())
    assert not store.path("recovery.guard").exists()


@pytest.mark.parametrize("raw", [
    b'{"format":true,"pid":1,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
    b'{"format":1,"pid":true,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
    b'{"format":1,"pid":-1,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
    b'{"format":1,"pid":0,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
    b'{"format":1,"pid":4294967296,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
    b'{"format":1,"pid":1,"token":"zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"}',
    b'{"format":1,"pid":1,"token":"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}',
    b'{"format":1,"pid":1,"pid":2,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
    b'{"format":1,"pid":NaN,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}',
    b'{"format":1,"pid":1,"token":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"} trailing',
    b"a" * 32, b"x" * 1025,
])
def test_malformed_recovery_metadata_is_never_deleted_or_dead_probed(tmp_path, monkeypatch, raw):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    marker = store.path("proof.lock.recovery")
    marker.write_bytes(raw)
    monkeypatch.setattr(engine_store, "_process_is_dead", lambda _: pytest.fail("Malformed owner probed"))
    with pytest.raises(StorageError, match="cannot be verified"):
        store.recover_locks()
    assert marker.read_bytes() == raw


@pytest.mark.parametrize("name", ["proof.lock.recovery", "install.lock.recovery"])
def test_orphan_recovery_marker_fences_normal_operations(tmp_path, name):
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    store.path(name).write_bytes(b"unknown marker")
    with pytest.raises(StorageError, match="Another writer"):
        with store.locked():
            pytest.fail("Recovery fence bypassed")
    assert store.path(name).read_bytes() == b"unknown marker"


def test_unknown_guard_is_preserved(tmp_path):
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    guard_path = store.path("recovery.guard")
    guard_path.write_bytes(b"unknown guard")
    with pytest.raises(StorageError):
        store.recover_locks()
    assert guard_path.read_bytes() == b"unknown guard"


def test_cancellation_after_dead_proof_prevents_marker_disposition(tmp_path, monkeypatch):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    event = threading.Event()
    marker = store.path("install.lock")
    raw = lock_record(123)
    marker.write_bytes(raw)

    def proved(_):
        event.set()
        return True

    monkeypatch.setattr(engine_store, "_process_is_dead", proved)
    with pytest.raises(EngineInstallError, match="cancelled"):
        store.recover_locks(cancel=event)
    assert marker.read_bytes() == raw and not store.path("recovery.guard").exists()


def test_changed_marker_aborts_before_any_dead_lock_is_deleted(tmp_path, monkeypatch, stopped_pid):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    install, proof = store.path("install.lock"), store.path("proof.lock")
    install.write_bytes(lock_record(stopped_pid))
    proof.write_bytes(lock_record(stopped_pid))
    original = engine_store._marker_exists
    fired = False

    def changed(path):
        nonlocal fired
        found = original(path)
        if path == proof and found and not fired:
            fired = True
            proof.write_bytes(b"unknown replacement")
        return found

    monkeypatch.setattr(engine_store, "_marker_exists", changed)
    with pytest.raises(StorageError, match="cannot be verified"):
        store.recover_locks()
    assert install.read_bytes() == lock_record(stopped_pid)
    assert proof.read_bytes() == b"unknown replacement"


def test_changed_marker_between_dead_proof_and_exact_claim_is_preserved(tmp_path, monkeypatch):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    marker = store.path("install.lock")
    marker.write_bytes(lock_record(123))

    def proved(_):
        marker.write_bytes(b"unknown replacement")
        return True

    monkeypatch.setattr(engine_store, "_process_is_dead", proved)
    with pytest.raises(StorageError, match="cannot be verified"):
        store.recover_locks()
    assert marker.read_bytes() == b"unknown replacement"


def test_failed_marker_close_retains_guard_and_cross_thread_cleanup(tmp_path, monkeypatch):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    marker = store.path("proof.lock")
    marker.write_bytes(lock_record(123))
    monkeypatch.setattr(engine_store, "_process_is_dead", lambda _: True)
    original = engine_store._recovery_api
    denied = set()
    allow = threading.Event()
    errors = []

    def api_factory():
        api = original()

        def create(path, *args):
            handle = api.CreateFileW(path, *args)
            if Path(path) == marker and args[0] & 0x10000:
                denied.add(handle)
            return handle

        def close(handle):
            if handle in denied and not allow.is_set():
                return False
            return api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=create, CloseHandle=close, ReadFile=api.ReadFile,
            WriteFile=api.WriteFile, FlushFileBuffers=api.FlushFileBuffers,
            GetFileInformationByHandle=api.GetFileInformationByHandle,
            SetFileInformationByHandle=api.SetFileInformationByHandle)

    monkeypatch.setattr(engine_store, "_recovery_api", api_factory)

    def worker():
        try:
            store.recover_locks()
        except EngineInstallError as error:
            errors.append(error)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(5)
    assert not thread.is_alive() and errors
    owner = errors[0].retained_owners[0]
    assert owner.cleanup_pending
    with pytest.raises(StorageError, match="Another writer"):
        with EngineInstallStore(tmp_path).locked():
            pytest.fail("Pending native close bypassed")
    allow.set()
    assert owner.retry_cleanup() and not owner.cleanup_pending
    with store.locked():
        pass


def test_guard_is_automatically_removed_after_recovery_process_death(tmp_path, stopped_pid):
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    marker = store.path("proof.lock")
    marker.write_bytes(lock_record(stopped_pid))
    code = """
from pathlib import Path
import sys, threading
from amika.setup import engine_store
def held(pid):
    print('recovery-held', flush=True)
    threading.Event().wait(120)
    return True
engine_store._process_is_dead = held
engine_store.EngineInstallStore(Path(sys.argv[1])).recover_locks()
"""
    repo = Path(__file__).parents[1]
    env = dict(os.environ, PYTHONPATH=str(repo / "src"), TEMP=str(tmp_path), TMP=str(tmp_path))
    with subprocess.Popen([sys.executable, "-c", code, str(tmp_path)], cwd=repo, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as child:
        assert child.stdout.readline().strip() == "recovery-held"
        assert store.path("recovery.guard").exists()
        child.terminate()
        child.wait(5)
    deadline = time.monotonic() + 2
    while store.path("recovery.guard").exists() and time.monotonic() < deadline:
        time.sleep(.01)
    assert not store.path("recovery.guard").exists()
    assert marker.read_bytes() == lock_record(stopped_pid)
    store.recover_locks()
    assert not marker.exists()


def test_live_writer_can_finish_while_recovery_probes_its_marker(tmp_path, monkeypatch):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    sampled, finished = threading.Event(), threading.Event()
    errors = []

    def live(_):
        sampled.set()
        assert finished.wait(5)
        return False

    monkeypatch.setattr(engine_store, "_process_is_dead", live)

    def recover():
        try:
            store.recover_locks()
        except StorageError as error:
            errors.append(error.code)

    with store.locked():
        thread = threading.Thread(target=recover)
        thread.start()
        assert sampled.wait(5)
    finished.set()
    thread.join(5)
    assert not thread.is_alive() and errors == ["LOCK_BUSY"]
    assert not store.path("install.lock").exists()


def test_identical_bytes_replacement_after_snapshot_close_is_preserved(tmp_path, monkeypatch):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    marker = store.path("proof.lock")
    raw = lock_record(123)
    marker.write_bytes(raw)
    monkeypatch.setattr(engine_store, "_process_is_dead", lambda _: True)
    original_api, original_close = engine_store._recovery_api, engine_store.RecoveryHandle.retry_cleanup
    initial_handles = set()
    fired = False

    def api_factory():
        api = original_api()

        def create(path, *args):
            handle = api.CreateFileW(path, *args)
            if Path(path) == marker and args[0] == 0x80000000:
                initial_handles.add(handle)
            return handle

        return SimpleNamespace(CreateFileW=create, CloseHandle=api.CloseHandle,
            ReadFile=api.ReadFile, GetFileInformationByHandle=api.GetFileInformationByHandle,
            WriteFile=api.WriteFile, FlushFileBuffers=api.FlushFileBuffers,
            SetFileInformationByHandle=api.SetFileInformationByHandle)

    def replaced(owner):
        nonlocal fired
        captured = owner.handle
        result = original_close(owner)
        if result and captured in initial_handles and not fired:
            fired = True
            marker.unlink()
            marker.write_bytes(raw)
        return result

    monkeypatch.setattr(engine_store, "_recovery_api", api_factory)
    monkeypatch.setattr(engine_store.RecoveryHandle, "retry_cleanup", replaced)
    with pytest.raises(StorageError, match="cannot be verified"):
        store.recover_locks()
    assert fired and marker.read_bytes() == raw


def test_failed_guard_close_is_retained_across_worker_exit(tmp_path, monkeypatch):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    original = engine_store._recovery_api
    denied, errors = set(), []
    allow = threading.Event()

    def api_factory():
        api = original()

        def create(path, *args):
            handle = api.CreateFileW(path, *args)
            if Path(path).name == "recovery.guard":
                denied.add(handle)
            return handle

        def close(handle):
            if handle in denied and not allow.is_set():
                return False
            return api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=create, CloseHandle=close, ReadFile=api.ReadFile,
            WriteFile=api.WriteFile, FlushFileBuffers=api.FlushFileBuffers,
            GetFileInformationByHandle=api.GetFileInformationByHandle,
            SetFileInformationByHandle=api.SetFileInformationByHandle)

    monkeypatch.setattr(engine_store, "_recovery_api", api_factory)

    def worker():
        try:
            store.recover_locks()
        except EngineInstallError as error:
            errors.append(error)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join(5)
    assert not thread.is_alive() and errors
    owner = errors[0].retained_owners[0]
    assert owner.cleanup_pending
    with pytest.raises(StorageError):
        with EngineInstallStore(str(tmp_path).upper()).locked():
            pytest.fail("Case alias bypassed retained guard")
    allow.set()
    assert owner.retry_cleanup() and not owner.cleanup_pending
    with store.locked():
        pass


@pytest.mark.parametrize("name", ["install", "proof"])
def test_owned_writer_rejects_same_byte_and_unknown_replacements_until_native_close(tmp_path, name):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    marker = store.path(name + ".lock")
    with engine_store.writer_lock(store.path(name)) as owner:
        api = engine_store._recovery_api()
        handle = api.CreateFileW(str(marker), 0x80000000, 0x1 | 0x2 | 0x4, None, 3,
                                 0x00200000, None)
        assert handle not in (None, ctypes.c_void_p(-1).value)
        try:
            raw, _ = engine_store._lock_snapshot(api, handle)
        finally:
            assert api.CloseHandle(handle)
        for payload in (raw, b"unknown replacement"):
            with pytest.raises(OSError):
                marker.write_bytes(payload)
        with pytest.raises(OSError):
            marker.rename(store.path("saved.lock"))
        with pytest.raises(OSError):
            marker.unlink()
        assert owner.marker.handle is not None and owner.marker.resources is not None
    assert not marker.exists() and not store.path("saved.lock").exists()
    assert not owner.cleanup_pending and not store.path("recovery.guard").exists()


def faulting_native_api(monkeypatch, denied):
    from amika.setup import engine_store
    original = engine_store._recovery_api

    def api_factory():
        api = original()

        def create(path, *args):
            handle = api.CreateFileW(path, *args)
            denied["serial"] = denied.get("serial", 0) + 1
            denied["handles"][handle] = (Path(path), args[0], denied["serial"])
            return handle

        def close(handle):
            if denied["predicate"](*denied["handles"].get(handle, (None, 0, -1))):
                return False
            return api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=create, CloseHandle=close, ReadFile=api.ReadFile,
            WriteFile=api.WriteFile, FlushFileBuffers=api.FlushFileBuffers,
            GetFileInformationByHandle=api.GetFileInformationByHandle,
            SetFileInformationByHandle=api.SetFileInformationByHandle)

    monkeypatch.setattr(engine_store, "_recovery_api", api_factory)


def test_owned_install_marker_failed_close_keeps_guard_and_all_writer_pins(tmp_path, monkeypatch):
    store = EngineInstallStore(tmp_path)
    allow = threading.Event()
    denied = {"handles": {}, "predicate": lambda path, access, _:
              path == store.path("install.lock") and access & 0x40000000 and not allow.is_set()}
    faulting_native_api(monkeypatch, denied)
    with pytest.raises(EngineInstallError, match="writer_cleanup") as caught:
        with store.locked():
            pass
    owner = caught.value.retained_owners[0]
    assert owner.marker.disposed and owner.marker.handle is not None
    assert all(pin.handle is not None for pin in owner.marker.resources.handles)
    assert owner.exclusion.handle is not None and owner.exclusion.resources is not None
    with pytest.raises(OSError):
        store.root.rename(tmp_path / "hidden-engine-store")
    with pytest.raises(StorageError, match="Another writer"):
        with EngineInstallStore(str(tmp_path).upper()).locked():
            pytest.fail("Hidden delete-pending writer bypassed")
    assert not owner.retry_cleanup()
    allow.set()
    assert owner.retry_cleanup() and not owner.cleanup_pending
    with store.locked():
        pass


def test_owned_writer_guard_close_failure_keeps_guard_ancestry(tmp_path, monkeypatch):
    store = EngineInstallStore(tmp_path)
    denied = {"handles": {}, "predicate": lambda *_: False}
    faulting_native_api(monkeypatch, denied)
    with pytest.raises(EngineInstallError, match="writer_cleanup") as caught:
        with store.locked():
            denied["predicate"] = lambda path, *_: path == store.path("recovery.guard")
    owner = caught.value.retained_owners[0]
    assert owner.marker.handle is None and owner.marker.resources is None
    assert owner.exclusion.handle is not None
    assert all(pin.handle is not None for pin in owner.exclusion.resources.handles)
    with pytest.raises(OSError):
        store.root.rename(tmp_path / "hidden-engine-store")
    with pytest.raises(StorageError, match="Another writer"):
        with EngineInstallStore(tmp_path).locked():
            pytest.fail("Unconfirmed guard close bypassed")
    denied["predicate"] = lambda *_: False
    assert owner.retry_cleanup() and not owner.cleanup_pending


def test_guard_pin_only_failure_fences_aliases_after_all_markers_closed(tmp_path, monkeypatch):
    store = EngineInstallStore(tmp_path)
    denied = {"handles": {}, "predicate": lambda *_: False}
    faulting_native_api(monkeypatch, denied)
    with pytest.raises(EngineInstallError, match="writer_cleanup") as caught:
        with store.locked():
            # Only the final teardown guard's new root pin fails; original writer pins close.
            last_create = denied["serial"]
            denied["predicate"] = lambda path, access, serial: (
                path == store.root and access == 0x81 and serial > last_create)
    owner = caught.value.retained_owners[0]
    assert owner.marker.handle is None and owner.marker.resources is None
    assert owner.exclusion.handle is None and owner.exclusion.resources is not None
    assert not store.path("install.lock").exists() and not store.path("recovery.guard").exists()
    with pytest.raises(StorageError, match="Another writer"):
        with EngineInstallStore(str(tmp_path).upper()).locked():
            pytest.fail("Retained ancestry pins bypassed")
    denied["predicate"] = lambda *_: False
    assert owner.retry_cleanup() and not owner.cleanup_pending


def test_failed_borrowed_marker_close_remains_reachable_from_operation_guard(tmp_path, monkeypatch):
    from amika.setup import engine_store
    store = EngineInstallStore(tmp_path)
    store.root.mkdir()
    denied = {"handles": {}, "predicate": lambda path, access, _:
              path == store.path("proof.lock") and access & 0x40000000}
    faulting_native_api(monkeypatch, denied)
    with pytest.raises(EngineInstallError, match="recovery_cleanup") as caught:
        with engine_store._operation_exclusion(store.root):
            with engine_store.writer_lock(store.path("proof")):
                pass
    owner = caught.value.retained_owners[0]
    assert owner.handle is not None and owner.resources is not None
    assert len(owner.children) == 1 and isinstance(owner.children[0], engine_store.WriterMarker)
    assert owner.children[0].handle is not None and owner.children[0].resources is not None
    denied["predicate"] = lambda *_: False
    assert owner.retry_cleanup() and not owner.cleanup_pending
    with store.locked():
        pass
