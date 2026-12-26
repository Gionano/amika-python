"""Recover one PNG from the exact output directory of a stopped managed session."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from struct import unpack_from
from zlib import crc32

from amika.avatar.recovery import OwnerIdentity, _owner_state
from amika.memory.store import _tree, _read
from .contracts import ImageResult, PapError
from .storage import MAX_IMAGE, _errors, _identity, inspect_image
from .workflow_mapping import MAX_WORKFLOW_BYTES


_FIELDS = {'managedRun', 'processId', 'processCreated', 'outputIdentity', 'graphSha256'}


def valid_managed_identity(value):
    if not isinstance(value, dict):
        return False
    directory = value.get('outputIdentity')
    digest = value.get('graphSha256')
    fields = _FIELDS | {'prefix', 'seed'}
    return (set(value) - {'promptId', 'storageSha256'} == fields
            and ('storageSha256' not in value or type(value['storageSha256']) is str
                 and re.fullmatch(r'[a-f0-9]{64}', value['storageSha256']) is not None)
            and type(value['managedRun']) is str and re.fullmatch(r'[a-f0-9]{32}', value['managedRun'])
            and type(value['processId']) is int and 0 < value['processId'] < 2**32
            and type(value['processCreated']) is int and 0 < value['processCreated'] < 2**64
            and type(directory) is list and len(directory) == 2
            and all(type(item) is int and 0 <= item < 2**128 for item in directory)
            and (digest is None or type(digest) is str and re.fullmatch(r'[a-f0-9]{64}', digest))
            and type(value['prefix']) is str and re.fullmatch(r'Amika_[a-f0-9]{32}', value['prefix'])
            and type(value['seed']) is int and 0 <= value['seed'] <= 2**63 - 1
            and ('promptId' not in value or type(value['promptId']) is str
                 and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value['promptId']) is not None))


def _graph_digest(graph):
    # ComfyUI casts numeric inputs and adds its cache metadata before SaveImage
    # embeds the prompt. Preserve the executable classes, links and values.
    if not isinstance(graph, dict):
        raise ValueError('Invalid embedded graph.')
    normalized = {}
    for key, node in graph.items():
        if (not isinstance(node, dict) or not isinstance(node.get('class_type'), str)
                or not isinstance(node.get('inputs'), dict)):
            raise ValueError('Invalid embedded node.')
        normalized[key] = {'class_type': node['class_type'], 'inputs': {
            name: int(value) if type(value) is float and value.is_integer() else value
            for name, value in node['inputs'].items()
        }}
    return sha256(json.dumps(normalized, sort_keys=True, separators=(',', ':'), allow_nan=False)
                  .encode('utf-8')).hexdigest()


def _managed_work_root(root):
    from amika.setup.engine_storage import resolve_engine_storage_root

    try:
        return resolve_engine_storage_root(root) / '.engines' / 'cu'
    except ValueError:
        raise PapError('STORAGE') from None


def _storage_identity(work_root):
    return sha256(os.path.normcase(str(work_root)).encode('utf-8')).hexdigest()


def capture_managed_identity(root, service, workflow, save, prefix, seed):
    work = service.work
    if work.parent != _managed_work_root(root) or not re.fullmatch(r'[a-f0-9]{32}', work.name):
        raise PapError('STORAGE')
    owner = service.process.identity()
    output = work / 'output'
    with _errors(), _tree(output):
        directory = _identity(output)
    standard = (workflow[save['id']]['class_type'] == 'SaveImage'
                and save['fields']['filenamePrefix'] == 'filename_prefix')
    return {'managedRun': work.name, 'processId': owner.pid, 'processCreated': owner.created,
            'storageSha256': _storage_identity(work.parent),
            'outputIdentity': directory, 'graphSha256': _graph_digest(workflow) if standard else None,
            'prefix': prefix, 'seed': seed}


def _matching_png(data, expected):
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        return False
    offset, prompt = 8, None
    while offset + 12 <= len(data):
        length, kind = unpack_from('>I4s', data, offset)
        start, stop = offset + 8, offset + 8 + length
        if stop + 4 > len(data) or crc32(memoryview(data)[offset + 4:stop]) != unpack_from('>I', data, stop)[0]:
            return False
        offset = stop + 4
        if kind == b'tEXt' and data.startswith(b'prompt\0', start, stop):
            if prompt is not None or length > MAX_WORKFLOW_BYTES:
                return False
            try:
                prompt = _graph_digest(json.loads(data[start + 7:stop].decode('latin-1')))
            except (ValueError, TypeError, RecursionError):
                return False
        if kind == b'IEND':
            return not length and offset == len(data) and prompt == expected
    return False


def recover_managed_output(root, identity, discard):
    if not valid_managed_identity(identity):
        raise PapError('BAD_REQUEST')
    owner = OwnerIdentity(identity['processId'], identity['processCreated'])
    if _owner_state(owner) != 'dead':
        return None
    if discard:
        return 'cancelled'
    if identity['graphSha256'] is None:
        return 'failed'
    work_root = _managed_work_root(root)
    # Legacy submissions always used the data folder. A changed folder is retryable,
    # never permission to read an arbitrary path from the saved job.
    original = identity.get('storageSha256') or _storage_identity(Path(root) / '.engines' / 'cu')
    if _storage_identity(work_root) != original:
        return None
    output = work_root / identity['managedRun'] / 'output'
    with _errors():
        try:
            with _tree(output):
                if _identity(output) != identity['outputIdentity']:
                    raise PapError('STORAGE')
                raw = _read(output / (identity['prefix'] + '_00001_.png'), MAX_IMAGE)
        except FileNotFoundError:
            return 'failed'
    if raw is None:
        return 'failed'
    if not _matching_png(raw, identity['graphSha256']):
        raise PapError('STORAGE')
    inspect_image(raw, 'image/png')
    return ImageResult(raw, identity['seed'], 'image/png')
