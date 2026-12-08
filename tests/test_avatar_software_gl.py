"""Software GL uses one verified driver in each disposable Windows renderer."""

from concurrent.futures import ThreadPoolExecutor
import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from threading import Barrier

import pytest

from amika.avatar import software_gl


def _slow_cpu_frames(resolution, first_ns, count):
    changed = []
    for frame in range(count):
        start_ns = first_ns + frame * 25_000_000
        changed.append(resolution.frame_completed(start_ns, start_ns + 20_000_000))
    return changed


def test_cpu_scene_reduces_resolution_after_a_full_window_of_slow_frames():
    resolution = software_gl.SoftwareSceneResolution()
    assert resolution.size == (690, 1024)
    changes = _slow_cpu_frames(resolution, 1_000_000_000, 24)
    assert changes == [False] * 23 + [True]
    width, height = resolution.size
    assert 0 < width < 690 and 512 <= height < 1024
    assert abs(width / height - 690 / 1024) < 0.01


def test_single_render_stall_and_long_idle_gaps_keep_cpu_scene_at_full_size():
    resolution = software_gl.SoftwareSceneResolution()
    start_ns = 1_000_000_000
    for frame in range(96):
        render_ns = 120_000_000 if frame == 10 else 3_000_000
        assert not resolution.frame_completed(start_ns, start_ns + render_ns)
        # The first two windows run near 60 FPS. Later frames arrive slowly
        # despite cheap rendering, as when the UI is busy elsewhere.
        interval_ns = 16_666_667 if frame < 48 else 100_000_000
        start_ns += max(render_ns, interval_ns)
    assert resolution.size == (690, 1024)


def test_pausing_clears_partial_cpu_samples_and_preserves_the_current_level():
    resolution = software_gl.SoftwareSceneResolution()
    _slow_cpu_frames(resolution, 1_000_000_000, 24)
    level = resolution.size
    assert level[1] < 1024
    assert not any(_slow_cpu_frames(resolution, 2_000_000_000, 18))
    resolution.reset_window()
    assert resolution.size == level
    assert not any(_slow_cpu_frames(resolution, 30_000_000_000, 23))
    assert resolution.size == level


def test_cpu_scene_lowers_only_to_its_floor_and_stays_stable_when_frames_speed_up():
    resolution = software_gl.SoftwareSceneResolution()
    start_ns = 1_000_000_000
    for _ in range(768):
        previous = resolution.size
        changed = resolution.frame_completed(start_ns, start_ns + 20_000_000)
        assert changed == (resolution.size != previous)
        assert 512 <= resolution.size[1] <= previous[1]
        start_ns += 25_000_000
    assert resolution.size == (345, 512)
    floor = resolution.size
    for _ in range(96):
        assert not resolution.frame_completed(start_ns, start_ns + 3_000_000)
        start_ns += 16_666_667
    assert resolution.size == floor


@pytest.fixture
def wheel(tmp_path, monkeypatch):
    source = tmp_path / "wheel" / "PySide6" / "opengl32sw.dll"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"fixture driver bytes")
    monkeypatch.setattr(software_gl.sysconfig, "get_path", lambda name: str(source.parent.parent))
    monkeypatch.setattr(software_gl, "MESA_SIZE", source.stat().st_size)
    monkeypatch.setattr(software_gl, "MESA_SHA256", hashlib.sha256(source.read_bytes()).hexdigest())
    return source


def test_source_stages_exact_driver_and_reuses_existing_verified_copy(tmp_path, wheel):
    cache = tmp_path / "avatar-cache"
    expected = wheel.read_bytes()
    with software_gl._verified_driver(cache) as alias:
        assert alias.name == "opengl32.dll" and alias.is_relative_to(cache)
        assert alias.read_bytes() == expected
    wheel.unlink()
    with software_gl._verified_driver(cache) as reused:
        assert reused == alias
        assert reused.read_bytes() == expected
    assert list(alias.parent.iterdir()) == [alias]


@pytest.mark.parametrize("damage", ["same-size", "oversize"])
def test_modified_wheel_cannot_publish_a_driver(tmp_path, wheel, damage):
    data = wheel.read_bytes()
    wheel.write_bytes(b"X" * len(data) if damage == "same-size" else data + b"X")
    cache = tmp_path / "avatar-cache"
    with pytest.raises(ValueError), software_gl._verified_driver(cache):
        pytest.fail("Modified driver admitted")
    assert not list(cache.rglob("*.dll"))
    assert not list(cache.rglob(".opengl-*"))


def test_changed_cached_driver_is_preserved_and_rejected(tmp_path, wheel):
    cache = tmp_path / "avatar-cache"
    with software_gl._verified_driver(cache) as alias:
        pass
    changed = b"!" * wheel.stat().st_size
    alias.write_bytes(changed)
    with pytest.raises(ValueError), software_gl._verified_driver(cache):
        pytest.fail("Modified cached driver admitted")
    assert alias.read_bytes() == changed


