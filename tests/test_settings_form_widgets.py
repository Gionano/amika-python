"""Native draft forms preserve configuration without storage or provider I/O."""

import json

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget

from amika.settings.schema import SettingsError, empty_settings, validate_profile
from amika.ui.settings_forms import SettingsForms


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['settings-form-widgets'])


@pytest.fixture
def forms(app):
    parent = QWidget()
    holder = SettingsForms(parent, language='en')
    yield holder
    holder.clear_secrets()
    parent.close()
    parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


def document():
    value = empty_settings()
    profile, _ = validate_profile({'adapter': 'openaiCompatible', 'baseUrl': 'https://provider.test/v1',
        'flags': {'supportsJsonMode': True}, 'headerNames': ['X-Client'],
        'bodyExtras': {'organization': 'fixture-org'}, 'models': {'mini': {'defaultMaxTokens': 128}}})
    value['profiles'] = {'saved-chat': profile,
        'saved-fish': {'adapter': 'fishAudio', 'baseUrl': 'wss://api.fish.audio/v1/tts'},
        'saved-embedding': {'adapter': 'localEmbedding', 'baseUrl': 'http://127.0.0.1:8002'},
        'Provider': {'adapter': 'anthropicNative', 'baseUrl': 'https://provider.test/v1'}}
    value['slots'] = {'llm': {'profile': 'saved-chat', 'model': 'mini'},
        'tts': {'profile': 'saved-fish', 'model': 's1',
                'params': {'voice': 'fixture-voice', 'format': 'mp3', 'prosody': {'speed': 1.1},
                           'bodyExtras': {'output_style': 'gentle'}},
                'timeouts': {'firstByteMs': 4200, 'idleMs': 1300, 'totalMs': 12000}}}
    return value


def edit(slot):
    slot.mode.setCurrentIndex(slot.mode.findData('edit'))


def test_widget_construction_load_and_values_have_no_io(app, monkeypatch):
    from amika.settings.service import SettingsService
    from amika.providers.registry import ProviderRegistry
    monkeypatch.setattr(SettingsService, 'read', lambda *args: pytest.fail('Storage read from Qt form'))
    monkeypatch.setattr(ProviderRegistry, '__init__', lambda *args, **kwargs: pytest.fail('Provider constructed from Qt form'))
    parent = QWidget()
    holder = SettingsForms(parent)
    holder.load(empty_settings())
    assert holder.form('voice').values() == {'preferences': {'voiceEnabled': False, 'automaticConversationEnabled': False}}
    parent.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_vision_controls_load_defaults_and_preserve_localized_draft(forms):
    form = forms.form('vision')
    form.load(empty_settings())
    defaults = {'screenRegion': [0, 0, 1280, 720],
        'minInferenceIntervalMs': 2000, 'freshnessMs': 5000,
        'screenChangeThreshold': 3.0, 'webcamChangeThreshold': 5.0,
        'screenMaxWidth': 1280, 'screenJpegQuality': 80, 'webcamJpegQuality': 80}
    assert form.values()['vision'] == defaults
    form.screen_region[0].setValue(-1920)
    form.vision_controls['webcamChangeThreshold'].setValue(7.5)
    form.vision_controls['screenJpegQuality'].setValue(65)
    revision = form.revision
    forms.set_language('id')
    assert form.dirty and form.revision == revision
    assert form.values()['vision'] == {**defaults, 'screenRegion': [-1920, 0, 1280, 720],
        'webcamChangeThreshold': 7.5, 'screenJpegQuality': 65}
    assert 'vision' not in form.skip_values()


def test_reloading_one_form_preserves_other_dirty_draft_and_key(forms):
    forms.load(document())
    voice, hearing = forms.form('voice'), forms.form('hearing')
    tts = voice.slots['tts']
    edit(tts)
    tts.model.setText('draft-model')
    tts.api_key.setText('private-draft-token')
    before, revision = voice.values(), voice.revision
    hearing.checkboxes['pttEnabled'].setChecked(True)
    forms.reload_selected('hearing', document())
    assert voice.values() == before and voice.revision == revision and voice.dirty
    assert not hearing.dirty and not hearing.checkboxes['pttEnabled'].isChecked()
    assert tts.api_key.text() == 'private-draft-token'


