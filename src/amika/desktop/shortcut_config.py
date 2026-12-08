"""Read the desktop companion's shortcut format for Windows registration."""

import json
from pathlib import Path

from amika.core.files import StorageError, read_bounded


CONFIG_FILE_ENV = 'DESKTOP_SHORTCUTS_PATH'
CONFIG_KEYS = {
    'microphone': ('toggleMuteMic', 'SHORTCUT_MUTE_MIC'),
    'edit': ('toggleEditMode', 'SHORTCUT_EDIT_MODE'),
    'visibility': ('toggleAvatarVisibility', 'SHORTCUT_HIDE_AVATAR'),
}
_MODIFIERS = (
    (2, 'Ctrl', ('ctrl', 'control', 'commandorcontrol', 'cmdorctrl')),
    (1, 'Alt', ('alt', 'option')),
    (4, 'Shift', ('shift',)),
    (8, 'Win', ('super', 'meta', 'win', 'windows')),
)
_MODIFIER_BITS = {alias: bit for bit, _, aliases in _MODIFIERS for alias in aliases}
_KEYS = {
    'backspace': (0x08, 'Backspace'), 'tab': (0x09, 'Tab'),
    'enter': (0x0D, 'Enter'), 'escape': (0x1B, 'Esc'),
    'space': (0x20, 'Space'), 'pageup': (0x21, 'PageUp'), 'pagedown': (0x22, 'PageDown'),
    'end': (0x23, 'End'), 'home': (0x24, 'Home'), 'left': (0x25, 'Left'), 'up': (0x26, 'Up'),
    'right': (0x27, 'Right'), 'down': (0x28, 'Down'), 'printscreen': (0x2C, 'PrintScreen'),
    'insert': (0x2D, 'Insert'), 'delete': (0x2E, 'Delete'),
    'nummult': (0x6A, 'NumMult'), 'numadd': (0x6B, 'NumAdd'), 'numsub': (0x6D, 'NumSub'),
    'numdec': (0x6E, 'NumDec'), 'numdiv': (0x6F, 'NumDiv'),
    'volumemute': (0xAD, 'VolumeMute'), 'volumedown': (0xAE, 'VolumeDown'),
    'volumeup': (0xAF, 'VolumeUp'), 'medianexttrack': (0xB0, 'MediaNextTrack'),
    'mediaprevioustrack': (0xB1, 'MediaPreviousTrack'), 'mediastop': (0xB2, 'MediaStop'),
    'mediaplaypause': (0xB3, 'MediaPlayPause'),
}
_KEYS.update({key: (ord(key.upper()), key.upper()) for key in 'abcdefghijklmnopqrstuvwxyz0123456789'})
_KEYS.update({f'f{index}': (0x6F + index, f'F{index}') for index in range(1, 25)})
_KEYS.update({f'num{index}': (0x60 + index, f'Num{index}') for index in range(10)})
_KEYS.update({alias: _KEYS[key] for alias, key in {
    'return': 'enter', 'esc': 'escape', 'pgup': 'pageup', 'pgdn': 'pagedown',
    'ins': 'insert', 'del': 'delete', 'arrowleft': 'left', 'arrowright': 'right',
    'arrowup': 'up', 'arrowdown': 'down',
}.items()})


def parse_binding(value):
    if type(value) is not str or not 1 <= len(value) <= 128 or not value.isascii():
        return None
    *prefix, key_name = (part.strip().lower() for part in value.split('+'))
    key = _KEYS.get(key_name)
    if key is None:
        return None
    modifiers = 0
    for part in prefix:
        bit = _MODIFIER_BITS.get(part)
        if bit is None or modifiers & bit:
            return None
        modifiers |= bit
    code, name = key
    label = '+'.join([*(display for bit, display, _ in _MODIFIERS if modifiers & bit), name])
    return modifiers, code, label


BINDINGS = {command: tuple(map(parse_binding, values)) for command, values in {
    'microphone': ('Ctrl+Alt+Shift+M', 'Ctrl+Alt+Shift+F9', 'Ctrl+Alt+Shift+F10'),
    'edit': ('Ctrl+Alt+E', 'Ctrl+Alt+Shift+E', 'Ctrl+Alt+Shift+F11'),
    'visibility': ('Ctrl+Alt+H', 'Ctrl+Alt+Shift+H', 'Ctrl+Alt+Shift+F12'),
}.items()}


def _read_config(root, override):
    try:
        path = (Path(override) if override else root / 'shortcuts.json').resolve(strict=True)
        if (not override and path.parent != root) or not path.is_file():
            return {}
        raw = read_bounded(path, 16 * 1024)
        value = json.loads(raw.decode('utf-8-sig')) if raw is not None else None
        return value if type(value) is dict else {}
    except (StorageError, OSError, ValueError, RuntimeError, RecursionError):
        return {}


def load_bindings(root, environment):
    configured = _read_config(root, environment.get(CONFIG_FILE_ENV))
    result = {}
    for command, (field, env_key) in CONFIG_KEYS.items():
        row = configured.get(field)
        row = row if type(row) is dict else {}
        default, *fallbacks = BINDINGS[command]
        preferred = parse_binding(environment.get(env_key)) or parse_binding(row.get('preferred')) or default
        alternative = row.get('fallbacks')
        if type(alternative) is list and all(type(item) is str and item.strip() for item in alternative):
            fallbacks = [parsed for item in alternative[:32] if (parsed := parse_binding(item)) is not None]
        result[command] = (preferred, *fallbacks)
    return result
