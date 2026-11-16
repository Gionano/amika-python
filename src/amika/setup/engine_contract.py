"""Bounded optional-environment metadata contracts; never bootstrap a runtime.

Contracts bind selected artifact identities, exact Python/wheel/model metadata
and fixed service protocols. Successful validation establishes metadata only.
The installer must still refuse bootstrap until its executable stages exist.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, is_dataclass
import hashlib
import json
from pathlib import PurePosixPath
import re
import types
from typing import get_args, get_origin, get_type_hints
import unicodedata
from urllib.parse import unquote, urlsplit

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.tags import parse_tag
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import InvalidVersion, Version

from .engine_manifest import (AMIKA_LICENSE_RESOURCE, BGE_SERVICE_RESOURCE, EngineComponent,
                              safe_destination, validate_component)
from .engine_wheels import MAX_WHEEL_TERMS_BYTES, is_wheel_terms_path, windows_cpython_tags


MAX_CONTRACT_BYTES = 1024 * 1024
MAX_FILES = 4096
MAX_DISTRIBUTIONS = 512
MAX_REQUIREMENTS = 1024
MAX_MODEL_FILES = 80
MAX_SHARDS = 64
MAX_SHARD_MAP = 16384
_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
_SOURCE_ID = re.compile(r"[a-z0-9][a-z0-9_.:\[\]-]{0,255}")
_HASH = re.compile(r"[a-f0-9]{64}")
_SHARD = re.compile(r"(model|pytorch_model)-([0-9]{5})-of-([0-9]{5})\.(safetensors|bin)")
_TOKENIZER_FILES = frozenset({"config.json", "tokenizer.json", "tokenizer_config.json",
                            "special_tokens_map.json", "sentencepiece.bpe.model"})
_WEIGHTS = frozenset({"model.safetensors", "pytorch_model.bin"})
_INDEXES = frozenset({"model.safetensors.index.json", "pytorch_model.bin.index.json"})


class EngineContractError(ValueError):
    def __init__(self, code="INVALID_CONTRACT"):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ContractFile:
    path: str
    sha256: str
    size_bytes: int
    component_id: str


@dataclass(frozen=True)
class CPythonIdentity:
    component_id: str
    version: str
    implementation: str
    abi_tag: str
    platform_tag: str
    environment_strategy: str
    executable: ContractFile
    stdlib_files: tuple[ContractFile, ...]
    native_files: tuple[ContractFile, ...]
    marker_environment: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class WheelDistribution:
    name: str
    version: str
    component_id: str
    filename: str
    metadata_sha256: str
    wheel_metadata_sha256: str
    record_sha256: str
    requires_python: str
    requires_dist: tuple[str, ...]
    dependencies: tuple[str, ...]
    tags: tuple[str, ...]
    extras: tuple[str, ...]
    provided_extras: tuple[str, ...]
    license_ids: tuple[str, ...]


@dataclass(frozen=True)
class BundledDistribution:
    name: str
    version: str
    component_id: str
    metadata_file: ContractFile
    record_file: ContractFile
    requires_python: str
    requires_dist: tuple[str, ...]
    dependencies: tuple[str, ...]
    extras: tuple[str, ...]
    provided_extras: tuple[str, ...]
    license_ids: tuple[str, ...]


@dataclass(frozen=True)
class ContractLicense:
    id: str
    name: str
    url: str
    terms_file: ContractFile


@dataclass(frozen=True)
class ModelContract:
    model_id: str
    tag: str
    dimensions: int
    revision: str
    files: tuple[ContractFile, ...]
    index_file: ContractFile | None
    shard_map: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ServiceContract:
    component_id: str
    executable_component_id: str
    script: ContractFile
    protocol: str
    host: str
    model_tag: str
    dimensions: int
    main_file: ContractFile | None
    node_component_id: str
    node_files: tuple[ContractFile, ...]
    bundled_distributions: tuple[BundledDistribution, ...]
    imports: tuple[str, ...]
    node_requirements: tuple[str, ...]


@dataclass(frozen=True)
class EngineBootstrapContract:
    schema_version: int
    engine: str
    variant: str
    source_component_ids: tuple[str, ...]
    python: CPythonIdentity
    wheels: tuple[WheelDistribution, ...]
    roots: tuple[str, ...]
    bootstrap_seed: tuple[str, ...]
    licenses: tuple[ContractLicense, ...]
    model: ModelContract | None
    service: ServiceContract


def _fail(code):
    raise EngineContractError(code)


def _id(value):
    if not _ID.fullmatch(value):
        _fail("INVALID_CONTRACT_ID")


def _source_id(value):
    if not _SOURCE_ID.fullmatch(value):
        _fail("INVALID_CONTRACT_COMPONENT_ID")


def _hash(value):
    if not _HASH.fullmatch(value):
        _fail("INVALID_CONTRACT_HASH")


def _alias(path):
    return unicodedata.normalize("NFKC", path).casefold()


def _path(value):
    try:
        if safe_destination(value) != value or len(value.split("/")) > 64:
            raise ValueError()
        if any(len(part.encode("utf-16-le")) > 510 for part in value.split("/")):
            raise ValueError()
    except (ValueError, UnicodeError):
        _fail("INVALID_CONTRACT_PATH")


def _plain_text(value, limit=2048):
    if (not value or len(value) > limit or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)):
        _fail("INVALID_CONTRACT_TEXT")


def _raw_source_destination(component):
    """Mirror raw publication without importing the installer dependency graph."""
    if component.bundled:
        return component.destination
    source_path = PurePosixPath(urlsplit(component.url).path)
    if source_path.suffix.lower() in (".zip", ".7z"):
        return None
    if component.kind != "extractor" and PurePosixPath(component.destination).suffix:
        return component.destination
    name = unquote(source_path.name)
    _path(name)
    destination = component.destination + "/" + name
    _path(destination)
    return destination


def _immutable(value, annotation):
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is types.UnionType:
        if value is None and type(None) in args:
            return
        for candidate in args:
            if candidate is not type(None) and type(value) is candidate:
                _immutable(value, candidate)
                return
        _fail("INVALID_CONTRACT_STRUCTURE")
    if origin is tuple:
        if type(value) is not tuple or len(value) > MAX_SHARD_MAP:
            _fail("MUTABLE_OR_UNBOUNDED_CONTRACT")
        if len(args) == 2 and args[1] is Ellipsis:
            for item in value:
                _immutable(item, args[0])
        elif len(value) != len(args):
            _fail("INVALID_CONTRACT_STRUCTURE")
        else:
            for item, expected in zip(value, args):
                _immutable(item, expected)
        return
    if is_dataclass(annotation):
        if type(value) is not annotation:
            _fail("INVALID_CONTRACT_STRUCTURE")
        hints = get_type_hints(annotation)
        for field in fields(annotation):
            _immutable(getattr(value, field.name), hints[field.name])
        return
    if type(value) is not annotation:
        _fail("INVALID_CONTRACT_STRUCTURE")


def _files(items, *, maximum=MAX_FILES):
    if not items or len(items) > maximum:
        _fail("INVALID_CONTRACT_FILE_COUNT")
    paths = set()
    for item in items:
        _path(item.path)
        _hash(item.sha256)
        _source_id(item.component_id)
        if not 0 < item.size_bytes <= 128 * 1024 ** 3:
            _fail("INVALID_CONTRACT_FILE_SIZE")
        alias = _alias(item.path)
        if alias in paths:
            _fail("DUPLICATE_CONTRACT_PATH")
        paths.add(alias)


def _names(values, *, allow_empty=False, maximum=MAX_DISTRIBUTIONS):
    if (not values and not allow_empty or len(values) > maximum
            or len(set(values)) != len(values) or tuple(sorted(values)) != values):
        _fail("INVALID_CONTRACT_NAMES")
    for value in values:
        if not value or canonicalize_name(value) != value or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value):
            _fail("INVALID_CONTRACT_NAMES")


def _distribution(item, python_version):
    _names((item.name,))
    try:
        if str(Version(item.version)) != item.version:
            raise ValueError()
        if item.requires_python:
            _plain_text(item.requires_python, 256)
        if Version(python_version) not in SpecifierSet(item.requires_python):
            _fail("PYTHON_VERSION_INCOMPATIBLE")
    except (InvalidVersion, InvalidSpecifier, ValueError):
        _fail("INVALID_DISTRIBUTION_VERSION")
    _source_id(item.component_id)
    _names(item.dependencies, allow_empty=True)
    _names(item.extras, allow_empty=True)
    _names(item.provided_extras, allow_empty=True)
    if not set(item.extras) <= set(item.provided_extras):
        _fail("UNKNOWN_DISTRIBUTION_EXTRA")
    if len(item.requires_dist) > MAX_REQUIREMENTS:
        _fail("INVALID_DISTRIBUTION_REQUIREMENTS")
    for text in item.requires_dist:
        _plain_text(text, 2048)
        try:
            requirement = Requirement(text)
        except InvalidRequirement:
            _fail("INVALID_DISTRIBUTION_REQUIREMENTS")
        if requirement.url is not None:
            _fail("DIRECT_DEPENDENCY_URL_FORBIDDEN")
    if not item.license_ids or len(item.license_ids) > 128 or len(set(item.license_ids)) != len(item.license_ids):
        _fail("INVALID_DISTRIBUTION_LICENSES")
    for id in item.license_ids:
        _id(id)


def _wheel(item, python_version, supported_tags):
    _distribution(item, python_version)
    _path(item.filename)
    if "/" in item.filename:
        _fail("INVALID_WHEEL_FILENAME")
    for digest in (item.metadata_sha256, item.wheel_metadata_sha256, item.record_sha256):
        _hash(digest)
    try:
        name, version, _, filename_tags = parse_wheel_filename(item.filename)
        tags = set()
        for text in item.tags:
            _plain_text(text, 128)
            parsed = parse_tag(text)
            if len(parsed) != 1 or str(next(iter(parsed))) != text:
                _fail("NONCANONICAL_WHEEL_TAG")
            tags.update(parsed)
    except (ValueError, TypeError):
        _fail("INVALID_WHEEL_FILENAME_OR_TAG")
    if (name != item.name or str(version) != item.version or not item.tags
            or len(item.tags) > 128 or len(set(item.tags)) != len(item.tags)
            or filename_tags != tags):
        _fail("WHEEL_IDENTITY_MISMATCH")
    if not tags & supported_tags:
        _fail("INCOMPATIBLE_WHEEL_TAG")


def _model(model):
    if (model.model_id != "BAAI/bge-m3" or model.tag != "bge-m3-d768" or model.dimensions != 768
            or not re.fullmatch("[a-f0-9]{40}", model.revision)):
        _fail("INVALID_BGE_MODEL_IDENTITY")
    _files(model.files, maximum=MAX_MODEL_FILES)
    parents = {str(PurePosixPath(file.path).parent) for file in model.files}
    by_name = {PurePosixPath(file.path).name: file for file in model.files}
    if len(parents) != 1 or not {"config.json", "tokenizer.json", "tokenizer_config.json"} <= set(by_name):
        _fail("BGE_MODEL_FILES_INCOMPLETE")
    if any(name not in _TOKENIZER_FILES | _WEIGHTS | _INDEXES and not _SHARD.fullmatch(name)
           for name in by_name):
        _fail("UNSUPPORTED_BGE_MODEL_FILE")
    if model.index_file is None:
        if (len(set(by_name) & _WEIGHTS) != 1 or set(by_name) & _INDEXES
                or model.shard_map or any(_SHARD.fullmatch(name) for name in by_name)):
            _fail("BGE_MODEL_WEIGHT_SET_INVALID")
        return
    index = model.index_file
    if (PurePosixPath(index.path).name not in _INDEXES or by_name.get(PurePosixPath(index.path).name) != index
            or index.size_bytes > 1024 * 1024 or set(by_name) & _WEIGHTS
            or len(set(by_name) & _INDEXES) != 1 or not 0 < len(model.shard_map) <= MAX_SHARD_MAP):
        _fail("INVALID_BGE_SHARD_INDEX")
    tensors, paths = set(), set()
    expected_extension = ".safetensors" if index.path.endswith("safetensors.index.json") else ".bin"
    for tensor, path in model.shard_map:
        _plain_text(tensor, 1024)
        _path(path)
        name = PurePosixPath(path).name
        if (tensor in tensors or not _SHARD.fullmatch(name) or not path.endswith(expected_extension)
                or by_name.get(name) is None or by_name[name].path != path):
            _fail("INVALID_BGE_SHARD_MAP")
        tensors.add(tensor)
        paths.add(path)
    present = {file.path for file in model.files if _SHARD.fullmatch(PurePosixPath(file.path).name)}
    if paths != present or not 0 < len(paths) <= MAX_SHARDS:
        _fail("BGE_MODEL_SHARDS_INCOMPLETE")
    family = "model" if expected_extension == ".safetensors" else "pytorch_model"
    indices = set()
    for path in paths:
        match = _SHARD.fullmatch(PurePosixPath(path).name)
        if (match[1] != family or int(match[3]) != len(paths)
                or int(match[2]) not in range(1, len(paths) + 1)):
            _fail("BGE_MODEL_SHARD_SEQUENCE_INVALID")
        indices.add(int(match[2]))
    if indices != set(range(1, len(paths) + 1)):
        _fail("BGE_MODEL_SHARD_SEQUENCE_INVALID")


def _referenced_files(contract):
    python, service = contract.python, contract.service
    items = [python.executable, *python.stdlib_files, *python.native_files, service.script,
             *(license.terms_file for license in contract.licenses), *service.node_files]
    if service.main_file is not None:
        items.append(service.main_file)
    for distribution in service.bundled_distributions:
        items += [distribution.metadata_file, distribution.record_file]
    if contract.model is not None:
        items += list(contract.model.files)
    return tuple(items)


def wheel_terms_member(terms_file, component):
    """Translate a logical wheel descendant to a case-exact archive member."""
    destination = _raw_source_destination(component)
    if (component.role != "package" or destination is None or not destination.endswith(".whl")
            or not terms_file.path.startswith(destination + "/")):
        _fail("WHEEL_TERMS_PATH_INVALID")
    member = terms_file.path[len(destination) + 1:]
    if not is_wheel_terms_path(member):
        _fail("WHEEL_TERMS_PATH_INVALID")
    return member


def validate_contract(contract: EngineBootstrapContract, components=None, *, verify_closure=True) -> None:
    """Validate immutable metadata. No filesystem, provider or process is queried."""
    _immutable(contract, EngineBootstrapContract)
    if (contract.schema_version != 1 or contract.engine not in ("bge", "comfyui")
            or contract.variant not in (("cpu", "cu128") if contract.engine == "bge" else ("",))):
        _fail("INVALID_BOOTSTRAP_CONTRACT_SCHEMA")
    if (not 0 < len(contract.source_component_ids) <= 512
            or len(set(contract.source_component_ids)) != len(contract.source_component_ids)
            or tuple(sorted(contract.source_component_ids)) != contract.source_component_ids):
        _fail("INVALID_CONTRACT_COMPONENT_IDS")
    for id in contract.source_component_ids:
        _source_id(id)
    python = contract.python
    _source_id(python.component_id)
    version_match = re.fullmatch(r"3\.(11|13)\.(?:0|[1-9][0-9]*)", python.version)
    if (version_match is None or python.implementation != "cpython"
            or contract.engine == "bge" and version_match[1] != "11"
            or python.abi_tag != f"cp3{version_match[1]}" or python.platform_tag != "win_amd64"
            or python.environment_strategy not in ("full_venv", "offline_embedded")
            or PurePosixPath(python.executable.path).name != "python.exe"):
        _fail("INVALID_CPYTHON_IDENTITY")
    minor = int(version_match[1])
    python_name = f"python3{minor}"
    environment = dict(python.marker_environment)
    expected_environment = {"implementation_name": "cpython", "implementation_version": python.version,
        "os_name": "nt", "platform_machine": "AMD64", "platform_python_implementation": "CPython",
        "platform_system": "Windows", "python_full_version": python.version,
        "python_version": f"3.{minor}", "sys_platform": "win32"}
    if (len(environment) != len(python.marker_environment)
            or set(environment) != set(expected_environment) | {"platform_release", "platform_version"}
            or any(environment[key] != value for key, value in expected_environment.items())
            or environment["platform_release"] not in ("10", "11")
            or not re.fullmatch(r"10\.0\.[0-9]+", environment["platform_version"])
            or int(environment["platform_version"].split(".")[-1]) < 19041
            or environment["platform_release"] == "11"
            and int(environment["platform_version"].split(".")[-1]) < 22000
            or tuple(sorted(python.marker_environment)) != python.marker_environment):
        _fail("INVALID_PYTHON_MARKER_ENVIRONMENT")
    _files((python.executable,))
    _files(python.stdlib_files)
    _files(python.native_files, maximum=128)
    if (any(file.component_id != python.component_id for file in
            (python.executable, *python.stdlib_files, *python.native_files))
            or not any(PurePosixPath(file.path).name == f"{python_name}.dll" for file in python.native_files)):
        _fail("CPYTHON_SOURCE_OR_NATIVE_RUNTIME_INVALID")
    runtime_root = str(PurePosixPath(python.executable.path).parent)
    if any(not file.path.startswith(runtime_root + "/") for file in
           (*python.stdlib_files, *python.native_files)):
        _fail("CPYTHON_RUNTIME_LAYOUT_MISMATCH")
    if (python.environment_strategy == "full_venv"
            and not any(file.path == runtime_root + "/Lib/venv/__init__.py"
                        for file in python.stdlib_files)):
        _fail("FULL_VENV_MODULE_CONTRACT_REQUIRED")
    if (python.environment_strategy == "offline_embedded"
            and not any(PurePosixPath(file.path).name == f"{python_name}._pth" for file in python.stdlib_files)):
        _fail("EMBEDDED_PYTHON_PATH_CONTRACT_REQUIRED")
    if len(contract.wheels) > MAX_DISTRIBUTIONS:
        _fail("DISTRIBUTION_COUNT_LIMIT")
    service = contract.service
    if (not service.host or service.host not in ("127.0.0.1", "::1")
            or service.executable_component_id != python.component_id
            or service.script.component_id != service.component_id
            or not service.script.path.endswith(".py")):
        _fail("INVALID_SERVICE_IDENTITY")
    _source_id(service.component_id)
    _files((service.script,))
    if (not service.imports or len(service.imports) > 128 or len(set(service.imports)) != len(service.imports)
            or tuple(sorted(service.imports)) != service.imports
            or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*", name)
                   for name in service.imports)):
        _fail("INVALID_SERVICE_IMPORT_CAPABILITIES")
    if contract.engine == "bge":
        if (contract.model is None or service.protocol != "bge_loopback_v1"
                or service.model_tag != "bge-m3-d768" or service.dimensions != 768
                or service.main_file is not None or service.node_component_id or service.node_files
                or service.bundled_distributions or service.node_requirements
                or not {"torch", "transformers", "tokenizers", "safetensors", "sentencepiece",
                        "huggingface_hub"} <= set(service.imports)):
            _fail("INVALID_BGE_SERVICE_CONTRACT")
        _model(contract.model)
    else:
        if (contract.model is not None or service.protocol != "comfyui_loopback_v1"
                or service.model_tag or service.dimensions != 0
                or service.main_file != service.script
                or PurePosixPath(service.script.path).name != "main.py"
                or not service.node_component_id or not service.node_files
                or not service.bundled_distributions or not service.node_requirements
                or "torch" not in service.imports):
            _fail("INVALID_COMFYUI_SERVICE_CONTRACT")
        _source_id(service.node_component_id)
        _files(service.node_files)
        if (not {"__init__.py", "requirements.txt"} <= {PurePosixPath(f.path).name for f in service.node_files}
                or any(f.component_id != service.node_component_id for f in service.node_files)):
            _fail("COMFYUI_NODE_INVENTORY_INCOMPLETE")
    bundled = service.bundled_distributions
    if len(bundled) > MAX_DISTRIBUTIONS:
        _fail("DISTRIBUTION_COUNT_LIMIT")
    names = [item.name for item in (*contract.wheels, *bundled)]
    if len(set(names)) != len(names):
        _fail("DUPLICATE_DISTRIBUTION_NAME")
    wheel_ids = [item.component_id for item in contract.wheels]
    if len(set(wheel_ids)) != len(wheel_ids):
        _fail("DUPLICATE_WHEEL_COMPONENT")
    compatible_wheels = windows_cpython_tags((3, minor))
    for wheel in contract.wheels:
        _wheel(wheel, python.version, compatible_wheels)
    for item in bundled:
        _distribution(item, python.version)
        _files((item.metadata_file, item.record_file))
        if (item.metadata_file.component_id != item.component_id or item.record_file.component_id != item.component_id
                or PurePosixPath(item.metadata_file.path).name != "METADATA"
                or PurePosixPath(item.record_file.path).name != "RECORD"):
            _fail("INVALID_BUNDLED_DISTRIBUTION_SOURCE")
    _names(contract.bootstrap_seed)
    if "pip" not in contract.bootstrap_seed or not set(contract.bootstrap_seed) <= set(names):
        _fail("PINNED_PIP_BOOTSTRAP_SEED_REQUIRED")
    if not 0 < len(contract.roots) <= MAX_DISTRIBUTIONS or len(set(contract.roots)) != len(contract.roots):
        _fail("INVALID_DISTRIBUTION_ROOTS")
    roots = set()
    by_name = {item.name: item for item in (*contract.wheels, *bundled)}
    for text in contract.roots:
        _plain_text(text)
        try:
            root = Requirement(text)
        except InvalidRequirement:
            _fail("INVALID_DISTRIBUTION_ROOTS")
        name = canonicalize_name(root.name)
        if (root.url is not None or root.marker is not None or name in roots or name not in by_name
                or str(root.specifier) != "==" + by_name[name].version
                or not set(root.extras) <= set(by_name[name].provided_extras)):
            _fail("INVALID_DISTRIBUTION_ROOTS")
        roots.add(name)
    if not set(contract.bootstrap_seed) <= roots:
        _fail("BOOTSTRAP_SEED_ROOT_REQUIRED")
    if contract.engine == "bge" and not {"torch", "transformers", "tokenizers", "safetensors",
        "sentencepiece", "huggingface-hub", "pip"} <= set(names):
        _fail("BGE_RUNTIME_DISTRIBUTIONS_INCOMPLETE")
    if contract.engine == "comfyui":
        if "torch" not in names or len(service.node_requirements) > MAX_REQUIREMENTS:
            _fail("COMFYUI_RUNTIME_DISTRIBUTIONS_INCOMPLETE")
        for text in service.node_requirements:
            _plain_text(text)
            try:
                requirement = Requirement(text)
            except InvalidRequirement:
                _fail("INVALID_NODE_REQUIREMENTS")
            if requirement.url is not None:
                _fail("DIRECT_DEPENDENCY_URL_FORBIDDEN")
            if requirement.marker is None or requirement.marker.evaluate({**environment, "extra": ""}):
                name = canonicalize_name(requirement.name)
                if (name not in by_name or Version(by_name[name].version) not in requirement.specifier
                        or not set(requirement.extras) <= set(by_name[name].provided_extras)):
                    _fail("NODE_REQUIREMENTS_NOT_SATISFIED")
    license_ids = set()
    wheels_by_component = {wheel.component_id: wheel for wheel in contract.wheels}
    wheel_terms = []
    distribution_license_owners = {}
    for item in (*contract.wheels, *bundled):
        for license_id in item.license_ids:
            distribution_license_owners.setdefault(license_id, []).append(item.name)
    if not 0 < len(contract.licenses) <= 128:
        _fail("LICENSE_COUNT_LIMIT")
    for license in contract.licenses:
        _id(license.id)
        _plain_text(license.name, 256)
        if license.id in license_ids:
            _fail("DUPLICATE_LICENSE_ID")
        license_ids.add(license.id)
        _files((license.terms_file,))
        wheel = wheels_by_component.get(license.terms_file.component_id)
        if license.terms_file.size_bytes > (MAX_WHEEL_TERMS_BYTES if wheel else 512 * 1024):
            _fail("LICENSE_TERMS_SIZE_LIMIT")
        if wheel is not None:
            if distribution_license_owners.get(license.id) != [wheel.name]:
                _fail("WHEEL_TERMS_OWNER_MISMATCH")
            wheel_terms.append(license)
        if license.url != AMIKA_LICENSE_RESOURCE:
            try:
                url = urlsplit(license.url)
                if (url.scheme != "https" or not url.hostname or url.username is not None
                        or url.password is not None or url.fragment or url.port not in (None, 443)):
                    raise ValueError()
            except ValueError:
                _fail("INVALID_LICENSE_URL")
    if any(not set(item.license_ids) <= license_ids for item in (*contract.wheels, *bundled)):
        _fail("UNKNOWN_DISTRIBUTION_LICENSE")
    declared = set(contract.source_component_ids)
    referenced = {python.component_id, service.component_id, service.executable_component_id,
                  *(item.component_id for item in (*contract.wheels, *bundled)),
                  *(file.component_id for file in _referenced_files(contract))}
    if service.node_component_id:
        referenced.add(service.node_component_id)
    if not referenced <= declared:
        _fail("UNDECLARED_CONTRACT_COMPONENT")
    seen = {}
    for file in _referenced_files(contract):
        alias = _alias(file.path)
        if alias in seen and seen[alias] != file:
            _fail("CONFLICTING_CONTRACT_FILE_IDENTITY")
        seen[alias] = file
    if components is not None:
        if type(components) is not tuple or any(type(c) is not EngineComponent for c in components):
            _fail("INVALID_SELECTED_CONTRACT_COMPONENTS")
        all_components = {c.id: c for c in components}
        selected = {id: c for id, c in all_components.items() if contract.engine in c.engines
                    and c.variant in ("", contract.variant)}
        if len(all_components) != len(components) or set(selected) != declared:
            _fail("OUT_OF_CONTRACT_SELECTED_COMPONENTS")
        for component in selected.values():
            try:
                validate_component(component)
            except ValueError:
                _fail("INVALID_SELECTED_CONTRACT_COMPONENTS")
        if any(contract.engine not in c.engines or c.variant not in ("", contract.variant)
               or c.when_os != "win32" for c in selected.values()):
            _fail("CONTRACT_COMPONENT_TARGET_MISMATCH")
        bundled_sources = {c.url: c for c in selected.values() if c.bundled}
        for terms in contract.licenses:
            if (terms.url == AMIKA_LICENSE_RESOURCE
                    and selected[terms.terms_file.component_id].url != AMIKA_LICENSE_RESOURCE):
                _fail("BUNDLED_BGE_SERVICE_LICENSE_REQUIRED")
        if bundled_sources:
            service_source = bundled_sources.get(BGE_SERVICE_RESOURCE)
            terms_source = bundled_sources.get(AMIKA_LICENSE_RESOURCE)
            if (service_source is None or terms_source is None
                    or service.component_id != service_source.id or not any(
                        license.terms_file.component_id == terms_source.id
                        and (license.name, license.url) == (service_source.license_name,
                                                           service_source.license_url)
                        and (license.name, license.url) == (terms_source.license_name,
                                                           terms_source.license_url)
                        for license in contract.licenses)):
                _fail("BUNDLED_BGE_SERVICE_LICENSE_REQUIRED")
        wheel_term_files = set()
        for terms in wheel_terms:
            source = selected[terms.terms_file.component_id]
            if terms.url != source.url:
                _fail("WHEEL_TERMS_SOURCE_MISMATCH")
            wheel_terms_member(terms.terms_file, source)
            wheel_term_files.add(terms.terms_file)
        for file in _referenced_files(contract):
            if file in wheel_term_files:
                continue
            source = selected[file.component_id]
            destination = source.destination
            if file.path != destination and not file.path.startswith(destination + "/"):
                _fail("CONTRACT_FILE_OUTSIDE_COMPONENT")
            raw_destination = _raw_source_destination(source)
            if raw_destination is not None:
                if (file.path != raw_destination or file.sha256 != source.sha256
                        or file.size_bytes != source.size_bytes):
                    _fail("RAW_CONTRACT_SOURCE_IDENTITY_MISMATCH")
        if contract.model is not None and any(selected[file.component_id].commit != contract.model.revision
                                              for file in contract.model.files):
            _fail("BGE_MODEL_SOURCE_REVISION_MISMATCH")
        for wheel in contract.wheels:
            source = selected[wheel.component_id]
            if PurePosixPath(urlsplit(source.url).path).name != wheel.filename:
                _fail("WHEEL_COMPONENT_FILENAME_MISMATCH")
        if any(not any(license.name == c.license_name and license.url == c.license_url
                       for license in contract.licenses) for c in selected.values()):
            _fail("COMPONENT_LICENSE_CONTRACT_INCOMPLETE")
    if len(_wire_bytes(contract)) > MAX_CONTRACT_BYTES:
        _fail("CONTRACT_SIZE_LIMIT")
    if verify_closure:
        try:
            from .engine_wheels import validate_descriptor_closure, WheelTarget
            target = WheelTarget(python_full_version=python.version,
                                 windows_release=environment["platform_release"],
                                 windows_version=environment["platform_version"])
            validate_descriptor_closure(contract.wheels, bundled=bundled, roots=contract.roots, target=target)
        except ImportError:
            _fail("CONTRACT_WHEEL_VERIFIER_UNAVAILABLE")
        except EngineContractError:
            raise
        except Exception as error:
            code = getattr(error, "code", "WHEEL_CLOSURE_INVALID")
            _fail(code if isinstance(code, str) and re.fullmatch("[A-Za-z0-9_]{1,64}", code)
                  else "WHEEL_CLOSURE_INVALID")


def _wire_bytes(contract):
    return json.dumps(asdict(contract), sort_keys=True, ensure_ascii=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def contract_digest(contract: EngineBootstrapContract) -> str:
    validate_contract(contract)
    return hashlib.sha256(_wire_bytes(contract)).hexdigest()


def contract_to_wire(contract: EngineBootstrapContract) -> dict:
    validate_contract(contract)
    return asdict(contract)


def _from_wire(value, annotation):
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is types.UnionType:
        if value is None and type(None) in args:
            return None
        remaining = [a for a in args if a is not type(None)]
        if len(remaining) != 1:
            _fail("INVALID_CONTRACT_STRUCTURE")
        return _from_wire(value, remaining[0])
    if origin is tuple:
        if not isinstance(value, (list, tuple)) or len(value) > MAX_SHARD_MAP:
            _fail("INVALID_CONTRACT_STRUCTURE")
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_from_wire(item, args[0]) for item in value)
        if len(value) != len(args):
            _fail("INVALID_CONTRACT_STRUCTURE")
        return tuple(_from_wire(item, expected) for item, expected in zip(value, args))
    if is_dataclass(annotation):
        hints = get_type_hints(annotation)
        if not isinstance(value, dict) or set(value) != {field.name for field in fields(annotation)}:
            _fail("UNKNOWN_OR_MISSING_CONTRACT_FIELD")
        return annotation(**{key: _from_wire(item, hints[key]) for key, item in value.items()})
    if type(value) is not annotation:
        _fail("INVALID_CONTRACT_STRUCTURE")
    return value


def contract_from_wire(wire: dict) -> EngineBootstrapContract:
    """Strict snake_case reconstruction; every field is required even when null."""
    try:
        result = _from_wire(wire, EngineBootstrapContract)
        validate_contract(result)
        return result
    except EngineContractError:
        raise
    except (TypeError, ValueError, OverflowError, RecursionError):
        _fail("INVALID_CONTRACT_STRUCTURE")


def model_manifest_to_wire(model: ModelContract) -> dict:
    """Standalone optional BGE service manifest, bound to the contract's files."""
    _immutable(model, ModelContract)
    _model(model)
    return {"schemaVersion": 1, "model": model.model_id, "tag": model.tag,
            "dimensions": model.dimensions, "revision": model.revision,
            "files": [{"path": PurePosixPath(file.path).name,
                       "sizeBytes": file.size_bytes, "sha256": file.sha256}
                      for file in sorted(model.files, key=lambda item: item.path)]}
