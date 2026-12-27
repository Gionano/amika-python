"""Worker-owned optional-engine review, installation and recovery for native Qt."""

from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field
from hashlib import sha256
import math
from pathlib import Path
from queue import Empty, Full, Queue
import re
import shutil
from threading import Event
import time
from urllib.parse import urlsplit
import uuid

from PySide6.QtCore import QObject, QThread, QTimer, Signal

from .engine_manifest import AMIKA_LICENSE_RESOURCE
from .engine_storage import (parse_engine_storage_path, read_configured_storage_dir,
                             validate_engine_storage_path)


_RETAINED = {}
_OPERATION_TIMEOUT_SECONDS = 1800.
_DIGEST = re.compile(r'[0-9a-f]{64}')
_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}')
_IDENTITY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:\[\]-]{0,255}')
_CODES = {'OK', 'FAILED', 'CANCELLED', 'TIMEOUT', 'CLOSED', 'BUSY', 'INVALID_REQUEST',
          'PLAN_REQUIRED', 'STALE_PLAN', 'CLEANUP', 'PROTOCOL', 'STORAGE',
          'RECOVERY_REQUIRED', 'LICENSE_ACCEPTANCE_REQUIRED', 'DOWNLOAD_CONSENT_REQUIRED',
          'PLAN_BLOCKED', 'HASH_MISMATCH', 'SIZE_MISMATCH', 'INVALID_RECEIPT',
          'NOT_INSTALLED', 'UNSAFE_PATH', 'INSTALL_BUSY', 'INSUFFICIENT_DISK',
          'LOCK_BUSY', 'LOCK_UNKNOWN', 'LOCAL_MODELS_REQUIRED', 'LOCAL_MODEL_MISMATCH',
          'LOCAL_MODELS_UNAVAILABLE', 'DOWNLOAD_INTERRUPTED', 'RESUME_REJECTED', 'CACHE_CHANGED'}
_ENGINES = {'comfyui', 'sdcpp', 'bge'}
_VARIANTS = {'auto', 'cuda12', 'vulkan', 'cpu', 'cu128'}
_ENGINE_VARIANTS = {'comfyui': {'auto'}, 'sdcpp': {'auto', 'cuda12', 'vulkan'},
                    'bge': {'auto', 'cpu', 'cu128'}}


class EngineSettingsRuntimeError(RuntimeError):
    def __init__(self, code='FAILED'):
        self.code = code if code in _CODES else 'FAILED'
        super().__init__({'CLOSED': 'Engine controls are closed.',
                          'BUSY': 'Engine work still owns its worker. Wait or retry cleanup.',
                          'PLAN_REQUIRED': 'Review an engine plan first.',
                          'STALE_PLAN': 'Review this engine plan again.'}.get(
                              self.code, 'Engine work could not be completed.'))


def _code(error):
    candidate = getattr(error, 'code', 'FAILED')
    aliases = {'cleanup_pending': 'CLEANUP', 'deadline': 'TIMEOUT',
               'download_deadline': 'TIMEOUT',
               'download_checksum': 'HASH_MISMATCH', 'download_changed': 'HASH_MISMATCH',
               'partial_changed': 'HASH_MISMATCH', 'download_publication_changed': 'HASH_MISMATCH',
               'cached_download_changed': 'CACHE_CHANGED', 'download_size': 'SIZE_MISMATCH',
               'download_content_length': 'SIZE_MISMATCH', 'download_http': 'DOWNLOAD_INTERRUPTED',
               'download_resume_rejected': 'RESUME_REJECTED', 'download_etag_changed': 'RESUME_REJECTED',
               'download_content_range': 'RESUME_REJECTED',
               'catalog_changed': 'STALE_PLAN', 'pending_plan_changed': 'STALE_PLAN',
               'insufficient_current_disk': 'INSUFFICIENT_DISK'}
    if isinstance(candidate, str) and candidate.lower() in aliases:
        return aliases[candidate.lower()]
    if isinstance(candidate, str) and candidate.upper() in _CODES:
        return candidate.upper()
    return 'STORAGE' if isinstance(error, OSError) else 'FAILED'


def _owners(error):
    result, pending, seen = [], [error], set()
    while pending and len(seen) < 32:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        candidates = [getattr(current, 'owner', None)]
        for attribute in ('owners', 'retained_owners'):
            value = getattr(current, attribute, ())
            if isinstance(value, (tuple, list)):
                candidates.extend(value[:1024])
        for owner in candidates:
            if owner is not None and all(owner is not item for item in result):
                result.append(owner)
        pending.extend((getattr(current, '__cause__', None), getattr(current, '__context__', None)))
    return tuple(result)


def _text(value, maximum=512):
    if (type(value) is not str or len(value) > maximum or '\0' in value
            or any(ord(char) < 32 and char not in '\n\t' for char in value)):
        raise ValueError('Invalid public engine field.')
    return value


