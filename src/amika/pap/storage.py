"""Pinned native storage, durable quota snapshots and owned image publication."""

import base64
from contextlib import ExitStack, contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
from uuid import uuid4

from amika.core.files import StorageError, _process_is_dead
from amika.memory.errors import MemoryError
from amika.memory.store import _tree, _plain, _contents, _read, _lease, _delete
from amika.settings.secrets import dpapi
from .contracts import ImageOutput, ImageResult, PapError

MAX_STATE = 1024 * 1024
MAX_IMAGE = 32 * 1024 * 1024
_STATE = re.compile(r'state-(\d{12})-([a-f0-9]{32})\.json\Z')
_TOKEN = re.compile(r'[a-f0-9]{32}\.(png|jpg|webp)\Z')
_JOB = re.compile(r'[A-Za-z0-9_-]{1,100}\Z')
_DEVICE_NAME = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:[. ]|$)', re.I)
_MAGIC = b'AMIKA-PAP-OWNERSHIP-1\0'


def _application_root(paths):
    # pathlib.Path.root is the drive root, not an application-data directory.
    value = paths if isinstance(paths, (str, os.PathLike)) else paths.root
    root = Path(value).absolute()
    if root == Path(root.anchor) or '..' in root.parts:
        raise PapError('BAD_REQUEST')
    return root


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _pairs(values):
    result = {}
    for key, value in values:
        if key in result:
            raise ValueError('duplicate')
        result[key] = value
    return result


def _decode(data):
    try:
        return json.loads(data, object_pairs_hook=_pairs,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise PapError('STORAGE') from None


def _identity(path_or_stream):
    info = (os.fstat(path_or_stream.fileno()) if hasattr(path_or_stream, 'fileno')
            else Path(path_or_stream).stat())
    return [info.st_dev, info.st_ino]


def _cleanup_errors(error, previous):
    """Retain chained cleanup owners without hiding an unowned disposal failure."""
    owners, unknown, seen = [], False, set()
    while error is not None and error is not previous and id(error) not in seen:
        seen.add(id(error))
        retained = getattr(error, 'owners', ()) or getattr(error, 'retained_owners', ())
        unknown = unknown or not retained
        for owner in retained:
            if not any(owner is existing for existing in owners):
                owners.append(owner)
        error = error.__cause__ or error.__context__
    return owners, unknown


@contextmanager
def _errors():
    try:
        yield
    except PapError:
        raise
    except MemoryError as error:
        owners = getattr(error, 'retained_owners', ())
        code = 'CLEANUP' if owners else 'BUSY' if error.code == 'LOCK_BUSY' else 'STORAGE'
        raise PapError(code, owners=owners) from None
    except (OSError, ValueError, TypeError, OverflowError):
        raise PapError('STORAGE') from None


def _ownership(root, path, stream, data, *, recover=False):
    value = {'version': 1, 'root': _identity(root), 'file': _identity(stream),
             'name': path.name, 'sha256': _hash(data)}
    if recover:
        value['data'] = base64.b64encode(data).decode('ascii')
    plaintext = _MAGIC + json.dumps(value, separators=(',', ':'), allow_nan=False).encode()
    try:
        return dpapi('protect', plaintext)
    except Exception:
        raise PapError('STORAGE') from None


def _verify(root, path, stream):
    protected = _read(path.with_name(path.name + '.owner'), MAX_STATE * 2)
    if not protected:
        raise PapError('STORAGE')
    try:
        plaintext = dpapi('unprotect', protected)
    except Exception:
        raise PapError('STORAGE') from None
    if not plaintext.startswith(_MAGIC):
        raise PapError('STORAGE')
    value = _decode(plaintext[len(_MAGIC):])
    if (not isinstance(value, dict) or value.get('version') != 1
            or value.get('root') != _identity(root) or value.get('file') != _identity(stream)
            or value.get('name') != path.name
            or not isinstance(value.get('sha256'), str)):
        raise PapError('STORAGE')
    return value


def _publish(root, path, data, *, recover=False):
    # Ownership includes the newly created file's actual native identity. Persist
    # it before content so an owned interrupted quota publication is recoverable.
    with _plain(path, create=True) as (stream, _):
        proof = _ownership(root, path, stream, data, recover=recover)
        with _plain(path.with_name(path.name + '.owner'), create=True) as (owner, _):
            owner.write(proof)
            owner.flush()
            os.fsync(owner.fileno())
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def _flush_bytes(stream, data):
    stream.write(data)
    stream.flush()
    os.fsync(stream.fileno())


def _save_new_image(target, data):
    """Keep the selected name exclusive and discard an incomplete write."""
    if os.name == 'nt':
        # Renaming a child through a pinned Windows directory can fail with
        # a sharing violation. Mark this exact file for deletion until commit.
        with _plain(target, create=True, delete=True) as (stream, (api, handle)):
            remove = ctypes.c_ubyte(1)
            if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(remove), ctypes.sizeof(remove)):
                raise PapError('STORAGE')
            _flush_bytes(stream, data)
            remove.value = 0
            if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(remove), ctypes.sizeof(remove)):
                raise PapError('STORAGE')
        return
    temporary = target.with_name('.amika-photo-' + uuid4().hex + '.tmp')
    identity = None
    try:
        with _plain(temporary, create=True) as (stream, _):
            identity = tuple(_identity(stream))
            _flush_bytes(stream, data)
        os.link(temporary, target, follow_symlinks=False)
    finally:
        if identity is not None:
            try:
                info = temporary.lstat()
            except FileNotFoundError:
                pass
            else:
                if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == identity:
                    temporary.unlink()


