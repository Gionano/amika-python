"""Selected-asset admission and animated probe mode ownership fixtures."""

from io import BytesIO

import pytest

from amika.avatar import native_animation_probe as animation, native_gl_probe as gl
from amika.avatar.file_worker import FileWireError
from amika.avatar.model import ModelDescriptor
from amika.avatar.native_core_probe import _encode
from amika.avatar.native_motion import MotionTracks, ParameterRange
from amika.avatar.snapshot import SnapshotLease


def evidence():
    # Distinct fixture pixels/vertices are protocol evidence only.
    return {"core_version": 0x06000001, "parameter_count": 2, "drawable_count": 3,
        "offscreen_count": 0, "frames": 7, "evaluated_generations": [1, 31, 61],
        "frame_sha256": ["a" * 64, "b" * 64, "c" * 64],
        "vertex_sha256": ["d" * 64, "e" * 64, "f" * 64],
        "alpha_zero": 130200, "alpha_partial": 65100, "alpha_opaque": 65100,
        "width": 420, "height": 620, "device_pixel_ratio": 1.0,
        "draw_calls": 3, "mask_passes": 1, "framebuffer_restored": True,
        "capture_affinity_applied": False, "gl_resources_closed": True,
        "model_closed": True, "native_rendering_verified": True,
        "full_animation_parity": False, "physical_capture_verified": False,
        "mixed_dpi_verified": False, "screenshot_saved": False,
        "animation_components_verified": True, "controller_evaluations": 61,
        "model_motion_count": 0, "synthetic_motion_count": 2,
        "model_expression_count": 0, "ignored_expression_parameters": 0,
        "physics_settings": 1, "physics_changed_parameters": 1, "body_physics_parameters": 0,
        "authored_motion_evaluated": True, "authored_evaluations": 61,
        "scripted_speech_cues": 1, "authored_bank_loaded": False,
        "device_playback_coupled": False, "blink_parameters": 0,
        "breath_parameters": 0, "mouth_parameter_available": False}


def wire(data):
    return _encode({"valid": True, "code": "ok", "evidence": data})


def test_animation_mode_requires_complete_component_evidence_and_distinct_generations():
    assert gl._gl_response(wire(evidence()), require_animation=True).valid
    with pytest.raises(FileWireError):
        gl._gl_response(wire(evidence()))
    static = {key: value for key, value in evidence().items() if key not in gl.ANIMATION_FIELDS}
    with pytest.raises(FileWireError):
        gl._gl_response(wire(static), require_animation=True)


@pytest.mark.parametrize("key,value", [("controller_evaluations", 60),
    ("controller_evaluations", True), ("animation_components_verified", False),
    ("model_motion_count", 65), ("synthetic_motion_count", 3),
    ("model_expression_count", -1), ("physics_changed_parameters", 16385),
    ("physics_changed_parameters", 3), ("physics_settings", 0),
    ("synthetic_motion_count", 0), ("ignored_expression_parameters", 1),
    ("full_animation_parity", True), ("evaluated_generations", [1, 31, 62]),
    ("authored_motion_evaluated", False), ("authored_evaluations", 60),
    ("authored_evaluations", True), ("authored_bank_loaded", True),
    ("device_playback_coupled", True), ("scripted_speech_cues", 0),
    ("blink_parameters", 3), ("breath_parameters", 3), ("mouth_parameter_available", 1)])
def test_untrusted_animation_claims_cannot_pass_mode_admission(key, value):
    data = evidence()
    data[key] = value
    with pytest.raises(FileWireError):
        gl._gl_response(wire(data), require_animation=True)


def document_lease(root, *, backup=False):
    directory = root / ("amika-avatar-" + "c" * 32)
    descriptor = ModelDescriptor(directory / "snapshot.model3.json",
        (directory / "asset-0000.json",), (), (), (), (), "{}")
    return SnapshotLease(descriptor, (), directory, root, ("asset-0000.json",
        *(("original-model3.json",) if backup else ()), "snapshot.model3.json", "manifest.json"))


