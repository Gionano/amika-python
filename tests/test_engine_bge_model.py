"""Native parent model admission with inert local files and no optional imports."""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import threading

import pytest

from amika.setup import engine_bge_model
from amika.setup.engine_bge_model import BgeModelError, prepare_bge_model
from amika.setup.engine_environment import create_environment_control
from test_engine_contract import fixture_contract


pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows native model pins")


@pytest.fixture
def selected_model(tmp_path):
    contract, _ = fixture_contract()
    install = tmp_path / "installation"
    model_dir = install / "models/bge"
    model_dir.mkdir(parents=True)
    for file in contract.model.files:
        # Fixture hashes bind these contract paths, not usable model data.
        (install / file.path).write_bytes(file.path.encode("ascii"))
    return contract.model, install, model_dir


@pytest.fixture
def work_root(tmp_path):
    root = tmp_path / "control"
    lease = create_environment_control(root)
    try:
        yield root
    finally:
        lease.close()


def test_manifest_is_exact_and_model_and_manifest_bytes_remain_pinned(selected_model, work_root):
    contract, install, model_dir = selected_model
    admission = prepare_bge_model(contract, installation_root=install, work_root=work_root)
    try:
        assert admission.cleanup_pending
        assert admission.model_dir == model_dir
        assert admission.manifest_path == work_root / "model-manifest.json"
        raw = admission.manifest_path.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == admission.manifest_sha256
        assert raw == json.dumps(json.loads(raw), ensure_ascii=True, sort_keys=True,
                                 separators=(",", ":")).encode("ascii")
        expected_files = [{"path": Path(file.path).name, "sha256": file.sha256,
                           "sizeBytes": file.size_bytes}
                          for file in sorted(contract.files, key=lambda file: file.path)]
        assert json.loads(raw) == {"dimensions": 768, "files": expected_files,
            "model": "BAAI/bge-m3", "revision": admission.revision, "schemaVersion": 1,
            "tag": "bge-m3-d768"}
        for target in (model_dir / "config.json", admission.manifest_path):
            with pytest.raises(OSError):
                target.write_bytes(b"blocked")
            with pytest.raises(OSError):
                target.rename(target.with_suffix(".bak"))
    finally:
        assert admission.close()
    assert admission.retry_cleanup() and not admission.cleanup_pending
    assert admission.manifest_path.read_bytes() == raw
    (model_dir / "config.json").write_bytes(b"released")


@pytest.mark.parametrize("kind", ["missing", "extra-file", "extra-directory", "changed", "hardlink", "case"])
def test_exact_model_inventory_rejects_local_changes(selected_model, work_root, kind):
    contract, install, model_dir = selected_model
    target = model_dir / "config.json"
    if kind == "missing":
        target.unlink()
    elif kind == "extra-file":
        (model_dir / "unreviewed.txt").touch()
    elif kind == "extra-directory":
        (model_dir / "extra").mkdir()
    elif kind == "changed":
        target.write_bytes(b"X" * target.stat().st_size)
    elif kind == "hardlink":
        os.link(target, install / "outside.config.json")
    elif kind == "case":
        target.rename(model_dir / "rename.json")
        (model_dir / "rename.json").rename(model_dir / "CONFIG.JSON")
    with pytest.raises(BgeModelError, match="BGE_MODEL_ADMISSION") as failure:
        prepare_bge_model(contract, installation_root=install, work_root=work_root)
    assert not failure.value.retained_owners
    assert not list(work_root.iterdir())


def test_manifest_collision_keeps_existing_bytes_and_releases_model(selected_model, work_root):
    contract, install, model_dir = selected_model
    existing = work_root / "model-manifest.json"
    existing.write_bytes(b"existing")
    with pytest.raises(BgeModelError, match="BGE_MODEL_ADMISSION"):
        prepare_bge_model(contract, installation_root=install, work_root=work_root)
    assert existing.read_bytes() == b"existing"
    (model_dir / "config.json").write_bytes(b"released")


def test_cancelled_model_preparation_has_no_manifest(selected_model, work_root):
    contract, install, _ = selected_model
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(BgeModelError, match="cancelled"):
        prepare_bge_model(contract, installation_root=install, work_root=work_root, cancel=cancel)
    assert not list(work_root.iterdir())


def test_control_cannot_overlap_the_installation(selected_model, work_root):
    contract, install, model_dir = selected_model
    with pytest.raises(BgeModelError, match="BGE_MODEL_PATH"):
        prepare_bge_model(contract, installation_root=install, work_root=model_dir)
    assert not (model_dir / "model-manifest.json").exists()
    assert not list(work_root.iterdir())


@pytest.mark.parametrize("invalid", [Path("relative"), Path(r"\\example.invalid\share\model")])
def test_non_local_model_paths_fail_before_native_pin(selected_model, work_root, monkeypatch, invalid):
    contract, _, _ = selected_model
    monkeypatch.setattr(engine_bge_model, "_open_catalog",
                        lambda *args, **kwargs: pytest.fail("invalid model location reached filesystem"))
    with pytest.raises(BgeModelError, match="BGE_MODEL_PATH"):
        prepare_bge_model(contract, installation_root=invalid, work_root=work_root)
    assert not list(work_root.iterdir())


@pytest.mark.parametrize("map_tensor", ["admitted.weight", "changed.weight"])
def test_shard_index_matches_the_contracts_exact_tensor_mapping(selected_model, work_root, map_tensor):
    contract, install, model_dir = selected_model
    prefix = "models/bge/"
    shard = "model-00001-of-00001.safetensors"
    raw = json.dumps({"weight_map": {map_tensor: shard}}).encode("ascii")
    (model_dir / "model.safetensors").rename(model_dir / shard)
    (model_dir / "model.safetensors.index.json").write_bytes(raw)
    previous = contract.files[-1]
    index = replace(previous, path=prefix + "model.safetensors.index.json",
                    size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    shard_file = replace(previous, path=prefix + shard)
    contract = replace(contract, files=(*contract.files[:-1], index, shard_file), index_file=index,
                       shard_map=(("admitted.weight", shard_file.path),))
    if map_tensor == "admitted.weight":
        admission = prepare_bge_model(contract, installation_root=install, work_root=work_root)
        assert admission.close()
    else:
        with pytest.raises(BgeModelError, match="BGE_SHARD_MAP_CHANGED"):
            prepare_bge_model(contract, installation_root=install, work_root=work_root)
        assert not list(work_root.iterdir())


def test_failed_manifest_creation_returns_retriable_model_owner(selected_model, work_root, monkeypatch):
    contract, install, _ = selected_model

    class ModelLease:
        calls = 0

        def retry_cleanup(self):
            self.calls += 1
            return self.calls > 1

    model = ModelLease()

    def fail_write(path, raw):
        raise OSError("fixture")

    monkeypatch.setattr(engine_bge_model, "_open_catalog", lambda *args, **kwargs: model)
    monkeypatch.setattr(engine_bge_model, "_write_request", fail_write)
    with pytest.raises(BgeModelError, match="BGE_MODEL_CLEANUP_PENDING") as failure:
        prepare_bge_model(contract, installation_root=install, work_root=work_root)
    owner, = failure.value.retained_owners
    assert owner.cleanup_pending and model.calls == 1
    assert owner.retry_cleanup() and not owner.cleanup_pending and model.calls == 2
