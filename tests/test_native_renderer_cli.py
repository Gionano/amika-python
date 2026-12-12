"""Normal renderer selection, explicit persistence and diagnostic dispatch."""

import argparse
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from amika import __main__ as launcher


def _args(tmp_path, **changes):
    values = {"native_core_render_probe": False, "renderer": "native-core",
        "save_renderer": False, "data_dir": tmp_path / "data", "core_dll": tmp_path / "Core.dll",
        "core_sha256": "a" * 64, "shader_dir": tmp_path / "Standard", "bank_dir": None,
        "avatar_profile": None, "body_mode": None, "show_wings": None}
    values.update(changes)
    return SimpleNamespace(**values)


def _native_flags(tmp_path):
    return ["--renderer", "native-core", "--core-dll", str(tmp_path / "Core.dll"),
            "--core-sha256", "a" * 64, "--shader-dir", str(tmp_path / "Standard")]


def test_native_request_is_pure_and_retains_explicit_artifact_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("Unexpected file access"))
    monkeypatch.setattr(Path, "exists", lambda *a, **k: pytest.fail("Unexpected file access"))
    selected = launcher._renderer_request(_args(tmp_path), argparse.ArgumentParser())
    assert selected == {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "Standard"),
        "bank_directory": None, "bank": None,
        "framing": {"profile": "witch", "body_mode": "full", "show_wings": True}}


def test_selected_bank_and_controls_remain_explicit_until_worker_preparation(tmp_path):
    selected = launcher._renderer_request(_args(tmp_path, bank_dir=tmp_path / "witch-bank",
        avatar_profile="witch", body_mode="half", show_wings=False), argparse.ArgumentParser())
    assert selected["bank_directory"] == str(tmp_path / "witch-bank")
    assert selected["bank"] is None
    assert selected["framing"] == {"profile": "witch", "body_mode": "half", "show_wings": False}


def test_absent_choice_defers_to_saved_preferences_without_artifact_discovery(tmp_path):
    args = _args(tmp_path, renderer=None, core_dll=None, core_sha256=None, shader_dir=None)
    assert launcher._renderer_request(args, argparse.ArgumentParser()) is None


def test_explicit_legacy_does_not_carry_native_artifact_fields(tmp_path):
    args = _args(tmp_path, renderer="legacy", core_dll=None, core_sha256=None, shader_dir=None)
    assert launcher._renderer_request(args, argparse.ArgumentParser()) == {"backend": "legacy"}


@pytest.mark.parametrize("changes", [
    {"core_dll": None}, {"core_sha256": None}, {"shader_dir": None},
    {"core_sha256": "A" * 64}, {"core_sha256": "a" * 63},
    {"core_dll": Path("selected/../Core.dll")},
    {"bank_dir": Path("selected/../bank")},
    {"save_renderer": True, "data_dir": None},
    {"renderer": None, "core_dll": None, "core_sha256": None,
     "shader_dir": None, "save_renderer": True},
    {"renderer": "legacy"},
    {"renderer": "software"},
    {"renderer": "software", "core_dll": None, "core_sha256": None, "shader_dir": None,
     "body_mode": "half"},
    {"native_core_render_probe": True},
])
def test_incomplete_or_ambiguous_request_is_rejected_before_filesystem_work(tmp_path, changes):
    with pytest.raises(SystemExit) as error:
        launcher._renderer_request(_args(tmp_path, **changes), argparse.ArgumentParser())
    assert error.value.code == 2


@pytest.mark.parametrize("extra", [
    ["--bank-dir", "unselected-bank"], ["--avatar-profile", "witch"],
    ["--body-mode", "half"], ["--show-wings"], ["--no-show-wings"],
    ["--save-renderer"], ["--switch-model", "unselected-model"],
    ["--production-timeout", "1"],
])
def test_controls_require_explicit_normal_native_selection(monkeypatch, extra):
    monkeypatch.setattr(launcher, "doctor", lambda: pytest.fail("Admission reached diagnostics"))
    with pytest.raises(SystemExit) as error:
        launcher.main(["--doctor", *extra])
    assert error.value.code == 2


