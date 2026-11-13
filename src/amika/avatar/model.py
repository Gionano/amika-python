"""Validate model references before passing paths to a native SDK."""

from dataclasses import dataclass, field
import json
from pathlib import Path, PureWindowsPath


class ModelValidationError(ValueError):
    """The selected model is incomplete or references files outside its folder."""


@dataclass(frozen=True)
class ModelDescriptor:
    path: Path
    references: tuple[Path, ...]
    expressions: tuple[str, ...]
    motion_groups: tuple[str, ...]
    lip_parameters: tuple[str, ...]
    physics_outputs: tuple[str, ...]
    model_json: str = field(default="", repr=False)
    physics_json: str | None = field(default=None, repr=False)
    physics_path: Path | None = field(default=None, repr=False)


def _read_json(path: Path) -> dict:
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ModelValidationError("Model metadata exceeds 8 MiB.")
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ModelValidationError("Model metadata is not valid UTF-8 JSON.") from error
    if not isinstance(value, dict):
        raise ModelValidationError("Model metadata must be an object.")
    return value


def validate_model(path: str | Path) -> ModelDescriptor:
    """Read explicitly selected Cubism 3 data; never modify/import its folder."""
    selected = Path(path).resolve(strict=True)
    if not selected.is_file() or not selected.name.endswith(".model3.json"):
        raise ModelValidationError("Choose a Cubism .model3.json file.")
    data = _read_json(selected)
    return _validated_data(selected, data)


def _validated_data(selected, data, *, expression_resolver=None):
    """Build metadata; the separate bank importer owns expression-only admission."""
    # The binding checks this legacy Cubism 2 field before FileReferences.Moc.
    # Reject it so native version detection cannot open an unvalidated path.
    if "model" in data:
        raise ModelValidationError("Legacy model references are not accepted in Cubism 3 metadata.")
    references = data.get("FileReferences")
    if data.get("Version") != 3 or not isinstance(references, dict):
        raise ModelValidationError("Expected Cubism model metadata version 3.")
    if not isinstance(references.get("Moc"), str):
        raise ModelValidationError("Model has no Moc reference.")
    textures = references.get("Textures")
    if not isinstance(textures, list) or not textures:
        raise ModelValidationError("Model has no texture references.")
    names = [(references["Moc"], False), *((name, False) for name in textures)]
    for key in ("Physics", "Pose", "DisplayInfo", "UserData"):
        if references.get(key):
            names.append((references[key], False))
    expressions = references.get("Expressions", [])
    motions = references.get("Motions", {})
    if not isinstance(expressions, list) or not isinstance(motions, dict):
        raise ModelValidationError("Invalid expression or motion catalogue.")
    try:
        names.extend((item["File"], True) for item in expressions)
        for items in motions.values():
            for item in items:
                names.append((item["File"], False))
                if item.get("Sound"):
                    names.append((item["Sound"], False))
        expression_names = tuple(item["Name"] for item in expressions)
    except (KeyError, TypeError, AttributeError) as error:
        raise ModelValidationError("Invalid expression or motion reference.") from error
    resolved = []
    for name, expression in names:
        if not isinstance(name, str) or not name or "\x00" in name or ":" in name:
            raise ModelValidationError("Invalid model asset path.")
        # Reject absolute/drive/UNC references even when checked on another OS.
        windows = PureWindowsPath(name)
        normalized = name.replace("\\", "/")
        if windows.is_absolute() or windows.drive or Path(normalized).is_absolute():
            raise ModelValidationError("Model assets must use relative paths.")
        if expression and expression_resolver is not None:
            resolved.append(expression_resolver(name))
            continue
        asset = (selected.parent / normalized).resolve(strict=True)
        if not asset.is_relative_to(selected.parent) or not asset.is_file():
            raise ModelValidationError("Model asset escapes its selected folder.")
        resolved.append(asset)
    lip_ids = []
    groups = data.get("Groups", [])
    if not isinstance(groups, list):
        raise ModelValidationError("Invalid model parameter groups.")
    for group in groups:
        if not isinstance(group, dict):
            raise ModelValidationError("Invalid model parameter group.")
        if group.get("Target") == "Parameter" and group.get("Name") == "LipSync":
            ids = group.get("Ids", [])
            if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
                raise ModelValidationError("Invalid lip-sync parameter IDs.")
            lip_ids.extend(ids)
    outputs = []
    physics_path = None
    physics_snapshot = None
    if references.get("Physics"):
        physics_path = (selected.parent / references["Physics"].replace("\\", "/")).resolve(strict=True)
        physics = _read_json(physics_path)
        try:
            outputs = [item["Destination"]["Id"]
                       for setting in physics.get("PhysicsSettings", [])
                       for item in setting.get("Output", [])]
        except (TypeError, KeyError, AttributeError) as error:
            raise ModelValidationError("Invalid physics output catalogue.") from error
        try:
            physics_snapshot = json.dumps(physics, ensure_ascii=False, allow_nan=False,
                                          separators=(",", ":"))
        except ValueError as error:
            raise ModelValidationError("Physics metadata contains invalid numeric values.") from error
    try:
        snapshot = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except ValueError as error:
        raise ModelValidationError("Model metadata contains invalid numeric values.") from error
    return ModelDescriptor(selected, tuple(dict.fromkeys(resolved)), expression_names,
                           tuple(motions), tuple(lip_ids), tuple(dict.fromkeys(outputs)), snapshot,
                           physics_snapshot, physics_path)
