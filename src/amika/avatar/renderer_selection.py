"""Explicit renderer preferences; filesystem work belongs to owned workers."""

from collections.abc import Mapping
import json
from pathlib import Path
import re

MAX_PREFERENCES = 256 * 1024


def _path(value):
    if type(value) is not str or not value or "\0" in value:
        raise ValueError("Invalid renderer selection path.")
    try:
        if len(value.encode("utf-8")) > 32768:
            raise ValueError("Invalid renderer selection path.")
    except UnicodeError:
        raise ValueError("Invalid renderer selection path.") from None
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Renderer selection requires absolute paths.")
    return str(path)


def compatibility_selection(mode="legacy"):
    """Map the automatic or CPU-only compatibility choice to its saved form."""
    if mode == "legacy":
        return {"backend": "legacy"}
    if mode == "software":
        return {"backend": "legacy", "graphics": "software"}
    raise ValueError("Unknown compatibility graphics mode.")


def renderer_selection(value=None):
    """Pure exact DTO admission; imports never search for native assets."""
    if value is None:
        return compatibility_selection()
    if not isinstance(value, Mapping):
        raise ValueError("Renderer selection must be an object.")
    if value.get("backend") == "legacy":
        selected = compatibility_selection(value.get("graphics", "legacy"))
        if selected.keys() != value.keys():
            raise ValueError("Invalid compatibility renderer selection fields.")
        return selected
    fields = {"backend", "core_dll", "core_sha256", "shader_dir", "bank_directory", "bank", "framing"}
    if set(value) != fields or value["backend"] != "native-core":
        raise ValueError("Invalid renderer selection fields.")
    digest = value["core_sha256"]
    if type(digest) is not str or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
        raise ValueError("A reviewed Core SHA256 is required.")
    framing = value["framing"]
    if (not isinstance(framing, Mapping) or set(framing) != {"profile", "show_wings", "body_mode"}
            or framing["profile"] not in ("standard", "witch")
            or type(framing["show_wings"]) is not bool or framing["body_mode"] not in ("full", "half")):
        raise ValueError("Invalid native avatar controls.")
    bank_dir = None if value["bank_directory"] is None else _path(value["bank_directory"])
    bank = value["bank"]
    if bank is not None:
        if not isinstance(bank, Mapping):
            raise ValueError("Bank selection must be an object.")
        from .bank_assets import bank_selection_from_wire, bank_selection_to_wire
        selected = bank_selection_from_wire(dict(bank))
        if str(selected.directory) != bank_dir:
            raise ValueError("Bank selection disagrees with its explicit directory.")
        bank = bank_selection_to_wire(selected)
    return {"backend": "native-core", "core_dll": _path(value["core_dll"]),
        "core_sha256": digest, "shader_dir": _path(value["shader_dir"]),
        "bank_directory": bank_dir, "bank": bank, "framing": dict(framing)}


def prepare_renderer_selection(value):
    """Worker-only explicit file/hash admission, before starting Native Core."""
    selected = renderer_selection(value)
    if selected["backend"] == "legacy":
        return selected
    from .native_core import REQUIRED_EXPORTS
    from .native_core_admission import pin_admitted_core
    from .native_shaders import pin_shaders
    with pin_admitted_core(Path(selected["core_dll"]), selected["core_sha256"], REQUIRED_EXPORTS):
        with pin_shaders(Path(selected["shader_dir"])):
            pass
    if selected["bank_directory"] is not None:
        from .bank_assets import prepare_bank_selection, bank_selection_from_wire, bank_selection_to_wire, pin_bank_assets
        bank = (prepare_bank_selection(Path(selected["bank_directory"])) if selected["bank"] is None
            else bank_selection_from_wire(selected["bank"]))
        with pin_bank_assets(bank):
            pass
        selected["bank"] = bank_selection_to_wire(bank)
    return selected


def _preference_path(root):
    from amika.core.paths import AppPaths
    root = Path(_path(str(root)))
    return AppPaths(root).child("avatar-renderer.json")


def read_renderer_selection(root):
    """Worker-only read of the explicitly selected application data directory."""
    from .selection_store import read_renderer_preferences
    return read_renderer_preferences(root)


def _decode_renderer(raw):
    """Decode saved preferences without reading or acquiring another lock."""
    if raw is None:
        return renderer_selection()
    try:
        document = json.loads(raw, object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (type(document) is not dict or set(document) != {"version", "selection"}
                or type(document["version"]) is not int or document["version"] != 1
                or type(document["selection"]) is not dict):
            raise ValueError()
        selected = renderer_selection(document["selection"])
        if selected.get("bank_directory") is not None and selected.get("bank") is None:
            raise ValueError()
        return selected
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ValueError("Renderer preferences are invalid; preserve them and select explicitly.") from None


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate renderer preference fields.")
        result[key] = value
    return result


def save_renderer_selection(root, value):
    """Worker-only validated, atomic save; bank bytes and credentials are excluded."""
    selected = prepare_renderer_selection(value)
    data = _encode_renderer(selected)
    from .selection_store import write_renderer_preferences
    return write_renderer_preferences(root, selected, data)


def _encode_renderer(selected):
    data = json.dumps({"version": 1, "selection": selected}, allow_nan=False,
        separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_PREFERENCES:
        raise ValueError("Renderer preferences exceed their limit.")
    _decode_renderer(data)
    return data
