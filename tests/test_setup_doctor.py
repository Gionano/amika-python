"""Unit tests for offline read-only setup diagnostics (src/amika/setup/doctor.py)."""

import hashlib
import json

from amika.__main__ import main
from amika.setup.doctor import run_setup_doctor
from amika.setup.engine_hardware import EngineHardware


def _hw(free_bytes=100 * 1024 ** 3):
    return EngineHardware(
        os_name="win32",
        arch="x64",
        windows_build=26100,
        gpu_vendor="nvidia",
        devices=("NVIDIA GeForce RTX 5050",),
        free_bytes=free_bytes,
        warnings=(),
    )


def test_setup_doctor_is_read_only_and_reports_default_manifest(tmp_path):
    data_root = tmp_path / "isolated-data"
    report = run_setup_doctor(data_root, hardware=_hw())
    assert report["offline"] is True
    assert report["writes_performed"] is False
    assert report["manifest_valid"] is True
    assert report["ok"] is True
    assert not data_root.exists()
    assert set(report["engines"]) == {"bge", "comfyui", "sdcpp"}
    assert report["engines"]["sdcpp"]["plan"]["variant"] == "cuda12"


def test_setup_doctor_verifies_receipt_sizes_and_hashes(tmp_path):
    data_root = tmp_path / "data"
    digest = "a" * 64
    tree_file = data_root / ".engines/installations" / digest / "tree/models/test.gguf"
    tree_file.parent.mkdir(parents=True)
    payload = b"model-bytes"
    tree_file.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()

    (data_root / ".engines/selected-sdcpp.json").write_text(
        json.dumps({"schema_version": 1, "plan": {"digest": digest}}), encoding="utf-8"
    )
    (data_root / ".engines/installations" / digest / "receipt.json").write_text(
        json.dumps({"tree": {"files": {"models/test.gguf": {"size_bytes": len(payload), "sha256": sha}}}}),
        encoding="utf-8",
    )

    ok_report = run_setup_doctor(data_root, engine="sdcpp", verify_hashes=True, hardware=_hw())
    assert ok_report["ok"] is True
    assert ok_report["engines"]["sdcpp"]["receipt"]["installed"] is True
    assert ok_report["engines"]["sdcpp"]["receipt"]["checked_files"] == 1

    # Corrupt content without changing size: caught only when verify_hashes=True.
    tree_file.write_bytes(b"MODEL-BYTES")
    fast_report = run_setup_doctor(data_root, engine="sdcpp", verify_hashes=False, hardware=_hw())
    assert fast_report["ok"] is True
    strict_report = run_setup_doctor(data_root, engine="sdcpp", verify_hashes=True, hardware=_hw())
    assert strict_report["ok"] is False
    assert strict_report["engines"]["sdcpp"]["receipt"]["hash_mismatches"] == ["models/test.gguf"]


def test_setup_doctor_detects_duplicate_model_candidates(tmp_path):
    data_root = tmp_path / "data"
    for rel in ("models/a/same.gguf", "models/b/same.gguf"):
        target = data_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"12345")
    report = run_setup_doctor(data_root, hardware=_hw())
    assert report["duplicate_model_candidates"] == [{"name": "same.gguf", "size_bytes": 5, "count": 2}]


def test_cli_setup_doctor_invokes_offline_report(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("amika.setup.doctor.probe_hardware", lambda root: _hw())
    out = tmp_path / "report.json"
    code = main(["--setup-doctor", "--data-dir", str(tmp_path / "d"), "--report", str(out)])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert json.loads(out.read_text(encoding="utf-8"))["manifest_valid"] is True
