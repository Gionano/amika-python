"""Selected expression imports with synthetic files; no SDK, devices or providers."""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import struct

import pytest

from amika.avatar import bank_assets, bank_import, snapshot
from amika.avatar.core_preflight import _moc_reference
from amika.avatar.emotion_banks import BANK_MAPPING
from amika.avatar.model import ModelValidationError, validate_model


@pytest.fixture
def selected(tmp_path):
    bank = tmp_path / "banks" / "witch"
    bank.mkdir(parents=True)
    items = [{"id": name, "file": f"expressions/{name}.exp3.json", "weight": 1}
             for name in ("neutral", "happy")]
    config = {"version": 1, "banks": {name: {"expressions": deepcopy(items), "motions": []}
              for name in sorted(set(BANK_MAPPING.values()))}}
    config["banks"]["__idle__"] = {"expressions": [], "motions": []}
    documents = {"banks.json": config, "effects.json": {"version": 1, "effects": {}}}
    for name in ("neutral", "happy"):
        documents[f"expressions/{name}.exp3.json"] = {"Type": "Live2D Expression",
            "Parameters": [{"Id": "ParamEyeLOpen", "Value": 1, "Blend": "Overwrite"}]}
    for name, data in documents.items():
        target = bank / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data), encoding="utf-8")
    model_root = tmp_path / "models" / "witch"
    model_root.mkdir(parents=True)
    (model_root / "avatar.moc3").write_bytes(b"MOC3 synthetic fixture")
    (model_root / "texture.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR"
        + struct.pack("!II", 2, 2) + b"\x08\x06\0\0\0")
    physics = {"PhysicsSettings": [{"Output": [{"Destination": {
        "Target": "Parameter", "Id": "ParamBodyAngleX"}, "Weight": 100}]}]}
    (model_root / "avatar.physics3.json").write_text(json.dumps(physics), encoding="utf-8")
    model = model_root / "avatar.model3.json"
    data = {"Version": 3, "FileReferences": {"Moc": "avatar.moc3", "Textures": ["texture.png"],
        "Physics": "avatar.physics3.json", "Expressions": [{"Name": name,
        "File": f"../../banks/witch/expressions/{name}.exp3.json"}
        for name in ("neutral", "happy")]}, "Groups": []}
    model.write_bytes(b"\xef\xbb\xbf" + (json.dumps(data, indent=2) + "\n").encode("utf-8"))
    return model, bank_assets.prepare_bank_selection(bank)


def _rewrite(model, change):
    data = json.loads(model.read_text(encoding="utf-8-sig"))
    change(data)
    model.write_text(json.dumps(data), encoding="utf-8")


def _placeholder(descriptor, selection, tmp_path, name="a"):
    root = tmp_path / "cache"
    return snapshot.snapshot_placeholder(descriptor, root, root / ("amika-avatar-" + name * 32),
                                         bank_selection=selection)


def _stage(selected, tmp_path):
    model, selection = selected
    descriptor = bank_import.validate_expression_model(model, selection)
    lease = _placeholder(descriptor, selection, tmp_path)
    return snapshot.snapshot(descriptor, (), lease._cache_root, lease._directory,
                             bank_selection=selection)


def test_generic_validation_stays_strict_and_only_private_flat_stage_reaches_core(selected, tmp_path):
    model, selection = selected
    original = model.read_bytes()
    with pytest.raises(ModelValidationError, match="escapes"):
        validate_model(model)
    descriptor = bank_import.validate_expression_model(model, selection)
    assert descriptor.expressions == ("neutral", "happy")
    with pytest.raises(ValueError):
        _moc_reference(descriptor)
    stage = _stage(selected, tmp_path)
    try:
        assert _moc_reference(stage.descriptor) in stage.descriptor.references
        assert stage.body_parameters == ()
        assert json.loads(stage.descriptor.physics_json)["PhysicsSettings"][0]["Output"][0]["Weight"] == 100
        assert all(path.parent == stage._directory for path in stage.descriptor.references)
        assert snapshot.SOURCE_BACKUP_NAME not in {path.name for path in stage.descriptor.references}
        assert (stage._directory / snapshot.SOURCE_BACKUP_NAME).read_bytes() == original
        assert model.read_bytes() == original
        assert set(path.name for path in stage.descriptor.references) == set(snapshot.asset_names(stage))
        refs = json.loads(stage.descriptor.model_json)["FileReferences"]
        assert all(item["File"].startswith("asset-") for item in refs["Expressions"])
        with snapshot.pin_snapshot(stage):
            pass
    finally:
        assert stage._close_local()


