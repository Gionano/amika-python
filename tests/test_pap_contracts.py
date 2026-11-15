"""Untrusted generation plans cannot mutate after native admission."""

import pytest

from amika.pap.contracts import GenerationParams, ImageOutput, PapError, ScenePlan


def test_mutating_provider_overrides_or_slots_cannot_change_admitted_plan():
    override = {'comfyui': {'steps': 20}}
    params = GenerationParams('selected scene', provider_overrides=override)
    slots = {'pose': {'name': 'standing'}}
    plan = ScenePlan(params, slots=slots)
    override['comfyui']['steps'] = 0
    slots['pose']['name'] = 'injected'
    assert plan.params.provider_overrides['comfyui']['steps'] == 20
    assert plan.slots['pose']['name'] == 'standing'


@pytest.mark.parametrize('values', ({'steps': 0}, {'cfg': float('nan')},
                                  {'resolution': 33}, {'steps': True}, {'command': 'run'}))
def test_invalid_unselected_provider_override_fails_before_quota_admission(values):
    with pytest.raises(PapError) as error:
        GenerationParams('scene', provider_overrides={'sdcpp': values})
    assert error.value.code == 'BAD_REQUEST'


@pytest.mark.parametrize('token,width,height', (('../a.png', 32, 32), ('a' * 32 + '.svg', 32, 32),
                                              ('a' * 32 + '.png', -1, 32),
                                              ('a' * 32 + '.png', 8192, 1)))
def test_published_output_never_admits_a_path_or_unbounded_dimensions(token, width, height):
    with pytest.raises(PapError):
        ImageOutput(token, width, height)
