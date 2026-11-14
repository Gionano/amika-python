"""Selected Core asset admission without an SDK, provider or device."""

from copy import deepcopy
from dataclasses import FrozenInstanceError
import json
import struct
from types import SimpleNamespace
import zlib

import pytest

from amika.avatar import core_assets as assets
from amika.avatar import snapshot
from amika.avatar.emotion_banks import BANK_MAPPING, EmotionBankController, parse_emotion_bundle
from amika.avatar.model import validate_model
from amika.avatar.native_motion import ParameterRange
from amika.avatar.native_virtual import VirtualState


class Model:
    def __init__(self):
        self.parameter_catalogue = {name: ParameterRange(-30, 30, 0) for name in (
            "ParamAngleX", "ParamBodyAngleX")}
        self.parameter_catalogue.update({"ParamEyeLOpen": ParameterRange(0, 1, 1),
            "ParamEyeROpen": ParameterRange(0, 1, 1), "ParamMouthOpenY": ParameterRange(0, 1, 0)})
        self.parts = (SimpleNamespace(id="part"),)
        self.values = {name: bounds.default for name, bounds in self.parameter_catalogue.items()}
        self.opacities = {"part": 1}
        self.generation = self.updates = 0

    def parameter_values(self):
        return dict(self.values)

    def part_opacities(self):
        return dict(self.opacities)

    def set_parameter(self, name, value):
        self.values[name] = value
        return True

    def set_part_opacity(self, name, value):
        self.opacities[name] = value
        return True

    def update(self):
        self.generation += 1
        self.updates += 1

    def drawables(self):
        return (self.generation,)


class VirtualModel(Model):
    def __init__(self, *, real_body=True):
        super().__init__()
        if not real_body:
            self.parameter_catalogue.pop("ParamBodyAngleX")
            self.values.pop("ParamBodyAngleX")
        self.virtual = VirtualState(tuple(self.parameter_catalogue), tuple(self.opacities))
        self.registrations = []

    def register_virtual_ids(self, *, parameter_ids=(), part_ids=()):
        self.registrations.append((parameter_ids, part_ids))
        return self.virtual.register_ids(parameter_ids=parameter_ids, part_ids=part_ids)

    @property
    def virtual_parameter_ids(self):
        return self.virtual.parameter_ids

    @property
    def virtual_part_ids(self):
        return self.virtual.part_ids

    def animation_parameter_values(self):
        return dict(self.values) | dict(self.virtual.snapshot().parameters)

    def animation_part_opacities(self):
        return dict(self.opacities) | dict(self.virtual.snapshot().part_opacities)

    def set_animation_frame_values(self, parameters, parts):
        if (set(parameters) != set(self.values) | set(self.virtual_parameter_ids)
                or set(parts) != set(self.opacities) | set(self.virtual_part_ids)):
            return False
        prepared = self.virtual.prepare_frame(
            {name: parameters[name] for name in self.virtual_parameter_ids},
            {name: parts[name] for name in self.virtual_part_ids})
        self.values = {name: parameters[name] for name in self.values}
        self.opacities = {name: parts[name] for name in self.opacities}
        self.virtual.commit_frame(prepared)
        return True


def motion(value=10):
    return {"Version": 3, "FadeInTime": 0, "Meta": {"Duration": 1, "Fps": 30,
        "Loop": False, "CurveCount": 1, "TotalSegmentCount": 1, "TotalPointCount": 2},
        "Curves": [{"Target": "Parameter", "Id": "ParamAngleX", "Segments": [0, value, 0, 1, value]}]}


def physics():
    return {"Version": 3, "Meta": {"PhysicsSettingCount": 1, "TotalInputCount": 1,
        "TotalOutputCount": 1, "VertexCount": 2, "Fps": 30,
        "EffectiveForces": {"Gravity": {"X": 0, "Y": -1}, "Wind": {"X": 0, "Y": 0}}},
        "PhysicsSettings": [{"Id": "body",
        "Input": [{"Source": {"Target": "Parameter", "Id": "ParamAngleX"},
            "Weight": 100, "Type": "Angle", "Reflect": True}],
        "Output": [{"Destination": {"Target": "Parameter", "Id": "ParamBodyAngleX"},
            "Type": "Angle", "VertexIndex": 1, "Scale": 10, "Weight": 100, "Reflect": False}],
        "Vertices": [{"Position": {"X": 0, "Y": 0}, "Mobility": 0, "Delay": 1,
            "Acceleration": 0, "Radius": 0}, {"Position": {"X": 0, "Y": 1}, "Mobility": 0,
            "Delay": 1, "Acceleration": 1, "Radius": 1}],
        "Normalization": {"Position": {"Minimum": -1, "Maximum": 1, "Default": 0},
            "Angle": {"Minimum": -30, "Maximum": 30, "Default": 0}}}]}