@contextmanager
def _writer_lease(path):
    """Recover only an unchanged native lock left by a proven dead writer."""
    with ExitStack() as stack:
        try:
            stack.enter_context(_lease(path))
        except MemoryError as error:
            if error.code != 'LOCK_BUSY':
                raise
            try:
                with ExitStack() as lock:
                    try:
                        stream, _ = lock.enter_context(_plain(path, delete=True))
                    except MemoryError as unavailable:
                        if unavailable.retained_owners:
                            raise
                        raise error from None  # A live writer excludes delete access.
                    raw = _contents(stream, 1024)
                    identity = tuple(_identity(stream))
                    owner = _decode(raw)
                    if (not isinstance(owner, dict) or set(owner) != {'format', 'pid', 'token'}
                            or type(owner['format']) is not int or owner['format'] != 1
                            or type(owner['token']) is not str
                            or not re.fullmatch(r'[a-f0-9]{32}', owner['token'])):
                        raise PapError('STORAGE')
                    if not _process_is_dead(owner['pid']):
                        raise PapError('BUSY')
                if not _process_is_dead(owner['pid']):
                    raise PapError('BUSY')
                _delete(path, expected=_hash(raw), expected_identity=identity, limit=1024)
            except FileNotFoundError:
                pass  # Another recovery won; exclusive creation still decides ownership.
            except StorageError:
                raise PapError('STORAGE') from None
            stack.enter_context(_lease(path))
        yield


def read_selected(path, max_bytes=MAX_IMAGE):
    """Read only a caller's explicitly selected regular file, never resolve links."""
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts or not 1 <= max_bytes <= MAX_IMAGE:
        raise PapError('BAD_REQUEST')
    with _errors(), _tree(path.parent):
        data = _read(path, max_bytes)
        if data is None:
            raise PapError('BAD_REQUEST')
        return data


def selected_json(path, max_bytes=256 * 1024):
    if Path(path).suffix.lower() != '.json':
        raise PapError('BAD_REQUEST')
    value = _decode(read_selected(path, max_bytes))
    if not isinstance(value, dict):
        raise PapError('BAD_REQUEST')
    return value


def inspect_image(data, mime=None):
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice
    from PySide6.QtGui import QImageReader
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_IMAGE:
        raise PapError('BAD_REQUEST')
    buffer = QBuffer()
    buffer.setData(QByteArray(data))
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    try:
        reader = QImageReader(buffer)
        size = reader.size()
        kind = bytes(reader.format()).decode('ascii', errors='ignore').lower()
        formats = {'png': ('image/png', 'png'), 'jpeg': ('image/jpeg', 'jpg'),
                   'jpg': ('image/jpeg', 'jpg'), 'webp': ('image/webp', 'webp')}
        if (kind not in formats or mime is not None and formats[kind][0] != mime
                or size.width() <= 0 or size.height() <= 0
                or size.width() > 4096 or size.height() > 4096
                or size.width() * size.height() > 16 * 1024 * 1024):
            raise PapError('BAD_REQUEST')
        image = reader.read()
        if image.isNull() or image.size() != size:
            raise PapError('BAD_REQUEST')
        return size.width(), size.height(), formats[kind][1]
    finally:
        buffer.close()


