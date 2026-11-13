"""Explicit source/frozen parent-crash probe using retained Windows handles."""

import argparse
import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import uuid


REPOSITORY = Path(__file__).resolve().parents[1]
MAX_READY_BYTES = 64 * 1024
_DIRECTORY = re.compile(r"amika-avatar-[0-9a-f]{32}")
_NONCE = re.compile(r"[0-9a-f]{32}")


class ProbeError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Identity:
    pid: int
    created: int


def _identity(value):
    if (type(value) is not dict or set(value) != {"pid", "created_100ns"}
            or type(value["pid"]) is not int or not 0 < value["pid"] < 2**32
            or type(value["created_100ns"]) is not int
            or not 0 < value["created_100ns"] < 2**64):
        raise ProbeError("invalid_process_identity")
    return Identity(value["pid"], value["created_100ns"])


def _ready(value, stage):
    if (type(value) is not dict or value.get("phase") != "ready"
            or value.get("stage") != stage):
        raise ProbeError("invalid_readiness")
    parent = _identity(value.get("parent"))
    children = value.get("children")
    if type(children) is not list or not 1 <= len(children) <= 16:
        raise ProbeError("invalid_children")
    identities = tuple(_identity(item) for item in children)
    if (len({item.pid for item in identities}) != len(identities)
            or any(item.pid == parent.pid or item.created < parent.created for item in identities)):
        raise ProbeError("invalid_children")
    job = value.get("job")
    if (type(job) is not dict or job.get("protected") is not True
            or job.get("handle_inheritable") is not False):
        raise ProbeError("unverified_job_ownership")
    name = value.get("snapshot_directory")
    if (stage == "bootstrap" and name is not None) or (stage != "bootstrap"
            and (not isinstance(name, str) or _DIRECTORY.fullmatch(name) is None)):
        raise ProbeError("invalid_snapshot_ownership")
    nonce = value.get("trigger_nonce")
    if not isinstance(nonce, str) or _NONCE.fullmatch(nonce) is None:
        raise ProbeError("invalid_trigger_nonce")
    return parent, identities, name, nonce


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ProbeError("duplicate_report_fields")
        result[key] = value
    return result


