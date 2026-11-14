"""Bounded Python port of the reference incremental reply/header/sentence parsers."""

import json
import re

from amika.core.messages import freeze
from amika.providers import ProviderError
from amika.providers.speech_text import AVATAR_TAGS, FISH_EMOTIONS


MAX_RAW_BYTES = 256 * 1024
MAX_HEADER_CHARS = 8192
MAX_SEGMENTS = 128
MAX_DEPTH = 64
REGISTERS = ('polite', 'casual', 'serious', 'intimate', 'whisper')


def utf16_length(text):
    return len(text.encode('utf-16-le', errors='surrogatepass')) // 2


def utf16_clip(text, maximum):
    raw = text.encode('utf-16-le', errors='surrogatepass')[:maximum * 2]
    if raw and 0xd800 <= int.from_bytes(raw[-2:], 'little') <= 0xdbff:
        raw = raw[:-2]
    return raw.decode('utf-16-le', errors='surrogatepass')


def normalize_emotion(value):
    return value if type(value) is str and value in AVATAR_TAGS else 'netral'


def normalize_speech_emotion(value):
    return value if type(value) is str and value in FISH_EMOTIONS else None


def normalize_register(value):
    return value if type(value) is str and value in REGISTERS else 'casual'


def read_json_string(raw, start):
    index = start + 1
    while index < len(raw):
        if raw[index] == '\\':
            index += 2
            continue
        if raw[index] == '"':
            try:
                value = json.loads(raw[start:index + 1])
                value.encode('utf-8')
                return value, index + 1
            except UnicodeError:
                raise ProviderError('BAD_RESPONSE') from None
            except ValueError:
                return None, index + 1
        index += 1
    return None


def read_header_value(raw, start):
    if start >= len(raw):
        return None
    if raw[start] == '"':
        return read_json_string(raw, start)
    depth, index = 0, start
    while index < len(raw):
        char = raw[index]
        if char == '"':
            value = read_json_string(raw, index)
            if value is None:
                return None
            index = value[1] - 1
        elif char in '[{':
            depth += 1
            if depth > MAX_DEPTH:
                raise ProviderError('BAD_RESPONSE')
        elif char in ']}':
            if depth == 0:
                return None, index
            depth -= 1
            if depth == 0:
                return None, index + 1
        elif char == ',' and depth == 0:
            return None, index
        index += 1
    return None


def scan_reply_header(raw, *, stop_at_speech=True):
    start, fields = raw.find('{'), []
    if start < 0:
        return fields, None, None
    index = start + 1
    while index < len(raw):
        while index < len(raw) and (raw[index].isspace() or raw[index] == ','):
            index += 1
        if index >= len(raw) or raw[index] != '"':
            break
        key = read_json_string(raw, index)
        if key is None:
            break
        index = key[1]
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index >= len(raw) or raw[index] != ':':
            break
        index += 1
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index >= len(raw):
            break
        if stop_at_speech and key[0] == 'text' and raw[index] == '"':
            return fields, index + 1, None
        if stop_at_speech and key[0] == 'segments' and raw[index] == '[':
            return fields, None, index + 1
        value = read_header_value(raw, index)
        if value is None:
            break
        fields.append((key[0], value[0]))
        if len(fields) > 64:
            raise ProviderError('BAD_RESPONSE')
        index = value[1]
        while index < len(raw) and raw[index].isspace():
            index += 1
        if index >= len(raw) or raw[index] != ',':
            break
        index += 1
    return fields, None, None


class _RawParser:
    def __init__(self):
        self.raw = ''
        self._bytes = 0

    def append(self, chunk):
        if type(chunk) is not str or '\0' in chunk:
            raise ProviderError('BAD_RESPONSE')
        try:
            self._bytes += len(chunk.encode('utf-8'))
        except UnicodeError:
            raise ProviderError('BAD_RESPONSE') from None
        if self._bytes > MAX_RAW_BYTES:
            raise ProviderError('BAD_RESPONSE')
        self.raw += chunk


