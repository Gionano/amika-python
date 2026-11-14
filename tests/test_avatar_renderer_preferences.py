"""Deterministic Qt preference scheduling; no native assets or provider I/O."""

from copy import deepcopy
import math
import os
from pathlib import Path
import time

import pytest
from PySide6.QtWidgets import QApplication

from amika.avatar.file_worker import AvatarFileResult
from amika.ui.renderer_preferences import RendererPreferences


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class Task:
    def __init__(self, operation, args, *, timeout):
        self.operation, self.args, self.timeout = operation, args, timeout
        self.result = None
        self.stopped = False
        self.cancel_calls = 0
        self.close_calls = []
        self.close_stops = True
        self.poll_calls = 0

    def poll(self):
        self.poll_calls += 1
        return self.result is not None

    def complete(self, value=None, *, code="ok", stopped=True):
        self.result = AvatarFileResult(code == "ok", code, value)
        self.stopped = stopped

    def cancel(self):
        self.cancel_calls += 1

    def close(self, timeout):
        self.close_calls.append(timeout)
        self.stopped = self.close_stops
        return self.stopped


class Factory:
    def __init__(self):
        self.tasks = []
        self.on_create = None

    def __call__(self, operation, args, **options):
        task = Task(operation, args, **options)
        self.tasks.append(task)
        if self.on_create is not None:
            self.on_create(task)
        return task


@pytest.fixture(scope="module")
def qt_application():
    return QApplication.instance() or QApplication(["amika-renderer-preference-tests"])


@pytest.fixture
def controller(tmp_path, qt_application):
    factory = Factory()
    preferences = RendererPreferences(tmp_path, filetask_factory=factory)
    events = {"loaded": [], "saved": [], "prepared": [], "failed": []}
    for name, values in events.items():
        getattr(preferences, name).connect(values.append)
    yield preferences, factory.tasks, events, factory
    for task in factory.tasks:
        task.close_stops = True
    preferences._clock = time.monotonic
    assert preferences.shutdown()
    preferences.deleteLater()
    qt_application.processEvents()


def native(root, *, profile="standard", body_mode="full"):
    return {"backend": "native-core", "core_dll": str(root / "Core.dll"),
            "core_sha256": "a" * 64, "shader_dir": str(root / "shaders"),
            "bank_directory": None, "bank": None,
            "framing": {"profile": profile, "show_wings": True, "body_mode": body_mode}}


@pytest.mark.parametrize("method,operation,signal", [
    ("read", "renderer_read", "loaded"),
    ("save", "renderer_save", "saved"),
    ("prepare", "renderer_prepare", "prepared"),
])
def test_result_waits_for_confirmed_stop(controller, method, operation, signal):
    preferences, tasks, events, _ = controller
    selection = {"backend": "legacy"}
    generation = getattr(preferences, method)(*(() if method == "read" else (selection,)))
    assert generation == 1 and preferences.busy and preferences.timer.isActive()
    task = tasks[0]
    assert task.operation == operation and task.timeout == 60.0
    assert task.args == ((preferences.root,) if method == "read" else
                         (preferences.root, selection) if method == "save" else (selection,))
    task.complete(selection, stopped=False)
    preferences._poll()
    assert events[signal] == [] and preferences.busy and task.poll_calls == 0
    task.stopped = True
    preferences._poll()
    assert events[signal] == [selection]
    assert not preferences.busy and not preferences.timer.isActive()
    assert task.close_calls == []


def test_gui_requests_poll_cancel_and_close_never_join_or_touch_files(controller, monkeypatch):
    preferences, tasks, events, _ = controller
    selection = native(preferences.root)

    def prohibited(*args, **kwargs):
        raise AssertionError("Filesystem calls and blocking joins are forbidden on Qt")

    with monkeypatch.context() as patches:
        for name in ("open", "stat", "mkdir", "resolve", "read_bytes", "write_bytes"):
            patches.setattr(Path, name, prohibited)
        preferences.read()
        patches.setattr(tasks[0], "close", prohibited)
        preferences.prepare(selection)
        preferences.save(selection)
        preferences.cancel()
        preferences._poll()
        preferences.close()
    assert tasks[0].cancel_calls and events["failed"] == []
    assert preferences.busy and not preferences.timer.isActive()


def test_reads_cannot_cancel_or_supersede_explicit_saves(controller):
    preferences, tasks, events, _ = controller
    first = native(preferences.root)
    second = native(preferences.root, profile="witch")
    preferences.save(first)
    preferences.read()
    preferences.save(second)
    preferences.read()
    assert len(tasks) == 1 and tasks[0].cancel_calls == 0
    tasks[0].complete(first)
    preferences._poll()
    assert events["saved"] == [first] and len(tasks) == 2
    assert tasks[1].operation == "renderer_save" and tasks[1].args[1] == second
    assert tasks[1].cancel_calls == 0
    tasks[1].complete(second)
    preferences._poll()
    assert events["saved"] == [first, second] and len(tasks) == 3
    assert tasks[2].operation == "renderer_read"
    tasks[2].complete(second)
    preferences._poll()
    assert events["loaded"] == [second] and not preferences.busy


