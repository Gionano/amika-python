"""Explicit installed-engine admission and retained native job resources."""

import asyncio
from contextlib import ExitStack
import ctypes
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import threading
from uuid import uuid4

from amika.memory.store import (_Information, _NativeHandle, _api, _contents, _delete,
                               _plain, _tree)
from amika.providers.errors import ProviderCleanupError, ProviderError
from amika.providers.owned_loopback import OwnedLoopbackTransport
from amika.setup.engine_storage import resolve_engine_storage_root
from ..contracts import PapError
from ..image_provider import HttpImageProvider, seconds
from ..storage import MAX_IMAGE, inspect_image, read_selected
from .comfyui import ComfyUiProvider


def checked_root(value):
    root = Path(value)
    if not root.is_absolute() or root == Path(root.anchor) or '..' in root.parts:
        raise PapError('BAD_REQUEST')
    return root


def managed_environment(binary, temporary):
    """Use explicit native DLL and temporary locations, without inherited Python state."""
    system = os.environ.get('SystemRoot', os.environ.get('WINDIR', r'C:\Windows'))
    return {'SystemRoot': system, 'WINDIR': system,
            'PATH': os.pathsep.join((str(binary.parent), str(Path(system) / 'System32'))),
            'TEMP': str(temporary), 'TMP': str(temporary)}


@dataclass(frozen=True)
class ManagedSdFiles:
    executable: Path
    diffusion: Path
    vae: Path
    text_encoder: Path
    vision_projector: Path | None
    plan_digest: str
    variant: str


def sd_files(plan, installation):
    """Paths come solely from the exact admitted receipt's component identities."""
    if plan.engine != 'sdcpp' or not plan.ready or installation.plan_digest != plan.digest:
        raise PapError('UNAVAILABLE')
    records = {}
    for component in plan.components:
        records.setdefault(component.role, []).append(component)
    for role in ('runtime', 'diffusion', 'vae', 'text_encoder'):
        if len(records.get(role, ())) != 1:
            raise PapError('UNAVAILABLE')
    runtime = records['runtime'][0]
    binaries = [file for file in installation.files
                if file.component_id == runtime.id and Path(file.path).name.lower() == 'sd-cli.exe']
    if len(binaries) != 1:
        raise PapError('UNAVAILABLE')
    executable = installation.root / binaries[0].path
    def model(role, required=True):
        components = records.get(role, ())
        if not components and not required:
            return None
        if len(components) != 1:
            raise PapError('UNAVAILABLE')
        component = components[0]
        matches = [file for file in installation.files if file.component_id == component.id
                   and file.path == component.destination
                   and file.size_bytes == component.size_bytes and file.sha256 == component.sha256]
        if len(matches) != 1:
            raise PapError('UNAVAILABLE')
        return installation.root / matches[0].path
    return ManagedSdFiles(executable, model('diffusion'), model('vae'), model('text_encoder'),
                          model('vision_projector', False), plan.digest, plan.variant)


class AdmissionLease:
    """Own pinned installation handles until native child closure is confirmed."""

    def __init__(self, context):
        self.context = context
        self.value = context.__enter__()
        self.closed = False
        self._exit_attempted = False
        self._retained = []
        self._ownerless_failure = False
        self._close_lock = threading.Lock()

    def close(self):
        with self._close_lock:
            if self.closed:
                return True
            if not self._exit_attempted:
                self._exit_attempted = True
                try:
                    self.context.__exit__(None, None, None)
                except BaseException as error:
                    for owner in getattr(error, 'retained_owners', ()):
                        if owner is not self and all(owner is not item for item in self._retained):
                            self._retained.append(owner)
                    self._ownerless_failure = not self._retained
                    raise
            else:
                # A generator context cannot repeat failed finalization. Retry
                # only the concrete resources retained by its first exit.
                for owner in tuple(self._retained):
                    cleanup = getattr(owner, 'retry_cleanup', None) or getattr(owner, 'close', None)
                    if cleanup is None:
                        continue
                    try:
                        if cleanup() is False:
                            continue
                    except BaseException:
                        continue
                    self._retained = [item for item in self._retained if item is not owner]
            if self._ownerless_failure or self._retained:
                raise PapError('CLEANUP', owners=(self,))
            self.closed = True
            return True