def test_loaded_slot_params_timeouts_and_profile_extras_survive_explicit_edit(forms):
    value = document()
    forms.load(value)
    voice = forms.form('voice')
    slot = voice.slots['tts']
    edit(slot)
    payload = voice.values()
    assert payload['slots']['tts'] == value['slots']['tts']
    assert payload['profiles']['saved-fish'] == value['profiles']['saved-fish']
    advanced = forms.form('providers')
    chat = advanced.slots['llm']
    edit(chat)
    assert advanced.values()['profiles']['saved-chat'] == value['profiles']['saved-chat']
    payload['slots']['tts']['params']['prosody']['speed'] = 2
    assert voice.values()['slots']['tts']['params']['prosody']['speed'] == 1.1


def test_fish_progressive_playback_is_opt_in_and_preserves_other_params(forms):
    value = document()
    forms.load(value)
    voice = forms.form('voice')
    slot = voice.slots['tts']
    playback = slot.progressive_playback
    assert not playback.isHidden() and not playback.isEnabled() and not playback.isChecked()
    slot.mode.setCurrentIndex(slot.mode.findData('saved'))
    assert playback.isEnabled()
    assert voice.values()['slots']['tts'] == value['slots']['tts']
    playback.click()
    params = {**value['slots']['tts']['params'], 'progressivePlayback': True}
    assert voice.values()['slots']['tts']['params'] == params
    assert json.loads(slot.params.toPlainText()) == params
    revision = voice.revision
    forms.set_language('id')
    assert playback.text() == 'Putar audio lebih awal' and voice.revision == revision
    playback.click()
    assert voice.values()['slots']['tts']['params'] == {**params, 'progressivePlayback': False}


def test_progressive_playback_checkbox_follows_advanced_json_and_selected_adapter(forms):
    value = document()
    value['profiles']['saved-eleven'] = {'adapter': 'elevenLabs', 'baseUrl': 'https://api.elevenlabs.io'}
    forms.load(value)
    voice = forms.form('voice')
    slot = voice.slots['tts']
    playback = slot.progressive_playback
    slot.mode.setCurrentIndex(slot.mode.findData('saved'))
    slot.profile.setCurrentIndex(slot.profile.findData('saved-eleven'))
    assert playback.isHidden() and not playback.isEnabled()
    slot.profile.setCurrentIndex(slot.profile.findData('saved-fish'))
    assert not playback.isHidden() and playback.isEnabled()
    edit(slot)
    slot.params.setPlainText('{"progressivePlayback": true}')
    assert playback.isChecked()
    slot.adapter.setCurrentIndex(slot.adapter.findData('elevenLabs'))
    assert playback.isHidden()
    slot.adapter.setCurrentIndex(slot.adapter.findData('fishAudio'))
    assert playback.isChecked()
    slot.params.setPlainText('{"progressivePlayback": "true"}')
    assert not playback.isEnabled()
    with pytest.raises(SettingsError):
        voice.values()


def test_blank_key_keeps_credential_and_explicit_delete_is_origin_bound(forms):
    forms.load(document())
    voice = forms.form('voice')
    slot = voice.slots['tts']
    edit(slot)
    assert 'secrets' not in voice.values()
    assert slot.api_key.echoMode() == QLineEdit.EchoMode.Password
    slot.api_key.setText('token-for-explicit-origin')
    assert voice.values()['secrets'] == {'saved-fish': {'origin': 'wss://api.fish.audio',
                                                     'values': {'apiKey': 'token-for-explicit-origin'}}}
    slot.api_key.clear()
    slot.delete_key.setChecked(True)
    assert voice.values()['secrets'] == {'saved-fish': {'origin': 'wss://api.fish.audio', 'delete': True}}
    slot.api_key.setText('contradictory-token')
    with pytest.raises(SettingsError):
        voice.values()


def test_snapshots_never_include_credential_or_public_draft_values(forms):
    voice = forms.form('voice')
    slot = voice.slots['tts']
    edit(slot)
    slot.model.setText('fixture-model')
    slot.api_key.setText('hidden-token')
    snapshot = voice.snapshot()
    assert set(snapshot) == {'step', 'revision', 'dirty'} and snapshot['dirty']
    assert 'hidden-token' not in json.dumps(snapshot) and 'fixture-model' not in json.dumps(snapshot)
    forms.clear_secrets()
    assert slot.api_key.text() == '' and not slot.delete_key.isChecked()