class LegacyReplyParser(_RawParser):
    def __init__(self):
        super().__init__()
        self.emotion = self.speech_emotion = self.register = None
        self.speech_emotion_seen = self.register_seen = False
        self.text_started = self.text_finished = False
        self.scan_at = 0
        self.plain = None
        self._plain_at = 0
        self._finished = False

    def push(self, chunk):
        if self._finished:
            raise ProviderError('BAD_RESPONSE')
        self.append(chunk)
        events = []
        if self.plain is None:
            head = self.raw.lstrip()
            if head:
                self.plain = head[0] not in '{`'
        if self.plain:
            text = self.raw[self._plain_at:]
            self._plain_at = len(self.raw)
            return [{'type': 'delta', 'text': text}] if text else []
        if not self.text_started:
            fields, text_start, _ = scan_reply_header(self.raw)
            if (text_start if text_start is not None else len(self.raw)) > MAX_HEADER_CHARS:
                raise ProviderError('BAD_RESPONSE')
            for key, value in fields:
                if key == 'emotion' and self.emotion is None:
                    self.emotion = normalize_emotion(value)
                    events.append({'type': 'emotion', 'emotion': self.emotion})
                if key == 'speechEmotion' and not self.speech_emotion_seen:
                    self.speech_emotion_seen = True
                    self.speech_emotion = normalize_speech_emotion(value)
                    if self.speech_emotion:
                        events.append({'type': 'speechEmotion', 'speechEmotion': self.speech_emotion})
                if key == 'register' and not self.register_seen:
                    self.register_seen = True
                    self.register = normalize_register(value)
                    events.append({'type': 'register', 'register': self.register})
            if text_start is None:
                return events
            self.text_started, self.scan_at = True, text_start
            if self.emotion is None:
                self.emotion = 'netral'
                events.append({'type': 'emotion', 'emotion': self.emotion})
        decoded = []
        while self.scan_at < len(self.raw) and not self.text_finished:
            char = self.raw[self.scan_at]
            if char == '"':
                self.scan_at += 1
                self.text_finished = True
                break
            if char != '\\':
                if char == '\0':
                    raise ProviderError('BAD_RESPONSE')
                decoded.append(char)
                self.scan_at += 1
                continue
            if self.scan_at + 1 >= len(self.raw):
                break
            escaped = self.raw[self.scan_at + 1]
            if escaped == 'u':
                hexdigits = self.raw[self.scan_at + 2:self.scan_at + 6]
                if len(hexdigits) < 4:
                    break
                if not re.fullmatch('[0-9a-fA-F]{4}', hexdigits):
                    raise ProviderError('BAD_RESPONSE')
                code = int(hexdigits, 16)
                if 0xd800 <= code <= 0xdbff:
                    # Hold the high surrogate until its complete low escape arrives.
                    following = self.raw[self.scan_at + 6:self.scan_at + 12]
                    if len(following) < 6:
                        if following and not '\\u'.startswith(following[:2]):
                            raise ProviderError('BAD_RESPONSE')
                        break
                    if following[:2] != '\\u' or not re.fullmatch('[0-9a-fA-F]{4}', following[2:]):
                        raise ProviderError('BAD_RESPONSE')
                    low = int(following[2:], 16)
                    if not 0xdc00 <= low <= 0xdfff:
                        raise ProviderError('BAD_RESPONSE')
                    decoded.append(chr(0x10000 + ((code - 0xd800) << 10) + low - 0xdc00))
                    self.scan_at += 12
                    continue
                if code == 0 or 0xdc00 <= code <= 0xdfff:
                    raise ProviderError('BAD_RESPONSE')
                decoded.append(chr(code))
                self.scan_at += 6
            else:
                if escaped not in '"\\/nrtbf':
                    raise ProviderError('BAD_RESPONSE')
                decoded.append({'n': '\n', 'r': '\r', 't': '\t', 'b': '\b', 'f': '\f'}.get(escaped, escaped))
                self.scan_at += 2
        if decoded:
            events.append({'type': 'delta', 'text': ''.join(decoded)})
        return events

    def finish(self):
        if self._finished:
            return []
        self._finished = True
        if self.text_started and not self.text_finished:
            raise ProviderError('BAD_RESPONSE')
        if self.emotion is not None:
            return []
        self.emotion = 'netral'
        return [{'type': 'emotion', 'emotion': 'netral'}]


