import os
import base64
import json
from pathlib import Path
import subprocess
import sys

import pytest

from amika.core import AppPaths
from amika.core.files import StorageError, atomic_write, recover_writer_lock, writer_lock
from amika.settings import SecretStore, SettingsService, RecoveryRequired


def fake_transform(operation, value):
    return bytes(byte ^ 0xAA for byte in value)


def service(path):
    paths = AppPaths(path).ensure()
    return SettingsService(paths, secret_store=SecretStore(paths, transform=fake_transform))


def profile():
    return {"adapter": "openaiCompatible", "baseUrl": "https://example.invalid/v1"}


CRASH_SCRIPT = """
import os
from pathlib import Path
import sys
from amika.core import AppPaths
from amika.settings import SecretStore, SettingsService

def transform(operation, value):
    return bytes(byte ^ 0xAA for byte in value)

def crash(stage):
    if stage == sys.argv[2]:
        os._exit(17)

paths = AppPaths(Path(sys.argv[1]))
settings = SettingsService(paths, secret_store=SecretStore(paths, transform=transform), crash_hook=crash)
settings.save_chat('chat', {'adapter': 'openaiCompatible', 'baseUrl': 'https://example.invalid/v1'},
                   {'profile': 'chat', 'model': 'new-model'}, 1,
                   secrets={'apiKey': 'new-generated-fixture-secret'})
"""


def run_crash(path, stage):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    result = subprocess.run([sys.executable, "-c", CRASH_SCRIPT, str(path), stage],
                            cwd=Path(__file__).resolve().parents[1], env=env,
                            capture_output=True, timeout=15)
    assert result.returncode == 17, result.stderr.decode("utf8", errors="replace")


def test_fish_playback_save_only_publishes_settings_under_original_locks(tmp_path, monkeypatch):
    settings = service(tmp_path / "state")
    origin = "wss://voice.invalid"
    credential = {"apiKey": "saved-fish-fixture-credential"}
    slot = {"profile": "fish", "model": "s3-pro", "params": {"voice": "fixture-voice"}}
    saved = settings.save_form("voice", {
        "profiles": {"fish": {"adapter": "fishAudio", "baseUrl": origin + "/v1/tts"}},
        "slots": {"tts": slot},
        "secrets": {"fish": {"origin": origin, "values": credential}},
        "preferences": {"voiceEnabled": True},
    }, 0)
    secret_file = settings.paths.secrets_file
    encrypted = secret_file.read_bytes()
    phases = []
    writes = []
    settings.transaction.crash_hook = phases.append

    def only_write_settings(path, contents, **options):
        assert path == settings.paths.settings_file
        for locked in (settings.transaction.service_lock, path, secret_file):
            assert locked.with_name(locked.name + ".lock").is_file()
        writes.append(path)
        atomic_write(path, contents, **options)

    monkeypatch.setattr("amika.settings.transaction.atomic_write", only_write_settings)
    slot["params"]["progressivePlayback"] = True
    updated = settings.save_form("voice", {"slots": {"tts": slot}}, saved["version"])

    assert updated["version"] == saved["version"] + 1
    assert settings.read()["slots"]["tts"] == slot
    assert secret_file.read_bytes() == encrypted
    assert settings.secrets.get("fish", origin) == credential
    assert writes == [settings.paths.settings_file]
    assert not phases
    assert not settings.transaction.journal.exists()


@pytest.mark.parametrize("stage", ["prepared", "secrets.dat", "settings.json", "committed"])
def test_process_crash_recovery_rolls_back_uncommitted_and_keeps_committed(tmp_path, stage):
    original = service(tmp_path / "state")
    original.save_chat("chat", profile(), {"profile": "chat", "model": "old-model"}, 0,
                       secrets={"apiKey": "old-generated-fixture-secret"})
    run_crash(original.paths.root, stage)
    journal_before = original.transaction.journal.read_bytes()
    assert b"new-generated-fixture-secret" not in journal_before
    assert b"old-generated-fixture-secret" not in journal_before
    restarted = service(original.paths.root)
    with pytest.raises(StorageError) as caught:
        restarted.read()
    assert caught.value.code == "LOCK_BUSY"
    assert restarted.transaction.journal.read_bytes() == journal_before
    assert restarted.recover_transaction(explicit=True)
    expected = "new" if stage == "committed" else "old"
    assert restarted.read()["slots"]["llm"]["model"] == expected + "-model"
    assert restarted.secrets.get("chat", "https://example.invalid")["apiKey"] == expected + "-generated-fixture-secret"
    assert restarted.read()["version"] == (2 if stage == "committed" else 1)
    assert not restarted.transaction.journal.exists()
    assert list(restarted.paths.root.glob("*.lock")) == []


