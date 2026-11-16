"""Semantic contracts use inert metadata, never optional runtimes or models."""

from dataclasses import FrozenInstanceError, replace
import hashlib
import json

import pytest

from amika.setup.engine_contract import (
    BundledDistribution, ContractFile, ContractLicense, CPythonIdentity,
    EngineBootstrapContract, EngineContractError, ModelContract, ServiceContract,
    WheelDistribution, contract_digest, contract_from_wire, contract_to_wire,
    model_manifest_to_wire, validate_contract,
)
from amika.setup.engine_manifest import EngineComponent


def fixture_contract(engine="bge", variant="cpu"):
    """Return a complete inert contract and corresponding pinned source metadata."""
    variant = variant if engine == "bge" else ""
    components = []
    license_name, license_url = "Fixture license", "https://example.invalid/v1/LICENSE"
    def digest(text):
        return hashlib.sha256(text.encode()).hexdigest()
    def source(id, destination, role, filename=None, kind="fixture"):
        filename = filename or id + ".zip"
        body = id if filename.endswith((".zip", ".7z", ".whl")) else destination
        components.append(EngineComponent(id, "Inert " + id,
            "https://example.invalid/v1/" + filename, digest(body), len(body), license_name,
            license_url, kind, destination, True, (engine,), role, variant=variant,
            version="fixture-v1", commit="a" * 40 if role == "embedding" else ""))
    def file(path, id):
        return ContractFile(path, digest(path), len(path), id)
    python_root = "runtime/" + engine + "/python"
    source("python", "runtime/" + engine, "interpreter" if engine == "bge" else "runtime")
    python = CPythonIdentity("python", "3.11.9", "cpython", "cp311", "win_amd64", "full_venv",
        file(python_root + "/python.exe", "python"),
        (file(python_root + "/Lib/os.py", "python"), file(python_root + "/Lib/venv/__init__.py", "python")),
        (file(python_root + "/python311.dll", "python"),),
        tuple(sorted({"implementation_name": "cpython", "implementation_version": "3.11.9",
            "os_name": "nt", "platform_machine": "AMD64", "platform_python_implementation": "CPython",
            "platform_release": "10", "platform_system": "Windows", "platform_version": "10.0.19041",
            "python_full_version": "3.11.9", "python_version": "3.11", "sys_platform": "win32"}.items())))
    source("license", "licenses/fixture.txt", "service", "fixture.txt")
    license = ContractLicense("fixture", license_name, license_url, file("licenses/fixture.txt", "license"))
    names = ("huggingface-hub", "pip", "safetensors", "sentencepiece", "tokenizers", "torch", "transformers") \
        if engine == "bge" else ("gguf", "pip")
    wheels = []
    for name in names:
        filename = name.replace("-", "_") + "-1.0.0-py3-none-any.whl"
        id = "wheel-" + name
        source(id, "wheels/" + filename, "package", filename, "wheel")
        wheels.append(WheelDistribution(name, "1.0.0", id, filename, digest(name + "METADATA"),
            digest(name + "WHEEL"), digest(name + "RECORD"), ">=3.11,<3.12", (), (),
            ("py3-none-any",), (), (), ("fixture",)))
    if engine == "bge":
        source("service", "service/bge.py", "service", "bge.py")
        files = []
        for name in ("config.json", "tokenizer.json", "tokenizer_config.json", "model.safetensors"):
            id = "model-" + name.replace(".", "-")
            path = "models/bge/" + name
            source(id, path, "embedding", name)
            files.append(file(path, id))
        model = ModelContract("BAAI/bge-m3", "bge-m3-d768", 768, "a" * 40, tuple(files), None, ())
        service = ServiceContract("service", "python", file("service/bge.py", "service"),
            "bge_loopback_v1", "127.0.0.1", "bge-m3-d768", 768, None, "", (), (),
            tuple(sorted(("torch", "transformers", "tokenizers", "safetensors", "sentencepiece",
                          "huggingface_hub"))), ())
        roots = tuple(name + "==1.0.0" for name in names)
    else:
        source("node", "runtime/comfyui/ComfyUI/custom_nodes/fixture", "node")
        script = file("runtime/comfyui/ComfyUI/main.py", "python")
        prefix = python_root + "/Lib/site-packages/torch-1.0.0.dist-info/"
        bundled = BundledDistribution("torch", "1.0.0", "python", file(prefix + "METADATA", "python"),
            file(prefix + "RECORD", "python"), ">=3.11,<3.12", (), (), (), (), ("fixture",))
        node_files = (file("runtime/comfyui/ComfyUI/custom_nodes/fixture/__init__.py", "node"),
                      file("runtime/comfyui/ComfyUI/custom_nodes/fixture/requirements.txt", "node"))
        service = ServiceContract("python", "python", script, "comfyui_loopback_v1", "127.0.0.1",
            "", 0, script, "node", node_files, (bundled,), ("torch",), ("gguf==1.0.0",))
        model = None
        roots = ("gguf==1.0.0", "pip==1.0.0", "torch==1.0.0")
    contract = EngineBootstrapContract(1, engine, variant, tuple(sorted(c.id for c in components)),
        python, tuple(wheels), roots, ("pip",), (license,), model, service)
    return contract, tuple(components)