@pytest.mark.parametrize('field,raw', [('extra', '{"apiKey":"private-provider-key"}'),
                                      ('extra', '{"flags":{"supportsImages":true,"supportsImages":false}}'),
                                      ('params', '{"maxTokens":NaN}'),
                                      ('timeouts', '{"totalMs":-1}'), ('params', '[]')])
def test_invalid_public_advanced_fields_are_rejected_with_safe_errors(forms, field, raw):
    forms.load(document())
    slot = forms.form('providers').slots['llm']
    edit(slot)
    target = slot.provider.extra if field == 'extra' else getattr(slot, field)
    target.setPlainText(raw)
    with pytest.raises(SettingsError) as caught:
        forms.form('providers').values()
    assert 'private-provider-key' not in str(caught.value)


def test_entered_key_cannot_reappear_in_innocent_public_parameter(forms):
    forms.load(document())
    slot = forms.form('voice').slots['tts']
    edit(slot)
    slot.api_key.setText('private-token-quote')
    slot.params.setPlainText('{"voice":"private-token-quote"}')
    with pytest.raises(SettingsError):
        forms.form('voice').values()


def test_public_credential_environment_reference_survives_explicit_new_key(forms):
    forms.load(document())
    slot = forms.form('providers').slots['llm']
    edit(slot)
    slot.provider.extra.setPlainText('{"apiKeyEnv":"OPENAI_KEY"}')
    slot.api_key.setText('replacement-key-value')
    result = forms.form('providers').values()
    assert result['profiles']['saved-chat']['apiKeyEnv'] == 'OPENAI_KEY'
    assert result['secrets']['saved-chat']['values']['apiKey'] == 'replacement-key-value'


def test_follow_and_disable_slots_write_no_extra_profile_or_credentials(forms):
    forms.load(document())
    voice = forms.form('voice')
    surface = voice.slots['surface']
    surface.mode.setCurrentIndex(surface.mode.findData('follow'))
    voice.slots['tts'].mode.setCurrentIndex(voice.slots['tts'].mode.findData('disabled'))
    result = voice.values()
    assert result['slots'] == {'surface': {'followLlm': True}, 'tts': None}
    assert 'profiles' not in result and 'secrets' not in result


def test_saved_profile_choices_match_implemented_capability(forms):
    value = document()
    value['profiles']['custom-stt'] = {'adapter': 'openaiCompatible', 'baseUrl': 'https://stt.test/v1',
                                      'flags': {'supportsStt': True}}
    forms.load(value)
    tts = forms.form('voice').slots['tts']
    stt = forms.form('hearing').slots['stt']
    vision = forms.form('vision').slots['vision']
    assert tts.profile.findData('saved-fish') > 0 and tts.profile.findData('saved-chat') == -1
    assert stt.profile.findData('custom-stt') > 0 and stt.profile.findData('saved-fish') == -1
    assert vision.profile.findData('Provider') > 0 and vision.profile.findData('saved-chat') == -1


def test_model_specific_capability_is_available_without_constructing_provider(forms):
    value = document()
    value['profiles']['model-vision'] = {'adapter': 'openaiCompatible', 'baseUrl': 'https://model.test/v1',
        'models': {'vision-model': {'flags': {'supportsImages': True}}}}
    value['slots']['vision'] = {'profile': 'model-vision', 'model': 'vision-model'}
    forms.load(value)
    vision = forms.form('vision').slots['vision']
    assert vision.profile.currentData() == 'model-vision'
    vision.mode.setCurrentIndex(vision.mode.findData('saved'))
    assert forms.form('vision').values()['slots']['vision'] == value['slots']['vision']


def test_changing_default_adapter_updates_origin_while_custom_endpoint_stays_explicit(forms):
    slot = forms.form('voice').slots['tts']
    edit(slot)
    assert slot.base_url.text() == 'wss://api.fish.audio/v1/tts/live'
    slot.adapter.setCurrentIndex(slot.adapter.findData('elevenLabs'))
    assert slot.base_url.text() == 'https://api.elevenlabs.io'
    slot.adapter.setCurrentIndex(slot.adapter.findData('fishAudio'))
    assert slot.base_url.text() == 'wss://api.fish.audio/v1/tts/live'
    slot.adapter.setCurrentIndex(slot.adapter.findData('elevenLabs'))
    slot.base_url.setText('https://custom-provider.test/v1')
    slot.adapter.setCurrentIndex(slot.adapter.findData('fishAudio'))
    assert slot.base_url.text() == 'https://custom-provider.test/v1'


