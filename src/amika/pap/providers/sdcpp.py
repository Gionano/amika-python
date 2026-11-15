"""Receipt-admitted sd.cpp requests with one owned native process per operation."""

import asyncio
import math
import re
import time

from ..contracts import GenerationParams, ImageResult, PapError
from ..image_provider import CleanupOwners, ImageProvider, cancelled, seconds
from .managed import (JobWorkspace, ManagedSdAdmission, NativeWorkOwner, checked_root,
                      managed_environment, reference_bytes)


_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
_REQUIRED = ('--diffusion-model', '--vae', '--llm', '-p', '-n', '--steps', '--cfg-scale',
             '-W', '-H', '-s', '-o', '--list-devices')


def help_has_flag(text, flag):
    return re.search(r'(?:^|[\s,|])' + re.escape(flag) + r'(?=$|[\s,=<\[])', text) is not None


def parse_devices(output):
    """A backend label alone does not establish an available native GPU device."""
    context = None
    for line in _ANSI.sub('', output).splitlines():
        line = line.strip()
        match = re.search(r'\bfound\s+[1-9]\d*\s+(CUDA|Vulkan)\s+devices?\b', line, re.I)
        if match:
            context = match[1].lower()
        if re.search(r'\b(?:no|zero)\s+(?:GPU|CUDA|Vulkan)\s+devices?\b|'
                     r'support\s*(?:=|:)\s*false|failed|unavailable', line, re.I):
            continue
        match = re.search(r'\b(CUDA|Vulkan)\s*(?:device\s*)?(\d+)\s*(?::|[-(])\s*'
                          r'(.+?)\)?$', line, re.I)
        if match:
            return match[1].lower(), int(match[2])
        match = re.search(r'\b(CUDA|Vulkan)\s*(?:device\s*)?(\d+)[ \t]+(.+)$', line, re.I)
        if match and not re.match(r'(?:devices?|not|none|false|disabled|initializ\w*|support|backend)\b',
                                  match[3], re.I):
            return match[1].lower(), int(match[2])
        match = re.search(r'\b(?:device\s*)?(\d+)\s*:\s*(.+?)\s*\((CUDA|Vulkan)\)', line, re.I)
        if match:
            return match[3].lower(), int(match[1])
        match = re.search(r'\bDevice\s*(\d+)\s*:\s*(.+)$', line, re.I)
        if context and match:
            return context, int(match[1])
    return None, None


def cpu_fallback(output):
    text = _ANSI.sub('', output)
    if re.search(r'no\s+GPU\s+devices[\s\S]{0,120}?using\s+(?:the\s+)?default\s+backend\b',
                 text, re.I):
        return True
    for line in text.splitlines():
        if re.search(r'\b(?:VAE|CLIP|LLM|text encoder|conditioning|offload(?:ed|ing)?)\b', line, re.I):
            continue
        if re.search(r'\b(?:using|selected)\s+(?:the\s+)?CPU(?:[- ]only)?\s+(?:backend|device)\b|'
                     r'\b(?:using|selected)\s+(?:the\s+)?backend\s+CPU\b|'
                     r'\bCPU[- ]backend[- ]only\b|\bCPU\s+backend\s+only\b|'
                     r'\bonly\s+(?:the\s+)?CPU\s+backend\b|'
                     r'\bbackend\s*(?:=|:)\s*CPU(?:\d+)?(?:\s|$)', line, re.I):
            return True
    return False


def parse_progress(output):
    text = _ANSI.sub('', output)
    for line in reversed(text.splitlines()):
        for match in reversed(tuple(re.finditer(r'(\d+)\s*/\s*(\d+)', line))):
            value, maximum = map(int, match.groups())
            if 0 <= value <= maximum and 0 < maximum <= 1_000_000:
                return {'phase': 'generating', 'percentage': value * 100 / maximum}
        match = re.search(r'(\d+(?:\.\d+)?)\s*%', line)
        if match:
            value = float(match[1])
            if math.isfinite(value):
                return {'phase': 'generating', 'percentage': min(100, value)}
    return None


def build_args(files, params, output_path, *, reference_path=None, help_text='', offload_to_cpu=True):
    if not isinstance(params, GenerationParams):
        raise PapError('BAD_REQUEST')
    def prompt(value):
        return ' ' + value if value.startswith('-') else value
    args = ['--diffusion-model', str(files.diffusion), '--vae', str(files.vae),
            '--llm', str(files.text_encoder)]
    if files.vision_projector is not None:
        if not help_has_flag(help_text, '--llm_vision'):
            raise PapError('UNAVAILABLE')
        args += ['--llm_vision', str(files.vision_projector)]
    if reference_path is not None:
        if files.vision_projector is None or not help_has_flag(help_text, '-r'):
            raise PapError('BAD_REQUEST')
        args += ['-r', str(reference_path)]
    args += ['-p', prompt(params.positive_prompt), '-n', prompt(params.negative_prompt),
             '--steps', str(params.steps), '--cfg-scale', str(params.cfg),
             '-W', str(params.resolution), '-H', str(params.resolution), '-s', str(params.seed)]
    if offload_to_cpu and help_has_flag(help_text, '--offload-to-cpu'):
        args.append('--offload-to-cpu')
    args += ['-o', str(output_path)]
    return tuple(args)