@pytest.mark.parametrize("diagnostic", ["--doctor", "--audio-doctor", "--display-doctor",
    "--avatar-lifecycle-probe", "--avatar-display-probe", "--cubism-audit",
    "--recover-avatar-cache", "--recover-settings", "--prepare-audio-capture",
    "--audio-capture-probe", "--audio-playback-probe"])
def test_unrelated_diagnostics_cannot_silently_ignore_renderer_choice(tmp_path, diagnostic):
    with pytest.raises(SystemExit) as error:
        launcher.main([diagnostic, *_native_flags(tmp_path)])
    assert error.value.code == 2


class _Task:
    def __init__(self, result, *, closed=True, stopped=True):
        self.result = result
        self.stopped = stopped
        self.closed = closed
        self.calls = []

    def wait(self, timeout):
        self.calls.append(("wait", timeout))

    def close(self, timeout):
        self.calls.append(("close", timeout))
        return self.closed


def test_requested_save_uses_owned_worker_and_waits_for_exit_before_adoption(tmp_path):
    selected = launcher._renderer_request(_args(tmp_path), argparse.ArgumentParser())
    task = _Task(SimpleNamespace(valid=True, code="ok", value=selected))
    requests = []

    def factory(operation, args, **kwargs):
        requests.append((operation, deepcopy(args), kwargs))
        return task

    actual, code = launcher._save_renderer_choice(tmp_path, selected, task_factory=factory)
    assert code is None and actual == selected and actual is not selected
    assert requests == [("renderer_save", (tmp_path, selected), {"timeout": 60.0})]
    assert task.calls == [("wait", 62.0), ("close", 3.0)]


def test_requested_avatar_save_passes_model_to_validation_worker(tmp_path):
    selected = launcher._renderer_request(_args(tmp_path), argparse.ArgumentParser())
    model = tmp_path / "selected.model3.json"
    task = _Task(SimpleNamespace(valid=True, code="ok", value=selected))
    requests = []

    def factory(operation, args, **kwargs):
        requests.append((operation, deepcopy(args), kwargs))
        return task

    actual, code = launcher._save_renderer_choice(tmp_path, selected, model_path=model, task_factory=factory)
    assert code is None and actual == selected
    assert requests == [("renderer_save", (tmp_path, selected, model), {"timeout": 60.0})]


@pytest.mark.parametrize("result,closed,stopped,code", [
    (None, True, True, "worker_failed"),
    (SimpleNamespace(valid=False, code="invalid_request"), True, True, "invalid_request"),
    (SimpleNamespace(valid=False, code="private-path-and-value"), True, True, "worker_failed"),
    (SimpleNamespace(valid=True, code="ok", value={"backend": "legacy"}), False, True, "cleanup_failed"),
    (SimpleNamespace(valid=True, code="ok", value={"backend": "legacy"}), True, False, "cleanup_failed"),
    (SimpleNamespace(valid=True, code="bad", value={"backend": "legacy"}), True, True, "worker_protocol"),
])
def test_failed_or_unreaped_save_never_authorizes_launch(tmp_path, result, closed, stopped, code):
    task = _Task(result, closed=closed, stopped=stopped)
    selected, actual = launcher._save_renderer_choice(tmp_path, {"backend": "legacy"},
        task_factory=lambda *a, **k: task)
    assert selected is None and actual == code
    if code == "cleanup_failed":
        assert task in launcher._renderer_save_owners
        launcher._renderer_save_owners.remove(task)


class _Signal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def emit(self, *args):
        for slot in tuple(self.slots):
            slot(*args)


