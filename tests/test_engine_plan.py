"""Explicit consent, hardware and provider-role admission regressions."""

from dataclasses import replace
import hashlib
import json

import pytest

from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_manifest import (
    EngineComponent, canonical_digest, load_default_manifest, make_manifest,
)
from amika.setup.engine_plan import (
    EnginePlanError, LicenseAcceptance, admit_plan, build_engine_plan, plan_from_wire,
    plan_summary, plan_to_wire, validate_engine_plan,
)


def hardware(**extra):
    return replace(EngineHardware(free_bytes=200 * 1024 ** 3), **extra)


def plan(engine="sdcpp", **extra):
    return build_engine_plan(load_default_manifest(), engine, hardware(**extra))


def consent(item, **extra):
    return replace(LicenseAcceptance(item.digest, tuple(x.key for x in item.licenses), True), **extra)


def test_gpu_variants_totals_and_disk_budget_are_current_metadata():
    vulkan = plan()
    cuda = plan(gpu_vendor="nvidia")
    assert vulkan.variant == "vulkan" and cuda.variant == "cuda12"
    assert not vulkan.blockers and not cuda.blockers
    assert {c.id for c in vulkan.components if c.role == "runtime_library"} == set()
    assert {c.id for c in cuda.components if c.role == "runtime_library"} == {"cudart"}
    assert (len(cuda.components), cuda.download_bytes) == (6, 12_990_553_019)
    assert (len(vulkan.components), vulkan.download_bytes) == (5, 12_107_599_099)
    assert vulkan.required_bytes > vulkan.download_bytes * 3
    assert "GPU_UNVERIFIED_VULKAN_RECOMMENDED" in vulkan.warnings


def test_explicit_cuda_requires_confirmed_nvidia_and_vulkan_can_override_nvidia():
    manifest = load_default_manifest()
    cuda = build_engine_plan(manifest, "sdcpp", hardware(), "cuda12")
    assert "NVIDIA_GPU_REQUIRED" in cuda.blockers
    assert any(c.id == "cudart" for c in cuda.components)
    vulkan = build_engine_plan(manifest, "sdcpp", hardware(gpu_vendor="nvidia"), "vulkan")
    assert vulkan.variant == "vulkan" and not vulkan.blockers


@pytest.mark.parametrize("fields,code", [
    ({"os_name": "linux"}, "WINDOWS_REQUIRED"), ({"arch": "arm64"}, "WINDOWS_X64_REQUIRED"),
    ({"windows_build": 19040}, "WINDOWS_BUILD_UNSUPPORTED"),
    ({"windows_build": None}, "WINDOWS_BUILD_UNVERIFIED"),
    ({"free_bytes": None}, "DISK_SPACE_UNVERIFIED"), ({"free_bytes": 1}, "INSUFFICIENT_DISK"),
])
def test_platform_and_space_fail_closed(fields, code):
    item = plan(**fields)
    assert code in item.blockers
    with pytest.raises(EnginePlanError):
        admit_plan(item, consent(item))


def test_default_comfyui_contract_and_shared_models_require_separate_consent():
    comfy = plan("comfyui")
    assert comfy.ready and len(comfy.components) == 11
    assert (comfy.download_bytes, comfy.required_bytes) == (17_267_275_791, 58_397_671_457)
    assert len(comfy.licenses) == 42
    assert {c.id for c in set(comfy.components).intersection(plan().components)} == {"models[0]", "models[1]"}
    assert plan_from_wire(json.loads(json.dumps(plan_to_wire(comfy)))) == comfy
    admit_plan(comfy, consent(comfy))
    with pytest.raises(EnginePlanError, match="LICENSE_ACCEPTANCE_REQUIRED"):
        admit_plan(comfy, consent(comfy, license_keys=()))


def test_legacy_comfyui_and_default_memory_catalog_gates():
    from pathlib import Path
    from amika.setup.engine_manifest import read_manifest

    legacy = read_manifest(Path(__file__).parent / "fixtures/managed-engines-v2.json")
    comfy = build_engine_plan(legacy, "comfyui", hardware())
    assert "COMFYUI_DEPENDENCY_CATALOG_REQUIRED" in comfy.blockers
    assert "COMFYUI_BOOTSTRAP_UNAVAILABLE" in comfy.blockers
    memory = plan("bge")
    assert memory.components == ()
    assert set(memory.blockers) == {"MANAGED_CPYTHON_CATALOG_REQUIRED",
        "MEMORY_PACKAGE_CATALOG_REQUIRED", "MEMORY_MODEL_CATALOG_REQUIRED",
        "MEMORY_SERVICE_CATALOG_REQUIRED", "MEMORY_BOOTSTRAP_UNAVAILABLE"}
    assert memory.variant == "cpu"
    assert plan("bge", gpu_vendor="nvidia").variant == "cu128"


def inert_catalog(engine):
    roles = ("interpreter", "package", "embedding", "service") if engine == "bge" else (
        "runtime", "package", "node", "diffusion", "vae", "text_encoder")
    content = b"Inert catalog record; this is not an executable environment."
    components = tuple(EngineComponent(
        role, role, f"https://fixture.invalid/{role}.bin",
        hashlib.sha256(content).hexdigest(), len(content), "MIT",
        "https://fixture.invalid/LICENSE", "file", f"fixture/{role}.bin",
        True, (engine,), role, version="1.0") for role in roles)
    return make_manifest(components)


