"""Owned external expression stages and setup persistence; no native or device calls."""

from copy import deepcopy
import json
import os
from pathlib import Path
import struct
import time
from types import SimpleNamespace

import pytest

from amika.avatar import bank_assets, bank_import, core_preflight, file_worker, loading, recovery, snapshot
from amika.avatar.emotion_banks import BANK_MAPPING
from amika.core.paths import AppPaths
from amika.setup.progress import SetupProgress


PARAMETERS = ("ParamAngleX", "ParamBodyAngleX")


@pytest.fixture
def selected(tmp_path):
    bank = tmp_path / "banks" / "witch"
    bank.mkdir(parents=True)
    rows = [{"id": name, "file": f"expressions/{name}.exp3.json", "weight": 1}
            for name in ("neutral", "happy")]
    config = {"version": 1, "banks": {name: {"expressions": deepcopy(rows), "motions": []}
              for name in sorted(set(BANK_MAPPING.values()))}}
    config["banks"]["__idle__"] = {"expressions": [], "motions": []}
    files = {"banks.json": config, "effects.json": {"version": 1, "effects": {}}}
    for row in rows:
        files[row["file"]] = {"Type": "Live2D Expression", "Parameters": [
            {"Id": "ParamEyeLOpen", "Value": 1, "Blend": "Overwrite"}]}
    for name, data in files.items():
        target = bank / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding="utf-8")
    root = tmp_path / "models" / "witch"
    root.mkdir(parents=True)
    (root / "avatar.moc3").write_bytes(b"MOC3 fixture")
    (root / "texture.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR"
        + struct.pack("!II", 2, 2) + b"\x08\x06\0\0\0")
    (root / "avatar.physics3.json").write_text(json.dumps({"PhysicsSettings": [{"Output": [
        {"Destination": {"Target": "Parameter", "Id": "ParamBodyAngleX"}, "Weight": 100}]}]}),
        encoding="utf-8")
    model = root / "Witch.model3.json"
    model.write_bytes(b"\xef\xbb\xbf" + (json.dumps({"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"], "Physics": "avatar.physics3.json",
        "Expressions": [{"Name": row["id"], "File": "../../banks/witch/" + row["file"]}
                        for row in rows]}}, indent=2) + "\n").encode("utf-8"))
    bank_choice = bank_assets.prepare_bank_selection(bank)
    choice = {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": str(bank), "bank": bank_assets.bank_selection_to_wire(bank_choice),
        "framing": {"profile": "witch", "show_wings": False, "body_mode": "half"}}
    return model, bank_choice, choice


def run_task(operation, args, **kwargs):
    task = file_worker.AvatarFileTask(operation, args, timeout=6.0, **kwargs)
    try:
        assert task.wait(8.0) and task.stopped
        return task.result
    finally:
        assert task.close()


def raw_stage(selected, tmp_path):
    model, bank, _ = selected
    descriptor = bank_import.validate_expression_model(model, bank)
    cache = tmp_path / "cache"
    owned = cache / ("amika-avatar-" + "a" * 32)
    result = run_task("expression_stage", (descriptor, bank, cache, owned))
    assert result.valid, result.code
    return descriptor, result.value


def test_real_owned_expression_workers_preserve_backup_and_catalogue(selected, tmp_path):
    model, bank, _ = selected
    original = model.read_bytes()
    descriptor_result = run_task("expression_validate", (model, bank))
    assert descriptor_result.valid and descriptor_result.value.expressions == ("neutral", "happy")
    descriptor, raw = raw_stage(selected, tmp_path)
    final = None
    try:
        assert raw.body_parameters == () and raw.journal_required
        assert all(path.parent == raw._directory for path in raw.descriptor.references)
        assert (raw._directory / snapshot.SOURCE_BACKUP_NAME).read_bytes() == original
        final_directory = raw._cache_root / ("amika-avatar-" + "b" * 32)
        result = run_task("expression_snapshot", (raw, PARAMETERS, raw._cache_root, final_directory))
        assert result.valid, result.code
        final = result.value
        assert final.body_parameters == ("ParamBodyAngleX",)
        assert final.descriptor.expressions == descriptor.expressions
        assert (final._directory / snapshot.SOURCE_BACKUP_NAME).read_bytes() == original
        assert model.read_bytes() == original
        with snapshot.pin_snapshot(final):
            pass
    finally:
        if final is not None:
            assert final.close()
        assert raw.close()


