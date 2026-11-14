"""Bounded structured display/sentence events for one owned provider reply."""

from amika.core.messages import freeze
from .continuation import ReplyContinuationGuard
from .reply_parser import StructuredReplyParser, take_sentence
from .reply_text import SentenceMerger, StreamingTagSanitizer, resolve_tts_params, spoken_sentence_count


class ReplyStream:
    def __init__(self, *, tts_available=False, tts_params=None, continuation_text=None):
        self.params = resolve_tts_params(tts_params)
        self.native_selection = tts_available and self.params['expression']['selection'] != 'mapped'
        if not tts_available or self.params['expression']['sentencePauseMs'] > 0:
            self.params['expression']['mergeShortSentences']['enabled'] = False
        self.parser = StructuredReplyParser()
        self.sanitizer = StreamingTagSanitizer(self.params)
        self.merger = SentenceMerger(self.params)
        self.buffer = self.display_end = ''
        self.boundary_pending = False
        self.segment = None
        self.register = self.speech_emotion = None
        self.first_sentence_sent = self.spoke_any = False
        self.continuation_text = continuation_text
        self.continuation = ReplyContinuationGuard(spoken_text=continuation_text)

    def _emit(self, sentences):
        output = []
        for text in sentences:
            if not spoken_sentence_count(text):
                continue
            event = {'type': 'sentence', 'text': text,
                'pauseAfterMs': self.params['expression']['sentencePauseMs']}
            if self.segment is not None:
                event.update({'emotion': self.segment['emotion'], 'segmentId': self.segment['segmentId'],
                    'pauseBeforeMs': max(0, self.params['expression']['segmentPauseMs']
                        - self.params['expression']['sentencePauseMs'])
                        if not self.segment['emitted'] and self.spoke_any else 0})
            selected = self.segment if self.segment is not None else {
                'register': self.register, 'speechEmotion': self.speech_emotion}
            for key in ('register', 'speechEmotion'):
                if selected.get(key) is not None:
                    event[key] = selected[key]
            output.append(event)
            if self.segment is not None:
                self.segment['emitted'] = True
            self.first_sentence_sent = self.spoke_any = True
        return output

    def _sentence(self, sentence, *, complete=True):
        if (not self.first_sentence_sent and complete and self.params['expression']['earlyFirstSentence']
                and spoken_sentence_count(sentence)):
            pending = self.merger.finish()
            return self._emit([' '.join([*pending, sentence])])
        return self._emit(self.merger.push(sentence))

    def _flush(self):
        output = []
        while (hit := take_sentence(self.buffer + ' ')) is not None:
            sentence, self.buffer = hit
            output.extend(self._sentence(sentence))
        if self.buffer.strip():
            output.extend(self._sentence(self.buffer.strip(), complete=False))
        self.buffer = ''
        output.extend(self._emit(self.merger.finish()))
        return output

    def _delta(self, display, speech, segment_id=None):
        output = []
        if display:
            output.append({'type': 'delta', 'text': display})
        self.buffer += speech
        while (hit := take_sentence(self.buffer)) is not None:
            sentence, self.buffer = hit
            output.extend(self._sentence(sentence))
        return output

    def _consume(self, events):
        output = []
        for event in events:
            kind = event['type']
            if kind == 'segment_start':
                output.extend(self._flush())
                self.segment = {**event, 'emitted': False}
                if not self.native_selection:
                    self.segment.pop('speechEmotion', None)
                output.append({key: value for key, value in self.segment.items() if key != 'emitted'})
                self.merger = SentenceMerger(self.params)
            elif kind == 'segment_end':
                output.extend(self._flush())
                self.segment = None
                output.append(dict(event))
            elif kind in ('emotion', 'reply_metadata', 'generation_progress'):
                output.append(dict(event))
            elif kind == 'register':
                self.register = event['register']
            elif kind == 'speechEmotion':
                if self.native_selection:
                    self.speech_emotion = event['speechEmotion']
            elif kind == 'delta':
                output.extend(self._delta(event['text'], event['speechText'], event.get('segmentId')))
        return output

    def _display(self, display, speech, segment_id=None):
        if display:
            if self.boundary_pending and self.display_end and not self.display_end.isspace() and not display[0].isspace():
                display = ' ' + display
            self.boundary_pending = False
            self.display_end = display[-1]
        if not display and not speech:
            return []
        return [{'type': 'delta', 'text': display, 'speechText': speech,
            **({'segmentId': segment_id} if segment_id is not None else {})}]

    def _admit(self, events):
        output = []
        for event in events:
            if self.continuation_text and event['type'] == 'delta':
                output.append({'type': 'generation_progress'})
            output.extend(self._consume(self.continuation.push(event)))
        return output

    def _process(self, events):
        output = []
        for event in events:
            kind = event['type']
            if kind == 'segment_start':
                self.sanitizer = StreamingTagSanitizer(self.params)
                self.boundary_pending = bool(self.display_end)
                event = dict(event)
                if not self.native_selection:
                    event.pop('speechEmotion', None)
                output.extend(self._admit([event]))
            elif kind == 'segment_end':
                output.extend(self._admit(self._display(*self.sanitizer.finish(), event['segmentId'])))
                output.extend(self._admit([event]))
            elif kind == 'delta':
                output.extend(self._admit(self._display(*self.sanitizer.push(event['text']), event.get('segmentId'))))
            elif kind != 'speechEmotion' or self.native_selection:
                output.extend(self._admit([event]))
        return output

    def push(self, delta):
        return tuple(freeze(event) for event in self._process(self.parser.push(delta)))

    def finish(self):
        events = self._process(self.parser.finish())
        events.extend(self._admit(self._display(*self.sanitizer.finish())))
        events.extend(self._consume(self.continuation.finish()))
        events.extend(self._flush())
        if self.continuation.removed_sentences:
            events.append({'type': 'opening_suppressed'})
        return tuple(freeze(event) for event in events)
