"""Tiny owned fixtures only; CPython target identity is explicitly mocked.

No acquired interpreter, distribution, wheel, model, provider, or GPU is run.
Real subprocess checks use the current development interpreter and reject the
synthetic target before its fixture package can import.
"""

import base64
from copy import deepcopy
import csv
import ctypes
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from amika.setup import engine_verify as verifier


PACKAGE = "_amika_verify_fixture"
NAME = "amika-verify-fixture"
VERSION = "1.0"
DIST = "site/amika_verify_fixture-1.0.dist-info"


@pytest.fixture(autouse=True)
def isolated_verifier_environment(monkeypatch):
    keys = {*verifier._CACHE_ENV, *verifier._PYTHON_ENV, "TEMP", "TMP", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN",
            "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE", "HF_HUB_DISABLE_TELEMETRY",
            "HF_HUB_DISABLE_IMPLICIT_TOKEN", "TOKENIZERS_PARALLELISM", "DO_NOT_TRACK",
            "OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS"}
    keys.update(key for key in os.environ if key.upper().endswith(("_TOKEN", "_API_KEY", "_PASSWORD", "_KEY"))
                or any(marker in key.upper() for marker in ("SECRET", "CREDENTIAL", "ACCESS_KEY"))
                or key.upper().startswith(("PYTHON", "_PYTHON")) and key.upper() != "PYTHONIOENCODING")
    for key in keys:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    yield
    for key in list(sys.modules):
        if key.startswith("_amika_verify_"):
            sys.modules.pop(key, None)


