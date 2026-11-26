"""Admit managed BGE inputs and supervise the service's owned readiness pipe."""

from dataclasses import dataclass, field, replace
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import time

from .engine_bge_model import prepare_bge_model
from .engine_bootstrap import BootstrapOwners, _canonical, isolated_environment, open_verified_environment
from .engine_environment import EnvironmentRecipe, _absolute, create_environment_control
from .engine_manifest import BGE_SERVICE_RESOURCE
from .engine_process import EngineProcessError, OwnedEngineProcess, ProcessCommand, start_owned_process
from .engine_resources import EngineResourceIdentity, export_resource


_HOST = "127.0.0.1"
_READY_KIND = "amika_bge_ready"
_READY_FIELDS = {"kind", "token", "port", "revision", "device"}
_PATH_OPTIONS = {"--model-dir", "--manifest", "--cache-dir"}
_OPTIONS = _PATH_OPTIONS | {"--manifest-sha256", "--revision", "--device"}


class BgeLaunchError(RuntimeError):
    def __init__(self, code, *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(code)


@dataclass(frozen=True)
class ManagedBgeService:
    base_url: str
    revision: str
    device: str
    process: OwnedEngineProcess = field(repr=False, compare=False)
    embedding_fingerprint: str | None = None

    @property
    def running(self):
        return self.process.running

    @property
    def cleanup_pending(self):
        return self.process.cleanup_pending

    def close(self, timeout_seconds=5.0):
        return self.process.stop(timeout_seconds)


def _hex(value, size):
    return isinstance(value, str) and len(value) == size and re.fullmatch(r"[a-f0-9]+", value) is not None


def _absolute_argument(value):
    path = Path(value)
    return path.is_absolute() and ".." not in path.parts


def _managed_command(command, revision, device, token):
    if (not isinstance(command, ProcessCommand) or not _hex(revision, 40)
            or device not in ("cpu", "cuda") or command.executable.name != "python.exe"):
        raise BgeLaunchError("invalid_command")
    args = command.arguments
    if (len(args) != 4 + 2 * len(_OPTIONS) or args[:3] != ("-I", "-S", "-B")
            or not _absolute_argument(args[3]) or Path(args[3]).suffix != ".py"):
        raise BgeLaunchError("invalid_command")
    options = dict(zip(args[4::2], args[5::2]))
    if (options.keys() != _OPTIONS or options["--revision"] != revision or options["--device"] != device
            or not _hex(options["--manifest-sha256"], 64)
            or any(not _absolute_argument(options[flag]) for flag in _PATH_OPTIONS)):
        raise BgeLaunchError("invalid_command")
    return replace(command, arguments=(*args, "--host", _HOST, "--port", "0", "--startup-token", token))


def _ready_port(stdout, token, revision, device):
    # The reader's tail is bounded in OwnedEngineProcess. An incomplete last line
    # belongs to the next poll. Unrelated runtime output is never displayed here.
    port = None
    for line in stdout.split(b"\n")[:-1]:
        if b'"amika_bge_ready"' not in line:
            continue
        if port is not None or len(line) > 512 or not line.lstrip().startswith(b"{"):
            raise BgeLaunchError("readiness_mismatch")
        try:
            pairs = json.loads(line.decode("ascii"), object_pairs_hook=list)
            message = dict(pairs)
        except (ValueError, TypeError, RecursionError):
            raise BgeLaunchError("readiness_mismatch") from None
        if (len(pairs) != len(_READY_FIELDS) or message.keys() != _READY_FIELDS
                or message["kind"] != _READY_KIND or message["token"] != token
                or message["revision"] != revision or message["device"] != device
                or type(message["port"]) is not int or not 0 < message["port"] <= 65535):
            raise BgeLaunchError("readiness_mismatch")
        port = message["port"]
    return port


def _check_start(cancel, deadline):
    try:
        cancelled = cancel is not None and (cancel() if callable(cancel) else cancel.is_set())
    except Exception:
        cancelled = True
    if cancelled:
        raise BgeLaunchError("cancelled")
    if time.monotonic() >= deadline:
        raise BgeLaunchError("deadline")


def _start_deadline(timeout_seconds):
    if type(timeout_seconds) not in (int, float) or not 0 < timeout_seconds <= 3600:
        raise BgeLaunchError("invalid_deadline")
    return time.monotonic() + timeout_seconds


def launch_verified_bge(recipe, inputs, receipt, *, installation_root, work_root, system_root,
                        cancel=None, timeout_seconds=120.0, retained_resources=()):
    """Launch an explicitly selected BGE candidate on the owning I/O worker.

    The verifier receipt must come from this process. This boundary opens no
    download, installation, selection or application-settings transaction.
    Caller resources transfer on entry and retire after the launch leases.
    """
    def interrupted():
        try:
            _check_start(cancel, deadline)
        except BgeLaunchError:
            return True
        return False

    owners = BootstrapOwners()
    try:
        deadline = _start_deadline(timeout_seconds)
        _check_start(cancel, deadline)
        if type(recipe) is not EnvironmentRecipe or recipe.contract.engine != "bge":
            raise BgeLaunchError("invalid_bge_recipe")
        contract = recipe.contract
        service = contract.service
        if (contract.model is None or service.host != _HOST or contract.variant not in ("cpu", "cu128")
                or not any(item.id == service.component_id and item.url == BGE_SERVICE_RESOURCE
                           for item in recipe.components)):
            raise BgeLaunchError("invalid_bge_service")
        environment = open_verified_environment(recipe, inputs, receipt, cancel=interrupted)
        owners.resources.append(environment)
        installation_root, work_root = map(_absolute, (installation_root, work_root))
        if any(work_root.is_relative_to(root) or root.is_relative_to(work_root)
               for root in (environment.root, installation_root)):
            raise BgeLaunchError("invalid_work_root")
        variables = isolated_environment(system_root, work_root)
        device = "cpu" if contract.variant == "cpu" else "cuda"
        if device == "cpu":
            # Torch uses OMP/MKL for intra-op work. Leave room for the desktop
            # and keep the larger pools out of other engines and the verifier.
            threads = str(min(4, max(1, (os.cpu_count() or 1) // 2)))
            variables.update(OMP_NUM_THREADS=threads, MKL_NUM_THREADS=threads)
        owners.resources.append(create_environment_control(work_root))
        owners.resources.append(create_environment_control(work_root / "temp"))
        model = prepare_bge_model(contract.model, installation_root=installation_root,
                                  work_root=work_root, cancel=interrupted)
        owners.resources.insert(0, model)
        identity = EngineResourceIdentity(BGE_SERVICE_RESOURCE.partition(":")[2],
                                          service.script.sha256, service.script.size_bytes)
        script = export_resource(identity, data_root=work_root, target_relative="bge.py", cancel=interrupted)
        owners.resources.insert(0, script.owner)
        script.assert_identity()
        runtime = environment.root / "runtime"
        fingerprint = hashlib.sha256(_canonical({
            "provider": "managed-bge", "device": device,
            "model": service.model_tag, "dimensions": service.dimensions,
            "model_manifest_sha256": model.manifest_sha256,
            "runtime_tree_sha256": receipt.tree_digest, "service_sha256": identity.sha256,
        })).hexdigest()
        command = ProcessCommand(runtime / "python.exe", (
            "-I", "-S", "-B", str(script.path),
            "--model-dir", str(model.model_dir), "--manifest", str(model.manifest_path),
            "--manifest-sha256", model.manifest_sha256, "--revision", contract.model.revision,
            "--cache-dir", str(work_root / "cache"), "--device", device,
        ), runtime, variables)
        _check_start(cancel, deadline)
    except BaseException as error:
        owners.resources[:0] = getattr(error, "retained_owners", ())
        owners.resources.extend(retained_resources)
        if not owners.retry_cleanup():
            raise BgeLaunchError("cleanup_pending", retained_owners=(owners,)) from None
        if not isinstance(error, BgeLaunchError):
            _check_start(cancel, deadline)
        raise

    owners.resources.extend(retained_resources)
    return _start_owned_bge(command, contract.model.revision, device, owners, cancel, deadline, fingerprint)


def start_managed_bge(command, *, revision, device, retained_resources=(), cancel=None,
                      timeout_seconds=120.0):
    """Take ownership of admitted input leases and wait for the child to bind.

    Call on an I/O worker with a pinned interpreter, service, model and manifest.
    The per-launch readiness token is checked only on the owned stdout pipe.
    The caller takes the returned job owner and closes it on retirement.
    """
    owners = BootstrapOwners()
    owners.resources.extend(retained_resources)
    try:
        deadline = _start_deadline(timeout_seconds)
    except BgeLaunchError:
        if not owners.retry_cleanup():
            raise BgeLaunchError("cleanup_pending", retained_owners=(owners,)) from None
        raise
    return _start_owned_bge(command, revision, device, owners, cancel, deadline)


def _start_owned_bge(command, revision, device, owners, cancel, deadline, fingerprint=None):
    process = None

    def own_process(value):
        nonlocal process
        process = value

    try:
        _check_start(cancel, deadline)
        token = secrets.token_hex(32)
        launch = _managed_command(command, revision, device, token)
        try:
            process = start_owned_process(launch, retained_resources=(owners,), cancel=cancel,
                                          deadline=deadline, max_output_bytes=None, on_owner=own_process)
        except EngineProcessError as error:
            if error.owner is not None:
                process = error.owner
            code = error.code if error.code in ("cancelled", "deadline") else "process_start"
            raise BgeLaunchError(code) from None

        while True:
            _check_start(cancel, deadline)
            if not process.running:
                raise BgeLaunchError("process_exit")
            port = _ready_port(process.log_tail[0], token, revision, device)
            if port is not None:
                if not process.running:
                    raise BgeLaunchError("process_exit")
                _check_start(cancel, deadline)
                return ManagedBgeService(f"http://{_HOST}:{port}", revision, device, process, fingerprint)
            time.sleep(min(.025, max(0, deadline - time.monotonic())))
    except BaseException:
        owner = process if process is not None else owners
        try:
            closed = process.stop() if process is not None else owners.retry_cleanup()
        except BaseException:
            closed = False
        if not closed:
            raise BgeLaunchError("cleanup_pending", retained_owners=(owner,)) from None
        raise
