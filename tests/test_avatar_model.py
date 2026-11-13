import json
from pathlib import Path

import pytest

from amika.avatar.model import ModelValidationError, validate_model


def make_model(folder: Path, texture="texture.png"):
    folder.mkdir(exist_ok=True)
    (folder / "avatar.moc3").write_bytes(b"fixture")
    (folder / "texture.png").write_bytes(b"fixture")
    data = {"Version": 3, "FileReferences": {"Moc": "avatar.moc3", "Textures": [texture]}}
    target = folder / "avatar.model3.json"
    target.write_text(json.dumps(data), encoding="utf-8")
    return target


def test_model_validation_reads_only_explicit_selected_assets(tmp_path):
    path = make_model(tmp_path)
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    descriptor = validate_model(path)
    assert len(descriptor.references) == 2
    assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == before


@pytest.mark.parametrize("reference", ["../texture.png", "C:/secret.png", "//server/secret.png",
                                         "file:stream.png", "\\\\server\\secret.png"])
def test_reject_asset_escape_and_windows_absolute_paths(tmp_path, reference):
    inside = tmp_path / "model"
    path = make_model(inside, reference)
    (tmp_path / "texture.png").write_bytes(b"outside")
    with pytest.raises(ModelValidationError):
        validate_model(path)


def test_reject_asset_symlink_escape_when_supported(tmp_path):
    path = make_model(tmp_path / "model")
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"outside")
    texture = path.parent / "texture.png"
    texture.unlink()
    try:
        texture.symlink_to(outside)
    except OSError:
        pytest.skip("Creating symlinks requires Windows permission on this host")
    with pytest.raises(ModelValidationError):
        validate_model(path)


def test_parameter_groups_are_validated(tmp_path):
    path = make_model(tmp_path)
    data = json.loads(path.read_text())
    data["Groups"] = [{"Target": "Parameter", "Name": "LipSync", "Ids": [1]}]
    path.write_text(json.dumps(data))
    with pytest.raises(ModelValidationError):
        validate_model(path)


def test_legacy_model_key_cannot_redirect_native_version_detection(tmp_path):
    path = make_model(tmp_path)
    data = json.loads(path.read_text())
    data["model"] = "../unselected.moc"
    path.write_text(json.dumps(data))
    with pytest.raises(ModelValidationError, match="Legacy model"):
        validate_model(path)


def test_nonfinite_metadata_never_reaches_native_json_parser(tmp_path):
    path = make_model(tmp_path)
    data = json.loads(path.read_text())
    data["Layout"] = {"Width": float("nan")}
    path.write_text(json.dumps(data))
    with pytest.raises(ModelValidationError, match="numeric values"):
        validate_model(path)
