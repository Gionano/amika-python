"""Lifecycle recovery races with deterministic Qt signals, no GPU or source reads."""

from copy import deepcopy

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from amika.ui import avatar_loader, avatar_proxy


_native_proxy = avatar_proxy.NativeAvatarProxy


class Loader(QObject):
    prepared = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, cache_root, parent):
        super().__init__(parent)
        self.generation = 0
        self.requests = []
        self.renderer_requests = []
        self.renderer_selection = None
        self._renderer_choice = None
        self.released = []

    def load(self, path, **options):
        self.generation += 1
        self.requests.append((self.generation, path))
        self.renderer_requests.append(deepcopy(options))
        self.renderer_selection = deepcopy(options.get("renderer_selection", self._renderer_choice))
        return self.generation

    def cancel(self):
        self.generation += 1

    def release(self, lease):
        self.released.append(lease)

    def shutdown(self, timeout=3.0):
        return True


class Proxy(QObject):
    ready = Signal()
    activated = Signal()
    failed = Signal(str)
    closed = Signal()
    lease_released = Signal(object)
    placement_changed = Signal(object)
    scene_frame_changed = Signal()
    presentation_target_changed = Signal(str)

    def __init__(self, lease, **unused):
        super().__init__()
        self.lease = lease
        self.renderer_options = deepcopy(unused)
        self.renderer_selection = deepcopy(unused.get("renderer_selection"))
        self.resource_cleanup_error = None
        self.shutdown_flags = {}
        self.closing = self.stopped = False
        self.deleted = False
        self.visible = False
        self.activation_requests = []
        self.presentation_target = "desktop"
        self.presentation_pending = False
        self.surface_requests = []
        self.image = QImage(1, 1, QImage.Format.Format_RGBA8888)
        self.image.fill(0)
        self.geometry = [-720, 144, 420, 620]

    def report(self):
        return {"geometry": self.geometry.copy(), "frames": 2}

    def show(self):
        pass

    def activate(self, geometry=None, *, target="desktop"):
        self.activation_requests.append(geometry)
        self.presentation_target = target
        if geometry is not None:
            self.geometry = geometry.copy()
        return True

    def set_presentation_target(self, target, geometry):
        self.surface_requests.append((target, geometry))
        self.presentation_pending = True
        return True

    def finish_switch(self):
        self.presentation_target = self.surface_requests[-1][0]
        self.presentation_pending = False
        self.presentation_target_changed.emit(self.presentation_target)

    def scene_image(self):
        return QImage(self.image)

    def acknowledge(self):
        self.visible = True
        self.activated.emit()

    def close(self):
        self.closing = True

    def stop(self, *, proof=True):
        if self.stopped:
            return
        self.stopped = True
        self.visible = False
        if proof:
            self.shutdown_flags = {"window_closed": True, "sdk_owner_released": True,
                                   "snapshot_pins_released": True, "cleanup_error_type": None}
        if self.lease is not None:
            lease, self.lease = self.lease, None
            self.lease_released.emit(lease)
        self.closed.emit()

    def shutdown(self, timeout=3.0):
        self.close()
        self.stop()
        return not self.resource_cleanup_error

    def deleteLater(self):
        self.deleted = True


@pytest.fixture
def fixture(monkeypatch):
    app = QApplication.instance() or QApplication([])
    candidates = []

    def factory(lease, **kwargs):
        candidate = Proxy(lease, **kwargs)
        candidates.append(candidate)
        return candidate

    monkeypatch.setattr(avatar_proxy, "NativeAvatarProxy", factory)
    session = avatar_loader.AvatarSession("unused", loader_factory=Loader, recovery_timeout=0.5)
    failures, readiness, recovering, recovered = [], [], [], []
    session.failed.connect(lambda generation, code: failures.append((generation, code)))
    session.ready.connect(readiness.append)
    session.recovering.connect(lambda generation, reason: recovering.append((generation, reason)))
    session.recovered.connect(lambda generation, reason: recovered.append((generation, reason)))
    yield session, candidates, failures, readiness, recovering, recovered
    session.shutdown(timeout=0)
    assert not session._retired and app is not None


