from dataclasses import FrozenInstanceError, replace
import ctypes
import csv
import hashlib
import io
import os
from pathlib import Path
import subprocess
import stat
import threading
import time
from types import SimpleNamespace
import zipfile

import pytest

from amika.setup import engine_environment as environment
from amika.setup.engine_contract import ContractFile, ContractLicense, EngineContractError
from amika.setup.engine_manifest import canonical_digest
from amika.setup.engine_environment import (EnvironmentError, EnvironmentInput,
    admit_environment, derive_environment_recipe, materialize_environment, open_environment)
from test_engine_contract import fixture_contract
from test_engine_wheels import wheel_fixture


def test_environment_hash_bounds_small_reads_and_still_checks_eof():
    class RecordingStream(io.BytesIO):
        def __init__(self, raw):
            super().__init__(raw)
            self.requests = []

        def read(self, size):
            self.requests.append(size)
            return super().read(size)

    raw = b"small fixture"
    stream = RecordingStream(raw)
    assert environment._hash_stream(stream, len(raw)) == (hashlib.sha256(raw).hexdigest(), len(raw))
    assert stream.requests == [len(raw) + 1, 1]
    for changed in (raw[:-1], raw + b"extra"):
        with pytest.raises(EnvironmentError, match="ENVIRONMENT_SOURCE_CHANGED"):
            environment._hash_stream(RecordingStream(changed), len(raw))


def environment_fixture(tmp_path, *, runtime_additions=(), wheel_additions=None, nested_additions=()):
    contract, components = fixture_contract()
    by_id = {component.id: component for component in components}
    root = "runtime/bge/python"
    nested = io.BytesIO()
    with zipfile.ZipFile(nested, "w") as archive:
        archive.writestr("encodings/__init__.py", b"inert standard library fixture")
        archive.writestr("os.py", b"inert standard library fixture")
        for name, data in nested_additions:
            archive.writestr(name, data)
    runtime = {"python.exe": b"inert executable never run", "python311.dll": b"inert native library",
               "python311.zip": nested.getvalue(), "python311._pth": b"python311.zip\r\n.\r\n\r\n#import site\r\n",
               "LICENSE.txt": b"fixture license", **dict(runtime_additions)}
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as embedded:
        for name, data in runtime.items():
            embedded.writestr(name, data)
    raw = archive.getvalue()
    python_path = tmp_path / "selected-embedded.blob"
    python_path.write_bytes(raw)
    by_id["python"] = replace(by_id["python"], destination=root, sha256=hashlib.sha256(raw).hexdigest(),
                              size_bytes=len(raw), version="3.11.9")

    def file(name):
        raw = runtime[name]
        return ContractFile(root + "/" + name, hashlib.sha256(raw).hexdigest(), len(raw), "python")

    python = replace(contract.python, environment_strategy="offline_embedded", executable=file("python.exe"),
                     stdlib_files=(file("python311.zip"), file("python311._pth")),
                     native_files=(file("python311.dll"),))
    inputs, distributions = [EnvironmentInput("python", python_path)], []
    for descriptor in contract.wheels:
        directory = tmp_path / ("source-" + descriptor.name)
        directory.mkdir()
        additions = (wheel_additions or {}).get(descriptor.name, ())
        path, spec = wheel_fixture(directory, name=descriptor.name, version=descriptor.version, additions=additions)
        component = by_id[descriptor.component_id]
        by_id[component.id] = replace(component, sha256=spec.sha256, size_bytes=spec.size_bytes)
        distributions.append(replace(descriptor, metadata_sha256=spec.metadata_sha256,
            wheel_metadata_sha256=spec.wheel_metadata_sha256, record_sha256=spec.record_sha256,
            requires_python=">=3.11"))
        inputs.append(EnvironmentInput(component.id, path))
    contract = replace(contract, python=python, wheels=tuple(distributions))
    return contract, tuple(by_id[component.id] for component in components), tuple(inputs)


def derive(tmp_path, **kwargs):
    contract, components, inputs = environment_fixture(tmp_path, **kwargs)
    recipe = derive_environment_recipe(contract, components, inputs=inputs)
    return recipe, inputs


def cleanup_stage(owner):
    """Allow native file sharing to settle while retaining the original owner."""
    deadline = time.monotonic() + 10
    while not owner.retry_cleanup():
        remaining = deadline - time.monotonic()
        assert remaining > 0, "Expected fixture stage cleanup remained pending"
        time.sleep(min(.01, remaining))
    return True


def preflight_stage_delete(owner):
    """Check exact fixture DELETE reads without requesting file disposition."""
    original_ids, parents = owner.identities(), owner.parents
    assert parents is not None
    deadline = time.monotonic() + 10
    for name, owned in owner.files.items():
        while True:
            ctypes.set_last_error(0)
            handle = owner.api.CreateFileW(str(owner.root / name), 0x80000000 | 0x10000,
                                           0, None, 3, 0x00200000, None)
            failure = ctypes.get_last_error()
            if handle not in (None, ctypes.c_void_p(-1).value):
                break
            remaining = deadline - time.monotonic()
            assert failure == 32 and remaining > 0, (name, failure)
            time.sleep(min(.01, remaining))
        reader = environment.WheelReadOwner(owner.api)
        reader.handle = handle
        try:
            info = environment._information(owner.api, handle)
            assert environment._identity(info) == owned.identity
            reader.size = (info.size_high << 32) | info.size_low
            reader.identity = environment._native_identity(info)
            assert environment._hash_stream(reader) == owned.expected
        finally:
            assert reader.retry_cleanup()
    assert owner.parents is parents and owner.identities() == original_ids