@pytest.mark.parametrize("engine,variant", [("bge", "cpu"), ("bge", "cu128"), ("comfyui", "")])
def test_complete_metadata_roundtrip_digest_and_fixed_protocol(engine, variant):
    contract, components = fixture_contract(engine, variant)
    validate_contract(contract, components)
    wire = json.loads(json.dumps(contract_to_wire(contract)))
    assert contract_from_wire(wire) == contract
    assert len(contract_digest(contract)) == 64
    assert contract_digest(contract) == contract_digest(contract_from_wire(wire))
    with pytest.raises(FrozenInstanceError):
        contract.engine = "sdcpp"


def test_comfyui_contract_accepts_cp313_and_rejects_cp311_extension_tag():
    contract, components = fixture_contract("comfyui")
    environment = dict(contract.python.marker_environment)
    environment.update(implementation_version="3.13.14", python_full_version="3.13.14",
                       python_version="3.13")
    library = contract.python.native_files[0]
    python = replace(contract.python, version="3.13.14", abi_tag="cp313",
                     native_files=(replace(library, path=library.path.replace("311", "313")),),
                     marker_environment=tuple(sorted(environment.items())))
    bundled = tuple(replace(item, requires_python=">=3.13")
                    for item in contract.service.bundled_distributions)
    contract = replace(contract, python=python,
                       service=replace(contract.service, bundled_distributions=bundled),
                       wheels=tuple(replace(item, requires_python=">=3.13") for item in contract.wheels))
    validate_contract(contract, components)
    assert contract_from_wire(contract_to_wire(contract)) == contract

    gguf, pip = contract.wheels
    wrong = replace(gguf, filename="gguf-1.0.0-cp311-cp311-win_amd64.whl",
                    tags=("cp311-cp311-win_amd64",))
    with pytest.raises(EngineContractError, match="INCOMPATIBLE_WHEEL_TAG"):
        validate_contract(replace(contract, wheels=(wrong, pip)))
    with pytest.raises(EngineContractError, match="INVALID_CPYTHON_IDENTITY"):
        validate_contract(replace(contract, engine="bge", variant="cpu"))


def test_complete_inactive_extras_above_old_limit_and_bounded_rejection():
    """Real Transformers metadata has over 128 edges, including inactive extras."""
    from amika.setup.engine_contract import MAX_REQUIREMENTS
    contract, components = fixture_contract()
    distribution = contract.wheels[-1]
    requirements = tuple(f"fixture{i}>=1; extra == 'inactive'" for i in range(227))
    requirements += requirements[:14]
    modified = replace(distribution, requires_dist=requirements, provided_extras=("inactive",))
    candidate = replace(contract, wheels=(*contract.wheels[:-1], modified))
    validate_contract(candidate, components)
    assert contract_from_wire(contract_to_wire(candidate)) == candidate
    oversized = replace(modified, requires_dist=tuple(
        f"fixture{i}>=1; extra == 'inactive'" for i in range(MAX_REQUIREMENTS + 1)))
    with pytest.raises(EngineContractError):
        validate_contract(replace(candidate, wheels=(*contract.wheels[:-1], oversized)), components)


