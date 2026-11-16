"""Witch-only application choices; generic Cubism data validation stays separate."""

import os
from pathlib import PureWindowsPath

from .model import ModelValidationError


WITCH_MODEL_NAMES = frozenset({"witch.model3.json", "魔女.model3.json"})


class WitchCharacterError(ModelValidationError):
    code = "invalid_model"


def is_witch_avatar(value):
    """Recognize an explicitly named Witch file without reading any filesystem."""
    try:
        value = os.fspath(value)
        if (type(value) is not str or not value or len(value) > 32768 or value.endswith(("/", "\\"))
                or any(ord(character) < 32 for character in value)):
            return False
        value.encode("utf-8")
        return PureWindowsPath(value).name.casefold() in WITCH_MODEL_NAMES
    except (TypeError, ValueError, UnicodeError):
        return False


def require_witch_avatar(value):
    """Reject retired characters before source, cache or native work starts."""
    if not is_witch_avatar(value):
        raise WitchCharacterError("Choose the Witch character (Witch.model3.json or 魔女.model3.json).")


def require_witch_profile(selection):
    """Require explicit Witch framing while retaining readable legacy preferences."""
    if (selection["backend"] == "native-core"
            and selection["framing"]["profile"] != "witch"):
        raise WitchCharacterError("Choose the Witch avatar profile before saving or starting.")
