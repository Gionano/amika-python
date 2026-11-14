"""Static synthetic PE admission and Windows pins; no native SDK execution."""

from contextlib import contextmanager
from dataclasses import FrozenInstanceError, replace
import hashlib
import os
from pathlib import Path
import struct
import sys

import pytest

from amika.avatar import crash_fixture, native_core_admission as admission
from amika.avatar.model import ModelValidationError


EXPORTS = ("csmGetVersion", "csmUpdateModel")


def pe_fixture(*, imports=("KERNEL32.dll",)):
    data = bytearray(4096)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<HH", data, 132, 0x8664, 1)
    struct.pack_into("<HH", data, 148, 240, 0x2022)
    optional = 152
    struct.pack_into("<H", data, optional, 0x20B)
    struct.pack_into("<I", data, optional + 60, 512)
    struct.pack_into("<I", data, optional + 108, 16)
    struct.pack_into("<II", data, optional + 112, 0x1000, 0x180)
    section = optional + 240
    struct.pack_into("<IIII", data, section + 8, 3584, 0x1000, 3584, 512)
    struct.pack_into("<I", data, section + 36, 0x60000020)
    struct.pack_into("<IIIII", data, 512 + 20, 2, 2, 0x1060, 0x1070, 0x1080)
    struct.pack_into("<II", data, 608, 0x1400, 0x1410)
    struct.pack_into("<II", data, 624, 0x10C0, 0x10E0)
    struct.pack_into("<HH", data, 640, 0, 1)
    for offset, symbol in zip((704, 736), EXPORTS, strict=True):
        name = symbol.encode("ascii") + b"\0"
        data[offset:offset + len(name)] = name
    if imports:
        struct.pack_into("<II", data, optional + 120, 0x1200, (len(imports) + 1) * 20)
        for index, name in enumerate(imports):
            name_rva = 0x1300 + index * 128
            struct.pack_into("<IIIII", data, 1024 + index * 20, 0x1500, 0, 0, name_rva, 0x1510)
            encoded = name.encode("ascii") + b"\0"
            offset = name_rva - 0x1000 + 512
            data[offset:offset + len(encoded)] = encoded
    return data


def write_fixture(tmp_path, data=None):
    selected = tmp_path / "reviewed-core.dll"
    data = pe_fixture() if data is None else data
    selected.write_bytes(data)
    return selected, hashlib.sha256(data).hexdigest()


def assert_failure(path, digest, code, exports=EXPORTS):
    with pytest.raises(admission.NativeCoreAdmissionError) as error:
        with admission.pin_admitted_core(path, digest, exports):
            pytest.fail("Invalid fixture was admitted")
    assert error.value.code == code
    assert not str(path) or str(path) not in str(error.value)


def test_admits_reviewed_direct_core_symbols_and_returns_immutable_file_evidence(tmp_path):
    selected, digest = write_fixture(tmp_path)
    with admission.pin_admitted_core(selected, digest, EXPORTS) as artifact:
        assert artifact.sha256 == digest and artifact.size == 4096
        assert artifact.machine == 0x8664
        assert set(EXPORTS) == set(artifact.exports)
        assert artifact.imports == ("KERNEL32.dll",)
        with pytest.raises(FrozenInstanceError):
            artifact.sha256 = "0" * 64
    assert selected.read_bytes() == pe_fixture()


@pytest.mark.parametrize("growth", [False, True])
def test_small_core_admission_respects_allocator_budget_and_rejects_exposed_growth(
        tmp_path, monkeypatch, growth):
    selected, digest = write_fixture(tmp_path)
    read_pin = admission._read_pin
    budget = 8 * 1024

    class BudgetReader:
        def __init__(self, stream):
            self.stream = stream

        def fileno(self):
            return self.stream.fileno()

        def read(self, size=-1):
            if not 0 <= size <= budget:
                raise MemoryError("fixture read allocation exceeds available budget")
            data = self.stream.read(size)
            # Expose an added byte only when the requested read can observe it,
            # while preserving the read contract and original stat evidence.
            if growth and len(data) < size:
                return data + b"x"
            return data

    @contextmanager
    def bounded_pin(path, **options):
        with read_pin(path, **options) as stream:
            yield BudgetReader(stream)

    monkeypatch.setattr(admission, "_read_pin", bounded_pin)
    if growth:
        assert_failure(selected, digest, "core_changed")
    else:
        with admission.pin_admitted_core(selected, digest, EXPORTS) as artifact:
            assert artifact.size == len(pe_fixture())
            assert artifact.sha256 == digest
            assert set(artifact.exports) == set(EXPORTS)
    assert selected.read_bytes() == pe_fixture()


@pytest.mark.parametrize("digest", [None, "", "a" * 63, "A" * 64, "g" * 64, 1])
def test_requires_explicit_lowercase_expected_hash(tmp_path, digest):
    selected, _ = write_fixture(tmp_path)
    assert_failure(selected, digest, "invalid_request")


