"""Catalog admission regression scenarios use metadata and inert fixture bytes."""

from dataclasses import replace
import json

import pytest

from amika.setup.engine_manifest import (
    EngineComponent, EngineManifestError, REFERENCE_CATALOG_SHA256,
    load_default_manifest, make_manifest, parse_manifest, read_manifest, safe_destination,
    same_or_nested_destination, validate_component,
)


def component(id="runtime", destination="runtime/sdcpp/vulkan", **overrides):
    data = dict(id=id, name="Fixture runtime", url="https://example.invalid/v1/runtime.zip",
                sha256="a" * 64, size_bytes=8, license_name="Fixture license",
                license_url="https://example.invalid/v1/LICENSE", kind="runtime",
                destination=destination, required=True, engines=("sdcpp",), role="runtime",
                version="v1")
    data.update(overrides)
    return EngineComponent(**data)


def raw(item):
    return {"id": item.id, "name": item.name, "url": item.url, "sha256": item.sha256,
            "sizeBytes": item.size_bytes, "licenseName": item.license_name,
            "licenseUrl": item.license_url, "kind": item.kind,
            "destination": item.destination, "required": item.required,
            "engines": list(item.engines), "role": item.role,
            "when": {"os": item.when_os, "gpuVendor": item.when_gpu},
            "version": item.version, **({"variant": item.variant} if item.variant else {})}


def test_default_catalog_exact_metadata_and_provenance():
    manifest = load_default_manifest()
    assert manifest.schema_version == 2
    assert len(manifest.components) == 11
    assert REFERENCE_CATALOG_SHA256 in manifest.provenance
    assert {c.variant for c in manifest.components if c.id.startswith("sd-cli:")} == {
        "cuda12", "vulkan"}
    for item in manifest.components:
        validate_component(item)


@pytest.mark.parametrize("destination", ["../x", "a/../x", "/x", "C:/x", "\\\\host\\x",
    "a//x", "a/./x", "a/x.", "a/x ", "a/x:stream", "con/file", "a/NUL.txt", "COM1",
    "lpt².txt", "a/fi*le", "a/x\0", "a/\ud800", ""])
def test_windows_destination_aliases_and_escapes_rejected(destination):
    with pytest.raises(EngineManifestError, match="UNSAFE_COMPONENT_DESTINATION"):
        safe_destination(destination)


@pytest.mark.parametrize("overrides", [
    {"url": "http://example.invalid/v1/a"}, {"url": "https://user:secret@example.invalid/a"},
    {"url": "https://example.invalid/a#fragment"}, {"url": "https://example.invalid:80/a"},
    {"url": "TODO pinned url"}, {"sha256": "z" * 64}, {"sha256": "A" * 64},
    {"size_bytes": True}, {"size_bytes": 0}, {"size_bytes": 2 ** 53}, {"required": 1},
    {"version": "latest"}, {"version": "master"}, {"version": "", "commit": "short"},
    {"version": "", "commit": ""}, {"engines": ("sdcpp", "sdcpp")},
    {"engines": ("cloud",)}, {"engines": ["sdcpp"]}, {"role": "execute"},
    {"when_os": "linux"}, {"when_gpu": "intel"}, {"destination": "a\\b"},
])
def test_incomplete_or_unsafe_metadata_rejected(overrides):
    with pytest.raises(EngineManifestError):
        validate_component(component(**overrides))


def test_legacy_v1_infers_roles_and_keeps_migration_warning():
    runtime = raw(component())
    node = raw(component("node", "runtime/comfyui/nodes", engines=("comfyui",), role="node"))
    model = raw(component("model", "models/vae.bin", kind="vae"))
    for item in (runtime, node, model):
        for key in ("engines", "role", "when"):
            item.pop(key)
    manifest = parse_manifest({"schemaVersion": 1, "components": {
        "comfyui-portable": {**runtime, "destination": "runtime/comfyui"},
        "comfyui-gguf-node": node, "sd-cli": runtime,
        "cudart": {**runtime, "destination": "runtime/cudart"}, "models": [model]}})
    assert manifest.warnings == ("LEGACY_V1_CONDITIONS_INFERRED",)
    assert next(c for c in manifest.components if c.id == "models[0]").role == "vae"
    assert next(c for c in manifest.components if c.id == "models[0]").engines == (
        "comfyui", "sdcpp")


def test_native_flat_catalog_preserves_explicit_memory_engine_roles():
    item = component("bge-python", "runtime/memory/python", engines=("bge",),
                     role="interpreter", version="3.11.9")
    manifest = parse_manifest({"schemaVersion": 3, "components": [raw(item)]})
    assert manifest.components == (item,)


def test_cross_variant_collisions_are_case_and_unicode_normalized():
    first = component(variant="cuda12", when_gpu="nvidia", destination="runtime/Caf\u00e9")
    second = component("vulkan", "RUNTIME/Cafe\u0301/nested", variant="vulkan")
    assert same_or_nested_destination(first.destination, second.destination)
    second = replace(second, destination=safe_destination(second.destination))
    with pytest.raises(EngineManifestError, match="CROSS_VARIANT"):
        make_manifest((first, second))


def test_only_explicit_runtime_node_library_overlays_allowed():
    runtime = component()
    library = component("lib", runtime.destination, role="runtime_library")
    assert len(make_manifest((runtime, library)).components) == 2
    model = component("model", runtime.destination + "/weight.gguf", role="diffusion")
    with pytest.raises(EngineManifestError, match="DESTINATION_COLLISION"):
        make_manifest((runtime, model))
    with pytest.raises(EngineManifestError, match="DUPLICATE_COMPONENT_ID"):
        make_manifest((runtime, replace(library, id="RUNTIME")))


def test_duplicate_keys_unknown_fields_and_provenance_mismatch(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text('{"schemaVersion":3,"schemaVersion":2,"components":[]}', encoding="utf-8")
    with pytest.raises(EngineManifestError):
        read_manifest(path)
    path.write_text(json.dumps({"schemaVersion": 3, "components": [raw(component())]}))
    with pytest.raises(EngineManifestError, match="PROVENANCE_MISMATCH"):
        read_manifest(path, expected_sha256="0" * 64)
    data = {"schemaVersion": 3, "components": [{**raw(component()), "execute": "evil"}]}
    with pytest.raises(EngineManifestError, match="FIELDS"):
        parse_manifest(data)


def test_manifest_size_and_count_bounded(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_bytes(b" " * (1024 * 1024 + 1))
    with pytest.raises(EngineManifestError, match="TOO_LARGE"):
        read_manifest(path)
    with pytest.raises(EngineManifestError, match="COUNT"):
        make_manifest(())
    with pytest.raises(EngineManifestError, match="GROUPS"):
        parse_manifest({"schemaVersion": 3, "components": [raw(component())] * 513})