@pytest.mark.parametrize("fault", ["expression_hash", "expression_size", "backup_removed"])
def test_stage_response_independently_matches_selected_manifest(selected, tmp_path, fault):
    descriptor, raw = raw_stage(selected, tmp_path)
    try:
        args = (descriptor, selected[1], raw._cache_root, raw._directory)
        data = file_worker._response_data("expression_stage", file_worker.AvatarFileResult(True, "ok", raw))
        manifest = json.loads(data["value"]["manifest_json"])
        name = raw.descriptor.references[descriptor.references.index(next(iter(
            bank_import.expression_sources(descriptor, selected[1]))))].name
        if fault == "backup_removed":
            manifest["files"] = [entry for entry in manifest["files"]
                                 if entry["name"] != snapshot.SOURCE_BACKUP_NAME]
        else:
            entry = next(entry for entry in manifest["files"] if entry["name"] == name)
            entry["sha256" if fault == "expression_hash" else "size"] = (
                "f" * 64 if fault == "expression_hash" else entry["size"] + 1)
        data["value"]["manifest_json"] = json.dumps(manifest)
        with pytest.raises(file_worker.FileWireError):
            file_worker._decode_result(file_worker._encode(data), "expression_stage", args)
    finally:
        assert raw.close()


@pytest.mark.parametrize("target", ["backup", "expression", "moc", "model", "physics"])
def test_final_response_must_preserve_source_assets_and_derived_metadata_hashes(selected, tmp_path, target):
    _, raw = raw_stage(selected, tmp_path)
    owned = raw._cache_root / ("amika-avatar-" + "b" * 32)
    final = snapshot.snapshot_imported(raw, PARAMETERS, raw._cache_root, owned,
                                       owner=recovery.process_identity())
    try:
        args = (raw, PARAMETERS, raw._cache_root, owned)
        data = file_worker._response_data("expression_snapshot", file_worker.AvatarFileResult(True, "ok", final))
        manifest = json.loads(data["value"]["manifest_json"])
        name = (snapshot.SOURCE_BACKUP_NAME if target == "backup" else
                final.descriptor.path.name if target == "model" else
                final.descriptor.physics_path.name if target == "physics" else
                next(path.name for path in final.descriptor.references if path.suffix == ".moc3")
                if target == "moc" else
                final.descriptor.references[-1].name)
        next(entry for entry in manifest["files"] if entry["name"] == name)["sha256"] = "f" * 64
        data["value"]["manifest_json"] = json.dumps(manifest)
        with pytest.raises(file_worker.FileWireError):
            file_worker._decode_result(file_worker._encode(data), "expression_snapshot", args)
    finally:
        assert final.close() and raw.close()


def test_expression_request_and_response_admission_remain_pure(selected, tmp_path, monkeypatch):
    model, bank, choice = selected
    descriptor = bank_import.validate_expression_model(model, bank)
    owned = tmp_path / "cache" / ("amika-avatar-" + "a" * 32)
    def forbidden(*args, **kwargs):
        pytest.fail("Wire admission attempted filesystem access")
    monkeypatch.setattr(Path, "open", forbidden)
    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "stat", forbidden)
    for operation, args in (("expression_validate", (model, bank)),
                            ("expression_stage", (descriptor, bank, owned.parent, owned)),
                            ("model_validate", (model, choice)),
                            ("setup_avatar_save", (tmp_path, model, choice)),
                            ("renderer_save", (tmp_path, choice, model))):
        payload = file_worker._encode(file_worker._request_data(operation, args))
        assert file_worker._decode_request(payload, operation) == args


@pytest.mark.parametrize("operation,args", [
    ("model_validate", ("relative.model3.json", {"backend": "legacy"})),
    ("model_validate", ("C:/selected.model3.json", None)),
    ("model_validate", ("C:/selected.model3.json", [])),
    ("setup_avatar_save", ("C:/data", "C:/selected.model3.json", None)),
    ("expression_validate", ("C:/selected.model3.json", None)),
    ("renderer_save", ("C:/data", {"backend": "legacy"}, None)),
])
def test_invalid_new_request_never_starts_child(monkeypatch, operation, args):
    monkeypatch.setattr(file_worker.mp, "get_context", lambda _: pytest.fail("Invalid request started child"))
    assert run_task(operation, args) == file_worker.AvatarFileResult(False, "invalid_request")


