import asyncio
import base64
import json
from pathlib import Path
import struct
import threading
import zlib

import httpx
import pytest

from amika.pap.contracts import GenerationParams, ImageResult, PapError
from amika.pap.config import PapConfig
from amika.pap.provider_resolver import ProviderResolver
from amika.pap.providers.cloud import CLOUDFLARE_MODEL, CloudProvider
from amika.pap.providers.comfyui import ComfyUiProvider, checked_comfy_url
from test_pap_workflow import selected_workflow


def run(operation):
    return asyncio.run(operation)


def config(**values):
    return {'provider': 'comfyui', 'comfy_url': 'http://127.0.0.1:8188',
            'health_timeout_s': 0.15, 'job_timeout_s': 0.5,
            'cleanup_timeout_s': 0.15, 'poll_interval_s': 0.001, **values}


class FixtureProvider:
    def __init__(self, name, *, ready=True, failure=None, order=None):
        self.name, self.ready, self.failure = name, ready, failure
        self.order = order if order is not None else []
        self.generated, self.closed = [], False
        self.retained_owners, self.halted = (), False

    async def prepare(self, event=None):
        self.order.append('prepare:' + self.name)
        if not self.ready:
            raise PapError('UNAVAILABLE')
        return self

    async def generate(self, params, progress, event=None):
        self.order.append('generate:' + self.name)
        self.generated.append(params)
        if self.failure:
            raise PapError(self.failure)
        return ImageResult(b'fixture')

    async def cancel(self):
        self.order.append('cancel:' + self.name)

    async def release(self):
        self.order.append('release:' + self.name)
        self.closed = True


def test_local_fallback_closes_failed_candidate_and_never_constructs_cloud():
    async def scenario():
        order, created = [], []
        def factory(name, ready):
            def create(cfg):
                created.append(name)
                return FixtureProvider(name, ready=ready, order=order)
            return create
        resolver = ProviderResolver(config(provider='auto', auto_order=['cloud', 'comfyui', 'sdcpp']),
                                    factories={'comfyui': factory('comfyui', False),
                                               'sdcpp': factory('sdcpp', True),
                                               'cloud': factory('cloud', True)})
        assert (await resolver.prepare()).name == 'sdcpp'
        assert created == ['comfyui', 'sdcpp']
        assert order.index('release:comfyui') < order.index('prepare:sdcpp')
        await resolver.release()
        assert not resolver.retained_owners and not resolver.halted
    run(scenario())


def test_explicit_cloud_never_constructs_local_engines():
    async def scenario():
        cloud = FixtureProvider('cloud')
        def forbidden(cfg):
            pytest.fail('local factory was called')
        resolver = ProviderResolver(config(provider='cloud'),
                                    factories={'cloud': lambda cfg: cloud, 'comfyui': forbidden})
        assert await resolver.prepare() is cloud
        await resolver.release()
    run(scenario())


def test_generation_failure_never_falls_back_and_overrides_are_immutable():
    async def scenario():
        first, second = FixtureProvider('comfyui', failure='UNAVAILABLE'), FixtureProvider('sdcpp')
        resolver = ProviderResolver(config(provider='auto', auto_order=['comfyui', 'sdcpp']),
                                    factories={'comfyui': lambda cfg: first, 'sdcpp': lambda cfg: second})
        params = GenerationParams('portrait', provider_overrides={'comfyui': {'steps': 4, 'cfg': 1.5}})
        await resolver.prepare()
        with pytest.raises(PapError) as error:
            await resolver.generate(params)
        assert error.value.code == 'UNAVAILABLE'
        assert first.generated[0].steps == 4 and first.generated[0].cfg == 1.5
        assert params.steps == 12 and not second.generated
        assert 'prepare:sdcpp' not in second.order
        await resolver.release()
    run(scenario())


def test_success_cache_expires_and_release_invalidates_selection():
    async def scenario():
        now, made = [10.0], []
        def factory(cfg):
            provider = FixtureProvider('comfyui')
            made.append(provider)
            return provider
        resolver = ProviderResolver(config(readiness_cache_s=2), factories={'comfyui': factory},
                                    clock=lambda: now[0])
        first = await resolver.prepare()
        assert await resolver.prepare() is first and len(made) == 1
        now[0] += 3
        assert await resolver.prepare() is not first and first.closed
        revision = resolver.selection_revision
        await resolver.release()
        assert resolver.selection_revision > revision and resolver.current_provider_name is None
    run(scenario())