def selected():
    metadata = {"Version": 3, "FileReferences": {
        "Moc": "model.moc3", "Textures": ["texture.png"],
        "Motions": {"Idle": [{"File": "idle.motion3.json"}],
                    "Talking": [{"File": "talk.motion3.json"}],
                    "TapBody": [{"File": "tap.motion3.json"}]},
        "Expressions": [{"Name": "happy", "File": "happy.exp3.json"}]}}
    documents = {"idle.motion3.json": motion(3), "talk.motion3.json": motion(6),
        "tap.motion3.json": motion(20), "happy.exp3.json": {"FadeInTime": 0, "Parameters": [
            {"Id": "ParamEyeLOpen", "Value": .5, "Blend": "Overwrite"},
            {"Id": "not-in-this-model", "Value": .2, "Blend": "Add"}]}}
    return metadata, documents


def bank_bundle():
    config = {"version": 1, "banks": {name: {"expressions": [
        {"id": "neutral", "file": "neutral.exp3.json", "weight": 1}], "motions": []}
        for name in set(BANK_MAPPING.values())}}
    config["banks"]["__idle__"] = {"expressions": [], "motions": [
        {"id": "idle", "file": "idle.motion3.json", "weight": 1, "duration": 1}]}
    documents = {"neutral.exp3.json": {"Type": "Live2D Expression", "Parameters": [
        {"Id": "ParamEyeLOpen", "Value": 1, "Blend": "Overwrite"}]},
        "idle.motion3.json": motion(2)}
    return parse_emotion_bundle(config, {"version": 1, "effects": {}}, documents)


def png(width=2, height=2):
    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\x00\x00\xff" * width) * height))
        + chunk(b"IEND", b""))


@pytest.fixture
def lease(tmp_path):
    source = tmp_path / "selected"
    source.mkdir()
    (source / "model.moc3").write_bytes(b"MOC3 owned synthetic fixture")
    (source / "texture.png").write_bytes(png())
    model = source / "model.model3.json"
    model.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "model.moc3", "Textures": ["texture.png", "texture.png"]}}), encoding="utf-8")
    root = tmp_path / "cache"
    value = snapshot.snapshot(validate_model(model), (), root,
        root / ("amika-avatar-" + "a" * 32))
    try:
        with snapshot.pin_snapshot(value):
            yield value
    finally:
        assert value._close_local()


def test_read_selected_assets_is_pinned_bounded_and_immutable_with_duplicate_texture_cache(lease):
    value = assets.read_core_assets(lease)
    assert value.moc == b"MOC3 owned synthetic fixture"
    assert value.textures[0] is value.textures[1]
    assert value.textures[0].rgba == b"\xff\x00\x00\xff" * 4
    assert value.metadata["FileReferences"]["Textures"] == (lease.known_files[1], lease.known_files[1])
    assert value.animation_documents == {}
    with pytest.raises(TypeError):
        value.metadata["FileReferences"]["Textures"] = ()
    with pytest.raises(FrozenInstanceError):
        value.moc = b"other"


def test_decoder_rejects_aggregate_texture_pixels_before_full_read(lease, monkeypatch):
    from PySide6.QtGui import QImageReader
    monkeypatch.setattr(snapshot, "MAX_TOTAL_TEXTURE_PIXELS", 7)
    def forbidden(*args):
        raise AssertionError("Full image decode should not occur after failed aggregate admission")
    monkeypatch.setattr(QImageReader, "read", forbidden)
    with pytest.raises(assets.CoreAssetError, match="invalid_texture"):
        assets.read_core_assets(lease)


