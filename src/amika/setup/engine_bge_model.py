"""Pin locally selected BGE model bytes and prepare the standalone child manifest."""

from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import threading

from .engine_bootstrap import BootstrapOwners, _canonical, _pairs, _write_request
from .engine_contract import ModelContract, model_manifest_to_wire
from .engine_environment import _absolute, _open_catalog
from .engine_store import _recovery_api, _recovery_pins, guard


_MAX_FILE_BYTES = 32 * 1024**3
_MAX_MODEL_BYTES = 64 * 1024**3
_MANIFEST_NAME = "model-manifest.json"
_LOCAL_DRIVE = re.compile(r"[A-Za-z]:")


class BgeModelError(RuntimeError):
    def __init__(self, code, *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(code)


@dataclass(frozen=True)
class BgeModelAdmission:
    model_dir: Path
    manifest_path: Path
    manifest_sha256: str
    revision: str
    _owners: BootstrapOwners = field(repr=False, compare=False)
    _lock: object = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    @property
    def cleanup_pending(self):
        return self._owners.cleanup_pending

    def retry_cleanup(self):
        with self._lock:
            return self._owners.retry_cleanup()

    def close(self):
        return self.retry_cleanup()


def _check_shard_map(contract, model):
    index = contract.index_file
    if index is None:
        return
    reader = model.readers[PurePosixPath(index.path).name]
    reader.seek(0)
    raw = reader.read(index.size_bytes)
    try:
        if hashlib.sha256(raw).hexdigest() != index.sha256:
            raise ValueError()
        parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (not isinstance(parsed, dict) or set(parsed) - {"metadata", "weight_map"}
                or any(len(tensor) > 512 for tensor, _ in contract.shard_map)
                or parsed.get("weight_map") != {tensor: PurePosixPath(shard).name
                                                for tensor, shard in contract.shard_map}):
            raise ValueError()
    except (ValueError, RecursionError):
        raise BgeModelError("BGE_SHARD_MAP_CHANGED") from None


def _local_path(value):
    path = Path(value)
    if (_LOCAL_DRIVE.fullmatch(path.drive) is None
            or any(part.endswith((" ", ".")) for part in path.parts[1:])):
        raise BgeModelError("BGE_MODEL_PATH")
    return _absolute(path)


def prepare_bge_model(contract: ModelContract, *, installation_root: Path,
                      work_root: Path, cancel=None) -> BgeModelAdmission:
    """Admit the exact model and exclusively write its child manifest in a fresh work root.

    The worker holds the existing control root and transfers this additional
    admission to the owned process for its entire lifetime.
    """
    if os.name != "nt":
        raise BgeModelError("BGE_MODEL_PLATFORM")
    owners = BootstrapOwners()
    try:
        guard(cancel)
        raw = _canonical(model_manifest_to_wire(contract))
        expected = {PurePosixPath(file.path).name: (file.sha256, file.size_bytes)
                    for file in contract.files}
        if (any(size > _MAX_FILE_BYTES for _, size in expected.values())
                or sum(size for _, size in expected.values()) > _MAX_MODEL_BYTES):
            raise BgeModelError("BGE_MODEL_LIMIT")
        installation_root, work_root = _local_path(installation_root), _local_path(work_root)
        if installation_root.is_relative_to(work_root) or work_root.is_relative_to(installation_root):
            raise BgeModelError("BGE_MODEL_PATH")
        model_dir = _local_path(installation_root / PurePosixPath(contract.files[0].path).parent)
        model = _open_catalog(model_dir, expected, set(), cancel=cancel)
        owners.resources.append(model)
        _check_shard_map(contract, model)
        guard(cancel)
        owners.resources.append(_recovery_pins(work_root, _recovery_api()))
        manifest_path = work_root / _MANIFEST_NAME
        owners.resources.insert(0, _write_request(manifest_path, raw))
        guard(cancel)
        return BgeModelAdmission(model_dir, manifest_path, hashlib.sha256(raw).hexdigest(),
                                 contract.revision, owners)
    except BaseException as error:
        owners.resources[:0] = list(getattr(error, "retained_owners", ()))
        if not owners.retry_cleanup():
            raise BgeModelError("BGE_MODEL_CLEANUP_PENDING", retained_owners=(owners,)) from None
        if isinstance(error, BgeModelError):
            raise
        if isinstance(error, (OSError, ValueError, RuntimeError)):
            if getattr(error, "code", None) in ("cancelled", "ENVIRONMENT_CANCELLED"):
                raise BgeModelError("cancelled") from None
            raise BgeModelError("BGE_MODEL_ADMISSION") from None
        raise