class ManagedSdAdmission:
    """Construction is inert; only explicit preparation reads the selected engine."""

    def __init__(self, data_root, *, variant='auto', plan_loader=None, manifest_loader=None,
                 store_factory=None):
        self.data_root = checked_root(data_root)
        if variant not in ('auto', 'cuda12', 'vulkan'):
            raise PapError('BAD_REQUEST')
        self.variant, self.plan_loader = variant, plan_loader
        self.manifest_loader, self.store_factory = manifest_loader, store_factory

    def acquire(self, cancel):
        from amika.setup.engine_manifest import load_default_manifest
        from amika.setup.engine_store import EngineInstallStore
        store = (self.store_factory or EngineInstallStore)(resolve_engine_storage_root(self.data_root))
        if self.plan_loader is None:
            manifest = (self.manifest_loader or load_default_manifest)()
            plan = store.selected_plan('sdcpp', variant=None if self.variant == 'auto' else self.variant,
                                       manifest=manifest, cancel=cancel)
        else:
            plan = self.plan_loader()
        if plan is None or plan.engine != 'sdcpp' or not plan.ready:
            raise PapError('UNAVAILABLE')
        if self.variant != 'auto' and plan.variant != self.variant:
            raise PapError('UNAVAILABLE')
        lease = AdmissionLease(store.admit(plan, cancel=cancel))
        try:
            return lease, sd_files(plan, lease.value)
        except BaseException:
            lease.close()
            raise


class JobWorkspace:
    """A job never removes unknown files, linked files, or replaced identities."""

    def __init__(self, data_root):
        self.path = checked_root(data_root) / '.engines' / 'pap-jobs' / uuid4().hex
        self._pins, self._owned = ExitStack(), {}
        self._output_identity = None
        self._delete_handles, self._directory_deleted = [], False
        self.closed = False
        with _tree(self.path.parent, create=True):
            self.path.mkdir()
        self._pins.enter_context(_tree(self.path))
        info = self.path.lstat()
        self._directory_identity = info.st_dev, info.st_ino

    def input_image(self, data):
        _, _, extension = inspect_image(data)
        path = self.path / ('reference.' + extension)
        with _plain(path, create=True) as (stream, _):
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            info = os.fstat(stream.fileno())
            self._owned[path.name] = ((info.st_dev, info.st_ino), hashlib.sha256(data).hexdigest())
        return path

    @property
    def output_path(self):
        return self.path / 'result.png'

    def reserve_output(self):
        with _plain(self.output_path, create=True) as (stream, _):
            info = os.fstat(stream.fileno())
            self._output_identity = info.st_dev, info.st_ino
        return self.output_path

    def output_image(self, resolution):
        path = self.output_path
        with _plain(path) as (stream, _):
            info = os.fstat(stream.fileno())
            if self._output_identity != (info.st_dev, info.st_ino):
                raise PapError('FAILED')
            data = _contents(stream, MAX_IMAGE)
            dimensions = inspect_image(data, 'image/png')
            if dimensions[:2] != (resolution, resolution):
                raise PapError('FAILED')
        return data

    def close(self):
        if self.closed:
            return True
        for owner in tuple(self._delete_handles):
            if not owner.close():
                return False
            self._delete_handles.remove(owner)
        if self._directory_deleted:
            self._pins.close()
            self.closed = True
            return True
        for name, (identity, digest) in tuple(self._owned.items()):
            _delete(self.path / name, expected=digest, expected_identity=identity, limit=MAX_IMAGE)
            self._owned.pop(name)
        if self._output_identity is not None:
            # The native engine may truncate/write this reserved identity. Stop
            # proof belongs to NativeWorkOwner; substitutions always survive.
            _delete(self.output_path, expected_identity=self._output_identity)
            self._output_identity = None
        if tuple(self.path.iterdir()):
            return False
        self._pins.close()
        if not self._remove_empty_directory():
            return False
        self.closed = True
        return True

    def _remove_empty_directory(self):
        # Open a delete handle after releasing the read pin, then recheck the
        # original identity. Windows deletion targets the handle, not a raced path.
        with _tree(self.path.parent):
            if os.name == 'nt':
                api = _api()
                handle = api.CreateFileW(str(self.path), 0x10000 | 0x1 | 0x80, 0x1, None, 3,
                                         0x00200000 | 0x02000000, None)
                if handle is None or handle == ctypes.c_void_p(-1).value:
                    return not self.path.exists()
                owner = _NativeHandle(api, handle)
                try:
                    native = _Information()
                    info = self.path.lstat()
                    if (not api.GetFileInformationByHandle(handle, ctypes.byref(native))
                            or not native.attributes & 0x10 or native.attributes & 0x400
                            or (info.st_dev, info.st_ino) != self._directory_identity
                            or tuple(self.path.iterdir())):
                        return False
                    disposition = ctypes.c_ubyte(1)
                    self._directory_deleted = bool(api.SetFileInformationByHandle(
                        handle, 4, ctypes.byref(disposition), 1))
                    return self._directory_deleted
                finally:
                    if not owner.close():
                        self._delete_handles.append(owner)
                        raise PapError('CLEANUP', owners=(owner,))
            info = self.path.lstat()
            if self.path.is_symlink() or (info.st_dev, info.st_ino) != self._directory_identity:
                return False
            self.path.rmdir()
            return True