def test_default_managed_prerequisites_refuse_without_starting_engines():
    async def scenario():
        for name in ('sdcpp', 'comfyui-managed'):
            resolver = ProviderResolver(config(provider=name))
            with pytest.raises(PapError) as error:
                await resolver.prepare()
            assert error.value.code == 'UNAVAILABLE'
            await resolver.release()
    run(scenario())


def test_late_factory_remains_owned_until_actual_result_is_released():
    async def scenario():
        entered, complete = asyncio.Event(), asyncio.Event()
        provider = FixtureProvider('comfyui')
        async def factory(cfg):
            entered.set()
            await complete.wait()
            return provider
        resolver = ProviderResolver(config(health_timeout_s=0.03, cleanup_timeout_s=0.03),
                                    factories={'comfyui': factory})
        with pytest.raises(PapError) as error:
            await resolver.prepare()
        assert entered.is_set() and error.value.code == 'CLEANUP'
        assert resolver.retained_owners and resolver.halted
        complete.set()
        await asyncio.sleep(0)
        await resolver.release()
        assert provider.closed and not resolver.retained_owners and not resolver.halted
    run(scenario())


def test_preparation_cancel_revision_fences_late_ready_candidate():
    async def scenario():
        entered, complete = asyncio.Event(), asyncio.Event()
        provider = FixtureProvider('comfyui')
        async def factory(cfg):
            entered.set()
            await complete.wait()
            return provider
        resolver = ProviderResolver(config(), factories={'comfyui': factory})
        event = asyncio.Event()
        preparation = asyncio.create_task(resolver.prepare(event))
        await entered.wait()
        event.set()
        complete.set()
        with pytest.raises(PapError) as error:
            await preparation
        assert error.value.code == 'CANCELLED'
        assert resolver.current_provider is None and provider.closed
        await resolver.release()
    run(scenario())


def test_failed_cleanup_preserves_actual_owner_and_prevents_candidate_fallback():
    async def scenario():
        class Owner:
            closed = False
            def close(self):
                self.closed = True
                return True
        owner = Owner()
        first, second = FixtureProvider('comfyui', ready=False), FixtureProvider('sdcpp')
        failed = [True]
        async def release():
            if failed[0]:
                raise PapError('CLEANUP', owners=(owner,))
            first.closed = True
        first.release = release
        resolver = ProviderResolver(config(provider='auto', auto_order=['comfyui', 'sdcpp']),
                                    factories={'comfyui': lambda cfg: first, 'sdcpp': lambda cfg: second})
        with pytest.raises(PapError) as error:
            await resolver.prepare()
        assert error.value.code == 'CLEANUP' and owner in resolver.retained_owners
        assert first in resolver.retained_owners and not second.order
        failed[0] = False
        await resolver.release()
        assert first.closed and owner.closed and not resolver.retained_owners and not resolver.halted
    run(scenario())


def test_retained_release_task_is_awaited_once_before_retrying_cleanup():
    async def scenario():
        provider = FixtureProvider('comfyui')
        complete = asyncio.Event()
        calls = [0]
        async def release():
            calls[0] += 1
            await complete.wait()
            provider.closed = True
        provider.release = release
        resolver = ProviderResolver(config(cleanup_timeout_s=0.02), factories={'comfyui': lambda cfg: provider})
        await resolver.prepare()
        with pytest.raises(PapError):
            await resolver.release()
        assert calls[0] == 1 and resolver.retained_owners
        complete.set()
        await resolver.release()
        assert provider.closed and not resolver.retained_owners and calls[0] == 1
    run(scenario())


def test_resolver_retains_running_generation_when_injected_device_ignores_cancel():
    async def scenario():
        provider, entered, complete = FixtureProvider('sdcpp'), asyncio.Event(), asyncio.Event()
        async def generate(params, progress, event=None):
            entered.set()
            await complete.wait()
            return ImageResult(b'late-fixture')
        provider.generate = generate
        resolver = ProviderResolver(config(provider='sdcpp', cleanup_timeout_s=0.02),
                                    factories={'sdcpp': lambda cfg: provider})
        await resolver.prepare()
        generation = asyncio.create_task(resolver.generate(GenerationParams('portrait')))
        await entered.wait()
        with pytest.raises(PapError) as error:
            await resolver.cancel()
        assert error.value.code == 'CLEANUP' and generation in resolver.retained_owners
        with pytest.raises(PapError):
            await resolver.prepare()
        complete.set()
        with pytest.raises(PapError) as late:
            await generation
        assert late.value.code == 'CANCELLED'
        await resolver.release()
        assert not resolver.retained_owners and not resolver.halted
    run(scenario())


