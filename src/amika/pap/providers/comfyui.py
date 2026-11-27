"""External ComfyUI API workflow execution with prompt-scoped cancellation."""

import asyncio
import copy
from hashlib import sha256
import inspect
import ipaddress
import re
import uuid
from urllib.parse import urlencode, urlsplit

from ..contracts import GenerationParams, ImageResult, PapError
from ..image_provider import HttpImageProvider, RejectedResponse, progress, seconds, setting
from ..workflow_mapping import build_workflow, resolve_mapping, validate_workflow


def checked_comfy_url(url, allow_lan=False):
    try:
        if type(url) is not str or re.search(r'[\s\\#%]', url):
            raise ValueError()
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ('', '/') or parsed.port == 0):
            raise ValueError()
        host = parsed.hostname
        if host != 'localhost':
            address = ipaddress.ip_address(host)
            if (not address.is_loopback and (not allow_lan or not address.is_private)
                    or address.is_unspecified or address.is_multicast or address.is_link_local):
                raise ValueError()
        return url.rstrip('/')
    except (ValueError, TypeError):
        raise PapError('BAD_REQUEST') from None


def _prompt_id(value):
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value):
        raise PapError('FAILED')
    return value


def _image_location(image):
    if type(image) is not dict or image.get('type', 'output') != 'output':
        raise PapError('FAILED')
    filename, subfolder = image.get('filename'), image.get('subfolder', '')
    if (type(filename) is not str or not filename or len(filename) > 255
            or filename in ('.', '..') or any(c in filename for c in '/\\%\0\r\n')
            or type(subfolder) is not str or len(subfolder) > 1024
            or any(c in subfolder for c in '\\%:\0\r\n')
            or subfolder.startswith('/')
            or subfolder and any(part in ('', '.', '..') for part in subfolder.split('/'))):
        raise PapError('FAILED')
    suffix = filename.rsplit('.', 1)[-1].lower()
    if suffix not in ('png', 'jpg', 'jpeg', 'webp'):
        raise PapError('FAILED')
    return {'filename': filename, 'subfolder': subfolder, 'type': 'output'}


