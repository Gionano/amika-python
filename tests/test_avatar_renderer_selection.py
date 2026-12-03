"""Explicit renderer preferences with synthetic files and no native execution."""

from collections.abc import Mapping
from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
from types import MappingProxyType

import pytest

from amika.avatar import bank_assets, renderer_selection as preferences
from amika.avatar.emotion_banks import BANK_MAPPING
from amika.core import files


def native_selection(tmp_path, *, bank=False):
    directory = tmp_path / "bank" if bank else None
    return {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": str(directory) if directory is not None else None,
        "bank": None, "framing": {"profile": "standard", "show_wings": True, "body_mode": "full"}}


def manifest(directory):
    records = (bank_assets.BankFile("banks.json", 2, "b" * 64),
        bank_assets.BankFile("effects.json", 2, "c" * 64))
    value = bank_assets.BankSelection(directory, records, bank_assets._manifest_hash(records))
    return bank_assets.bank_selection_to_wire(value)


@pytest.fixture
def synthetic_bank(tmp_path):
    directory = tmp_path / "bank"
    directory.mkdir()
    expression = {"id": "neutral", "file": "neutral.exp3.json", "weight": 1}
    documents = {"banks.json": {"version": 1, "banks": {
        name: {"expressions": [expression], "motions": []} for name in set(BANK_MAPPING.values())}},
        "effects.json": {"version": 1, "effects": {}},
        "neutral.exp3.json": {"Type": "Live2D Expression", "Parameters": [
            {"Id": "ParamEyeLOpen", "Value": 1, "Blend": "Overwrite"}]}}
    documents["banks.json"]["banks"]["__idle__"] = {"expressions": [], "motions": []}
    for name, value in documents.items():
        (directory / name).write_text(json.dumps(value), encoding="utf-8")
    return directory


@pytest.fixture
def native_pins(monkeypatch):
    from amika.avatar import native_core_admission, native_shaders
    calls = []

    @contextmanager
    def core(dll, digest, exports):
        calls.append(("core_enter", dll, digest, exports))
        try:
            yield
        finally:
            calls.append(("core_exit",))

    @contextmanager
    def shaders(directory):
        calls.append(("shaders_enter", directory))
        try:
            yield
        finally:
            calls.append(("shaders_exit",))

    monkeypatch.setattr(native_core_admission, "pin_admitted_core", core)
    monkeypatch.setattr(native_shaders, "pin_shaders", shaders)
    return calls


def test_pure_selection_never_searches_files_and_returns_independent_data(tmp_path, monkeypatch):
    selected = native_selection(tmp_path, bank=True)
    selected["bank"] = manifest(tmp_path / "bank")
    frozen = MappingProxyType({**selected, "framing": MappingProxyType(selected["framing"])})

    def unavailable(*args, **kwargs):
        pytest.fail("Pure renderer admission attempted filesystem access")

    for method in ("resolve", "stat", "exists", "open", "is_dir", "is_file"):
        monkeypatch.setattr(Path, method, unavailable)
    admitted = preferences.renderer_selection(frozen)
    assert isinstance(frozen, Mapping) and admitted == selected
    admitted["framing"]["show_wings"] = False
    admitted["bank"]["files"][0]["sha256"] = "d" * 64
    assert selected["framing"]["show_wings"]
    assert selected["bank"]["files"][0]["sha256"] == "b" * 64
    assert preferences.renderer_selection() == {"backend": "legacy"}


@pytest.mark.parametrize("value", [False, True, 7, "legacy", [], {"backend": "unknown"},
    {"backend": "legacy", "core_dll": "unselected"}, {"backend": "native-core"},
    {"backend": "legacy", "graphics": "legacy"}, {"backend": "legacy", "graphics": False},
    {"backend": "legacy", "graphics": "software", "dll": "unselected"}])
def test_unknown_or_incomplete_selection_rejects_without_assets(value):
    with pytest.raises(ValueError):
        preferences.renderer_selection(value)


@pytest.mark.parametrize("key", ["core_dll", "core_sha256", "shader_dir", "bank_directory", "bank", "framing"])
def test_native_selection_rejects_missing_fields(tmp_path, key):
    selected = native_selection(tmp_path)
    del selected[key]
    with pytest.raises(ValueError):
        preferences.renderer_selection(selected)


