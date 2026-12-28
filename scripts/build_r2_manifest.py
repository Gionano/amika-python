"""Hash staged objects and publish a local, validated catalog. Never contacts R2."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import quote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))

from amika.setup.engine_hardware import EngineHardware  # noqa: E402
from amika.setup.engine_manifest import (  # noqa: E402
    MAX_MANIFEST_BYTES, EngineManifestError, read_manifest, safe_destination,
)
from amika.setup.engine_plan import EnginePlanError, build_engine_plan  # noqa: E402


class CatalogError(ValueError):
    """A diagnostic containing no user-supplied URLs or paths."""


def base_url(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != 'https' or parsed.port not in (None, 443) or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or re.search(r'[\\?#\s\x00-\x1f%]', value) or parsed.netloc.endswith(':')
                or not all(re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label)
                           for label in parsed.hostname.split('.'))
                or any(part in ('.', '..') for part in parsed.path.split('/'))):
            raise ValueError()
    except ValueError:
        raise CatalogError('Use a public HTTPS base URL without credentials, query or fragment.') from None
    return value.rstrip('/')


def mapped_paths(stage, mappings, output):
    stage = stage.absolute()
    output = output.resolve()
    targets, keys = {}, set()
    for mapping in mappings:
        component, sep, key = mapping.partition('=')
        if (not sep or not component or component in targets or key.casefold() in keys
                or '#' in key or '%' in key or safe_destination(key) != key):
            raise CatalogError('Use one unique component ID and relative object key per mapping.')
        path = stage / key
        for directory in reversed(path.parents):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or is_link(info):
                raise CatalogError('Staging requires plain local directories.')
        if is_link(path.lstat()):
            raise CatalogError('Staged objects cannot be links.')
        resolved = path.resolve(strict=True)
        if resolved == output:
            raise CatalogError('The output cannot replace a staged file.')
        if not resolved.is_relative_to(stage.resolve(strict=True)):
            raise CatalogError('Object is outside the staging directory.')
        targets[component] = (key, path)
        keys.add(key.casefold())
    return targets


def is_link(info):
    return (stat.S_ISLNK(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def hash_file(path):
    before = path.lstat()
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1 or is_link(before)
            or before.st_size == 0):
        raise CatalogError('A staged object must be a non-empty, unlinked file.')
    digest = sha256()
    total = 0
    with path.open('rb') as stream:
        if not os.path.samestat(before, os.fstat(stream.fileno())):
            raise CatalogError('Staged file changed before hashing.')
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
            total += len(chunk)
    after = path.lstat()
    if (not os.path.samestat(before, after) or before.st_size != total
            or before.st_mtime_ns != after.st_mtime_ns or after.st_size != total):
        raise CatalogError('Staged file changed during hashing.')
    return digest.hexdigest(), total


def unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise CatalogError('Duplicate key in template.')
    return value


def component_entries(template):
    groups = template['components']
    if template['schemaVersion'] in (3, 4):
        for entry in groups:
            yield entry['id'], entry
    else:
        for group, value in groups.items():
            if isinstance(value, list):
                for index, entry in enumerate(value):
                    yield (f'models[{index}]' if group == 'models'
                           else 'sd-cli:' + entry['variant']), entry
            else:
                yield group, value


def check_public_urls(data):
    if type(data) is dict:
        for value in data.values():
            check_public_urls(value)
    elif type(data) is list:
        for value in data:
            check_public_urls(value)
    elif isinstance(data, str) and '://' in data:
        parsed = urlsplit(data)
        if parsed.username is not None or parsed.password is not None or '?' in data or '#' in data:
            raise CatalogError('Template URLs must be public and unsigned.')


def mirror_wheel_terms(data, component, entry, url, digest, size):
    # A license inside a reviewed wheel points to the wheel itself. Keep its
    # file identity and all unrelated license links intact when moving hosts.
    for contract in data.get('contracts', []):
        if not any(wheel['component_id'] == component for wheel in contract['wheels']):
            continue
        if (entry['sha256'].lower(), entry['sizeBytes']) != (digest, size):
            raise CatalogError('Staged wheel differs from the reviewed bootstrap contract.')
        for terms in contract['licenses']:
            if terms['terms_file']['component_id'] == component and terms['url'] == entry['url']:
                terms['url'] = url
                if entry['licenseUrl'] == entry['url']:
                    entry['licenseUrl'] = url


def plan_totals(catalog):
    hardware = EngineHardware(gpu_vendor='nvidia', free_bytes=2**52)
    for engine, variants in [('sdcpp', ('cuda12', 'vulkan')), ('bge', ('cpu', 'cu128')),
                             ('comfyui', ('auto',))]:
        for variant in variants:
            plan = build_engine_plan(catalog, engine, hardware, variant=variant)
            if plan.components:
                yield f'{engine}/{variant}  {plan.download_bytes} download bytes'


def render_catalog(args):
    base = base_url(args.base_url)
    if any(path.drive.startswith('\\') for path in (args.template, args.output, args.stage_dir)):
        raise CatalogError('Use local staging, template and output paths.')
    if args.output.resolve() == args.template.resolve():
        raise CatalogError('Write the catalog separately from the source template.')
    with args.template.open('rb') as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise CatalogError('Template exceeds the manifest size limit.')
    data = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object)
    check_public_urls(data)
    targets = mapped_paths(args.stage_dir, args.map, args.output)
    entries = dict(component_entries(data))
    if targets.keys() - entries.keys():
        raise CatalogError('A mapped component ID is absent from the template.')
    summary = []
    for component, (key, path) in targets.items():
        entry = entries[component]
        if entry['url'].startswith('amika-resource:'):
            raise CatalogError('Bundled resources must remain in the application.')
        digest, size = hash_file(path)
        encoded_key = quote(key, safe='/')
        url = base + '/' + encoded_key
        if data['schemaVersion'] == 4:
            mirror_wheel_terms(data, component, entry, url, digest, size)
        entry.update(url=url, sha256=digest, sizeBytes=size)
        # Flat staging templates may use the Windows label and content-addressed versions.
        if data['schemaVersion'] == 3:
            if entry['when'].get('os') == 'windows':
                entry['when']['os'] = 'win32'
            if 'version' not in entry and 'commit' not in entry:
                entry['version'] = 'sha256-' + digest
        summary.append(f'{component}  {encoded_key}  {size} bytes')
    contents = (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + '\n').encode('utf-8')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=args.output.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(contents)
            stream.flush()
            os.fsync(stream.fileno())
        summary.extend(plan_totals(read_manifest(temporary)))
        os.replace(temporary, args.output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    summary.append('Catalog SHA-256  ' + sha256(contents).hexdigest())
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--template', type=Path, default=ROOT / 'assets/managed-engines.json')
    parser.add_argument('--stage-dir', type=Path, required=True)
    parser.add_argument('--base-url', required=True, help='Public HTTPS domain, optionally with a path prefix')
    parser.add_argument('--map', action='append', metavar='COMPONENT=OBJECT/KEY', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args, extra = parser.parse_known_args(argv)
    if extra:
        parser.error('Unexpected arguments. This tool does not accept credentials.')
    try:
        summary = render_catalog(args)
    except CatalogError as error:
        parser.error(str(error))
    except (EngineManifestError, EnginePlanError) as error:
        parser.error('Catalog validation failed: ' + error.code)
    except (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError):
        parser.error('Check the template, staging files and output location.')
    print(*summary, sep='\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