@pytest.mark.parametrize("mutation", [
    lambda c: replace(c, schema_version=4), lambda c: replace(c, engine="sdcpp"),
    lambda c: replace(c, variant="auto"), lambda c: replace(c, source_component_ids=list(c.source_component_ids)),
    lambda c: replace(c, wheels=list(c.wheels)), lambda c: replace(c, roots=("pip>=1",)),
    lambda c: replace(c, bootstrap_seed=()),
    lambda c: replace(c, python=replace(c.python, version="3.12.1")),
    lambda c: replace(c, python=replace(c.python, version="3.11.x")),
    lambda c: replace(c, python=replace(c.python, abi_tag="cp312")),
    lambda c: replace(c, python=replace(c.python, platform_tag="win32")),
    lambda c: replace(c, python=replace(c.python, implementation="pypy")),
    lambda c: replace(c, python=replace(c.python, environment_strategy="frozen_amika")),
    lambda c: replace(c, python=replace(c.python, native_files=())),
    lambda c: replace(c, python=replace(c.python, marker_environment=())),
    lambda c: replace(c, python=replace(c.python, marker_environment=c.python.marker_environment + (("extra", ""),))),
    lambda c: replace(c, service=replace(c.service, host="localhost")),
    lambda c: replace(c, service=replace(c.service, host="0.0.0.0")),
    lambda c: replace(c, service=replace(c.service, dimensions=1024)),
    lambda c: replace(c, service=replace(c.service, imports=("torch",))),
    lambda c: replace(c, service=replace(c.service, protocol="http_server_any")),
    lambda c: replace(c, service=replace(c.service, executable_component_id="service")),
    lambda c: replace(c, model=replace(c.model, revision="main")),
    lambda c: replace(c, model=replace(c.model, dimensions=1024)),
    lambda c: replace(c, model=replace(c.model, files=c.model.files[:-1])),
    lambda c: replace(c, licenses=()),
])
def test_unknown_mutable_incompatible_and_incomplete_contracts_rejected(mutation):
    contract, _ = fixture_contract()
    with pytest.raises(EngineContractError):
        validate_contract(mutation(contract))


@pytest.mark.parametrize("field", ["extra", "component_id", "schemaVersion"])
def test_unknown_or_mixed_case_wire_fields_rejected(field):
    contract, _ = fixture_contract()
    wire = contract_to_wire(contract)
    wire[field] = "injected"
    with pytest.raises(EngineContractError, match="FIELD"):
        contract_from_wire(wire)


def test_missing_nested_fields_and_bool_integer_rejected():
    contract, _ = fixture_contract()
    wire = contract_to_wire(contract)
    wire["python"]["executable"].pop("sha256")
    with pytest.raises(EngineContractError, match="FIELD"):
        contract_from_wire(wire)
    wire = contract_to_wire(contract)
    wire["model"]["dimensions"] = True
    with pytest.raises(EngineContractError, match="STRUCTURE"):
        contract_from_wire(wire)


def test_global_other_engine_components_permitted_selected_extras_rejected():
    contract, components = fixture_contract()
    unrelated = replace(components[0], id="unrelated", engines=("sdcpp",),
                        destination="runtime/unrelated", variant="vulkan")
    validate_contract(contract, components + (unrelated,))
    with pytest.raises(EngineContractError, match="OUT_OF_CONTRACT"):
        validate_contract(contract, components + (replace(unrelated, engines=("bge",), variant="cpu"),))
    with pytest.raises(EngineContractError, match="OUT_OF_CONTRACT"):
        validate_contract(contract, components[:-1])


