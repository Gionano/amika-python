"""Re-admit and launch a reviewed portable ComfyUI installation in an owned Job."""

from dataclasses import dataclass
from http.client import HTTPResponse
import json
import os
from pathlib import Path, PurePosixPath
import socket
import time
from urllib.parse import urlsplit
from uuid import uuid4

from .engine_archive import EngineArchiveExtractor
from .engine_bootstrap import BootstrapOwners
from .engine_contract import wheel_terms_member
from .engine_process import EngineProcessError, ProcessCommand, start_owned_process
from .engine_store import EngineInstallError, alias, guard, open_write, pin_mutable
from .engine_wheels import WheelFile, WheelSpec, WheelTarget, admit_wheel, admit_wheel_terms


_MODEL_FOLDERS = {'diffusion': 'diffusion_models', 'vae': 'vae', 'text_encoder': 'text_encoders'}
_BOOT = ('import runpy, sys; main, count = sys.argv[1], int(sys.argv[2]); '
         'sys.path[:0] = [*sys.argv[3:3+count], __import__("os").path.dirname(main)]; '
         'sys.argv = [main, *sys.argv[3+count:]]; runpy.run_path(main, run_name="__main__")')


def supports_comfyui(components, contract):
    """Only the portable x64 layout tested by this launcher can become ready."""
    if (contract is None or contract.engine != 'comfyui'
            or contract.python.abi_tag != 'cp313'
            or contract.python.environment_strategy != 'offline_embedded'
            or contract.service.host != '127.0.0.1'
            or not {'gguf', 'protobuf'} <= {wheel.name for wheel in contract.wheels}):
        return False
    runtime = tuple(item for item in components if item.id == contract.python.component_id)
    if (len(runtime) != 1 or runtime[0].role != 'runtime'
            or not urlsplit(runtime[0].url).path.lower().endswith('.7z')):
        return False
    prefix = runtime[0].destination
    return (contract.python.executable.path == f'{prefix}/python_embeded/python.exe'
            and contract.service.script.path == f'{prefix}/ComfyUI/main.py'
            and len([item for item in components if item.kind == 'extractor']) == 1
            and all(item.destination.startswith(f'{prefix}/ComfyUI/custom_nodes/ComfyUI-GGUF/')
                    or item.destination == f'{prefix}/ComfyUI/custom_nodes/ComfyUI-GGUF'
                    for item in components if item.id == contract.service.node_component_id)
            and all(item.destination.startswith(f'models/{folder}/')
                    and PurePosixPath(item.destination).parent.as_posix() == f'models/{folder}'
                    for role, folder in _MODEL_FOLDERS.items() for item in components if item.role == role))


@dataclass(frozen=True)
class ManagedComfyUiService:
    process: object
    port: int
    work: Path

    @property
    def base_url(self):
        return f'http://127.0.0.1:{self.port}'

    @property
    def running(self):
        return self.process.running

    def close(self):
        return self.process.stop(timeout_seconds=5)


def _verify_contract_files(installation, contract):
    files = {item.path: item for item in installation.files}
    python, service = contract.python, contract.service
    terms = {item for wheel in contract.wheels for item in wheel.license_ids}
    for item in (python.executable, *python.stdlib_files, *python.native_files, service.script,
                 *service.node_files, *(term.terms_file for term in contract.licenses if term.id not in terms),
                 *(entry for dist in service.bundled_distributions
                   for entry in (dist.metadata_file, dist.record_file))):
        value = files.get(item.path)
        if (value is None or (value.size_bytes, value.sha256, value.component_id)
                != (item.size_bytes, item.sha256, item.component_id)):
            raise EngineInstallError('comfyui_contract_file_changed')
    return files


def _wheel_overlays(plan, installation, files, work, owners, cancel):
    from .engine_install import raw_destination

    contract = plan.bootstrap_contract
    environment = dict(contract.python.marker_environment)
    target = WheelTarget(contract.python.version, environment['platform_release'],
                         environment['platform_version'])
    components = {item.id: item for item in plan.components}
    terms = {item.id: item for item in contract.licenses}
    occupied, roots = set(), []
    for wheel in contract.wheels:
        source = components[wheel.component_id]
        record = files.get(raw_destination(source))
        if (record is None or record.component_id != source.id or record.sha256 != source.sha256
                or record.size_bytes != source.size_bytes):
            raise EngineInstallError('comfyui_wheel_changed')
        path = installation.root / record.path
        spec = WheelSpec(wheel.filename, source.sha256, source.size_bytes, wheel.name, wheel.version,
                         wheel.metadata_sha256, wheel.wheel_metadata_sha256, wheel.record_sha256)
        metadata = admit_wheel(path, spec, descriptor=wheel, target=target, cancel=cancel)
        wheel_terms = tuple(terms[key].terms_file for key in wheel.license_ids
                            if terms[key].terms_file.component_id == source.id)
        if not wheel_terms:
            raise EngineInstallError('comfyui_wheel_terms_required')
        admit_wheel_terms(metadata, tuple(WheelFile(wheel_terms_member(item, source), item.size_bytes,
                                                  item.sha256) for item in wheel_terms))
        names = {alias(item.path) for item in metadata.files}
        if names & occupied or any(name.split('/')[0].endswith('.data') for name in names):
            raise EngineInstallError('comfyui_wheel_layout')
        occupied.update(names)
        destination, owner = EngineArchiveExtractor().extract(path, work / wheel.name, cancel=cancel)
        owners.resources.append(owner)
        if owner.files != {item.path: {'size_bytes': item.size_bytes, 'sha256': item.sha256}
                           for item in metadata.files}:
            raise EngineInstallError('comfyui_wheel_changed')
        roots.append(str(destination))
    return roots


