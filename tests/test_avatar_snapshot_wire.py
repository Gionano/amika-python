"""Snapshot reply admission fixtures; no files, native SDK, or processes are opened."""

from dataclasses import replace
import hashlib
import json

import pytest

from amika.avatar import file_worker
from amika.avatar.model import ModelDescriptor
from amika.avatar.physics import prepare_body_physics
from amika.avatar.snapshot import SnapshotLease, snapshot_placeholder


PARAMETERS = ("ParamBodyAngleX", "ParamAngleX", "ParamMouthOpenY")


@pytest.fixture
def reply(tmp_path):
    source = tmp_path / "selected"
    references = tuple(source / name for name in ("avatar.moc3", "texture.png", "avatar.physics3.json",
                                                  "happy.exp3.json", "idle.motion3.json", "idle.wav"))
    metadata = {"Version": 3, "FileReferences": {
        "Moc": "avatar.moc3", "Textures": ["texture.png"], "Physics": "avatar.physics3.json",
        "Expressions": [{"Name": "happy", "File": "happy.exp3.json"}],
        "Motions": {"Idle": [{"File": "idle.motion3.json", "Sound": "idle.wav"}]}},
        "Groups": [{"Target": "Parameter", "Name": "LipSync", "Ids": ["ParamMouthOpenY"]}]}
    physics = {"PhysicsSettings": [{"Output": [
        {"Destination": {"Target": "Parameter", "Id": "ParamBodyAngleX"}, "Weight": 100}]}]}
    descriptor = ModelDescriptor(source / "avatar.model3.json", references, ("happy",), ("Idle",),
        ("ParamMouthOpenY",), ("ParamBodyAngleX",), json.dumps(metadata), json.dumps(physics), references[2])
    cache = tmp_path / "cache"
    owned = cache / ("amika-avatar-" + "a" * 32)
    lease = snapshot_placeholder(descriptor, cache, owned)
    lease.journal_required = True
    prepared, body = prepare_body_physics(physics, PARAMETERS)
    lease.descriptor = replace(lease.descriptor, physics_json=json.dumps(
        prepared, ensure_ascii=False, allow_nan=False, separators=(",", ":")))
    lease.body_parameters = body
    entries = []
    for name in lease.known_files[:-1]:
        data = b"deterministic asset fixture"
        if name == lease.descriptor.path.name:
            data = lease.descriptor.model_json.encode("utf-8")
        elif name == lease.descriptor.physics_path.name:
            data = lease.descriptor.physics_json.encode("utf-8")
        entries.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    lease.manifest_json = json.dumps({"version": 1, "model": "snapshot.model3.json", "files": entries})
    wire = file_worker._response_data("snapshot", file_worker.AvatarFileResult(True, "ok", lease))
    return wire, (descriptor, PARAMETERS, cache, owned)


def decode(reply):
    wire, args = reply
    return file_worker._decode_result(file_worker._encode(wire), "snapshot", args)


def test_complete_snapshot_reply_matches_reserved_paths_catalogues_and_prepared_physics(reply):
    result = decode(reply)
    assert result.valid and result.code == "ok" and isinstance(result.value, SnapshotLease)
    assert result.value._directory == reply[1][3] and result.value._cache_root == reply[1][2]
    assert result.value.body_parameters == ("ParamBodyAngleX",)
    assert result.value.journal_required is True
    assert json.loads(result.value.descriptor.physics_json)["PhysicsSettings"][0]["Output"][0]["Weight"] == 35


@pytest.mark.parametrize("required", [False, None, 1, "true"])
def test_snapshot_reply_cannot_remove_required_authenticated_cleanup(reply, required):
    reply[0]["value"]["journal_required"] = required
    with pytest.raises(file_worker.FileWireError):
        decode(reply)


@pytest.mark.parametrize("problem", ["missing_directory", "plain_lease_type", "different_directory",
                                   "known_names", "rewritten_json"])