def _read_json(path):
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_READY_BYTES + 1)
    except (FileNotFoundError, PermissionError):
        return None
    if len(raw) > MAX_READY_BYTES:
        raise ProbeError("oversized_report")
    try:
        return json.loads(raw, object_pairs_hook=_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise ProbeError("invalid_report") from None


def _inside_repository(path):
    path = Path(path).resolve()
    if not path.is_relative_to(REPOSITORY) or path == REPOSITORY:
        raise ProbeError("path_outside_repository")
    return path


class WindowsProcesses:
    def __init__(self):
        if os.name != "nt":
            raise ProbeError("unsupported_platform")
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.api.OpenProcess.restype = wintypes.HANDLE
        self.api.GetProcessTimes.argtypes = [wintypes.HANDLE,
            *([ctypes.POINTER(wintypes.FILETIME)] * 4)]
        self.api.GetProcessTimes.restype = wintypes.BOOL
        self.api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.api.WaitForSingleObject.restype = wintypes.DWORD
        self.api.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.api.TerminateProcess.restype = wintypes.BOOL
        self.api.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.api.GetExitCodeProcess.restype = wintypes.BOOL
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]
        self.api.CloseHandle.restype = wintypes.BOOL
        self.api.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        self.api.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

    def launched_identity(self, process):
        # Popen keeps this exact launcher handle alive, including when a venv
        # redirector launches a distinct CPython process with the dependencies.
        values = [wintypes.FILETIME() for _ in range(4)]
        if not self.api.GetProcessTimes(int(process._handle),
                                       *(ctypes.byref(item) for item in values)):
            raise ProbeError("launcher_identity_unavailable")
        return Identity(process.pid, values[0].dwLowDateTime | values[0].dwHighDateTime << 32)

    def parents(self):
        class Entry(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]

        self.api.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        self.api.Process32FirstW.restype = wintypes.BOOL
        self.api.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
        self.api.Process32NextW.restype = wintypes.BOOL
        snapshot = self.api.CreateToolhelp32Snapshot(2, 0)
        if snapshot in (None, ctypes.c_void_p(-1).value):
            raise ProbeError("process_lineage_unavailable")
        result = {}
        try:
            item = Entry()
            item.dwSize = ctypes.sizeof(Entry)
            available = self.api.Process32FirstW(snapshot, ctypes.byref(item))
            count = 0
            while available:
                count += 1
                if count > 65536:
                    raise ProbeError("process_lineage_unavailable")
                result[item.th32ProcessID] = item.th32ParentProcessID
                available = self.api.Process32NextW(snapshot, ctypes.byref(item))
            return result
        finally:
            if not self.api.CloseHandle(snapshot):
                raise ProbeError("process_handle_close_failed")

    def read_identity(self, pid):
        handle = self.api.OpenProcess(0x100000 | 0x1000, False, pid)
        if not handle:
            raise ProbeError("process_identity_unavailable")
        try:
            values = [wintypes.FILETIME() for _ in range(4)]
            if not self.api.GetProcessTimes(handle, *(ctypes.byref(item) for item in values)):
                raise ProbeError("process_identity_unavailable")
            return Identity(pid, values[0].dwLowDateTime | values[0].dwHighDateTime << 32)
        finally:
            if not self.api.CloseHandle(handle):
                raise ProbeError("process_handle_close_failed")

    def verify_descendant(self, child, ancestor):
        if child == ancestor:
            return
        if child.created < ancestor.created:
            raise ProbeError("parent_identity_mismatch")
        parents, current = self.parents(), child
        for _ in range(16):
            pid = parents.get(current.pid)
            if pid == ancestor.pid:
                return
            if not pid or pid == current.pid:
                break
            current = self.read_identity(pid)
            if not ancestor.created <= current.created <= child.created:
                break
        raise ProbeError("parent_identity_mismatch")

    def descendants(self, owner):
        # Read only this owned tree. Snapshot entries are never used directly
        # for termination: each observed child receives a read-only handle and
        # its creation time is retained before the known owner is crashed.
        parents = self.parents()
        included, frontier = set(), {owner.pid}
        for _ in range(16):
            following = {pid for pid, parent in parents.items()
                         if parent in frontier and pid != owner.pid and pid not in included}
            if not following:
                break
            included.update(following)
            if len(included) > 64:
                raise ProbeError("owned_tree_too_large")
            frontier = following
        identities = []
        for pid in sorted(included):
            identity = self.read_identity(pid)
            if identity.created < owner.created:
                raise ProbeError("process_identity_changed")
            identities.append(identity)
        return identities

    def direct_children(self, owner):
        result = [self.read_identity(pid) for pid, parent in self.parents().items()
                  if parent == owner.pid and pid != owner.pid]
        if any(item.created < owner.created for item in result):
            raise ProbeError("process_identity_changed")
        return result

    def open(self, identity, *, owned_parent=False):
        rights = 0x100000 | 0x1000  # SYNCHRONIZE and QUERY_LIMITED_INFORMATION.
        if owned_parent:
            rights |= 0x0001  # Termination rights exist only for our created parent.
        handle = self.api.OpenProcess(rights, False, identity.pid)
        if not handle:
            raise ProbeError("process_handle_unavailable")
        result = ProcessHandle(self.api, handle, identity, owned_parent)
        try:
            result.verify_identity()
        except BaseException:
            result.close()
            raise
        return result


class ProcessHandle:
    def __init__(self, api, handle, identity, owned_parent):
        self.api, self.handle = api, handle
        self.identity, self.owned_parent = identity, owned_parent

    def verify_identity(self):
        values = [wintypes.FILETIME() for _ in range(4)]
        if not self.api.GetProcessTimes(self.handle, *(ctypes.byref(item) for item in values)):
            raise ProbeError("process_identity_unavailable")
        created = values[0].dwLowDateTime | values[0].dwHighDateTime << 32
        if created != self.identity.created:
            raise ProbeError("process_identity_changed")

    def exited(self):
        state = self.api.WaitForSingleObject(self.handle, 0)
        if state == 0:
            return True
        if state == 258:
            return False
        raise ProbeError("process_wait_failed")

    def terminate(self):
        if not self.owned_parent:
            raise ProbeError("unowned_termination")
        self.verify_identity()
        if not self.exited() and not self.api.TerminateProcess(self.handle, 73):
            raise ProbeError("owned_termination_failed")

    def exit_code(self):
        value = wintypes.DWORD()
        if not self.api.GetExitCodeProcess(self.handle, ctypes.byref(value)):
            raise ProbeError("process_exit_code_unavailable")
        return value.value

    def close(self):
        if self.handle is not None:
            if not self.api.CloseHandle(self.handle):
                raise ProbeError("process_handle_close_failed")
            self.handle = None


