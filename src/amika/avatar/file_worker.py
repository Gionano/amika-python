"""Owned filesystem children with bounded JSON IPC and off-GUI controllers."""

from dataclasses import dataclass, field
import hashlib
import json
import math
import multiprocessing as mp
from pathlib import Path
import socket
import struct
import threading
import time

from .model import ModelDescriptor, validate_model
from .physics import PreparedModel, prepare_model_physics
from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime


MAX_FRAME_BYTES = 24 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_ITEMS = 8192
MAX_REFERENCES = 4096
MAX_PATH_BYTES = 32768
OPERATIONS = frozenset({"validate", "prepare", "cleanup", "snapshot", "cleanup_snapshot", "recover"})
OPERATIONS |= {"renderer_read", "renderer_prepare", "renderer_save", "setup_avatar_save"}
OPERATIONS |= {"model_validate", "expression_validate", "expression_stage", "expression_snapshot"}
OPERATIONS |= {"import_admit"}
CODES = frozenset({"ok", "invalid_request", "invalid_model", "operation_failed",
                   "worker_failed", "worker_protocol", "worker_crash", "timeout",
                   "cancelled", "cleanup_failed"})
CODES |= {"ownership_failed"}
DESCRIPTOR_FIELDS = frozenset({"path", "references", "expressions", "motion_groups",
    "lip_parameters", "physics_outputs", "model_json", "physics_json", "physics_path"})
LEASE_FIELDS = frozenset({"descriptor", "body_parameters", "directory", "cache_root"})
SNAPSHOT_FIELDS = LEASE_FIELDS | {"known_files", "manifest_json", "journal_required"}
RECOVERY_FIELDS = frozenset({"scanned", "recovered", "live", "preserved", "failed", "removed_files"})


class FileWireError(ValueError):
    """A bounded failure code; never retain file paths or exception diagnostics."""

    def __init__(self, code="worker_protocol"):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class AvatarFileResult:
    valid: bool
    code: str
    value: object = field(default=None, repr=False)


def _object(value, fields):
    if type(value) is not dict or set(value) != fields:
        raise FileWireError()
    return value


def _path(value, *, absolute=True):
    if (not isinstance(value, str) or not value or "\0" in value
            or len(value.encode("utf-8")) > MAX_PATH_BYTES):
        raise FileWireError()
    path = Path(value)
    if absolute and (not path.is_absolute() or ".." in path.parts):
        raise FileWireError()
    return path


def _strings(value, *, limit=MAX_ITEMS, unique=False):
    if (type(value) is not list or len(value) > limit
            or any(not isinstance(item, str) or not item or "\0" in item
                   or len(item.encode("utf-8")) > 256 for item in value)):
        raise FileWireError()
    if unique and len(set(value)) != len(value):
        raise FileWireError()
    return tuple(value)


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise FileWireError()
        result[key] = value
    return result


def _constant(value):
    raise FileWireError()


def _json(data):
    try:
        return json.loads(data, object_pairs_hook=_pairs, parse_constant=_constant)
    except (ValueError, UnicodeError, RecursionError) as error:
        raise FileWireError() from error


def _snapshot(value, *, optional=False):
    if optional and value is None:
        return None
    if (not isinstance(value, str) or not value
            or len(value.encode("utf-8")) > MAX_JSON_BYTES or type(_json(value)) is not dict):
        raise FileWireError()
    return value


def descriptor_from_wire(data):
    """Decode immutable fields strictly without checking filesystem paths."""
    data = _object(data, DESCRIPTOR_FIELDS)
    references = data["references"]
    if type(references) is not list or len(references) > MAX_REFERENCES:
        raise FileWireError()
    paths = tuple(_path(value) for value in references)
    if len(set(paths)) != len(paths):
        raise FileWireError()
    physics_json = _snapshot(data["physics_json"], optional=True)
    physics_path = None if data["physics_path"] is None else _path(data["physics_path"])
    if (physics_json is None) != (physics_path is None):
        raise FileWireError()
    if physics_path is not None and physics_path not in paths:
        raise FileWireError()
    return ModelDescriptor(
        _path(data["path"]), paths, _strings(data["expressions"]),
        _strings(data["motion_groups"]), _strings(data["lip_parameters"]),
        _strings(data["physics_outputs"]), _snapshot(data["model_json"]),
        physics_json, physics_path,
    )


def descriptor_to_wire(descriptor):
    if not isinstance(descriptor, ModelDescriptor):
        raise FileWireError()
    data = {"path": descriptor.path.as_posix(),
        "references": [path.as_posix() for path in descriptor.references],
        "expressions": list(descriptor.expressions), "motion_groups": list(descriptor.motion_groups),
        "lip_parameters": list(descriptor.lip_parameters),
        "physics_outputs": list(descriptor.physics_outputs), "model_json": descriptor.model_json,
        "physics_json": descriptor.physics_json,
        "physics_path": descriptor.physics_path.as_posix() if descriptor.physics_path else None}
    descriptor_from_wire(data)
    return data


