import base64
from contextlib import nullcontext
import csv
import ctypes
from dataclasses import FrozenInstanceError, replace
import hashlib
import io
import os
import platform
from pathlib import Path
import stat
import struct
import subprocess
import threading
from types import SimpleNamespace
import zipfile

import pytest

from amika.setup import engine_wheels as wheels
from amika.setup.engine_wheels import (DistributionDescriptor, WheelSpec, WheelTarget,
    WheelValidationError, admit_wheel, parse_wheel_requirement, validate_descriptor_closure)


def wheel_fixture(tmp_path, *, name="alpha", version="1.0", requirements=(), extras=(),
                  python=">=3.11", tag="py3-none-any", metadata=None, wheel=None,
                  additions=(), remove=(), record_transform=None, metadata_version="2.3", dynamic=(),
                  import_names=(), import_namespaces=()):
    normalized = name.replace("-", "_")
    root = f"{normalized}-{version}.dist-info"
    metadata = metadata if metadata is not None else (f"Metadata-Version: {metadata_version}\n"
        + f"Name: {name}\nVersion: {version}\nRequires-Python: {python}\n"
        + "".join(f"Requires-Dist: {value}\n" for value in requirements)
        + "".join(f"Dynamic: {value}\n" for value in dynamic)
        + "".join(f"Import-Name: {value}\n" for value in import_names)
        + "".join(f"Import-Namespace: {value}\n" for value in import_namespaces)
        + "".join(f"Provides-Extra: {value}\n" for value in extras) + "\nInert fixture.\n").encode()
    wheel = wheel if wheel is not None else ("Wheel-Version: 1.0\nRoot-Is-Purelib: true\n"
                                             + f"Tag: {tag}\n\n").encode()
    files = [(f"{normalized}/__init__.py", b"raise RuntimeError('must never execute')\n"),
             (root + "/METADATA", metadata), (root + "/WHEEL", wheel)] + list(additions)
    files = [(member, data) for member, data in files
             if (member.filename if isinstance(member, zipfile.ZipInfo) else member) not in remove]
    rows = []
    for member, data in files:
        path = member.filename if isinstance(member, zipfile.ZipInfo) else member
        rows.append([path, "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                     .decode().rstrip("="), str(len(data))])
    rows.append([root + "/RECORD", "", ""])
    if record_transform:
        rows = record_transform(rows)
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator="\n").writerows(rows)
    record = output.getvalue().encode()
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for member, data in files:
            archive.writestr(member, data)
        archive.writestr(root + "/RECORD", record)
    raw = stream.getvalue()
    path = tmp_path / "selected.blob"
    path.write_bytes(raw)
    spec = WheelSpec(f"{normalized}-{version}-{tag}.whl", hashlib.sha256(raw).hexdigest(), len(raw),
                     name, version, hashlib.sha256(metadata).hexdigest(), hashlib.sha256(wheel).hexdigest(),
                     hashlib.sha256(record).hexdigest())
    return path, spec


def descriptor(name="alpha", *, version="1.0", requirements=(), dependencies=(), extras=(),
               provided=(), tags=("py3-none-any",), python=">=3.11"):
    return DistributionDescriptor(name, version, python, requirements, dependencies, extras, provided, tags)


def test_byte_admission_returns_immutable_exact_metadata_without_importing_wheel(tmp_path):
    path, spec = wheel_fixture(tmp_path, requirements=("beta>=2; sys_platform == 'win32'",), extras=("fast",))
    result = admit_wheel(path, spec)
    assert result.name == "alpha" and result.version == "1.0"
    assert result.requires_dist == ('beta>=2; sys_platform == "win32"',)
    assert result.provided_extras == ("fast",) and result.root_is_purelib
    assert result.spec == spec and len(result.files) == 4
    with pytest.raises(FrozenInstanceError):
        result.name = "changed"
    assert path.read_bytes() and not (tmp_path / "alpha").exists()


@pytest.mark.parametrize("field,value", [("size_bytes", True), ("size_bytes", 0),
    ("sha256", "A" * 64), ("filename", "../alpha-1.0-py3-none-any.whl"),
    ("filename", "alpha-1.0.tar.gz"), ("metadata_sha256", "unknown")])
def test_invalid_specs_never_reach_selected_artifact(tmp_path, monkeypatch, field, value):
    path, spec = wheel_fixture(tmp_path)
    monkeypatch.setattr(wheels, "_open_wheel", lambda _: pytest.fail("Invalid spec reached disk"))
    with pytest.raises(WheelValidationError, match="WHEEL_SPEC"):
        admit_wheel(path, replace(spec, **{field: value}))


@pytest.mark.parametrize("mutation", ["size", "hash", "actual"])
def test_outer_byte_hash_and_exact_size_are_required(tmp_path, mutation):
    path, spec = wheel_fixture(tmp_path)
    if mutation == "size":
        spec = replace(spec, size_bytes=spec.size_bytes + 1)
    elif mutation == "hash":
        spec = replace(spec, sha256="f" * 64)
    else:
        raw = bytearray(path.read_bytes())
        raw[35] ^= 1
        path.write_bytes(raw)
    with pytest.raises(WheelValidationError, match="WHEEL_HASH_CHANGED"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("field", ["metadata_sha256", "wheel_metadata_sha256", "record_sha256"])
def test_inner_metadata_hashes_are_independently_required(tmp_path, field):
    path, spec = wheel_fixture(tmp_path)
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA_CHANGED"):
        admit_wheel(path, replace(spec, **{field: "f" * 64}))


@pytest.mark.parametrize("metadata", [
    b"Metadata-Version: 2.3\nName: beta\nVersion: 1.0\n\n",
    b"Metadata-Version: 2.3\nName: alpha\nName: alpha\nVersion: 1.0\n\n",
    b"Metadata-Version: 2.3\nName: alpha\nVersion: 2.0\n\n",
    b"Metadata-Version: 2.3\nName: alpha\nVersion: 1.0\nDynamic: Name\n\n",
    b"Metadata-Version: 2.3\nName: alpha\nVersion: 1.0\nRequires-Python: >=3.12\n\n",
    b"Metadata-Version: 2.3\nName: alpha\nVersion: 1.0\nProvides-Extra: Fast_Name\nProvides-Extra: fast-name\n\n",
])
def test_hash_admitted_invalid_identity_metadata_python_and_extra_aliases_are_rejected(tmp_path, metadata):
    path, spec = wheel_fixture(tmp_path, metadata=metadata)
    with pytest.raises(WheelValidationError):
        admit_wheel(path, spec)


@pytest.mark.parametrize("metadata_version", ["1.2", "2.1", "2.2", "2.3", "2.4", "2.5"])
def test_known_metadata_versions_through_25_use_actual_pinned_values(tmp_path, metadata_version):
    path, spec = wheel_fixture(tmp_path, metadata_version=metadata_version, requirements=("beta>=2",))
    result = admit_wheel(path, spec, descriptor=descriptor(requirements=("beta>=2",)))
    assert result.requires_dist == ("beta>=2",) and result.spec == spec


@pytest.mark.parametrize("metadata_version", ["1.0", "1.1", "2.0", "2.6", "3.0", "2.5.0", "2.5 garbage"])
def test_unreviewed_metadata_versions_remain_outside_the_byte_gate(tmp_path, metadata_version):
    path, spec = wheel_fixture(tmp_path, metadata_version=metadata_version)
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


def test_metadata_25_dynamic_is_informational_and_preserves_actual_requirement_multiset(tmp_path):
    dynamic = ("requires-dist", "Requires-Python", "Provides-Extra", "Summary", "License-File",
               "Import-Name", "Import-Namespace", "Requires-Dist")
    requirements = ("beta>=2; sys_platform == 'win32'", "beta >= 2; sys_platform=='win32'")
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", dynamic=dynamic,
                              requirements=requirements, extras=("fast",), python=">=3.11.8")
    target = WheelTarget("3.11.9")
    result = admit_wheel(path, spec, target=target,
                         descriptor=descriptor(requirements=requirements, provided=("fast",), python=">=3.11.8"))
    assert result.requires_dist == ('beta>=2; sys_platform == "win32"',) * 2
    assert result.requires_python == ">=3.11.8" and result.provided_extras == ("fast",)
    assert result.spec == spec and not (tmp_path / "alpha").exists()
    with pytest.raises(WheelValidationError, match="WHEEL_PYTHON"):
        admit_wheel(path, spec)
    with pytest.raises(WheelValidationError, match="WHEEL_DESCRIPTOR_CHANGED"):
        admit_wheel(path, spec, target=target,
                    descriptor=descriptor(requirements=requirements[:1], provided=("fast",), python=">=3.11.8"))


@pytest.mark.parametrize("field", ["Name", "VERSION", "metadata-version", "Dynamic", "Unknown-Field",
    "", "Requires_Dist", "Requires-Dist, Summary", "Requires-Dist: beta", "Requires-\tDist",
    "Requires-Dist\n Summary", "Réquires-Dist", "X" * 65])
def test_dynamic_field_names_must_be_bounded_known_non_identity_fields(tmp_path, field):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", dynamic=(field,))
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("metadata_version,field", [("1.2", "Requires-Dist"), ("2.1", "Requires-Dist"),
    ("2.2", "License-Expression"), ("2.3", "License-File"), ("2.4", "Import-Name")])
def test_dynamic_fields_require_the_metadata_version_that_defines_them(tmp_path, metadata_version, field):
    path, spec = wheel_fixture(tmp_path, metadata_version=metadata_version, dynamic=(field,))
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


def test_dynamic_field_cap_counts_repeated_headers_without_requiring_actual_field_presence(tmp_path):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", dynamic=("Summary",) * 128)
    assert admit_wheel(path, spec).spec == spec
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", dynamic=("Summary",) * 129)
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("invalid", ["beta>=", "beta @ https://fixture.invalid/beta.whl"])
def test_dynamic_requires_dist_never_masks_invalid_actual_wheel_requirements(tmp_path, invalid):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", dynamic=("Requires-Dist",),
                              requirements=(invalid,))
    with pytest.raises(WheelValidationError, match="WHEEL_REQUIREMENT"):
        admit_wheel(path, spec)