def _integer(value, maximum=1 << 50):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError('Invalid engine byte count.')
    return value


def _digest(value):
    if type(value) is not str or _DIGEST.fullmatch(value) is None:
        raise EngineSettingsRuntimeError('INVALID_REQUEST')
    return value


def _token(value):
    if type(value) is not str or _TOKEN.fullmatch(value) is None:
        raise ValueError('Invalid public engine identity.')
    return value


def _identity(value):
    if type(value) is not str or _IDENTITY.fullmatch(value) is None:
        raise ValueError('Invalid public component identity.')
    return value


def _get(value, name, default=None):
    return value.get(name, default) if isinstance(value, dict) else getattr(value, name, default)


def _license_key(license_value):
    return _get(license_value, 'key', _get(license_value, 'license_key'))


def _hardware_snapshot(hardware):
    build, free = _get(hardware, 'windows_build'), _get(hardware, 'free_bytes')
    return {'os_name': _text(_get(hardware, 'os_name', 'unknown'), 96),
            'arch': _text(_get(hardware, 'arch', 'unknown'), 96),
            'windows_build': None if build is None else _integer(build, 10000000),
            'gpu_vendor': _text(_get(hardware, 'gpu_vendor', 'unknown'), 96),
            'free_bytes': None if free is None else _integer(free)}


def plan_snapshot(plan, *, review_hardware=None, review_blockers=None, restored=None,
                  bundled_terms=None, local_credit_bytes=None, installation_state=None):
    """Project validated metadata; download URLs and arbitrary worker logs stay private."""
    digest = _digest(_get(plan, 'digest'))
    engine = _get(plan, 'engine')
    if type(engine) is not str or engine not in _ENGINES:
        raise ValueError('Invalid engine.')
    components, licenses = _get(plan, 'components'), _get(plan, 'licenses')
    if not isinstance(components, (list, tuple)) or len(components) > 256:
        raise ValueError('Invalid component count.')
    if not isinstance(licenses, (list, tuple)) or len(licenses) > 256:
        raise ValueError('Invalid license count.')
    license_values = []
    for item in licenses:
        key = _digest(_license_key(item))
        name = _text(_get(item, 'name', _get(item, 'license_name')))
        url = _text(_get(item, 'url', _get(item, 'license_url')), 2048)
        license_value = {'key': key, 'name': name, 'url': url}
        if url == AMIKA_LICENSE_RESOURCE:
            terms = bundled_terms if bundled_terms is not None else _get(item, 'bundled_terms')
            if engine != 'bge' or type(terms) is not str or not 0 < len(terms) <= 8192:
                raise ValueError('Invalid bundled license terms.')
            _text(terms.replace('\r\n', '\n'), 8192)
            license_value['bundled_terms'] = terms
        else:
            parsed = urlsplit(url)
            if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                    or parsed.query or parsed.fragment):
                raise ValueError('Invalid license URL.')
        license_values.append(license_value)
    if len({item['key'] for item in license_values}) != len(license_values):
        raise ValueError('Duplicate license.')
    component_values = []
    for item in components:
        component_values.append({'id': _identity(_get(item, 'id')),
                                 'name': _text(_get(item, 'name')),
                                 'size_bytes': _integer(_get(item, 'size_bytes')),
                                 'sha256': _digest(_get(item, 'sha256')),
                                 'destination': _text(_get(item, 'destination'), 4096),
                                 'kind': _token(_get(item, 'kind')),
                                 'role': _token(_get(item, 'role'))})
    for license in license_values:
        if 'bundled_terms' not in license:
            continue
        sources = [item for item in component_values if item['kind'] == 'authored_resource'
                   and item['role'] == 'license' and item['destination'] == 'licenses/amika.txt']
        raw = license['bundled_terms'].encode('utf-8')
        if (len(sources) != 1 or sources[0]['size_bytes'] != len(raw)
                or sources[0]['sha256'] != sha256(raw).hexdigest()):
            raise ValueError('Bundled license terms do not match the reviewed source.')
    blockers = _get(plan, 'blockers', ())
    if not isinstance(blockers, (tuple, list)) or len(blockers) > 256:
        raise ValueError('Invalid blockers.')
    blockers = [_token(item) for item in blockers]
    review_blockers = _get(plan, 'review_blockers', blockers) if review_blockers is None else review_blockers
    if not isinstance(review_blockers, (tuple, list)) or len(review_blockers) > 256:
        raise ValueError('Invalid current review blockers.')
    review_blockers = [_token(item) for item in review_blockers]
    hardware = _get(plan, 'hardware')
    current = review_hardware if review_hardware is not None else _get(plan, 'review_hardware', hardware)
    restored = _get(plan, 'restored', False) if restored is None else restored
    if type(restored) is not bool:
        raise ValueError('Invalid restoration status.')
    result = {'kind': 'plan', 'engine': engine, 'variant': _text(_get(plan, 'variant') or 'auto', 96),
            'digest': digest, 'manifest_digest': _digest(_get(plan, 'manifest_digest')),
            'download_bytes': _integer(_get(plan, 'download_bytes')),
            'required_bytes': _integer(_get(plan, 'required_bytes')),
            'hardware': _hardware_snapshot(hardware), 'review_hardware': _hardware_snapshot(current),
            'restored': restored,
            'components': component_values, 'licenses': license_values,
            'blockers': blockers, 'review_blockers': review_blockers,
            'ready': not blockers and not review_blockers}
    local_ids = _get(plan, 'local_model_ids', ())
    if not isinstance(local_ids, (list, tuple)) or len(local_ids) > 3:
        raise ValueError('Invalid local model list.')
    if local_ids:
        identities = [_identity(key) for key in local_ids]
        if identities != sorted(set(identities)) or engine != 'comfyui' or not set(identities) <= {
                item['id'] for item in component_values
                if item['role'] in ('diffusion', 'text_encoder', 'vae')}:
            raise ValueError('Invalid local model selection.')
        result['local_model_ids'] = identities
    cached = _get(plan, 'cached_component_ids', ())
    if not isinstance(cached, (tuple, list)) or len(cached) > len(components):
        raise ValueError('Invalid cached components.')
    if cached:
        identities = [_identity(key) for key in cached]
        if (identities != sorted(set(identities)) or not set(identities).isdisjoint(local_ids)
                or not set(identities) <= {item['id'] for item in component_values}):
            raise ValueError('Invalid cache selection.')
        result['cached_component_ids'] = identities
    state = installation_state or _get(plan, 'installation_state')
    if state is not None:
        if state not in ('pending', 'selected', 'absent'):
            raise ValueError('Invalid installation state.')
        result['installation_state'] = state
    credit = _get(plan, 'local_credit_bytes', 0) if local_credit_bytes is None else local_credit_bytes
    _integer(credit)
    if credit:
        if not local_ids or credit > sum(item['size_bytes'] for item in component_values
                                        if item['id'] in local_ids):
            raise ValueError('Invalid local model disk credit.')
        result['local_credit_bytes'] = credit
    return result