def tree_for(root):
    files, directories = {}, []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_dir():
            directories.append(relative)
        elif path.is_file():
            data = path.read_bytes()
            files[relative] = {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
    return {"files": files, "directories": directories}


def record_for(root):
    record = root / DIST / "RECORD"
    text = io.StringIO(newline="")
    writer = csv.writer(text, lineterminator="\n")
    for path in sorted((root / "site").rglob("*")):
        if path.is_file() and path != record:
            data = path.read_bytes()
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            writer.writerow([path.relative_to(root / "site").as_posix(), "sha256=" + digest, len(data)])
    writer.writerow([record.relative_to(root / "site").as_posix(), "", ""])
    record.write_bytes(text.getvalue().encode())


def fixture(tmp_path, *, code=b"VALUE = 1\n"):
    root = tmp_path / "environment"
    runtime, site = root / "runtime", root / "site"
    runtime.mkdir(parents=True)
    (site / PACKAGE).mkdir(parents=True)
    (root / DIST).mkdir()
    (runtime / "python.exe").write_bytes(b"synthetic non-executable identity fixture")
    (runtime / "python311.zip").write_bytes(b"synthetic non-runtime identity fixture")
    (runtime / "python311._pth").write_bytes(b"python311.zip\n.\n../site\n")
    (site / PACKAGE / "__init__.py").write_bytes(code)
    (root / DIST / "METADATA").write_bytes(f"Metadata-Version: 2.3\nName: {NAME}\nVersion: {VERSION}\n\n".encode())
    record_for(root)
    tree = tree_for(root)
    request = {
        "schema_version": 1, "contract_digest": "a" * 64, "recipe_digest": "b" * 64,
        "tree_digest": hashlib.sha256(verifier.canonical_bytes(tree)).hexdigest(),
        "runtime_root": str(runtime), "site_root": str(site),
        "cache_root": str(tmp_path / "fresh-cache"), "temp_root": str(tmp_path / "fresh-temp"),
        "recipe": {"strategy": "embedded", "python_version": "3.11.9", "implementation": "cpython",
            "abi_tag": "cp311", "platform_tag": "win_amd64", "bits": 64, "executable": "runtime/python.exe",
            "sys_path": ["runtime/python311.zip", "runtime", "site"],
            "distributions": [{"name": NAME, "version": VERSION, "metadata_path": DIST + "/METADATA",
                               "record_path": DIST + "/RECORD"}],
            "imports": [{"name": PACKAGE, "origin_path": "site/" + PACKAGE + "/__init__.py",
                         "package_paths": ["site/" + PACKAGE]}]},
        "tree": tree,
    }
    return root, request


def write_request(tmp_path, request):
    raw = verifier.canonical_bytes(request)
    path = tmp_path / "explicit-verification-request.json"
    path.write_bytes(raw)
    return str(path), hashlib.sha256(raw).hexdigest()


def refresh(request, root):
    request["tree"] = tree_for(root)
    request["tree_digest"] = hashlib.sha256(verifier.canonical_bytes(request["tree"])).hexdigest()


def target_identity(request):
    runtime = request["runtime_root"]
    return {"implementation": "cpython", "version": "3.11.9", "releaselevel": "final",
            "cache_tag": "cpython-311", "abi_tag": "cp311", "platform_tag": "win_amd64", "bits": 64,
            "executable": str(Path(runtime) / "python.exe"), "prefixes": [runtime] * 4,
            "isolated": True, "no_user_site": True, "no_site": True, "dont_write_bytecode": True,
            "sys_path": [str(verifier._path(request, path)) for path in request["recipe"]["sys_path"]]}


def mock_target(monkeypatch, request):
    def mocked():
        identity = target_identity(request)
        identity["sys_path"] = list(sys.path)
        return identity
    monkeypatch.setattr(verifier, "_python_identity", mocked)
    monkeypatch.setattr(sys, "path", target_identity(request)["sys_path"])


def test_standalone_import_and_help_start_no_verification(tmp_path):
    spec = importlib.util.spec_from_file_location("standalone_verifier", verifier.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.MAX_IMPORTS == 64 and not module._RETAINED
    result = subprocess.run([sys.executable, "-I", "-S", "-B", verifier.__file__, "--help"],
                            capture_output=True, timeout=5)
    assert result.returncode == 0 and b"--request-sha256" in result.stdout and not result.stderr
    assert not tuple(tmp_path.iterdir())


def test_bound_byte_and_import_evidence_with_explicit_mocked_python_identity(tmp_path, monkeypatch):
    _, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    path, digest = write_request(tmp_path, request)
    result = verifier.verify(path, digest)
    assert set(result) == {"schema_version", "request_sha256", "contract_digest", "recipe_digest", "tree_digest",
                           "python", "distributions", "imports", "cleanup_confirmed", "success"}
    assert result["success"] and result["cleanup_confirmed"] and result["request_sha256"] == digest
    assert result["recipe_digest"] == request["recipe_digest"] and result["tree_digest"] == request["tree_digest"]
    assert result["imports"] == request["recipe"]["imports"]
    assert result["distributions"][0]["metadata_sha256"] == request["tree"]["files"][DIST + "/METADATA"]["sha256"]
    assert not verifier._RETAINED


def test_real_dev_interpreter_rejects_synthetic_target_without_fixture_import(tmp_path):
    _, request = fixture(tmp_path, code=b"raise RuntimeError('must not execute')\n")
    path, digest = write_request(tmp_path, request)
    result = subprocess.run([sys.executable, "-I", "-S", "-B", verifier.__file__, "--request", path,
                             "--request-sha256", digest], capture_output=True, timeout=5)
    assert result.returncode == 1 and len(result.stdout.splitlines()) == 1
    response = json.loads(result.stdout)
    assert response["error"] == "PYTHON_ENVIRONMENT_MISMATCH" and not response["success"]
    assert response["cleanup_confirmed"] and not result.stderr
    assert not Path(request["cache_root"]).exists() and PACKAGE not in sys.modules


def test_native_process_architecture_never_trusts_processor_environment(monkeypatch):
    if os.name != "nt":
        pytest.skip("Native Windows process ISA")
    monkeypatch.delenv("PROCESSOR_ARCHITECTURE", raising=False)
    monkeypatch.delenv("PROCESSOR_ARCHITEW6432", raising=False)
    assert verifier._process_machine() == "AMD64" and verifier._python_identity()["platform_tag"] == "win_amd64"


@pytest.mark.parametrize("process,native,expected", [(0, 0x8664, "AMD64"), (0x8664, 0xAA64, "AMD64"),
    (0x14C, 0x8664, ""), (0, 0xAA64, "")])
def test_process_architecture_interprets_native_machine_ids(monkeypatch, process, native, expected):
    if os.name != "nt":
        pytest.skip("Native Windows process ISA")
    class Api:
        def GetCurrentProcess(self):
            return 1
        def IsWow64Process2(self, handle, target, host):
            ctypes.cast(target, ctypes.POINTER(ctypes.c_ushort)).contents.value = process
            ctypes.cast(host, ctypes.POINTER(ctypes.c_ushort)).contents.value = native
            return True
    monkeypatch.setattr(verifier, "_architecture_api", Api)
    assert verifier._process_machine() == expected


@pytest.mark.parametrize("edit", [
    lambda r: r.update(extra=True), lambda r: r.update(schema_version=True),
    lambda r: r.update(contract_digest="mutable"), lambda r: r.update(tree_digest="f" * 64),
    lambda r: r["recipe"].update(python_version="3.12.1"), lambda r: r["recipe"].update(bits=True),
    lambda r: r["recipe"].update(implementation="pypy"), lambda r: r["recipe"].update(abi_tag="cp310"),
    lambda r: r["recipe"].update(platform_tag="win32"), lambda r: r["recipe"].update(strategy="venv"),
    lambda r: r["recipe"]["sys_path"].append("ambient"),
    lambda r: r["recipe"]["imports"][0].update(name="pkg.nested"),
    lambda r: r["recipe"]["imports"][0].update(command="run"),
    lambda r: r["recipe"]["imports"][0].update(origin_path="../outside.py"),
    lambda r: r["recipe"]["distributions"][0].update(version="latest"),
    lambda r: r["recipe"]["distributions"].append(deepcopy(r["recipe"]["distributions"][0])),
    lambda r: r.update(cache_root=r["runtime_root"]),
])
def test_strict_request_schema_fails_before_import_or_cache_creation(tmp_path, monkeypatch, edit):
    _, request = fixture(tmp_path)
    edit(request)
    calls = []
    monkeypatch.setattr(verifier, "_imports", lambda *_: calls.append(True))
    with pytest.raises(verifier.VerificationError):
        verifier.verify(*write_request(tmp_path, request))
    assert not calls and not Path(request["temp_root"]).exists()


@pytest.mark.parametrize("data", [b'{"x":1,"x":2}', b'{"x":NaN}', b"\xff", b"[" * 2000])
def test_ambiguous_json_is_rejected(tmp_path, data):
    path = tmp_path / "bad-request.json"
    path.write_bytes(data)
    with pytest.raises(verifier.VerificationError, match="INVALID_REQUEST_JSON"):
        verifier.verify(str(path), hashlib.sha256(data).hexdigest())


def test_unpinned_or_replaced_request_is_rejected_before_tree_access(tmp_path):
    _, request = fixture(tmp_path)
    path, digest = write_request(tmp_path, request)
    with pytest.raises(verifier.VerificationError, match="INVALID_REQUEST_DIGEST"):
        verifier.verify(path, "main")
    Path(path).write_bytes(b"{}")
    with pytest.raises(verifier.VerificationError, match="REQUEST_BYTES_MISMATCH"):
        verifier.verify(path, digest)


@pytest.mark.parametrize("change", ["file", "extra", "missing", "extra-directory"])
def test_exact_tree_bytes_and_inventory_precede_imports(tmp_path, monkeypatch, change):
    root, request = fixture(tmp_path)
    if change == "file":
        (root / "runtime/python.exe").write_bytes(b"changed")
    elif change == "missing":
        (root / "runtime/python.exe").unlink()
    elif change == "extra":
        (root / "runtime/extra.py").write_bytes(b"extra")
    else:
        (root / "site/extra").mkdir()
    calls = []
    monkeypatch.setattr(verifier, "_imports", lambda *_: calls.append(True))
    with pytest.raises(verifier.VerificationError):
        verifier.verify(*write_request(tmp_path, request))
    assert not calls and not Path(request["cache_root"]).exists()


@pytest.mark.parametrize("name", ["hook.pth", "sitecustomize.py", "usercustomize.pyd", "package.pyc", "python310._pth"])
def test_hooks_customizations_and_bytecode_are_never_admitted(tmp_path, monkeypatch, name):
    root, request = fixture(tmp_path)
    (root / "site" / name).write_bytes(b"inert")
    record_for(root)
    refresh(request, root)
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError, match="INVALID_TREE"):
        verifier.verify(*write_request(tmp_path, request))


@pytest.mark.parametrize("field,value", [("version", "3.11.8"), ("bits", 32), ("cache_tag", "cpython-310"),
    ("abi_tag", "cp310"), ("platform_tag", "linux_x86_64"), ("implementation", "pypy"),
    ("releaselevel", "candidate"), ("isolated", False), ("no_user_site", False), ("no_site", False),
    ("dont_write_bytecode", False), ("prefixes", ["ambient"] * 4), ("sys_path", ["ambient"]), ("executable", "ambient")])
def test_exact_interpreter_identity_and_startup_isolation_gate_imports(tmp_path, monkeypatch, field, value):
    _, request = fixture(tmp_path)
    identity = target_identity(request)
    identity[field] = value
    monkeypatch.setattr(verifier, "_python_identity", lambda: identity)
    with pytest.raises(verifier.VerificationError, match="PYTHON_ENVIRONMENT_MISMATCH"):
        verifier.verify(*write_request(tmp_path, request))
    assert PACKAGE not in sys.modules and not Path(request["cache_root"]).exists()


def test_invalid_derived_path_semantics_rejected_even_when_pinned_hash_matches(tmp_path, monkeypatch):
    root, request = fixture(tmp_path)
    (root / "runtime/python311._pth").write_bytes(b"python311.zip\n.\n../site\nimport site\n")
    refresh(request, root)
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError, match="INVALID_EMBEDDED_PATH_FILE"):
        verifier.verify(*write_request(tmp_path, request))