def test_moc_read_limit_rejects_before_texture_decoding(lease, monkeypatch):
    monkeypatch.setattr(assets, "MAX_MOC_BYTES", 3)
    monkeypatch.setattr(assets, "_texture", lambda *a, **k: pytest.fail("texture decoding must not occur"))
    with pytest.raises(assets.CoreAssetError):
        assets.read_core_assets(lease)


def test_core_reader_does_not_accept_unowned_descriptor_or_metadata_paths(lease):
    with pytest.raises(assets.CoreAssetError):
        assets.read_core_assets(lease.descriptor)
    assert assets._known(lease, lease.known_files[0]) == lease._directory / lease.known_files[0]
    for name in ("../outside", str(lease._directory / lease.known_files[0]), "manifest.json"):
        with pytest.raises(assets.CoreAssetError):
            assets._known(lease, name)


def test_authenticated_source_backup_remains_unavailable_to_core_asset_reader(lease):
    lease.known_files = (*lease.known_files[:-2], "original-model3.json", *lease.known_files[-2:])
    with pytest.raises(assets.CoreAssetError):
        assets._known(lease, "original-model3.json")
    assert assets._known(lease, lease.known_files[0]) == lease._directory / lease.known_files[0]


def test_prepare_admits_named_real_assets_and_does_not_update_core_or_start_diagnostic_tracks():
    model = Model()
    metadata, documents = selected()
    value = assets.prepare_core_animation(model, metadata, documents, seed=10)
    assert model.updates == 0
    assert value.expression_names == ("happy",)
    assert value.ignored_expression_parameters == 1
    assert len(value.motion_groups["Idle"]) == 1
    recorded = value.controller.authored.recorded_motions
    assert recorded.idle.curves == value.motion_groups["Idle"][0].curves
    assert recorded.talking.curves == value.motion_groups["Talking"][0].curves
    assert value.controller.motions.current_token("idle", 0) is None
    assert value.controller.motions.current_token("action", 0) is None
    assert not value.controller.authored.speech.cues
    assert value.eye_blink_ids == ("ParamEyeLOpen", "ParamEyeROpen")
    documents["idle.motion3.json"]["Curves"].clear()
    assert len(value.motion_groups["Idle"][0].curves) == 1
    with pytest.raises(TypeError):
        value.expressions["other"] = value.expressions["happy"]
    frame = value.controller.evaluate(.1, .1, speaking=True)
    assert frame.generation == model.updates == 1
    assert value.controller.motions.current_token("idle", .1) is not None
    assert value.controller.motions.current_token("action", .1) is not None


def test_opted_in_expression_virtual_state_keeps_actual_catalogue_and_registers_after_validation():
    model = VirtualModel()
    metadata, documents = selected()
    value = assets.prepare_core_animation(model, metadata, documents, virtual_state=True, seed=10)
    assert value.ignored_expression_parameters == 0
    assert value.virtual_parameter_ids == ("not-in-this-model",) and value.virtual_part_ids == ()
    assert model.registrations == [(("not-in-this-model",), ())]
    assert value.expressions["happy"].virtual_parameters == ("not-in-this-model",)
    assert value.expressions["happy"].parameters == model.parameter_catalogue
    assert value.controller.parameters == model.parameter_catalogue
    assert value.controller.authored.catalogue == model.parameter_catalogue
    assert model.updates == 0 and model.virtual.snapshot().parameters["not-in-this-model"] == 0
    value.controller.expressions.start(value.expressions["happy"], 0)
    frame = value.controller.evaluate(0, .1)
    assert frame.parameters["not-in-this-model"] == struct.unpack("<f", struct.pack("<f", .2))[0]
    assert "not-in-this-model" not in model.parameter_catalogue


def test_virtual_selected_motion_effects_and_parameter_part_curves_do_not_infer_body_rig():
    model = VirtualModel(real_body=False)
    metadata, documents = selected()
    documents["idle.motion3.json"]["Curves"][0]["Id"] = "ParamBodyAngleX"
    documents["tap.motion3.json"]["Curves"][0].update(Target="PartOpacity", Id="MissingPartParameter")
    metadata["Groups"] = [{"Target": "Parameter", "Name": "EyeBlink",
        "Ids": ["missing-eye", "ParamEyeROpen"]}, {"Target": "Parameter", "Name": "LipSync",
        "Ids": ["missing-mouth", "ParamMouthOpenY"]}]
    value = assets.prepare_core_animation(model, metadata, documents, virtual_state=True)
    assert value.virtual_parameter_ids == ("ParamBodyAngleX", "MissingPartParameter",
        "not-in-this-model", "missing-eye", "missing-mouth")
    assert value.virtual_part_ids == () and value.ignored_effect_parameters == 0
    assert value.eye_blink_ids == ("missing-eye", "ParamEyeROpen")
    assert value.lip_sync_ids == ("missing-mouth", "ParamMouthOpenY")
    assert value.controller.authored.capabilities["hasBodyRig"] is False
    assert value.controller.authored.capabilities["blinkIds"] == ("ParamEyeROpen",)
    assert "ParamBodyAngleX" not in value.controller.parameters