class PapStorage:
    """One native writer with recoverable immutable quota snapshots."""
    def __init__(self, paths):
        self.root = _application_root(paths) / 'pap'
        self._stack = None
        self._sequence = 0
        self._cleanup_failed = False
        self.retained_owners = []

    def load_state(self):
        if self._stack is not None:
            raise PapError('BUSY')
        stack = ExitStack()
        self._stack = stack
        try:
            with _errors():
                stack.enter_context(_tree(self.root, create=True))
                stack.enter_context(_writer_lease(self.root / 'writer.lock'))
                files = sorted(path for path in self.root.iterdir() if _STATE.fullmatch(path.name))
                if len(files) > 1024:
                    raise PapError('STORAGE')
                if not files:
                    return None
                last = None
                previous = 0
                for path in files:
                    sequence = int(_STATE.fullmatch(path.name)[1])
                    if sequence <= previous:
                        raise PapError('STORAGE')
                    previous = sequence
                    with _plain(path, write=True) as (stream, _):
                        owner = _verify(self.root, path, stream)
                        try:
                            intended = base64.b64decode(owner['data'], validate=True)
                        except (KeyError, ValueError, TypeError):
                            raise PapError('STORAGE') from None
                        if len(intended) > MAX_STATE or _hash(intended) != owner['sha256']:
                            raise PapError('STORAGE')
                        stored = _contents(stream, MAX_STATE)
                        if stored != intended:
                            if len(stored) > len(intended) or not intended.startswith(stored):
                                raise PapError('STORAGE')
                            stream.seek(0)
                            stream.write(intended)
                            stream.truncate()
                            stream.flush()
                            os.fsync(stream.fileno())
                        last = _decode(intended)
                        if not isinstance(last, dict):
                            raise PapError('STORAGE')
                self._sequence = previous
                return last
        except BaseException as error:
            self.retained_owners.extend(getattr(error, 'owners', ()))
            self.close()
            raise

    def save_state(self, value):
        try:
            with _errors():
                return self._save_state(value)
        except PapError as error:
            for owner in error.owners:
                if all(owner is not previous for previous in self.retained_owners):
                    self.retained_owners.append(owner)
            raise

    def _save_state(self, value):
        if self._stack is None or self.retained_owners:
            raise PapError('STORAGE')
        with _errors():
            contents = json.dumps(value, separators=(',', ':'), allow_nan=False).encode('utf-8')
            if (len(contents) > MAX_STATE or not isinstance(value, dict)
                    or self._sequence >= 999999999999):
                raise PapError('STORAGE')
            sequence = self._sequence + 1
            path = self.root / f'state-{sequence:012d}-{uuid4().hex}.json'
            try:
                _publish(self.root, path, contents, recover=True)
            except PapError as error:
                self.retained_owners.extend(error.owners)
                raise
            self._sequence = sequence
            files = sorted(path for path in self.root.iterdir() if _STATE.fullmatch(path.name))
            # Keep the latest three durable snapshots. Removal requires the old
            # file's authenticated identity and exact contents; unknown files stay.
            for previous in files[:-3]:
                with _plain(previous) as (stream, _):
                    owner = _verify(self.root, previous, stream)
                    stored = _contents(stream, MAX_STATE)
                    identity = _identity(stream)
                    if _hash(stored) != owner['sha256']:
                        raise PapError('STORAGE')
                proof_path = previous.with_name(previous.name + '.owner')
                with _plain(proof_path) as (stream, _):
                    proof = _contents(stream, MAX_STATE * 2)
                    proof_identity = _identity(stream)
                _delete(previous, expected=_hash(stored), expected_identity=tuple(identity))
                _delete(proof_path, expected=_hash(proof), expected_identity=tuple(proof_identity),
                        limit=MAX_STATE * 2)

    def close(self):
        if self._stack is not None:
            stack, self._stack = self._stack, None
            previous = sys.exception()
            try:
                with _errors():
                    stack.close()
            except Exception as error:
                owners, unknown = _cleanup_errors(error, previous)
                for owner in owners:
                    if not any(owner is existing for existing in self.retained_owners):
                        self.retained_owners.append(owner)
                # Identified owners can establish release on explicit retry.
                # An opaque stack failure has no remaining disposal operation.
                self._cleanup_failed = self._cleanup_failed or unknown
                return False
        outstanding, closed = [], []
        for owner in tuple(self.retained_owners):
            previous = sys.exception()
            try:
                if not owner.close():
                    outstanding.append(owner)
                else:
                    closed.append(owner)
            except Exception as error:
                outstanding.append(owner)
                owners, _ = _cleanup_errors(error, previous)
                outstanding.extend(owners)
        self.retained_owners = []
        for owner in outstanding:
            if (not any(owner is released for released in closed)
                    and not any(owner is existing for existing in self.retained_owners)):
                self.retained_owners.append(owner)
        return not self.retained_owners and not self._cleanup_failed


