"""Real tiny ZIP/file pins with explicitly mocked CPython identity only.

No acquired interpreter, optional package, model, provider or device is run.
"""

import base64
import csv
import hashlib
import io
import os
from pathlib import Path
import struct
import sys
import zipfile

import pytest

from amika.setup import engine_verify as verifier
from test_engine_verify import (
    DIST, PACKAGE, fixture, mock_target, refresh, write_request,
    isolated_verifier_environment as isolated_verifier_environment,
)

pytestmark = pytest.mark.usefixtures("isolated_verifier_environment")
DATA = "runtime/share/man/man1/fixture.1"


def data_fixture(tmp_path):
    root, request = fixture(tmp_path)
    source = tmp_path / "selected-python.zip"
    baseline = sorted(name for name in request["tree"]["files"] if name.startswith("runtime/"))
    with zipfile.ZipFile(source, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in baseline:
            archive.writestr(name[len("runtime/"):], (root / name).read_bytes())
    raw = source.read_bytes()
    data = root / DATA
    data.parent.mkdir(parents=True)
    data.write_bytes(b".TH FIXTURE 1\n.SH NAME\ninert fixture manual\n")
    record = root / DIST / "RECORD"
    rows = list(csv.reader(io.StringIO(record.read_text(encoding="utf-8"))))
    content = data.read_bytes()
    rows.append(["../" + DATA, "sha256=" + base64.urlsafe_b64encode(
        hashlib.sha256(content).digest()).rstrip(b"=").decode(), str(len(content))])
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator="\n").writerows(rows)
    record.write_bytes(output.getvalue().encode())
    refresh(request, root)
    request["schema_version"] = 2
    request["recipe"]["python_paths"] = baseline
    request["recipe"]["python_source"] = {
        "path": str(source), "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw),
    }
    request["recipe"]["distributions"][0]["data_paths"] = [DATA]
    return root, request, source


def test_schema2_checks_original_zip_data_record_and_import_evidence(tmp_path, monkeypatch):
    root, request, source = data_fixture(tmp_path)
    original = source.read_bytes()
    mock_target(monkeypatch, request)
    result = verifier.verify(*write_request(tmp_path, request))
    assert result["schema_version"] == 2 and result["success"] and result["cleanup_confirmed"]
    assert result["distributions"][0]["data_paths"] == [DATA]
    assert result["imports"] == request["recipe"]["imports"]
    assert (root / DATA).read_bytes().startswith(b".TH") and source.read_bytes() == original
    assert not verifier._RETAINED


@pytest.mark.parametrize("attack", ["python_file", "unowned", "duplicate", "missing",
                                    "unsorted_baseline", "overlap", "schema1"])
def test_schema2_cannot_reassign_or_omit_runtime_ownership(tmp_path, monkeypatch, attack):
    root, request, _ = data_fixture(tmp_path)
    item = request["recipe"]["distributions"][0]
    if attack == "python_file":
        item["data_paths"].append("runtime/python311.zip")
    elif attack == "unowned":
        item["data_paths"] = []
    elif attack == "duplicate":
        item["data_paths"].append(DATA)
    elif attack == "missing":
        item["data_paths"].append("runtime/share/missing.txt")
    elif attack == "unsorted_baseline":
        request["recipe"]["python_paths"].reverse()
    elif attack == "overlap":
        request["recipe"]["python_paths"].append(DATA)
    else:
        request["schema_version"] = 1
    mock_target(monkeypatch, request)
    monkeypatch.setattr(verifier, "_imports", lambda _: pytest.fail("unexpected import"))
    with pytest.raises(verifier.VerificationError):
        verifier.verify(*write_request(tmp_path, request))
    assert (root / DATA).is_file() and PACKAGE not in sys.modules
    assert not Path(request["cache_root"]).exists() and not verifier._RETAINED


@pytest.mark.parametrize("attack", ["source_hash", "source_size", "runtime_hash", "extra_baseline"])
def test_original_source_must_match_independent_runtime_baseline(tmp_path, monkeypatch, attack):
    root, request, source = data_fixture(tmp_path)
    if attack == "source_hash":
        request["recipe"]["python_source"]["sha256"] = "f" * 64
    elif attack == "source_size":
        request["recipe"]["python_source"]["size_bytes"] += 1
    elif attack == "runtime_hash":
        (root / "runtime/python.exe").write_bytes(b"different synthetic executable")
        refresh(request, root)
    else:
        extra = root / "runtime/extra.txt"
        extra.write_bytes(b"unproven baseline")
        refresh(request, root)
        request["recipe"]["python_paths"].append("runtime/extra.txt")
        request["recipe"]["python_paths"].sort()
    original = source.read_bytes()
    mock_target(monkeypatch, request)
    monkeypatch.setattr(verifier, "_imports", lambda _: pytest.fail("unexpected import"))
    expected = {"source_hash": "PYTHON_SOURCE_BYTES_MISMATCH", "source_size": "FILE_SIZE_MISMATCH",
                "runtime_hash": "PYTHON_SOURCE_BASELINE_MISMATCH", "extra_baseline": "PYTHON_SOURCE_BASELINE_MISMATCH"}
    with pytest.raises(verifier.VerificationError, match=expected[attack]):
        verifier.verify(*write_request(tmp_path, request))
    assert source.read_bytes() == original and not verifier._RETAINED


