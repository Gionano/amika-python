"""Bounded, value-free exception records for the windowed desktop launcher."""

import builtins
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from queue import Full, Queue
import re
import stat
import sys
import threading
import time

from amika import __version__


_LIMIT = 64 * 1024
_EXCEPTIONS = {value: value.__name__ for value in vars(builtins).values()
               if isinstance(value, type) and issubclass(value, BaseException)}


def _locations(traceback):
    # Never format an exception, inspect locals, read source lines or save paths.
    locations = deque(maxlen=12)
    while traceback is not None:
        frame = traceback.tb_frame
        module = frame.f_globals.get('__name__')
        if (type(module) is str and module != __name__ and len(module) <= 100
                and re.fullmatch(r'amika(?:[.][a-zA-Z_][a-zA-Z_0-9]*)*', module)
                and getattr(sys.modules.get(module), '__dict__', None) is frame.f_globals):
            locations.append(f'{module}:{traceback.tb_lineno}')
        traceback = traceback.tb_next
    return tuple(locations)


def _plain(path, *, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return 0
    if (getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) if directory else
                    stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise OSError('Invalid diagnostic destination.')
    return info.st_size


def _append(root, data):
    directory = root / 'logs'
    path = directory / 'crash.jsonl'
    backup = directory / 'crash.previous.jsonl'
    _plain(root, directory=True)
    _plain(directory, directory=True)
    directory.mkdir(parents=True, exist_ok=True)
    if _plain(path) + len(data) > _LIMIT:
        _plain(backup)
        os.replace(path, backup)
    with path.open('ab') as output:
        output.write(data)


def _write_records(root, records):
    last_seen = {}
    while (record := records.get()) is not None:
        try:
            now = time.monotonic()
            if now - last_seen.get(record, -float('inf')) < 30:
                continue
            if len(last_seen) >= 64:
                last_seen.pop(next(iter(last_seen)))
            last_seen[record] = now
            source, kind, frames = record
            data = {'utc': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                    'version': __version__, 'source': source, 'exception': kind, 'frames': frames}
            _append(root, (json.dumps(data) + '\n').encode('ascii'))
        except (OSError, ValueError, RuntimeError):
            # A full disk or unavailable folder must not trigger recursive errors.
            continue


@contextmanager
def desktop_diagnostics(paths):
    """Install hooks for one GUI lifetime. Only sanitized records leave the caller."""
    records = Queue(maxsize=32)
    writer = threading.Thread(target=_write_records, args=(paths.root, records),
                              daemon=True, name='amika-diagnostics')
    writer.start()

    def record(source, error_type, traceback):
        if error_type in (SystemExit, KeyboardInterrupt):
            return
        try:
            records.put_nowait((source, _EXCEPTIONS.get(error_type, 'Exception'), _locations(traceback)))
        except (Full, TypeError, RuntimeError):
            pass

    original = sys.excepthook, threading.excepthook, sys.unraisablehook
    sys.excepthook = lambda kind, _value, tb: record('gui', kind, tb)
    threading.excepthook = lambda args: record('thread', args.exc_type, args.exc_traceback)
    sys.unraisablehook = lambda args: record('unraisable', args.exc_type, args.exc_traceback)
    try:
        yield
    except Exception as error:
        record('launcher', type(error), error.__traceback__)
        raise
    finally:
        sys.excepthook, threading.excepthook, sys.unraisablehook = original
        try:
            records.put(None, timeout=0.25)
        except Full:
            pass
        writer.join(timeout=1.0)
