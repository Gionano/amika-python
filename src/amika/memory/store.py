"""Explicit version 2 originals, transactions, forgetting and vector files.

All I/O is synchronous and belongs on the owning service worker, never Qt's
thread. Construction and the cached ``state`` property perform no filesystem I/O.
"""

from contextlib import contextmanager, ExitStack
from copy import deepcopy
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
import sys
import threading
import time
from uuid import uuid4

from amika.core.files import StorageError, _process_is_dead
from amika.settings.secrets import dpapi
from .errors import MemoryError


MAX_STATE_BYTES = 64 * 1024 * 1024
MAX_EVENT_BYTES = 512 * 1024
MAX_LEGACY_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 65536
_VECTOR_FILE = re.compile(r'vectors-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.f32\Z')
_DOCUMENT_ID = re.compile(r'[A-Za-z0-9_.:-]{1,256}(?:#[0-9]{1,12})?\Z')
_PARENT_ID = re.compile(r'[A-Za-z0-9_.:-]{1,256}\Z')
_SHA256 = re.compile(r'[0-9a-f]{64}\Z')
_JOURNAL_MAGIC = b'AMIKA-MEMORY-TRANSACTION\x00\x01'
_OWNER_MAGIC = b'AMIKA-MEMORY-FILE\x00\x01'
_COMMIT_MAGIC = b'AMIKA-MEMORY-COMMIT\x00\x01'
MAX_JOURNAL_BYTES = MAX_STATE_BYTES * 2 + 65536


def digest(value):
    if type(value) is str:
        value = value.encode('utf-8')
    return hashlib.sha256(value).hexdigest()


def safe_id(value):
    return type(value) is str and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value) is not None


def _matches(pattern, value):
    return (type(value) is str and (pattern is not _DOCUMENT_ID or len(value) <= 256)
            and pattern.fullmatch(value) is not None)


def _integer(value, minimum=0):
    return type(value) is int and minimum <= value <= 2**53 - 1


def _native_identity(value):
    return (type(value) is list and len(value) == 2
            and all(type(item) is int and 0 <= item < 2**64 for item in value))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _text(value, limit=65536):
    if type(value) is not str:
        return False
    try:
        return len(value.encode('utf-16-le')) // 2 <= limit
    except UnicodeError:
        return False


def _json_bytes(value, limit):
    try:
        result = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise MemoryError('INVALID_MEMORY', 400) from None
    if len(result) > limit:
        raise MemoryError('INVALID_MEMORY', 400)
    return result


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError()
        result[key] = value
    return result


def _parse(data, code='MEMORY_CORRUPT'):
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=_unique_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise MemoryError(code) from None


def new_state(now):
    if not _number(now):
        raise MemoryError('INVALID_MEMORY', 400)
    return {'version': 2, 'revision': 0, 'generation': str(uuid4()), 'createdAt': now,
        'lastSeen': None, 'migrationComplete': True, 'legacyHash': None,
        'profile': {'userName': '', 'nickname': 'sayang', 'legacy': False},
        'eventIds': [], 'facts': [], 'episodes': [], 'jobs': [], 'tombstones': [],
        'vectors': None, 'sequence': 0, 'purgeLegacy': False}


def validate_event(value):
    if (type(value) is not dict or not safe_id(value.get('id'))
            or not _number(value.get('timestamp')) or not _text(value.get('userText'))
            or not _text(value.get('assistantText')) or not value['assistantText'].strip()
            or not _text(value.get('origin'), 80) or not value['origin']
            or value['origin'] != 'conversation' and value['userText']
            or any(not _text(value.get(key, ''), 512) for key in ('sessionId', 'turnId', 'speechId'))
            or 'sequence' in value and not _integer(value['sequence'])):
        raise MemoryError('INVALID_MEMORY', 400)
    _json_bytes(value, MAX_EVENT_BYTES)
    return value


def _validate_state(value):
    try:
        if (type(value) is not dict or type(value.get('version')) is not int or value['version'] != 2
                or not _integer(value.get('revision')) or not safe_id(value.get('generation'))
                or not _integer(value.get('sequence', 0)) or not _number(value.get('createdAt'))
                or value.get('lastSeen') is not None and not _number(value['lastSeen'])
                or type(value.get('profile')) is not dict):
            raise ValueError()
        for name in ('eventIds', 'tombstones'):
            rows = value.get(name)
            if (type(rows) is not list or len(rows) > MAX_RECORDS
                    or any(not safe_id(row) for row in rows) or len(set(rows)) != len(rows)):
                raise ValueError()
        if set(value['eventIds']) & set(value['tombstones']):
            raise ValueError()
        for name in ('facts', 'episodes', 'jobs'):
            rows = value.get(name)
            if (type(rows) is not list or len(rows) > MAX_RECORDS
                    or any(type(row) is not dict or not safe_id(row.get('id')) for row in rows)
                    or len({row['id'] for row in rows}) != len(rows)):
                raise ValueError()
            for row in rows:
                sources = row.get('sourceIds', [])
                if type(sources) is not list or any(not safe_id(item) for item in sources):
                    raise ValueError()
        for row in value['jobs']:
            if (row.get('type') not in ('extract', 'embed', 'reindex')
                    or row.get('state') not in ('queued', 'running', 'retry', 'complete', 'failed')
                    or not _integer(row.get('attempt')) or not _number(row.get('dueAt'))
                    or not safe_id(row.get('generation'))):
                raise ValueError()
        if (not _text(value['profile'].get('userName', ''), 4096)
                or not _text(value['profile'].get('nickname', 'sayang'), 4096)):
            raise ValueError()
        _json_bytes(value, MAX_STATE_BYTES)
    except (ValueError, TypeError, KeyError, MemoryError):
        raise MemoryError('MEMORY_CORRUPT') from None
    return value


