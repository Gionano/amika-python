"""Reference torso-physics preparation, without changing selected model assets."""

from copy import deepcopy
from contextlib import ExitStack, contextmanager
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field, replace
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from .model import ModelDescriptor, ModelValidationError


BODY_AXES = (
    (("ParamBodyAngleX", "ParamBodyX"), "ParamAngleX"),
    (("ParamBodyAngleY", "ParamBodyY"), "ParamAngleY"),
    (("ParamBodyAngleZ",), "ParamAngleZ"),
)


class _DirectoryInformation(ctypes.Structure):
    _fields_ = [
        ("attributes", wintypes.DWORD),
        ("created", wintypes.FILETIME),
        ("accessed", wintypes.FILETIME),
        ("written", wintypes.FILETIME),
        ("volume", wintypes.DWORD),
        ("size_high", wintypes.DWORD),
        ("size_low", wintypes.DWORD),
        ("links", wintypes.DWORD),
        ("index_high", wintypes.DWORD),
        ("index_low", wintypes.DWORD),
    ]


def _directory_api():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE,
        ctypes.POINTER(_DirectoryInformation)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


@contextmanager
def _windows_directory(path, *, share_write=False):
    """Pin a plain directory node against replacement until this handle closes."""
    api = _directory_api()
    # FILE_LIST_DIRECTORY makes directory sharing checks participate; an
    # attributes-only handle permits competing write and rename operations.
    sharing = 0x1 | 0x2 if share_write else 0x1
    handle = api.CreateFileW(str(path), 0x1 | 0x80, sharing, None, 3,
                             0x00200000 | 0x02000000, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (2, 3):
            raise FileNotFoundError(error, "The owned avatar directory is unavailable.")
        raise OSError(error, "The owned avatar directory could not be pinned.")
    try:
        info = _DirectoryInformation()
        if not api.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise OSError(ctypes.get_last_error(), "The owned avatar directory could not be checked.")
        if not info.attributes & 0x10 or info.attributes & 0x400:
            raise ModelValidationError("Owned avatar directories must not use reparse points.")
        yield
    finally:
        if not api.CloseHandle(handle):
            raise OSError(ctypes.get_last_error(), "The owned avatar directory handle did not close.")


@contextmanager
def _pin_directory(path):
    if os.name == "nt":
        with _windows_directory(path):
            yield
    else:
        # The application targets Windows. This fallback supports direct,
        # deterministic fixtures and does not claim concurrent path protection.
        if path.resolve() != path:
            raise ModelValidationError("Invalid owned avatar directory.")
        yield


@contextmanager
def _pin_cache(root, *, create=False, writable_ancestors=False):
    """Pin ancestry before cache creation and hold it through owned-node removal."""
    if os.name != "nt":
        if root.resolve() != root:
            raise ModelValidationError("Invalid avatar cache directory.")
        if create:
            root.mkdir(parents=True, exist_ok=True)
        yield
        return
    with ExitStack() as pins:
        for path in (*reversed(root.parents), root):
            options = {'share_write': True} if writable_ancestors and path != root else {}
            try:
                pins.enter_context(_windows_directory(path, **options))
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    path.mkdir(exist_ok=False)
                except FileExistsError:
                    pass
                pins.enter_context(_windows_directory(path, **options))
        yield


def _owns_directory(directory, root):
    """Lexical lease admission, including historical mkdtemp lease names."""
    return (isinstance(directory, Path) and isinstance(root, Path)
            and directory.is_absolute() and root.is_absolute()
            and not any(part in (".", "..") for part in (*directory.parts, *root.parts))
            and directory.parent == root
            and re.fullmatch(r"(?:amika-physics-[0-9a-f]{32}|physics-[a-z0-9_]{8})",
                             directory.name) is not None)


def prepare_body_physics(physics, parameter_ids):
    """Match bodyMotion.js selection and clamp(finite Weight or 100) * 0.35."""
    if not isinstance(physics, dict):
        raise ModelValidationError("Invalid physics metadata.")
    available = set(parameter_ids)
    if any(not isinstance(item, str) or not item for item in available):
        raise ModelValidationError("Invalid native parameter catalogue.")
    prepared = deepcopy(physics)
    settings = prepared.get("PhysicsSettings", [])
    if not isinstance(settings, list):
        raise ModelValidationError("Invalid physics settings.")
    outputs = []
    for setting in settings:
        if not isinstance(setting, dict) or not isinstance(setting.get("Output", []), list):
            raise ModelValidationError("Invalid physics outputs.")
        for output in setting.get("Output", []):
            if (not isinstance(output, dict) or not isinstance(output.get("Destination"), dict)
                    or not isinstance(output["Destination"].get("Id"), str)):
                raise ModelValidationError("Invalid physics output destination.")
            outputs.append(output)
    destinations = {item["Destination"]["Id"] for item in outputs}
    selected = []
    for candidates, head in BODY_AXES:
        body = next((item for item in candidates if item in available and item in destinations), None)
        if body is not None and head in available:
            selected.append(body)
    for output in outputs:
        if output["Destination"]["Id"] not in selected:
            continue
        weight = output.get("Weight")
        try:
            finite = type(weight) in (int, float) and math.isfinite(weight)
        except OverflowError:
            finite = False
        output["Weight"] = min(100, max(0, weight if finite else 100)) * 0.35
    return prepared, tuple(selected)


@dataclass
class PreparedModel:
    """Own only derived physics metadata, never source assets or their directory."""

    descriptor: ModelDescriptor = field(repr=False)
    body_parameters: tuple[str, ...] = ()
    _directory: Path | None = field(default=None, repr=False)
    _cache_root: Path | None = field(default=None, repr=False)
    _cleanup_task: object = field(default=None, init=False, repr=False, compare=False)
    _cleanup_lock: object = field(default_factory=threading.Lock, init=False,
                                  repr=False, compare=False)

    def __getstate__(self):
        # Native/file-worker controllers and their process handles remain in
        # their owner. Only this lease's immutable input and paths cross IPC.
        state = self.__dict__.copy()
        state["_cleanup_task"] = None
        state["_cleanup_lock"] = None
        return state

    def __setstate__(self, state):
        self.__dict__.update(state)
        self._cleanup_lock = threading.Lock()

    def close(self, timeout=3.0):
        """Bound cleanup through an owned file worker; never read paths here."""
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or timeout < 0):
            return False
        deadline = time.monotonic() + timeout
        if not self._cleanup_lock.acquire(timeout=max(0, deadline - time.monotonic())):
            return False
        try:
            if self._directory is None:
                return True
            if not _owns_directory(self._directory, self._cache_root):
                return False
            task = self._cleanup_task
            if task is None:
                remaining = max(0, deadline - time.monotonic())
                if remaining == 0:
                    return False
                try:
                    from .file_worker import AvatarFileTask
                    task = AvatarFileTask("cleanup", (self,),
                                          timeout=min(120, max(0.1, remaining)))
                except Exception:
                    return False
                self._cleanup_task = task
            try:
                task.wait(max(0, deadline - time.monotonic()))
                stopped = task.close(timeout=max(0, deadline - time.monotonic()))
                result = task.result
            except Exception:
                return False
            if stopped and task.stopped:
                self._cleanup_task = None
                if result is not None and result.valid and result.value is True:
                    self._directory = None
                    return True
            # Unreaped controllers remain reachable; a confirmed unsuccessful
            # exit allows a fresh cleanup attempt on the next close.
            return False
        finally:
            self._cleanup_lock.release()

    def _close_local(self):
        """Worker-only filesystem cleanup; never recursively spawn cleanup."""
        if self._directory is None:
            return True
        directory = self._directory
        if not _owns_directory(directory, self._cache_root):
            return False
        try:
            with _pin_cache(self._cache_root):
                with _pin_directory(directory):
                    (directory / "prepared.physics3.json").unlink(missing_ok=True)
                # The owned handle is closed, but every cache ancestor remains
                # pinned. rmdir removes only this node, including a replacement
                # junction, and never traverses or recursively deletes it.
                directory.rmdir()
        except FileNotFoundError:
            pass
        except (OSError, ModelValidationError, RuntimeError):
            return False
        self._directory = None
        return True


