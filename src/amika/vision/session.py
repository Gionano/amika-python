"""GUI-polled vision ownership; capture and provider work remain off Qt slots."""

from dataclasses import dataclass, field
import time
import weakref
from uuid import uuid4

from PySide6.QtCore import QObject, QTimer

from amika.settings.schema import validate_vision, vision_options
from .contracts import MAX_JPEG_WIDTH

from amika.conversation.automation import Cancellation
from amika.core.worker import AsyncWorker
from .capture_worker import FAILURE_CODES, NativeCaptureWorker
from .continuous_vision_source import ContinuousVisionSource
from .vision_capture import DescriptionResult, VisionDescriptionService
from .vision_monitor_presence import VisionMonitorPresence


@dataclass(frozen=True)
class InspectionResult:
    source: str
    request_id: str
    state: str
    description: str = field(default='', repr=False)
    code: str | None = None
    captured_at_ms: float | None = None


class VisionSession(QObject):
    """Chat-owned capture sources and optional automatic scene analysis."""

    def __init__(self, registry_factory, *, capture_factory=NativeCaptureWorker,
                 service_factory=VisionDescriptionService, worker_factory=AsyncWorker,
                 clock=lambda: time.monotonic() * 1000, cleanup_timeout_ms=3000):
        super().__init__()
        self.registry_factory = registry_factory
        self.capture_factory, self.service_factory = capture_factory, service_factory
        self.worker_factory, self.clock = worker_factory, clock
        self.cleanup_timeout_ms = cleanup_timeout_ms
        self.closed = self.halted = False
        self.continuous_vision = False
        self._native_allowed_sources = frozenset(('screen', 'webcam'))
        self._native_settings_pending = False
        self.retained_owners = []
        self._selection_listeners = []
        self._completed_inspections = {}
        self._vision_options = vision_options({})
        self.sources = {name: ContinuousVisionSource(name, clock=clock)
                        for name in ('screen', 'webcam')}
        self.slots = {name: dict(selection=None, generation=0, capture=None, cancel_at=None,
                                service=None, worker=None, job=None, inspection=None,
                                result=None, mode=None, error=None, analysis_error=None,
                                worker_closing=False, selection_id=None,
                                selection_revision=0, capture_request_id=None)
                      for name in self.sources}
        self.presence = VisionMonitorPresence()
        self.timer = QTimer(self)
        self.timer.setInterval(20)
        self.timer.timeout.connect(self.tick)

    @property
    def settled(self):
        return (not self.retained_owners and all(slot['capture'] is None and slot['job'] is None
                and slot['worker'] is None for slot in self.slots.values()))

    @property
    def default_screen_region(self):
        return self._vision_options['screenRegion']

    @property
    def preferred_camera_fingerprint(self):
        return self._vision_options['cameraFingerprint']

    def update_selection_defaults(self, defaults):
        """Change monitor presets while active capture retains its explicit selection."""
        validate_vision(defaults)
        if defaults.keys() - {'screenRegion', 'cameraFingerprint'}:
            raise ValueError('Only monitor selection defaults can be updated during capture.')
        options = vision_options(defaults)
        self._vision_options.update(screenRegion=options['screenRegion'], cameraFingerprint=options['cameraFingerprint'])

    def configure(self, settings):
        """Apply saved parameters before opening the monitor or after retirement."""
        validate_vision(settings)
        options = vision_options(settings)
        if options == self._vision_options:
            return
        if not self.settled or any(slot['selection'] is not None or slot['inspection'] is not None
                                   for slot in self.slots.values()):
            raise RuntimeError('Retire vision sources before changing their settings.')
        for name, source in self.sources.items():
            source.freshness_ms = options['freshnessMs']
            source.min_inference_interval_ms = options['minInferenceIntervalMs']
            source.change_threshold = options[f'{name}ChangeThreshold']
        self._vision_options = options

    def _wake(self):
        if not self.timer.isActive():
            self.timer.start()

    def add_monitor(self, identity):
        from .contracts import valid_identity
        if (self.closed or self.halted or not valid_identity(identity)
                or len(self.presence.clients) >= 32 and identity not in self.presence.clients):
            return False
        self.presence.add(identity)
        self.presence.update(identity, True)
        return True

    def remove_monitor(self, identity):
        for name, slot in self.slots.items():
            request = slot['inspection']
            if request is not None and request['monitor_id'] == identity:
                self.cancel_inspection(name, request['id'])
        self.presence.remove(identity)

    def subscribe_selection(self, callback):
        self._selection_listeners.append(weakref.WeakMethod(callback))

    def _notify_selection(self, source, reason='selection'):
        retained = []
        for reference in self._selection_listeners:
            callback = reference()
            if callback is not None:
                retained.append(reference)
                callback(source, reason)
        self._selection_listeners = retained

    def selection_snapshot(self):
        return {name: {'active': slot['selection'] is not None and not self._native_settings_pending
                       and name in self._native_allowed_sources
                       and not self.closed and not self.halted,
                       'session_id': slot['selection_id'], 'revision': slot['selection_revision']}
                for name, slot in self.slots.items()}

    def source_is_live(self, source):
        slot = self.slots[source]
        return (not self.closed and not self.halted and not self._native_settings_pending
                and source in self._native_allowed_sources and slot['selection'] is not None
                and slot['mode'] == 'live' and slot['capture'] is not None and slot['cancel_at'] is None
                and self.sources[source].is_fresh())

    def set_continuous_vision(self, enabled):
        """Toggle automatic descriptions while keeping selected devices running."""
        if (type(enabled) is not bool or self.closed or self.halted
                or enabled and (self._native_settings_pending or not self._native_allowed_sources)):
            return False
        if enabled == self.continuous_vision:
            return True
        self.continuous_vision = enabled
        for name, slot in self.slots.items():
            slot['analysis_error'] = None
            if slot['inspection'] is None or slot['inspection']['borrowed'] is not None:
                self.sources[name].invalidate_prompt()
                if enabled:
                    self.sources[name].last_inference_at_ms = None
            job = slot['job']
            if not enabled and job is not None and job['request_id'] is None:
                job['cancel'].cancel()
        for name in self.sources:
            self._notify_selection(name, 'analysis')
        self._wake()
        return True

    def set_allowed_sources(self, sources):
        """Revoke admission before retiring capture, provider and result owners."""
        selected = frozenset(sources)
        if selected - self.sources.keys():
            raise ValueError('Invalid capture permissions.')
        previous = self._native_allowed_sources
        self._native_allowed_sources = selected
        if not selected:
            self.set_continuous_vision(False)
        for source in previous - selected:
            self._completed_inspections.pop(source, None)
            unchanged = self.slots[source]['selection'] is None
            self._retire(source)
            self.slots[source]['error'] = self.slots[source]['analysis_error'] = None
            self._select(source, None)
            if unchanged:
                self._notify_selection(source, 'permission')

    def _select(self, source, selected):
        slot = self.slots[source]
        if selected != slot['selection']:
            self._completed_inspections.pop(source, None)
            slot['selection'], slot['selection_id'] = selected, uuid4().hex if selected is not None else None
            slot['selection_revision'] += 1
            self._notify_selection(source)

    @staticmethod
    def _selection(source, selection):
        if source == 'screen':
            from amika.desktop.capture import _bounds
            return _bounds(selection)
        if source == 'webcam' and type(selection) is bytes and 1 <= len(selection) <= 4096:
            return selection
        raise ValueError('Select an explicit screen region or camera device.')

    def set_source(self, source, enabled, selection=None):
        if (self.closed or self.halted or type(source) is not str
                or source not in self.slots or type(enabled) is not bool
                or enabled and (self._native_settings_pending or source not in self._native_allowed_sources)):
            return False
        try:
            selected = self._selection(source, selection) if enabled else None
        except ValueError:
            self._retire(source)
            self._select(source, None)
            self.slots[source]['error'] = 'selection_invalid'
            return False
        slot = self.slots[source]
        if (selected == slot['selection'] and slot['error'] is None and slot['inspection'] is None
                and not (slot['result'] is not None and slot['result'].state == 'completed')):
            return True
        self._retire(source)
        self._select(source, selected)
        slot['error'] = slot['analysis_error'] = None
        self._wake()
        return True

    def inspect(self, source, selection, *, question='', monitor_id=None):
        """Explicit fresh capture; never use a cached continuous observation."""
        if (self.closed or self.halted or self._native_settings_pending
                or type(source) is not str or source not in self.slots or type(question) is not str
                or source not in self._native_allowed_sources or len(question) > 600 or '\0' in question):
            return None
        try:
            selected = self._selection(source, selection)
            question.encode('utf-8')
        except (ValueError, UnicodeError):
            return None
        if monitor_id is not None and not self.presence.clients.get(monitor_id, False):
            return None
        slot = self.slots[source]
        borrowed = None
        if (monitor_id is not None and selected == slot['selection'] and slot['mode'] == 'live'
                and slot['capture'] is not None and slot['cancel_at'] is None):
            # Consume any buffered pre-click frame before arming the new inspection.
            self._capture_tick(source)
            if self.halted or slot['capture'] is None or slot['cancel_at'] is not None:
                return None
            if slot['inspection'] is not None:
                self.cancel_inspection(source, slot['inspection']['id'])
            if slot['job'] is not None:
                slot['job']['cancel'].cancel()
            live = self.sources[source]
            borrowed = ContinuousVisionSource(source, clock=self.clock, freshness_ms=live.freshness_ms)
            borrowed.set_status(True, live.session_id, live.generation)
        else:
            self._retire(source)
        identity = uuid4().hex
        slot['inspection'] = dict(id=identity, selection=selected, question=question,
                                  monitor_id=monitor_id, captured=False, borrowed=borrowed,
                                  started_at=self.clock())
        slot['result'], slot['error'] = None, None
        self._wake()
        return identity

    def cancel_inspection(self, source, request_id=None):
        if type(source) is not str or source not in self.slots:
            return False
        slot = self.slots[source]
        if request_id is not None and not (
                slot['inspection'] is not None and slot['inspection']['id'] == request_id
                or slot['result'] is not None and slot['result'].request_id == request_id):
            return False
        request = slot['inspection']
        if request is None:
            if slot['result'] is None or slot['result'].state != 'completed':
                return False
            slot['result'] = None
            self._completed_inspections.pop(source, None)
        elif request['borrowed'] is not None:
            job = slot['job']
            if job is not None and job['request_id'] == request['id']:
                job['cancel'].cancel()
            self._finish_inspection(source, 'cancelled', code='ABORTED')
        else:
            self._retire(source)
        return True

    def owns_inspection_work(self, request_id):
        return any(slot['capture'] is not None and slot['capture_request_id'] == request_id
                   or slot['job'] is not None and slot['job']['request_id'] == request_id
                   for slot in self.slots.values())

    def inspection_result(self, source, request_id):
        """Read the exact result even after continuous capture resumes."""
        result = self.slots[source]['result']
        if result is None or result.request_id != request_id:
            result = self._completed_inspections.get(source)
        if result is not None and result.state == 'completed' and (
                self.closed or self.halted or self._native_settings_pending or source not in self._native_allowed_sources):
            return None
        return result if result is not None and result.request_id == request_id else None

    def visual_snapshot(self):
        """Bounded descriptions only; never copy images into a chat command."""
        values = []
        if self.continuous_vision and not self.closed and not self.halted and not self._native_settings_pending:
            for name, state in self.sources.items():
                if name not in self._native_allowed_sources or self.slots[name]['selection'] is None:
                    continue
                status = state.snapshot()['freshness']
                if status not in ('current', 'recent') or not state.context():
                    continue
                candidates = [item for item in (state.accepted, state.recent) if item is not None
                              and item.prompt_version == state.prompt_version]
                observation = (state.accepted if status == 'current' else
                    max((item for item in candidates if 0 <= self.clock() - item.captured_at_ms
                         <= state.freshness_ms), key=lambda item: item.generated_at_ms))
                values.append({'source': name, 'status': status, 'description': observation.description,
                    'captured_at_ms': observation.verified_at_ms if status == 'current'
                    else observation.captured_at_ms, 'selection_id': self.slots[name]['selection_id']})
        from .visual_context import normalize_visual_context
        return normalize_visual_context({'requested': False, 'sources': values}) if values else None

    def _retire(self, name):
        slot = self.slots[name]
        request = slot['inspection']
        if request is not None:
            self._finish_inspection(name, 'cancelled', code='ABORTED')
        elif slot['result'] is not None and slot['result'].state == 'completed':
            slot['result'] = None
        self.sources[name].set_status(False)
        if slot['capture'] is not None:
            try:
                slot['capture'].cancel()
            except Exception:
                owner = slot['capture']
                if not any(owner is previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)
                self.halted = True
            if slot['cancel_at'] is None:
                slot['cancel_at'] = self.clock()
        if slot['job'] is not None:
            slot['job']['cancel'].cancel()
        self._wake()

    def _retain(self, owner):
        if not any(owner is previous for previous in self.retained_owners):
            self.retained_owners.append(owner)
        self.halted = True
        for name in self.sources:
            self._retire(name)
            self.slots[name]['error'] = 'cleanup_failed'

    def _start_capture(self, name):
        slot, state = self.slots[name], self.sources[name]
        if (self.closed or self.halted or self._native_settings_pending or name not in self._native_allowed_sources
                or slot['error'] is not None or slot['capture'] is not None
                or slot['job'] is not None or state.inflight is not None):
            return
        request = slot['inspection']
        if request is not None and request['captured']:
            return
        selection = request['selection'] if request is not None else slot['selection']
        if selection is None:
            return
        slot['generation'] += 1
        session_id = uuid4().hex
        state.set_status(True, session_id, slot['generation'])
        slot['mode'] = 'explicit' if request is not None else 'live'
        if request is None:
            slot['result'] = None
        try:
            slot['capture'] = self.capture_factory(source=name, session_id=session_id,
                generation=slot['generation'], selection=selection, interval_ms=1000, clock=self.clock,
                jpeg_width=int(self._vision_options['screenMaxWidth']) if name == 'screen' else MAX_JPEG_WIDTH,
                jpeg_quality=int(self._vision_options[f'{name}JpegQuality']))
            slot['capture_request_id'] = request['id'] if request is not None else None
            slot['cancel_at'] = None
        except Exception:
            state.set_status(False)
            self._failed(name, 'capture_failed')

    def _finish_inspection(self, name, status, *, description='', code=None, captured_at=None):
        slot = self.slots[name]
        request, slot['inspection'] = slot['inspection'], None
        result = InspectionResult(name, request['id'], status, description, code, captured_at)
        slot['result'] = self._completed_inspections[name] = result
        analysis = request['borrowed'] or self.sources[name]
        analysis.set_status(False)

    def _failed(self, name, code):
        slot = self.slots[name]
        request = slot['inspection']
        failed_selection = request['selection'] if request is not None else slot['selection']
        if request is not None:
            self._finish_inspection(name, 'failed', code=code)
        self._retire(name)
        # A temporary failure on a different device need not disable the selected feed.
        slot['error'] = code if slot['selection'] in (None, failed_selection) else None
        slot['analysis_error'] = None
        if failed_selection == slot['selection']:
            self._select(name, None)

    def _analysis_failed(self, name, code):
        slot = self.slots[name]
        if slot['inspection'] is not None:
            self._finish_inspection(name, 'failed', code=code)
        slot['analysis_error'] = code
        self.sources[name].invalidate_prompt()
        self._notify_selection(name, 'analysis_error')

    def _capture_tick(self, name):
        slot, state = self.slots[name], self.sources[name]
        owner = slot['capture']
        if owner is None:
            return
        try:
            frames = owner.drain()
            if slot['cancel_at'] is None:
                if type(frames) is not tuple or len(frames) > 1:
                    self._failed(name, 'capture_invalid')
                else:
                    for frame in frames:
                        if not state.offer(frame):
                            continue
                        request = slot['inspection']
                        if slot['mode'] == 'explicit':
                            if request is not None:
                                request['captured'] = True
                            owner.cancel()
                            slot['cancel_at'] = self.clock()
                        elif (request is not None and request['borrowed'] is not None
                              and frame.captured_at_ms >= request['started_at']):
                            request['captured'] = request['borrowed'].offer(frame)
            result = owner.result
            if result == (False, 'capture_cleanup_failed'):
                self._retain(owner)
                return
            if owner.stopped and owner.close(timeout=0):
                slot['capture'], slot['cancel_at'] = None, None
                slot['capture_request_id'] = None
                request = slot['inspection']
                code = (result[1] if type(result) is tuple and len(result) == 2
                        and result[0] is False and type(result[1]) is str and result[1] in FAILURE_CODES
                        else 'capture_failed')
                if slot['mode'] == 'explicit' and request is not None and request['captured']:
                    if result not in ((False, 'capture_cancelled'), (True, 'capture_complete')):
                        self._failed(name, code)
                    elif not state.is_fresh():
                        self._failed(name, 'capture_expired')
                elif state.active:
                    self._failed(name, code)
            elif slot['cancel_at'] is not None and self.clock() - slot['cancel_at'] >= self.cleanup_timeout_ms:
                self._retain(owner)
        except Exception:
            self._retain(owner)

    def _service_tick(self, name):
        slot = self.slots[name]
        service, job = slot['service'], slot['job']
        if service is not None and service.cleanup_failed:
            for owner in service.retained_owners:
                self._retain(owner)
        if job is None or not job['future'].done() or service.active or self.halted:
            return
        try:
            result = job['future'].result()
        except BaseException:
            result = None
        slot['job'] = None
        state = job['state']
        if job['cancel'].is_set() or not state.active:
            state.finish(job['frame'])
            return
        request = slot['inspection']
        explicit = job['request_id'] is not None
        if explicit and (request is None or request['id'] != job['request_id']):
            state.finish(job['frame'])
            return
        current = (type(result) is DescriptionResult and result.source == name
            and result.session_id == job['frame'].session_id
            and result.generation == job['frame'].generation
            and result.sequence == job['frame'].sequence)
        if current and result.state == 'completed':
            accepted = state.complete(job['frame'], result.description)
            if accepted:
                slot['analysis_error'] = None
            if explicit:
                self._finish_inspection(name, 'completed' if accepted else 'failed',
                    description=result.description if accepted else '',
                    code=None if accepted else 'capture_expired',
                    captured_at=job['frame'].captured_at_ms if accepted else None)
        else:
            self._analysis_failed(name, result.code if current and result.code else 'provider_failed')
        state.finish(job['frame'])

    def _submit(self, name):
        slot, state = self.slots[name], self.sources[name]
        if (self.closed or self.halted or self._native_settings_pending
                or name not in self._native_allowed_sources or slot['job'] is not None
                or slot['worker_closing']):
            return
        request = slot['inspection']
        if request is not None:
            if not request['captured'] or request['borrowed'] is None and slot['capture'] is not None:
                return
            state = request['borrowed'] or state
            if not state.is_fresh():
                self._finish_inspection(name, 'failed', code='capture_expired')
                return
        elif not self.continuous_vision or slot['selection'] is None or slot['analysis_error'] is not None:
            return
        frame = state.take_pending()
        if frame is None:
            return
        try:
            if slot['service'] is None:
                slot['service'] = self.service_factory(self.registry_factory)
            service = slot['service']
            if slot['worker'] is None:
                async def describe(item):
                    return await service.describe(item[0], question=item[1])
                slot['worker'] = self.worker_factory(describe, capacity=1).start()
            cancel = Cancellation()
            service.cancellation = cancel
            future = slot['worker'].submit((frame, request['question'] if request is not None else ''))
            slot['job'] = dict(frame=frame, future=future, cancel=cancel, state=state,
                               request_id=request['id'] if request is not None else None)
        except Exception:
            state.finish(frame)
            self._analysis_failed(name, 'provider_failed')

    def tick(self):
        for name, slot in self.slots.items():
            self._capture_tick(name)
            self._service_tick(name)
            if not self.halted:
                self._start_capture(name)
                self._submit(name)
            needs_worker = slot['inspection'] is not None or (
                self.continuous_vision and slot['selection'] is not None and slot['analysis_error'] is None)
            if (slot['worker'] is not None and slot['job'] is None and not slot['service'].active
                    and (self.closed or self.halted or not needs_worker or slot['worker_closing'])):
                slot['worker_closing'] = True
                if slot['worker'].close(timeout=0):
                    slot['worker'] = None
                    slot['worker_closing'] = False
        if self.settled and (self.closed or not any(slot['selection'] is not None or slot['inspection'] is not None
                                                    for slot in self.slots.values())):
            self.timer.stop()

    def context(self):
        if not self.continuous_vision or self.closed or self.halted or self._native_settings_pending:
            return ''
        return '\n'.join(value for name, state in self.sources.items()
                         if name in self._native_allowed_sources and self.slots[name]['selection'] is not None
                         and (value := state.context()))

    def close(self):
        if not self.closed:
            self.closed = True
            self.continuous_vision = False
            for name in self.sources:
                self._retire(name)
                if self.slots[name]['selection'] is not None:
                    self._select(name, None)
                else:
                    self._notify_selection(name)
                self.slots[name]['result'] = None
            self._completed_inspections.clear()
        self._wake()

    def shutdown(self, timeout=3):
        self.close()
        deadline = time.monotonic() + max(0, timeout)
        for slot in self.slots.values():
            if slot['capture'] is not None:
                slot['capture'].close(timeout=max(0, deadline - time.monotonic()))
            if slot['worker'] is not None:
                slot['worker'].close(timeout=max(0, deadline - time.monotonic()))
        self.tick()
        return self.settled and not self.halted
