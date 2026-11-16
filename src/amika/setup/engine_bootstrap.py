"""Worker-only interpreter verification for an explicitly copied environment.

Source provenance is reconstructed before execution. The separate native Job
owns exact environment, verifier and request pins until its entire command tree
has stopped. No result changes installation selection or the bootstrap blockers.
"""

from dataclasses import dataclass
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
from weakref import WeakValueDictionary

from .engine_environment import (
    EnvironmentInput, admit_environment, create_environment_control, derive_environment_recipe, open_environment,
)
from .engine_process import EngineProcessError, ProcessCommand, run_owned_command
from .engine_resources import export_resource, resource_identity
from .engine_store import _recovery_api, guard
from .engine_wheels import WheelReadOwner, _open_wheel, _native_identity

MAX_REQUEST_BYTES = 16 * 1024**2
MAX_RESULT_BYTES = 1024 * 1024
_IMPORT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_retained = {}
_retained_lock = threading.Lock()
_verified_receipts = WeakValueDictionary()


class EngineBootstrapError(RuntimeError):
    def __init__(self, code, *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(code)


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def _imports(names, tree):
    if len(names) > 64 or len(set(names)) != len(names):
        raise EngineBootstrapError("unsupported_import")
    records = []
    for name in names:
        if not isinstance(name, str) or not _IMPORT.fullmatch(name):
            raise EngineBootstrapError("unsupported_import")
        candidates = [path for path in (
            f"site/{name}.py", f"site/{name}.pyd", f"site/{name}.cp311-win_amd64.pyd",
            f"site/{name}/__init__.py", f"site/{name}/__init__.pyd",
            f"site/{name}/__init__.cp311-win_amd64.pyd",
        ) if path in tree["files"]]
        if len(candidates) != 1:
            raise EngineBootstrapError("unsupported_import_origin")
        origin = candidates[0]
        packages = [f"site/{name}"] if origin.startswith(f"site/{name}/") else []
        if any(path not in tree["directories"] for path in packages):
            raise EngineBootstrapError("unsupported_import_origin")
        records.append({"name": name, "origin_path": origin, "package_paths": packages})
    return records


def _python_source(recipe, contract, inputs, roots):
    """Bind the selected embedded ZIP for independent child baseline admission."""
    if inputs is None:
        raise EngineBootstrapError("python_source_required")
    sources = [source for source in recipe.sources if source.component_id == contract.python.component_id]
    selected = [item for item in inputs if isinstance(item, EnvironmentInput)
                and item.component_id == contract.python.component_id]
    if len(sources) != 1 or sources[0].kind != "embedded_zip" or len(selected) != 1:
        raise EngineBootstrapError("invalid_python_source")
    source, path = sources[0], Path(selected[0].path)
    if (not path.is_absolute() or ".." in path.parts or path.resolve() != path
            or any(path == root or path.is_relative_to(root) or root.is_relative_to(path) for root in roots)):
        raise EngineBootstrapError("invalid_python_source")
    return {"path": str(path), "sha256": source.sha256, "size_bytes": source.size_bytes}


def verification_request(recipe, contract, root, *, cache_root, temp_root, inputs=None):
    """Derive execution fields from byte-admitted source mappings, never a receipt."""
    root, cache_root, temp_root = map(Path, (root, cache_root, temp_root))
    if not all(path.is_absolute() for path in (root, cache_root, temp_root)):
        raise EngineBootstrapError("invalid_path")
    if recipe.contract_digest != contract_digest_for(contract):
        raise EngineBootstrapError("contract_changed")
    tree = recipe.tree()
    has_data = any(getattr(item, "data_paths", ()) for item in recipe.distributions)
    execution = {
        "strategy": "embedded", "python_version": recipe.python_version,
        "implementation": "cpython", "abi_tag": "cp311", "platform_tag": "win_amd64",
        "bits": 64, "executable": "runtime/python.exe",
        "sys_path": ["runtime/python311.zip", "runtime", "site"],
        "distributions": [
            {"name": item.name, "version": item.version,
             "metadata_path": item.metadata_path, "record_path": item.record_path}
            for item in recipe.distributions
        ],
        "imports": _imports(contract.service.imports, tree),
    }
    if has_data:
        for distribution, item in zip(execution["distributions"], recipe.distributions, strict=True):
            distribution["data_paths"] = list(item.data_paths)
        execution["python_paths"] = list(recipe.python_paths)
        execution["python_source"] = _python_source(recipe, contract, inputs, (root, cache_root, temp_root))
    return {
        "schema_version": 2 if has_data else 1, "contract_digest": recipe.contract_digest,
        "recipe_digest": recipe.digest, "tree_digest": hashlib.sha256(_canonical(tree)).hexdigest(),
        "runtime_root": str(root / "runtime"), "site_root": str(root / "site"),
        "cache_root": str(cache_root), "temp_root": str(temp_root),
        "recipe": execution, "tree": tree,
    }


def contract_digest_for(contract):
    from .engine_contract import contract_digest
    return contract_digest(contract)


def isolated_environment(system_root, work_root):
    """Use only an explicit Windows directory and fresh owned cache paths."""
    system_root, work_root = map(Path, (system_root, work_root))
    if not system_root.is_absolute() or not work_root.is_absolute():
        raise EngineBootstrapError("invalid_path")
    # ProcessCommand performs the same plain-ancestry checks for executable/cwd.
    from .engine_process import _plain_path
    try:
        _plain_path(system_root, directory=True)
        _plain_path(system_root / "System32", directory=True)
    except (OSError, ValueError):
        raise EngineBootstrapError("invalid_system_root") from None
    cache, temp = work_root / "cache", work_root / "temp"
    result = {
        "SystemRoot": str(system_root), "WINDIR": str(system_root),
        "PATH": os.pathsep.join((str(system_root / "System32"), str(system_root))),
        "TEMP": str(temp), "TMP": str(temp),
        "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
        "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    for key, suffix in {
        "HF_HOME": "hub-state", "HF_HUB_CACHE": "hub", "HF_ASSETS_CACHE": "assets",
        "TRANSFORMERS_CACHE": "transformers", "HF_TOKEN_PATH": "token", "TORCH_HOME": "torch",
        "TORCH_EXTENSIONS_DIR": "extensions", "TORCHINDUCTOR_CACHE_DIR": "inductor",
        "CUDA_CACHE_PATH": "cuda", "XDG_CACHE_HOME": "xdg",
        "HUGGINGFACE_HUB_CACHE": "hub", "HF_MODULES_CACHE": "modules", "MPLCONFIGDIR": "matplotlib",
        "NUMBA_CACHE_DIR": "numba", "PYTORCH_KERNEL_CACHE_PATH": "kernels",
        "USERPROFILE": "user", "HOME": "user", "APPDATA": "roaming", "LOCALAPPDATA": "local",
    }.items():
        result[key] = str(cache / suffix)
    return result


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _expected_result(request, request_hash):
    tree, execution = request["tree"], request["recipe"]
    return {
        "schema_version": request["schema_version"], "request_sha256": request_hash,
        **{key: request[key] for key in ("contract_digest", "recipe_digest", "tree_digest")},
        "python": {
            "implementation": execution["implementation"], "version": execution["python_version"],
            "abi_tag": execution["abi_tag"], "platform_tag": execution["platform_tag"],
            "bits": execution["bits"], "executable": execution["executable"],
            "isolated": True, "no_user_site": True, "no_site": True, "dont_write_bytecode": True,
            "sys_path": execution["sys_path"],
        },
        "distributions": [
            {**item, "metadata_sha256": tree["files"][item["metadata_path"]]["sha256"],
             "record_sha256": tree["files"][item["record_path"]]["sha256"]}
            for item in execution["distributions"]
        ],
        "imports": execution["imports"], "cleanup_confirmed": True, "success": True,
    }


def admit_verification_result(request, request_hash, result):
    """Only a complete exact response from a fully cleaned command is accepted."""
    if result.exit_code != 0 or not isinstance(result.stdout, bytes) or len(result.stdout) > MAX_RESULT_BYTES:
        raise EngineBootstrapError("verification_failed")
    try:
        payload = json.loads(result.stdout.decode("utf-8"), object_pairs_hook=_pairs,
                             parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        expected = _expected_result(request, request_hash)
        # Canonical comparison also rejects bool-as-int, extra fields and ordering
        # differences in declared distribution/import lists.
        if _canonical(payload) != _canonical(expected):
            raise ValueError()
    except (KeyError, TypeError, ValueError, UnicodeError, RecursionError):
        raise EngineBootstrapError("verification_result_mismatch") from None
    return payload


class BootstrapOwners:
    """Concrete leases handed to one command; never released before it stops."""
    def __init__(self):
        self.resources = []

    @property
    def cleanup_pending(self):
        return bool(self.resources)

    def retry_cleanup(self):
        for resource in tuple(self.resources):
            close = getattr(resource, "retry_cleanup", None) or resource.close
            try:
                closed = close()
            except BaseException:
                closed = False
            if closed is False:
                with _retained_lock:
                    _retained[id(self)] = self
                return False
            self.resources.remove(resource)
        with _retained_lock:
            _retained.pop(id(self), None)
        return True

    def close(self):
        return self.retry_cleanup()


def _write_request(path, raw):
    owner = WheelReadOwner(_recovery_api() if os.name == "nt" else None)
    bridge, admitted = None, None
    try:
        if os.name == "nt":
            handle = owner.api.CreateFileW(str(path), 0xC0000000, 0x1, None, 1, 0x00200000, None)
            if handle in (None, ctypes.c_void_p(-1).value):
                raise EngineBootstrapError("request_create")
            owner.handle = handle
            from ctypes import wintypes
            written = wintypes.DWORD()
            buffer = ctypes.create_string_buffer(raw)
            if (not owner.api.WriteFile(handle, buffer, len(raw), ctypes.byref(written), None)
                    or written.value != len(raw) or not owner.api.FlushFileBuffers(handle)):
                raise EngineBootstrapError("request_write")
            from amika.avatar.physics import _DirectoryInformation
            info = _DirectoryInformation()
            if not owner.api.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise EngineBootstrapError("request_write")
            identity = _native_identity(info)
            # A child's strict READ-sharing pin cannot coexist with our WRITE
            # access. Bridge with READ access, close the writer, then establish
            # a restrictive independent read lease without an unpinned delete
            # window. Exact native identity and bytes must still match.
            bridge = WheelReadOwner(owner.api)
            bridge.handle = owner.api.CreateFileW(str(path), 0x80000000, 0x3, None, 3, 0x00200000, None)
            if bridge.handle in (None, ctypes.c_void_p(-1).value):
                bridge.handle = None
                raise EngineBootstrapError("request_pin")
            if not owner.retry_cleanup():
                raise EngineBootstrapError("request_cleanup", retained_owners=(owner, bridge))
            admitted = _open_wheel(path)
            if admitted.identity != identity or admitted.size != len(raw) or admitted.read(len(raw)) != raw:
                raise EngineBootstrapError("request_changed")
            admitted.assert_identity()
            if not bridge.retry_cleanup():
                raise EngineBootstrapError("request_cleanup", retained_owners=(bridge, admitted))
            return admitted
        else:
            owner.file = path.open("x+b")
            owner.file.write(raw)
            owner.file.flush()
            os.fsync(owner.file.fileno())
        owner.size = len(raw)
        return owner
    except BaseException:
        cleanup = BootstrapOwners()
        cleanup.resources = [resource for resource in (owner, bridge, admitted) if resource is not None]
        if not cleanup.retry_cleanup():
            raise EngineBootstrapError("request_cleanup", retained_owners=(cleanup,)) from None
        raise


@dataclass(frozen=True)
class RuntimeVerificationReceipt:
    root: Path
    contract_digest: str
    recipe_digest: str
    tree_digest: str
    request_sha256: str
    verifier_sha256: str
    interpreter_verified: bool = True
    activated: bool = False


def open_verified_environment(recipe, inputs, receipt, *, cancel=None):
    """Re-admit launch bytes using interpreter evidence from this process."""
    with _retained_lock:
        verified_here = _verified_receipts.get(id(receipt)) is receipt
    if (type(receipt) is not RuntimeVerificationReceipt or not verified_here
            or receipt.interpreter_verified is not True or receipt.activated is not False
            or (receipt.contract_digest, receipt.recipe_digest, receipt.tree_digest)
            != (recipe.contract_digest, recipe.digest, recipe.tree_digest)):
        raise EngineBootstrapError("verification_receipt_changed")
    return open_environment(recipe, receipt.root, inputs=inputs, cancel=cancel)


def verify_environment(contract, components, inputs, *, environment_root, work_root,
                       system_root, timeout_seconds=120.0, cancel=None):
    """Run an admitted separate interpreter; preserve all fresh work after use.

    Copy receipts alone never authorize execution. This reconstructs provenance
    and keeps independent parent inventory pins through actual Job cleanup.
    Work/cache outputs remain explicit; no existing user state is inspected.
    """
    if (isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (float, int))
            or not math.isfinite(timeout_seconds) or not 0 < timeout_seconds <= 3600):
        raise EngineBootstrapError("invalid_deadline")
    guard(cancel)
    environment_root, work_root = map(Path, (environment_root, work_root))
    if (not environment_root.is_absolute() or not work_root.is_absolute()
            or ".." in environment_root.parts or ".." in work_root.parts
            or environment_root.resolve() != environment_root or work_root.resolve() != work_root
            or work_root == environment_root or work_root.is_relative_to(environment_root)
            or environment_root.is_relative_to(work_root)):
        raise EngineBootstrapError("invalid_path")
    environment = isolated_environment(system_root, work_root)
    recipe = derive_environment_recipe(contract, components, inputs=inputs, cancel=cancel)
    owners, transferred = BootstrapOwners(), False
    try:
        owners.resources.append(open_environment(recipe, environment_root, inputs=inputs, cancel=cancel))
        owners.resources.append(create_environment_control(work_root))
        request = verification_request(recipe, contract, environment_root,
                                       cache_root=work_root / "cache", temp_root=work_root / "temp", inputs=inputs)
        raw = _canonical(request)
        if len(raw) > MAX_REQUEST_BYTES:
            raise EngineBootstrapError("request_limit")
        request_hash = hashlib.sha256(raw).hexdigest()
        owners.resources.append(_write_request(work_root / "request.json", raw))
        identity = resource_identity("environment-verifier", cancel=cancel)
        verifier = export_resource(identity, data_root=work_root,
                                   target_relative="engine_verify.py", cancel=cancel)
        owners.resources.append(verifier.owner)
        verifier.assert_identity()
        guard(cancel)
        command = ProcessCommand(environment_root / "runtime" / "python.exe",
            ("-I", "-S", "-B", str(verifier.path), "--request", str(work_root / "request.json"),
             "--request-sha256", request_hash), environment_root / "runtime", environment)
        try:
            result = run_owned_command(command, timeout_seconds=timeout_seconds, cancel=cancel,
                                       max_output_bytes=MAX_RESULT_BYTES, retained_resources=(owners,))
        except EngineProcessError as exc:
            if exc.owner is not None:
                transferred = True
                raise EngineBootstrapError("verification_process", retained_owners=(exc.owner,)) from None
            raise
        if owners.cleanup_pending:
            # The real runner returns only after all owned resources closed.
            raise EngineBootstrapError("verification_cleanup", retained_owners=(owners,))
        admit_verification_result(request, request_hash, result)
        admit_environment(recipe, environment_root, inputs=inputs, cancel=cancel)
        receipt = RuntimeVerificationReceipt(environment_root, recipe.contract_digest, recipe.digest,
                                             request["tree_digest"], request_hash, identity.sha256)
        with _retained_lock:
            _verified_receipts[id(receipt)] = receipt
        return receipt
    finally:
        if not transferred and not owners.retry_cleanup():
            raise EngineBootstrapError("verification_cleanup", retained_owners=(owners,)) from None
