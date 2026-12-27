"""Immutable reviewed plans and explicit consent bound to exact download metadata."""

from dataclasses import asdict, dataclass, replace
import hashlib
import re
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from amika.setup.engine_hardware import EngineHardware
from amika.setup.engine_manifest import (
    ENGINES, EngineComponent, EngineManifest, canonical_digest,
    make_manifest, validate_component,
)

if TYPE_CHECKING:
    from .engine_contract import EngineBootstrapContract


DISK_RESERVE_BYTES = 512 * 1024 ** 2


@dataclass(frozen=True)
class EngineLicense:
    key: str
    name: str
    url: str


@dataclass(frozen=True)
class EnginePlan:
    engine: str
    variant: str
    components: tuple[EngineComponent, ...]
    licenses: tuple[EngineLicense, ...]
    download_bytes: int
    required_bytes: int
    hardware: EngineHardware
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    manifest_digest: str
    digest: str
    bootstrap_contract: "EngineBootstrapContract | None" = None
    local_model_ids: tuple[str, ...] = ()
    cached_component_ids: tuple[str, ...] = ()

    @property
    def ready(self) -> bool:
        """Admission readiness only; installation/launch acceptance is separate."""
        return not self.blockers

    @property
    def download_components(self):
        excluded = set(self.local_model_ids) | set(self.cached_component_ids)
        return tuple(c for c in self.components if not c.bundled and c.id not in excluded)


@dataclass(frozen=True)
class LicenseAcceptance:
    plan_digest: str
    license_keys: tuple[str, ...]
    download: bool = False


class EnginePlanError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _validate_hardware(hardware):
    if (not isinstance(hardware, EngineHardware) or type(hardware.devices) is not tuple
            or any(not isinstance(d, str) or len(d) > 512 for d in hardware.devices)
            or not isinstance(hardware.os_name, str) or not isinstance(hardware.arch, str)
            or len(hardware.devices) > 64 or type(hardware.warnings) is not tuple
            or any(not isinstance(w, str) for w in hardware.warnings)
            or hardware.gpu_vendor not in ("nvidia", "any", "unknown")
            or hardware.free_bytes is not None and (type(hardware.free_bytes) is not int
                                                  or hardware.free_bytes < 0)
            or hardware.windows_build is not None and type(hardware.windows_build) is not int):
        raise EnginePlanError("INVALID_HARDWARE_EVIDENCE")


def _licenses(components, contract=None):
    licenses = {component.license_key: EngineLicense(component.license_key,
                component.license_name, component.license_url) for component in components}
    if contract is not None:
        for terms in contract.licenses:
            key = hashlib.sha256((terms.name + "\0" + terms.url).encode()).hexdigest()
            licenses[key] = EngineLicense(key, terms.name, terms.url)
    return tuple(licenses[key] for key in sorted(licenses))


def _role_blockers(components, engine):
    def has(role):
        return any(c.role == role and c.required for c in components)
    if engine == "bge":
        return [code for role, code in (
            ("interpreter", "MANAGED_CPYTHON_CATALOG_REQUIRED"),
            ("package", "MEMORY_PACKAGE_CATALOG_REQUIRED"),
            ("embedding", "MEMORY_MODEL_CATALOG_REQUIRED"),
            ("service", "MEMORY_SERVICE_CATALOG_REQUIRED")) if not has(role)] + [
                "MEMORY_BOOTSTRAP_UNAVAILABLE"]
    roles = ["runtime", "diffusion", "vae", "text_encoder"]
    if engine == "comfyui":
        roles.append("node")
    if engine == "sdcpp" and any(c.role == "text_encoder" and
        ("gguf" in c.kind.casefold() or re.search(r"\.gguf(?:$|[?#])", c.destination, re.I)
         or re.search(r"\.gguf(?:$|[?#])", c.url, re.I)) for c in components):
        roles.append("vision_projector")
    result = ["MISSING_REQUIRED_" + role.upper() for role in roles if not has(role)]
    if engine == "comfyui":
        if not has("package"):
            result.append("COMFYUI_DEPENDENCY_CATALOG_REQUIRED")
        # Component hashes and role labels do not establish dependency closure or
        # an executable environment. Admission needs an implemented, separately
        # verified bootstrap contract before it can allow these installations.
        result.append("COMFYUI_BOOTSTRAP_UNAVAILABLE")
    if engine == "sdcpp" and any(c.role == "runtime" and c.variant == "cuda12"
        for c in components) and not any(c.role == "runtime_library" and c.variant == "cuda12"
                                        and c.required for c in components):
        result.append("CUDA_RUNTIME_LIBRARY_REQUIRED")
    return result