def test_failed_selected_expression_validation_does_not_register_any_virtual_model_state():
    model = VirtualModel()
    metadata, documents = selected()
    documents["happy.exp3.json"]["Parameters"][-1]["Value"] = float("nan")
    with pytest.raises(ValueError):
        assets.prepare_core_animation(model, metadata, documents, virtual_state=True)
    assert model.registrations == [] and model.virtual_parameter_ids == () and model.updates == 0


def test_virtual_state_never_supplies_invented_physics_target_bounds():
    model = VirtualModel()
    metadata, documents = selected()
    metadata["FileReferences"]["Physics"] = "physics.json"
    documents["physics.json"] = physics()
    documents["physics.json"]["PhysicsSettings"][0]["Input"][0]["Source"]["Id"] = "not-in-this-model"
    with pytest.raises(ValueError, match="absent from Core"):
        assets.prepare_core_animation(model, metadata, documents, virtual_state=True)
    assert model.registrations == [] and model.virtual_parameter_ids == ()


def test_virtual_id_limit_rejects_before_model_registry_or_controller_creation(monkeypatch):
    from amika.avatar import native_virtual
    monkeypatch.setattr(native_virtual, "MAX_VIRTUAL_PARAMETERS", 1)
    model = VirtualModel()
    metadata, documents = selected()
    documents["happy.exp3.json"]["Parameters"] = [
        {"Id": name, "Value": .5, "Blend": "Overwrite"} for name in ("missing-one", "missing-two")]
    with pytest.raises(assets.CoreAssetError):
        assets.prepare_core_animation(model, metadata, documents, virtual_state=True)
    assert model.registrations == [] and model.virtual_parameter_ids == ()


@pytest.mark.parametrize("field,value", [("virtual_state", 1), ("virtual_state", "yes"),
    ("emit_motion_notifications", 1), ("emit_motion_notifications", None)])
def test_virtual_and_notification_modes_require_explicit_boolean_flags(field, value):
    model = VirtualModel()
    metadata, documents = selected()
    with pytest.raises(assets.CoreAssetError):
        assets.prepare_core_animation(model, metadata, documents, **{field: value})
    assert model.registrations == []


def test_virtual_prepare_requires_owned_model_api_without_amending_other_model_objects():
    metadata, documents = selected()
    with pytest.raises(assets.CoreAssetError):
        assets.prepare_core_animation(Model(), metadata, documents, virtual_state=True)


def test_empty_virtual_namespace_uses_real_only_model_without_registration_api():
    model = Model()
    value = assets.prepare_core_animation(model, {"FileReferences": {}}, {}, virtual_state=True)
    assert value.virtual_parameter_ids == value.virtual_part_ids == ()
    assert value.controller.parameters == model.parameter_catalogue
    frame = value.controller.evaluate(.1, .1)
    assert set(frame.parameters) == set(model.parameter_catalogue) and model.updates == 1


def test_empty_virtual_namespace_does_not_call_available_registrar():
    model = VirtualModel()
    value = assets.prepare_core_animation(model, {"FileReferences": {}}, {}, virtual_state=True)
    assert model.registrations == []
    assert value.virtual_parameter_ids == value.virtual_part_ids == ()


@pytest.mark.parametrize("field", ["virtual_parameter_ids", "virtual_part_ids"])
def test_existing_virtual_namespace_requires_model_registration_and_combined_api(field):
    model = Model()
    setattr(model, field, ("previously-registered",))
    with pytest.raises(assets.CoreAssetError):
        assets.prepare_core_animation(model, {"FileReferences": {}}, {}, virtual_state=True)


