"""Pinned optional-engine catalogs. Parsing never downloads or accepts licenses."""

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
from typing import TYPE_CHECKING
import unicodedata
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from .engine_contract import EngineBootstrapContract


MAX_MANIFEST_BYTES = 1024 * 1024
MAX_COMPONENTS = 512
MAX_RESOURCE_BYTES = 1024 * 1024
REFERENCE_CATALOG_SHA256 = "519cc689dce6506d3e82bb0ff5b42c157db9b2dd92ec76a660c781103df36404"
REFERENCE_CATALOG_SOURCE = "my waipu/setup/manifest.json (read-only migration reference)"
ENGINES = ("comfyui", "sdcpp", "bge")
ROLES = ("runtime", "runtime_library", "node", "diffusion", "vae", "text_encoder",
         "vision_projector", "interpreter", "package", "embedding", "service", "license")
BGE_SERVICE_RESOURCE = "amika-resource:bge-service"
AMIKA_LICENSE_RESOURCE = "amika-resource:amika-license"
_BUNDLED_BGE_FILES = {
    BGE_SERVICE_RESOURCE: ("service", "service/bge.py"),
    AMIKA_LICENSE_RESOURCE: ("license", "licenses/amika.txt"),
}
_FIELDS = {"id", "name", "url", "sha256", "sizeBytes", "licenseName", "licenseUrl", "kind",
           "destination", "required", "engines", "role", "when", "variant", "version", "commit"}
_GROUPS = ("comfyui-portable", "comfyui-gguf-node", "sd-cli", "cudart", "constraints",
           "7zip-extractor", "models")
_RESERVED = re.compile(r"^(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)", re.I)


