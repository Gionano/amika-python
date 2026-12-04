import json
import os

import pytest

from amika.core import AppPaths
from amika.settings import SecretStore, SettingsService, SettingsStore, SettingsError, resolve_slot
from amika.settings.schema import empty_settings, endpoint, validate_document, validate_profile, validate_slot
from amika.settings.secrets import dpapi
from amika.settings.transaction import RecoveryRequired


def fake_transform(operation, value):
    # Deterministic reversible fake; actual DPAPI has a separate Windows test.
    return bytes(byte ^ 0xAA for byte in value)


@pytest.fixture
def settings(tmp_path):
    paths = AppPaths(tmp_path / "state").ensure()
    return SettingsService(paths, secret_store=SecretStore(paths, transform=fake_transform))


def profile(url="https://example.invalid/v1"):
    return {"adapter": "openaiCompatible", "baseUrl": url, "capabilities": {"llm": True}}


def test_version1_schema_roundtrip_and_conflict(settings):
    assert settings.read() == empty_settings()
    first = settings.save_profile("chat", profile(), 0)
    assert first["version"] == 1
    second = settings.save_slot("llm", {"profile": "chat", "model": "fixture"}, 1)
    assert second["version"] == 2
    assert SettingsStore(settings.paths).read() == second
    with pytest.raises(SettingsError) as caught:
        settings.set_language("en", 1)
    assert caught.value.code == "CONFLICT"
    assert settings.read() == second


def test_invalid_mutation_is_atomic(settings):
    settings.set_language("en", 0)
    contents = settings.paths.settings_file.read_bytes()

    def invalid_change(document):
        document["ui"]["language"] = "xx"
        return document

    with pytest.raises(SettingsError):
        settings.store.update(1, invalid_change)
    assert settings.paths.settings_file.read_bytes() == contents
    assert list(settings.paths.root.glob("*.lock")) == []


def test_corrupt_settings_preserved_without_echoing_contents(settings):
    corrupt = b'{"apiKey":"fake-private-fixture", broken'
    settings.paths.settings_file.write_bytes(corrupt)
    assert settings.read() == empty_settings()
    assert settings.store.recovered
    backups = list(settings.paths.root.glob("settings.json.corrupt-*.bak"))
    assert len(backups) == 1
    assert backups[0].read_bytes() == corrupt
    assert not settings.paths.settings_file.exists()


def test_credentials_do_not_appear_in_public_settings_or_export(settings):
    key = "fixture-sensitive-key"
    settings.save_profile("chat", profile(), 0, secrets={"apiKey": key})
    public = settings.export()
    assert public["schemaVersion"] == 1
    assert "version" not in public
    assert key not in json.dumps(public)
    assert key.encode() not in settings.paths.settings_file.read_bytes()
    assert key.encode() not in settings.paths.secrets_file.read_bytes()
    assert settings.secrets.get("chat", "https://example.invalid") == {"apiKey": key}
    assert settings.secrets.get("chat", "https://other.invalid") is None
    envelope = json.loads(settings.paths.secrets_file.read_text())
    assert set(envelope) == {"format", "backend", "ciphertext"}
    assert envelope["format"] == 1 and envelope["backend"] == "windows-dpapi"


def test_origin_change_requires_replacement_or_explicit_secret_deletion(settings):
    settings.save_profile("chat", profile(), 0, secrets={"apiKey": "old-fixture"})
    with pytest.raises(SettingsError) as caught:
        settings.save_profile("chat", profile("https://other.invalid/v1"), 1)
    assert caught.value.code == "ORIGIN_CHANGE"
    assert settings.read()["version"] == 1
    settings.save_profile("chat", profile("https://other.invalid/v1"), 1, delete_old_secrets=True)
    assert settings.secrets.get("chat", "https://example.invalid") is None
    assert settings.secrets.get("chat", "https://other.invalid") is None


def test_credential_snapshot_cannot_change_mid_request(settings):
    settings.save_profile("chat", profile(), 0, secrets={"apiKey": "original-fixture"})
    captured = settings.credential_resolver()
    settings.save_profile("chat", profile(), 1, secrets={"apiKey": "replacement-fixture"})
    assert captured.profile_secrets("chat", profile())["apiKey"] == "original-fixture"
    assert settings.credential_resolver().profile_secrets("chat", profile())["apiKey"] == "replacement-fixture"


