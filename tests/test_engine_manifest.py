"""Catalog admission regression scenarios use metadata and inert fixture bytes."""

from dataclasses import replace
import json
from pathlib import Path
import sys

import pytest

from amika.setup.engine_manifest import (
    EngineComponent, EngineManifestError, DEFAULT_CATALOG_SHA256,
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
    assert manifest.schema_version == 4
    assert len(manifest.components) == 16
    assert DEFAULT_CATALOG_SHA256 in manifest.provenance
    assert sum(c.size_bytes for c in manifest.components) == 24_385_024_629
    base = "https://buckets.amika-is.me/v1/"
    items = {c.id: c for c in manifest.components}
    keys = {
        "sd-cli:cuda12": "sd-cli-cuda12-sd-master-bb6a0cc-bin-win-cuda12-x64.zip",
        "sd-cli:vulkan": "sd-master-d0c29f3-bin-win-vulkan-x64.zip",
        "cudart": "cudart-sd-bin-win-cu12-x64.zip",
        "comfyui-portable": "ComfyUI_windows_portable_nvidia.7z",
        "comfyui-gguf-node": "ComfyUI-GGUF.zip",
        "7zip-extractor": "7zr.exe",
        "comfyui-wheel-gguf": "integration-wheels/gguf-0.19.0-py3-none-any.whl",
        "comfyui-wheel-protobuf": "integration-wheels/protobuf-7.36.2-cp310-abi3-win_amd64.whl",
        "models[0]": "qwen-image-2.1-UC-Q5_K_M.gguf",
        "models[1]": "qwen_image_2.1_vae_bf16.safetensors",
        "models[2]": "Qwen3VL-8B-Instruct-Q4_K_M.gguf",
        "models[3]": "mmproj-Qwen3VL-8B-Instruct-F16.gguf",
        "models[4]": "qwen3vl_8b_int8_convrot.safetensors",
    }
    for name in ("7zip", "qwen-image", "sentencepiece"):
        key = "comfyui-terms-" + name
        keys[key] = f"downloads/{items[key].sha256}.blob"
    assert {c.id: c.url for c in manifest.components} == {k: base + v for k, v in keys.items()}
    assert items["sd-cli:vulkan"].version == "master-1348-d0c29f3"
    assert items["sd-cli:vulkan"].sha256 == "06d604b19a07f164b5c4add6883971ec88cd15652060090178422fcd8984d0d2"
    assert items["sd-cli:cuda12"].version == "master-1010-bb6a0cc"
    assert items["cudart"].version == "12.8.1 / master-1010-bb6a0cc"
    for item in manifest.components:
        validate_component(item)


def test_frozen_default_requires_the_exact_bundled_bytes(monkeypatch, tmp_path):
    source = Path(__file__).resolve().parents[1] / 'assets/managed-engines.json'
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(tmp_path), raising=False)
    target = tmp_path / 'assets/managed-engines.json'
    with pytest.raises(FileNotFoundError):
        load_default_manifest()
    target.parent.mkdir()
    target.write_bytes(source.read_bytes() + b' ')
    with pytest.raises(EngineManifestError, match='CATALOG_PROVENANCE_MISMATCH'):
        load_default_manifest()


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