def test_selected_motion_notifications_are_explicit_and_do_not_evaluate_model_at_preparation():
    model = Model()
    metadata, documents = selected()
    value = assets.prepare_core_animation(model, metadata, documents, emit_motion_notifications=True)
    assert value.controller._emit_motion_notifications is True
    assert model.updates == 0


def test_non_idle_non_talking_group_is_not_used_as_arbitrary_talking_fallback():
    metadata, documents = selected()
    del metadata["FileReferences"]["Motions"]["Talking"]
    del documents["talk.motion3.json"]
    model = Model()
    value = assets.prepare_core_animation(model, metadata, documents, seed=1)
    assert value.controller.authored.recorded_motions.talking is None
    value.controller.evaluate(.1, .1, speaking=True)
    assert value.controller.motions.current_token("idle", .1) is not None
    assert value.controller.motions.current_token("action", .1) is None


def test_missing_model_motion_assets_use_authored_idle_without_synthetic_tracks():
    model = Model()
    value = assets.prepare_core_animation(model, {"FileReferences": {}}, {}, seed=1)
    assert not value.controller.authored.model_idle_available
    assert not value.motion_groups
    value.controller.evaluate(.1, .1)
    assert value.controller.motions.current_token("idle", .1) is None
    assert value.controller.motions.current_token("action", .1) is None
    assert model.updates == 1


def test_admitted_bank_bundle_gets_model_bound_controller_without_advancing_any_clock():
    model = Model()
    bundle = bank_bundle()
    value = assets.prepare_core_animation(model, {"FileReferences": {}}, {}, banks=bundle, seed=12)
    banks = value.controller.authored.banks
    assert isinstance(banks, EmotionBankController)
    assert banks.bundle is bundle
    assert banks.parameters == model.parameter_catalogue
    assert banks.clock == 0
    assert banks.last_audio_time is None
    assert not banks.cues
    assert not banks.enabled_snapshot
    assert model.updates == 0
    assert any(clip.name == "idle" for clip in value.controller.authored.idle.bank)
    assert banks.queue({"speechId": "owned", "segmentId": 1, "stage": "surface", "partId": 0,
        "startAt": 0, "endAt": 1, "emotion": "senang"})
    value.controller.evaluate(.1, .1)
    assert model.updates == 1
    assert banks.enabled_snapshot
    assert banks.active_cue["speechId"] == "owned"


def test_bank_bundle_seed_is_independent_and_existing_bound_controller_is_retained():
    bundle = bank_bundle()
    first = assets.prepare_core_animation(Model(), {"FileReferences": {}}, {}, banks=bundle, seed=3)
    second = assets.prepare_core_animation(Model(), {"FileReferences": {}}, {}, banks=bundle, seed=3)
    first_banks = first.controller.authored.banks
    second_banks = second.controller.authored.banks
    first.controller.authored.speech.random_source()
    assert first_banks.random_source() == second_banks.random_source()
    value = assets.prepare_core_animation(Model(), {"FileReferences": {}}, {}, banks=first_banks)
    assert value.controller.authored.banks is first_banks
    for invalid in (object(), EmotionBankController(bundle)):
        with pytest.raises(assets.CoreAssetError):
            assets.prepare_core_animation(Model(), {"FileReferences": {}}, {}, banks=invalid)


def test_null_optional_physics_is_absent_and_invalid_effect_name_has_admission_error():
    value = assets.prepare_core_animation(Model(), {"FileReferences": {"Physics": None}}, {})
    assert value.controller.physics is None
    assert not value.body_parameters
    with pytest.raises(assets.CoreAssetError):
        assets.prepare_core_animation(Model(), {"FileReferences": {}, "Groups": [
            {"Target": "Parameter", "Name": []}]}, {})


def test_declared_effect_ids_filter_missing_controls_and_report_them():
    metadata, documents = selected()
    metadata["Groups"] = [{"Target": "Parameter", "Name": "EyeBlink",
        "Ids": ["not-present", "ParamEyeROpen"]}, {"Target": "Parameter", "Name": "LipSync",
        "Ids": ["missing-mouth", "ParamMouthOpenY"]}]
    value = assets.prepare_core_animation(Model(), metadata, documents)
    assert value.eye_blink_ids == ("ParamEyeROpen",)
    assert value.lip_sync_ids == ("ParamMouthOpenY",)
    assert value.ignored_effect_parameters == 2