class ComfyFixture:
    def __init__(self):
        self.requests, self.pending, self.running = [], {}, []
        self.submitted = asyncio.Event()
        self.polling = asyncio.Event()
        self.history = True
        self.lost_ack = False
        self.unsafe_image = None

    async def request(self, request):
        path = request.url.path
        payload = json.loads(request.content) if request.headers.get('content-type', '').startswith('application/json') else None
        self.requests.append((request.method, path, payload, request))
        if path == '/system_stats':
            return httpx.Response(200, json={'system': {'os': 'fixture'}, 'devices': []})
        if path == '/upload/image':
            return httpx.Response(200, json={'name': 'owned-reference.png', 'subfolder': ''})
        if path == '/prompt':
            self.pending['ours'] = payload['client_id']
            self.submitted.set()
            if self.lost_ack:
                raise httpx.ReadError('private endpoint leaked if unsanitized')
            return httpx.Response(200, json={'prompt_id': 'ours'})
        if path == '/queue' and request.method == 'GET':
            return httpx.Response(200, json={
                'queue_pending': [[0, key, {}, {'client_id': client}] for key, client in self.pending.items()],
                'queue_running': [[0, key, {}, {'client_id': client}] for key, client in self.running]})
        if path == '/queue':
            for key in payload['delete']:
                self.pending.pop(key, None)
            return httpx.Response(200)
        if path == '/interrupt':
            self.running = [entry for entry in self.running if entry[0] != payload['prompt_id']]
            return httpx.Response(200)
        if path == '/history/ours':
            self.polling.set()
            if self.history is False:
                await asyncio.Event().wait()
            self.pending.clear()
            image = self.unsafe_image or {'filename': 'output.png', 'subfolder': 'owned', 'type': 'output'}
            return httpx.Response(200, json={'ours': {'status': {'completed': True},
                                                     'outputs': {'4': {'images': [image]}}}})
        if path == '/view':
            return httpx.Response(200, content=b'bounded-image', headers={'content-type': 'image/png'})
        pytest.fail('unexpected fixture endpoint ' + path)

    def provider(self, **kwargs):
        workflow, mapping = selected_workflow()
        return ComfyUiProvider(config(), workflow=workflow, mapping=mapping,
                               transport=httpx.MockTransport(self.request), **kwargs)


def test_comfy_selected_workflow_upload_and_owned_output_scope():
    async def scenario():
        fixture = ComfyFixture()
        provider = fixture.provider(reference_reader=lambda path: png(32, 32))
        await provider.prepare()
        phases = []
        result = await provider.generate(GenerationParams('sunset', reference_image=Path('selected.png'), seed=4),
                                         phases.append)
        assert result.data == b'bounded-image' and result.seed == 4
        submitted = next(row[2] for row in fixture.requests if row[1] == '/prompt')
        assert submitted['prompt']['2']['inputs']['image'] == 'owned-reference.png'
        assert submitted['prompt']['1']['inputs']['positive'] == 'sunset'
        assert provider.workflow['1']['inputs']['positive'] == ''
        assert provider.workflow['2']['inputs']['image'] == 'explicit-template.png'
        view = next(row[3] for row in fixture.requests if row[1] == '/view')
        assert view.url.host == '127.0.0.1' and view.url.params['type'] == 'output'
        assert [value['phase'] for value in phases] == ['preparing', 'generating', 'validating']
        await provider.release()
        assert not provider.retained_owners
    run(scenario())


def test_comfy_missing_workflow_refuses_before_readiness_or_submission():
    async def scenario():
        def forbidden(request):
            pytest.fail('unconfigured provider contacted server')
        provider = ComfyUiProvider(config(), transport=httpx.MockTransport(forbidden))
        with pytest.raises(PapError) as error:
            await provider.prepare()
        assert error.value.code == 'MAPPING'
        await provider.release()
    run(scenario())