class EngineManifestError(ValueError):
    """A safe catalog diagnostic; never includes signed URLs or credentials."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def canonical_digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def safe_destination(value: str) -> str:
    if not isinstance(value, str) or not value or len(value.encode("utf-8", "surrogatepass")) > 2048:
        raise EngineManifestError("UNSAFE_COMPONENT_DESTINATION")
    value = value.replace("\\", "/")
    parts = value.split("/")
    if any(not part or part in (".", "..") or part != part.rstrip(" .")
           or _RESERVED.match(part) or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
           or any(0xD800 <= ord(c) <= 0xDFFF for c in part) for part in parts):
        raise EngineManifestError("UNSAFE_COMPONENT_DESTINATION")
    return unicodedata.normalize("NFC", value)


def same_or_nested_destination(first: str, second: str) -> bool:
    a, b = safe_destination(first).casefold(), safe_destination(second).casefold()
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _text(value, field: str, *, limit=2048) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > limit
            or any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in value)
            or re.search(r"\b(?:TODO|TBD|PLACEHOLDER)\b|<[^>]+>", value, re.I)):
        raise EngineManifestError("INVALID_COMPONENT_" + field.upper())
    return value


def _url(value, field: str) -> str:
    value = _text(value, field)
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.password is not None or parsed.fragment or parsed.port not in (None, 443)
                or any(c.isspace() for c in value)):
            raise ValueError()
    except ValueError:
        raise EngineManifestError("INVALID_COMPONENT_" + field.upper()) from None
    return value


@dataclass(frozen=True)
class EngineComponent:
    id: str
    name: str
    url: str
    sha256: str
    size_bytes: int
    license_name: str
    license_url: str
    kind: str
    destination: str
    required: bool
    engines: tuple[str, ...]
    role: str
    when_os: str = "win32"
    when_gpu: str = "any"
    variant: str = ""
    version: str = ""
    commit: str = ""

    @property
    def license_key(self) -> str:
        return hashlib.sha256((self.license_name + "\0" + self.license_url).encode()).hexdigest()

    @property
    def bundled(self) -> bool:
        return isinstance(self.url, str) and self.url in _BUNDLED_BGE_FILES


def validate_component(component: EngineComponent) -> None:
    if not isinstance(component, EngineComponent):
        raise EngineManifestError("INVALID_COMPONENT")
    for name in ("id", "name", "license_name", "kind"):
        _text(getattr(component, name), name, limit=256)
    if component.bundled:
        if ((component.role, component.destination) != _BUNDLED_BGE_FILES[component.url]
                or component.kind != "authored_resource" or component.engines != ("bge",)
                or component.license_url != AMIKA_LICENSE_RESOURCE
                or component.when_os != "win32" or component.when_gpu != "any"
                or component.variant not in ("", "cpu", "cu128") or component.required is not True):
            raise EngineManifestError("INVALID_BUNDLED_BGE_COMPONENT")
    else:
        _url(component.url, "url")
        if component.kind == "authored_resource":
            raise EngineManifestError("INVALID_BUNDLED_BGE_COMPONENT")
    if not component.bundled:
        _url(component.license_url, "license_url")
    if not isinstance(component.sha256, str) or not re.fullmatch("[a-f0-9]{64}", component.sha256):
        raise EngineManifestError("INVALID_COMPONENT_SHA256")
    if (type(component.size_bytes) is not int or not 0 < component.size_bytes <= 2 ** 53 - 1
            or component.bundled and component.size_bytes > MAX_RESOURCE_BYTES
            or type(component.required) is not bool):
        raise EngineManifestError("INVALID_COMPONENT_SIZE_OR_REQUIRED")
    if safe_destination(component.destination) != component.destination:
        raise EngineManifestError("NONCANONICAL_COMPONENT_DESTINATION")
    if (type(component.engines) is not tuple or not component.engines
            or any(e not in ENGINES for e in component.engines)
            or len(set(component.engines)) != len(component.engines)
            or component.role not in ROLES or component.when_os not in ("win32", "any")
            or component.when_gpu not in ("nvidia", "any")
            or component.variant not in ("", "cuda12", "vulkan", "cpu", "cu128")):
        raise EngineManifestError("INVALID_COMPONENT_CONDITIONS")
    if not component.version and not component.commit:
        raise EngineManifestError("COMPONENT_PIN_REQUIRED")
    if component.version:
        _text(component.version, "version", limit=256)
        if component.version.casefold() in ("latest", "main", "master", "head"):
            raise EngineManifestError("COMPONENT_PIN_REQUIRED")
    if component.commit and not re.fullmatch("[a-f0-9]{40}", component.commit):
        raise EngineManifestError("INVALID_COMPONENT_COMMIT")


@dataclass(frozen=True)
class EngineManifest:
    schema_version: int
    components: tuple[EngineComponent, ...]
    warnings: tuple[str, ...]
    digest: str
    provenance: str = "explicit catalog; artifact provenance unverified until download admission"
    contracts: tuple["EngineBootstrapContract", ...] = ()


def make_manifest(components, *, schema_version=3, warnings=(), provenance="explicit catalog",
                  contracts=()):
    if type(schema_version) is not int or schema_version not in (1, 2, 3, 4):
        raise EngineManifestError("INVALID_MANIFEST_SCHEMA")
    if (not isinstance(warnings, (list, tuple))
            or any(not isinstance(w, str) or len(w) > 256 for w in warnings)
            or not isinstance(provenance, str) or len(provenance) > 2048):
        raise EngineManifestError("INVALID_MANIFEST_PROVENANCE")
    components = tuple(components)
    if not 0 < len(components) <= MAX_COMPONENTS:
        raise EngineManifestError("INVALID_COMPONENT_COUNT")
    for component in components:
        validate_component(component)
        if schema_version != 4 and component.bundled:
            raise EngineManifestError("BOOTSTRAP_CONTRACT_SCHEMA_REQUIRED")
    if len({c.id.casefold() for c in components}) != len(components):
        raise EngineManifestError("DUPLICATE_COMPONENT_ID")
    for index, first in enumerate(components):
        for second in components[index + 1:]:
            if not same_or_nested_destination(first.destination, second.destination):
                continue
            if first.variant and second.variant and first.variant != second.variant:
                raise EngineManifestError("CROSS_VARIANT_DESTINATION_COLLISION")
            # Only a runtime's explicit node/library overlay can share its tree.
            overlay = {first.role, second.role}
            if (overlay <= {"runtime", "runtime_library", "node"}
                    and set(first.engines) & set(second.engines)):
                continue
            raise EngineManifestError("COMPONENT_DESTINATION_COLLISION")
    if not isinstance(contracts, (list, tuple)) or len(contracts) > 3:
        raise EngineManifestError("INVALID_BOOTSTRAP_CONTRACTS")
    contracts = tuple(contracts)
    if schema_version != 4 and contracts:
        raise EngineManifestError("BOOTSTRAP_CONTRACT_SCHEMA_REQUIRED")
    contract_values = []
    if schema_version == 4:
        from .engine_contract import contract_to_wire, validate_contract
        identities = set()
        for contract in contracts:
            validate_contract(contract, components=components)
            identity = contract.engine, contract.variant
            if identity in identities:
                raise EngineManifestError("DUPLICATE_BOOTSTRAP_CONTRACT")
            identities.add(identity)
            contract_values.append(contract_to_wire(contract))
        engines = {engine for component in components for engine in component.engines
                   if engine in ("bge", "comfyui")}
        if engines - {engine for engine, _ in identities}:
            raise EngineManifestError("MISSING_BOOTSTRAP_CONTRACT")
        if any(component.bundled and not any(component.id in contract.source_component_ids
                                             for contract in contracts)
               for component in components):
            raise EngineManifestError("MISSING_BOOTSTRAP_CONTRACT")
    warnings = tuple(warnings)
    content = {"schema_version": schema_version,
               "components": [asdict(c) for c in components],
               "warnings": warnings, "provenance": provenance}
    if schema_version == 4:
        content["contracts"] = contract_values
        if len(json.dumps(content, ensure_ascii=True, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode()) > MAX_MANIFEST_BYTES:
            raise EngineManifestError("MANIFEST_TOO_LARGE")
    digest = canonical_digest(content)
    return EngineManifest(schema_version, components, warnings, digest, provenance, contracts)


def _component(raw, id: str, schema: int) -> EngineComponent:
    if not isinstance(raw, dict) or raw.keys() - _FIELDS:
        raise EngineManifestError("UNKNOWN_OR_INVALID_COMPONENT_FIELDS")
    raw = dict(raw)
    if schema == 1:
        model = id.startswith("models[")
        comfy = id.startswith("comfyui") or id in ("constraints", "7zip-extractor")
        kind = raw.get("kind", "")
        destination = raw.get("destination", "")
        role = ("node" if id == "comfyui-gguf-node" else "runtime_library"
                if id in ("cudart", "constraints", "7zip-extractor") else "runtime"
                if not model else "diffusion" if re.search("diffusion|unet", kind, re.I)
                else "vae" if re.search("vae", kind, re.I) else "vision_projector"
                if re.search("mmproj|projector", destination, re.I) else "text_encoder")
        raw.setdefault("engines", ["comfyui", "sdcpp"] if model else ["comfyui" if comfy else "sdcpp"])
        raw.setdefault("role", role)
        raw.setdefault("when", {"gpuVendor": "any", "os": "any"})
    when = raw.get("when")
    if (not isinstance(when, dict) or set(when) != {"gpuVendor", "os"}
            or schema in (2, 3, 4) and when.get("os") != "win32"):
        raise EngineManifestError("INVALID_COMPONENT_CONDITIONS")
    engines = raw.get("engines")
    if not isinstance(engines, list):
        raise EngineManifestError("INVALID_COMPONENT_ENGINES")
    try:
        result = EngineComponent(id, raw["name"], raw["url"], raw["sha256"].lower(), raw["sizeBytes"],
                                 raw["licenseName"], raw["licenseUrl"], raw["kind"],
                                 safe_destination(raw["destination"]), raw["required"], tuple(engines),
                                 raw["role"], when["os"], when["gpuVendor"], raw.get("variant", ""),
                                 raw.get("version", ""), raw.get("commit", "").lower())
    except (KeyError, AttributeError, TypeError):
        raise EngineManifestError("MISSING_OR_INVALID_COMPONENT_METADATA") from None
    validate_component(result)
    return result


def parse_manifest(data, *, provenance="explicit catalog") -> EngineManifest:
    if (not isinstance(data, dict)
            or set(data) - {"$schema", "schemaVersion", "components", "contracts"}
            or type(data.get("schemaVersion")) is not int
            or data["schemaVersion"] not in (1, 2, 3, 4)):
        raise EngineManifestError("INVALID_MANIFEST_SCHEMA")
    schema = data["schemaVersion"]
    groups = data.get("components")
    entries = []
    if schema != 4 and "contracts" in data:
        raise EngineManifestError("BOOTSTRAP_CONTRACT_SCHEMA_REQUIRED")
    if schema in (3, 4):
        if not isinstance(groups, list) or len(groups) > MAX_COMPONENTS:
            raise EngineManifestError("INVALID_COMPONENT_GROUPS")
        entries = [_component(raw, raw.get("id", "") if isinstance(raw, dict) else "", schema)
                   for raw in groups]
    else:
        if (not isinstance(groups, dict) or set(groups) - set(_GROUPS)
                or any(id not in groups for id in _GROUPS[:4])
                or not isinstance(groups.get("models"), list)):
            raise EngineManifestError("INVALID_COMPONENT_GROUPS")
        sd = groups["sd-cli"]
        if schema == 2 and (not isinstance(sd, list) or not sd) or schema == 1 and isinstance(sd, list):
            raise EngineManifestError("INVALID_SDCLI_VARIANTS")
        for group in _GROUPS:
            if group not in groups:
                continue
            raws = groups[group] if isinstance(groups[group], list) else [groups[group]]
            if group not in ("sd-cli", "models") and isinstance(groups[group], list):
                raise EngineManifestError("INVALID_COMPONENT_GROUPS")
            for index, raw in enumerate(raws):
                id = (f"models[{index}]" if group == "models" else f"sd-cli:{raw.get('variant', '')}"
                      if group == "sd-cli" and isinstance(raw, dict) and isinstance(sd, list) else group)
                entries.append(_component(raw, id, schema))
        if schema == 2:
            by_id = {c.id: c for c in entries}
            for id, role, engine in (("comfyui-portable", "runtime", "comfyui"),
                                     ("comfyui-gguf-node", "node", "comfyui"),
                                     ("cudart", "runtime_library", "sdcpp")):
                component = by_id[id]
                if component.role != role or engine not in component.engines:
                    raise EngineManifestError("INVALID_GROUP_ROLE")
            variants = [c for c in entries if c.id.startswith("sd-cli:")]
            if any(c.variant not in ("cuda12", "vulkan") or c.role != "runtime"
                   or "sdcpp" not in c.engines for c in variants):
                raise EngineManifestError("INVALID_SDCLI_VARIANTS")
            cuda = next((c for c in variants if c.variant == "cuda12"), None)
            if cuda:
                cudart = by_id["cudart"]
                if (cuda.when_gpu != "nvidia" or cudart.when_gpu != "nvidia"
                        or cudart.variant != "cuda12" or not cudart.required
                        or cudart.destination.casefold() != cuda.destination.casefold()):
                    raise EngineManifestError("CUDA_RUNTIME_LIBRARY_REQUIRED")
            if any(c.id.startswith("models[") and c.role not in
                   ("diffusion", "vae", "text_encoder", "vision_projector") for c in entries):
                raise EngineManifestError("INVALID_MODEL_ROLE")
    contracts = ()
    if schema == 4:
        from .engine_contract import contract_from_wire
        raw_contracts = data.get("contracts")
        if not isinstance(raw_contracts, list) or len(raw_contracts) > 3:
            raise EngineManifestError("INVALID_BOOTSTRAP_CONTRACTS")
        contracts = tuple(contract_from_wire(value) for value in raw_contracts)
    return make_manifest(entries, schema_version=schema, contracts=contracts,
                         warnings=("LEGACY_V1_CONDITIONS_INFERRED",) if schema == 1 else (),
                         provenance=provenance)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise EngineManifestError("DUPLICATE_MANIFEST_KEY")
        result[key] = value
    return result


def read_manifest(path: Path, *, expected_sha256: str | None = None,
                  provenance="explicit catalog") -> EngineManifest:
    with Path(path).open("rb") as stream:
        content = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(content) > MAX_MANIFEST_BYTES:
        raise EngineManifestError("MANIFEST_TOO_LARGE")
    if expected_sha256 is not None and hashlib.sha256(content).hexdigest() != expected_sha256:
        raise EngineManifestError("CATALOG_PROVENANCE_MISMATCH")
    try:
        data = json.loads(content.decode("utf-8"), object_pairs_hook=_unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise EngineManifestError("INVALID_MANIFEST_JSON") from None
    return parse_manifest(data, provenance=provenance)


def load_default_manifest() -> EngineManifest:
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).parents[3]
    return read_manifest(root / "assets" / "managed-engines.json",
                         expected_sha256=REFERENCE_CATALOG_SHA256,
                         provenance=REFERENCE_CATALOG_SOURCE + "; metadata only; "
                         + REFERENCE_CATALOG_SHA256)
