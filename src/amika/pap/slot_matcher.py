"""Bounded whitelist normalization; model output never becomes prompt fragments."""

from collections.abc import Mapping
from pathlib import PurePath, PureWindowsPath
import re

from amika.conversation.reply_parser import normalize_emotion, utf16_clip, utf16_length
from amika.core.messages import freeze
from amika.providers.speech_text import AVATAR_TAGS, normalize, strip_tags
from .contracts import PapError


SLOT_NAMES = ('pose', 'ekspresi', 'latar', 'sudut_kamera', 'pencahayaan')
SLOT_ALIASES = {
    'ekspresi': ('expression',), 'latar': ('background',),
    'sudut_kamera': ('sudutKamera', 'camera_angle', 'cameraAngle'),
    'pencahayaan': ('lighting',), 'pakaian': ('outfit',),
}


def _string(value, maximum=4096):
    if (not isinstance(value, str) or len(value) > maximum or '\0' in value
            or any(0xd800 <= ord(char) <= 0xdfff for char in value)):
        raise PapError('BAD_REQUEST')
    return value


def validate_card(card):
    """Admit only the selected card fields used by the deterministic planner."""
    if not isinstance(card, Mapping):
        raise PapError('BAD_REQUEST')
    result = {'whitelist': {}, 'aliases': {}, 'defaults': {}}
    whitelist, aliases, defaults = (card.get(key, {}) for key in ('whitelist', 'aliases', 'defaults'))
    if not all(isinstance(value, Mapping) for value in (whitelist, aliases, defaults)):
        raise PapError('BAD_REQUEST')
    for name in (*SLOT_NAMES, 'pakaian', 'emotion'):
        values = whitelist.get(name, ())
        if not isinstance(values, (Mapping, tuple, list)) or len(values) > 128:
            raise PapError('BAD_REQUEST')
        if isinstance(values, Mapping):
            result['whitelist'][name] = {
                _string(key, 128): _string(value) for key, value in values.items()}
        else:
            result['whitelist'][name] = tuple(_string(value, 128) for value in values)
        if name in SLOT_NAMES and not values:
            raise PapError('BAD_REQUEST')
        selected_aliases = aliases.get(name, {})
        if not isinstance(selected_aliases, Mapping) or len(selected_aliases) > 256:
            raise PapError('BAD_REQUEST')
        result['aliases'][name] = {
            _string(key, 128): _string(value, 128) for key, value in selected_aliases.items()}
        if name in defaults:
            result['defaults'][name] = _string(defaults[name], 128)
    if 'caption' in defaults:
        result['defaults']['caption'] = _string(defaults['caption'])
    for name in ('name', 'promptTemplate', 'negativePrompt'):
        if name in card:
            result[name] = _string(card[name], 12000 if name != 'name' else 128)
    return freeze(result)


def validate_references(references):
    if not isinstance(references, Mapping) or len(references) > 128:
        raise PapError('BAD_REQUEST')
    from pathlib import Path
    result = {}
    for name, selected in references.items():
        _string(name, 255)
        if (not name or PurePath(name).name != name or PureWindowsPath(name).name != name
                or ':' in name or '/' in name or '\\' in name or name in ('.', '..')
                or PurePath(name).suffix.lower() not in ('.png', '.jpg', '.jpeg', '.webp')
                or not isinstance(selected, Path)):
            raise PapError('BAD_REQUEST')
        if name.lower() in {key.lower() for key in result}:
            raise PapError('BAD_REQUEST')
        result[name] = selected
    return result


def _key(value):
    return re.sub(r'[-_\s]+', '_', value.strip().lower())


def levenshtein_distance(a, b):
    a = a.lower() if isinstance(a, str) else ''
    b = b.lower() if isinstance(b, str) else ''
    if len(a) > 256 or len(b) > 256:
        return max(len(a), len(b))
    row = list(range(len(b) + 1))
    for index, char in enumerate(a, 1):
        next_row = [index]
        for other, candidate in enumerate(b, 1):
            next_row.append(min(row[other] + 1, next_row[-1] + 1,
                                row[other - 1] + (char != candidate)))
        row = next_row
    return row[-1]


def find_closest_match(value, candidates, max_relative_dist=0.45):
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        return None
    target, best, best_distance = _key(value), None, float('inf')
    for candidate in candidates:
        normalized = _key(candidate)
        distance = levenshtein_distance(target, normalized)
        if distance == 0:
            return candidate
        if distance < best_distance and distance / max(len(target), len(normalized)) <= max_relative_dist:
            best, best_distance = candidate, distance
    return best


def match_slot(raw_value, slot_name, whitelist, aliases=None, default=''):
    del slot_name
    candidates = list(whitelist) if isinstance(whitelist, (Mapping, list, tuple)) else []
    fallback = default if default in candidates else next(iter(candidates), '')
    if not isinstance(raw_value, str) or len(raw_value) > 256 or not raw_value.strip():
        return fallback
    exact = next((key for key in candidates if _key(key) == _key(raw_value)), None)
    if exact:
        return exact
    valid_aliases = {key: value for key, value in (aliases or {}).items() if value in candidates}
    alias = next((key for key in valid_aliases if _key(key) == _key(raw_value)), None)
    if alias is None:
        alias = find_closest_match(raw_value, valid_aliases, 0.4)
    return valid_aliases[alias] if alias else find_closest_match(raw_value, candidates) or fallback


def _input(values, name):
    return next((values[key] for key in (name, *SLOT_ALIASES.get(name, ())) if values.get(key)), '')


def normalize_slots(raw_slots, character_card, available_references=()):
    card = validate_card(character_card)
    whitelist, aliases, defaults = (card[name] for name in ('whitelist', 'aliases', 'defaults'))
    source = raw_slots if isinstance(raw_slots, Mapping) else {}
    result = {name: match_slot(_input(source, name), name, whitelist[name], aliases[name],
                              defaults.get(name, '')) for name in SLOT_NAMES}
    references = list(available_references)
    if len(references) > 128:
        raise PapError('BAD_REQUEST')
    for name in references:
        _string(name, 255)
        if (PureWindowsPath(name).name != name or PurePath(name).name != name
                or ':' in name or '/' in name or '\\' in name):
            raise PapError('BAD_REQUEST')
    outfit = _input(source, 'pakaian')
    if isinstance(outfit, str) and len(outfit) <= 255 and '/' not in outfit and '\\' not in outfit and ':' not in outfit:
        basename = next((key for key in references if key.lower() == outfit.lower()), None)
        if basename is None:
            basename = next((key for key in references if PurePath(key).stem.lower() == outfit.lower()), None)
        result['pakaian'] = basename or match_slot(outfit, 'pakaian', references,
                                                 aliases.get('pakaian'), defaults.get('pakaian', ''))
    else:
        result['pakaian'] = match_slot('', 'pakaian', references, default=defaults.get('pakaian', ''))
    emotions = [key for key in whitelist['emotion'] if key in AVATAR_TAGS]
    if not emotions:
        emotions = list(AVATAR_TAGS)
    emotion = source.get('emotion', '')
    emotion = emotion.strip().lower() if isinstance(emotion, str) else ''
    fallback = normalize_emotion(defaults.get('emotion', 'netral'))
    result['emotion'] = emotion if emotion in emotions else fallback if fallback in emotions else emotions[0]
    caption = source.get('caption', '')
    caption = caption if isinstance(caption, str) and len(caption) <= 4096 else ''
    caption = caption or defaults.get('caption', '')
    caption = normalize(strip_tags(caption))
    result['caption'] = utf16_clip(caption, 247) + '...' if utf16_length(caption) > 250 else caption
    return result