@pytest.mark.parametrize('url,allow', [
    ('http://example.com', False), ('https://example.com', True),
    ('http://127.0.0.1/foreign', False), ('http://user:secret@127.0.0.1', False),
    ('http://127.0.0.1?next=secret', False), ('http://127.0.0.1\\evil', False),
    ('http://0.0.0.0', True), ('http://169.254.1.1', True), ('http://8.8.8.8', True),
])
def test_comfy_endpoint_rejects_unscoped_and_unselected_addresses(url, allow):
    with pytest.raises(PapError):
        checked_comfy_url(url, allow)


def test_loopback_and_explicit_lan_ip_are_admitted():
    assert checked_comfy_url('http://[::1]:8188/') == 'http://[::1]:8188'
    assert checked_comfy_url('http://192.168.1.2:8188', True) == 'http://192.168.1.2:8188'


def test_redirect_is_rejected_without_contacting_location():
    async def scenario():
        seen = []
        def request(req):
            seen.append(str(req.url))
            return httpx.Response(302, headers={'Location': 'https://foreign.invalid/secret'})
        graph, mapping = selected_workflow()
        provider = ComfyUiProvider(config(), workflow=graph, mapping=mapping,
                                  transport=httpx.MockTransport(request))
        with pytest.raises(PapError):
            await provider.prepare()
        assert len(seen) == 1
        await provider.release()
    run(scenario())


def test_comfy_cancel_deletes_own_pending_prompt_without_interrupting_foreign_running():
    async def scenario():
        fixture = ComfyFixture()
        fixture.history = False
        fixture.running = [('foreign', 'manual-client')]
        provider = fixture.provider()
        event = asyncio.Event()
        generation = asyncio.create_task(provider.generate(GenerationParams('portrait'), cancel_event=event))
        await fixture.submitted.wait()
        await fixture.polling.wait()
        event.set()
        with pytest.raises(PapError) as error:
            await generation
        assert error.value.code == 'CANCELLED'
        assert not fixture.pending and fixture.running == [('foreign', 'manual-client')]
        assert not any(row[1] == '/interrupt' for row in fixture.requests)
        await provider.release()
        assert not provider.retained_owners
    run(scenario())


def test_comfy_owned_running_prompt_is_rechecked_interrupted_and_confirmed_absent():
    async def scenario():
        fixture = ComfyFixture()
        fixture.history = False
        provider = fixture.provider()
        event = asyncio.Event()
        generation = asyncio.create_task(provider.generate(GenerationParams('portrait'), cancel_event=event))
        await fixture.submitted.wait()
        fixture.pending.clear()
        fixture.running = [('ours', provider.client_id)]
        event.set()
        with pytest.raises(PapError):
            await generation
        assert not fixture.running
        paths = [row[1] for row in fixture.requests]
        interrupt = paths.index('/interrupt')
        assert fixture.requests[interrupt][2] == {'prompt_id': 'ours'}
        assert paths[interrupt - 1] == '/queue' and paths[interrupt + 1] == '/queue'
        await provider.release()
    run(scenario())


def test_lost_comfy_ack_is_uncertain_and_client_identity_cleanup_does_not_resubmit():
    async def scenario():
        fixture = ComfyFixture()
        fixture.lost_ack = True
        provider = fixture.provider()
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait'))
        assert error.value.code == 'UNCERTAIN'
        assert 'private' not in str(error.value)
        assert not fixture.pending
        assert sum(row[1] == '/prompt' for row in fixture.requests) == 1
        await provider.release()
    run(scenario())


def test_lost_comfy_ack_without_remote_identity_retains_unresolved_owner():
    async def scenario():
        fixture = ComfyFixture()
        async def request(req):
            if req.url.path == '/prompt':
                fixture.requests.append(('POST', '/prompt', None, req))
                raise httpx.ReadError('ack lost without known remote state')
            return await fixture.request(req)
        graph, mapping = selected_workflow()
        provider = ComfyUiProvider(config(), workflow=graph, mapping=mapping,
                                  transport=httpx.MockTransport(request))
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait'))
        assert error.value.code == 'UNCERTAIN' and provider in error.value.owners
        assert provider.halted and provider in provider.retained_owners
        with pytest.raises(PapError):
            await provider.release()
        assert provider in provider.retained_owners
        # A later explicit reconciliation snapshot can finally identify this exact submission.
        fixture.pending['ours'] = provider.client_id
        await provider.release()
        assert not provider.retained_owners and not provider.halted
        assert sum(row[1] == '/prompt' for row in fixture.requests) == 1
    run(scenario())


