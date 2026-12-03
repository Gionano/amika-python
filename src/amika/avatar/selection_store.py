"""Recoverable paired avatar choices, preserving both legacy file formats.

Every cooperating legacy reader and writer holds the same three locks. Paired
saves journal exact before/after images and publish a committed marker before
returning. A read repairs only a transaction whose current bytes are recorded;
unknown bytes, journals and live or uncertain lock owners remain untouched.
"""

import base64
from contextlib import ExitStack, contextmanager
from copy import deepcopy
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from amika.core.files import StorageError, atomic_write, recover_writer_lock, writer_lock
from amika.setup.progress import (PROGRESS_LIMIT, REQUIRED_SETUP_STEPS, STEP_NAMES,
                                  _decode_progress, _encode_progress)
from . import renderer_selection as preferences
from .model import ModelValidationError, validate_model
from .physics import _DirectoryInformation, _directory_api
from .snapshot import _identity, _read_pin


JOURNAL_LIMIT = 1024 * 1024


class AvatarSelectionError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


class AvatarSelectionConflict(AvatarSelectionError):
    def __init__(self):
        super().__init__("CONFLICT", "Avatar settings changed. Reload the saved choice before saving.")


class AvatarSelectionRecoveryRequired(AvatarSelectionError):
    def __init__(self):
        super().__init__("RECOVERY_REQUIRED",
            "Avatar selection needs explicit recovery. Preserve its journal and stop all writers.")


def _root(value):
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError("Avatar settings require an explicit data directory.")
    root = Path(preferences._path(os.fspath(value)))
    if root == Path(root.anchor):
        raise ValueError("Avatar settings require an application data directory.")
    return root