def _lease_to_wire(lease):
    if not isinstance(lease, PreparedModel):
        raise FileWireError()
    data = {"descriptor": descriptor_to_wire(lease.descriptor),
        "body_parameters": list(lease.body_parameters),
        "directory": lease._directory.as_posix() if lease._directory is not None else None,
        "cache_root": lease._cache_root.as_posix() if lease._cache_root is not None else None}
    if hasattr(lease, "known_files"):
        data.update(known_files=list(lease.known_files), manifest_json=lease.manifest_json,
                    journal_required=lease.journal_required)
    _lease_from_wire(data)
    return data


def _lease_from_wire(data):
    is_snapshot = type(data) is dict and set(data) == SNAPSHOT_FIELDS
    data = _object(data, SNAPSHOT_FIELDS if is_snapshot else LEASE_FIELDS)
    directory = None if data["directory"] is None else _path(data["directory"])
    root = None if data["cache_root"] is None else _path(data["cache_root"])
    if (directory is None) != (root is None) or (directory is not None and directory.parent != root):
        raise FileWireError()
    descriptor = descriptor_from_wire(data["descriptor"])
    if is_snapshot:
        from .snapshot import SnapshotLease, _admit_lease
        names = _strings(data["known_files"], limit=MAX_REFERENCES + 3, unique=True)
        if (directory is None or root is None or not names
                or any(Path(name).name != name or "\\" in name or ":" in name
                       or name in (".", "..") for name in names)
                or descriptor.path.parent != directory
                or any(path.parent != directory or path.name not in names
                       for path in descriptor.references)
                or descriptor.path.name not in names
                or not isinstance(data["manifest_json"], str)
                or type(data["journal_required"]) is not bool
                or len(data["manifest_json"].encode("utf-8")) > MAX_JSON_BYTES):
            raise FileWireError()
        if data["manifest_json"]:
            _snapshot(data["manifest_json"])
        lease = SnapshotLease(descriptor, _strings(data["body_parameters"], unique=True),
                              directory, root, known_files=names, manifest_json=data["manifest_json"],
                              journal_required=data["journal_required"])
        try:
            _admit_lease(lease)
        except ValueError as error:
            raise FileWireError() from error
        return lease
    return PreparedModel(descriptor, _strings(data["body_parameters"], unique=True), directory, root)


lease_to_wire = _lease_to_wire
lease_from_wire = _lease_from_wire


def _bank_to_wire(value):
    from .bank_assets import BankSelection, bank_selection_from_wire, bank_selection_to_wire
    try:
        selected = value if isinstance(value, BankSelection) else bank_selection_from_wire(value)
        return bank_selection_to_wire(selected)
    except (ValueError, TypeError, AttributeError):
        raise FileWireError("invalid_request") from None


def _bank_from_wire(value):
    from .bank_assets import bank_selection_from_wire
    try:
        return bank_selection_from_wire(_bank_to_wire(value))
    except (ValueError, TypeError, AttributeError):
        raise FileWireError("invalid_request") from None


def _renderer_from_wire(value):
    from .renderer_selection import renderer_selection
    if type(value) is not dict:
        raise FileWireError("invalid_request")
    try:
        return renderer_selection(value)
    except (ValueError, TypeError, OverflowError):
        raise FileWireError("invalid_request") from None


def _request_path(value):
    if not isinstance(value, (str, Path)):
        raise FileWireError("invalid_request")
    return str(_path(str(value)))


def _expression_snapshot_args(values):
    _object(values, {"lease", "parameters", "cache_root", "owned_directory"})
    lease = _lease_from_wire(values["lease"])
    parameters = _strings(values["parameters"], unique=True)
    root, directory = _path(values["cache_root"]), _path(values["owned_directory"])
    from .snapshot import SnapshotLease, SOURCE_BACKUP_NAME, _manifest, snapshot_placeholder
    if (not isinstance(lease, SnapshotLease) or not lease.manifest_json
            or not lease.journal_required or SOURCE_BACKUP_NAME not in lease.known_files
            or lease._cache_root != root or directory.parent != root or lease._directory == directory):
        raise FileWireError("invalid_request")
    _manifest(lease)
    expected = snapshot_placeholder(lease.descriptor, root, directory, source_backup=True)
    if expected.known_files != lease.known_files:
        raise FileWireError("invalid_request")
    return lease, parameters, root, directory


