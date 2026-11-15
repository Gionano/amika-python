"""Paired selection transactions use synthetic models and isolated local paths."""

import base64
from contextlib import contextmanager
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import struct
import sys
import threading
import zlib

import pytest

from amika.avatar import renderer_selection as preferences, selection_store as store
from amika.core import files
from amika.core.paths import AppPaths
from amika.setup.progress import SetupProgress, _encode_progress


@pytest.fixture
def model(tmp_path):
    directory = tmp_path / "explicit-model"
    directory.mkdir()
    (directory / "model.moc3").write_bytes(b"MOC3 synthetic")
    (directory / "texture.png").write_bytes(b"synthetic texture metadata fixture")
    selected = directory / "Witch.model3.json"
    selected.write_bytes(b"\xef\xbb\xbf" + json.dumps({"Version": 3,
        "FileReferences": {"Moc": "model.moc3", "Textures": ["texture.png"]}},
        indent=2).encode("utf-8"))
    return selected


def _native(tmp_path):
    return {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": None, "bank": None,
        "framing": {"profile": "witch", "body_mode": "full", "show_wings": True}}


@pytest.fixture
def native_pins(monkeypatch):
    from amika.avatar import native_core_admission, native_shaders

    @contextmanager
    def pin(*_):
        yield

    monkeypatch.setattr(native_core_admission, "pin_admitted_core", pin)
    monkeypatch.setattr(native_shaders, "pin_shaders", pin)


def _images(model, selected=None):
    progress = {"schemaVersion": 1, "language": "en", "avatarPath": str(model),
        "completedSteps": ["language", "avatar", "chat"]}
    return {"setup-progress.json": _encode_progress(progress),
        "avatar-renderer.json": preferences._encode_renderer(selected or {"backend": "legacy"})}


def _state(root):
    return {path.name: path.read_bytes() for path in root.iterdir() if path.is_file()}


class Interrupted(BaseException):
    pass


def _interrupt_pair(root, images, phase, *, error=Interrupted):
    def interrupt(observed):
        if observed == phase:
            raise error("synthetic interruption")

    transaction = store.AvatarSelectionTransaction(root, crash_hook=interrupt)
    with pytest.raises(error), transaction.locks():
        transaction.recover_locked()
        transaction.commit_locked(images)
    return transaction


def test_initial_paired_read_is_inert_and_owns_independent_default_values(tmp_path, monkeypatch):
    root = tmp_path / "nonexistent"
    monkeypatch.setattr(preferences, "prepare_renderer_selection",
        lambda *_: pytest.fail("Read admitted native assets"))
    first = store.read_avatar_settings(root)
    second = store.read_avatar_settings(root)
    assert first == second and set(first) == {"avatar_path", "renderer", "revision", "progress"}
    assert first["avatar_path"] == "" and first["renderer"] == {"backend": "legacy"}
    assert len(first["revision"]) == 64 and not root.exists()
    first["progress"]["completedSteps"].append("chat")
    assert second["progress"]["completedSteps"] == []


@pytest.mark.parametrize("root", ["relative", "../escape", "C:\\", "C:\\data\\..\\escape", False, 17])
def test_invalid_data_roots_reject_before_creating_state(root):
    with pytest.raises((ValueError, TypeError)):
        store.read_avatar_settings(root)


def test_pathlike_root_uses_fspath_instead_of_object_repr(tmp_path):
    class ExplicitPath:
        def __fspath__(self):
            return str(tmp_path / "data")

    assert store.read_avatar_settings(ExplicitPath())["avatar_path"] == ""
    assert not (tmp_path / "data").exists()


def test_pair_save_validates_model_and_retains_exact_legacy_formats(tmp_path, model):
    root = tmp_path / "data"
    before = _state(model.parent)
    initial = store.read_avatar_settings(root)
    saved = store.save_avatar_settings(root, model, {"backend": "legacy"}, initial["revision"])
    assert saved == store.read_avatar_settings(root)
    assert saved["avatar_path"] == str(model) and saved["progress"]["completedSteps"] == ["avatar"]
    assert saved["revision"] != initial["revision"]
    assert _state(model.parent) == before
    assert set(_state(root)) == {"setup-progress.json", "avatar-renderer.json"}
    assert json.loads((root / "setup-progress.json").read_bytes()) == saved["progress"]
    assert json.loads((root / "avatar-renderer.json").read_bytes()) == {
        "version": 1, "selection": saved["renderer"]}