def test_physics_torso_weighting_occurs_once_without_mutating_selected_documents():
    metadata, documents = selected()
    metadata["FileReferences"]["Physics"] = "physics.json"
    documents["physics.json"] = physics()
    original = deepcopy(documents)
    first = assets.prepare_core_animation(Model(), metadata, documents)
    assert first.body_parameters == ("ParamBodyAngleX",)
    assert first.physics_output_ids == ("ParamBodyAngleX",)
    assert first.controller.physics.definition.settings[0].outputs[0].weight == 35
    assert documents == original
    documents["physics.json"]["PhysicsSettings"][0]["Output"][0]["Weight"] = 35
    second = assets.prepare_core_animation(Model(), metadata, documents,
        preprocessed_body_parameters=first.body_parameters)
    assert second.controller.physics.definition.settings[0].outputs[0].weight == 35
    assert second.controller.physics.step_count == 0  # Stabilization/evaluation is opt-in.
    with pytest.raises(ValueError):
        assets.prepare_core_animation(Model(), metadata, documents,
            preprocessed_body_parameters=("other",))


@pytest.mark.parametrize("change", ["missing", "extra", "expression-name", "duplicate-expression",
    "duplicate-group", "bad-effects", "duplicate-effects", "foreign-body"])
def test_bad_selected_asset_catalogues_reject_before_native_mutation(change):
    metadata, documents = selected()
    options = {}
    if change == "missing":
        documents.pop("idle.motion3.json")
    elif change == "extra":
        documents["extra"] = {}
    elif change == "expression-name":
        metadata["FileReferences"]["Expressions"][0]["Name"] = ""
    elif change == "duplicate-expression":
        metadata["FileReferences"]["Expressions"] *= 2
    elif change == "duplicate-group":
        metadata["FileReferences"]["Motions"]["idle"] = [{"File": "idle.motion3.json"}]
    elif change == "bad-effects":
        metadata["Groups"] = [{"Target": "Parameter", "Name": "EyeBlink", "Ids": [True]}]
    elif change == "duplicate-effects":
        metadata["Groups"] = [{"Target": "Parameter", "Name": "EyeBlink", "Ids": []}] * 2
    else:
        options["preprocessed_body_parameters"] = ("foreign",)
    model = Model()
    with pytest.raises(ValueError):
        assets.prepare_core_animation(model, metadata, documents, **options)
    assert model.updates == 0


@pytest.mark.parametrize("kind", ["curves", "encoded", "expressions"])
def test_aggregate_admission_is_checked_before_curve_or_expression_compilation(monkeypatch, kind):
    metadata, documents = selected()
    monkeypatch.setattr(assets, "_motion_entry", lambda *a: pytest.fail("must preflight before compilation"))
    if kind == "curves":
        monkeypatch.setattr(assets, "MAX_ANIMATION_CURVES", 0)
    elif kind == "encoded":
        monkeypatch.setattr(assets, "MAX_ANIMATION_POINTS", 0)
        monkeypatch.setattr(assets, "MAX_ANIMATION_SEGMENTS", 0)
    else:
        monkeypatch.setattr(assets, "MAX_EXPRESSION_VALUES", 0)
    with pytest.raises(assets.CoreAssetError):
        assets.prepare_core_animation(Model(), metadata, documents)


@pytest.mark.parametrize("value", [{"extra": float("nan")}, {1: "non-json-key"}, {"extra": object()}])
def test_owned_json_copy_rejects_non_json_or_nonfinite_values(value):
    for function in (assets._plain, assets._frozen_json):
        with pytest.raises(assets.CoreAssetError):
            function(value)


def test_owned_json_copy_has_explicit_depth_and_node_budgets(monkeypatch):
    monkeypatch.setattr(assets, "MAX_JSON_NODES", 2)
    for function in (assets._plain, assets._frozen_json):
        with pytest.raises(assets.CoreAssetError):
            function([1, 2])
    monkeypatch.setattr(assets, "MAX_JSON_NODES", 100)
    monkeypatch.setattr(assets, "MAX_JSON_DEPTH", 2)
    for function in (assets._plain, assets._frozen_json):
        with pytest.raises(assets.CoreAssetError):
            function([[[0]]])