def prepared(session, candidates, generation=None):
    lease = object()
    session.loader.prepared.emit(session.generation if generation is None else generation, lease)
    return candidates[-1], lease


def active(fixture, path="explicit/private/selected.model3.json"):
    session, candidates, *_ = fixture
    generation = session.load(path)
    owner, lease = prepared(session, candidates)
    owner.ready.emit()
    owner.acknowledge()
    assert session.window is owner
    return owner, generation, lease


def test_saved_placement_gates_first_activation_and_ignores_retired_drags(fixture, tmp_path, monkeypatch):
    from amika.desktop.avatar_placement import read_placement, save_placements
    from amika.ui import avatar_placement

    _, candidates, *_ = fixture
    path = tmp_path / "avatar-placement.json"
    primary, missing = 'a' * 64, 'b' * 64
    save_placements(path, {primary: (70, 80, 420, 620), missing: (15, 40, 420, 620)})
    factory = avatar_placement.AvatarPlacement
    monkeypatch.setattr(avatar_placement, 'AvatarPlacement', lambda path, parent: factory(
        path, parent, inventory=lambda: ({primary: (0, 40, 1200, 900)}, primary)))
    session = avatar_loader.AvatarSession('unused', loader_factory=Loader, placement_path=path)
    try:
        session.load('first')
        current, _ = prepared(session, candidates)
        current.ready.emit()
        assert not current.activation_requests
        session._placement._read.result(timeout=3)
        session._placement._poll()
        assert current.activation_requests == [[70, 120, 420, 620]]
        current.acknowledge()
        assert read_placement(path)[0] == missing
        session.load('second')
        candidate, _ = prepared(session, candidates)
        candidate.ready.emit()
        candidate.acknowledge()
        current.placement_changed.emit([505, 100, 420, 620])
        candidate.placement_changed.emit([280, 160, 420, 620])
    finally:
        assert session.shutdown()
    assert read_placement(path) == (primary, {primary: [280, 120, 420, 620], missing: [15, 40, 420, 620]})


def test_scene_switch_uses_one_owner_and_keeps_desktop_bounds_through_suspend(fixture):
    session, candidates, failures, readiness, *_ = fixture
    desktop, generation, _ = active(fixture)
    bounds = desktop.geometry.copy()
    observed = []
    session.presentation_target_changed.connect(observed.append)
    assert session.set_presentation_target("scene") and not session.set_presentation_target("desktop")
    desktop.finish_switch()
    assert session.presentation_target == "scene" and not session.scene_image().isNull()
    desktop.geometry = [0, 0, 690, 1024]  # Private stage viewport, independent of desktop placement.
    assert session.set_presentation_target("desktop") and desktop.surface_requests[-1] == ("desktop", bounds)
    desktop.finish_switch()
    assert session.scene_image().isNull() and session.window is desktop and len(candidates) == 1
    desktop.geometry = bounds
    assert session.set_presentation_target("scene")
    desktop.finish_switch()
    desktop.geometry = [0, 0, 690, 1024]
    assert session.suspend() and session.scene_image().isNull()
    desktop.stop()
    assert session.resume()
    replacement, _ = complete_restart(fixture)
    assert replacement is not desktop and session.window is replacement
    assert replacement.presentation_target == "scene" and replacement.activation_requests == [bounds]
    assert readiness == [generation, session.generation] and not failures
    assert observed == ["scene", "desktop", "scene"]


