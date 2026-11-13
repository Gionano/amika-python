import math
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from amika.avatar.binding import BindingUnavailable, CubismModel, Parameter
from amika.avatar.model import ModelDescriptor, validate_model


class FakeNative:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*args):
            self.calls.append((name, *args))
        return call


def fake_model():
    model = CubismModel.__new__(CubismModel)
    model.native = FakeNative()
    model.parameters = {"Angle": Parameter(0, -30.0, 30.0, 0.0)}
    return model


def test_python_pose_is_applied_after_expressions_before_physics_and_core_draw():
    model = fake_model()
    model.advance(0.02, {"Angle": 15.0}, lambda m: m.native.calls.append(("PythonBody",)))
    assert [call[0] for call in model.native.calls] == [
        "LoadParameters", "UpdateMotion", "SaveParameters", "UpdateBlink",
        "UpdateExpression", "UpdateBreath", "SetParamById", "PythonBody",
        "UpdatePhysics", "Draw",
    ]
    assert not any(call[0] == "Update" for call in model.native.calls)


def test_missing_parameters_fall_back_and_limits_are_preserved():
    model = fake_model()
    assert not model.set_parameter("MissingWing", 1.0)
    assert model.set_parameter("Angle", 100.0)
    assert model.native.calls == [("SetParamById", "Angle", 30.0)]


@pytest.mark.parametrize("delta", [-1.0, math.nan, math.inf])
def test_invalid_clock_delta_never_reaches_native_physics(delta):
    model = fake_model()
    with pytest.raises(ValueError):
        model.advance(delta)
    assert not model.native.calls


def test_suspend_resume_delta_is_bounded():
    model = fake_model()
    model.advance(90.0)
    assert ("UpdatePhysics", 0.1) in model.native.calls


def test_nonfinite_parameter_never_reaches_native_model():
    model = fake_model()
    with pytest.raises(ValueError):
        model.set_parameter("Angle", math.nan)
    assert not model.native.calls


def selected_fixture(tmp_path):
    folder = tmp_path / "selected 模型"
    folder.mkdir()
    (folder / "avatar.moc3").write_bytes(b"MOC3fixture")
    (folder / "texture.png").write_bytes(b"texture-fixture")
    data = {"Version": 3, "FileReferences": {"Moc": "avatar.moc3", "Textures": ["texture.png"]},
            "Layout": {"Width": 2},
            "Groups": [{"Target": "Parameter", "Name": "LipSync", "Ids": ["ParamMouthOpenY"]}]}
    source = folder / "avatar.model3.json"
    source.write_text(json.dumps(data), encoding="utf-8-sig")
    return source, data


def test_load_uses_validated_snapshot_and_explicit_unicode_asset_root(tmp_path, monkeypatch):
    source, validated_data = selected_fixture(tmp_path)
    descriptor = validate_model(source)
    # A changed metadata file must not be opened again by native code. Its new
    # path is deliberately outside the selection and was never validated.
    source.write_text(json.dumps({"Version": 3, "FileReferences": {
        "Moc": "../unselected.moc3", "Textures": ["../unselected.png"]}}), encoding="utf-8")
    elsewhere = tmp_path / "unrelated-working-directory"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    calls = []

    class Native(FakeNative):
        def LoadModelJson(self, *args):
            pytest.fail("The aborting path loader must never be used")

        def LoadFromJsonString(self, *, json_data, create_renderer, root_path):
            parsed = json.loads(json_data)
            calls.append((parsed, create_renderer, root_path))
            assert (Path(root_path) / parsed["FileReferences"]["Moc"]).read_bytes() == b"MOC3fixture"
            assert (Path(root_path) / parsed["FileReferences"]["Textures"][0]).read_bytes() == b"texture-fixture"

        def IsV3(self):
            return True

        def GetParamIds(self):
            return []

    model = CubismModel(descriptor, SimpleNamespace(Model=Native))
    assert calls == [(validated_data, True, source.parent.as_posix())]
    assert model.descriptor is descriptor


def test_safe_loader_value_error_is_propagated_without_falling_back_to_path_loader(tmp_path):
    source, _ = selected_fixture(tmp_path)
    descriptor = validate_model(source)

    class Native:
        def LoadFromJsonString(self, **kwargs):
            raise ValueError("Cannot determine model version")

        def LoadModelJson(self, *args):
            pytest.fail("Unsafe path fallback must not be attempted")

    with pytest.raises(ValueError, match="Cannot determine"):
        CubismModel(descriptor, SimpleNamespace(Model=Native))


def test_unvalidated_descriptor_never_allocates_native_model(tmp_path):
    descriptor = ModelDescriptor(tmp_path / "selected.model3.json", (), (), (), (), ())
    with pytest.raises(BindingUnavailable, match="Validate"):
        CubismModel(descriptor, SimpleNamespace(Model=lambda: pytest.fail("Unvalidated load")))
