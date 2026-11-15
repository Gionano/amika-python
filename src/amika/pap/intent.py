"""Word-boundary photo intent detection from bounded typed or STT text."""

from collections.abc import Mapping
from dataclasses import dataclass
import re

from .contracts import PapError


DEFAULT_PHRASES = (
    'pap', 'selfie', 'minta foto', 'minta fotonya', 'minta selfie', 'minta pap',
    'foto dong', 'fotoin dong', 'fotoin dirimu', 'fotoin kamu', 'kirim fotomu',
    'kirim gambarmu', 'bagi fotomu', 'spill foto', 'coba pap', 'pap dong',
    'pap muka', 'pap sekarang', 'mau lihat fotomu', 'mau lihat wajahmu', 'potret dirimu',
)
DEFAULT_WORDS = ('pap', 'selfie', 'selfienya', 'papnya')


@dataclass(frozen=True)
class PhotoIntent:
    is_selfie: bool = False
    matched_keyword: str | None = None

    def __bool__(self):
        return self.is_selfie


def detect_selfie_intent(text, keywords=None):
    if not isinstance(text, str) or not text or len(text) > 12000:
        return PhotoIntent()
    phrases, words = DEFAULT_PHRASES, DEFAULT_WORDS
    if keywords is not None:
        if not isinstance(keywords, Mapping):
            raise PapError('BAD_REQUEST')
        phrases = keywords.get('phrases', ())
        patterns = keywords.get('wordPatterns', keywords.get('word_patterns', ()))
        if (not isinstance(phrases, (list, tuple)) or not isinstance(patterns, (list, tuple))
                or len(phrases) + len(patterns) > 256):
            raise PapError('BAD_REQUEST')
        words = []
        # The reference keywords use bounded literal word patterns. Do not run
        # selected arbitrary regexes against user text on the service loop.
        for pattern in patterns:
            if not isinstance(pattern, str) or not re.fullmatch(r'\\b[\w ]{1,128}\\b', pattern):
                raise PapError('BAD_REQUEST')
            words.append(pattern[2:-2])
    normalized = re.sub(r'\s+', ' ', re.sub(r'[^\w\s]', ' ', text.lower())).strip()
    for phrase in (*words, *phrases):
        if not isinstance(phrase, str) or not phrase.strip() or len(phrase) > 128:
            raise PapError('BAD_REQUEST')
        phrase = phrase.strip().lower()
        if re.search(r'(?<!\w)' + re.escape(phrase) + r'(?!\w)', normalized):
            return PhotoIntent(True, phrase)
    return PhotoIntent()


detect_pap_intent = detect_selfie_intent