@pytest.mark.parametrize("path", ["../python.exe", "C:/python.exe", "runtime/p/CON.txt",
                                  "runtime/p/python.exe.", "runtime/p/x:stream"])
def test_expected_file_path_escapes_and_windows_aliases_rejected(path):
    contract, _ = fixture_contract()
    identity = replace(contract.python, executable=replace(contract.python.executable, path=path))
    with pytest.raises(EngineContractError):
        validate_contract(replace(contract, python=identity))


def test_conflicting_alias_file_metadata_rejected():
    contract, _ = fixture_contract()
    license = replace(contract.licenses[0], terms_file=replace(contract.python.executable,
        path=contract.python.executable.path.upper(), sha256="b" * 64))
    with pytest.raises(EngineContractError, match="CONFLICTING"):
        validate_contract(replace(contract, licenses=(license,)))


def test_wheel_identity_wrong_platform_and_missing_runtime_distributions_rejected():
    contract, _ = fixture_contract()
    wheel = contract.wheels[0]
    for changed in (
        replace(wheel, filename="wrong-1.0.0-py3-none-any.whl"),
        replace(wheel, filename="huggingface_hub-1.0.0-cp312-cp312-win_amd64.whl",
                tags=("cp312-cp312-win_amd64",)),
        replace(wheel, metadata_sha256="not-a-hash"),
        replace(wheel, requires_python=">=3.12"),
        replace(wheel, requires_dist=("remote @ https://example.invalid/pkg.whl",)),
        replace(wheel, extras=("unknown",)),
    ):
        with pytest.raises(EngineContractError):
            validate_contract(replace(contract, wheels=(changed, *contract.wheels[1:])))
    wheels = tuple(w for w in contract.wheels if w.name != "torch")
    roots = tuple(r for r in contract.roots if not r.startswith("torch=="))
    with pytest.raises(EngineContractError, match="BGE_RUNTIME"):
        validate_contract(replace(contract, wheels=wheels, roots=roots))


def test_embedded_strategy_requires_hashed_pth_identity():
    contract, _ = fixture_contract()
    python = replace(contract.python, environment_strategy="offline_embedded")
    with pytest.raises(EngineContractError, match="PATH_CONTRACT"):
        validate_contract(replace(contract, python=python))
    pth = replace(python.stdlib_files[0], path="runtime/bge/python/python311._pth")
    validate_contract(replace(contract, python=replace(python, stdlib_files=(*python.stdlib_files, pth))))


def sharded(contract):
    base = tuple(file for file in contract.model.files if not file.path.endswith("model.safetensors"))
    template = contract.model.files[-1]
    index = replace(template, path="models/bge/model.safetensors.index.json")
    shard = replace(template, path="models/bge/model-00001-of-00001.safetensors")
    model = replace(contract.model, files=(*base, index, shard), index_file=index,
                    shard_map=(("encoder.weight", shard.path),))
    return replace(contract, model=model)


def test_exact_shard_map_and_standalone_export():
    contract, _ = fixture_contract()
    contract = sharded(contract)
    validate_contract(contract)
    wire = model_manifest_to_wire(contract.model)
    assert wire["schemaVersion"] == 1 and wire["dimensions"] == 768
    assert all("/" not in item["path"] for item in wire["files"])
    for model in (
        replace(contract.model, shard_map=()),
        replace(contract.model, shard_map=(("encoder.weight", "models/bge/missing.safetensors"),)),
        replace(contract.model, shard_map=contract.model.shard_map * 2),
        replace(contract.model, files=contract.model.files[:-1]),
    ):
        with pytest.raises(EngineContractError):
            validate_contract(replace(contract, model=model))


