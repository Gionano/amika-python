import copy

import pytest

from amika.pap.contracts import GenerationParams, PapError
from amika.pap.workflow_mapping import build_workflow, resolve_mapping


def selected_workflow():
    graph = {
        '1': {'class_type': 'PhotoPrompt', '_meta': {'title': 'Photo Prompt'},
              'inputs': {'positive': '', 'negative': '', 'resolution': 768}},
        '2': {'class_type': 'LoadImage', '_meta': {'title': 'Identity Reference'},
              'inputs': {'image': 'explicit-template.png'}},
        '3': {'class_type': 'KSampler', '_meta': {'title': 'Photo Sampler'},
              'inputs': {'seed': 0, 'steps': 12, 'cfg': 3.0}},
        '4': {'class_type': 'SaveImage', '_meta': {'title': 'Save Photo'},
              'inputs': {'images': ['3', 0], 'filename_prefix': 'Photo'}},
    }
    mapping = {'nodes': {
        'prompt': {'title': 'Photo Prompt', 'classType': 'PhotoPrompt',
                   'fields': {'positive': 'positive', 'negative': 'negative',
                              'resolution': 'resolution'}},
        'reference': {'title': 'Identity Reference', 'fields': {'image': 'image'}},
        'sampler': {'title': 'Photo Sampler',
                    'fields': {'seed': 'seed', 'steps': 'steps', 'cfg': 'cfg'}},
        'save': {'title': 'Save Photo', 'fields': {'filenamePrefix': 'filename_prefix'}},
    }}
    return graph, mapping


def test_selected_workflow_is_deep_copied_and_only_scalar_fields_change():
    graph, mapping = selected_workflow()
    original, original_map = copy.deepcopy(graph), copy.deepcopy(mapping)
    params = GenerationParams('sunset', 'blur', resolution=1024, steps=20, cfg=4, seed=8)
    built = build_workflow(graph, mapping, params, reference_name='uploaded.png',
                           filename_prefix='owned')
    assert graph == original and mapping == original_map
    assert built['1']['inputs'] == {'positive': 'sunset', 'negative': 'blur', 'resolution': 1024}
    assert built['3']['inputs'] == {'seed': 8, 'steps': 20, 'cfg': 4}
    assert built['4']['inputs'] == {'images': ['3', 0], 'filename_prefix': 'owned'}
    assert built['2']['inputs']['image'] == 'uploaded.png'


def test_normalized_long_prefix_and_unique_class_fallback():
    graph, mapping = selected_workflow()
    graph['1']['_meta']['title'] = 'Ｐｈｏｔｏ Prompt Extended'
    assert resolve_mapping(graph, mapping)['prompt']['id'] == '1'
    mapping['nodes']['sampler'] = {'classType': 'KSampler',
                                  'fields': {'seed': 'seed', 'steps': 'steps', 'cfg': 'cfg'}}
    assert resolve_mapping(graph, mapping)['sampler']['id'] == '3'


@pytest.mark.parametrize('mutate', [
    lambda g, m: m['nodes'].pop('reference'),
    lambda g, m: m['nodes']['prompt']['fields'].update(positive='unknown'),
    lambda g, m: g['1']['inputs'].update(positive=['2', 0]),
    lambda g, m: g['1']['inputs'].update(resolution=True),
    lambda g, m: g['3']['inputs'].update(cfg=float('nan')),
    lambda g, m: g['3']['inputs'].update(seed='1'),
    lambda g, m: g.update({'5': copy.deepcopy(g['1'])}),
    lambda g, m: m['nodes']['prompt'].update(classType='Foreign'),
    lambda g, m: m['nodes']['prompt']['fields'].update(negative='positive'),
    lambda g, m: g['4']['inputs'].update(images=['missing', 0]),
    lambda g, m: g['1'].update(inputs=[]),
    lambda g, m: g['1']['inputs'].update(extra={'nested': 'unadmitted'}),
    lambda g, m: g['1']['inputs'].update(positive='x' * (2 * 1024 * 1024)),
])
def test_invalid_mapping_never_produces_a_generic_graph(mutate):
    graph, mapping = selected_workflow()
    mutate(graph, mapping)
    with pytest.raises(PapError, match='workflow') as error:
        resolve_mapping(graph, mapping)
    assert error.value.code == 'MAPPING'


@pytest.mark.parametrize('prefix', ['../escaped', 'a/b', 'a\\b', 'a\0b', ''])
def test_filename_prefix_cannot_address_other_paths(prefix):
    graph, mapping = selected_workflow()
    with pytest.raises(PapError):
        build_workflow(graph, mapping, GenerationParams('portrait'), filename_prefix=prefix)
