"""Off-GUI preparation and native preflight for one selected avatar."""

from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
import os
import threading
import time
import uuid

from .file_worker import AvatarFileTask
from .model import ModelDescriptor
from .physics import PreparedModel
from .recovery import RecoveryReport
from .snapshot import SnapshotLease, snapshot_placeholder


@dataclass(frozen=True)
class AvatarLoadResult:
    ready: bool
    code: str
    parameter_count: int = 0
    body_parameter_count: int = 0


class _LoadFailure(Exception):
    def __init__(self, code):
        self.code = code


class AvatarLoadJob:
    """Start/poll/cancel without waiting; close only in a worker or after Qt exits.

    A prepared lease transfers exactly once through take(). Until then this job
    owns its generated files. A cancelled/native-crashed selection cannot publish
    readiness, and files stay alive until every native preflight child stops.

    Filesystem stages use owned processes. A predetermined private directory
    stays owned even if preparation dies before sending its result. This thread
    only controls bounded tasks; it never reads, writes, or deletes model files.
    """

    def __init__(self, selected_path, cache_root, *, timeout=25.0,
                 file_task_factory=AvatarFileTask,
                 preflight_factory=None, renderer_selection=None,
                 renderer_settings=None):
        if type(timeout) not in (float, int) or not 0.1 <= timeout <= 120:
            raise ValueError("Avatar preparation timeout must be between 0.1 and 120 seconds")
        self.cancelled = threading.Event()
        self.deadline = time.monotonic() + timeout
        self._lock = threading.Lock()
        self._lease: PreparedModel | None = None
        self._staging_lease: SnapshotLease | None = None
        self._result: AvatarLoadResult | None = None
        self._checks = []
        self._file_tasks = []
        self.recovery_report = None
        self.renderer_selection = None
        from .renderer_selection import renderer_selection as admit_renderer
        self._renderer_choice = (None if renderer_selection is None else
                                 admit_renderer(renderer_selection))
        self._renderer_settings = renderer_settings
        # abspath is lexical: canonical filesystem checks belong to the worker.
        root = Path(os.path.abspath(cache_root))
        directory = root / ("amika-avatar-" + uuid.uuid4().hex)
        self.thread = threading.Thread(
            target=self._run, args=(Path(selected_path), root, directory,
                                   file_task_factory, preflight_factory),
            name="amika-avatar-prepare", daemon=False,
        )
        self.thread.start()

    @property
    def result(self):
        with self._lock:
            result = self._result
        if result is not None and self.cancelled.is_set():
            return AvatarLoadResult(False, "cancelled")
        return result

    @property
    def stopped(self):
        return (not self.thread.is_alive() and all(check.stopped for check in self._checks)
                and all(task.stopped for task in self._file_tasks))

    @property
    def finished(self):
        return not self.thread.is_alive()

    def cancel(self):
        self.cancelled.set()

    def _guard(self):
        if self.cancelled.is_set():
            raise _LoadFailure("cancelled")
        if time.monotonic() >= self.deadline:
            raise _LoadFailure("timeout")

    def _preflight(self, descriptor, factory):
        self._guard()
        remaining = self.deadline - time.monotonic()
        if remaining < 0.1:
            raise _LoadFailure("timeout")
        check = factory(descriptor, timeout=min(10.0, remaining))
        self._checks.append(check)
        try:
            while not check.poll():
                self._guard()
                self.cancelled.wait(0.01)
            self._guard()
            result = check.result
            if result is None or not result.valid:
                raise _LoadFailure(result.code if result else "native_failed")
            return result
        finally:
            if self.cancelled.is_set():
                check.cancel()
            if not check.close(timeout=2.0):
                raise _LoadFailure("cleanup_failed")

    def _file_stage(self, operation, args, factory):
        self._guard()
        remaining = self.deadline - time.monotonic()
        if remaining < 0.1:
            raise _LoadFailure("timeout")
        task = factory(operation, args, timeout=remaining)
        self._file_tasks.append(task)
        try:
            while not task.poll():
                self._guard()
                self.cancelled.wait(0.01)
            self._guard()
            result = task.result
            if result is None or not result.valid:
                raise _LoadFailure(result.code if result else "worker_failed")
            return result.value
        finally:
            if self.cancelled.is_set() or time.monotonic() >= self.deadline:
                task.cancel()
            if not task.close(timeout=2.0):
                raise _LoadFailure("cleanup_failed")

    def _run(self, path, cache_root, directory, file_factory, factory):
        lease = None
        result = AvatarLoadResult(False, "invalid_model")
        try:
            self._guard()
            from .character_policy import require_witch_avatar, require_witch_profile
            require_witch_avatar(path)
            if self._renderer_settings is not None:
                selected_root = Path(os.path.abspath(self._renderer_settings))
                selected_path = Path(os.path.abspath(path))
                if selected_path.is_relative_to(selected_root / 'avatar-imports'):
                    if self._file_stage('import_admit', (selected_root, selected_path), file_factory) is not True:
                        raise _LoadFailure('worker_protocol')
            # Only the explicitly selected application cache is examined, in an
            # owned child. Live and untrusted snapshots remain untouched.
            self.recovery_report = self._file_stage("recover", (cache_root,), file_factory)
            if not isinstance(self.recovery_report, RecoveryReport):
                raise _LoadFailure("worker_protocol")
            if self.recovery_report.failed:
                raise _LoadFailure("cleanup_failed")
            choice = self._renderer_choice
            if choice is None and self._renderer_settings is not None:
                choice = self._file_stage("renderer_read", (self._renderer_settings,), file_factory)
            if choice is not None:
                from .renderer_selection import renderer_selection
                requested = renderer_selection(choice)
                require_witch_profile(requested)
                choice = self._file_stage("renderer_prepare", (requested,), file_factory)
                self.renderer_selection = renderer_selection(choice)
                if ({key: value for key, value in self.renderer_selection.items() if key != "bank"}
                        != {key: value for key, value in requested.items() if key != "bank"}
                        or requested.get("bank") is not None
                        and requested["bank"] != self.renderer_selection.get("bank")):
                    raise _LoadFailure("worker_protocol")
                if choice["backend"] == "native-core":
                    from .core_preflight import CoreModelPreflight
                    factory = partial(CoreModelPreflight, dll=Path(choice["core_dll"]),
                                      sha256=choice["core_sha256"])
            if factory is None:
                from .preflight import NativeModelPreflight
                factory = NativeModelPreflight
            bank = None
            if choice is not None and choice["backend"] == "native-core" and choice.get("bank") is not None:
                from .bank_assets import bank_selection_from_wire
                bank = bank_selection_from_wire(choice["bank"])
            descriptor = self._file_stage("validate" if bank is None else "expression_validate",
                (path,) if bank is None else (path, bank), file_factory)
            if not isinstance(descriptor, ModelDescriptor):
                raise _LoadFailure("worker_protocol")
            require_witch_avatar(descriptor.path)
            if bank is not None:
                staging_directory = cache_root / ("amika-avatar-" + uuid.uuid4().hex)
                staging = snapshot_placeholder(descriptor, cache_root, staging_directory,
                                               bank_selection=bank)
                staging.journal_required = True
                self._staging_lease = staging
                staged = self._file_stage("expression_stage",
                    (descriptor, bank, cache_root, staging_directory), file_factory)
                self._admit_snapshot_result(staged, staging, cache_root, staging_directory)
                self._staging_lease = staged
                descriptor = staged.descriptor
            first = self._preflight(descriptor, factory)
            self._guard()
            # Reserve ownership before the worker can create anything. Even a
            # crash after mkdir/write and before IPC leaves a known exact lease.
            lease = snapshot_placeholder(descriptor, cache_root, directory,
                                         source_backup=bank is not None)
            lease.journal_required = True
            operation = "snapshot" if bank is None else "expression_snapshot"
            source = descriptor if bank is None else self._staging_lease
            prepared = self._file_stage(operation,
                (source, first.parameter_ids, cache_root, directory), file_factory)
            self._admit_snapshot_result(prepared, lease, cache_root, directory)
            lease = prepared
            self._guard()
            final = self._preflight(lease.descriptor, factory)
            if final.parameter_ids != first.parameter_ids:
                raise _LoadFailure("parameter_catalogue_changed")
            self._guard()
            if self._staging_lease is not None:
                if not self._staging_lease.close(timeout=min(3.0, max(0, self.deadline - time.monotonic()))):
                    raise _LoadFailure("cleanup_failed")
                self._staging_lease = None
            self._guard()
            result = AvatarLoadResult(True, "ready", first.parameter_count,
                                      len(lease.body_parameters))
        except _LoadFailure as error:
            result = AvatarLoadResult(False, error.code)
        except (OSError, ValueError, RuntimeError):
            result = AvatarLoadResult(False, "invalid_model")
        except Exception:
            result = AvatarLoadResult(False, "preparation_failed")
        finally:
            with self._lock:
                self._lease = lease
                self._result = result

    @staticmethod
    def _admit_snapshot_result(prepared, expected, cache_root, directory):
        if (not isinstance(prepared, SnapshotLease) or not prepared.manifest_json
                or not prepared.journal_required
                or prepared.descriptor.path.parent != directory
                or prepared._directory != directory or prepared._cache_root != cache_root
                or prepared.known_files != expected.known_files):
            raise _LoadFailure("worker_protocol")

    def take(self):
        """GUI ownership transfer; no filesystem or native calls are performed."""
        with self._lock:
            if (self.cancelled.is_set() or self._result is None or not self._result.ready
                    or not self.stopped):
                return None
            lease, self._lease = self._lease, None
            return lease

    def close(self, timeout=3.0):
        self.cancel()
        deadline = time.monotonic() + max(0, timeout)
        self.thread.join(max(0, deadline - time.monotonic()))
        if self.thread.is_alive():
            return False
        for check in self._checks:
            if not check.close(timeout=max(0, deadline - time.monotonic())):
                return False
        for task in self._file_tasks:
            if not task.close(timeout=max(0, deadline - time.monotonic())):
                return False
        with self._lock:
            lease = self._lease
        if lease is not None and not lease.close(timeout=max(0, deadline - time.monotonic())):
            return False
        if (self._staging_lease is not None
                and not self._staging_lease.close(timeout=max(0, deadline - time.monotonic()))):
            return False
        with self._lock:
            self._lease = None
            self._staging_lease = None
        return True