@pytest.mark.parametrize("backup", [False, True])
def test_only_declared_flat_snapshot_animation_files_can_be_read(monkeypatch, tmp_path, backup):
    lease = document_lease(tmp_path, backup=backup)
    metadata = {"FileReferences": {"Physics": "asset-0000.json"}}
    reads = []

    def pin(path, **kwargs):
        reads.append(path)
        return BytesIO(b'{"Version":3}')

    monkeypatch.setattr("amika.avatar.snapshot._read_pin", pin)
    assert animation.read_animation_documents(lease, metadata)["asset-0000.json"] == {"Version": 3}
    assert reads == [lease._directory / "asset-0000.json"]
    for name in ("../outside.json", str(tmp_path / "outside.json"), "snapshot.model3.json", "original-model3.json"):
        with pytest.raises(FileWireError):
            animation.read_animation_documents(lease, {"FileReferences": {"Physics": name}})
    assert len(reads) == 1


def test_animation_file_and_aggregate_byte_limits_are_checked_before_parsing(monkeypatch, tmp_path):
    monkeypatch.setattr(animation, "MAX_ANIMATION_BYTES", 5)
    lease = document_lease(tmp_path)
    monkeypatch.setattr("amika.avatar.snapshot._read_pin", lambda *a, **k: BytesIO(b" " * 6))
    with pytest.raises(FileWireError):
        animation.read_animation_documents(lease, {"FileReferences": {"Physics": "asset-0000.json"}})


@pytest.mark.parametrize("references", [{"Expressions": [None]}, {"Motions": {"Idle": {}}},
    {"Physics": 1}, {"Expressions": [{"File": "file"}] * 65}])
def test_malformed_or_unbounded_animation_reference_lists_are_rejected(references):
    with pytest.raises(FileWireError):
        animation.animation_references({"FileReferences": references})


def test_animate_flag_requires_explicit_render_probe_before_any_gui_or_asset_access():
    from amika.__main__ import main
    with pytest.raises(SystemExit):
        main(["--animate"])


def test_model_motion_entry_fade_overrides_asset_fade_before_playback():
    catalogue = {"p": ParameterRange(-1, 1, 0)}
    document = {"Version": 3, "FadeInTime": 0, "FadeOutTime": 0,
        "Meta": {"Duration": 2, "Fps": 30, "Loop": False, "CurveCount": 1,
                 "TotalSegmentCount": 1, "TotalPointCount": 2},
        "Curves": [{"Target": "Parameter", "Id": "p", "Segments": [0, .8, 0, 2, .8]}]}
    motion = animation._motion_entry(document, {"FadeInTime": 1}, catalogue, {})
    controller = MotionTracks(catalogue)
    controller.start_action(motion, 0)
    assert controller.compose({"p": 0}, .5).values["p"] == pytest.approx(.4)
    inherited = animation._motion_entry(document, {"FadeInTime": -1}, catalogue, {})
    assert inherited.fade_in == 0


def test_torso_physics_weighting_uses_actual_catalogue_once_and_preserves_source():
    document = {"PhysicsSettings": [{"Output": [
        {"Destination": {"Id": "ParamBodyAngleX"}, "Weight": 100}]}]}
    catalogue = {"ParamAngleX": ParameterRange(-30, 30, 0),
        "ParamBodyAngleX": ParameterRange(-30, 30, 0)}
    prepared, body = animation._prepare_physics_document(document, catalogue)
    assert body == ("ParamBodyAngleX",)
    assert prepared["PhysicsSettings"][0]["Output"][0]["Weight"] == 35
    assert document["PhysicsSettings"][0]["Output"][0]["Weight"] == 100
    retained, _ = animation._prepare_physics_document(prepared, catalogue, body)
    assert retained["PhysicsSettings"][0]["Output"][0]["Weight"] == 35
    with pytest.raises(FileWireError):
        animation._prepare_physics_document(prepared, catalogue, ("missing",))
