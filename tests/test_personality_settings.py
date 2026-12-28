import pytest
from PySide6.QtWidgets import QApplication

from amika.conversation.prompts import (
    SURFACE_SYSTEM_PROMPT,
    WAIFU_SYSTEM_PROMPT,
    resolve_personality_prompts,
)
from amika.settings.forms import apply_form, validate_form
from amika.core.paths import AppPaths
from amika.providers.registry import ProviderRegistry
from amika.settings.service import SettingsService
from amika.settings.schema import SettingsError, empty_settings, validate_document, validate_personality
from amika.ui.settings_forms import PersonalityForm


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
    registry = ProviderRegistry(document, None)
    registry.reply_options()["personality"].clear()
    assert registry.reply_options()["personality"] == personality
    reset = service.save_form("personality", {"personality": {"mode": "default"}}, 1)
    assert reset["personality"] == {"mode": "default"}


@pytest.mark.parametrize("key, value", [
    ("characterName", "First\nSecond"), ("description", "Hi\nBearer example-token"),
    ("customSystemPrompt", "Bad\nC:\\local\\private"), ("customSurfacePrompt", "\x01"),
])
def test_multiline_personality_keeps_text_restrictions(key, value):
    with pytest.raises(SettingsError):
        validate_personality({"mode": "custom", key: value})


def test_advanced_prompt_override_keeps_vision_and_emotion_rules_in_both_stages():
    surface, deep = resolve_personality_prompts({
        "mode": "custom", "customSystemPrompt": "Deep custom.",
        "customSurfacePrompt": "Quick custom.",
    })
    assert surface.startswith("Quick custom.") and "Deep custom." not in surface
    assert deep.startswith("Deep custom.") and "Quick custom." not in deep
    for prompt in (surface, deep):
        for rule in ("minor", "KAMERA_MATI", "LAYAR_MATI", "KAMERA_DAN_LAYAR_MATI",
                     "terkejut", "netral", "penasaran"):
            assert rule in prompt


def test_default_mode_returns_exact_built_in_prompts():
    assert resolve_personality_prompts(None) == (SURFACE_SYSTEM_PROMPT, WAIFU_SYSTEM_PROMPT)
    assert resolve_personality_prompts({"mode": "default"}) == (SURFACE_SYSTEM_PROMPT, WAIFU_SYSTEM_PROMPT)
    assert resolve_personality_prompts({"mode": "structured"}) == (SURFACE_SYSTEM_PROMPT, WAIFU_SYSTEM_PROMPT)
    assert resolve_personality_prompts({"mode": "custom"}) == (SURFACE_SYSTEM_PROMPT, WAIFU_SYSTEM_PROMPT)


def test_structured_personality_applies_fields_and_preserves_json_protocol():
    surface, deep = resolve_personality_prompts({
        "mode": "structured",
        "characterName": "Luna",
        "userNickname": "Kapten",
        "relationship": "Co-pilot and close friend",
        "description": "Curious and calm.",
        "speakingStyle": "Relaxed Indonesian.",
        "interests": "Astronomy",
        "customInstructions": "Avoid cliches.",
    })
    assert "Luna" in surface and "Luna" in deep
    assert "Kapten" in deep and "Astronomy" in deep
    assert "Return exactly one valid JSON object" in deep
    assert "surface stage protocol" in surface.lower()
    assert "minor" in deep.lower()


def test_custom_mode_uses_custom_prompt_and_keeps_protocol_and_safety():
    surface, deep = resolve_personality_prompts({
        "mode": "custom",
        "customSystemPrompt": "You are Kora, a witty studio engineer.",
    })
    assert deep.startswith("You are Kora, a witty studio engineer.")
    assert "Kora" in surface
    assert "Return exactly one valid JSON object" in deep
    assert "LAYAR_MATI" in deep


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


def test_personality_form_round_trips_structured_custom_and_reset():
    from amika.ui.probe_cleanup import dispose_probe_roots

    app = QApplication.instance() or QApplication([])
    form = PersonalityForm(language="en")
    try:
        form.load({"personality": {
            "mode": "structured",
            "characterName": "Mina",
            "speakingStyle": "Warm and brief",
        }})
        out = form.values()["personality"]
        assert out["mode"] == "structured"
        assert out["characterName"] == "Mina"
        assert out["speakingStyle"] == "Warm and brief"

        form.reset_to_default()
        assert form.values()["personality"]["mode"] == "default"
    finally:
        form.close()
        assert dispose_probe_roots([form], cleanup_confirmed=True, application=app)