def test_latest_inspection_replaces_queued_and_fences_active_work(controller):
    preferences, tasks, events, _ = controller
    first = native(preferences.root)
    latest = native(preferences.root, profile="witch")
    preferences.prepare(first)
    preferences.read()
    preferences.prepare(latest)
    assert len(tasks) == 1 and tasks[0].cancel_calls == 2
    tasks[0].complete(first, stopped=False)
    preferences._poll()
    assert len(tasks) == 1 and events["prepared"] == []
    tasks[0].stopped = True
    preferences._poll()
    assert events["prepared"] == [] and len(tasks) == 2
    assert tasks[1].operation == "renderer_prepare" and tasks[1].args == (latest,)
    tasks[1].complete(latest)
    preferences._poll()
    assert events["prepared"] == [latest] and events["loaded"] == []


def test_save_fences_previous_read_and_waits_for_its_cleanup(controller):
    preferences, tasks, events, _ = controller
    selection = native(preferences.root)
    preferences.read()
    preferences.save(selection)
    assert tasks[0].cancel_calls == 1 and len(tasks) == 1
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert events["loaded"] == [] and tasks[1].operation == "renderer_save"
    tasks[1].complete(selection)
    preferences._poll()
    assert events["saved"] == [selection]


@pytest.mark.parametrize("code", ["worker_crash", "timeout", "cleanup_failed", "cancelled"])
def test_failure_is_retained_until_cleanup_then_reported_once(controller, code):
    preferences, tasks, events, _ = controller
    preferences.read()
    tasks[0].complete(code=code, stopped=False)
    preferences._poll()
    preferences._poll()
    assert preferences.busy and preferences._task is tasks[0]
    assert events["failed"] == [] and tasks[0].close_calls == []
    tasks[0].stopped = True
    preferences._poll()
    preferences._poll()
    assert events["failed"] == [code] and not preferences.busy


def test_stale_failure_does_not_overwrite_new_inspection(controller):
    preferences, tasks, events, _ = controller
    preferences.read()
    preferences.prepare({"backend": "legacy"})
    tasks[0].complete(code="timeout")
    preferences._poll()
    assert events["failed"] == [] and len(tasks) == 2
    tasks[1].complete({"backend": "legacy"})
    preferences._poll()
    assert events["prepared"] == [{"backend": "legacy"}]


def test_caller_mutation_cannot_change_queued_selection(controller):
    preferences, tasks, events, _ = controller
    preferences.save({"backend": "legacy"})
    selection = native(preferences.root)
    admitted = deepcopy(selection)
    preferences.save(selection)
    selection["framing"]["profile"] = "witch"
    selection["core_dll"] = "C:/mutated.dll"
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert tasks[1].args[1] == admitted
    tasks[1].complete(admitted)
    preferences._poll()
    events["saved"][-1]["framing"]["profile"] = "witch"
    assert tasks[1].result.value == admitted


def test_cancel_fences_inspections_but_preserves_saves(controller):
    preferences, tasks, events, _ = controller
    preferences.save({"backend": "legacy"})
    selection = native(preferences.root)
    preferences.save(selection)
    preferences.prepare(selection)
    preferences.cancel()
    assert tasks[0].cancel_calls == 0
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    tasks[1].complete(selection)
    preferences._poll()
    assert events["saved"] == [{"backend": "legacy"}, selection]
    assert events["prepared"] == [] and len(tasks) == 2 and not preferences.busy


def test_signal_reentrancy_cannot_drop_or_duplicate_save(controller):
    preferences, tasks, events, _ = controller
    selection = native(preferences.root)

    def queue_next(value):
        if len(events["saved"]) == 1:
            preferences.read()
            preferences.prepare(selection)
            preferences.save(selection)

    preferences.saved.connect(queue_next)
    preferences.save({"backend": "legacy"})
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert len(tasks) == 2 and tasks[1].operation == "renderer_save"
    tasks[1].complete(selection)
    preferences._poll()
    assert events["saved"] == [{"backend": "legacy"}, selection]
    assert events["loaded"] == events["prepared"] == [] and not preferences.busy


def test_signal_can_close_without_starting_queued_work(controller):
    preferences, tasks, events, _ = controller
    preferences.saved.connect(lambda value: preferences.close())
    preferences.save({"backend": "legacy"})
    preferences.save(native(preferences.root))
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert preferences.closed and not preferences.busy and len(tasks) == 1
    assert events["saved"] == [{"backend": "legacy"}]


def test_factory_reentrancy_cancels_newly_owned_stale_task(controller):
    preferences, tasks, events, factory = controller

    def queue_latest(task):
        if len(tasks) == 1:
            preferences.prepare({"backend": "legacy"})

    factory.on_create = queue_latest
    preferences.read()
    assert tasks[0].cancel_calls == 1 and len(tasks) == 1
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert len(tasks) == 2 and tasks[1].operation == "renderer_prepare"
    assert events["loaded"] == []