def wait_for_pending_cleanup(owner):
    """Reach an injected close failure after unrelated native sharing settles."""
    deadline = time.monotonic() + 10
    while not owner.pending:
        remaining = deadline - time.monotonic()
        assert remaining > 0, "Injected fixture cleanup did not retain its handle"
        time.sleep(min(.01, remaining))
        assert not owner.retry_cleanup(), "Injected fixture cleanup unexpectedly succeeded"


def test_recipe_is_complete_deterministic_immutable_and_copy_only(tmp_path):
    recipe, inputs = derive(tmp_path)
    second = derive_environment_recipe(recipe.contract, recipe.components, inputs=inputs)
    assert recipe == second and recipe.digest == second.digest
    assert recipe.tree_digest == second.tree_digest
    assert any(file.path == "runtime/LICENSE.txt" for file in recipe.files)
    pth = next(file for file in recipe.files if file.path == "runtime/python311._pth")
    assert pth.derived_bytes == environment.PATH_CONFIG
    assert pth.sha256 != pth.source_sha256
    assert len(recipe.distributions) == 7 and not recipe.wire()["interpreter_verified"]
    wire = recipe.wire()
    wire["sources"][0]["sha256"] = "changed"
    assert recipe.wire()["sources"][0]["sha256"] != "changed"
    with pytest.raises(FrozenInstanceError):
        recipe.python_version = "3.12"


@pytest.mark.parametrize("mutation,code", [
    (None, None), ("hash", "ENVIRONMENT_WHEEL_TERMS_CHANGED"),
    ("size", "ENVIRONMENT_WHEEL_TERMS_CHANGED"), ("case", "ENVIRONMENT_WHEEL_TERMS_CHANGED"),
    ("member", "WHEEL_TERMS_PATH_INVALID"), ("owner", "WHEEL_TERMS_OWNER_MISMATCH"),
    ("url", "WHEEL_TERMS_SOURCE_MISMATCH"),
])
def test_wheel_terms_bind_case_exact_record_member_to_its_distribution(tmp_path, mutation, code):
    path = "transformers-1.0.0.dist-info/licenses/LICENSE.txt"
    raw = b"Fixture license terms"
    contract, components, inputs = environment_fixture(tmp_path,
        wheel_additions={"transformers": ((path, raw),)})
    descriptor = contract.wheels[-1]
    component = next(item for item in components if item.id == descriptor.component_id)
    member = path.lower() if mutation == "case" else path
    if mutation == "member":
        member = path.replace("LICENSE.txt", "METADATA")
    terms_file = ContractFile(f"{component.destination}/{member}",
        "f" * 64 if mutation == "hash" else hashlib.sha256(raw).hexdigest(),
        len(raw) + (mutation == "size"), component.id)
    license = ContractLicense("transformers-terms", "Fixture terms",
                              component.license_url if mutation == "url" else component.url, terms_file)
    owner = 0 if mutation == "owner" else len(contract.wheels) - 1
    wheels = tuple(replace(item, license_ids=(*item.license_ids, license.id)) if i == owner
                   else item for i, item in enumerate(contract.wheels))
    contract = replace(contract, licenses=(*contract.licenses, license), wheels=wheels)
    if code is None:
        recipe = derive_environment_recipe(contract, components, inputs=inputs)
        file = next(file for file in recipe.files if file.path == f"site/{path}")
        assert file.sha256 == terms_file.sha256 and file.size_bytes == terms_file.size_bytes
    else:
        error = EnvironmentError if code.startswith("ENVIRONMENT_") else EngineContractError
        with pytest.raises(error, match=code):
            derive_environment_recipe(contract, components, inputs=inputs)


@pytest.mark.parametrize("changed", [False, True])
def test_embedded_python_terms_are_checked_against_the_exact_archive(tmp_path, changed):
    contract, components, inputs = environment_fixture(tmp_path)
    source = next(item for item in components if item.id == contract.python.component_id)
    raw = b"fixture license"
    terms = ContractFile(source.destination + "/LICENSE.txt",
                         hashlib.sha256(raw if not changed else raw.upper()).hexdigest(),
                         len(raw), source.id)
    license = ContractLicense("cpython", source.license_name, source.license_url, terms)
    contract = replace(contract, licenses=(*contract.licenses, license))
    if changed:
        with pytest.raises(EnvironmentError, match="ENVIRONMENT_PYTHON_FILE_CHANGED"):
            derive_environment_recipe(contract, components, inputs=inputs)
    else:
        recipe = derive_environment_recipe(contract, components, inputs=inputs)
        member = next(item for item in recipe.files if item.path == "runtime/LICENSE.txt")
        assert member.sha256 == terms.sha256