def _request_data(operation, args):
    if type(args) is not tuple:
        raise FileWireError("invalid_request")
    if operation in ("renderer_read", "renderer_save", "renderer_prepare"):
        from .renderer_selection import renderer_selection
        try:
            if operation == "renderer_prepare" and len(args) == 1:
                values = {"selection": renderer_selection(args[0])}
            elif operation == "renderer_read" and len(args) == 1:
                if not isinstance(args[0], (str, Path)):
                    raise ValueError()
                values = {"data_root": str(_path(str(args[0])))}
            elif operation == "renderer_save" and len(args) in (2, 3):
                if not isinstance(args[0], (str, Path)):
                    raise ValueError()
                values = {"data_root": str(_path(str(args[0]))), "selection": renderer_selection(args[1])}
                if len(args) == 3:
                    values["path"] = _request_path(args[2])
            else:
                raise ValueError()
        except (ValueError, TypeError, OverflowError):
            raise FileWireError("invalid_request") from None
    elif operation == "setup_avatar_save" and len(args) in (2, 3):
        if any(not isinstance(value, (str, Path)) for value in args[:2]):
            raise FileWireError("invalid_request")
        values = {"data_root": str(_path(str(args[0]))), "path": str(_path(str(args[1])))}
        if len(args) == 3:
            values["selection"] = _renderer_from_wire(args[2])
    elif operation == "import_admit" and len(args) == 2:
        values = {"data_root": _request_path(args[0]), "path": _request_path(args[1])}
    elif operation == "model_validate" and len(args) == 2:
        values = {"path": _request_path(args[0]), "selection": _renderer_from_wire(args[1])}
    elif operation == "expression_validate" and len(args) == 2:
        values = {"path": _request_path(args[0]), "bank": _bank_to_wire(args[1])}
    elif operation == "expression_stage" and len(args) == 4:
        descriptor, bank, root, directory = args
        values = {"descriptor": descriptor_to_wire(descriptor), "bank": _bank_to_wire(bank),
                  "cache_root": _request_path(root), "owned_directory": _request_path(directory)}
        if _path(values["owned_directory"]).parent != _path(values["cache_root"]):
            raise FileWireError("invalid_request")
    elif operation == "expression_snapshot" and len(args) == 4:
        lease, parameters, root, directory = args
        if type(parameters) not in (tuple, list):
            raise FileWireError("invalid_request")
        values = {"lease": _lease_to_wire(lease), "parameters": list(parameters),
                  "cache_root": _request_path(root), "owned_directory": _request_path(directory)}
        _strings(values["parameters"], unique=True)
        _expression_snapshot_args(values)
    elif operation == "validate" and len(args) == 1:
        if not isinstance(args[0], (str, Path)):
            raise FileWireError("invalid_request")
        values = {"path": str(args[0])}
        _path(values["path"], absolute=False)
    elif operation == "recover" and len(args) == 1:
        if not isinstance(args[0], (str, Path)):
            raise FileWireError("invalid_request")
        values = {"cache_root": str(args[0])}
        _path(values["cache_root"])
    elif operation in ("prepare", "snapshot") and len(args) == 4:
        descriptor, parameters, root, directory = args
        if (type(parameters) not in (tuple, list) or not isinstance(root, (str, Path))
                or (directory is not None and not isinstance(directory, (str, Path)))):
            raise FileWireError("invalid_request")
        values = {"descriptor": descriptor_to_wire(descriptor), "parameters": list(parameters),
            "cache_root": str(root), "owned_directory": str(directory) if directory is not None else None}
        _strings(values["parameters"], unique=True)
        cache = _path(values["cache_root"])
        if operation == "snapshot" and directory is None:
            raise FileWireError("invalid_request")
        if directory is not None and _path(values["owned_directory"]).parent != cache:
            raise FileWireError("invalid_request")
    elif operation in ("cleanup", "cleanup_snapshot") and len(args) == 1:
        values = {"lease": _lease_to_wire(args[0])}
        if (operation == "cleanup_snapshot") != (set(values["lease"]) == SNAPSHOT_FIELDS):
            raise FileWireError("invalid_request")
    else:
        raise FileWireError("invalid_request")
    return {"version": 1, "operation": operation, "args": values}