def test_raw_metadata_hash_binds_dynamic_headers_even_when_actual_values_match(tmp_path):
    declared, ordinary = tmp_path / "declared", tmp_path / "ordinary"
    declared.mkdir()
    ordinary.mkdir()
    declared_path, declared_spec = wheel_fixture(declared, metadata_version="2.5",
                                                 requirements=("beta>=2",), dynamic=("Requires-Dist",))
    ordinary_path, ordinary_spec = wheel_fixture(ordinary, metadata_version="2.5", requirements=("beta>=2",))
    assert admit_wheel(declared_path, declared_spec).requires_dist == admit_wheel(ordinary_path, ordinary_spec).requires_dist
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA_CHANGED"):
        admit_wheel(ordinary_path, replace(ordinary_spec, metadata_sha256=declared_spec.metadata_sha256))


@pytest.mark.parametrize("names,namespaces", [(("alpha",), ()), (("alpha", "alpha"), ()),
    (("_private;private",), ()), (("alpha   ;   private",), ()), (("alpha\t;\tprivate",), ()),
    (("parent.child",), ("parent",)), (("parent.child",), ()), (("café",), ()),
    (("Alpha",), ("alpha",)), ((), ("namespace; private",)), (("match", "case"), ())])
def test_metadata_25_accepts_named_private_dotted_and_repeated_import_headers(tmp_path, names, namespaces):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=names,
                              import_namespaces=namespaces, requirements=("beta>=2", "beta >= 2"))
    result = admit_wheel(path, spec)
    assert result.requires_dist == ("beta>=2",) * 2 and result.spec == spec


@pytest.mark.parametrize("field", ["Import-Name", "Import-Namespace"])
@pytest.mark.parametrize("value", ["alpha; public", "alpha; Private", "alpha; PRIVATE", "alpha;",
    "alpha; private extra", "alpha; private; private", "; private", "alpha-beta", "alpha..beta",
    ".alpha", "alpha.", "3alpha", "alpha/beta", "alpha\\beta", "alpha beta", "alpha .beta",
    "alpha. beta", "class", "alpha.class", "alpha\x01", "alpha\x7f", "a" * 4097])
def test_metadata_25_rejects_invalid_import_identifiers_and_modifiers(tmp_path, field, value):
    options = {"import_names" if field == "Import-Name" else "import_namespaces": (value,)}
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", **options)
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("names,namespaces", [(("alpha",), ("alpha",)),
    (("alpha;private",), ("alpha",)), (("alpha",), ("alpha ; private",)),
    (("parent.child; private",), ("parent.child",)), (("café",), ("café; private",))])
def test_metadata_25_same_import_name_and_namespace_is_ambiguous_even_when_private(tmp_path, names, namespaces):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=names,
                              import_namespaces=namespaces)
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("names,namespaces", [((), ("",)), ((), (" ",)),
    (("", "alpha"), ()), (("",), ("namespace",)), (("", "; private"), ())])
def test_metadata_25_empty_import_name_cannot_mix_with_names_or_namespaces(tmp_path, names, namespaces):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=names,
                              import_namespaces=namespaces)
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("names", [("",), ("", "")])
def test_metadata_25_explicit_empty_import_name_allows_a_distribution_with_no_python_modules(tmp_path, names):
    additions = (("alpha-1.0.data/data/share/alpha/inert.txt", b"inert data"),
                 ("alpha-1.0.dist-info/licenses/example.py", b"inert license example"))
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=names,
                              remove=("alpha/__init__.py",), additions=additions)
    assert admit_wheel(path, spec).spec == spec
    assert tuple(tmp_path.iterdir()) == (path,)


