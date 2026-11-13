"""Observer regression fixtures never spawn devices, providers, or real processes."""

import argparse
import json
import subprocess

import pytest

from scripts import probe_parent_crash as probe


OWNER = probe.Identity(21, 2100)
LAUNCHER = probe.Identity(20, 2000)
CHILD = probe.Identity(30, 3000)
GRANDCHILD = probe.Identity(31, 3100)
SNAPSHOT = "amika-avatar-" + "a" * 32
NONCE = "b" * 32


def identity(value):
    return {"pid": value.pid, "created_100ns": value.created}


def ready(stage="partial", phase="ready"):
    return {"phase": phase, "stage": stage, "parent": identity(OWNER),
            "children": [identity(CHILD)],
            "job": {"protected": True, "handle_inheritable": False},
            "snapshot_directory": None if stage == "bootstrap" else SNAPSHOT,
            "trigger_nonce": NONCE}


@pytest.mark.parametrize("mutation,code", [
    (lambda value: value.update(phase="starting"), "invalid_readiness"),
    (lambda value: value.update(stage="renderer"), "invalid_readiness"),
    (lambda value: value["parent"].update(pid=True), "invalid_process_identity"),
    (lambda value: value["parent"].update(created_100ns=0), "invalid_process_identity"),
    (lambda value: value.update(children=[]), "invalid_children"),
    (lambda value: value["children"].append(identity(CHILD)), "invalid_children"),
    (lambda value: value.update(children=[identity(OWNER)]), "invalid_children"),
    (lambda value: value["children"][0].update(created_100ns=1), "invalid_children"),
    (lambda value: value["job"].update(protected=1), "unverified_job_ownership"),
    (lambda value: value["job"].update(handle_inheritable=True), "unverified_job_ownership"),
    (lambda value: value.update(snapshot_directory="../foreign"), "invalid_snapshot_ownership"),
    (lambda value: value.update(trigger_nonce="../marker"), "invalid_trigger_nonce"),
])
def test_readiness_rejects_untrusted_ownership(mutation, code):
    document = ready()
    mutation(document)
    with pytest.raises(probe.ProbeError, match=code):
        probe._ready(document, "partial")


def test_bootstrap_requires_no_snapshot():
    assert probe._ready(ready("bootstrap"), "bootstrap")[2] is None
    document = ready("bootstrap")
    document["snapshot_directory"] = SNAPSHOT
    with pytest.raises(probe.ProbeError, match="invalid_snapshot_ownership"):
        probe._ready(document, "bootstrap")


