"""Build-host release preparation. No credentials, network access or publishing on import."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
sys.path.insert(0, str(ROOT / 'scripts'))

from update_signing import prototype_signature  # noqa: E402
from amika import __version__  # noqa: E402
from amika.core.files import atomic_write  # noqa: E402
from amika.updates.manifest import (MAX_MANIFEST, PUBLIC_KEYS, UpdateError, authenticate,  # noqa: E402
                                    version_tuple)
from amika.updates.store import pinned_file, plain_path  # noqa: E402
from amika.updates.verify import verified_installer  # noqa: E402

ARTIFACT_CACHE = 'public, max-age=31536000, immutable'
METADATA_CACHE = 'public, max-age=60, must-revalidate'


def candidate(destination, version):
    """Stage a version-only test build without changing the checkout or copying local state."""
    from check_bundle import STATIC_NOTICE_FILES

    if version_tuple(version) <= version_tuple(__version__):
        raise ValueError('The candidate must be newer than the checkout.')
    if destination.resolve() != destination.absolute():
        raise ValueError('Use a new directory without links.')
    destination.mkdir(parents=True)
    versions = {'src/amika/__init__.py', 'pyproject.toml', 'packaging/amika.iss'}
    inputs = versions | {
        'LICENSE', 'THIRD_PARTY_NOTICES.md', 'assets/manifest.json', 'assets/managed-engines.json',
        'src/amika/ui/icons/icon.ico', 'src/amika/ui/icons/icon.png', 'src/amika/ui/icons/tray-icon.png',
        'packaging/entrypoint.py', 'packaging/release_entrypoint.py', 'packaging/updater_entrypoint.py',
        'packaging/amika.spec', 'packaging/updater.spec', 'scripts/check_bundle.py', 'scripts/audit_codecs.py',
    }
    inputs.update(name for name, _, _ in STATIC_NOTICE_FILES)
    inputs.update(path.relative_to(ROOT).as_posix() for path in (ROOT / 'src/amika').rglob('*.py')
                  if not path.name.startswith('.'))
    for name in sorted(inputs):
        source, output = ROOT / name, destination / name
        plain_path(source)
        output.parent.mkdir(parents=True, exist_ok=True)
        if name in versions:
            data = source.read_bytes()
            if data.count(__version__.encode()) != 1:
                raise ValueError('Inconsistent build versions.')
            output.write_bytes(data.replace(__version__.encode(), version.encode()))
        else:
            shutil.copyfile(source, output)


def installer_version(installer):
    import pefile
    with pefile.PE(str(installer), fast_load=True) as image:
        image.parse_data_directories([pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
        props = [table.entries for info in image.FileInfo for entry in info
                 for table in getattr(entry, 'StringTable', ())]
        if not props or any(row.get(b'ProductName', b'').strip() != b'Amika Python Prototype'
                            for row in props):
            raise ValueError('Expected a prototype installer.')
        versions = {row[b'ProductVersion'].decode('ascii').strip() for row in props}
        if len(versions) != 1:
            raise ValueError('Inconsistent installer version.')
        version = versions.pop()
        version_tuple(version)
        return version


def encode(data):
    return (json.dumps(data, sort_keys=True, indent=2, ensure_ascii=False) + '\n').encode()


def _read(path, limit):
    with pinned_file(path) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError('Release metadata exceeds its limit.')
    return data


def read_release(folder):
    raw = _read(folder / 'latest.json', MAX_MANIFEST)
    signature = _read(folder / 'latest.json.sig', 64)
    release = authenticate(raw, signature, 'prototype', '0.0.0')
    if release is None:
        raise ValueError('Invalid target release.')
    return release, raw, signature


def verify(folder):
    release, raw, signature = read_release(folder)
    versioned = folder / release.version
    with verified_installer(versioned / 'AmikaSetup.exe', release):
        if installer_version(versioned / 'AmikaSetup.exe') != release.version:
            raise ValueError('Installer and metadata version mismatch.')
    if _read(versioned / 'changelog.json', MAX_MANIFEST) != encode(json.loads(raw)['changelog']):
        raise ValueError('Release notes differ from signed metadata.')
    return release


def prepare(installer, changelog, root, *, signer=prototype_signature):
    """Write immutable versioned objects before publishing the signed local head."""
    folder = root / 'updates' / 'prototype'
    if folder.resolve() != folder.absolute():
        raise ValueError('Use a local directory without links.')
    version = installer_version(installer)
    output = folder / version
    if output.exists():
        raise FileExistsError('This version is already staged. Use a fresh staging directory.')
    if (folder / 'latest.json').exists():
        previous = verify(folder)
        if version_tuple(version) <= version_tuple(previous.version):
            raise ValueError('Refusing an older or duplicate release.')
    with pinned_file(installer) as stream:
        raw = encode({
            'schemaVersion': 1, 'channel': 'prototype', 'version': version,
            'publishedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'platform': 'windows-x64', 'installer': f'{version}/AmikaSetup.exe',
            'sizeBytes': installer.stat().st_size, 'sha256': hashlib.file_digest(stream, 'sha256').hexdigest(),
            'changelog': changelog,
        })
        public, sig = signer(raw)
        if public != PUBLIC_KEYS['prototype']:
            raise ValueError('Release signer does not match the embedded verification key.')
        release = authenticate(raw, sig, 'prototype', '0.0.0')
        if not release:
            raise ValueError('Invalid release version.')
        output.mkdir(parents=True)
        artifact = output / 'AmikaSetup.exe'
        stream.seek(0)
        with artifact.open('xb') as target:
            shutil.copyfileobj(stream, target)
    with verified_installer(artifact, release):
        pass
    atomic_write(output / 'changelog.json', encode(changelog))
    for name, content in (('latest.json.sig', sig), ('latest.json', raw)):
        plain_path(folder / name, missing=True)
        atomic_write(folder / name, content)
    return verify(folder)


class R2Bucket:
    """Use a preauthenticated S3 client supplied by a separate release host."""

    def __init__(self, client, bucket):
        self.client, self.bucket = client, bucket

    def put(self, name, body, cache_control, *, immutable):
        self.client.put_object(Bucket=self.bucket, Key=name, Body=body, CacheControl=cache_control,
                               ContentType='application/json' if name.endswith('.json') else
                               'application/octet-stream', **({'IfNoneMatch': '*'} if immutable else {}))

    def sha256(self, name):
        body = self.client.get_object(Bucket=self.bucket, Key=name)['Body']
        result = hashlib.sha256()
        try:
            while block := body.read(1024 * 1024):
                result.update(block)
        finally:
            body.close()
        return result.hexdigest()


def publish(folder, transport):
    """Explicit release host operation. Verify each uploaded object before advancing."""
    release = verify(folder)
    prefix = 'updates/prototype/'
    version = release.version
    objects = [(f'{version}/AmikaSetup.exe', ARTIFACT_CACHE),
               (f'{version}/changelog.json', ARTIFACT_CACHE),
               ('latest.json.sig', METADATA_CACHE), ('latest.json', METADATA_CACHE)]
    for name, cache_control in objects:
        path = folder / name
        with pinned_file(path) as stream:
            expected = hashlib.file_digest(stream, 'sha256').hexdigest()
            stream.seek(0)
            transport.put(prefix + name, stream, cache_control, immutable=cache_control == ARTIFACT_CACHE)
        if transport.sha256(prefix + name) != expected:
            raise ValueError('Remote verification failed. Stopping publication.')
    return release


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    build = sub.add_parser('stage')
    build.add_argument('--installer', type=Path, required=True)
    build.add_argument('--notes', type=Path, required=True)
    build.add_argument('--root', type=Path, required=True)
    check = sub.add_parser('verify')
    check.add_argument('--root', type=Path, required=True)
    source = sub.add_parser('candidate')
    source.add_argument('--root', type=Path, required=True)
    source.add_argument('--version', required=True)
    args = parser.parse_args(argv)
    try:
        if args.command in ('candidate', 'stage'):
            root = args.root.absolute()
            if not root.is_relative_to(ROOT / '.local') or root.resolve() != root:
                raise ValueError('Use an isolated repository .local folder.')
            if args.command == 'candidate':
                candidate(root, args.version)
                print(json.dumps({'version': args.version, 'source': str(root), 'published': False}))
                return
            result = prepare(args.installer, json.loads(_read(args.notes, MAX_MANIFEST)), root)
        else:
            result = verify(args.root / 'updates/prototype')
    except (OSError, UpdateError, ValueError) as exc:
        raise SystemExit(f'Cannot prepare or verify this release ({type(exc).__name__}).') from None
    print(json.dumps({'version': result.version, 'sizeBytes': result.size,
                      'sha256': result.sha256, 'verified': True, 'published': False}))


if __name__ == '__main__':
    main()