def test_interrupted_copy_discards_incomplete_driver_and_can_retry(tmp_path, wheel, monkeypatch):
    cache = tmp_path / "avatar-cache"

    def interrupt(source, destination):
        destination.write(source.read(3))
        raise OSError("Interrupted driver copy")

    with monkeypatch.context() as patch:
        patch.setattr(software_gl.shutil, "copyfileobj", interrupt)
        with pytest.raises(OSError, match="Interrupted driver copy"), software_gl._verified_driver(cache):
            pytest.fail("Incomplete driver admitted")
    assert not list(cache.rglob("*.dll"))
    assert not list(cache.rglob(".opengl-*"))
    with software_gl._verified_driver(cache) as alias:
        assert alias.read_bytes() == wheel.read_bytes()


@pytest.mark.skipif(os.name != "nt", reason="Windows non-replacing rename and sharing locks")
def test_simultaneous_source_workers_publish_one_complete_driver(tmp_path, wheel):
    cache = tmp_path / "avatar-cache"
    start = Barrier(2, timeout=5)
    both_reading = Barrier(2, timeout=5)

    def load():
        start.wait()
        with software_gl._verified_driver(cache) as alias:
            both_reading.wait()
            return alias, alias.read_bytes()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(load)
        second = pool.submit(load)
        first_alias, first_bytes = first.result(timeout=10)
        second_alias, second_bytes = second.result(timeout=10)
    assert first_bytes == second_bytes == wheel.read_bytes()
    assert first_alias == second_alias
    assert list(first_alias.parent.iterdir()) == [first_alias]


@pytest.mark.parametrize("path", [Path("relative-cache"), Path.cwd() / ".." / "elsewhere"])
def test_source_requires_an_explicit_cache_path(path):
    with pytest.raises(ValueError), software_gl._verified_driver(path):
        pytest.fail("Invalid software driver cache admitted")


def test_frozen_reads_only_the_verified_private_bundled_alias(tmp_path, monkeypatch, wheel):
    bundle = tmp_path / "_internal"
    cache = tmp_path / "untouched-cache"
    alias = bundle / "amika" / "software-gl" / "opengl32.dll"
    alias.parent.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle), raising=False)
    with pytest.raises(OSError), software_gl._verified_driver(cache):
        pytest.fail("Missing bundled driver accepted")
    alias.write_bytes(b"-" * wheel.stat().st_size)
    with pytest.raises(ValueError), software_gl._verified_driver(cache):
        pytest.fail("Damaged bundled driver accepted")
    alias.write_bytes(wheel.read_bytes())
    with software_gl._verified_driver(cache) as admitted:
        assert admitted == alias
    assert not cache.exists()


@pytest.mark.skipif(os.name != "nt", reason="Qt Mesa and the Windows native loader are required")
@pytest.mark.parametrize("mode", ["fresh", "system-loaded"])
def test_windows_worker_binds_the_private_driver_only_from_a_fresh_process(tmp_path, mode):
    if not importlib.util.find_spec("OpenGL") or not importlib.util.find_spec("PySide6"):
        pytest.skip("Qt and PyOpenGL are required for the renderer worker")
    cache = tmp_path / "avatar-cache"
    src = Path(software_gl.__file__).resolve().parents[2]
    env = dict(os.environ, APPDATA=str(tmp_path), LOCALAPPDATA=str(tmp_path),
               TMP=str(tmp_path), TEMP=str(tmp_path), PYTHONPATH=str(src))
    script = """
import ctypes
import os
from pathlib import Path
import sys

from amika.avatar.software_gl import use_software_opengl

cache = Path(sys.argv[1])
if sys.argv[2] == "system-loaded":
    system_gl = ctypes.WinDLL("opengl32.dll", winmode=0x00000800)
    try:
        with use_software_opengl(cache):
            raise AssertionError("A second OpenGL driver was admitted")
    except RuntimeError as error:
        assert "fresh renderer" in str(error)
    assert not cache.exists()
else:
    with use_software_opengl(cache):
        from OpenGL import platform
        alias = Path(os.environ["QT_OPENGL_DLL"])
        assert alias.is_relative_to(cache) and alias.name.lower() == "opengl32.dll"
        assert os.environ["QT_OPENGL"] == "software"
        private_gl = ctypes.WinDLL(str(alias), winmode=0x00000800)
        assert platform.PLATFORM.GL._handle == private_gl._handle
        get_handle = ctypes.WinDLL("kernel32").GetModuleHandleW
        get_handle.argtypes = (ctypes.c_wchar_p,)
        get_handle.restype = ctypes.c_void_p
        assert get_handle("opengl32.dll") == private_gl._handle
"""
    result = subprocess.run([sys.executable, "-B", "-c", script, str(cache), mode],
                            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