def local_model_components(plan):
    if plan.engine != "comfyui" or plan.bootstrap_contract is None:
        return ()
    from .engine_comfyui import supports_comfyui
    if not supports_comfyui(plan.components, plan.bootstrap_contract):
        return ()
    return tuple(c for c in plan.components
                 if c.role in ("diffusion", "vae", "text_encoder") and not c.bundled
                 and not urlsplit(c.url).path.lower().endswith((".zip", ".7z")))


def _local_bytes(plan):
    ids = plan.local_model_ids
    if not ids:
        if ids != ():
            raise EnginePlanError("INVALID_LOCAL_MODELS")
        return 0
    if (type(ids) is not tuple or len(ids) > 3 or any(type(key) is not str for key in ids)
            or tuple(sorted(set(ids))) != ids):
        raise EnginePlanError("INVALID_LOCAL_MODELS")
    components = {c.id: c for c in local_model_components(plan)}
    if not set(ids) <= components.keys():
        raise EnginePlanError("INVALID_LOCAL_MODELS")
    return sum(components[key].size_bytes for key in ids)


def _cached_bytes(plan):
    """Only an exact, named cache entry can replace a transfer and its temporary copy."""
    ids = plan.cached_component_ids
    if (type(ids) is not tuple or len(ids) > len(plan.components)
            or any(type(key) is not str for key in ids) or tuple(sorted(set(ids))) != ids):
        raise EnginePlanError('INVALID_CACHE_SELECTION')
    candidates = {c.id: c for c in plan.components
                  if not c.bundled and c.id not in plan.local_model_ids}
    if not set(ids) <= candidates.keys():
        raise EnginePlanError('INVALID_CACHE_SELECTION')
    return sum(candidates[key].size_bytes for key in ids)


def _required_bytes(components):
    # Cache + verified staging + publication overlap, with a fixed free-space reserve.
    # Archive expansion has a separate enforced extractor bound; this estimate is
    # conservative for the admitted catalog, not a physical storage guarantee.
    return sum(c.size_bytes * (6 if c.role in ("runtime", "interpreter", "package", "node",
                                              "runtime_library") else 3) for c in components) \
        + DISK_RESERVE_BYTES


def _review_blockers(components, engine, contract):
    blockers = _role_blockers(components, engine)
    if engine == 'comfyui' and contract is not None:
        from .engine_comfyui import supports_comfyui
        if supports_comfyui(components, contract):
            blockers = [code for code in blockers if code != 'COMFYUI_BOOTSTRAP_UNAVAILABLE']
    return blockers


def _download_bytes(components):
    return sum(c.size_bytes for c in components if not c.bundled)


def _plan_digest(plan):
    content = asdict(plan)
    content.pop("digest")
    if plan.bootstrap_contract is None:
        # Existing reviewed plans keep their exact wire shape and digest.
        content.pop("bootstrap_contract")
    if not plan.local_model_ids:
        content.pop("local_model_ids")
    if not plan.cached_component_ids:
        content.pop('cached_component_ids')
    return canonical_digest(content)