@pytest.mark.parametrize('mode', ['say', 'say+think'])
def test_generate_conversation_propagates_personality_to_surface_and_deep(mode):
    import asyncio
    from amika.conversation.coordinator import generate_conversation

    seen = []

    class FakeProvider:
        def __init__(self, role):
            self.role = role

        async def stream(self, request):
            seen.append((self.role, request["messages"][0]["content"]))
            if self.role == "surface":
                yield {"type": "text", "delta": '{"status":"ok","mode":"' + mode + '","segments":[{"register":"casual","emotion":"senang","text":"Sebentar ya."}]}'}
            else:
                yield {"type": "text", "delta": '{"segments":[{"register":"casual","emotion":"sayang","text":"Ini jawabannya."}]}'}
            yield {"type": "done"}

    class FakeRegistry:
        def __init__(self):
            self._p = {"surface": FakeProvider("surface"), "llm": FakeProvider("llm")}

        def get(self, role):
            return self._p.get(role)

        def reply_options(self):
            return {
                "tts_available": False,
                "tts_params": {},
                "personality": {
                    "mode": "structured",
                    "characterName": "Sora",
                    "userNickname": "Kapten",
                    "speakingStyle": "Singkat dan ceria.",
                    "interests": "Astronomy",
                    "customInstructions": "Avoid cliches.",
                },
            }

    async def collect():
        return [ev async for ev in generate_conversation([], "halo", registry=FakeRegistry())]

    events = asyncio.run(collect())
    assert any(ev["type"] == "conversation_done" for ev in events)
    assert len(seen) == (1 if mode == 'say' else 2)
    assert seen[0][0] == "surface" and "Sora" in seen[0][1] and "Kapten" in seen[0][1]
    assert all('Astronomy' in prompt and 'Avoid cliches.' in prompt for _, prompt in seen)
    if mode == 'say+think':
        assert seen[1][0] == "llm" and "Sora" in seen[1][1] and "Return exactly one valid JSON object" in seen[1][1]


def test_chat_uses_saved_guided_advanced_and_reset_prompts_on_the_next_turn(tmp_path):
    import json
    from threading import get_ident

    import httpx

    from amika.ui.chat_window import ChatWindow
    from amika.ui.probe_cleanup import dispose_probe_roots
    from test_chat_gui import until

    app = QApplication.instance() or QApplication([])
    paths, main_thread = AppPaths(tmp_path), get_ident()
    settings = SettingsService(paths)
    settings.save_chat('fixture', {'adapter': 'openaiCompatible', 'baseUrl': 'https://provider.test/v1',
                       'flags': {'supportsJsonMode': True}}, {'profile': 'fixture', 'model': 'fixture'}, 0)
    requests = []

    async def respond(request):
        assert get_ident() != main_thread
        body = json.loads(request.content)
        requests.append(body['messages'][0]['content'])
        surface = body.get('max_tokens') == 256
        reply = {'segments': [{'register': 'casual', 'emotion': 'senang' if surface else 'kagum',
                              'text': 'One moment.' if surface else 'Stars are bright.'}]}
        if surface:
            reply.update(status='ok', mode='say+think')
        chunk = json.dumps({'choices': [{'delta': {'content': json.dumps(reply)}}]})
        return httpx.Response(200, headers={'content-type': 'text/event-stream'},
                              content=f'data: {chunk}\n\ndata: [DONE]\n\n'.encode())

    class FixtureRegistry(ProviderRegistry):
        def __init__(self):
            self.client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
            super().__init__(SettingsService(paths).read(), None, client=self.client)

        async def aclose(self):
            await super().aclose()
            await self.client.aclose()

    window = ChatWindow(paths, registry_factory=FixtureRegistry)
    try:
        window.load_saved_settings()
        window.show()
        until(lambda: window._settings_document is not None and window.send_button.isEnabled(), app, 8)
        editor = window.open_settings()
        until(lambda: editor.ready and not editor.busy, app, 8)
        editor.tabs.setCurrentIndex(editor._steps.index('personality'))
        form = editor.forms.form('personality')
        assert editor.test_slot.isHidden() and editor.test_button.isHidden()
        assert 'avatar' not in editor.status.text().lower()
        for version, mode in enumerate(('structured', 'custom', 'default'), start=2):
            if mode == 'structured':
                form.mode_choice.setCurrentIndex(form.mode_choice.findData(mode))
                form.character_name.setText('Luna')
                form.custom_instructions.setPlainText('Be curious.\nTalk about the stars.')
            elif mode == 'custom':
                form.mode_choice.setCurrentIndex(form.mode_choice.findData(mode))
                form.custom_system_prompt.setPlainText('Nova.\nSpeak softly.')
                form.custom_surface_prompt.setPlainText('Quick Nova.')
            else:
                form.reset_button.click()
            assert editor.save_selected()
            until(lambda: window._settings_document['version'] == version and not editor.busy
                  and window.send_button.isEnabled(), app, 8)
            document = settings.read()
            assert document['personality']['mode'] == mode
            expected = resolve_personality_prompts(document['personality'])
            window.input.setPlainText('Tell me about a star.')
            assert window.send()
            until(lambda: window.active_turn is None, app, 8)
            assert len(requests) == (version - 1) * 2
            assert all(prompt in actual for prompt, actual in zip(expected, requests[-2:], strict=True))
            assert window._history[-1]['content'] == 'One moment. Stars are bright.'
            assert any(event.get('emotion') == 'kagum' for event in window._bubbles[-1].reply_events)
    finally:
        assert dispose_probe_roots([window], cleanup_confirmed=window.shutdown(), application=app)