def test_uncertain_crash_recovery_preserves_another_writers_bytes(tmp_path):
    original = service(tmp_path / "state")
    original.save_chat("chat", profile(), {"profile": "chat", "model": "old-model"}, 0,
                       secrets={"apiKey": "old-generated-fixture-secret"})
    run_crash(original.paths.root, "secrets.dat")
    before_settings = original.paths.settings_file.read_bytes()
    journal_before = original.transaction.journal.read_bytes()
    # Simulate external modification after all writers were stopped.
    unknown = b"operator-or-other-writer-file"
    original.paths.secrets_file.write_bytes(unknown)
    restarted = service(original.paths.root)
    with pytest.raises(RecoveryRequired):
        restarted.recover_transaction(explicit=True)
    assert restarted.paths.settings_file.read_bytes() == before_settings
    assert restarted.paths.secrets_file.read_bytes() == unknown
    assert restarted.transaction.journal.read_bytes() == journal_before


def test_crash_after_journal_cleanup_can_explicitly_recover_dead_locks(tmp_path):
    original = service(tmp_path / "state")
    original.save_chat("chat", profile(), {"profile": "chat", "model": "old-model"}, 0,
                       secrets={"apiKey": "old-generated-fixture-secret"})
    run_crash(original.paths.root, "cleaned")
    assert not original.transaction.journal.exists()
    restarted = service(original.paths.root)
    with pytest.raises(StorageError):
        restarted.read()
    assert restarted.recover_transaction(explicit=True)
    assert restarted.read()["version"] == 2
    assert restarted.read()["slots"]["llm"]["model"] == "new-model"
    assert restarted.secrets.get("chat", "https://example.invalid")["apiKey"] == "new-generated-fixture-secret"
    assert not restarted.recover_transaction(explicit=True)


def test_explicit_recovery_does_not_reclaim_live_or_unknown_writer(tmp_path):
    path = tmp_path / "data"
    with writer_lock(path):
        with pytest.raises(StorageError) as caught:
            recover_writer_lock(path)
        assert caught.value.code == "LOCK_BUSY"
    lock = path.with_name(path.name + ".lock")
    lock.write_bytes(b"unknown-owner")
    with pytest.raises(StorageError) as caught:
        recover_writer_lock(path)
    assert caught.value.code == "LOCK_UNKNOWN"
    assert lock.read_bytes() == b"unknown-owner"


@pytest.mark.parametrize("image_name", ["settings.json", "secrets.dat"])
def test_valid_outer_journal_with_corrupt_image_is_preserved(tmp_path, image_name):
    original = service(tmp_path / "state")
    original.save_chat("chat", profile(), {"profile": "chat", "model": "old-model"}, 0,
                       secrets={"apiKey": "old-generated-fixture-secret"})
    run_crash(original.paths.root, "secrets.dat")
    journal = json.loads(original.transaction.journal.read_bytes())
    journal["files"][image_name]["after"] = base64.b64encode(b"invalid-record-image").decode("ascii")
    original.transaction.journal.write_bytes(json.dumps(journal).encode("ascii"))
    before_settings = original.paths.settings_file.read_bytes()
    before_secrets = original.paths.secrets_file.read_bytes()
    journal_before = original.transaction.journal.read_bytes()
    restarted = service(original.paths.root)
    with pytest.raises(RecoveryRequired):
        restarted.recover_transaction(explicit=True)
    assert restarted.paths.settings_file.read_bytes() == before_settings
    assert restarted.paths.secrets_file.read_bytes() == before_secrets
    assert restarted.transaction.journal.read_bytes() == journal_before
