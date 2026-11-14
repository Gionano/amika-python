"""Explicit bank source ownership with isolated synthetic files, never private assets."""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from types import MappingProxyType

import pytest

from amika.avatar import bank_assets as banks
from amika.avatar.emotion_banks import BANK_MAPPING


SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128"><circle cx="64" cy="64" r="20" fill="#ffcc00"/></svg>'


def fixture_documents(with_symbol=True):
    expression = {"id": "neutral", "file": "expressions/neutral.exp3.json", "weight": 1}
    motion = {"id": "sway", "file": "motions/sway.motion3.json", "weight": 1, "duration": 1}
    config = {"version": 1, "banks": {name: {"expressions": [deepcopy(expression)],
        "motions": [deepcopy(motion)]} for name in set(BANK_MAPPING.values())}}
    config["banks"]["__idle__"] = {"expressions": [], "motions": [deepcopy(motion)]}
    effects = {"version": 1, "effects": {"happy": {"file": "effects/sunshine.svg", "sizeScale": 1}}
        if with_symbol else {}}
    documents = {"banks.json": config, "effects.json": effects,
        expression["file"]: {"Type": "Live2D Expression", "Parameters": [
            {"Id": "ParamEyeLOpen", "Value": 1, "Blend": "Overwrite"}]},
        motion["file"]: {"Meta": {"Duration": 1}, "Curves": [
            {"Target": "Parameter", "Id": "ParamAngleX", "Segments": [0, 1, 0, 1, 2]}]}}
    result = {name: json.dumps(value, separators=(",", ":")).encode("utf-8")
        for name, value in documents.items()}
    if with_symbol:
        result["effects/sunshine.svg"] = SVG
    return result


def write_fixture(directory, files):
    directory.mkdir()
    for name, data in files.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


@pytest.fixture
def selected(tmp_path):
    directory = tmp_path / "selected-bank"
    files = fixture_documents()
    write_fixture(directory, files)
    return directory, files


@pytest.fixture
def json_bank(tmp_path):
    directory = tmp_path / "selected-json-bank"
    files = fixture_documents(False)
    write_fixture(directory, files)
    return directory, files


def test_selected_bytes_hashes_and_curves_are_owned_and_immutable(selected):
    directory, files = selected
    selection = banks.prepare_bank_selection(directory)
    assert {item.name: (item.size, item.sha256) for item in selection.files} == {
        name: (len(data), hashlib.sha256(data).hexdigest()) for name, data in files.items()}
    with banks.pin_bank_assets(selection) as assets:
        assert assets.selection == selection
        assert assets.svg_sources == {"happy": SVG}
        assert assets.bundle.motions["sway"].duration == 1
        with pytest.raises(TypeError):
            assets.svg_sources["happy"] = b"changed"
        with pytest.raises(TypeError):
            assets.bundle.effects["happy"]["file"] = "elsewhere.svg"
    (directory / "effects/sunshine.svg").write_bytes(b"changed after release")
    assert assets.svg_sources["happy"] == SVG


def test_zero_effect_bundle_has_no_svg_discovery_or_native_dependency(json_bank, monkeypatch):
    directory, files = json_bank
    monkeypatch.setattr(banks, "_svg", lambda *_: pytest.fail("No SVG was selected"))
    selection = banks.prepare_bank_selection(directory)
    with banks.pin_bank_assets(selection) as assets:
        assert not assets.svg_sources
        assert len(selection.files) == len(files)


def test_wire_roundtrip_has_no_filesystem_access(json_bank, monkeypatch):
    directory, _ = json_bank
    selection = banks.prepare_bank_selection(directory)
    def unavailable(*args, **kwargs):
        pytest.fail("Wire admission must not touch a selected directory")
    monkeypatch.setattr(Path, "resolve", unavailable)
    monkeypatch.setattr(Path, "stat", unavailable)
    assert banks.bank_selection_from_wire(banks.bank_selection_to_wire(selection)) == selection


@pytest.mark.parametrize("value", [None, 12, True, b"path", "", "bad\0path", "\ud800"])
def test_invalid_selection_has_bounded_content_free_error(value):
    with pytest.raises(banks.BankAssetError) as error:
        banks.prepare_bank_selection(value)
    assert error.value.code == "invalid_bank_selection"
    assert str(error.value) == error.value.code


@pytest.mark.parametrize("path", ["relative", "../outside", ".local/relative"])
def test_selection_requires_explicit_absolute_path(path):
    with pytest.raises(banks.BankAssetError, match="unsafe_bank_path"):
        banks.prepare_bank_selection(path)


def test_missing_selected_directory_never_searches_another_location(tmp_path):
    with pytest.raises(banks.BankAssetError, match="bank_unavailable"):
        banks.prepare_bank_selection(tmp_path / "missing")