def validate_engine_plan(plan: EnginePlan) -> None:
    """Validate a stored review snapshot without replacing its hardware evidence."""
    if not isinstance(plan, EnginePlan):
        raise EnginePlanError("INVALID_ENGINE_PLAN")
    _validate_hardware(plan.hardware)
    variants = ("cpu", "cu128") if plan.engine == "bge" else ("cuda12", "vulkan") \
        if plan.engine == "sdcpp" else ("",)
    if (plan.engine not in ENGINES or plan.variant not in variants
            or type(plan.components) is not tuple or len(plan.components) > 512
            or type(plan.licenses) is not tuple
            or type(plan.blockers) is not tuple or type(plan.warnings) is not tuple
            or any(not isinstance(code, str) or len(code) > 256
                   for code in (*plan.blockers, *plan.warnings))
            or not isinstance(plan.manifest_digest, str)
            or not re.fullmatch("[a-f0-9]{64}", plan.manifest_digest)
            or not isinstance(plan.digest, str) or not re.fullmatch("[a-f0-9]{64}", plan.digest)):
        raise EnginePlanError("INVALID_ENGINE_PLAN")
    for component in plan.components:
        validate_component(component)
        if (plan.engine not in component.engines or component.variant not in ("", plan.variant)
                or component.when_os not in ("any", plan.hardware.os_name)):
            raise EnginePlanError("INVALID_PLAN_COMPONENT_SELECTION")
    if plan.bootstrap_contract is not None:
        if (plan.bootstrap_contract.engine != plan.engine
                or plan.bootstrap_contract.variant != plan.variant):
            raise EnginePlanError("BOOTSTRAP_CONTRACT_SELECTION_CHANGED")
        make_manifest(plan.components, schema_version=4, contracts=(plan.bootstrap_contract,))
    elif plan.components:
        make_manifest(plan.components)
    local_bytes = _local_bytes(plan) + _cached_bytes(plan)
    if (plan.licenses != _licenses(plan.components, plan.bootstrap_contract)
            or type(plan.download_bytes) is not int
            or plan.download_bytes != _download_bytes(plan.components) - local_bytes
            or type(plan.required_bytes) is not int
            or plan.required_bytes != _required_bytes(plan.components) - 2 * local_bytes
            or _plan_digest(plan) != plan.digest):
        raise EnginePlanError("PLAN_CHANGED")
    expected = []
    if plan.hardware.os_name != "win32":
        expected.append("WINDOWS_REQUIRED")
    if plan.hardware.arch != "x64":
        expected.append("WINDOWS_X64_REQUIRED")
    if plan.hardware.windows_build is None:
        expected.append("WINDOWS_BUILD_UNVERIFIED")
    elif plan.hardware.windows_build < 19041:
        expected.append("WINDOWS_BUILD_UNSUPPORTED")
    if plan.variant in ("cuda12", "cu128") and plan.hardware.gpu_vendor != "nvidia":
        expected.append("NVIDIA_GPU_REQUIRED")
    expected += _review_blockers(plan.components, plan.engine, plan.bootstrap_contract)
    if plan.hardware.free_bytes is None:
        expected.append("DISK_SPACE_UNVERIFIED")
    elif plan.hardware.free_bytes < plan.required_bytes:
        expected.append("INSUFFICIENT_DISK")
    if plan.blockers != tuple(dict.fromkeys(expected)):
        raise EnginePlanError("PLAN_BLOCKERS_CHANGED")


def plan_to_wire(plan: EnginePlan) -> dict:
    validate_engine_plan(plan)
    value = asdict(plan)
    if not plan.local_model_ids:
        value.pop("local_model_ids")
    if not plan.cached_component_ids:
        value.pop('cached_component_ids')
    if plan.bootstrap_contract is None:
        value.pop("bootstrap_contract")
    else:
        from .engine_contract import contract_to_wire
        value["bootstrap_contract"] = contract_to_wire(plan.bootstrap_contract)
    return value