def _fake_gui(monkeypatch):
    from PySide6 import QtCore, QtGui, QtWidgets
    from amika.core import process_lifetime
    from amika.desktop import power
    from amika.ui import avatar_loader, setup_window

    calls = []

    class App:
        def __init__(self, args):
            calls.append(("app", tuple(args)))
            self.code = 0

        def setApplicationName(self, value):
            pass

        def setOrganizationName(self, value):
            pass

        def setWindowIcon(self, value):
            pass

        def exit(self, code):
            self.code = code

        def quit(self):
            pass

        def exec(self):
            return self.code

    class Surface:
        OpenGLContextProfile = SimpleNamespace(CoreProfile=1)

        def setVersion(self, *args):
            pass

        def setProfile(self, *args):
            pass

        def setAlphaBufferSize(self, *args):
            pass

        def setSamples(self, *args):
            pass

        @staticmethod
        def setDefaultFormat(value):
            pass

    class Power:
        def __init__(self, app):
            self.suspended, self.resumed = _Signal(), _Signal()

        def close(self):
            calls.append(("power_closed",))

    class Window:
        def __init__(self):
            self.visible = True
            self.launch_window_ready = _Signal()
            self.shutdown_flags = {"window_closed": True, "sdk_owner_released": True,
                                   "snapshot_pins_released": True}

        def close(self):
            self.visible = False

        def isVisible(self):
            return self.visible

        def show(self):
            self.visible = True

        def open_from_launcher(self):
            self.show()
            self.launch_window_ready.emit(self)

        def report(self):
            return {"frames": 5, "error_type": None, "resource_cleanup_error_type": None}

        def shutdown_avatar_loading(self):
            return True

    class Session:
        def __init__(self, *args, **kwargs):
            calls.append(("session", args, deepcopy(kwargs)))
            self.window = Window()
            self.generation = 1
            self.ready, self.failed, self.active_closed = _Signal(), _Signal(), _Signal()

        def load(self, path):
            calls.append(("load", path))
            self.ready.emit(self.generation)

        def lifecycle_report(self):
            return {"simulated": True}

        def shutdown(self, timeout):
            calls.append(("shutdown", timeout))
            return True

    def setup(*args, **kwargs):
        calls.append(("setup", args, deepcopy(kwargs)))
        return Window()

    class Timer:
        def __init__(self, parent):
            self.timeout = _Signal()

        def setSingleShot(self, value):
            pass

        def start(self, ms):
            pass

        def stop(self):
            pass

        @staticmethod
        def singleShot(ms, fn):
            fn()

    monkeypatch.setattr(QtWidgets, "QApplication", App)
    monkeypatch.setattr(QtGui, "QIcon", lambda path: path)
    monkeypatch.setattr(QtGui, "QSurfaceFormat", Surface)
    monkeypatch.setattr(QtCore, "QTimer", Timer)
    monkeypatch.setattr(process_lifetime, "ensure_process_lifetime", lambda: None)
    monkeypatch.setattr(power, "PowerEvents", Power)
    monkeypatch.setattr(avatar_loader, "AvatarSession", Session)
    monkeypatch.setattr(setup_window, "SetupWindow", setup)
    return calls


def test_normal_avatar_launch_passes_explicit_renderer_and_selected_storage(monkeypatch, tmp_path):
    calls = _fake_gui(monkeypatch)
    assert launcher.main([*_native_flags(tmp_path), "--avatar", str(tmp_path / "Witch.model3.json"),
        "--data-dir", str(tmp_path / "data"), "--bank-dir", str(tmp_path / "bank"),
        "--avatar-profile", "witch", "--no-show-wings", "--smoke-test", "100"]) == 0
    request = next(call for call in calls if call[0] == "session")
    assert request[2]["renderer_settings"] == tmp_path / "data"
    assert request[2]["renderer_selection"]["bank_directory"] == str(tmp_path / "bank")
    assert request[2]["renderer_selection"]["framing"]["show_wings"] is False
    assert not any(call[0] == "setup" for call in calls)


def test_normal_unchosen_avatar_launch_reads_only_its_explicit_renderer_storage(monkeypatch, tmp_path):
    calls = _fake_gui(monkeypatch)
    assert launcher.main(["--avatar", str(tmp_path / "Witch.model3.json"),
        "--data-dir", str(tmp_path / "data"), "--smoke-test", "100"]) == 0
    request = next(call for call in calls if call[0] == "session")
    assert request[2] == {"renderer_settings": tmp_path / "data",
                          "placement_path": tmp_path / "data/desktop/avatar-placement.json"}


