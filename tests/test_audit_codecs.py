"""Unit tests for scripts/audit_codecs.py policy and owner-index verification."""

import importlib.util
import json
from pathlib import Path
import sys


REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_audit_codecs():
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    spec = importlib.util.spec_from_file_location("audit_codecs", REPO_ROOT / "scripts/audit_codecs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _family_data(license_text="LGPL version 2.1 or later", encoders=None, external=(), imports=()):
    return {
        "ffmpeg_version": "8.0.1",
        "components": [{
            "path": "av.libs/avcodec-62.dll",
            "license": license_text,
            "loaded_external_codecs": list(external),
            "imports": list(imports),
        }],
        "codecs": {"encoder": encoders or {"libx264": False, "libx264rgb": False, "libx265": False}},
    }


def test_evaluate_policy_accepts_clean_lgpl_candidate():
    mod = _load_audit_codecs()
    result = {"pyav": _family_data(), "qt": _family_data()}
    assert mod.evaluate_policy(result, strict_lgpl=True) == []


def test_evaluate_policy_rejects_x264_x265_and_lgplv3_in_strict_mode():
    mod = _load_audit_codecs()
    bad_pyav = _family_data(
        license_text="LGPL version 3 or later",
        encoders={"libx264": True, "libx264rgb": False, "libx265": True},
        external=[{"path": "av.libs/libx264-164.dll"}],
        imports=["libx264-164.dll"],
    )
    problems = mod.evaluate_policy({"pyav": bad_pyav, "qt": _family_data()}, strict_lgpl=True)
    assert any("libx264" in p for p in problems)
    assert any("libx265" in p for p in problems)
    assert any("Non-LGPLv2.1+" in p for p in problems)
    assert any("Forbidden external codec DLL" in p for p in problems)
    assert any("Forbidden external codec import" in p for p in problems)

    # Non-strict mode still enforces LGPLv2.1+ and zero x264/x265 on Qt, while allowing dev PyAV.
    assert mod.evaluate_policy({"pyav": bad_pyav, "qt": _family_data()}, strict_lgpl=False) == []
    assert mod.evaluate_policy({"pyav": _family_data(), "qt": bad_pyav}, strict_lgpl=False)


def test_candidate_owner_index_reads_build_json(tmp_path):
    mod = _load_audit_codecs()
    notices = tmp_path / "notices"
    notices.mkdir()
    (notices / "BUILD.json").write_text(json.dumps({
        "dll_sha256": {"avcodec-62-abc.dll": "A" * 64}
    }), encoding="utf-8")
    owners = mod.candidate_owner_index(tmp_path)
    assert owners["av.libs/avcodec-62-abc.dll"] == ("a" * 64, "av 16.1.0 (codec-candidate)")