class SdCppProvider(ImageProvider):
    name = 'sdcpp'

    def __init__(self, config, *, data_root, variant='auto', admission=None, plan_loader=None,
                 manifest_loader=None, store_factory=None, process_start=None,
                 reference_reader=None, clock=time.monotonic, offload_to_cpu=True):
        self.config, self.data_root = config, checked_root(data_root)
        if type(offload_to_cpu) is not bool:
            raise PapError('BAD_REQUEST')
        self.admission = admission or ManagedSdAdmission(
            self.data_root, variant=variant, plan_loader=plan_loader,
            manifest_loader=manifest_loader, store_factory=store_factory)
        self.process_start, self.reference_reader = process_start, reference_reader
        self.clock, self.offload_to_cpu = clock, offload_to_cpu
        self.prepare_timeout = seconds(config, 'managed_prepare_timeout_s', 300)
        self.job_timeout = seconds(config, 'job_timeout_s', 180)
        self.cleanup_timeout = seconds(config, 'cleanup_timeout_s', 2)
        self._tasks, self._owners, self._working = set(), [], {}
        self._escaped = CleanupOwners(exclude=(self,))
        self._revision = 0
        self._prepared = None
        self._help = ''
        self._busy = False
        self.reason = 'ENGINE_SETUP_REQUIRED'
        self.backend = None

    @property
    def retained_owners(self):
        return (*self._tasks, *self._working.values(), *self._owners, *self._escaped.retained_owners)

    @property
    def halted(self):
        return bool(self._owners or self._escaped.retained_owners)

    def _observe(self, task):
        self._escaped.observe(task)
        self._tasks.discard(task)
        self._working.pop(task, None)

    def _command(self, work, files, arguments, deadline):
        from amika.setup.engine_process import ProcessCommand, start_owned_process
        work.check()
        timeout = deadline - time.monotonic()
        if timeout <= 0:
            raise PapError('TIMEOUT')
        command = ProcessCommand(files.executable, arguments, files.executable.parent,
                                 managed_environment(files.executable, work.workspace.path))
        process = (self.process_start or start_owned_process)(
            command, max_output_bytes=1024 * 1024, retained_resources=tuple(work.leases),
            cancel=work.cancel_event, deadline=deadline)
        work.process = process
        work.check()
        result = process.run(timeout_seconds=timeout, cancel=work.cancel_event)
        if result.exit_code != 0:
            raise PapError('FAILED')
        return (result.stdout + b'\n' + result.stderr).decode('utf-8', errors='replace')

    def _worker(self, work, operation, params, deadline, prepared, help_text):
        started = time.monotonic()
        try:
            work.check()
            lease, files = self.admission.acquire(work.cancel_event)
            work.leases.append(lease)
            work.workspace = JobWorkspace(self.data_root)
            work.check()
            if operation == 'prepare':
                help_text = self._command(work, files, ('--help',), deadline)
                if any(not help_has_flag(help_text, flag) for flag in _REQUIRED):
                    raise PapError('UNAVAILABLE')
                if files.vision_projector is not None and not help_has_flag(help_text, '--llm_vision'):
                    raise PapError('UNAVAILABLE')
                # Each command releases the preceding admission. Re-admit the
                # complete tree before probing or starting another native child.
                lease, current = self.admission.acquire(work.cancel_event)
                work.leases.append(lease)
                if current != files:
                    raise PapError('UNAVAILABLE')
                devices = self._command(work, files, ('--list-devices',), deadline)
                backend, _ = parse_devices(devices)
                required_backend = 'cuda' if files.variant == 'cuda12' else 'vulkan'
                if backend != required_backend or cpu_fallback(devices):
                    raise PapError('UNAVAILABLE')
                return files.plan_digest, help_text, backend
            if prepared is None or files.plan_digest != prepared:
                raise PapError('UNAVAILABLE')
            data = reference_bytes(params.reference_image, self.reference_reader)
            reference = work.workspace.input_image(data) if data is not None else None
            args = build_args(files, params, work.workspace.reserve_output(),
                              reference_path=reference, help_text=help_text,
                              offload_to_cpu=self.offload_to_cpu)
            output = self._command(work, files, args, deadline)
            data = work.workspace.output_image(params.resolution)
            if cpu_fallback(output):
                raise PapError('UNAVAILABLE')
            work.check()
            return ImageResult(data, seed=params.seed,
                               timings={'generateMs': (time.monotonic() - started) * 1000})
        except BaseException as error:
            process_owner = getattr(error, 'owner', None)
            if process_owner is not None:
                work.process = process_owner
            owners = (*getattr(error, 'owners', ()), *getattr(error, 'retained_owners', ()))
            for owner in owners:
                if owner is not None and owner is not work.process and owner not in work.leases:
                    work.leases.append(owner)
            if isinstance(error, PapError):
                raise
            code = getattr(error, 'code', '')
            raise PapError('CANCELLED' if code == 'cancelled' else 'TIMEOUT' if code in ('timeout', 'deadline')
                           else 'UNAVAILABLE' if operation == 'prepare' else 'FAILED') from None
        finally:
            work.finished.set()
            # A failed close keeps the owner reachable through the async waiter.
            try:
                work.close()
            except BaseException:
                raise PapError('CLEANUP', owners=(work,)) from None

    async def _perform(self, operation, params, event, timeout, callback=None):
        if self.halted:
            raise PapError('CLEANUP', owners=self.retained_owners)
        if self._busy or self._tasks:
            raise PapError('BUSY')
        if cancelled(event):
            raise PapError('CANCELLED')
        revision = self._revision
        self._busy = True
        work = NativeWorkOwner(self.data_root)
        task = asyncio.create_task(asyncio.to_thread(self._worker, work, operation, params,
                                                     time.monotonic() + timeout,
                                                     self._prepared, self._help))
        self._tasks.add(task)
        self._working[task] = work
        task.add_done_callback(self._observe)
        started, deadline = self.clock(), time.monotonic() + timeout
        last_progress = None
        try:
            while not task.done():
                if revision != self._revision or cancelled(event):
                    work.cancel_event.set()
                    raise PapError('CANCELLED')
                if time.monotonic() >= deadline or self.clock() - started >= timeout:
                    work.cancel_event.set()
                    raise PapError('TIMEOUT')
                if callback is not None and work.process is not None:
                    try:
                        tails = work.process.log_tail
                        value = parse_progress((tails[0] + b'\n' + tails[1]).decode('utf-8', errors='replace'))
                        if value is not None and value != last_progress:
                            callback(value)
                            last_progress = value
                    except Exception:
                        pass
                await asyncio.wait({task}, timeout=0.025)
            if revision != self._revision or cancelled(event):
                raise PapError('CANCELLED')
            if time.monotonic() >= deadline or self.clock() - started >= timeout:
                raise PapError('TIMEOUT')
            result = task.result()
            if work.retained_owners:
                raise PapError('CLEANUP', owners=(work,))
            return result
        except asyncio.CancelledError:
            work.cancel_event.set()
            raise PapError('CANCELLED', owners=(work, task)) from None
        except PapError as error:
            if not task.done() or work.retained_owners:
                raise PapError(error.code, owners=(work, task)) from None
            raise
        finally:
            self._busy = False
            if task.done():
                self._observe(task)
            if not task.done() or work.retained_owners:
                if all(work is not owner for owner in self._owners):
                    self._owners.append(work)

    async def prepare(self, cancel_event=None):
        try:
            digest, help_text, backend = await self._perform('prepare', None, cancel_event,
                                                           self.prepare_timeout)
            self._prepared, self._help, self.backend = digest, help_text, backend
            self.reason = 'READY'
            return self
        except PapError as error:
            self._prepared = None
            self.reason = 'ENGINE_SETUP_REQUIRED' if error.code == 'UNAVAILABLE' else error.code
            raise

    async def generate(self, params, on_progress=None, cancel_event=None):
        if not isinstance(params, GenerationParams):
            raise PapError('BAD_REQUEST')
        if self._prepared is None:
            raise PapError('UNAVAILABLE')
        return await self._perform('generate', params, cancel_event, self.job_timeout, on_progress)

    async def cancel(self):
        self._revision += 1
        self._prepared = None
        for owner in self._owners:
            owner.cancel_event.set()
        for owner in tuple(self._working.values()):
            owner.cancel_event.set()
        # Active owners are reachable even before the stopped waiter retains them.
        for task in tuple(self._tasks):
            await asyncio.wait({task}, timeout=self.cleanup_timeout)
            if task.done():
                self._observe(task)
        for owner in self._owners:
            self._escaped.add(owner)
        clean = await self._escaped.close(self.cleanup_timeout)
        confirmed = tuple(self._escaped.confirmed)
        self._escaped.confirmed.clear()
        self._owners = [owner for owner in self._owners
                        if all(owner is not closed for closed in confirmed)]
        if not clean or self._tasks or self._owners:
            raise PapError('CLEANUP', owners=self.retained_owners)

    async def release(self):
        await self.cancel()
