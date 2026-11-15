"""Admission and scalar mutation of an explicitly selected ComfyUI API graph."""

import copy
import json
import math
import unicodedata

from .contracts import GenerationParams, PapError

MAX_WORKFLOW_BYTES = 2 * 1024 * 1024
ROLES = {
    'prompt': {'positive': str, 'negative': str, 'resolution': int},
    'reference': {'image': str},
    'sampler': {'seed': int, 'steps': int, 'cfg': (int, float)},
    'save': {'filenamePrefix': str},
}


def _normal(value):
    return unicodedata.normalize('NFKC', value).strip().lower()


def validate_workflow(workflow):
    try:
        if type(workflow) is not dict or not 1 <= len(workflow) <= 2048:
            raise ValueError()
        data = json.dumps(workflow, allow_nan=False, ensure_ascii=False).encode('utf-8')
        if len(data) > MAX_WORKFLOW_BYTES:
            raise ValueError()
        for key, node in workflow.items():
            if (type(key) is not str or not key or len(key) > 128 or type(node) is not dict
                    or type(node.get('class_type')) is not str or not node['class_type']
                    or type(node.get('inputs')) is not dict):
                raise ValueError()
            meta = node.get('_meta', {})
            if type(meta) is not dict or type(meta.get('title', '')) is not str:
                raise ValueError()
            for field, value in node['inputs'].items():
                if type(field) is not str or not field:
                    raise ValueError()
                if type(value) is list:
                    if (len(value) != 2 or type(value[0]) is not str
                            or value[0] not in workflow or type(value[1]) is not int
                            or value[1] < 0):
                        raise ValueError()
                elif type(value) not in (str, int, float, bool) and value is not None:
                    raise ValueError()
        return copy.deepcopy(workflow)
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise PapError('MAPPING') from None


def resolve_mapping(workflow, mapping):
    graph = validate_workflow(workflow)
    if type(mapping) is not dict or type(mapping.get('nodes')) is not dict:
        raise PapError('MAPPING')
    try:
        if len(json.dumps(mapping, allow_nan=False).encode()) > 64 * 1024:
            raise ValueError()
    except (TypeError, ValueError, RecursionError):
        raise PapError('MAPPING') from None
    resolved, selected_fields = {}, set()
    for role, fields in ROLES.items():
        spec = mapping['nodes'].get(role)
        if type(spec) is not dict or type(spec.get('fields')) is not dict:
            raise PapError('MAPPING')
        title, class_type, node_id = spec.get('title'), spec.get('classType'), spec.get('id')
        if any(value is not None and (type(value) is not str or not value)
               for value in (title, class_type, node_id)):
            raise PapError('MAPPING')
        matches = []
        if node_id:
            matches = [(node_id, graph[node_id])] if node_id in graph else []
        elif title:
            matches = [(key, node) for key, node in graph.items()
                       if node.get('_meta', {}).get('title') == title]
            if not matches:
                target = _normal(title)
                matches = [(key, node) for key, node in graph.items()
                           if len(target) >= 5
                           and len(actual := _normal(node.get('_meta', {}).get('title', ''))) >= 5
                           and (actual.startswith(target) or target.startswith(actual))]
        if not matches and not node_id and class_type:
            matches = [(key, node) for key, node in graph.items()
                       if node['class_type'] == class_type]
        if len(matches) != 1:
            raise PapError('MAPPING')
        key, node = matches[0]
        if class_type and node['class_type'] != class_type:
            raise PapError('MAPPING')
        selected = {}
        for field, expected in fields.items():
            name = spec['fields'].get(field)
            if type(name) is not str or name not in node['inputs']:
                raise PapError('MAPPING')
            value = node['inputs'][name]
            accepted = expected if type(expected) is tuple else (expected,)
            if (type(value) not in accepted or (key, name) in selected_fields
                    or type(value) is float and not math.isfinite(value)):
                raise PapError('MAPPING')
            selected_fields.add((key, name))
            selected[field] = name
        resolved[role] = {'id': key, 'fields': selected}
    return resolved


def build_workflow(workflow, mapping, params, *, reference_name=None, filename_prefix='Amika'):
    if not isinstance(params, GenerationParams):
        raise PapError('BAD_REQUEST')
    graph = validate_workflow(workflow)
    resolved = resolve_mapping(graph, mapping)
    if (type(filename_prefix) is not str or not filename_prefix or len(filename_prefix) > 128
            or any(character in filename_prefix for character in '/\\\0\r\n')):
        raise PapError('MAPPING')
    values = {
        'prompt': {'positive': params.positive_prompt, 'negative': params.negative_prompt,
                   'resolution': params.resolution},
        'sampler': {'seed': params.seed, 'steps': params.steps, 'cfg': params.cfg},
        'save': {'filenamePrefix': filename_prefix},
    }
    if reference_name is not None:
        if type(reference_name) is not str or not reference_name:
            raise PapError('MAPPING')
        values['reference'] = {'image': reference_name}
    for role, changes in values.items():
        target = resolved[role]
        for field, value in changes.items():
            graph[target['id']]['inputs'][target['fields'][field]] = value
    return graph