def test_scene_model_replacement_fences_delayed_pixels_and_signals_from_retired_owner(fixture):
    session, candidates, failures, readiness, *_ = fixture
    original = session.load("first", presentation_target="scene")
    first, _ = prepared(session, candidates)
    first.ready.emit()
    assert session.scene_image().isNull()
    first.acknowledge()
    frames = []
    session.scene_frame_changed.connect(lambda: frames.append(session.scene_image().cacheKey()))
    newer = session.load("second")
    second, _ = prepared(session, candidates)
    second.ready.emit()
    second.scene_frame_changed.emit()
    assert not frames and session.window is first
    first.scene_frame_changed.emit()
    second.acknowledge()
    first.scene_frame_changed.emit()
    first.presentation_target_changed.emit("desktop")
    assert session.window is second and session.presentation_target == "scene"
    assert frames == [first.image.cacheKey(), second.image.cacheKey()]
    assert readiness == [original, newer] and not failures
    assert session.suspend()
    second.scene_frame_changed.emit()
    assert frames[-1] == 0 and len(frames) == 3


def complete_restart(fixture):
    session, candidates, *_ = fixture
    session._poll_restart()
    replacement, lease = prepared(session, candidates)
    replacement.ready.emit()
    replacement.acknowledge()
    return replacement, lease


def test_context_loss_revalidates_only_after_owner_close_and_commits_after_activation(fixture):
    session, candidates, failures, readiness, recovering, recovered = fixture
    owner, first, lease = active(fixture)
    source = session.loader.requests[-1][1]
    expected_geometry = owner.geometry.copy()
    owner.failed.emit("context_lost")
    assert session.window is None and owner.closing
    session._poll_restart()
    assert session.loader.requests == [(first, source)] and not failures
    owner.stop()
    assert session.loader.released == [lease]
    session._poll_restart()
    generation = session.generation
    assert generation > first and session.loader.requests[-1] == (generation, source)
    assert recovering == [(generation, "context_lost")]
    replacement, _ = prepared(session, candidates)
    replacement.ready.emit()
    assert replacement.activation_requests == [expected_geometry]
    assert session.window is None and readiness == [first] and not recovered
    replacement.acknowledge()
    assert session.window is replacement and readiness == [first, generation]
    assert recovered == [(generation, "context_lost")] and not failures
    report = session.lifecycle_report()
    assert report["automatic_recovery_attempts"] == report["automatic_recovery_succeeded"] == 1
    assert not report["recovery_pending"] and source not in str(report)


def test_automatic_context_recovery_has_one_attempt_per_explicit_selection(fixture):
    session, _, failures, *_ = fixture
    owner, _, _ = active(fixture)
    owner.failed.emit("context_lost")
    owner.stop()
    replacement, _ = complete_restart(fixture)
    attempts = len(session.loader.requests)
    replacement.failed.emit("context_lost")
    replacement.stop()
    session._poll_restart()
    assert len(session.loader.requests) == attempts
    assert failures == [(session.generation, "context_lost")]
    assert session.lifecycle_report()["automatic_recovery_attempts"] == 1
    selected, _, _ = active(fixture, "explicit retry")
    selected.failed.emit("context_lost")
    selected.stop()
    complete_restart(fixture)
    assert session.lifecycle_report()["automatic_recovery_attempts"] == 2


@pytest.mark.parametrize("code", ["worker_crash", "native_render_failed", "worker_protocol"])
def test_other_active_failures_do_not_automatically_retry(fixture, code):
    session, _, failures, *_ = fixture
    owner, generation, _ = active(fixture)
    owner.failed.emit(code)
    owner.stop()
    session._poll_restart()
    assert failures == [(generation, code)]
    assert len(session.loader.requests) == 1
    assert session.lifecycle_report()["automatic_recovery_attempts"] == 0


def test_context_loss_during_explicit_switch_cannot_restart_previous_path(fixture):
    session, candidates, failures, readiness, *_ = fixture
    owner, first, _ = active(fixture)
    generation = session.load("explicit replacement")
    candidate, _ = prepared(session, candidates)
    owner.failed.emit("context_lost")
    owner.stop()
    session._poll_restart()
    assert session._candidate is candidate and len(session.loader.requests) == 2
    candidate.ready.emit()
    candidate.acknowledge()
    assert session.window is candidate and readiness == [first, generation]
    assert not failures and session.lifecycle_report()["automatic_recovery_attempts"] == 0


