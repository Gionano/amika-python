"""Local simplex-noise posture and occasional smoothed gaze.

The 2D simplex implementation follows the standard simplex-noise algorithm
with its permutation/gradient convention for deterministic compatibility.

Copyright (c) 2018, 2024 Jonas Wagner

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""

from collections.abc import Mapping
import math
import random
from types import MappingProxyType


class TrackingError(ValueError):
    """A tracking input cannot produce a safe finite pose."""


_GRADIENTS = ((1, 1), (-1, 1), (1, -1), (-1, -1), (1, 0), (-1, 0),
              (1, 0), (-1, 0), (0, 1), (0, -1), (0, 1), (0, -1))
_SKEW = .5 * (math.sqrt(3) - 1)
_UNSKEW = (3 - math.sqrt(3)) / 6
_OPTIONS = MappingProxyType({
    "eyeGazeRangeX": (.25, .4), "eyeGazeRangeY": (.15, .3),
    "eyeSaccadeMin": (2, 10), "eyeSaccadeMax": (5, 20), "eyeLerpSpeed": (5, 20),
    "headNoiseSpeedX": (.15, 1), "headNoiseSpeedY": (.12, 1), "headNoiseSpeedZ": (.1, 1),
    "browNoiseSpeed": (.08, 1), "browNoiseAmp": (.06, .15),
    "headRangeX": (3, 6), "headRangeY": (2, 6), "headRangeZ": (2, 6),
})
TRACKING_DEFAULTS = MappingProxyType({key: pair[0] for key, pair in _OPTIONS.items()})


def _number(value, label, *, maximum=1e9):
    if type(value) not in (int, float):
        raise TrackingError(f"{label} requires a finite number.")
    try:
        result = float(value)
    except OverflowError:
        raise TrackingError(f"{label} exceeds its numeric limit.") from None
    if not math.isfinite(result) or abs(result) > maximum:
        raise TrackingError(f"{label} exceeds its numeric limit.")
    return result


def _random(source):
    value = _number(source(), "Tracking random value", maximum=1)
    if not 0 <= value < 1:
        raise TrackingError("Tracking random values must be in [0, 1).")
    return value


def _options(values):
    if values is None:
        values = {}
    if not isinstance(values, Mapping) or any(key not in _OPTIONS for key in values):
        raise TrackingError("Tracking options contain an unknown field.")
    result = {}
    for key, (default, maximum) in _OPTIONS.items():
        result[key] = max(0, min(maximum, _number(values.get(key, default), "Tracking option")))
    return MappingProxyType(result)


class SimplexNoise2D:
    """A bounded 2D simplex field with injectable permutation randomness."""

    def __init__(self, random_source=None):
        source = random.random if random_source is None else random_source
        if not callable(source):
            raise TrackingError("Simplex randomness requires a callable.")
        permutation = list(range(256))
        for index in range(255):
            target = index + math.floor(_random(source) * (256 - index))
            permutation[index], permutation[target] = permutation[target], permutation[index]
        self.permutation = tuple(permutation + permutation)
        self._gradients = tuple(_GRADIENTS[item % 12] for item in self.permutation)

    def __call__(self, x, y):
        x, y = _number(x, "Simplex X"), _number(y, "Simplex Y")
        skew = (x + y) * _SKEW
        column, row = math.floor(x + skew), math.floor(y + skew)
        unskew = (column + row) * _UNSKEW
        x0, y0 = x - (column - unskew), y - (row - unskew)
        first_x, first_y = (1, 0) if x0 > y0 else (0, 1)
        x1, y1 = x0 - first_x + _UNSKEW, y0 - first_y + _UNSKEW
        x2, y2 = x0 - 1 + 2 * _UNSKEW, y0 - 1 + 2 * _UNSKEW
        column, row = column & 255, row & 255
        contribution = 0.
        for offset_x, offset_y, local_x, local_y in (
                (0, 0, x0, y0), (first_x, first_y, x1, y1), (1, 1, x2, y2)):
            attenuation = .5 - local_x * local_x - local_y * local_y
            if attenuation >= 0:
                gradient_x, gradient_y = self._gradients[
                    column + offset_x + self.permutation[row + offset_y]]
                attenuation *= attenuation
                contribution += attenuation * attenuation * (
                    gradient_x * local_x + gradient_y * local_y)
        return 70 * contribution


class SyntheticTracker:
    """Compute posture locally without camera frames or AI requests.

    A supplied ``noise`` callable bypasses permutation generation so deterministic
    gaze fixtures consume only the authored gaze draws. ``reset`` resets posture
    and gaze clocks while preserving the chosen noise field and random source.
    """

    def __init__(self, *, random_source=None, noise=None, options=None):
        self.random_source = random.random if random_source is None else random_source
        if not callable(self.random_source):
            raise TrackingError("Tracking randomness requires a callable.")
        if noise is not None and not callable(noise):
            raise TrackingError("Tracking noise requires a callable.")
        self.noise = SimplexNoise2D(self.random_source) if noise is None else noise
        self.options = _options(options)
        self.reset()

    def reset(self):
        self.time = self.eye_x = self.eye_y = self.target_x = self.target_y = 0.
        self.next_glance = 2.
        self.last_outputs = {}

    def sample(self, delta_seconds, speaking=False, *, options=None):
        delta = _number(delta_seconds, "Tracking delta")
        if not 0 <= delta <= .25 or type(speaking) is not bool:
            raise TrackingError("Tracking requires a bounded delta and Boolean speaking flag.")
        tuning = self.options if options is None else _options(options)
        if self.time + delta > 1e9:
            raise TrackingError("Tracking clock exceeds its numeric limit.")
        time, next_glance = self.time + delta, self.next_glance - delta
        target_x, target_y = self.target_x, self.target_y
        if next_glance <= 0:
            glance = _random(self.random_source) < .3
            target_x = (_random(self.random_source) * 2 - 1) * tuning["eyeGazeRangeX"] if glance else 0
            target_y = (_random(self.random_source) * 2 - 1) * tuning["eyeGazeRangeY"] if glance else 0
            minimum = tuning["eyeSaccadeMin"]
            maximum = max(minimum, tuning["eyeSaccadeMax"])
            next_glance = minimum + _random(self.random_source) * (maximum - minimum)
        alpha = 1 - math.exp(-tuning["eyeLerpSpeed"] * delta)
        eye_x = self.eye_x + (target_x - self.eye_x) * alpha
        eye_y = self.eye_y + (target_y - self.eye_y) * alpha
        weight = .3 if speaking else 1
        x = _number(self.noise(time * tuning["headNoiseSpeedX"], 0), "Tracking noise", maximum=1.000001)
        y = _number(self.noise(time * tuning["headNoiseSpeedY"], 100), "Tracking noise", maximum=1.000001)
        z = _number(self.noise(time * tuning["headNoiseSpeedZ"], 200), "Tracking noise", maximum=1.000001)
        brow = _number(self.noise(time * tuning["browNoiseSpeed"], 300), "Tracking noise", maximum=1.000001)
        brow *= tuning["browNoiseAmp"] * weight
        result = {"headX": x * tuning["headRangeX"] * weight,
                  "headY": y * tuning["headRangeY"] * weight,
                  "headZ": (x * .6 + z * .4) * tuning["headRangeZ"] * weight,
                  "eyeX": eye_x * weight, "eyeY": eye_y * weight, "browL": brow, "browR": brow}
        self.time, self.next_glance = time, next_glance
        self.eye_x, self.eye_y = eye_x, eye_y
        self.target_x, self.target_y = target_x, target_y
        self.last_outputs = result
        return dict(result)