def test_comfy_node_and_bundled_metadata_are_explicit_and_required():
    contract, _ = fixture_contract("comfyui")
    for changed in (
        replace(contract.service, node_files=contract.service.node_files[:1]),
        replace(contract.service, node_requirements=()),
        replace(contract.service, bundled_distributions=()),
        replace(contract.service, node_requirements=("missing>=1",)),
        replace(contract.service, imports=()),
    ):
        with pytest.raises(EngineContractError):
            validate_contract(replace(contract, service=changed))


def test_file_count_limit_and_duplicate_component_ids_rejected():
    contract, _ = fixture_contract()
    with pytest.raises(EngineContractError):
        validate_contract(replace(contract, source_component_ids=contract.source_component_ids * 2))
    with pytest.raises(EngineContractError):
        validate_contract(replace(contract, python=replace(contract.python,
            stdlib_files=contract.python.stdlib_files * 4097)))


def test_raw_expected_files_are_bound_to_actual_source_metadata():
    contract, components = fixture_contract()
    changed = tuple(replace(c, sha256="b" * 64) if c.id == "service" else c for c in components)
    with pytest.raises(EngineContractError, match="RAW_CONTRACT_SOURCE_IDENTITY"):
        validate_contract(contract, changed)


def test_declared_dependency_edges_missing_members_and_unknown_markers_rejected():
    contract, _ = fixture_contract()
    first = contract.wheels[0]
    for wheel in (
        replace(first, requires_dist=("missing>=1",), dependencies=("missing",)),
        replace(first, dependencies=("torch",)),
        replace(first, requires_dist=('torch; undefined_marker == "yes"',)),
        replace(first, requires_dist=('torch; extra == "gpu"',), extras=("gpu",), provided_extras=("gpu",)),
    ):
        with pytest.raises(EngineContractError):
            validate_contract(replace(contract, wheels=(wheel, *contract.wheels[1:])))


def test_marker_patch_architecture_and_windows_release_are_explicit():
    contract, _ = fixture_contract()
    for field, value in (("platform_machine", "ARM64"), ("python_full_version", "3.11.0"),
                         ("implementation_name", "pypy"), ("platform_release", "11")):
        environment = dict(contract.python.marker_environment)
        environment[field] = value
        python = replace(contract.python, marker_environment=tuple(sorted(environment.items())))
        with pytest.raises(EngineContractError, match="MARKER_ENVIRONMENT"):
            validate_contract(replace(contract, python=python))


def test_full_venv_expected_module_and_runtime_layout_are_bound():
    contract, _ = fixture_contract()
    for python in (
        replace(contract.python, stdlib_files=contract.python.stdlib_files[:1]),
        replace(contract.python, native_files=(replace(contract.python.native_files[0],
            path="runtime/unrelated/python311.dll"),)),
    ):
        with pytest.raises(EngineContractError):
            validate_contract(replace(contract, python=python))


def test_license_terms_mutation_changes_contract_identity():
    contract, _ = fixture_contract()
    license = replace(contract.licenses[0], terms_file=replace(contract.licenses[0].terms_file,
                                                               sha256="b" * 64))
    changed = replace(contract, licenses=(license,))
    assert contract_digest(changed) != contract_digest(contract)


def test_remote_code_file_and_huge_shard_descriptor_rejected():
    contract, _ = fixture_contract()
    unknown = replace(contract.model.files[-1], path="models/bge/model.py")
    with pytest.raises(EngineContractError, match="UNSUPPORTED_BGE_MODEL_FILE"):
        validate_contract(replace(contract, model=replace(contract.model,
            files=(*contract.model.files, unknown))))
    contract = sharded(contract)
    path = contract.model.shard_map[0][1]
    mapping = tuple(("tensor." + "x" * 100 + str(i), path) for i in range(16384))
    with pytest.raises(EngineContractError, match="CONTRACT_SIZE_LIMIT"):
        validate_contract(replace(contract, model=replace(contract.model, shard_map=mapping)))