def _checked_node(path):
    """Reject links before bounded reads or any fixed-file replacement."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & 0x400):
        raise AvatarSelectionRecoveryRequired()


def _read_file(path, limit):
    _checked_node(path)
    try:
        with _read_pin(path, snapshot_file=True) as stream:
            before = os.fstat(stream.fileno())
            if before.st_size > limit:
                raise StorageError("TOO_LARGE")
            contents = stream.read(limit + 1)
            if (len(contents) != before.st_size
                    or _identity(before) != _identity(os.fstat(stream.fileno()))):
                raise StorageError()
    except FileNotFoundError:
        return None
    except ModelValidationError:
        raise AvatarSelectionRecoveryRequired() from None
    except OSError as error:
        if os.name == "nt" and getattr(error, "errno", None) in (2, 3):
            return None
        raise StorageError() from None
    if len(contents) > limit:
        raise StorageError("TOO_LARGE")
    return contents


@contextmanager
def _pin_storage_directory(path):
    """Allow child-file writes while denying replacement of this directory."""
    api = _directory_api()
    # Mutable storage needs FILE_SHARE_WRITE for child-file atomic renames.
    # Excluding FILE_SHARE_DELETE still pins every directory node against moves.
    handle = api.CreateFileW(str(path), 0x1 | 0x80, 0x1 | 0x2, None, 3,
        0x00200000 | 0x02000000, None)
    if handle is None or handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (2, 3):
            raise FileNotFoundError(error, "Avatar selection storage is unavailable.")
        raise OSError(error, "Avatar selection storage could not be pinned.")
    try:
        info = _DirectoryInformation()
        if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                or not info.attributes & 0x10 or info.attributes & 0x400):
            raise AvatarSelectionRecoveryRequired()
        yield
    finally:
        if not api.CloseHandle(handle):
            raise OSError(ctypes.get_last_error(), "Avatar storage handle did not close.")


@contextmanager
def _pin_storage_root(root):
    if os.name != "nt":
        if root.resolve() != root:
            raise AvatarSelectionRecoveryRequired()
        root.mkdir(parents=True, exist_ok=True)
        yield
        return
    with ExitStack() as pins:
        for path in (*reversed(root.parents), root):
            try:
                pins.enter_context(_pin_storage_directory(path))
            except FileNotFoundError:
                try:
                    path.mkdir(exist_ok=False)
                except FileExistsError:
                    pass
                pins.enter_context(_pin_storage_directory(path))
        yield


def _revision(path, selected):
    data = json.dumps({"avatar_path": path, "renderer": selected}, sort_keys=True,
        ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def _snapshot(progress, selected):
    return {"avatar_path": progress["avatarPath"], "renderer": deepcopy(selected),
        "revision": _revision(progress["avatarPath"], selected), "progress": deepcopy(progress)}


class AvatarSelectionTransaction:
    """One fixed pair of files; caller-provided journal destinations are forbidden."""

    def __init__(self, root, *, crash_hook=None):
        self.root = _root(root)
        self.service_lock = self.root / "avatar-selection"
        self.journal = self.root / "avatar-selection-transaction.json"
        self.files = {"setup-progress.json": (self.root / "setup-progress.json", PROGRESS_LIMIT),
            "avatar-renderer.json": (self.root / "avatar-renderer.json", preferences.MAX_PREFERENCES)}
        self.crash_hook = crash_hook or (lambda _: None)

    @contextmanager
    def locks(self, *, explicit_recovery=False):
        with _pin_storage_root(self.root), ExitStack() as locks:
            paths = (self.service_lock, *(path for path, _ in self.files.values()))
            for path in paths:
                _checked_node(path.with_name(path.name + ".lock"))
                _checked_node(path.with_name(path.name + ".lock.recovery"))
                if explicit_recovery:
                    recover_writer_lock(path)
                locks.enter_context(writer_lock(path))
            _checked_node(self.journal)
            for path, _ in self.files.values():
                _checked_node(path)
            yield

    @staticmethod
    def _encode(value):
        return None if value is None else base64.b64encode(value).decode("ascii")

    @staticmethod
    def _decode(value, limit):
        if value is None:
            return None
        if type(value) is not str or len(value) > (limit + 2) // 3 * 4:
            raise ValueError()
        data = base64.b64decode(value, validate=True)
        if len(data) > limit or base64.b64encode(data).decode("ascii") != value:
            raise ValueError()
        return data

    def read_images_locked(self):
        return {name: _read_file(path, limit) for name, (path, limit) in self.files.items()}

    def _read_journal(self):
        try:
            raw = _read_file(self.journal, JOURNAL_LIMIT)
            if raw is None:
                return None
            value = json.loads(raw, object_pairs_hook=preferences._pairs,
                parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if (type(value) is not dict or set(value) != {"format", "state", "files"}
                    or type(value["format"]) is not int or value["format"] != 1
                    or value["state"] not in ("prepared", "committed")
                    or type(value["files"]) is not dict or set(value["files"]) != set(self.files)):
                raise ValueError()
            records = {}
            for name, (_, limit) in self.files.items():
                record = value["files"][name]
                if type(record) is not dict or set(record) != {"before", "after"}:
                    raise ValueError()
                records[name] = {key: self._decode(record[key], limit) for key in ("before", "after")}
                # Explicit saves can replace corrupt legacy input. Exact bounded
                # before bytes remain recoverable; every changed after image is valid.
                if records[name]["after"] != records[name]["before"]:
                    decoder = _decode_progress if name == "setup-progress.json" else preferences._decode_renderer
                    decoder(records[name]["after"])
            return value["state"], records
        except Exception:
            raise AvatarSelectionRecoveryRequired() from None

    def recover_locked(self):
        try:
            loaded = self._read_journal()
            if loaded is None:
                return False
            state, records = loaded
            current = self.read_images_locked()
            for name, record in records.items():
                acceptable = (record["after"],) if state == "committed" else (record["before"], record["after"])
                if current[name] not in acceptable:
                    raise AvatarSelectionRecoveryRequired()
            if state == "prepared":
                for name, record in records.items():
                    if current[name] != record["before"]:
                        path, _ = self.files[name]
                        if record["before"] is None:
                            path.unlink(missing_ok=True)
                        else:
                            atomic_write(path, record["before"])
            self.journal.unlink()
            return True
        except AvatarSelectionRecoveryRequired:
            raise
        except Exception:
            raise AvatarSelectionRecoveryRequired() from None

    def commit_locked(self, images):
        if type(images) is not dict or set(images) != set(self.files):
            raise ValueError("Invalid avatar selection transaction.")
        before = self.read_images_locked()
        for name, (_, limit) in self.files.items():
            image = images[name]
            if image is not None and (type(image) is not bytes or len(image) > limit):
                raise ValueError("Avatar selection exceeds its limit.")
            if image != before[name]:
                decoder = _decode_progress if name == "setup-progress.json" else preferences._decode_renderer
                decoder(image)
        journal = {"format": 1, "state": "prepared", "files": {
            name: {"before": self._encode(before[name]), "after": self._encode(images[name])}
            for name in self.files}}
        raw = json.dumps(journal, separators=(",", ":")).encode("ascii")
        if len(raw) > JOURNAL_LIMIT:
            raise ValueError("Avatar transaction exceeds its limit.")
        try:
            atomic_write(self.journal, raw)
            self.crash_hook("prepared")
            for name in ("avatar-renderer.json", "setup-progress.json"):
                path, _ = self.files[name]
                if images[name] != before[name]:
                    if images[name] is None:
                        path.unlink(missing_ok=True)
                    else:
                        atomic_write(path, images[name])
                self.crash_hook(name)
            journal["state"] = "committed"
            atomic_write(self.journal, json.dumps(journal, separators=(",", ":")).encode("ascii"))
            self.crash_hook("committed")
            self.journal.unlink()
            self.crash_hook("cleaned")
        except Exception:
            self.recover_locked()
            raise


def _read_default_or_locked(transaction, reader, *, explicit_recovery=False):
    # Read-only admission of a nonexistent root does not create application state.
    if not transaction.root.exists():
        return reader({name: None for name in transaction.files})
    with transaction.locks(explicit_recovery=explicit_recovery):
        transaction.recover_locked()
        return reader(transaction.read_images_locked())


def read_avatar_settings(root, *, explicit_recovery=False):
    """Read one coherent model/renderer pair; never prepare native assets here."""
    if type(explicit_recovery) is not bool:
        raise ValueError("Avatar recovery requires an explicit boolean.")
    transaction = AvatarSelectionTransaction(root)

    def admitted_snapshot(images):
        progress = _decode_progress(images["setup-progress.json"])
        selected = preferences._decode_renderer(images["avatar-renderer.json"])
        if progress["avatarPath"]:
            from .import_store import admit_imported_avatar
            admit_imported_avatar(transaction.root, progress["avatarPath"])
        return _snapshot(progress, selected)

    return _read_default_or_locked(transaction, admitted_snapshot,
        explicit_recovery=explicit_recovery)


def save_avatar_settings(root, model_path, renderer, expected=None):
    """Worker-only validated paired save. Admitted calls are never replayed."""
    if expected is not None and (type(expected) is not str or re.fullmatch(r"[0-9a-f]{64}", expected) is None):
        raise ValueError("Avatar settings require the saved conflict revision.")
    path = Path(preferences._path(str(model_path)))
    if len(str(path)) > 4096 or not path.name.endswith(".model3.json"):
        raise ValueError("Choose an explicit Cubism model metadata file.")
    from .character_policy import require_witch_avatar, require_witch_profile
    require_witch_avatar(path)
    requested = preferences.renderer_selection(renderer)
    require_witch_profile(requested)
    # Reject an impossible UTF-8 receipt before touching the selected source.
    # The complete current receipt is still encoded after acquiring the locks.
    _encode_progress({"schemaVersion": 1, "language": "id", "avatarPath": str(path),
        "completedSteps": ["avatar"]})
    transaction = AvatarSelectionTransaction(root)
    from .import_store import admit_imported_avatar
    admit_imported_avatar(transaction.root, path)
    selected = preferences.prepare_renderer_selection(requested)
    if selected.get("bank") is not None:
        from .bank_assets import bank_selection_from_wire
        from .bank_import import validate_expression_model
        descriptor = validate_expression_model(path, bank_selection_from_wire(selected["bank"]))
    else:
        descriptor = validate_model(path)
    if descriptor.path != path:
        raise ValueError("Avatar model paths must not redirect.")
    renderer_bytes = preferences._encode_renderer(selected)
    with transaction.locks():
        transaction.recover_locked()
        images = transaction.read_images_locked()
        progress = _decode_progress(images["setup-progress.json"])
        try:
            current = preferences._decode_renderer(images["avatar-renderer.json"])
        except ValueError:
            if expected is not None:
                raise
            current = None
        if expected is not None:
            if expected != _revision(progress["avatarPath"], current):
                raise AvatarSelectionConflict()
        changed = progress["avatarPath"] != str(path) or current != selected
        progress["avatarPath"] = str(path)
        if "avatar" not in progress["completedSteps"]:
            progress["completedSteps"].append("avatar")
        if changed:
            progress["completedSteps"] = [step for step in progress["completedSteps"] if step != "start"]
        images["setup-progress.json"] = _encode_progress(progress)
        images["avatar-renderer.json"] = renderer_bytes
        transaction.commit_locked(images)
        return _snapshot(progress, selected)


def read_setup_progress(root):
    transaction = AvatarSelectionTransaction(root)
    return _read_default_or_locked(transaction, lambda images: _decode_progress(images["setup-progress.json"]))


def read_renderer_preferences(root):
    transaction = AvatarSelectionTransaction(root)
    return _read_default_or_locked(transaction, lambda images: preferences._decode_renderer(images["avatar-renderer.json"]))


def write_renderer_preferences(root, selected, data):
    """A single-file atomic legacy edit joins paired-save serialization/recovery."""
    transaction = AvatarSelectionTransaction(root)
    with transaction.locks():
        transaction.recover_locked()
        atomic_write(transaction.files["avatar-renderer.json"][0], data)
    return deepcopy(selected)


def update_setup_progress(root, *, complete=None, values=None, invalidate=(),
                          expected_avatar=None):
    values = {} if values is None else values
    if (complete is not None and complete not in STEP_NAMES
            or type(values) is not dict or set(values) - {"language", "avatarPath"}
            or any(step not in STEP_NAMES for step in invalidate)
            or expected_avatar is not None and (complete != 'start' or values or invalidate)):
        raise ValueError("Invalid setup progress edit.")
    transaction = AvatarSelectionTransaction(root)
    with transaction.locks():
        transaction.recover_locked()
        current = _decode_progress(_read_file(*transaction.files["setup-progress.json"]))
        if expected_avatar is not None:
            selected = preferences._decode_renderer(_read_file(*transaction.files["avatar-renderer.json"]))
            if (expected_avatar != _revision(current["avatarPath"], selected)
                    or not REQUIRED_SETUP_STEPS.issubset(current["completedSteps"])):
                raise AvatarSelectionConflict()
            if complete in current["completedSteps"]:
                return current
        current.update(values)
        current["completedSteps"] = [step for step in current["completedSteps"] if step not in invalidate]
        if complete is not None and complete not in current["completedSteps"]:
            current["completedSteps"].append(complete)
        data = _encode_progress(current)
        atomic_write(transaction.files["setup-progress.json"][0], data)
    return current
