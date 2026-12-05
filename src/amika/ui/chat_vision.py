"""GUI-polled fresh chat inspections with request-specific native ownership."""

import time

from amika.vision.chat_snapshot import normalize_chat_vision
from amika.vision.vision_routing import inspect_visual_request


class ChatVision:
    def __init__(self, window):
        self.window = window
        self._turn = None
        self._retired = []
        self._session = None
        self.halted = False

    @property
    def busy(self):
        return self.halted or bool(self._retired) or bool(self._turn and (
            self._turn['tickets'] or self._turn['exchange'].pending))

    @property
    def settled(self):
        return not self.halted and not self._retired and (self._turn is None or (
            not self._turn['tickets'] and self._turn['exchange'].settled))

    def _observe(self, session):
        if session is not None and session is not self._session:
            self._session = session
            session.subscribe_selection(self._changed)

    def snapshot(self, text):
        session = self.window.vision.session
        self._observe(session)
        intent = inspect_visual_request(text)
        if session is None and not (intent.genuine or intent.ambiguous):
            return None
        selections = session.selection_snapshot() if session is not None else {
            name: {'active': False, 'session_id': None, 'revision': 0}
            for name in ('screen', 'webcam')}
        return normalize_chat_vision({'selections': selections,
            'context': session.visual_snapshot() if session is not None else None})

    def attach(self, command, mailbox):
        if mailbox.vision_exchange is None:
            return
        self._turn = {'mailbox': mailbox, 'exchange': mailbox.vision_exchange,
            'snapshot': command.payload['vision'], 'session': self.window.vision.session,
            'request': None, 'tickets': {}, 'responses': {}}
        context = command.payload['vision']['context']
        session = self._turn['session']
        if context is not None and context['sources'] and session is not None:
            remaining = min(session.sources[item['source']].freshness_ms
                - (session.clock() - item['captured_at_ms']) for item in context['sources'])
            mailbox.set_vision_context_deadline(time.monotonic() + max(0, remaining) / 1000)

    def _changed(self, source, reason):
        turn = self._turn
        if turn is None or turn['session'] is not self._session:
            return
        mailbox = turn['mailbox']
        if reason == 'analysis':
            if not turn['session'].continuous_vision and mailbox.invalidate_background_context():
                self._cancel_reply(turn)
            return
        if reason == 'analysis_error':
            if mailbox.invalidate_background_context(source):
                self._cancel_reply(turn)
            return
        if mailbox.invalidate_vision_source(source):
            self._cancel_reply(turn)
            return
        if mailbox.vision_context_published:
            return
        elif turn['request'] is not None:
            if source in turn['request'].sources:
                self._retire_source(turn, source)
        elif reason == 'selection':
            # Routing is based on a submitted consent revision.
            mailbox.cancel()

    def _cancel_reply(self, turn):
        active = self.window._active
        if active is not None and active.mailbox is turn['mailbox']:
            active.invalidated = True
        turn['mailbox'].cancel()
        self.window.speech.cancel('vision_changed')

    def _retire_source(self, turn, source):
        identity = turn['tickets'].get(source)
        if identity is not None:
            turn['session'].cancel_inspection(source, identity)
        turn['responses'][source] = {'source': source, 'status': 'retired'}

    def _matches(self, turn, source):
        session = turn['session']
        return session is not None and session.selection_snapshot()[source] == turn['snapshot']['selections'][source]

    def _begin(self, turn, request):
        turn['request'] = request
        for source in request.sources:
            selected = turn['snapshot']['selections'][source]
            if not selected['active']:
                turn['responses'][source] = {'source': source, 'status': 'off'}
            elif not self._matches(turn, source):
                self._retire_source(turn, source)
            else:
                session = turn['session']
                identity = session.inspect(source, session.slots[source]['selection'], question=request.question)
                if identity is None:
                    turn['responses'][source] = {'source': source, 'status': 'failed'}
                else:
                    turn['tickets'][source] = identity

    def _advance(self, turn):
        session, request = turn['session'], turn['request']
        for source in request.sources:
            if not turn['snapshot']['selections'][source]['active']:
                continue
            if not self._matches(turn, source):
                self._retire_source(turn, source)
                continue
            identity = turn['tickets'].get(source)
            if identity is None or source in turn['responses']:
                continue
            result = session.inspection_result(source, identity)
            if result is not None:
                entry = {'source': source, 'status': 'failed'}
                if result.state == 'completed' and result.captured_at_ms is not None and (
                        0 <= session.clock() - result.captured_at_ms <= session.sources[source].freshness_ms):
                    entry.update(status='fresh', description=result.description,
                        captured_at_ms=result.captured_at_ms,
                        selection_id=turn['snapshot']['selections'][source]['session_id'])
                elif result.state == 'cancelled':
                    entry['status'] = 'retired'
                turn['responses'][source] = entry
            elif not session.owns_inspection_work(identity) and not (
                    session.slots[source]['inspection'] is not None
                    and session.slots[source]['inspection']['id'] == identity):
                self._retire_source(turn, source)
        if all(source in turn['responses'] for source in request.sources):
            for source, entry in tuple(turn['responses'].items()):
                if entry['status'] == 'fresh' and not (
                        0 <= session.clock() - entry['captured_at_ms'] <= session.sources[source].freshness_ms):
                    turn['responses'][source] = {'source': source, 'status': 'failed'}
            if not any(session.owns_inspection_work(identity) for identity in turn['tickets'].values()):
                turn['exchange'].complete(request, {'requested': True,
                    'sources': [turn['responses'][source] for source in request.sources]})
                turn['tickets'].clear()

    def tick(self):
        turn = self._turn
        sessions = {item['session'] for item in self._retired if item['session'] is not None}
        if turn is not None and turn['session'] is not None:
            sessions.add(turn['session'])
        for session in sessions:
            session.tick()
            if session.halted:
                self.halted = True
        if self.halted:
            if turn is not None:
                turn['mailbox'].cancel()
            return
        for item in tuple(self._retired):
            self._cancel_tickets(item)
            if not item['tickets'] and item['exchange'].settled:
                self._retired.remove(item)
        if turn is None:
            return
        if turn['mailbox'].is_set() or self.window._closing:
            self.cancel()
            return
        if turn['request'] is None:
            request = turn['exchange'].take_request()
            if request is not None:
                self._begin(turn, request)
        if turn['request'] is not None and turn['exchange'].pending:
            self._advance(turn)
        elif turn['request'] is not None and turn['tickets']:
            # Deadline/task cancellation retires the capture even without mailbox cancellation.
            self._cancel_tickets(turn)

    def _cancel_tickets(self, turn):
        session = turn['session']
        for source, identity in tuple(turn['tickets'].items()):
            session.cancel_inspection(source, identity)
            if not session.halted and not session.owns_inspection_work(identity):
                del turn['tickets'][source]

    def cancel(self):
        turn, self._turn = self._turn, None
        if turn is not None:
            turn['exchange'].cancel()
            self._cancel_tickets(turn)
            if turn['tickets'] or not turn['exchange'].settled:
                self._retired.append(turn)

    def finish(self, mailbox):
        if self._turn is not None and self._turn['mailbox'] is mailbox:
            self.cancel()