def _owned_json(service, path, *, timeout):
    with socket.create_connection(('127.0.0.1', service.port), timeout=timeout) as peer:
        if not service.process.owns_tcp_peer(peer.getsockname(), peer.getpeername()):
            raise EngineInstallError('comfyui_unowned_peer')
        peer.sendall(f'GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{service.port}\r\nConnection: close\r\n\r\n'.encode('ascii'))
        response = HTTPResponse(peer)
        try:
            response.begin()
            raw = response.read(256 * 1024 + 1)
            if response.status != 200 or len(raw) > 256 * 1024:
                raise EngineInstallError('comfyui_health_response')
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise EngineInstallError('comfyui_health_response')
            return result
        finally:
            response.close()


def _wait_ready(service, cancel, deadline, python_version):
    while service.running:
        guard(cancel)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            stats = _owned_json(service, '/system_stats', timeout=min(1, remaining))
        except (ConnectionRefusedError, TimeoutError):
            time.sleep(min(.1, remaining))
            continue
        system = stats.get('system')
        if (not isinstance(system, dict) or not isinstance(system.get('python_version'), str)
                or system['python_version'].split(' ', 1)[0] != python_version
                or not isinstance(stats.get('devices'), list)):
            raise EngineInstallError('comfyui_health_response')
        guard(cancel)
        remaining = deadline - time.monotonic()
        if remaining > 0 and 'UnetLoaderGGUF' in _owned_json(
                service, '/object_info/UnetLoaderGGUF', timeout=min(1, remaining)):
            guard(cancel)
            return
        break
    raise EngineInstallError('comfyui_startup_unavailable')


def launch_comfyui(plan, installation, work_parent, *, pins, cancel=None, verify_only=False):
    """Transfer the admitted installation's read pins to the service's Job."""
    owners = BootstrapOwners()
    owners.resources.append(pins)
    process = None
    try:
        contract = plan.bootstrap_contract
        if not supports_comfyui(plan.components, contract) or plan.digest != installation.plan_digest:
            raise EngineInstallError('invalid_comfyui_contract')
        files = _verify_contract_files(installation, contract)
        work = work_parent / uuid4().hex
        with pin_mutable(work_parent, create=True):
            guard(cancel)
            work.mkdir()
        roots = _wheel_overlays(plan, installation, files, work, owners, cancel)
        # ComfyUI owns these output directories. Preserve their contents for
        # reconciliation and keep all writes outside the admitted installation.
        for name in ('input', 'output', 'temp', 'user', 'cache'):
            (work / name).mkdir()
        config = work / 'model-paths.json'
        model_paths = {name: str(installation.root / 'models' / name) for name in _MODEL_FOLDERS.values()}
        with open_write(config) as output:
            output.write(json.dumps({'managed': model_paths}).encode('utf-8'))
        with socket.socket() as reservation:
            reservation.bind(('127.0.0.1', 0))
            port = reservation.getsockname()[1]
        main = installation.root / contract.service.script.path
        executable = installation.root / contract.python.executable.path
        args = ('-I', '-B', '-c', _BOOT, str(main), str(len(roots)), *roots,
                '--listen', '127.0.0.1', '--port', str(port), '--offline', '--disable-assets',
                '--disable-auto-launch', '--disable-all-custom-nodes', '--whitelist-custom-nodes',
                'ComfyUI-GGUF', '--extra-model-paths-config', str(config),
                *(value for name in ('input', 'output', 'temp', 'user')
                  for value in (f'--{name}-directory', str(work / name))))
        if verify_only or plan.hardware.gpu_vendor != 'nvidia':
            args += ('--cpu',)
        system = Path(os.environ.get('SystemRoot', r'C:\Windows'))
        environment = {'SystemRoot': str(system), 'WINDIR': str(system),
                       'PATH': str(system / 'System32'), 'TEMP': str(work / 'temp'),
                       'TMP': str(work / 'temp'), 'APPDATA': str(work / 'user'),
                       'LOCALAPPDATA': str(work / 'user'), 'HF_HOME': str(work / 'cache'),
                       'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1', 'HF_HUB_DISABLE_TELEMETRY': '1',
                       'TORCH_HOME': str(work / 'cache')}
        deadline = time.monotonic() + 120
        process = start_owned_process(ProcessCommand(executable, args, main.parent, environment),
                                      retained_resources=(owners,), cancel=cancel,
                                      deadline=deadline, max_output_bytes=None)
        service = ManagedComfyUiService(process, port, work)
        _wait_ready(service, cancel, deadline, contract.python.version)
        return service
    except BaseException as error:
        if isinstance(error, EngineProcessError):
            process = error.owner
        if process is not None:
            if process.cleanup_pending and not process.stop():
                raise EngineInstallError('cleanup_pending', retained_owners=(process,)) from error
        else:
            owners.resources[:0] = getattr(error, 'retained_owners', ())
            if not owners.retry_cleanup():
                raise EngineInstallError('cleanup_pending', retained_owners=(owners,)) from error
        raise