def _installation_snapshot(value, plan, operation):
    """Keep admission status separate from running-engine or physical acceptance."""
    if value is None:
        ready = False
    elif isinstance(value, dict):
        ready = value.get('installed', False)
    else:
        from .engine_store import EngineInstallation
        if not isinstance(value, EngineInstallation) or value.plan_digest != _get(plan, 'digest'):
            raise ValueError('Invalid admitted installation.')
        ready = True
    if type(ready) is not bool:
        raise ValueError('Invalid installation status.')
    code = _get(value, 'code', 'OK' if ready else 'NOT_INSTALLED')
    if type(code) is not str or code not in _CODES:
        code = 'OK' if ready else 'NOT_INSTALLED'
    return {'kind': 'installation', 'engine': _get(plan, 'engine'),
            'digest': _digest(_get(plan, 'digest')), 'installed': ready,
            'operation': operation, 'code': code}


def _progress(value):
    phase = _get(value, 'phase', 'working')
    allowed = {'working', 'planning', 'preparing', 'downloading', 'verifying', 'verified', 'extracting',
               'publishing', 'recovering', 'cleanup', 'installed'}
    if phase not in allowed:
        phase = 'working'
    component = _get(value, 'component_id', _get(value, 'componentId'))
    result = {'phase': phase}
    if component:
        result['component_id'] = _identity(component)
    downloaded = _get(value, 'completed_bytes', _get(value, 'downloaded_bytes', _get(value, 'downloadedBytes')))
    total = _get(value, 'total_bytes', _get(value, 'totalBytes'))
    if downloaded is not None:
        result['downloaded_bytes'] = _integer(downloaded)
    if total is not None:
        result['total_bytes'] = _integer(total)
    if downloaded is not None and total is not None and downloaded > total:
        raise ValueError('Invalid progress range.')
    return result


class TransferProgress:
    """Account for every component on the worker, before queued updates coalesce."""

    def __init__(self, plan, clock):
        self.clock = clock
        self.sizes = {item.id: item.size_bytes for item in plan.download_components}
        self.total = plan.download_bytes
        self.done = {}
        self.samples = deque(maxlen=128)
        self.current = None

    def update(self, event):
        key, phase = event.get('component_id'), event['phase']
        if phase == 'installed':
            # Only a terminal, admitted installation snapshot can report success.
            event['phase'] = 'verifying'
        if key not in self.sizes and phase == 'downloading':
            return event
        if key in self.sizes and phase in ('downloading', 'verifying', 'verified'):
            offset = event.get('downloaded_bytes', 0)
            if event.get('total_bytes') == self.sizes[key]:
                if key != self.current or offset < self.done.get(key, 0):
                    self.samples.clear()
                self.current = key
                self.done[key] = offset
                if phase == 'downloading':
                    # A resumed prefix is already on disk and contributes no transfer rate.
                    now = self.clock()
                    self.samples.append((now, offset))
                    while len(self.samples) > 2 and self.samples[1][0] < now - 5:
                        self.samples.popleft()
                    elapsed = now - self.samples[0][0]
                    if elapsed >= .2:
                        speed = int((offset - self.samples[0][1]) / elapsed)
                        if speed > 0:
                            event['bytes_per_second'] = speed
                            event['eta_seconds'] = math.ceil((self.total - sum(self.done.values())) / speed)
        event.update(downloaded_bytes=sum(self.done.values()), total_bytes=self.total)
        return event