def test_final_snapshot_preserves_verified_exact_backup_and_applies_torso_weight_once(selected, tmp_path):
    original = selected[0].read_bytes()
    stage = _stage(selected, tmp_path)
    root = stage._cache_root
    owned = root / ("amika-avatar-" + "b" * 32)
    planned = snapshot.snapshot_placeholder(stage.descriptor, root, owned, source_backup=True)
    final = None
    try:
        final = snapshot.snapshot_imported(stage, ("ParamBodyAngleX", "ParamAngleX"), root, owned)
        assert final.known_files == planned.known_files
        assert final.descriptor == replace(planned.descriptor, physics_json=final.descriptor.physics_json)
        assert final.body_parameters == ("ParamBodyAngleX",)
        assert json.loads(final.descriptor.physics_json)["PhysicsSettings"][0]["Output"][0]["Weight"] == 35
        assert (final._directory / snapshot.SOURCE_BACKUP_NAME).read_bytes() == original
        backup_entries = [next(item for item in json.loads(lease.manifest_json)["files"]
                              if item["name"] == snapshot.SOURCE_BACKUP_NAME) for lease in (stage, final)]
        assert backup_entries[0] == backup_entries[1]
        assert stage._close_local()
        with snapshot.pin_snapshot(final):
            pass
        with pytest.raises(ModelValidationError, match="imported source"):
            snapshot.snapshot_imported(final, ("ParamBodyAngleX", "ParamAngleX"), root,
                                       root / ("amika-avatar-" + "c" * 32))
    finally:
        assert stage._close_local()
        if final is not None:
            assert final._close_local()


