"""Qt supervision of private reflection and unsolicited native voice turns."""

import time
from uuid import uuid4

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QCheckBox, QLabel

from amika.conversation.automation import Cancellation, ReflectionService
from amika.conversation.proactive import ProactiveConversation
from amika.core.messages import Command
from amika.core.worker import AsyncWorker, WorkerBusy
from amika.vision.context_lease import capture_context, context_current


class ConversationAutomation(QObject):
    def __init__(self, window, registry_factory, *, policy=None, clock=time.monotonic,
                 worker_factory=AsyncWorker):
        super().__init__(window)
        self.window, self.clock = window, clock
        self.policy = policy if policy is not None else ProactiveConversation()
        self.session_id = uuid4().hex
        self.policy.register(self.session_id, clock(), audio_ready=False)
        self.policy.client_enabled[self.session_id] = False
        self._registered = True
        self.checkbox = QCheckBox('Automatic conversation' if window.language == 'en' else 'Percakapan otomatis')
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.service = ReflectionService(registry_factory)
        self.worker = worker_factory(self.service.handle, capacity=1).start()
        self.closed = self.worker_closed = self.halted = False
        self.retained_owners = []
        self.available = {'reflection': False, 'llm': False, 'tts': False}
        self._job = None
        self._sequence = 0
        self._ready = False
        self._next_discovery = 0
        self._guidance_vision = {}
        self._vision_session = None
        self.checkbox.toggled.connect(self._toggle)
        self.status.setText('Automatic conversation is off.' if window.language == 'en' else 'Percakapan otomatis nonaktif.')

    @property
    def enabled(self):
        return (self.checkbox.isChecked() and not self.closed and not self.halted
                and not getattr(self.window, '_settings_waiting', False))

    def _toggle(self, enabled):
        if not self.closed:
            self.policy.client_enabled[self.session_id] = enabled
            self.policy.set_enabled(any(self.policy.client_enabled.values()), self.clock())
            self._next_discovery = 0
            if not enabled:
                self.cancel()

    def cancel(self):
        if self._job is not None:
            self._job['cancellation'].cancel()
        turn = self.window._active
        if turn is not None and turn.command.operation == 'proactive_chat':
            turn.mailbox.cancel()
            self.window.speech.cancel('user_activity')

    def user_activity(self, *, active=False):
        if self.closed:
            return
        self.policy.user_activity(self.session_id, self.clock(), active=active)
        self.cancel()
        if hasattr(self.window, 'vision_commentary'):
            self.window.vision_commentary.cancel()

    def guidance(self):
        for field, lease in tuple(self._guidance_vision.items()):
            if not context_current(lease):
                self.policy.clear_guidance(self.session_id, fields=(field,))
                del self._guidance_vision[field]
        return self.policy.guidance(self.session_id)

    def guidance_deadline(self, guidance):
        deadlines = [lease.deadline for field, lease in self._guidance_vision.items() if guidance.get(field)]
        return min(deadlines) if deadlines else None

    def guidance_used(self, turn):
        if turn.mailbox.guidance_consumed and not getattr(turn, 'guidance_applied', False):
            if dict(turn.command.payload.get('guidance', {})) == dict(self.guidance()):
                self.policy.guidance(self.session_id, consume=True)
                self._guidance_vision.pop('hint', None)
            turn.guidance_applied = True

    def turn_started(self, turn, attempt=None):
        turn.activity_sequence = self.policy.sessions[self.session_id].sequence
        turn.proactive_attempt = attempt
        guide = turn.command.payload.get('guidance', {})
        turn.guidance_visual_leases = tuple(lease for field, lease in self._guidance_vision.items()
                                            if guide.get(field))
        if attempt is not None:
            self.policy.attach_speech(attempt, turn.command.command_id, turn.command.command_id + ':speech')

    def _observe_vision(self):
        session = self.window.vision.session
        if session is not None and session is not self._vision_session:
            self._vision_session = session
            session.subscribe_selection(self._vision_changed)

    def _vision_changed(self, source, reason):
        self.validate_vision_context()

    def validate_vision_context(self):
        """Retire visual jobs and pending guidance before another worker can run."""
        self.guidance()
        job = self._job
        if job is not None and not context_current(job.get('vision_lease')):
            job['cancellation'].cancel()
            if job['attempt'] is not None:
                self.policy.fail(job['attempt'], 'cancelled')
        turn = self.window._active
        self.window._retire_visual_guidance(turn)
        if turn is not None and not context_current(getattr(turn, 'reflection_vision_lease', None)):
            turn.invalidated = True
            turn.mailbox.cancel()
            self.window.speech.cancel('vision_changed')
            self.policy.cancel(self.session_id, 'cancelled')

    def completed(self, turn, final):
        self.guidance_used(turn)
        summary = next((value for value in reversed(turn.metadata) if value['type'] == 'speech_done'), None)
        played = (final.state == 'completed' and not turn.mailbox.is_set()
            and not getattr(turn, 'invalidated', False) and summary is not None
            and summary.get('played') is True and bool(turn.mailbox.playback_evidence)
            and summary.get('playedSegments') == len(turn.mailbox.playback_evidence))
        origin = ('vision' if turn.command.operation == 'vision_commentary' else
                  'proactive' if turn.command.operation == 'proactive_chat' else 'conversation')
        speech_id = turn.command.command_id + ':speech'
        accepted = self.policy.playback_completed(self.session_id, self.clock(), turn_id=turn.command.command_id,
            speech_id=speech_id, origin=origin, played=played,
            has_audio=bool(turn.mailbox.playback_evidence), sequence=getattr(turn, 'activity_sequence', None))
        attempt = getattr(turn, 'proactive_attempt', None)
        if attempt is not None:
            self.policy.finish_generation(attempt, ok=final.state == 'completed')
        if turn.command.operation == 'vision_commentary':
            self.window.vision_commentary.completed(turn, played)
            return
        request = next((value.get('reflectionRequest') for value in reversed(turn.metadata)
            if value['type'] == 'conversation_done'), None)
        if accepted and played and request:
            self.policy.request_reflection(self.session_id, request, turn.command.command_id, speech_id)

    def _submit(self, operation, payload, attempt=None, vision_lease=None):
        self._sequence += 1
        command = Command(operation, uuid4().hex, self._sequence, payload)
        cancellation = Cancellation()
        self.service.cancellation = cancellation
        try:
            future = self.worker.submit(command)
        except (RuntimeError, WorkerBusy):
            return False
        self._job = {'command': command, 'cancellation': cancellation, 'future': future,
                     'attempt': attempt, 'vision_lease': vision_lease}
        return True

    def tick(self):
        self._ingest_cleanup()
        self._observe_vision()
        self.guidance()
        if self.closed:
            if not self.worker_closed:
                self.worker_closed = self.worker.close(timeout=0)
            self._ingest_cleanup()
            if (self.worker_closed and self.window._worker_closed and self.window.speech.settled
                    and self.window.voice_input.settled and self.window.voice_input.worker_closed
                    and self.window.hearing.settled and self.window.vision.settled
                    and self.window.chat_vision.settled
                    and self.window.vision_commentary.settled
                    and self.window.memory.settled
                    and not self.halted and not self.window._failed_mailboxes):
                self._unregister()
            return
        now = self.clock()
        turn = self.window._active
        if (turn is not None and turn.command.operation == 'proactive_chat'
                and not self.policy.current(getattr(turn, 'proactive_attempt', None))):
            self.cancel()
        ready = self.enabled and self.window.voice_checkbox.isChecked() and not self.window._halted
        if ready != self._ready:
            self._ready = ready
            self.policy.set_ready(self.session_id, ready, now)
            self._next_discovery = 0
            if not ready:
                self.cancel()
        player = self.window.speech.player
        device_busy = player.clock.identity is not None or any(not worker.stopped
            for worker in getattr(player, 'retired', ()))
        self.policy.update_session(self.session_id, busy=self.window._active is not None
            or not self.window.speech.settled or self.halted or device_busy
            or self.window.voice_input.busy or self.window.hearing.busy or self.window.chat_vision.busy
            or self.window.vision_commentary.busy or getattr(self.window, '_settings_waiting', False),
            available=self.available)
        if self._job is not None:
            job = self._job
            attempt = job['attempt']
            if ((attempt is not None and not self.policy.current(attempt))
                    or not context_current(job.get('vision_lease'))):
                job['cancellation'].cancel()
                if attempt is not None:
                    self.policy.fail(attempt, 'cancelled')
            if job['future'].done():
                self._job = None
                try:
                    result = job['future'].result()
                except BaseException:
                    if attempt is not None:
                        self.policy.fail(attempt, 'provider_error')
                else:
                    if (result.command_id, result.generation) != (job['command'].command_id, job['command'].generation):
                        return
                    if result.code == 'CLEANUP':
                        self.halted = self.window._halted = True
                        self._ingest_cleanup()
                        self.policy.cancel(self.session_id, 'cleanup_failed')
                    elif not job['cancellation'].is_set() and context_current(job.get('vision_lease')):
                        self.available = dict(result.available)
                        self.policy.update_session(self.session_id,
                            busy=self.window._active is not None or not self.window.speech.settled or device_busy
                            or self.window.chat_vision.busy or self.window.vision_commentary.busy,
                            available=self.available)
                        if attempt is not None and self.policy.current(attempt):
                            if result.state == 'completed' and result.decision is not None:
                                action = self.policy.apply_decision(attempt, result.decision, now,
                                    recent_speech=[item['content'] for item in self.window._history
                                        if item['role'] == 'assistant'][-4:])
                                if action not in ('WAIT', 'CANCELLED') and result.decision.get('action') in ('GUIDE', 'SPEAK'):
                                    for field in ('hint', 'plan'):
                                        if (field in result.decision and result.decision[field] is not None
                                                and (field != 'hint' or result.decision[field])):
                                            lease = job.get('vision_lease')
                                            if lease is not None:
                                                self._guidance_vision[field] = lease
                                            else:
                                                self._guidance_vision.pop(field, None)
                                if action == 'SPEAK' and not self.window._start_proactive(
                                        attempt, result.decision, job.get('vision_lease')):
                                    self.policy.fail(attempt, 'speech_failed')
                            elif result.state == 'unavailable':
                                self.policy.apply_decision(attempt, {'action': 'SKIP'}, now)
                            else:
                                self.policy.fail(attempt, 'decision_timeout' if result.code == 'TIMEOUT' else 'invalid_decision')
        if self._job is None and ready and not self.halted:
            if not all(self.available.values()) and now >= self._next_discovery:
                self._next_discovery = now + 1
                self._submit('reflection_readiness', {})
            elif self.policy.latest_session == self.session_id:
                attempt = self.policy.begin(now)
                if attempt is not None:
                    lease = capture_context(self.window.vision.session)
                    payload = {'reason': attempt.reason, 'request': attempt.request,
                        'history': self.window._history, 'vision': lease.context if lease else '',
                        'topics': self.policy.topics(self.session_id),
                        'guidance': self.guidance(), 'quietSeconds': attempt.quiet_seconds}
                    if lease is not None:
                        payload['visionDeadline'] = lease.deadline
                    if not self._submit('reflection', payload, attempt, lease):
                        self.policy.fail(attempt, 'provider_error')
        value = self.policy.status(self.session_id, now)
        status = value['status']
        labels = {'disabled': 'Automatic conversation is off.', 'unarmed': 'Enable Voice for automatic conversation.',
            'blocked': 'Automatic conversation is waiting for configured services or current work.',
            'waiting': 'Automatic conversation is waiting quietly.', 'paused': 'Automatic conversation is leaving space for you.',
            'deciding': 'Amika is considering a follow-up.', 'generating': 'Amika is preparing a follow-up.',
            'speaking': 'Amika is speaking.', 'guided': 'Private conversation guidance is ready.',
            'skipped': 'Amika is leaving space for you.', 'failed': 'Automatic conversation paused; interact to retry.'}
        self.status.setText(labels.get(status, labels['failed']) if self.window.language == 'en' else
            {'disabled': 'Percakapan otomatis nonaktif.', 'unarmed': 'Aktifkan Suara untuk percakapan otomatis.',
                'deciding': 'Amika sedang mempertimbangkan kelanjutan.', 'speaking': 'Amika sedang berbicara.'}
            .get(status, 'Amika sedang menunggu dengan tenang.'))

    def close(self):
        if not self.closed:
            self.cancel()
            self.policy.client_enabled.pop(self.session_id, None)
            self.policy.set_enabled(any(self.policy.client_enabled.values()), self.clock())
            self.policy.set_ready(self.session_id, False, self.clock())
            self.policy.update_session(self.session_id, busy=True, available=self.available)
            self.closed = True

    def _unregister(self):
        if self._registered:
            self.policy.unregister(self.session_id)
            self._registered = False

    def _ingest_cleanup(self):
        if self.service.cleanup_failed:
            self.halted = self.window._halted = True
            self.window.status.setText(self.window.labels['cleanup'])
            self.window._buttons()
            for owner in self.service.retained_owners:
                if not any(owner is previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)

    def shutdown(self, timeout=3):
        self.close()
        self.worker_closed = self.worker.close(timeout=max(0, timeout))
        self._ingest_cleanup()
        if self._job is not None and self._job['future'].done():
            try:
                result = self._job['future'].result()
                if result.code == 'CLEANUP':
                    for owner in result.retained_owners:
                        if not any(owner is previous for previous in self.retained_owners):
                            self.retained_owners.append(owner)
            except BaseException:
                pass
            self._job = None
        if (self.worker_closed and self.window._worker_closed and self.window.speech.settled
                and self.window.voice_input.settled and self.window.voice_input.worker_closed
                and self.window.hearing.settled
                and self.window.vision.settled and self.window.chat_vision.settled
                and self.window.vision_commentary.settled
                and self.window.memory.settled
                and not self.halted and not self.window._failed_mailboxes):
            self._unregister()
        return self.worker_closed and not self.halted and not self.retained_owners
