"""Validated native settings operations, without automatic legacy-data import."""

from copy import deepcopy
import json

from amika.core.files import StorageError, read_bounded
from .schema import (SETTINGS_LIMIT, SettingsError, empty_settings, endpoint, identifier,
                     SLOT_NAMES, FOLLOW_LLM_SLOTS, validate_document, validate_profile, validate_slot)
from .store import SettingsStore
from .secrets import SECRET_LIMIT, SecretStore, validate_secret_values
from .transaction import RecoveryRequired, SettingsTransaction


def secret_strings(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for child in value.values() for text in secret_strings(child)]
    return []


def resolve_slot(document, name):
    if name not in SLOT_NAMES:
        raise SettingsError()
    slot = document.get("slots", {}).get(name)
    if name in FOLLOW_LLM_SLOTS and (name not in document.get("slots", {}) or slot and slot.get("followLlm")):
        slot = document.get("slots", {}).get("llm")
    return deepcopy(slot)


class CredentialResolver:
    """Captured credentials stay bound to their configured origin during reload."""

    def __init__(self, secret_store, *, environment=None):
        self._saved = secret_store.snapshot()
        self._environment = dict(environment or {})

    @classmethod
    def from_records(cls, records, *, environment=None):
        """Capture admitted candidate credentials without consulting storage later."""
        captured = deepcopy(records)
        result = cls.__new__(cls)
        def resolve(profile_id, origin):
            record = captured.get(profile_id)
            return deepcopy(record['values']) if record and record['origin'] == origin else None
        result._saved = resolve
        result._environment = dict(environment or {})
        return result

    def profile_secrets(self, profile_id, profile, slot=None):
        origin = endpoint(profile.get("baseUrl"), websocket=profile.get("adapter") == "fishAudio")
        result = self._saved(profile_id, origin) or {}
        env_name = profile.get("apiKeyEnv")
        if env_name and self._environment.get(env_name):
            result["apiKey"] = self._environment[env_name]
        allowed_headers = set(profile.get("headerNames", []))
        result["headers"] = {key: value for key, value in result.get("headers", {}).items() if key in allowed_headers}
        result["slotBodyExtras"] = result.get("slotBodyExtras", {}).get(slot, {})
        return result