class _Information(ctypes.Structure):
    _fields_ = [('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
        ('accessed', wintypes.FILETIME), ('written', wintypes.FILETIME),
        ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD), ('size_low', wintypes.DWORD),
        ('links', wintypes.DWORD), ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]


def _api():
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Information)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    api.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    api.SetFileInformationByHandle.restype = wintypes.BOOL
    return api


class _NativeHandle:
    def __init__(self, api, handle):
        self.api, self.handle, self.closed = api, handle, False

    def close(self):
        if self.closed:
            return True
        if not self.api.CloseHandle(self.handle):
            return False
        self.closed = True
        return True


@contextmanager
def _directory(path):
    if os.name == 'nt':
        api = _api()
        handle = api.CreateFileW(str(path), 0x1 | 0x80, 0x1, None, 3, 0x00200000 | 0x02000000, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            if ctypes.get_last_error() in (2, 3):
                raise FileNotFoundError()
            raise MemoryError('MEMORY_STORAGE')
        owner = _NativeHandle(api, handle)
        try:
            info = _Information()
            if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                    or not info.attributes & 0x10 or info.attributes & 0x400):
                raise MemoryError('MEMORY_STORAGE')
            yield owner
        finally:
            if not owner.close():
                previous = sys.exception()
                retained = getattr(previous, 'retained_owners', ())
                raise MemoryError('MEMORY_STORAGE', retained_owners=(*retained, owner))
    else:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0))
        try:
            if not stat.S_ISDIR(os.fstat(descriptor).st_mode) or path.is_symlink():
                raise MemoryError('MEMORY_STORAGE')
            yield descriptor
        finally:
            os.close(descriptor)


@contextmanager
def _tree(path, *, create=False):
    with ExitStack() as stack:
        for node in (*reversed(path.parents), path):
            try:
                stack.enter_context(_directory(node))
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    node.mkdir(exist_ok=False)
                except FileExistsError:
                    pass
                stack.enter_context(_directory(node))
        yield


@contextmanager
def _plain(path, *, create=False, delete=False, write=False):
    if os.name == 'nt':
        import msvcrt
        api = _api()
        access = 0x80000000 | (0x40000000 if create or write else 0) | (0x10000 if delete else 0)
        handle = api.CreateFileW(str(path), access, 0x1, None, 1 if create else 3, 0x00200000, None)
        if handle is None or handle == ctypes.c_void_p(-1).value:
            error = ctypes.get_last_error()
            if error in (2, 3):
                raise FileNotFoundError()
            if error in (80, 183):
                raise FileExistsError()
            raise MemoryError('MEMORY_STORAGE')
        owner = _NativeHandle(api, handle)
        try:
            info = _Information()
            if (not api.GetFileInformationByHandle(handle, ctypes.byref(info))
                    or info.attributes & (0x10 | 0x400) or info.links != 1):
                raise MemoryError('MEMORY_CORRUPT')
            flags = os.O_BINARY | (os.O_RDWR if create or write else os.O_RDONLY)
            descriptor = msvcrt.open_osfhandle(handle, flags)
            owner.closed = True  # Ownership is transferred to the Python descriptor.
            with os.fdopen(descriptor, 'r+b' if create or write else 'rb') as stream:
                yield stream, (api, handle)
        finally:
            if not owner.close():
                raise MemoryError('MEMORY_STORAGE', retained_owners=(owner,))
    else:
        flags = (os.O_RDWR | os.O_CREAT | os.O_EXCL if create else os.O_RDWR if write else os.O_RDONLY) | getattr(os, 'O_NOFOLLOW', 0)
        descriptor = os.open(path, flags, 0o600)
        with os.fdopen(descriptor, 'r+b' if create or write else 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or path.is_symlink():
                raise MemoryError('MEMORY_CORRUPT')
            yield stream, None


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _contents(stream, limit):
    before = os.fstat(stream.fileno())
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or not 0 <= before.st_size <= limit:
        raise MemoryError('MEMORY_CORRUPT')
    stream.seek(0)
    data = stream.read(limit + 1)
    if len(data) != before.st_size or _identity(before) != _identity(os.fstat(stream.fileno())):
        raise MemoryError('MEMORY_CORRUPT')
    return data


def _read(path, limit):
    try:
        with _plain(path) as (stream, _):
            return _contents(stream, limit)
    except FileNotFoundError:
        return None


def _delete(path, *, expected=None, expected_identity=None, limit=MAX_STATE_BYTES):
    try:
        with _plain(path, delete=True) as (stream, native):
            info = os.fstat(stream.fileno())
            if expected_identity is not None and (info.st_dev, info.st_ino) != expected_identity:
                raise MemoryError('MEMORY_STORAGE')
            if expected is not None and digest(_contents(stream, limit)) != expected:
                raise MemoryError('LEGACY_MEMORY_CHANGED', 409)
            if native is not None:
                api, handle = native
                disposition = ctypes.c_ubyte(1)
                if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), 1):
                    raise MemoryError('MEMORY_STORAGE')
            else:
                current = path.lstat()
                if (current.st_dev, current.st_ino) != (info.st_dev, info.st_ino):
                    raise MemoryError('MEMORY_STORAGE')
                path.unlink()
    except FileNotFoundError:
        pass


@contextmanager
def _lease(path):
    token = _json_bytes({'format': 1, 'pid': os.getpid(), 'token': uuid4().hex}, 1024)
    try:
        with _plain(path, create=True, delete=True) as (stream, native):
            stream.write(token)
            stream.flush()
            os.fsync(stream.fileno())
            try:
                yield
            finally:
                if _contents(stream, 1024) != token:
                    raise MemoryError('LOCK_UNKNOWN', 409)
                if native is not None:
                    api, handle = native
                    disposition = ctypes.c_ubyte(1)
                    if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), 1):
                        raise MemoryError('MEMORY_STORAGE')
                else:
                    info, current = os.fstat(stream.fileno()), path.lstat()
                    if (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino):
                        raise MemoryError('LOCK_UNKNOWN', 409)
                    path.unlink()
    except FileExistsError:
        raise MemoryError('LOCK_BUSY', 409) from None