def test_candidate_context_failure_does_not_restart_or_retire_active_owner(fixture):
    session, candidates, failures, *_ = fixture
    owner, _, _ = active(fixture)
    generation = session.load("bad replacement")
    candidate, _ = prepared(session, candidates)
    candidate.failed.emit("context_lost")
    candidate.stop()
    session._poll_restart()
    assert session.window is owner and not owner.closing
    assert failures == [(generation, "context_lost")] and len(session.loader.requests) == 2


def native_choice(tmp_path, *, body_mode="full"):
    return {"backend": "native-core", "core_dll": str(tmp_path / "Core.dll"),
        "core_sha256": "a" * 64, "shader_dir": str(tmp_path / "shaders"),
        "bank_directory": None, "bank": None,
        "framing": {"profile": "standard", "show_wings": True, "body_mode": body_mode}}


def test_session_passes_renderer_and_generation_only_for_supplied_selection(fixture, tmp_path):
    session, candidates, *_ = fixture
    selected = native_choice(tmp_path)
    session.set_renderer_selection(selected)
    generation = session.load("explicit source")
    candidate, _ = prepared(session, candidates)
    assert candidate.renderer_options == {"prototype_motion": False,
        "renderer_selection": selected, "model_session": generation}
    assert session.renderer_selection is None
    candidate.ready.emit()
    candidate.acknowledge()
    assert session.renderer_selection == selected
    selected["framing"]["body_mode"] = "half"
    assert session.renderer_selection["framing"]["body_mode"] == "full"
    public = session.renderer_selection
    public["framing"]["show_wings"] = False
    assert session.renderer_selection["framing"]["show_wings"] is True


def test_failed_candidate_preserves_active_choice_and_recovers_its_source(fixture, tmp_path):
    session, candidates, failures, *_ = fixture
    old, draft = native_choice(tmp_path), native_choice(tmp_path, body_mode="half")
    session.set_renderer_selection(old)
    owner, first, _ = active(fixture, "old explicit source")
    session.set_renderer_selection(draft)
    generation = session.load("failed new source")
    candidate, _ = prepared(session, candidates)
    assert candidate.renderer_options["renderer_selection"] == draft
    candidate.failed.emit("worker_crash")
    candidate.stop()
    assert session.window is owner and session.renderer_selection == old
    assert failures == [(generation, "worker_crash")]
    owner.failed.emit("context_lost")
    assert session._restart.path == "old explicit source"
    assert session._restart.renderer_selection == old
    owner.stop()
    replacement, _ = complete_restart(fixture)
    assert session.loader.renderer_requests[-1] == {"renderer_selection": old}
    assert session.loader._renderer_choice == draft
    assert replacement.renderer_options["renderer_selection"] == old
    assert session.renderer_selection == old and session._active_path == "old explicit source"
    assert session.generation > generation > first


def test_draft_changes_before_and_during_recovery_cannot_replace_active_choice(fixture, tmp_path):
    session, _, *_ = fixture
    old = native_choice(tmp_path)
    session.set_renderer_selection(old)
    owner, _, _ = active(fixture)
    session.set_renderer_selection({"backend": "legacy"})
    owner.failed.emit("context_lost")
    assert session._restart.renderer_selection == old
    draft = native_choice(tmp_path, body_mode="half")
    session.set_renderer_selection(draft)
    owner.stop()
    complete_restart(fixture)
    assert session.renderer_selection == old and session.loader._renderer_choice == draft
    assert session.loader.renderer_requests[-1] == {"renderer_selection": old}


def test_context_failure_during_preparation_cannot_restart_previous_source(fixture):
    session, _, failures, *_ = fixture
    owner, _, _ = active(fixture)
    session.load("new source still preparing")
    owner.failed.emit("context_lost")
    owner.stop()
    session._poll_restart()
    assert session._restart is None and len(session.loader.requests) == 2
    assert not failures