@pytest.mark.parametrize("exports", [(), [], ("",), ("bad-name",), EXPORTS + EXPORTS,
                                     (None,), ("x" * 129,), ("csmGetVersion",) * 1025])
def test_required_symbol_profile_is_exact_bounded_and_unique(tmp_path, exports):
    selected, digest = write_fixture(tmp_path)
    assert_failure(selected, digest, "invalid_request", exports)


@pytest.mark.parametrize("path", ["reviewed-core.dll", "../core.dll", "", "x\0.dll",
                                  "\ud800.dll", None])
def test_rejects_unselected_paths_before_filesystem_admission(path):
    code = "invalid_request" if path in ("", "x\0.dll", "\ud800.dll", None) else "unsafe_core_path"
    assert_failure(path, "0" * 64, code)


def test_rejects_other_repository_paths_and_traversal(tmp_path, monkeypatch):
    selected, digest = write_fixture(tmp_path)
    monkeypatch.setattr(crash_fixture, "REPOSITORY", tmp_path)
    assert_failure(selected, digest, "unsafe_core_path")
    local = tmp_path / ".local"
    local.mkdir()
    selected, digest = write_fixture(local)
    with admission.pin_admitted_core(selected, digest, EXPORTS):
        pass
    assert_failure(local / "nested" / ".." / selected.name, digest, "unsafe_core_path")
    assert_failure(selected.with_suffix(".pyd"), digest, "unsafe_core_path")


def test_missing_selected_dll_has_safe_failure(tmp_path):
    assert_failure(tmp_path / "missing.dll", "0" * 64, "core_unavailable")


def test_expected_hash_mismatch_prevents_pe_inspection(tmp_path, monkeypatch):
    selected, _ = write_fixture(tmp_path)
    monkeypatch.setattr(admission, "inspect_native_artifact", lambda _: pytest.fail("Hash must be checked first"))
    assert_failure(selected, "0" * 64, "core_hash_mismatch")


@pytest.mark.parametrize("machine", [0x14C, 0xAA64])
def test_only_amd64_native_library_profile_is_admitted(tmp_path, machine):
    data = pe_fixture()
    struct.pack_into("<H", data, 132, machine)
    selected, digest = write_fixture(tmp_path, data)
    assert_failure(selected, digest, "unsupported_core_artifact")


@pytest.mark.parametrize("field,value,code", [
    ("dll_flag", 0x22, "unsupported_core_artifact"),
    ("forwarder", 0x1090, "forwarded_core_export"),
    ("null_export", 0, "invalid_core_artifact"),
    ("invalid_ordinal", 2, "invalid_core_artifact"),
    ("data_export", 0x40000040, "invalid_core_artifact"),
    ("unmapped_export", 0x9000, "invalid_core_artifact"),
    ("function_count", 1025, "invalid_core_artifact"),
    ("missing_functions", 0, "invalid_core_artifact"),
    ("functions_rva", 0x9000, "invalid_core_artifact"),
    ("ordinals_rva", 0x9000, "invalid_core_artifact"),
    ("section_alias", 0, "invalid_core_artifact"),
    ("delay_import", 0x1200, "unsupported_core_dependency"),
    ("delay_size", 40, "unsupported_core_dependency"),
])
def test_required_exports_are_direct_bounded_code_not_forwarded_or_delayed(tmp_path, field, value, code):
    data = pe_fixture()
    offsets = {"dll_flag": ("H", 150), "forwarder": ("I", 608), "null_export": ("I", 608),
               "invalid_ordinal": ("H", 640), "data_export": ("I", 428),
               "unmapped_export": ("I", 608), "function_count": ("I", 532),
               "missing_functions": ("I", 532), "functions_rva": ("I", 540),
               "ordinals_rva": ("I", 548), "section_alias": ("I", 412),
               "delay_import": ("I", 368), "delay_size": ("I", 372)}
    fmt, offset = offsets[field]
    struct.pack_into("<" + fmt, data, offset, value)
    selected, digest = write_fixture(tmp_path, data)
    assert_failure(selected, digest, code)


def test_missing_required_symbol_and_duplicate_export_are_rejected(tmp_path):
    selected, digest = write_fixture(tmp_path)
    assert_failure(selected, digest, "missing_core_exports", EXPORTS + ("csmNotPresent",))
    data = pe_fixture()
    struct.pack_into("<I", data, 628, 0x10C0)
    selected.write_bytes(data)
    assert_failure(selected, hashlib.sha256(data).hexdigest(), "invalid_core_artifact", (EXPORTS[0],))


@pytest.mark.parametrize("dependency", ["python311.dll", "Live2DCubismCore.dll", "evil.dll",
                                        "api-ms-win-custom-l1-1-0.dll", "KERNEL32.dll.evil",
                                        "api-ms-win-crt-invented-l1-1-0.dll"])