@dataclass
class _Backend:
    root: Path
    manifest_loader: object = None
    hardware_probe: object = None
    planner: object = None
    installer_factory: object = None
    acceptance_factory: object = None
    plan: object = None
    install_blockers: tuple = ()
    local_models: dict | None = None
    storage_root: Path | None = None
    saved_root: Path | None = None
    commits: Queue = field(default_factory=lambda: Queue(maxsize=1))

    def select_storage(self):
        """Resolve and bind the storage choice on the worker before review."""
        try:
            saved = read_configured_storage_dir(self.root)
            self.saved_root = Path(saved) if saved else self.root
            self.storage_root = validate_engine_storage_path(str(self.storage_root or self.saved_root))
        except ValueError:
            raise EngineSettingsRuntimeError('UNSAFE_PATH') from None

    def storage_preview(self):
        directory = self.storage_root
        while not directory.exists() and directory.parent != directory:
            directory = directory.parent
        usage = shutil.disk_usage(directory)
        return {'free_bytes': usage.free, 'total_bytes': usage.total}

    def confirm_storage(self, cancelled):
        """Only a folder confirmation or an admitted install may change settings."""
        from amika.core.paths import AppPaths
        from amika.settings.service import SettingsService

        if self.saved_root is None or self.storage_root is None:
            raise EngineSettingsRuntimeError('PLAN_REQUIRED')
        current = Path(read_configured_storage_dir(self.root) or self.root)
        if current != self.saved_root:
            raise EngineSettingsRuntimeError('STALE_PLAN')
        if self.storage_root == current:
            return
        service = SettingsService(AppPaths(self.root))
        document = service.read()
        if Path(document.get('engines', {}).get('storageDir') or self.root) != current:
            raise EngineSettingsRuntimeError('STALE_PLAN')
        if cancelled.is_set():
            raise EngineSettingsRuntimeError('CANCELLED')
        saved = service.set_engine_storage_dir(str(self.storage_root), document['version'])
        self.saved_root = self.storage_root
        self.commits.put_nowait(saved)

    def prepare(self, engine, variant, cancelled, local_paths=()):
        if self.storage_root is None:
            self.select_storage()
        if self.manifest_loader is None:
            from .engine_manifest import load_default_manifest
            manifest = load_default_manifest()
        else:
            manifest = self.manifest_loader()
        if cancelled.is_set():
            raise EngineSettingsRuntimeError('CANCELLED')
        if self.hardware_probe is None:
            from .engine_hardware import probe_hardware
            hardware = probe_hardware(self.storage_root)
        else:
            hardware = self.hardware_probe(self.storage_root, cancel=cancelled)
        if cancelled.is_set():
            raise EngineSettingsRuntimeError('CANCELLED')
        if self.planner is None:
            from .engine_plan import build_engine_plan
            planner = build_engine_plan
        else:
            planner = self.planner
        plan = planner(manifest, engine=engine, hardware=hardware,
                       variant=None if variant == 'auto' else variant)
        if (_get(plan, 'engine') != engine
                or variant != 'auto' and _get(plan, 'variant') != variant):
            raise EngineSettingsRuntimeError('PROTOCOL')
        from .engine_plan import validate_engine_plan
        validate_engine_plan(plan)
        sources = {}
        if local_paths:
            from .engine_install import review_local_models
            sources = review_local_models(plan, local_paths, cancel=cancelled)
            plan = planner(manifest, engine=engine, hardware=hardware,
                           variant=plan.variant or None, local_model_ids=tuple(sorted(sources)))
            validate_engine_plan(plan)
        fresh, restored, credit = plan, False, 0
        state = 'absent'
        # Pointer lookups lock and create the store. A new folder has no previous plans.
        installer = (self.installer() if self.installer_factory is not None
                     or (self.storage_root / '.engines').is_dir() else None)
        store = getattr(installer, 'store', None)
        if store is not None:
            from .engine_store import EngineInstallError

            for method in ('pending_plan', 'selected_plan'):
                reader = getattr(store, method, None)
                if not callable(reader):
                    continue
                try:
                    candidate = reader(engine, variant=None, manifest=manifest, cancel=cancelled)
                except EngineInstallError as error:
                    # Preserve the committed old install while reviewing an upgrade.
                    # An interrupted plan still requires its original catalog.
                    if (method == 'selected_plan' and error.code == 'catalog_changed'
                            and not plan.blockers):
                        continue
                    raise
                if candidate is None:
                    continue
                validate_engine_plan(candidate)
                if (candidate.engine != fresh.engine or candidate.manifest_digest != fresh.manifest_digest
                        or variant != 'auto' and candidate.variant != fresh.variant or not candidate.ready):
                    raise EngineSettingsRuntimeError('STALE_PLAN')
                if sources and not sources.keys() <= set(candidate.local_model_ids):
                    if method == 'selected_plan':
                        continue
                    raise EngineSettingsRuntimeError('LOCAL_MODEL_MISMATCH')
                options = ({'local_model_ids': candidate.local_model_ids}
                           if candidate.local_model_ids else {})
                if candidate.cached_component_ids:
                    options['cached_component_ids'] = candidate.cached_component_ids
                fresh = planner(manifest, engine=engine, hardware=hardware,
                                variant=candidate.variant or None, **options)
                validate_engine_plan(fresh)
                if fresh.engine != candidate.engine or fresh.variant != candidate.variant:
                    raise EngineSettingsRuntimeError('PROTOCOL')
                plan, restored = candidate, candidate.digest != fresh.digest
                state = 'pending' if method == 'pending_plan' else 'selected'
                if candidate.local_model_ids and 'INSUFFICIENT_DISK' in fresh.blockers:
                    credit = installer.local_model_credit(candidate, cancel=cancelled)
                break
            cache_review = getattr(installer, 'reviewed_cache', None)
            if state == 'absent' and callable(cache_review) and engine != 'bge':
                cached = cache_review(plan, cancel=cancelled)
                if cached:
                    plan = planner(manifest, engine=engine, hardware=hardware,
                                   variant=plan.variant or None, local_model_ids=plan.local_model_ids,
                                   cached_component_ids=cached)
                    validate_engine_plan(plan)
                    if plan.engine != fresh.engine or plan.variant != fresh.variant:
                        raise EngineSettingsRuntimeError('PROTOCOL')
                    fresh = plan
        terms = next((component for component in plan.components
                      if component.url == AMIKA_LICENSE_RESOURCE), None)
        bundled_terms = None
        if terms is not None:
            from .engine_resources import read_bundled_component
            bundled_terms = read_bundled_component(terms, cancel=cancelled).decode('utf-8')
        blockers = fresh.blockers
        if credit and hardware.free_bytes + credit >= fresh.required_bytes:
            blockers = tuple(code for code in blockers if code != 'INSUFFICIENT_DISK')
        wire = plan_snapshot(plan, review_hardware=hardware, review_blockers=blockers,
                             restored=restored, bundled_terms=bundled_terms, local_credit_bytes=credit,
                             installation_state=state)
        if cancelled.is_set():
            raise EngineSettingsRuntimeError('CANCELLED')
        self.plan = plan
        self.install_blockers = tuple(blockers)
        self.local_models = sources
        return wire

    def installer(self):
        try:
            root = validate_engine_storage_path(str(self.storage_root))
        except ValueError:
            raise EngineSettingsRuntimeError('UNSAFE_PATH') from None
        if self.installer_factory is not None:
            return self.installer_factory(root)
        from .engine_install import EngineInstaller
        from .engine_store import EngineInstallStore
        return EngineInstaller(EngineInstallStore(root))

    def acceptance(self, payload):
        factory = self.acceptance_factory
        if factory is None:
            from .engine_plan import LicenseAcceptance
            factory = LicenseAcceptance
        return factory(plan_digest=payload['plan_digest'],
                       license_keys=payload['accepted_license_keys'],
                       download=payload['download_consent'])


