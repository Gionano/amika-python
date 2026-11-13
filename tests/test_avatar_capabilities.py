"""Device-free fixtures for Cubism availability, provenance, and acceptance fencing."""

from dataclasses import FrozenInstanceError
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import sys
from types import ModuleType

import pytest

from amika.avatar import capabilities as caps


def fixture_module(*, missing=(), aliases=(), version="1.0.0", sdk="5-r.5"):
    def never_call(*args, **kwargs):
        pytest.fail("Public-surface inspection must not construct or invoke a model")

    methods = {name for _, names in caps.FOUNDATION_METHODS for name in names}
    model = type("Model", (), {name: never_call for name in (methods - set(missing)) | set(aliases)})
    model.__init__ = never_call
    module = ModuleType("fixture_cubism")
    module.Model = model
    module.__version__, module.__csm_version__ = version, sdk
    return module


def baseline_fixture(monkeypatch):
    module = fixture_module()
    digest = caps.audit_cubism(module, inspect_binary=False).surface_sha256
    monkeypatch.setattr(caps, "AUDITED_SURFACE_SHA256", digest)
    monkeypatch.setitem(sys.modules, "live2d", module)
    extension = ModuleType("live2d._live2d")
    extension.__file__ = "explicit-fixture.pyd"
    monkeypatch.setitem(sys.modules, "live2d._live2d", extension)
    artifact = caps.NativeArtifact(caps.AUDITED_NATIVE_SHA256, 808960, 0x8664,
                                   ("PyInit__live2d",), ("python3.dll",))
    monkeypatch.setattr(caps, "inspect_native_artifact", lambda path: artifact)
    return module


def test_public_foundations_are_availability_without_model_or_device_calls():
    audit = caps.audit_cubism(fixture_module(), inspect_binary=False)
    report = audit.to_report()
    assert audit.inspected
    assert all(item["public_methods_observed"] for item in report["foundations"].values())
    assert not any(item["behavior_verified_by_this_audit"] for item in report["foundations"].values())
    assert not any(report[key] for key in ("full_renderer_contract_passed", "full_animation_parity",
                                          "migration_complete", "model_opened", "sdk_initialized",
                                          "device_opened"))
    assert audit.artifact is None and audit.artifact_error == "not_requested"


def test_matching_artifact_and_surface_identity_still_cannot_close_renderer_gate(monkeypatch):
    audit = caps.audit_cubism(baseline_fixture(monkeypatch))
    report = audit.to_report()
    assert audit.audited_baseline
    assert report["sdk_owned_draw_order"] is True
    assert report["render_order_getter_independently_required"] is False
    assert all(item["status"] == "missing_from_audited_binding"
               for item in report["renderer_requirements"].values())
    with pytest.raises(caps.CubismCapabilityError) as failure:
        caps.require_renderer_contract(audit)
    assert {key for key, _ in caps.RENDERER_REQUIREMENTS}.issubset(failure.value.blockers)
    assert "same_model_frame_behavior_unverified" in failure.value.blockers


def test_unknown_aliases_do_not_become_supported_renderer_semantics(monkeypatch):
    baseline_fixture(monkeypatch)
    module = fixture_module(aliases=("NewMotionManager", "GetDrawableOpacity", "GetDrawableVisibility",
                                     "GetPartOpacity", "CoreUpdate", "SetRenderTarget"))
    monkeypatch.setitem(sys.modules, "live2d", module)
    audit = caps.audit_cubism(module)
    assert not audit.audited_baseline
    assert "binding_candidate_unreviewed" in audit.blockers
    assert all(item["status"] == "candidate_semantics_unreviewed"
               for item in audit.to_report()["renderer_requirements"].values())
    with pytest.raises(caps.CubismCapabilityError):
        caps.require_renderer_contract(audit)


@pytest.mark.parametrize("version,sdk", [("1.0.1", "5-r.5"), ("1.0.0", "future-sdk")])
def test_new_package_or_sdk_is_unreviewed_even_with_same_method_names(monkeypatch, version, sdk):
    module = baseline_fixture(monkeypatch)
    module.__version__, module.__csm_version__ = version, sdk
    assert not caps.audit_cubism(module).audited_baseline


def test_same_version_different_native_bytes_requires_review(monkeypatch):
    module = baseline_fixture(monkeypatch)
    monkeypatch.setattr(caps, "inspect_native_artifact", lambda path: caps.NativeArtifact(
        "0" * 64, 808960, 0x8664, ("PyInit__live2d",), ()))
    assert not caps.audit_cubism(module).audited_baseline


