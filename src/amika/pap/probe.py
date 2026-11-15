"""Fresh native Foto/PAP fixture with synthetic planner and ComfyUI transports."""

import asyncio
import json
from pathlib import Path
from threading import Event, get_ident
import time

import httpx
from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication

from amika.conversation.probe import _selection
from amika.core.paths import AppPaths
from amika.pap.job_manager import JobManager
from amika.pap.providers.comfyui import ComfyUiProvider
from amika.pap.runtime import PapRuntime
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from amika.ui.chat_window import ChatWindow


def _fixture_image():
    image = QImage(32, 32, QImage.Format.Format_RGB888)
    image.fill(0x6273A4)
    data, buffer = QByteArray(), QBuffer()
    buffer.setBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, 'PNG'):
        raise RuntimeError('photo_fixture_failed')
    buffer.close()
    return bytes(data)


def _workflow():
    graph = {
        '1': {'class_type': 'PhotoPrompt', '_meta': {'title': 'Photo Prompt'},
              'inputs': {'positive': '', 'negative': '', 'resolution': 768}},
        '2': {'class_type': 'LoadImage', '_meta': {'title': 'Identity Reference'},
              'inputs': {'image': 'reference.png'}},
        '3': {'class_type': 'KSampler', '_meta': {'title': 'Photo Sampler'},
              'inputs': {'seed': 0, 'steps': 12, 'cfg': 3.0}},
        '4': {'class_type': 'SaveImage', '_meta': {'title': 'Save Photo'},
              'inputs': {'images': ['3', 0], 'filename_prefix': 'Photo'}},
    }
    mapping = {'nodes': {
        'prompt': {'title': 'Photo Prompt', 'fields': {'positive': 'positive',
                   'negative': 'negative', 'resolution': 'resolution'}},
        'reference': {'title': 'Identity Reference', 'fields': {'image': 'image'}},
        'sampler': {'title': 'Photo Sampler', 'fields': {'seed': 'seed', 'steps': 'steps', 'cfg': 'cfg'}},
        'save': {'title': 'Save Photo', 'fields': {'filenamePrefix': 'filename_prefix'}},
    }}
    return graph, mapping