def _normalize(vector, dimensions):
    if (type(vector) not in (list, tuple) or len(vector) != dimensions
            or any(not _number(value) for value in vector)):
        raise MemoryError('INVALID_EMBEDDING', 400)
    scale = max((abs(value) for value in vector), default=0)
    if not scale:
        raise MemoryError('INVALID_EMBEDDING', 400)
    norm = math.sqrt(sum((value / scale)**2 for value in vector))
    return [value / scale / norm for value in vector]


def _marker(value):
    if (type(value) is not dict or not _matches(_VECTOR_FILE, value.get('file'))
            or not _integer(value.get('dimensions'), 1) or value['dimensions'] > 8192
            or type(value.get('items')) is not list or len(value['items']) > MAX_RECORDS
            or not _matches(_SHA256, value.get('sha256'))):
        raise MemoryError('MEMORY_CORRUPT')
    for item in value['items']:
        if (type(item) is not dict or not _matches(_DOCUMENT_ID, item.get('id'))
                or not _matches(_PARENT_ID, item.get('parentId'))
                or not _matches(_SHA256, item.get('hash'))):
            raise MemoryError('MEMORY_CORRUPT')
    if len({item['id'] for item in value['items']}) != len(value['items']):
        raise MemoryError('MEMORY_CORRUPT')
    return value


