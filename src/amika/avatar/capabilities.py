"""Public Cubism inspection and a fail-closed full-renderer contract.

Inspection does not allocate a model, initialize the SDK, or issue GL calls.
Names on a Python class establish availability only. They cannot establish the
same-model frame semantics required by the authored animation controllers.
"""

from contextlib import redirect_stdout
from dataclasses import dataclass
import hashlib
import importlib
import io
import os
from pathlib import Path
import re
import stat
import struct
import sys
from types import ModuleType


AUDITED_VERSION = "1.0.0"
AUDITED_SDK = "5-r.5"
AUDITED_NATIVE_SHA256 = "1799fbfcae3fd60ea6ec141d79b626197634239848a4a74eb121fad0589afd5a"
# SHA256 of the sorted callable public names, joined with LF and no trailing LF.
AUDITED_SURFACE_SHA256 = "cdf8c547173ad195cc5bd04b7df49725187484a1053910e86b5dc51aa4c9fa1e"
MAX_NATIVE_BYTES = 64 * 1024 * 1024
MAX_PUBLIC_METHODS = 512
MAX_PE_NAMES = 1024
_IDENTIFIER = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,127}\Z")
_METADATA = re.compile(r"[A-Za-z0-9.+_-]{1,64}\Z")
_DLL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")


FOUNDATION_METHODS = (
    ("validated_metadata_loading", ("LoadFromJsonString",)),
    ("component_frame_updates", ("LoadParameters", "UpdateMotion", "SaveParameters",
                                  "UpdateBlink", "UpdateExpression", "UpdateBreath",
                                  "UpdatePhysics", "SetParamById", "Draw")),
    ("parameter_state", ("GetParamIds", "GetParamValueById", "GetParamDefaultById",
                          "GetParamMinById", "GetParamMaxById", "SetParamById")),
    ("part_opacity_writes", ("GetPartIds", "SetPartOpacity")),
    ("drawable_geometry", ("GetDrawableIds", "GetDrawableVertices", "GetDrawableIndices")),
    ("motion_and_expression_catalogues", ("GetMotions", "GetExpressions")),
)

# Public behavioral requirements, deliberately not guessed method aliases.
RENDERER_REQUIREMENTS = (
    ("independent_motion_ownership",
     "Advance, fade, and stop idle/action tracks independently on one model."),
    ("part_opacity_readback",
     "Read and compose the current part state required by supported motion curves."),
    ("evaluated_drawable_state",
     "Read opacity, dynamic visibility, and geometry from the same evaluated frame."),
    ("standalone_core_evaluation",
     "Evaluate Core once, inspect that pose, then draw without reevaluating it."),
    ("renderer_target_contract",
     "Preserve the owning Qt framebuffer/viewport and applicable clipping/blend behavior."),
)


class CubismCapabilityError(RuntimeError):
    def __init__(self, blockers):
        self.blockers = tuple(blockers)
        super().__init__("The full Cubism renderer contract remains unverified: "
                         + ", ".join(self.blockers))


class ArtifactInspectionError(ValueError):
    """A bounded, value-free failure while inspecting native artifact bytes."""


@dataclass(frozen=True, slots=True)
class NativeArtifact:
    sha256: str
    size: int
    machine: int
    exports: tuple[str, ...]
    imports: tuple[str, ...]

    @property
    def audited_identity(self):
        return (self.sha256 == AUDITED_NATIVE_SHA256 and self.machine == 0x8664
                and self.exports == ("PyInit__live2d",))