@pytest.mark.parametrize("name", ["IceGirl.model3.json", "Hiyori.model3.json", "other.model3.json"])
def test_other_characters_reject_before_gui_or_persistence(monkeypatch, tmp_path, name):
    calls = _fake_gui(monkeypatch)
    monkeypatch.setattr(launcher, "_save_renderer_choice", lambda *a, **k: pytest.fail("Unexpected save"))
    with pytest.raises(SystemExit) as error:
        launcher.main(["--renderer", "legacy", "--save-renderer", "--avatar", str(tmp_path / name),
                       "--data-dir", str(tmp_path / "data"), "--smoke-test", "100"])
    assert error.value.code == 2 and calls == []


def test_standard_character_profile_is_no_longer_exposed():
    with pytest.raises(SystemExit) as error:
        launcher.main(["--avatar-profile", "standard"])
    assert error.value.code == 2


def test_setup_launch_accepts_explicit_native_draft_without_implicit_save(monkeypatch, tmp_path):
    calls = _fake_gui(monkeypatch)
    monkeypatch.setattr(launcher, "_save_renderer_choice", lambda *a, **k: pytest.fail("Unexpected save"))
    assert launcher.main([*_native_flags(tmp_path), "--data-dir", str(tmp_path / "data"),
                          "--smoke-test", "100"]) == 0
    request = next(call for call in calls if call[0] == "setup")
    assert request[2]["renderer_selection"]["backend"] == "native-core"
    assert not any(call[0] == "session" for call in calls)


@pytest.mark.parametrize(("renderer", "selection"), [
    ("legacy", {"backend": "legacy"}),
    ("software", {"backend": "legacy", "graphics": "software"}),
])
def test_cli_save_completes_before_qapplication_and_normal_launch(monkeypatch, tmp_path,
                                                                  renderer, selection):
    calls = _fake_gui(monkeypatch)

    def save(root, selection, *, model_path):
        calls.append(("save", root, deepcopy(selection), model_path))
        return deepcopy(selection), None

    monkeypatch.setattr(launcher, "_save_renderer_choice", save)
    assert launcher.main(["--renderer", renderer, "--save-renderer", "--data-dir",
        str(tmp_path / "data"), "--avatar", str(tmp_path / "Witch.model3.json"),
        "--smoke-test", "100"]) == 0
    assert [call[0] for call in calls].index("save") < [call[0] for call in calls].index("app")
    assert next(call for call in calls if call[0] == "save")[2] == selection
    assert next(call for call in calls if call[0] == "save")[3] == tmp_path / "Witch.model3.json"
    request = next(call for call in calls if call[0] == "session")
    assert request[2]["renderer_selection"] == selection


def test_failed_save_stops_before_gui_and_emits_value_free_failure(monkeypatch, tmp_path, capsys):
    calls = _fake_gui(monkeypatch)
    monkeypatch.setattr(launcher, "_save_renderer_choice", lambda *a, **k: (None, "invalid_request"))
    assert launcher.main(["--renderer", "legacy", "--save-renderer", "--data-dir",
                          str(tmp_path / "data")]) == 1
    assert not calls
    output = capsys.readouterr().out
    assert '"renderer_saved": false' in output and '"code": "invalid_request"' in output
    assert str(tmp_path) not in output


@pytest.mark.parametrize("extra", [["--save-renderer"], ["--smoke-test", "100"],
    ["--doctor"], ["--renderer", "legacy"]])
def test_production_diagnostic_rejects_conflicting_route_options(tmp_path, extra):
    with pytest.raises(SystemExit) as error:
        launcher.main(["--avatar-production-probe", *_native_flags(tmp_path), "--avatar",
            str(tmp_path / "model.model3.json"), "--data-dir", str(tmp_path / "data"),
            "--report", str(tmp_path / "report.json"), *extra])
    assert error.value.code == 2


