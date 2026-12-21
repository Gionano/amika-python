"""Persist logical Witch bounds relative to a monitor's available area."""

from hashlib import sha256
import json
import re
import time

from amika.core.files import StorageError, atomic_write, read_bounded, recover_writer_lock, writer_lock
from .display import MAX_MONITORS, DisplayError, _application, _qt_rectangle, _rectangle, _screens, plan_placement


_TOKEN = re.compile(r"[0-9a-f]{64}\Z")
_LIMIT = 16 * 1024


def monitors():
    """Identify display outputs on Qt's thread without retaining raw identifiers."""
    app = _application(None)
    primary = app.primaryScreen()
    screens = _screens(app)
    serials = [(screen.manufacturer(), screen.model(), screen.serialNumber()) for screen in screens]
    result = {}
    primary_key = None
    for screen, hardware in zip(screens, serials):
        key = ('hardware', *hardware) if hardware[-1] and serials.count(hardware) == 1 else ('output', screen.name())
        token = sha256(json.dumps(key, ensure_ascii=True).encode('ascii')).hexdigest()
        if token in result:
            raise DisplayError('ambiguous_display_identity')
        result[token] = _qt_rectangle(screen.geometry())
        if screen == primary:
            primary_key = token
    return result, primary_key


def capture_placement(geometry, areas):
    x, y, width, height = _rectangle(geometry, avatar=True)
    largest, selected = 0, None
    for key, (left, top, wide, high) in areas.items():
        overlap = max(0, min(x + width, left + wide) - max(x, left)) * max(
            0, min(y + height, top + high) - max(y, top))
        if overlap > largest:
            largest, selected = overlap, key
    if selected is None:
        return None
    left, top, _, _ = areas[selected]
    return selected, (x - left, y - top, width, height)


def restore_placement(saved, areas, primary):
    last, records = saved
    if last is None or not areas:
        return None
    target = last if last in areas else primary if primary in areas else next(iter(areas))
    left, top, wide, high = areas[target]
    x, y, width, height = records.get(target, records[last])
    if min(wide, high) < 64:
        return None
    if target not in records:
        if width > wide or height > high:
            if wide * height <= high * width:
                width, height = wide, max(64, height * wide // width)
            else:
                width, height = max(64, width * high // height), high
        x, y = wide - width, high - height
        return list(plan_placement((left + x, top + y, width, height), areas[target]))
    return list(_rectangle((left + x, top + y, width, height), avatar=True))


def _validate(last, records):
    if (type(records) is not dict or len(records) > MAX_MONITORS
            or type(last) is not str or last not in records):
        raise ValueError('Invalid avatar placement record.')
    for key, bounds in records.items():
        if type(key) is not str or not _TOKEN.fullmatch(key):
            raise ValueError('Invalid display identifier.')
        _rectangle(bounds, avatar=True)
    return last, records


def read_placement(path):
    raw = read_bounded(path, _LIMIT)
    if raw is None:
        return None, {}
    value = json.loads(raw)
    if (type(value) is not dict or set(value) != {'version', 'last', 'monitors'}
            or type(value['version']) is not int or value['version'] != 1):
        raise ValueError('Invalid avatar placement document.')
    return _validate(value['last'], value['monitors'])


def save_placements(path, updates):
    """Merge admitted changes with other writers' monitor records."""
    last = next(reversed(updates))
    _validate(last, updates)
    deadline = time.monotonic() + .20
    while True:
        try:
            with writer_lock(path):
                _, records = read_placement(path)
                for key, bounds in updates.items():
                    records.pop(key, None)
                    records[key] = bounds
                records = dict(list(records.items())[-MAX_MONITORS:])
                document = {'version': 1, 'last': last, 'monitors': records}
                atomic_write(path, json.dumps(document, separators=(',', ':')).encode('ascii'))
            return
        except StorageError as error:
            if error.code != 'LOCK_BUSY' or time.monotonic() >= deadline:
                raise
            try:
                recover_writer_lock(path)
            except StorageError:
                pass
            time.sleep(.02)