class OutputStore:
    def __init__(self, paths):
        self.root = _application_root(paths) / 'pap' / 'outputs'

    def publish(self, result, job_id=None):
        if not isinstance(result, ImageResult):
            raise PapError('BAD_REQUEST')
        width, height, extension = inspect_image(result.data, result.mime)
        stem = self._stem(job_id) if job_id is not None else uuid4().hex
        token = stem + '.' + extension
        path = self.root / token
        with _errors(), _tree(self.root, create=True), _writer_lease(self.root / 'writer.lock'):
            if job_id is not None and any(os.path.lexists(other) for other in self._paths(stem) if other != path):
                raise PapError('STORAGE')
            if job_id is not None and os.path.lexists(path):
                # A retry can complete an authenticated partial write of these exact bytes.
                with _plain(path, write=True) as (stream, _):
                    owner = _verify(self.root, path, stream)
                    previous = _contents(stream, MAX_IMAGE)
                    if owner['sha256'] != _hash(result.data) or not result.data.startswith(previous):
                        raise PapError('STORAGE')
                    if len(previous) != len(result.data):
                        stream.write(result.data[len(previous):])
                        stream.flush()
                        os.fsync(stream.fileno())
            else:
                _publish(self.root, path, result.data)
        return ImageOutput(token, width, height, result.seed)

    @staticmethod
    def _stem(job_id):
        if not isinstance(job_id, str) or not _JOB.fullmatch(job_id):
            raise PapError('BAD_REQUEST')
        return _hash(b'AMIKA-PAP-OUTPUT\0' + job_id.encode())[:32]

    def _paths(self, stem):
        return tuple(self.root / (stem + '.' + suffix) for suffix in ('png', 'jpg', 'webp'))

    def recover(self, job_id, seed):
        stem = self._stem(job_id)
        if not os.path.lexists(self.root):
            return None
        with _errors(), _tree(self.root), _writer_lease(self.root / 'writer.lock'):
            paths = [path for path in self._paths(stem) if os.path.lexists(path)]
            if not paths:
                return None
            if len(paths) != 1:
                raise PapError('STORAGE')
            path = paths[0]
            with _plain(path) as (stream, _):
                owner = _verify(self.root, path, stream)
                data = _contents(stream, MAX_IMAGE)
                if _hash(data) != owner['sha256']:
                    return None  # The provider may still supply the exact bytes for repair.
            width, height, extension = inspect_image(data)
            if path.suffix != '.' + extension:
                raise PapError('STORAGE')
            return ImageOutput(path.name, width, height, seed)

    def read(self, token):
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            raise PapError('BAD_REQUEST')
        path = self.root / token
        with _errors(), _tree(self.root), _plain(path) as (stream, _):
            owner = _verify(self.root, path, stream)
            data = _contents(stream, MAX_IMAGE)
            if _hash(data) != owner['sha256']:
                raise PapError('STORAGE')
            inspect_image(data)
            return data

    def save_as(self, token, path):
        """Copy one authenticated image to a new, explicitly selected file."""
        if (not isinstance(token, str) or not _TOKEN.fullmatch(token)
                or not isinstance(path, (str, Path)) or not 0 < len(str(path)) <= 4096):
            raise PapError('BAD_REQUEST')
        target = Path(path)
        suffix = token.rsplit('.', 1)[1]
        extensions = ('.jpg', '.jpeg') if suffix == 'jpg' else ('.' + suffix,)
        if (not target.is_absolute() or target.suffix.lower() not in extensions
                or '..' in target.parts or any(
                    part.rstrip(' .') != part or _DEVICE_NAME.match(part)
                    or any(ord(char) < 32 or char in '<>:"|?*' for char in part)
                    for part in target.parts[1:])):
            raise PapError('BAD_REQUEST')
        data = self.read(token)
        with _errors(), _tree(target.parent):
            _save_new_image(target, data)
        return True

    def open_gallery(self):
        """Dispatch the existing gallery directory while its ancestry is pinned."""
        with _errors(), _tree(self.root):
            opener = getattr(os, 'startfile', None)
            if opener is None:
                raise PapError('UNAVAILABLE')
            opener(str(self.root), 'open')
        return True
