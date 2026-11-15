"""Immutable commands and safe public data for the native image pipeline."""

from dataclasses import dataclass, field
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType
import math
import re

from amika.core.messages import freeze


class PapError(RuntimeError):
    def __init__(self, code='FAILED', *, owners=()):
        messages = {
            'BAD_REQUEST': 'The photo request or configuration is invalid.',
            'BUSY': 'The photo queue is full. Wait and retry.',
            'COOLDOWN': 'Wait before taking another photo.',
            'DAILY_LIMIT': 'The daily photo limit has been reached.',
            'UNAVAILABLE': 'The selected image provider is unavailable.',
            'AUTH': 'Image provider authentication failed.',
            'RATE_LIMIT': 'The image provider is rate limited.',
            'MAPPING': 'The selected image workflow is invalid.',
            'TIMEOUT': 'The photo operation timed out.',
            'CANCELLED': 'The photo was cancelled.',
            'UNCERTAIN': 'The submitted photo needs reconciliation before retrying.',
            'CLEANUP': 'Photo cleanup is incomplete. Stop and retry cleanup.',
            'STORAGE': 'Photo storage is unavailable. Existing data was preserved.',
            'BLOCKED': 'The photo request is outside the selected content policy.',
            'FAILED': 'The photo could not be completed.',
        }
        self.code = code if code in messages else 'FAILED'
        self.owners = tuple(owners)
        super().__init__(messages[self.code])


@dataclass(frozen=True)
class GenerationParams:
    positive_prompt: str
    negative_prompt: str = ''
    reference_image: Path | None = None
    resolution: int = 768
    steps: int = 12
    cfg: float = 3.0
    seed: int = 0
    provider_overrides: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        if (not isinstance(self.positive_prompt, str) or not self.positive_prompt.strip()
                or len(self.positive_prompt) > 12000 or '\0' in self.positive_prompt
                or not isinstance(self.negative_prompt, str)
                or len(self.negative_prompt) > 12000 or '\0' in self.negative_prompt
                or type(self.resolution) is not int or self.resolution < 32
                or self.resolution > 4096 or self.resolution % 32
                or type(self.steps) is not int or not 1 <= self.steps <= 200
                or type(self.cfg) not in (float, int) or not math.isfinite(self.cfg)
                or not 0 < self.cfg <= 100 or type(self.seed) is not int
                or not 0 <= self.seed <= 2**63 - 1):
            raise PapError('BAD_REQUEST')
        if self.reference_image is not None:
            object.__setattr__(self, 'reference_image', Path(self.reference_image))
        overrides = {}
        if not isinstance(self.provider_overrides, Mapping):
            raise PapError('BAD_REQUEST')
        for name, values in self.provider_overrides.items():
            if name not in ('comfyui', 'comfyui-managed', 'sdcpp') or not isinstance(values, Mapping):
                raise PapError('BAD_REQUEST')
            if set(values) - {'resolution', 'steps', 'cfg'}:
                raise PapError('BAD_REQUEST')
            GenerationParams(self.positive_prompt, self.negative_prompt, self.reference_image,
                             values.get('resolution', self.resolution),
                             values.get('steps', self.steps), values.get('cfg', self.cfg), self.seed)
            overrides[name] = MappingProxyType(dict(values))
        object.__setattr__(self, 'provider_overrides', MappingProxyType(overrides))


@dataclass(frozen=True)
class ScenePlan:
    params: GenerationParams
    caption: str = ''
    emotion: str = 'netral'
    slots: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        if (not isinstance(self.params, GenerationParams) or not isinstance(self.caption, str)
                or '\0' in self.caption or not isinstance(self.emotion, str)
                or not 1 <= len(self.emotion) <= 48 or not isinstance(self.slots, Mapping)):
            raise PapError('BAD_REQUEST')
        object.__setattr__(self, 'caption', self.caption[:250])
        object.__setattr__(self, 'slots', freeze(dict(self.slots)))


@dataclass(frozen=True)
class ImageResult:
    data: bytes = field(repr=False)
    seed: int | None = None
    mime: str = 'image/png'
    timings: dict = field(default_factory=dict)

    def __post_init__(self):
        if (not isinstance(self.data, bytes) or not self.data or len(self.data) > 32 * 1024 * 1024
                or self.mime not in ('image/png', 'image/jpeg', 'image/webp')
                or self.seed is not None and (type(self.seed) is not int or not 0 <= self.seed < 2**64)):
            raise PapError('BAD_REQUEST')
        values = {key: float(value) for key, value in dict(self.timings).items()
                  if key in ('coldStartMs', 'generateMs') and type(value) in (int, float)
                  and math.isfinite(value) and value >= 0}
        object.__setattr__(self, 'timings', MappingProxyType(values))


@dataclass(frozen=True)
class ImageOutput:
    token: str
    width: int
    height: int
    seed: int | None = None

    def __post_init__(self):
        if (not isinstance(self.token, str)
                or not re.fullmatch(r'[a-f0-9]{32}\.(png|jpg|webp)', self.token)
                or type(self.width) is not int or type(self.height) is not int
                or not 1 <= self.width <= 4096 or not 1 <= self.height <= 4096
                or self.width * self.height > 16 * 1024 * 1024
                or self.seed is not None and (type(self.seed) is not int or not 0 <= self.seed < 2**64)):
            raise PapError('BAD_REQUEST')

    def public(self):
        return {'token': self.token, 'width': self.width, 'height': self.height, 'seed': self.seed}