def test_unrelated_progress_edits_never_conflict_avatar_draft(tmp_path, model):
    root = tmp_path / "data"
    initial = store.read_avatar_settings(root)
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    progress.complete("chat")
    assert store.read_avatar_settings(root)["revision"] == initial["revision"]
    saved = store.save_avatar_settings(root, model, {"backend": "legacy"}, initial["revision"])
    assert saved["progress"] == {"schemaVersion": 1, "language": "en", "avatarPath": str(model),
        "completedSteps": ["language", "chat", "avatar"]}


def test_stale_draft_conflict_preserves_durable_pair_and_source(tmp_path, model, native_pins):
    root = tmp_path / "data"
    initial = store.read_avatar_settings(root)
    first = store.save_avatar_settings(root, model, {"backend": "legacy"}, initial["revision"])
    before = _state(root)
    with pytest.raises(store.AvatarSelectionConflict) as error:
        store.save_avatar_settings(root, model, _native(tmp_path), initial["revision"])
    assert error.value.code == "CONFLICT"
    assert _state(root) == before and store.read_avatar_settings(root) == first


@pytest.mark.parametrize("expected", [False, 1, "", "a" * 63, "A" * 64, "x" * 64, "a" * 65])
def test_invalid_cas_tokens_reject_before_native_preparation(tmp_path, model, expected, monkeypatch):
    monkeypatch.setattr(preferences, "prepare_renderer_selection", lambda *_: pytest.fail("Prepared invalid CAS"))
    with pytest.raises(ValueError, match="revision"):
        store.save_avatar_settings(tmp_path / "data", model, {"backend": "legacy"}, expected)
    assert not (tmp_path / "data").exists()


def test_minimum_utf8_progress_byte_limit_precedes_all_filesystem_admission(tmp_path, monkeypatch):
    from amika.avatar import import_store

    name = "Witch.model3.json"
    anchor = tmp_path.anchor
    # This synthetic 4095-character absolute path exceeds the persisted UTF-8
    # receipt limit. No filesystem operation may reach its deliberately long name.
    selected = Path(anchor) / ("\U0001f642" * (4094 - len(anchor) - len(name))) / name
    assert len(str(selected)) == 4095

    def forbidden(*_, **__):
        pytest.fail("Oversized minimum progress reached filesystem admission")

    monkeypatch.setattr(import_store, "admit_imported_avatar", forbidden)
    monkeypatch.setattr(preferences, "prepare_renderer_selection", forbidden)
    monkeypatch.setattr(store, "validate_model", forbidden)
    for name in ("stat", "lstat", "resolve", "exists", "open"):
        monkeypatch.setattr(Path, name, forbidden)
    with pytest.raises(ValueError, match="progress exceeds its limit"):
        store.save_avatar_settings(tmp_path / "data", selected, {"backend": "legacy"})


def test_failed_model_validation_does_not_touch_active_pair(tmp_path, model):
    root = tmp_path / "data"
    saved = store.save_avatar_settings(root, model, {"backend": "legacy"})
    before = _state(root)
    (model.parent / "model.moc3").unlink()
    with pytest.raises((ValueError, OSError)):
        store.save_avatar_settings(root, model, {"backend": "legacy"}, saved["revision"])
    assert _state(root) == before