def test_raw_folder_destination_cannot_escape_exact_payload_identity():
    contract, components = fixture_contract()
    changed = tuple(replace(c, destination="service", sha256="b" * 64)
                    if c.id == "service" else c for c in components)
    with pytest.raises(EngineContractError, match="RAW_CONTRACT_SOURCE_IDENTITY"):
        validate_contract(contract, changed)
    changed = tuple(replace(c, destination="service") if c.id == "service" else c for c in components)
    validate_contract(contract, changed)
    wrong_script = replace(contract.service.script, path="service/other.py")
    with pytest.raises(EngineContractError, match="RAW_CONTRACT_SOURCE_IDENTITY"):
        validate_contract(replace(contract, service=replace(contract.service, script=wrong_script)), changed)


def test_raw_filename_percent_decoding_and_extractor_folder_conventions():
    contract, components = fixture_contract()
    changed = tuple(replace(c, destination="service", url="https://example.invalid/v1/bge%2epy")
                    if c.id == "service" else c for c in components)
    validate_contract(contract, changed)
    changed = tuple(replace(c, kind="extractor", destination="licenses")
                    if c.id == "license" else c for c in components)
    validate_contract(contract, changed)
    changed = tuple(replace(c, kind="extractor") if c.id == "license" else c for c in components)
    with pytest.raises(EngineContractError, match="RAW_CONTRACT_SOURCE_IDENTITY"):
        validate_contract(contract, changed)


def test_raw_url_percent_encoded_traversal_rejected_before_publication():
    contract, components = fixture_contract()
    changed = tuple(replace(c, destination="service", url="https://example.invalid/v1/%2e%2e%2fbge.py")
                    if c.id == "service" else c for c in components)
    with pytest.raises(EngineContractError, match="CONTRACT_PATH"):
        validate_contract(contract, changed)


@pytest.mark.parametrize("name", [
    "model-1-of-1.safetensors", "model-00009-of-00099.safetensors",
    "model-00000-of-00001.safetensors", "model-00001-of-00002.safetensors",
    "pytorch_model-00001-of-00001.safetensors",
])
def test_shard_width_sequence_total_and_family_match_standalone_admission(name):
    contract, _ = fixture_contract()
    contract = sharded(contract)
    shard = replace(contract.model.files[-1], path="models/bge/" + name)
    model = replace(contract.model, files=(*contract.model.files[:-1], shard),
                    shard_map=(("encoder.weight", shard.path),))
    with pytest.raises(EngineContractError):
        model_manifest_to_wire(model)
    with pytest.raises(EngineContractError):
        validate_contract(replace(contract, model=model))


@pytest.mark.parametrize("commit", ["", "b" * 40])
@pytest.mark.parametrize("with_shards", [False, True])
def test_every_model_source_binds_the_same_immutable_revision(commit, with_shards):
    contract, components = fixture_contract()
    if with_shards:
        old_weight = contract.model.files[-1]
        old_component = next(source for source in components if source.id == old_weight.component_id)
        entries = []
        added = []
        for id, name in (("model-index", "model.safetensors.index.json"),
                         ("model-shard", "model-00001-of-00001.safetensors")):
            path = "models/bge/" + name
            digest = hashlib.sha256(path.encode()).hexdigest()
            entry = ContractFile(path, digest, len(path), id)
            entries.append(entry)
            added.append(replace(old_component, id=id, destination=path, sha256=digest,
                                 size_bytes=len(path), url="https://example.invalid/v1/" + name))
        model = replace(contract.model, files=(*contract.model.files[:-1], *entries), index_file=entries[0],
                        shard_map=(("encoder.weight", entries[1].path),))
        components = tuple(source for source in components if source.id != old_weight.component_id) + tuple(added)
        contract = replace(contract, model=model,
                           source_component_ids=tuple(sorted(source.id for source in components)))
    validate_contract(contract, components)
    for source_id in {file.component_id for file in contract.model.files}:
        changed = tuple(replace(source, commit=commit) if source.id == source_id else source
                        for source in components)
        with pytest.raises(EngineContractError, match="BGE_MODEL_SOURCE_REVISION_MISMATCH"):
            validate_contract(contract, changed)