@pytest.mark.parametrize("change", ["name", "version", "duplicate-name", "unowned", "record-hash", "record-escape"])
def test_distribution_metadata_record_and_complete_ownership_match_tree(tmp_path, monkeypatch, change):
    root, request = fixture(tmp_path)
    if change in ("name", "version", "duplicate-name"):
        data = (root / DIST / "METADATA").read_bytes()
        if change == "name":
            data = data.replace(NAME.encode(), b"other-distribution")
        elif change == "version":
            data = data.replace(b"Version: 1.0", b"Version: 2.0")
        else:
            data = data.replace(b"Name:", b"Name: duplicate\nName:")
        (root / DIST / "METADATA").write_bytes(data)
        record_for(root)
    elif change == "unowned":
        (root / "site/unowned.py").write_bytes(b"inert")
    elif change == "record-hash":
        data = (root / DIST / "RECORD").read_bytes().replace(b"sha256=", b"sha512=", 1)
        (root / DIST / "RECORD").write_bytes(data)
    else:
        (root / DIST / "RECORD").write_bytes(b"../runtime/python.exe,,\n")
    refresh(request, root)
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError):
        verifier.verify(*write_request(tmp_path, request))
    assert PACKAGE not in sys.modules


@pytest.mark.parametrize("variable", ["HF_TOKEN", "OPENAI_API_KEY", "PYTHONPATH", "TORCH_HOME", "TEMP", "USERPROFILE",
    "PRIVATE_ENGINE_SECRET", "AWS_ACCESS_KEY_ID", "AZURE_OPENAI_KEY"])