@pytest.mark.parametrize("contents,code", [
    (b'{"phase":"ready","phase":"starting"}', "duplicate_report_fields"),
    (b'{"value":NaN}', "invalid_report"),
    (b"[]" * (probe.MAX_READY_BYTES // 2 + 1), "oversized_report"),
    (b"\xff", "invalid_report"),
])
def test_report_parser_rejects_ambiguous_data(tmp_path, contents, code):
    path = tmp_path / "report.json"
    path.write_bytes(contents)
    with pytest.raises(probe.ProbeError, match=code):
        probe._read_json(path)


def test_report_missing_is_pending(tmp_path):
    assert probe._read_json(tmp_path / "not-yet.json") is None


def test_report_exclusive_write_is_pending():
    class BusyReport:
        def open(self, *args):
            raise PermissionError("exclusive diagnostic report write")

    assert probe._read_json(BusyReport()) is None


def test_starting_report_is_observed_before_readiness(monkeypatch, tmp_path):
    documents = iter([ready(phase="starting"), ready()])
    observed = []
    monkeypatch.setattr(probe, "_read_json", lambda _: next(documents))
    monkeypatch.setattr(probe.time, "sleep", lambda _: None)
    process = argparse.Namespace(poll=lambda: None)
    result = probe._wait_ready(tmp_path / "ready.json", process, 1, observed.append)
    assert result["phase"] == "ready"
    assert [document["phase"] for document in observed] == ["starting", "ready"]


def test_non_object_readiness_rejected(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "_read_json", lambda _: [])
    with pytest.raises(probe.ProbeError, match="invalid_readiness"):
        probe._wait_ready(tmp_path / "ready.json", argparse.Namespace(poll=lambda: None), 1)


def test_readiness_timeout_is_bounded(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "_wait_for", lambda *args, **kwargs: False)
    with pytest.raises(probe.ProbeError, match="readiness_timeout"):
        probe._wait_ready(tmp_path / "ready.json", argparse.Namespace(poll=lambda: None), 1)


def test_trigger_is_exclusive_and_nonce_bound(tmp_path):
    path = tmp_path / "crash.now"
    probe._trigger(path, NONCE)
    assert json.loads(path.read_text()) == {"nonce": NONCE, "action": "exit"}
    with pytest.raises(FileExistsError):
        probe._trigger(path, "c" * 32)
    assert json.loads(path.read_text())["nonce"] == NONCE


def test_probe_paths_cannot_escape_repository(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "REPOSITORY", tmp_path)
    with pytest.raises(probe.ProbeError, match="path_outside_repository"):
        probe._inside_repository(tmp_path / ".." / "elsewhere")
    with pytest.raises(probe.ProbeError, match="path_outside_repository"):
        probe._inside_repository(tmp_path)


def lineage(parents, identities):
    processes = probe.WindowsProcesses.__new__(probe.WindowsProcesses)
    processes.parents = lambda: parents
    processes.read_identity = lambda pid: identities[pid]
    return processes


def test_launcher_redirector_identity_has_verified_ancestry():
    processes = lineage({OWNER.pid: LAUNCHER.pid, CHILD.pid: OWNER.pid}, {OWNER.pid: OWNER})
    processes.verify_descendant(OWNER, LAUNCHER)
    processes.verify_descendant(CHILD, LAUNCHER)


@pytest.mark.parametrize("parents,identities,child", [
    ({30: 21, 21: 20}, {21: probe.Identity(21, 1999)}, CHILD),
    ({30: 21, 21: 20}, {21: probe.Identity(21, 4000)}, CHILD),
    ({30: 30}, {}, CHILD),
    ({30: 22, 22: 30}, {22: probe.Identity(22, 2200), 30: CHILD}, CHILD),
    ({30: 99}, {99: probe.Identity(99, 2500)}, CHILD),
    ({30: 20}, {}, probe.Identity(30, 1999)),
])
def test_lineage_rejects_reused_or_unrelated_processes(parents, identities, child):
    with pytest.raises(probe.ProbeError, match="parent_identity_mismatch"):
        lineage(parents, identities).verify_descendant(child, LAUNCHER)


class HandleAPI:
    def __init__(self, created):
        self.created, self.terminated, self.opened = created, [], []

    def OpenProcess(self, rights, inherit, pid):
        self.opened.append((rights, inherit, pid))
        return 123

    def GetProcessTimes(self, handle, created, *unused):
        created._obj.dwLowDateTime = self.created & 0xffffffff
        created._obj.dwHighDateTime = self.created >> 32
        return True

    def WaitForSingleObject(self, handle, timeout):
        return 258

    def TerminateProcess(self, handle, code):
        self.terminated.append((handle, code))
        return True

    def CloseHandle(self, handle):
        return True


def test_child_handles_have_no_termination_rights():
    processes = probe.WindowsProcesses.__new__(probe.WindowsProcesses)
    processes.api = HandleAPI(CHILD.created)
    handle = processes.open(CHILD)
    assert processes.api.opened == [(0x100000 | 0x1000, False, CHILD.pid)]
    with pytest.raises(probe.ProbeError, match="unowned_termination"):
        handle.terminate()
    assert processes.api.terminated == []


def test_filetime_mismatch_blocks_parent_termination():
    api = HandleAPI(OWNER.created + 1)
    handle = probe.ProcessHandle(api, 123, OWNER, True)
    with pytest.raises(probe.ProbeError, match="process_identity_changed"):
        handle.terminate()
    assert api.terminated == []


class FakeProcess:
    def __init__(self, scenario, pid):
        self.scenario, self.pid, self.returncode = scenario, pid, None

    def poll(self):
        if not self.scenario.alive[self.pid]:
            self.returncode = 73 if self.pid == LAUNCHER.pid else 0
        return self.returncode

    def terminate(self):
        self.scenario.terminated.append(self.pid)
        self.scenario.alive[self.pid] = False

    def wait(self, timeout):
        if self.poll() is None:
            raise subprocess.TimeoutExpired("fixture", timeout)
        return self.returncode


class FakeHandle:
    def __init__(self, scenario, value, owned_parent):
        self.scenario, self.identity = scenario, value
        self.owned_parent, self.closed = owned_parent, False

    def exited(self):
        if self.identity == OWNER and (self.scenario.data / "crash.now").exists():
            self.scenario.crash_owner()
        return not self.scenario.alive[self.identity.pid]

    def terminate(self):
        assert self.owned_parent and self.identity == OWNER
        self.scenario.terminated.append(self.identity.pid)
        self.scenario.crash_owner()

    def exit_code(self):
        return 73

    def close(self):
        self.closed = True


class FakeScenario:
    def __init__(self, data, *, child_timeout=False, forged_owner=False,
                 launcher_exited=False, recovery_timeout=False):
        self.data, self.child_timeout = data, child_timeout
        self.forged_owner, self.launcher_exited = forged_owner, launcher_exited
        self.recovery_timeout = recovery_timeout
        self.alive = {10: True, 20: True, 21: True, 30: True, 31: True, 40: True}
        self.terminated, self.handles, self.commands = [], [], []
        self.launches, self.fixture_cleaned = 0, False

    def factory(self, command, **kwargs):
        self.commands.append((command, kwargs))
        self.launches += 1
        if self.launches == 1:
            return FakeProcess(self, 10)
        if self.launches == 2:
            stage = command[command.index("--parent-crash-fixture") + 1]
            document = ready(stage)
            if self.forged_owner:
                document["parent"] = {"pid": 99, "created_100ns": 2100}
            if stage != "bootstrap":
                directory = self.data / "cache/avatar-prepared" / SNAPSHOT
                directory.mkdir()
                (directory / "asset-0000.bin").write_bytes(b"owned-partial")
                directory.with_suffix(".owner").write_bytes(b"fixture-only")
            (self.data / "ready.json").write_text(json.dumps(document))
            return FakeProcess(self, LAUNCHER.pid)
        if not self.recovery_timeout:
            directory = self.data / "cache/avatar-prepared" / SNAPSHOT
            if directory.exists():
                (directory / "asset-0000.bin").unlink()
                directory.rmdir()
                directory.with_suffix(".owner").unlink()
            (self.data / "recovery.json").write_text(json.dumps({
                "owned_worker_stopped": True,
                "recovery": {"scanned": 3, "recovered": 1, "live": 1,
                             "preserved": 1, "failed": 0, "removed_files": 1}}))
            self.alive[40] = False
        return FakeProcess(self, 40)

    def launched_identity(self, process):
        assert process.pid == LAUNCHER.pid
        return LAUNCHER

    def verify_descendant(self, child, ancestor):
        assert ancestor in (OWNER, LAUNCHER)
        if child.pid == 99:
            raise probe.ProbeError("parent_identity_mismatch")

    def descendants(self, owner):
        assert owner == OWNER
        if self.launcher_exited:
            self.alive[LAUNCHER.pid] = False
            raise probe.ProbeError("process_lineage_unavailable")
        return [CHILD, GRANDCHILD]

    def direct_children(self, owner):
        assert owner == LAUNCHER
        return [OWNER]

    def open(self, value, *, owned_parent=False):
        assert value in (OWNER, CHILD, GRANDCHILD)
        assert owned_parent is (value == OWNER)
        handle = FakeHandle(self, value, owned_parent)
        self.handles.append(handle)
        return handle

    def crash_owner(self):
        self.alive[OWNER.pid] = False
        self.alive[LAUNCHER.pid] = False
        if not self.child_timeout:
            self.alive[CHILD.pid] = self.alive[GRANDCHILD.pid] = False

    def fixtures(self, cache):
        assert cache == self.data / "cache/avatar-prepared"
        return argparse.Namespace(preserved=lambda: True, cleanup=self.cleanup)

    def cleanup(self):
        self.fixture_cleaned = True


def run_scenario(monkeypatch, tmp_path, *, stage="partial", method="terminate", **options):
    monkeypatch.setattr(probe, "REPOSITORY", tmp_path)
    # Fixture predicates settle immediately; never wait for real processes.
    monkeypatch.setattr(probe, "_wait_for", lambda predicate, *a, **kw: bool(predicate()))
    scenario = FakeScenario(tmp_path / "run", **options)
    args = argparse.Namespace(data_dir=scenario.data, stage=stage, method=method,
                              model=None, executable=None, timeout=1, report=None)
    result = probe.run_probe(args, process_factory=scenario.factory,
                             processes=scenario, fixtures_factory=scenario.fixtures)
    return scenario, result


@pytest.mark.parametrize("stage,method", [
    ("bootstrap", "terminate"), ("partial", "terminate"), ("partial", "os-exit"),
])
def test_probe_observes_redirector_children_and_recovery(monkeypatch, tmp_path, stage, method):
    scenario, result = run_scenario(monkeypatch, tmp_path, stage=stage, method=method)
    assert result["parent_crash_recovery_verified"] is True
    assert result["launcher_matches_actual_parent"] is False
    assert result["observed_owned_children"] == 2
    assert result["migration_complete"] is False
    assert result["physical_aec_passed"] is False
    assert CHILD.pid not in scenario.terminated and GRANDCHILD.pid not in scenario.terminated
    assert scenario.terminated[-1] == 10
    assert all(handle.closed for handle in scenario.handles)
    assert scenario.fixture_cleaned
    recovery_command, recovery_options = scenario.commands[-1]
    assert "--recover-avatar-cache" in recovery_command
    assert recovery_options["env"]["__PYVENV_LAUNCHER__"] == probe.sys.executable


def test_child_exit_timeout_never_terminates_observed_children(monkeypatch, tmp_path):
    scenario, result = run_scenario(monkeypatch, tmp_path, child_timeout=True)
    assert result["error_code"] == "owned_process_exit_timeout"
    assert result["parent_crash_recovery_verified"] is False
    assert scenario.terminated == [OWNER.pid, 10]
    assert scenario.alive[CHILD.pid] and scenario.alive[GRANDCHILD.pid]
    assert len(scenario.commands) == 2


def test_forged_owner_never_receives_termination_handle(monkeypatch, tmp_path):
    scenario, result = run_scenario(monkeypatch, tmp_path, forged_owner=True)
    assert result["error_code"] == "parent_identity_mismatch"
    assert 99 not in scenario.terminated
    assert all(handle.identity.pid != 99 for handle in scenario.handles)
    assert OWNER.pid in scenario.terminated


def test_actual_owner_cleanup_survives_launcher_exit(monkeypatch, tmp_path):
    scenario, result = run_scenario(monkeypatch, tmp_path, launcher_exited=True)
    assert result["error_code"] == "process_lineage_unavailable"
    assert OWNER.pid in scenario.terminated
    assert not scenario.alive[OWNER.pid]
    assert result["probe_resources_closed"] is True


def test_recovery_timeout_cleans_only_created_restart(monkeypatch, tmp_path):
    scenario, result = run_scenario(monkeypatch, tmp_path, recovery_timeout=True)
    assert result["error_code"] == "recovery_timeout"
    assert scenario.terminated == [OWNER.pid, 40, 10]
    assert result["parent_crash_recovery_verified"] is False


def test_existing_data_directory_preserved(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "REPOSITORY", tmp_path)
    data = tmp_path / "existing"
    data.mkdir()
    sentinel = data / "sentinel.txt"
    sentinel.write_text("keep")
    args = argparse.Namespace(data_dir=data)
    with pytest.raises(FileExistsError):
        probe.run_probe(args, process_factory=lambda *a, **kw: pytest.fail("must not launch"))
    assert sentinel.read_text() == "keep"


def test_preservation_fixture_claims_empty_directory_and_file(monkeypatch, tmp_path):
    from amika.avatar import recovery

    owner, observed = object(), []
    monkeypatch.setattr(recovery, "process_identity", lambda: owner)

    def register(lease, actual_owner):
        assert actual_owner is owner and not lease._directory.exists()
        observed.append("registered_before_mkdir")

    def claim_directory(lease, actual_owner):
        assert actual_owner is owner and list(lease._directory.iterdir()) == []
        observed.append("claimed_empty_directory")
        return True

    def claim_file(lease, filename, stream, actual_owner):
        assert actual_owner is owner and filename == "asset-0000.bin"
        assert stream.tell() == 0 and (lease._directory / filename).stat().st_size == 0
        observed.append("claimed_empty_file")
        return True

    monkeypatch.setattr(recovery, "register_snapshot_owner", register)
    monkeypatch.setattr(recovery, "claim_snapshot_directory", claim_directory)
    monkeypatch.setattr(recovery, "claim_snapshot_file", claim_file)
    fixtures = probe.PreservationFixtures(tmp_path / "cache")
    assert fixtures.preserved()
    assert observed == ["registered_before_mkdir", "claimed_empty_directory", "claimed_empty_file"]