@pytest.mark.parametrize("operation", ["model_validate", "setup_avatar_save"])
def test_null_renderer_selection_cannot_cross_new_wire_boundary(tmp_path, operation):
    values = {"path": str(tmp_path / "selected.model3.json"), "selection": None}
    if operation == "setup_avatar_save":
        values["data_root"] = str(tmp_path)
    payload = file_worker._encode({"version": 1, "operation": operation, "args": values})
    with pytest.raises(file_worker.FileWireError):
        file_worker._decode_request(payload, operation)


class Check:
    def __init__(self, descriptor, *, timeout, **kwargs):
        self.descriptor = descriptor
        self.stopped = False
        self.result = SimpleNamespace(valid=True, code="ok", parameter_ids=PARAMETERS,
                                      parameter_count=len(PARAMETERS))
    def poll(self):
        return True
    def close(self, *, timeout):
        self.stopped = True
        return True
    def cancel(self):
        pass


def load_job(selected, tmp_path, monkeypatch, *, worker_target=None, failed_catalogue=False,
             fault_operation="expression_stage", timeout=12):
    operations, checks, directories = [], [], []
    def check(descriptor, **kwargs):
        current = Check(descriptor, **kwargs)
        checks.append(current)
        if failed_catalogue and len(checks) == 2:
            current.result.parameter_ids = ("Changed",)
        return current
    monkeypatch.setattr(core_preflight, "CoreModelPreflight", check)
    def task(operation, args, *, timeout):
        operations.append(operation)
        if operation == "renderer_prepare":
            return SimpleNamespace(result=file_worker.AvatarFileResult(True, "ok", args[0]),
                stopped=True, poll=lambda: True, cancel=lambda: None, close=lambda timeout: True)
        if operation in ("expression_stage", "expression_snapshot"):
            directories.append(args[3])
        kwargs = {"worker_target": worker_target} if worker_target and operation == fault_operation else {}
        return file_worker.AvatarFileTask(operation, args, timeout=timeout, **kwargs)
    job = loading.AvatarLoadJob(selected[0], tmp_path / "cache", timeout=timeout,
        renderer_selection=selected[2], file_task_factory=task)
    return job, operations, checks, directories


def test_native_loading_only_preflights_flat_stages_and_releases_interim_lease(selected, tmp_path, monkeypatch):
    job, operations, checks, directories = load_job(selected, tmp_path, monkeypatch)
    transferred = None
    try:
        job.thread.join(12)
        assert job.result.ready, job.result.code
        assert operations == ["recover", "renderer_prepare", "expression_validate", "expression_stage", "expression_snapshot"]
        assert len(checks) == 2 and all(check.stopped for check in checks)
        assert all(all(path.parent == check.descriptor.path.parent for path in check.descriptor.references)
                   for check in checks)
        assert all(check.descriptor.expressions == ("neutral", "happy") for check in checks)
        assert not directories[0].exists() and directories[1].is_dir()
        assert job._staging_lease is None and job.result.body_parameter_count == 1
        transferred = job.take()
        assert transferred is not None and job.take() is None
        assert (transferred._directory / snapshot.SOURCE_BACKUP_NAME).read_bytes() == selected[0].read_bytes()
    finally:
        assert job.close()
        if transferred is not None:
            assert transferred.close()
    assert not any(directory.exists() for directory in directories)


def test_changed_catalogue_rejects_and_cleans_both_owned_stages(selected, tmp_path, monkeypatch):
    job, _, _, directories = load_job(selected, tmp_path, monkeypatch, failed_catalogue=True)
    try:
        job.thread.join(12)
        assert job.result == loading.AvatarLoadResult(False, "parameter_catalogue_changed")
        assert job.take() is None and job._staging_lease is not None
        assert job.close() and not any(directory.exists() for directory in directories)
    finally:
        assert job.close()


def test_changed_selected_bank_is_rejected_before_any_core_preflight(selected, tmp_path, monkeypatch):
    model, bank, _ = selected
    original = model.read_bytes()
    changed = bank.directory / "expressions/happy.exp3.json"
    changed.write_bytes(changed.read_bytes() + b" ")
    job, operations, checks, directories = load_job(selected, tmp_path, monkeypatch)
    try:
        job.thread.join(12)
        assert job.result == loading.AvatarLoadResult(False, "invalid_model")
        assert operations == ["recover", "renderer_prepare", "expression_validate"]
        assert not checks and not directories and job.take() is None
        assert model.read_bytes() == original
    finally:
        assert job.close()


