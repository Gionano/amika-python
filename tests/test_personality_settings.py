import pytest

from amika.settings.forms import apply_form, validate_form
from amika.core.paths import AppPaths
from amika.settings.service import SettingsService
from amika.settings.schema import SettingsError, empty_settings, validate_document, validate_personality


def test_validate_personality_accepts_default_structured_and_custom():
    assert validate_personality({"mode": "default"}) == {"mode": "default"}
    structured = {
        "mode": "structured",
        "characterName": "Amika",
        "userNickname": "Sayang",
        "relationship": "Supportive gaming partner",
        "description": "Warm, playful, direct.",
        "speakingStyle": "Casual Indonesian.",
        "interests": "PC hardware and RPGs",
        "customInstructions": "Keep answers concise.",
    }
    assert validate_personality(structured)["characterName"] == "Amika"
    custom = {
        "mode": "custom",
        "customSystemPrompt": "You are Nova, a calm astronomy buddy.",
        "customSurfacePrompt": "You are Nova, brief and friendly.",
    }
    assert validate_personality(custom)["mode"] == "custom"


def test_validate_personality_rejects_bad_mode_unknown_key_or_oversized_text():
    for bad in (
        {"mode": "invalid"},
        {"mode": "default", "unknownField": "x"},
        {"mode": "structured", "characterName": "a" * 65},
        {"mode": "custom", "customSystemPrompt": "a" * 8001},
        {"mode": "custom", "customSystemPrompt": "bad\x00char"},
    ):
        with pytest.raises(SettingsError):
            validate_personality(bad)


def test_validate_document_allows_optional_personality_and_preserves_legacy_docs():
    doc = empty_settings()
    assert "personality" not in validate_document(doc, persisted=True)
    doc["personality"] = {"mode": "structured", "characterName": "Witch"}
    checked = validate_document(doc, persisted=True)
    assert checked["personality"]["characterName"] == "Witch"


@pytest.mark.parametrize("mode, field", [
    ("structured", "description"), ("structured", "speakingStyle"),
    ("structured", "customInstructions"), ("custom", "customSystemPrompt"),
    ("custom", "customSurfacePrompt"),
])
def test_multiline_editor_round_trips_through_settings(tmp_path, mode, field):
    service = SettingsService(AppPaths(tmp_path))
    personality = {"mode": mode, field: "First line.\nSecond line."}
    service.save_form("personality", {"personality": personality}, 0)
    document = service.read()
    assert document["personality"] == personality
    reset = service.save_form("personality", {"personality": {"mode": "default"}}, 1)
    assert reset["personality"] == {"mode": "default"}


@pytest.mark.parametrize("key, value", [
    ("characterName", "First\nSecond"), ("description", "Hi\nBearer example-token"),
    ("customSystemPrompt", "Bad\nC:\\local\\private"), ("customSurfacePrompt", "\x01"),
])
def test_multiline_personality_keeps_text_restrictions(key, value):
    with pytest.raises(SettingsError):
        validate_personality({"mode": "custom", key: value})


def test_apply_form_saves_and_resets_personality_without_touching_secrets():
    doc = empty_settings()
    values = validate_form("personality", {
        "personality": {"mode": "structured", "characterName": "Sora", "userNickname": "Boss"},
    })
    updated, records = apply_form("personality", values, doc, {})
    assert updated["personality"]["characterName"] == "Sora"
    assert records == {}

    reset_vals = validate_form("personality", {"personality": {"mode": "default"}})
    restored, _ = apply_form("personality", reset_vals, updated, {})
    assert restored["personality"] == {"mode": "default"}