def plan_from_wire(wire: dict) -> EnginePlan:
    """Strict reconstruction of a bounded receipt's canonical accepted snapshot."""
    try:
        fields = set(EnginePlan.__dataclass_fields__)
        optional = {"bootstrap_contract", "local_model_ids", "cached_component_ids"}
        if not isinstance(wire, dict) or set(wire) - fields or fields - optional - set(wire):
            raise ValueError()
        if not isinstance(wire["components"], (list, tuple)) or len(wire["components"]) > 512:
            raise ValueError()
        components = []
        for item in wire["components"]:
            if not isinstance(item, dict) or set(item) != set(EngineComponent.__dataclass_fields__):
                raise ValueError()
            item = dict(item)
            if not isinstance(item["engines"], (list, tuple)):
                raise ValueError()
            item["engines"] = tuple(item["engines"])
            components.append(EngineComponent(**item))
        hw = wire["hardware"]
        if not isinstance(hw, dict) or set(hw) != set(EngineHardware.__dataclass_fields__):
            raise ValueError()
        hw = dict(hw)
        for key in ("devices", "warnings"):
            if not isinstance(hw[key], (list, tuple)):
                raise ValueError()
            hw[key] = tuple(hw[key])
        licenses = wire["licenses"]
        if not isinstance(licenses, (list, tuple)) or len(licenses) > 512:
            raise ValueError()
        if any(not isinstance(item, dict) or set(item) != set(EngineLicense.__dataclass_fields__)
               for item in licenses):
            raise ValueError()
        data = dict(wire)
        if 'cached_component_ids' in data:
            cached = data['cached_component_ids']
            if not isinstance(cached, (list, tuple)) or not 0 < len(cached) <= len(components):
                raise ValueError()
            data['cached_component_ids'] = tuple(cached)
        if "local_model_ids" in data:
            ids = data["local_model_ids"]
            if not isinstance(ids, (tuple, list)) or not 0 < len(ids) <= 3:
                raise ValueError()
            data["local_model_ids"] = tuple(ids)
        if "bootstrap_contract" in data:
            from .engine_contract import contract_from_wire
            if not isinstance(data["bootstrap_contract"], dict):
                raise ValueError()
            data["bootstrap_contract"] = contract_from_wire(data["bootstrap_contract"])
        for key in ("blockers", "warnings"):
            if not isinstance(data[key], (list, tuple)):
                raise ValueError()
            data[key] = tuple(data[key])
        data["components"] = tuple(components)
        data["licenses"] = tuple(EngineLicense(**item) for item in licenses)
        data["hardware"] = EngineHardware(**hw)
        plan = EnginePlan(**data)
        validate_engine_plan(plan)
        return plan
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise EnginePlanError("INVALID_PLAN_SNAPSHOT") from None


def build_engine_plan(manifest: EngineManifest, engine: str, hardware: EngineHardware,
                      variant: str | None = None, *, local_model_ids: tuple[str, ...] = (),
                      cached_component_ids: tuple[str, ...] = ()) -> EnginePlan:
    if engine not in ENGINES:
        raise EnginePlanError("UNKNOWN_ENGINE")
    if not isinstance(manifest, EngineManifest):
        raise EnginePlanError("INVALID_ENGINE_MANIFEST")
    _validate_hardware(hardware)
    checked = make_manifest(manifest.components, schema_version=manifest.schema_version,
                            warnings=manifest.warnings, provenance=manifest.provenance,
                            contracts=manifest.contracts)
    if checked.digest != manifest.digest:
        raise EnginePlanError("MANIFEST_CHANGED")
    variant = None if variant in (None, "auto", "") else variant
    choices = ("cpu", "cu128") if engine == "bge" else ("cuda12", "vulkan") if engine == "sdcpp" else ()
    if variant is not None and variant not in choices:
        raise EnginePlanError("INVALID_ENGINE_VARIANT")
    chosen = variant or ("cu128" if hardware.gpu_vendor == "nvidia" else "cpu") if engine == "bge" \
        else variant or ("cuda12" if hardware.gpu_vendor == "nvidia" else "vulkan") \
        if engine == "sdcpp" else ""
    components = tuple(c for c in manifest.components if engine in c.engines
        and c.when_os in ("any", hardware.os_name) and (not c.variant or c.variant == chosen)
        and (c.when_gpu != "nvidia" or hardware.gpu_vendor == "nvidia" or variant is not None))
    contract = next((item for item in manifest.contracts
                     if item.engine == engine and item.variant == chosen), None)
    if contract is not None:
        from .engine_contract import validate_contract
        validate_contract(contract, components=components)
    blockers = []
    if hardware.os_name != "win32":
        blockers.append("WINDOWS_REQUIRED")
    if hardware.arch != "x64":
        blockers.append("WINDOWS_X64_REQUIRED")
    if hardware.windows_build is None:
        blockers.append("WINDOWS_BUILD_UNVERIFIED")
    elif hardware.windows_build < 19041:
        blockers.append("WINDOWS_BUILD_UNSUPPORTED")
    if chosen in ("cuda12", "cu128") and hardware.gpu_vendor != "nvidia":
        blockers.append("NVIDIA_GPU_REQUIRED")
    blockers += _review_blockers(components, engine, contract)
    warnings = (*manifest.warnings, *hardware.warnings,
                "INSTALLATION_IS_NOT_LAUNCH_OR_DEVICE_ACCEPTANCE")
    if hardware.gpu_vendor == "unknown" and engine == "sdcpp" and chosen == "vulkan":
        warnings += ("GPU_UNVERIFIED_VULKAN_RECOMMENDED",)
    plan = EnginePlan(engine, chosen, components, _licenses(components, contract),
                      _download_bytes(components), _required_bytes(components), hardware,
                      (), tuple(dict.fromkeys(warnings)), manifest.digest, "",
                      bootstrap_contract=contract, local_model_ids=local_model_ids,
                      cached_component_ids=cached_component_ids)
    local_bytes = _local_bytes(plan) + _cached_bytes(plan)
    required_bytes = plan.required_bytes - 2 * local_bytes
    if hardware.free_bytes is None:
        blockers.append("DISK_SPACE_UNVERIFIED")
    elif hardware.free_bytes < required_bytes:
        blockers.append("INSUFFICIENT_DISK")
    plan = replace(plan, download_bytes=plan.download_bytes - local_bytes,
                   required_bytes=required_bytes, blockers=tuple(dict.fromkeys(blockers)))
    return replace(plan, digest=_plan_digest(plan))