def test_modified_report_cannot_authorize_full_renderer_contract():
    audit = caps.audit_cubism(fixture_module(), inspect_binary=False)
    report = audit.to_report()
    report["full_renderer_contract_passed"] = True
    report["full_animation_parity"] = True
    report["blockers"].clear()
    with pytest.raises(TypeError, match="immutable"):
        caps.require_renderer_contract(report)
    assert audit.to_report()["blockers"]
    assert not audit.to_report()["full_renderer_contract_passed"]
    with pytest.raises(FrozenInstanceError):
        audit.version = "accepted"


def test_safe_string_loader_absence_is_a_foundation_blocker_no_path_fallback():
    audit = caps.audit_cubism(fixture_module(missing=("LoadFromJsonString",),
                                            aliases=("LoadModelJson",)), inspect_binary=False)
    assert "missing_foundation:validated_metadata_loading" in audit.blockers
    assert audit.to_report()["foundations"]["validated_metadata_loading"]["missing_methods"] == [
        "LoadFromJsonString"]


def test_dynamic_getattr_and_properties_do_not_fabricate_public_methods():
    module = fixture_module(missing=("Draw",))

    class Derived(module.Model):
        Draw = property(lambda self: pytest.fail("Do not evaluate a descriptor"))

        def __getattr__(self, name):
            pytest.fail("Do not invoke dynamic method lookup")

    module.Model = Derived
    audit = caps.audit_cubism(module, inspect_binary=False)
    assert "Draw" not in audit.methods
    assert "missing_foundation:component_frame_updates" in audit.blockers


def test_noncallable_override_does_not_inherit_a_shadowed_public_method():
    module = fixture_module()
    module.Model = type("ShadowedModel", (module.Model,), {"Draw": None})
    assert "Draw" not in caps.audit_cubism(module, inspect_binary=False).methods


def test_import_failure_never_echoes_exception_paths_or_values(monkeypatch):
    def fail(name):
        raise OSError("PRIVATE-CREDENTIAL C:/Users/personal-token/model.moc3")

    monkeypatch.setattr(caps.importlib, "import_module", fail)
    report = caps.audit_cubism().to_report()
    assert report["inspection_error"] == "binding_inspection_failed"
    assert "PRIVATE" not in json.dumps(report)
    assert not report["public_inspection_completed"]


@pytest.mark.parametrize("version,sdk", [("credential value", "5-r.5"), ("1.0.0", "x" * 100)])
def test_metadata_is_bounded_and_value_safe(version, sdk):
    report = caps.audit_cubism(fixture_module(version=version, sdk=sdk),
                               inspect_binary=False).to_report()
    assert report["binding_version" if version != "1.0.0" else "sdk_reported"] == "unknown"


def test_more_than_bounded_public_methods_is_failed_inspection():
    module = fixture_module(aliases=tuple(f"Public{i}" for i in range(caps.MAX_PUBLIC_METHODS + 1)))
    assert not caps.audit_cubism(module, inspect_binary=False).inspected


@pytest.mark.parametrize("value", [0, 1, None, "yes"])
def test_binary_inspection_flag_requires_bool(value):
    with pytest.raises(TypeError):
        caps.audit_cubism(fixture_module(), inspect_binary=value)


def pe_fixture():
    data = bytearray(2048)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 0x3C, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<HH", data, 132, 0x8664, 1)
    struct.pack_into("<H", data, 148, 240)
    optional = 152
    struct.pack_into("<H", data, optional, 0x20B)
    struct.pack_into("<I", data, optional + 60, 512)
    struct.pack_into("<I", data, optional + 108, 16)
    struct.pack_into("<II", data, optional + 112, 0x1000, 100)
    struct.pack_into("<II", data, optional + 120, 0x1100, 40)
    section = optional + 240
    struct.pack_into("<IIII", data, section + 8, 1536, 0x1000, 1536, 512)
    struct.pack_into("<I", data, 512 + 24, 1)
    struct.pack_into("<I", data, 512 + 32, 0x1040)
    struct.pack_into("<I", data, 512 + 64, 0x1050)
    export_name = b"PyInit__live2d\0"
    data[512 + 80:512 + 80 + len(export_name)] = export_name
    struct.pack_into("<IIIII", data, 768, 0x1200, 0, 0, 0x1130, 0x1210)
    data[816:828] = b"python3.dll\0"
    return data