def test_stale_activation_cannot_commit_renderer_selection(fixture, tmp_path):
    session, candidates, *_ = fixture
    old = native_choice(tmp_path)
    session.set_renderer_selection(old)
    owner, _, _ = active(fixture)
    session.set_renderer_selection({"backend": "legacy"})
    session.load("stale source")
    stale, _ = prepared(session, candidates)
    session.set_renderer_selection(native_choice(tmp_path, body_mode="half"))
    session.load("current source")
    current, _ = prepared(session, candidates)
    stale.acknowledge()
    assert session.window is owner and session.renderer_selection == old
    stale.stop()
    current.ready.emit()
    current.acknowledge()
    assert session.renderer_selection["framing"]["body_mode"] == "half"
    assert session._active_path == "current source"


def test_resume_preserves_active_renderer_when_only_the_draft_changes(fixture, tmp_path):
    session, _, *_ = fixture
    old = native_choice(tmp_path)
    session.set_renderer_selection(old)
    owner, _, _ = active(fixture)
    session.set_renderer_selection({"backend": "legacy"})
    session.suspend()
    owner.stop()
    session.resume()
    complete_restart(fixture)
    assert session.renderer_selection == old
    assert session.loader._renderer_choice == {"backend": "legacy"}


def test_suspended_explicit_choice_is_frozen_before_resume(fixture, tmp_path):
    session, _, *_ = fixture
    owner, _, _ = active(fixture)
    session.suspend()
    selected = native_choice(tmp_path)
    session.set_renderer_selection(selected)
    session.load("explicit suspended source")
    session.set_renderer_selection({"backend": "legacy"})
    owner.stop()
    session.resume()
    complete_restart(fixture)
    assert session.loader.requests[-1][1] == "explicit suspended source"
    assert session.loader.renderer_requests[-1] == {"renderer_selection": selected}
    assert session.renderer_selection == selected


def test_suspended_default_selection_does_not_adopt_a_later_draft(fixture, tmp_path):
    session, _, *_ = fixture
    owner, _, _ = active(fixture)
    session.suspend()
    session.load("explicit source using saved default")
    session.set_renderer_selection(native_choice(tmp_path))
    owner.stop()
    session.resume()
    complete_restart(fixture)
    assert session.loader.renderer_requests[-1] == {"renderer_selection": None}
    assert session.renderer_selection is None


def test_failed_recovery_proxy_start_clears_pending_lifecycle_state(fixture, monkeypatch):
    session, _, failures, *_ = fixture
    owner, _, _ = active(fixture)
    owner.failed.emit("context_lost")
    owner.stop()
    session._poll_restart()

    def fail(*args, **kwargs):
        raise RuntimeError("deterministic proxy startup failure")

    monkeypatch.setattr(avatar_proxy, "NativeAvatarProxy", fail)
    lease = object()
    session.loader.prepared.emit(session.generation, lease)
    assert lease in session.loader.released
    assert failures == [(session.generation, "renderer_start_failed")]
    assert not session.lifecycle_report()["recovery_pending"]
    assert session.lifecycle_report()["recovery_error"] == "renderer_start_failed"


def test_explicit_legacy_selection_is_frozen_and_carries_model_generation(fixture):
    session, candidates, *_ = fixture
    session.set_renderer_selection({"backend": "legacy"})
    owner, generation, _ = active(fixture)
    assert owner.renderer_options["model_session"] == generation
    assert session.renderer_selection == {"backend": "legacy"}
    session.loader._renderer_choice = None
    owner.failed.emit("context_lost")
    owner.stop()
    replacement, _ = complete_restart(fixture)
    assert session.loader.renderer_requests[-1] == {"renderer_selection": {"backend": "legacy"}}
    assert replacement.renderer_options["model_session"] == session.generation
    assert candidates[-1] is replacement


def test_explicit_selection_fences_queued_context_restart_and_old_callbacks(fixture):
    session, candidates, failures, readiness, *_ = fixture
    owner, first, _ = active(fixture)
    owner.failed.emit("context_lost")
    generation = session.load("new explicit selection")
    replacement, _ = prepared(session, candidates)
    owner.ready.emit()
    owner.acknowledge()
    owner.failed.emit("context_lost")
    owner.stop()
    session._poll_restart()
    replacement.ready.emit()
    replacement.acknowledge()
    assert session.window is replacement and session.generation == generation
    assert readiness == [first, generation] and not failures
    assert len(session.loader.requests) == 2


