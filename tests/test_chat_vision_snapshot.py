"""Bounded, image-free chat vision commands and mailbox source fences."""

import asyncio
from copy import deepcopy

import pytest

from amika.conversation.text_chat import StreamMailbox, chat_command, command_messages
from amika.core.messages import Command
from amika.providers import ProviderError
from amika.vision.chat_snapshot import normalize_chat_vision
from amika.vision.contracts import MAX_COUNTER
from amika.vision.vision_routing import RoutingDecision


def snapshot(*, context=None, active=True):
    return {'selections': {source: {'active': active,
        'session_id': source + '-selected-1' if active else None, 'revision': 1}
        for source in ('screen', 'webcam')}, 'context': context}


def visual_context(*, requested=False, sources=('screen',), status='current', description='Saved scene.'):
    return {'requested': requested, 'sources': [
        {'source': source, 'status': status,
            **({'description': description} if description is not None else {})} for source in sources]}


def command(*, vision=None):
    return chat_command('turn-one', 1, [{'role': 'user', 'content': 'Hello'}], vision=vision)


def test_chat_command_freezes_only_bounded_selection_provenance_and_passive_descriptions():
    value = snapshot(context=visual_context())
    expected = deepcopy(value)
    selected = command(vision=value)
    value['selections']['screen']['session_id'] = 'later-selection'
    value['context']['sources'][0]['description'] = 'Later scene.'
    admitted = selected.payload['vision']
    assert dict(admitted['selections']['screen']) == expected['selections']['screen']
    assert admitted['context']['sources'][0]['description'] == 'Saved scene.'
    assert 'Saved scene.' not in repr(selected) and 'screen-selected-1' not in repr(selected)
    with pytest.raises(TypeError):
        admitted['selections']['screen']['revision'] = 2
    with pytest.raises(TypeError):
        admitted['context']['sources'][0]['description'] = 'Mutable.'
    assert command_messages(selected) == [{'role': 'user', 'content': 'Hello'}]
    assert normalize_chat_vision(admitted)['context']['sources'][0]['description'] == 'Saved scene.'


def test_absent_vision_preserves_the_original_command_and_has_no_exchange():
    assert normalize_chat_vision(None) is None
    selected = command(vision=None)
    assert set(selected.payload) == {'messages', 'voice'}
    mailbox = StreamMailbox(selected)
    assert mailbox.vision_exchange is None
    assert mailbox.vision_dependencies == () and mailbox.vision_context_published is False


@pytest.mark.parametrize('key', ['image', 'images', 'selection', 'device_id', 'screen_region', 'credentials'])
def test_raw_capture_selections_images_and_secrets_cannot_enter_command_snapshot(key):
    for location in ('root', 'selections', 'source', 'context'):
        value = snapshot(context=visual_context())
        target = {'root': value, 'selections': value['selections'],
            'source': value['selections']['screen'], 'context': value['context']['sources'][0]}[location]
        target[key] = b'private-image-or-device-value'
        with pytest.raises(ProviderError) as caught:
            command(vision=value)
        assert caught.value.code == 'BAD_REQUEST'


@pytest.mark.parametrize('value', [False, (), {}, {'selections': {}},
    {'selections': {}, 'context': None}, {'selections': snapshot()['selections'], 'context': None, 'extra': True}])
def test_snapshot_requires_exact_two_source_mapping_and_context_field(value):
    with pytest.raises(ProviderError):
        normalize_chat_vision(value)


@pytest.mark.parametrize('field,value', [
    ('active', 1), ('active', 'true'), ('active', None),
    ('session_id', None), ('session_id', ''), ('session_id', b'camera'),
    ('session_id', 'a' * 129), ('session_id', ' selection'), ('session_id', 'selection\n'),
    ('session_id', '\ud800'), ('revision', -1), ('revision', True),
    ('revision', 1.5), ('revision', MAX_COUNTER + 1), ('revision', None),
])
def test_selection_bounds_and_exact_types(field, value):
    selected = snapshot()
    selected['selections']['screen'][field] = value
    with pytest.raises(ProviderError):
        normalize_chat_vision(selected)


def test_inactive_source_may_have_no_identity_or_its_retained_stable_identity():
    value = snapshot(active=False)
    value['selections']['webcam']['session_id'] = 'retired-selected-1'
    value['selections']['screen']['revision'] = MAX_COUNTER
    assert normalize_chat_vision(value)['selections']['screen']['session_id'] is None
    assert normalize_chat_vision(value)['selections']['webcam']['session_id'] == 'retired-selected-1'


def test_requested_context_cannot_bypass_fresh_inspection_and_malformed_context_is_rejected():
    for context in (visual_context(requested=True, status='fresh'),
                    visual_context(description='x' * 8193)):
        with pytest.raises(ProviderError):
            command(vision=snapshot(context=context))


def test_direct_commands_revalidate_snapshot_instead_of_trusting_constructor_freeze():
    value = snapshot()
    value['selections']['screen']['revision'] = True
    selected = Command('text_chat', 'turn-one', 1, {'messages': [
        {'role': 'user', 'content': 'Hello'}], 'vision': value})
    with pytest.raises(ProviderError):
        command_messages(selected)
    with pytest.raises(ProviderError):
        StreamMailbox(selected)


def test_cancellation_fences_dependencies_context_and_pending_inspection_before_worker_result():
    async def check():
        mailbox = StreamMailbox(command(vision=snapshot()))
        mailbox.bind()
        assert mailbox.publish_vision_dependencies(('screen',))
        inspection = asyncio.create_task(mailbox.vision_exchange.inspect(
            RoutingDecision('screen', 'Look.', ('screen',), 'rules'), cancel_event=mailbox))
        await asyncio.sleep(0)
        request = mailbox.vision_exchange.take_request()
        assert request is not None and mailbox.vision_dependencies == ('screen',)
        assert mailbox.vision_context_published is False
        mailbox.cancel()
        assert not mailbox.publish_vision_context()
        assert not mailbox.publish_vision_dependencies(('webcam',))
        assert not mailbox.vision_exchange.complete(request, visual_context(requested=True, status='fresh'))
        with pytest.raises(ProviderError) as caught:
            await inspection
        assert caught.value.code == 'ABORTED' and mailbox.vision_exchange.settled
    asyncio.run(check())


def test_cancel_before_binding_also_cancels_the_exchange():
    async def check():
        mailbox = StreamMailbox(command(vision=snapshot()))
        mailbox.cancel()
        mailbox.bind()
        with pytest.raises(ProviderError) as caught:
            await mailbox.vision_exchange.inspect(RoutingDecision('screen', 'Look.', ('screen',), 'rules'))
        assert caught.value.code == 'ABORTED'
    asyncio.run(check())