def prepare_model_physics(descriptor, parameter_ids, cache_root, *, owned_directory=None):
    """Create an internal absolute Physics override from validated snapshots.

    External model imports still reject absolute references. The pinned native
    JoinPath API accepts this one generated path while other assets use the
    original model root. Keep the lease alive until its native model is closed.
    Production calls run in a file worker. Its parent selects owned_directory
    lexically before spawn so cancelled preparation retains cleanup ownership.
    """
    if owned_directory is not None:
        root = Path(cache_root)
        directory = Path(owned_directory)
        if (not root.is_absolute() or not directory.is_absolute()
                or root.resolve() != root or directory.resolve() != directory
                or directory.parent != root
                or re.fullmatch(r"amika-physics-[0-9a-f]{32}", directory.name) is None):
            raise ModelValidationError("Invalid owned physics directory.")
    if descriptor.physics_json is None:
        return PreparedModel(descriptor)
    if not descriptor.model_json or descriptor.physics_path is None:
        raise ModelValidationError("Validate physics metadata before preparation.")
    physics, body_ids = prepare_body_physics(json.loads(descriptor.physics_json), parameter_ids)
    if not body_ids:
        return PreparedModel(descriptor)
    root = Path(cache_root) if owned_directory is not None else Path(cache_root).resolve()
    lease = None
    try:
        with _pin_cache(root, create=True):
            if owned_directory is None:
                directory = Path(tempfile.mkdtemp(prefix="physics-", dir=root))
            else:
                directory.mkdir(exist_ok=False)
            lease = PreparedModel(descriptor, body_ids, directory, root)
            with _pin_directory(directory):
                target = directory / "prepared.physics3.json"
                physics_json = json.dumps(physics, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                with target.open("x", encoding="utf-8") as stream:
                    stream.write(physics_json)
                metadata = json.loads(descriptor.model_json)
                metadata["FileReferences"]["Physics"] = target.as_posix()
                lease.descriptor = replace(
                    descriptor,
                    model_json=json.dumps(metadata, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
                    references=tuple(target if path == descriptor.physics_path else path
                                     for path in descriptor.references),
                    physics_json=physics_json, physics_path=target,
                )
    except BaseException:
        if lease is not None:
            lease._close_local()
        raise
    return lease
