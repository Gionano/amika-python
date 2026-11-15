"""Photo defaults and explicit import validation perform no provider or file I/O."""

from dataclasses import FrozenInstanceError
import math

import pytest

from amika.pap.config import LOCAL_PROVIDERS, PapConfig, preset_spec
from amika.pap.contracts import PapError


def test_defaults_remain_local_and_match_reference():
    config = PapConfig()
    assert config.provider == 'auto' and config.auto_order == LOCAL_PROVIDERS
    assert config.comfy_url == 'http://127.0.0.1:8000' and not config.allow_lan
    assert (config.max_queue, config.daily_limit, config.cooldown_ms) == (1, 20, 60000)
    assert (config.job_timeout_ms, config.planner_timeout_ms) == (600000, 20000)
    assert (config.availability_cache_ms, config.health_timeout_ms) == (30000, 1500)
    assert (config.auto_close_seconds, config.poll_interval_s, config.cleanup_timeout_s) == (30, 1.5, 2)
    assert not config.moderation['forbidden_words']
    with pytest.raises(FrozenInstanceError):
        config.provider = 'cloud'


@pytest.mark.parametrize('provider', ['auto', *LOCAL_PROVIDERS, 'cloud'])
def test_provider_is_explicit(provider):
    assert PapConfig.from_mapping({'provider': provider}).provider == provider


@pytest.mark.parametrize('mapping', [
    {'provider': 'unknown'}, {'provider': []}, {'autoOrder': ['cloud']},
    {'auto_order': []}, {'autoOrder': 'comfyui'}, {'autoOrder': [[]]},
    {'healthTimeoutMs': 0}, {'planner_timeout_ms': 0}, {'jobTimeoutMs': 3600001},
    {'maxQueue': -1}, {'maxQueue': True}, {'dailyLimit': -1}, {'cooldown_ms': math.nan},
    {'autoCloseSeconds': math.inf}, {'auto_close_seconds': -1},
    {'availabilityCacheMs': 10 ** 400}, {'health_timeout_ms': 1.5},
    {'comfyUrl': 'http://user:secret@localhost:8000'}, {'comfy_url': 'http://localhost:0'},
    {'comfy_url': 'http://127.0.0.1:70000'}, {'comfy_url': 'file:///tmp'},
    {'comfy_url': 'http://192.168.1.2:8000'}, {'comfy_url': 'http://0.0.0.0:8000', 'allow_lan': True},
    {'comfy_url': 'http://224.0.0.1', 'allow_lan': True}, {'allowLan': 'yes'},
    {'healthTimeoutMs': 1, 'health_timeout_ms': 2}, {'workflow_file': 'ignored.json'},
    {'pollIntervalMs': 0}, {'cleanupTimeoutMs': 30001},
])
def test_invalid_config_rejected(mapping):
    with pytest.raises(PapError) as caught:
        PapConfig.from_mapping(mapping)
    assert caught.value.code == 'BAD_REQUEST'


def test_zero_queue_quota_cooldown_and_autoclose_remain_explicit():
    config = PapConfig.from_mapping({'maxQueue': 0, 'dailyLimit': 0, 'cooldownMs': 0,
                                    'autoCloseSeconds': 0, 'availabilityCacheMs': 0})
    assert (config.max_queue, config.daily_limit, config.cooldown_ms, config.auto_close_seconds) == (0, 0, 0, 0)


@pytest.mark.parametrize('name, resolution, steps', [('cepat', 768, 12), ('rapide', 768, 12),
    ('quality', 1024, 20), ('kualitas', 1024, 20), ('hemat', 768, 12)])
def test_presets_and_aliases(name, resolution, steps):
    spec = preset_spec(name)
    assert (spec['resolution'], spec['steps'], spec['cfg']) == (resolution, steps, 3)
    assert PapConfig(preset=name).preset_spec() == spec


def test_overrides_are_validated_detached_and_recursively_immutable():
    source = {'cepat': {'cfg': 4, 'providers': {'sdcpp': {'resolution': 512, 'steps': 8, 'cfg': 2}}}}
    config = PapConfig(presets=source)
    source['cepat']['providers']['sdcpp']['steps'] = 200
    assert config.preset_spec(provider='sdcpp')['steps'] == 8
    assert config.preset_spec(provider='comfyui')['steps'] == 12
    assert config.preset_spec()['cfg'] == 4
    with pytest.raises(TypeError):
        config.presets['cepat']['provider_overrides']['sdcpp']['steps'] = 99
    detached = config.preset_spec()
    detached['provider_overrides']['sdcpp']['cfg'] = 50
    assert config.preset_spec()['provider_overrides']['sdcpp']['cfg'] == 2


@pytest.mark.parametrize('spec', [
    {'resolution': 777}, {'steps': 0}, {'cfg': math.nan}, {'cfg': True},
    {'providers': {'cloud': {'steps': 1}}}, {'providers': {'sdcpp': {'resolution': 777}}},
    {'providers': []}, {'arbitrary': 'prompt'},
])
def test_preset_invalid_fields(spec):
    with pytest.raises(PapError):
        PapConfig(presets={'cepat': spec})


def test_configuration_performs_no_file_or_network_discovery(monkeypatch):
    import builtins
    import socket
    def forbidden(*args, **kwargs):
        raise AssertionError('No I/O is allowed')
    monkeypatch.setattr(builtins, 'open', forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', forbidden)
    config = PapConfig.from_mapping({'comfyUrl': 'http://studio.local:8000', 'allowLan': True})
    assert config.comfy_url.endswith(':8000')