def _partial_stage(channel, operation):
    descriptor, bank, root, directory = file_worker._decode_request(file_worker.receive_frame(channel), operation)
    lease = snapshot.snapshot_placeholder(descriptor, root, directory, bank_selection=bank)
    lease.journal_required = True
    owner = file_worker._primary_owner()
    root.mkdir(exist_ok=True)
    recovery.register_snapshot_owner(lease, owner)
    directory.mkdir()
    assert recovery.claim_snapshot_directory(lease, owner)
    with (directory / lease.known_files[0]).open("xb") as output:
        recovery.claim_snapshot_file(lease, lease.known_files[0], output, owner)
        output.write(b"partial fixture")
    while True:
        time.sleep(1)


def _crashed_stage(channel, operation):
    descriptor, bank, root, directory = file_worker._decode_request(file_worker.receive_frame(channel), operation)
    lease = snapshot.snapshot_placeholder(descriptor, root, directory, bank_selection=bank)
    lease.journal_required = True
    owner = file_worker._primary_owner()
    root.mkdir(exist_ok=True)
    recovery.register_snapshot_owner(lease, owner)
    directory.mkdir()
    assert recovery.claim_snapshot_directory(lease, owner)
    with (directory / lease.known_files[0]).open("xb") as output:
        recovery.claim_snapshot_file(lease, lease.known_files[0], output, owner)
        output.write(b"partial fixture")
    os._exit(17)


def _partial_final(channel, operation):
    source, parameters, root, directory = file_worker._decode_request(file_worker.receive_frame(channel), operation)
    lease = snapshot.snapshot_placeholder(source.descriptor, root, directory, source_backup=True)
    lease.journal_required = True
    owner = file_worker._primary_owner()
    recovery.register_snapshot_owner(lease, owner)
    directory.mkdir()
    assert recovery.claim_snapshot_directory(lease, owner)
    with (directory / lease.known_files[0]).open("xb") as output:
        recovery.claim_snapshot_file(lease, lease.known_files[0], output, owner)
        output.write(b"partial final fixture")
    while True:
        time.sleep(1)


@pytest.mark.parametrize("target,code", [(_partial_stage, "cancelled"), (_crashed_stage, "worker_crash")])
def test_cancelled_or_crashed_import_stage_never_reaches_core_and_retains_cleanup(selected, tmp_path, monkeypatch,
                                                                               target, code):
    job, _, checks, directories = load_job(selected, tmp_path, monkeypatch, worker_target=target)
    try:
        deadline = time.monotonic() + 8
        while not directories or not (directories[0] / "asset-0000.moc3").is_file():
            assert time.monotonic() < deadline
            time.sleep(.01)
        if code == "cancelled":
            job.cancel()
        job.thread.join(5)
        assert job.finished and job.result.code == code and not checks and job.take() is None
        assert job._staging_lease is not None and job.close()
        assert not directories[0].exists()
        assert not directories[0].with_name(directories[0].name + ".owner").exists()
    finally:
        assert job.close()


@pytest.mark.parametrize("code", ["cancelled", "timeout"])
def test_cancelled_or_timed_out_physics_copy_keeps_both_leases_until_owned_children_stop(
        selected, tmp_path, monkeypatch, code):
    job, _, checks, directories = load_job(selected, tmp_path, monkeypatch, worker_target=_partial_final,
        fault_operation="expression_snapshot", timeout=6)
    try:
        deadline = time.monotonic() + 5
        while len(directories) != 2 or not (directories[1] / "asset-0000.moc3").is_file():
            assert time.monotonic() < deadline
            time.sleep(.01)
        assert len(checks) == 1 and checks[0].stopped
        if code == "cancelled":
            job.cancel()
        job.thread.join(8)
        assert job.finished and job.result.code == code and job.take() is None
        assert job._staging_lease is not None and job._lease is not None
        assert job.stopped and job.close()
        assert not any(directory.exists() for directory in directories)
    finally:
        assert job.close()