def admit_plan(plan: EnginePlan, acceptance: LicenseAcceptance) -> None:
    """Reject stale/altered plans or partial consent before any mutation/network."""
    if not isinstance(plan, EnginePlan) or not isinstance(acceptance, LicenseAcceptance):
        raise EnginePlanError("INVALID_INSTALL_CONSENT")
    validate_engine_plan(plan)
    if acceptance.plan_digest != plan.digest:
        raise EnginePlanError("PLAN_CHANGED")
    if not plan.components and not plan.blockers:
        raise EnginePlanError("EMPTY_INSTALL_PLAN")
    if plan.blockers:
        raise EnginePlanError(plan.blockers[0])
    if acceptance.download is not True:
        raise EnginePlanError("DOWNLOAD_CONSENT_REQUIRED")
    keys = acceptance.license_keys
    if (type(keys) is not tuple or len(set(keys)) != len(keys)
            or set(keys) != {license.key for license in plan.licenses}):
        raise EnginePlanError("LICENSE_ACCEPTANCE_REQUIRED")


def plan_summary(plan: EnginePlan) -> dict:
    """Public review data only. Provider credentials and process state stay absent."""
    value = {"engine": plan.engine, "variant": plan.variant, "plan_digest": plan.digest,
            "manifest_digest": plan.manifest_digest, "ready": plan.ready,
            "download_bytes": plan.download_bytes, "required_bytes": plan.required_bytes,
            "free_bytes": plan.hardware.free_bytes, "devices": list(plan.hardware.devices),
            "gpu_vendor": plan.hardware.gpu_vendor, "blockers": list(plan.blockers),
            "warnings": list(plan.warnings), "licenses": [asdict(item) for item in plan.licenses],
            "components": [{"id": c.id, "name": c.name, "size_bytes": c.size_bytes,
                            "destination": c.destination, "role": c.role,
                            "version": c.version or c.commit} for c in plan.components]}
    if plan.local_model_ids:
        value["local_model_ids"] = list(plan.local_model_ids)
    if plan.bootstrap_contract is not None:
        from .engine_contract import contract_digest
        value["bootstrap_contract_digest"] = contract_digest(plan.bootstrap_contract)
    return value
