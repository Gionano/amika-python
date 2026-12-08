"""Explicit native hands-free listening with fenced capture/segment ownership."""

import math
import time
from uuid import uuid4

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QCheckBox, QLabel

from amika.audio.listening_worker import CaptureFrame, ListeningWorker
from amika.audio.vad import NativeVad


class HandsFree(QObject):
    def __init__(self, window, *, listening_factory=ListeningWorker, clock=time.monotonic,
                 cleanup_timeout=3):
        super().__init__(window)
        self.window, self.clock = window, clock
        self.listening_factory = listening_factory
        self.cleanup_timeout = cleanup_timeout
        self.checkbox = QCheckBox('Hands-free' if window.language == 'en' else 'Bicara otomatis')
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.checkbox.toggled.connect(self._toggle)
        self.worker = None
        self.closed = self.halted = self.failed = False
        self.retained_owners = []
        self.vad = NativeVad()
        self._epoch = 0
        self._token = self._input_token = self._activity = self._generation = None
        self._pending = self._interrupted = self._cleanup_deadline = None
        self._sequence, self._offset = 1, 0
        self._tail_until = 0
        self._device_was_busy = False
        self._stopping = False
        policy = window.automation.policy
        if not hasattr(policy, 'listening_clients'):
            policy.listening_clients = {}
        policy.listening_clients[window.automation.session_id] = False
        self._label('off')

    @property
    def enabled(self):
        return (self.checkbox.isChecked() and self.window.voice_input.checkbox.isChecked()
            and not getattr(self.window, 'microphone_muted', False)
            and not getattr(self.window, '_settings_waiting', False)
            and not self.closed and not self.halted and not self.failed and not self.window._halted)

    @property
    def listening(self):
        return self.worker is not None and not self._stopping

    @property
    def busy(self):
        return self._input_token is not None or self.halted or bool(self.retained_owners)

    @property
    def settled(self):
        return self.worker is None and not self.busy

    @property
    def worker_closed(self):
        return self.worker is None

    def _label(self, state):
        labels = {
            'off': ('Hands-free is off.', 'Bicara otomatis nonaktif.'),
            'waiting': ('Hands-free is waiting.', 'Bicara otomatis sedang menunggu.'),
            'listening': ('Listening for speech.', 'Mendengarkan ucapan.'),
            'recording': ('Recording speech.', 'Merekam ucapan.'),
            'finishing': ('Finishing speech capture.', 'Menyelesaikan rekaman ucapan.'),
            'failed': ('Hands-free failed. Switch it off and on to retry.', 'Bicara otomatis gagal. Nonaktifkan lalu aktifkan untuk mencoba lagi.'),
            'cleanup': ('Microphone cleanup failed. Close chat and retry.', 'Pembersihan mikrofon gagal. Tutup chat lalu coba lagi.'),
        }
        self.status.setText(labels[state][0 if self.window.language == 'en' else 1])

    def _toggle(self, enabled):
        self.failed = False
        self._selection(select=enabled)
        if enabled:
            self.window.automation.user_activity(active=bool(self.window.input.toPlainText().strip()))
        self.pause()
        self._label('waiting' if enabled else 'off')

    def _selection(self, *, select=False, remove=False):
        policy, name = self.window.automation.policy, self.window.automation.session_id
        clients = policy.listening_clients
        clients.pop(name, None)
        if not remove:
            clients[name] = self.enabled
        if select and self.enabled:
            policy.listening_selection = name
        elif getattr(policy, 'listening_selection', None) == name and not clients.get(name, False):
            policy.listening_selection = next((other for other, enabled in reversed(tuple(clients.items()))
                if enabled and other in policy.sessions), None)

    def microphone_changed(self, enabled):
        self._selection(select=enabled)
        if not enabled:
            self.pause()

    def _device_busy(self):
        player = self.window.speech.player
        return player.clock.identity is not None or any(not owner.stopped for owner in player.retired)

    def _mode(self):
        window, policy = self.window, self.window.automation.policy
        if (not self.enabled or window._closing or window.input.toPlainText().strip()
                or window.voice_input.busy
                or hasattr(window, 'chat_vision') and window.chat_vision.busy
                or getattr(policy, 'listening_selection', None) != window.automation.session_id):
            return 'blocked'
        turn = window._active
        if self._input_token is not None and self._interrupted is not None:
            if turn is None or turn.command.command_id == self._interrupted:
                return 'idle'
        if self._device_busy():
            identity = window.speech.player.clock.identity
            attempt = getattr(turn, 'proactive_attempt', None)
            if (turn is not None and turn.command.operation in ('proactive_chat', 'vision_commentary')
                    and identity is not None and identity.turn_id == turn.command.command_id
                    and window.speech.owns_turn(turn.command.command_id)
                    and window.voice_checkbox.isChecked() and not turn.mailbox.is_set()
                    and not turn.mailbox.voice_muted and not getattr(turn, 'invalidated', False)
                    and attempt is not None and attempt.session_id == window.automation.session_id
                    and policy.current(attempt)):
                return 'proactive'
            return 'blocked'
        if (turn is not None or not window.speech.settled or self.clock() < self._tail_until
                or any(state.busy for name, state in policy.sessions.items()
                    if name != window.automation.session_id)):
            return 'blocked'
        return 'idle'

    def _start(self):
        policy = self.window.automation.policy
        if (self.worker is not None or getattr(policy, 'listening_owner', None) is not None
                or getattr(policy, 'input_owner', None) is not None or self._mode() == 'blocked'):
            return
        self._epoch += 1
        self._token = uuid4().hex
        policy.listening_owner = (self.window.automation.session_id, self._token)
        self._sequence, self._offset = 1, 0
        self._pending = self._interrupted = self._cleanup_deadline = None
        self._stopping = False
        self.vad.reset()
        try:
            self.worker = self.listening_factory(session_id=self._token, generation=self._epoch, seconds=30)
            self._label('listening')
        except Exception:
            policy.listening_owner = None
            self._token = None
            self.failed = True
            self._selection()
            self._label('failed')

    def _release_input(self):
        policy = self.window.automation.policy
        if self._input_token is not None:
            if getattr(policy, 'input_owner', None) == (self.window.automation.session_id, self._input_token):
                policy.input_owner = None
            active = bool(self.window.input.toPlainText().strip())
            if policy._sequence == self._activity and not self.closed:
                self.window.automation.user_activity(active=active)
            else:
                session = policy.sessions.get(self.window.automation.session_id)
                if session is not None:
                    session.user_active = active
        self._input_token = self._activity = self._generation = None
        self._pending = self._interrupted = None
        self.window._buttons()

    def pause(self):
        self._pending = None
        self.vad.reset()
        if self.worker is not None and not self._stopping:
            self._stopping = True
            self._cleanup_deadline = self.clock() + self.cleanup_timeout
            try:
                self.worker.cancel()
            except Exception:
                self._retain()
        elif self.worker is None:
            self._release_input()

    def _retain(self):
        if self.worker is not None and not any(self.worker is item for item in self.retained_owners):
            self.retained_owners.append(self.worker)
        self.halted = self.window._halted = True
        self._selection()
        self._label('cleanup')
        self.window.status.setText(self.window.labels['cleanup'])
        self.window._buttons()

    def _events(self, events):
        policy = self.window.automation.policy
        for event in events:
            if event.kind in ('start', 'interrupt') and self._input_token is None:
                if getattr(policy, 'input_owner', None) is not None:
                    self.pause()
                    return
                self.window.automation.user_activity(active=True)
                self._input_token = uuid4().hex
                self._activity, self._generation = policy._sequence, self.window._generation + 1
                policy.input_owner = (self.window.automation.session_id, self._input_token)
                if event.kind == 'interrupt':
                    identity = self.window.speech.player.clock.identity
                    self._interrupted = identity.turn_id if identity is not None else (
                        self.window.active_turn if self.window._active is not None else None)
                    self.window.speech.cancel('voice_interruption')
                self._label('recording')
                self.window._buttons()
            elif event.kind == 'segment':
                self._pending = event.pcm
                self._stopping = True
                self._cleanup_deadline = self.clock() + self.cleanup_timeout
                self._label('finishing')
                if self.worker is not None:
                    self.worker.finish()
            elif event.kind == 'cancel':
                self.pause()

    def _frames(self):
        for frame in self.worker.drain():
            if self._stopping:
                break
            now = self.clock() * 1000
            if (type(frame) is not CaptureFrame or frame.session_id != self._token
                    or frame.generation != self._epoch or type(frame.sequence) is not int
                    or frame.sequence != self._sequence or type(frame.offset) is not int
                    or frame.offset != self._offset or type(frame.pcm) is not bytes
                    or not 0 < len(frame.pcm) <= 4096 or len(frame.pcm) % 2
                    or type(frame.echo_cancelled) is not bool or type(frame.nowms) not in (int, float)
                    or not math.isfinite(frame.nowms) or not 0 <= now - frame.nowms <= 100):
                self.pause()
                break
            self._sequence += 1
            self._offset += len(frame.pcm) // 2
            self._events(self.vad.feed(frame.pcm, frame.nowms, mode=self._mode(),
                muted=not self.enabled, echo_cancelled=frame.echo_cancelled))

    def _retire(self, result):
        worker, policy = self.worker, self.window.automation.policy
        if not worker.stopped or not worker.close(timeout=0):
            if self._cleanup_deadline is None:
                self._cleanup_deadline = self.clock() + self.cleanup_timeout
            elif self.clock() >= self._cleanup_deadline:
                self._retain()
            return
        clean = type(result) is tuple and result == (True, 'capture_complete')
        if clean and not self._stopping and self._input_token is not None:
            self._events(self.vad.finish())
        if getattr(policy, 'listening_owner', None) == (self.window.automation.session_id, self._token):
            policy.listening_owner = None
        self.worker = None
        self._token = None
        self.vad.reset()
        if (clean and self._pending is not None and self._activity == policy._sequence
                and self.enabled and not self.window._closing):
            pcm, identity, activity, generation = self._pending, self._input_token, self._activity, self._generation
            self._pending = None
            accepted = self.window.voice_input.accept_segment(pcm, identity=identity,
                activity=activity, generation=generation)
            if accepted:
                self._input_token = self._activity = self._generation = None
                self._interrupted = None
                return
        if result not in ((True, 'capture_complete'), (False, 'capture_cancelled')):
            self.failed = True
            self._selection()
            self._label('failed')
        self._release_input()

    def tick(self):
        busy = self._device_busy()
        if self._device_was_busy and not busy:
            self._tail_until = self.clock() + .15
        self._device_was_busy = busy
        policy = self.window.automation.policy
        if self.worker is not None and not self.halted:
            if (self._mode() == 'blocked' or self._input_token is not None and policy._sequence != self._activity
                    or getattr(policy, 'input_owner', None) is not None and self._input_token is None):
                self.pause()
            try:
                self._frames()
                result = self.worker.result
                if result == (False, 'capture_cleanup_failed'):
                    self._retain()
                elif result is not None or self.worker.stopped:
                    self._retire(result)
                elif self._stopping and self.clock() >= self._cleanup_deadline:
                    self._retain()
            except Exception:
                self._retain()
        if self.worker is None and self.enabled and not self.window._closing:
            self._start()
        if not self.enabled and not self.busy and self.worker is None:
            self._label('failed' if self.failed else 'off')

    def close(self):
        self.closed = True
        self._selection(remove=True)
        self.pause()
        self.checkbox.setEnabled(False)

    def shutdown(self, timeout=3):
        self.close()
        if self.worker is not None:
            try:
                if not self.worker.close(timeout=max(0, timeout)):
                    self._retain()
            except Exception:
                self._retain()
        self.tick()
        return self.settled and not self.halted