@dataclass(frozen=True)
class _Outcome:
    value: object = None
    code: str = 'OK'
    owners: tuple = ()
    cleaned: tuple = ()
    completed_at: float = 0.


@dataclass
class _Request:
    request_id: str
    operation: str
    cancelled: Event
    future: Future
    progress: Queue
    deadline: float
    terminal: str | None = None


def _cleanup_owner(owner):
    cleanup = getattr(owner, 'retry_cleanup', None) or getattr(owner, 'cleanup', None)
    if callable(cleanup):
        return cleanup() is True
    from .engine_process import OwnedEngineProcess
    if isinstance(owner, OwnedEngineProcess):
        # This exact process owner verifies its Job, handles, readers and leases.
        return owner.stop(timeout_seconds=5.) is True
    return False


def _run_operation(backend, clock, operation, payload, cancelled, owners, progress):
    """Own only plain backend data/functions, with a bounded scalar progress queue."""
    cleaned = []
    try:
        if operation in ('recover', 'cleanup'):
            remaining = []
            for owner in owners:
                if _cleanup_owner(owner):
                    cleaned.append(owner)
                else:
                    remaining.append(owner)
            if remaining:
                return _Outcome(code='CLEANUP', owners=tuple(remaining), cleaned=tuple(cleaned),
                                completed_at=clock())
            if operation == 'cleanup':
                return _Outcome(cleaned=tuple(cleaned), completed_at=clock())
        if cancelled.is_set():
            raise EngineSettingsRuntimeError('CANCELLED')

        transfer = None

        def report(value):
            safe = _progress(value)
            if transfer is not None:
                safe = transfer.update(safe)
            try:
                progress.put_nowait(safe)
            except Full:
                try:
                    progress.get_nowait()
                except Empty:
                    pass
                try:
                    progress.put_nowait(safe)
                except Full:
                    pass

        if operation in ('plan', 'recover_review', 'storage'):
            backend.select_storage()
        if operation == 'storage':
            value = backend.storage_preview()
        elif operation == 'save_storage':
            backend.confirm_storage(cancelled)
            value = backend.storage_preview()
        elif operation in ('plan', 'recover_review'):
            if operation == 'recover_review':
                installer = backend.installer()
                store = getattr(installer, 'store', None)
                recovery = getattr(store, 'recover_locks', None)
                if not callable(recovery):
                    raise EngineSettingsRuntimeError('PROTOCOL')
                report({'phase': 'recovering'})
                recovery(cancel=cancelled)
                if cancelled.is_set():
                    raise EngineSettingsRuntimeError('CANCELLED')
            args = (payload['engine'], payload['variant'], cancelled)
            value = (backend.prepare(*args, payload['local_paths']) if 'local_paths' in payload
                     else backend.prepare(*args))
        else:
            plan = backend.plan
            if plan is None or _get(plan, 'digest') != payload['plan_digest']:
                raise EngineSettingsRuntimeError('STALE_PLAN')
            if operation == 'install' and backend.install_blockers:
                raise EngineSettingsRuntimeError('PLAN_BLOCKED')
            installer = backend.installer()
            if operation == 'install':
                from .engine_plan import admit_plan
                acceptance = backend.acceptance(payload)
                admit_plan(plan, acceptance)
                transfer = TransferProgress(plan, clock)
                backend.confirm_storage(cancelled)
                if cancelled.is_set():
                    raise EngineSettingsRuntimeError('CANCELLED')
                sources = getattr(backend, 'local_models', None)
                options = {'local_models': sources} if sources else {}
                result = installer.install(plan, acceptance, cancel=cancelled,
                                           download_consent=payload['download_consent'], on_progress=report,
                                           **options)
            elif operation == 'inspect':
                from .engine_install import EngineInstaller
                report({'phase': 'verifying'})
                result = (installer.inspect(plan, cancel=cancelled) if isinstance(installer, EngineInstaller)
                          else installer.inspect(plan))
            elif operation == 'recover':
                result = installer.recover(plan, cancel=cancelled)
            else:
                raise EngineSettingsRuntimeError('INVALID_REQUEST')
            value = _installation_snapshot(result, plan, operation)
        return _Outcome(value=value, cleaned=tuple(cleaned), completed_at=clock())
    except BaseException as error:
        return _Outcome(code=_code(error), owners=_owners(error), cleaned=tuple(cleaned),
                        completed_at=clock())


