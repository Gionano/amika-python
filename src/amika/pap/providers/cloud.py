"""Explicit Cloudflare identity-reference generation; never an automatic fallback."""

import asyncio
import base64
import binascii
import inspect
import json
import re

from ..contracts import GenerationParams, ImageResult, PapError
from ..image_provider import HttpImageProvider, RejectedResponse, progress

CLOUDFLARE_MODEL = '@cf/black-forest-labs/flux-2-klein-9b'
CLOUDFLARE_ORIGIN = 'https://api.cloudflare.com'


def build_cloud_prompt(positive_prompt):
    if type(positive_prompt) is not str or not positive_prompt.strip() or len(positive_prompt) > 12000:
        raise PapError('BAD_REQUEST')
    return ('Create one new portrait photograph using the person in image 0 as the identity '
            'reference. Preserve their face, hair, and recognizable appearance. Apply only the '
            'following requested scene, pose, expression, outfit, composition, and lighting: '
            + positive_prompt.strip())


def _image_png(data, *, reference=False):
    """Bound native decode before metadata-free PNG encoding on an owned worker task."""
    from PySide6.QtCore import QByteArray, QBuffer, QIODevice, Qt
    from PySide6.QtGui import QImage, QImageReader

    source = QBuffer()
    source.setData(QByteArray(data))
    if not source.open(QIODevice.OpenModeFlag.ReadOnly):
        raise PapError('FAILED')
    try:
        reader = QImageReader(source)
        reader.setAutoTransform(True)
        size = reader.size()
        if (bytes(reader.format()).lower() not in (b'png', b'jpeg', b'webp')
                or not 1 <= size.width() <= 4096 or not 1 <= size.height() <= 4096
                or size.width() * size.height() > 16 * 1024 * 1024
                or reader.supportsAnimation() or not reference and
                (size.width(), size.height()) != (1024, 1024)):
            raise PapError('FAILED')
        image = reader.read()
        if image.isNull():
            raise PapError('FAILED')
        if reference:
            image = image.scaled(480, 480, Qt.AspectRatioMode.KeepAspectRatio,
                                 Qt.TransformationMode.SmoothTransformation)
        # A new RGB image discards encoded metadata and orientations.
        clean = QImage(image.size(), QImage.Format.Format_RGB888)
        clean.fill(Qt.GlobalColor.white)
        from PySide6.QtGui import QPainter
        painter = QPainter(clean)
        try:
            painter.drawImage(0, 0, image)
        finally:
            painter.end()
        destination, encoded = QBuffer(), QByteArray()
        destination.setBuffer(encoded)
        if not destination.open(QIODevice.OpenModeFlag.WriteOnly):
            raise PapError('FAILED')
        try:
            if not clean.save(destination, 'PNG'):
                raise PapError('FAILED')
            return bytes(encoded)
        finally:
            destination.close()
    finally:
        source.close()


