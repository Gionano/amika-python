"""Reference duplicate-opening filter before display and speech diverge."""

import re
import unicodedata

from amika.core.messages import freeze
from .reply_parser import utf16_length


GREETINGS = frozenset(('halo', 'hai', 'hei', 'hi', 'hello'))
METADATA = frozenset(('segment_start', 'segment_end', 'emotion', 'speechEmotion', 'register'))
ENDERS = '.!?…\n'


def words(text):
    text = unicodedata.normalize('NFKC', text or '').lower()
    result, word = [], []
    for char in text:
        if unicodedata.category(char)[0] in 'LN':
            word.append(char)
        elif word:
            result.append(''.join(word))
            word = []
    if word:
        result.append(''.join(word))
    return result


def visible_speech(text):
    return re.sub(r'\[[^\]]*\]', '', text or '')


def sentence_end(text, final):
    for index, char in enumerate(text):
        if char not in ENDERS:
            continue
        if (char == '.' and index > 0 and index + 1 < len(text)
                and text[index - 1] in '0123456789' and text[index + 1] in '0123456789'):
            continue
        end = index + 1
        while end < len(text) and text[end] in ENDERS:
            end += 1
        if final if end == len(text) else text[end].isspace():
            return end
    return len(text) if final and text.strip() else None


def trim_speech_prefix(speech, display, count):
    visible = visible_speech(speech)
    separator = int(display.startswith(' ') and not visible.startswith(' ') and display[1:] == visible)
    target, index, consumed = max(0, count - separator), 0, 0
    while index < len(speech) and consumed < target:
        if speech[index] == '[':
            end = speech.find(']', index + 1)
            if end >= 0:
                index = end + 1
                continue
        index += 1
        consumed += 1
    return speech[index:]


class ReplyContinuationGuard:
    def __init__(self, *, spoken_text='', max_pending_chars=4096):
        reference = words(spoken_text)
        self.targets = [' '.join(reference)]
        if reference and reference[0] in GREETINGS and len(reference) > 1:
            self.targets.append(' '.join([reference[0], 'juga', *reference[1:]]))
        self.active = bool(reference)
        self.maximum = max_pending_chars if type(max_pending_chars) is int and max_pending_chars > 0 else 4096
        self.pending = []
        self.text = ''
        self.current_segment = None
        self.ended_segments = set()
        self.removed_sentences = 0

    def push(self, event):
        if not self.active or event['type'] == 'reply_metadata':
            return (freeze(event),)
        if event['type'] != 'delta' and event['type'] not in METADATA:
            return (freeze(event),)
        self.pending.append(dict(event))
        if event['type'] == 'segment_start':
            self.current_segment = event['segmentId']
        if event['type'] == 'segment_end':
            self.ended_segments.add(event['segmentId'])
            if self.current_segment == event['segmentId']:
                self.current_segment = None
        if event['type'] == 'delta':
            self.text += event.get('text', '')
        output = self.evaluate(event['type'] == 'segment_end')
        if self.active and event['type'] == 'segment_end':
            self.prune_segments()
        if self.active and (len(self.pending) > 512 or sum(
                utf16_length(event.get('text', '')) + utf16_length(event.get('speechText', ''))
                for event in self.pending) > self.maximum):
            output.extend(self.release())
        return tuple(freeze(event) for event in output)

    def evaluate(self, final=False):
        while self.text.strip():
            if re.match(r'''\s*["'“‘«]''', self.text):
                return self.release()
            end = sentence_end(self.text, final)
            if end is not None:
                candidate = ' '.join(words(self.text[:end]))
                if candidate not in self.targets:
                    return self.release()
                cut = end
                while cut < len(self.text) and self.text[cut].isspace():
                    cut += 1
                self.remove_prefix(cut)
                self.removed_sentences += 1
                continue
            candidate = ' '.join(words(self.text))
            if candidate and not any(target.startswith(candidate) for target in self.targets):
                return self.release()
            break
        return []

    def remove_prefix(self, count):
        self.text = self.text[count:]
        remaining, trimmed = count, []
        for event in self.pending:
            if event['type'] != 'delta':
                trimmed.append(event)
                continue
            display = event.get('text', '')
            consumed = min(remaining, len(display))
            remaining -= consumed
            if remaining > 0 and not display:
                continue
            changed = {**event, 'text': display[consumed:]}
            if type(event.get('speechText')) is str:
                changed['speechText'] = trim_speech_prefix(event['speechText'], display, consumed)
            if changed['text'] or changed.get('speechText'):
                trimmed.append(changed)
        self.pending = trimmed
        self.prune_segments()

    def prune_segments(self):
        keep = {event.get('segmentId') for event in self.pending if event['type'] == 'delta'
            and (event.get('text', '').strip() or visible_speech(event.get('speechText')).strip())}
        if self.current_segment is not None:
            keep.add(self.current_segment)
        self.pending = [event for event in self.pending if 'segmentId' not in event
            or event['segmentId'] not in self.ended_segments or event['segmentId'] in keep]
        pending_ids = {event.get('segmentId') for event in self.pending}
        self.ended_segments.intersection_update(pending_ids)

    def release(self):
        self.active = False
        output, self.pending, self.text = self.pending, [], ''
        return output

    def finish(self):
        if not self.active:
            return ()
        output = self.evaluate(True)
        if self.active:
            self.pending, self.text, self.active = [], '', False
        return tuple(freeze(event) for event in output)
