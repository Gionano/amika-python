"""Standalone offline BGE-M3 service, run only by a separately managed CPython.

This optional inference engine owns a loopback API. It imports no Amika core
modules and never installs packages, downloads models, or discovers user state.
The caller supplies a reviewed manifest hash and an explicitly selected model.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import gc
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import queue
import re
import socket
from socketserver import ThreadingMixIn
import stat
import sys
import threading
from time import monotonic
from types import MappingProxyType
from uuid import uuid4


MODEL_ID = 'BAAI/bge-m3'
MODEL_TAG = 'bge-m3-d768'
DIMENSIONS = 768
MAX_TEXTS = 8
MAX_TEXT_CHARS = 20_000
MAX_BODY_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 512 * 1024
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_TOKENIZER_BYTES = 32 * 1024 * 1024
MAX_FILES = 80
MAX_FILE_BYTES = 32 * 1024**3
MAX_MODEL_BYTES = 64 * 1024**3
MAX_VECTOR_DIMS = 4096
CHUNK_BYTES = 1024 * 1024
_REVISION = re.compile(r'[a-f0-9]{40}\Z')
_SHA256 = re.compile(r'[a-f0-9]{64}\Z')
_SHARD = re.compile(r'(model|pytorch_model)-(\d{5})-of-(\d{5})\.(safetensors|bin)\Z')
_TOKENIZERS = {'config.json', 'tokenizer.json', 'tokenizer_config.json',
               'special_tokens_map.json', 'sentencepiece.bpe.model'}
_WEIGHTS = ('model.safetensors', 'model.safetensors.index.json',
            'pytorch_model.bin', 'pytorch_model.bin.index.json')
_MODEL_CONFIG = {'model_type': 'xlm-roberta', 'hidden_size': 1024, 'num_hidden_layers': 24,
                 'num_attention_heads': 16, 'intermediate_size': 4096, 'vocab_size': 250002,
                 'max_position_embeddings': 8194}
_RESERVED = re.compile(r'(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?\Z', re.I)
_ADMITTED, _LOADED = object(), object()


class AdmissionError(ValueError):
    """A bounded diagnostic without paths, model bytes, credentials, or exceptions."""

    def __init__(self, code='MODEL_ADMISSION_FAILED', *, owners=()):
        self.code, self.owners = code, tuple(owners)
        super().__init__(code)


def _pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError()
        value[key] = item
    return value


def _json(data):
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=_pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError, RecursionError):
        raise AdmissionError('INVALID_JSON') from None


def _identity(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _safe_path(path):
    path = Path(path)
    if (not path.is_absolute() or '..' in path.parts or path == Path(path.anchor)
            or str(path).startswith(('\\\\', '//'))
            or any(part.endswith((' ', '.')) or _RESERVED.fullmatch(part)
                   for part in path.parts[1:])):
        raise AdmissionError('UNSAFE_MODEL_PATH')
    return path


class _Information(ctypes.Structure):
    _fields_ = [('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
               ('accessed', wintypes.FILETIME), ('written', wintypes.FILETIME),
               ('volume', wintypes.DWORD), ('size_high', wintypes.DWORD), ('size_low', wintypes.DWORD),
               ('links', wintypes.DWORD), ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]


def _api():
    api = ctypes.WinDLL('kernel32', use_last_error=True)
    api.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_Information)]
    api.GetFileInformationByHandle.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL
    return api


class _Pin:
    def __init__(self, path, *, directory=False):
        self.path, self.directory = path, directory
        self.stream = self.handle = self.api = None
        self.closed = False
        try:
            if os.name == 'nt':
                self.api = _api()
                flags = 0x00200000 | (0x02000000 if directory else 0)
                self.handle = self.api.CreateFileW(str(path), 0x80 | (0x1 if directory else 0x80000000),
                                                   0x1, None, 3, flags, None)
                if self.handle is None or self.handle == ctypes.c_void_p(-1).value:
                    self.handle = None
                    raise AdmissionError()
                info = _Information()
                if (not self.api.GetFileInformationByHandle(self.handle, ctypes.byref(info))
                        or info.attributes & 0x400 or bool(info.attributes & 0x10) != directory
                        or not directory and info.links != 1):
                    raise AdmissionError()
                if not directory:
                    import msvcrt
                    fd = msvcrt.open_osfhandle(self.handle, os.O_RDONLY | os.O_BINARY)
                    self.handle = None
                    self.stream = os.fdopen(fd, 'rb')
            else:
                flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
                if directory:
                    flags |= getattr(os, 'O_DIRECTORY', 0)
                fd = os.open(path, flags)
                if directory:
                    self.handle = fd
                else:
                    self.stream = os.fdopen(fd, 'rb')
            info = path.lstat() if directory else os.fstat(self.stream.fileno())
            if (path.is_symlink() or getattr(info, 'st_file_attributes', 0) & 0x400
                    or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
                    or not directory and info.st_nlink != 1):
                raise AdmissionError()
            self.identity = _identity(info)
        except BaseException:
            if not self.close():
                raise AdmissionError('MODEL_CLEANUP_PENDING', owners=(self,)) from None
            raise AdmissionError() from None

    def contents(self, limit):
        info = os.fstat(self.stream.fileno())
        if not 0 <= info.st_size <= limit or _identity(info) != self.identity:
            raise AdmissionError('MODEL_CHANGED')
        self.stream.seek(0)
        data = self.stream.read(limit + 1)
        if len(data) != info.st_size or _identity(os.fstat(self.stream.fileno())) != self.identity:
            raise AdmissionError('MODEL_CHANGED')
        return data

    def digest(self, size):
        if self.identity[2] != size:
            raise AdmissionError('MODEL_CHANGED')
        digest, total = hashlib.sha256(), 0
        self.stream.seek(0)
        while chunk := self.stream.read(CHUNK_BYTES):
            total += len(chunk)
            if total > size:
                raise AdmissionError('MODEL_CHANGED')
            digest.update(chunk)
        if total != size or _identity(os.fstat(self.stream.fileno())) != self.identity:
            raise AdmissionError('MODEL_CHANGED')
        return digest.hexdigest()

    def close(self):
        if self.closed:
            return True
        try:
            if self.stream is not None:
                self.stream.close()
                self.stream = None
            if self.handle is not None:
                if self.api is not None:
                    if not self.api.CloseHandle(self.handle):
                        return False
                else:
                    os.close(self.handle)
                self.handle = None
            self.closed = True
            return True
        except Exception:
            return False


class ModelAdmission:
    """Retain exact model bytes until the encoder and its actual work have stopped."""

    def __init__(self, model_dir, revision, manifest_hash, pins, files, weight, *, _proof=None):
        if _proof is not _ADMITTED:
            raise AdmissionError('MODEL_ADMISSION_REQUIRED')
        self._model_dir, self._revision, self._manifest_hash = model_dir, revision, manifest_hash
        self._pins, self.files, self.weight = pins, MappingProxyType(files), weight
        self.closed = False

    @property
    def model_dir(self):
        return self._model_dir

    @property
    def revision(self):
        return self._revision

    @property
    def manifest_hash(self):
        return self._manifest_hash

    def verify_identity(self):
        if self.closed:
            raise AdmissionError('MODEL_ADMISSION_REQUIRED')
        for pin in self._pins:
            current = pin.path.lstat()
            identity = _identity(current)
            if (stat.S_ISLNK(current.st_mode)
                    or getattr(current, 'st_file_attributes', 0) & 0x400
                    or (identity[:2] != pin.identity[:2] if pin.directory else identity != pin.identity)):
                raise AdmissionError('MODEL_IDENTITY_CHANGED')
        if {path.name for path in self.model_dir.iterdir()} != set(self.files):
            raise AdmissionError('MODEL_INVENTORY_MISMATCH')

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if not self.close():
            raise AdmissionError('MODEL_CLEANUP_PENDING', owners=(self,))

    @property
    def retained_owners(self):
        return (self,) if not self.closed else ()

    def close(self):
        remaining = []
        for pin in reversed(self._pins):
            if not pin.close():
                remaining.append(pin)
        self._pins = list(reversed(remaining))
        self.closed = not self._pins
        return self.closed


def _code_free(value):
    if isinstance(value, dict):
        if set(value) & {'auto_map', 'custom_pipelines', 'code_revision', 'trust_remote_code'}:
            raise AdmissionError('REMOTE_MODEL_CODE_FORBIDDEN')
        for item in value.values():
            _code_free(item)
    elif isinstance(value, list):
        for item in value:
            _code_free(item)


def _model_semantics(files):
    config = _json(files['config.json'].contents(MAX_MANIFEST_BYTES))
    tokenizer = _json(files['tokenizer_config.json'].contents(MAX_MANIFEST_BYTES))
    tokens = _json(files['tokenizer.json'].contents(MAX_TOKENIZER_BYTES))
    for value in (config, tokenizer, tokens):
        if not isinstance(value, dict):
            raise AdmissionError('MODEL_IDENTITY_MISMATCH')
        _code_free(value)
    if (any(config.get(key) != expected or type(config.get(key)) is not type(expected)
            for key, expected in _MODEL_CONFIG.items())
            or config.get('architectures') != ['XLMRobertaModel']
            or tokenizer.get('tokenizer_class') not in ('XLMRobertaTokenizer', 'XLMRobertaTokenizerFast')
            or type(tokenizer.get('model_max_length')) is not int or tokenizer['model_max_length'] != 8192
            or not isinstance(tokens.get('model'), dict) or tokens['model'].get('type') != 'Unigram'):
        raise AdmissionError('MODEL_IDENTITY_MISMATCH')
    for name, expected in {'bos_token': '<s>', 'eos_token': '</s>', 'unk_token': '<unk>',
                           'pad_token': '<pad>', 'mask_token': '<mask>'}.items():
        value = tokenizer.get(name)
        if isinstance(value, dict):
            value = value.get('content')
        if value != expected:
            raise AdmissionError('TOKENIZER_IDENTITY_MISMATCH')
    weights = [name for name in _WEIGHTS if name in files]
    if len(weights) != 1:
        raise AdmissionError('MODEL_WEIGHT_SELECTION_INVALID')
    weight = weights[0]
    allowed = set(_TOKENIZERS) | {weight}
    if weight.endswith('.index.json'):
        index = _json(files[weight].contents(MAX_MANIFEST_BYTES))
        _code_free(index)
        if (not isinstance(index, dict) or set(index) - {'metadata', 'weight_map'}
                or not isinstance(index.get('weight_map'), dict) or not index['weight_map']
                or len(index['weight_map']) > 100_000):
            raise AdmissionError('MODEL_INDEX_INVALID')
        shards = set()
        for tensor, name in index['weight_map'].items():
            match = _SHARD.fullmatch(name) if isinstance(name, str) else None
            if (not isinstance(tensor, str) or not tensor or len(tensor) > 512 or not match
                    or name not in files or match[1] != weight.split('.')[0]
                    or match[4] != ('safetensors' if weight.startswith('model.') else 'bin')):
                raise AdmissionError('MODEL_SHARD_INVALID')
            shards.add(name)
        matches = [_SHARD.fullmatch(name) for name in shards]
        totals = {int(match[3]) for match in matches}
        if (len(shards) > 64 or len(totals) != 1 or totals != {len(shards)}
                or {int(match[2]) for match in matches} != set(range(1, len(shards) + 1))):
            raise AdmissionError('MODEL_SHARD_INVENTORY_INVALID')
        allowed |= shards
    if set(files) - allowed:
        raise AdmissionError('UNEXPECTED_MODEL_FILE')
    return weight


def admit_model(model_dir, manifest_path, manifest_sha256, revision):
    """No loader runs until every selected file matches the externally pinned manifest."""
    pins = []
    try:
        if (not isinstance(revision, str) or not _REVISION.fullmatch(revision)
                or not isinstance(manifest_sha256, str) or not _SHA256.fullmatch(manifest_sha256)):
            raise AdmissionError('IMMUTABLE_MODEL_IDENTITY_REQUIRED')
        model_dir, manifest_path = _safe_path(model_dir), _safe_path(manifest_path)
        for directory in dict.fromkeys((*reversed(model_dir.parents), model_dir,
                                       *reversed(manifest_path.parent.parents), manifest_path.parent)):
            pins.append(_Pin(directory, directory=True))
        source = _Pin(manifest_path)
        pins.append(source)
        raw = source.contents(MAX_MANIFEST_BYTES)
        if hashlib.sha256(raw).hexdigest() != manifest_sha256:
            raise AdmissionError('MANIFEST_CHANGED')
        manifest = _json(raw)
        expected = {'schemaVersion', 'model', 'tag', 'dimensions', 'revision', 'files'}
        if (not isinstance(manifest, dict) or set(manifest) != expected
                or type(manifest['schemaVersion']) is not int or manifest['schemaVersion'] != 1
                or manifest['model'] != MODEL_ID or manifest['tag'] != MODEL_TAG
                or type(manifest['dimensions']) is not int or manifest['dimensions'] != DIMENSIONS
                or manifest['revision'] != revision or not isinstance(manifest['files'], list)
                or not 4 <= len(manifest['files']) <= MAX_FILES):
            raise AdmissionError('MODEL_MANIFEST_INVALID')
        files, names, total = {}, set(), 0
        for record in manifest['files']:
            if not isinstance(record, dict) or set(record) != {'path', 'sizeBytes', 'sha256'}:
                raise AdmissionError('MODEL_FILE_RECORD_INVALID')
            name, size, digest = record['path'], record['sizeBytes'], record['sha256']
            if (not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,255}', name)
                    or name in ('.', '..') or name.endswith('.') or _RESERVED.fullmatch(name)
                    or name.casefold() in names or type(size) is not int or not 0 < size <= MAX_FILE_BYTES
                    or not isinstance(digest, str) or not _SHA256.fullmatch(digest)):
                raise AdmissionError('MODEL_FILE_RECORD_INVALID')
            names.add(name.casefold())
            total += size
            if total > MAX_MODEL_BYTES:
                raise AdmissionError('MODEL_INVENTORY_LIMIT')
            pin = _Pin(model_dir / name)
            pins.append(pin)
            if pin.digest(size) != digest:
                raise AdmissionError('MODEL_CHANGED')
            files[name] = pin
        if (not {'config.json', 'tokenizer.json', 'tokenizer_config.json'} <= set(files)
                or {path.name for path in model_dir.iterdir()} != set(files)):
            raise AdmissionError('MODEL_INVENTORY_MISMATCH')
        weight = _model_semantics(files)
        return ModelAdmission(model_dir, revision, manifest_sha256, pins, files, weight, _proof=_ADMITTED)
    except BaseException as error:
        pending = [pin for pin in reversed(pins) if not pin.close()]
        if pending:
            raise AdmissionError('MODEL_CLEANUP_PENDING', owners=pending) from None
        if isinstance(error, AdmissionError):
            raise
        raise AdmissionError() from None


def normalize_vectors(vectors, dimensions=DIMENSIONS):
    """L2 normalize, crop, normalize again, without overflowing finite scalars."""
    if (type(dimensions) is not int or not 1 <= dimensions <= MAX_VECTOR_DIMS
            or not isinstance(vectors, (list, tuple)) or not 1 <= len(vectors) <= MAX_TEXTS):
        raise ValueError('Invalid vector')
    output = []
    for raw in vectors:
        def finite(value):
            try:
                return type(value) in (int, float) and math.isfinite(value)
            except OverflowError:
                return False
        if (not isinstance(raw, (list, tuple)) or not dimensions <= len(raw) <= MAX_VECTOR_DIMS
                or any(not finite(value) for value in raw)):
            raise ValueError('Invalid vector')
        scale = max(abs(value) for value in raw)
        if not scale:
            raise ValueError('Invalid vector')
        values = [value / scale for value in raw]
        norm = math.sqrt(sum(value * value for value in values))
        cropped = [value / norm for value in values[:dimensions]]
        scale = max(abs(value) for value in cropped)
        if not scale:
            raise ValueError('Invalid vector')
        cropped = [value / scale for value in cropped]
        norm = math.sqrt(sum(value * value for value in cropped))
        output.append([value / norm for value in cropped])
    return output


class Encoder:
    """Only this explicit optional-engine loader imports Torch or Transformers."""

    model_id, tag, dimensions = MODEL_ID, MODEL_TAG, DIMENSIONS

    def __init__(self, model_dir, device, *, cache_dir):
        import torch
        from transformers import AutoModel, AutoTokenizer
        self.torch, self.device = torch, device
        self.tokenizer = AutoTokenizer.from_pretrained(str(model_dir), local_files_only=True,
            trust_remote_code=False, use_fast=True, token=False, cache_dir=str(cache_dir / 'transformers'))
        safe = (Path(model_dir) / 'model.safetensors').exists() or (
            Path(model_dir) / 'model.safetensors.index.json').exists()
        self.model = AutoModel.from_pretrained(str(model_dir), local_files_only=True,
            trust_remote_code=False, weights_only=True, use_safetensors=safe,
            token=False, cache_dir=str(cache_dir / 'transformers'),
            torch_dtype=torch.float16 if device == 'cuda' else torch.float32).to(device)
        self.model.eval()
        if (any(getattr(self.model.config, key, None) != value for key, value in _MODEL_CONFIG.items())
                or self.tokenizer.vocab_size != _MODEL_CONFIG['vocab_size']):
            self.close()
            raise AdmissionError('LOADED_MODEL_IDENTITY_MISMATCH')

    def encode(self, texts, task_type):
        tokens = self.tokenizer(texts, padding=True, truncation=True, max_length=1024, return_tensors='pt')
        tokens = {key: value.to(self.device) for key, value in tokens.items()}
        with self.torch.inference_mode():
            values = self.model(**tokens).last_hidden_state[:, 0].float().cpu().tolist()
        return normalize_vectors(values)

    def close(self):
        self.model = self.tokenizer = None
        return True


class AdmittedEncoder:
    def __init__(self, encoder, admission, *, cache_dir, _proof=None):
        if _proof is not _LOADED:
            raise AdmissionError('MODEL_LOAD_REQUIRED')
        self.encoder, self.admission = encoder, admission
        self._device, self._revision = encoder.device, admission.revision
        self.cache_dir, self._ready, self.closed = cache_dir, True, False

    @property
    def device(self):
        return self._device

    @property
    def revision(self):
        return self._revision

    @property
    def model_id(self):
        return MODEL_ID

    @property
    def tag(self):
        return MODEL_TAG

    @property
    def dimensions(self):
        return DIMENSIONS

    @property
    def ready(self):
        return self._ready and not self.closed and not self.admission.closed

    @property
    def retained_owners(self):
        return (self,) if not self.closed else ()

    def mark_unready(self):
        self._ready = False

    def encode(self, texts, task_type):
        return self.encoder.encode(texts, task_type)

    def close(self):
        self.mark_unready()
        if self.encoder is not None:
            close = getattr(self.encoder, 'close', None)
            if close is not None and close() is False:
                return False
            self.encoder = None
        self.closed = self.admission.close()
        return self.closed


class _FailedEncoder:
    """Failed factory cleanup may never release its admission independently."""

    def __init__(self, encoder, admission):
        self.encoder, self.admission, self.closed = encoder, admission, False

    @property
    def retained_owners(self):
        return (self,) if not self.closed else ()

    def close(self):
        if self.encoder is not None:
            release = getattr(self.encoder, 'close', None)
            if not callable(release) or release() is False:
                return False
            self.encoder = None
        self.closed = self.admission.close()
        return self.closed


def _isolated_cache(admission, selected=None):
    folder = _safe_path(selected if selected is not None else
                        admission.model_dir.parent / ('bge-runtime-cache-' + uuid4().hex))
    if folder == admission.model_dir or folder.is_relative_to(admission.model_dir):
        raise AdmissionError('ISOLATED_CACHE_REQUIRED')
    if not folder.parent.is_dir():
        raise AdmissionError('ISOLATED_CACHE_REQUIRED')
    for parent in (folder.parent, *folder.parent.parents):
        info = parent.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise AdmissionError('ISOLATED_CACHE_REQUIRED')
    folder.mkdir(exist_ok=False)
    for key, suffix in {'HF_HOME': 'hub-state', 'HF_HUB_CACHE': 'hub', 'HF_ASSETS_CACHE': 'assets',
                        'TRANSFORMERS_CACHE': 'transformers', 'HF_TOKEN_PATH': 'token',
                        'TORCH_HOME': 'torch', 'TORCH_EXTENSIONS_DIR': 'extensions',
                        'TORCHINDUCTOR_CACHE_DIR': 'inductor',
                        'CUDA_CACHE_PATH': 'cuda'}.items():
        os.environ[key] = str(folder / suffix)
    os.environ['HF_TOKEN'] = os.environ['HUGGING_FACE_HUB_TOKEN'] = ''
    return folder


def load_encoder(model_dir, requested='auto', *, admission, factory=Encoder, cuda_available=None,
                 cache_dir=None):
    if (requested not in ('auto', 'cpu', 'cuda') or not isinstance(admission, ModelAdmission)
            or admission.closed or Path(model_dir) != admission.model_dir):
        raise AdmissionError('MODEL_ADMISSION_REQUIRED')
    for key, value in {'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1',
                       'HF_HUB_DISABLE_TELEMETRY': '1', 'HF_HUB_DISABLE_IMPLICIT_TOKEN': '1',
                       'TOKENIZERS_PARALLELISM': 'false', 'DO_NOT_TRACK': '1'}.items():
        os.environ[key] = value
    try:
        admission.verify_identity()
        cache_dir = _isolated_cache(admission, cache_dir)
        if cuda_available is None:
            import torch
            cuda_available = torch.cuda.is_available()
        if type(cuda_available) is not bool:
            raise AdmissionError('INVALID_DEVICE_PROBE')
        selected = 'cuda' if requested == 'cuda' or requested == 'auto' and cuda_available else 'cpu'
        for device in (('cuda', 'cpu') if selected == 'cuda' else ('cpu',)):
            encoder = None
            try:
                encoder = (factory(model_dir, device, cache_dir=cache_dir) if factory is Encoder else
                           factory(model_dir, device))
                if (getattr(encoder, 'model_id', None) != MODEL_ID or getattr(encoder, 'tag', None) != MODEL_TAG
                        or getattr(encoder, 'dimensions', None) != DIMENSIONS
                        or getattr(encoder, 'device', None) != device
                        or getattr(encoder, 'revision', admission.revision) != admission.revision):
                    raise AdmissionError('LOADED_MODEL_IDENTITY_MISMATCH')
                admission.verify_identity()
                return AdmittedEncoder(encoder, admission, cache_dir=cache_dir, _proof=_LOADED)
            except BaseException as error:
                if encoder is not None:
                    owner = _FailedEncoder(encoder, admission)
                    try:
                        release = getattr(encoder, 'close', None)
                        clean = callable(release) and release() is not False
                    except Exception:
                        clean = False
                    if not clean:
                        raise AdmissionError('MODEL_CLEANUP_PENDING', owners=(owner,)) from None
                if getattr(error, 'owners', ()):
                    raise
                if isinstance(error, AdmissionError) or not isinstance(error, Exception):
                    raise
                if device != 'cuda':
                    raise
                gc.collect()
                torch = sys.modules.get('torch')
                if torch is not None:
                    torch.cuda.empty_cache()
        raise AdmissionError('MODEL_LOAD_FAILED')
    except BaseException as error:
        if getattr(error, 'owners', ()):
            raise
        if not admission.close():
            raise AdmissionError('MODEL_CLEANUP_PENDING', owners=(admission,)) from None
        raise AdmissionError('MODEL_LOAD_FAILED') from None


class EncodingQueue:
    """One model worker; waiting query work precedes document work, with finite admission."""

    def __init__(self, encoder, *, capacity=64, timeout=60):
        if (not isinstance(encoder, AdmittedEncoder) or not encoder.ready
                or type(capacity) is not int or not 1 <= capacity <= 64
                or type(timeout) not in (int, float) or not 0 < timeout <= 60):
            raise ValueError('Invalid queue')
        self.encoder, self.timeout = encoder, timeout
        self.items = queue.PriorityQueue(maxsize=capacity)
        self.sequence, self.lock = 0, threading.Lock()
        self.stopped = threading.Event()
        self.worker = threading.Thread(target=self._run, name='AmikaOptionalBge', daemon=True)
        self.worker.start()

    def encode(self, texts, task_type):
        item = {'texts': tuple(texts), 'task_type': task_type, 'done': threading.Event(), 'cancelled': False}
        with self.lock:
            if self.stopped.is_set():
                raise ValueError('Embedding unavailable')
            self.sequence += 1
            self.items.put_nowait((0 if task_type == 'query' else 1, self.sequence, item))
        if not item['done'].wait(self.timeout):
            item['cancelled'] = True
            raise TimeoutError('Embedding unavailable')
        if item.get('error') or item['cancelled'] or self.stopped.is_set():
            raise ValueError('Embedding unavailable')
        return item['result']

    def _run(self):
        try:
            while not self.stopped.is_set():
                try:
                    _, _, item = self.items.get(timeout=.05)
                except queue.Empty:
                    continue
                try:
                    if not item['cancelled']:
                        result = self.encoder.encode(list(item['texts']), item['task_type'])
                        if len(result) != len(item['texts']):
                            raise ValueError()
                        result = normalize_vectors(result)
                        if not item['cancelled'] and not self.stopped.is_set():
                            item['result'] = result
                        else:
                            item['error'] = True
                except Exception:
                    item['error'] = True
                finally:
                    item['done'].set()
                    self.items.task_done()
        finally:
            while True:
                try:
                    _, _, item = self.items.get_nowait()
                except queue.Empty:
                    break
                item['error'] = True
                item['done'].set()
                self.items.task_done()
            try:
                self.encoder.close()
            except Exception:
                pass  # Retain admission; an explicit close can retry without raw logs.

    def close(self, timeout=5):
        if type(timeout) not in (int, float) or not 0 <= timeout <= 5:
            raise ValueError('Invalid close timeout')
        self.encoder.mark_unready()
        with self.lock:
            self.stopped.set()
        self.worker.join(timeout)
        if not self.worker.is_alive() and not self.encoder.closed:
            try:
                return self.encoder.close()
            except Exception:
                return False
        return not self.worker.is_alive() and self.encoder.closed


class _HeaderReader:
    def __init__(self, stream):
        self.stream, self.remaining, self.lines = stream, 16_384, 0

    def readline(self, limit=-1):
        self.lines += 1
        if self.lines > 32 or self.remaining <= 0:
            raise http.client.LineTooLong('header')
        data = self.stream.readline(min(8193, self.remaining + 1, limit if limit >= 0 else 8193))
        self.remaining -= len(data)
        if len(data) > 8192 or self.remaining < 0:
            raise http.client.LineTooLong('header')
        return data


def _discard_rejected_request(connection, timeout):
    """Consume bounded framing before closing a rejected Windows TCP connection."""
    deadline, data = monotonic() + timeout, bytearray()
    try:
        while b'\r\n\r\n' not in data:
            remaining = deadline - monotonic()
            if remaining <= 0 or len(data) >= 4096 + 16_384:
                return
            connection.settimeout(min(timeout, remaining))
            chunk = connection.recv(min(8192, 4096 + 16_384 - len(data)))
            if not chunk:
                return
            data.extend(chunk)
        head, buffered = data.split(b'\r\n\r\n', 1)
        line, *headers = head.split(b'\r\n')
        if (len(line) > 4096 or len(headers) > 31 or len(head) - len(line) > 16_384
                or any(len(value) > 8192 for value in headers)):
            return
        if any(b':' not in value for value in headers):
            return
        lengths = [value.split(b':', 1)[1].strip() for value in headers
                   if value.split(b':', 1)[0].lower() == b'content-length']
        if len(lengths) != 1 or not re.fullmatch(rb'[0-9]{1,8}', lengths[0]):
            return
        size = int(lengths[0])
        if not 0 <= size <= MAX_BODY_BYTES:
            return
        remaining_body = size - len(buffered)
        while remaining_body > 0:
            remaining = deadline - monotonic()
            if remaining <= 0:
                return
            connection.settimeout(min(timeout, remaining))
            chunk = connection.recv(min(8192, remaining_body))
            if not chunk:
                return
            remaining_body -= len(chunk)
    except OSError:
        pass


def make_server(encoder, host='127.0.0.1', port=8011, *, max_connections=16,
                queue_capacity=64, encode_timeout=60, socket_timeout=30):
    if (host not in ('127.0.0.1', 'localhost', '::1') or type(port) is not int or not 0 <= port <= 65535
            or type(max_connections) is not int or not 1 <= max_connections <= 16
            or type(socket_timeout) not in (int, float) or not 0 < socket_timeout <= 30
            or not isinstance(encoder, AdmittedEncoder) or not encoder.ready or encoder.admission.closed):
        raise ValueError('Admitted loopback service required')

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = 'AmikaOptionalBge/1', ''

        def setup(self):
            super().setup()
            self.connection.settimeout(socket_timeout)

        def log_message(self, *args):
            pass

        def send_error(self, code, *args):
            self.reply(code, {'ok': False, 'error': 'Invalid embedding request'})

        def parse_request(self):
            reader = self.rfile
            self.rfile = _HeaderReader(reader)
            try:
                valid = super().parse_request()
            finally:
                self.rfile = reader
            if valid and len(self.raw_requestline) > 4096:
                self.reply(414, {'ok': False})
                return False
            return valid

        def allowed(self):
            authorities = self.headers.get_all('Host', [])
            actual_port = self.server.server_address[1]
            return (len(authorities) == 1 and 'Origin' not in self.headers
                    and authorities[0].lower() in (f'127.0.0.1:{actual_port}', f'localhost:{actual_port}',
                                                   f'[::1]:{actual_port}'))

        def reply(self, status, body):
            content = json.dumps(body, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode()
            if len(content) > MAX_RESPONSE_BYTES:
                status, content = 503, b'{"ok":false,"error":"Embedding unavailable"}'
            self.close_connection = True
            self.send_response(status)
            for key, value in {'Content-Type': 'application/json; charset=utf-8',
                               'Content-Length': str(len(content)), 'Cache-Control': 'no-store',
                               'X-Content-Type-Options': 'nosniff', 'Connection': 'close'}.items():
                self.send_header(key, value)
            self.end_headers()
            try:
                self.wfile.write(content)
            except (OSError, TimeoutError):
                pass

        def do_GET(self):
            if not self.allowed():
                return self.reply(403, {'ok': False})
            if self.path != '/health':
                return self.reply(404, {'ok': False})
            if not encoder.ready:
                return self.reply(503, {'ok': False, 'error': 'Embedding unavailable'})
            self.reply(200, {'ok': True, 'model': MODEL_ID, 'tag': MODEL_TAG, 'dims': DIMENSIONS,
                             'device': encoder.device, 'revision': encoder.revision})

        def do_POST(self):
            try:
                lengths = self.headers.get_all('Content-Length', [])
                if (len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,8}', lengths[0])
                        or not 0 < int(lengths[0]) <= MAX_BODY_BYTES):
                    raise ValueError()
                size = int(lengths[0])
                data = self.rfile.read(size)
                if len(data) != size:
                    raise ValueError()
            except (ValueError, TimeoutError, OSError):
                return self.reply(400, {'ok': False, 'error': 'Invalid embedding request'})
            if not self.allowed():
                return self.reply(403, {'ok': False})
            if self.path != '/embed':
                return self.reply(404, {'ok': False})
            try:
                types = self.headers.get_all('Content-Type', [])
                if ('Transfer-Encoding' in self.headers or 'Content-Encoding' in self.headers
                        or len(types) != 1
                        or types[0].split(';')[0].strip().lower() != 'application/json'):
                    raise ValueError()
                body = _json(data)
                if not isinstance(body, dict) or set(body) - {'texts', 'task_type'}:
                    raise ValueError()
                texts, task_type = body.get('texts'), body.get('task_type', 'document')
                if (not isinstance(texts, list) or not 1 <= len(texts) <= MAX_TEXTS
                        or any(not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS
                               or '\0' in text or any(0xD800 <= ord(char) <= 0xDFFF for char in text)
                               for text in texts) or task_type not in ('query', 'document')):
                    raise ValueError()
            except (ValueError, TypeError, UnicodeError, TimeoutError, OSError):
                return self.reply(400, {'ok': False, 'error': 'Invalid embedding request'})
            try:
                values = self.server.work.encode(texts, task_type)
                self.reply(200, {'model': MODEL_TAG, 'dims': DIMENSIONS, 'embeddings': values,
                                 'revision': encoder.revision})
            except (ValueError, TimeoutError, queue.Full):
                self.reply(503, {'ok': False, 'error': 'Embedding unavailable'})

    class Server(ThreadingMixIn, HTTPServer):
        daemon_threads, block_on_close = True, False
        request_queue_size = max_connections

        def __init__(self, address, handler):
            self.slots = threading.BoundedSemaphore(max_connections)
            self.requests, self.request_condition = set(), threading.Condition()
            self.detached_requests = {}
            self.close_lock, self.closing = threading.Lock(), False
            self.work = None
            super().__init__(address, handler)

        def server_bind(self):
            if os.name == 'nt' and self.server_address[1] == 0:
                self.allow_reuse_address = False
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            super().server_bind()

        def verify_request(self, request, address):
            return ipaddress.ip_address(address[0]).is_loopback

        def process_request(self, request, address):
            with self.request_condition:
                if self.closing:
                    self.shutdown_request(request)
                    return
                self.requests.add(request)
                self.request_condition.notify_all()
            if not self.slots.acquire(blocking=False):
                try:
                    _discard_rejected_request(request, min(socket_timeout, .1))
                    request.settimeout(.1)
                    request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                except OSError:
                    pass
                finally:
                    self.shutdown_request(request)
                    self._retire_request(request)
                return
            try:
                super().process_request(request, address)
            except BaseException:
                self.shutdown_request(request)
                self.slots.release()
                self._retire_request(request)
                raise

        def _retire_request(self, request):
            with self.request_condition:
                self.requests.discard(request)
                self.request_condition.notify_all()

        def _close_detached_request(self, request):
            descriptor = self.detached_requests[request]
            try:
                socket.close(descriptor)
            except OSError:
                return False
            del self.detached_requests[request]
            return True

        def process_request_thread(self, request, address):
            try:
                super().process_request_thread(request, address)
            finally:
                self.slots.release()
                self._retire_request(request)

        def handle_error(self, request, address):
            pass  # Never print request text, path, provider content, or exception details.

        def server_close(self):
            deadline = monotonic() + 5
            if not self.close_lock.acquire(timeout=5):
                return False
            try:
                super().server_close()
                with self.request_condition:
                    self.closing = True
                    requests = tuple(self.requests)
                for request in requests:
                    try:
                        request.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    try:
                        descriptor = request.detach()
                        if descriptor >= 0:
                            self.detached_requests[request] = descriptor
                    except OSError:
                        pass
                for request in tuple(self.detached_requests):
                    self._close_detached_request(request)
                clean = (self.work.close(timeout=max(0, deadline - monotonic()))
                         if self.work is not None else True)
                with self.request_condition:
                    while self.requests:
                        remaining = deadline - monotonic()
                        if remaining <= 0:
                            return False
                        self.request_condition.wait(remaining)
                return clean and not self.detached_requests
            finally:
                self.close_lock.release()

    if host == '::1':
        Server.address_family = socket.AF_INET6
    server = Server((host, port), Handler)
    try:
        server.work = EncodingQueue(encoder, capacity=queue_capacity, timeout=encode_timeout)
    except BaseException:
        server.server_close()
        raise
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-dir', required=True)
    parser.add_argument('--manifest', required=True)
    parser.add_argument('--manifest-sha256', required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--cache-dir', help='New isolated optional-engine cache directory; existing paths are refused.')
    parser.add_argument('--device', choices=('auto', 'cpu', 'cuda'), default='auto')
    parser.add_argument('--host', choices=('127.0.0.1', 'localhost', '::1'), default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8011)
    parser.add_argument('--startup-token', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    managed = args.startup_token is not None
    if managed and (not _SHA256.fullmatch(args.startup_token) or args.port != 0
                    or args.host != '127.0.0.1' or args.device == 'auto'):
        parser.error('Managed startup requires a valid token, an automatic IPv4 loopback port and an explicit device.')
    if not managed and not 1 <= args.port <= 65535:
        parser.error('A valid loopback port is required.')
    try:
        admission = admit_model(args.model_dir, args.manifest, args.manifest_sha256, args.revision)
        encoder = load_encoder(args.model_dir, args.device, admission=admission, cache_dir=args.cache_dir)
        try:
            server = make_server(encoder, args.host, args.port)
        except BaseException:
            encoder.close()
            raise
        try:
            if managed:
                host, port = server.server_address
                if (host != args.host or type(port) is not int or not 1 <= port <= 65535
                        or encoder.device != args.device or encoder.revision != args.revision):
                    raise AdmissionError('MANAGED_STARTUP_IDENTITY_MISMATCH')
                print(json.dumps({'kind': 'amika_bge_ready', 'token': args.startup_token,
                                  'port': port, 'revision': encoder.revision, 'device': encoder.device},
                                 separators=(',', ':')), flush=True)
            server.serve_forever()
        finally:
            if not server.server_close():
                raise AdmissionError('SERVICE_CLEANUP_PENDING', owners=(server,))
    except (AdmissionError, OSError, ValueError):
        print('Optional embedding service unavailable; review the selected installation.', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
