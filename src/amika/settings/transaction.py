"""Write-ahead journal for one settings document and its DPAPI ciphertext.

Journal contents never include plaintext credential records. Recovery rolls back
an uncommitted transaction only when each file still matches a recorded image.
"""

import base64
from contextlib import ExitStack
import json

from amika.core.files import atomic_write, read_bounded, recover_writer_lock, writer_lock
from .schema import SETTINGS_LIMIT, SettingsError, validate_document
from .secrets import SECRET_LIMIT

JOURNAL_LIMIT = 3 * 1024 * 1024


class RecoveryRequired(SettingsError):
    def __init__(self):
        super().__init__("RECOVERY_REQUIRED")
        self.args = ("Settings transaction needs explicit local recovery. Preserve its journal and stop all writers.",)


class SettingsTransaction:
    def __init__(self, paths, *, crash_hook=None, secret_decoder=None):
        self.paths = paths
        self.journal = paths.child("settings-transaction.json")
        self.service_lock = paths.child("settings-service")
        self.files = {"settings.json": (paths.settings_file, SETTINGS_LIMIT),
                      "secrets.dat": (paths.secrets_file, SECRET_LIMIT * 2)}
        self.crash_hook = crash_hook or (lambda phase: None)
        self.secret_decoder = secret_decoder

    def locks(self, *, recover_dead=False):
        if recover_dead:
            recover_writer_lock(self.service_lock)
        stack = ExitStack()
        try:
            stack.enter_context(writer_lock(self.service_lock))
            for path, _ in self.files.values():
                if recover_dead:
                    recover_writer_lock(path)
                stack.enter_context(writer_lock(path))
        except BaseException:
            stack.close()
            raise
        return stack

    @staticmethod
    def _encode(contents):
        return None if contents is None else base64.b64encode(contents).decode("ascii")

    @staticmethod
    def _decode(value, limit):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError()
        result = base64.b64decode(value, validate=True)
        if len(result) > limit or base64.b64encode(result).decode("ascii") != value:
            raise ValueError()
        return result

    def _read(self):
        raw = read_bounded(self.journal, JOURNAL_LIMIT)
        if raw is None:
            return None
        try:
            value = json.loads(raw)
            if type(value) is not dict or set(value) != {"format", "state", "files"} or type(value["format"]) is not int or value["format"] != 1 or value["state"] not in ("prepared", "committed") or type(value["files"]) is not dict or set(value["files"]) != set(self.files):
                raise ValueError()
            records = {}
            for name, (_, limit) in self.files.items():
                record = value["files"][name]
                if type(record) is not dict or set(record) != {"before", "after"}:
                    raise ValueError()
                records[name] = {key: self._decode(record[key], limit) for key in ("before", "after")}
                for image in records[name].values():
                    if image is None:
                        continue
                    if name == "settings.json":
                        validate_document(json.loads(image), persisted=True)
                    elif self.secret_decoder:
                        self.secret_decoder(image)
                    else:
                        raise ValueError("Encrypted journal validation is unavailable.")
            return value["state"], records
        except Exception:
            raise RecoveryRequired() from None

    def recover_locked(self):
        """Caller owns service/settings/secret locks. Never recover uncertain bytes."""
        try:
            loaded = self._read()
            if loaded is None:
                return False
            state, records = loaded
            current = {name: read_bounded(path, limit) for name, (path, limit) in self.files.items()}
            for name, record in records.items():
                acceptable = (record["after"],) if state == "committed" else (record["before"], record["after"])
                if current[name] not in acceptable:
                    raise RecoveryRequired()
            if state == "prepared":
                for name, record in records.items():
                    if current[name] != record["before"]:
                        path, _ = self.files[name]
                        if record["before"] is None:
                            path.unlink(missing_ok=True)
                        else:
                            atomic_write(path, record["before"])
            self.journal.unlink()
            return True
        except RecoveryRequired:
            raise
        except Exception:
            raise RecoveryRequired() from None

    def recover(self, *, explicit=False):
        if not self.journal.exists() and not explicit:
            return False
        had_locks = any(path.with_name(path.name + ".lock").exists()
                        for path in (self.service_lock, *(path for path, _ in self.files.values())))
        with self.locks(recover_dead=explicit):
            return self.recover_locked() or (explicit and had_locks)

    def commit_locked(self, settings_contents, secret_contents):
        """Publish both images; committed marker is written before deleting journal."""
        images = {"settings.json": settings_contents, "secrets.dat": secret_contents}
        records = {name: {"before": self._encode(read_bounded(path, limit)), "after": self._encode(images[name])}
                   for name, (path, limit) in self.files.items()}
        journal = {"format": 1, "state": "prepared", "files": records}
        try:
            atomic_write(self.journal, json.dumps(journal).encode("ascii"))
            self.crash_hook("prepared")
            # Protect credentials first; the public settings origin never points
            # at new credentials until their encrypted file is durable.
            for name in ("secrets.dat", "settings.json"):
                path, _ = self.files[name]
                contents = images[name]
                if contents is None:
                    path.unlink(missing_ok=True)
                else:
                    atomic_write(path, contents)
                self.crash_hook(name)
            journal["state"] = "committed"
            atomic_write(self.journal, json.dumps(journal).encode("ascii"))
            self.crash_hook("committed")
            self.journal.unlink()
            self.crash_hook("cleaned")
        except Exception:
            self.recover_locked()
            raise