def test_failed_settings_write_rolls_back_own_credentials(settings, monkeypatch):
    settings.save_profile("chat", profile(), 0, secrets={"apiKey": "old-fixture"})
    before = settings.paths.secrets_file.read_bytes()

    def failure(stage):
        if stage == "secrets.dat":
            raise SettingsError("STORAGE")

    monkeypatch.setattr(settings.transaction, "crash_hook", failure)
    with pytest.raises(SettingsError) as caught:
        settings.save_profile("chat", profile(), 1, secrets={"apiKey": "new-fixture"})
    assert caught.value.code == "STORAGE"
    assert settings.paths.secrets_file.read_bytes() == before
    assert settings.secrets.get("chat", "https://example.invalid")["apiKey"] == "old-fixture"


def test_chat_profile_slot_and_credentials_commit_as_one_version(settings):
    saved = settings.save_chat("chat", profile(), {"profile": "chat", "model": "fixture-chat"}, 0, secrets={"apiKey": "fixture-key"})
    assert saved["version"] == 1
    assert saved["slots"]["llm"]["model"] == "fixture-chat"
    assert saved["profiles"]["chat"] == profile()
    assert settings.secrets.get("chat", "https://example.invalid")["apiKey"] == "fixture-key"
    assert not settings.transaction.journal.exists()


def test_invalid_chat_slot_cannot_partially_save_profile_or_key(settings):
    with pytest.raises(SettingsError):
        settings.save_chat("chat", profile(), {"profile": "chat", "model": "REPLACE_WITH_MODEL"}, 0, secrets={"apiKey": "fixture-key"})
    assert settings.read() == empty_settings()
    assert not settings.paths.secrets_file.exists()
    assert not settings.transaction.journal.exists()


def test_corrupt_journal_preserves_all_files_for_explicit_recovery(settings):
    settings.save_profile("chat", profile(), 0, secrets={"apiKey": "fixture-key"})
    before_settings = settings.paths.settings_file.read_bytes()
    before_secrets = settings.paths.secrets_file.read_bytes()
    settings.transaction.journal.write_bytes(b"{corrupt-journal")
    with pytest.raises(RecoveryRequired):
        settings.read()
    with pytest.raises(RecoveryRequired):
        settings.recover_transaction(explicit=True)
    assert settings.paths.settings_file.read_bytes() == before_settings
    assert settings.paths.secrets_file.read_bytes() == before_secrets
    assert settings.transaction.journal.read_bytes() == b"{corrupt-journal"


def test_rollback_never_overwrites_another_secret_writer(settings):
    settings.secrets.set("chat", "https://example.invalid", {"apiKey": "first"})
    restore = settings.secrets.checkpoint()
    settings.secrets.set("chat", "https://example.invalid", {"apiKey": "second"})
    another = SecretStore(settings.paths, transform=fake_transform)
    another.set("chat", "https://example.invalid", {"apiKey": "third"})
    with pytest.raises(SettingsError) as caught:
        restore()
    assert caught.value.code == "CONFLICT"
    assert settings.secrets.get("chat", "https://example.invalid")["apiKey"] == "third"


def test_corrupt_secret_file_fails_closed_and_is_not_overwritten(settings):
    corrupt = b'{"format":1,"backend":"windows-dpapi","ciphertext":"broken"}'
    settings.paths.secrets_file.write_bytes(corrupt)
    with pytest.raises(SettingsError) as caught:
        settings.secrets.get("chat", "https://example.invalid")
    assert caught.value.code == "SECRET_STORAGE"
    assert "broken" not in str(caught.value)
    with pytest.raises(SettingsError):
        settings.secrets.set("chat", "https://example.invalid", {"apiKey": "fixture"})
    assert settings.paths.secrets_file.read_bytes() == corrupt


def test_nested_extra_credentials_are_split_before_public_persistence(settings):
    candidate = profile()
    candidate["bodyExtras"] = {"options": {"api_token": "fake-token", "seed": 42}}
    saved = settings.save_profile("chat", candidate, 0)
    assert saved["profiles"]["chat"]["bodyExtras"] == {"options": {"seed": 42}}
    assert settings.secrets.get("chat", "https://example.invalid")["bodyExtras"] == {"options": {"api_token": "fake-token"}}


def test_arbitrary_saved_secret_cannot_be_copied_into_public_model_field(settings):
    settings.save_profile("chat", profile(), 0, secrets={"apiKey": "arbitrary-private-fixture"})
    with pytest.raises(SettingsError):
        settings.save_slot("llm", {"profile": "chat", "model": "arbitrary-private-fixture"}, 1)
    assert settings.read()["version"] == 1