def test_materialization_re_admission_and_explicit_complete_cleanup(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    archives = []
    copying = False
    create_directories = environment.EnvironmentStageOwner.create_directories
    open_archive = zipfile.ZipFile

    def begin_copy(owner, *args):
        nonlocal copying
        create_directories(owner, *args)
        copying = True

    def count_archive(source, *args, **kwargs):
        if copying:
            archives.append(source)
        return open_archive(source, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(environment.EnvironmentStageOwner, "create_directories", begin_copy)
        patch.setattr(zipfile, "ZipFile", count_archive)
        result = materialize_environment(recipe, inputs, stage=tmp_path / "fresh-stage")
    assert result.receipt == admit_environment(recipe, result.root, inputs=inputs)
    assert not result.receipt.interpreter_verified and not result.receipt.activated
    assert (result.root / "runtime/python311._pth").read_bytes() == environment.PATH_CONFIG
    lease = open_environment(recipe, result.root, inputs=inputs)
    assert lease.verify() == result.receipt
    lease.close()
    assert cleanup_stage(result.owner) and not result.owner.cleanup_pending
    assert not result.root.exists()
    assert len(archives) == len(set(archives)) == len(inputs)


def test_fresh_stage_collision_preserves_preexisting_bytes(tmp_path):
    recipe, inputs = derive(tmp_path)
    stage = tmp_path / "occupied"
    stage.mkdir()
    unknown = stage / "unknown.bin"
    unknown.write_bytes(b"preserve")
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_STAGE_EXISTS") as caught:
        materialize_environment(recipe, inputs, stage=stage)
    for owner in caught.value.retained_owners:
        assert cleanup_stage(owner)
    assert unknown.read_bytes() == b"preserve"


def test_relocated_record_is_derived_from_exact_effective_wheel_members(tmp_path):
    recipe, inputs = derive(tmp_path, wheel_additions={"torch": (
        ("torch-1.0.0.data/purelib/shared_namespace/torch_data.py", b"inert"),)})
    file = next(file for file in recipe.files if file.path == "site/shared_namespace/torch_data.py")
    assert file.member == "torch-1.0.0.data/purelib/shared_namespace/torch_data.py"
    distribution = next(distribution for distribution in recipe.distributions if distribution.name == "torch")
    record = next(file for file in recipe.files if file.path == distribution.record_path)
    assert b"shared_namespace/torch_data.py" in record.derived_bytes
    assert b".data/purelib/" not in record.derived_bytes
    assert record.sha256 != distribution.source_record_sha256
    result = materialize_environment(recipe, inputs, stage=tmp_path / "fresh-stage")
    assert (result.root / file.path).read_bytes() == b"inert"
    assert cleanup_stage(result.owner)


def test_unknown_destination_bytes_survive_failed_admission_and_cleanup(tmp_path):
    recipe, inputs = derive(tmp_path)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "fresh-stage")
    unknown = result.root / "site/unknown.bin"
    unknown.write_bytes(b"preserve")
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_INVENTORY_CHANGED"):
        admit_environment(recipe, result.root, inputs=inputs)
    assert not result.owner.retry_cleanup() and unknown.read_bytes() == b"preserve"
    assert (result.root / "runtime/python.exe").exists()
    unknown.unlink()
    assert cleanup_stage(result.owner)


@pytest.mark.parametrize("where,name", [("runtime", "extra.pth"), ("runtime", "python._pth"),
    ("runtime", "sitecustomize.py"), ("runtime", "usercustomize/__init__.py"),
    ("nested", "sitecustomize.py"), ("nested", "usercustomize.py"), ("nested", "bad.pth"),
    ("wheel", "torch/hidden.pth"), ("wheel", "sitecustomize.py"), ("wheel", "usercustomize.py")])
def test_runtime_nested_zip_and_wheel_import_hooks_fail_before_writes(tmp_path, where, name):
    options = {"runtime_additions": (), "nested_additions": (), "wheel_additions": {}}
    if where == "runtime":
        options["runtime_additions"] = ((name, b"inert"),)
    elif where == "nested":
        options["nested_additions"] = ((name, b"inert"),)
    else:
        options["wheel_additions"] = {"torch": ((name, b"inert"),)}
    contract, components, inputs = environment_fixture(tmp_path, **options)
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_IMPORT_HOOK"):
        derive_environment_recipe(contract, components, inputs=inputs)
    assert not (tmp_path / "stage").exists()


@pytest.mark.parametrize("additions", [{"torch": (("torch/__init__.py", b"same ownership"),)},
    {"torch": (("same.py", b"identical"),), "transformers": (("same.py", b"identical"),)},
    {"torch": (("x.py", b"one"), ("torch-1.0.0.data/purelib/x.py", b"one"))},
    {"torch": (("torch-1.0.0.data/purelib/x.py", b"one"), ("torch-1.0.0.data/platlib/x.py", b"one"))}])
def test_duplicate_and_cross_wheel_relocation_ownership_is_rejected(tmp_path, additions):
    with pytest.warns(UserWarning) if "torch/__init__.py" in str(additions) else _nullcontext():
        contract, components, inputs = environment_fixture(tmp_path, wheel_additions=additions)
    with pytest.raises(EnvironmentError):
        derive_environment_recipe(contract, components, inputs=inputs)


def _nullcontext():
    from contextlib import nullcontext
    return nullcontext()


def test_explicit_shared_namespace_directories_are_derived_without_duplicate_file_owners(tmp_path):
    recipe, inputs = derive(tmp_path, wheel_additions={"torch": (("namespace/torch.py", b"one"),),
                                                    "transformers": (("namespace/transformers.py", b"two"),)})
    assert recipe.directories.count("site/namespace") == 1
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    assert cleanup_stage(result.owner)


def test_forged_recipe_and_generated_bytes_are_rederived_before_copy_or_admission(tmp_path):
    recipe, inputs = derive(tmp_path)
    pth = next(file for file in recipe.files if file.path == "runtime/python311._pth")
    replacement = replace(pth, derived_bytes=b"import site\n", size_bytes=12,
                          sha256=hashlib.sha256(b"import site\n").hexdigest())
    forged = replace(recipe, files=tuple(replacement if file is pth else file for file in recipe.files))
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_RECIPE_CHANGED"):
        materialize_environment(forged, inputs, stage=tmp_path / "forged-stage")
    assert not (tmp_path / "forged-stage").exists()
    result = materialize_environment(recipe, inputs, stage=tmp_path / "real-stage")
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_RECIPE_CHANGED"):
        admit_environment(forged, result.root, inputs=inputs)
    assert cleanup_stage(result.owner)


def test_original_embedded_file_hashes_and_outer_source_hash_are_required(tmp_path):
    contract, components, inputs = environment_fixture(tmp_path)
    wrong = replace(contract, python=replace(contract.python,
        executable=replace(contract.python.executable, sha256="a" * 64)))
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_PYTHON_FILE_CHANGED"):
        derive_environment_recipe(wrong, components, inputs=inputs)
    recipe = derive_environment_recipe(contract, components, inputs=inputs)
    python = next(item.path for item in inputs if item.component_id == "python")
    with zipfile.ZipFile(python, "a") as archive:
        archive.writestr("unexpected.bin", b"extra")
    with pytest.raises(EnvironmentError):
        materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    assert not (tmp_path / "stage").exists()


def test_no_pip_venv_interpreter_or_artifact_is_executed(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Offline materialization executed a process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(os, "system", forbidden)
    recipe, inputs = derive(tmp_path)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    assert not result.receipt.interpreter_verified and not result.receipt.activated
    assert cleanup_stage(result.owner)


def test_same_byte_replacement_is_preserved_by_original_stage_cleanup_identity(tmp_path):
    recipe, inputs = derive(tmp_path)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    path = result.root / "site/torch/__init__.py"
    saved = tmp_path / "original-owned-file"
    raw = path.read_bytes()
    assert result.owner.release_pins()
    path.rename(saved)
    path.write_bytes(raw)
    assert not result.owner.retry_cleanup()
    assert path.read_bytes() == raw and saved.read_bytes() == raw
    assert result.owner.release_pins()
    path.unlink()
    saved.rename(path)
    assert cleanup_stage(result.owner)


def test_cancelled_partial_copy_retains_original_stage_and_allows_exact_retry(tmp_path, monkeypatch):
    data = b"".join(hashlib.sha256(value.to_bytes(4, "little")).digest() for value in range(65536))
    recipe, inputs = derive(tmp_path, runtime_additions=(("large.bin", data),))
    event = threading.Event()
    original = environment._environment_api().WriteFile
    target = tmp_path / "stage/runtime/large.bin"

    def written(handle, *args):
        result = original(handle, *args)
        if records.get(handle, (None,))[0] == target:
            event.set()
        return result

    records = native_fault(monkeypatch, lambda *_: False, write=written)
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_CANCELLED") as caught:
        materialize_environment(recipe, inputs, stage=tmp_path / "stage", cancel=event)
    owner = caught.value.retained_owners[0]
    assert owner.root.exists() and owner.files["runtime/large.bin"].stream.handle is not None
    assert environment._information(owner.api, owner.files["runtime/large.bin"].stream.handle).size_low == 1024**2
    assert cleanup_stage(owner) and not owner.root.exists()


def native_fault(monkeypatch, predicate, *, create_hook=None, read=None, write=None):
    original = environment._environment_api
    records = {}

    def factory():
        api = original()

        def create(path, *args):
            handle = api.CreateFileW(path, *args)
            records[handle] = (Path(path), args[0])
            return handle

        def directory(output, access, attributes, *args):
            result = api.NtCreateFile(output, access, attributes, *args)
            if result >= 0:
                handle = ctypes.cast(output, ctypes.POINTER(environment.wintypes.HANDLE)).contents.value
                object = ctypes.cast(attributes, ctypes.POINTER(environment._ObjectAttributes)).contents
                name = object.name.contents.buffer
                parent = records[object.root][0]
                records[handle] = (parent / name, access)
                if create_hook:
                    create_hook(parent / name)
            return result

        def close(handle):
            return False if predicate(*records.get(handle, (None, 0))) else api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=create, NtCreateFile=directory, CloseHandle=close,
            GetFileInformationByHandle=api.GetFileInformationByHandle, SetFilePointerEx=api.SetFilePointerEx,
            ReadFile=read or api.ReadFile, WriteFile=write or api.WriteFile,
            FlushFileBuffers=api.FlushFileBuffers, SetFileInformationByHandle=api.SetFileInformationByHandle)

    monkeypatch.setattr(environment, "_environment_api", factory)
    return records


def test_atomic_directory_creation_has_ownership_before_first_identity_capture(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    stage = tmp_path / "stage"
    attempts = []

    def attempted(path):
        if path == stage:
            with pytest.raises(OSError):
                path.rename(tmp_path / "stolen-stage")
            attempts.append(True)

    native_fault(monkeypatch, lambda *_: False, create_hook=attempted)
    result = materialize_environment(recipe, inputs, stage=stage)
    assert attempts == [True] and cleanup_stage(result.owner)


def test_failed_write_close_retains_inputs_and_stage_pins_for_cross_thread_cleanup(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    stage, allow = tmp_path / "stage", threading.Event()
    target = stage / "runtime/python311._pth"
    native_fault(monkeypatch, lambda path, access: path == target and access & 0x40000000 and not allow.is_set())
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_WRITE_CLEANUP") as caught:
        materialize_environment(recipe, inputs, stage=stage)
    owner = caught.value.retained_owners[0]
    assert owner.inputs.cleanup_pending and owner.files["runtime/python311._pth"].stream.handle is not None
    with pytest.raises(OSError):
        stage.rename(tmp_path / "moved-stage")
    assert not owner.retry_cleanup()
    allow.set()
    results = []
    thread = threading.Thread(target=lambda: results.append(cleanup_stage(owner)))
    thread.start()
    thread.join(12)
    assert results == [True] and not stage.exists()


def test_failed_source_readback_still_retains_owned_partial_file_for_explicit_retry(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    original = environment.EnvironmentStageOwner.write

    def failed(owner, owned, member, file, cancel):
        if file.path == "runtime/python.exe":
            # Exact fresh ownership exists even when a provider/native write fails.
            buffer, count = ctypes.create_string_buffer(b"partial"), environment.wintypes.DWORD()
            assert owner.api.WriteFile(owned.stream.handle, buffer, 7, ctypes.byref(count), None)
            raise EnvironmentError("ENVIRONMENT_WRITE")
        return original(owner, owned, member, file, cancel)

    monkeypatch.setattr(environment.EnvironmentStageOwner, "write", failed)
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_WRITE") as caught:
        materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    owner = caught.value.retained_owners[0]
    assert owner.files["runtime/python.exe"].stream.handle is not None
    assert cleanup_stage(owner) and not owner.root.exists()


def test_read_environment_lease_keeps_all_source_and_destination_handles_until_closed(tmp_path):
    recipe, inputs = derive(tmp_path)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    lease = open_environment(recipe, result.root, inputs=inputs)
    with pytest.raises(OSError):
        (result.root / "site/torch/__init__.py").write_bytes(b"changed")
    with pytest.raises(OSError):
        inputs[0].path.write_bytes(b"changed source")
    assert not result.owner.retry_cleanup()
    lease.close()
    assert cleanup_stage(result.owner)


def test_unknown_added_while_read_lease_is_live_invalidates_verification_without_deletion(tmp_path):
    recipe, inputs = derive(tmp_path)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    lease = open_environment(recipe, result.root, inputs=inputs)
    unknown = result.root / "site/unexpected.txt"
    unknown.write_bytes(b"preserve")
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_INVENTORY_CHANGED"):
        lease.verify()
    lease.close()
    assert unknown.read_bytes() == b"preserve"
    unknown.unlink()
    assert cleanup_stage(result.owner)


def test_disk_failure_and_pre_creation_cancellation_do_not_create_stages(tmp_path):
    recipe, inputs = derive(tmp_path)
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_DISK_SPACE"):
        materialize_environment(recipe, inputs, stage=tmp_path / "stage", disk_probe=lambda _: 0)
    cancelled = threading.Event()
    cancelled.set()
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_CANCELLED"):
        materialize_environment(recipe, inputs, stage=tmp_path / "stage", cancel=cancelled)
    assert not (tmp_path / "stage").exists()


def test_inputs_stay_pinned_during_actual_copy_and_re_admission(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    original, observed = environment.EnvironmentStageOwner.write, []

    def checked(owner, owned, member, file, cancel):
        with pytest.raises(OSError):
            inputs[0].path.write_bytes(b"changed source")
        observed.append(file.path)
        return original(owner, owned, member, file, cancel)

    monkeypatch.setattr(environment.EnvironmentStageOwner, "write", checked)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    assert len(observed) == len(recipe.files) and cleanup_stage(result.owner)


def test_failed_environment_read_close_is_reachable_and_cannot_reverify_readiness(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    allow = threading.Event()
    target = result.root / "site/torch/__init__.py"
    native_fault(monkeypatch, lambda path, access: path == target and access == 0x80000000 and not allow.is_set())
    lease = open_environment(recipe, result.root, inputs=inputs)
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_READ_CLEANUP") as caught:
        lease.close()
    assert caught.value.retained_owners == (lease,) and lease.cleanup_pending
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_LEASE_CLOSED"):
        lease.verify()
    with pytest.raises(OSError):
        target.write_bytes(b"changed")
    allow.set()
    assert lease.retry_cleanup()
    assert cleanup_stage(result.owner)


def test_failed_exact_file_delete_close_keeps_stage_ancestry_until_original_handle_closes(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    stage, allow = tmp_path / "stage", threading.Event()
    target = stage / "site/torch/__init__.py"
    allow.set()
    native_fault(monkeypatch, lambda path, access: path == target and access & 0x10000 and not allow.is_set())
    result = materialize_environment(recipe, inputs, stage=stage)
    preflight_stage_delete(result.owner)
    allow.clear()
    assert not result.owner.retry_cleanup()
    wait_for_pending_cleanup(result.owner)
    assert not result.owner.retry_cleanup() and result.owner.pending
    assert result.owner.pending[0].name == "site/torch/__init__.py"
    assert result.owner.parents is not None
    with pytest.raises(OSError):
        stage.rename(tmp_path / "hidden-stage")
    allow.set()
    assert cleanup_stage(result.owner) and not stage.exists()


def test_failed_root_delete_close_preserves_pending_original_identity_and_parent_pins(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path)
    stage, allow = tmp_path / "stage", threading.Event()
    allow.set()
    native_fault(monkeypatch, lambda path, access: path == stage and access & 0x10000 and not allow.is_set())
    result = materialize_environment(recipe, inputs, stage=stage)
    preflight_stage_delete(result.owner)
    allow.clear()
    assert not result.owner.retry_cleanup()
    wait_for_pending_cleanup(result.owner)
    assert result.owner.pending and result.owner.pending[0].name == ""
    assert not result.owner.deleted and result.owner.parents is not None
    allow.set()
    assert cleanup_stage(result.owner) and result.owner.deleted


def test_transient_directory_open_and_disposition_retry_the_original_native_identity(tmp_path, monkeypatch):
    stage = tmp_path / "stage"
    owner = environment.EnvironmentStageOwner(stage, None)
    original_id = owner.directory_ids[""]
    opened, disposed, sleeps = [], [], []
    clock = [0.0]
    original_open = owner.api.CreateFileW
    original_dispose = owner.api.SetFileInformationByHandle

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    def create(path, access, *args):
        if Path(path) == stage and access & 0x10000:
            opened.append(Path(path))
            if len(opened) == 1:
                ctypes.set_last_error(32)
                return ctypes.c_void_p(-1).value
        return original_open(path, access, *args)

    def dispose(handle, *args):
        assert environment._identity(environment._information(owner.api, handle, directory=True)) == original_id
        disposed.append(handle)
        if len(disposed) == 1:
            ctypes.set_last_error(145)
            return False
        return original_dispose(handle, *args)

    monkeypatch.setattr(environment, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(owner.api, "CreateFileW", create)
    monkeypatch.setattr(owner.api, "SetFileInformationByHandle", dispose)
    assert owner.retry_cleanup() and not stage.exists()
    assert opened == [stage, stage] and len(disposed) == 2 and disposed[0] == disposed[1]
    assert sleeps == [.01, .01] and not owner.cleanup_pending


@pytest.mark.parametrize("operation", ["open", "dispose"])
def test_directory_delete_retry_budget_preserves_exact_owners_for_explicit_retry(tmp_path, monkeypatch, operation):
    stage = tmp_path / "stage"
    owner = environment.EnvironmentStageOwner(stage, None)
    original_id = owner.directory_ids[""]
    clock, attempts, sleeps, allow = [0.0], [], [], threading.Event()
    original_open = owner.api.CreateFileW
    original_dispose = owner.api.SetFileInformationByHandle

    def sleep(seconds):
        sleeps.append(seconds)
        clock[0] += seconds

    def create(path, access, *args):
        if operation == "open" and Path(path) == stage and access & 0x10000 and not allow.is_set():
            attempts.append(Path(path))
            ctypes.set_last_error(32)
            return ctypes.c_void_p(-1).value
        return original_open(path, access, *args)

    def dispose(handle, *args):
        if operation == "dispose" and not allow.is_set():
            attempts.append(handle)
            ctypes.set_last_error(145)
            return False
        return original_dispose(handle, *args)

    monkeypatch.setattr(environment, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep))
    monkeypatch.setattr(environment, "DIRECTORY_DELETE_RETRY_SECONDS", .02)
    monkeypatch.setattr(owner.api, "CreateFileW", create)
    monkeypatch.setattr(owner.api, "SetFileInformationByHandle", dispose)
    assert not owner.retry_cleanup() and stage.exists() and owner.cleanup_pending
    assert attempts[0] == attempts[1] and len(attempts) == 2 and sleeps == [.01, .01]
    assert owner.directory_ids[""] == original_id and owner.parents is not None
    if operation == "dispose":
        assert len(owner.pending) == 1 and not owner.pending[0].disposed
        assert owner.pending[0].pin.handle == attempts[0]
    else:
        assert not owner.pending
    allow.set()
    assert owner.retry_cleanup() and not stage.exists() and not owner.cleanup_pending


def test_directory_delete_open_retry_keeps_ancestry_pins_against_replacement(tmp_path, monkeypatch):
    stage, saved = tmp_path / "stage", tmp_path / "original-stage"
    owner = environment.EnvironmentStageOwner(stage, None)
    original_id = owner.directory_ids[""]
    original_open = owner.api.CreateFileW
    attempts = []

    def create(path, access, *args):
        if Path(path) == stage and access & 0x10000 and not attempts:
            with pytest.raises(OSError):
                stage.rename(saved)
            attempts.append(True)
            ctypes.set_last_error(32)
            return ctypes.c_void_p(-1).value
        handle = original_open(path, access, *args)
        if Path(path) == stage and access & 0x10000:
            assert environment._identity(environment._information(owner.api, handle, directory=True)) == original_id
        return handle

    monkeypatch.setattr(owner.api, "CreateFileW", create)
    assert owner.retry_cleanup() and not stage.exists() and not saved.exists()
    assert attempts == [True] and not owner.cleanup_pending


def test_fresh_control_lease_atomically_pins_and_allows_children_without_deletion_authority(tmp_path):
    root = tmp_path / "control"
    lease = environment.create_environment_control(root)
    assert lease.identity and lease.cleanup_pending
    child = root / "request.json"
    child.write_bytes(b"inert request")
    reader = environment._open_wheel(child)
    assert reader.read() == b"inert request" and reader.retry_cleanup()
    with pytest.raises(OSError):
        root.rename(tmp_path / "moved-control")
    lease.close()
    assert not lease.cleanup_pending and child.read_bytes() == b"inert request"
    child.unlink()
    root.rmdir()


def test_control_creation_rejects_existing_directory_preserving_all_original_bytes(tmp_path):
    root = tmp_path / "control"
    root.mkdir()
    original = root / "unknown.json"
    original.write_bytes(b"preserve")
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_STAGE_EXISTS"):
        environment.create_environment_control(root)
    assert original.read_bytes() == b"preserve"


def test_control_failed_leaf_close_retains_full_ancestry_and_retries_from_another_thread(tmp_path, monkeypatch):
    root, allow = tmp_path / "control", threading.Event()
    native_fault(monkeypatch, lambda path, _: path == root and not allow.is_set())
    lease = environment.create_environment_control(root)
    child = root / "unknown.txt"
    child.write_bytes(b"preserve")
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_CONTROL_CLEANUP") as caught:
        lease.close()
    assert caught.value.retained_owners == (lease,) and lease.pin.handle is not None
    assert all(pin.handle is not None for pin in lease.parents.handles)
    allow.set()
    results = []
    thread = threading.Thread(target=lambda: results.append(lease.retry_cleanup()))
    thread.start()
    thread.join(10)
    assert results == [True] and not lease.cleanup_pending
    assert child.read_bytes() == b"preserve"
    child.unlink()
    root.rmdir()


def test_read_admission_rejects_changed_source_even_when_copy_tree_receipt_is_valid(tmp_path):
    recipe, inputs = derive(tmp_path)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    source = inputs[-1].path
    raw = source.read_bytes()
    source.write_bytes(raw[:-1] + bytes((raw[-1] ^ 1,)))
    with pytest.raises((EnvironmentError, environment.WheelValidationError)):
        open_environment(recipe, result.root, inputs=inputs)
    source.write_bytes(raw)
    assert cleanup_stage(result.owner)


def data_addition(relative="share/man/man1/isympy.1", content=b".TH ISYMPY 1\n.SH NAME\ninert manual\n", *, wheel="torch"):
    return (f"{wheel}-1.0.0.data/data/{relative}", content)


def test_data_manpage_projection_owns_runtime_member_and_fixed_parent_record(tmp_path):
    name, content = data_addition()
    recipe, inputs = derive(tmp_path, wheel_additions={"torch": ((name, content),)})
    distribution = next(item for item in recipe.distributions if item.name == "torch")
    expected = "runtime/share/man/man1/isympy.1"
    assert distribution.data_paths == (expected,)
    file = next(item for item in recipe.files if item.path == expected)
    assert file.member == name and file.source_sha256 == hashlib.sha256(content).hexdigest()
    assert file.source_size_bytes == file.size_bytes == len(content)
    assert expected not in recipe.python_paths
    assert set(recipe.python_paths) == {item.path for item in recipe.files
                                       if item.component_id == recipe.contract.python.component_id}
    record = next(item for item in recipe.files if item.path == distribution.record_path)
    rows = list(csv.reader(io.StringIO(record.derived_bytes.decode())))
    row = next(row for row in rows if row[0] == "../runtime/share/man/man1/isympy.1")
    assert row[1].startswith("sha256=") and row[2] == str(len(content))
    assert not any(".data/data/" in row[0] for row in rows)
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    assert (result.root / expected).read_bytes() == content
    assert not (result.root / "site/share/man/man1/isympy.1").exists()
    assert admit_environment(recipe, result.root, inputs=inputs) == result.receipt
    assert cleanup_stage(result.owner)


def test_empty_data_ownership_omits_wire_fields_and_preserves_legacy_recipe_digest(tmp_path):
    recipe, _ = derive(tmp_path)
    assert all(not item.data_paths for item in recipe.distributions)
    assert all("data_paths" not in item for item in recipe.wire()["distributions"])
    legacy = recipe.wire()
    legacy["distributions"] = [{key: value for key, value in vars(item).items() if key != "data_paths"}
                               for item in recipe.distributions]
    assert recipe.digest == canonical_digest(legacy)
    assert "python_paths" not in recipe.wire()


def test_data_wire_ownership_is_immutable_and_cannot_claim_cpython_files(tmp_path):
    recipe, inputs = derive(tmp_path, wheel_additions={"torch": (data_addition(),)})
    distribution = next(item for item in recipe.distributions if item.name == "torch")
    with pytest.raises(FrozenInstanceError):
        distribution.data_paths = ("runtime/LICENSE.txt",)
    wire = recipe.wire()
    record = next(item for item in wire["distributions"] if item["name"] == "torch")
    record["data_paths"].append("runtime/LICENSE.txt")
    assert distribution.data_paths == ("runtime/share/man/man1/isympy.1",)
    forged_distribution = replace(distribution, data_paths=("runtime/LICENSE.txt",))
    forged = replace(recipe, distributions=tuple(forged_distribution if item is distribution else item
                                                 for item in recipe.distributions))
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_RECIPE_CHANGED"):
        materialize_environment(forged, inputs, stage=tmp_path / "forged")
    assert not (tmp_path / "forged").exists()


@pytest.mark.parametrize("relative", ["LICENSE.txt", "license.TXT", "LICENSE.txt/manual.1"])
def test_data_cpython_file_and_directory_aliases_fail_even_with_identical_bytes(tmp_path, relative):
    contract, components, inputs = environment_fixture(tmp_path,
        wheel_additions={"torch": (data_addition(relative, b"fixture license"),)})
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_ALIAS"):
        derive_environment_recipe(contract, components, inputs=inputs)


def test_data_collisions_between_wheels_and_file_directory_schemes_are_rejected(tmp_path):
    contract, components, inputs = environment_fixture(tmp_path, wheel_additions={
        "torch": (data_addition("share/item.txt", b"same"),),
        "transformers": (data_addition("share/item.txt", b"same", wheel="transformers"),)})
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_ALIAS"):
        derive_environment_recipe(contract, components, inputs=inputs)


@pytest.mark.parametrize("relative", ["payload.py", "payload.pyw", "payload.pyc", "payload.pyd", "payload.exe",
    "payload.dll", "payload.so.1", "payload.dylib.2", "payload.ps1", "payload.whl", "payload.ｅｘｅ",
    "share/sitecustomize.py", "share/usercustomize/__init__.txt", "share/extra.pth", "share/python._pth",
    "share/pyvenv.cfg", "share/pkg.egg-info/PKG-INFO", "share/pkg.dist-info/METADATA",
    "share/pkg.data/note.txt", "share/__pycache__/note.txt", "share/extra.egg-link"])
def test_executable_import_and_distribution_metadata_data_is_rejected(tmp_path, relative):
    contract, components, inputs = environment_fixture(tmp_path,
        wheel_additions={"torch": (data_addition(relative, b"inert fixture"),)})
    with pytest.raises(EnvironmentError):
        derive_environment_recipe(contract, components, inputs=inputs)


@pytest.mark.parametrize("prefix", [b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe", b"PK\x03\x04", b"PK\x05\x06", b"\xa7\r\r\n", b"#!/usr/bin/python\n"])
def test_neutral_data_names_cannot_hide_executable_payload_prefixes(tmp_path, prefix):
    contract, components, inputs = environment_fixture(tmp_path,
        wheel_additions={"torch": (data_addition("share/neutral.dat", prefix + b"inert"),)})
    with pytest.raises(EnvironmentError):
        derive_environment_recipe(contract, components, inputs=inputs)


def test_unix_executable_data_mode_is_rejected_without_running_payload(tmp_path):
    name, content = data_addition("share/run", b"inert")
    member = zipfile.ZipInfo(name)
    member.external_attr = (stat.S_IFREG | 0o755) << 16
    contract, components, inputs = environment_fixture(tmp_path, wheel_additions={"torch": ((member, content),)})
    with pytest.raises(EnvironmentError):
        derive_environment_recipe(contract, components, inputs=inputs)


def test_fixed_data_projection_does_not_admit_arbitrary_parent_escapes(tmp_path):
    contract, components, inputs = environment_fixture(tmp_path,
        wheel_additions={"torch": (data_addition("../python.exe", b"inert"),)})
    with pytest.raises(EnvironmentError):
        derive_environment_recipe(contract, components, inputs=inputs)
    assert not (tmp_path / "python.exe").exists()


def test_forged_data_record_cannot_claim_runtime_python_ownership(tmp_path):
    recipe, inputs = derive(tmp_path, wheel_additions={"torch": (data_addition(),)})
    distribution = next(item for item in recipe.distributions if item.name == "torch")
    record = next(item for item in recipe.files if item.path == distribution.record_path)
    forged_data = record.derived_bytes.replace(b"../runtime/share/man/man1/isympy.1", b"../runtime/python.exe")
    forged_record = replace(record, derived_bytes=forged_data, size_bytes=len(forged_data),
                            sha256=hashlib.sha256(forged_data).hexdigest())
    forged = replace(recipe, files=tuple(forged_record if item is record else item for item in recipe.files))
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_RECIPE_CHANGED"):
        materialize_environment(forged, inputs, stage=tmp_path / "stage")
    assert not (tmp_path / "stage").exists()


def test_changed_and_unknown_data_bytes_survive_re_admission_and_cleanup_failures(tmp_path):
    recipe, inputs = derive(tmp_path, wheel_additions={"torch": (data_addition(),)})
    result = materialize_environment(recipe, inputs, stage=tmp_path / "stage")
    path = result.root / "runtime/share/man/man1/isympy.1"
    original = path.read_bytes()
    path.write_bytes(b"changed manual")
    with pytest.raises(EnvironmentError):
        admit_environment(recipe, result.root, inputs=inputs)
    assert not result.owner.retry_cleanup() and path.read_bytes() == b"changed manual"
    assert (result.root / "runtime/python.exe").exists()
    path.write_bytes(original)
    unknown = path.parent / "unknown.1"
    unknown.write_bytes(b"preserve")
    assert not result.owner.retry_cleanup() and unknown.read_bytes() == b"preserve"
    unknown.unlink()
    assert cleanup_stage(result.owner)


def test_data_copy_close_failure_retains_exact_stage_and_input_owners(tmp_path, monkeypatch):
    recipe, inputs = derive(tmp_path, wheel_additions={"torch": (data_addition(),)})
    stage, allow = tmp_path / "stage", threading.Event()
    target = stage / "runtime/share/man/man1/isympy.1"
    native_fault(monkeypatch, lambda path, access: path == target and access & 0x40000000 and not allow.is_set())
    with pytest.raises(EnvironmentError, match="ENVIRONMENT_WRITE_CLEANUP") as caught:
        materialize_environment(recipe, inputs, stage=stage)
    owner = caught.value.retained_owners[0]
    assert owner.inputs.cleanup_pending and owner.files["runtime/share/man/man1/isympy.1"].stream.handle is not None
    with pytest.raises(OSError):
        stage.rename(tmp_path / "hidden")
    allow.set()
    assert cleanup_stage(owner) and not stage.exists()