def test_comfy_http_task_that_ignores_cancellation_remains_owned_until_late_ack_closes():
    async def scenario():
        fixture = ComfyFixture()
        complete = asyncio.Event()
        async def request(req):
            if req.url.path == '/prompt':
                payload = json.loads(req.content)
                fixture.requests.append(('POST', '/prompt', payload, req))
                fixture.pending['ours'] = payload['client_id']
                fixture.submitted.set()
                try:
                    await complete.wait()
                except asyncio.CancelledError:
                    await complete.wait()
                return httpx.Response(200, json={'prompt_id': 'ours'})
            return await fixture.request(req)
        graph, mapping = selected_workflow()
        provider = ComfyUiProvider(config(cleanup_timeout_s=0.03), workflow=graph, mapping=mapping,
                                  transport=httpx.MockTransport(request))
        event = asyncio.Event()
        generation = asyncio.create_task(provider.generate(GenerationParams('portrait'), cancel_event=event))
        await fixture.submitted.wait()
        event.set()
        with pytest.raises(PapError) as error:
            await generation
        assert error.value.code == 'CLEANUP' and provider.retained_owners
        complete.set()
        await provider.release()
        assert not provider.retained_owners and not fixture.pending
        assert not any(row[1].startswith('/history') for row in fixture.requests)
        assert sum(row[1] == '/prompt' for row in fixture.requests) == 1
    run(scenario())


def test_comfy_confirmed_rejection_does_not_claim_or_cancel_foreign_queue():
    async def scenario():
        seen = []
        def request(req):
            seen.append(req.url.path)
            return httpx.Response(503, json={'error': 'fixture failure'})
        graph, mapping = selected_workflow()
        provider = ComfyUiProvider(config(), workflow=graph, mapping=mapping,
                                  transport=httpx.MockTransport(request))
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait'))
        assert error.value.code == 'UNAVAILABLE' and seen == ['/prompt']
        await provider.release()
        assert not provider.retained_owners
    run(scenario())


def test_comfy_invalid_selected_reference_is_rejected_before_upload_and_prompt():
    async def scenario():
        fixture = ComfyFixture()
        provider = fixture.provider(reference_reader=lambda path: b'not-image')
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait', reference_image=Path('selected.png')))
        assert error.value.code == 'BAD_REQUEST' and not fixture.requests
        await provider.release()
    run(scenario())


def test_submission_journal_callback_finishes_before_history_and_never_becomes_progress():
    async def scenario():
        fixture = ComfyFixture()
        journal, progress = [], []
        async def callback(prompt_id):
            assert not fixture.polling.is_set()
            await asyncio.sleep(0)
            journal.append(prompt_id)
        graph, mapping = selected_workflow()
        resolver = ProviderResolver(config(), factories={'comfyui': lambda cfg: ComfyUiProvider(
            cfg, workflow=graph, mapping=mapping, transport=httpx.MockTransport(fixture.request))})
        await resolver.prepare()
        resolver.set_submission_callback(callback)
        await resolver.generate(GenerationParams('portrait'), progress.append)
        assert journal == ['ours']
        assert all('ours' not in json.dumps(value) for value in progress)
        await resolver.release()
    run(scenario())


def test_mixed_running_queue_refuses_global_interrupt_and_retains_exact_remote_owner():
    async def scenario():
        fixture = ComfyFixture()
        fixture.history = False
        provider = fixture.provider()
        event = asyncio.Event()
        generation = asyncio.create_task(provider.generate(GenerationParams('portrait'), cancel_event=event))
        await fixture.polling.wait()
        fixture.pending.clear()
        fixture.running = [('ours', provider.client_id), ('foreign', 'manual-client')]
        event.set()
        with pytest.raises(PapError) as error:
            await generation
        assert error.value.code == 'CLEANUP' and provider in provider.retained_owners
        assert not any(row[1] == '/interrupt' for row in fixture.requests)
        fixture.running = [('ours', provider.client_id)]
        await provider.release()
        assert not fixture.running and not provider.retained_owners
    run(scenario())


