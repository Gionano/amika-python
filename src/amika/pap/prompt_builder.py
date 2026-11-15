"""Compose image instructions only from selected card descriptions and templates."""

from collections.abc import Mapping
import re

from .contracts import PapError
from .slot_matcher import normalize_slots, validate_card, validate_references


DEFAULT_TEMPLATE = (
    'Keep the character exactly as in the reference image (same face, hair, outfit, and art style). '
    'Change only the following: pose — {pose}; expression — {expression}; '
    'background — {background}; camera angle — {cameraAngle}; lighting — {lighting}. '
    'High quality, detailed, crisp focus.'
)
DEFAULT_NEGATIVE = (
    'violence, gore, blood, weapons, bad anatomy, deformed, distorted, blurry, low quality, '
    'duplicate, extra limbs, bad hands, mutated fingers, watermark, text'
)
PLACEHOLDERS = {
    'pose': 'pose', 'expression': 'ekspresi', 'ekspresi': 'ekspresi',
    'background': 'latar', 'latar': 'latar', 'cameraAngle': 'sudut_kamera',
    'camera_angle': 'sudut_kamera', 'sudut_kamera': 'sudut_kamera',
    'lighting': 'pencahayaan', 'pencahayaan': 'pencahayaan',
}


def build_prompt(slots, character_card, config=None, references=None):
    del config
    card = validate_card(character_card)
    selected = validate_references({} if references is None else references)
    slots = normalize_slots(slots, card, selected)
    template = card.get('promptTemplate') or DEFAULT_TEMPLATE
    descriptions = {}
    for placeholder, slot in PLACEHOLDERS.items():
        allowed = card['whitelist'][slot]
        descriptions[placeholder] = allowed[slots[slot]] if isinstance(allowed, Mapping) else slots[slot]
    # One pass prevents a card description containing a placeholder from becoming
    # a second template instruction. Every actual template occurrence is replaced.
    def substitute(match):
        if match[1] not in descriptions:
            raise PapError('BAD_REQUEST')
        return descriptions[match[1]]
    positive = re.sub(r'\{([A-Za-z_]+)\}', substitute, template)
    if not positive.strip() or len(positive) > 12000 or '\0' in positive:
        raise PapError('BAD_REQUEST')
    return {'positive_prompt': positive,
            'negative_prompt': card.get('negativePrompt', DEFAULT_NEGATIVE),
            'reference_image': selected.get(slots['pakaian'])}