def test_ambient_tokens_and_state_paths_are_refused_before_import(tmp_path, monkeypatch, variable):
    _, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    monkeypatch.setenv(variable, "ambient-private-fixture")
    with pytest.raises(verifier.VerificationError, match="AMBIENT_"):
        verifier.verify(*write_request(tmp_path, request))
    assert PACKAGE not in sys.modules and not Path(request["cache_root"]).exists()


def test_existing_cache_is_preserved_and_new_cache_paths_are_initialized_before_import(tmp_path, monkeypatch):
    _, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    cache = Path(request["cache_root"])
    cache.mkdir()
    marker = cache / "unrelated"
    marker.write_bytes(b"preserved")
    with pytest.raises(verifier.VerificationError, match="FRESH_CACHE_REQUIRED"):
        verifier.verify(*write_request(tmp_path, request))
    assert marker.read_bytes() == b"preserved" and PACKAGE not in sys.modules


@pytest.mark.parametrize("which", ["cache_root", "temp_root"])
def test_native_fresh_directory_creation_preserves_preexisting_plain_bytes(tmp_path, monkeypatch, which):
    if os.name != "nt":
        pytest.skip("Atomic native Windows directory creation")
    _, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    existing = Path(request[which])
    existing.mkdir()
    marker = existing / "preexisting-token-fixture"
    marker.write_bytes(b"preserved existing synthetic state")
    with pytest.raises(verifier.VerificationError, match="FRESH_CACHE_REQUIRED"):
        verifier.verify(*write_request(tmp_path, request))
    assert marker.read_bytes() == b"preserved existing synthetic state"
    assert PACKAGE not in sys.modules and not verifier._RETAINED


