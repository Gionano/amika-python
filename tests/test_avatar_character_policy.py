"""Witch admission before source, cache, imports, paired writes or native work."""

from copy import deepcopy
from pathlib import Path
from threading import Event
import time
from types import SimpleNamespace

import pytest

from amika.avatar import file_worker, import_store, loading, renderer_selection, selection_store
from amika.avatar.character_policy import is_witch_avatar, require_witch_avatar, require_witch_profile
from amika.avatar.model import ModelDescriptor, ModelValidationError
from amika.avatar.recovery import RecoveryReport
from amika.avatar.settings_runtime import _default_discover, _default_import, _run_operation


@pytest.mark.parametrize("selected", ["Witch.model3.json", "witch.model3.json", "WITCH.model3.json",
    "魔女.model3.json", r"C:\selected\魔女\魔女.model3.json", "/selected/witch/Witch.model3.json"])
def test_english_and_japanese_witch_names_are_lexical(selected, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Character recognition attempted filesystem access")
    for method in ("stat", "exists", "is_file", "resolve", "open"):
        monkeypatch.setattr(Path, method, forbidden)
    assert is_witch_avatar(selected)
    require_witch_avatar(selected)


@pytest.mark.parametrize("selected", [None, False, b"Witch.model3.json", "", "IceGirl.model3.json",
    "Hiyori.model3.json", "witch/IceGirl.model3.json", "魔女/IceGirl.model3.json",
    "witch/other.model3.json", "Witch.model3.json.bak", "Witch.model3.json/",
    "\ud800/Witch.model3.json", "private\0/Witch.model3.json"])
def test_retired_names_are_rejected_without_directory_name_shortcuts(selected):
    assert not is_witch_avatar(selected)
    with pytest.raises(ModelValidationError, match="Witch character"):
        require_witch_avatar(selected)


def native(root, *, profile="witch"):
    return {"backend": "native-core", "core_dll": str(root / "Core.dll"),
            "core_sha256": "a" * 64, "shader_dir": str(root / "shaders"),
            "bank_directory": None, "bank": None,
            "framing": {"profile": profile, "body_mode": "full", "show_wings": True}}


def test_legacy_standard_preferences_still_decode_but_need_explicit_witch_framing(tmp_path):
    previous = native(tmp_path, profile="standard")
    encoded = renderer_selection._encode_renderer(previous)
    assert renderer_selection._decode_renderer(encoded) == previous
    with pytest.raises(ModelValidationError, match="Witch avatar profile"):
        require_witch_profile(previous)
    assert renderer_selection._encode_renderer(previous) == encoded
    require_witch_profile(native(tmp_path))
    require_witch_profile({"backend": "legacy"})


@pytest.mark.parametrize("profile", [None, "standard"])
def test_retired_selection_or_profile_never_prepares_native_files(tmp_path, monkeypatch, profile):
    def forbidden(*args, **kwargs):
        pytest.fail("Rejected character selection prepared native files")
    monkeypatch.setattr(renderer_selection, "prepare_renderer_selection", forbidden)
    model = tmp_path / ("IceGirl.model3.json" if profile is None else "Witch.model3.json")
    choice = {"backend": "legacy"} if profile is None else native(tmp_path, profile=profile)
    with pytest.raises(ModelValidationError):
        file_worker._validate_selection_model(model, choice)


@pytest.mark.parametrize("profile", [None, "standard"])
def test_paired_save_rejects_before_creating_or_changing_state(tmp_path, monkeypatch, profile):
    root = tmp_path / "data"
    root.mkdir()
    previous = b"unknown preserved bytes"
    (root / "setup-progress.json").write_bytes(previous)
    def forbidden(*args, **kwargs):
        pytest.fail("Rejected paired save reached source or renderer admission")
    monkeypatch.setattr(import_store, "admit_imported_avatar", forbidden)
    monkeypatch.setattr(renderer_selection, "prepare_renderer_selection", forbidden)
    model = tmp_path / ("IceGirl.model3.json" if profile is None else "Witch.model3.json")
    choice = {"backend": "legacy"} if profile is None else native(tmp_path, profile=profile)
    with pytest.raises(ModelValidationError):
        selection_store.save_avatar_settings(root, model, choice)
    assert {path.name: path.read_bytes() for path in root.iterdir()} == {"setup-progress.json": previous}


def test_retired_load_never_recovers_cache_or_starts_a_file_or_native_worker(tmp_path):
    calls = []
    def forbidden(*args, **kwargs):
        calls.append(args)
        pytest.fail("Retired load reached file or native work")
    cache = tmp_path / "cache"
    job = loading.AvatarLoadJob(tmp_path / "IceGirl.model3.json", cache,
                               file_task_factory=forbidden, preflight_factory=forbidden)
    try:
        job.thread.join(2)
        assert job.finished and job.stopped
        assert job.result == loading.AvatarLoadResult(False, "invalid_model")
        assert not calls and not cache.exists() and job.take() is None
    finally:
        assert job.close()


def test_default_discovery_filters_mixed_folder_candidates_and_preserves_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("Witch.model3.json", "魔女.model3.json", "IceGirl.model3.json", "Hiyori.model3.json"):
        (source / name).write_bytes(b"{}")
    before = {path.name: path.read_bytes() for path in source.iterdir()}
    discovered = _default_discover(source)
    assert discovered == {"source": str(source), "kind": "folder",
                          "candidates": ["Witch.model3.json", "魔女.model3.json"]}
    assert {path.name: path.read_bytes() for path in source.iterdir()} == before


def test_witch_source_redirected_to_retired_descriptor_never_reaches_native_work(tmp_path):
    operations, native_calls = [], []
    descriptor = ModelDescriptor(tmp_path / "IceGirl.model3.json", (), (), (), (), ())
    def file_task(operation, args, *, timeout):
        operations.append(operation)
        assert operation in ("recover", "validate")
        value = RecoveryReport() if operation == "recover" else descriptor
        return SimpleNamespace(result=SimpleNamespace(valid=True, code="ok", value=value),
                               stopped=True, poll=lambda: True, cancel=lambda: None,
                               close=lambda **kwargs: True)
    def native(*args, **kwargs):
        native_calls.append(args)
        pytest.fail("Retired resolved descriptor reached native work")
    job = loading.AvatarLoadJob(tmp_path / "Witch.model3.json", tmp_path / "cache",
                               file_task_factory=file_task, preflight_factory=native)
    try:
        job.thread.join(2)
        assert job.finished and job.stopped
        assert job.result == loading.AvatarLoadResult(False, "invalid_model")
        assert operations == ["recover", "validate"] and not native_calls
        assert job.take() is None and not (tmp_path / "cache").exists()
    finally:
        assert job.close()


def test_default_discovery_of_retired_only_folder_reports_invalid_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "IceGirl.model3.json").write_bytes(b"{}")
    with pytest.raises(import_store.AvatarImportError) as caught:
        _default_discover(source)
    assert caught.value.code == "invalid_source"
    assert (source / "IceGirl.model3.json").read_bytes() == b"{}"