class StructuredReplyParser(_RawParser):
    def __init__(self):
        super().__init__()
        self.legacy = LegacyReplyParser()
        self.segmented = self.done = False
        self.scan_at = self.segment_index = 0
        self.current = None
        self.metadata, self.metadata_seen = {}, set()
        self._finished = False

    def read_metadata(self, fields, *, final=False):
        changed = {}
        for key, value in fields:
            if (key not in ('mode', 'status', 'reflectionRequest') or key in self.metadata_seen
                    or key == 'reflectionRequest' and not final):
                continue
            self.metadata_seen.add(key)
            if ((key == 'mode' and value in ('say', 'say+think', 'think'))
                    or (key == 'status' and value in ('ok', 'unfinished', 'not-for-me'))):
                changed[key] = value
            elif key == 'reflectionRequest' and type(value) is str:
                request = utf16_clip(re.sub('[\x00-\x1f\x7f]', ' ', value).strip(), 500)
                if request:
                    changed[key] = request
        self.metadata.update(changed)
        return [{'type': 'reply_metadata', **changed}] if changed else []

    def push(self, chunk):
        if self._finished:
            raise ProviderError('BAD_RESPONSE')
        self.append(chunk)
        head = self.raw.lstrip()
        fields, _, segments_start = scan_reply_header(self.raw) if head[:1] in ('{', '`') else ([], None, None)
        metadata = self.read_metadata(fields)
        if not self.segmented:
            if head and head[0] not in '{`':
                return tuple(freeze(event) for event in [*metadata, *self.legacy.push(chunk)])
            if segments_start is None or self.legacy.text_started or self.legacy.plain:
                return tuple(freeze(event) for event in [*metadata, *self.legacy.push(chunk)])
            self.segmented, self.scan_at = True, segments_start
            if segments_start > MAX_HEADER_CHARS:
                raise ProviderError('BAD_RESPONSE')
        events = list(metadata)
        while self.scan_at < len(self.raw) and not self.done:
            if self.current is None:
                while self.scan_at < len(self.raw) and (self.raw[self.scan_at].isspace() or self.raw[self.scan_at] == ','):
                    self.scan_at += 1
                if self.scan_at >= len(self.raw):
                    break
                if self.raw[self.scan_at] == ']':
                    self.done = True
                    break
                if self.raw[self.scan_at] != '{':
                    skipped = read_header_value(self.raw, self.scan_at)
                    if skipped is None or skipped[1] <= self.scan_at:
                        break
                    self.scan_at = skipped[1]
                    continue
                if self.segment_index >= MAX_SEGMENTS:
                    raise ProviderError('BAD_RESPONSE')
                self.current = {'parser': LegacyReplyParser(), 'segmentId': self.segment_index,
                    'feedAt': self.scan_at, 'depth': 0, 'quoted': False, 'escaped': False, 'started': False}
                self.segment_index += 1
            segment = self.current
            while self.scan_at < len(self.raw):
                char = self.raw[self.scan_at]
                self.scan_at += 1
                if segment['quoted']:
                    if segment['escaped']:
                        segment['escaped'] = False
                    elif char == '\\':
                        segment['escaped'] = True
                    elif char == '"':
                        segment['quoted'] = False
                elif char == '"':
                    segment['quoted'] = True
                elif char in '{[':
                    segment['depth'] += 1
                    if segment['depth'] > MAX_DEPTH:
                        raise ProviderError('BAD_RESPONSE')
                elif char in '}]':
                    segment['depth'] -= 1
                    if segment['depth'] == 0:
                        break
            parsed = segment['parser'].push(self.raw[segment['feedAt']:self.scan_at])
            segment['feedAt'] = self.scan_at
            parser = segment['parser']
            if not segment['started'] and parser.text_started:
                segment['started'] = True
                start = {'type': 'segment_start', 'segmentId': segment['segmentId'], 'emotion': parser.emotion or 'netral'}
                if parser.speech_emotion is not None:
                    start['speechEmotion'] = parser.speech_emotion
                if parser.register is not None:
                    start['register'] = parser.register
                events.extend((start, {'type': 'emotion', 'emotion': parser.emotion or 'netral', 'segmentId': segment['segmentId']}))
            for event in parsed:
                if event['type'] == 'delta' and segment['started']:
                    events.append({**event, 'segmentId': segment['segmentId']})
            if segment['depth'] != 0:
                break
            if segment['started']:
                events.append({'type': 'segment_end', 'segmentId': segment['segmentId']})
            self.current = None
        return tuple(freeze(event) for event in events)

    def finish(self):
        if self._finished:
            return ()
        self._finished = True
        metadata = []
        raw = re.sub(r'\s*```$', '', re.sub(r'^```(?:json)?\s*', '', self.raw.strip(), flags=re.I))
        try:
            parsed = json.loads(raw)
            if type(parsed) is dict:
                metadata = self.read_metadata(scan_reply_header(raw, stop_at_speech=False)[0], final=True)
        except (ValueError, RecursionError):
            pass
        if not self.segmented:
            return tuple(freeze(event) for event in [*self.legacy.finish(), *metadata])
        if self.current is not None and self.current['started']:
            self.current['parser'].finish()
            event = {'type': 'segment_end', 'segmentId': self.current['segmentId']}
            self.current = None
            return tuple(freeze(value) for value in [event, *metadata])
        return tuple(freeze(event) for event in metadata)


def take_sentence(buffer):
    enders = '.!?\u2026\n'
    index = 0
    while index < len(buffer):
        if buffer[index] not in enders:
            index += 1
            continue
        if (buffer[index] == '.' and index > 0 and index + 1 < len(buffer)
                and buffer[index - 1] in '0123456789' and buffer[index + 1] in '0123456789'):
            index += 1
            continue
        end = index
        while end + 1 < len(buffer) and buffer[end + 1] in enders:
            end += 1
        after = buffer[end + 1:end + 2]
        if after in (' ', '\n', '\t') or buffer[end] == '\n':
            sentence = buffer[:end + 1].strip()
            if sentence:
                return sentence, buffer[end + 1:].lstrip()
        index = end + 1
    return None