class SettingsService:
    def __init__(self, paths, *, secret_store=None, crash_hook=None):
        self.paths = paths
        self.store = SettingsStore(paths)
        self.secrets = secret_store or SecretStore(paths)
        self.transaction = SettingsTransaction(paths, crash_hook=crash_hook, secret_decoder=self.secrets.decode)

    def read(self):
        self.transaction.recover()
        document = self.store.read()
        # Manually edited public documents must not expose a known saved key in
        # an otherwise innocent-looking model, URL, header name or UI field.
        self._public(document)
        return document

    def recover_transaction(self, *, explicit=False):
        return self.transaction.recover(explicit=explicit)

    def export(self):
        document = self.read()
        document.pop("version")
        self._public(document)
        return validate_document(document)

    def _public(self, value, extra_secrets=None, *, known_records=None):
        def strings(item):
            if isinstance(item, str):
                return [item]
            if isinstance(item, dict):
                return [text for key, child in item.items() for text in [key, *strings(child)]]
            if isinstance(item, list):
                return [text for child in item for text in strings(child)]
            return []

        known_records = self.secrets._read() if known_records is None else known_records
        extra = secret_strings(extra_secrets or {}) + secret_strings({key: item["values"] for key, item in known_records.items()})
        for candidate in strings(value):
            if any(secret and secret in candidate for secret in extra):
                raise SettingsError()

    def _commit(self, expected_version, mutation):
        if type(expected_version) is not int or expected_version < 0:
            raise SettingsError()
        with self.transaction.locks():
            self.transaction.recover_locked()
            current = self.store._read()
            if current["version"] != expected_version:
                raise SettingsError("CONFLICT")
            before_records = self.secrets._read()
            document, records = mutation(deepcopy(current), deepcopy(before_records))
            document["version"] = current["version"] + 1
            self._public(document, {key: item["values"] for key, item in records.items()}, known_records=before_records)
            settings_contents = self.store.serialize(document)
            if records == before_records:
                self.transaction.commit_settings_locked(settings_contents)
            else:
                self.transaction.commit_locked(settings_contents, self.secrets.encode(records))
            return deepcopy(document)

    def set_engine_storage_dir(self, path, expected_version):
        """Update only the engine location after an explicit user choice."""
        from amika.setup.engine_storage import validate_engine_storage_path

        try:
            selected = validate_engine_storage_path(path) if path is not None else self.paths.root
        except ValueError:
            raise SettingsError() from None

        def change(document, records):
            folder = None if selected == self.paths.root else str(selected)
            document.setdefault('engines', {})['storageDir'] = folder
            return document, records

        return self._commit(expected_version, change)

    def set_language(self, language, expected_version):
        if language not in ("id", "en"):
            raise SettingsError()

        def change(document, records):
            document.setdefault("ui", {})["language"] = language
            return document, records

        return self._commit(expected_version, change)

    def _prepare_profile(self, profile_id, profile, secrets):
        identifier(profile_id)
        checked, extras = validate_profile(profile, allow_secrets=True)
        if "id" in checked and checked["id"] != profile_id:
            raise SettingsError()
        supplied = validate_secret_values(secrets) if secrets is not None else None
        if supplied is not None and not any(secret_strings(supplied)):
            raise SettingsError()
        if extras:
            supplied = deepcopy(supplied or {})
            supplied["bodyExtras"] = {**supplied.get("bodyExtras", {}), **extras}
        origin = endpoint(checked["baseUrl"], websocket=checked["adapter"] == "fishAudio")
        self._public(checked, supplied)
        return checked, supplied, origin

    @staticmethod
    def _apply_profile(document, records, profile_id, checked, supplied, origin, delete_old_secrets):
        old = document["profiles"].get(profile_id)
        old_origin = endpoint(old["baseUrl"], websocket=old["adapter"] == "fishAudio") if old else None
        origin_changed = old_origin is not None and old_origin != origin
        old_record = records.get(profile_id)
        if origin_changed and old_record and supplied is None and not delete_old_secrets:
            raise SettingsError("ORIGIN_CHANGE")
        if origin_changed and delete_old_secrets:
            records.pop(profile_id, None)
        if supplied is not None:
            existing = old_record["values"] if old_record and old_record["origin"] == origin else {}
            records[profile_id] = {"origin": origin, "values": {**existing, **supplied}}
        document["profiles"][profile_id] = checked
        return document, records

    def save_profile(self, profile_id, profile, expected_version, *, secrets=None, delete_old_secrets=False):
        checked, supplied, origin = self._prepare_profile(profile_id, profile, secrets)

        def change(document, records):
            return self._apply_profile(document, records, profile_id, checked, supplied, origin, delete_old_secrets)

        return self._commit(expected_version, change)

    def save_chat(self, profile_id, profile, slot, expected_version, *, secrets=None, delete_old_secrets=False):
        """Validate and atomically commit the required chat profile, slot and key."""
        checked_slot, _ = validate_slot(slot)
        if not checked_slot or checked_slot.get("profile") != profile_id:
            raise SettingsError()
        checked, supplied, origin = self._prepare_profile(profile_id, profile, secrets)

        def change(document, records):
            document, records = self._apply_profile(document, records, profile_id, checked, supplied, origin, delete_old_secrets)
            document["slots"]["llm"] = checked_slot
            return document, records

        return self._commit(expected_version, change)

    def save_slot(self, name, slot, expected_version):
        if name not in SLOT_NAMES:
            raise SettingsError()
        checked, _ = validate_slot(slot)
        self._public(checked)
        if checked and checked.get("followLlm") and name not in FOLLOW_LLM_SLOTS:
            raise SettingsError()

        def change(document, records):
            if checked and "profile" in checked and not document["profiles"].get(checked["profile"]):
                raise SettingsError("NOT_FOUND")
            document["slots"][name] = checked
            return document, records

        return self._commit(expected_version, change)

    def save_form(self, step, values, expected_version):
        """Commit one validated form and origin-bound keys as a single version."""
        from .forms import apply_form, validate_form
        checked = validate_form(step, values)
        return self._commit(expected_version,
                            lambda document, records: apply_form(step, checked, document, records))

    def complete_start(self, expected_version, expected_avatar):
        """Record activation only while its saved settings and avatar remain current."""
        from amika.avatar.selection_store import AvatarSelectionConflict, update_setup_progress

        with self.transaction.locks():
            self.transaction.recover_locked()
            if self.store._read()['version'] != expected_version:
                raise SettingsError('CONFLICT')
            try:
                return update_setup_progress(self.paths.root, complete='start',
                                             expected_avatar=expected_avatar)
            except AvatarSelectionConflict:
                raise SettingsError('CONFLICT') from None

    def preview_form(self, step, values, expected_version=None):
        """Read-only candidate admission for an explicit provider test."""
        from .forms import apply_form, validate_form
        checked = validate_form(step, values)
        if expected_version is not None and (type(expected_version) is not int or expected_version < 0):
            raise SettingsError()
        try:
            # Writer journals bracket both published images. A preview never
            # performs recovery, acquires file locks or quarantines corruption.
            if read_bounded(self.transaction.journal, 3 * 1024 * 1024) is not None:
                raise RecoveryRequired()
            settings_bytes = read_bounded(self.paths.settings_file, SETTINGS_LIMIT)
            secret_bytes = read_bounded(self.paths.secrets_file, SECRET_LIMIT * 2)
            if read_bounded(self.transaction.journal, 3 * 1024 * 1024) is not None:
                raise RecoveryRequired()
            document = (empty_settings() if settings_bytes is None else
                        validate_document(json.loads(settings_bytes.decode('utf8')), persisted=True))
            records = self.secrets.decode(secret_bytes)
            if (read_bounded(self.paths.settings_file, SETTINGS_LIMIT) != settings_bytes
                    or read_bounded(self.paths.secrets_file, SECRET_LIMIT * 2) != secret_bytes):
                raise SettingsError('CONFLICT')
            if read_bounded(self.transaction.journal, 3 * 1024 * 1024) is not None:
                raise RecoveryRequired()
        except StorageError:
            raise SettingsError('STORAGE') from None
        except (ValueError, UnicodeError, RecursionError):
            raise SettingsError() from None
        if expected_version is not None and expected_version != document['version']:
            raise SettingsError('CONFLICT')
        before = deepcopy(records)
        candidate, records = apply_form(step, checked, document, records)
        self._public(candidate, {key: item['values'] for key, item in records.items()}, known_records=before)
        return deepcopy(candidate), CredentialResolver.from_records(records)

    def credential_resolver(self, *, environment=None):
        self.transaction.recover()
        return CredentialResolver(self.secrets, environment=environment)