def test_default_import_rejects_retired_candidate_before_source_or_storage(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Retired candidate reached the generic importer")
    monkeypatch.setattr(import_store, "import_avatar", forbidden)
    with pytest.raises(ModelValidationError):
        _default_import(tmp_path / "data", tmp_path / "source", "witch/IceGirl.model3.json")
    assert not (tmp_path / "data").exists()


def test_default_import_delegates_explicit_witch_candidate_and_cancellation(tmp_path, monkeypatch):
    calls, token, expected = [], Event(), {"owned": "fixture"}
    def importer(*args, **kwargs):
        calls.append((args, kwargs))
        return deepcopy(expected)
    monkeypatch.setattr(import_store, "import_avatar", importer)
    actual = _default_import(tmp_path / "data", tmp_path / "source", "魔女/魔女.model3.json", cancelled=token)
    assert actual == expected
    assert calls == [((tmp_path / "data", tmp_path / "source", "魔女/魔女.model3.json"), {"cancelled": token})]


def test_default_managed_validation_rejects_retired_name_before_receipt_reads(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Retired validation read managed state")
    monkeypatch.setattr(import_store, "admit_imported_avatar", forbidden)
    selected = tmp_path / "avatar-imports" / ("a" * 32) / "content" / "IceGirl.model3.json"
    outcome = _run_operation(tmp_path, time.monotonic, (None,) * 5, "validate",
        {"model_path": str(selected), "renderer": {"backend": "legacy"}}, Event(), ())
    assert outcome.code == "INVALID_MODEL" and outcome.value is None and not outcome.owners
    assert not (tmp_path / "avatar-imports").exists()