def test_native_create_holds_original_leaf_before_python_admission_and_denies_replacement(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Atomic native Windows directory creation")
    selected = tmp_path / "selected-fresh-cache"
    moved = tmp_path / "moved-owned-cache"
    foreign = tmp_path / "preexisting-cache-tree"
    foreign.mkdir()
    marker = foreign / "preexisting-token-fixture"
    marker.write_bytes(b"existing synthetic bytes")
    original = verifier._directory_api
    calls = []
    def api():
        real = original()
        class Wrapper:
            def __getattr__(self, name):
                return getattr(real, name)
            def NtCreateFile(self, output, access, attributes, status, allocation, flags, share, disposition,
                             options, ea, ea_size):
                attrs = ctypes.cast(attributes, ctypes.POINTER(verifier._ObjectAttributes)).contents
                assert access == 0x100081 and share == 1 and disposition == 2 and flags == 0x10
                assert options == 0x200021 and attrs.root == owner.by_path[tmp_path].handle
                result = real.NtCreateFile(output, access, attributes, status, allocation, flags, share,
                                           disposition, options, ea, ea_size)
                assert result == 0
                assert ctypes.cast(status, ctypes.POINTER(verifier._IoStatus)).contents.information == 2
                handle = ctypes.cast(output, ctypes.POINTER(verifier.wintypes.HANDLE)).contents.value
                calls.append(handle)
                # NtCreateFile already owns the leaf, before Python adopts output.
                with pytest.raises(OSError):
                    selected.rename(moved)
                with pytest.raises(OSError):
                    os.replace(foreign, selected)
                return result
        return Wrapper()
    monkeypatch.setattr(verifier, "_directory_api", api)
    owner = verifier.VerificationLease()
    try:
        pin = owner.create_directory(selected)
        assert pin.handle == calls[0] and pin.current_identity() == pin.identity
        assert not tuple(selected.iterdir()) and not moved.exists()
        assert marker.read_bytes() == b"existing synthetic bytes"
    finally:
        assert owner.close()
    assert selected.is_dir() and marker.read_bytes() == b"existing synthetic bytes"


def test_created_cache_validation_failure_retains_raw_native_handle_and_ancestry(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Atomic native Windows directory creation")
    _, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    original = verifier._directory_api
    handles, refused = [], []
    marker = Path(request["cache_root"]) / "unknown-created-byte-fixture"
    def api():
        real = original()
        class Wrapper:
            def __getattr__(self, name):
                return getattr(real, name)
            def NtCreateFile(self, *args):
                result = real.NtCreateFile(*args)
                if result == 0:
                    handles.append(ctypes.cast(args[0], ctypes.POINTER(verifier.wintypes.HANDLE)).contents.value)
                    marker.write_bytes(b"unknown synthetic bytes survive cleanup")
                return result
            def GetFileInformationByHandle(self, handle, information):
                if handle in handles:
                    return False
                return real.GetFileInformationByHandle(handle, information)
            def CloseHandle(self, handle):
                if handle in handles and not refused:
                    refused.append(handle)
                    return False
                return real.CloseHandle(handle)
        return Wrapper()
    monkeypatch.setattr(verifier, "_directory_api", api)
    with pytest.raises(verifier.VerificationError, match="PIN_IDENTITY_CHANGED") as failure:
        verifier.verify(*write_request(tmp_path, request))
    owner, = failure.value.retained_owners
    assert owner.cleanup_pending and id(owner) in verifier._RETAINED
    assert owner.by_path[Path(request["cache_root"])].handle == handles[0]
    assert owner.by_path[tmp_path].handle is not None and PACKAGE not in sys.modules
    assert owner.retry_cleanup() and not owner.cleanup_pending and not verifier._RETAINED
    assert marker.read_bytes() == b"unknown synthetic bytes survive cleanup"


def test_successful_native_open_status_cannot_substitute_for_new_directory_creation(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Atomic native Windows directory creation")
    selected = tmp_path / "selected-fresh-cache"
    original = verifier._directory_api
    def api():
        real = original()
        class Wrapper:
            def __getattr__(self, name):
                return getattr(real, name)
            def NtCreateFile(self, *args):
                result = real.NtCreateFile(*args)
                if result == 0:
                    ctypes.cast(args[3], ctypes.POINTER(verifier._IoStatus)).contents.information = 1
                return result
        return Wrapper()
    monkeypatch.setattr(verifier, "_directory_api", api)
    owner = verifier.VerificationLease()
    try:
        with pytest.raises(verifier.VerificationError, match="DIRECTORY_CREATE_FAILED"):
            owner.create_directory(selected)
        assert owner.by_path[selected].handle is not None
    finally:
        assert owner.close()
    assert selected.is_dir()


def test_exact_windows_files_and_ancestry_stay_pinned_through_controlled_import(tmp_path, monkeypatch):
    root, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    original = verifier._imports
    def checking(value):
        expected = verifier.environment_variables(value["cache_root"], value["temp_root"])
        assert all(os.environ[key] == wanted for key, wanted in expected.items())
        assert os.environ["HF_HUB_OFFLINE"] == os.environ["TRANSFORMERS_OFFLINE"] == "1"
        if os.name == "nt":
            with pytest.raises(OSError):
                (root / "runtime/python.exe").write_bytes(b"cannot replace pinned bytes")
            with pytest.raises(OSError):
                root.rename(tmp_path / "replaced-environment")
        return original(value)
    monkeypatch.setattr(verifier, "_imports", checking)
    assert verifier.verify(*write_request(tmp_path, request))["success"]


def test_new_inventory_after_import_is_rejected(tmp_path, monkeypatch):
    root, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    original = verifier._imports
    def mutate(value):
        result = original(value)
        (root / "site/new-unowned.py").write_bytes(b"inert new file")
        return result
    monkeypatch.setattr(verifier, "_imports", mutate)
    with pytest.raises(verifier.VerificationError, match="TREE_INVENTORY_MISMATCH"):
        verifier.verify(*write_request(tmp_path, request))


def test_incidental_python_and_native_stdout_goes_to_stderr_only(tmp_path, monkeypatch, capfd):
    _, request = fixture(tmp_path, code=b"import os\nprint('python fixture noise')\nos.write(1, b'native fixture noise\\n')\n")
    mock_target(monkeypatch, request)
    path, digest = write_request(tmp_path, request)
    assert verifier.main(["--request", path, "--request-sha256", digest]) == 0
    output = capfd.readouterr()
    assert len(output.out.splitlines()) == 1 and json.loads(output.out)["success"]
    assert "python fixture noise" in output.err and "native fixture noise" in output.err


def test_controlled_import_failure_hides_package_exception_text(tmp_path, monkeypatch, capfd):
    _, request = fixture(tmp_path, code=b"raise RuntimeError('private package detail')\n")
    mock_target(monkeypatch, request)
    path, digest = write_request(tmp_path, request)
    assert verifier.main(["--request", path, "--request-sha256", digest]) == 1
    output = capfd.readouterr()
    assert json.loads(output.out)["error"] == "CONTROLLED_IMPORT_FAILED"
    assert "private" not in output.out + output.err


def test_import_cannot_change_final_python_path_evidence(tmp_path, monkeypatch):
    _, request = fixture(tmp_path, code=b"import sys\nsys.path.append('ambient fixture path')\n")
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError, match="PYTHON_ENVIRONMENT_MISMATCH"):
        verifier.verify(*write_request(tmp_path, request))


def test_import_cannot_publish_a_forged_origin(tmp_path, monkeypatch):
    _, request = fixture(tmp_path, code=b"__spec__.origin = 'ambient fixture origin'\n")
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError, match="IMPORT_ORIGIN_MISMATCH"):
        verifier.verify(*write_request(tmp_path, request))


def test_ambiguous_module_and_package_are_rejected_before_either_imports(tmp_path, monkeypatch):
    root, request = fixture(tmp_path)
    (root / "site" / (PACKAGE + ".py")).write_bytes(b"raise RuntimeError('ambiguous code must not run')\n")
    record_for(root)
    refresh(request, root)
    mock_target(monkeypatch, request)
    with pytest.raises(verifier.VerificationError, match="AMBIGUOUS_IMPORT_ORIGIN"):
        verifier.verify(*write_request(tmp_path, request))
    assert PACKAGE not in sys.modules and not Path(request["cache_root"]).exists()


def test_spec_origin_is_checked_before_package_code_runs(tmp_path, monkeypatch):
    _, request = fixture(tmp_path, code=b"raise RuntimeError('must not execute before spec admission')\n")
    mock_target(monkeypatch, request)
    monkeypatch.setattr(importlib.util, "find_spec", lambda _: SimpleNamespace(
        origin="ambient candidate", submodule_search_locations=[]))
    with pytest.raises(verifier.VerificationError, match="IMPORT_ORIGIN_MISMATCH"):
        verifier.verify(*write_request(tmp_path, request))
    assert PACKAGE not in sys.modules


def test_declared_dependency_imported_by_another_declared_package_keeps_exact_origins(tmp_path, monkeypatch):
    dependent = "_amika_verify_dependency"
    root, request = fixture(tmp_path, code=("import " + dependent + "\n").encode())
    (root / "site" / (dependent + ".py")).write_bytes(b"VALUE = 2\n")
    record_for(root)
    refresh(request, root)
    request["recipe"]["imports"].append({"name": dependent, "origin_path": "site/" + dependent + ".py", "package_paths": []})
    mock_target(monkeypatch, request)
    assert verifier.verify(*write_request(tmp_path, request))["imports"] == request["recipe"]["imports"]


def test_preexisting_ambient_module_cannot_be_used_as_import_evidence(tmp_path, monkeypatch):
    _, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    monkeypatch.setitem(sys.modules, PACKAGE, SimpleNamespace(__file__="ambient"))
    with pytest.raises(verifier.VerificationError, match="IMPORT_ALREADY_LOADED"):
        verifier.verify(*write_request(tmp_path, request))


def test_hardlinked_bytes_are_rejected(tmp_path):
    root, request = fixture(tmp_path)
    os.link(root / "runtime/python.exe", tmp_path / "unrelated-hardlink")
    with pytest.raises(verifier.VerificationError, match="PIN_FAILED"):
        verifier.verify(*write_request(tmp_path, request))


def test_child_close_refusal_retains_native_owner_for_explicit_retry(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Native Windows handle refusal")
    _, request = fixture(tmp_path)
    mock_target(monkeypatch, request)
    original = verifier._kernel_api
    refused = []
    def api():
        real = original()
        class Wrapper:
            def __getattr__(self, name):
                return getattr(real, name)
            def CloseHandle(self, handle):
                if not refused:
                    refused.append(handle)
                    return False
                return real.CloseHandle(handle)
        return Wrapper()
    monkeypatch.setattr(verifier, "_kernel_api", api)
    with pytest.raises(verifier.VerificationError, match="PIN_CLEANUP_PENDING") as failure:
        verifier.verify(*write_request(tmp_path, request))
    owner, = failure.value.retained_owners
    assert owner.cleanup_pending and id(owner) in verifier._RETAINED
    assert owner.retry_cleanup() and not owner.cleanup_pending and not verifier._RETAINED
