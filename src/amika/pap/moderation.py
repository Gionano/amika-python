"""Deterministic matching against the explicitly selected photo content policy."""

from collections.abc import Mapping
import re

from amika.conversation.reply_parser import normalize_emotion
from .contracts import PapError


def validate_policy(value):
    if not isinstance(value, Mapping) or set(value) - {
        '_comment', 'forbiddenWords', 'compoundAllowlist', 'refusalPhrases', 'refusalEmotion',
        'forbidden_words', 'compound_allowlist', 'refusal_phrases', 'refusal_emotion',
    }:
        raise PapError('BAD_REQUEST')
    result = {}
    for camel, native in (('forbiddenWords', 'forbidden_words'),
                          ('compoundAllowlist', 'compound_allowlist'),
                          ('refusalPhrases', 'refusal_phrases')):
        values = value.get(native, value.get(camel, ()))
        if (not isinstance(values, (list, tuple)) or len(values) > 256
                or any(not isinstance(word, str) or not word.strip() or len(word) > 512
                       or '\0' in word for word in values)):
            raise PapError('BAD_REQUEST')
        result[native] = tuple(word.strip() for word in values)
    emotion = value.get('refusal_emotion', value.get('refusalEmotion', 'malu'))
    if not isinstance(emotion, str):
        raise PapError('BAD_REQUEST')
    result['refusal_emotion'] = normalize_emotion(emotion.strip().lower())
    return result


def _normalized(text):
    return re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', text.lower())).strip()


def _boundary(word):
    return re.compile(r'(?<!\w)' + re.escape(word) + r'(?!\w)')


def check_moderation(text, policy=None):
    """No policy is inferred. Omitted policy applies no forbidden-word filter."""
    rules = validate_policy({} if policy is None else policy)
    if not isinstance(text, str) or not text:
        return {'blocked': False}
    if len(text) > 12000:
        raise PapError('BAD_REQUEST')
    normalized = _normalized(text)
    allowed = [_normalized(word) for word in rules['compound_allowlist']]
    # Remove only the allowed occurrences; a second forbidden use still blocks.
    for compound in allowed:
        normalized = _boundary(compound).sub(' ', normalized)
    leet = normalized.translate(str.maketrans('013457', 'oieast'))
    spaced = [''.join(part.split()) for part in
              re.findall(r'(?<!\w)([a-z](?:\s+[a-z]){3,})(?!\w)', normalized)]
    for entry in rules['forbidden_words']:
        word = _normalized(entry)
        matcher = _boundary(word)
        if matcher.search(normalized) or matcher.search(leet) or word in spaced:
            return {'blocked': True, 'reason': 'FORBIDDEN_CONTENT', 'matched_word': entry,
                    'refusal_text': next(iter(rules['refusal_phrases']), ''),
                    'emotion': rules['refusal_emotion']}
    return {'blocked': False}
