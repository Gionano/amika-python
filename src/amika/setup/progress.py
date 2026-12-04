"""Persist completed prototype setup steps without importing existing user data."""

import json

STEP_NAMES = ('language', 'avatar', 'chat', 'voice', 'hearing', 'vision', 'pap', 'memory', 'privacy', 'start')
REQUIRED_SETUP_STEPS = frozenset(('language', 'avatar', 'chat', 'privacy'))
PROGRESS_LIMIT = 16 * 1024


def _default_progress():
    return {"schemaVersion": 1, "language": "id", "avatarPath": "", "completedSteps": []}


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate setup progress fields.")
        result[key] = value
    return result


def _decode_progress(raw):
    """Decode the legacy receipt without reading or acquiring another lock."""
    if raw is None:
        return _default_progress()
    try:
        value = json.loads(raw, object_pairs_hook=_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        if (type(value) is not dict or set(value) !=
                {"schemaVersion", "language", "avatarPath", "completedSteps"}
                or type(value["schemaVersion"]) is not int or value["schemaVersion"] != 1
                or value["language"] not in ("id", "en")
                or type(value["avatarPath"]) is not str
                or len(value["avatarPath"]) > 4096
                or "\0" in value["avatarPath"]
                or type(value["completedSteps"]) is not list
                or any(type(step) is not str or step not in STEP_NAMES
                       for step in value["completedSteps"])
                or len(set(value["completedSteps"])) != len(value["completedSteps"])):
            raise ValueError()
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ValueError("Setup progress is invalid. Preserve the file and recover explicitly.") from None
    return value


def _encode_progress(value):
    data = json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    _decode_progress(data)
    if len(data) > PROGRESS_LIMIT:
        raise ValueError("Setup progress exceeds its limit.")
    return data


class SetupProgress:
    def __init__(self, paths):
        self.path = paths.root / "setup-progress.json"

    def read(self):
        from amika.avatar.selection_store import read_setup_progress
        return read_setup_progress(self.path.parent)

    def invalidate(self, *steps):
        if any(step not in STEP_NAMES for step in steps):
            raise ValueError("Unknown setup step.")
        from amika.avatar.selection_store import update_setup_progress
        return update_setup_progress(self.path.parent, invalidate=steps)

    def complete(self, step, **values):
        if step not in STEP_NAMES or set(values) - {"language", "avatarPath"}:
            raise ValueError("Unknown setup step or field.")
        if "language" in values and values["language"] not in ("id", "en"):
            raise ValueError("Unsupported language.")
        if "avatarPath" in values and (not isinstance(values["avatarPath"], str)
                                      or len(values["avatarPath"]) > 4096):
            raise ValueError("Invalid avatar path.")
        from amika.avatar.selection_store import update_setup_progress
        return update_setup_progress(self.path.parent, complete=step, values=values)
