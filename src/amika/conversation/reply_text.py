"""Reference streaming tag policy and sentence preparation, without playback."""

import math
import re
import unicodedata

from PySide6.QtCore import QRegularExpression

from amika.providers import ProviderError
from amika.providers.adapters import deep_merge
from amika.providers.speech_text import AVATAR_TAGS, LEGACY_TAGS, sentences
from .reply_parser import MAX_RAW_BYTES, utf16_length


DEFAULT_TTS_PARAMS = {
    'temperature': 0.8, 'topP': 0.7, 'latency': 'balanced',
    'prosody': {'speed': 1, 'volume': 0}, 'debug': False,
    'expression': {'selection': 'native', 'emotionTagMap': AVATAR_TAGS,
        'tagPlacement': 'every-sentence', 'maxTagsPerSentence': 2,
        'earlyFirstSentence': True, 'sentencePauseMs': 200, 'segmentPauseMs': 150,
        'mergeShortSentences': {'enabled': True, 'minChars': 25, 'maxChars': 180}},
    'inlineTags': {'enabled': False,
        'allowList': ['laughs', 'sigh', 'pause', 'whisper', 'chuckle', 'emphasis', 'break'],
        'maxPerSentence': 2},
    'speechStyle': {'enabled': True},
}
EMOJI_PATTERN = (r'(?:\p{Extended_Pictographic}(?:\x{FE0F}|\p{Emoji_Modifier})?'
    r'(?:\x{200D}\p{Extended_Pictographic}(?:\x{FE0F}|\p{Emoji_Modifier})?)*'
    r'|[\x{1F1E6}-\x{1F1FF}]{2}|[0-9#*]\x{FE0F}?\x{20E3})')


def resolve_tts_params(params=None):
    result = deep_merge(DEFAULT_TTS_PARAMS, params)
    for key, default in (('sentencePauseMs', 200), ('segmentPauseMs', 150)):
        value = result['expression'][key]
        result['expression'][key] = (min(400, max(0, value))
            if type(value) in (int, float) and math.isfinite(value) else default)
    return result


def _positions(text):
    ends, next_close, previous = {}, [-1] * (len(text) + 1), [-1]
    round_stack, square_stack, last = [], [], -1
    for index, char in enumerate(text):
        if not char.isspace():
            last = index
        previous.append(last)
        if char == '(':
            round_stack.append(index)
        elif char == '[':
            square_stack.append(index)
        elif char == ')' and round_stack:
            ends[round_stack.pop()] = index
        elif char == ']' and square_stack:
            ends[square_stack.pop()] = index
    following = -1
    for index in range(len(text) - 1, -1, -1):
        if text[index] == ')':
            following = index
        next_close[index] = following
    return ends, next_close, previous


def _policy(params):
    custom = [' '.join(value) if isinstance(value, list) else str(value)
        for value in params['expression']['emotionTagMap'].values()]
    names = [*LEGACY_TAGS, *params['inlineTags']['allowList'], *custom]
    return {'params': params, 'custom': custom,
        'max_length': max(utf16_length(name.lower()) for name in names)}