def test_switching_from_saved_legacy_fish_default_updates_url(forms):
    forms.load(document())
    slot = forms.form('voice').slots['tts']
    edit(slot)
    slot.adapter.setCurrentIndex(slot.adapter.findData('elevenLabs'))
    assert slot.base_url.text() == 'https://api.elevenlabs.io'


def test_skip_disables_only_feature_preferences_and_clears_private_inputs(forms):
    forms.load(document())
    voice = forms.form('voice')
    voice.checkboxes['voiceEnabled'].setChecked(True)
    edit(voice.slots['tts'])
    voice.slots['tts'].api_key.setText('discarded-key')
    assert voice.skip() == {'preferences': {'voiceEnabled': False, 'automaticConversationEnabled': False}}
    assert not voice.enabled and voice.slots['tts'].api_key.text() == ''
    assert voice.slots['tts'].model.text() == 's1'
    assert 'slots' not in voice.skip_values()


def test_pap_selection_is_explicit_preserves_legacy_fields_and_separates_cloud_key(forms, monkeypatch):
    value = document()
    value['images'] = {'variant': 'vulkan', 'provider': 'comfyui', 'preset': 'hemat',
                       'comfyuiUrl': 'http://127.0.0.1:8188', 'cardPath': 'C:/selected/card.json'}
    forms.load(value)
    pap = forms.form('pap')
    from amika.ui import settings_forms
    selected = 'C:/selected/reference.png'
    monkeypatch.setattr(settings_forms.QFileDialog, 'getOpenFileName', lambda *args: (selected, ''))
    pap.choose_file('referencePath')
    result = pap.values()
    assert result['images']['referencePath'] == selected and result['images']['variant'] == 'vulkan'
    assert result['images']['cardPath'] == 'C:/selected/card.json'
    pap.provider.setCurrentIndex(pap.provider.findData('cloud'))
    pap.cloud_account.setText('a' * 32)
    pap.cloud_token.setText('private-cloud-token')
    result = pap.values()
    assert result['images']['cloud'] == {'accountId': 'a' * 32, 'model': '@cf/black-forest-labs/flux-2-klein-9b'}
    assert result['secrets']['pap-cloudflare'] == {'origin': 'https://api.cloudflare.com', 'values': {'apiKey': 'private-cloud-token'}}
    assert 'private-cloud-token' not in json.dumps({key: value for key, value in result.items() if key != 'secrets'})
    assert pap.cloud_token.echoMode() == QLineEdit.EchoMode.Password
    assert pap.skip_values() == {'preferences': {'papEnabled': False}}


def test_standalone_provider_edit_and_slot_edit_cannot_silently_disagree(forms):
    forms.load(document())
    advanced = forms.form('providers')
    advanced.edit_profile.setChecked(True)
    advanced.profile_choice.setCurrentIndex(advanced.profile_choice.findData('saved-chat'))
    advanced.provider_editor.base_url.setText('https://changed.test/v1')
    slot = advanced.slots['llm']
    edit(slot)
    with pytest.raises(SettingsError):
        advanced.values()
    slot.mode.setCurrentIndex(slot.mode.findData('unchanged'))
    assert advanced.values()['profiles']['saved-chat']['baseUrl'] == 'https://changed.test/v1'


def test_language_updates_preserve_secret_drafts_revisions_and_profile_identifiers(forms):
    forms.load(document())
    voice = forms.form('voice')
    edit(voice.slots['tts'])
    voice.slots['tts'].api_key.setText('private-language-token')
    before, revision = voice.values(), voice.revision
    forms.set_language('id')
    assert voice.checkboxes['voiceEnabled'].text() == 'Balasan bersuara'
    assert voice.values() == before and voice.revision == revision and voice.dirty
    assert forms.form('vision').slots['vision'].profile.itemText(1) == 'Provider'
    forms.set_language('en')
    assert voice.values() == before and voice.revision == revision
    assert voice.checkboxes['voiceEnabled'].text() == 'Spoken replies'
