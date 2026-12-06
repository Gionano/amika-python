"""GUI admission of relevant visual speech with independently retained owners."""

import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QLabel

from amika.core.worker import AsyncWorker
from amika.vision.commentary import CommentaryState, CommentaryFilterService


class VisionCommentary:
    def __init__(self, window, *, worker_factory=AsyncWorker):
        self.window, self.worker_factory = window, worker_factory
        self.state = CommentaryState()
        self.checkbox = QCheckBox('Visual commentary' if window.language == 'en' else 'Komentar visual')
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.closed = self.halted = False
        self.retained_owners = []
        self._job = self._speech_ticket = self._session = None
        self._observed_session = None
        self.checkbox.toggled.connect(self._toggle)
        self._label('off')

    @property
    def enabled(self):
        return (self.checkbox.isChecked() and self.window.voice_checkbox.isChecked()
                and not getattr(self.window, '_settings_waiting', False)
                and not self.closed and not self.halted and not self.window._halted)

    @property
    def busy(self):
        return self.halted or bool(self.retained_owners) or self._job is not None or self.state.busy

    @property
    def settled(self):
        return not self.busy

    def _label(self, value):
        labels = {'off': ('Visual commentary is off.', 'Komentar visual nonaktif.'),
                  'ready': ('Waiting for a relevant visual moment.', 'Menunggu momen visual yang relevan.'),
                  'filter': ('Considering a visual moment.', 'Mempertimbangkan momen visual.'),
                  'speech': ('Amika is commenting on the selected source.', 'Amika mengomentari sumber terpilih.'),
                  'cleanup': ('Visual commentary cleanup failed. Close chat and retry.',
                              'Pembersihan komentar visual gagal. Tutup chat lalu coba lagi.')}
        self.status.setText(labels[value][0 if self.window.language == 'en' else 1])

    def _toggle(self, enabled):
        if not enabled:
            self.cancel()
        self._label('ready' if self.enabled else 'off')

    def _sync_sources(self):
        session = self.window.vision.session
        self._session = session
        if session is not None and session is not self._observed_session:
            self._observed_session = session
            session.subscribe_selection(self._source_changed)
        now = session.clock() if session is not None else time.monotonic() * 1000
        selections = session.selection_snapshot() if session is not None and session.continuous_vision else {}
        for name in ('screen', 'webcam'):
            source = session.sources[name] if session is not None else None
            active = (name in selections and selections[name]['active'] and source.active
                      and session.slots[name]['analysis_error'] is None)
            self.state.set_source(name, active, source.session_id if active else None,
                                  source.generation if source is not None else 0, now)
            if not active:
                continue
            observations = []
            for observation in (source.accepted, source.recent):
                if observation is None or observation.prompt_version != source.prompt_version:
                    continue
                timestamp = (observation.verified_at_ms if source.accepted is observation
                             and source.snapshot()['freshness'] == 'current' else observation.captured_at_ms)
                observations.append((timestamp, observation))
            for timestamp, observation in sorted(observations, key=lambda item: item[0]):
                identity = str(observation.generated_at_ms) + ':' + str(observation.captured_at_ms)
                self.state.offer(name, identity, observation.description, timestamp,
                                 source.session_id, source.generation, now)
        return now

    def _source_changed(self, source, reason):
        now = self._sync_sources()
        ticket = self._job['ticket'] if self._job is not None else self._speech_ticket
        if ticket is not None and not self._current(ticket, now):
            self.cancel()

    def _current(self, ticket, now):
        return (self.enabled and self._session is self.window.vision.session
                and self.state.current(ticket, now, activity=self.window.automation.policy._sequence))

    def _admission(self):
        window, policy = self.window, self.window.automation.policy
        player = window.speech.player
        return (self.enabled and not window._closing and window._active is None
                and not window.input.toPlainText().strip() and window.speech.settled
                and not window.voice_input.busy and not window.hearing.busy
                and not window.chat_vision.busy and window.automation._job is None
                and player.clock.identity is None and all(owner.stopped for owner in player.retired)
                and getattr(policy, 'input_owner', None) is None
                and policy.can_start_vision(window.automation.session_id, window.automation.clock(),
                                            tts_available=True, voice_ready=True))

    def _retain(self, owner):
        if not any(owner is item for item in self.retained_owners):
            self.retained_owners.append(owner)
        self.halted = self.window._halted = True
        self.cancel()
        self._label('cleanup')

    def cancel(self):
        self.state.cancel()
        if self._job is not None:
            self._job['cancellation'].cancel()
        turn = self.window._active
        if turn is not None and turn.command.operation == 'vision_commentary':
            turn.invalidated = True
            turn.mailbox.cancel()
            self.window.speech.cancel('vision_changed')
            self.window.automation.policy.cancel(self.window.automation.session_id, 'cancelled')

    def completed(self, turn, played):
        if getattr(turn, 'vision_ticket', None) is self._speech_ticket:
            self.state.finish(self._speech_ticket)
            self._speech_ticket = None
            self._label('ready' if self.enabled else 'off')

    def tick(self):
        now = self._sync_sources()
        job = self._job
        if job is not None:
            if not self._current(job['ticket'], now) or not self.enabled or self.window._closing:
                job['cancellation'].cancel()
                self.state.cancel(job['ticket'])
            service = job['service']
            for owner in service.drain_cleanup():
                self._retain(owner)
            if job['future'].done():
                result = None
                try:
                    result = job['future'].result()
                except BaseException:
                    pass
                if result is not None and result.code == 'CLEANUP':
                    for owner in result.retained_owners:
                        self._retain(owner)
                    self._retain(service)
                closed = False
                if not service.active:
                    if job.get('close_deadline') is None:
                        job['close_deadline'] = time.monotonic() + 3
                    closed = job['worker'].close(timeout=0)
                    if not closed and time.monotonic() >= job['close_deadline']:
                        self._retain(job['worker'])
                if closed:
                    if (result is not None and not job['cancellation'].is_set()
                            and self._current(job['ticket'], now) and result.state == 'completed'
                            and result.decision['action'] == 'COMMENT' and result.tts_available):
                        self.window.hearing.pause()
                        if not self.window.hearing.settled:
                            return
                    self._job = None
                    # Its own filter reservation must not look like unrelated work.
                    self.window.automation.policy.update_session(self.window.automation.session_id, busy=False)
                    if (result is not None and not job['cancellation'].is_set()
                            and self._current(job['ticket'], now) and self._admission()
                            and result.state == 'completed' and result.decision['action'] == 'COMMENT'
                            and result.tts_available
                            and self.window._start_vision_commentary(job['ticket'], result.decision,
                                                                    result.tts_available)):
                        self._speech_ticket = job['ticket']
                        self._label('speech')
                    else:
                        self.state.finish(job['ticket'])
                        self._label('cleanup' if self.halted else 'ready' if self.enabled else 'off')
        if self._speech_ticket is not None and not self._current(self._speech_ticket, now):
            self.cancel()
        if self.closed or self.halted or self._job is not None or self.state.busy or not self._admission():
            return
        for name in ('screen', 'webcam'):
            ticket = self.state.begin(name, now, self.window.automation.policy._sequence, self.window._history)
            if ticket is None:
                continue
            service = CommentaryFilterService(self.window._service.registry_factory)
            worker = None
            try:
                worker = self.worker_factory(service.evaluate, capacity=1).start()
                future = worker.submit(ticket)
            except Exception:
                if worker is not None and not worker.close(timeout=0):
                    self._retain(worker)
                else:
                    self.state.finish(ticket)
                return
            self._job = {'ticket': ticket, 'service': service, 'worker': worker,
                         'future': future, 'cancellation': service.cancellation}
            self._label('filter')
            return

    def close(self):
        self.closed = True
        self.checkbox.setEnabled(False)
        self.cancel()

    def shutdown(self, timeout=3):
        self.close()
        if self._job is not None:
            self._job['worker'].close(timeout=max(0, timeout))
        self.tick()
        return self.settled