def test_comfy_rejects_body_after_total_deadline_and_closes_without_late_output():
    async def scenario():
        fixture, now = ComfyFixture(), [10.0]
        async def request(req):
            if req.url.path == '/view':
                now[0] += 1
            return await fixture.request(req)
        graph, mapping = selected_workflow()
        provider = ComfyUiProvider(config(), workflow=graph, mapping=mapping,
                                  transport=httpx.MockTransport(request), clock=lambda: now[0])
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait'))
        assert error.value.code == 'TIMEOUT'
        await provider.release()
        assert not provider.retained_owners
    run(scenario())


def test_comfy_bounds_untrusted_view_response_before_reading_body():
    async def scenario():
        fixture = ComfyFixture()
        async def request(req):
            if req.url.path == '/view':
                return httpx.Response(200, content=b'small', headers={
                    'content-type': 'image/png', 'content-length': str(33 * 1024 * 1024)})
            return await fixture.request(req)
        graph, mapping = selected_workflow()
        provider = ComfyUiProvider(config(), workflow=graph, mapping=mapping,
                                  transport=httpx.MockTransport(request))
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait'))
        assert error.value.code == 'FAILED'
        await provider.release()
        assert not provider.retained_owners
    run(scenario())


@pytest.mark.parametrize('stage', ['readiness', 'image'])
def test_real_loopback_http_cancellation_closes_socket_and_blocks_late_publication(stage):
    async def scenario():
        held, released = asyncio.Event(), asyncio.Event()
        requests, writers, handlers = [], set(), set()
        async def handle(reader, writer):
            handlers.add(asyncio.current_task())
            writers.add(writer)
            try:
                while True:
                    raw = await reader.readuntil(b'\r\n\r\n')
                    first, *headers = raw.decode('ascii').split('\r\n')
                    method, target, _ = first.split(' ')
                    length = next((int(line.split(':', 1)[1]) for line in headers
                                   if line.lower().startswith('content-length:')), 0)
                    if length:
                        await reader.readexactly(length)
                    requests.append((method, target))
                    if (stage == 'readiness' and target == '/system_stats'
                            or stage == 'image' and target.startswith('/view?')):
                        held.set()
                        await reader.read()
                        released.set()
                        break
                    if target == '/prompt':
                        body = {'prompt_id': 'ours'}
                    elif target == '/history/ours':
                        body = {'ours': {'status': {'completed': True}, 'outputs': {
                            '4': {'images': [{'filename': 'image.png', 'type': 'output'}]}}}}
                    elif target == '/queue':
                        body = {'queue_pending': [], 'queue_running': []}
                    else:
                        body = {'system': {}, 'devices': []}
                    encoded = json.dumps(body).encode()
                    writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '
                                 + str(len(encoded)).encode() + b'\r\n\r\n' + encoded)
                    await writer.drain()
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                writer.close()
                await writer.wait_closed()
                writers.discard(writer)
                handlers.discard(asyncio.current_task())
        server = await asyncio.start_server(handle, '127.0.0.1', 0)
        graph, mapping = selected_workflow()
        # This fixture tests cancellation and socket ownership. Client/TLS setup
        # may be slower during the serial suite; explicit deadline tests use clocks.
        production = PapConfig(provider='comfyui',
                               comfy_url='http://127.0.0.1:' + str(server.sockets[0].getsockname()[1]),
                               poll_interval_ms=1)
        provider = ComfyUiProvider(production, workflow=graph, mapping=mapping)
        event = asyncio.Event()
        operation = asyncio.create_task(provider.prepare(event) if stage == 'readiness' else
                                        provider.generate(GenerationParams('portrait'), cancel_event=event))
        try:
            await asyncio.wait_for(held.wait(), 5)
            event.set()
            with pytest.raises(PapError) as error:
                await asyncio.wait_for(operation, 3)
            assert error.value.code == 'CANCELLED'
            await asyncio.wait_for(provider.release(), 3)
            await asyncio.wait_for(released.wait(), 5)
            assert not provider.retained_owners
            if stage == 'readiness':
                assert requests == [('GET', '/system_stats')]
        finally:
            server.close()
            await server.wait_closed()
            for writer in tuple(writers):
                writer.close()
            if handlers:
                await asyncio.wait_for(asyncio.gather(*handlers), 5)
    run(scenario())