def _decode_request(payload, operation):
    data = _object(_json(payload), {"version", "operation", "args"})
    if type(data["version"]) is not int or data["version"] != 1 or data["operation"] != operation:
        raise FileWireError("invalid_request")
    values = data["args"]
    if operation in ("renderer_read", "renderer_save", "renderer_prepare"):
        from .renderer_selection import renderer_selection
        try:
            if operation == "renderer_prepare":
                _object(values, {"selection"})
                if type(values["selection"]) is not dict:
                    raise ValueError()
                return (renderer_selection(values["selection"]),)
            if operation == "renderer_read":
                _object(values, {"data_root"})
                return (_path(values["data_root"]),)
            _object(values, {"data_root", "selection", "path"} if type(values) is dict
                    and "path" in values else {"data_root", "selection"})
            if type(values["selection"]) is not dict:
                raise ValueError()
            args = (_path(values["data_root"]), renderer_selection(values["selection"]))
            return (*args, _path(values["path"])) if "path" in values else args
        except (ValueError, TypeError, OverflowError):
            raise FileWireError("invalid_request") from None
    if operation == "setup_avatar_save":
        _object(values, {"data_root", "path", "selection"} if type(values) is dict
                and "selection" in values else {"data_root", "path"})
        args = (_path(values["data_root"]), _path(values["path"]))
        if "selection" not in values:
            return args
        return (*args, _renderer_from_wire(values["selection"]))
    if operation == "import_admit":
        _object(values, {"data_root", "path"})
        return _path(values["data_root"]), _path(values["path"])
    if operation == "model_validate":
        _object(values, {"path", "selection"})
        return _path(values["path"]), _renderer_from_wire(values["selection"])
    if operation == "expression_validate":
        _object(values, {"path", "bank"})
        return _path(values["path"]), _bank_from_wire(values["bank"])
    if operation == "expression_stage":
        _object(values, {"descriptor", "bank", "cache_root", "owned_directory"})
        descriptor = descriptor_from_wire(values["descriptor"])
        bank = _bank_from_wire(values["bank"])
        root, directory = _path(values["cache_root"]), _path(values["owned_directory"])
        if directory.parent != root:
            raise FileWireError("invalid_request")
        from .snapshot import snapshot_placeholder
        snapshot_placeholder(descriptor, root, directory, bank_selection=bank)
        return descriptor, bank, root, directory
    if operation == "expression_snapshot":
        return _expression_snapshot_args(values)
    if operation == "validate":
        _object(values, {"path"})
        return (_path(values["path"], absolute=False),)
    if operation == "recover":
        _object(values, {"cache_root"})
        return (_path(values["cache_root"]),)
    if operation in ("prepare", "snapshot"):
        _object(values, {"descriptor", "parameters", "cache_root", "owned_directory"})
        descriptor = descriptor_from_wire(values["descriptor"])
        parameters = _strings(values["parameters"], unique=True)
        root = _path(values["cache_root"])
        directory = None if values["owned_directory"] is None else _path(values["owned_directory"])
        if operation == "snapshot" and directory is None:
            raise FileWireError("invalid_request")
        if directory is not None and directory.parent != root:
            raise FileWireError("invalid_request")
        return descriptor, parameters, root, directory
    if operation in ("cleanup", "cleanup_snapshot"):
        _object(values, {"lease"})
        if (operation == "cleanup_snapshot") != (type(values["lease"]) is dict
                                                 and set(values["lease"]) == SNAPSHOT_FIELDS):
            raise FileWireError("invalid_request")
        return (_lease_from_wire(values["lease"]),)
    raise FileWireError("invalid_request")