@pytest.mark.parametrize("prefix", verifier.WHEEL_DATA_PREFIXES)
def test_rehashed_data_record_cannot_admit_executable_or_archive_signatures(tmp_path, monkeypatch, prefix):
    root, request, _ = data_fixture(tmp_path)
    path = root / DATA
    path.write_bytes(prefix + b"synthetic disguised payload")
    record = root / DIST / "RECORD"
    rows = list(csv.reader(io.StringIO(record.read_text(encoding="utf-8"))))
    content = path.read_bytes()
    rows[-1][1:] = ["sha256=" + base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode(),
                   str(len(content))]
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator="\n").writerows(rows)
    record.write_bytes(output.getvalue().encode())
    refresh(request, root)
    mock_target(monkeypatch, request)
    monkeypatch.setattr(verifier, "_imports", lambda _: pytest.fail("unexpected import"))
    with pytest.raises(verifier.VerificationError, match="RUNTIME_DATA_EXECUTABLE"):
        verifier.verify(*write_request(tmp_path, request))
    assert path.read_bytes() == content and not Path(request["cache_root"]).exists()


@pytest.mark.parametrize("path", ["../runtime/python311.zip", "../../runtime/share/man/man1/fixture.1",
                                 "../runtime/share/../man/man1/fixture.1"])
def test_relocated_record_accepts_only_exact_declared_data_paths(tmp_path, monkeypatch, path):
    root, request, _ = data_fixture(tmp_path)
    record = root / DIST / "RECORD"
    record.write_bytes(record.read_bytes().replace(("../" + DATA).encode(), path.encode()))
    refresh(request, root)
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError, match="INVALID_DISTRIBUTION_RECORD|UNSAFE_TREE_PATH"):
        verifier.verify(*write_request(tmp_path, request))
    assert (root / DATA).is_file() and not verifier._RETAINED


def test_source_local_header_disagreement_fails_even_with_new_outer_hash(tmp_path, monkeypatch):
    _, request, source = data_fixture(tmp_path)
    raw = bytearray(source.read_bytes())
    struct.pack_into("<H", raw, 8, zipfile.ZIP_STORED)
    source.write_bytes(raw)
    request["recipe"]["python_source"]["sha256"] = hashlib.sha256(raw).hexdigest()
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError, match="PYTHON_SOURCE_FORMAT"):
        verifier.verify(*write_request(tmp_path, request))
    assert source.read_bytes() == raw and not verifier._RETAINED


def test_source_native_pin_survives_until_controlled_import_cleanup(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows source read-sharing")
    _, request, source = data_fixture(tmp_path)
    mock_target(monkeypatch, request)
    original = verifier._imports
    checks = []
    def imports(value):
        with pytest.raises(PermissionError):
            source.write_bytes(b"replacement must be blocked")
        checks.append(True)
        return original(value)
    monkeypatch.setattr(verifier, "_imports", imports)
    assert verifier.verify(*write_request(tmp_path, request))["cleanup_confirmed"]
    assert checks == [True]
    source.write_bytes(b"released after cleanup")


def test_source_close_failure_retains_owner_and_retries_after_failed_verification(tmp_path, monkeypatch):
    _, request, source = data_fixture(tmp_path)
    request["recipe"]["python_source"]["sha256"] = "f" * 64
    original = verifier._Pin.close
    allow = [False]
    def close(pin):
        if pin.path == source and not allow[0]:
            return False
        return original(pin)
    monkeypatch.setattr(verifier._Pin, "close", close)
    with pytest.raises(verifier.VerificationError, match="PYTHON_SOURCE_BYTES_MISMATCH") as caught:
        verifier.verify(*write_request(tmp_path, request))
    owner, = caught.value.retained_owners
    assert owner.cleanup_pending and owner.by_path[source].handle is not None
    allow[0] = True
    assert owner.retry_cleanup() and not owner.cleanup_pending and not verifier._RETAINED