class StreamingTagSanitizer:
    """Hold unfinished delimiters and preserve prose/link labels across chunks."""

    def __init__(self, params=None):
        self.params = resolve_tts_params(params)
        self.pending = ''
        self.inline_count = 0
        self._policy = _policy(self.params)
        self._finished = False

    def push(self, chunk, final=False):
        if self._finished or type(chunk) is not str:
            raise ProviderError('BAD_RESPONSE')
        text = self.pending + chunk
        if len(text.encode('utf-8')) > MAX_RAW_BYTES:
            raise ProviderError('BAD_RESPONSE')
        ends, next_close, previous = _positions(text)
        display, speech = [], []
        root = {'index': 0, 'end': len(text), 'policy': self._policy,
            'inline_count': self.inline_count,
            'max_inline': min(2, self.params['inlineTags']['maxPerSentence']),
            'tag_count': 0, 'final': final, 'close': False}
        frames = [root]
        while frames:
            frame = frames[-1]
            if frame['index'] >= frame['end']:
                frames.pop()
                if frame['close']:
                    display.append(')')
                    speech.append(')')
                if frames and frame.get('parenthesis'):
                    frames[-1]['inline_count'] += frame['tag_count']
                    frames[-1]['tag_count'] += frame['tag_count']
                continue
            index = frame['index']
            char = text[index]
            if char in '[(':
                parenthesis = char == '('
                matched = ends.get(index, -1)
                end = matched if index < matched < frame['end'] else -1
                if end < 0 and not frame['final']:
                    break
                if not parenthesis and end >= 0:
                    if end + 1 == frame['end'] and not frame['final']:
                        break
                    if end + 1 < frame['end'] and text[end + 1] == '(':
                        following = next_close[end + 2]
                        link_end = following if 0 <= following < frame['end'] else -1
                        if link_end < 0 and not frame['final']:
                            break
                        if re.match(r'(?:https?://|www\.)', text[end + 2:frame['end']], re.I):
                            frame['index'] = frame['end'] if link_end < 0 else link_end + 1
                            frames.append({'index': index + 1, 'end': end,
                                'policy': _policy(resolve_tts_params()), 'inline_count': 0,
                                'max_inline': 0, 'tag_count': 0, 'final': True, 'close': False})
                            continue
                content_end = frame['end'] if end < 0 else end
                start = index + 1
                while start < content_end and text[start].isspace():
                    start += 1
                stop = max(start, previous[content_end] + 1)
                content = (text[start:stop] if stop - start <= frame['policy']['max_length'] else None)
                name = content.lower() if content is not None else None
                policy = frame['policy']
                if end < 0:
                    tag = '(' if parenthesis and name not in LEGACY_TAGS else ''
                elif content is None:
                    tag = '(' if parenthesis else ''
                elif (policy['params']['inlineTags']['enabled']
                        and name in policy['params']['inlineTags']['allowList']):
                    tag = f'[{name}]'
                else:
                    custom = any(f'[{name}]' in value.lower() for value in policy['custom'])
                    tag = '(' if parenthesis and name not in LEGACY_TAGS and not custom else ''
                frame['index'] = frame['end'] if end < 0 else end + 1
                if tag.startswith('['):
                    if frame['inline_count'] < frame['max_inline']:
                        speech.append(tag)
                        frame['inline_count'] += 1
                        frame['tag_count'] += 1
                elif parenthesis and tag:
                    display.append('(')
                    speech.append('(')
                    frames.append({'index': index + 1, 'end': content_end, 'policy': policy,
                        'inline_count': 0, 'max_inline': max(0, frame['max_inline'] - frame['inline_count']),
                        'tag_count': 0, 'final': True, 'parenthesis': True, 'close': end >= 0})
                continue
            frame['index'] += 1
            if char == ']':
                continue
            display.append(char)
            speech.append(char)
            if char in '.!?…\n' and not (char == '.' and index > 0 and index + 1 < frame['end']
                    and text[index - 1] in '0123456789' and text[index + 1] in '0123456789'):
                frame['inline_count'] = 0
        self.pending = text[root['index']:]
        self.inline_count = root['inline_count']
        self._finished = final
        return ''.join(display), ''.join(speech)

    def finish(self):
        return ('', '') if self._finished else self.push('', final=True)


def sanitize_speech_text(text, params=None):
    sanitizer = StreamingTagSanitizer(params)
    display, speech = sanitizer.push(text)
    tail_display, tail_speech = sanitizer.finish()
    return display + tail_display, speech + tail_speech


def normalize_tts_text(text):
    text = re.sub(r'!\[([^\]]*)\]\([^)]*\)', r'\1', text)
    text = re.sub(r'\[([^\]]*)\]\((?:https?://|www\.)[^)]*\)', r'\1', text, flags=re.I)
    text = re.sub(r'(?:https?://|www\.)[^\s<>]+',
        lambda match: (re.search(r'[!?.,…]+$', match[0]) or [''])[0], text, flags=re.I)
    # Qt uses UTF-16 match offsets. Remove matched byte ranges before decoding.
    pattern = QRegularExpression(EMOJI_PATTERN)
    matches = pattern.globalMatch(text)
    raw, ranges = text.encode('utf-16-le'), []
    while matches.hasNext():
        match = matches.next()
        ranges.append((match.capturedStart() * 2, match.capturedEnd() * 2))
    for start, end in reversed(ranges):
        raw = raw[:start] + raw[end:]
    text = raw.decode('utf-16-le')
    text = re.sub(r'^[ \t]{0,3}#{1,6}[ \t]+', '', text, flags=re.M)
    text = re.sub(r'[*`_~]', '', text)
    text = ''.join(' ' if char in '\r\n\t' else ''
        if unicodedata.category(char) in ('Cc', 'Cf') or char == '\ufe0f' else char for char in text)
    text = re.sub(r'[.!?,…—]{4,}', lambda match: match[0][:3], text)
    return re.sub(r'\s+', ' ', text).strip()


def spoken_sentence_count(text):
    return sum(any(unicodedata.category(char)[0] in 'LN'
        for char in normalize_tts_text(sanitize_speech_text(sentence)[0]))
        for sentence in sentences(text))


class SentenceMerger:
    def __init__(self, params=None):
        self.options = resolve_tts_params(params)['expression']['mergeShortSentences']
        self.pending = ''

    def push(self, sentence):
        if not sentence:
            return []
        if not self.options['enabled']:
            return [sentence]
        def length(value):
            return utf16_length(normalize_tts_text(sanitize_speech_text(value)[0]))
        output = []
        if self.pending and length(self.pending + ' ' + sentence) > self.options['maxChars']:
            output.append(self.pending)
            self.pending = ''
        self.pending = self.pending + ' ' + sentence if self.pending else sentence
        if length(self.pending) >= self.options['minChars']:
            output.append(self.pending)
            self.pending = ''
        return output

    def finish(self):
        output = [self.pending] if self.pending else []
        self.pending = ''
        return output
