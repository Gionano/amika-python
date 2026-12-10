"""Candidate renderer transactions with manual signals; no SDK, process, or GPU."""

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.avatar.render_process import RendererEvent
from amika.ui import avatar_proxy
from amika.ui.avatar_loader import AvatarSession


_native_proxy = avatar_proxy.NativeAvatarProxy
_native_report = avatar_proxy.NativeAvatarProxy.report


class Loader(QObject):
    prepared = Signal(int, object)
    failed = Signal(int, str)

    def __init__(self, cache_root, parent):
        super().__init__(parent)
        self.generation = 0
        self.released = []
        self.closed = False

    def load(self, path):
        self.generation += 1
        return self.generation

    def cancel(self):
        self.generation += 1

    def release(self, lease):
        self.released.append(lease)

    def shutdown(self, timeout=3.0):
        self.closed = True
        return True


class Proxy(QObject):
    ready = Signal()
    activated = Signal()
    failed = Signal(str)
    closed = Signal()
    lease_released = Signal(object)
    scene_frame_changed = Signal()
    presentation_target_changed = Signal(str)

    def __init__(self, lease, *, prototype_motion=False, model_session=1):
        super().__init__()
        self.model_session = model_session
        self.presentation_target = "desktop"
        self.presentation_pending = False
        self.lease = lease
        self.visible = False
        self.shown = False
        self.closing = False
        self.stopped = False
        self.activate_allowed = True
        self.shutdown_allowed = True
        self.activation_requests = []
        self.shutdown_timeouts = []
        self.deleted = False
        self.resource_cleanup_error = None
        self.render_error = None
        self.shutdown_flags = {}
        self._report = {"frames": 1, "logical_position": [10, 20], "logical_size": [420, 620]}

    def show(self):
        self.shown = True

    def activate(self, geometry=None, *, target="desktop"):
        self.presentation_target = target
        self.activation_requests.append(geometry)
        return self.activate_allowed

    def ack_activation(self):
        self.visible = True
        self.activated.emit()

    def report(self):
        # Shape actual renderer fields with the real parent-side report method;
        # the fixture must not invent geometry unavailable in production.
        return _native_report(self)

    def isVisible(self):
        return self.visible and not self.stopped

    def close(self):
        self.closing = True

    def stop(self):
        if self.stopped:
            return
        self.stopped = True
        self.visible = False
        self.shutdown_flags = {"window_closed": True,
            "sdk_owner_released": not self.resource_cleanup_error,
            "snapshot_pins_released": not self.resource_cleanup_error,
            "cleanup_error_type": self.resource_cleanup_error}
        if self.lease is not None:
            lease, self.lease = self.lease, None
            self.lease_released.emit(lease)
        self.closed.emit()

    def shutdown(self, timeout=3.0):
        self.shutdown_timeouts.append(timeout)
        self.close()
        if self.shutdown_allowed:
            self.stop()
        return self.stopped

    def deleteLater(self):
        self.deleted = True


@pytest.fixture
def session_fixture(monkeypatch):
    app = QApplication.instance() or QApplication([])
    candidates = []

    def factory(lease, **kwargs):
        proxy = Proxy(lease, **kwargs)
        candidates.append(proxy)
        return proxy

    monkeypatch.setattr(avatar_proxy, "NativeAvatarProxy", factory)
    session = AvatarSession("unused", loader_factory=Loader)
    failures, readiness = [], []
    session.failed.connect(lambda generation, code: failures.append((generation, code)))
    session.ready.connect(readiness.append)
    yield session, candidates, failures, readiness
    for candidate in candidates:
        candidate.shutdown_allowed = True
    session.shutdown()
    assert not session._retired
    assert app is not None


def prepare(session, candidates, path):
    lease = object()
    generation = session.load(path)
    session.loader.prepared.emit(generation, lease)
    return candidates[-1], generation, lease


def establish_active(session, candidates):
    active, generation, lease = prepare(session, candidates, "first")
    active.ready.emit()
    active.ack_activation()
    assert session.window is active
    return active, generation, lease


def test_candidate_readiness_keeps_old_active_until_activation_ack(session_fixture):
    session, candidates, failures, readiness = session_fixture
    active, first, old_lease = establish_active(session, candidates)
    candidate, generation, candidate_lease = prepare(session, candidates, "replacement")
    assert candidate.shown and not candidate.isVisible()
    assert session.window is active and not active.closing
    candidate.ready.emit()
    assert candidate.activation_requests == [[10, 20, 420, 620]]
    assert session.window is active and readiness == [first]
    candidate.ack_activation()
    assert session.window is candidate and session._candidate is None
    assert active.closing and not active.stopped
    assert readiness == [first, generation] and not failures
    assert old_lease not in session.loader.released and candidate_lease not in session.loader.released
    active.stop()
    assert session.loader.released == [old_lease]