@dataclass(frozen=True, slots=True)
class CubismCapabilityAudit:
    version: str
    sdk: str
    methods: tuple[str, ...]
    surface_sha256: str
    artifact: NativeArtifact | None
    inspection_error: str | None
    artifact_error: str | None

    @property
    def inspected(self):
        return self.inspection_error is None

    @property
    def audited_baseline(self):
        return (self.inspected and self.version == AUDITED_VERSION and self.sdk == AUDITED_SDK
                and self.surface_sha256 == AUDITED_SURFACE_SHA256
                and self.artifact is not None and self.artifact.audited_identity)

    @property
    def blockers(self):
        result = []
        if not self.inspected:
            result.append("binding_inspection_failed")
        if not self.audited_baseline:
            result.append("binding_candidate_unreviewed")
        present = frozenset(self.methods)
        result.extend("missing_foundation:" + key for key, methods in FOUNDATION_METHODS
                      if any(method not in present for method in methods))
        result.extend(key for key, _ in RENDERER_REQUIREMENTS)
        # No reviewed replacement adapter or trusted behavioral evidence exists.
        # Serialized report booleans and class aliases cannot remove these gates.
        result.extend(("same_model_frame_behavior_unverified", "native_visual_parity_unverified",
                       "distribution_approval_missing"))
        return tuple(result)

    def to_report(self):
        present = frozenset(self.methods)
        artifact = self.artifact
        return {
            "binding_version": self.version,
            "sdk_reported": self.sdk,
            "public_inspection_completed": self.inspected,
            "inspection_error": self.inspection_error,
            "public_model_methods": list(self.methods),
            "public_surface_sha256": self.surface_sha256,
            "audited_baseline_identity": self.audited_baseline,
            "artifact": None if artifact is None else {
                "sha256": artifact.sha256, "size": artifact.size,
                "machine": "amd64" if artifact.machine == 0x8664 else "unsupported",
                "exports": list(artifact.exports), "imports": list(artifact.imports),
                "inspection_scope": "native_file_bytes",
            },
            "artifact_error": self.artifact_error,
            "foundations": {
                key: {"public_methods_observed": all(method in present for method in methods),
                      "missing_methods": [method for method in methods if method not in present],
                      "behavior_verified_by_this_audit": False}
                for key, methods in FOUNDATION_METHODS
            },
            "renderer_requirements": {
                key: {"status": "missing_from_audited_binding" if self.audited_baseline
                                   else "candidate_semantics_unreviewed",
                      "required_behavior": description,
                      "same_model_frame_behavior_verified": False}
                for key, description in RENDERER_REQUIREMENTS
            },
            "blockers": list(self.blockers),
            "sdk_owned_draw_order": True if self.audited_baseline else None,
            "render_order_getter_independently_required": False if self.audited_baseline else None,
            "full_renderer_contract_passed": False,
            "full_animation_parity": False,
            "distribution_approved": False,
            "migration_complete": False,
            "model_opened": False,
            "sdk_initialized": False,
            "device_opened": False,
        }


def require_renderer_contract(audit):
    """Refuse controller parity until a reviewed adapter supplies real evidence."""
    if type(audit) is not CubismCapabilityAudit:
        raise TypeError("Require the in-process immutable capability audit, not a report.")
    raise CubismCapabilityError(audit.blockers)


def _metadata(value):
    return value if type(value) is str and _METADATA.fullmatch(value) else "unknown"


def _public_methods(model):
    if not isinstance(model, type):
        raise ValueError("invalid_public_surface")
    methods, seen = set(), set()
    for owner in model.__mro__:
        for name, value in vars(owner).items():
            if name in seen:
                continue
            seen.add(name)
            if (type(name) is str and _IDENTIFIER.fullmatch(name)
                    and callable(value.__func__ if isinstance(value, (staticmethod, classmethod))
                                 else value)):
                methods.add(name)
    if len(methods) > MAX_PUBLIC_METHODS:
        raise ValueError("invalid_public_surface")
    return tuple(sorted(methods))


def audit_cubism(module=None, *, inspect_binary=True):
    """Inspect the installed public binding without constructing a native model."""
    if type(inspect_binary) is not bool:
        raise TypeError("inspect_binary must be a bool")
    try:
        if module is None:
            # The installed package prints a Python banner on import. Keep the
            # diagnostic's stdout machine-readable; never initialize the SDK.
            with redirect_stdout(io.StringIO()):
                module = importlib.import_module("live2d")
        if not isinstance(module, ModuleType):
            raise ValueError("invalid_public_surface")
        namespace = vars(module)
        version, sdk = _metadata(namespace.get("__version__")), _metadata(
            namespace.get("__csm_version__"))
        methods = _public_methods(namespace.get("Model"))
    except Exception:
        return CubismCapabilityAudit("unknown", "unknown", (), "", None,
                                     "binding_inspection_failed", None)
    digest = hashlib.sha256("\n".join(methods).encode("ascii")).hexdigest()
    artifact, error = None, "not_requested"
    if inspect_binary:
        error = None
        try:
            # This is the pinned binding's loaded extension, not a path inferred
            # from a stub or an unreviewed alternative package.
            if module is not sys.modules.get("live2d"):
                raise ArtifactInspectionError("native_artifact_unavailable")
            extension = sys.modules.get("live2d._live2d")
            if not isinstance(extension, ModuleType):
                raise ArtifactInspectionError("native_artifact_unavailable")
            path = vars(extension).get("__file__")
            if type(path) is not str:
                raise ArtifactInspectionError("native_artifact_unavailable")
            artifact = inspect_native_artifact(Path(path))
        except (ArtifactInspectionError, OSError, TypeError, ValueError):
            error = "native_artifact_inspection_failed"
    return CubismCapabilityAudit(version, sdk, methods, digest, artifact, None, error)