def test_file_cannot_be_selected_as_a_bank_folder(tmp_path):
    path = tmp_path / "file"
    path.write_bytes(b"fixture")
    with pytest.raises(banks.BankAssetError, match="unsafe_bank_path"):
        banks.prepare_bank_selection(path)


def test_parent_components_are_not_normalized_into_a_different_selection(tmp_path):
    with pytest.raises(banks.BankAssetError, match="unsafe_bank_path"):
        banks.prepare_bank_selection(tmp_path / "parent" / ".." / "selected")


@pytest.mark.parametrize("name", ["banks.json", "effects.json", "expressions/neutral.exp3.json",
    "motions/sway.motion3.json", "effects/sunshine.svg"])
def test_source_change_after_selection_rejects_the_entire_replacement(selected, name):
    directory, _ = selected
    selection = banks.prepare_bank_selection(directory)
    path = directory / name
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(banks.BankAssetError, match="bank_changed"):
        with banks.pin_bank_assets(selection):
            pytest.fail("A changed generation must never be published")
    path.write_bytes(b"handles released after rejection")


def test_missing_asset_rejects_partial_bundle_and_releases_prior_pins(json_bank):
    directory, _ = json_bank
    (directory / "motions/sway.motion3.json").unlink()
    with pytest.raises(banks.BankAssetError, match="bank_unavailable"):
        banks.prepare_bank_selection(directory)
    (directory / "banks.json").write_bytes(b"read handle released")


def test_unselected_files_remain_unread_and_unchanged(json_bank, monkeypatch):
    directory, files = json_bank
    unrelated = directory / "unselected.json"
    unrelated.write_bytes(b"unrelated fixture sentinel")
    original = banks._read_pin
    reads = []
    def pin(path, **options):
        reads.append(path.relative_to(directory).as_posix())
        return original(path, **options)
    monkeypatch.setattr(banks, "_read_pin", pin)
    banks.prepare_bank_selection(directory)
    assert set(reads) == set(files)
    assert unrelated.read_bytes() == b"unrelated fixture sentinel"


@pytest.mark.parametrize("name", ["../outside.exp3.json", "/outside.exp3.json",
    "C:/outside.exp3.json", "expressions/../neutral.exp3.json", "expressions\\neutral.exp3.json",
    "expressions//neutral.exp3.json", "expressions/./neutral.exp3.json", "expressions/neutral.exe",
    "%2e%2e/outside.exp3.json"])
def test_metadata_cannot_select_escape_or_executable_paths(json_bank, name):
    directory, _ = json_bank
    path = directory / "banks.json"
    config = json.loads(path.read_bytes())
    config["banks"]["neutral"]["expressions"][0]["file"] = name
    path.write_text(json.dumps(config), encoding="utf-8")
    with pytest.raises(banks.BankAssetError, match="invalid_bank_document"):
        banks.prepare_bank_selection(directory)


@pytest.mark.parametrize("data", [b"\xff", b"[]", b'{"version":NaN}',
    b'{"version":1,"version":1,"banks":{}}', b'{"version":Infinity}', b'null'])
def test_invalid_or_ambiguous_metadata_never_becomes_a_bundle(json_bank, data):
    directory, _ = json_bank
    (directory / "banks.json").write_bytes(data)
    with pytest.raises(banks.BankAssetError, match="invalid_bank_document"):
        banks.prepare_bank_selection(directory)


@pytest.mark.parametrize("name,limit", [("banks.json", "MAX_METADATA_BYTES"),
    ("expressions/neutral.exp3.json", "MAX_JSON_BYTES")])
def test_file_limit_rejects_before_parsing(json_bank, monkeypatch, name, limit):
    directory, _ = json_bank
    monkeypatch.setattr(banks, limit, 20)
    (directory / name).write_bytes(b" " * 21)
    with pytest.raises(banks.BankAssetError, match="bank_limit"):
        banks.prepare_bank_selection(directory)


def test_svg_file_limit_rejects_before_native_svg_admission(selected, monkeypatch):
    directory, _ = selected
    monkeypatch.setattr(banks, "MAX_SVG_BYTES", 20)
    (directory / "effects/sunshine.svg").write_bytes(b" " * 21)
    monkeypatch.setattr(banks, "_svg", lambda *_: pytest.fail("Read budget precedes SVG admission"))
    with pytest.raises(banks.BankAssetError, match="bank_limit"):
        banks.prepare_bank_selection(directory)


def test_aggregate_budget_rejects_before_yielding_owned_copies(json_bank, monkeypatch):
    directory, files = json_bank
    monkeypatch.setattr(banks, "MAX_TOTAL_BYTES", sum(map(len, files.values())) - 1)
    with pytest.raises(banks.BankAssetError, match="bank_limit"):
        banks.prepare_bank_selection(directory)