def test_interim_cleanup_cannot_publish_ready_after_the_load_deadline(selected, tmp_path, monkeypatch):
    holders = []
    close = snapshot.SnapshotLease.close
    def expire_after_close(lease, timeout=3):
        result = close(lease, timeout=timeout)
        if holders and lease is holders[0]._staging_lease:
            holders[0].deadline = time.monotonic() - 1
        return result
    monkeypatch.setattr(snapshot.SnapshotLease, "close", expire_after_close)
    job, _, checks, directories = load_job(selected, tmp_path, monkeypatch)
    holders.append(job)
    try:
        job.thread.join(12)
        assert len(checks) == 2 and job.result == loading.AvatarLoadResult(False, "timeout")
        assert job._staging_lease is None and job.take() is None
        assert job.close() and not any(directory.exists() for directory in directories)
    finally:
        assert job.close()


@pytest.mark.parametrize("operation", ["renderer_save", "setup_avatar_save"])
def test_model_aware_save_rejects_invalid_model_before_any_preference_write(tmp_path, operation):
    root = tmp_path / "data"
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    (root / "avatar-renderer.json").write_bytes(b"previous explicit preferences")
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    invalid = tmp_path / "invalid.model3.json"
    invalid.write_text("{}", encoding="utf-8")
    args = ((root, {"backend": "legacy"}, invalid) if operation == "renderer_save"
            else (root, invalid, {"backend": "legacy"}))
    assert run_task(operation, args) == file_worker.AvatarFileResult(False, "invalid_model")
    assert before == {path.name: path.read_bytes() for path in root.iterdir()}


@pytest.mark.parametrize("problem", ["corrupt_progress", "progress_lock", "renderer_lock"])
def test_combined_setup_save_preserves_both_documents_if_writer_is_unavailable(selected, tmp_path, problem, monkeypatch):
    from amika.avatar import renderer_selection
    monkeypatch.setattr(renderer_selection, 'prepare_renderer_selection', renderer_selection.renderer_selection)
    root = tmp_path / "data"
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    previous = {"version": 1, "selection": {"backend": "legacy"}}
    renderer = root / "avatar-renderer.json"
    renderer.write_text(json.dumps(previous), encoding="utf-8")
    if problem == "corrupt_progress":
        progress.path.write_bytes(b"corrupt progress")
    elif problem == "progress_lock":
        progress.path.with_name(progress.path.name + ".lock").write_bytes(b"unknown owner")
    else:
        renderer.with_name(renderer.name + ".lock").write_bytes(b"unknown owner")
    before = {path.name: path.read_bytes() for path in root.iterdir()}
    # This child fixture checks writer failures without requiring real Core artifacts.
    descriptor = bank_import.validate_expression_model(selected[0], selected[1])
    with pytest.raises((ValueError, RuntimeError)):
        file_worker._save_setup_selection(root, descriptor, selected[2])
    assert before == {path.name: path.read_bytes() for path in root.iterdir()}


@pytest.mark.parametrize("existing", [False, True])
def test_combined_setup_save_restores_preferences_when_progress_publish_fails(selected, tmp_path, monkeypatch, existing):
    from amika.avatar import renderer_selection, selection_store
    monkeypatch.setattr(renderer_selection, 'prepare_renderer_selection', renderer_selection.renderer_selection)
    root = tmp_path / "data"
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    renderer = root / "avatar-renderer.json"
    if existing:
        renderer.write_bytes(b"previous selected preferences")
    previous = progress.path.read_bytes()
    atomic = selection_store.atomic_write
    def fail_progress(path, contents):
        if path == progress.path:
            raise OSError("Synthetic publication failure")
        return atomic(path, contents)
    monkeypatch.setattr(selection_store, "atomic_write", fail_progress)
    descriptor = bank_import.validate_expression_model(selected[0], selected[1])
    with pytest.raises(OSError):
        file_worker._save_setup_selection(root, descriptor, selected[2])
    assert progress.path.read_bytes() == previous
    assert renderer.read_bytes() == b"previous selected preferences" if existing else not renderer.exists()


def test_combined_setup_cannot_publish_a_path_that_exceeds_progress_byte_limit(selected, tmp_path):
    from dataclasses import replace
    root = tmp_path / "data"
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    previous = progress.path.read_bytes()
    descriptor = bank_import.validate_expression_model(selected[0], selected[1])
    oversized = replace(descriptor, path=Path("C:/" + "\U0001f600" * 4080 + ".model3.json"))
    assert len(str(oversized.path)) <= 4096
    with pytest.raises(file_worker.FileWireError):
        file_worker._save_setup_selection(root, oversized, {"backend": "legacy"})
    assert progress.path.read_bytes() == previous and not (root / "avatar-renderer.json").exists()