def test_changed_pair_retires_only_start_and_same_semantic_pair_keeps_it(tmp_path, model, native_pins):
    root = tmp_path / "data"
    first = store.save_avatar_settings(root, model, {"backend": "legacy"})
    progress = SetupProgress(AppPaths(root))
    for step in ("chat", "privacy", "start"):
        progress.complete(step)
    renderer = root / "avatar-renderer.json"
    renderer.write_text(json.dumps(json.loads(renderer.read_bytes()), indent=2), encoding="utf-8")
    same = store.save_avatar_settings(root, model, {"backend": "legacy"}, first["revision"])
    assert same["progress"]["completedSteps"] == ["avatar", "chat", "privacy", "start"]
    changed = store.save_avatar_settings(root, model, _native(tmp_path), same["revision"])
    assert changed["progress"]["completedSteps"] == ["avatar", "chat", "privacy"]
    assert changed["renderer"]["framing"]["body_mode"] == "full"


@pytest.mark.parametrize("phase", ["prepared", "avatar-renderer.json", "setup-progress.json", "committed", "cleaned"])
@pytest.mark.parametrize("initially_saved", [False, True])
def test_interrupted_pair_recovers_exact_before_or_complete_after(tmp_path, model, phase, initially_saved):
    root = tmp_path / "data"
    root.mkdir()
    if initially_saved:
        SetupProgress(AppPaths(root)).complete("language", language="id")
        preferences.save_renderer_selection(root, {"backend": "legacy"})
    before = store.read_avatar_settings(root)
    before_bytes = _state(root)
    transaction = _interrupt_pair(root, _images(model), phase)
    recovered = store.read_avatar_settings(root)
    if phase in ("committed", "cleaned"):
        assert recovered["avatar_path"] == str(model) and recovered["progress"]["language"] == "en"
    else:
        assert recovered == before and _state(root) == before_bytes
    assert not transaction.journal.exists()
    assert not any(path.name.endswith(".lock") for path in root.iterdir())


@pytest.mark.parametrize("phase", ["prepared", "avatar-renderer.json", "setup-progress.json"])
def test_caught_failure_rolls_back_before_returning(tmp_path, model, phase):
    root = tmp_path / "data"
    root.mkdir()
    before = store.read_avatar_settings(root)
    transaction = _interrupt_pair(root, _images(model), phase, error=RuntimeError)
    assert store.read_avatar_settings(root) == before and not transaction.journal.exists()


@pytest.mark.parametrize("reader", [store.read_avatar_settings,
    lambda root: SetupProgress(AppPaths(root)).read(), preferences.read_renderer_selection])
def test_legacy_readers_recover_prepared_pair_before_reading(tmp_path, model, reader):
    root = tmp_path / "data"
    root.mkdir()
    transaction = _interrupt_pair(root, _images(model), "setup-progress.json")
    reader(root)
    assert not transaction.journal.exists()
    assert store.read_avatar_settings(root)["avatar_path"] == ""
    assert not list(root.iterdir())


@pytest.mark.parametrize("writer", [
    lambda root: SetupProgress(AppPaths(root)).complete("chat"),
    lambda root: SetupProgress(AppPaths(root)).invalidate("avatar"),
    lambda root: preferences.save_renderer_selection(root, {"backend": "legacy"}),
])
def test_legacy_writers_recover_partial_pair_before_editing(tmp_path, model, writer):
    root = tmp_path / "data"
    root.mkdir()
    transaction = _interrupt_pair(root, _images(model), "avatar-renderer.json")
    writer(root)
    assert not transaction.journal.exists()
    assert store.read_avatar_settings(root)["avatar_path"] == ""


@pytest.mark.parametrize("phase", ["avatar-renderer.json", "setup-progress.json", "committed"])
@pytest.mark.parametrize("name", ["setup-progress.json", "avatar-renderer.json"])
def test_unknown_external_bytes_block_recovery_and_remain_unchanged(tmp_path, model, phase, name):
    root = tmp_path / "data"
    root.mkdir()
    transaction = _interrupt_pair(root, _images(model), phase)
    target = root / name
    target.write_bytes(b"unfamiliar bytes must survive")
    before = _state(root)
    with pytest.raises(store.AvatarSelectionRecoveryRequired) as error:
        store.read_avatar_settings(root)
    assert error.value.code == "RECOVERY_REQUIRED" and _state(root) == before
    assert transaction.journal.exists()