@pytest.mark.parametrize("change", ["extra-field", "wrong-profile", "bad-digest", "missing-metadata",
    "extra-file", "file-order", "duplicate-case", "bad-size", "too-many", "path-traversal"])
def test_untrusted_selection_wire_cannot_expand_or_replace_selected_manifest(json_bank, change):
    directory, _ = json_bank
    wire = banks.bank_selection_to_wire(banks.prepare_bank_selection(directory))
    if change == "extra-field":
        wire["unsafe"] = True
    elif change == "wrong-profile":
        wire["profile"] = "other"
    elif change == "bad-digest":
        wire["sha256"] = "0" * 64
    elif change == "missing-metadata":
        wire["files"] = wire["files"][1:]
    elif change == "extra-file":
        wire["files"].append({"name": "unselected.exe", "size": 1, "sha256": "a" * 64})
    elif change == "file-order":
        wire["files"].reverse()
    elif change == "duplicate-case":
        item = {**wire["files"][0], "name": wire["files"][0]["name"].upper()}
        wire["files"].append(item)
    elif change == "bad-size":
        wire["files"][0]["size"] = True
    elif change == "too-many":
        wire["files"] *= banks.MAX_BANK_FILES
    elif change == "path-traversal":
        wire["directory"] = str(directory / ".." / "other")
    with pytest.raises(banks.BankAssetError):
        banks.bank_selection_from_wire(wire)


def test_semantically_extra_manifest_file_is_rejected_even_with_valid_digest(json_bank):
    directory, _ = json_bank
    selection = banks.prepare_bank_selection(directory)
    extra = banks.BankFile("expressions/extra.exp3.json", 1, hashlib.sha256(b" ").hexdigest())
    files = tuple(sorted((*selection.files, extra), key=lambda item: item.name))
    altered = banks.BankSelection(directory, files, banks._manifest_hash(files))
    with pytest.raises(banks.BankAssetError, match="bank_changed"):
        with banks.pin_bank_assets(altered):
            pytest.fail("Unselected references must not become product data")


def test_hardlink_alias_cannot_enter_selected_bank_even_with_original_bytes(json_bank, tmp_path):
    directory, _ = json_bank
    os.link(directory / "banks.json", tmp_path / "unowned-hardlink")
    with pytest.raises(banks.BankAssetError, match="unsafe_bank_path"):
        banks.prepare_bank_selection(directory)


@pytest.mark.skipif(os.name != "nt", reason="Actual Windows read-sharing ownership")
def test_windows_pins_block_source_write_delete_and_directory_replacement(selected):
    directory, _ = selected
    selection = banks.prepare_bank_selection(directory)
    with banks.pin_bank_assets(selection):
        for item in selection.files:
            path = directory / item.name
            with pytest.raises(OSError):
                path.write_bytes(b"blocked mutation")
            with pytest.raises(OSError):
                path.unlink()
        with pytest.raises(OSError):
            directory.rename(directory.parent / "replacement")
    (directory / "banks.json").write_bytes(b"released after context exit")


def test_caller_failure_is_preserved_and_all_bank_handles_close(json_bank):
    directory, _ = json_bank
    selection = banks.prepare_bank_selection(directory)
    with pytest.raises(OSError, match="caller failed after admission"):
        with banks.pin_bank_assets(selection):
            raise OSError("caller failed after admission")
    (directory / "banks.json").write_bytes(b"released after caller failure")


def test_assets_cannot_be_constructed_with_unvalidated_symbol_bytes(selected):
    directory, _ = selected
    selection = banks.prepare_bank_selection(directory)
    with banks.pin_bank_assets(selection) as assets:
        with pytest.raises(banks.BankAssetError):
            banks.BankAssets(selection, assets.bundle, MappingProxyType({"happy": b"<script/>"}))


@pytest.mark.parametrize("svg", [
    b'<!DOCTYPE svg [<!ENTITY x "expanded">]><svg xmlns="http://www.w3.org/2000/svg">&x;</svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><script>payload</script></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg" onload="payload"/>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><image href="file:///outside.png"/></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><path fill="url(https://outside/p)"/></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><style>external style</style></svg>',
    b'<svg xmlns="http://www.w3.org/2000/svg"><use href="#other"/></svg>',
])
def test_active_or_external_symbol_documents_are_rejected_before_rendering(selected, svg):
    directory, _ = selected
    (directory / "effects/sunshine.svg").write_bytes(svg)
    with pytest.raises(banks.BankAssetError, match="invalid_bank_svg"):
        banks.prepare_bank_selection(directory)
