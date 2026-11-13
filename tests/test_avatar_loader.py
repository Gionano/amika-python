"""Qt cleanup retry fixtures; no files, processes, or native avatars are used."""

import pytest
from PySide6.QtWidgets import QApplication

from amika.avatar.loading import AvatarLoadResult
from amika.ui import avatar_loader


class Cleanup:
    def __init__(self, resource=None, *, outcome=None, running=True):
        self.resource = resource
        self.outcome = outcome
        self.running = running
        self.retry_attempts = 0
        self.retries = 0

    def retry(self):
        self.retry_attempts += 1
        if self.running or self.outcome is not False:
            return False
        self.outcome = None
        self.running = True
        self.retries += 1
        return True

    def finish(self, success):
        self.outcome = success
        self.running = False


class Job:
    def __init__(self, path):
        self.path = path
        self.result = None
        self.finished = self.stopped = self.cancelled = False
        self.lease = None

    def cancel(self):
        self.cancelled = True

    def take(self):
        lease, self.lease = self.lease, None
        return lease

    def finish(self, lease):
        self.lease = lease
        self.result = AvatarLoadResult(True, "ready")
        self.finished = self.stopped = True


@pytest.fixture
def loader_fixture(monkeypatch):
    app = QApplication.instance() or QApplication([])
    jobs = []

    def factory(path, cache_root):
        assert cache_root == "unused"
        job = Job(path)
        jobs.append(job)
        return job

    monkeypatch.setattr(avatar_loader, "DeferredCleanup", Cleanup)
    loader = avatar_loader.AvatarLoader("unused", job_factory=factory)
    failures, prepared = [], []
    loader.failed.connect(lambda generation, code: failures.append((generation, code)))
    loader.prepared.connect(lambda generation, lease: prepared.append((generation, lease)))
    yield loader, jobs, failures, prepared
    loader.closed = True
    loader.timer.stop()
    assert app is not None


def test_pending_load_reports_completed_cleanup_failure_once(loader_fixture):
    loader, jobs, failures, _ = loader_fixture
    cleanup = Cleanup()
    loader.cleanups.append(cleanup)
    generation = loader.load("selected")
    assert not jobs and not failures
    cleanup.finish(False)
    loader._poll()
    loader._poll()
    assert failures == [(generation, "cleanup_failed")]
    assert loader.pending is None and not jobs
    assert cleanup.retry_attempts == 0


def test_explicit_load_retries_failed_cleanup_before_resuming_preparation(loader_fixture):
    loader, jobs, failures, _ = loader_fixture
    cleanup = Cleanup(outcome=False, running=False)
    loader.cleanups.append(cleanup)
    generation = loader.load("retry")
    assert cleanup.retries == 1 and cleanup.running
    assert loader.pending == (generation, "retry") and not jobs
    loader._poll()
    assert cleanup.retry_attempts == 1 and not jobs
    cleanup.finish(True)
    loader._poll()
    assert [job.path for job in jobs] == ["retry"]
    assert not failures and not loader.cleanups


def test_failed_explicit_retry_reports_once_and_waits_for_another_user_load(loader_fixture):
    loader, jobs, failures, _ = loader_fixture
    cleanup = Cleanup(outcome=False, running=False)
    loader.cleanups.append(cleanup)
    failed_generation = loader.load("first retry")
    cleanup.finish(False)
    loader._poll()
    for _ in range(3):
        loader._poll()
    assert failures == [(failed_generation, "cleanup_failed")]
    assert cleanup.retries == 1 and not jobs
    newer = loader.load("second retry")
    assert cleanup.retries == 2 and loader.pending == (newer, "second retry")
    cleanup.finish(True)
    loader._poll()
    assert [job.path for job in jobs] == ["second retry"]
    assert failures == [(failed_generation, "cleanup_failed")]


def test_newer_selection_during_cleanup_retry_starts_only_current_generation(loader_fixture):
    loader, jobs, failures, prepared = loader_fixture
    cleanup = Cleanup(outcome=False, running=False)
    loader.cleanups.append(cleanup)
    stale = loader.load("stale selection")
    current = loader.load("current selection")
    assert current > stale and cleanup.retries == cleanup.retry_attempts == 1
    assert loader.pending == (current, "current selection") and not jobs
    cleanup.finish(True)
    loader._poll()
    assert [job.path for job in jobs] == ["current selection"]
    lease = object()
    jobs[0].finish(lease)
    loader._poll()
    assert prepared == [(current, lease)] and not failures


def test_failed_cleanup_cannot_start_overlapping_retry_worker(loader_fixture):
    loader, jobs, failures, _ = loader_fixture
    # A cleanup can publish failure immediately before its thread exits. The
    # explicit retry must not start a second worker during that interval.
    cleanup = Cleanup(outcome=False, running=True)
    loader.cleanups.append(cleanup)
    generation = loader.load("retry before worker exit")
    assert cleanup.retry_attempts == 1 and cleanup.retries == 0
    assert failures == [(generation, "cleanup_failed")]
    assert loader.pending is None and not jobs


def test_queued_renderer_choice_is_frozen_before_cleanup_completes(loader_fixture):
    loader, jobs, _, _ = loader_fixture
    options = []

    def factory(path, cache_root, **kwargs):
        options.append(kwargs)
        job = Job(path)
        jobs.append(job)
        return job

    loader.job_factory = factory
    loader._renderer_choice = {"backend": "legacy"}
    cleanup = Cleanup()
    loader.cleanups.append(cleanup)
    loader.load("queued")
    loader._renderer_choice = None
    cleanup.finish(True)
    loader._poll()
    assert options == [{"renderer_selection": {"backend": "legacy"}}]
    assert jobs[0].path == "queued"


def test_recovery_override_preserves_the_next_draft_choice(loader_fixture):
    loader, jobs, _, _ = loader_fixture
    options = []

    def factory(path, cache_root, **kwargs):
        options.append(kwargs)
        job = Job(path)
        jobs.append(job)
        return job

    loader.job_factory = factory
    loader._renderer_choice = {"backend": "legacy"}
    loader.load("recovery", renderer_selection={"backend": "legacy"})
    assert options == [{"renderer_selection": {"backend": "legacy"}}]
    assert loader._renderer_choice == {"backend": "legacy"}


def test_failed_preparation_keeps_the_last_prepared_renderer_choice(loader_fixture):
    loader, jobs, failures, prepared = loader_fixture
    loader.renderer_selection = {"backend": "legacy"}
    generation = loader.load("bad candidate")
    jobs[-1].result = AvatarLoadResult(False, "invalid_model")
    jobs[-1].finished = jobs[-1].stopped = True
    loader._poll()
    assert failures == [(generation, "invalid_model")] and not prepared
    assert loader.renderer_selection == {"backend": "legacy"}