def test_factory_failure_does_not_lose_following_explicit_save(controller):
    preferences, tasks, events, _ = controller
    preferences.save({"backend": "legacy"})
    preferences.save(native(preferences.root))
    preferences.save({"backend": "legacy"})
    original = preferences._factory

    def fail_once(operation, args, **options):
        preferences._factory = original
        raise RuntimeError("A private path must never enter a status signal")

    preferences._factory = fail_once
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert events["failed"] == ["worker_failed"] and preferences.busy
    preferences._poll()
    assert len(tasks) == 2 and tasks[1].operation == "renderer_save"
    tasks[1].complete({"backend": "legacy"})
    preferences._poll()
    assert len(events["saved"]) == 2 and not preferences.busy


@pytest.mark.parametrize("result", [
    AvatarFileResult(True, "ok", None),
    AvatarFileResult(True, "timeout", {"backend": "legacy"}),
    AvatarFileResult(True, "ok", {"backend": "unreviewed"}),
])
def test_malformed_success_is_never_emitted(controller, result):
    preferences, tasks, events, _ = controller
    preferences.read()
    tasks[0].result, tasks[0].stopped = result, True
    preferences._poll()
    assert events["loaded"] == [] and events["failed"] == ["worker_protocol"]


def test_failure_diagnostics_are_bounded_codes(controller):
    preferences, tasks, events, _ = controller
    preferences.read()
    tasks[0].complete(code="C:/private/model-and-credentials")
    preferences._poll()
    assert events["failed"] == ["worker_failed"]


def test_poll_fault_retires_only_confirmed_stopped_owner(controller, monkeypatch):
    preferences, tasks, events, _ = controller
    preferences.read()

    def fault():
        raise RuntimeError("Private diagnostic")

    monkeypatch.setattr(tasks[0], "poll", fault)
    preferences._poll()
    assert preferences.busy and events["failed"] == []
    tasks[0].stopped = True
    preferences._poll()
    assert not preferences.busy and events["failed"] == ["worker_failed"]


def test_shutdown_uses_shared_deadline_and_retains_failed_cleanup(controller):
    preferences, tasks, events, _ = controller
    times = iter((10.0, 10.25, 20.0, 20.0))
    preferences._clock = lambda: next(times)
    preferences.read()
    preferences.save({"backend": "legacy"})
    tasks[0].close_stops = False
    assert preferences.shutdown(0.5) is False
    assert tasks[0].close_calls == [0.25]
    assert preferences.closed and preferences.busy and preferences._task is tasks[0]
    assert len(tasks) == 1 and not preferences.timer.isActive()
    tasks[0].close_stops = True
    assert preferences.shutdown(0.5) is True
    assert tasks[0].close_calls == [0.25, 0.5] and not preferences.busy
    assert all(values == [] for values in events.values())


def test_shutdown_exception_keeps_cleanup_owner(controller, monkeypatch):
    preferences, tasks, _, _ = controller
    preferences.read()

    def fail(timeout):
        raise RuntimeError("Cleanup did not finish")

    with monkeypatch.context() as patches:
        patches.setattr(tasks[0], "close", fail)
        assert preferences.shutdown(0) is False
    assert preferences.busy and preferences._task is tasks[0]


def test_close_discards_queued_saves_and_suppresses_late_results(controller):
    preferences, tasks, events, _ = controller
    preferences.save({"backend": "legacy"})
    preferences.save(native(preferences.root))
    preferences.close()
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert preferences.busy and len(tasks) == 1 and events["saved"] == []
    assert preferences.shutdown(0) and not preferences.busy
    with pytest.raises(RuntimeError, match="closed"):
        preferences.read()


def test_invalid_payload_does_not_supersede_active_work(controller):
    preferences, tasks, events, _ = controller
    preferences.read()
    with pytest.raises(ValueError):
        preferences.prepare({"backend": "native-core"})
    assert tasks[0].cancel_calls == 0
    tasks[0].complete({"backend": "legacy"})
    preferences._poll()
    assert events["loaded"] == [{"backend": "legacy"}]


@pytest.mark.parametrize("timeout", [False, math.nan, math.inf, -1, 0, 0.09, 121])
def test_worker_timeout_admission(tmp_path, qt_application, timeout):
    with pytest.raises(ValueError, match="timeout"):
        RendererPreferences(tmp_path, timeout=timeout)


@pytest.mark.parametrize("timeout", [False, math.nan, math.inf, -1, 121])
def test_shutdown_timeout_admission_leaves_work_intact(controller, timeout):
    preferences, tasks, _, _ = controller
    preferences.read()
    with pytest.raises(ValueError, match="shutdown"):
        preferences.shutdown(timeout)
    assert not preferences.closed and tasks[0].cancel_calls == 0


def test_timer_polls_completed_worker(controller, qt_application):
    preferences, tasks, events, _ = controller
    preferences.read()
    tasks[0].complete({"backend": "legacy"})
    # Emitting the timer timeout uses the same Qt connection as elapsed time,
    # without sleeps or relying on machine scheduling.
    preferences.timer.timeout.emit()
    qt_application.processEvents()
    assert events["loaded"] == [{"backend": "legacy"}] and not preferences.busy
