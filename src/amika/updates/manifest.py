"""Only signed, channel-specific full Windows installers can become offers."""

from dataclasses import dataclass
from datetime import datetime
import json
import re

from .signature import verified

ORIGIN = 'https://buckets.amika-is.me/updates'
MAX_MANIFEST = 48 * 1024
MAX_INSTALLER = 2 * 1024**3
PUBLIC_KEYS = {
    'prototype': bytes.fromhex('d10de7e382a74d30d179d77f3f2b6da35e8a143c24c4b6988e238b8ca34e02fb'),
    'stable': b'',  # Stable signing identity and publisher approval are release gates.
}
_FIELDS = {'schemaVersion', 'channel', 'version', 'publishedAt', 'platform', 'installer',
           'sizeBytes', 'sha256', 'changelog'}
_VERSION = re.compile(r'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}')


class UpdateError(Exception):
    """A bounded, translatable reason. Never expose transport or local exception text."""

    def __init__(self, code: str, *, required=0):
        self.code, self.required = code, required
        super().__init__(code)


def version_tuple(value):
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise UpdateError('manifest')
    return tuple(int(part) for part in value.split('.'))


def channel_url(channel):
    if channel not in PUBLIC_KEYS:
        raise UpdateError('channel')
    return f'{ORIGIN}/{channel}/'


@dataclass(frozen=True)
class Release:
    channel: str
    version: str
    size: int
    sha256: str
    english: tuple[str, ...]
    indonesian: tuple[str, ...]

    @property
    def url(self):
        return channel_url(self.channel) + f'{self.version}/AmikaSetup.exe'

    def notes(self, language):
        return self.indonesian if language == 'id' else self.english


def _unique(pairs):
    result = {}
    for key, item in pairs:
        if key in result:
            raise UpdateError('manifest')
        result[key] = item
    return result


def _notes(lines):
    if not isinstance(lines, list) or not 1 <= len(lines) <= 24:
        raise UpdateError('manifest')
    for value in lines:
        if (not isinstance(value, str) or not value.strip() or len(value) > 400
                or not value.isprintable()):
            raise UpdateError('manifest')
    return tuple(lines)


def authenticate(data: bytes, signature: bytes, channel: str, current: str) -> Release | None:
    if channel not in PUBLIC_KEYS or not PUBLIC_KEYS[channel]:
        raise UpdateError('channel')
    if not 0 < len(data) <= MAX_MANIFEST or not verified(PUBLIC_KEYS[channel], data, signature):
        raise UpdateError('signature')
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=_unique)
        if (not isinstance(value, dict) or value.keys() != _FIELDS
                or type(value['schemaVersion']) is not int or value['schemaVersion'] != 1
                or value['platform'] != 'windows-x64' or value['channel'] != channel):
            raise UpdateError('manifest')
        version = value['version']
        target = version_tuple(version)
        if (value['installer'] != f'{version}/AmikaSetup.exe'
                or type(value['sizeBytes']) is not int or not 0 < value['sizeBytes'] <= MAX_INSTALLER
                or not re.fullmatch('[0-9a-f]{64}', value['sha256'])
                or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z',
                                    value['publishedAt'])):
            raise UpdateError('manifest')
        datetime.strptime(value['publishedAt'], '%Y-%m-%dT%H:%M:%SZ')
        notes = value['changelog']
        if not isinstance(notes, dict) or notes.keys() != {'en', 'id'}:
            raise UpdateError('manifest')
        release = Release(channel, version, value['sizeBytes'], value['sha256'],
                          _notes(notes['en']), _notes(notes['id']))
    except (ValueError, TypeError, RecursionError, OverflowError):
        raise UpdateError('manifest') from None
    installed = version_tuple(current)
    if target < installed:
        raise UpdateError('downgrade')
    return release if target > installed else None