@pytest.mark.parametrize("raw", [b"", b"not json", b"[]", b'{"format":true}',
    b'{"format":1,"format":1,"state":"prepared","files":{}}', b"\xff"])
def test_malformed_journal_is_preserved_without_partial_cleanup(tmp_path, raw):
    root = tmp_path / "data"
    root.mkdir()
    journal = root / "avatar-selection-transaction.json"
    journal.write_bytes(raw)
    before = _state(root)
    with pytest.raises(store.AvatarSelectionRecoveryRequired):
        store.read_avatar_settings(root, explicit_recovery=True)
    assert _state(root) == before


@pytest.mark.parametrize("damage", ["unknown_file", "extra", "invalid_base64", "oversized_image", "invalid_after"])
def test_malformed_journal_records_cannot_choose_destinations_or_publish_bytes(tmp_path, model, damage):
    root = tmp_path / "data"
    root.mkdir()
    transaction = _interrupt_pair(root, _images(model), "prepared")
    value = json.loads(transaction.journal.read_bytes())
    if damage == "unknown_file":
        value["files"]["../outside"] = value["files"].pop("avatar-renderer.json")
    elif damage == "extra":
        value["files"]["setup-progress.json"]["path"] = "../outside"
    elif damage == "invalid_base64":
        value["files"]["setup-progress.json"]["after"] = "!!!!"
    elif damage == "oversized_image":
        value["files"]["setup-progress.json"]["before"] = base64.b64encode(b" " * (16 * 1024 + 1)).decode()
    else:
        value["files"]["setup-progress.json"]["after"] = base64.b64encode(b"{}").decode()
    transaction.journal.write_text(json.dumps(value), encoding="utf-8")
    before = _state(root)
    with pytest.raises(store.AvatarSelectionRecoveryRequired):
        store.read_avatar_settings(root)
    assert _state(root) == before


def test_pair_can_explicitly_replace_corrupt_renderer_and_rollback_its_exact_bytes(tmp_path, model):
    root = tmp_path / "data"
    root.mkdir()
    renderer = root / "avatar-renderer.json"
    renderer.write_bytes(b"legacy corrupt input preserved for rollback")
    original = renderer.read_bytes()
    _interrupt_pair(root, _images(model), "setup-progress.json")
    SetupProgress(AppPaths(root)).read()
    assert renderer.read_bytes() == original
    saved = store.save_avatar_settings(root, model, {"backend": "legacy"})
    assert saved == store.read_avatar_settings(root)


def test_paired_read_blocks_during_writer_instead_of_combining_commits(tmp_path, model):
    root = tmp_path / "data"
    root.mkdir()
    entered, release = threading.Event(), threading.Event()
    failures = []

    def hook(phase):
        if phase == "avatar-renderer.json":
            entered.set()
            if not release.wait(5):
                raise RuntimeError("Fixture writer release timed out")

    def save():
        try:
            transaction = store.AvatarSelectionTransaction(root, crash_hook=hook)
            with transaction.locks():
                transaction.commit_locked(_images(model))
        except BaseException as error:
            failures.append(error)

    owner = threading.Thread(target=save)
    owner.start()
    try:
        assert entered.wait(5)
        with pytest.raises(files.StorageError) as error:
            store.read_avatar_settings(root)
        assert error.value.code == "LOCK_BUSY"
    finally:
        release.set()
        owner.join(5)
    assert not owner.is_alive() and failures == []
    assert store.read_avatar_settings(root)["avatar_path"] == str(model)