def run_pap_probe(data, report):
    data, report = _selection(Path(data), Path(report))
    app = QApplication.instance() or QApplication(['amika-pap-probe'])
    gui_thread = get_ident()
    checks, clients, streams, providers, io_threads, graphs = {}, [], [], [], [], []
    phase = ['ready']
    counters = {'planner': 0, 'submission': 0, 'upload': 0, 'download': 0, 'interrupt': 0}
    pending = {}
    entered = {'generation': Event(), 'readiness': Event()}
    reference_bytes = _fixture_image()
    graph, mapping = _workflow()
    card = {'name': 'Fixture Witch', 'promptTemplate':
            'Preserve selected identity. Pose {pose}; expression {expression}; '
            'background {background}; camera {cameraAngle}; light {lighting}.',
        'negativePrompt': 'blur', 'whitelist': {
            'pose': {'selfie': 'holding camera', 'standing': 'standing naturally'},
            'ekspresi': {'smile': 'smiling'}, 'latar': {'room': 'indoors'},
            'sudut_kamera': {'front': 'front view'}, 'pencahayaan': {'day': 'daylight'},
            'pakaian': {'reference.png': 'selected identity'}, 'emotion': ['netral']},
        'defaults': {'pose': 'selfie', 'pakaian': 'reference.png', 'caption': 'Fixture photo.'}}
    selection = {'provider': 'comfyui', 'preset': 'cepat', 'comfyUrl': 'http://127.0.0.1:8188',
                 'cooldownMs': 0, 'dailyLimit': 20, 'maxQueue': 1, 'autoCloseSeconds': 0,
                 'healthTimeoutMs': 1500, 'cleanupTimeoutMs': 2000, 'pollIntervalMs': 5}
    for name, value in (('card', card), ('workflow', graph), ('mapping', mapping)):
        path = data / (name + '.json')
        path.write_text(json.dumps(value), encoding='utf-8')
        selection[name + '_path'] = str(path)
    reference = data / 'reference.png'
    reference.write_bytes(reference_bytes)
    selection['reference_path'] = str(reference)

    class Bytes(httpx.AsyncByteStream):
        def __init__(self, payload):
            self.payload, self.closed = payload, False
            streams.append(self)

        async def __aiter__(self):
            yield self.payload
            await asyncio.sleep(0)

        async def aclose(self):
            self.closed = True

    def response(payload, status=200, mime='application/json'):
        if not isinstance(payload, bytes):
            payload = json.dumps(payload).encode()
        return httpx.Response(status, headers={'content-type': mime}, stream=Bytes(payload))

    async def handle(request):
        io_threads.append(get_ident())
        path = request.url.path
        if path.endswith('/chat/completions'):
            counters['planner'] += 1
            body = json.loads(request.content)
            if body.get('stream'):
                text = ('invalid fixture JSON' if phase[0] == 'fallback' else
                        json.dumps({'pose': 'standing', 'caption': 'Fixture photo.', 'emotion': 'netral'}))
                event = {'choices': [{'delta': {'content': text}}]}
                payload = ('data: ' + json.dumps(event) + '\n\ndata: [DONE]\n\n').encode()
                return response(payload, mime='text/event-stream')
            raise RuntimeError('unexpected_fixture_protocol')
        if path == '/system_stats':
            if phase[0] == 'unavailable':
                return response({'private': 'fixture detail'}, status=503)
            if phase[0] == 'held-readiness':
                entered['readiness'].set()
                await asyncio.Event().wait()
            return response({'system': {}, 'devices': []})
        if path == '/upload/image':
            counters['upload'] += 1
            return response({'name': 'uploaded-reference.png', 'subfolder': '', 'type': 'input'})
        if path == '/prompt':
            body = json.loads(request.content)
            counters['submission'] += 1
            prompt_id = 'fixture-' + str(counters['submission'])
            graphs.append(body['prompt'])
            pending[prompt_id] = [0, prompt_id, {}, {'client_id': body['client_id']}, []]
            return response({'prompt_id': prompt_id})
        if path.startswith('/history/'):
            prompt_id = path.rsplit('/', 1)[-1]
            if phase[0] == 'held-generation':
                entered['generation'].set()
                await asyncio.Event().wait()
            pending.pop(prompt_id, None)
            return response({prompt_id: {'status': {'completed': True, 'status_str': 'success'},
                'outputs': {'4': {'images': [{'filename': 'fixture.png', 'subfolder': '', 'type': 'output'}]}}}})
        if path == '/view':
            counters['download'] += 1
            return response(reference_bytes, mime='image/png')
        if path == '/queue':
            if request.method == 'POST':
                for prompt_id in json.loads(request.content).get('delete', []):
                    pending.pop(prompt_id, None)
                return response({})
            return response({'queue_pending': list(pending.values()),
                             'queue_running': [[0, 'foreign-fixture', {}, {'client_id': 'foreign'}, []]]})
        if path == '/interrupt':
            counters['interrupt'] += 1
            return response({})
        raise RuntimeError('unexpected_fixture_endpoint')

    document = empty_settings()
    document['profiles']['fixture'] = {'adapter': 'openaiCompatible',
        'baseUrl': 'https://provider.test/v1', 'flags': {'supportsJsonMode': True}}
    document['slots']['llm'] = {'profile': 'fixture', 'model': 'fixture-planner'}
    document['slots']['planner'] = {'followLlm': True}

    def client():
        value = httpx.AsyncClient(transport=httpx.MockTransport(handle), follow_redirects=False)
        clients.append(value)
        return value

    class FixtureRegistry(ProviderRegistry):
        def __init__(self):
            self.fixture_client = client()
            super().__init__(document, None, client=self.fixture_client)

        async def aclose(self):
            await super().aclose()
            await self.fixture_client.aclose()

    def registry():
        return FixtureRegistry()

    def provider(config):
        value = ComfyUiProvider(config, workflow=graph, mapping=mapping,
                               reference_reader=lambda path: reference_bytes, client_factory=client)
        providers.append(value)
        return value

    def manager(*args, **kwargs):
        return JobManager(*args, clock=lambda: 1794704400., **kwargs)

    def runtime(paths, registry_factory):
        return PapRuntime(paths, registry_factory, manager_factory=manager,
                          provider_factories={'comfyui': provider})

    window = None
    failed = False

    def pump(predicate, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            app.processEvents()
            if window is not None:
                window.pap.tick()
            if predicate():
                return
            time.sleep(.003)
        raise RuntimeError('photo_fixture_failed')

    def jobs():
        return window.pap.last_snapshot.get('jobs', [])

    def charge():
        return window.pap.last_snapshot.get('quota', {}).get('count')

    try:
        window = ChatWindow(AppPaths(data), registry_factory=registry, pap_runtime_factory=runtime)
        window.show()
        app.processEvents()
        checks['opening_is_lazy_and_photos_default_off'] = (
            window.pap.runtime is None and not window.pap.enabled and not clients and not (data / 'pap').exists())
        window.pap.checkbox.setChecked(True)
        dialog = window.pap.open_dialog()
        checks['enabling_does_not_open_provider_or_selected_files'] = not clients and not (data / 'pap').exists()
        assert dialog.configure(selection)
        pump(lambda: window.pap.ready and not window.pap._pending)
        checks['explicit_selected_native_configuration_is_off_gui_thread'] = not clients and window.pap.ready
        window.input.setPlainText('pap dong')
        assert window.send()
        pump(lambda: len(jobs()) == 1 and jobs()[0]['state'] == 'ready')
        pump(lambda: dialog.image.pixmap() is not None and not dialog.image.pixmap().isNull())
        checks['typed_photo_request_uses_native_jobs_without_synthetic_history'] = (
            window._active is None and not window._history and not window.memory.enabled)
        checks['whitelisted_planner_maps_only_selected_workflow_scalars'] = (
            graphs[0]['1']['inputs']['positive'].startswith('Preserve selected identity.')
            and 'standing naturally' in graphs[0]['1']['inputs']['positive']
            and graphs[0]['2']['inputs']['image'] == 'uploaded-reference.png'
            and graphs[0]['3']['inputs']['steps'] == 12)
        checks['validated_owned_image_reaches_native_preview_after_cleanup'] = (
            jobs()[0]['output']['width'] == 32 and jobs()[0]['output']['height'] == 32
            and not any(provider.retained_owners for provider in providers))
        checks['ready_caption_is_plain_content_without_assumed_voice_evidence'] = (
            dialog.result_status.text().startswith('Fixture photo.')
            and dialog.result_status.textFormat() == Qt.TextFormat.PlainText and not window._history)
        checks['successful_generation_charges_daily_quota_once'] = charge() == 1
        checks['unknown_eta_is_not_fabricated'] = jobs()[0]['etaSeconds'] is None

        phase[0] = 'fallback'
        pump(lambda: not window.pap._pending)
        assert dialog.request('pap with invalid planner fixture')
        pump(lambda: len(jobs()) == 2 and jobs()[-1]['state'] == 'ready')
        pump(lambda: not window.pap._pending)
        checks['malformed_planner_falls_back_only_to_selected_card_defaults'] = (
            'holding camera' in graphs[-1]['1']['inputs']['positive']
            and 'invalid planner' not in graphs[-1]['1']['inputs']['positive'] and charge() == 2)

        phase[0] = 'held-generation'
        assert dialog.request('pap pending fixture')
        pump(lambda: entered['generation'].is_set() and len(jobs()) == 3)
        pump(lambda: not window.pap._pending)
        first = jobs()[-1]['id']
        assert dialog.request('pap queued fixture')
        pump(lambda: len(jobs()) == 4 and jobs()[-1]['state'] == 'queued')
        pump(lambda: not window.pap._pending)
        queued = jobs()[-1]['id']
        previous = counters['submission']
        assert dialog.request('pap queue overflow fixture')
        pump(lambda: not window.pap._pending)
        checks['native_reservations_bound_queue_before_planning'] = len(jobs()) == 4 and counters['submission'] == previous
        assert dialog.cancel(queued)
        pump(lambda: any(job['id'] == queued and job['state'] == 'cancelled' for job in jobs()))
        checks['queued_cancellation_refunds_only_its_reservation'] = (
            charge() == 3 and window.pap.last_snapshot['quota']['reserved'] == 0
            and any(job['id'] == first and job['state'] == 'generating' for job in jobs()))
        assert window.cancel()
        pump(lambda: any(job['id'] == first and job['state'] == 'cancelled' for job in jobs()))
        pump(lambda: not window.pap.busy)
        pump(lambda: not window.pap._pending)
        pump(lambda: window.pap.last_snapshot.get('activeJobId') is None
             and window.pap.last_snapshot.get('retainedOwnerCount') == 0 and not pending)
        checks['stop_cancels_started_photo_without_refunding_or_publishing'] = (
            charge() == 3 and all(not job.get('output') for job in jobs() if job['id'] in (first, queued)))
        checks['scoped_remote_cleanup_never_interrupts_foreign_job'] = counters['interrupt'] == 0 and not pending

        phase[0] = 'unavailable'
        before = counters['planner']
        assert dialog.request('pap unavailable fixture')
        pump(lambda: len(jobs()) == 5 and jobs()[-1]['state'] == 'failed')
        pump(lambda: not window.pap._pending)
        checks['unavailable_provider_skips_planner_and_refunds_admission'] = (
            counters['planner'] == before and charge() == 3 and jobs()[-1]['error'] == 'UNAVAILABLE')

        phase[0] = 'held-readiness'
        assert dialog.request('pap held readiness fixture')
        pump(lambda: entered['readiness'].is_set())
        assert dialog.cancel()
        pump(lambda: len(jobs()) == 6 and jobs()[-1]['state'] == 'cancelled' and not window.pap.busy)
        pump(lambda: not window.pap._pending)
        checks['cancelled_readiness_never_reaches_planner_or_submission'] = (
            counters['planner'] == before and charge() == 3 and counters['submission'] == 3)

        phase[0] = 'ready'
        assert dialog.configure({**selection, 'dailyLimit': 3})
        pump(lambda: window.pap.ready and not window.pap._pending and window.pap.last_snapshot['quota']['limit'] == 3)
        checks['quota_and_native_output_tokens_survive_explicit_reconfiguration'] = charge() == 3 and any(
            job['state'] == 'ready' and job.get('output') for job in jobs())
        assert dialog.request('pap over daily limit fixture')
        pump(lambda: not window.pap._pending)
        checks['persisted_daily_limit_refuses_without_new_provider_work'] = counters['submission'] == 3 and counters['planner'] == before
        checks['all_provider_io_runs_off_qt'] = bool(io_threads) and all(value != gui_thread for value in io_threads)
        checks['status_and_snapshots_exclude_prompts_credentials_and_paths'] = not any(
            value in json.dumps(window.pap.last_snapshot) for value in
            ('positive_prompt', 'negative_prompt', 'reference_path', 'provider.test', str(data), 'Bearer'))
    except Exception:
        failed = True
    finally:
        phase[0] = 'ready'
        if window is not None:
            window.close()
            clean = window.shutdown(timeout=5)
            app.processEvents()
        else:
            clean = True
        checks['all_native_windows_threads_provider_and_http_owners_closed'] = (
            clean and all(item.is_closed for item in clients) and all(item.closed for item in streams)
            and all(not item.retained_owners for item in providers)
            and (window is None or not window.isVisible() and
                 (window.pap.dialog is None or not window.pap.dialog.isVisible())))
    result = {'valid': not failed and bool(checks) and all(checks.values()), 'checks': checks,
        'provider_fixture': True, 'image_fixture': True, 'real_provider_contacted': False,
        'physical_image_generation_verified': False, 'managed_engine_verified': False,
        'full_feature_parity': False, 'release_accepted': False,
        'owned_workers_stopped': checks['all_native_windows_threads_provider_and_http_owners_closed'],
        'planner_requests': counters['planner'], 'image_submissions': counters['submission'],
        'reference_uploads': counters['upload'], 'image_downloads': counters['download']}
    if failed:
        result['code'] = 'photo_fixture_failed'
    report.write_text(json.dumps(result), encoding='utf-8')
    return result