def _wait_for(predicate, seconds, *, clock=time.monotonic, sleep=time.sleep):
    deadline = clock() + seconds
    while not predicate():
        if clock() >= deadline:
            return False
        sleep(0.01)
    return True


def _wait_ready(path, process, seconds, observe=None):
    document = None

    def available():
        nonlocal document
        document = _read_json(path)
        if document is not None:
            if type(document) is not dict:
                raise ProbeError("invalid_readiness")
            if observe is not None:
                observe(document)
            if document.get("phase") == "ready":
                return True
            if document.get("phase") != "starting":
                raise ProbeError("invalid_readiness")
        if process.poll() is not None:
            raise ProbeError("parent_exited_before_readiness")
        return False

    if not _wait_for(available, seconds):
        raise ProbeError("readiness_timeout")
    return document


def _trigger(path, nonce):
    data = json.dumps({"nonce": nonce, "action": "exit"}, separators=(",", ":")).encode()
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


class PreservationFixtures:
    """One authenticated live partial lease and one unsigned unknown directory."""

    def __init__(self, cache):
        from amika.avatar.model import ModelDescriptor
        from amika.avatar.recovery import (
            claim_snapshot_directory, claim_snapshot_file, process_identity,
            register_snapshot_owner,
        )
        from amika.avatar.snapshot import SnapshotLease

        self.cache = cache
        self.live = cache / ("amika-avatar-" + uuid.uuid4().hex)
        self.unknown = cache / ("amika-avatar-" + uuid.uuid4().hex)
        self.live_bytes = b"live-owner-must-survive"
        self.unknown_bytes = b"unsigned-data-must-survive"
        self.owner = process_identity()
        metadata = json.dumps({"Version": 3, "FileReferences": {
            "Moc": "asset-0000.bin", "Textures": ["asset-0000.bin"]}}, separators=(",", ":"))
        descriptor = ModelDescriptor(self.live / "snapshot.model3.json",
            (self.live / "asset-0000.bin",), (), (), (), (), metadata)
        self.lease = SnapshotLease(descriptor, (), self.live, cache,
            ("asset-0000.bin", "snapshot.model3.json", "manifest.json"))
        cache.mkdir(parents=True, exist_ok=True)
        register_snapshot_owner(self.lease, self.owner)
        self.live.mkdir()
        if not claim_snapshot_directory(self.lease, self.owner):
            raise ProbeError("preservation_fixture_unclaimed")
        with (self.live / "asset-0000.bin").open("xb") as stream:
            if not claim_snapshot_file(self.lease, "asset-0000.bin", stream, self.owner):
                raise ProbeError("preservation_fixture_unclaimed")
            stream.write(self.live_bytes)
            stream.flush()
            os.fsync(stream.fileno())
        self.unknown.mkdir()
        (self.unknown / "sentinel.txt").write_bytes(self.unknown_bytes)
        self.unknown_journal = cache / (self.unknown.name + ".owner")
        self.unknown_journal.write_bytes(b"unsigned-invalid-owner-record")

    def preserved(self):
        return (self.live / "asset-0000.bin").read_bytes() == self.live_bytes and (
            self.unknown / "sentinel.txt").read_bytes() == self.unknown_bytes

    def cleanup(self):
        from amika.avatar.recovery import unregister_snapshot_owner
        from amika.avatar.physics import _pin_cache, _pin_directory

        # These exclusively created fixtures have known exact contents. Retain
        # any unexpected mutation rather than recursively deleting a directory.
        with _pin_cache(self.cache):
            for directory, name, expected in (
                    (self.live, "asset-0000.bin", self.live_bytes),
                    (self.unknown, "sentinel.txt", self.unknown_bytes)):
                with _pin_directory(directory):
                    if set(item.name for item in directory.iterdir()) != {name}:
                        raise ProbeError("preservation_fixture_changed")
                    if (directory / name).read_bytes() != expected:
                        raise ProbeError("preservation_fixture_changed")
                    (directory / name).unlink()
                directory.rmdir()
            unregister_snapshot_owner(self.lease, self.owner)
            if self.unknown_journal.read_bytes() != b"unsigned-invalid-owner-record":
                raise ProbeError("preservation_fixture_changed")
            self.unknown_journal.unlink()


def _launch(command, log, *, process_factory=subprocess.Popen, env=None):
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    return process_factory(command, cwd=REPOSITORY, stdout=log, stderr=subprocess.STDOUT,
                           creationflags=flags, env=env)


