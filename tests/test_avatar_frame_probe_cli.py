"""Explicit frame diagnostics dispatch before Qt and normal user-state startup."""

import builtins
from copy import deepcopy
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher
from scripts import probe_avatar_frames as script


def _main_flags(root):
    return ["--avatar-frame-probe", "--avatar", str(root / "Witch.model3.json"),
        "--renderer", "native-core", "--core-dll", str(root / "Core.dll"),
        "--core-sha256", "a" * 64, "--shader-dir", str(root / "Standard"),
        "--bank-dir", str(root / "witch-bank"), "--data-dir", str(root / ".local/data"),
        "--frame-output", str(root / ".local/frames")]


def _script_flags(root):
    return ["--model", str(root / "Witch.model3.json"), "--dll", str(root / "Core.dll"),
        "--sha256", "a" * 64, "--shaders", str(root / "Standard"),
        "--bank-dir", str(root / "witch-bank"), "--data-dir", str(root / ".local/data"),
        "--output", str(root / ".local/frames")]


@pytest.fixture
def no_startup(monkeypatch):
    original_import = builtins.__import__

    def guarded(name, *args, **kwargs):
        if name.startswith(("PySide6", "amika.ui", "amika.settings", "amika.core.paths")):
            pytest.fail(f"Normal startup import reached: {name}")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded)
    monkeypatch.setattr(launcher, "doctor", lambda: pytest.fail("Other diagnostic started"))
    monkeypatch.setattr(launcher, "_save_renderer_choice", lambda *a, **k:
                        pytest.fail("Renderer persistence started"))


@pytest.fixture
def runner(monkeypatch, no_startup):
    calls = []
    state = {"result": {"valid": True, "physical_audio": False}}

    def run(selected_path, selection, **kwargs):
        calls.append((selected_path, deepcopy(selection), kwargs))
        if "error" in state:
            raise state["error"]
        return state["result"]

    monkeypatch.setitem(sys.modules, "amika.avatar.frame_probe",
                        SimpleNamespace(run_frame_probe=run))
    return calls, state


@pytest.mark.parametrize("entry,flags", [(launcher.main, _main_flags), (script.main, _script_flags)])
def test_explicit_default_witch_route_precedes_qt_and_user_data(entry, flags, runner, tmp_path,
                                                             monkeypatch, capsys):
    calls, state = runner
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("Unexpected file access"))
    monkeypatch.setattr(Path, "exists", lambda *a, **k: pytest.fail("Unexpected file access"))
    monkeypatch.setattr(Path, "mkdir", lambda *a, **k: pytest.fail("Unexpected file creation"))
    assert entry(flags(tmp_path)) == 0
    assert calls == [(tmp_path / "Witch.model3.json", {
        "backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "Standard"),
        "bank_directory": str(tmp_path / "witch-bank"), "bank": None,
        "framing": {"profile": "witch", "body_mode": "full", "show_wings": True}},
        {"data_dir": tmp_path / ".local/data", "output": tmp_path / ".local/frames",
         "seed": 721, "timeout": 90.0})]
    assert json.loads(capsys.readouterr().out) == state["result"]


@pytest.mark.parametrize("seed,timeout", [(0, 5.0), (62, 29.5), (0xFFFFFFFF, 300.0)])
@pytest.mark.parametrize("entry,flags,prefix", [
    (launcher.main, _main_flags, "--frame-"), (script.main, _script_flags, "--")])
def test_explicit_seed_and_deadline_are_forwarded(entry, flags, prefix, runner, tmp_path,
                                                seed, timeout):
    calls, _ = runner
    assert entry([*flags(tmp_path), prefix + "seed", str(seed),
                  prefix + "timeout", str(timeout)]) == 0
    assert calls[0][2]["seed"] == seed
    assert calls[0][2]["timeout"] == timeout


def test_explicit_supported_framing_is_admitted(runner, tmp_path):
    calls, _ = runner
    assert launcher.main([*_main_flags(tmp_path), "--avatar-profile", "witch",
                          "--body-mode", "full", "--show-wings"]) == 0
    assert calls[0][1]["framing"] == {"profile": "witch", "body_mode": "full",
                                    "show_wings": True}


@pytest.mark.parametrize("option", ["--avatar", "--renderer", "--core-dll", "--core-sha256",
    "--shader-dir", "--bank-dir", "--data-dir", "--frame-output"])
def test_main_requires_every_explicit_input_before_probe(runner, tmp_path, option):
    calls, _ = runner
    flags = _main_flags(tmp_path)
    index = flags.index(option)
    del flags[index:index + 2]
    with pytest.raises(SystemExit) as error:
        launcher.main(flags)
    assert error.value.code == 2 and calls == []


@pytest.mark.parametrize("option", ["--model", "--dll", "--sha256", "--shaders",
    "--bank-dir", "--data-dir", "--output"])
def test_script_requires_every_explicit_input_before_probe(runner, tmp_path, option):
    calls, _ = runner
    flags = _script_flags(tmp_path)
    index = flags.index(option)
    del flags[index:index + 2]
    with pytest.raises(SystemExit) as error:
        script.main(flags)
    assert error.value.code == 2 and calls == []