@pytest.mark.parametrize('image', [
    {'filename': '../foreign.png'}, {'filename': 'http://foreign/image.png'},
    {'filename': 'out.png', 'subfolder': '../foreign'},
    {'filename': 'out.png', 'type': 'input'}, {'filename': 'out%2f.png'},
])
def test_comfy_untrusted_history_cannot_select_foreign_view_or_paths(image):
    async def scenario():
        fixture = ComfyFixture()
        fixture.unsafe_image = image
        provider = fixture.provider()
        with pytest.raises(PapError):
            await provider.generate(GenerationParams('portrait'))
        assert not any(row[1] == '/view' for row in fixture.requests)
        await provider.release()
    run(scenario())


def test_sync_reference_read_retains_actual_thread_until_cleanup_retry():
    async def scenario():
        fixture = ComfyFixture()
        entered, complete = threading.Event(), threading.Event()
        def reader(path):
            entered.set()
            complete.wait(3)
            return b'late-reference'
        provider = fixture.provider(reference_reader=reader)
        provider.cleanup_timeout = 0.03
        event = asyncio.Event()
        generation = asyncio.create_task(provider.generate(GenerationParams('portrait', reference_image=Path('explicit.png')),
                                                           cancel_event=event))
        while not entered.is_set():
            await asyncio.sleep(0.001)
        event.set()
        with pytest.raises(PapError) as error:
            await generation
        assert error.value.code == 'CLEANUP' and provider.retained_owners and provider.halted
        assert not any(row[1] in ('/prompt', '/upload/image') for row in fixture.requests)
        complete.set()
        await provider.release()
        assert not provider.retained_owners and not provider.halted
    run(scenario())


def png(width=1024, height=1024):
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    raw = (b'\0' + b'\x10\x20\x30' * width) * height
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


ACCOUNT, TOKEN = '0123456789abcdef0123456789abcdef', 'fixture-only-secret'


def cloud_provider(request, **kwargs):
    return CloudProvider(config(provider='cloud'), secrets=lambda: {'account_id': ACCOUNT, 'token': TOKEN},
                         reference_reader=lambda path: png(320, 480),
                         transport=httpx.MockTransport(request), **kwargs)


def test_cloud_exact_readiness_model_and_explicit_multipart_reference():
    async def scenario():
        requests = []
        def request(req):
            requests.append(req)
            assert req.headers['Authorization'] == 'Bearer ' + TOKEN
            assert req.url.host == 'api.cloudflare.com'
            if req.method == 'GET':
                return httpx.Response(200, json={'success': True, 'result': [{'name': CLOUDFLARE_MODEL}]})
            assert str(req.url) == 'https://api.cloudflare.com/client/v4/accounts/' + ACCOUNT + '/ai/run/' + CLOUDFLARE_MODEL
            assert b'name="input_image_0"' in req.content and b'name="width"' in req.content
            return httpx.Response(200, json={'success': True, 'result': {'image': base64.b64encode(png()).decode()}})
        provider = cloud_provider(request)
        await provider.prepare()
        result = await provider.generate(GenerationParams('sunset', reference_image=Path('selected.png'), seed=8))
        assert result.data.startswith(b'\x89PNG') and result.seed == 8
        assert len(requests) == 2
        await provider.release()
        assert not provider.retained_owners
    run(scenario())


@pytest.mark.parametrize('status,code', [(401, 'AUTH'), (403, 'AUTH'), (429, 'RATE_LIMIT'), (503, 'UNAVAILABLE')])
def test_cloud_failure_never_retries_or_exposes_secret(status, code):
    async def scenario():
        seen = []
        def request(req):
            seen.append(req)
            return httpx.Response(status, json={'error': TOKEN})
        provider = cloud_provider(request)
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait', reference_image=Path('selected.png')))
        assert error.value.code == code and TOKEN not in str(error.value) and len(seen) == 1
        if code == 'UNCERTAIN':
            assert provider.halted and provider in provider.retained_owners
            with pytest.raises(PapError) as cleanup:
                await provider.release()
            assert cleanup.value.code == 'UNCERTAIN'
        else:
            await provider.release()
    run(scenario())