@pytest.mark.parametrize("engine,code", [
    ("bge", "MEMORY_BOOTSTRAP_UNAVAILABLE"),
    ("comfyui", "COMFYUI_BOOTSTRAP_UNAVAILABLE"),
])
def test_role_complete_catalog_cannot_install_without_environment_bootstrap(tmp_path, engine, code):
    from amika.setup.engine_install import EngineInstaller
    from amika.setup.engine_store import EngineInstallStore

    item = build_engine_plan(inert_catalog(engine), engine, hardware())
    assert item.blockers == (code,) and not item.ready
    assert plan_from_wire(json.loads(json.dumps(plan_to_wire(item)))) == item

    def forbidden(*args, **kwargs):
        raise AssertionError("Blocked bootstrap reached disk, download or extraction work")

    class Downloader:
        download = staticmethod(forbidden)

    class Extractor:
        extract = staticmethod(forbidden)

    installer = EngineInstaller(EngineInstallStore(tmp_path), Downloader(), Extractor(),
                                disk_probe=forbidden)
    with pytest.raises(EnginePlanError, match=code):
        installer.install(item, consent(item), download_consent=True)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("engine", ["bge", "comfyui"])
def test_bootstrap_blocker_cannot_be_removed_by_rehashing_a_stored_plan(engine):
    item = build_engine_plan(inert_catalog(engine), engine, hardware())
    wire = plan_to_wire(item)
    wire["blockers"] = ()
    content = dict(wire)
    content.pop("digest")
    wire["digest"] = canonical_digest(content)
    with pytest.raises(EnginePlanError, match="INVALID_PLAN_SNAPSHOT"):
        plan_from_wire(wire)


def test_missing_projector_and_runtime_roles_block_install():
    original = load_default_manifest()
    without = make_manifest(c for c in original.components if c.role != "vision_projector")
    item = build_engine_plan(without, "sdcpp", hardware())
    assert "MISSING_REQUIRED_VISION_PROJECTOR" in item.blockers
    without = make_manifest(c for c in original.components if c.role != "runtime")
    item = build_engine_plan(without, "sdcpp", hardware())
    assert "MISSING_REQUIRED_RUNTIME" in item.blockers


def test_download_consent_and_all_exact_current_licenses_required():
    item = plan()
    admit_plan(item, consent(item))
    for acceptance, code in (
        (consent(item, download=False), "DOWNLOAD_CONSENT_REQUIRED"),
        (consent(item, license_keys=()), "LICENSE_ACCEPTANCE_REQUIRED"),
        (consent(item, license_keys=tuple(x.key for x in item.licenses) + ("extra",)),
            "LICENSE_ACCEPTANCE_REQUIRED"),
        (consent(item, license_keys=(item.licenses[0].key,) * len(item.licenses)),
            "LICENSE_ACCEPTANCE_REQUIRED"),
        (consent(item, plan_digest="0" * 64), "PLAN_CHANGED"),
    ):
        with pytest.raises(EnginePlanError, match=code):
            admit_plan(item, acceptance)


def test_manifest_or_plan_changes_invalidate_review():
    original = load_default_manifest()
    with pytest.raises(EnginePlanError, match="MANIFEST_CHANGED"):
        build_engine_plan(replace(original, digest="0" * 64), "sdcpp", hardware())
    item = plan()
    with pytest.raises(EnginePlanError, match="PLAN_CHANGED"):
        admit_plan(replace(item, download_bytes=item.download_bytes + 1), consent(item))
    newer = plan(free_bytes=item.hardware.free_bytes - 1)
    assert newer.digest != item.digest
    with pytest.raises(EnginePlanError, match="PLAN_CHANGED"):
        admit_plan(newer, consent(item))


def test_accepted_snapshot_roundtrip_preserves_original_hardware_and_digest():
    item = plan()
    wire = json.loads(json.dumps(plan_to_wire(item)))
    assert plan_from_wire(wire) == item
    validate_engine_plan(item)
    assert wire["hardware"]["free_bytes"] == item.hardware.free_bytes
    assert "INSTALLATION_IS_NOT_LAUNCH_OR_DEVICE_ACCEPTANCE" in plan_summary(item)["warnings"]


@pytest.mark.parametrize("mutate", [
    lambda w: w.update(extra="injected"),
    lambda w: w["components"][0].update(url="https://example.invalid/evil"),
    lambda w: w["hardware"].update(free_bytes=True),
    lambda w: w["components"][0].update(engines="sdcpp"),
    lambda w: w["licenses"][0].update(url="https://example.invalid/evil"),
    lambda w: w.update(components=w["components"] * 513),
])
def test_snapshot_tampering_and_shape_changes_rejected(mutate):
    wire = json.loads(json.dumps(plan_to_wire(plan())))
    mutate(wire)
    with pytest.raises(EnginePlanError, match="INVALID_PLAN_SNAPSHOT"):
        plan_from_wire(wire)


def test_removing_blockers_even_with_recomputed_digest_is_rejected():
    item = plan(free_bytes=1)
    wire = plan_to_wire(item)
    wire["blockers"] = ()
    content = dict(wire)
    content.pop("digest")
    wire["digest"] = canonical_digest(content)
    with pytest.raises(EnginePlanError, match="INVALID_PLAN_SNAPSHOT"):
        plan_from_wire(wire)
