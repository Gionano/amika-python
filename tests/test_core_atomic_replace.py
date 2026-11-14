"""Windows transient sharing failures preserve atomic-write ownership."""

import ctypes
from ctypes import wintypes
import os
from threading import Thread
import time

import pytest

from amika.core import files


@pytest.mark.skipif(os.name != "nt", reason="Windows delete-sharing contract")
@pytest.mark.parametrize("winerror", [5, 32, 33])
def test_transient_windows_replacement_reuses_one_written_and_synced_file(monkeypatch, tmp_path, winerror):
    path = tmp_path / "atomic.json"
    path.write_bytes(b"before")
    replace, fsync = files.os.replace, files.os.fsync
    attempts, syncs = [], []

    def sharing(source, destination):
        attempts.append((source, destination))
        if len(attempts) <= 2:
            error = PermissionError("fixture sharing conflict")
            error.winerror = winerror
            raise error
        return replace(source, destination)

    def sync(fd):
        syncs.append(fd)
        return fsync(fd)

    monkeypatch.setattr(files.os, "replace", sharing)
    monkeypatch.setattr(files.os, "fsync", sync)
    files.atomic_write(path, b"after")
    assert path.read_bytes() == b"after"
    assert len(attempts) == 3 and len(set(attempts)) == 1 and len(syncs) == 1
    assert list(tmp_path.iterdir()) == [path]


def test_other_replacement_errors_fail_without_retry_and_preserve_the_old_file(monkeypatch, tmp_path):
    path = tmp_path / "atomic.json"
    path.write_bytes(b"before")
    attempts = []

    def failure(source, destination):
        attempts.append((source, destination))
        raise FileNotFoundError("fixture missing parent")

    monkeypatch.setattr(files.os, "replace", failure)
    with pytest.raises(files.StorageError):
        files.atomic_write(path, b"after")
    assert len(attempts) == 1 and path.read_bytes() == b"before"
    assert list(tmp_path.iterdir()) == [path]


def held_reader(path):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    handle = kernel.CreateFileW(str(path), 0x80000000, 1, None, 3, 128, None)
    assert handle not in (None, ctypes.c_void_p(-1).value)
    return kernel, handle


@pytest.mark.skipif(os.name != "nt", reason="Real Windows held-reader fixture")
def test_real_reader_released_during_retry_allows_atomic_publication(tmp_path):
    path = tmp_path / "atomic.json"
    path.write_bytes(b"before")
    kernel, handle = held_reader(path)
    closed = []

    def release():
        time.sleep(.05)
        closed.append(bool(kernel.CloseHandle(handle)))

    thread = Thread(target=release)
    thread.start()
    try:
        files.atomic_write(path, b"after")
    finally:
        thread.join(1)
    assert not thread.is_alive() and closed == [True]
    assert path.read_bytes() == b"after" and list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(os.name != "nt", reason="Real Windows held-reader fixture")
def test_persistent_reader_exhausts_bounded_retry_without_replacing_old_data(tmp_path):
    path = tmp_path / "atomic.json"
    path.write_bytes(b"before")
    kernel, handle = held_reader(path)
    started = time.monotonic()
    try:
        with pytest.raises(files.StorageError):
            files.atomic_write(path, b"after")
    finally:
        assert kernel.CloseHandle(handle)
    assert time.monotonic() - started < 1
    assert path.read_bytes() == b"before" and list(tmp_path.iterdir()) == [path]