def test_cloud_missing_credentials_model_and_reference_refuse_before_billable_request():
    async def scenario():
        def forbidden(req):
            pytest.fail('unconfigured cloud called server')
        missing = CloudProvider(config(provider='cloud'), transport=httpx.MockTransport(forbidden))
        with pytest.raises(PapError):
            await missing.prepare()
        await missing.release()
        wrong_model = cloud_provider(forbidden, model='foreign-model')
        with pytest.raises(PapError):
            await wrong_model.prepare()
        await wrong_model.release()
        no_reference = cloud_provider(forbidden)
        with pytest.raises(PapError):
            await no_reference.generate(GenerationParams('portrait'))
        await no_reference.release()
    run(scenario())


def test_cloud_lost_ack_retains_uncertain_submission_after_http_task_closes():
    async def scenario():
        seen = []
        def request(req):
            seen.append(req)
            raise httpx.ReadError(TOKEN)
        provider = cloud_provider(request)
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait', reference_image=Path('selected.png')))
        assert error.value.code == 'UNCERTAIN' and provider in error.value.owners
        assert TOKEN not in str(error.value) and len(seen) == 1
        with pytest.raises(PapError) as cleanup:
            await provider.release()
        assert cleanup.value.code == 'UNCERTAIN' and provider in provider.retained_owners
    run(scenario())


@pytest.mark.parametrize('image', ['invalid base64!', base64.b64encode(b'not-image').decode(),
                                   base64.b64encode(png(32, 32)).decode()])
def test_cloud_invalid_and_wrong_dimensions_never_return_output(image):
    async def scenario():
        provider = cloud_provider(lambda req: httpx.Response(200, json={'success': True, 'result': {'image': image}}))
        with pytest.raises(PapError) as error:
            await provider.generate(GenerationParams('portrait', reference_image=Path('selected.png')))
        assert error.value.code == 'FAILED'
        await provider.release()
    run(scenario())


def test_cancelled_reference_thread_adopts_late_cleanup_handle_until_release():
    async def scenario():
        class Owner:
            closed = False
            calls = 0
            def close(self):
                self.calls += 1
                self.closed = True
                return True
        owner = Owner()
        entered, complete = threading.Event(), threading.Event()
        def reader(path):
            entered.set()
            assert complete.wait(2)
            raise PapError('CLEANUP', owners=(owner,))
        provider = ComfyFixture().provider(reference_reader=reader)
        event = asyncio.Event()
        generation = asyncio.create_task(provider.generate(
            GenerationParams('portrait', reference_image=Path('selected.png')), cancel_event=event))
        while not entered.is_set():
            await asyncio.sleep(.001)
        actual = next(iter(provider._tasks))
        event.set()
        complete.set()
        with pytest.raises(PapError) as error:
            await generation
        assert error.value.code == 'CLEANUP' and owner in provider.retained_owners
        assert not owner.closed and provider.halted
        await provider.release()
        assert owner.closed and owner.calls == 1 and not provider.retained_owners
        assert not provider.halted
        # Reobservation of an old acquisition error cannot reacquire a closed native handle.
        provider._escaped.observe(actual)
        assert not provider.retained_owners
        await provider.release()
        assert owner.calls == 1
    run(scenario())


def test_late_factory_cleanup_error_preserves_handle_and_blocks_local_fallback():
    async def scenario():
        class Owner:
            closed = False
            def close(self):
                self.closed = True
                return True
        owner, entered, complete, now = Owner(), asyncio.Event(), asyncio.Event(), [10.0]
        async def factory(cfg):
            entered.set()
            await complete.wait()
            raise PapError('CLEANUP', owners=(owner,))
        second = FixtureProvider('sdcpp')
        resolver = ProviderResolver(config(provider='auto', auto_order=['comfyui', 'sdcpp']),
                                    factories={'comfyui': factory, 'sdcpp': lambda cfg: second},
                                    clock=lambda: now[0])
        preparation = asyncio.create_task(resolver.prepare())
        await entered.wait()
        now[0] += 1
        complete.set()
        with pytest.raises(PapError) as error:
            await preparation
        assert error.value.code == 'CLEANUP' and owner in resolver.retained_owners
        assert not second.order and not owner.closed
        await resolver.release()
        assert owner.closed and not resolver.retained_owners and not resolver.halted
    run(scenario())
