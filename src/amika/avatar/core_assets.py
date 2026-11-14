"""Admit selected private assets for the owned native Core renderer child.

Callers retain ``pin_snapshot`` through Core/GL disposal. Reading and texture
decoding belong to that isolated child before its interactive GUI loop starts.
There is no discovery of user storage, reference assets or animation banks here.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import math
import random
from types import MappingProxyType

from .authored_animation import AuthoredAnimation
from .authored_motion_tracks import AuthoredMotionTracks
from .authored_parameters import resolve_model_capabilities
from .file_worker import _json
from .native_animation import AnimationController
from .native_animation_probe import (
    _motion_entry, _prepare_physics_document, animation_references, read_animation_documents,
)
from .native_expression import parse_expression
from .native_motion import _catalogue, _identifier
from .native_physics import parse_physics


MAX_MOC_BYTES = 64 * 1024 * 1024
MAX_TEXTURE_BYTES = 128 * 1024 * 1024
MAX_TEXTURES = 64
MAX_JSON_DEPTH = 64
MAX_JSON_NODES = 2_000_000
MAX_ANIMATION_CURVES = 8192
MAX_ANIMATION_POINTS = 786432
MAX_ANIMATION_SEGMENTS = 262144
MAX_EXPRESSION_VALUES = 131072


class CoreAssetError(ValueError):
    """Selected assets cannot enter the native renderer safely."""

    def __init__(self, code="invalid_snapshot"):
        self.code = code
        super().__init__(code)


def _frozen_json(value, *, _budget=None, _depth=0):
    budget = [MAX_JSON_NODES] if _budget is None else _budget
    budget[0] -= 1
    if budget[0] < 0 or _depth > MAX_JSON_DEPTH:
        raise CoreAssetError()
    if isinstance(value, Mapping):
        if any(type(key) is not str for key in value):
            raise CoreAssetError()
        return MappingProxyType({key: _frozen_json(item, _budget=budget, _depth=_depth + 1)
            for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen_json(item, _budget=budget, _depth=_depth + 1) for item in value)
    if type(value) in (str, int, float, bool, type(None)):
        if type(value) is float and not math.isfinite(value):
            raise CoreAssetError()
        return value
    raise CoreAssetError()


def _plain(value, *, _budget=None, _depth=0):
    budget = [MAX_JSON_NODES] if _budget is None else _budget
    budget[0] -= 1
    if budget[0] < 0 or _depth > MAX_JSON_DEPTH:
        raise CoreAssetError()
    if isinstance(value, Mapping):
        if any(type(key) is not str for key in value):
            raise CoreAssetError()
        return {key: _plain(item, _budget=budget, _depth=_depth + 1)
            for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item, _budget=budget, _depth=_depth + 1) for item in value]
    if type(value) in (str, int, float, bool, type(None)):
        if type(value) is float and not math.isfinite(value):
            raise CoreAssetError()
        return value
    raise CoreAssetError()


@dataclass(frozen=True)
class CoreAssets:
    metadata: Mapping
    moc: bytes
    textures: tuple
    animation_documents: Mapping


@dataclass(frozen=True)
class CoreAnimation:
    controller: AnimationController
    expression_names: tuple
    expressions: Mapping
    motion_groups: Mapping
    physics_output_ids: tuple
    body_parameters: tuple
    eye_blink_ids: tuple
    lip_sync_ids: tuple
    ignored_expression_parameters: int = 0
    ignored_effect_parameters: int = 0
    virtual_parameter_ids: tuple = ()
    virtual_part_ids: tuple = ()


def _known(lease, name):
    from .snapshot import asset_names
    if type(name) is not str or name not in asset_names(lease):
        raise CoreAssetError()
    return lease._directory / name


def _read(lease, name, maximum):
    from .snapshot import _read_pin
    with _read_pin(_known(lease, name), snapshot_file=True) as source:
        data = source.read(maximum + 1)
    if not data or len(data) > maximum:
        raise CoreAssetError()
    return data


def _texture(data, *, maximum_pixels):
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QImage, QImageReader
    from .native_gl import TexturePixels
    from .snapshot import MAX_IMAGE_DIMENSION, MAX_IMAGE_PIXELS
    QImageReader.setAllocationLimit(256)
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    if not buffer.open(QIODevice.OpenModeFlag.ReadOnly):
        raise CoreAssetError("invalid_texture")
    reader = QImageReader(buffer)
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(False)
    try:
        if bytes(reader.format()) not in (b"png", b"jpeg", b"jpg"):
            raise CoreAssetError("invalid_texture")
        size = reader.size()
        if (not 1 <= size.width() <= MAX_IMAGE_DIMENSION
                or not 1 <= size.height() <= MAX_IMAGE_DIMENSION
                or size.width() * size.height() > min(MAX_IMAGE_PIXELS, maximum_pixels)):
            raise CoreAssetError("invalid_texture")
        image = reader.read()
        if (image.isNull() or image.width() != size.width() or image.height() != size.height()
                or image.sizeInBytes() > 256 * 1024 * 1024):
            raise CoreAssetError("invalid_texture")
        image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        if image.isNull() or image.sizeInBytes() != image.width() * image.height() * 4:
            raise CoreAssetError("invalid_texture")
        return TexturePixels(image.width(), image.height(), bytes(image.constBits()))
    finally:
        buffer.close()


def read_core_assets(lease):
    """Copy bounded pinned bytes; no native model is created or evaluated here."""
    from .snapshot import SnapshotLease, _admit_lease, MAX_TOTAL_TEXTURE_PIXELS
    if not isinstance(lease, SnapshotLease):
        raise CoreAssetError()
    _admit_lease(lease)
    try:
        metadata = _json(lease.descriptor.model_json)
        references = metadata["FileReferences"]
        names = references["Textures"]
        if type(names) is not list or not 1 <= len(names) <= MAX_TEXTURES:
            raise CoreAssetError("invalid_texture")
        moc = _read(lease, references["Moc"], MAX_MOC_BYTES)
        if len(moc) < 4 or moc[:4] != b"MOC3":
            raise CoreAssetError()
        counts = {}
        for name in names:
            _known(lease, name)
            counts[name] = counts.get(name, 0) + 1
        cache, total = {}, 0
        for name, multiplicity in counts.items():
            texture = _texture(_read(lease, name, MAX_TEXTURE_BYTES),
                maximum_pixels=(MAX_TOTAL_TEXTURE_PIXELS - total) // multiplicity)
            total += texture.width * texture.height * multiplicity
            cache[name] = texture
        documents = read_animation_documents(lease, metadata)
        return CoreAssets(_frozen_json(metadata), moc,
            tuple(cache[name] for name in names), _frozen_json(documents))
    except CoreAssetError:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise CoreAssetError() from error


def _effects(metadata, catalogue, *, virtual_parameters=()):
    groups = metadata.get("Groups", [])
    if type(groups) is not list or len(groups) > 32:
        raise CoreAssetError()
    result, seen, ignored = {"EyeBlink": (), "LipSync": ()}, set(), 0
    for group in groups:
        if not isinstance(group, Mapping):
            raise CoreAssetError()
        name = group.get("Name")
        if group.get("Target") != "Parameter":
            continue
        if type(name) is not str:
            raise CoreAssetError()
        if name not in result:
            continue
        if name in seen:
            raise CoreAssetError()
        seen.add(name)
        ids = group.get("Ids")
        if type(ids) is not list or len(ids) > 64:
            raise CoreAssetError()
        ids = tuple(_identifier(identity) for identity in ids)
        if len(set(ids)) != len(ids):
            raise CoreAssetError()
        result[name] = tuple(identity for identity in ids
            if identity in catalogue or identity in virtual_parameters)
        ignored += len(ids) - len(result[name])
    if not any(identity in virtual_parameters for identity in result["EyeBlink"]):
        result["EyeBlink"] = resolve_model_capabilities(catalogue,
            blink_ids=result["EyeBlink"])["blinkIds"]
    return result, ignored


def _virtual_references(metadata, references, documents, catalogue):
    """Gather only explicitly selected IDs; parsers validate complete rows later."""
    from .native_virtual import MAX_VIRTUAL_PARAMETERS, admit_virtual_ids
    names = {}

    def add(name):
        if name not in catalogue:
            if name not in names and len(names) >= MAX_VIRTUAL_PARAMETERS:
                raise CoreAssetError()
            names[name] = None
    for entries in references.get("Motions", {}).values():
        for entry in entries:
            for curve in documents[entry["File"]]["Curves"]:
                if not isinstance(curve, Mapping):
                    raise CoreAssetError()
                if curve.get("Target") in ("Parameter", "PartOpacity"):
                    name = _identifier(curve.get("Id"))
                    add(name)
    for entry in references.get("Expressions", []):
        for value in documents[entry["File"]]["Parameters"]:
            if not isinstance(value, Mapping):
                raise CoreAssetError()
            name = _identifier(value.get("Id"))
            add(name)
    groups = metadata.get("Groups", [])
    if type(groups) is not list or len(groups) > 32:
        raise CoreAssetError()
    for group in groups:
        if not isinstance(group, Mapping):
            raise CoreAssetError()
        if group.get("Target") != "Parameter" or group.get("Name") not in ("EyeBlink", "LipSync"):
            continue
        ids = group.get("Ids")
        if type(ids) is not list or len(ids) > 64:
            raise CoreAssetError()
        for identity in ids:
            name = _identifier(identity)
            add(name)
    try:
        return admit_virtual_ids(tuple(names), known_ids=tuple(catalogue))
    except ValueError as error:
        raise CoreAssetError() from error


def _preflight(references, documents):
    curves = encoded = expressions = 0
    for entries in references.get("Motions", {}).values():
        for entry in entries:
            document = documents[entry["File"]]
            values = document.get("Curves") if isinstance(document, Mapping) else None
            if type(values) is not list:
                raise CoreAssetError()
            curves += len(values)
            if curves > MAX_ANIMATION_CURVES:
                raise CoreAssetError()
            for curve in values:
                segments = curve.get("Segments") if isinstance(curve, Mapping) else None
                if type(segments) is not list:
                    raise CoreAssetError()
                encoded += len(segments)
                if encoded > MAX_ANIMATION_POINTS * 2 + MAX_ANIMATION_SEGMENTS:
                    raise CoreAssetError()
    for entry in references.get("Expressions", []):
        document = documents[entry["File"]]
        values = document.get("Parameters") if isinstance(document, Mapping) else None
        if type(values) is not list:
            raise CoreAssetError()
        expressions += len(values)
        if expressions > MAX_EXPRESSION_VALUES:
            raise CoreAssetError()


def prepare_core_animation(model, metadata, documents, *, preprocessed_body_parameters=(),
                           banks=None, seed=None, virtual_state=False, emit_motion_notifications=False):
    """Admit real model tracks/controllers without synthetic cues or Core updates."""
    if (type(virtual_state) is not bool or type(emit_motion_notifications) is not bool
            or type(preprocessed_body_parameters) is not tuple or seed is not None
            and (type(seed) is not int or not 0 <= seed <= 0xffffffff)):
        raise CoreAssetError()
    metadata = _plain(metadata)
    documents = _plain(documents)
    if not isinstance(metadata, Mapping) or not isinstance(documents, Mapping):
        raise CoreAssetError()
    expected = animation_references(metadata)
    if set(documents) != set(expected):
        raise CoreAssetError()
    references = metadata["FileReferences"]
    _preflight(references, documents)
    catalogue = _catalogue(model.parameter_catalogue)
    if banks is not None:
        from .emotion_banks import EmotionBankController, EmotionBundle
        if isinstance(banks, EmotionBundle):
            banks = EmotionBankController(banks, parameters=catalogue,
                random_source=random.Random(None if seed is None else seed + 4).random)
        elif not isinstance(banks, EmotionBankController) or banks.parameters != catalogue:
            raise CoreAssetError()
    virtual_parameters = (_virtual_references(metadata, references, documents, catalogue)
        if virtual_state else ())
    virtual_parts = ()  # Selected PartOpacity curves retain the reference's parameter behavior.
    effects, ignored_effects = _effects(metadata, catalogue, virtual_parameters=virtual_parameters)
    authored_effects = {name: tuple(identity for identity in ids if identity in catalogue)
        for name, ids in effects.items()}
    authored_effects["EyeBlink"] = resolve_model_capabilities(catalogue,
        blink_ids=authored_effects["EyeBlink"])["blinkIds"]
    options = {"parts": tuple(part.id for part in model.parts),
        "eye_blink_ids": effects["EyeBlink"], "lip_sync_ids": effects["LipSync"]}
    if virtual_state:
        options.update(missing_parameters="virtual", virtual_parameters=virtual_parameters,
                       virtual_parts=virtual_parts)
    motion_groups, expressions, curves, points, segments, expression_values = {}, {}, 0, 0, 0, 0
    for name, entries in references.get("Motions", {}).items():
        name = _identifier(name)
        if name.casefold() in {group.casefold() for group in motion_groups}:
            raise CoreAssetError()
        motions = []
        for entry in entries:
            motion = _motion_entry(documents[entry["File"]], entry, catalogue, options)
            curves += len(motion.curves)
            points += sum(1 + sum(len(segment.points) - 1 for segment in curve.segments)
                for curve in motion.curves)
            segments += sum(len(curve.segments) for curve in motion.curves)
            if (curves > MAX_ANIMATION_CURVES or points > MAX_ANIMATION_POINTS
                    or segments > MAX_ANIMATION_SEGMENTS):
                raise CoreAssetError()
            motions.append(motion)
        motion_groups[name] = tuple(motions)
    for entry in references.get("Expressions", []):
        name = _identifier(entry.get("Name"))
        if name in expressions:
            raise CoreAssetError()
        expression = parse_expression(documents[entry["File"]], catalogue,
            missing_parameters="virtual" if virtual_state else "ignore",
            virtual_parameters=virtual_parameters)
        expression_values += len(expression.values) + len(expression.skipped_parameters)
        if expression_values > MAX_EXPRESSION_VALUES:
            raise CoreAssetError()
        expressions[name] = expression
    physics, body = None, ()
    if references.get("Physics") is not None:
        document, body = _prepare_physics_document(documents[references["Physics"]], catalogue,
            preprocessed_body_parameters)
        physics = parse_physics(document, catalogue)
    elif preprocessed_body_parameters:
        raise CoreAssetError()
    outputs = tuple(dict.fromkeys(output.parameter for setting in (
        () if physics is None else physics.settings) for output in setting.outputs))
    selected = {name.casefold(): motions[0] for name, motions in motion_groups.items() if motions}
    recorded = AuthoredMotionTracks(idle=selected.get("idle"), talking=selected.get("talking"))
    authored = AuthoredAnimation(catalogue, eye_blink_ids=authored_effects["EyeBlink"],
        physics_body_ids=body, physics_output_ids=outputs, banks=banks, seed=seed,
        expression_assets=expressions, recorded_motions=recorded)
    controller_options = {}
    if virtual_state:
        from .native_virtual import MAX_VIRTUAL_PARTS, admit_virtual_ids
        try:
            registered_parameters = admit_virtual_ids(getattr(model, "virtual_parameter_ids", ()),
                known_ids=tuple(catalogue))
            registered_parts = admit_virtual_ids(getattr(model, "virtual_part_ids", ()),
                known_ids=tuple(part.id for part in model.parts), limit=MAX_VIRTUAL_PARTS)
            if virtual_parameters or virtual_parts or registered_parameters or registered_parts:
                register = getattr(model, "register_virtual_ids", None)
                if not callable(register):
                    raise CoreAssetError()
                register(parameter_ids=virtual_parameters, part_ids=virtual_parts)
                registered_parameters = admit_virtual_ids(model.virtual_parameter_ids,
                    known_ids=tuple(catalogue))
                registered_parts = admit_virtual_ids(model.virtual_part_ids,
                    known_ids=tuple(part.id for part in model.parts), limit=MAX_VIRTUAL_PARTS)
            if (not set(virtual_parameters) <= set(registered_parameters)
                    or not set(virtual_parts) <= set(registered_parts)):
                raise CoreAssetError()
            virtual_parameters, virtual_parts = registered_parameters, registered_parts
        except (AttributeError, ValueError) as error:
            raise CoreAssetError() from error
        controller_options.update(virtual_parameters=virtual_parameters, virtual_parts=virtual_parts)
    if emit_motion_notifications:
        controller_options["emit_motion_notifications"] = True
    controller = AnimationController(model, eye_blink_ids=effects["EyeBlink"],
        lip_sync_ids=effects["LipSync"], physics=physics, authored=authored, **controller_options)
    return CoreAnimation(controller, tuple(expressions), MappingProxyType(expressions),
        MappingProxyType(motion_groups), outputs, body, effects["EyeBlink"], effects["LipSync"],
        sum(len(expression.skipped_parameters) for expression in expressions.values()), ignored_effects,
        virtual_parameters, virtual_parts)