@pytest.mark.parametrize("member", ["alpha/__init__.py", "alpha/module.PY", "alpha/module.pyw",
    "alpha/module.pyc", "alpha/module.pyo", "alpha/module.PYD",
    "alpha-1.0.data/purelib/alpha/module.py", "alpha-1.0.data/platlib/alpha/module.pyd"])
def test_metadata_25_explicit_empty_import_name_must_not_contradict_python_member_inventory(tmp_path, member):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=("",),
                              remove=() if member == "alpha/__init__.py" else ("alpha/__init__.py",),
                              additions=() if member == "alpha/__init__.py" else ((member, b"inert"),))
    with zipfile.ZipFile(path) as archive:
        assert member in archive.namelist()
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("metadata_version", ["1.2", "2.1", "2.2", "2.3", "2.4"])
def test_import_headers_require_metadata_25_while_legacy_absence_is_preserved(tmp_path, metadata_version):
    path, spec = wheel_fixture(tmp_path, metadata_version=metadata_version, import_names=("alpha",))
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)
    path, spec = wheel_fixture(tmp_path, metadata_version=metadata_version)
    assert admit_wheel(path, spec).spec == spec


def test_metadata_25_import_header_bounds_count_repetitions_across_both_fields(tmp_path):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=("alpha",) * 1024)
    assert admit_wheel(path, spec).spec == spec
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=("alpha",) * 1024,
                              import_namespaces=("namespace",))
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("names,namespaces", [(("alpha",), ("alpha",)), ((), ("",)), (("alpha; public",), ())])
def test_dynamic_import_fields_do_not_waive_actual_metadata_25_header_validation(tmp_path, names, namespaces):
    path, spec = wheel_fixture(tmp_path, metadata_version="2.5", import_names=names,
                              import_namespaces=namespaces, dynamic=("Import-Name", "Import-Namespace"))
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


def test_raw_metadata_hash_binds_repeated_import_headers_even_when_declarations_are_equivalent(tmp_path):
    repeated, single = tmp_path / "repeated", tmp_path / "single"
    repeated.mkdir()
    single.mkdir()
    repeated_path, repeated_spec = wheel_fixture(repeated, metadata_version="2.5", import_names=("alpha",) * 2)
    single_path, single_spec = wheel_fixture(single, metadata_version="2.5", import_names=("alpha",))
    assert admit_wheel(repeated_path, repeated_spec).requires_dist == admit_wheel(single_path, single_spec).requires_dist
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA_CHANGED"):
        admit_wheel(single_path, replace(single_spec, metadata_sha256=repeated_spec.metadata_sha256))


@pytest.mark.parametrize("tag", ["cp310-cp310-win_amd64", "cp311-cp311-win32",
    "cp311-cp311-manylinux_2_17_x86_64", "cp311-cp311-macosx_10_9_x86_64"])