@pytest.mark.parametrize("value", [None, False, 1, "", "a" * 63, "a" * 65, "A" * 64, "g" * 64])
def test_reviewed_hash_requires_exact_lowercase_sha256(tmp_path, value):
    selected = native_selection(tmp_path)
    selected["core_sha256"] = value
    with pytest.raises(ValueError, match="reviewed Core SHA256"):
        preferences.renderer_selection(selected)


@pytest.mark.parametrize("key", ["core_dll", "shader_dir", "bank_directory"])
@pytest.mark.parametrize("value", [False, 1, "", "relative", "../outside", "bad\0path", "\ud800"])
def test_paths_are_bounded_explicit_absolute_utf8(tmp_path, key, value):
    selected = native_selection(tmp_path)
    selected[key] = value
    with pytest.raises(ValueError):
        preferences.renderer_selection(selected)


def test_parent_segments_and_excessive_path_bytes_reject(tmp_path):
    selected = native_selection(tmp_path)
    for path in (str(tmp_path / ".." / "outside"), str(tmp_path / ("a" * 32769))):
        selected["core_dll"] = path
        with pytest.raises(ValueError):
            preferences.renderer_selection(selected)


def test_paths_normalize_lexically_before_bank_directory_matching(tmp_path):
    selected = native_selection(tmp_path, bank=True)
    selected["bank_directory"] = (tmp_path / "bank").as_posix() + "/"
    selected["bank"] = manifest(tmp_path / "bank")
    value = preferences.renderer_selection(selected)
    assert value["bank_directory"] == str(tmp_path / "bank")


@pytest.mark.parametrize("value", [None, [], {}, {"profile": "standard", "show_wings": True},
    {"profile": "unknown", "show_wings": True, "body_mode": "full"},
    {"profile": "standard", "show_wings": 1, "body_mode": "full"},
    {"profile": "standard", "show_wings": True, "body_mode": "unknown"},
    {"profile": "standard", "show_wings": True, "body_mode": "full", "extra": False}])
def test_framing_controls_use_exact_bounded_choices(tmp_path, value):
    selected = native_selection(tmp_path)
    selected["framing"] = value
    with pytest.raises(ValueError, match="avatar controls"):
        preferences.renderer_selection(selected)


@pytest.mark.parametrize("profile", ["standard", "witch"])
@pytest.mark.parametrize("wings", [False, True])
@pytest.mark.parametrize("body", ["full", "half"])
def test_all_explicit_framing_choices_admit(tmp_path, profile, wings, body):
    selected = native_selection(tmp_path)
    selected["framing"] = {"profile": profile, "show_wings": wings, "body_mode": body}
    assert preferences.renderer_selection(selected) == selected


@pytest.mark.parametrize("problem", ["array", "wrong_directory", "missing_directory", "hash", "extra"])
def test_bank_requires_object_and_matching_explicit_directory(tmp_path, problem):
    selected = native_selection(tmp_path, bank=True)
    selected["bank"] = manifest(tmp_path / "bank")
    if problem == "array":
        selected["bank"] = list(selected["bank"].items())
    elif problem == "wrong_directory":
        selected["bank"]["directory"] = str(tmp_path / "unselected-bank")
    elif problem == "missing_directory":
        selected["bank_directory"] = None
    elif problem == "hash":
        selected["bank"]["sha256"] = "0" * 64
    else:
        selected["bank"]["credentials"] = "not allowed"
    with pytest.raises(ValueError):
        preferences.renderer_selection(selected)


def test_legacy_prepare_never_admits_native_artifacts(monkeypatch):
    from amika.avatar import native_core_admission, native_shaders
    monkeypatch.setattr(native_core_admission, "pin_admitted_core", lambda *_: pytest.fail("Native DLL"))
    monkeypatch.setattr(native_shaders, "pin_shaders", lambda *_: pytest.fail("Native shaders"))
    monkeypatch.setattr(bank_assets, "prepare_bank_selection", lambda *_: pytest.fail("Bank discovery"))
    assert preferences.prepare_renderer_selection({"backend": "legacy"}) == {"backend": "legacy"}


def test_native_prepare_admits_requested_artifacts_and_releases_pins(tmp_path, native_pins):
    from amika.avatar.native_core import REQUIRED_EXPORTS
    selected = native_selection(tmp_path)
    assert preferences.prepare_renderer_selection(selected) == selected
    assert native_pins == [("core_enter", tmp_path / "Core.dll", "a" * 64, REQUIRED_EXPORTS),
        ("shaders_enter", tmp_path / "shaders"), ("shaders_exit",), ("core_exit",)]