def test_rejects_other_runtime_and_non_system_dependencies(tmp_path, dependency):
    selected, digest = write_fixture(tmp_path, pe_fixture(imports=(dependency,)))
    assert_failure(selected, digest, "unsupported_core_dependency")


@pytest.mark.parametrize("dependency", ["ucrtbase.dll", "VCRUNTIME140.dll",
                                       "api-ms-win-crt-runtime-l1-1-0.dll"])
def test_accepts_only_explicit_system_runtime_names(tmp_path, dependency):
    selected, digest = write_fixture(tmp_path, pe_fixture(imports=(dependency,)))
    with admission.pin_admitted_core(selected, digest, EXPORTS) as artifact:
        assert artifact.imports == (dependency,)


def test_changed_separate_path_inspection_is_fenced_by_pinned_hash(tmp_path, monkeypatch):
    selected, digest = write_fixture(tmp_path)
    inspect = admission.inspect_native_artifact
    monkeypatch.setattr(admission, "inspect_native_artifact", lambda path: replace(inspect(path), sha256="0" * 64))
    assert_failure(selected, digest, "core_changed")


def test_rejects_hardlinked_dll_even_with_matching_hash(tmp_path):
    selected, digest = write_fixture(tmp_path)
    os.link(selected, tmp_path / "alias.dll")
    assert_failure(selected, digest, "unsafe_core_path")


def test_unsafe_parent_pin_is_value_safe(tmp_path, monkeypatch):
    selected, digest = write_fixture(tmp_path)

    @contextmanager
    def unsafe_parent(_):
        raise ModelValidationError("PRIVATE path")
        yield

    monkeypatch.setattr(admission, "_pin_cache", unsafe_parent)
    assert_failure(selected, digest, "unsafe_core_path")


def test_caller_exception_is_preserved_and_pins_release(tmp_path):
    selected, digest = write_fixture(tmp_path)
    caller_error = ValueError("caller-owned failure")
    with pytest.raises(ValueError) as error:
        with admission.pin_admitted_core(selected, digest, EXPORTS):
            raise caller_error
    assert error.value is caller_error
    selected.unlink()
    assert not selected.exists()


@pytest.mark.skipif(os.name != "nt", reason="Actual Windows share-mode pins")
def test_actual_windows_pin_blocks_writes_delete_and_rename_until_exit(tmp_path):
    selected, digest = write_fixture(tmp_path)
    replacement = tmp_path / "replacement.dll"
    replacement.write_bytes(b"replacement")
    with admission.pin_admitted_core(selected, digest, EXPORTS):
        with pytest.raises(OSError):
            selected.open("r+b")
        with pytest.raises(OSError):
            selected.unlink()
        with pytest.raises(OSError):
            os.replace(replacement, selected)
    os.replace(replacement, selected)
    assert selected.read_bytes() == b"replacement"


def test_source_local_root_is_derived_from_repository_module(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    expected = Path(__file__).resolve().parents[1] / ".local"
    assert admission._local_root() == expected
    assert not hasattr(admission, "LOCAL_ROOT")


def frozen_fixture(tmp_path, monkeypatch):
    repository = tmp_path / "frozen-repository"
    executable = repository / "dist" / "Amika" / "Amika.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"not executed")
    sdk_root = repository / ".local" / "sdk"
    sdk_root.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))
    return repository, sdk_root


def test_frozen_probe_admits_only_explicit_sdk_inside_repository_local(tmp_path, monkeypatch):
    repository, sdk_root = frozen_fixture(tmp_path, monkeypatch)
    selected, digest = write_fixture(sdk_root)
    assert admission._local_root() == repository / ".local"
    with admission.pin_admitted_core(selected, digest, EXPORTS) as artifact:
        assert artifact.sha256 == digest
    bundle_local = repository / "dist" / "Amika" / "_internal" / ".local"
    bundle_local.mkdir(parents=True)
    other_selected, other_digest = write_fixture(bundle_local)
    assert_failure(other_selected, other_digest, "unsafe_core_path")
    source_selected, source_digest = write_fixture(tmp_path)
    assert_failure(source_selected, source_digest, "unsafe_core_path")


@pytest.mark.parametrize("layout", ["wrong-name", "outside-dist", "missing-executable", "relative"])
def test_frozen_admission_rejects_unsupported_layout_without_fallback(tmp_path, monkeypatch, layout):
    repository, sdk_root = frozen_fixture(tmp_path, monkeypatch)
    selected, digest = write_fixture(sdk_root)
    paths = {"wrong-name": repository / "dist" / "Amika" / "Other.exe",
             "outside-dist": repository / "Amika" / "Amika.exe",
             "missing-executable": repository / "other" / "dist" / "Amika" / "Amika.exe",
             "relative": Path("dist/Amika/Amika.exe")}
    monkeypatch.setattr(sys, "executable", str(paths[layout]))
    assert_failure(selected, digest, "unsafe_core_path")
