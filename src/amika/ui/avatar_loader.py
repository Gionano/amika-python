"""Qt generation ownership around off-thread avatar preparation."""

from copy import deepcopy
from dataclasses import dataclass
import math
import time

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QImage

from amika.avatar.loading import AvatarLoadJob, DeferredCleanup


_DEFAULT_RENDERER = object()


@dataclass(frozen=True)
class _Restart:
    generation: int
    path: object
    geometry: list | None
    reason: str
    owners: tuple
    deadline: float
    renderer_selection: object = None
    presentation_target: str = "desktop"


class AvatarLoader(QObject):
    prepared = Signal(int, object)  # Receiver owns the PreparedModel lease.
    failed = Signal(int, str)

    def __init__(self, cache_root, parent=None, *, job_factory=AvatarLoadJob,
                 renderer_selection=None, renderer_settings=None):
        super().__init__(parent)
        self.cache_root = cache_root
        self.job_factory = job_factory
        from amika.avatar.renderer_selection import renderer_selection as admit_renderer
        self._renderer_choice = (None if renderer_selection is None else
                                 admit_renderer(renderer_selection))
        self._renderer_settings = renderer_settings
        self.renderer_selection = None
        self.generation = 0
        self.job = None
        self.pending = None
        self._pending_renderer_options = {}
        self.cleanups = []
        self.closed = False
        self.timer = QTimer(self)
        self.timer.setInterval(15)
        self.timer.timeout.connect(self._poll)

    def load(self, path, *, renderer_selection=_DEFAULT_RENDERER):
        if self.closed:
            raise RuntimeError("The avatar loader is closed")
        self.generation += 1
        if self.job is not None:
            self.job.cancel()
            self.cleanups.append(DeferredCleanup(self.job))
            self.job = None
        # Only the newest queued path is retained. Native preparation is serial
        # while a cancelled worker still owns resources.
        for cleanup in self.cleanups:
            if cleanup.outcome is False:
                cleanup.retry()
        choice = self._renderer_choice if renderer_selection is _DEFAULT_RENDERER else renderer_selection
        options = {}
        if choice is not None:
            from amika.avatar.renderer_selection import renderer_selection as admit_renderer
            options["renderer_selection"] = admit_renderer(choice)
        if self._renderer_settings is not None:
            options["renderer_settings"] = self._renderer_settings
        self._pending_renderer_options = deepcopy(options)
        self.pending = (self.generation, path)
        self.timer.start()
        self._poll()
        return self.generation

    def release(self, lease):
        self.cleanups.append(DeferredCleanup(lease))
        if not self.closed:
            self.timer.start()

    def cancel(self):
        self.generation += 1
        self.pending = None
        self._pending_renderer_options = {}
        if self.job is not None:
            self.job.cancel()
            self.cleanups.append(DeferredCleanup(self.job))
            self.job = None

    def _poll(self):
        self.cleanups = [item for item in self.cleanups if item.outcome is not True]
        if self.closed:
            return
        if self.pending is not None and any(item.outcome is False for item in self.cleanups):
            generation, _ = self.pending
            self.pending = None
            self._pending_renderer_options = {}
            self.failed.emit(generation, "cleanup_failed")
            return
        if self.job is None and self.pending is not None and not self.cleanups:
            generation, path = self.pending
            self.pending = None
            options, self._pending_renderer_options = self._pending_renderer_options, {}
            try:
                self.job = self.job_factory(path, self.cache_root, **options)
            except Exception:
                self.failed.emit(generation, "preparation_failed")
                return
        job = self.job
        if job is None:
            if self.pending is None and not self.cleanups:
                self.timer.stop()
            return
        result = job.result
        if result is None or not job.finished:
            return
        generation = self.generation
        self.job = None
        lease = job.take() if result.ready and job.stopped else None
        if lease is not None:
            self.renderer_selection = deepcopy(getattr(job, "renderer_selection", None))
        self.cleanups.append(DeferredCleanup(job))
        if lease is None:
            self.failed.emit(generation, result.code if job.stopped else "cleanup_failed")
        else:
            self.prepared.emit(generation, lease)

    def shutdown(self, timeout=3.0):
        """Bounded join after Qt's event loop, never an interactive GUI slot."""
        self.cancel()
        self.closed = True
        self.timer.stop()
        deadline = time.monotonic() + max(0, timeout)
        succeeded = True
        for cleanup in self.cleanups:
            succeeded = cleanup.close(max(0, deadline - time.monotonic())) and succeeded
        self.cleanups = [item for item in self.cleanups if item.outcome is not True]
        return succeeded