def write_pe(tmp_path, data=None):
    path = tmp_path / "fixture.pyd"
    path.write_bytes(pe_fixture() if data is None else data)
    return path


def test_bounded_pe64_file_reports_bytes_and_public_export_import_names(tmp_path):
    path = write_pe(tmp_path)
    artifact = caps.inspect_native_artifact(path)
    assert artifact.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    assert artifact.size == 2048
    assert artifact.exports == ("PyInit__live2d",)
    assert artifact.imports == ("python3.dll",)
    assert not artifact.audited_identity


@pytest.mark.parametrize("field,value", [
    ("dos", None), ("signature", None), ("pe-offset", 0xFFFFFFF0),
    ("optional-magic", 0x10B), ("directories", 100), ("sections", 100),
    ("export-count", caps.MAX_PE_NAMES + 1), ("export-rva", 0xFFFF0000),
    ("export-size", 1), ("import-size", 20), ("import-rva", 0xFFFF0000),
    ("section-raw", 0xFFFF0000),
])
def test_malformed_pe_tables_fail_before_unbounded_reads(tmp_path, field, value):
    data = pe_fixture()
    if field == "dos":
        data[:2] = b"no"
    elif field == "signature":
        data[128:132] = b"nope"
    else:
        offsets = {"pe-offset": ("I", 0x3C), "optional-magic": ("H", 152),
                   "directories": ("I", 152 + 108), "sections": ("H", 134),
                   "export-count": ("I", 512 + 24), "export-rva": ("I", 152 + 112),
                   "export-size": ("I", 152 + 116), "import-size": ("I", 152 + 124),
                   "import-rva": ("I", 152 + 120), "section-raw": ("I", 392 + 20)}
        fmt, offset = offsets[field]
        struct.pack_into("<" + fmt, data, offset, value)
    with pytest.raises(caps.ArtifactInspectionError):
        caps.inspect_native_artifact(write_pe(tmp_path, data))


def test_truncated_or_excessive_native_files_are_rejected(tmp_path, monkeypatch):
    with pytest.raises(caps.ArtifactInspectionError):
        caps.inspect_native_artifact(write_pe(tmp_path, b"MZ"))
    monkeypatch.setattr(caps, "MAX_NATIVE_BYTES", 1024)
    with pytest.raises(caps.ArtifactInspectionError):
        caps.inspect_native_artifact(write_pe(tmp_path))


def test_pe_with_no_core_import_does_not_imply_access_to_core_model(tmp_path):
    artifact = caps.inspect_native_artifact(write_pe(tmp_path))
    assert not any("cubism" in name.casefold() for name in artifact.imports)
    report = caps.audit_cubism(fixture_module(), inspect_binary=False).to_report()
    assert not report["renderer_requirements"]["standalone_core_evaluation"][
        "same_model_frame_behavior_verified"]


def load_script():
    path = Path(__file__).resolve().parents[1] / "scripts/audit_cubism.py"
    spec = importlib.util.spec_from_file_location("fixture_audit_cubism_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_cli_prints_audit_json_success_without_claiming_gate_acceptance(monkeypatch, capsys):
    script = load_script()
    monkeypatch.setattr(script, "audit_cubism", lambda: caps.audit_cubism(
        fixture_module(), inspect_binary=False))
    assert script.main([]) == 0
    report = json.loads(capsys.readouterr().out)
    assert not report["full_renderer_contract_passed"]
    assert script.main(["--require-renderer-contract"]) == 2


def test_cli_new_report_is_selected_isolated_and_never_overwritten(tmp_path, monkeypatch):
    script = load_script()
    monkeypatch.setattr(script, "audit_cubism", lambda: caps.audit_cubism(
        fixture_module(), inspect_binary=False))
    path = tmp_path / "audit.json"
    assert script.main(["--report", str(path)]) == 0
    saved = path.read_bytes()
    with pytest.raises(SystemExit) as failure:
        script.main(["--report", str(path)])
    assert failure.value.code == 2
    assert path.read_bytes() == saved


@pytest.mark.parametrize("report", ["../outside.json", "audit.json", ".local/outside.txt",
                                   ".local"])
def test_cli_report_admission_rejects_unselected_paths(report):
    with pytest.raises(SystemExit) as failure:
        load_script().main(["--report", report])
    assert failure.value.code == 2
