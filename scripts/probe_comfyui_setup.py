"""Review, install and reopen the pinned ComfyUI candidate in isolated storage."""

import argparse
import asyncio
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from PySide6.QtCore import QBuffer, QCoreApplication, QEventLoop, QIODevice
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from amika.pap.contracts import GenerationParams
from amika.pap.providers.managed import ComfyUiManagedProvider
from amika.pap.storage import inspect_image
from amika.setup.engine_install import EngineInstaller
from amika.setup.engine_manifest import read_manifest
from amika.setup.engine_runtime import EngineSettingsRuntime
from amika.setup.engine_store import EngineInstallStore, open_write, pin_mutable
from amika.ui.engine_settings_window import EngineSettingsWindow


_REPO = Path(__file__).resolve().parents[1]
_CATALOG_SHA256 = '67fe799f00eef9bf92caeacebb372288ed199881a2c94d11471cb5dea9623dfe'
_WORKFLOW_SHA256 = '19ba1891e76806fee66bdf628daa576a828e4f1eadf870f738b6c6ef3d39bcc4'
_MAPPING = {'nodes': {
    'prompt': {'id': '5', 'fields': {'positive': 'prompt', 'negative': 'negative_prompt',
                                    'resolution': 'resolution'}},
    'reference': {'id': '11', 'fields': {'image': 'image'}},
    'sampler': {'id': '8', 'fields': {'seed': 'seed', 'steps': 'steps', 'cfg': 'cfg'}},
    'save': {'id': '10', 'fields': {'filenamePrefix': 'filename_prefix'}},
}}


def _load_catalog():
    return read_manifest(_REPO / 'assets/managed-comfyui-candidate.json',
                         expected_sha256=_CATALOG_SHA256)


def _review(root, models):
    app = QCoreApplication([])
    runtime = EngineSettingsRuntime(app, root=root, manifest_loader=_load_catalog)
    event_loop = QEventLoop(app)
    result = None

    def finish(event):
        nonlocal result
        if event['status'] != 'progress':
            result = event
            event_loop.quit()

    runtime.event.connect(finish)
    try:
        runtime.submit('plan', engine='comfyui', variant='auto', local_paths=tuple(map(str, models)))
        event_loop.exec()
    finally:
        if not runtime.shutdown(30):
            raise RuntimeError('The Setup review worker still owns resources.')
    if result is None:
        raise RuntimeError('The Setup review ended before the worker reported a result.')
    return result


def _setup(root):
    app = QApplication([])
    window = EngineSettingsWindow(SimpleNamespace(root=root),
                                  runtime_factory=partial(EngineSettingsRuntime,
                                                          manifest_loader=_load_catalog))
    try:
        window.exec()
    finally:
        if not window.shutdown(30):
            raise RuntimeError('The Setup worker still owns resources.')
    app.processEvents()


def _reference_image():
    image = QImage(128, 128, QImage.Format.Format_RGB32)
    image.fill(QColor(88, 115, 140))
    buffer = QBuffer()
    try:
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, 'PNG'):
            raise RuntimeError('Could not encode the synthetic PAP reference.')
        return bytes(buffer.data())
    finally:
        buffer.close()


async def _generate(root, workflow_path, *, expect_cuda):
    with workflow_path.open('rb') as stream:
        raw = stream.read(4097)
    if sha256(raw).hexdigest() != _WORKFLOW_SHA256:
        raise ValueError('The selected workflow does not match the reviewed Qwen graph.')
    graph = json.loads(raw)
    graph['11']['inputs']['image'] = 'synthetic.png'
    reference = _reference_image()
    provider = ComfyUiManagedProvider(
        {'job_timeout_s': 600, 'managed_prepare_timeout_s': 600, 'cleanup_timeout_s': 10},
        data_root=root, manifest_loader=_load_catalog, workflow=graph, mapping=_MAPPING,
        reference_reader=lambda _: reference,
    )
    params = GenerationParams('A blue ceramic mug on a stone table', 'text',
                              Path('synthetic.png'), seed=4242)
    service = None
    try:
        await provider.prepare()
        service = provider._service
        stats = await provider._json('GET', service.base_url + '/system_stats', provider.clock() + 10)
        devices = [device['name'] for device in stats['devices'] if device['type'] == 'cuda']
        if expect_cuda and not devices:
            raise RuntimeError('The managed ComfyUI process did not report a CUDA device.')
        result = await provider.generate(params)
    finally:
        await provider.release()
    if (provider.retained_owners or provider.halted or service is None
            or service.process.active or service.process.cleanup_pending):
        raise RuntimeError('Managed PAP cleanup is incomplete.')
    width, height, extension = inspect_image(result.data)
    if (width, height, extension) != (params.resolution, params.resolution, 'png'):
        raise ValueError('The managed PAP result has unexpected dimensions or format.')
    image = root / f'pap-reopen-{uuid4().hex}.png'
    with pin_mutable(root), open_write(image) as output:
        output.write(result.data)
    return {'width': width, 'height': height, 'sha256': sha256(result.data).hexdigest(), 'cuda_devices': devices,
            'image': str(image)}


def _reopen(root, workflow):
    manifest = _load_catalog()
    store = EngineInstallStore(root)
    plan = store.selected_plan('comfyui', manifest=manifest)
    if plan is None:
        raise RuntimeError('Complete the candidate installation in native Setup first.')
    report = {'plan_sha256': plan.digest, 'local_model_ids': plan.local_model_ids}
    if workflow is None:
        service = EngineInstaller(store).start_comfyui_installation(plan, manifest=manifest)
        if not service.close() or service.process.active or service.process.cleanup_pending:
            raise RuntimeError('The managed ComfyUI service did not shut down.')
    else:
        report['generation'] = asyncio.run(_generate(root, workflow,
                                                     expect_cuda=plan.hardware.gpu_vendor == 'nvidia'))
    report.update(reopened=True, owned_shutdown_verified=True)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    review = commands.add_parser('review', help='Verify selected models and review the plan without installation')
    review.add_argument('--models', required=True, nargs=3, type=Path)
    setup = commands.add_parser('setup', help='Open the native review and installation window')
    reopen = commands.add_parser('reopen', help='Verify the selected receipt and owned startup in a new process')
    reopen.add_argument('--workflow', type=Path, help='Generate a test image using the pinned selfie.api.json')
    for command in (review, setup, reopen):
        command.add_argument('--data-dir', type=Path, required=True)
    args = parser.parse_args()
    root = args.data_dir.absolute()
    local = _REPO / '.local'
    if ('..' in root.parts or root == local or not root.is_relative_to(local) or root.resolve() != root):
        parser.error('Choose an isolated directory inside the repository .local directory.')
    if args.command == 'review':
        event = _review(root, args.models)
        if event['status'] != 'ok':
            print(json.dumps({'reviewed': False, 'code': event['code']}))
            return 1
        plan = event['value']
        evidence = {name: plan[name] for name in ('digest', 'ready', 'local_model_ids',
                                                 'required_bytes', 'download_bytes', 'review_blockers')}
        evidence['free_bytes'] = plan['review_hardware']['free_bytes']
        print(json.dumps(evidence, indent=2))
        return 0 if plan['ready'] else 2
    if args.command == 'setup':
        _setup(root)
    else:
        print(json.dumps(_reopen(root, args.workflow), indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