class MemoryStore:
    def __init__(self, data_dir, *, now=None, extract_delay_ms=120000, journal_transform=None):
        selected = data_dir if isinstance(data_dir, (str, os.PathLike)) else getattr(data_dir, 'root', None)
        try:
            selected = Path(selected)
            if '..' in selected.parts or '\0' in str(selected):
                raise ValueError()
            self.data_dir = Path(os.path.abspath(selected))
        except (ValueError, TypeError):
            raise MemoryError('INVALID_MEMORY', 400) from None
        if not _number(extract_delay_ms) or extract_delay_ms < 0:
            raise MemoryError('INVALID_MEMORY', 400)
        self.root = self.data_dir / 'memory-v2'
        self.events_dir = self.root / 'events'
        self.state_path = self.root / 'state.json'
        self.backup_path = self.root / 'legacy-backup.json'
        self.journal_path, self.commit_path = self.root / 'state.txn', self.root / 'state.commit'
        self._transform = journal_transform or dpapi
        self.now = now or (lambda: time.time() * 1000)
        self.extract_delay_ms = extract_delay_ms
        self._state = self._transaction_state = None
        self._mutex = threading.RLock()
        self.retained_owners = []

    @property
    def state(self):
        if self._state is None:
            raise MemoryError('MEMORY_CLOSED', 409)
        return deepcopy(self._state)

    @contextmanager
    def _guard(self):
        try:
            with self._mutex, _tree(self.events_dir, create=True):
                yield
        except MemoryError as error:
            for owner in error.retained_owners:
                if not any(owner is previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)
            raise
        except (OSError, StorageError):
            raise MemoryError('MEMORY_STORAGE') from None

    def _root_identity(self):
        info = self.root.stat()
        return [info.st_dev, info.st_ino]

    def _protect(self, magic, data):
        try:
            return magic + self._transform('protect', data)
        except Exception:
            raise MemoryError('MEMORY_STORAGE') from None

    def _unprotect(self, magic, data):
        if type(data) is not bytes or not data.startswith(magic):
            raise MemoryError('MEMORY_CORRUPT')
        try:
            result = self._transform('unprotect', data[len(magic):])
            if type(result) is not bytes:
                raise ValueError()
            return result
        except Exception:
            raise MemoryError('MEMORY_CORRUPT') from None

    @staticmethod
    def _fill(stream, data):
        stream.seek(0)
        stream.truncate(0)
        for offset in range(0, len(data), 65536):
            if stream.write(data[offset:offset + 65536]) != len(data[offset:offset + 65536]):
                raise MemoryError('MEMORY_STORAGE')
        stream.flush()
        os.fsync(stream.fileno())

    def _exclusive_bytes(self, path, data):
        try:
            with _plain(path, create=True) as (stream, _):
                self._fill(stream, data)
        except FileExistsError:
            raise MemoryError('LOCK_BUSY', 409) from None

    def _owner_path(self, path):
        return path.with_name(path.name + '.owner')

    def _write(self, path, data, *, exclusive=False):
        if path == self.state_path and not exclusive:
            return self._publish_state(data)
        try:
            with _plain(path, create=True) as (stream, _):
                info = os.fstat(stream.fileno())
                claim = {'format': 1, 'root': self._root_identity(), 'file': path.relative_to(self.root).as_posix(),
                    'identity': [info.st_dev, info.st_ino], 'sha256': digest(data)}
                owner = self._protect(_OWNER_MAGIC, _json_bytes(claim, 4096))
                self._exclusive_bytes(self._owner_path(path), owner)
                self._fill(stream, data)
                return claim
        except FileExistsError:
            raise MemoryError('DUPLICATE_MEMORY_EVENT', 409) from None

    def _owner_claim(self, path):
        record = _read(self._owner_path(path), 8192)
        if record is None:
            return None, None
        claim = _parse(self._unprotect(_OWNER_MAGIC, record))
        if (type(claim) is not dict or claim.get('format') != 1 or claim.get('root') != self._root_identity()
                or claim.get('file') != path.relative_to(self.root).as_posix()
                or not _native_identity(claim.get('identity'))
                or not _matches(_SHA256, claim.get('sha256'))):
            raise MemoryError('MEMORY_CORRUPT')
        return claim, record

    def _owned(self, path, *, data=None):
        claim, _ = self._owner_claim(path)
        if claim is None:
            return None
        with _plain(path) as (stream, _):
            info = os.fstat(stream.fileno())
            if claim['identity'] != [info.st_dev, info.st_ino]:
                raise MemoryError('MEMORY_CORRUPT')
            if data is not None and digest(data) != claim['sha256']:
                raise MemoryError('MEMORY_CORRUPT')
        return claim

    def _journal(self, data):
        payload = self._unprotect(_JOURNAL_MAGIC, data)
        if len(payload) < 4:
            raise MemoryError('MEMORY_CORRUPT')
        length, = struct.unpack_from('<I', payload)
        if not 1 <= length <= 8192 or len(payload) < length + 4:
            raise MemoryError('MEMORY_CORRUPT')
        header = _parse(payload[4:4 + length])
        if (type(header) is not dict or header.get('format') != 1
                or header.get('root') != self._root_identity() or not safe_id(header.get('nonce'))
                or not _integer(header.get('oldLength')) or not _integer(header.get('newLength'))
                or not _integer(header.get('commitLength')) or header['commitLength'] > 8192
                or header.get('stateIdentity') is not None and not _native_identity(header['stateIdentity'])
                or header['oldLength'] > MAX_STATE_BYTES or not 1 <= header['newLength'] <= MAX_STATE_BYTES):
            raise MemoryError('MEMORY_CORRUPT')
        offset = 4 + length
        old = payload[offset:offset + header['oldLength']]
        offset += header['oldLength']
        new = payload[offset:offset + header['newLength']]
        offset += header['newLength']
        commit = payload[offset:offset + header['commitLength']]
        if (offset + header['commitLength'] != len(payload) or digest(new) != header.get('newHash')
                or (digest(old) if old else None) != header.get('oldHash')
                or digest(commit) != header.get('commitHash')):
            raise MemoryError('MEMORY_CORRUPT')
        new_state = _validate_state(_parse(new))
        old_state = _validate_state(_parse(old)) if old else None
        if (new_state['revision'] != header.get('newRevision')
                or new_state['generation'] != header.get('newGeneration')
                or old_state is not None and (old_state['revision'] != header.get('oldRevision')
                    or old_state['generation'] != header.get('oldGeneration')
                    or new_state['revision'] != old_state['revision'] + 1)):
            raise MemoryError('MEMORY_CORRUPT')
        self._commit(commit, expected=header)
        return header, old, new, commit

    def _commit(self, data, *, expected=None):
        record = _parse(self._unprotect(_COMMIT_MAGIC, data))
        if (type(record) is not dict or record.get('format') != 1 or record.get('root') != self._root_identity()
                or not safe_id(record.get('nonce')) or not _matches(_SHA256, record.get('newHash'))
                or not _integer(record.get('newRevision')) or not safe_id(record.get('newGeneration'))
                or record.get('stateIdentity') is not None and not _native_identity(record['stateIdentity'])):
            raise MemoryError('MEMORY_CORRUPT')
        if expected is not None and any(record.get(name) != expected.get(name)
                for name in ('nonce', 'newHash', 'newRevision', 'newGeneration', 'stateIdentity')):
            raise MemoryError('MEMORY_CORRUPT')
        return record

    def _state_identity(self):
        try:
            with _plain(self.state_path) as (stream, _):
                info = os.fstat(stream.fileno())
                return [info.st_dev, info.st_ino]
        except FileNotFoundError:
            return None

    def _write_state_bytes(self, data):
        create = not self.state_path.exists()
        if create:
            # The first state object's identity is authenticated before its
            # first byte, so recovery cannot adopt a replaced prefix file.
            self._write(self.state_path, data, exclusive=True)
            return
        with _plain(self.state_path, create=create, write=True) as (stream, _):
            self._fill(stream, data)

    def _recover_journal(self):
        journal = _read(self.journal_path, MAX_JOURNAL_BYTES)
        commit = _read(self.commit_path, 8192)
        if journal is None:
            if commit is not None:
                record = self._commit(commit)
                current = _read(self.state_path, MAX_STATE_BYTES)
                if (current is None or digest(current) != record['newHash']
                        or record.get('stateIdentity') is not None and self._state_identity() != record['stateIdentity']):
                    raise MemoryError('MEMORY_CORRUPT')
                if record.get('stateIdentity') is None:
                    claim = self._owned(self.state_path)
                    if claim is None or claim['sha256'] != record['newHash']:
                        raise MemoryError('MEMORY_CORRUPT')
                _delete(self.commit_path, expected=digest(commit), limit=8192)
            return
        header, old, new, expected_commit = self._journal(journal)
        current = _read(self.state_path, MAX_STATE_BYTES)
        if header.get('stateIdentity') is not None and self._state_identity() != header['stateIdentity']:
            raise MemoryError('MEMORY_CORRUPT')
        if header.get('stateIdentity') is None and current is not None:
            claim = self._owned(self.state_path)
            if claim is None or claim['sha256'] != header['newHash']:
                raise MemoryError('MEMORY_CORRUPT')
        committed = commit == expected_commit
        if commit is not None and not expected_commit.startswith(commit):
            raise MemoryError('MEMORY_CORRUPT')
        if committed:
            if current is None or digest(current) != header['newHash']:
                raise MemoryError('MEMORY_CORRUPT')
        else:
            if current is not None and current != old and not new.startswith(current):
                raise MemoryError('MEMORY_CORRUPT')
            if old:
                if current != old:
                    self._write_state_bytes(old)
            elif current is not None:
                _delete(self.state_path)
                _delete(self._owner_path(self.state_path))
        _delete(self.journal_path, expected=digest(journal), limit=MAX_JOURNAL_BYTES)
        if commit is not None:
            _delete(self.commit_path, expected=digest(commit), limit=8192)

    def _publish_state(self, data):
        old = _read(self.state_path, MAX_STATE_BYTES)
        old_state = _validate_state(_parse(old)) if old is not None else None
        candidate = _validate_state(_parse(data))
        nonce, identity = uuid4().hex, self._state_identity()
        header = {'format': 1, 'root': self._root_identity(), 'nonce': nonce, 'stateIdentity': identity,
            'oldHash': digest(old) if old else None, 'newHash': digest(data), 'oldLength': len(old or b''),
            'newLength': len(data), 'oldRevision': old_state['revision'] if old_state else None,
            'newRevision': candidate['revision'], 'oldGeneration': old_state['generation'] if old_state else None,
            'newGeneration': candidate['generation']}
        commit = self._protect(_COMMIT_MAGIC, _json_bytes({**header}, 8192))
        header['commitLength'], header['commitHash'] = len(commit), digest(commit)
        encoded_header = _json_bytes(header, 8192)
        journal = self._protect(_JOURNAL_MAGIC, struct.pack('<I', len(encoded_header)) + encoded_header + (old or b'') + data + commit)
        self._exclusive_bytes(self.journal_path, journal)
        try:
            self._write_state_bytes(data)
            self._exclusive_bytes(self.commit_path, commit)
        except Exception:
            self._recover_journal()
            raise
        _delete(self.journal_path, expected=digest(journal), limit=MAX_JOURNAL_BYTES)
        _delete(self.commit_path, expected=digest(commit), limit=8192)

    def _load(self):
        data = _read(self.state_path, MAX_STATE_BYTES)
        return _validate_state(_parse(data)) if data is not None else new_state(self.now())

    def transact(self, operation, *, expected_revision=None, expected_generation=None):
        if (not callable(operation) or expected_revision is not None and not _integer(expected_revision)
                or expected_generation is not None and not safe_id(expected_generation)):
            raise MemoryError('INVALID_MEMORY', 400)
        with self._guard(), _lease(self.state_path.with_name('state.json.lock')):
            self._recover_journal()
            state = self._load()
            if expected_revision is not None and expected_revision != state['revision']:
                raise MemoryError('CONFLICT', 409)
            if expected_generation is not None and expected_generation != state['generation']:
                raise MemoryError('MEMORY_STALE', 409)
            self._transaction_state = state
            try:
                result = operation(state)
                state['revision'] += 1
                _validate_state(state)
                self._write(self.state_path, _json_bytes(state, MAX_STATE_BYTES))
                self._state = deepcopy(state)
                return deepcopy(result)
            finally:
                self._transaction_state = None

    def open(self):
        def recover(state):
            known = set(state['eventIds'])
            names = list(self.events_dir.iterdir())
            if len(names) > MAX_RECORDS * 2:
                raise MemoryError('MEMORY_CORRUPT')
            for path in sorted(names):
                if path.suffix != '.json' or not safe_id(path.stem) or path.stem in state['tombstones']:
                    continue
                try:
                    data = _read(path, MAX_EVENT_BYTES)
                    if path.stem not in known and self._owned(path, data=data) is None:
                        continue
                    row = self.event(path.stem)
                except MemoryError as error:
                    if error.retained_owners or path.stem in known:
                        raise
                    continue
                if row is None or row['id'] != path.stem:
                    raise MemoryError('MEMORY_CORRUPT')
                state['sequence'] = max(state.get('sequence', 0), row.get('sequence', 0))
                if path.stem not in known:
                    state['eventIds'].append(path.stem)
                    known.add(path.stem)
                    state['jobs'].extend(self._jobs(path.stem, state['generation']))
            for identity in state['eventIds']:
                if self.event(identity) is None:
                    raise MemoryError('MEMORY_CORRUPT')
            state['migrationComplete'] = True
        self.transact(recover)
        with self._guard():
            self._cleanup(self._state)
        return self.state

    def refresh(self):
        with self._guard(), _lease(self.state_path.with_name('state.json.lock')):
            self._recover_journal()
            data = _read(self.state_path, MAX_STATE_BYTES)
            if data is None:
                raise MemoryError('MEMORY_CLOSED', 409)
            self._state = deepcopy(_validate_state(_parse(data)))
        return self.state

    def snapshot(self):
        return self.refresh()

    def event(self, identity):
        if not safe_id(identity):
            raise MemoryError('INVALID_MEMORY', 400)
        with self._guard():
            data = _read(self.events_dir / (identity + '.json'), MAX_EVENT_BYTES)
            if data is None:
                return None
            try:
                row = validate_event(_parse(data))
            except MemoryError:
                raise MemoryError('MEMORY_CORRUPT') from None
            if row['id'] != identity:
                raise MemoryError('MEMORY_CORRUPT')
            return deepcopy(row)

    def event_job(self, identity, kind, due_at, generation):
        if not safe_id(identity) or kind not in ('extract', 'embed') or not safe_id(generation) or not _number(due_at):
            raise MemoryError('INVALID_MEMORY', 400)
        return {'id': 'job_' + digest(kind + ':' + identity)[:32], 'type': kind,
            'sourceIds': [identity], 'state': 'queued', 'attempt': 0, 'dueAt': due_at,
            'createdAt': self.now(), 'generation': generation}

    def _jobs(self, identity, generation):
        return [self.event_job(identity, 'extract', self.now() + self.extract_delay_ms, generation),
                self.event_job(identity, 'embed', self.now(), generation)]

    def archive(self, event, *, expected_generation, expected_revision=None):
        if not safe_id(expected_generation):
            raise MemoryError('INVALID_MEMORY', 400)
        event = deepcopy(validate_event(deepcopy(event)))
        def publish(state):
            if event['id'] in state['tombstones']:
                raise MemoryError('MEMORY_STALE', 409)
            previous = self.event(event['id'])
            if previous is not None:
                def comparable(row):
                    return {key: value for key, value in row.items() if key != 'sequence'}
                if comparable(previous) != comparable(event):
                    raise MemoryError('DUPLICATE_MEMORY_EVENT', 409)
                if event['id'] not in state['eventIds']:
                    state['eventIds'].append(event['id'])
                    state['jobs'].extend(self._jobs(event['id'], state['generation']))
                return previous
            state['sequence'] = state.get('sequence', 0) + 1
            event['sequence'] = state['sequence']
            filename = self.events_dir / (event['id'] + '.json')
            # Publication of originals must precede their state and durable jobs.
            self._write(filename, _json_bytes(event, MAX_EVENT_BYTES), exclusive=True)
            state['eventIds'].append(event['id'])
            state['lastSeen'] = max(state.get('lastSeen') or 0, event['timestamp'])
            state['jobs'].extend(self._jobs(event['id'], state['generation']))
            return event
        return self.transact(publish, expected_revision=expected_revision, expected_generation=expected_generation)

    def _impact(self, state, identities, kind):
        if type(identities) is str:
            identities = [identities]
        if (type(identities) not in (list, tuple) or not 1 <= len(identities) <= MAX_RECORDS
                or any(not safe_id(identity) for identity in identities) or kind not in ('event', 'fact')):
            raise MemoryError('INVALID_MEMORY', 400)
        selected = set(identities)
        if kind == 'event':
            if not selected <= set(state['eventIds']):
                raise MemoryError('NOT_FOUND', 404)
            events = selected
        else:
            facts = [row for row in state['facts'] if row['id'] in selected]
            if len(facts) != len(selected):
                raise MemoryError('NOT_FOUND', 404)
            events = {identity for row in facts for identity in row.get('sourceIds', [])}
        fact_ids = {row['id'] for row in state['facts']
                    if kind == 'fact' and row['id'] in selected or events.intersection(row.get('sourceIds', []))}
        episode_ids = {row['id'] for row in state['episodes'] if events.intersection(row.get('sourceIds', []))}
        return {'kind': kind, 'ids': sorted(selected), 'revision': state['revision'],
            'eventIds': sorted(events), 'factIds': sorted(fact_ids), 'episodeIds': sorted(episode_ids),
            'eventCount': len(events), 'factCount': len(fact_ids), 'episodeCount': len(episode_ids)}

    def preview_delete(self, identities, *, kind='event'):
        return self._impact(self.refresh(), identities, kind)

    def forget(self, identities=(), *, expected_revision, clear=False, kind='event'):
        if not _integer(expected_revision) or type(clear) is not bool:
            raise MemoryError('INVALID_MEMORY', 400)
        def publish(state):
            impact = ({'kind': 'clear', 'ids': [], 'revision': state['revision'],
                'eventIds': list(state['eventIds']), 'factIds': [row['id'] for row in state['facts']],
                'episodeIds': [row['id'] for row in state['episodes']], 'eventCount': len(state['eventIds']),
                'factCount': len(state['facts']), 'episodeCount': len(state['episodes'])}
                if clear else self._impact(state, identities, kind))
            events, facts, episodes = map(set, (impact['eventIds'], impact['factIds'], impact['episodeIds']))
            deleted = ({'event:' + identity for identity in events} | {'fact:' + identity for identity in facts}
                       | {'episode:' + identity for identity in episodes})
            rows = []
            marker = state.get('vectors')
            if not clear and marker:
                try:
                    rows = [row for row in self.read_vectors(marker) if row['parentId'] not in deleted]
                except MemoryError as error:
                    if error.retained_owners:
                        raise
                    # Rebuildable corrupt vectors cannot prevent forgetting originals.
            state['generation'] = str(uuid4())
            state['purgeLegacy'] = state['migrationComplete'] = True
            state['tombstones'] = sorted(set(state['tombstones']) | events)
            state['eventIds'] = [identity for identity in state['eventIds'] if identity not in events]
            state['facts'] = [row for row in state['facts'] if row['id'] not in facts]
            state['episodes'] = [row for row in state['episodes'] if row['id'] not in episodes]
            state['jobs'] = [row for row in state['jobs'] if not clear and row['type'] != 'reindex'
                            and not events.intersection(row.get('sourceIds', []))
                            and not deleted.intersection(row.get('documentIds', []))]
            for row in state['jobs']:
                row['generation'] = state['generation']
                if row['state'] == 'running':
                    row['state'] = 'queued'
                    row.pop('ownerPid', None)
            for row in state['facts']:
                for field, discarded in (('supersedes', facts), ('conflictsWith', facts), ('supersedesSourceIds', events)):
                    if field in row:
                        row[field] = [identity for identity in row[field] if identity not in discarded]
                if row.get('supersededBy') in facts:
                    row.pop('supersededBy')
                    row['status'] = ('uncertain' if row.get('conflictsWith') else
                        'legacy' if row.get('origin') == 'legacy' else 'manual' if row.get('origin') == 'manual'
                        else 'assistant_claim' if row.get('subject') == 'assistant' else 'active')
                if row.get('status') == 'uncertain' and not row.get('conflictsWith'):
                    row['status'] = 'manual' if row.get('origin') == 'manual' else 'active'
            if clear:
                state['lastSeen'] = None
                state['profile'] = {'userName': '', 'nickname': 'sayang', 'legacy': False}
            else:
                self._project_profile(state)
            self.publish_vectors(state, rows, marker or {})
            return impact
        impact = self.transact(publish, expected_revision=expected_revision)
        with self._guard():
            self._cleanup(self._state)
        return {**impact, 'revision': self._state['revision'], 'generation': self._state['generation'], 'success': True}

    @staticmethod
    def _project_profile(state):
        for field, predicates in (('userName', ('name', 'user_name')), ('nickname', ('nickname',))):
            rows = [row for row in state['facts'] if str(row.get('subject', '')).casefold() == 'user'
                    and str(row.get('predicate', '')).casefold().replace(' ', '_').replace('-', '_') in predicates
                    and row.get('status') in ('active', 'legacy')]
            rows.sort(key=lambda row: (row.get('status') == 'active', row.get('timestamp', 0), row.get('sequence', 0)), reverse=True)
            state['profile'][field] = rows[0]['value'] if rows else 'sayang' if field == 'nickname' else ''
        state['profile']['legacy'] = any(row.get('origin') == 'legacy' and row.get('category') == 'profile' for row in state['facts'])

    def _cleanup(self, state):
        for identity in state['tombstones']:
            path = self.events_dir / (identity + '.json')
            data = _read(path, MAX_EVENT_BYTES)
            claim, owner = self._owner_claim(path)
            if data is not None:
                if claim is None:
                    raise MemoryError('MEMORY_CLEANUP_REQUIRED')
                self._owned(path)
                _delete(path, expected_identity=tuple(claim['identity']))
            if owner is not None:
                _delete(self._owner_path(path), expected=digest(owner), limit=8192)
        if state.get('purgeLegacy') and state.get('legacyHash') is not None:
            data = _read(self.backup_path, MAX_LEGACY_BYTES)
            if data is not None:
                claim = self._owned(self.backup_path)
                if claim is None:
                    raise MemoryError('MEMORY_CLEANUP_REQUIRED')
                _delete(self.backup_path, expected=state['legacyHash'],
                        expected_identity=tuple(claim['identity']), limit=MAX_LEGACY_BYTES)
            owner = _read(self._owner_path(self.backup_path), 8192)
            if owner is not None:
                self._owner_claim(self.backup_path)
                _delete(self._owner_path(self.backup_path), expected=digest(owner), limit=8192)
        active = state.get('vectors')
        active_file = active.get('file') if type(active) is dict else None
        for path in self.root.iterdir():
            if _VECTOR_FILE.fullmatch(path.name) and path.name != active_file:
                try:
                    claim = self._owned(path)
                except MemoryError as error:
                    if error.retained_owners:
                        raise
                    continue
                if claim is not None:
                    _delete(path, expected_identity=tuple(claim['identity']))
                    _delete(self._owner_path(path))

    def read_vectors(self, marker=None):
        with self._guard():
            marker = self._state.get('vectors') if marker is None and self._state is not None else marker
            if marker is None:
                return []
            marker = _marker(marker)
            data = _read(self.root / marker['file'], MAX_STATE_BYTES)
            expected = len(marker['items']) * marker['dimensions'] * 4
            if data is None or len(data) != expected or digest(data) != marker['sha256']:
                raise MemoryError('MEMORY_CORRUPT')
            result = []
            try:
                for index, item in enumerate(marker['items']):
                    vector = list(struct.unpack_from('<' + 'f' * marker['dimensions'], data, index * marker['dimensions'] * 4))
                    result.append({**deepcopy(item), 'vector': _normalize(vector, marker['dimensions'])})
            except (struct.error, MemoryError):
                raise MemoryError('MEMORY_CORRUPT') from None
            return result

    def publish_vectors(self, state, rows, metadata):
        if state is not self._transaction_state:
            raise MemoryError('INVALID_MEMORY', 400)
        if type(rows) not in (list, tuple) or len(rows) > MAX_RECORDS:
            raise MemoryError('INVALID_EMBEDDING', 400)
        if not rows:
            state['vectors'] = None
            return None
        if (type(metadata) is not dict or not _integer(metadata.get('dimensions'), 1)
                or metadata['dimensions'] > 8192 or not _text(metadata.get('model'), 512)
                or not metadata['model'] or not _text(metadata.get('providerFingerprint'), 512)
                or not metadata['providerFingerprint']
                or metadata.get('embeddingRevision') is not None and not _text(metadata['embeddingRevision'], 512)):
            raise MemoryError('INVALID_EMBEDDING', 400)
        items, values = [], bytearray()
        for row in rows:
            if type(row) is not dict:
                raise MemoryError('INVALID_EMBEDDING', 400)
            item = {key: deepcopy(value) for key, value in row.items() if key != 'vector'}
            if (not _matches(_DOCUMENT_ID, item.get('id')) or not _matches(_PARENT_ID, item.get('parentId'))
                    or not _matches(_SHA256, item.get('hash'))):
                raise MemoryError('INVALID_EMBEDDING', 400)
            vector = _normalize(row.get('vector'), metadata['dimensions'])
            values.extend(struct.pack('<' + 'f' * len(vector), *vector))
            if len(values) > MAX_STATE_BYTES:
                raise MemoryError('INVALID_EMBEDDING', 400)
            items.append(item)
        if len({item['id'] for item in items}) != len(items):
            raise MemoryError('INVALID_EMBEDDING', 400)
        filename = 'vectors-' + str(uuid4()) + '.f32'
        self._write(self.root / filename, bytes(values))
        marker = {**deepcopy(metadata), 'file': filename, 'sha256': digest(values), 'items': items}
        marker.setdefault('embeddingRevision', None)
        state['vectors'] = marker
        return deepcopy(marker)

    def write_vectors(self, rows, metadata, *, expected_generation, expected_revision=None):
        if not safe_id(expected_generation):
            raise MemoryError('INVALID_MEMORY', 400)
        result = self.transact(lambda state: self.publish_vectors(state, rows, metadata),
            expected_revision=expected_revision, expected_generation=expected_generation)
        with self._guard():
            self._cleanup(self._state)
        return result

    def import_legacy(self, selected, *, expected_revision):
        if not _integer(expected_revision):
            raise MemoryError('INVALID_MEMORY', 400)
        try:
            path = Path(selected)
            if not path.is_absolute() or '..' in path.parts or '\0' in str(path):
                raise ValueError()
        except (TypeError, ValueError):
            raise MemoryError('INVALID_MEMORY', 400) from None
        try:
            with _tree(path.parent), _plain(path) as (stream, _):
                data = _contents(stream, MAX_LEGACY_BYTES)
        except MemoryError as error:
            for owner in error.retained_owners:
                if not any(owner is previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)
            raise MemoryError('LEGACY_MEMORY_CORRUPT', retained_owners=error.retained_owners) from None
        except OSError:
            raise MemoryError('LEGACY_MEMORY_CORRUPT') from None
        legacy = _parse(data, 'LEGACY_MEMORY_CORRUPT')
        if type(legacy) is not dict or legacy.get('version') == 2:
            raise MemoryError('LEGACY_MEMORY_CORRUPT')
        profile = legacy.get('profile', {})
        if type(profile) is not dict or type(profile.get('facts', [])) is not list or type(legacy.get('episodes', [])) is not list:
            raise MemoryError('LEGACY_MEMORY_CORRUPT')
        def publish(state):
            if state.get('legacyHash') is not None or state.get('purgeLegacy') or any(state[name] for name in ('eventIds', 'facts', 'episodes', 'jobs')):
                raise MemoryError('IMPORT_NOT_EMPTY', 409)
            facts, episodes = [], []
            last_seen = legacy.get('lastSeen') if _number(legacy.get('lastSeen')) else None
            state['profile'] = {'userName': profile.get('userName', '') if _text(profile.get('userName', ''), 4096) else '',
                'nickname': profile.get('nickname', 'sayang') if _text(profile.get('nickname', 'sayang'), 4096) else 'sayang', 'legacy': True}
            for index, row in enumerate(profile.get('facts', [])):
                text = row if type(row) is str else row.get('text') if type(row) is dict else None
                if not _text(text, 4096) or not text.strip():
                    raise MemoryError('LEGACY_MEMORY_CORRUPT')
                category = row.get('category', 'legacy') if type(row) is dict else 'legacy'
                if not _text(category, 80):
                    raise MemoryError('LEGACY_MEMORY_CORRUPT')
                created_at = row.get('createdAt') if type(row) is dict else None
                timestamp = self._legacy_timestamp(created_at, last_seen or 0)
                facts.append({'id': 'legacy_' + digest(str(index) + ':' + text)[:32], 'text': text.strip(),
                    'subject': 'user', 'predicate': category, 'value': text.strip(), 'category': category,
                    'origin': 'legacy', 'status': 'legacy', 'quotes': [], 'sourceIds': [], 'timestamp': timestamp,
                    'createdAt': created_at})
            for field, predicate in (('userName', 'name'), ('nickname', 'nickname')):
                value = state['profile'][field]
                if value and not (field == 'nickname' and value == 'sayang'):
                    facts.append({'id': 'legacy_profile_' + field, 'text': predicate + ': ' + value,
                        'subject': 'user', 'predicate': predicate, 'value': value, 'category': 'profile',
                        'origin': 'legacy', 'status': 'legacy', 'quotes': [], 'sourceIds': [],
                        'timestamp': last_seen or 0, 'createdAt': None})
            for index, row in enumerate(legacy.get('episodes', [])):
                if type(row) is not dict or not _text(row.get('summary'), 4096) or not row['summary'].strip():
                    raise MemoryError('LEGACY_MEMORY_CORRUPT')
                topic, date = row.get('topic', ''), row.get('date', '')
                if not _text(topic, 4096) or not _text(date, 512):
                    raise MemoryError('LEGACY_MEMORY_CORRUPT')
                episodes.append({'id': 'episode_' + digest(str(index) + ':' + row['summary'])[:32],
                    'summary': row['summary'], 'topic': topic, 'date': date,
                    'timestamp': row.get('timestamp') if _number(row.get('timestamp')) else last_seen or 0,
                    'origin': 'legacy', 'status': 'legacy', 'quotes': [], 'sourceIds': []})
            if len(facts) > MAX_RECORDS or len(episodes) > MAX_RECORDS:
                raise MemoryError('LEGACY_MEMORY_CORRUPT')
            state['facts'], state['episodes'], state['lastSeen'] = facts, episodes, last_seen
            state['legacyHash'] = digest(data)
            state['migrationComplete'] = True
            _validate_state(state)
            previous = _read(self.backup_path, MAX_LEGACY_BYTES)
            if previous is not None and previous != data:
                raise MemoryError('LEGACY_MEMORY_CHANGED', 409)
            if previous is None:
                self._write(self.backup_path, data)
            return {'legacyHash': state['legacyHash'], 'factCount': len(facts), 'episodeCount': len(episodes)}
        result = self.transact(publish, expected_revision=expected_revision)
        return {**result, 'revision': self._state['revision'], 'generation': self._state['generation']}

    @staticmethod
    def _legacy_timestamp(value, fallback):
        if type(value) is str:
            try:
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                return parsed.timestamp() * 1000
            except ValueError:
                pass
        return fallback

    @contextmanager
    def worker_lease(self):
        try:
            # The manager lease outlives individual calls and may cross service
            # threads. It must not retain this store's per-transaction RLock.
            with _tree(self.events_dir, create=True), _lease(self.root / 'worker.lock'):
                yield
        except MemoryError as error:
            for owner in error.retained_owners:
                if not any(owner is previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)
            raise
        except (OSError, StorageError):
            raise MemoryError('MEMORY_STORAGE') from None

    def _recover_lock(self, filename):
        with self._guard():
            data = _read(filename, 1024)
            if data is None:
                return False
            try:
                owner = _parse(data, 'LOCK_UNKNOWN')
                if (type(owner) is not dict or set(owner) != {'format', 'pid', 'token'} or owner['format'] != 1
                        or not _integer(owner['pid'], 1) or owner['pid'] >= 2**32
                        or type(owner['token']) is not str or not re.fullmatch(r'[0-9a-f]{32}', owner['token'])):
                    raise ValueError()
                if not _process_is_dead(owner['pid']):
                    raise MemoryError('LOCK_BUSY', 409)
            except (ValueError, StorageError):
                raise MemoryError('LOCK_UNKNOWN', 409) from None
            with _lease(filename.with_name(filename.name + '.recovery')):
                if not _process_is_dead(owner['pid']):
                    raise MemoryError('LOCK_BUSY', 409)
                _delete(filename, expected=digest(data), limit=1024)
            return True

    def recover_lock(self):
        return self._recover_lock(self.root / 'state.json.lock')

    def recover_worker_lock(self):
        return self._recover_lock(self.root / 'worker.lock')