def _target(args):
    if args.executable:
        return [str(_inside_repository(args.executable))]
    return [sys.executable, "-m", "amika"]


def _recovery_target(args):
    if args.executable:
        return _target(args), None
    # Keep the venv dependencies while giving the observer an exact process
    # handle for timeout cleanup, without a venv redirector in this restart.
    environment = os.environ.copy()
    environment["__PYVENV_LAUNCHER__"] = sys.executable
    return [sys._base_executable, "-m", "amika"], environment


def run_probe(args, *, process_factory=subprocess.Popen, processes=None,
              fixtures_factory=PreservationFixtures):
    data_dir = _inside_repository(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=False)
    cache = data_dir / "cache/avatar-prepared"
    cache.mkdir(parents=True)
    result = {"stage": args.stage, "method": args.method,
              "parent_kind": "frozen" if args.executable else "source",
              "migration_complete": False, "physical_aec_passed": False}
    handles, parent, unrelated, fixtures = [], None, None, None
    parent_handle, launched = None, None
    try:
        processes = processes or WindowsProcesses()
        fixtures = fixtures_factory(cache)
        with (data_dir / "unrelated.log").open("wb") as unrelated_log, (
                data_dir / "parent.log").open("wb") as parent_log:
            unrelated = _launch([sys._base_executable, "-c", "import time; time.sleep(120)"],
                                 unrelated_log, process_factory=process_factory)
            command = _target(args) + ["--parent-crash-fixture", args.stage,
                "--data-dir", str(data_dir), "--report", str(data_dir / "ready.json")]
            if args.stage == "renderer":
                command += ["--avatar", str(args.model)]
            parent = _launch(command, parent_log, process_factory=process_factory)
            launched = processes.launched_identity(parent)

            def observe(document):
                nonlocal parent_handle
                if type(document) is not dict or document.get("stage") != args.stage:
                    raise ProbeError("invalid_readiness")
                owner = _identity(document.get("parent"))
                if parent_handle is not None:
                    if owner != parent_handle.identity:
                        raise ProbeError("parent_identity_changed")
                    return
                processes.verify_descendant(owner, launched)
                parent_handle = processes.open(owner, owned_parent=True)
                handles.append(parent_handle)

            document = _wait_ready(data_dir / "ready.json", parent, args.timeout, observe)
            owner, children, snapshot, nonce = _ready(document, args.stage)
            child_handles = []
            observed = {item.pid: item for item in children}
            for identity in processes.descendants(owner):
                if identity.pid in observed and observed[identity.pid] != identity:
                    raise ProbeError("child_identity_changed")
                observed[identity.pid] = identity
            for identity in observed.values():
                processes.verify_descendant(identity, owner)
                child_handle = processes.open(identity)
                child_handles.append(child_handle)
                handles.append(child_handle)
            if parent_handle.exited() or any(item.exited() for item in child_handles):
                raise ProbeError("process_exited_before_crash")
            if unrelated.poll() is not None:
                raise ProbeError("unrelated_exited_before_crash")
            result.update(job_protected=True, inherited_handle=False,
                          observed_owned_children=len(child_handles), ready=True,
                          launcher_matches_actual_parent=launched == owner)
            if args.method == "terminate":
                parent_handle.terminate()
            else:
                _trigger(data_dir / "crash.now", nonce)
            result["parent_exited"] = _wait_for(parent_handle.exited, 10)
            result["owned_children_exited"] = _wait_for(
                lambda: all(item.exited() for item in child_handles), 10)
            result["unrelated_survived_crash"] = unrelated.poll() is None
            if not result["parent_exited"] or not result["owned_children_exited"]:
                raise ProbeError("owned_process_exit_timeout")
            result["parent_exit_code"] = parent_handle.exit_code()
            if not _wait_for(lambda: parent.poll() is not None, 5):
                raise ProbeError("launcher_exit_timeout")
            result["launcher_exit_code"] = parent.returncode
            if args.method == "os-exit" and result["parent_exit_code"] != 73:
                raise ProbeError("unexpected_parent_exit")
            with (data_dir / "recovery.log").open("wb") as recovery_log:
                target, environment = _recovery_target(args)
                recovery = _launch(target + ["--recover-avatar-cache",
                    "--data-dir", str(data_dir), "--report", str(data_dir / "recovery.json")],
                    recovery_log, process_factory=process_factory, env=environment)
                if not _wait_for(lambda: recovery.poll() is not None, 30):
                    recovery.terminate()
                    recovery.wait(timeout=5)
                    raise ProbeError("recovery_timeout")
            report = _read_json(data_dir / "recovery.json")
            if (recovery.returncode != 0 or type(report) is not dict
                    or report.get("owned_worker_stopped") is not True):
                raise ProbeError("recovery_failed")
            recovered = report.get("recovery")
            if (type(recovered) is not dict or any(type(recovered.get(key)) is not int
                    or recovered[key] < 0 for key in
                    ("scanned", "recovered", "live", "preserved", "failed", "removed_files"))
                    or recovered["failed"] != 0 or recovered["live"] < 1):
                raise ProbeError("invalid_recovery_evidence")
            result["recovery"] = recovered
            result["dead_snapshot_reclaimed"] = snapshot is None or (
                not (cache / snapshot).exists() and not (cache / (snapshot + ".owner")).exists())
            result["live_and_unknown_preserved"] = fixtures.preserved()
            result["unrelated_survived_recovery"] = unrelated.poll() is None
            if args.stage != "bootstrap" and recovered["recovered"] < 1:
                raise ProbeError("dead_snapshot_not_recovered")
    except ProbeError as error:
        result["error_code"] = error.code
    except Exception as error:
        result["error_type"] = type(error).__name__
    finally:
        cleanup = True
        if parent is not None:
            try:
                if parent_handle is not None:
                    if not parent_handle.exited():
                        parent_handle.terminate()
                        if not _wait_for(parent_handle.exited, 5):
                            cleanup = False
                elif parent.poll() is None:
                    if launched is not None:
                        direct = processes.direct_children(launched)
                        # A venv redirector or frozen bootloader may own one
                        # actual parent. Validate lineage/creation before cleanup;
                        # never terminate the untrusted report's arbitrary PID.
                        if len(direct) == 1:
                            processes.verify_descendant(direct[0], launched)
                            actual = processes.open(direct[0], owned_parent=True)
                            handles.append(actual)
                            actual.terminate()
                            if not _wait_for(actual.exited, 5):
                                cleanup = False
                    parent.terminate()  # Popen retains the process we created.
                parent.wait(timeout=5)
            except Exception:
                cleanup = False
        if unrelated is not None:
            try:
                if unrelated.poll() is None:
                    unrelated.terminate()  # Only this independently created helper.
                unrelated.wait(timeout=5)
            except Exception:
                cleanup = False
        for handle in reversed(handles):
            try:
                handle.close()
            except Exception:
                cleanup = False
        if fixtures is not None:
            try:
                fixtures.cleanup()
            except Exception:
                cleanup = False
        result["probe_resources_closed"] = cleanup
    result["parent_crash_recovery_verified"] = (not result.get("error_code")
        and not result.get("error_type") and result.get("parent_exited", False)
        and result.get("owned_children_exited", False)
        and result.get("unrelated_survived_crash", False)
        and result.get("unrelated_survived_recovery", False)
        and result.get("dead_snapshot_reclaimed", False)
        and result.get("live_and_unknown_preserved", False)
        and result["probe_resources_closed"])
    report_path = _inside_repository(args.report) if args.report else data_dir / "result.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("bootstrap", "partial", "renderer"), default="partial")
    parser.add_argument("--method", choices=("terminate", "os-exit"), default="terminate")
    parser.add_argument("--model", type=Path)
    parser.add_argument("--executable", type=Path, help="Explicit frozen Amika.exe in this repository.")
    parser.add_argument("--data-dir", type=Path,
                        default=REPOSITORY / ".local/parent-crash-audit" / ("run-" + uuid.uuid4().hex))
    parser.add_argument("--report", type=Path)
    parser.add_argument("--timeout", type=float, default=60)
    args = parser.parse_args(argv)
    if not 0.1 <= args.timeout <= 120:
        parser.error("timeout must be between 0.1 and 120 seconds")
    if args.stage == "renderer" and args.model is None:
        parser.error("renderer stage requires an explicitly selected model")
    if args.stage != "renderer" and args.model is not None:
        parser.error("model is only used for the renderer stage")
    try:
        result = run_probe(args)
    except FileExistsError:
        result = {"parent_crash_recovery_verified": False, "error_code": "data_directory_exists"}
    except ProbeError as error:
        result = {"parent_crash_recovery_verified": False, "error_code": error.code}
    print(json.dumps(result, indent=2))
    return 0 if result["parent_crash_recovery_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
