"""Lazy native photo service with one retained asynchronous owner."""

import asyncio
from collections.abc import Mapping
from pathlib import Path
from threading import RLock
import time

from amika.core.worker import AsyncWorker
from amika.core.messages import freeze
from .config import PapConfig
from .contracts import PapError
from .image_provider import CleanupOwners


class PapRuntime:
    def __init__(self, paths, registry_factory, *, worker_factory=AsyncWorker,
                 manager_factory=None, resolver_factory=None, planner_factory=None,
                 provider_factories=None, output_store_factory=None):
        self.paths, self.registry_factory = paths, registry_factory
        self._worker_factory = worker_factory
        self._manager_factory, self._resolver_factory = manager_factory, resolver_factory
        self._planner_factory, self._output_factory = planner_factory, output_store_factory
        self._provider_factories = dict(provider_factories or {})
        self.manager = self.config = self.outputs = None
        self._worker = self._close_future = None
        self._start_failed = self._closing = self.halted = self._ready = False
        self._lock = RLock()
        self._commands = None
        self._io_tasks = set()
        self._close_started = None
        self.retained_owners = []
        self._escaped = CleanupOwners(exclude=(self,), on_add=self._retain)

    @property
    def ready(self):
        return self._ready and not self._closing and not self.halted

    def _retain(self, owner):
        if owner is not None and all(owner is not item for item in self.retained_owners):
            self.retained_owners.append(owner)
        self.halted, self._ready = True, False

    def _observe(self):
        # Pending file tasks are ordinary ownership while the manager is running.
        # Only the manager's explicit halted state means cleanup failed.
        if self.manager is not None and getattr(self.manager, 'halted', False):
            for owner in getattr(self.manager, 'retained_owners', ()):
                self._retain(owner)
            self._retain(self.manager)

    async def _file(self, function, *args):
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        self._io_tasks.add(task)
        def finished(item):
            self._escaped.observe(item)
            self._io_tasks.discard(item)
        task.add_done_callback(finished)
        # A cancelled caller cannot cancel the actual filesystem/codec operation.
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            self._escaped.add(task)
            raise
        except BaseException as error:
            self._escaped.adopt_error(error)
            raise

    async def _retry_owned(self):
        # A stopped waiter does not establish completion of its actual file thread.
        if self._io_tasks:
            return False
        timeout = getattr(self.config, 'cleanup_timeout_s', 2)
        clean = await self._escaped.close(timeout)
        confirmed = tuple(self._escaped.confirmed)
        self._escaped.confirmed.clear()
        self.retained_owners = [owner for owner in self.retained_owners
                                if all(owner is not closed for closed in confirmed)]
        return clean

    async def _retry_cleanup(self):
        manager = self.manager
        known = ((manager, *getattr(manager, 'retained_owners', ())) if manager is not None else ())
        if manager is not None:
            if await manager.retry_cleanup() is not True or manager.halted:
                self._observe()
                return self._snapshot()
            # Only the manager's own proven closed owners may be released here.
            self._forget_manager_proof(known)
        clean = await self._retry_owned()
        if clean and not self.retained_owners and not self._io_tasks:
            self.halted = False
            self._ready = manager is not None
        return self._snapshot()

    def _forget_manager_proof(self, known):
        for owner in known:
            pending = self._escaped.tasks.get(id(owner))
            if pending is not None and not pending.done():
                continue
            if pending is not None:
                self._escaped.observe(pending)
            self._escaped._remove(owner)
            self.retained_owners = [item for item in self.retained_owners if item is not owner]

    @staticmethod
    def _selected(selection):
        from .storage import inspect_image, read_selected, selected_json
        from .slot_matcher import validate_card
        values = dict(selection)
        selected = {key: values.pop(key, None) for key in
                    ('card_path', 'reference_path', 'workflow_path', 'mapping_path')}
        config = PapConfig.from_mapping(values)
        if not selected['card_path'] or not selected['reference_path']:
            raise PapError('BAD_REQUEST')
        card = validate_card(selected_json(selected['card_path']))
        reference = Path(selected['reference_path'])
        data = read_selected(reference, 32 * 1024 * 1024)
        inspect_image(data)
        references = {reference.name: reference}
        workflow = selected_json(selected['workflow_path'], 4 * 1024 * 1024) if selected['workflow_path'] else None
        mapping = selected_json(selected['mapping_path']) if selected['mapping_path'] else None
        if workflow is not None or mapping is not None:
            from .workflow_mapping import validate_workflow, resolve_mapping
            workflow = validate_workflow(workflow)
            resolve_mapping(workflow, mapping)
        if config.provider in ('auto', 'comfyui'):
            from .providers.comfyui import checked_comfy_url
            checked_comfy_url(config.comfy_url, config.allow_lan)
        return config, card, references, reference, data, workflow, mapping

    def _cloud_secrets(self):
        # Invoked by the explicitly selected Cloud provider on its owned I/O task.
        from amika.settings.store import SettingsStore
        from amika.settings.secrets import SecretStore
        settings = SettingsStore(self.paths).read()
        cloud = settings.get('images', {}).get('cloud', {})
        secret = SecretStore(self.paths).get('pap-cloudflare', 'https://api.cloudflare.com')
        return {'accountId': cloud.get('accountId'), 'token': secret.get('apiKey')}

    async def _configure(self, selection):
        if self.manager is not None:
            # Reconfiguration cannot replace a manager with accepted uncertain work.
            if self.manager.halted or not await self.manager.close():
                self._observe()
                self._retain(self.manager)
                raise PapError('CLEANUP')
            self.manager = None
            self._ready = False
        config, card, refs, reference, data, workflow, mapping = await self._file(self._selected, selection)
        if self._closing:
            raise PapError('CANCELLED')
        from .job_manager import JobManager
        from .planner import Planner
        from .provider_resolver import ProviderResolver
        from .providers.comfyui import ComfyUiProvider
        from .providers.cloud import CloudProvider
        from .providers.sdcpp import SdCppProvider
        from .providers.managed import ComfyUiManagedProvider
        from .storage import OutputStore
        def reference_reader(path, *_):
            if Path(path) != reference:
                raise PapError('BAD_REQUEST')
            return data
        factories = {
            'comfyui': lambda cfg: ComfyUiProvider(cfg, workflow=workflow, mapping=mapping,
                                                  reference_reader=reference_reader),
            'cloud': lambda cfg: CloudProvider(cfg, secrets=self._cloud_secrets,
                                               reference_reader=reference_reader),
            'sdcpp': lambda cfg: SdCppProvider(cfg, data_root=self.paths.root,
                                              reference_reader=reference_reader),
            'comfyui-managed': lambda cfg: ComfyUiManagedProvider(cfg, data_root=self.paths.root,
                workflow=workflow, mapping=mapping, reference_reader=reference_reader),
            **self._provider_factories,
        }
        resolver_type = self._resolver_factory or ProviderResolver
        def resolver():
            return resolver_type(config, factories=factories)
        planner = (self._planner_factory or Planner)(config, card, refs,
                                                     registry_factory=self.registry_factory)
        self.outputs = (self._output_factory or OutputStore)(self.paths)
        async def publish(result, job_id):
            return await self._file(self.outputs.publish, result, job_id)
        async def recover_output(job_id, seed):
            return await self._file(self.outputs.recover, job_id, seed)
        recovery = {'recover_output': recover_output} if callable(getattr(self.outputs, 'recover', None)) else {}
        self.manager = (self._manager_factory or JobManager)(self.paths, config, resolver,
                                                            planner=planner, publisher=publish,
                                                            **recovery)
        self.config = config
        await self.manager.open()
        self._observe()
        self._ready = not self.halted
        return self._snapshot()

    def _snapshot(self):
        value = self.manager.snapshot() if self.manager is not None else {'jobs': [], 'halted': False}
        return {**value, 'configured': self._ready, 'autoCloseSeconds':
                self.config.auto_close_seconds if self.config is not None else 0}

    @staticmethod
    def _decoded_image(data):
        from PySide6.QtGui import QImage
        from .storage import inspect_image
        inspect_image(data)
        image = QImage.fromData(data)
        if image.isNull():
            raise PapError('BAD_REQUEST')
        return image

    @classmethod
    def _thumbnail(cls, data):
        from PySide6.QtCore import Qt
        return cls._decoded_image(data).scaled(
            640, 640, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)

    async def _handle(self, request):
        operation, values = request
        closed = False
        if self._commands is None:
            self._commands = asyncio.Lock()
        try:
            # Snapshot may run while a request owns provider tasks; all commands
            # still execute in this loop and admission has no Qt-side mutation.
            async with self._commands:
                if operation == 'close':
                    known = ((self.manager, *getattr(self.manager, 'retained_owners', ()))
                             if self.manager is not None else ())
                    if self.manager is not None and not await self.manager.close():
                        return False
                    self._forget_manager_proof(known)
                    if self._io_tasks:
                        return False
                    clean = await self._retry_owned()
                    if clean and not self.retained_owners:
                        self.halted = False
                        closed = True
                    return clean
                if self._closing:
                    raise PapError('CANCELLED')
                if operation == 'configure':
                    return await self._configure(values)
                if operation == 'retry_cleanup':
                    return await self._retry_cleanup()
                if operation == 'open_gallery':
                    from .storage import OutputStore
                    outputs = self.outputs
                    if outputs is None:
                        outputs = (self._output_factory or OutputStore)(self.paths)
                    return await self._file(outputs.open_gallery)
                if self.manager is None:
                    raise PapError('UNAVAILABLE')
                if operation == 'snapshot':
                    return self._snapshot()
                if operation == 'request':
                    if not self.ready:
                        raise PapError('CLEANUP' if self.halted else 'UNAVAILABLE')
                    return await self.manager.request(values.get('text', ''), values.get('turn_id', ''))
                if operation == 'cancel':
                    if values.get('job_id') is None:
                        return await self.manager.cancel_all()
                    return await self.manager.cancel(values.get('job_id'))
                if operation in ('read_image', 'copy_image'):
                    data = await self._file(self.outputs.read, values.get('token'))
                    decode = self._thumbnail if operation == 'read_image' else self._decoded_image
                    return await self._file(decode, data)
                if operation == 'save_image':
                    return await self._file(self.outputs.save_as, values.get('token'), values.get('path'))
                raise PapError('BAD_REQUEST')
        except PapError as error:
            self._escaped.adopt_error(error, exclude=(self.manager, self._worker))
            raise
        except asyncio.CancelledError:
            raise
        except Exception:
            raise PapError('FAILED') from None
        finally:
            if not closed:
                self._observe()

    def submit(self, operation, payload=None):
        if (operation not in ('configure', 'request', 'cancel', 'snapshot', 'read_image', 'retry_cleanup',
                              'copy_image', 'save_image', 'open_gallery')
                or payload is not None and not isinstance(payload, Mapping)):
            raise PapError('BAD_REQUEST')
        try:
            values = dict(payload or {})
            for key in ('card_path', 'reference_path', 'workflow_path', 'mapping_path'):
                if isinstance(values.get(key), Path):
                    values[key] = str(values[key])
            if operation == 'save_image' and isinstance(values.get('path'), Path):
                values['path'] = str(values['path'])
            if operation == 'open_gallery' and values:
                raise PapError('BAD_REQUEST')
            values = freeze(values)
        except (TypeError, ValueError, RecursionError):
            raise PapError('BAD_REQUEST') from None
        with self._lock:
            if (self._closing or self._start_failed or self.halted and operation not in (
                    'snapshot', 'cancel', 'retry_cleanup', 'read_image', 'copy_image', 'save_image', 'open_gallery')):
                raise PapError('CLEANUP' if self.halted else 'CANCELLED')
            if self._worker is None:
                if operation not in ('configure', 'open_gallery'):
                    raise PapError('UNAVAILABLE')
                self._worker = self._worker_factory(self._handle, capacity=16)
                try:
                    self._worker.start()
                except BaseException:
                    self._start_failed = True
                    self._retain(self._worker)
                    raise PapError('CLEANUP') from None
            return self._worker.submit((operation, values))

    def close(self, timeout=0):
        with self._lock:
            if not self._closing:
                self._closing, self._ready = True, False
                self._close_started = time.monotonic()
            if self._worker is None:
                return True
            if self._start_failed:
                try:
                    self._worker.close(timeout=timeout)
                except BaseException:
                    pass
                return False
            if self._close_future is None:
                try:
                    self._close_future = self._worker.submit(('close', {}))
                except BaseException:
                    self._retain(self._worker)
                    return False
            if not self._close_future.done():
                return False
            try:
                clean = self._close_future.result() is True
            except BaseException:
                self._retain(self.manager)
                clean = False
            if not clean:
                self._close_future = None
                return False
            try:
                stopped = self._worker.close(timeout=timeout)
            except BaseException:
                self._retain(self._worker)
                return False
            thread = getattr(self._worker, '_thread', None)
            stopped = stopped and (thread is None or not thread.is_alive())
            return stopped and not self.halted and not self.retained_owners

    def shutdown(self, timeout=3):
        deadline = time.monotonic() + max(0, timeout)
        while not self.close(timeout=0):
            if time.monotonic() >= deadline:
                self._retain(self._worker)
                return False
            time.sleep(.01)
        return True
