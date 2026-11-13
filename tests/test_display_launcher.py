"""Diagnostic CLI admission and reporting; no desktop pixels or devices."""

import json
import sys
from types import SimpleNamespace

import pytest

from amika.__main__ import main


@pytest.mark.parametrize("options", [
    ["--monitor-index", "0"], ["--observe-display-seconds", "1"],
    ["--avatar-display-probe"], ["--avatar-display-probe", "--avatar", "model.model3.json"],
])
def test_display_options_require_explicit_diagnostic_and_storage(options, capsys):
    with pytest.raises(SystemExit) as error:
        main(options)
    assert error.value.code == 2
    assert not capsys.readouterr().out


@pytest.mark.parametrize("mode", ["--avatar-display-probe", "--display-doctor", "--cubism-audit"])
def test_new_reports_reject_path_escape_before_diagnostic_import(mode, tmp_path, capsys):
    with pytest.raises(SystemExit) as error:
        main([mode, "--report", str(tmp_path.parent / ".." / "escaped.json")])
    assert error.value.code == 2
    assert "repository's .local" in capsys.readouterr().err


def test_display_route_keeps_selected_monitor_duration_and_physical_flags(monkeypatch, capsys):
    observed = []

    def probe(model, data, **kwargs):
        observed.append((model.name, data.name, kwargs))
        return {"framebuffers_verified": True, "gdi_exclusion_verified": True,
                "driver_reset_verified": False, "physical_suspend_resume_verified": False,
                "physical_aec_passed": False, "microphone_capture_started": False,
                "desktop_capture_sampled": True, "desktop_pixels_saved": False}

    monkeypatch.setitem(sys.modules, "amika.avatar.desktop_probe", SimpleNamespace(avatar_display_probe=probe))
    code = main(["--avatar-display-probe", "--avatar", "chosen.model3.json", "--data-dir", "chosen-data",
                 "--monitor-index", "1", "--observe-display-seconds", "2"])
    assert code == 0
    assert observed == [("chosen.model3.json", "chosen-data",
                         {"monitor_indices": [1], "observe_seconds": 2.0})]
    report = json.loads(capsys.readouterr().out)
    assert report["desktop_capture_sampled"] and not report["desktop_pixels_saved"]
    assert not report["microphone_capture_started"] and not report["physical_aec_passed"]


@pytest.mark.parametrize("failed", ["framebuffers_verified", "gdi_exclusion_verified"])
def test_partial_display_success_cannot_return_zero(monkeypatch, capsys, failed):
    report = {"framebuffers_verified": True, "gdi_exclusion_verified": True}
    report[failed] = False
    monkeypatch.setitem(sys.modules, "amika.avatar.desktop_probe",
                        SimpleNamespace(avatar_display_probe=lambda *_, **__: report))
    assert main(["--avatar-display-probe", "--avatar", "chosen.model3.json",
                 "--data-dir", "chosen-data"]) == 1
    assert json.loads(capsys.readouterr().out) == report


def test_invalid_native_probe_admission_has_value_free_cli_error(monkeypatch, capsys):
    def invalid(*_, **__):
        raise ValueError("private diagnostic input")

    monkeypatch.setitem(sys.modules, "amika.avatar.desktop_probe", SimpleNamespace(avatar_display_probe=invalid))
    with pytest.raises(SystemExit) as error:
        main(["--avatar-display-probe", "--avatar", "chosen.model3.json", "--data-dir", "chosen-data"])
    assert error.value.code == 2
    assert "private diagnostic input" not in capsys.readouterr().err


def test_cubism_audit_returns_inspection_evidence_without_accepting_parity(monkeypatch, capsys):
    report = {"public_inspection_completed": True, "full_renderer_contract_passed": False,
              "model_opened": False, "device_opened": False}
    audit = SimpleNamespace(inspected=True, to_report=lambda: report)
    monkeypatch.setitem(sys.modules, "amika.avatar.capabilities",
                        SimpleNamespace(audit_cubism=lambda: audit))
    assert main(["--cubism-audit"]) == 0
    assert json.loads(capsys.readouterr().out) == report


def test_cubism_inspection_failure_returns_nonzero(monkeypatch, capsys):
    audit = SimpleNamespace(inspected=False, to_report=lambda: {"public_inspection_completed": False})
    monkeypatch.setitem(sys.modules, "amika.avatar.capabilities",
                        SimpleNamespace(audit_cubism=lambda: audit))
    assert main(["--cubism-audit"]) == 1
    assert not json.loads(capsys.readouterr().out)["public_inspection_completed"]