@pytest.mark.parametrize("valid,exit_code", [(True, 0), (False, 1)])
def test_production_diagnostic_uses_normal_native_selection_and_owning_probe(monkeypatch, tmp_path,
                                                                          valid, exit_code):
    from amika.avatar import crash_fixture
    calls = _fake_gui(monkeypatch)
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    report = tmp_path / ".local/report.json"
    model = tmp_path / "Witch.model3.json"
    switch = tmp_path / "replacement" / "Witch.model3.json"
    screenshot = tmp_path / ".local/production.png"
    probe_calls = []

    def probe(app, paths, selected_path, renderer, **kwargs):
        probe_calls.append((paths.root, selected_path, deepcopy(renderer), kwargs))
        return {"valid": valid, "physical_audio": False}

    monkeypatch.setitem(sys.modules, "amika.avatar.production_probe",
                        SimpleNamespace(run_production_probe=probe))
    assert launcher.main(["--avatar-production-probe", *_native_flags(tmp_path),
        "--avatar", str(model), "--switch-avatar", str(switch), "--data-dir",
        str(tmp_path / ".local/data"), "--report", str(report), "--production-timeout",
        "65", "--screenshot", str(screenshot)]) == exit_code
    assert len(probe_calls) == 1
    assert probe_calls[0][:2] == (tmp_path / ".local/data", model)
    assert probe_calls[0][2]["backend"] == "native-core"
    assert probe_calls[0][3] == {"switch_models": (switch,), "timeout": 65.0,
                                "screenshot": screenshot}
    assert not any(call[0] in ("setup", "session") for call in calls)
    assert report.exists()


def test_production_report_outside_local_is_refused_before_qt(monkeypatch, tmp_path):
    from amika.avatar import crash_fixture
    calls = _fake_gui(monkeypatch)
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    with pytest.raises(SystemExit) as error:
        launcher.main(["--avatar-production-probe", *_native_flags(tmp_path), "--avatar",
            str(tmp_path / "model.model3.json"), "--data-dir", str(tmp_path / ".local/data"),
            "--report", str(tmp_path / "outside.json")])
    assert error.value.code == 2 and calls == []


def _production_flags(tmp_path, report):
    return ["--avatar-production-probe", *_native_flags(tmp_path), "--avatar",
        str(tmp_path / "Witch.model3.json"), "--data-dir", str(tmp_path / ".local/data"),
        "--report", str(report)]


@pytest.mark.parametrize("existing,suffix", [(True, ".json"), (False, ".txt")])
def test_production_report_requires_new_json_before_starting_probe(monkeypatch, tmp_path,
                                                                existing, suffix):
    from amika.avatar import crash_fixture
    calls = _fake_gui(monkeypatch)
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    report = tmp_path / ".local" / ("evidence" + suffix)
    if existing:
        report.parent.mkdir()
        report.write_text("previous evidence", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        launcher.main(_production_flags(tmp_path, report))
    assert error.value.code == 2 and calls == []
    if existing:
        assert report.read_text(encoding="utf-8") == "previous evidence"


@pytest.mark.parametrize("fault", ["collision", "redirection", "write_failure"])
def test_late_production_report_storage_changes_cannot_overwrite_evidence(monkeypatch, tmp_path,
                                                                        capsys, fault):
    from amika.avatar import crash_fixture, physics
    _fake_gui(monkeypatch)
    monkeypatch.setattr(crash_fixture, "_repository", lambda: tmp_path)
    report = tmp_path / ".local/evidence.json"
    original_open = Path.open
    probe_calls = []

    @contextmanager
    def redirected(*args, **kwargs):
        raise ValueError("Private redirected path")
        yield

    def probe(*args, **kwargs):
        probe_calls.append(True)
        if fault == "collision":
            report.parent.mkdir()
            report.write_text("concurrent evidence", encoding="utf-8")
        elif fault == "redirection":
            monkeypatch.setattr(physics, "_pin_cache", redirected)
        else:
            def denied(path, *args, **kwargs):
                if path == report:
                    raise PermissionError("Private failed path")
                return original_open(path, *args, **kwargs)
            monkeypatch.setattr(Path, "open", denied)
        return {"valid": True}

    monkeypatch.setitem(sys.modules, "amika.avatar.production_probe",
                        SimpleNamespace(run_production_probe=probe))
    assert launcher.main(_production_flags(tmp_path, report)) == 1
    assert probe_calls == [True]
    assert capsys.readouterr().out.strip() == '{"code": "REPORT_STORAGE"}'
    if fault == "collision":
        assert report.read_text(encoding="utf-8") == "concurrent evidence"
    else:
        assert not report.exists()