def inspect_native_artifact(path):
    """Inspect bounded PE file bytes; never load a DLL or read native object memory."""
    path = Path(os.path.abspath(path))
    if path.resolve(strict=True) != path:
        raise ArtifactInspectionError("unsafe_native_artifact")
    with path.open("rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode) or not 128 <= before.st_size <= MAX_NATIVE_BYTES:
            raise ArtifactInspectionError("native_artifact_limit")
        data = source.read(MAX_NATIVE_BYTES + 1)
        after = os.fstat(source.fileno())
        if (len(data) != before.st_size
                or (before.st_size, before.st_mtime_ns, before.st_ino, before.st_dev)
                != (after.st_size, after.st_mtime_ns, after.st_ino, after.st_dev)):
            raise ArtifactInspectionError("native_artifact_changed")
    machine, exports, imports = _pe_names(data)
    return NativeArtifact(hashlib.sha256(data).hexdigest(), len(data), machine, exports, imports)


def _pe_names(data):
    """Read the PE64 export/import names with bounded file-offset admission."""
    def unpack(fmt, offset):
        size = struct.calcsize(fmt)
        if type(offset) is not int or not 0 <= offset <= len(data) - size:
            raise ArtifactInspectionError("invalid_native_artifact")
        return struct.unpack_from(fmt, data, offset)

    if data[:2] != b"MZ":
        raise ArtifactInspectionError("invalid_native_artifact")
    pe, = unpack("<I", 0x3C)
    if data[pe:pe + 4] != b"PE\0\0":
        raise ArtifactInspectionError("invalid_native_artifact")
    machine, count = unpack("<HH", pe + 4)
    optional_size, = unpack("<H", pe + 20)
    optional = pe + 24
    if not 1 <= count <= 96 or optional_size < 128:
        raise ArtifactInspectionError("invalid_native_artifact")
    magic, = unpack("<H", optional)
    if magic != 0x20B:  # This migration targets Windows x64 only.
        raise ArtifactInspectionError("unsupported_native_artifact")
    headers, = unpack("<I", optional + 60)
    directories, = unpack("<I", optional + 108)
    if not 2 <= directories <= 16 or optional_size < 112 + directories * 8:
        raise ArtifactInspectionError("invalid_native_artifact")
    sections = []
    for index in range(count):
        entry = optional + optional_size + index * 40
        _virtual_size, rva, raw_size, raw = unpack("<IIII", entry + 8)
        if raw > len(data) or raw_size > len(data) - raw:
            raise ArtifactInspectionError("invalid_native_artifact")
        sections.append((rva, raw_size, raw))

    def offset(rva, size):
        if size < 0:
            raise ArtifactInspectionError("invalid_native_artifact")
        if 0 <= rva < headers and rva + size <= min(headers, len(data)):
            return rva
        for start, length, raw in sections:
            if start <= rva and rva - start + size <= length:
                return raw + rva - start
        raise ArtifactInspectionError("invalid_native_artifact")

    def name(rva, *, dll=False):
        start = offset(rva, 1)
        stop = data.find(b"\0", start, min(len(data), start + 129))
        if stop < 0:
            raise ArtifactInspectionError("invalid_native_artifact")
        try:
            value = data[start:stop].decode("ascii")
        except UnicodeDecodeError:
            raise ArtifactInspectionError("invalid_native_artifact") from None
        if not (_DLL_NAME if dll else _IDENTIFIER).fullmatch(value):
            raise ArtifactInspectionError("invalid_native_artifact")
        offset(rva, stop - start + 1)
        return value

    exports = []
    export_rva, export_size = unpack("<II", optional + 112)
    if export_rva:
        if export_size < 40:
            raise ArtifactInspectionError("invalid_native_artifact")
        table = offset(export_rva, 40)
        names_count, = unpack("<I", table + 24)
        names_rva, = unpack("<I", table + 32)
        if names_count > MAX_PE_NAMES:
            raise ArtifactInspectionError("native_artifact_limit")
        table_names = offset(names_rva, names_count * 4) if names_count else 0
        for index in range(names_count):
            rva, = unpack("<I", table_names + index * 4)
            exports.append(name(rva))
    imports = []
    import_rva, import_size = unpack("<II", optional + 120)
    if import_rva:
        if not 20 <= import_size <= 20 * (MAX_PE_NAMES + 1):
            raise ArtifactInspectionError("native_artifact_limit")
        terminated = False
        for index in range(import_size // 20):
            descriptor = unpack("<IIIII", offset(import_rva + index * 20, 20))
            if not any(descriptor):
                terminated = True
                break
            imports.append(name(descriptor[3], dll=True))
        if not terminated:
            raise ArtifactInspectionError("invalid_native_artifact")
    return machine, tuple(sorted(set(exports))), tuple(sorted(set(imports)))