def test_dead_process_lock_requires_explicit_recovery_of_recorded_pair(tmp_path, model):
    root = tmp_path / "data"
    root.mkdir()
    # Arguments carry literal paths. No shell expansion or external state is used.
    source = """
import os, sys
from amika.avatar.selection_store import AvatarSelectionTransaction
from amika.avatar.renderer_selection import _encode_renderer
from amika.setup.progress import _encode_progress
root, model = sys.argv[1:]
def crash(phase):
    if phase == 'avatar-renderer.json':
        os._exit(7)
transaction = AvatarSelectionTransaction(root, crash_hook=crash)
images = {'setup-progress.json': _encode_progress({'schemaVersion': 1,
    'language': 'en', 'avatarPath': model, 'completedSteps': ['avatar']}),
    'avatar-renderer.json': _encode_renderer({'backend':'legacy'})}
with transaction.locks():
    transaction.commit_locked(images)
"""
    environment = {**os.environ, "PYTHONPATH": str(Path(__file__).parents[1] / "src")}
    completed = subprocess.run([sys.executable, "-c", source, str(root), str(model)],
        env=environment, capture_output=True, timeout=15, check=False)
    assert completed.returncode == 7 and completed.stderr == b""
    before = _state(root)
    with pytest.raises(files.StorageError) as error:
        store.read_avatar_settings(root)
    assert error.value.code == "LOCK_BUSY" and _state(root) == before
    recovered = store.read_avatar_settings(root, explicit_recovery=True)
    assert recovered["avatar_path"] == "" and list(root.iterdir()) == []