class ComfyUiProvider(HttpImageProvider):
    name = 'comfyui'

    def __init__(self, config, *, workflow=None, mapping=None, on_submitted=None,
                 base_url=None, **kwargs):
        super().__init__(config, **kwargs)
        self.base_url = (checked_comfy_url(base_url) if base_url is not None else
                         checked_comfy_url(setting(config, 'comfy_url', 'http://127.0.0.1:8188'),
                                           setting(config, 'allow_lan', False)))
        self.workflow = validate_workflow(workflow) if workflow is not None else None
        self.mapping = copy.deepcopy(mapping)
        self.resolved = resolve_mapping(self.workflow, mapping) if self.workflow is not None else None
        self.poll_interval = seconds(config, 'poll_interval_s', 1.5)
        self.client_id = uuid.uuid4().hex
        self.prompt_id = None
        self._submitted = False
        self._uncertain_submission = False
        self._on_submitted = on_submitted
        self._on_recovery_identity = None

    @property
    def retained_owners(self):
        return (*super().retained_owners, *((self,) if self._submitted else ()))

    def set_submission_callback(self, callback):
        if callback is not None and not callable(callback):
            raise PapError('BAD_REQUEST')
        self._on_submitted = callback

    def set_recovery_callback(self, callback):
        self._on_recovery_identity = callback

    def _endpoint_identity(self):
        return sha256(self.base_url.encode()).hexdigest()

    async def _recovery_identity(self, workflow, prefix, seed):
        return {'endpoint': self._endpoint_identity(), 'clientId': self.client_id,
                'saveNode': self.resolved['save']['id'], 'prefix': prefix, 'seed': seed}

    async def recover_submission(self, identity, *, discard=False):
        """Read an existing external prompt. Never submit or interrupt a job."""
        if identity['endpoint'] != self._endpoint_identity():
            raise PapError('UNAVAILABLE')
        deadline = self.clock() + self.health_timeout
        prompt_id = identity.get('promptId')
        path = '/history/' + _prompt_id(prompt_id) if prompt_id else '/history?max_items=64'
        history = await self._json('GET', self.base_url + path, deadline)
        matches = []
        for key, entry in history.items():
            prompt = entry.get('prompt') if isinstance(entry, dict) else None
            if (isinstance(prompt, list) and len(prompt) >= 4 and prompt[1] == key
                    and isinstance(prompt[3], dict) and prompt[3].get('client_id') == identity['clientId']
                    and (prompt_id is None or key == prompt_id)):
                matches.append(entry)
        if len(matches) != 1:
            return None
        entry = matches[0]
        status = entry.get('status')
        if not isinstance(status, dict):
            raise PapError('FAILED')
        if status.get('status_str') == 'error':
            return 'cancelled' if discard else 'failed'
        if status.get('status_str') != 'success' or status.get('completed') is not True:
            return None
        if discard:
            return 'cancelled'
        outputs = entry.get('outputs')
        saved = outputs.get(identity['saveNode']) if isinstance(outputs, dict) else None
        images = saved.get('images') if isinstance(saved, dict) else None
        if not isinstance(images, list) or not 1 <= len(images) <= 16:
            raise PapError('FAILED')
        location = _image_location(images[0])
        if location['subfolder'] or not location['filename'].startswith(identity['prefix'] + '_'):
            raise PapError('FAILED')
        body, mime = await self._request('GET', self.base_url + '/view?' + urlencode(location),
                                         deadline, limit=32 * 1024 * 1024)
        return ImageResult(body, identity['seed'], mime)

    async def prepare(self, cancel_event=None):
        if self.halted:
            raise PapError('CLEANUP', owners=self.retained_owners)
        self._internal_cancel.clear()
        if self.workflow is None or self.resolved is None:
            raise PapError('MAPPING')
        stats = await self._json('GET', self.base_url + '/system_stats',
                                 self.clock() + self.health_timeout, cancel_event)
        if type(stats.get('system')) is not dict or type(stats.get('devices')) is not list:
            raise PapError('UNAVAILABLE')
        return self

    async def _queue(self, deadline):
        queue = await self._json('GET', self.base_url + '/queue', deadline, internal=False)
        for name in ('queue_pending', 'queue_running'):
            entries = queue.get(name)
            if type(entries) is not list or len(entries) > 4096:
                raise PapError('FAILED')
            if any(type(entry) is not list or len(entry) < 4 or type(entry[1]) is not str
                   or type(entry[3]) is not dict for entry in entries):
                raise PapError('FAILED')
        return queue

    def _owns(self, entry):
        return (entry[1] == self.prompt_id if self.prompt_id is not None else
                entry[3].get('client_id') == self.client_id)

    async def _cancel_remote(self):
        if not self._submitted:
            return
        deadline = self.clock() + self.cleanup_timeout
        try:
            queue = await self._queue(deadline)
            if self._uncertain_submission and self.prompt_id is None:
                owned = [entry for entry in queue['queue_pending'] + queue['queue_running']
                         if self._owns(entry)]
                owned_ids = set(entry[1] for entry in owned)
                if not owned_ids:
                    # A queue snapshot can precede a request still being accepted remotely.
                    raise PapError('UNCERTAIN', owners=self.retained_owners)
                if len(owned_ids) != 1:
                    raise PapError('CLEANUP')
                self.prompt_id = _prompt_id(owned_ids.pop())
            pending = [_prompt_id(entry[1]) for entry in queue['queue_pending'] if self._owns(entry)]
            if pending:
                await self._request('POST', self.base_url + '/queue', deadline,
                                    json_body={'delete': pending}, internal=False)
            running = queue['queue_running']
            if any(self._owns(entry) for entry in running):
                # Repeat identity admission immediately before the global interrupt call.
                queue = await self._queue(deadline)
                running = queue['queue_running']
                if len(running) == 1 and self._owns(running[0]):
                    await self._request('POST', self.base_url + '/interrupt', deadline,
                                        json_body={'prompt_id': _prompt_id(running[0][1])},
                                        internal=False)
                elif any(self._owns(entry) for entry in running):
                    raise PapError('CLEANUP')
            while True:
                queue = await self._queue(deadline)
                if not any(self._owns(entry) for entry in queue['queue_pending'] + queue['queue_running']):
                    self._submitted, self.prompt_id = False, None
                    self._uncertain_submission = False
                    break
                await self._perform(self.sleep(min(self.poll_interval, 0.1)), deadline,
                                    internal=False)
        except PapError as error:
            self._cleanup_failed = True
            raise PapError('UNCERTAIN' if error.code == 'UNCERTAIN' else 'CLEANUP',
                           owners=self.retained_owners) from None
        except BaseException:
            self._cleanup_failed = True
            raise PapError('CLEANUP', owners=self.retained_owners) from None

    async def generate(self, params, on_progress=None, cancel_event=None):
        if not isinstance(params, GenerationParams):
            raise PapError('BAD_REQUEST')
        if self._generation is not None or self._submitted:
            raise PapError('BUSY')
        if self.halted:
            raise PapError('CLEANUP', owners=self.retained_owners)
        self._internal_cancel.clear()
        self.client_id = uuid.uuid4().hex
        self._generation = asyncio.current_task()
        deadline, started = self.clock() + self.job_timeout, self.clock()
        submission_started = False
        try:
            progress(on_progress, 'preparing')
            self._check(deadline, cancel_event)
            if self.workflow is None:
                raise PapError('MAPPING')
            reference_name = None
            if params.reference_image is not None:
                reference = await self._reference(params.reference_image, deadline, cancel_event)
                from ..storage import inspect_image
                _, _, extension = await self._perform(asyncio.to_thread(inspect_image, reference),
                                                       deadline, cancel_event, cancel_on_error=False)
                mime = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}[extension]
                upload = await self._json('POST', self.base_url + '/upload/image', deadline,
                                          cancel_event, files={'image': ('reference.' + extension,
                                                                        reference, mime)},
                                          data={'type': 'input', 'overwrite': 'false'})
                reference_name = upload.get('name')
                if (type(reference_name) is not str or not reference_name
                        or any(c in reference_name for c in '/\\%\0\r\n')
                        or reference_name in ('.', '..') or upload.get('subfolder', '') != ''):
                    raise PapError('FAILED')
            prefix = 'Amika_' + uuid.uuid4().hex
            workflow = build_workflow(self.workflow, self.mapping, params,
                                      reference_name=reference_name,
                                      filename_prefix=prefix)
            progress(on_progress, 'generating')
            if self._on_recovery_identity is not None:
                identity = await self._perform(self._recovery_identity(workflow, prefix, params.seed),
                                               deadline, cancel_event, cancel_on_error=False)
                await self._perform(self._on_recovery_identity(identity), deadline, cancel_event,
                                    cancel_on_error=False)
            self._check(deadline, cancel_event)
            submission_started = True
            self._submitted = True
            try:
                result = await self._json('POST', self.base_url + '/prompt', deadline, cancel_event,
                                          json_body={'prompt': workflow, 'client_id': self.client_id})
                self.prompt_id = _prompt_id(result.get('prompt_id'))
                if self._on_submitted is not None:
                    if inspect.iscoroutinefunction(self._on_submitted):
                        recorded = self._on_submitted(self.prompt_id)
                    else:
                        recorded = asyncio.to_thread(self._on_submitted, self.prompt_id)
                    recorded = await self._perform(recorded, deadline, cancel_event,
                                                   cancel_on_error=False)
                    if inspect.isawaitable(recorded):
                        await self._perform(recorded, deadline, cancel_event,
                                            cancel_on_error=False)
            except (PapError, asyncio.CancelledError) as error:
                # A lost acknowledgement cannot authorize resubmission or quota refund.
                if isinstance(error, RejectedResponse):
                    self._submitted = False
                    raise
                self._uncertain_submission = self.prompt_id is None
                raise PapError('UNCERTAIN') from None
            while True:
                history = await self._json('GET', self.base_url + '/history/' + self.prompt_id,
                                           deadline, cancel_event)
                entry = history.get(self.prompt_id)
                if entry is not None:
                    if type(entry) is not dict:
                        raise PapError('FAILED')
                    status = entry.get('status', {})
                    if type(status) is not dict or status.get('status_str') == 'error':
                        raise PapError('FAILED')
                    outputs = entry.get('outputs', {})
                    if type(outputs) is not dict:
                        raise PapError('FAILED')
                    saved = outputs.get(self.resolved['save']['id'], {})
                    if type(saved) is not dict:
                        raise PapError('FAILED')
                    images = saved.get('images')
                    if images is not None:
                        if type(images) is not list or not 1 <= len(images) <= 16:
                            raise PapError('FAILED')
                        location = _image_location(images[0])
                        progress(on_progress, 'validating')
                        body, mime = await self._request('GET', self.base_url + '/view?' +
                                                        urlencode(location), deadline, cancel_event,
                                                        limit=32 * 1024 * 1024)
                        result = ImageResult(body, params.seed, mime,
                                             {'generateMs': (self.clock() - started) * 1000})
                        self._submitted, self.prompt_id = False, None
                        self._uncertain_submission = False
                        return result
                    if status.get('completed') is True:
                        raise PapError('FAILED')
                await self._perform(self.sleep(self.poll_interval), deadline, cancel_event)
        except asyncio.CancelledError:
            raise PapError('UNCERTAIN' if submission_started and self.prompt_id is None else
                           'CANCELLED') from None
        finally:
            try:
                await self._drain()
                await self._cancel_remote()
            finally:
                self._generation = None

    async def cancel(self):
        await super().cancel()
        await self._cancel_remote()
