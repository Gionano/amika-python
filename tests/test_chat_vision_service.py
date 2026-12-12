"""Native chat vision routing, inspection, cancellation and retained cleanup."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from amika.conversation.text_chat import StreamMailbox, TextChatService, chat_command, stream_chat
from amika.providers import ProviderError
from amika.providers.errors import ProviderCleanupError
from amika.vision.vision_routing import ConversationVisionRouter
from test_chat_vision_snapshot import snapshot, visual_context
from test_coordinator import FixtureRegistry, deep, surface


class Registry(FixtureRegistry):
    def __init__(self, *, router=None, surface_reply=None, deep_reply=None):
        super().__init__(surface_reply if surface_reply is not None else surface('say+think', 'I will look.'),
                         deep_reply if deep_reply is not None else deep('Here is the answer.'))
        self.responses['router'] = router
        self.slots = []
        self.registry_closed = False

    def get(self, role):
        self.slots.append(role)
        return super().get(role)

    async def aclose(self):
        self.registry_closed = True


def command(text='Look at the screen error.', *, vision=None, turn_id='turn-one', history=()):
    return chat_command(turn_id, 1, [*history, {'role': 'user', 'content': text}], vision=vision)


async def take_inspection(mailbox):
    for _ in range(1000):
        request = mailbox.vision_exchange.take_request()
        if request is not None:
            return request
        await asyncio.sleep(.001)
    pytest.fail('No inspection request was published.')


async def complete_inspection(mailbox, *, statuses=None, description='Fresh inspected scene.'):
    request = await take_inspection(mailbox)
    assert mailbox.vision_dependencies == request.sources and not mailbox.vision_context_published
    context = {'requested': True, 'sources': [
        {'source': source, 'status': (statuses or {}).get(source, 'fresh'),
         **({'description': description} if (statuses or {}).get(source, 'fresh') == 'fresh' else {})}
        for source in request.sources]}
    assert mailbox.vision_exchange.complete(request, context)
    return request


def run(selected, registry, *, inspect=False, statuses=None, router=None):
    async def check():
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry, vision_router=router))
        request = await complete_inspection(mailbox, statuses=statuses) if inspect else None
        await asyncio.wait_for(task, 2)
        return mailbox, mailbox.drain(), request
    return asyncio.run(check())


def test_no_vision_payload_never_discovers_router_and_direct_call_stays_compatible():
    class ForbiddenRouter:
        async def route(self, *args, **kwargs):
            pytest.fail('Router discovered for a command without a vision payload.')
    registry = Registry()
    mailbox, update, request = run(command('Hello'), registry, router=ForbiddenRouter())
    assert update.state == 'completed' and request is None and mailbox.vision_exchange is None
    assert registry.slots == ['surface', 'surface', 'llm'] and registry.registry_closed
    assert not mailbox.vision_context_published
    service = TextChatService(lambda: Registry())
    service.mailbox = StreamMailbox(command('Hello'))
    asyncio.run(service.handle(command('Hello')))
    assert service.vision_router is None and service.mailbox.drain().state == 'completed'


def test_ordinary_background_context_reaches_both_stages_with_fences_before_any_reply_request():
    value = snapshot(context=visual_context(sources=('screen', 'webcam'), description='Passive private scene.'))
    history = [{'role': 'user', 'content': 'Earlier topic.'}, {'role': 'assistant', 'content': 'Earlier reply.'}]
    selected = command('We are discussing anime.', vision=value, history=history)
    mailbox = StreamMailbox(selected)
    class FencedRegistry(Registry):
        def get(self, role):
            assert mailbox.vision_dependencies == ('screen', 'webcam')
            assert mailbox.vision_context_published and not mailbox.vision_exchange.pending
            return super().get(role)
    registry = FencedRegistry()
    value['context']['sources'][0]['description'] = 'Later scene.'
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    update = mailbox.drain()
    assert update.state == 'completed' and mailbox.cleanup_confirmed
    assert registry.slots == ['surface', 'surface', 'llm']
    for request in registry.requests:
        messages = request['messages']
        assert 'Passive private scene.' in messages[0]['content']
        assert 'Later scene.' not in messages[0]['content']
        assert '"requested":false' in messages[0]['content']
        assert messages[1:] == [*history, {'role': 'user', 'content': 'We are discussing anime.'}]
    assert 'Passive private scene.' not in repr(update.metadata)


def test_explicit_inspection_uses_selected_source_and_fresh_context_in_both_stages_without_cache():
    cached = visual_context(sources=('screen', 'webcam'), description='Cached unrelated room.')
    selected = command(vision=snapshot(context=cached))
    registry, router = Registry(), ConversationVisionRouter()
    mailbox, update, request = run(selected, registry, inspect=True, router=router)
    assert request.sources == ('screen',) and request.turn_id == selected.command_id
    assert request.generation == selected.generation
    assert registry.slots == ['surface', 'surface', 'llm'] and mailbox.vision_dependencies == ('screen',)
    assert update.state == 'completed' and mailbox.vision_context_published
    assert router.focus == {'screen': 'screen-selected-1'}
    for request in registry.requests:
        prompt = request['messages'][0]['content']
        assert 'Fresh inspected scene.' in prompt and 'Cached unrelated room.' not in prompt
        assert '"source":"screen","status":"fresh"' in prompt
        assert '"source":"webcam"' not in prompt
    assert mailbox.vision_exchange.settled and registry.registry_closed


@pytest.mark.parametrize('status', ['off', 'failed', 'retired'])
def test_named_source_failure_does_not_substitute_cached_or_other_source_context(status):
    cached = visual_context(sources=('screen', 'webcam'), description='Cached forbidden scene.')
    selected = command(vision=snapshot(context=cached, active=status != 'off'))
    registry, router = Registry(), ConversationVisionRouter()
    mailbox, update, inspection = run(selected, registry, inspect=True,
                                     statuses={'screen': status}, router=router)
    assert inspection.sources == ('screen',) and update.state == 'completed'
    assert mailbox.vision_dependencies == ('screen',) and router.focus == {}
    for request in registry.requests:
        prompt = request['messages'][0]['content']
        assert f'"source":"screen","status":"{status}"' in prompt
        assert 'Cached forbidden scene.' not in prompt and '"source":"webcam"' not in prompt


def test_both_source_inspection_preserves_partial_failure_and_remembers_only_fresh_source():
    registry, router = Registry(), ConversationVisionRouter()
    selected = command('Compare the screen and webcam.', vision=snapshot())
    mailbox, update, inspection = run(selected, registry, inspect=True,
        statuses={'webcam': 'failed'}, router=router)
    assert inspection.sources == ('screen', 'webcam') and update.state == 'completed'
    assert mailbox.vision_dependencies == ('screen', 'webcam')
    assert router.focus == {'screen': 'screen-selected-1'}
    for request in registry.requests:
        prompt = request['messages'][0]['content']
        assert '"source":"screen","status":"fresh"' in prompt
        assert '"source":"webcam","status":"failed"' in prompt


def test_saved_router_receives_frozen_history_availability_and_observations_without_raw_provenance():
    background = visual_context(description='Known screen error.')
    selected = command('Coba lihat ini', vision=snapshot(context=background), history=[
        {'role': 'user', 'content': 'There was a screen error.'}, {'role': 'assistant', 'content': 'Show it.'}])
    registry = Registry(router='{"target":"screen","question":"What does the error mean?"}')
    _, update, inspection = run(selected, registry, inspect=True)
    assert update.state == 'completed' and inspection.sources == ('screen',)
    assert inspection.question == 'What does the error mean?'
    assert registry.slots == ['router', 'surface', 'surface', 'llm']
    routing = next(request for request in registry.requests if request['role'] == 'router')
    content = json.loads(routing['messages'][1]['content'])
    assert content['availability'] == {'screen': True, 'webcam': True}
    assert content['observations'] == [{'source': 'screen', 'description': 'Known screen error.'}]
    assert content['history'][0]['content'] == 'There was a screen error.'
    assert 'selected-1' not in routing['messages'][1]['content'] and routing['_nativeCleanup']


def test_selection_change_while_router_waits_aborts_before_inspection_or_reply_generation():
    async def check():
        routing_started = asyncio.Event()
        async def await_cancel(request):
            routing_started.set()
            await request['cancel_event'].wait()
            yield {'type': 'text', 'delta': '{"target":"screen"}'}
            yield {'type': 'done'}
        registry = Registry(router=await_cancel)
        selected = command('Coba lihat ini', vision=snapshot())
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await asyncio.wait_for(routing_started.wait(), 1)
        assert mailbox.vision_dependencies == () and not mailbox.vision_context_published
        mailbox.cancel()
        await asyncio.wait_for(task, 1)
        update = mailbox.drain()
        assert update.state == 'cancelled' and update.code == 'ABORTED'
        assert registry.slots == ['router'] and mailbox.vision_exchange.settled
        assert registry.registry_closed and mailbox.cleanup_confirmed
    asyncio.run(check())


def test_source_change_after_context_publication_cancels_without_late_surface_or_main_reply():
    async def check():
        surface_started = asyncio.Event()
        async def await_cancel(request):
            surface_started.set()
            yield {'type': 'text', 'delta': surface('say+think', 'Unpresented response.')}
            await request['cancel_event'].wait()
            yield {'type': 'text', 'delta': 'Late stale view.'}
            yield {'type': 'done'}
        registry = Registry(surface_reply=await_cancel)
        selected = command(vision=snapshot())
        mailbox = StreamMailbox(selected)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await complete_inspection(mailbox)
        await asyncio.wait_for(surface_started.wait(), 1)
        assert mailbox.vision_context_published and mailbox.vision_dependencies == ('screen',)
        mailbox.cancel()
        await asyncio.wait_for(task, 1)
        update = mailbox.drain()
        assert update.state == 'cancelled' and not update.delta and not update.metadata
        assert registry.slots == ['surface', 'surface'] and mailbox.cleanup_confirmed
    asyncio.run(check())


def test_expired_inspection_injects_failed_context_without_cache_fallback():
    selected = command(vision=snapshot(context=visual_context(description='Forbidden cached scene.')))
    mailbox = StreamMailbox(selected)
    async def expired(decision, **kwargs):
        assert mailbox.vision_dependencies == ('screen',) and not mailbox.vision_context_published
        raise ProviderError('TIMEOUT')
    mailbox.vision_exchange.inspect = expired
    registry = Registry()
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().state == 'completed'
    assert all('"source":"screen","status":"failed"' in request['messages'][0]['content']
               and 'Forbidden cached scene.' not in request['messages'][0]['content'] for request in registry.requests)


def test_background_that_expires_while_router_waits_is_discarded_before_reply_generation(monkeypatch):
    from amika.conversation import text_chat
    clock = [100.0]
    monkeypatch.setattr(text_chat, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    selected = command('Kenapa Manaka ini suka Tsumugu?', vision=snapshot(
        context=visual_context(description='Expired passive scene.')))
    mailbox = StreamMailbox(selected)
    assert mailbox.set_vision_context_deadline(100.001)
    async def delayed_route(request):
        assert 'Expired passive scene.' in request['messages'][1]['content']
        clock[0] = 100.002
        await asyncio.sleep(0)
        yield {'type': 'text', 'delta': '{"target":"conversation"}'}
        yield {'type': 'done'}
    registry = Registry(router=delayed_route)
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().state == 'completed' and mailbox.vision_dependencies == ()
    assert not mailbox.background_context_current()
    assert all('Expired passive scene.' not in request['messages'][0]['content']
               for request in registry.requests if request['role'] != 'router')


def test_fresh_requested_inspection_ignores_the_passive_context_deadline():
    async def check():
        selected = command(vision=snapshot(context=visual_context(description='Expired passive scene.')))
        mailbox = StreamMailbox(selected)
        assert mailbox.set_vision_context_deadline(0)
        registry = Registry()
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await complete_inspection(mailbox)
        await asyncio.wait_for(task, 1)
        assert mailbox.drain().state == 'completed'
        assert all('Fresh inspected scene.' in request['messages'][0]['content']
                   and 'Expired passive scene.' not in request['messages'][0]['content'] for request in registry.requests)
    asyncio.run(check())


def test_disabling_continuous_vision_during_routing_discards_passive_context():
    selected = command('Why is this character upset?', vision=snapshot(
        context=visual_context(description='Retired passive scene.')))
    mailbox = StreamMailbox(selected)

    async def disable_during_route(request):
        assert 'Retired passive scene.' in request['messages'][1]['content']
        assert not mailbox.invalidate_background_context()
        yield {'type': 'text', 'delta': '{"target":"conversation"}'}
        yield {'type': 'done'}

    registry = Registry(router=disable_during_route)
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().state == 'completed' and mailbox.vision_dependencies == ()
    assert all('Retired passive scene.' not in request['messages'][0]['content']
               for request in registry.requests if request['role'] != 'router')


@pytest.mark.parametrize('before_route', (False, True))
def test_one_analysis_failure_drops_only_its_passive_source_from_new_requests(before_route):
    context = visual_context(sources=('screen', 'webcam'), description='Current screen scene.')
    context['sources'][1]['description'] = 'Retired camera scene.'
    selected = command('Why is this character upset?', vision=snapshot(context=context))
    mailbox = StreamMailbox(selected)
    if before_route:
        assert not mailbox.invalidate_background_context('webcam')

    async def route(request):
        observations = request['messages'][1]['content']
        assert 'Current screen scene.' in observations
        assert ('Retired camera scene.' in observations) is not before_route
        if not before_route:
            assert not mailbox.invalidate_background_context('webcam')
        yield {'type': 'text', 'delta': '{"target":"conversation"}'}
        yield {'type': 'done'}

    registry = Registry(router=route)
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().state == 'completed' and mailbox.vision_dependencies == ('screen',)
    assert 'router' in registry.slots
    for request in registry.requests:
        if request['role'] != 'router':
            prompt = request['messages'][0]['content']
            assert 'Current screen scene.' in prompt and 'Retired camera scene.' not in prompt


def test_disabling_continuous_vision_between_freshness_check_and_publication_discards_passive_context():
    selected = command('We are discussing anime.', vision=snapshot(
        context=visual_context(description='Retired passive scene.')))
    mailbox = StreamMailbox(selected)
    publish_context = mailbox.publish_visual_context

    def disable_before_context(context, **options):
        if context is not None:
            assert not mailbox.invalidate_background_context()
        return publish_context(context, **options)

    mailbox.publish_visual_context = disable_before_context
    registry = Registry()
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().state == 'completed' and mailbox.vision_dependencies == ()
    assert all('Retired passive scene.' not in request['messages'][0]['content']
               for request in registry.requests)


@pytest.mark.parametrize('source', (None, 'screen'))
def test_passive_retirement_after_publication_cancels_only_a_reply_using_that_source(source):
    async def check():
        started = asyncio.Event()

        async def await_retirement(request):
            started.set()
            await request['cancel_event'].wait()
            yield {'type': 'text', 'delta': surface('say+think', 'Late stale view.')}
            yield {'type': 'done'}

        selected = command('We are discussing anime.', vision=snapshot(
            context=visual_context(description='Retired passive scene.')))
        mailbox = StreamMailbox(selected)
        registry = Registry(surface_reply=await_retirement)
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await asyncio.wait_for(started.wait(), 1)
        assert not mailbox.invalidate_background_context('webcam') and not mailbox.is_set()
        assert mailbox.invalidate_background_context(source)
        await asyncio.wait_for(task, 1)
        update = mailbox.drain()
        assert update.state == 'cancelled' and not update.delta and not update.metadata
        assert registry.slots == ['surface', 'surface'] and mailbox.cleanup_confirmed
    asyncio.run(check())


@pytest.mark.parametrize('source', (None, 'screen'))
def test_passive_retirement_during_requested_inspection_preserves_its_independent_context(source):
    async def check():
        selected = command(vision=snapshot(context=visual_context(description='Retired passive scene.')))
        mailbox = StreamMailbox(selected)
        registry = Registry()
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await complete_inspection(mailbox)
        assert not mailbox.invalidate_background_context(source)
        await asyncio.wait_for(task, 1)
        assert mailbox.drain().state == 'completed' and mailbox.vision_dependencies == ('screen',)
        assert all('Fresh inspected scene.' in request['messages'][0]['content']
                   and 'Retired passive scene.' not in request['messages'][0]['content']
                   for request in registry.requests)
        assert not mailbox.invalidate_background_context(source)
        assert not mailbox.is_set()
    asyncio.run(check())


def test_source_edit_after_exchange_response_freezes_retires_observation_before_reply_publication():
    async def check():
        selected = command(vision=snapshot(context=visual_context(description='Forbidden cached scene.')))
        mailbox = StreamMailbox(selected)
        registry = Registry()
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await complete_inspection(mailbox, description='Forbidden retired fresh scene.')
        assert not mailbox.invalidate_vision_source('screen')
        await asyncio.wait_for(task, 1)
        assert mailbox.drain().state == 'completed'
        assert all('"source":"screen","status":"retired"' in request['messages'][0]['content']
                   and 'Forbidden retired fresh scene.' not in request['messages'][0]['content']
                   and 'Forbidden cached scene.' not in request['messages'][0]['content']
                   for request in registry.requests)
    asyncio.run(check())


def test_source_edit_before_atomic_passive_publication_drops_retired_source():
    selected = command('We are discussing anime.', vision=snapshot(
        context=visual_context(description='Forbidden retired passive scene.')))
    mailbox = StreamMailbox(selected)
    publish_context = mailbox.publish_visual_context

    def retire_source_before_context(context, **options):
        assert not mailbox.invalidate_vision_source('screen')
        return publish_context(context, **options)

    mailbox.publish_visual_context = retire_source_before_context
    registry = Registry()
    asyncio.run(stream_chat(selected, mailbox, lambda: registry))
    assert mailbox.drain().state == 'completed' and mailbox.vision_dependencies == ()
    assert all('Forbidden retired passive scene.' not in request['messages'][0]['content']
               for request in registry.requests)


def test_source_edit_after_atomic_publication_cancels_even_after_earlier_dependency_read():
    async def check():
        selected = command(vision=snapshot())
        mailbox = StreamMailbox(selected)
        assert mailbox.vision_dependencies == ()
        registry = Registry()
        task = asyncio.create_task(stream_chat(selected, mailbox, lambda: registry))
        await complete_inspection(mailbox)
        for _ in range(1000):
            if mailbox.vision_context_published:
                break
            await asyncio.sleep(.001)
        assert mailbox.vision_context_published
        assert mailbox.invalidate_vision_source('screen')
        await asyncio.wait_for(task, 1)
        assert mailbox.drain().state == 'cancelled'
        assert mailbox.cleanup_confirmed
    asyncio.run(check())


def test_router_cleanup_failure_retains_actual_owner_and_prevents_chat_generation_and_next_turn():
    class BrokenStream:
        def __init__(self):
            self.events = iter([{'type': 'text', 'delta': '{"target":"screen"}'}, {'type': 'done'}])
        def __aiter__(self):
            return self
        async def __anext__(self):
            try:
                return next(self.events)
            except StopIteration:
                raise StopAsyncIteration from None
        async def aclose(self):
            raise RuntimeError('Private vendor cleanup details.')
    owner = BrokenStream()
    class BrokenRegistry(Registry):
        def get(self, role):
            self.slots.append(role)
            assert role == 'router', 'Chat generation after failed router cleanup.'
            class Provider:
                def stream(self, request):
                    return owner
            return Provider()
    registry = BrokenRegistry()
    factories = []
    def factory():
        factories.append(True)
        return registry
    service = TextChatService(factory)
    selected = command('Coba lihat ini', vision=snapshot())
    service.mailbox = StreamMailbox(selected)
    asyncio.run(service.handle(selected))
    assert service.mailbox.drain().code == 'CLEANUP'
    assert service.mailbox.retained_owners == [owner] and not service.mailbox.cleanup_confirmed
    assert registry.registry_closed and service.vision_router.retained_owners == [owner]
    assert registry.slots == ['router']
    again = command('Hello', vision=snapshot(), turn_id='turn-two')
    service.mailbox = StreamMailbox(again)
    asyncio.run(service.handle(again))
    assert service.mailbox.drain().code == 'CLEANUP' and service.mailbox.retained_owners == [owner]
    assert len(factories) == 1


def test_registry_cleanup_retains_nested_provider_owner_instead_of_registry_wrapper():
    owner = object()
    class BrokenRegistry(Registry):
        async def aclose(self):
            raise ProviderCleanupError(owner)
    mailbox, update, _ = run(command('Hello'), BrokenRegistry())
    assert update.code == 'CLEANUP' and mailbox.retained_owners == [owner]


def test_service_focus_is_stable_across_turns_and_new_selection_cannot_reuse_old_focus():
    async def check():
        registries = []
        def factory():
            registry = Registry()
            registries.append(registry)
            return registry
        service = TextChatService(factory)
        shared = snapshot()
        requests = []
        for index, text in enumerate(('Look at the screen error.', 'Coba lihat ini', 'Coba lihat ini')):
            if index == 2:
                shared['selections']['screen']['session_id'] = 'screen-selected-2'
                shared['selections']['screen']['revision'] = 2
            selected = command(text, vision=shared, turn_id='turn-' + str(index))
            service.mailbox = StreamMailbox(selected)
            task = asyncio.create_task(service.handle(selected))
            requests.append(await complete_inspection(service.mailbox))
            await asyncio.wait_for(task, 1)
            assert service.mailbox.drain().state == 'completed'
        assert [request.sources for request in requests] == [('screen',), ('screen',), ('screen', 'webcam')]
        assert service.vision_router.focus == {'screen': 'screen-selected-2', 'webcam': 'webcam-selected-1'}
        assert len(registries) == 3 and all(registry.registry_closed for registry in registries)
    asyncio.run(check())