@dataclass
class DeferredCleanup:
    """Retain bounded process cleanup for retry after the GUI event loop exits."""

    resource: object = field(repr=False)
    outcome: bool | None = None
    thread: threading.Thread = field(init=False, repr=False)

    def __post_init__(self):
        self.thread = threading.Thread(target=self._run, name="amika-avatar-cleanup", daemon=False)
        self.thread.start()

    def _run(self):
        try:
            self.outcome = self._close_resource(3.0)
        except Exception:
            self.outcome = False

    def _close_resource(self, timeout):
        if isinstance(self.resource, (AvatarLoadJob, PreparedModel)):
            return bool(self.resource.close(timeout=timeout))
        return bool(self.resource.close())

    def retry(self):
        """Start one explicit retry without waiting on the GUI thread."""
        if self.outcome is not False or self.thread.is_alive():
            return False
        previous = self.thread
        self.outcome = None
        self.thread = threading.Thread(target=self._run, name="amika-avatar-cleanup", daemon=False)
        try:
            self.thread.start()
        except RuntimeError:
            self.thread, self.outcome = previous, False
            return False
        return True

    def close(self, timeout=3.0):
        deadline = time.monotonic() + max(0, timeout)
        self.thread.join(max(0, timeout))
        if self.thread.is_alive():
            return False
        if self.outcome is False:
            try:
                self.outcome = self._close_resource(max(0, deadline - time.monotonic()))
            except Exception:
                return False
        return self.outcome is True
