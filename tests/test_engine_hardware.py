"""Bounded offline hardware probes never install engines or inspect settings."""

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from amika.setup.engine_hardware import EngineHardwareError, _gpu_runner, detect_gpu, probe_hardware


def test_fixed_offline_gpu_query_is_bounded_and_prefers_nvidia():
    calls = []
    def runner(command, args, **kwargs):
        calls.append((command, args, kwargs))
        return 0, b'["Intel UHD", "NVIDIA RTX fixture"]'
    vendor, devices, warnings = detect_gpu(runner=runner, os_name="win32")
    assert vendor == "nvidia" and len(devices) == 2 and not warnings
    assert calls[0][0].endswith("powershell.exe")
    assert "-NonInteractive" in calls[0][1]
    assert calls[0][2]["timeout"] == 5.0


@pytest.mark.parametrize("output", [b"null", b"[]", b"{}", b"invalid", b'[1]', b'[""]',
    b"x" * (1024 * 1024 + 1), b'"' + b"x" * 513 + b'"'])
def test_malformed_or_unbounded_probe_output_leaves_visible_unknown(output):
    vendor, devices, warnings = detect_gpu(runner=lambda *a, **k: (0, output), os_name="win32")
    assert vendor == "unknown" and not devices and warnings == ("GPU_DETECTION_UNAVAILABLE",)


def test_gpu_timeout_or_failed_exit_and_unsupported_os_do_not_claim_success():
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("fixture", 5)
    assert detect_gpu(runner=timeout, os_name="win32")[0] == "unknown"
    assert detect_gpu(runner=lambda *a, **k: (1, b'"NVIDIA"'), os_name="win32")[0] == "unknown"
    assert detect_gpu(runner=lambda *a, **k: pytest.fail("must not spawn"), os_name="linux")[0] == "unknown"


def test_probe_uses_explicit_root_without_creating_or_importing_data(tmp_path):
    root = tmp_path / "data" / "engines"
    seen = []
    def disk(directory):
        seen.append(directory)
        return 123456789
    result = probe_hardware(root, runner=lambda *a, **k: (0, '"AMD fixture"'), disk_probe=disk,
                            os_name="win32", arch="x64", windows_build=22631)
    assert result.free_bytes == 123456789 and result.gpu_vendor == "any"
    assert seen == [tmp_path] and not root.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="requires native Windows architecture evidence")
def test_windows_probe_detects_x64_without_processor_environment(tmp_path, monkeypatch):
    monkeypatch.delenv("PROCESSOR_ARCHITECTURE", raising=False)
    monkeypatch.delenv("PROCESSOR_ARCHITEW6432", raising=False)
    probe = probe_hardware(tmp_path, runner=lambda *a, **k: (0, '"fixture GPU"'))
    assert probe.arch == "x64"


@pytest.mark.parametrize(("process", "native", "expected"), [
    (0, 0x8664, "x64"), (0x014C, 0x8664, "x86"),
    (0, 0xAA64, "ARM64"), (0x8664, 0xAA64, ""),
])
def test_windows_probe_requires_native_x64(tmp_path, monkeypatch, process, native, expected):
    def query(handle, guest_machine, host_machine):
        guest_machine._obj.value = process
        host_machine._obj.value = native
        return True

    api = SimpleNamespace(GetCurrentProcess=lambda: -1, IsWow64Process2=query)
    monkeypatch.setattr("amika.setup.engine_hardware._architecture_api", lambda: api)
    result = probe_hardware(tmp_path, runner=lambda *a, **k: (0, '"fixture GPU"'), os_name="win32")
    assert result.arch == expected


@pytest.mark.parametrize("value", [None, True, -1, 10.5])
def test_unavailable_disk_evidence_stays_unverified(tmp_path, value):
    result = probe_hardware(tmp_path, runner=lambda *a, **k: (0, '"AMD fixture"'),
                            disk_probe=lambda _: value, os_name="win32", arch="x64", windows_build=22631)
    assert result.free_bytes is None and "DISK_DETECTION_UNAVAILABLE" in result.warnings


def test_default_command_wrapper_uses_bounded_owned_process_without_ambient_env(monkeypatch):
    from amika.setup import engine_process
    calls = []
    monkeypatch.setenv("PROVIDER_SECRET", "must-not-be-inherited")
    monkeypatch.setattr(engine_process, "ProcessCommand", lambda *args: args)
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(exit_code=0, stdout=b'"fixture GPU"')
    monkeypatch.setattr(engine_process, "run_owned_command", run)
    command = str(Path("C:/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"))
    assert _gpu_runner(command, ("-NoProfile",), timeout=5) == (0, b'"fixture GPU"')
    args, limits = calls[0]
    assert limits == {"timeout_seconds": 5, "max_output_bytes": 1024 * 1024}
    assert set(args[3]) == {"SystemRoot", "WINDIR", "PATH"}
    assert args[2] == Path(command).parents[3] / "System32"


def test_reparse_data_root_prevents_unrelated_volume_disk_probe(tmp_path, monkeypatch):
    root = tmp_path / "linked-data"
    original = Path.lstat
    def lstat(path, *args, **kwargs):
        if path == root:
            return SimpleNamespace(st_mode=0o40755, st_file_attributes=0x400)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "lstat", lstat)
    result = probe_hardware(root, runner=lambda *a, **k: (0, '"AMD fixture"'),
                            disk_probe=lambda _: pytest.fail("must not inspect linked volume"),
                            os_name="win32", arch="x64", windows_build=22631)
    assert result.free_bytes is None and "DISK_DETECTION_UNAVAILABLE" in result.warnings


def test_uncertain_query_cleanup_transfers_only_the_exact_owner(tmp_path):
    from amika.setup.engine_process import EngineProcessError
    owner = SimpleNamespace(cleanup_pending=True)
    def runner(*args, **kwargs):
        raise EngineProcessError("deadline", owner)
    with pytest.raises(EngineHardwareError, match="CLEANUP") as caught:
        probe_hardware(tmp_path, runner=runner, os_name="win32")
    assert caught.value.retained_owners == (owner,)
    owner.cleanup_pending = False
    assert detect_gpu(runner=runner, os_name="win32")[0] == "unknown"
