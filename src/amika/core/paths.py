"""Explicit per-user paths and containment checks."""

from dataclasses import dataclass
import os
from pathlib import Path


PROTOTYPE_DATA_DIRECTORY = "AmikaPythonPrototype"


@dataclass(frozen=True)
class AppPaths:
    root: Path

    def __post_init__(self):
        object.__setattr__(self, "root", Path(self.root).resolve())

    @classmethod
    def for_current_user(cls, *, prototype=False):
        base = os.environ.get("LOCALAPPDATA")
        if not base:
            raise RuntimeError("Windows application-data location is unavailable.")
        return cls(Path(base) / (PROTOTYPE_DATA_DIRECTORY if prototype else "Amika"))

    def ensure(self):
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("models", "memory", "cache", "outputs", "logs", "engines"):
            self.child(name).mkdir(exist_ok=True)
        return self

    def child(self, relative: str) -> Path:
        candidate = (self.root / relative).resolve()
        if candidate == self.root or not candidate.is_relative_to(self.root):
            raise ValueError("Application path must stay inside the data directory.")
        return candidate

    @property
    def settings_file(self):
        return self.child("settings.json")

    @property
    def secrets_file(self):
        return self.child("secrets.dat")

    @property
    def avatar_placement_file(self):
        # The renderer pins the data root as cache ancestry. Atomic replacement
        # on Windows needs an unpinned immediate parent directory.
        return self.child("desktop/avatar-placement.json")
