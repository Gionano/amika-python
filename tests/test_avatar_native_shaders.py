"""Shader admission fixtures: no SDK, OpenGL, models, providers or audio devices."""

import hashlib
import os
from types import MappingProxyType

import pytest

from amika.avatar import native_shaders as shaders


@pytest.fixture
def selected(monkeypatch, tmp_path):
    directory = tmp_path / "selected-shaders"
    directory.mkdir()
    data = {name: ("fixture " + name + "\r\n").encode("utf-8") for name in shaders.SHADER_NAMES}
    for name, body in data.items():
        (directory / name).write_bytes(body)
    monkeypatch.setattr(shaders, "SHADER_SHA256", MappingProxyType({
        name: hashlib.sha256(body).hexdigest() for name, body in data.items()}))
    return directory, data


def test_verified_sources_are_exact_immutable_copies_with_released_handles(selected):
    directory, data = selected
    sources = shaders.load_shaders(directory)
    assert dict(sources) == {name: body.decode("utf-8") for name, body in data.items()}
    with pytest.raises(TypeError):
        sources[shaders.SHADER_NAMES[0]] = "replacement"
    path = directory / shaders.SHADER_NAMES[0]
    path.write_bytes(b"changed after return")
    assert sources[path.name] == data[path.name].decode("utf-8")


@pytest.mark.parametrize("selection", [None, 123, b"bytes", "", "contains\0nul", "\ud800"])
def test_invalid_selection_is_bounded_and_has_no_path_or_source(selection):
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(selection)
    assert error.value.code == "invalid_shader_selection"
    assert str(error.value) == "invalid_shader_selection"


@pytest.mark.parametrize("selection", ["relative", ".local/relative", "C:/Windows",
                                      shaders._local_root(), shaders._local_root() / ".." / "escaped"])
def test_relative_outside_root_and_parent_paths_are_rejected(selection):
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(selection)
    assert error.value.code == "unsafe_shader_path"


def test_missing_directory_does_not_fall_back_to_local_sdk(tmp_path):
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(tmp_path / "missing")
    assert error.value.code == "shader_unavailable"


def test_file_cannot_be_selected_as_shader_directory(tmp_path):
    path = tmp_path / "selected-file"
    path.write_bytes(b"fixture")
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(path)
    assert error.value.code == "unsafe_shader_path"


def test_missing_shader_refuses_partial_collection(selected):
    directory, _ = selected
    (directory / shaders.SHADER_NAMES[-1]).unlink()
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(directory)
    assert error.value.code == "shader_unavailable"


def test_changed_source_cannot_use_directory_manifest_to_override_pinned_hash(selected):
    directory, _ = selected
    (directory / shaders.SHADER_NAMES[0]).write_bytes(b"malicious source")
    (directory / "manifest.json").write_text('{"allowChangedFiles": true}', encoding="utf-8")
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(directory)
    assert error.value.code == "shader_hash_mismatch"
    assert str(directory) not in str(error.value) and "malicious" not in str(error.value)


@pytest.mark.parametrize("size", [0, shaders.MAX_SHADER_BYTES + 1])
def test_source_size_admission_is_bounded(selected, size):
    directory, _ = selected
    (directory / shaders.SHADER_NAMES[0]).write_bytes(b"x" * size)
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(directory)
    assert error.value.code == "shader_limit"


@pytest.mark.parametrize("data", [b"invalid \xff", b"embedded\0nul"])
def test_trusted_fixture_hash_cannot_admit_invalid_text(monkeypatch, selected, data):
    directory, _ = selected
    name = shaders.SHADER_NAMES[0]
    (directory / name).write_bytes(data)
    hashes = dict(shaders.SHADER_SHA256)
    hashes[name] = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(shaders, "SHADER_SHA256", MappingProxyType(hashes))
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(directory)
    assert error.value.code == "invalid_shader_source"


def test_hardlinked_shader_is_rejected_even_with_correct_bytes(selected, tmp_path):
    directory, _ = selected
    os.link(directory / shaders.SHADER_NAMES[0], tmp_path / "unowned-alias")
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(directory)
    assert error.value.code == "unsafe_shader_path"


@pytest.mark.skipif(os.name != "nt", reason="Actual Windows sharing-lock check")
def test_windows_context_pins_files_and_directory_until_exit(selected):
    directory, data = selected
    path = directory / shaders.SHADER_NAMES[0]
    with shaders.pin_shaders(str(directory)) as sources:
        assert sources[path.name] == data[path.name].decode("utf-8")
        with pytest.raises(OSError):
            path.write_bytes(b"overwrite blocked")
        with pytest.raises(OSError):
            path.unlink()
        with pytest.raises(OSError):
            directory.rename(directory.parent / "replacement-directory")
    path.write_bytes(b"allowed after pin close")


def test_caller_exception_is_not_reclassified_as_asset_failure(selected):
    directory, _ = selected
    with pytest.raises(OSError, match="caller operation failed"):
        with shaders.pin_shaders(directory):
            raise OSError("caller operation failed")
    (directory / shaders.SHADER_NAMES[0]).unlink()


def test_profile_and_program_catalogue_are_immutable():
    assert shaders.SHADER_PROFILE == "cubism-native-sdk-5-r.5-standard-glsl120"
    assert set(shaders.PROGRAM_FILES) == {"normal", "masked", "inverted", "setup_mask"}
    assert all(set(pair) <= set(shaders.SHADER_NAMES) for pair in shaders.PROGRAM_FILES.values())
    with pytest.raises(TypeError):
        shaders.PROGRAM_FILES["normal"] = ("replacement.vert", "replacement.frag")
    with pytest.raises(TypeError):
        shaders.SHADER_SHA256[shaders.SHADER_NAMES[0]] = "0" * 64


def test_frozen_source_repository_local_folder_is_admitted(monkeypatch, selected, tmp_path):
    from amika.avatar import crash_fixture
    _, data = selected
    repository = tmp_path / "frozen-repository"
    executable = repository / "dist" / "Amika" / "Amika.exe"
    executable.parent.mkdir(parents=True)
    executable.write_bytes(b"fixture executable path only")
    directory = repository / ".local" / "selected-shaders"
    directory.mkdir(parents=True)
    for name, body in data.items():
        (directory / name).write_bytes(body)
    monkeypatch.setattr(crash_fixture.sys, "frozen", True, raising=False)
    monkeypatch.setattr(crash_fixture.sys, "executable", str(executable))
    assert shaders._local_root() == repository / ".local"
    assert dict(shaders.load_shaders(directory)) == {
        name: body.decode("utf-8") for name, body in data.items()}
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(executable.parent / ".local" / "shaders")
    assert error.value.code == "unsafe_shader_path"


def test_invalid_frozen_layout_is_not_replaced_by_module_parent_fallback(monkeypatch, selected, tmp_path):
    from amika.avatar import crash_fixture
    directory, _ = selected
    executable = tmp_path / "unmanaged.exe"
    executable.write_bytes(b"fixture executable path only")
    monkeypatch.setattr(crash_fixture.sys, "frozen", True, raising=False)
    monkeypatch.setattr(crash_fixture.sys, "executable", str(executable))
    with pytest.raises(shaders.NativeShaderError) as error:
        shaders.load_shaders(directory)
    assert error.value.code == "unsafe_shader_path"
