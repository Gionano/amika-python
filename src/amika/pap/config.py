"""Explicit immutable photo configuration; construction performs no discovery or I/O."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
import ipaddress
import math
from urllib.parse import urlsplit

from amika.core.messages import freeze
from .contracts import PapError


LOCAL_PROVIDERS = ('comfyui', 'comfyui-managed', 'sdcpp')
PROVIDERS = ('auto', *LOCAL_PROVIDERS, 'cloud')
PRESET_ALIASES = {'rapide': 'cepat', 'rapid': 'cepat', 'fast': 'cepat', 'quality': 'kualitas'}
DEFAULT_PRESETS = {
    'cepat': {'resolution': 768, 'steps': 12, 'cfg': 3.0},
    'kualitas': {'resolution': 1024, 'steps': 20, 'cfg': 3.0},
    'hemat': {'resolution': 768, 'steps': 12, 'cfg': 3.0},
}
FIELD_ALIASES = {
    'autoOrder': 'auto_order', 'maxQueue': 'max_queue', 'dailyLimit': 'daily_limit',
    'cooldownMs': 'cooldown_ms', 'jobTimeoutMs': 'job_timeout_ms',
    'autoCloseSeconds': 'auto_close_seconds', 'availabilityCacheMs': 'availability_cache_ms',
    'healthTimeoutMs': 'health_timeout_ms', 'plannerTimeoutMs': 'planner_timeout_ms',
    'managedPrepareTimeoutMs': 'managed_prepare_timeout_ms',
    'comfyUrl': 'comfy_url', 'allowLan': 'allow_lan',
    'pollIntervalMs': 'poll_interval_ms', 'cleanupTimeoutMs': 'cleanup_timeout_ms',
}


def _bounded(value, lower, upper, *, integer=True):
    if (type(value) not in ((int,) if integer else (int, float))
            or not lower <= value <= upper or not math.isfinite(value)):
        raise PapError('BAD_REQUEST')
    return value


def _spec(value, defaults):
    if not isinstance(value, Mapping) or set(value) - {'resolution', 'steps', 'cfg'}:
        raise PapError('BAD_REQUEST')
    result = {**defaults, **dict(value)}
    _bounded(result['resolution'], 32, 4096)
    if result['resolution'] % 32:
        raise PapError('BAD_REQUEST')
    _bounded(result['steps'], 1, 200)
    _bounded(result['cfg'], 0.01, 100, integer=False)
    return result


def _presets(values):
    if not isinstance(values, Mapping) or len(values) > 32:
        raise PapError('BAD_REQUEST')
    merged = {name: dict(spec) for name, spec in DEFAULT_PRESETS.items()}
    for supplied, value in values.items():
        if not isinstance(supplied, str) or not supplied or len(supplied) > 64:
            raise PapError('BAD_REQUEST')
        name = PRESET_ALIASES.get(supplied, supplied)
        if (not isinstance(value, Mapping)
                or set(value) - {'resolution', 'steps', 'cfg', 'providers', 'provider_overrides'}):
            raise PapError('BAD_REQUEST')
        base = _spec({key: value[key] for key in ('resolution', 'steps', 'cfg') if key in value},
                     DEFAULT_PRESETS.get(name, DEFAULT_PRESETS['cepat']))
        overrides = value.get('provider_overrides', value.get('providers', {}))
        if not isinstance(overrides, Mapping) or set(overrides) - set(LOCAL_PROVIDERS):
            raise PapError('BAD_REQUEST')
        merged[name] = {**base, 'provider_overrides': {
            provider: _spec(spec, base) for provider, spec in overrides.items()}}
    for spec in merged.values():
        spec.setdefault('provider_overrides', {})
    return freeze(merged)


@dataclass(frozen=True)
class PapConfig:
    provider: str = 'auto'
    auto_order: tuple = LOCAL_PROVIDERS
    max_queue: int = 1
    daily_limit: int = 20
    cooldown_ms: int = 60000
    job_timeout_ms: int = 600000
    auto_close_seconds: float = 30
    preset: str = 'cepat'
    availability_cache_ms: int = 30000
    health_timeout_ms: int = 1500
    managed_prepare_timeout_ms: int = 300000
    planner_timeout_ms: int = 20000
    poll_interval_ms: int = 1500
    cleanup_timeout_ms: int = 2000
    comfy_url: str = 'http://127.0.0.1:8000'
    allow_lan: bool = False
    presets: Mapping = field(default_factory=dict, repr=False)
    moderation: Mapping = field(default_factory=dict, repr=False)

    def __post_init__(self):
        if (not isinstance(self.provider, str) or self.provider not in PROVIDERS or type(self.allow_lan) is not bool
                or not isinstance(self.auto_order, (tuple, list))
                or not self.auto_order or len(self.auto_order) > 32
                or any(not isinstance(value, str) or value not in LOCAL_PROVIDERS for value in self.auto_order)):
            raise PapError('BAD_REQUEST')
        object.__setattr__(self, 'auto_order', tuple(dict.fromkeys(self.auto_order)))
        for name, lower, upper in (
            ('max_queue', 0, 32), ('daily_limit', 0, 10000),
            ('cooldown_ms', 0, 86400000), ('job_timeout_ms', 1, 3600000),
            ('availability_cache_ms', 0, 3600000), ('health_timeout_ms', 1, 120000),
            ('managed_prepare_timeout_ms', 1, 900000),
            ('planner_timeout_ms', 1, 300000),
            ('poll_interval_ms', 1, 60000), ('cleanup_timeout_ms', 1, 30000),
        ):
            _bounded(getattr(self, name), lower, upper)
        _bounded(self.auto_close_seconds, 0, 86400, integer=False)
        if (not isinstance(self.comfy_url, str) or len(self.comfy_url) > 2048
                or any(char.isspace() or ord(char) < 32 for char in self.comfy_url)
                or '\\' in self.comfy_url):
            raise PapError('BAD_REQUEST')
        try:
            parsed = urlsplit(self.comfy_url)
            if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None
                    or parsed.query or parsed.fragment or parsed.port == 0):
                raise ValueError()
            host = parsed.hostname.lower()
            loopback = host == 'localhost'
            if not loopback:
                try:
                    address = ipaddress.ip_address(host)
                except ValueError:
                    address = None
                if address is not None:
                    loopback = address.is_loopback
                    if address.is_unspecified or address.is_multicast:
                        raise ValueError()
            if not loopback and not self.allow_lan:
                raise ValueError()
        except (ValueError, TypeError):
            raise PapError('BAD_REQUEST') from None
        object.__setattr__(self, 'comfy_url', self.comfy_url.rstrip('/'))
        object.__setattr__(self, 'presets', _presets(self.presets))
        if not isinstance(self.preset, str):
            raise PapError('BAD_REQUEST')
        object.__setattr__(self, 'preset', PRESET_ALIASES.get(self.preset, self.preset))
        if self.preset not in self.presets:
            raise PapError('BAD_REQUEST')
        from .moderation import validate_policy
        object.__setattr__(self, 'moderation', freeze(validate_policy(self.moderation)))

    @classmethod
    def from_mapping(cls, value):
        if not isinstance(value, Mapping):
            raise PapError('BAD_REQUEST')
        allowed = {item.name for item in fields(cls)}
        result = {}
        for name, item in value.items():
            native = FIELD_ALIASES.get(name, name)
            if native not in allowed or native in result:
                raise PapError('BAD_REQUEST')
            result[native] = item
        return cls(**result)

    def preset_spec(self, name=None, provider=None):
        if name is not None and not isinstance(name, str):
            raise PapError('BAD_REQUEST')
        name = self.preset if name is None else PRESET_ALIASES.get(name, name)
        if name not in self.presets or provider is not None and provider not in PROVIDERS:
            raise PapError('BAD_REQUEST')
        spec = self.presets[name]
        base = {key: spec[key] for key in ('resolution', 'steps', 'cfg')}
        overrides = {key: dict(value) for key, value in spec['provider_overrides'].items()}
        return {**base, **overrides.get(provider, {}), 'provider_overrides': overrides}

    @property
    def readiness_cache_s(self):
        return self.availability_cache_ms / 1000

    @property
    def job_timeout_s(self):
        return self.job_timeout_ms / 1000

    @property
    def health_timeout_s(self):
        return self.health_timeout_ms / 1000

    @property
    def managed_prepare_timeout_s(self):
        return self.managed_prepare_timeout_ms / 1000

    @property
    def poll_interval_s(self):
        return self.poll_interval_ms / 1000

    @property
    def cleanup_timeout_s(self):
        return self.cleanup_timeout_ms / 1000


def preset_spec(name='cepat', provider=None):
    return PapConfig().preset_spec(name, provider)
