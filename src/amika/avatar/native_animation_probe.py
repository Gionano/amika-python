"""Admit selected snapshot animation assets for the owned GL diagnostic.

No banks outside the selected model are discovered or imported. A model without
motion assets uses explicitly reported synthetic tracks for component checks.
"""

from collections.abc import Mapping
from dataclasses import replace
import math
from types import MappingProxyType

from .file_worker import FileWireError, _json
from .native_animation import AnimationController
from .native_core_probe import _linear_motion, _pose_parameter
from .native_expression import parse_expression
from .native_motion import parse_motion
from .native_physics import parse_physics


MAX_ANIMATION_FILES = 64
MAX_ANIMATION_BYTES = 8 * 1024 * 1024
MAX_TOTAL_ANIMATION_BYTES = 32 * 1024 * 1024


def _motion_entry(document, entry, catalogue, options):
    motion = parse_motion(document, catalogue, **options)
    overrides = {}
    for key, field in (("FadeInTime", "fade_in"), ("FadeOutTime", "fade_out")):
        if key not in entry:
            continue
        value = entry[key]
        if type(value) not in (int, float) or abs(value) > 3600 or not math.isfinite(value):
            raise FileWireError("invalid_model")
        if value >= 0:
            overrides[field] = value
    return replace(motion, **overrides) if overrides else motion


def _prepare_physics_document(document, catalogue, preprocessed=()):
    from .physics import prepare_body_physics
    prepared, body_ids = prepare_body_physics(document, catalogue)
    if preprocessed:
        if type(preprocessed) is not tuple or preprocessed != body_ids:
            raise FileWireError("invalid_model")
        return document, body_ids
    return prepared, body_ids


def animation_references(metadata):
    """Read only animation references already admitted with the model snapshot."""
    if not isinstance(metadata, Mapping) or not isinstance(metadata.get("FileReferences"), Mapping):
        raise FileWireError("invalid_model")
    references = metadata["FileReferences"]
    names = []
    if references.get("Physics") is not None:
        names.append(references["Physics"])
    expressions = references.get("Expressions", [])
    motions = references.get("Motions", {})
    if type(expressions) is not list or not isinstance(motions, Mapping):
        raise FileWireError("invalid_model")
    for entry in expressions:
        if not isinstance(entry, Mapping):
            raise FileWireError("invalid_model")
        names.append(entry.get("File"))
    for entries in motions.values():
        if type(entries) is not list:
            raise FileWireError("invalid_model")
        for entry in entries:
            if not isinstance(entry, Mapping):
                raise FileWireError("invalid_model")
            names.append(entry.get("File"))
    if len(names) > MAX_ANIMATION_FILES or any(type(name) is not str for name in names):
        raise FileWireError("invalid_model")
    return tuple(dict.fromkeys(names))


def read_animation_documents(lease, metadata):
    """The caller retains the complete snapshot pins through Core disposal."""
    from .snapshot import _read_pin, asset_names
    documents = {}
    total = 0
    for name in animation_references(metadata):
        if name not in asset_names(lease):
            raise FileWireError("invalid_model")
        with _read_pin(lease._directory / name, snapshot_file=True) as source:
            data = source.read(MAX_ANIMATION_BYTES + 1)
        total += len(data)
        if not data or len(data) > MAX_ANIMATION_BYTES or total > MAX_TOTAL_ANIMATION_BYTES:
            raise FileWireError("invalid_model")
        documents[name] = _json(data)
    return MappingProxyType(documents)