def test_manually_edited_public_document_cannot_echo_known_secret_in_gui(settings):
    settings.save_chat("chat", profile(), {"profile": "chat", "model": "fixture"}, 0,
                       secrets={"apiKey": "arbitrary-private-fixture"})
    document = json.loads(settings.paths.settings_file.read_bytes())
    document["slots"]["llm"]["model"] = "arbitrary-private-fixture"
    contents = json.dumps(document).encode("utf8")
    settings.paths.settings_file.write_bytes(contents)
    with pytest.raises(SettingsError) as caught:
        settings.read()
    assert caught.value.code == "INVALID_SETTINGS"
    assert "arbitrary-private-fixture" not in str(caught.value)
    assert settings.paths.settings_file.read_bytes() == contents


def test_empty_credentials_cannot_bypass_origin_change(settings):
    settings.save_profile("chat", profile(), 0, secrets={"apiKey": "old-fixture"})
    with pytest.raises(SettingsError):
        settings.save_profile("chat", profile("https://other.invalid"), 1, secrets={"headers": {}})
    assert settings.read()["version"] == 1


@pytest.mark.parametrize("url", ["http://public.invalid", "https://169.254.169.254/v1", "https://metadata.google.internal", "https://example.invalid?token=x", "https://user:pass@example.invalid", "https://example.invalid#fragment", "http://2130706433", "https://[::ffff:a9fe:a9fe]"])
def test_provider_endpoint_policy_rejects_unsafe_urls_without_echo(url):
    with pytest.raises(SettingsError) as caught:
        endpoint(url)
    assert url not in str(caught.value)


@pytest.mark.parametrize("url,origin", [("https://EXAMPLE.invalid:443/v1", "https://example.invalid"), ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000"), ("http://192.168.1.2/v1", "http://192.168.1.2"), ("http://[::1]:8000", "http://[::1]:8000")])
def test_provider_endpoint_canonical_origin(url, origin):
    assert endpoint(url) == origin


def test_reference_follow_llm_null_and_missing_semantics():
    document = empty_settings()
    document["slots"]["llm"] = {"profile": "chat", "model": "fixture"}
    assert resolve_slot(document, "surface") == document["slots"]["llm"]
    document["slots"]["surface"] = None
    assert resolve_slot(document, "surface") is None
    document["slots"]["surface"] = {"followLlm": True}
    assert resolve_slot(document, "surface") == document["slots"]["llm"]
    document["slots"]["router"] = {"followLlm": True}
    with pytest.raises(SettingsError):
        validate_document(document, persisted=True)


def test_public_validation_rejects_secret_extras_and_host_override():
    candidate = profile()
    candidate["bodyExtras"] = {"authorization": "fake"}
    with pytest.raises(SettingsError):
        validate_profile(candidate)
    candidate = profile()
    candidate["headerNames"] = ["Host"]
    with pytest.raises(SettingsError):
        validate_profile(candidate)


def test_reference_tts_expression_and_memory_image_schema():
    document = empty_settings()
    document["memory"] = {"managedEmbedding": True, "embeddingDevice": "cpu"}
    document["images"] = {"provider": "cloud", "preset": "hemat", "cloud": {"accountId": "a" * 32, "model": "@cf/black-forest-labs/flux-2-klein-9b"}}
    assert validate_document(document, persisted=True) == document
    slot = {"profile": "voice", "model": "eleven_v3", "params": {"elevenLabs": {"stability": 0.5}, "expression": {"selection": "native", "earlyFirstSentence": True, "sentencePauseMs": 100, "emotionTagMap": {"happy": "[happy]"}}}}
    assert validate_slot(slot)[0] == slot
    slot["params"]["elevenLabs"]["stability"] = 0.7
    with pytest.raises(SettingsError):
        validate_slot(slot)


@pytest.mark.parametrize('value', [True, False, 'true', 1, None])
def test_progressive_playback_is_an_optional_boolean_tts_param(value):
    slot = {'profile': 'voice', 'model': 's1', 'params': {'progressivePlayback': value}}
    if type(value) is bool:
        assert validate_slot(slot)[0] == slot
    else:
        with pytest.raises(SettingsError):
            validate_slot(slot)


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI CurrentUser check")
def test_real_dpapi_current_user_roundtrip_and_tamper():
    plaintext = b"generated-secret-fixture-for-dpapi"
    encrypted = dpapi("protect", plaintext)
    assert encrypted != plaintext
    assert dpapi("unprotect", encrypted) == plaintext
    with pytest.raises(SettingsError):
        dpapi("unprotect", encrypted[:-8] + b"tampered")