def test_explicit_recovery_refuses_live_and_unknown_lock_owners(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    owner = root / "avatar-selection.lock"
    owner.write_bytes(json.dumps({"format": 1, "pid": os.getpid(), "token": "a" * 32}).encode())
    before = owner.read_bytes()
    with pytest.raises(files.StorageError) as error:
        store.read_avatar_settings(root, explicit_recovery=True)
    assert error.value.code == "LOCK_BUSY" and owner.read_bytes() == before
    owner.write_bytes(b"unknown lock owner")
    with pytest.raises(files.StorageError) as error:
        store.read_avatar_settings(root, explicit_recovery=True)
    assert error.value.code == "LOCK_UNKNOWN" and owner.read_bytes() == b"unknown lock owner"


@pytest.mark.parametrize("name", ["setup-progress.json", "avatar-renderer.json", "avatar-selection-transaction.json"])
def test_hardlinked_selection_files_are_preserved_and_never_followed(tmp_path, name):
    root = tmp_path / "data"
    root.mkdir()
    target = tmp_path / "outside-fixture"
    target.write_bytes(b"outside fixture untouched")
    os.link(target, root / name)
    with pytest.raises(store.AvatarSelectionRecoveryRequired):
        store.read_avatar_settings(root)
    assert target.read_bytes() == b"outside fixture untouched"
    assert (root / name).stat().st_nlink == 2


def test_oversized_journal_cannot_trigger_recovery(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    journal = root / "avatar-selection-transaction.json"
    journal.write_bytes(b" " * (store.JOURNAL_LIMIT + 1))
    original = journal.read_bytes()
    with pytest.raises(store.AvatarSelectionRecoveryRequired):
        store.read_avatar_settings(root)
    assert journal.read_bytes() == original


@pytest.mark.skipif(os.name != "nt", reason="Windows directory sharing contract")
def test_mutable_directory_pin_allows_atomic_children_and_denies_root_replacement(tmp_path):
    root = tmp_path / "data"
    replacement = tmp_path / "moved-data"
    transaction = store.AvatarSelectionTransaction(root)
    with transaction.locks():
        files.atomic_write(root / "fixture-data", b"first durable image")
        files.atomic_write(root / "fixture-data", b"second durable image")
        with pytest.raises(OSError):
            root.rename(replacement)
        assert (root / "fixture-data").read_bytes() == b"second durable image"
    assert root.exists() and not replacement.exists()


def test_replaced_node_between_lstat_and_open_is_rejected_by_pinned_read(tmp_path, monkeypatch):
    root = tmp_path / "data"
    root.mkdir()
    renderer = root / "avatar-renderer.json"
    renderer.write_bytes(preferences._encode_renderer({"backend": "legacy"}))
    outside = tmp_path / "outside-fixture"
    outside.write_bytes(b"unknown linked bytes")
    original = store._checked_node
    checks = 0

    def replace_after_check(path):
        nonlocal checks
        original(path)
        if path == renderer:
            checks += 1
            if checks == 2:
                renderer.unlink()
                os.link(outside, renderer)

    monkeypatch.setattr(store, "_checked_node", replace_after_check)
    with pytest.raises(store.AvatarSelectionRecoveryRequired):
        store.read_avatar_settings(root)
    assert outside.read_bytes() == b"unknown linked bytes" and renderer.stat().st_nlink == 2


def test_changed_handle_identity_during_bounded_read_is_rejected(tmp_path, monkeypatch):
    path = tmp_path / "stored-fixture"
    path.write_bytes(b"bounded fixture")
    original = store._identity
    calls = 0

    def changed(info):
        nonlocal calls
        calls += 1
        return (*original(info), calls)

    monkeypatch.setattr(store, "_identity", changed)
    with pytest.raises(files.StorageError):
        store._read_file(path, 1024)
    assert path.read_bytes() == b"bounded fixture"


def _import_managed(root, model):
    from amika.avatar.import_store import import_avatar

    def chunk(kind, data):
        return struct.pack("!I", len(data)) + kind + data + struct.pack("!I", zlib.crc32(kind + data))

    png = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!IIBBBBB", 2, 2, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress((b"\0" + b"\xff\0\0\xff" * 2) * 2)) + chunk(b"IEND", b""))
    (model.parent / "texture.png").write_bytes(png)
    return Path(import_avatar(root, model.parent, model.name)["model_path"])


def test_incomplete_managed_import_cannot_replace_active_pair(tmp_path, model):
    root = tmp_path / "data"
    saved = store.save_avatar_settings(root, model, {"backend": "legacy"})
    incomplete = root / "avatar-imports" / ("a" * 32) / "content"
    incomplete.mkdir(parents=True)
    for source in model.parent.iterdir():
        (incomplete / source.name).write_bytes(source.read_bytes())
    before = _state(root)
    with pytest.raises(ValueError) as error:
        store.save_avatar_settings(root, incomplete / model.name, {"backend": "legacy"}, saved["revision"])
    assert getattr(error.value, "code", None) == "invalid_model"
    assert _state(root) == before and store.read_avatar_settings(root) == saved
    assert not (incomplete.parent / "receipt.json").exists()
    assert not (incomplete.parent / "original-model3.json").exists()


@pytest.mark.parametrize("damage", ["receipt_missing", "receipt_corrupt", "backup_missing", "backup_changed",
    "moc_changed", "texture_changed", "unknown_file"])
def test_tampered_saved_managed_import_is_rejected_without_losing_replacement_path(tmp_path, model, damage):
    root = tmp_path / "data"
    managed = _import_managed(root, model)
    saved = store.save_avatar_settings(root, managed, {"backend": "legacy"})
    assert store.read_avatar_settings(root) == saved
    directory = managed.parent.parent
    if damage == "receipt_missing":
        (directory / "receipt.json").unlink()
    elif damage == "receipt_corrupt":
        (directory / "receipt.json").write_bytes(b"invalid receipt")
    elif damage == "backup_missing":
        (directory / "original-model3.json").unlink()
    elif damage == "backup_changed":
        (directory / "original-model3.json").write_bytes(b"changed backup")
    elif damage == "moc_changed":
        (managed.parent / "model.moc3").write_bytes(b"MOC3 tampered")
    elif damage == "texture_changed":
        texture = managed.parent / "texture.png"
        raw = texture.read_bytes()
        texture.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    else:
        (directory / "unknown-file").write_bytes(b"preserve unknown import bytes")
    before = _state(root)
    broken = {path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*") if path.is_file()}
    with pytest.raises(ValueError) as error:
        store.read_avatar_settings(root)
    assert getattr(error.value, "code", None) == "invalid_model"
    with pytest.raises(ValueError):
        store.save_avatar_settings(root, managed, {"backend": "legacy"}, saved["revision"])
    assert _state(root) == before
    # Legacy receipt/preferences readers remain available for explicit repair.
    assert SetupProgress(AppPaths(root)).read() == saved["progress"]
    assert preferences.read_renderer_selection(root) == saved["renderer"]
    replacement = store.save_avatar_settings(root, model, {"backend": "legacy"}, saved["revision"])
    assert replacement["avatar_path"] == str(model) and store.read_avatar_settings(root) == replacement
    assert broken == {path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*") if path.is_file()}


def test_legacy_receipt_of_unpublished_import_is_not_an_admitted_loaded_choice(tmp_path, model):
    root = tmp_path / "data"
    incomplete = root / "avatar-imports" / ("a" * 32) / "content"
    incomplete.mkdir(parents=True)
    for source in model.parent.iterdir():
        (incomplete / source.name).write_bytes(source.read_bytes())
    progress = SetupProgress(AppPaths(root))
    progress.complete("avatar", avatarPath=str(incomplete / model.name))
    before = _state(root)
    assert progress.read()["avatarPath"] == str(incomplete / model.name)
    with pytest.raises(ValueError) as error:
        store.read_avatar_settings(root)
    assert getattr(error.value, "code", None) == "invalid_model" and _state(root) == before


def test_legacy_renderer_only_save_preserves_missing_progress_and_unrelated_receipts(tmp_path):
    root = tmp_path / "data"
    preferences.save_renderer_selection(root, {"backend": "legacy"})
    assert set(_state(root)) == {"avatar-renderer.json"}
    progress = SetupProgress(AppPaths(root))
    progress.complete("language", language="en")
    progress.complete("chat")
    before = (root / "setup-progress.json").read_bytes()
    preferences.save_renderer_selection(root, {"backend": "legacy"})
    assert (root / "setup-progress.json").read_bytes() == before


def test_legacy_progress_edits_do_not_decode_or_overwrite_corrupt_renderer(tmp_path):
    root = tmp_path / "data"
    root.mkdir()
    renderer = root / "avatar-renderer.json"
    renderer.write_bytes(b"retain unrelated corrupt renderer")
    progress = SetupProgress(AppPaths(root))
    progress.complete("chat")
    assert progress.read()["completedSteps"] == ["chat"]
    assert renderer.read_bytes() == b"retain unrelated corrupt renderer"


def test_expression_bank_selection_uses_only_the_admitted_manifest(tmp_path, model, native_pins):
    from amika.avatar import bank_assets
    from amika.avatar.emotion_banks import BANK_MAPPING
    bank = tmp_path / "bank"
    bank.mkdir()
    neutral = {"id": "neutral", "file": "neutral.exp3.json", "weight": 1}
    banks = {name: {"expressions": [neutral], "motions": []} for name in set(BANK_MAPPING.values())}
    banks["__idle__"] = {"expressions": [], "motions": []}
    (bank / "banks.json").write_text(json.dumps({"version": 1, "banks": banks}), encoding="utf-8")
    (bank / "effects.json").write_text(json.dumps({"version": 1, "effects": {}}), encoding="utf-8")
    (bank / "neutral.exp3.json").write_text(json.dumps({"Type": "Live2D Expression", "Parameters": [
        {"Id": "ParamEyeLOpen", "Value": 1, "Blend": "Overwrite"}]}), encoding="utf-8")
    data = json.loads(model.read_text(encoding="utf-8-sig"))
    data["FileReferences"]["Expressions"] = [{"Name": "neutral", "File": "../bank/neutral.exp3.json"}]
    model.write_bytes(b"\xef\xbb\xbf" + json.dumps(data, indent=2).encode("utf-8"))
    original = model.read_bytes()
    selected = _native(tmp_path)
    selected["bank_directory"] = str(bank)
    selected["bank"] = bank_assets.bank_selection_to_wire(bank_assets.prepare_bank_selection(bank))
    saved = store.save_avatar_settings(tmp_path / "data", model, selected)
    assert saved["renderer"] == selected and model.read_bytes() == original
    changed = deepcopy(selected)
    (bank / "neutral.exp3.json").write_bytes(b"changed bank")
    before = _state(tmp_path / "data")
    with pytest.raises(ValueError):
        store.save_avatar_settings(tmp_path / "data", model, changed, saved["revision"])
    assert _state(tmp_path / "data") == before
