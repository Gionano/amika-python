"""Expression-only admission from an explicitly selected, immutable bank manifest.

This source descriptor is staging input only. Native code receives the flat
private snapshot, never this descriptor's external references.
"""

from contextlib import contextmanager
import os
from pathlib import Path, PureWindowsPath
import posixpath
import stat

from .bank_assets import BankSelection, _selection_value, pin_bank_assets
from .model import ModelDescriptor, ModelValidationError, _validated_data
from .physics import _pin_cache
from .snapshot import MAX_JSON_BYTES, _identity, _json_text, _read_json, _read_pin


MAX_EXPRESSIONS = 256
MAX_NAME_BYTES = 256


def _selected_path(value):
    if not isinstance(value, (str, Path)):
        raise ModelValidationError("Invalid explicitly selected model path.")
    selected = Path(value)
    if (not selected.is_absolute() or ".." in selected.parts or "\0" in str(selected)
            or not selected.name.endswith(".model3.json")):
        raise ModelValidationError("Invalid explicitly selected model path.")
    return selected


def _source_path(selected, name):
    if (type(name) is not str or not name or "\0" in name or ":" in name
            or PureWindowsPath(name).drive or PureWindowsPath(name).is_absolute()):
        raise ModelValidationError("Invalid selected expression path.")
    normalized = posixpath.normpath(name.replace("\\", "/"))
    if normalized.startswith("/"):
        raise ModelValidationError("Invalid selected expression path.")
    return Path(os.path.normpath(str(selected.parent / normalized)))


def _expression_sources(selected, data, selection):
    """Pure lexical matching, followed by pinned manifest checks in the worker."""
    selection = _selection_value(selection)
    references = data.get("FileReferences")
    if type(references) is not dict:
        raise ModelValidationError("Invalid expression model metadata.")
    rows = references.get("Expressions", [])
    if type(rows) is not list or len(rows) > MAX_EXPRESSIONS:
        raise ModelValidationError("Expression catalogue exceeds its limit.")
    expected = {selection.directory / item.name: item for item in selection.files
                if item.name.endswith(".exp3.json")}
    names, paths, external = set(), set(), {}
    for row in rows:
        if type(row) is not dict:
            raise ModelValidationError("Invalid selected expression catalogue.")
        name = row.get("Name")
        if (type(name) is not str or not name or "\0" in name
                or len(name.encode("utf-8")) > MAX_NAME_BYTES or name.casefold() in names):
            raise ModelValidationError("Invalid or duplicate selected expression name.")
        names.add(name.casefold())
        source = _source_path(selected, row.get("File"))
        if source in paths:
            raise ModelValidationError("Duplicate selected expression file.")
        paths.add(source)
        if not source.is_relative_to(selected.parent):
            if source not in expected:
                raise ModelValidationError("Expression is outside the explicitly selected bank.")
            external[source] = expected[source]
    return external


def expression_sources(descriptor, selection):
    """Check imported source mappings without I/O; grants no native admission."""
    if not isinstance(descriptor, ModelDescriptor) or type(selection) is not BankSelection:
        raise ModelValidationError("Invalid selected expression import.")
    selected = _selected_path(descriptor.path)
    data = _read_json(descriptor.model_json)
    external = _expression_sources(selected, data, selection)
    if (tuple(row["Name"] for row in data["FileReferences"].get("Expressions", []))
            != descriptor.expressions or not set(external) <= set(descriptor.references)):
        raise ModelValidationError("Expression import catalogue does not match metadata.")
    return external


@contextmanager
def pin_expression_model(descriptor, selection):
    """Keep manifest and exact selected metadata bytes pinned through staging."""
    selected = _selected_path(descriptor.path)
    expression_sources(descriptor, selection)
    with pin_bank_assets(selection), _pin_cache(selected.parent):
        with _read_pin(selected, snapshot_file=True) as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or not 1 <= before.st_size <= MAX_JSON_BYTES:
                raise ModelValidationError("Selected model metadata exceeds its limit.")
            raw = stream.read(MAX_JSON_BYTES + 1)
            if (len(raw) != before.st_size
                    or _identity(before) != _identity(os.fstat(stream.fileno()))):
                raise ModelValidationError("Selected model metadata changed.")
            try:
                data = _read_json(raw.decode("utf-8-sig"))
            except UnicodeError:
                raise ModelValidationError("Invalid selected model metadata encoding.") from None
            if _json_text(data) != descriptor.model_json:
                raise ModelValidationError("Selected model metadata changed.")
            yield raw


def validate_expression_model(path, selection):
    """Admit only declared bank expressions; all other references stay confined."""
    selected = _selected_path(path)
    selection = _selection_value(selection)
    with pin_bank_assets(selection), _pin_cache(selected.parent):
        with _read_pin(selected, snapshot_file=True) as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or not 1 <= before.st_size <= MAX_JSON_BYTES:
                raise ModelValidationError("Selected model metadata exceeds its limit.")
            raw = stream.read(MAX_JSON_BYTES + 1)
            if (len(raw) != before.st_size
                    or _identity(before) != _identity(os.fstat(stream.fileno()))):
                raise ModelValidationError("Selected model metadata changed.")
            try:
                data = _read_json(raw.decode("utf-8-sig"))
            except UnicodeError:
                raise ModelValidationError("Invalid selected model metadata encoding.") from None
            external = _expression_sources(selected, data, selection)

            def resolve_expression(name):
                source = _source_path(selected, name)
                if source in external:
                    return source
                resolved = source.resolve(strict=True)
                if not resolved.is_relative_to(selected.parent) or not resolved.is_file():
                    raise ModelValidationError("Model asset escapes its selected folder.")
                return resolved

            return _validated_data(selected, data, expression_resolver=resolve_expression)