class NativeWorkOwner:
    """Cross-thread cancellation retains all resources until actual work exits."""

    def __init__(self, data_root):
        self.data_root, self.cancel_event = checked_root(data_root), threading.Event()
        self.workspace = self.process = None
        self.leases = []
        self.finished = threading.Event()
        self._lock = threading.RLock()

    def check(self):
        if self.cancel_event.is_set():
            raise PapError('CANCELLED')

    @property
    def retained_owners(self):
        with self._lock:
            pending = (not self.finished.is_set() or self.process is not None
                       or self.workspace is not None or any(not getattr(lease, 'closed', False)
                                                            for lease in self.leases))
            # Cleanup must pass through stop proof before releasing workspace or
            # installation pins. Generic owner traversal may never close those
            # subordinate resources independently while native work is alive.
            return (self,) if pending else ()

    def close(self):
        self.cancel_event.set()
        if not self.finished.is_set():
            return False
        with self._lock:
            if self.process is not None:
                if not self.process.stop(timeout_seconds=0.25):
                    return False
                self.process = None
            for lease in tuple(self.leases):
                lease.close()
                self.leases.remove(lease)
            if self.workspace is not None:
                if not self.workspace.close():
                    return False
                self.workspace = None
        return True


class ComfyUiManagedProvider(ComfyUiProvider):
    """Use the normal PAP workflow with an admitted local engine and owned HTTP."""

    name = 'comfyui-managed'
    reason = 'ENGINE_SETUP_REQUIRED'

    def __init__(self, config, *, data_root=None, manifest_loader=None, **kwargs):
        super().__init__(config, base_url='http://127.0.0.1:1', **kwargs)
        self.data_root = checked_root(data_root) if data_root is not None else None
        self.manifest_loader = manifest_loader
        self.prepare_timeout = seconds(config, 'managed_prepare_timeout_s', 300)
        self._launch_cancel = threading.Event()
        self._service = None
        self._close_failed = False

    @property
    def retained_owners(self):
        return (*super().retained_owners,
                *((self,) if self._close_failed else ()))

    @property
    def halted(self):
        return self._close_failed or super().halted

    def _launch(self):
        from amika.setup.engine_install import EngineInstaller
        from amika.setup.engine_manifest import load_default_manifest
        from amika.setup.engine_store import EngineInstallStore

        manifest = (self.manifest_loader or load_default_manifest)()
        store = EngineInstallStore(resolve_engine_storage_root(self.data_root))
        plan = store.selected_plan('comfyui', manifest=manifest, cancel=self._launch_cancel)
        if plan is None or not plan.ready:
            raise PapError('UNAVAILABLE')
        return EngineInstaller(store).start_comfyui_installation(
            plan, manifest=manifest, cancel=self._launch_cancel)

    async def _adopt_launch(self):
        try:
            self._service = await asyncio.to_thread(self._launch)
        except Exception as error:
            owners = getattr(error, 'retained_owners', ())
            for owner in owners:
                self._escaped.add(owner)
            raise PapError('CLEANUP' if owners else 'CANCELLED' if self._launch_cancel.is_set()
                           else 'UNAVAILABLE', owners=owners) from None
        self.base_url = self._service.base_url
        self._transport = OwnedLoopbackTransport(self._service, self._service.port)

    async def prepare(self, cancel_event=None):
        self.reason = 'ENGINE_SETUP_REQUIRED'
        if cancel_event is not None and cancel_event.is_set():
            raise PapError('CANCELLED')
        if self.data_root is None:
            raise PapError('UNAVAILABLE')
        if self.halted or self._tasks:
            raise PapError('CLEANUP', owners=self.retained_owners)
        if self.workflow is None or self.resolved is None:
            raise PapError('MAPPING')
        if self._service is None and self._client is not None:
            await super().release()
        self._internal_cancel.clear()
        if self._service is None:
            self._launch_cancel.clear()
            try:
                await self._perform(self._adopt_launch(), self.clock() + self.prepare_timeout,
                                    cancel_event, cancel_on_error=False)
            except BaseException:
                self._launch_cancel.set()
                raise
        prepared = await super().prepare(cancel_event)
        self.reason = 'READY'
        return prepared

    async def _request(self, *args, **kwargs):
        if self._service is None or not self._service.running:
            raise PapError('UNAVAILABLE')
        try:
            return await super()._request(*args, **kwargs)
        except ProviderCleanupError as error:
            self._escaped.add(error.owner)
            raise PapError('CLEANUP', owners=self.retained_owners) from None
        except ProviderError as error:
            raise PapError('TIMEOUT' if error.code == 'TIMEOUT' else 'UNAVAILABLE') from None

    async def generate(self, params, on_progress=None, cancel_event=None):
        if self._service is None or not self._service.running:
            raise PapError('UNAVAILABLE')
        return await super().generate(params, on_progress, cancel_event)

    async def _recovery_identity(self, workflow, prefix, seed):
        from ..managed_recovery import capture_managed_identity

        return await asyncio.to_thread(capture_managed_identity, self.data_root, self._service,
                                       workflow, self.resolved['save'], prefix, seed)

    async def recover_submission(self, identity, *, discard=False):
        from ..managed_recovery import recover_managed_output

        if self.data_root is None:
            raise PapError('UNAVAILABLE')
        return await self._perform(asyncio.to_thread(recover_managed_output, self.data_root, identity, discard),
                                   self.clock() + self.health_timeout, cancel_on_error=False)

    async def cancel(self):
        self._launch_cancel.set()
        await HttpImageProvider.cancel(self)
        if self._submitted or self._close_failed:
            await self._stop_service()

    async def _stop_service(self):
        self.reason = 'ENGINE_SETUP_REQUIRED'
        if self._service is not None:
            try:
                closed = await self._perform(asyncio.to_thread(self._service.close),
                    self.clock() + self.cleanup_timeout, internal=False, cancel_on_error=False)
                if not closed:
                    raise PapError('CLEANUP')
            except BaseException:
                self._close_failed = True
                raise PapError('CLEANUP', owners=self.retained_owners) from None
            self._service = None
        self._close_failed = self._submitted = self._uncertain_submission = False
        self.prompt_id = None

    async def release(self):
        await super().release()
        await self._stop_service()
        self._transport = None


def reference_bytes(path, reader=None):
    if path is None:
        return None
    data = reader(path, MAX_IMAGE) if reader is not None else read_selected(path, MAX_IMAGE)
    inspect_image(data)
    return data