def test_foreign_abi_architecture_and_platform_tags_fail_before_disk(tmp_path, monkeypatch, tag):
    path, spec = wheel_fixture(tmp_path, tag=tag)
    monkeypatch.setattr(wheels, "_open_wheel", lambda _: pytest.fail("Foreign tag reached disk"))
    with pytest.raises(WheelValidationError, match="WHEEL_TAG"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("tag", ["py3-none-any", "cp311-cp311-win_amd64", "cp39-abi3-win_amd64"])
def test_explicit_cp311_target_accepts_pure_native_and_stable_abi_wheels(tmp_path, tag):
    path, spec = wheel_fixture(tmp_path, tag=tag)
    assert admit_wheel(path, spec).tags == (tag,)


@pytest.mark.parametrize("tag", ["py3-none-any", "cp313-cp313-win_amd64", "cp310-abi3-win_amd64"])
def test_cp313_target_admits_matching_wheels(tmp_path, tag):
    path, spec = wheel_fixture(tmp_path, python=">=3.13.14,<3.14", tag=tag)
    assert admit_wheel(path, spec, target=WheelTarget("3.13.14")).tags == (tag,)


def test_cp313_target_rejects_cp311_only_wheel_and_evaluates_313_markers(tmp_path):
    target = WheelTarget("3.13.14")
    path, spec = wheel_fixture(tmp_path, tag="cp311-cp311-win_amd64")
    with pytest.raises(WheelValidationError, match="WHEEL_TAG"):
        admit_wheel(path, spec, target=target)
    alpha = descriptor("alpha", requirements=("beta; python_version == '3.13'",),
                       dependencies=("beta",))
    beta = descriptor("beta")
    assert len(validate_descriptor_closure((alpha, beta), (), ("alpha",), target)) == 2


def test_filename_and_wheel_header_tags_must_match(tmp_path):
    path, spec = wheel_fixture(tmp_path, wheel=b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: cp311-cp311-win_amd64\n\n")
    with pytest.raises(WheelValidationError, match="WHEEL_TAG"):
        admit_wheel(path, spec)


def test_full_target_patch_version_controls_requires_python(tmp_path):
    path, spec = wheel_fixture(tmp_path, python=">=3.11.8,<3.12")
    with pytest.raises(WheelValidationError, match="WHEEL_PYTHON"):
        admit_wheel(path, spec)
    assert admit_wheel(path, spec, target=WheelTarget("3.11.9")).requires_python == "<3.12,>=3.11.8"


@pytest.mark.parametrize("requirement", ["beta @ https://fixture.invalid/beta.whl",
    "beta @ file:///C:/private/beta.whl", "beta @ git+https://fixture.invalid/repo.git",
    "../beta.whl", "-r requirements.txt", "setup.py", "beta>=2\nother"])
def test_direct_urls_vcs_local_archives_scripts_and_requirements_files_are_rejected(requirement):
    with pytest.raises(WheelValidationError, match="WHEEL_REQUIREMENT"):
        parse_wheel_requirement(requirement)


@pytest.mark.parametrize("member", ["../outside.py", "/absolute.py", "alpha\\escape.py",
    "alpha/CON.py", "alpha/ads:stream", "alpha/trailing. ", "alpha//file.py"])
def test_archive_paths_never_escape_or_use_windows_aliases(tmp_path, member):
    path, spec = wheel_fixture(tmp_path, additions=((member, b"inert"),))
    if "\\" in member:
        raw = path.read_bytes().replace(member.replace("\\", "/").encode(), member.encode())
        path.write_bytes(raw)
        spec = replace(spec, sha256=hashlib.sha256(raw).hexdigest())
    with pytest.raises(WheelValidationError, match="WHEEL_PATH"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("additions", [(("alpha/A.py", b"one"), ("alpha/a.py", b"two")),
    (("alpha/ａ.py", b"one"), ("alpha/a.py", b"two")),
    (("alpha/file.py", b"one"), ("alpha/file.py", b"two")),
    (("alpha", b"file conflicts with directory"),)])
def test_unicode_case_duplicate_and_file_directory_aliases_are_rejected(tmp_path, additions):
    with pytest.warns(UserWarning) if additions[0][0] == "alpha/file.py" else nullcontext():
        path, spec = wheel_fixture(tmp_path, additions=additions)
    with pytest.raises(WheelValidationError, match="WHEEL_ALIAS"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("attributes", [(stat.S_IFLNK | 0o777) << 16,
    (stat.S_IFREG | 0o644) << 16 | 0x400, (stat.S_IFCHR | 0o644) << 16])
def test_zip_link_reparse_and_device_entries_are_rejected(tmp_path, attributes):
    info = zipfile.ZipInfo("alpha/unsafe")
    info.external_attr = attributes
    path, spec = wheel_fixture(tmp_path, additions=((info, b"inert"),))
    with pytest.raises(WheelValidationError, match="WHEEL_MEMBER"):
        admit_wheel(path, spec)


def test_script_payloads_are_rejected_but_exact_inert_entrypoint_metadata_is_allowed(tmp_path):
    path, spec = wheel_fixture(tmp_path, additions=(("alpha-1.0.data/scripts/run.py", b"inert"),))
    with pytest.raises(WheelValidationError, match="WHEEL_MEMBER"):
        admit_wheel(path, spec)
    path, spec = wheel_fixture(tmp_path, additions=(("alpha-1.0.dist-info/entry_points.txt",
                                                   b"[console_scripts]\nalpha = alpha:main\n"),))
    assert len(admit_wheel(path, spec).files) == 5


def test_exact_stem_data_scheme_admits_only_record_bound_inert_files_without_extracting(tmp_path):
    additions = (("alpha-1.0.data/data/share/man/man1/alpha.1", b"inert manual\n"),
                 ("alpha-1.0.data/data/share/alpha/model.json", b"{\"fixture\": true}"),
                 ("alpha-1.0.data/purelib/resources/alpha.txt", b"inert resource"),
                 ("alpha-1.0.data/platlib/resources/native.txt", b"inert resource"))
    path, spec = wheel_fixture(tmp_path, additions=additions)
    files = {item.path: item for item in admit_wheel(path, spec).files}
    for member, data in additions:
        assert files[member].sha256 == hashlib.sha256(data).hexdigest()
        assert files[member].size_bytes == len(data)
    assert len(files) == 8 and tuple(tmp_path.iterdir()) == (path,)


@pytest.mark.parametrize("member", ["alpha-2.0.data/data/share/alpha.txt", "beta-1.0.data/data/share/alpha.txt",
    "ALPHA-1.0.data/data/share/alpha.txt", "alpha-1.0.DATA/data/share/alpha.txt",
    "alpha-1.0.data/Data/share/alpha.txt", "alpha-1.0.data/scripts/alpha.txt",
    "alpha-1.0.data/headers/alpha.h", "alpha-1.0.data/unknown/alpha.txt", "alpha-1.0.data/data"])
def test_data_scheme_requires_exact_identity_stem_and_supported_scheme(tmp_path, member):
    path, spec = wheel_fixture(tmp_path, additions=((member, b"inert"),))
    with pytest.raises(WheelValidationError, match="WHEEL_MEMBER"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("relative", ["../alpha.txt", "share/../../alpha.txt", "/alpha.txt", "share/NUL.txt",
    "share/alpha:stream", "share/trailing. ", "share//alpha.txt", "share/e\u0301.txt"])
def test_data_scheme_preserves_windows_path_and_unicode_admission(tmp_path, relative):
    path, spec = wheel_fixture(tmp_path, additions=(("alpha-1.0.data/data/" + relative, b"inert"),))
    with pytest.raises(WheelValidationError, match="WHEEL_PATH"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("other", ["share/a.txt", "share/ａ.txt"])
def test_data_scheme_rejects_case_and_unicode_aliases(tmp_path, other):
    additions = (("alpha-1.0.data/data/share/A.txt", b"one"),
                 ("alpha-1.0.data/data/" + other, b"two"))
    path, spec = wheel_fixture(tmp_path, additions=additions)
    with pytest.raises(WheelValidationError, match="WHEEL_ALIAS"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("relative", ["share/start.PY", "share/start.PYW", "share/native.PYD", "share/run.EXE", "share/run.ＰＹ",
    "share/lib.so.1", "share/lib.DLL.backup", "share/lib.dylib.2", "share/run.Ps1", "share/run.Js",
    "share/run.BAT", "share/archive.WHL", "share/archive.zip", "share/module.class"])
def test_data_scheme_rejects_executable_and_archive_names_including_aliases(tmp_path, relative):
    path, spec = wheel_fixture(tmp_path, additions=(("alpha-1.0.data/data/" + relative, b"inert"),))
    with pytest.raises(WheelValidationError, match="WHEEL_MEMBER"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("relative", ["share/hook.PTH", "share/python311._PTH", "share/PYVENV.CFG",
    "share/SITECUSTOMIZE.txt", "share/ｕｓｅｒｃｕｓｔｏｍｉｚｅ.txt", "share/hook.pth/inert.txt",
    "share/sitecustomize/inert.txt", "share/__PYCACHE__/inert.txt", "share/hook.EGG-LINK",
    "share/alpha.DIST-INFO/inert.txt", "share/alpha.egg-info/inert.txt", "share/alpha.DATA/inert.txt"])
def test_data_scheme_rejects_import_hooks_in_every_relative_component(tmp_path, relative):
    with pytest.raises(WheelValidationError, match="WHEEL_IMPORT_HOOK"):
        wheels._validate_data_payload(relative, b"inert")
    path, spec = wheel_fixture(tmp_path, additions=(("alpha-1.0.data/data/" + relative, b"inert"),))
    # Nested .dist-info is already rejected by the unique metadata-root gate.
    code = "WHEEL_METADATA" if ".DIST-INFO/" in relative else "WHEEL_IMPORT_HOOK"
    with pytest.raises(WheelValidationError, match=code):
        admit_wheel(path, spec)


@pytest.mark.parametrize("prefix", [b"MZ", b"\x7fELF", b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca", b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08",
    b"\xa7\r\r\n", b"#!"])
def test_data_scheme_rejects_disguised_executable_archive_bytecode_and_script_payloads(tmp_path, prefix):
    path, spec = wheel_fixture(tmp_path, additions=(("alpha-1.0.data/data/share/inert.txt", prefix + b"fixture"),))
    with pytest.raises(WheelValidationError, match="WHEEL_MEMBER"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("mode", [stat.S_IFREG | 0o744, stat.S_IFREG | 0o641, stat.S_IFREG | 0o610,
                                  stat.S_IFLNK | 0o777])
def test_data_scheme_rejects_executable_permissions_and_links(tmp_path, mode):
    info = zipfile.ZipInfo("alpha-1.0.data/data/share/inert.txt")
    info.external_attr = mode << 16
    path, spec = wheel_fixture(tmp_path, additions=((info, b"inert"),))
    with pytest.raises(WheelValidationError, match="WHEEL_MEMBER"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("mutation", ["missing", "hash", "size", "data"])
def test_outer_hash_admitted_data_tamper_still_requires_exact_original_record(tmp_path, mutation):
    member = "alpha-1.0.data/data/share/inert.txt"
    expected = b"original inert fixture"
    def alter(rows):
        changed = []
        for row in rows:
            if row[0] == member:
                if mutation == "missing":
                    continue
                if mutation == "hash":
                    row = [row[0], "sha256=" + "a" * 43, row[2]]
                elif mutation == "size":
                    row = [row[0], row[1], str(len(expected) + 1)]
                elif mutation == "data":
                    row = [row[0], "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(expected).digest())
                           .decode().rstrip("="), str(len(expected))]
            changed.append(row)
        return changed
    data = b"tampered inert fixture" if mutation == "data" else expected
    path, spec = wheel_fixture(tmp_path, additions=((member, data),), record_transform=alter)
    with pytest.raises(WheelValidationError, match="WHEEL_RECORD"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("transform", [
    lambda rows: rows[1:],
    lambda rows: rows + [["alpha/unknown.py", "sha256=" + "a" * 43, "1"]],
    lambda rows: rows + [rows[0]],
    lambda rows: [[rows[0][0], "sha1=" + "a" * 43, rows[0][2]], *rows[1:]],
    lambda rows: [[rows[0][0], "", ""], *rows[1:]],
    lambda rows: [[rows[0][0], rows[0][1], "0" + rows[0][2]], *rows[1:]],
    lambda rows: [[rows[0][0], "sha256=" + "a" * 43, rows[0][2]], *rows[1:]],
    lambda rows: [*rows[:-1], [rows[-1][0], "sha256=" + "a" * 43, "1"]],
])
def test_record_covers_every_file_with_exact_sha256_size_and_only_its_own_unsigned_row(tmp_path, transform):
    path, spec = wheel_fixture(tmp_path, record_transform=transform)
    with pytest.raises(WheelValidationError, match="WHEEL_RECORD"):
        admit_wheel(path, spec)


def test_outer_hash_admitted_extra_file_still_fails_record_inventory(tmp_path):
    path, spec = wheel_fixture(tmp_path)
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("alpha/extra.py", b"unexpected")
    raw = path.read_bytes()
    spec = replace(spec, size_bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    with pytest.raises(WheelValidationError, match="WHEEL_RECORD"):
        admit_wheel(path, spec)


@pytest.mark.parametrize("bound,value", [("MAX_ENTRIES", 2), ("MAX_CENTRAL_BYTES", 32),
    ("MAX_METADATA_BYTES", 8), ("MAX_INFLATED_BYTES", 8), ("MAX_MEMBER_BYTES", 8)])
def test_metadata_archive_allocation_and_inflation_bounds_are_enforced(tmp_path, monkeypatch, bound, value):
    path, spec = wheel_fixture(tmp_path)
    monkeypatch.setattr(wheels, bound, value)
    with pytest.raises(WheelValidationError, match="WHEEL_LIMIT|WHEEL_MEMBER"):
        admit_wheel(path, spec)


def test_central_directory_count_bound_is_checked_before_zipfile_allocation(tmp_path, monkeypatch):
    path, spec = wheel_fixture(tmp_path)
    raw = bytearray(path.read_bytes())
    eod = raw.rfind(b"PK\x05\x06")
    struct.pack_into("<2H", raw, eod + 8, 50_001, 50_001)
    path.write_bytes(raw)
    spec = replace(spec, sha256=hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(wheels.zipfile, "ZipFile", lambda *_: pytest.fail("Unbounded directory allocated"))
    with pytest.raises(WheelValidationError, match="WHEEL_LIMIT"):
        admit_wheel(path, spec)


def test_descriptor_declarations_must_match_actual_hash_admitted_metadata(tmp_path):
    path, spec = wheel_fixture(tmp_path, requirements=("beta>=2",), extras=("fast",))
    correct = descriptor(requirements=("beta>=2",), provided=("fast",))
    assert admit_wheel(path, spec, descriptor=correct).requires_dist == ("beta>=2",)
    for altered in (replace(correct, requires_dist=()), replace(correct, provided_extras=()),
                    replace(correct, version="2.0"), replace(correct, tags=("cp311-cp311-win_amd64",))):
        with pytest.raises(WheelValidationError, match="WHEEL_DESCRIPTOR_CHANGED"):
            admit_wheel(path, spec, descriptor=altered)


def test_windows_markers_extras_and_bundled_dependencies_have_exact_closure():
    alpha = descriptor(requirements=("beta[speed]>=2; extra == 'fast'", "linux-only; sys_platform == 'linux'"),
                       dependencies=("beta",), extras=("fast",), provided=("fast",))
    beta = descriptor("beta", version="2.0", requirements=("pip==25; extra == 'speed'",),
                      dependencies=("pip",), extras=("speed",), provided=("speed",))
    pip = descriptor("pip", version="25", tags=())
    result = validate_descriptor_closure((alpha, beta), (pip,), ("alpha[fast]==1.0",))
    assert [(value.name, value.source, value.extras, value.dependencies) for value in result] == [
        ("alpha", "wheel", ("fast",), ("beta",)), ("beta", "wheel", ("speed",), ("pip",)),
        ("pip", "bundled", (), ())]


@pytest.mark.parametrize("variant", ["missing", "conflict", "extra", "declared", "collision", "unused-extra"])
def test_closure_rejects_missing_conflicting_unexpected_or_invented_catalog_members(variant):
    alpha = descriptor(requirements=("beta>=2",), dependencies=("beta",))
    beta = descriptor("beta", version="2.0")
    selected, bundled = (alpha, beta), ()
    if variant == "missing":
        selected = (alpha,)
    elif variant == "conflict":
        selected = (alpha, replace(beta, version="1.0"))
    elif variant == "extra":
        selected += (descriptor("unused"),)
    elif variant == "declared":
        selected = (replace(alpha, dependencies=()), beta)
    elif variant == "collision":
        bundled = (replace(beta, tags=()),)
    else:
        selected = (replace(alpha, extras=("fast",), provided_extras=("fast",)), beta)
    with pytest.raises(WheelValidationError):
        validate_descriptor_closure(selected, bundled, ("alpha==1.0",))


def test_dependency_cycles_propagate_extras_until_finite_fixed_point():
    alpha = descriptor(requirements=("beta[speed]",), dependencies=("beta",),
                       extras=("fast",), provided=("fast",))
    beta = descriptor("beta", requirements=("alpha[fast]; extra == 'speed'",),
                      dependencies=("alpha",), extras=("speed",), provided=("speed",))
    result = validate_descriptor_closure((alpha, beta), (), ("alpha==1.0",))
    assert result[0].extras == ("fast",) and result[1].extras == ("speed",)


def test_transitive_and_root_extras_must_be_declared_and_explicitly_requested():
    alpha = descriptor(provided=("fast",))
    with pytest.raises(WheelValidationError, match="WHEEL_EXTRA"):
        validate_descriptor_closure((alpha,), (), ("alpha[unknown]",))
    with pytest.raises(WheelValidationError, match="WHEEL_EXTRA"):
        validate_descriptor_closure((alpha,), (), ("alpha[fast]",))


def test_explicit_target_does_not_use_host_platform_or_python_environment(monkeypatch):
    monkeypatch.setenv("PYTHON_VERSION", "9.99")
    alpha = descriptor(requirements=("beta; platform_system == 'Windows' and python_full_version >= '3.11.8'",),
                       dependencies=("beta",))
    beta = descriptor("beta")
    assert len(validate_descriptor_closure((alpha, beta), (), ("alpha",), WheelTarget("3.11.9"))) == 2
    with pytest.raises(WheelValidationError):
        validate_descriptor_closure((alpha, beta), (), ("alpha",), WheelTarget("3.11.0"))


@pytest.mark.skipif(os.name != "nt", reason="Windows native handle admission")
def test_source_and_ancestry_stay_pinned_through_metadata_admission(tmp_path, monkeypatch):
    path, spec = wheel_fixture(tmp_path)
    original = wheels._wheel_metadata

    def inspected(*args):
        with pytest.raises(OSError):
            path.write_bytes(b"replacement")
        with pytest.raises(OSError):
            path.rename(tmp_path / "replaced.blob")
        with pytest.raises(OSError):
            tmp_path.rename(tmp_path.with_name(tmp_path.name + "-moved"))
        return original(*args)

    monkeypatch.setattr(wheels, "_wheel_metadata", inspected)
    assert admit_wheel(path, spec).name == "alpha"


@pytest.mark.skipif(os.name != "nt", reason="Windows native handle cleanup")
def test_failed_source_close_retains_concrete_owner_and_pins_for_cross_thread_retry(tmp_path, monkeypatch):
    path, spec = wheel_fixture(tmp_path)
    original = wheels._wheel_api
    source_handles, allow = set(), threading.Event()

    def api_factory():
        api = original()

        def create(value, *args):
            handle = api.CreateFileW(value, *args)
            if Path(value) == path:
                source_handles.add(handle)
            return handle

        def close(handle):
            return False if handle in source_handles and not allow.is_set() else api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=create, CloseHandle=close, ReadFile=api.ReadFile,
            SetFilePointerEx=api.SetFilePointerEx, GetFileInformationByHandle=api.GetFileInformationByHandle)

    monkeypatch.setattr(wheels, "_wheel_api", api_factory)
    with pytest.raises(WheelValidationError, match="WHEEL_READ_CLEANUP") as caught:
        admit_wheel(path, spec)
    owner = caught.value.retained_owners[0]
    assert owner.handle is not None and owner.pins and not owner.retry_cleanup()
    with pytest.raises(OSError):
        path.write_bytes(b"preserve original")
    allow.set()
    results = []
    thread = threading.Thread(target=lambda: results.append(owner.retry_cleanup()))
    thread.start()
    thread.join(5)
    assert results == [True] and not owner.cleanup_pending
    assert admit_wheel(path, spec).name == "alpha"


def test_cancellation_after_metadata_never_returns_readiness(tmp_path, monkeypatch):
    path, spec = wheel_fixture(tmp_path)
    event = threading.Event()
    original = wheels._wheel_metadata

    def cancelled(*args):
        result = original(*args)
        event.set()
        return result

    monkeypatch.setattr(wheels, "_wheel_metadata", cancelled)
    with pytest.raises(WheelValidationError, match="WHEEL_CANCELLED"):
        admit_wheel(path, spec, cancel=event)
    assert path.read_bytes()


@pytest.mark.parametrize("wheel", [b"Wheel-Version: 2.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n\n",
    b"Wheel-Version: 1.0\nRoot-Is-Purelib: maybe\nTag: py3-none-any\n\n",
    b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\nTag: py3-none-any\n\n",
    b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nBuild: 3\nTag: py3-none-any\n\n"])
def test_wheel_version_boolean_duplicate_tags_and_build_identity_are_checked(tmp_path, wheel):
    path, spec = wheel_fixture(tmp_path, wheel=wheel)
    with pytest.raises(WheelValidationError):
        admit_wheel(path, spec)


@pytest.mark.parametrize("member", ["alpha-1.0.dist-info/METADATA", "alpha-1.0.dist-info/WHEEL"])
def test_required_distribution_metadata_cannot_be_omitted(tmp_path, member):
    path, spec = wheel_fixture(tmp_path, remove=(member,))
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


def test_hash_admitted_direct_requirement_and_second_distribution_metadata_are_rejected(tmp_path):
    path, spec = wheel_fixture(tmp_path, requirements=("beta @ https://fixture.invalid/beta.whl",))
    with pytest.raises(WheelValidationError, match="WHEEL_REQUIREMENT"):
        admit_wheel(path, spec)
    path, spec = wheel_fixture(tmp_path, additions=(("beta-1.0.dist-info/METADATA", b"inert"),))
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA"):
        admit_wheel(path, spec)


def test_nul_truncation_and_local_central_filename_mismatch_are_rejected(tmp_path):
    path, spec = wheel_fixture(tmp_path)
    original = path.read_bytes()
    member = b"alpha/__init__.py"
    raw = original.replace(member, b"alpha/\x00_init__.py")
    assert len(raw) == len(original)
    path.write_bytes(raw)
    with pytest.raises(WheelValidationError, match="WHEEL_PATH"):
        admit_wheel(path, replace(spec, sha256=hashlib.sha256(raw).hexdigest()))
    raw = original.replace(member, b"alpha/__evil__.py", 1)
    path.write_bytes(raw)
    with pytest.raises(WheelValidationError, match="WHEEL_FORMAT"):
        admit_wheel(path, replace(spec, sha256=hashlib.sha256(raw).hexdigest()))


@pytest.mark.skipif(os.name != "nt", reason="Windows native snapshot identity")
def test_changed_native_source_identity_cannot_return_metadata(tmp_path, monkeypatch):
    path, spec = wheel_fixture(tmp_path)
    original = wheels._wheel_api
    source_handles, queried = set(), set()

    def api_factory():
        api = original()

        def create(value, *args):
            handle = api.CreateFileW(value, *args)
            if Path(value) == path:
                source_handles.add(handle)
            return handle

        def information(handle, pointer):
            result = api.GetFileInformationByHandle(handle, pointer)
            if handle in source_handles and handle in queried:
                info = ctypes.cast(pointer, ctypes.POINTER(wheels._DirectoryInformation)).contents
                info.written.dwLowDateTime ^= 1
            queried.add(handle)
            return result

        return SimpleNamespace(CreateFileW=create, CloseHandle=api.CloseHandle, ReadFile=api.ReadFile,
            SetFilePointerEx=api.SetFilePointerEx, GetFileInformationByHandle=information)

    monkeypatch.setattr(wheels, "_wheel_api", api_factory)
    with pytest.raises(WheelValidationError, match="WHEEL_INPUT_CHANGED"):
        admit_wheel(path, spec)
    assert path.read_bytes()


@pytest.mark.skipif(os.name != "nt", reason="Windows native ancestry cleanup")
def test_failed_ancestry_close_is_reachable_after_confirmed_source_close(tmp_path, monkeypatch):
    path, spec = wheel_fixture(tmp_path)
    original = wheels._wheel_api
    denied, allow = set(), threading.Event()

    def api_factory():
        api = original()

        def create(value, *args):
            handle = api.CreateFileW(value, *args)
            if Path(value) == path.parent:
                denied.add(handle)
            return handle

        def close(handle):
            return False if handle in denied and not allow.is_set() else api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=create, CloseHandle=close, ReadFile=api.ReadFile,
            SetFilePointerEx=api.SetFilePointerEx, GetFileInformationByHandle=api.GetFileInformationByHandle)

    monkeypatch.setattr(wheels, "_wheel_api", api_factory)
    with pytest.raises(WheelValidationError, match="WHEEL_READ_CLEANUP") as caught:
        admit_wheel(path, spec)
    owner = caught.value.retained_owners[0]
    assert owner.handle is None and owner.pins and not owner.retry_cleanup()
    with pytest.raises(OSError):
        tmp_path.rename(tmp_path.with_name(tmp_path.name + "-moved"))
    allow.set()
    assert owner.retry_cleanup() and not owner.cleanup_pending


@pytest.mark.skipif(os.name != "nt", reason="Windows native read errors")
def test_failed_read_and_source_close_preserve_owner_in_error(tmp_path, monkeypatch):
    path, spec = wheel_fixture(tmp_path)
    original = wheels._wheel_api
    denied, allow = set(), threading.Event()

    def api_factory():
        api = original()

        def create(value, *args):
            handle = api.CreateFileW(value, *args)
            if Path(value) == path:
                denied.add(handle)
            return handle

        def close(handle):
            return False if handle in denied and not allow.is_set() else api.CloseHandle(handle)

        return SimpleNamespace(CreateFileW=create, CloseHandle=close, ReadFile=lambda *_: False,
            SetFilePointerEx=api.SetFilePointerEx, GetFileInformationByHandle=api.GetFileInformationByHandle)

    monkeypatch.setattr(wheels, "_wheel_api", api_factory)
    with pytest.raises(WheelValidationError, match="WHEEL_READ_CLEANUP") as caught:
        admit_wheel(path, spec)
    owner = caught.value.retained_owners[0]
    assert owner.handle is not None and owner.pins
    allow.set()
    assert owner.retry_cleanup()


def test_marker_closure_uses_only_explicit_target_without_host_or_process_discovery(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Host environment or process discovery reached by target marker")

    monkeypatch.setattr(wheels.markers, "default_environment", forbidden)
    monkeypatch.setattr(wheels.markers.Marker, "evaluate", forbidden)
    for name in ("machine", "uname", "python_version", "win32_ver", "system", "release", "version"):
        monkeypatch.setattr(platform, name, forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "check_output", forbidden)
    condition = ("beta>=2; (sys_platform == 'win32' and os_name == 'nt'"
        " and platform_machine == 'AMD64' and platform_system == 'Windows'"
        " and platform_release == '10' and platform_version >= '10.0.19041'"
        " and python_version == '3.11' and '3.11.8' <= python_full_version"
        " and implementation_name == 'cpython' and implementation_version >= '3.11.8'"
        " and platform_python_implementation == 'CPython') and extra == 'Fast_Name'")
    alpha = descriptor(requirements=(condition, "linux-only; sys_platform in 'linux,darwin'"),
                       dependencies=("beta",), extras=("fast-name",), provided=("fast-name",))
    beta = descriptor("beta", version="2.0")
    result = validate_descriptor_closure((alpha, beta), (), ("alpha[Fast_Name]",), WheelTarget("3.11.9"))
    assert result[0].extras == ("fast-name",) and result[0].dependencies == ("beta",)


@pytest.mark.parametrize("condition", ["python_full_version ~= '3.11.0'",
    "python_version not in '3.8,3.9'", "'win32' == sys_platform",
    "(os_name != 'posix' and python_version >= '3.11') or platform_system == 'Darwin'",
    "extra == 'speed' or extra == 'fast_name'"])
def test_pinned_parsed_marker_evaluator_preserves_version_boolean_and_extra_semantics(monkeypatch, condition):
    monkeypatch.setattr(wheels.markers, "default_environment", lambda: pytest.fail("Host queried"))
    alpha = descriptor(requirements=("beta; " + condition,), dependencies=("beta",),
                       extras=("fast-name",), provided=("fast-name",))
    beta = descriptor("beta")
    assert validate_descriptor_closure((alpha, beta), (), ("alpha[fast-name]",), WheelTarget("3.11.9"))


def test_private_marker_evaluator_rejects_unreviewed_packaging_version(monkeypatch):
    monkeypatch.setattr(wheels.packaging, "__version__", "27.0")
    alpha = descriptor(requirements=("beta; sys_platform == 'win32'",), dependencies=("beta",))
    with pytest.raises(WheelValidationError, match="WHEEL_PACKAGING_VERSION"):
        validate_descriptor_closure((alpha, descriptor("beta")), (), ("alpha",))


def test_repeated_and_canonically_equivalent_requires_dist_preserve_multiplicity(tmp_path):
    raw = ("Beta_Name>=2,<3; sys_platform == 'win32'", "beta-name <3, >=2 ; sys_platform=='win32'",
           "Beta_Name>=2,<3; sys_platform == 'win32'", "gamma==1")
    path, spec = wheel_fixture(tmp_path, requirements=raw)
    canonical = ('beta-name<3,>=2; sys_platform == "win32"',) * 3 + ("gamma==1",)
    result = admit_wheel(path, spec, descriptor=descriptor(requirements=canonical))
    assert result.requires_dist == canonical and len(result.requires_dist) == len(raw)
    assert result.spec.metadata_sha256 == spec.metadata_sha256
    assert not (tmp_path / "alpha").exists()
    for altered in (canonical[1:], canonical + canonical[:1]):
        with pytest.raises(WheelValidationError, match="WHEEL_DESCRIPTOR_CHANGED"):
            admit_wheel(path, spec, descriptor=descriptor(requirements=altered))


def test_raw_metadata_hash_binds_repeated_headers_even_with_same_dependency_identity(tmp_path):
    repeated_dir, collapsed_dir = tmp_path / "repeated", tmp_path / "collapsed"
    repeated_dir.mkdir()
    collapsed_dir.mkdir()
    repeated, repeated_spec = wheel_fixture(repeated_dir, requirements=("beta>=2", "beta >= 2"))
    collapsed, collapsed_spec = wheel_fixture(collapsed_dir, requirements=("beta>=2",))
    assert admit_wheel(repeated, repeated_spec).requires_dist == ("beta>=2", "beta>=2")
    assert admit_wheel(collapsed, collapsed_spec).requires_dist == ("beta>=2",)
    assert repeated_spec.metadata_sha256 != collapsed_spec.metadata_sha256
    with pytest.raises(WheelValidationError, match="WHEEL_METADATA_CHANGED"):
        admit_wheel(collapsed, replace(collapsed_spec, metadata_sha256=repeated_spec.metadata_sha256))


def test_repeated_semantic_edges_resolve_one_identity_and_propagate_requested_extras():
    alpha = descriptor(requirements=("Beta[speed]>=2; extra == 'fast'", "beta[speed] >= 2; extra=='fast'",
                                     "missing>=3; extra == 'unused'", "missing >= 3; extra=='unused'"),
                       dependencies=("beta",), extras=("fast",), provided=("fast", "unused"))
    beta = descriptor("beta", version="2.0", requirements=("pip==25; extra == 'speed'",) * 2,
                      dependencies=("pip",), extras=("speed",), provided=("speed",))
    pip = descriptor("pip", version="25", tags=())
    result = validate_descriptor_closure((alpha, beta), (pip,), ("alpha[fast]==1.0",))
    assert [(item.name, item.extras, item.dependencies) for item in result] == [
        ("alpha", ("fast",), ("beta",)), ("beta", ("speed",), ("pip",)), ("pip", (), ())]
    assert len({item.name for item in result}) == len(result) == 3
    with pytest.raises(WheelValidationError, match="WHEEL_DEPENDENCY_CLOSURE"):
        validate_descriptor_closure((replace(alpha, extras=("fast", "unused")), beta),
                                    (pip,), ("alpha[fast,unused]==1.0",))


def test_repeated_inactive_extras_do_not_admit_unknown_dependencies():
    alpha = descriptor(requirements=("missing[speed]>=2; extra == 'fast'",) * 3,
                       provided=("fast",))
    result = validate_descriptor_closure((alpha,), (), ("alpha==1.0",))
    assert len(result) == 1 and result[0].name == "alpha"
    assert result[0].dependencies == result[0].extras == ()
    with pytest.raises(WheelValidationError, match="WHEEL_DEPENDENCY_CLOSURE"):
        validate_descriptor_closure((replace(alpha, extras=("fast",)),), (), ("alpha[fast]==1.0",))


@pytest.mark.parametrize("invalid", ["beta >= =", "beta @ https://fixture.invalid/beta.whl",
    "beta @ file:///C:/fixture/beta.whl", "beta @ https://fixture.invalid/beta.whl; extra == 'unused'"])
def test_valid_repetition_never_masks_malformed_or_direct_url_requirements(tmp_path, invalid):
    requirements = ("beta>=2", "beta >= 2", invalid)
    path, spec = wheel_fixture(tmp_path, requirements=requirements)
    with pytest.raises(WheelValidationError, match="WHEEL_REQUIREMENT"):
        admit_wheel(path, spec)
    with pytest.raises(WheelValidationError, match="WHEEL_REQUIREMENT"):
        validate_descriptor_closure((descriptor(requirements=requirements, dependencies=("beta",)),
                                     descriptor("beta", version="2.0")), (), ("alpha==1.0",))


def test_repeated_edges_do_not_skip_conflicting_versions_or_duplicate_declared_identities():
    alpha = descriptor(requirements=("beta>=2", "beta >= 2", "beta<2"), dependencies=("beta",))
    beta = descriptor("beta", version="2.0")
    with pytest.raises(WheelValidationError, match="WHEEL_DEPENDENCY_CLOSURE"):
        validate_descriptor_closure((alpha, beta), (), ("alpha==1.0",))
    alpha = replace(alpha, requires_dist=("beta>=2",) * 2, dependencies=("beta", "beta"))
    with pytest.raises(WheelValidationError, match="WHEEL_DEPENDENCY_CLOSURE"):
        validate_descriptor_closure((alpha, beta), (), ("alpha==1.0",))


def test_requirement_cap_counts_all_repeated_metadata_entries(tmp_path):
    requirements = ("beta>=2",) * 1024
    path, spec = wheel_fixture(tmp_path, requirements=requirements)
    result = admit_wheel(path, spec, descriptor=descriptor(requirements=requirements))
    assert len(result.requires_dist) == 1024 and set(result.requires_dist) == {"beta>=2"}
    closure = validate_descriptor_closure((descriptor(requirements=requirements, dependencies=("beta",)),
                                         descriptor("beta", version="2.0")), (), ("alpha==1.0",))
    assert len(closure) == 2 and closure[0].dependencies == ("beta",)
    path, spec = wheel_fixture(tmp_path, requirements=requirements + ("beta>=2",))
    with pytest.raises(WheelValidationError, match="WHEEL_DESCRIPTOR"):
        admit_wheel(path, spec)
    with pytest.raises(WheelValidationError, match="WHEEL_DESCRIPTOR"):
        validate_descriptor_closure((descriptor(requirements=requirements + ("beta>=2",)),), (), ("alpha",))


def test_closure_total_bound_counts_repetition_instead_of_unique_edges():
    nodes = tuple(descriptor(f"node-{index}", requirements=("seed==1",) * 1024,
                             dependencies=("seed",)) for index in range(16))
    roots = tuple(item.name + "==1.0" for item in nodes)
    seed = descriptor("seed", version="1", tags=())
    result = validate_descriptor_closure(nodes, (seed,), roots)
    assert len(result) == 17 and len({item.name for item in result}) == 17
    assert all(item.dependencies == ("seed",) for item in result if item.name != "seed")
    extra = descriptor("node-16", requirements=("seed==1",), dependencies=("seed",))
    with pytest.raises(WheelValidationError, match="WHEEL_LIMIT"):
        validate_descriptor_closure((*nodes, extra), (seed,), (*roots, "node-16==1.0"))