class CloudProvider(HttpImageProvider):
    name = 'cloud'

    def __init__(self, config, *, secrets=None, account_id=None, model=CLOUDFLARE_MODEL, **kwargs):
        super().__init__(config, **kwargs)
        self._secrets, self._account_id, self.model = secrets, account_id, model
        self._uncertain_submission = False

    @property
    def retained_owners(self):
        return (*super().retained_owners, *((self,) if self._uncertain_submission else ()))

    @property
    def halted(self):
        return super().halted or self._uncertain_submission

    async def _credentials(self, deadline, event):
        if self.model != CLOUDFLARE_MODEL or self._secrets is None:
            raise PapError('UNAVAILABLE')
        try:
            if inspect.iscoroutinefunction(self._secrets):
                operation = self._secrets()
            else:
                operation = asyncio.to_thread(self._secrets)
            value = await self._perform(operation, deadline, event, cancel_on_error=False)
            if inspect.isawaitable(value):
                value = await self._perform(value, deadline, event, cancel_on_error=False)
            if type(value) is not dict:
                raise ValueError()
            account = value.get('account_id', value.get('accountId', self._account_id))
            token = value.get('token')
            if (type(account) is not str or not re.fullmatch(r'[0-9a-fA-F]{32}', account)
                    or type(token) is not str or not 1 <= len(token) <= 4096
                    or not re.fullmatch(r'[!-~]+', token)):
                raise ValueError()
            return account, {'Authorization': 'Bearer ' + token}
        except PapError:
            raise
        except Exception:
            raise PapError('AUTH') from None

    async def prepare(self, cancel_event=None):
        if self.halted:
            raise PapError('CLEANUP', owners=self.retained_owners)
        self._internal_cancel.clear()
        if self.reference_reader is None:
            raise PapError('BAD_REQUEST')
        deadline = self.clock() + self.health_timeout
        account, headers = await self._credentials(deadline, cancel_event)
        result = await self._json('GET', CLOUDFLARE_ORIGIN + '/client/v4/accounts/' + account +
                                  '/ai/models/search?search=flux-2-klein-9b', deadline,
                                  cancel_event, headers=headers)
        models = result.get('result')
        if (result.get('success') is not True or type(models) is not list or
                not any(type(model) is dict and (model.get('name') == self.model or
                        model.get('id') == self.model) for model in models)):
            raise PapError('UNAVAILABLE')
        return self

    async def generate(self, params, on_progress=None, cancel_event=None):
        if not isinstance(params, GenerationParams) or params.reference_image is None:
            raise PapError('BAD_REQUEST')
        if self._generation is not None:
            raise PapError('BUSY')
        if self.halted:
            raise PapError('CLEANUP', owners=self.retained_owners)
        self._internal_cancel.clear()
        self._generation = asyncio.current_task()
        submitted = False
        deadline, started = self.clock() + self.job_timeout, self.clock()
        try:
            progress(on_progress, 'preparing')
            account, headers = await self._credentials(deadline, cancel_event)
            reference = await self._reference(params.reference_image, deadline, cancel_event)
            reference = await self._perform(asyncio.to_thread(_image_png, reference, reference=True),
                                             deadline, cancel_event, cancel_on_error=False)
            prompt = build_cloud_prompt(params.positive_prompt)
            progress(on_progress, 'generating')
            self._check(deadline, cancel_event)
            submitted = True
            try:
                body, _ = await self._request('POST', CLOUDFLARE_ORIGIN +
                                              '/client/v4/accounts/' + account + '/ai/run/' +
                                              self.model, deadline, cancel_event,
                                              headers=headers, limit=24 * 1024 * 1024,
                                              data={'prompt': prompt, 'width': '1024',
                                                    'height': '1024', 'seed': str(params.seed)},
                                              files={'input_image_0': ('reference.png', reference,
                                                                      'image/png')})
            except PapError as error:
                if (error.code in ('UNAVAILABLE', 'TIMEOUT', 'CANCELLED')
                        and not isinstance(error, RejectedResponse)):
                    self._uncertain_submission = True
                    raise PapError('UNCERTAIN', owners=self.retained_owners) from None
                raise
            progress(on_progress, 'validating')
            try:
                payload = json.loads(body)
                encoded = payload['result']['image']
                if (payload.get('success') is not True or type(encoded) is not str
                        or len(encoded) > ((16 * 1024 * 1024 + 2) // 3) * 4):
                    raise ValueError()
                output = base64.b64decode(encoded, validate=True)
                if not output or len(output) > 16 * 1024 * 1024:
                    raise ValueError()
            except (ValueError, TypeError, KeyError, binascii.Error, UnicodeError, RecursionError):
                raise PapError('FAILED') from None
            output = await self._perform(asyncio.to_thread(_image_png, output), deadline,
                                          cancel_event, cancel_on_error=False)
            self._check(deadline, cancel_event)
            return ImageResult(output, params.seed, 'image/png',
                               {'generateMs': (self.clock() - started) * 1000})
        except asyncio.CancelledError:
            if submitted:
                self._uncertain_submission = True
            raise PapError('UNCERTAIN' if submitted else 'CANCELLED',
                           owners=self.retained_owners) from None
        finally:
            try:
                await self._drain()
            finally:
                self._generation = None

    async def release(self):
        await super().release()
        if self._uncertain_submission:
            # This synchronous cloud API exposes no prompt-specific reconciliation endpoint.
            raise PapError('UNCERTAIN', owners=self.retained_owners)