@pytest.mark.parametrize("bad_cleanup", ["error", "missing_proof"])
def test_recovery_refuses_native_cleanup_failure_even_after_owned_child_stops(fixture, bad_cleanup):
    session, _, failures, *_ = fixture
    owner, generation, _ = active(fixture)
    owner.failed.emit("context_lost")
    if bad_cleanup == "error":
        owner.resource_cleanup_error = "NativeCleanupError"
    owner.stop(proof=bad_cleanup != "missing_proof")
    session._poll_restart()
    assert failures == [(generation, "cleanup_failed")]
    assert len(session.loader.requests) == 1
    assert session.lifecycle_report()["recovery_error"] == "cleanup_failed"
    assert not session.lifecycle_report()["recovery_pending"]
    if bad_cleanup == "error":
        assert session.native_cleanup_errors == ["NativeCleanupError"]
    else:
        assert session.native_cleanup_errors == ["unverified_native_cleanup"]


def test_recovered_signal_starting_new_selection_cannot_emit_old_readiness(fixture):
    session, candidates, failures, readiness, *_ = fixture
    owner, first, _ = active(fixture)
    owner.failed.emit("context_lost")
    owner.stop()
    session._poll_restart()
    generation = session.generation
    replacement, _ = prepared(session, candidates)
    replacement.ready.emit()
    session.recovered.connect(lambda *_: session.load("selection from recovery callback"))
    replacement.acknowledge()
    assert session.generation > generation and readiness == [first]
    assert session.window is replacement and not failures


def test_waiting_for_unstopped_owner_has_bounded_deadline_and_retains_resources(fixture, monkeypatch):
    session, _, failures, *_ = fixture
    owner, generation, lease = active(fixture)
    owner.failed.emit("context_lost")
    deadline = session._restart.deadline
    monkeypatch.setattr(avatar_loader.time, "monotonic", lambda: deadline + 0.01)
    session._poll_restart()
    assert failures == [(generation, "renderer_recovery_timeout")]
    assert owner in session._retired and lease not in session.loader.released
    assert len(session.loader.requests) == 1
    owner.stop()


def test_suspend_resume_rebuilds_once_with_geometry_after_all_child_close_proofs(fixture):
    session, candidates, failures, readiness, recovering, recovered = fixture
    owner, first, lease = active(fixture)
    geometry = owner.geometry.copy()
    assert session.suspend() and not session.suspend()
    assert session.window is None and owner.closing and session.is_suspended
    assert not failures and readiness == [first]
    assert session.resume() and not session.resume()
    session._poll_restart()
    assert len(session.loader.requests) == 1
    owner.stop()
    assert session.loader.released == [lease]
    session._poll_restart()
    generation = session.generation
    replacement, _ = prepared(session, candidates)
    replacement.ready.emit()
    assert replacement.activation_requests == [geometry]
    replacement.acknowledge()
    assert session.window is replacement and readiness == [first, generation]
    assert recovering == recovered == [(generation, "resume")]
    report = session.lifecycle_report()
    assert report["suspend_count"] == report["resume_count"] == report["resume_rebuilds"] == 1
    assert report["automatic_recovery_attempts"] == 0


def test_resume_retains_closed_owner_cleanup_errors_and_refuses_recreation(fixture):
    session, _, failures, *_ = fixture
    owner, _, _ = active(fixture)
    assert session.suspend()
    owner.resource_cleanup_error = "NativeCleanupError"
    owner.stop()
    assert owner not in session._retired
    assert session.resume()
    session._poll_restart()
    assert failures == [(session.generation, "cleanup_failed")]
    assert len(session.loader.requests) == 1 and session.native_cleanup_errors