def test_shader_failure_releases_core_and_never_loads_bank(tmp_path, native_pins, monkeypatch):
    from amika.avatar import native_shaders

    @contextmanager
    def rejected(directory):
        raise ValueError("Rejected synthetic shader")
        yield

    monkeypatch.setattr(native_shaders, "pin_shaders", rejected)
    monkeypatch.setattr(bank_assets, "prepare_bank_selection", lambda *_: pytest.fail("Bank loaded after rejection"))
    with pytest.raises(ValueError, match="synthetic shader"):
        preferences.prepare_renderer_selection(native_selection(tmp_path, bank=True))
    assert native_pins[0][0] == "core_enter" and native_pins[-1] == ("core_exit",)


def test_prepare_creates_explicit_bank_manifest_and_rechecks_it_without_reselection(
        tmp_path, synthetic_bank, native_pins, monkeypatch):
    selected = native_selection(tmp_path, bank=True)
    before = {path.name: path.read_bytes() for path in synthetic_bank.iterdir()}
    prepared = preferences.prepare_renderer_selection(selected)
    assert selected["bank"] is None and len(prepared["bank"]["files"]) == 3
    assert prepared["bank_directory"] == str(synthetic_bank)
    monkeypatch.setattr(bank_assets, "prepare_bank_selection", lambda *_: pytest.fail("Silent manifest refresh"))
    assert preferences.prepare_renderer_selection(prepared) == prepared
    assert before == {path.name: path.read_bytes() for path in synthetic_bank.iterdir()}
    (synthetic_bank / "neutral.exp3.json").write_text("{}", encoding="utf-8")
    with pytest.raises(bank_assets.BankAssetError, match="bank_changed"):
        preferences.prepare_renderer_selection(prepared)


def test_missing_preferences_returns_legacy_without_creating_files(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "prepare_renderer_selection", lambda *_: pytest.fail("Read prepared assets"))
    root = tmp_path / "missing-data"
    assert preferences.read_renderer_selection(root) == {"backend": "legacy"}
    assert not root.exists()


@pytest.mark.parametrize("raw", [b"", b"not JSON", b"[]", b"null", b'{"version":1,"selection":null}',
    b'{"version":true,"selection":{"backend":"legacy"}}',
    b'{"version":2,"selection":{"backend":"legacy"}}',
    b'{"version":1,"selection":{"backend":"legacy"},"extra":1}',
    b'{"version":1,"version":1,"selection":{"backend":"legacy"}}',
    b'{"version":1,"selection":{"backend":"legacy","backend":"legacy"}}',
    b'{"version":1,"selection":{"backend":"legacy"},"number":NaN}', b"\xff"])
def test_corrupt_preferences_reject_and_preserve_selected_bytes(tmp_path, raw):
    path = tmp_path / "avatar-renderer.json"
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="preserve"):
        preferences.read_renderer_selection(tmp_path)
    assert path.read_bytes() == raw
    assert list(tmp_path.iterdir()) == [path]


def test_saved_bank_draft_without_manifest_rejects_as_corrupt(tmp_path):
    raw = json.dumps({"version": 1, "selection": native_selection(tmp_path, bank=True)}).encode()
    path = tmp_path / "avatar-renderer.json"
    path.write_bytes(raw)
    with pytest.raises(ValueError, match="preserve"):
        preferences.read_renderer_selection(tmp_path)
    assert path.read_bytes() == raw


def test_oversized_preferences_preserve_bytes(tmp_path):
    path = tmp_path / "avatar-renderer.json"
    data = b" " * (preferences.MAX_PREFERENCES + 1)
    path.write_bytes(data)
    with pytest.raises(files.StorageError) as error:
        preferences.read_renderer_selection(tmp_path)
    assert error.value.code == "TOO_LARGE" and path.read_bytes() == data


