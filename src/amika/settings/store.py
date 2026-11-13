"""Atomic, versioned settings persistence with conservative corrupt-file recovery."""

from copy import deepcopy
import json
import uuid

from amika.core.files import atomic_write, read_bounded, writer_lock, StorageError
from .schema import SETTINGS_LIMIT, SettingsError, empty_settings, validate_document


class SettingsStore:
    def __init__(self, paths):
        self.paths = paths
        self.filename = paths.settings_file
        self.recovered = False

    def _read(self):
        try:
            contents = read_bounded(self.filename, SETTINGS_LIMIT)
            if contents is None:
                return empty_settings()
            return validate_document(json.loads(contents.decode("utf8")), persisted=True)
        except StorageError as error:
            if error.code != "TOO_LARGE":
                raise SettingsError("STORAGE") from None
        except (ValueError, UnicodeError, SettingsError):
            pass
        try:
            backup = self.filename.with_name(self.filename.name + ".corrupt-" + uuid.uuid4().hex + ".bak")
            self.filename.rename(backup)
        except OSError:
            raise SettingsError("STORAGE") from None
        self.recovered = True
        return empty_settings()

    def read(self):
        with writer_lock(self.filename):
            return self._read()

    def update(self, expected_version, change):
        if type(expected_version) is not int or not 0 <= expected_version <= 2**53 - 1:
            raise SettingsError()
        with writer_lock(self.filename):
            current = self._read()
            if current["version"] != expected_version:
                raise SettingsError("CONFLICT")
            next_document = change(deepcopy(current))
            if type(next_document) is not dict:
                raise SettingsError()
            next_document["version"] = current["version"] + 1
            checked = validate_document(next_document, persisted=True)
            contents = self.serialize(checked)
            try:
                atomic_write(self.filename, contents)
            except StorageError:
                raise SettingsError("STORAGE") from None
            return deepcopy(checked)

    @staticmethod
    def serialize(document):
        checked = validate_document(document, persisted=True)
        contents = (json.dumps(checked, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf8")
        if len(contents) > SETTINGS_LIMIT:
            raise SettingsError("TOO_LARGE")
        return contents
