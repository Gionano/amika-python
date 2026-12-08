"""Qt-owned explicit PTT control with independent capture and STT owners."""

import time
from uuid import uuid4

from PySide6.QtCore import QObject, Qt
from PySide6.QtWidgets import QCheckBox, QLabel, QPushButton

from amika.audio.capture_worker import CaptureWorker
from amika.conversation.automation import Cancellation
from amika.conversation.voice_input import MAX_PCM_BYTES, MIN_PCM_BYTES, SpeechInputService, TranscriptResult
from amika.core.messages import Command
from amika.core.worker import AsyncWorker


class VoiceInput(QObject):
    def __init__(self, window, registry_factory, *, capture_factory=CaptureWorker,
                 worker_factory=AsyncWorker, clock=time.monotonic, cleanup_timeout=3):
        super().__init__(window)
        self.window, self.clock = window, clock
        self.capture_factory, self.worker_factory = capture_factory, worker_factory
        self.cleanup_timeout = cleanup_timeout
        self.service = SpeechInputService(registry_factory)
        self.worker = None
        self.worker_closed = True
        self.closed = self.halted = False
        self.retained_owners = []
        self._job = None
        english = window.language == 'en'
        self.checkbox = QCheckBox('Microphone' if english else 'Mikrofon')
        self.button = QPushButton('Hold to talk' if english else 'Tahan untuk bicara')
        self.status = QLabel('Microphone is off.' if english else 'Mikrofon nonaktif.')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        self.checkbox.toggled.connect(self._toggle)
        self.button.pressed.connect(self.start)
        self.button.released.connect(self.finish)
        self._buttons()

    @property
    def busy(self):
        return self._job is not None or self.halted or bool(self.retained_owners)

    @property
    def settled(self):
        return not self.busy

    @property
    def enabled(self):
        return self.checkbox.isChecked() and not getattr(self.window, 'microphone_muted', False)

    def _label(self, state):
        labels = {
            'off': ('Microphone is off.', 'Mikrofon nonaktif.'),
            'muted': ('Microphone muted.', 'Mikrofon dibisukan.'),
            'ready': ('Hold to talk; release to send.', 'Tahan untuk bicara; lepaskan untuk mengirim.'),
            'waiting': ('Waiting for the previous reply to stop.', 'Menunggu balasan sebelumnya berhenti.'),
            'capture': ('Listening. Release to send.', 'Mendengarkan. Lepaskan untuk mengirim.'),
            'finishing': ('Finishing microphone capture.', 'Menyelesaikan rekaman mikrofon.'),
            'stt': ('Transcribing speech.', 'Mentranskripsikan ucapan.'),
            'cancelled': ('Voice input cancelled.', 'Masukan suara dibatalkan.'),
            'noise': ('No speech was admitted. Hold to talk again.', 'Tidak ada ucapan diterima. Tahan untuk bicara lagi.'),
            'unavailable': ('Speech recognition is not configured.', 'Pengenalan suara belum diatur.'),
            'failed': ('Voice input failed. Check microphone and speech settings.', 'Masukan suara gagal. Periksa mikrofon dan pengaturan ucapan.'),
            'cleanup': ('Voice input cleanup failed. Close chat and retry.', 'Pembersihan masukan suara gagal. Tutup chat lalu coba lagi.'),
        }
        if state in ('off', 'ready', 'cancelled') and getattr(self.window, 'microphone_muted', False):
            state = 'muted'
        self.status.setText(labels[state][0 if self.window.language == 'en' else 1])

    def _buttons(self):
        self.button.setEnabled(self.enabled and not self.closed and not self.halted
            and (not hasattr(self.window, 'chat_vision') or not self.window.chat_vision.busy)
            and not self.window._halted and (self.window._active is None
                or self.window._active.command.operation in ('proactive_chat', 'vision_commentary') or self._job is not None)
            and (self._job is None or not self._job['released'] and not self._job['cancelled']))
        self.checkbox.setEnabled(not self.closed and not self.halted)

    def _toggle(self, enabled):
        if hasattr(self.window, 'hearing'):
            self.window.hearing.microphone_changed(enabled)
        if not enabled:
            self.cancel()
            if hasattr(self.window, 'hearing'):
                self.window.hearing.pause()
        if not self.busy:
            self._label('ready' if enabled else 'off')
        self._buttons()

    def start(self):
        window = self.window
        policy = window.automation.policy
        if (not self.enabled or self.closed or self.busy or window._closing
                or getattr(window, '_settings_waiting', False)
                or hasattr(window, 'chat_vision') and window.chat_vision.busy
                or window._halted or window.input.toPlainText().strip()
                or getattr(policy, 'input_owner', None) is not None):
            return False
        if window._active is not None and window._active.command.operation not in ('proactive_chat', 'vision_commentary'):
            return False
        if any(state.busy for name, state in policy.sessions.items() if name != window.automation.session_id):
            return False
        if hasattr(window, 'hearing'):
            window.hearing.pause()
        window.automation.user_activity(active=True)
        identity = uuid4().hex
        policy.input_owner = (window.automation.session_id, identity)
        self._job = {'id': identity, 'generation': window._generation + 1,
            'activity': policy._sequence, 'stage': 'waiting', 'released': False,
            'cancelled': False, 'capture': None, 'future': None,
            'cancellation': Cancellation(), 'cleanup_deadline': None}
        self._label('waiting')
        window._buttons()
        self._advance_capture()
        self._buttons()
        window.automation.tick()
        return True

    def _advance_capture(self):
        job, window = self._job, self.window
        if job is None or job['stage'] != 'waiting' or job['cancelled'] or not self.enabled:
            return
        player = window.speech.player
        if (window._active is not None or not window.speech.settled or window.automation._job is not None
                or getattr(window, '_settings_waiting', False)
                or hasattr(window, 'chat_vision') and window.chat_vision.busy
                or hasattr(window, 'vision_commentary') and window.vision_commentary.busy
                or hasattr(window, 'hearing') and not window.hearing.settled
                or getattr(window.automation.policy, 'listening_owner', None) is not None
                or any(state.busy for name, state in window.automation.policy.sessions.items()
                    if name != window.automation.session_id)
                or player.clock.identity is not None or any(not owner.stopped for owner in player.retired)):
            return
        try:
            if job.get('pcm') is not None:
                pcm = job.pop('pcm')
                self._transcribe(job, pcm)
                return
            job['capture'] = self.capture_factory(30, push_to_talk=True)
            job['stage'] = 'capture'
            self._label('capture')
            if job['released']:
                job['capture'].finish()
                self._label('finishing')
        except Exception:
            self._complete('failed')

    def accept_segment(self, pcm, *, identity, activity, generation):
        policy = self.window.automation.policy
        if (self.busy or not self.enabled or self.closed or self.window._closing
                or getattr(self.window, '_settings_waiting', False)
                or self.window._halted or self.window.input.toPlainText().strip()
                or type(identity) is not str or not identity or type(activity) is not int
                or activity != policy._sequence or generation != self.window._generation + 1
                or getattr(policy, 'input_owner', None) != (self.window.automation.session_id, identity)
                or type(pcm) is not bytes or not MIN_PCM_BYTES <= len(pcm) <= MAX_PCM_BYTES or len(pcm) % 2):
            return False
        self._job = {'id': identity, 'generation': generation, 'activity': activity,
            'stage': 'waiting', 'released': True, 'cancelled': False, 'capture': None,
            'future': None, 'cancellation': Cancellation(), 'cleanup_deadline': None, 'pcm': pcm}
        self._label('finishing')
        self._buttons()
        self.window._buttons()
        return True

    def finish(self):
        job = self._job
        if job is None or job['released'] or job['cancelled']:
            return False
        job['released'] = True
        if job['capture'] is not None:
            try:
                job['capture'].finish()
            except Exception:
                self.cancel()
                return False
        self._label('finishing')
        self._buttons()
        return True

    def cancel(self):
        job = self._job
        if job is None:
            return False
        job['cancelled'] = True
        job['cancellation'].cancel()
        if job['capture'] is not None:
            try:
                job['capture'].cancel()
            except Exception:
                self._retain((job['capture'],))
        if job['cleanup_deadline'] is None:
            job['cleanup_deadline'] = self.clock() + self.cleanup_timeout
        if job['stage'] == 'waiting':
            self._complete('cancelled')
        else:
            self._label('cancelled')
        self._buttons()
        return True

    def _retain(self, owners):
        for owner in owners:
            if owner is not None and not any(owner is previous for previous in self.retained_owners):
                self.retained_owners.append(owner)
        self.halted = self.window._halted = True
        self._label('cleanup')
        self.window.status.setText(self.window.labels['cleanup'])
        self._buttons()
        self.window._buttons()

    def _ingest_cleanup(self):
        if self.service.cleanup_failed:
            self._retain(self.service.retained_owners)

    def _complete(self, state, text=None):
        job = self._job
        if job is None or self.halted:
            return
        policy = self.window.automation.policy
        if getattr(policy, 'input_owner', None) == (self.window.automation.session_id, job['id']):
            policy.input_owner = None
        self._job = None
        active = bool(self.window.input.toPlainText().strip())
        if policy._sequence == job['activity']:
            self.window.automation.user_activity(active=active)
        else:
            session = policy.sessions.get(self.window.automation.session_id)
            if session is not None:
                session.user_active = active
        self._label(state)
        self._buttons()
        self.window._buttons()
        if text is not None:
            self.window._send_text(text, turn_id=job['id'], generation=job['generation'])

    def _current(self, job):
        return (not job['cancelled'] and not self.closed and self.enabled
            and not self.window._closing and not self.window._halted
            and self.window._generation + 1 == job['generation']
            and self.window.automation.policy._sequence == job['activity']
            and not self.window.input.toPlainText().strip())

    def tick(self):
        self._ingest_cleanup()
        job = self._job
        if job is not None and not self._current(job) and not job['cancelled']:
            self.cancel()
        job = self._job
        if job is not None and not self.halted:
            self._advance_capture()
            job = self._job
            if job is not None and job['stage'] == 'capture':
                capture = job['capture']
                try:
                    ready = capture.poll()
                    result = capture.result if ready or capture.stopped else None
                    if result is None and capture.stopped:
                        if capture.close(timeout=0):
                            job['capture'] = None
                            self._complete('cancelled' if job['cancelled'] else 'failed')
                            return
                        self._retain((capture,))
                        return
                    if result is not None:
                        if (type(result) is not tuple or len(result) != 2 or type(result[0]) is not bool):
                            capture.cancel()
                            job['cancelled'] = True
                        if result == (False, 'capture_cleanup_failed'):
                            self._retain((capture,))
                            return
                        if job['cleanup_deadline'] is None:
                            job['cleanup_deadline'] = self.clock() + self.cleanup_timeout
                        if capture.stopped and capture.close(timeout=0):
                            job['capture'] = None
                            if job['cancelled']:
                                self._complete('cancelled')
                            elif (result[0] is not True or type(result[1]) is not bytes):
                                self._complete('failed')
                            elif not MIN_PCM_BYTES <= len(result[1]) <= MAX_PCM_BYTES or len(result[1]) % 2:
                                self._complete('noise')
                            else:
                                self._transcribe(job, result[1])
                        elif self.clock() >= job['cleanup_deadline']:
                            self._retain((capture,))
                    elif job['cancelled'] and self.clock() >= job['cleanup_deadline']:
                        self._retain((capture,))
                except Exception:
                    self._retain((capture,))
            elif job is not None and job['stage'] == 'stt' and job['future'].done() and not self.service.active:
                try:
                    result = job['future'].result()
                except BaseException:
                    result = None
                self._ingest_cleanup()
                if self.halted:
                    return
                if (type(result) is TranscriptResult and result.code == 'CLEANUP'):
                    self._retain(result.retained_owners)
                elif not self._current(job):
                    self._complete('cancelled')
                elif (type(result) is not TranscriptResult or (result.command_id, result.generation)
                        != (job['id'], job['generation'])):
                    self._complete('failed')
                elif result.state == 'completed':
                    self._complete('ready' if result.text else 'noise', result.text or None)
                else:
                    self._complete('unavailable' if result.state == 'unavailable' else 'failed')
        if self.closed and self.worker is not None and not self.worker_closed:
            self.worker_closed = self.worker.close(timeout=0)
            self._ingest_cleanup()
        self._buttons()

    def _transcribe(self, job, pcm):
        if getattr(self.window, '_settings_waiting', False):
            self._complete('cancelled')
            return
        try:
            if self.worker is None:
                self.worker = self.worker_factory(self.service.handle, capacity=1).start()
                self.worker_closed = False
            self.service.cancellation = job['cancellation']
            command = Command('voice_input', job['id'], job['generation'], {'pcm': pcm})
            job['future'] = self.worker.submit(command)
            job['stage'] = 'stt'
            self._label('stt')
        except Exception:
            self._complete('failed')

    def close(self):
        if not self.closed:
            self.cancel()
            self.closed = True
            self._buttons()

    def shutdown(self, timeout=3):
        self.close()
        deadline = time.monotonic() + max(0, timeout)
        job = self._job
        if job is not None and job['capture'] is not None:
            capture = job['capture']
            if not capture.close(timeout=max(0, deadline - time.monotonic())):
                self._retain((capture,))
        if self.worker is not None:
            self.worker_closed = self.worker.close(timeout=max(0, deadline - time.monotonic()))
        self.tick()
        self._ingest_cleanup()
        return self.worker_closed and self.settled and not self.halted