class AvatarSession(QObject):
    """Own one native window; keep its old model until preparation succeeds."""

    ready = Signal(int)
    failed = Signal(int, str)
    active_closed = Signal()
    recovering = Signal(int, str)
    recovered = Signal(int, str)
    scene_frame_changed = Signal()
    presentation_target_changed = Signal(str)

    def __init__(self, cache_root, parent=None, *, prototype_motion=False,
                 loader_factory=AvatarLoader, overlay_factory=None, recovery_timeout=8.0,
                 renderer_selection=None, renderer_settings=None, placement_path=None):
        super().__init__(parent)
        if (type(recovery_timeout) not in (int, float) or not math.isfinite(recovery_timeout)
                or not 0.1 <= recovery_timeout <= 120):
            raise ValueError("Renderer recovery timeout must be between 0.1 and 120 seconds")
        options = {}
        if renderer_selection is not None:
            from amika.avatar.renderer_selection import renderer_selection as admit_renderer
            options["renderer_selection"] = admit_renderer(renderer_selection)
        if renderer_settings is not None:
            options["renderer_settings"] = renderer_settings
        self.loader = loader_factory(cache_root, self, **options)
        self.loader.prepared.connect(self._accept)
        self.loader.failed.connect(self._load_failed)
        self.window = None
        self.prototype_motion = prototype_motion
        self.overlay_factory = overlay_factory
        self._isolated_mode = overlay_factory is None
        self._candidate = None
        self._candidate_selection = None
        self._candidate_path = None
        self._retired = []
        self.native_cleanup_errors = []
        self.closed = False
        self._failed_windows = []
        self._held_leases = []
        self._selected_path = None
        self._selected_renderer_choice = None
        self._selected_target = self._loading_target = self._active_target = "desktop"
        self._scene_streaming = True
        self._scene_size = None
        self._loading_path = None
        self._active_path = None
        self._active_renderer_selection = None
        self._pending_generation = None
        self._active_generation = None
        self._saved_geometry = None
        self._placement = self._waiting_placement = None
        if self._isolated_mode and placement_path is not None:
            from .avatar_placement import AvatarPlacement
            self._placement = AvatarPlacement(placement_path, self)
            self._placement.loaded.connect(self._placement_loaded)
        self._restart = None
        self._restart_reason = None
        self._restart_generation = None
        self._automatic_attempted = False
        self._suspended = False
        self._suspended_owners = ()
        self._suspended_explicit = False
        self._recovery_timeout = float(recovery_timeout)
        self._recovery_attempts = self._recovery_successes = 0
        self._suspend_count = self._resume_count = self._resume_rebuilds = 0
        self._recovery_reason = self._recovery_error = None
        self._restart_timer = QTimer(self)
        self._restart_timer.setInterval(15)
        self._restart_timer.timeout.connect(self._poll_restart)

    @property
    def generation(self):
        return self.loader.generation

    def load(self, path, *, presentation_target=None):
        if self.closed:
            raise RuntimeError("The avatar session is closed")
        target = self._selected_target if presentation_target is None else presentation_target
        if target not in ("desktop", "scene") or target == "scene" and not self._isolated_mode:
            raise ValueError("Unknown or unavailable avatar presentation target.")
        self._cancel_restart()
        self._selected_target = self._loading_target = target
        self._selected_path = path
        self._loading_path = path
        self._selected_renderer_choice = deepcopy(getattr(self.loader, "_renderer_choice", None))
        self._automatic_attempted = False
        self._recovery_error = None
        if self._isolated_mode and self._candidate is not None:
            candidate, self._candidate = self._candidate, None
            self._retire(candidate)
        if self._suspended:
            self._suspended_explicit = True
            self.loader.cancel()
            return self.generation
        self._pending_generation = self.generation + 1
        return self.loader.load(path)

    def set_renderer_selection(self, selection):
        """Choose the next candidate's renderer; the current window stays alive."""
        from amika.avatar.renderer_selection import renderer_selection
        self.loader._renderer_choice = renderer_selection(selection)

    @property
    def renderer_selection(self):
        """The activated renderer's preferences, separate from the next draft."""
        return deepcopy(self._active_renderer_selection)

    @property
    def presentation_target(self):
        """Surface of the last activated model, including across renderer recovery."""
        return self._active_target

    @property
    def target_pending(self):
        return (self._pending_generation is not None or self._candidate is not None
                or self._restart is not None or self._restart_generation is not None
                or self.window is not None and self._isolated_mode and self.window.presentation_pending)

    def set_presentation_target(self, target):
        if target not in ("desktop", "scene"):
            raise ValueError("Unknown avatar presentation target.")
        if (self.closed or self._suspended or not self._isolated_mode or self.window is None
                or self.target_pending):
            return False
        if target == self._active_target:
            return True
        if self._active_target == "desktop":
            self._saved_geometry = self._geometry(self.window) or self._saved_geometry
        geometry = self._saved_geometry if target == "desktop" else None
        if not self.window.set_presentation_target(target, geometry):
            return False
        self._selected_target = target
        return True

    def set_scene_streaming(self, enabled):
        """Pause optional frame transfers while the scene widget is hidden."""
        if type(enabled) is not bool:
            raise ValueError("Scene streaming requires a Boolean.")
        if self.closed or not self._isolated_mode or self._scene_streaming == enabled:
            return
        self._scene_streaming = enabled
        for owner in (self.window, self._candidate):
            if owner is not None:
                owner.set_scene_streaming(enabled)

    def set_scene_size(self, width, height):
        """Forward bounded physical scene dimensions to active and staged renderers."""
        if self.closed or not self._isolated_mode:
            return
        size = (width, height)
        if self._scene_size == size:
            return
        self._scene_size = size
        for owner in (self.window, self._candidate):
            setter = getattr(owner, "set_scene_size", None)
            if setter is not None:
                setter(width, height)

    def scene_image(self):
        if self.closed or self._suspended or self.window is None or self._active_target != "scene":
            return QImage()
        return self.window.scene_image()

    def _surface_changed(self, candidate, target):
        if self.closed or self._suspended or self.window is not candidate:
            return
        self._active_target = target
        self.presentation_target_changed.emit(target)
        self.scene_frame_changed.emit()

    def _frame_changed(self, candidate):
        if not self.closed and not self._suspended and self.window is candidate and self._active_target == "scene":
            self.scene_frame_changed.emit()

    @property
    def is_suspended(self):
        return self._suspended

    def lifecycle_report(self):
        """Value-free lifecycle evidence; source paths never enter status events."""
        return {"suspended": self._suspended, "suspend_count": self._suspend_count,
                "resume_count": self._resume_count, "resume_rebuilds": self._resume_rebuilds,
                "automatic_recovery_attempts": self._recovery_attempts,
                "automatic_recovery_succeeded": self._recovery_successes,
                "recovery_pending": self._restart is not None or self._restart_reason is not None,
                "last_recovery_reason": self._recovery_reason,
                "recovery_error": self._recovery_error}

    @staticmethod
    def _geometry(window):
        if window is None or getattr(window, "presentation_target", "desktop") != "desktop":
            return None
        try:
            value = window.report().get("geometry")
        except Exception:
            return None
        if (type(value) not in (tuple, list) or len(value) != 4
                or any(type(item) is not int for item in value)
                or not 0 < value[2] <= 16384 or not 0 < value[3] <= 16384):
            return None
        return list(value)

    def _cancel_restart(self):
        if self._pending_generation == self._restart_generation:
            self._pending_generation = None
        self._restart = None
        self._restart_reason = self._restart_generation = None
        self._restart_timer.stop()

    def _load_failed(self, generation, code):
        if self.closed or self._suspended or generation != self.generation:
            return
        if generation == self._restart_generation:
            self._restart_reason = self._restart_generation = None
            self._recovery_error = code
        if generation == self._pending_generation:
            self._pending_generation = None
        if self.window is not None:
            self._selected_target = self._active_target
        self.failed.emit(generation, code)

    def _queue_restart(self, reason, owners):
        active = (reason == "context_lost" or not self._suspended_explicit
                  and self._active_path is not None)
        path = self._active_path if active else self._selected_path
        choice = (self._active_renderer_selection if active else
                  self._selected_renderer_choice)
        self._restart = _Restart(self.generation, path, self._saved_geometry, reason,
            tuple(owners), time.monotonic() + self._recovery_timeout, deepcopy(choice),
            self._active_target if active else self._selected_target)
        self._recovery_reason = reason
        self._recovery_error = None
        self._restart_timer.start()

    def _restart_failed(self, code):
        self._cancel_restart()
        self._recovery_error = code
        if not self.closed and not self._suspended:
            self.failed.emit(self.generation, code)

    def _poll_restart(self):
        request = self._restart
        if request is None:
            self._restart_timer.stop()
            return
        if self.closed or self._suspended or request.generation != self.generation:
            self._cancel_restart()
            return
        if any(getattr(owner, "resource_cleanup_error", None) for owner in request.owners):
            self._restart_failed("cleanup_failed")
            return
        if any(owner in self._retired for owner in request.owners):
            if time.monotonic() >= request.deadline:
                self._restart_failed("renderer_recovery_timeout")
            return
        # Closed owners must supply native disposal proof. A stopped process
        # alone cannot authorize successful automatic context recreation.
        if any(not all(getattr(owner, "shutdown_flags", {}).get(key) is True for key in
                       ("window_closed", "sdk_owner_released", "snapshot_pins_released"))
               for owner in request.owners):
            self.native_cleanup_errors.append("unverified_native_cleanup")
            self._restart_failed("cleanup_failed")
            return
        self._restart = None
        self._restart_timer.stop()
        self._saved_geometry = request.geometry
        self._restart_reason = request.reason
        self._restart_generation = self.generation + 1
        self._pending_generation = self._restart_generation
        self._loading_path = request.path
        self._loading_target = request.presentation_target
        try:
            options = ({} if request.renderer_selection is None
                       and getattr(self.loader, "_renderer_choice", None) is None else
                       {"renderer_selection": deepcopy(request.renderer_selection)})
            generation = self.loader.load(request.path, **options)
        except Exception:
            self._restart_failed("renderer_recovery_failed")
            return
        if (self.closed or self._suspended or generation != self.generation
                or generation != self._restart_generation):
            self._cancel_restart()
            return
        self.recovering.emit(generation, request.reason)

    def suspend(self):
        """Fence work and request child close without joining on the GUI thread."""
        if self.closed or not self._isolated_mode or self._suspended:
            return False
        self._suspended = True
        self._suspended_explicit = self._pending_generation is not None or self._candidate is not None
        self._pending_generation = None
        self._suspend_count += 1
        self._cancel_restart()
        geometry = self._geometry(self.window)
        if geometry is not None:
            self._saved_geometry = geometry
        self.loader.cancel()
        active, candidate = self.window, self._candidate
        self._suspended_owners = tuple(dict.fromkeys(
            (*self._retired, *(value for value in (active, candidate) if value is not None))))
        self.window = self._candidate = None
        self._active_generation = None
        self.scene_frame_changed.emit()
        for owner in (active, candidate):
            if owner is not None:
                self._retire(owner)
        return True

    def resume(self):
        """Revalidate and stage the latest explicit selection after native close."""
        if self.closed or not self._isolated_mode or not self._suspended:
            return False
        self._suspended = False
        self._resume_count += 1
        if self._selected_path is not None:
            self._queue_restart("resume", self._suspended_owners)
        self._suspended_explicit = False
        self._suspended_owners = ()
        return True

    def _accept(self, generation, lease):
        if self.closed or self._suspended or generation != self.generation:
            self.loader.release(lease)
            return
        self._pending_generation = None
        if self._isolated_mode:
            self._accept_isolated(generation, lease)
            return
        if self._failed_windows:
            # A failed native close may still own the SDK/context. Do not start
            # a replacement until shutdown has confirmed its resource cleanup.
            self.loader.release(lease)
            self.failed.emit(generation, "cleanup_failed")
            return
        if self.window is not None and self.window.isVisible():
            window = self.window
            try:
                window.switch_model(lease)
            except Exception:
                adopted = getattr(window, "_prepared_lease", None) is lease
                if adopted or getattr(window, "resource_cleanup_error", None):
                    # A final GL operation can fail after adoption. A failed
                    # candidate retirement can also leave native users alive.
                    # Keep both kinds of leases until the window confirms close.
                    if not adopted:
                        self._held_leases.append((window, lease))
                    self._window_failed(generation, window, "cleanup_failed")
                else:
                    self.loader.release(lease)
                    self.failed.emit(generation, "native_load_failed")
                return
            if getattr(window, "resource_cleanup_error", None):
                self._window_failed(generation, window, "cleanup_failed")
                return
            if not self.closed and generation == self.generation and self.window is window:
                self.ready.emit(generation)
            return
        window = None
        try:
            factory = self.overlay_factory
            if factory is None:
                from amika.avatar.overlay import AvatarOverlay
                factory = AvatarOverlay
            window = factory(lease, prototype_motion=self.prototype_motion)
            window.lease_released.connect(lambda value: self._release_window_lease(window, value))
            window.ready.connect(lambda: self._ready(generation, window))
            window.failed.connect(lambda _: self._window_failed(generation, window))
            window.closed.connect(lambda: self.loader.cancel() if self.window is window else None)
            self.window = window
            window.show()
        except Exception:
            if window is None:
                self.loader.release(lease)
                self.failed.emit(generation, "native_load_failed")
            elif self.window is window:
                self._window_failed(generation, window, "native_load_failed")

    def _window_failed(self, generation, window, code="native_render_failed"):
        if self.window is not window:
            return
        # Clearing the identity first prevents the old window's closed signal
        # from cancelling a newer preparation. Its lease still belongs to the
        # native window until close emits lease_released after native cleanup.
        self.window = None
        try:
            window.close()
        except Exception:
            # Keep failed native cleanup reachable for shutdown; releasing its
            # lease here could delete metadata still owned by native resources.
            self._failed_windows.append(window)
        else:
            if getattr(window, "resource_cleanup_error", None):
                self._failed_windows.append(window)
                code = "cleanup_failed"
            else:
                self._release_held_leases(window)
                window.deleteLater()
        if not self.closed and generation == self.generation:
            self.failed.emit(generation, code)

    def _accept_isolated(self, generation, lease):
        from .avatar_proxy import NativeAvatarProxy
        try:
            options = {}
            choice = getattr(self.loader, "renderer_selection", None)
            if choice is not None:
                options = {"renderer_selection": deepcopy(choice), "model_session": generation}
            elif generation != 1:
                options["model_session"] = generation
            candidate = NativeAvatarProxy(lease, prototype_motion=self.prototype_motion, **options)
        except Exception:
            self.loader.release(lease)
            self._load_failed(generation, "renderer_start_failed")
            return
        self._candidate = candidate
        self._candidate_selection = deepcopy(getattr(candidate, "renderer_selection", choice))
        self._candidate_path = self._loading_path
        candidate.lease_released.connect(self.loader.release)
        candidate.ready.connect(lambda: self._candidate_ready(generation, candidate))
        candidate.activated.connect(lambda: self._candidate_activated(generation, candidate))
        candidate.presentation_target_changed.connect(lambda target: self._surface_changed(candidate, target))
        candidate.scene_frame_changed.connect(lambda: self._frame_changed(candidate))
        candidate.failed.connect(lambda code: self._isolated_failed(generation, candidate, code))
        candidate.closed.connect(lambda: self._isolated_closed(candidate))
        if self._placement is not None:
            candidate.placement_changed.connect(lambda bounds: self._remember_placement(candidate, bounds))
        if not self._scene_streaming:
            candidate.set_scene_streaming(False)
        if self._scene_size is not None:
            candidate.set_scene_size(*self._scene_size)
        candidate.show()

    def _candidate_ready(self, generation, candidate):
        if self.closed or self._suspended or generation != self.generation or candidate is not self._candidate:
            self._retire(candidate)
            return
        geometry = self._geometry(self.window) or self._saved_geometry
        if geometry is None and self._placement is not None:
            if not self._placement.is_loaded:
                self._waiting_placement = generation, candidate
                return
            geometry = self._placement.restore()
        if self._loading_target == "scene":
            self._saved_geometry = geometry
        if not candidate.activate(geometry, target=self._loading_target):
            self._isolated_failed(generation, candidate, "renderer_activate_failed")

    def _placement_loaded(self):
        pending, self._waiting_placement = self._waiting_placement, None
        if pending is not None and pending[1] is self._candidate:
            self._candidate_ready(*pending)

    def _remember_placement(self, candidate, bounds):
        if (not self.closed and not self._suspended and candidate is self.window
                and self._active_target == "desktop" and not candidate.presentation_pending):
            self._saved_geometry = bounds
            self._placement.save(bounds)

    def _candidate_activated(self, generation, candidate):
        if self.closed or self._suspended or generation != self.generation or candidate is not self._candidate:
            self._retire(candidate)
            return
        previous, self.window = self.window, candidate
        self._active_renderer_selection = deepcopy(self._candidate_selection)
        self._active_path = self._candidate_path
        previous_target = self._active_target
        self._active_target = candidate.presentation_target
        self._candidate = None
        self._candidate_selection = self._candidate_path = None
        self._active_generation = generation
        geometry = self._geometry(candidate)
        if geometry is not None:
            self._saved_geometry = geometry
        if previous is not None:
            self._retire(previous)
        if not self.closed and generation == self.generation and self.window is candidate:
            if previous_target != self._active_target:
                self.presentation_target_changed.emit(self._active_target)
            self.scene_frame_changed.emit()
            if generation == self._restart_generation:
                reason = self._restart_reason
                self._restart_reason = self._restart_generation = None
                if reason == "context_lost":
                    self._recovery_successes += 1
                elif reason == "resume":
                    self._resume_rebuilds += 1
                self.recovered.emit(generation, reason)
            if not self.closed and generation == self.generation and self.window is candidate:
                self.ready.emit(generation)

    def _isolated_failed(self, generation, candidate, code):
        active = self.window is candidate
        recover = (active and code == "context_lost" and not self.closed and not self._suspended
                   and generation == self._active_generation and self._pending_generation is None
                   and self._candidate is None and self._active_path is not None
                   and not self._automatic_attempted and self._restart is None
                   and self._restart_reason is None)
        if recover:
            self._saved_geometry = self._geometry(candidate) or self._saved_geometry
            self._automatic_attempted = True
            self._recovery_attempts += 1
            self.window = None
            self._active_generation = None
            self._queue_restart("context_lost", (candidate,))
            self._retire(candidate)
            self.scene_frame_changed.emit()
            return
        if self._candidate is candidate:
            self._candidate = None
            self._retire(candidate)
        elif self.window is candidate:
            self.window = None
            self._active_generation = None
            self._retire(candidate)
            self.scene_frame_changed.emit()
        else:
            return
        report_generation = (self.generation if active and self._candidate is None
                             and self._pending_generation is None else generation)
        self._load_failed(report_generation, code)

    def _isolated_closed(self, candidate):
        error = getattr(candidate, "resource_cleanup_error", None)
        if error:
            self.native_cleanup_errors.append(error)
        if self._candidate is candidate:
            self._candidate = None
            if not self.closed:
                self._load_failed(self.generation, "renderer_closed")
        if self.window is candidate:
            self.window = None
            self._active_generation = None
            self.scene_frame_changed.emit()
            if not self.closed:
                self.loader.cancel()
                if self._candidate is not None:
                    newer, self._candidate = self._candidate, None
                    self._retire(newer)
                self.active_closed.emit()
        if candidate in self._retired:
            self._retired.remove(candidate)
        candidate.deleteLater()

    def _retire(self, candidate):
        if self._waiting_placement is not None and self._waiting_placement[1] is candidate:
            self._waiting_placement = None
        if candidate not in self._retired:
            self._retired.append(candidate)
        try:
            candidate.close()
        except Exception:
            self.native_cleanup_errors.append("renderer_close_failed")
            if self._restart is not None and candidate in self._restart.owners:
                self._restart_failed("cleanup_failed")

    def _release_window_lease(self, window, lease):
        if getattr(window, "resource_cleanup_error", None):
            # Native close reports errors through its status field as well as
            # exceptions. Keep generated data reachable until cleanup succeeds.
            self._held_leases.append((window, lease))
        else:
            self.loader.release(lease)

    def _release_held_leases(self, window):
        retained = []
        for owner, lease in self._held_leases:
            if owner is window:
                self.loader.release(lease)
            else:
                retained.append((owner, lease))
        self._held_leases = retained

    def _ready(self, generation, window):
        if not self.closed and generation == self.generation and self.window is window:
            self.ready.emit(generation)

    def close(self):
        self.closed = True
        if self._placement is not None:
            self._placement.close()
        self._waiting_placement = None
        self._cancel_restart()
        self.loader.cancel()
        if self._isolated_mode:
            active, candidate = self.window, self._candidate
            self.window = self._candidate = None
            if active is not None:
                self.scene_frame_changed.emit()
            for value in (active, candidate):
                if value is not None:
                    self._retire(value)
            return
        if self.window is not None:
            self.window.close()
            if (getattr(self.window, "resource_cleanup_error", None)
                    and self.window not in self._failed_windows):
                self._failed_windows.append(self.window)

    def shutdown(self, timeout=3.0):
        self.close()
        if self._isolated_mode:
            deadline = time.monotonic() + max(0, timeout)
            stopped = True
            for candidate in tuple(self._retired):
                stopped = candidate.shutdown(max(0, deadline - time.monotonic())) and stopped
            cleaned = self.loader.shutdown(max(0, deadline - time.monotonic()))
            placement_clean = self._placement is None or self._placement.shutdown(
                max(0, deadline - time.monotonic()))
            return stopped and cleaned and placement_clean and not self._retired and not self.native_cleanup_errors
        remaining = []
        for window in self._failed_windows:
            try:
                window.close()
            except Exception:
                remaining.append(window)
            else:
                if getattr(window, "resource_cleanup_error", None):
                    remaining.append(window)
                else:
                    self._release_held_leases(window)
                    window.deleteLater()
        self._failed_windows = remaining
        return self.loader.shutdown(timeout) and not remaining and not self._held_leases
