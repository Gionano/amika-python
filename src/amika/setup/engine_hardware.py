"""Offline hardware/disk evidence for a worker-thread installation review."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
from typing import Callable

from amika.setup.engine_process import EngineProcessError
from amika.setup.engine_verify import _architecture_api


class EngineHardwareError(RuntimeError):
    """Exact query owners survive a failed native cleanup for explicit retry."""

    def __init__(self, code="CLEANUP", *, retained_owners=()):
        self.code = code
        self.retained_owners = tuple(retained_owners)
        super().__init__(code)


@dataclass(frozen=True)
class EngineHardware:
    os_name: str = "win32"
    arch: str = "x64"
    windows_build: int | None = 19041
    gpu_vendor: str = "unknown"
    devices: tuple[str, ...] = ()
    free_bytes: int | None = None
    warnings: tuple[str, ...] = ()


GPU_QUERY = ("Get-CimInstance Win32_VideoController | "
             "Select-Object -ExpandProperty Name | ConvertTo-Json -Compress")


def _gpu_runner(command: str, args: tuple[str, ...], *, timeout: float):
    # Fixed offline CIM query; no shell expansion or provider/device activation.
    from amika.setup.engine_process import ProcessCommand, run_owned_command
    system_root = Path(command).parents[3]
    environment = {"SystemRoot": str(system_root), "WINDIR": str(system_root),
                   "PATH": str(system_root / "System32")}
    result = run_owned_command(ProcessCommand(Path(command), args,
                               system_root / "System32", environment),
                               timeout_seconds=timeout, max_output_bytes=1024 * 1024)
    return result.exit_code, result.stdout


def detect_gpu(*, runner: Callable | None = None, os_name: str | None = None):
    os_name = sys.platform if os_name is None else os_name
    if os_name != "win32":
        return "unknown", (), ("GPU_DETECTION_UNAVAILABLE",)
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    command = str(Path(system_root) / "System32/WindowsPowerShell/v1.0/powershell.exe")
    try:
        code, output = (runner or _gpu_runner)(command,
            ("-NoProfile", "-NonInteractive", "-Command", GPU_QUERY), timeout=5.0)
        if code != 0 or not isinstance(output, (str, bytes)) or len(output) > 1024 * 1024:
            raise ValueError()
        if isinstance(output, bytes):
            output = output.decode("utf-8-sig")
        values = json.loads(output)
        values = values if isinstance(values, list) else [values]
        if not 0 < len(values) <= 64 or any(not isinstance(value, str) or not value.strip()
                                          or len(value) > 512 for value in values):
            raise ValueError()
        devices = tuple(value.strip() for value in values)
        return ("nvidia" if any("nvidia" in d.casefold() for d in devices) else "any",
                devices, ())
    except EngineProcessError as error:
        if error.owner is not None and error.owner.cleanup_pending:
            raise EngineHardwareError(retained_owners=(error.owner,)) from None
        return "unknown", (), ("GPU_DETECTION_UNAVAILABLE",)
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError, TypeError, RuntimeError):
        return "unknown", (), ("GPU_DETECTION_UNAVAILABLE",)


def _windows_architecture() -> str:
    """Require both a native x64 host and an x64 Amika process for Windows plans."""
    try:
        api = _architecture_api()
        process, native = wintypes.WORD(), wintypes.WORD()
        if api.IsWow64Process2(api.GetCurrentProcess(), ctypes.byref(process), ctypes.byref(native)):
            if native.value == 0x8664 and process.value == 0:
                return "x64"
            return {0x014C: "x86", 0xAA64: "ARM64"}.get(process.value or native.value, "")
    except (OSError, AttributeError):
        pass
    return ""


def probe_hardware(data_root: Path, *, runner: Callable | None = None,
                   disk_probe: Callable = shutil.disk_usage, os_name: str | None = None,
                   arch: str | None = None, windows_build: int | None = None) -> EngineHardware:
    """Read explicit-root volume space and adapter names; callers own the worker."""
    os_name = sys.platform if os_name is None else os_name
    if arch is None:
        arch = _windows_architecture() if os_name == "win32" else platform.machine()
        if arch.casefold() in ("amd64", "x86_64"):
            arch = "x64"
    if windows_build is None and os_name == "win32" and hasattr(sys, "getwindowsversion"):
        windows_build = sys.getwindowsversion().build
    gpu_vendor, devices, gpu_warnings = detect_gpu(runner=runner, os_name=os_name)
    warnings = list(gpu_warnings)
    free_bytes = None
    try:
        directory = Path(os.path.abspath(data_root))
        # Disk evidence must come from the explicit root's volume, never a linked
        # ancestor's unrelated target. No directory is created by this probe.
        for candidate in (directory, *directory.parents):
            try:
                info = candidate.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise ValueError()
        while not directory.exists() and directory.parent != directory:
            directory = directory.parent
        disk = disk_probe(directory)
        value = disk.free if hasattr(disk, "free") else disk
        if type(value) is not int or value < 0:
            raise ValueError()
        free_bytes = value
    except (OSError, ValueError, TypeError):
        warnings.append("DISK_DETECTION_UNAVAILABLE")
    return EngineHardware(os_name, arch, windows_build, gpu_vendor, devices,
                          free_bytes, tuple(warnings))
