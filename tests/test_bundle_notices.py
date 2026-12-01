"""Verify bundle notice and Qt/PyAV codec checks in scripts/check_bundle.py."""

import hashlib
import importlib.util
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_check_bundle():
    spec = importlib.util.spec_from_file_location("check_bundle", REPO_ROOT / "scripts/check_bundle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _make_synthetic_bundle(root: Path, check_bundle, monkeypatch) -> Path:
    bundle = root / "Amika"
    internal = bundle / "_internal"
    _write(bundle / "Amika.exe", b"MZ")
    for source, destination in (
        ("assets/managed-engines.json", "assets/managed-engines.json"),
        ("src/amika/memory/embedding/service.py", "assets/managed-runtime/service.py"),
        ("src/amika/setup/engine_verify.py", "assets/managed-runtime/engine_verify.py"),
        ("src/amika/ui/icons/icon.png", "amika/ui/icons/icon.png"),
        ("src/amika/ui/icons/tray-icon.png", "amika/ui/icons/tray-icon.png"),
        ("LICENSE", "LICENSE"),
        ("THIRD_PARTY_NOTICES.md", "THIRD_PARTY_NOTICES.md"),
    ):
        _write(internal / destination, (REPO_ROOT / source).read_bytes())
    for shader in ("VertShaderSrc.vert", "FragShaderSrc.frag", "FragShaderSrcSetupMask.frag"):
        _write(internal / "live2d/FrameworkShaders" / shader, b"// shader\n")
    for pkg in check_bundle.BUNDLED_DISTRIBUTIONS:
        dist = internal / f"{pkg.replace('-', '_')}-1.0.0.dist-info"
        _write(dist / "METADATA", b"Name: " + pkg.encode() + b"\nLicense-File: LICENSE.txt\n")
        if pkg != "pyopengl":
            _write(dist / "licenses/LICENSE.txt", b"license\n")
    for name in ("CPython/LICENSE.txt", "PyInstaller/COPYING.txt"):
        _write(internal / "notices" / name, b"notice\n")
    for source, destination, _ in check_bundle.STATIC_NOTICE_FILES:
        _write(internal / destination / Path(source).name, (REPO_ROOT / source).read_bytes())
    fake_qt_hashes = {}
    for dll_name in check_bundle.QT_FFMPEG_DLL_SHA256:
        payload = f"fake-{dll_name}".encode()
        _write(internal / "PySide6" / dll_name, payload)
        fake_qt_hashes[dll_name] = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(check_bundle, "QT_FFMPEG_DLL_SHA256", fake_qt_hashes)
    software_gl = b"fixture Mesa library"
    for name in ("PySide6/opengl32sw.dll", check_bundle.SOFTWARE_OPENGL_PATH):
        _write(internal / name, software_gl)
    monkeypatch.setattr(check_bundle, "QT_MESA_SHA256", hashlib.sha256(software_gl).hexdigest())
    return bundle


def test_repo_static_notices_match_pinned_hashes():
    check_bundle = _load_check_bundle()
    for source, _, expected_sha256 in check_bundle.STATIC_NOTICE_FILES:
        path = REPO_ROOT / source
        assert path.is_file(), f"Missing repo notice file: {source}"
        if expected_sha256 is not None:
            assert hashlib.sha256(path.read_bytes()).hexdigest() == expected_sha256


def test_audit_accepts_valid_notices_and_rejects_tampering(tmp_path, monkeypatch):
    check_bundle = _load_check_bundle()
    bundle = _make_synthetic_bundle(tmp_path, check_bundle, monkeypatch)
    assert check_bundle.audit(bundle) == []

    # Removing or modifying Qt/zlib/corresponding-source notices or Qt FFmpeg DLLs fails audit.
    qt_lgpl = bundle / "_internal/notices/Qt/Qt-6.12.0-LGPL-3.0-only.txt"
    qt_lgpl.unlink()
    assert any("Qt-6.12.0-LGPL-3.0-only.txt" in msg for msg in check_bundle.audit(bundle))
    qt_lgpl.write_bytes((REPO_ROOT / "packaging/notices/Qt-6.12.0-LGPL-3.0-only.txt").read_bytes())

    zlib_lic = bundle / "_internal/notices/zlib/zlib-1.3.1-LICENSE.txt"
    zlib_lic.write_bytes(b"tampered")
    assert any("zlib-1.3.1-LICENSE.txt" in msg for msg in check_bundle.audit(bundle))
    zlib_lic.write_bytes((REPO_ROOT / "packaging/notices/zlib-1.3.1-LICENSE.txt").read_bytes())

    corr = bundle / "_internal/notices/CORRESPONDING_SOURCE.md"
    corr.write_bytes(b"stale")
    assert any("CORRESPONDING_SOURCE.md" in msg for msg in check_bundle.audit(bundle))
    corr.write_bytes((REPO_ROOT / "packaging/notices/CORRESPONDING_SOURCE.md").read_bytes())

    qt_avcodec = bundle / "_internal/PySide6/avcodec-63.dll"
    qt_avcodec.write_bytes(b"drifted-dll")
    assert any("PySide6/avcodec-63.dll" in msg for msg in check_bundle.audit(bundle))


def test_audit_flags_missing_or_changed_desktop_icons(tmp_path, monkeypatch):
    check_bundle = _load_check_bundle()
    bundle = _make_synthetic_bundle(tmp_path, check_bundle, monkeypatch)
    icons = bundle / '_internal/amika/ui/icons'
    (icons / 'icon.png').unlink(missing_ok=True)
    _write(icons / 'tray-icon.png', b'not the original tray icon')
    problems = check_bundle.audit(bundle)
    for name in ('icon.png', 'tray-icon.png'):
        assert any(f'amika/ui/icons/{name}' in message for message in problems)


def test_cpu_renderer_requires_pinned_library_in_private_directory(tmp_path, monkeypatch):
    check_bundle = _load_check_bundle()
    bundle = _make_synthetic_bundle(tmp_path, check_bundle, monkeypatch)
    internal = bundle / "_internal"
    (internal / check_bundle.SOFTWARE_OPENGL_PATH).unlink()
    (internal / "PySide6/opengl32sw.dll").write_bytes(b"changed Mesa library")
    (internal / "opengl32.dll").write_bytes(b"would shadow the hardware renderer")
    problems = check_bundle.audit(bundle)
    assert f"Missing software OpenGL library: {check_bundle.SOFTWARE_OPENGL_PATH}" in problems
    assert "Changed software OpenGL library: PySide6/opengl32sw.dll" in problems
    assert "Unexpected OpenGL override: _internal/opengl32.dll" in problems


def test_release_gate_blocks_unapproved_manifest_and_accepts_approved_assets(tmp_path, monkeypatch):
    import json

    check_bundle = _load_check_bundle()
    bundle = _make_synthetic_bundle(tmp_path, check_bundle, monkeypatch)
    _write(bundle / "_internal/assets/manifest.json", (REPO_ROOT / "assets/manifest.json").read_bytes())

    # Current repo manifest has releaseApproved: false and must block --release.
    problems = check_bundle._release_gate_problems(bundle, has_codec_candidate=False)
    assert any("--codec-candidate" in msg for msg in problems)
    assert any("releaseApproved" in msg for msg in problems)

    # Approved manifest with pinned asset succeeds when hash matches and fails on tampering.
    asset_payload = b"approved-witch-metadata"
    asset_sha = hashlib.sha256(asset_payload).hexdigest()
    _write(bundle / "_internal/assets/witch/model.json", asset_payload)
    _write(bundle / "_internal/assets/manifest.json", json.dumps({
        "schemaVersion": 1,
        "releaseApproved": True,
        "defaultAvatar": "witch/model.json",
        "assets": [{"path": "witch/model.json", "sha256": asset_sha}],
    }).encode("utf-8"))
    assert check_bundle._release_gate_problems(bundle, has_codec_candidate=True) == []

    _write(bundle / "_internal/assets/witch/model.json", b"tampered")
    assert any("witch/model.json" in msg for msg in check_bundle._release_gate_problems(bundle, has_codec_candidate=True))