def _encode(data):
    try:
        payload = json.dumps(data, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
    except (ValueError, TypeError, UnicodeError, RecursionError) as error:
        raise FileWireError() from error
    if not 1 <= len(payload) <= MAX_FRAME_BYTES:
        raise FileWireError()
    return payload


def _response_data(operation, result):
    value = None
    if result.valid:
        if operation in ("renderer_read", "renderer_save", "renderer_prepare"):
            from .renderer_selection import renderer_selection
            try:
                if type(result.value) is not dict:
                    raise ValueError()
                value = renderer_selection(result.value)
                if value.get("bank_directory") is not None and value.get("bank") is None:
                    raise ValueError()
            except (ValueError, TypeError, OverflowError):
                raise FileWireError() from None
        elif operation in ("validate", "setup_avatar_save", "model_validate", "expression_validate"):
            value = descriptor_to_wire(result.value)
        elif operation in ("prepare", "snapshot", "expression_stage", "expression_snapshot"):
            value = _lease_to_wire(result.value)
        elif operation == "recover":
            from dataclasses import asdict
            value = asdict(result.value)
            _recovery_from_wire(value)
        elif operation in ("cleanup", "cleanup_snapshot", "import_admit") and result.value is True:
            value = True
        else:
            raise FileWireError()
    return {"version": 1, "operation": operation, "valid": result.valid,
            "code": result.code, "value": value}


def _decode_result(payload, operation, args):
    data = _object(_json(payload), {"version", "operation", "valid", "code", "value"})
    if (type(data["version"]) is not int or data["version"] != 1
            or data["operation"] != operation or type(data["valid"]) is not bool
            or not isinstance(data["code"], str) or data["code"] not in CODES
            or data["valid"] != (data["code"] == "ok")):
        raise FileWireError()
    if not data["valid"]:
        if data["value"] is not None:
            raise FileWireError()
        return AvatarFileResult(False, data["code"])
    if operation in ("renderer_read", "renderer_save", "renderer_prepare"):
        from .renderer_selection import renderer_selection
        try:
            if type(data["value"]) is not dict:
                raise ValueError()
            value = renderer_selection(data["value"])
            if value.get("bank_directory") is not None and value.get("bank") is None:
                raise ValueError()
            if operation != "renderer_read":
                expected = renderer_selection(args[0] if operation == "renderer_prepare" else args[1])
                if {key: item for key, item in value.items() if key != "bank"} != {key: item for key, item in expected.items() if key != "bank"}:
                    raise ValueError()
                if expected.get("bank") is not None and expected["bank"] != value.get("bank"):
                    raise ValueError()
        except (ValueError, TypeError, OverflowError):
            raise FileWireError() from None
    elif operation in ("validate", "setup_avatar_save", "model_validate", "expression_validate"):
        value = descriptor_from_wire(data["value"])
        selected = args[1] if operation == "setup_avatar_save" else args[0]
        if operation != "validate" and value.path != _path(str(selected)):
            raise FileWireError()
        if operation == "expression_validate":
            from .bank_import import expression_sources
            try:
                expression_sources(value, _bank_from_wire(args[1]))
            except ValueError as error:
                raise FileWireError() from error
        elif operation == "model_validate" or operation == "setup_avatar_save" and len(args) == 3:
            from .renderer_selection import renderer_selection
            selected_renderer = renderer_selection(args[-1])
            if selected_renderer.get("bank") is not None:
                from .bank_import import expression_sources
                try:
                    expression_sources(value, _bank_from_wire(selected_renderer["bank"]))
                except ValueError as error:
                    raise FileWireError() from error
    elif operation == "recover":
        value = _recovery_from_wire(data["value"])
    elif operation == "prepare":
        value = _lease_from_wire(data["value"])
        descriptor, parameters, cache, owned = args
        if value.descriptor.path != descriptor.path or not set(value.body_parameters) <= set(parameters):
            raise FileWireError()
        if value._directory is None:
            if value.descriptor != descriptor or value.body_parameters:
                raise FileWireError()
        else:
            if (value._cache_root != Path(cache)
                    or (owned is not None and value._directory != Path(owned))
                    or value.descriptor.physics_path != value._directory / "prepared.physics3.json"):
                raise FileWireError()
            target = value._directory / "prepared.physics3.json"
            expected = _json(descriptor.model_json)
            references = expected.get("FileReferences")
            if descriptor.physics_path is None or type(references) is not dict:
                raise FileWireError()
            references["Physics"] = target.as_posix()
            if (_json(value.descriptor.model_json) != expected
                    or value.descriptor.references != tuple(
                        target if path == descriptor.physics_path else path
                        for path in descriptor.references)
                    or any(getattr(value.descriptor, name) != getattr(descriptor, name)
                           for name in ("expressions", "motion_groups", "lip_parameters", "physics_outputs"))):
                raise FileWireError()
    elif operation in ("snapshot", "expression_stage", "expression_snapshot"):
        from .physics import prepare_body_physics
        from .snapshot import SnapshotLease, _manifest, snapshot_placeholder
        value = _lease_from_wire(data["value"])
        source = None
        if operation == "expression_stage":
            descriptor, bank, cache, owned = args
            parameters = ()
            expected = snapshot_placeholder(descriptor, Path(cache), Path(owned),
                                            bank_selection=_bank_from_wire(bank))
        elif operation == "expression_snapshot":
            source, parameters, cache, owned = args
            descriptor = source.descriptor
            expected = snapshot_placeholder(descriptor, Path(cache), Path(owned), source_backup=True)
        else:
            descriptor, parameters, cache, owned = args
            expected = snapshot_placeholder(descriptor, Path(cache), Path(owned))
        physics, body = None, ()
        if descriptor.physics_json is not None:
            physics, body = prepare_body_physics(_json(descriptor.physics_json), parameters)
        physics_text = (None if physics is None else json.dumps(
            physics, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
        if (not isinstance(value, SnapshotLease) or not value.manifest_json
                or not value.journal_required
                or value._directory != Path(owned) or value._cache_root != Path(cache)
                or value.known_files != expected.known_files
                or value.descriptor.path != expected.descriptor.path
                or value.descriptor.references != expected.descriptor.references
                or value.descriptor.model_json != expected.descriptor.model_json
                or value.descriptor.physics_path != expected.descriptor.physics_path
                or value.descriptor.physics_json != physics_text
                or value.body_parameters != body
                or any(getattr(value.descriptor, name) != getattr(descriptor, name)
                       for name in ("expressions", "motion_groups", "lip_parameters", "physics_outputs"))):
            raise FileWireError()
        try:
            manifest = _manifest(value)
            if operation == "expression_stage":
                from .bank_import import expression_sources
                approved = expression_sources(descriptor, _bank_from_wire(bank))
                entries = {entry["name"]: entry for entry in manifest}
                for path, record in approved.items():
                    target = expected.descriptor.references[descriptor.references.index(path)]
                    copied = entries[target.name]
                    if copied["size"] != record.size or copied["sha256"] != record.sha256:
                        raise FileWireError()
            if source is not None:
                originals = {entry["name"]: entry for entry in _manifest(source)}
                copied_entries = {entry["name"]: entry for entry in manifest}
                for name, original in originals.items():
                    copied = copied_entries[name]
                    if name == source.descriptor.path.name:
                        content = value.descriptor.model_json.encode("utf-8")
                    elif (source.descriptor.physics_path is not None
                            and name == source.descriptor.physics_path.name):
                        content = physics_text.encode("utf-8")
                    else:
                        if copied != original:
                            raise FileWireError()
                        continue
                    if (copied["size"] != len(content)
                            or copied["sha256"] != hashlib.sha256(content).hexdigest()):
                        raise FileWireError()
        except ValueError as error:
            raise FileWireError() from error
        except StopIteration as error:
            raise FileWireError() from error
    elif operation in ("cleanup", "cleanup_snapshot", "import_admit") and data["value"] is True:
        value = True
    else:
        raise FileWireError()
    return AvatarFileResult(True, "ok", value)


def _recovery_from_wire(value):
    from .recovery import MAX_RECOVERY_RECORDS, RecoveryReport
    value = _object(value, RECOVERY_FIELDS)
    if any(type(count) is not int or not 0 <= count <= 300000 for count in value.values()):
        raise FileWireError()
    if (value["scanned"] > MAX_RECOVERY_RECORDS
            or value["recovered"] + value["live"] > value["scanned"]
            or value["failed"] > value["scanned"] + 1
            or value["removed_files"] > value["recovered"] * (MAX_REFERENCES + 3)):
        raise FileWireError()
    return RecoveryReport(**value)


def _primary_owner():
    """Derive ownership from the actual spawning process, never request JSON."""
    from .recovery import RecoveryError, process_identity
    parent = mp.parent_process()
    if parent is None:
        raise RecoveryError("owner_unknown")
    return process_identity(parent.pid)


def _guard(cancelled, deadline):
    if cancelled is not None and cancelled.is_set():
        raise FileWireError("cancelled")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise FileWireError("timeout")
    return remaining


def _validate_selection_model(path, selection):
    """Child-only explicit recipe admission; no bank or model is discovered."""
    from .character_policy import require_witch_avatar, require_witch_profile
    from .renderer_selection import prepare_renderer_selection, renderer_selection
    require_witch_avatar(path)
    requested = renderer_selection(selection)
    require_witch_profile(requested)
    selected = prepare_renderer_selection(requested)
    if selected.get("bank") is not None:
        from .bank_import import validate_expression_model
        descriptor = validate_expression_model(path, _bank_from_wire(selected["bank"]))
    else:
        descriptor = validate_model(path)
    if descriptor.path != path:
        raise FileWireError("invalid_request")
    return descriptor, selected


def _save_setup_selection(root, descriptor, selection):
    """Publish one recoverable model/renderer choice through the shared store."""
    from amika.setup.progress import _encode_progress
    from .selection_store import save_avatar_settings
    try:
        _encode_progress({'schemaVersion': 1, 'language': 'id', 'avatarPath': str(descriptor.path),
                          'completedSteps': ['avatar']})
    except ValueError:
        raise FileWireError('invalid_request') from None
    return save_avatar_settings(root, str(descriptor.path), selection)


def send_frame(channel, payload, cancelled=None, deadline=None):
    """Incremental timed writes; no unbounded sendall or spawn-input pickle."""
    if not isinstance(payload, bytes) or not 1 <= len(payload) <= MAX_FRAME_BYTES:
        raise FileWireError()
    deadline = deadline if deadline is not None else time.monotonic() + 120.0
    data = memoryview(struct.pack("!I", len(payload)) + payload)
    offset = 0
    while offset < len(data):
        channel.settimeout(min(0.025, _guard(cancelled, deadline)))
        try:
            sent = channel.send(data[offset:offset + 65536])
        except socket.timeout:
            continue
        if sent == 0:
            raise FileWireError()
        offset += sent


def receive_frame(channel, cancelled=None, deadline=None):
    """Read exactly one bounded frame and EOF with timed cancellation checks."""
    deadline = deadline if deadline is not None else time.monotonic() + 120.0
    data, expected = bytearray(), None
    while True:
        channel.settimeout(min(0.025, _guard(cancelled, deadline)))
        try:
            chunk = channel.recv(65536)
        except socket.timeout:
            continue
        if not chunk:
            if expected is None or len(data) != expected + 4:
                raise FileWireError()
            return bytes(data[4:])
        data.extend(chunk)
        if expected is None and len(data) >= 4:
            expected = struct.unpack("!I", data[:4])[0]
            if not 1 <= expected <= MAX_FRAME_BYTES:
                raise FileWireError()
        if expected is not None and len(data) > expected + 4:
            raise FileWireError()


def _run_file_task(channel, operation):
    """Spawn entry; requests/results are JSON and filesystem calls stay here."""
    result = AvatarFileResult(False, "operation_failed")
    try:
        try:
            args = _decode_request(receive_frame(channel), operation)
            if operation in ("renderer_read", "renderer_save", "renderer_prepare"):
                from .renderer_selection import read_renderer_selection, save_renderer_selection, prepare_renderer_selection
                if operation == "renderer_save" and len(args) == 3:
                    _, selected = _validate_selection_model(args[2], args[1])
                    value = save_renderer_selection(args[0], selected)
                else:
                    value = {"renderer_read": read_renderer_selection,
                        "renderer_save": save_renderer_selection,
                        "renderer_prepare": prepare_renderer_selection}[operation](*args)
            elif operation == "setup_avatar_save":
                from .selection_store import read_avatar_settings, save_avatar_settings
                if len(args) == 3:
                    value, selected = _validate_selection_model(args[1], args[2])
                    _save_setup_selection(args[0], value, selected)
                else:
                    snapshot = read_avatar_settings(args[0])
                    value, selected = _validate_selection_model(args[1], snapshot["renderer"])
                    save_avatar_settings(args[0], str(value.path), selected, snapshot["revision"])
            elif operation == "import_admit":
                from .import_store import admit_imported_avatar
                admit_imported_avatar(*args)
                value = True
            elif operation == "model_validate":
                value, _ = _validate_selection_model(*args)
            elif operation == "expression_validate":
                from .bank_import import validate_expression_model
                value = validate_expression_model(*args)
            elif operation == "expression_stage":
                from .snapshot import snapshot
                value = snapshot(args[0], (), args[2], args[3],
                                 bank_selection=args[1], owner=_primary_owner())
            elif operation == "expression_snapshot":
                from .snapshot import snapshot_imported
                value = snapshot_imported(*args, owner=_primary_owner())
            elif operation == "validate":
                value = validate_model(args[0])
            elif operation == "prepare":
                value = prepare_model_physics(args[0], args[1], args[2], owned_directory=args[3])
            elif operation == "snapshot":
                from .snapshot import snapshot
                value = snapshot(args[0], args[1], args[2], args[3], owner=_primary_owner())
            elif operation == "recover":
                from .recovery import recover_snapshots
                value = recover_snapshots(args[0])
            elif operation == "cleanup_snapshot" and args[0].journal_required:
                from .recovery import cleanup_owned_snapshot
                value = cleanup_owned_snapshot(args[0], _primary_owner())
            else:
                value = args[0]._close_local()
            result = (AvatarFileResult(False, "cleanup_failed") if operation in ("cleanup", "cleanup_snapshot") and value is not True
                      else AvatarFileResult(True, "ok", value))
        except FileWireError:
            result = AvatarFileResult(False, "invalid_request")
        except (ValueError, OSError):
            result = AvatarFileResult(False, "cleanup_failed" if operation in ("cleanup", "cleanup_snapshot") else "invalid_model")
        except Exception:
            result = AvatarFileResult(False, "operation_failed")
        try:
            payload = _encode(_response_data(operation, result))
        except (FileWireError, AttributeError, TypeError, UnicodeError):
            payload = _encode(_response_data(operation, AvatarFileResult(False, "operation_failed")))
        send_frame(channel, payload, deadline=time.monotonic() + 1.0)
    except (FileWireError, OSError):
        pass
    finally:
        channel.close()


def _stop_child(process, timeout):
    deadline = time.monotonic() + max(0.0, timeout)
    process.join(timeout=min(0.1, max(0.0, deadline - time.monotonic())))
    # Preserve only an exit observed before we issue terminate/kill. A transport
    # reset from a crashing child must not turn into a generic protocol failure,
    # while teardown of a cancelled/stalled child must not manufacture a crash.
    natural_exitcode = process.exitcode if not process.is_alive() else None
    if process.is_alive():
        process.terminate()
        process.join(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
    if process.is_alive():
        process.kill()
        process.join(timeout=min(0.25, max(0.0, deadline - time.monotonic())))
    return not process.is_alive(), natural_exitcode


class AvatarFileTask:
    """Start/poll/cancel on Qt; bounded waits/close belong to workers or shutdown."""

    def __init__(self, operation, args, *, timeout=10.0, worker_target=_run_file_task):
        if operation not in OPERATIONS:
            raise ValueError("Unsupported avatar filesystem operation")
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0.1 <= timeout <= 120:
            raise ValueError("Avatar file timeout must be between 0.1 and 120 seconds")
        self.operation = operation
        self.cancelled = threading.Event()
        self.deadline = time.monotonic() + timeout
        self._result = None
        self._process = None
        self._child_stopped = False
        self._natural_exitcode = None
        self._channels = []
        self._cleanup_lock = threading.Lock()
        self.thread = threading.Thread(target=self._control, args=(args, worker_target),
                                       name="amika-avatar-file", daemon=False)
        self.thread.start()

    @property
    def result(self):
        result = self._result
        if result is not None and self.cancelled.is_set():
            return AvatarFileResult(False, "cancelled")
        return result

    @property
    def stopped(self):
        return not self.thread.is_alive() and self._process is None and not self._channels

    def poll(self):
        return self.result is not None

    def cancel(self):
        self.cancelled.set()

    def wait(self, timeout=2.0):
        self.thread.join(timeout=max(0.0, timeout))
        return not self.thread.is_alive()

    def _release(self, timeout):
        deadline = time.monotonic() + max(0.0, timeout)
        if not self._cleanup_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            return False
        try:
            if self._process is not None:
                try:
                    if self._process.pid is None:
                        self._child_stopped = True
                    elif not self._child_stopped:
                        self._child_stopped, natural_exitcode = _stop_child(
                            self._process, max(0.0, deadline - time.monotonic()))
                        if natural_exitcode is not None:
                            self._natural_exitcode = natural_exitcode
                    if self._child_stopped:
                        self._process.close()
                        self._process = None
                except Exception:
                    pass
            for channel in tuple(self._channels):
                try:
                    channel.close()
                    self._channels.remove(channel)
                except OSError:
                    pass
            return self._process is None and not self._channels
        finally:
            self._cleanup_lock.release()

    def _control(self, args, worker_target):
        candidate, code = None, "worker_failed"
        try:
            _guard(self.cancelled, self.deadline)
            try:
                request = _encode(_request_data(self.operation, args))
            except (FileWireError, ValueError, TypeError, AttributeError, RecursionError):
                raise FileWireError("invalid_request") from None
            _guard(self.cancelled, self.deadline)
            ensure_process_lifetime()
            receiver, sender = socket.socketpair()
            self._channels.extend((receiver, sender))
            process = mp.get_context("spawn").Process(
                target=worker_target, args=(sender, self.operation),
                name="amika-avatar-file-operation", daemon=True,
            )
            self._process = process
            process.start()
            sender.close()
            self._channels.remove(sender)
            send_frame(receiver, request, self.cancelled, self.deadline)
            receiver.shutdown(socket.SHUT_WR)
            payload = receive_frame(receiver, self.cancelled, self.deadline)
            while process.is_alive():
                _guard(self.cancelled, self.deadline)
                self.cancelled.wait(0.01)
            if process.exitcode != 0:
                raise FileWireError("worker_crash")
            _guard(self.cancelled, self.deadline)
            candidate = _decode_result(payload, self.operation, args)
        except FileWireError as error:
            code = error.code
        except ProcessLifetimeError as error:
            code = error.code
        except Exception:
            code = "worker_failed"
        finally:
            if not self._release(0.6):
                code, candidate = "cleanup_failed", None
            elif (code in ("worker_failed", "worker_protocol")
                    and self._natural_exitcode not in (None, 0)):
                code = "worker_crash"
            if self.cancelled.is_set():
                code, candidate = "cancelled", None
            elif time.monotonic() >= self.deadline:
                code, candidate = "timeout", None
            self._result = candidate or AvatarFileResult(False, code)

    def close(self, timeout=2.0):
        if self._result is None:
            self.cancel()
        deadline = time.monotonic() + max(0.0, timeout)
        self.wait(max(0.0, deadline - time.monotonic()))
        if self.thread.is_alive():
            return False
        return self._release(max(0.0, deadline - time.monotonic())) and self.stopped