def test_import_placeholder_is_pure_and_checks_complete_source_catalogue(selected, tmp_path, monkeypatch):
    descriptor = bank_import.validate_expression_model(*selected)
    def forbidden(*args, **kwargs):
        pytest.fail("Import placeholder performed filesystem work")
    monkeypatch.setattr(Path, "resolve", forbidden)
    monkeypatch.setattr(Path, "stat", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    planned = _placeholder(descriptor, selected[1], tmp_path)
    assert planned.known_files[-3:] == (snapshot.SOURCE_BACKUP_NAME, snapshot.MODEL_NAME,
                                       snapshot.MANIFEST_NAME)
    with pytest.raises(ModelValidationError):
        _placeholder(replace(descriptor, references=descriptor.references[:-1]), selected[1], tmp_path)
    with pytest.raises(ModelValidationError):
        _placeholder(replace(descriptor, references=(*descriptor.references, tmp_path / "unused.bin")),
                     selected[1], tmp_path)


@pytest.mark.parametrize("path", ["../../outside.exp3.json", "../../banks/other/expressions/neutral.exp3.json",
    "../../banks/witch/expressions/undeclared.exp3.json", "../../banks/witch/banks.json",
    "C:/secret.exp3.json", "C:secret.exp3.json", "//server/share/secret.exp3.json",
    "\\\\server\\share\\secret.exp3.json", "/secret.exp3.json", "bad:stream.exp3.json", "bad\0file"])
def test_external_expression_paths_must_match_exact_selected_manifest(selected, path):
    model, selection = selected
    _rewrite(model, lambda data: data["FileReferences"]["Expressions"][0].update(File=path))
    with pytest.raises(ModelValidationError):
        bank_import.validate_expression_model(model, selection)


@pytest.mark.parametrize("key", ["Moc", "Physics", "Pose", "DisplayInfo", "UserData"])
def test_external_admission_cannot_expand_to_other_asset_kinds(selected, key):
    model, selection = selected
    _rewrite(model, lambda data: data["FileReferences"].update(
        {key: "../../banks/witch/expressions/neutral.exp3.json"}))
    with pytest.raises(ModelValidationError, match="escapes"):
        bank_import.validate_expression_model(model, selection)


@pytest.mark.parametrize("kind", ["Textures", "Motions", "Sound"])
def test_external_texture_motion_and_sound_paths_are_rejected(selected, kind):
    model, selection = selected
    external = "../../banks/witch/expressions/neutral.exp3.json"
    def update(data):
        refs = data["FileReferences"]
        if kind == "Textures":
            refs["Textures"] = [external]
        elif kind == "Motions":
            refs["Motions"] = {"Idle": [{"File": external}]}
        else:
            refs["Motions"] = {"Idle": [{"File": "avatar.moc3", "Sound": external}]}
    _rewrite(model, update)
    with pytest.raises(ModelValidationError, match="escapes"):
        bank_import.validate_expression_model(model, selection)


@pytest.mark.parametrize("change", ["name", "case", "file", "empty", "type"])
def test_duplicate_or_invalid_expression_catalogue_is_rejected(selected, change):
    model, selection = selected
    def update(data):
        rows = data["FileReferences"]["Expressions"]
        if change in ("name", "case"):
            rows[1]["Name"] = rows[0]["Name"].upper() if change == "case" else rows[0]["Name"]
        elif change == "file":
            rows[1]["File"] = rows[0]["File"]
        else:
            rows[0]["Name"] = "" if change == "empty" else 12
    _rewrite(model, update)
    with pytest.raises(ModelValidationError):
        bank_import.validate_expression_model(model, selection)


def test_declared_expression_limit_is_checked_before_staging(selected, monkeypatch):
    monkeypatch.setattr(bank_import, "MAX_EXPRESSIONS", 1)
    with pytest.raises(ModelValidationError, match="limit"):
        bank_import.validate_expression_model(*selected)


@pytest.mark.parametrize("target", ["model", "expression", "bank-config"])
def test_changed_selected_metadata_or_manifest_rejects_before_snapshot_directory_creation(selected, tmp_path, target):
    model, selection = selected
    descriptor = bank_import.validate_expression_model(model, selection)
    planned = _placeholder(descriptor, selection, tmp_path)
    if target == "model":
        _rewrite(model, lambda data: data.update(Layout={"Width": 1}))
    else:
        name = "expressions/neutral.exp3.json" if target == "expression" else "banks.json"
        path = selection.directory / name
        path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises((ModelValidationError, bank_assets.BankAssetError)):
        snapshot.snapshot(descriptor, (), planned._cache_root, planned._directory,
                          bank_selection=selection)
    assert not planned._directory.exists()


@pytest.mark.parametrize("data", [b'{"Type":"Live2D Expression","Parameters":[{"Id":"X","Value":NaN,"Blend":"Overwrite"}]}',
    b'{"Type":"Live2D Expression","Parameters":null}', b"[]", b"\xff"])
def test_malformed_or_nonfinite_expression_never_is_admitted(selected, data):
    model, selection = selected
    (selection.directory / "expressions/neutral.exp3.json").write_bytes(data)
    with pytest.raises(bank_assets.BankAssetError):
        bank_import.validate_expression_model(model, selection)


@pytest.mark.parametrize("target", ["model", "expression"])
def test_hardlinked_sources_are_rejected(selected, tmp_path, target):
    model, selection = selected
    source = model if target == "model" else selection.directory / "expressions/neutral.exp3.json"
    os.link(source, tmp_path / "hardlink-alias")
    with pytest.raises((ModelValidationError, bank_assets.BankAssetError)):
        bank_import.validate_expression_model(model, selection)


def test_source_metadata_limit_precedes_read_or_parse(selected, monkeypatch):
    monkeypatch.setattr(bank_import, "MAX_JSON_BYTES", 10)
    with pytest.raises(ModelValidationError, match="limit"):
        bank_import.validate_expression_model(*selected)


def test_raw_stage_rejects_parameter_transform_before_writing(selected, tmp_path):
    descriptor = bank_import.validate_expression_model(*selected)
    planned = _placeholder(descriptor, selected[1], tmp_path)
    with pytest.raises(ModelValidationError, match="untransformed"):
        snapshot.snapshot(descriptor, ("ParamBodyAngleX", "ParamAngleX"), planned._cache_root,
                          planned._directory, bank_selection=selected[1])
    assert not planned._directory.exists()


def test_verified_backup_tampering_prevents_final_snapshot(selected, tmp_path):
    stage = _stage(selected, tmp_path)
    try:
        (stage._directory / snapshot.SOURCE_BACKUP_NAME).write_bytes(b"tampered")
        owned = stage._cache_root / ("amika-avatar-" + "b" * 32)
        with pytest.raises(ModelValidationError, match="changed"):
            snapshot.snapshot_imported(stage, (), stage._cache_root, owned)
        assert not owned.exists()
    finally:
        assert stage._close_local()


def test_partial_backup_write_retains_predetermined_cleanup_ownership(selected, tmp_path, monkeypatch):
    descriptor = bank_import.validate_expression_model(*selected)
    planned = _placeholder(descriptor, selected[1], tmp_path)
    original_write = snapshot._write_asset
    def fail_backup(target, data, remaining, **options):
        if target.name == snapshot.SOURCE_BACKUP_NAME:
            with target.open("xb") as output:
                output.write(data[:10])
            raise OSError("deterministic interrupted backup")
        return original_write(target, data, remaining, **options)
    monkeypatch.setattr(snapshot, "_write_asset", fail_backup)
    with pytest.raises(OSError, match="interrupted"):
        snapshot.snapshot(descriptor, (), planned._cache_root, planned._directory,
                          bank_selection=selected[1])
    assert (planned._directory / snapshot.SOURCE_BACKUP_NAME).read_bytes() == selected[0].read_bytes()[:10]
    assert planned._close_local()


def test_final_copy_holds_staged_asset_and_backup_read_pins_until_completion(selected, tmp_path, monkeypatch):
    stage = _stage(selected, tmp_path)
    events = []
    original_pin = snapshot.pin_snapshot
    original_copy = snapshot._copy_asset
    @contextmanager
    def pin(lease):
        with original_pin(lease):
            events.append("pin-enter")
            yield lease
            events.append("pin-exit")
    def copy(source, target, **options):
        assert events == ["pin-enter"]
        return original_copy(source, target, **options)
    monkeypatch.setattr(snapshot, "pin_snapshot", pin)
    monkeypatch.setattr(snapshot, "_copy_asset", copy)
    final = None
    try:
        final = snapshot.snapshot_imported(stage, (), stage._cache_root,
            stage._cache_root / ("amika-avatar-" + "b" * 32))
        assert events == ["pin-enter", "pin-exit"]
        backup = next(item for item in json.loads(final.manifest_json)["files"]
                      if item["name"] == snapshot.SOURCE_BACKUP_NAME)
        assert backup["sha256"] == hashlib.sha256(selected[0].read_bytes()).hexdigest()
    finally:
        assert stage._close_local()
        if final is not None:
            assert final._close_local()


@pytest.mark.parametrize("target", ["model", "expression"])
def test_source_reparse_alias_is_rejected_when_supported(selected, tmp_path, target):
    model, selection = selected
    source = model if target == "model" else selection.directory / "expressions/neutral.exp3.json"
    actual = tmp_path / "reparse-target"
    actual.write_bytes(source.read_bytes())
    source.unlink()
    try:
        source.symlink_to(actual)
    except OSError:
        source.write_bytes(actual.read_bytes())
        pytest.skip("Creating symlinks requires Windows permission on this host")
    with pytest.raises((ModelValidationError, bank_assets.BankAssetError)):
        bank_import.validate_expression_model(model, selection)
    assert actual.read_bytes()


def test_backup_is_not_native_reference_and_is_required_for_imported_manifest(selected, tmp_path):
    stage = _stage(selected, tmp_path)
    try:
        forged = replace(stage, descriptor=replace(stage.descriptor, references=(
            *stage.descriptor.references, stage._directory / snapshot.SOURCE_BACKUP_NAME)))
        with pytest.raises(ModelValidationError, match="descriptor"):
            with snapshot.pin_snapshot(forged):
                pytest.fail("Original external metadata became a native asset")
        (stage._directory / snapshot.SOURCE_BACKUP_NAME).unlink()
        with pytest.raises(OSError):
            with snapshot.pin_snapshot(stage):
                pytest.fail("Missing required original metadata was accepted")
    finally:
        assert stage._close_local()


def test_import_cleanup_preserves_unknown_file_and_retains_lease_for_retry(selected, tmp_path):
    stage = _stage(selected, tmp_path)
    unknown = stage._directory / "unrelated.bin"
    unknown.write_bytes(b"unrelated sentinel")
    assert not stage._close_local()
    assert stage._directory is not None
    assert unknown.read_bytes() == b"unrelated sentinel"
    unknown.unlink()
    assert stage._close_local()


@pytest.mark.skipif(os.name != "nt", reason="Windows read-sharing ownership check")
def test_raw_stage_holds_bank_and_source_metadata_pins_during_all_asset_copies(selected, tmp_path, monkeypatch):
    model, selection = selected
    descriptor = bank_import.validate_expression_model(model, selection)
    planned = _placeholder(descriptor, selection, tmp_path)
    original_copy = snapshot._copy_asset
    checked = []
    def copy(source, target, **options):
        for pinned in (model, selection.directory / "expressions/neutral.exp3.json"):
            with pytest.raises(OSError):
                with pinned.open("ab"):
                    pytest.fail("Selected import source lost its read pin")
        checked.append(source)
        return original_copy(source, target, **options)
    monkeypatch.setattr(snapshot, "_copy_asset", copy)
    stage = snapshot.snapshot(descriptor, (), planned._cache_root, planned._directory,
                              bank_selection=selection)
    try:
        assert checked
        for unpinned in (model, selection.directory / "expressions/neutral.exp3.json"):
            with unpinned.open("ab"):
                pass
    finally:
        assert stage._close_local()