def prepare_animation_frames(model, metadata, documents, *, preprocessed_body_parameters=()):
    """Evaluate deterministic timestamps once; Qt repaint uses copied frames."""
    references = metadata["FileReferences"]
    expected = animation_references(metadata)
    if not isinstance(documents, Mapping) or set(documents) != set(expected):
        raise FileWireError("invalid_model")
    groups = metadata.get("Groups", [])
    if type(groups) is not list or len(groups) > 32:
        raise FileWireError("invalid_model")
    effects = {"EyeBlink": (), "LipSync": ()}
    for group in groups:
        if not isinstance(group, Mapping):
            raise FileWireError("invalid_model")
        if group.get("Target") == "Parameter" and group.get("Name") in effects:
            ids = group.get("Ids")
            if type(ids) is not list:
                raise FileWireError("invalid_model")
            effects[group["Name"]] = tuple(ids)
    options = {"parts": tuple(part.id for part in model.parts),
        "eye_blink_ids": effects["EyeBlink"], "lip_sync_ids": effects["LipSync"]}
    catalogue = model.parameter_catalogue
    motion_groups = {name: tuple(_motion_entry(documents[entry["File"]], entry, catalogue, options)
        for entry in entries) for name, entries in references.get("Motions", {}).items()}
    expressions = tuple(parse_expression(documents[entry["File"]], catalogue,
        missing_parameters="ignore") for entry in references.get("Expressions", []))
    physics, body_ids = None, ()
    if "Physics" in references:
        # This diagnostic stages before Core catalogue discovery. Apply the
        # existing reference transform in owned memory once that catalogue is
        # available; selected source/snapshot bytes remain unchanged.
        physics_document, body_ids = _prepare_physics_document(
            documents[references["Physics"]], catalogue, preprocessed_body_parameters)
        physics = parse_physics(physics_document, catalogue)
    controller = AnimationController(model, eye_blink_ids=effects["EyeBlink"],
        lip_sync_ids=effects["LipSync"], physics=physics)
    from .authored_animation import AuthoredAnimation
    authored = AuthoredAnimation(controller.parameters, eye_blink_ids=effects["EyeBlink"],
        physics_body_ids=body_ids, physics_output_ids=tuple(dict.fromkeys(
            output.parameter for setting in (() if physics is None else physics.settings)
            for output in setting.outputs)), seed=721,
        model_idle_available=any(name.casefold() == "idle" and motions
            for name, motions in motion_groups.items()),
        expression_assets={entry["Name"]: expression for entry, expression in zip(
            references.get("Expressions", []), expressions)})
    controller.authored = authored
    idle = next((motions[0] for name, motions in motion_groups.items()
        if name.casefold() == "idle" and motions), None)
    action = next((motions[0] for name, motions in motion_groups.items()
        if name.casefold() != "idle" and motions), None)
    synthetic = 0
    name, parameter = _pose_parameter(catalogue)
    span = parameter.maximum - parameter.minimum
    if span <= 0:
        raise FileWireError("proof_failed")
    if idle is None:
        idle = parse_motion(_linear_motion(name, parameter.minimum + span * .2,
            parameter.minimum + span * .4), catalogue, **options)
        synthetic += 1
    if action is None:
        action = parse_motion(_linear_motion(name, parameter.minimum + span * .6,
            parameter.minimum + span * .8), catalogue, **options)
        synthetic += 1
    controller.motions.start_idle(idle, 0, loop=True)
    controller.motions.start_action(action, 0)
    if expressions:
        controller.expressions.start(expressions[0], 0)
    # Scripted rhythm is diagnostic input, without decoding, speech output or
    # a device acknowledgment. The playback bridge is verified separately.
    if not authored.speech.queue({"speechId": "native-scripted", "segmentId": "one",
            "emotion": "senang", "startAt": 0, "endAt": 1,
            "rhythm": {"step": .02, "envelope": [.65] * 50,
                "events": [{"time": .1, "kind": "stress", "strength": .8}]}}):
        raise FileWireError("proof_failed")
    samples = []
    changed = set()
    for index in range(61):
        frame = controller.evaluate(index / 60, 0 if index == 0 else 1 / 60,
            mouth_level=.7 * math.sin(index / 60 * math.pi * 3) ** 2)
        if controller.physics is not None:
            changed.update(controller.physics.changed_output_ids)
        if index in (0, 30, 60):
            samples.append(frame)
    return tuple(samples), {"animation_components_verified": True,
        "controller_evaluations": 61,
        "model_motion_count": sum(len(entries) for entries in motion_groups.values()),
        "synthetic_motion_count": synthetic, "model_expression_count": len(expressions),
        "ignored_expression_parameters": sum(len(expression.skipped_parameters)
            for expression in expressions),
        "physics_settings": 0 if physics is None else len(physics.settings),
        "body_physics_parameters": len(body_ids),
        "physics_changed_parameters": len(changed),
        "authored_motion_evaluated": True, "authored_evaluations": authored.evaluations,
        "scripted_speech_cues": 1, "authored_bank_loaded": False,
        "device_playback_coupled": False,
        "blink_parameters": len(authored.capabilities["blinkIds"]),
        "breath_parameters": sum(parameter.parameter_id in catalogue
            for parameter in authored.breath.parameters),
        "mouth_parameter_available": "ParamMouthOpenY" in catalogue}