def test_native_save_prepares_manifest_and_reads_metadata_without_native_loading(
        tmp_path, synthetic_bank, native_pins, monkeypatch):
    root = tmp_path / "data"
    value = preferences.save_renderer_selection(root, native_selection(tmp_path, bank=True))
    stored = json.loads((root / "avatar-renderer.json").read_bytes())
    assert stored == {"version": 1, "selection": value}
    assert set(stored["selection"]) == {"backend", "core_dll", "core_sha256", "shader_dir",
        "bank_directory", "bank", "framing"}
    assert sorted(path.name for path in root.iterdir()) == ["avatar-renderer.json"]
    monkeypatch.setattr(preferences, "prepare_renderer_selection", lambda *_: pytest.fail("Read executed native admission"))
    assert preferences.read_renderer_selection(root) == value
    value["framing"]["show_wings"] = False
    assert preferences.read_renderer_selection(root)["framing"]["show_wings"]


def test_failed_prepare_preserves_saved_preferences_and_creates_no_lock(tmp_path, monkeypatch):
    original = b'{"version":1,"selection":{"backend":"legacy"}}'
    path = tmp_path / "avatar-renderer.json"
    path.write_bytes(original)

    def reject(value):
        raise ValueError("Synthetic preparation failed")

    monkeypatch.setattr(preferences, "prepare_renderer_selection", reject)
    with pytest.raises(ValueError):
        preferences.save_renderer_selection(tmp_path, native_selection(tmp_path))
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


def test_failed_atomic_replace_preserves_previous_data_and_cleans_temporary_files(tmp_path, monkeypatch):
    path = tmp_path / "avatar-renderer.json"
    previous = b"previous bytes remain recoverable"
    path.write_bytes(previous)

    def reject(temporary, destination, *, sharing_wait):
        assert destination == path and temporary.read_bytes().startswith(b'{"version":1,')
        raise OSError("Synthetic replace failed")

    monkeypatch.setattr(files, "_replace", reject)
    with pytest.raises(files.StorageError):
        preferences.save_renderer_selection(tmp_path, {"backend": "legacy"})
    assert path.read_bytes() == previous and list(tmp_path.iterdir()) == [path]


def test_save_size_bound_precedes_publication_or_lock_creation(tmp_path, monkeypatch):
    monkeypatch.setattr(preferences, "MAX_PREFERENCES", 8)
    with pytest.raises(ValueError, match="limit"):
        preferences.save_renderer_selection(tmp_path, {"backend": "legacy"})
    assert not list(tmp_path.iterdir())


def test_existing_writer_lock_preserves_data_and_lock_owner(tmp_path):
    path = tmp_path / "avatar-renderer.json"
    path.write_bytes(b"previous")
    lock = tmp_path / "avatar-renderer.json.lock"
    owner = b"uncertain existing owner"
    lock.write_bytes(owner)
    with pytest.raises(files.StorageError) as error:
        preferences.save_renderer_selection(tmp_path, {"backend": "legacy"})
    assert error.value.code == "LOCK_BUSY"
    assert path.read_bytes() == b"previous" and lock.read_bytes() == owner


def test_legacy_save_is_explicit_atomic_and_can_replace_corrupt_preferences(tmp_path):
    path = tmp_path / "avatar-renderer.json"
    path.write_bytes(b"previous corrupt bytes")
    assert preferences.save_renderer_selection(tmp_path, {"backend": "legacy"}) == {"backend": "legacy"}
    assert preferences.read_renderer_selection(tmp_path) == {"backend": "legacy"}
    assert json.loads(path.read_bytes()) == {"version": 1, "selection": {"backend": "legacy"}}


def test_software_save_and_restore_automatic_on_existing_profile(tmp_path):
    path = tmp_path / "avatar-renderer.json"
    automatic = {"backend": "legacy"}
    software = {"backend": "legacy", "graphics": "software"}
    path.write_text(json.dumps({"version": 1, "selection": automatic}), encoding="utf-8")
    assert preferences.read_renderer_selection(tmp_path) == automatic
    for selection in (software, automatic):
        assert preferences.save_renderer_selection(tmp_path, selection) == selection
        assert preferences.read_renderer_selection(tmp_path) == selection
        assert json.loads(path.read_bytes()) == {"version": 1, "selection": selection}


def test_read_returns_independent_exact_mapping(tmp_path):
    value = native_selection(tmp_path)
    preferences_path = tmp_path / "avatar-renderer.json"
    preferences_path.write_text(json.dumps({"version": 1, "selection": value}), encoding="utf-8")
    before = deepcopy(value)
    result = preferences.read_renderer_selection(tmp_path)
    result["framing"]["profile"] = "witch"
    assert preferences.read_renderer_selection(tmp_path) == before