def test_snapshot_reply_rejects_lost_type_or_reserved_directory_ownership(reply, problem):
    wire, args = reply
    value = wire["value"]
    if problem == "missing_directory":
        value["directory"] = value["cache_root"] = None
    elif problem == "plain_lease_type":
        del value["known_files"], value["manifest_json"]
    elif problem == "different_directory":
        other = args[2] / ("amika-avatar-" + "b" * 32)
        value["directory"] = other.as_posix()
        descriptor = value["descriptor"]
        descriptor["path"] = (other / "snapshot.model3.json").as_posix()
        descriptor["references"] = [(other / name).as_posix() for name in value["known_files"][:-2]]
        descriptor["physics_path"] = descriptor["references"][2]
    elif problem == "known_names":
        value["known_files"][0] = "unexpected.moc3"
    else:
        metadata = json.loads(value["descriptor"]["model_json"])
        metadata["FileReferences"]["Moc"] = "unexpected.moc3"
        value["descriptor"]["model_json"] = json.dumps(metadata)
    with pytest.raises(file_worker.FileWireError):
        decode(reply)


@pytest.mark.parametrize("field", ["expressions", "motion_groups", "lip_parameters", "physics_outputs"])
def test_snapshot_reply_catalogues_must_match_selected_model(reply, field):
    reply[0]["value"]["descriptor"][field] = ["unexpected catalogue entry"]
    with pytest.raises(file_worker.FileWireError):
        decode(reply)


@pytest.mark.parametrize("problem", ["missing_physics", "wrong_physics_path", "unchanged_weight",
                                   "wrong_body_parameter", "missing_body_parameter"])
def test_snapshot_reply_requires_exact_physics_transform_and_body_selection(reply, problem):
    value = reply[0]["value"]
    descriptor = value["descriptor"]
    if problem == "missing_physics":
        descriptor["physics_json"] = descriptor["physics_path"] = None
    elif problem == "wrong_physics_path":
        descriptor["physics_path"] = descriptor["references"][0]
    elif problem == "unchanged_weight":
        descriptor["physics_json"] = reply[1][0].physics_json
    elif problem == "wrong_body_parameter":
        value["body_parameters"] = ["ParamAngleX"]
    else:
        value["body_parameters"] = []
    with pytest.raises(file_worker.FileWireError):
        decode(reply)


@pytest.mark.parametrize("field", ["model_json", "physics_json"])
def test_snapshot_reply_cannot_reorder_semantically_equal_vendor_consumed_json(reply, field):
    descriptor = reply[0]["value"]["descriptor"]
    original = descriptor[field]
    reordered = json.dumps(json.loads(original), ensure_ascii=False, allow_nan=False,
                           separators=(",", ":"), sort_keys=True)
    assert json.loads(reordered) == json.loads(original) and reordered != original
    descriptor[field] = reordered
    with pytest.raises(file_worker.FileWireError):
        decode(reply)


@pytest.mark.parametrize("problem", ["empty_object", "unknown_name", "missing_entry", "bad_digest",
                                   "noninteger_size", "total_bytes"])
def test_snapshot_reply_requires_a_bounded_manifest_with_the_exact_known_names(reply, problem):
    value = reply[0]["value"]
    manifest = json.loads(value["manifest_json"])
    if problem == "empty_object":
        manifest = {}
    elif problem == "unknown_name":
        manifest["files"][0]["name"] = "unowned.dat"
    elif problem == "missing_entry":
        manifest["files"].pop()
    elif problem == "bad_digest":
        manifest["files"][0]["sha256"] = "invalid digest"
    elif problem == "noninteger_size":
        manifest["files"][0]["size"] = 1.5
    else:
        for entry in manifest["files"]:
            entry["size"] = 128 * 1024 * 1024
    value["manifest_json"] = json.dumps(manifest)
    with pytest.raises(file_worker.FileWireError):
        decode(reply)