class EngineSettingsRuntime(QObject):
    """One retained worker; interrupted publication is explicitly inspected, never replayed."""

    event = Signal(object)
    settings_saved = Signal(object)

    def __init__(self, parent=None, *, root, storage_root=None, manifest_loader=None, hardware_probe=None,
                 planner=None, installer_factory=None, acceptance_factory=None,
                 executor=None, timeout=None, poll_interval=25, clock=time.monotonic):
        super().__init__(parent)
        selected = Path(root)
        if (not selected.is_absolute() or '..' in selected.parts
                or selected == Path(selected.anchor) or '\0' in str(selected)
                or len(str(selected)) > 4096):
            raise EngineSettingsRuntimeError('INVALID_REQUEST')
        if timeout is not None and (type(timeout) not in (int, float)
                or not math.isfinite(timeout) or not .01 <= timeout <= 7200):
            raise EngineSettingsRuntimeError('INVALID_REQUEST')
        if (type(poll_interval) is not int or not 1 <= poll_interval <= 1000
                or not callable(clock)):
            raise EngineSettingsRuntimeError('INVALID_REQUEST')
        self._backend = _Backend(selected, manifest_loader, hardware_probe, planner,
                                 installer_factory, acceptance_factory)
        self.timeout, self._clock = timeout, clock
        self._executor, self._owns_executor = executor, executor is None
        self._executor_closed, self._polling, self.closed = False, False, False
        self._active, self._owners, self._reviewed_digest = None, [], None
        self.timer = QTimer(self)
        self.timer.setInterval(poll_interval)
        self.timer.timeout.connect(self.tick)
        if storage_root is not None:
            self.set_storage_root(storage_root)

    @property
    def storage_root(self):
        return self._backend.storage_root or self._backend.root

    @property
    def storage_changed(self):
        return self._backend.saved_root is not None and self.storage_root != self._backend.saved_root

    def set_storage_root(self, path):
        """Change the draft only. The worker checks local ancestry before use."""
        self._gui()
        if self.closed:
            raise EngineSettingsRuntimeError('CLOSED')
        if self.busy:
            raise EngineSettingsRuntimeError('BUSY')
        try:
            selected = self._backend.root if path is None else parse_engine_storage_path(str(path))
        except ValueError:
            raise EngineSettingsRuntimeError('INVALID_REQUEST') from None
        self._backend.storage_root = selected
        self._backend.plan = self._backend.local_models = self._reviewed_digest = None

    def _gui(self):
        if QThread.currentThread() != self.thread():
            raise RuntimeError('Engine controller methods require its Qt thread.')

    def _threads_pending(self):
        return (self._owns_executor and self._executor_closed and self._executor is not None
                and any(thread.is_alive() for thread in self._executor._threads))

    @property
    def busy(self):
        return self._active is not None or bool(self._owners) or bool(self._threads_pending())

    @property
    def work_pending(self):
        return self._active is not None or bool(self._threads_pending())

    @property
    def active_operation(self):
        return self._active.operation if self._active is not None else None

    @property
    def reviewed_digest(self):
        return self._reviewed_digest

    @property
    def retained_owners(self):
        return tuple(self._owners)

    def _retain(self):
        self.setParent(None)
        _RETAINED[id(self)] = self

    def submit(self, operation, **payload):
        self._gui()
        if self.closed:
            raise EngineSettingsRuntimeError('CLOSED')
        if type(operation) is not str or operation not in {
                'plan', 'recover_review', 'install', 'inspect', 'recover', 'cleanup',
                'storage', 'save_storage'}:
            raise EngineSettingsRuntimeError('INVALID_REQUEST')
        fields = {'plan': {'engine', 'variant'}, 'recover_review': {'engine', 'variant'},
                  'install': {'plan_digest',
                  'accepted_license_keys', 'download_consent'},
                  'inspect': {'plan_digest'}, 'recover': {'plan_digest'}, 'cleanup': set(),
                  'storage': set(), 'save_storage': set()}
        if (set(payload) - ({'local_paths'} if operation == 'plan' else set())) != fields[operation]:
            raise EngineSettingsRuntimeError('INVALID_REQUEST')
        if 'local_paths' in payload:
            paths = payload['local_paths']
            if (payload['engine'] != 'comfyui' or type(paths) is not tuple or not 0 < len(paths) <= 3
                    or any(type(path) is not str or not 0 < len(path) <= 4096 or '\0' in path
                           for path in paths) or len(set(paths)) != len(paths)):
                raise EngineSettingsRuntimeError('INVALID_REQUEST')
        if operation in ('plan', 'recover_review'):
            if (type(payload['engine']) is not str or payload['engine'] not in _ENGINES
                    or type(payload['variant']) is not str or payload['variant'] not in _VARIANTS
                    or payload['variant'] not in _ENGINE_VARIANTS[payload['engine']]):
                raise EngineSettingsRuntimeError('INVALID_REQUEST')
        elif operation not in ('cleanup', 'storage', 'save_storage'):
            _digest(payload['plan_digest'])
            if self._reviewed_digest is None:
                raise EngineSettingsRuntimeError('PLAN_REQUIRED')
            if payload['plan_digest'] != self._reviewed_digest:
                raise EngineSettingsRuntimeError('STALE_PLAN')
        if operation == 'install':
            keys = payload['accepted_license_keys']
            if (not isinstance(keys, (list, tuple)) or len(keys) > 256
                    or type(payload['download_consent']) is not bool):
                raise EngineSettingsRuntimeError('INVALID_REQUEST')
            for key in keys:
                _digest(key)
            if len(set(keys)) != len(keys):
                raise EngineSettingsRuntimeError('INVALID_REQUEST')
            if not payload['download_consent']:
                raise EngineSettingsRuntimeError('DOWNLOAD_CONSENT_REQUIRED')
            payload['accepted_license_keys'] = tuple(keys)
        if self._active is not None or self._owners and operation not in ('recover', 'cleanup'):
            raise EngineSettingsRuntimeError('BUSY')
        if operation in ('plan', 'recover_review', 'storage'):
            self._reviewed_digest = None
        return self._start(operation, payload)

    def _start(self, operation, payload):
        request_id, cancelled, progress = uuid.uuid4().hex, Event(), Queue(maxsize=32)
        seconds = self.timeout
        if seconds is None:
            seconds = _OPERATION_TIMEOUT_SECONDS
            if operation == 'install':
                from .engine_download import download_budget_seconds
                seconds += download_budget_seconds(self._backend.plan.download_bytes)
        deadline = self._clock() + seconds
        self._retain()
        try:
            if self._executor_closed:
                raise EngineSettingsRuntimeError('CLOSED')
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='amika-engines')
            future = self._executor.submit(_run_operation, self._backend, self._clock,
                                           operation, deepcopy(payload), cancelled,
                                           tuple(self._owners), progress)
        except BaseException as error:
            future = Future()
            future.set_result(_Outcome(code=_code(error), owners=_owners(error),
                                       completed_at=self._clock()))
        self._active = _Request(request_id, operation, cancelled, future, progress, deadline)
        self.timer.start()
        return request_id

    def _emit(self, request, status, value=None, code='OK'):
        self.event.emit({'request_id': request.request_id, 'operation': request.operation,
                         'status': status, 'value': deepcopy(value),
                         'code': code if code in _CODES else 'FAILED'})

    def cancel(self):
        self._gui()
        request = self._active
        if request is None or request.operation == 'cleanup' or request.terminal is not None:
            return False
        request.terminal = 'cancelled'
        request.cancelled.set()
        request.future.cancel()
        self._emit(request, 'cancelled', code='CANCELLED')
        return True

    def retry_cleanup(self):
        self._gui()
        if self._active is not None or self._threads_pending():
            return False
        if self._owners:
            self._start('cleanup', {})
        else:
            self.tick()
        return not self.busy

    def _publish_commit(self):
        # One durable change per request. Download progress can be coalesced, this cannot.
        try:
            saved = self._backend.commits.get_nowait()
        except Empty:
            return
        self.settings_saved.emit(saved)

    def _finish(self, request, outcome):
        self._publish_commit()
        for cleaned in outcome.cleaned:
            self._owners = [owner for owner in self._owners if owner is not cleaned]
        for owner in outcome.owners:
            if all(owner is not item for item in self._owners):
                self._owners.append(owner)
        if request.terminal is None and outcome.completed_at > request.deadline:
            request.terminal = 'timeout'
            request.cancelled.set()
            self._emit(request, 'timeout', code='TIMEOUT')
        if request.terminal is None and not self.closed:
            if outcome.code == 'OK' and request.operation in ('plan', 'recover_review'):
                self._reviewed_digest = outcome.value['digest']
            self._emit(request, 'ok' if outcome.code == 'OK' else
                       'cancelled' if outcome.code == 'CANCELLED' else 'failed',
                       outcome.value if outcome.code == 'OK' else None, outcome.code)
        elif outcome.owners and not self.closed:
            self._emit(request, 'failed', code='CLEANUP')

    def tick(self):
        self._gui()
        if self._polling:
            return
        self._polling = True
        try:
            request = self._active
            if request is not None:
                self._publish_commit()
                latest = None
                for _ in range(32):
                    try:
                        latest = request.progress.get_nowait()
                    except Empty:
                        break
                if latest is not None and request.terminal is None and not self.closed:
                    self._emit(request, 'progress', latest)
                if request.future.done():
                    try:
                        outcome = request.future.result()
                        if not isinstance(outcome, _Outcome):
                            outcome = _Outcome(code='PROTOCOL', completed_at=self._clock())
                    except BaseException as error:
                        outcome = _Outcome(code='CANCELLED' if request.future.cancelled() else _code(error),
                                           owners=_owners(error), completed_at=self._clock())
                    self._active = None
                    self._finish(request, outcome)
                elif request.terminal is None and self._clock() >= request.deadline:
                    request.terminal = 'timeout'
                    request.cancelled.set()
                    request.future.cancel()
                    self._emit(request, 'timeout', code='TIMEOUT')
            if (self.closed and self._active is None and not self._owners and self._owns_executor
                    and self._executor is not None and not self._executor_closed):
                self._executor.shutdown(wait=False, cancel_futures=False)
                self._executor_closed = True
        finally:
            self._polling = False
            if self.busy:
                self._retain()
                self.timer.start()
            else:
                self.timer.stop()
                _RETAINED.pop(id(self), None)

    def shutdown(self, timeout=1.):
        self._gui()
        if (type(timeout) not in (int, float) or not math.isfinite(timeout)
                or not 0 <= timeout <= 120):
            raise EngineSettingsRuntimeError('INVALID_REQUEST')
        self.closed = True
        self.cancel()
        if self._active is None and self._owners:
            self._start('cleanup', {})
        deadline = time.monotonic() + timeout
        self.tick()
        while self.busy and time.monotonic() < deadline:
            request = self._active
            if request is not None:
                try:
                    request.future.result(timeout=min(.01, max(0., deadline - time.monotonic())))
                except BaseException:
                    pass
            elif self._threads_pending():
                time.sleep(min(.001, max(0., deadline - time.monotonic())))
            else:
                break
            self.tick()
        return not self.busy

    def close(self):
        return self.shutdown(0.)


def retained_engine_runtimes():
    return tuple(_RETAINED.values())
