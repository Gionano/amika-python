"""Image-free, immutable vision selection evidence for one chat command."""

from collections.abc import Mapping

from amika.core.messages import freeze
from amika.providers import ProviderError
from .contracts import SOURCES, valid_counter, valid_identity
from .visual_context import normalize_visual_context


def normalize_chat_vision(value):
    """Admit only selection identities/revisions and passive description context.

    Device IDs, screen rectangles and images stay with the GUI capture owners.
    Requested inspections receive their context separately through VisionExchange.
    """
    if value is None:
        return None
    if not isinstance(value, Mapping) or set(value) != {'selections', 'context'}:
        raise ProviderError('BAD_REQUEST')
    selections = value['selections']
    if not isinstance(selections, Mapping) or set(selections) != set(SOURCES):
        raise ProviderError('BAD_REQUEST')
    result = {}
    for source in SOURCES:
        item = selections[source]
        if (not isinstance(item, Mapping) or set(item) != {'active', 'session_id', 'revision'}
                or type(item['active']) is not bool or not valid_counter(item['revision'])):
            raise ProviderError('BAD_REQUEST')
        identity = item['session_id']
        if identity is None:
            if item['active']:
                raise ProviderError('BAD_REQUEST')
        else:
            if not valid_identity(identity):
                raise ProviderError('BAD_REQUEST')
            try:
                identity.encode('utf-8')
            except UnicodeError:
                raise ProviderError('BAD_REQUEST') from None
        result[source] = {'active': item['active'], 'session_id': identity, 'revision': item['revision']}
    context = normalize_visual_context(value['context'])
    if context is not None and context['requested']:
        raise ProviderError('BAD_REQUEST')
    return freeze({'selections': result, 'context': context})