@pytest.mark.parametrize("stage", ["before_ready", "during_activation"])
def test_candidate_crash_preserves_old_active_and_its_lease(session_fixture, stage):
    session, candidates, failures, readiness = session_fixture
    active, first, old_lease = establish_active(session, candidates)
    candidate, generation, lease = prepare(session, candidates, "broken replacement")
    if stage == "during_activation":
        candidate.ready.emit()
    candidate.failed.emit("worker_crash")
    assert session.window is active and not active.closing
    assert session._candidate is None and candidate.closing
    assert failures == [(generation, "worker_crash")] and readiness == [first]
    assert not session.loader.released
    candidate.stop()
    assert session.loader.released == [lease] and old_lease not in session.loader.released


def test_activation_send_failure_does_not_retire_active_renderer(session_fixture):
    session, candidates, failures, _ = session_fixture
    active, _, _ = establish_active(session, candidates)
    candidate, generation, _ = prepare(session, candidates, "cannot activate")
    candidate.activate_allowed = False
    candidate.ready.emit()
    assert session.window is active and not active.closing
    assert candidate.closing and session._candidate is None
    assert failures == [(generation, "renderer_activate_failed")]


def test_superseded_candidate_activation_cannot_commit_or_close_old_owner(session_fixture):
    session, candidates, failures, readiness = session_fixture
    active, first, _ = establish_active(session, candidates)
    stale, stale_generation, stale_lease = prepare(session, candidates, "stale replacement")
    stale.ready.emit()
    current, generation, _ = prepare(session, candidates, "current replacement")
    assert generation > stale_generation and stale.closing
    stale.ack_activation()
    assert session.window is active and session._candidate is current and not active.closing
    assert readiness == [first] and not failures
    stale.stop()
    assert session.loader.released == [stale_lease]
    assert session.generation == generation
    current.ready.emit()
    current.ack_activation()
    assert session.window is current and readiness == [first, generation]


def test_stale_prepared_selection_releases_without_starting_renderer(session_fixture):
    session, candidates, _, _ = session_fixture
    stale = session.load("stale")
    current = session.load("current")
    lease = object()
    session.loader.prepared.emit(stale, lease)
    assert session.generation == current and not candidates
    assert session.loader.released == [lease]


def test_shutdown_retains_unstopped_candidate_and_drains_every_owned_renderer(session_fixture):
    session, candidates, _, _ = session_fixture
    active, _, active_lease = establish_active(session, candidates)
    stale, _, stale_lease = prepare(session, candidates, "superseded")
    candidate, _, candidate_lease = prepare(session, candidates, "pending")
    assert stale.closing
    candidate.shutdown_allowed = False
    assert not session.shutdown(timeout=0)
    assert active.stopped and stale.stopped and not candidate.stopped
    assert active_lease in session.loader.released and stale_lease in session.loader.released
    assert candidate_lease not in session.loader.released and candidate in session._retired
    candidate.shutdown_allowed = True
    assert session.shutdown(timeout=0.5)
    assert not session._retired and session.loader.closed
    assert len(session.loader.released) == 3 and candidate_lease in session.loader.released


def test_late_activation_during_session_close_cannot_publish_readiness(session_fixture):
    session, candidates, _, readiness = session_fixture
    candidate, _, lease = prepare(session, candidates, "closing")
    candidate.ready.emit()
    session.close()
    candidate.ack_activation()
    assert session.window is None and session._candidate is None and not readiness
    assert lease not in session.loader.released
    assert session.shutdown()
    assert session.loader.released == [lease]


def test_retired_renderer_cleanup_failure_survives_until_final_session_shutdown(session_fixture):
    session, candidates, _, _ = session_fixture
    previous, _, previous_lease = establish_active(session, candidates)
    current, _, current_lease = prepare(session, candidates, "replacement")
    current.ready.emit()
    current.ack_activation()
    assert previous.closing and session.window is current
    previous.resource_cleanup_error = "NativeCleanupError"
    previous.stop()
    assert previous not in session._retired and session.loader.released == [previous_lease]
    assert not session.shutdown(timeout=0.25)
    assert current.stopped and current_lease in session.loader.released
    assert len(session.loader.released) == 2 and not session._retired


@pytest.mark.parametrize("has_closed_evidence", [False, True])
def test_candidate_failure_cleanup_evidence_survives_final_session_shutdown(
        monkeypatch, has_closed_evidence):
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

    process = Process()
    candidates = []

    def factory(lease, **kwargs):
        candidate = _native_proxy(lease, process_factory=lambda *args, **opts: process, **kwargs)
        candidates.append(candidate)
        return candidate

    monkeypatch.setattr(avatar_proxy, "NativeAvatarProxy", factory)
    session = AvatarSession("unused", loader_factory=Loader)
    failures = []
    session.failed.connect(lambda generation, code: failures.append((generation, code)))
    candidate, generation, lease = prepare(session, candidates, "failed")
    process.stopped = True
    code = "native_render_failed" if has_closed_evidence else "worker_crash"
    process.events.append(RendererEvent("failed", {"code": code}))
    if has_closed_evidence:
        process.events.append(RendererEvent("closed", {"window_closed": True,
            "sdk_owner_released": True, "snapshot_pins_released": True,
            "cleanup_error_type": None}))
    candidate._poll()
    assert failures == [(generation, code)]
    assert session.loader.released == [lease] and not session._retired
    assert session.shutdown(timeout=0) is has_closed_evidence
    assert bool(session.native_cleanup_errors) is not has_closed_evidence
    assert app is not None