def test_selection_while_suspended_updates_resume_path_without_source_work(fixture):
    session, candidates, failures, *_ = fixture
    owner, _, _ = active(fixture)
    assert session.suspend()
    generation = session.load("new selection while suspended")
    stale = object()
    session.loader.prepared.emit(generation - 1, stale)
    assert session.loader.released == [stale] and len(candidates) == 1
    assert len(session.loader.requests) == 1 and session.is_suspended
    owner.stop()
    assert session.resume()
    session._poll_restart()
    assert session.loader.requests[-1][1] == "new selection while suspended" and not failures


def test_suspend_cancels_pending_context_retry_and_resumes_through_new_stage(fixture):
    session, _, failures, *_ = fixture
    owner, _, _ = active(fixture)
    owner.failed.emit("context_lost")
    assert session.suspend()
    owner.stop()
    session._poll_restart()
    assert len(session.loader.requests) == 1 and not failures
    assert session.resume()
    complete_restart(fixture)
    report = session.lifecycle_report()
    assert report["automatic_recovery_attempts"] == 1
    assert report["automatic_recovery_succeeded"] == 0 and report["resume_rebuilds"] == 1


def test_failed_recovery_preparation_clears_pending_state_and_does_not_retry(fixture):
    session, _, failures, *_ = fixture
    owner, _, _ = active(fixture)
    owner.failed.emit("context_lost")
    owner.stop()
    session._poll_restart()
    generation = session.generation
    session.loader.failed.emit(generation, "invalid_model")
    session._poll_restart()
    assert failures == [(generation, "invalid_model")]
    assert session.lifecycle_report()["recovery_error"] == "invalid_model"
    assert not session.lifecycle_report()["recovery_pending"] and len(session.loader.requests) == 2


def test_close_fences_pending_restart_and_stale_preparation(fixture):
    session, candidates, failures, readiness, *_ = fixture
    owner, first, _ = active(fixture)
    owner.failed.emit("context_lost")
    generation = session.generation
    session.close()
    stale = object()
    session.loader.prepared.emit(generation, stale)
    owner.stop()
    session._poll_restart()
    assert session.window is None and session.loader.released[-1] is not stale
    assert stale in session.loader.released
    assert len(candidates) == len(session.loader.requests) == 1
    assert readiness == [first] and not failures and not session.resume()


def test_same_batch_native_context_failure_and_close_proof_authorize_only_one_restart(monkeypatch):
    from amika.avatar.render_process import RendererEvent

    app = QApplication.instance() or QApplication([])

    class Process:
        stopped = False

        def __init__(self):
            self.events = []

        def poll(self):
            events, self.events = self.events, []
            return events

        def send(self, command):
            return True

        def cancel(self):
            self.stopped = True

        def close(self, *, timeout):
            return self.stopped

    process, candidates = Process(), []

    def factory(lease, **kwargs):
        candidate = _native_proxy(lease, process_factory=lambda *args, **options: process, **kwargs)
        candidates.append(candidate)
        return candidate

    monkeypatch.setattr(avatar_proxy, "NativeAvatarProxy", factory)
    session = avatar_loader.AvatarSession("unused", loader_factory=Loader)
    failures = []
    session.failed.connect(lambda generation, code: failures.append((generation, code)))
    lease = object()
    generation = session.load("explicit selected model")
    session.loader.prepared.emit(generation, lease)
    owner = candidates[0]
    owner._report.update(frames=12, logical_position=[10, 20], logical_size=[420, 620])
    owner.render_ready = True
    owner.ready.emit()
    owner._shown = True
    owner.activated.emit()
    assert session.window is owner
    process.stopped = True
    process.events = [RendererEvent("failed", {"code": "context_lost"}),
                      RendererEvent("closed", {"window_closed": True, "sdk_owner_released": True,
                          "snapshot_pins_released": True, "cleanup_error_type": None})]
    owner._poll()
    session._poll_restart()
    assert session.generation > generation and session.loader.released == [lease]
    assert len(session.loader.requests) == 2 and not failures
    assert not session.native_cleanup_errors and owner.resource_cleanup_error is None
    session._poll_restart()
    assert len(session.loader.requests) == 2
    assert session.shutdown(timeout=0) and app is not None