@pytest.mark.parametrize("extra", [
    ["--doctor"], ["--audio-doctor"], ["--display-doctor"], ["--cubism-audit"],
    ["--native-core-render-probe"], ["--animate"], ["--avatar-production-probe"],
    ["--audio-playback-probe"], ["--recover-settings"], ["--recover-avatar-cache"],
    ["--parent-crash-fixture", "renderer"], ["--avatar-lifecycle-probe"],
    ["--avatar-display-probe"], ["--prepare-audio-capture"], ["--audio-capture-probe"],
    ["--save-renderer"], ["--switch-model", "other.model3.json"],
    ["--production-timeout", "20"], ["--monitor-index", "0"],
    ["--observe-display-seconds", "2"], ["--playback", "fixture.wav"],
    ["--capture-seconds", "10"], ["--output", "capture.wav"],
    ["--report", "report.json"], ["--smoke-test", "100"], ["--screenshot", "frame.png"],
    ["--renderer", "legacy"], ["--avatar-profile", "standard"],
    ["--body-mode", "half"], ["--no-show-wings"],
])
def test_frame_route_cannot_silently_ignore_conflicting_controls(runner, tmp_path, extra):
    calls, _ = runner
    with pytest.raises(SystemExit) as error:
        launcher.main([*_main_flags(tmp_path), *extra])
    assert error.value.code == 2 and calls == []


@pytest.mark.parametrize("extra", [["--frame-output", "frames"], ["--frame-seed", "0"],
                                  ["--frame-timeout", "10"]])
def test_frame_options_require_the_explicit_frame_route(runner, extra):
    calls, _ = runner
    with pytest.raises(SystemExit) as error:
        launcher.main(["--doctor", *extra])
    assert error.value.code == 2 and calls == []


@pytest.mark.parametrize("entry,flags,prefix", [
    (launcher.main, _main_flags, "--frame-"), (script.main, _script_flags, "--")])
@pytest.mark.parametrize("option,value", [
    ("seed", "-1"), ("seed", "4294967296"), ("seed", "not-an-int"),
    ("timeout", "nan"), ("timeout", "inf"), ("timeout", "-inf"),
    ("timeout", "0"), ("timeout", "4.99"), ("timeout", "300.01"),
])
def test_invalid_budgets_fail_before_any_probe(entry, flags, prefix, runner, tmp_path,
                                            option, value):
    calls, _ = runner
    with pytest.raises(SystemExit) as error:
        entry([*flags(tmp_path), prefix + option + "=" + value])
    assert error.value.code == 2 and calls == []


@pytest.mark.parametrize("entry,flags,options", [
    (launcher.main, _main_flags, ("--avatar", "--core-dll", "--shader-dir", "--bank-dir",
                                "--data-dir", "--frame-output")),
    (script.main, _script_flags, ("--model", "--dll", "--shaders", "--bank-dir",
                                "--data-dir", "--output")),
])
def test_parent_traversal_is_refused_before_any_probe(entry, flags, options, runner, tmp_path):
    calls, _ = runner
    for option in options:
        with pytest.raises(SystemExit) as error:
            entry([*flags(tmp_path), option, str(tmp_path / "chosen/../other")])
        assert error.value.code == 2 and calls == []


@pytest.mark.parametrize("entry,flags,option", [
    (launcher.main, _main_flags, "--core-sha256"), (script.main, _script_flags, "--sha256")])
@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, "z" * 64])
def test_reviewed_hash_is_required_before_any_probe(entry, flags, option, runner, tmp_path, digest):
    calls, _ = runner
    with pytest.raises(SystemExit) as error:
        entry([*flags(tmp_path), option, digest])
    assert error.value.code == 2 and calls == []


@pytest.mark.parametrize("entry,flags", [(launcher.main, _main_flags), (script.main, _script_flags)])
@pytest.mark.parametrize("result,exit_code", [({"valid": True}, 0), ({"valid": False}, 1),
    ({"valid": 1}, 1), ({"valid": "true"}, 1), ({}, 1)])
def test_exit_success_requires_an_explicit_pass(entry, flags, runner, tmp_path, capsys,
                                              result, exit_code):
    calls, state = runner
    state["result"] = result
    assert entry(flags(tmp_path)) == exit_code
    assert len(calls) == 1
    assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize("entry,flags", [(launcher.main, _main_flags), (script.main, _script_flags)])
@pytest.mark.parametrize("failure", [ValueError, RuntimeError, OSError])
def test_probe_admission_error_is_value_free(entry, flags, runner, tmp_path, capsys, failure):
    calls, state = runner
    state["error"] = failure("Private selected path or value")
    with pytest.raises(SystemExit) as error:
        entry(flags(tmp_path))
    assert error.value.code == 2 and len(calls) == 1
    output = capsys.readouterr()
    assert output.out == "" and "Private selected path or value" not in output.err
