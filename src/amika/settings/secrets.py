"""Windows DPAPI CurrentUser secret store; reference-compatible encrypted envelope."""

import base64
from copy import deepcopy
import ctypes
from ctypes import wintypes
import json
import os
import re

from amika.core.files import atomic_write, read_bounded, writer_lock, StorageError
from .schema import (SettingsError, bounded, endpoint, header_name, identifier,
                     object_fields, split_extras, SLOT_NAMES)

SECRET_LIMIT = 256 * 1024


def dpapi(operation: str, contents: bytes) -> bytes:
    if os.name != "nt":
        raise SettingsError("READ_ONLY")
    if operation not in ("protect", "unprotect"):
        raise SettingsError("SECRET_STORAGE")

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    try:
        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        routine = crypt32.CryptProtectData if operation == "protect" else crypt32.CryptUnprotectData
        routine.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
        routine.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree.restype = ctypes.c_void_p
        buffer = (ctypes.c_ubyte * len(contents)).from_buffer_copy(contents)
        source = Blob(len(contents), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        output = Blob()
        # No optional entropy, CurrentUser scope, no interactive prompts.
        succeeded = routine(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output))
        if not succeeded:
            raise SettingsError("SECRET_STORAGE")
        try:
            return ctypes.string_at(output.pbData, output.cbData)
        finally:
            kernel32.LocalFree(output.pbData)
    except SettingsError:
        raise
    except Exception:
        raise SettingsError("SECRET_STORAGE") from None


def _secret_text(value):
    if not isinstance(value, str) or not value or len(value) > 8192 or re.search(r"[\x00-\x1f\x7f]", value):
        raise SettingsError()
    return value


def validate_secret_values(value):
    object_fields(value, ("apiKey", "headers", "bodyExtras", "slotBodyExtras"))
    result = deepcopy(value)
    if "apiKey" in value:
        _secret_text(value["apiKey"])
    if "headers" in value:
        if type(value["headers"]) is not dict or len(value["headers"]) > 32:
            raise SettingsError()
        result["headers"] = {header_name(key): _secret_text(item) for key, item in value["headers"].items()}
    if "bodyExtras" in value:
        split_extras(value["bodyExtras"], allow_secrets=True)
    if "slotBodyExtras" in value:
        object_fields(value["slotBodyExtras"], SLOT_NAMES)
        for extras in value["slotBodyExtras"].values():
            split_extras(extras, allow_secrets=True)
    return bounded(result, SECRET_LIMIT // 2)


def _records(value):
    if type(value) is not dict or len(value) > 33 or len(set(value) - {"pap-cloudflare"}) > 32:
        raise SettingsError()
    for profile_id, record in value.items():
        identifier(profile_id)
        object_fields(record, ("origin", "values"))
        origin = record.get("origin")
        if endpoint(origin, websocket=isinstance(origin, str) and origin.startswith(("ws:", "wss:"))) != origin:
            raise SettingsError()
        validate_secret_values(record.get("values"))
    return bounded(deepcopy(value), SECRET_LIMIT)


class SecretStore:
    backend_name = "windows-dpapi"

    def __init__(self, paths, *, transform=dpapi):
        self.filename = paths.secrets_file
        self._transform = transform
        self._last_write = None

    def _read(self):
        try:
            return self.decode(read_bounded(self.filename, SECRET_LIMIT * 2))
        except Exception:
            raise SettingsError("SECRET_STORAGE") from None

    def decode(self, contents):
        try:
            if contents is None:
                return {}
            envelope = json.loads(contents.decode("utf8"))
            object_fields(envelope, ("format", "backend", "ciphertext"))
            if type(envelope.get("format")) is not int or envelope["format"] != 1 or envelope.get("backend") != self.backend_name:
                raise ValueError()
            ciphertext = base64.b64decode(envelope["ciphertext"], validate=True)
            if not ciphertext or base64.b64encode(ciphertext).decode("ascii") != envelope["ciphertext"]:
                raise ValueError()
            decrypted = self._transform("unprotect", ciphertext)
            if len(decrypted) > SECRET_LIMIT:
                raise ValueError()
            return _records(json.loads(decrypted.decode("utf8")))
        except Exception:
            # Do not reset corrupt ciphertext or echo parse/native error details.
            raise SettingsError("SECRET_STORAGE") from None

    def encode(self, records):
        checked = _records(records)
        try:
            payload = json.dumps(checked, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")
            ciphertext = self._transform("protect", payload)
            envelope = {"format": 1, "backend": self.backend_name, "ciphertext": base64.b64encode(ciphertext).decode("ascii")}
            contents = (json.dumps(envelope) + "\n").encode("utf8")
            if len(contents) > SECRET_LIMIT * 2:
                raise ValueError()
            return contents
        except Exception:
            raise SettingsError("SECRET_STORAGE") from None

    def _write(self, records):
        contents = self.encode(records)
        try:
            atomic_write(self.filename, contents)
        except StorageError:
            raise SettingsError("SECRET_STORAGE") from None
        self._last_write = contents

    def get(self, profile_id, origin):
        records = self._read()
        record = records.get(profile_id)
        return deepcopy(record["values"]) if record and record["origin"] == origin else None

    def has(self, profile_id, origin=None):
        record = self._read().get(profile_id)
        return bool(record and (origin is None or record["origin"] == origin))

    def contains_secret(self, text):
        def strings(value):
            if isinstance(value, str):
                return [value]
            if isinstance(value, dict):
                return [item for child in value.values() for item in strings(child)]
            return []

        return isinstance(text, str) and any(secret and secret in text for record in self._read().values() for secret in strings(record["values"]))

    def set(self, profile_id, origin, values):
        identifier(profile_id)
        checked = validate_secret_values(values)
        _records({profile_id: {"origin": origin, "values": checked}})
        with writer_lock(self.filename):
            records = self._read()
            records[profile_id] = {"origin": origin, "values": checked}
            self._write(records)

    def delete(self, profile_id):
        identifier(profile_id)
        with writer_lock(self.filename):
            records = self._read()
            if profile_id in records:
                del records[profile_id]
                self._write(records)

    def snapshot(self):
        records = self._read()

        def resolve(profile_id, origin):
            record = records.get(profile_id)
            return deepcopy(record["values"]) if record and record["origin"] == origin else None

        return resolve

    def checkpoint(self):
        """Rollback only our bytes; never overwrite a different writer's commit."""
        before = read_bounded(self.filename, SECRET_LIMIT * 2)

        def restore():
            with writer_lock(self.filename):
                now = read_bounded(self.filename, SECRET_LIMIT * 2)
                if now == before:
                    return
                if now != self._last_write:
                    raise SettingsError("CONFLICT")
                try:
                    if before is None:
                        self.filename.unlink(missing_ok=True)
                    else:
                        atomic_write(self.filename, before)
                    self._last_write = before
                except (OSError, StorageError):
                    raise SettingsError("SECRET_STORAGE") from None

        return restore
