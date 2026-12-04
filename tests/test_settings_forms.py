"""Native forms preserve unrelated data, secret origins and atomic revisions."""

import json
from pathlib import Path

import pytest

from amika.core.paths import AppPaths
from amika.settings.forms import STEP_NAMES, form_preferences, resume_steps, validate_form
from amika.settings.schema import SettingsError, empty_settings, validate_document
from amika.settings.secrets import SecretStore
from amika.settings.service import SettingsService
from amika.settings.transaction import RecoveryRequired


def transform(operation, data):
    return bytes(value ^ 0xAA for value in data)


@pytest.fixture
def service(tmp_path):
    paths = AppPaths(tmp_path)
    return SettingsService(paths, secret_store=SecretStore(paths, transform=transform))


def profile(url='https://provider.invalid/v1', adapter='openaiCompatible', **extra):
    return {'adapter': adapter, 'baseUrl': url, **extra}


def slot(name, model='fixture-model', **extra):
    return {'profile': name, 'model': model, **extra}


def chat_values(key=None, url='https://provider.invalid/v1'):
    values = {'profiles': {'chat': profile(url)}, 'slots': {'llm': slot('chat')}}
    if key is not None:
        values['secrets'] = {'chat': {'origin': url.removesuffix('/v1'), 'values': {'apiKey': key}}}
    return values


def bytes_before(service):
    return {path.name: path.read_bytes() for path in service.paths.root.iterdir() if path.is_file()}


def test_legacy_document_defaults_stay_unmodified():
    original = empty_settings()
    preferences = form_preferences(original)
    assert all(item is False for item in preferences.values()) and original == empty_settings()
    preferences['voiceEnabled'] = True
    assert form_preferences(original)['voiceEnabled'] is False


def test_vision_capture_options_survive_reopen_sparse_save_and_skip(service):
    options = {'screenRegion': [-1920, 0, 1280, 720], 'minInferenceIntervalMs': 3500,
               'freshnessMs': 3000, 'screenChangeThreshold': 4.5, 'webcamChangeThreshold': 6,
               'screenMaxWidth': 960, 'screenJpegQuality': 65, 'webcamJpegQuality': 60,
               'cameraFingerprint': 'a2' * 32}
    saved = service.save_form('vision', {'vision': options}, 0)
    reopened = SettingsService(service.paths, secret_store=service.secrets)
    assert reopened.read()['vision'] == options and reopened.export()['vision'] == options
    saved = reopened.save_form('vision', {'vision': {'freshnessMs': 4000}}, saved['version'])
    saved = reopened.save_form('vision', {'preferences': {'visionEnabled': False}}, saved['version'])
    assert saved['vision'] == {**options, 'freshnessMs': 4000}
    with pytest.raises(SettingsError):
        reopened.save_form('vision', {'vision': {'freshnessMs': 2000}}, 0)
    assert reopened.read() == saved
    cleared = reopened.save_form('vision', {'vision': {'cameraFingerprint': None}}, saved['version'])
    assert cleared['vision'] == {**saved['vision'], 'cameraFingerprint': None}


def test_enabling_local_vision_without_a_provider_keeps_permissions_separate(service):
    saved = service.save_form('vision', {'preferences': {'visionEnabled': True}}, 0)
    assert saved['slots'] == {} and saved['profiles'] == {}
    assert saved['preferences'] == {'visionEnabled': True}
    assert not form_preferences(saved)['screenCaptureAllowed']
    assert not form_preferences(saved)['cameraCaptureAllowed']
    with pytest.raises(SettingsError):
        service.save_form('vision', {'preferences': {'visionCommentaryEnabled': True}}, saved['version'])
    assert service.read() == saved


def test_local_vision_edits_preserve_unavailable_legacy_analysis(service):
    def legacy(document):
        document['profiles']['text'] = profile(flags={'supportsImages': False})
        document['slots']['vision'] = slot('text')
        document['preferences'] = {'visionEnabled': False, 'visionCommentaryEnabled': True}
        return document

    saved = service.store.update(0, legacy)
    capture = service.save_form('vision', {'preferences': {'visionEnabled': True, 'visionCommentaryEnabled': True}},
                                saved['version'])
    options = {'screenRegion': [0, 0, 640, 480], 'cameraFingerprint': 'ac' * 32}
    applied = service.save_form('vision', {'vision': options}, capture['version'])
    assert applied['vision'] == options and applied['preferences']['visionEnabled']
    assert applied['slots'] == saved['slots'] and applied['profiles'] == saved['profiles']
    with pytest.raises(SettingsError):
        service.save_form('vision', {'slots': {'vision': slot('text')}}, applied['version'])
    assert service.read() == applied


@pytest.mark.parametrize('options', [
    {'screenRegion': [False, 0, 64, 48]}, {'screenRegion': [0, 0, 4096, 4096]},
    {'screenRegion': [2**31 - 1, 0, 64, 48]}, {'minInferenceIntervalMs': 2000.5},
    {'freshnessMs': 999}, {'screenChangeThreshold': 10**500},
    {'webcamChangeThreshold': 5.25}, {'cameraCaptureAllowed': True},
    {'screenMaxWidth': 1920}, {'screenJpegQuality': 29}, {'webcamJpegQuality': True},
    {'cameraFingerprint': 'raw-camera-id'}, {'cameraFingerprint': 'A' * 64},
    {'cameraFingerprint': False}, {'cameraId': 'raw-camera-id'},
])
def test_vision_options_require_valid_bounds_and_keep_privacy_separate(service, options):
    with pytest.raises(SettingsError):
        service.save_form('vision', {'vision': options}, 0)
    assert service.read() == empty_settings()


def test_optional_form_atomically_preserves_other_forms_and_language(service):
    first = service.save_form('chat', chat_values('chat-private-fixture'), 0)
    voice = {
        'preferences': {'voiceEnabled': True},
        'profiles': {'voice': profile('wss://voice.invalid/v1', 'fishAudio')},
        'slots': {'tts': slot('voice'), 'reflection': {'followLlm': True}},
        'secrets': {'voice': {'origin': 'wss://voice.invalid', 'values': {'apiKey': 'voice-private-fixture'}}},
    }
    second = service.save_form('voice', voice, first['version'])
    third = service.save_form('privacy', {'preferences': {'screenCaptureAllowed': False, 'cameraCaptureAllowed': True}}, second['version'])
    saved = service.set_language('en', third['version'])
    assert saved['version'] == 4 and saved['ui'] == {'language': 'en'}
    assert saved['preferences'] == {'voiceEnabled': True, 'screenCaptureAllowed': False, 'cameraCaptureAllowed': True}
    assert saved['profiles']['chat'] == first['profiles']['chat'] and saved['slots']['llm'] == first['slots']['llm']
    assert saved['slots']['reflection'] == {'followLlm': True}
    assert service.secrets.get('voice', 'wss://voice.invalid') == {'apiKey': 'voice-private-fixture'}
    public = json.dumps(service.export())
    assert 'private-fixture' not in public and b'private-fixture' not in service.paths.secrets_file.read_bytes()
    assert not service.transaction.journal.exists()


def test_sparse_disabled_form_preserves_saved_profiles_slots_and_other_preferences(service):
    saved = service.save_form('chat', chat_values(), 0)
    saved = service.save_form('voice', {'preferences': {'voiceEnabled': False, 'automaticConversationEnabled': True}}, saved['version'])
    saved = service.save_form('hearing', {'preferences': {'pttEnabled': False, 'handsFreeEnabled': False}}, saved['version'])
    assert saved['profiles']['chat'] and saved['slots']['llm']
    assert saved['preferences']['automaticConversationEnabled']


def test_privacy_revocation_and_language_save_preserve_unrelated_unsupported_legacy_slot(service):
    service.save_form('chat', chat_values(), 0)
    def legacy_optional(document):
        document['profiles']['unsupported-voice'] = profile()
        document['slots']['tts'] = slot('unsupported-voice')
        document['preferences'] = {'voiceEnabled': True, 'cameraCaptureAllowed': True}
        return document
    legacy = service.store.update(1, legacy_optional)
    saved = service.save_form('privacy', {'preferences': {'cameraCaptureAllowed': False}}, legacy['version'])
    assert saved['slots']['tts'] == legacy['slots']['tts'] and saved['preferences']['voiceEnabled']
    assert saved['preferences']['cameraCaptureAllowed'] is False
    translated = service.save_form('language', {'ui': {'language': 'en'}}, saved['version'])
    assert translated['slots']['tts'] == legacy['slots']['tts'] and translated['ui']['language'] == 'en'


def test_revocation_forms_preserve_dependent_drafts_and_retire_inconsistent_receipts(service):
    saved = service.save_form('chat', chat_values(), 0)
    voice = {'profiles': {'voice': profile('wss://voice.invalid/v1', 'fishAudio')},
             'slots': {'tts': slot('voice'), 'surface': {'followLlm': True},
                       'reflection': {'followLlm': True}, 'router': slot('chat')},
             'preferences': {'voiceEnabled': True, 'automaticConversationEnabled': True}}
    saved = service.save_form('voice', voice, saved['version'])
    saved = service.save_form('vision', {
        'profiles': {'camera': profile('https://camera.invalid/v1', flags={'supportsImages': True})},
        'slots': {'vision': slot('camera'), 'visionFilter': {'followLlm': True}},
        'preferences': {'visionEnabled': True, 'visionCommentaryEnabled': True}}, saved['version'])
    def stale_commentary(document):
        document['slots']['visionFilter'] = None
        return document
    stale = service.store.update(saved['version'], stale_commentary)
    for step, values in (
        ('privacy', {'preferences': {'screenCaptureAllowed': False, 'cameraCaptureAllowed': False}}),
        ('language', {'ui': {'language': 'en'}}),
        ('voice', {**voice, 'preferences': {'voiceEnabled': False, 'automaticConversationEnabled': True}}),
    ):
        before = bytes_before(service)
        candidate, _ = service.preview_form(step, values, stale['version'])
        assert bytes_before(service) == before
        saved = service.save_form(step, values, stale['version'])
        assert {**candidate, 'version': saved['version']} == saved
        stale = saved
    assert saved['preferences']['automaticConversationEnabled']
    assert saved['preferences']['visionCommentaryEnabled']
    assert saved['preferences']['voiceEnabled'] is False
    assert saved['slots']['visionFilter'] is None and saved['slots']['tts'] == slot('voice')
    progress = {'schemaVersion': 1, 'language': 'en', 'avatarPath': 'C:/explicit/model.model3.json',
                'completedSteps': list(STEP_NAMES)}
    assert resume_steps(saved, progress) == ('voice', 'vision')


def test_stale_form_cannot_overwrite_another_form_or_credentials(service):
    initial = service.save_form('chat', chat_values('first-private-fixture'), 0)
    saved = service.save_form('privacy', {'preferences': {'cameraCaptureAllowed': True}}, initial['version'])
    before = bytes_before(service)
    with pytest.raises(SettingsError) as caught:
        service.save_form('chat', chat_values('second-private-fixture'), initial['version'])
    assert caught.value.code == 'CONFLICT' and bytes_before(service) == before
    assert service.read() == saved


@pytest.mark.parametrize('values', [
    {'preferences': {'voiceEnabled': True}},
    {'profiles': {'voice': profile()}, 'slots': {'tts': slot('voice')}, 'preferences': {'voiceEnabled': True}},
    {'profiles': {'voice': profile(adapter='fishAudio')}, 'slots': {'tts': slot('voice'), 'surface': slot('voice')}},
])
def test_invalid_or_unsupported_voice_form_never_partially_commits(service, values):
    service.save_form('chat', chat_values(), 0)
    before = bytes_before(service)
    with pytest.raises(SettingsError):
        service.save_form('voice', values, 1)
    assert bytes_before(service) == before


def test_native_capability_cannot_be_forged_and_model_override_is_applied(service):
    service.save_form('chat', chat_values(), 0)
    with pytest.raises(SettingsError):
        service.save_form('vision', {'profiles': {'camera': profile(adapter='fishAudio', capabilities={'llm': True, 'images': True})},
                                    'slots': {'vision': slot('camera')}}, 1)
    candidate = profile(models={'vision-model': {'flags': {'supportsImages': True}}})
    saved = service.save_form('vision', {'profiles': {'camera': candidate},
                                        'slots': {'vision': slot('camera', 'vision-model')},
                                        'preferences': {'visionEnabled': True}}, 1)
    assert saved['preferences']['visionEnabled'] and saved['slots']['vision']['model'] == 'vision-model'


@pytest.mark.parametrize('step,values', [
    ('language', {'preferences': {'voiceEnabled': False}}),
    ('voice', {'preferences': {'cameraCaptureAllowed': False}}),
    ('hearing', {'slots': {'tts': None}}),
    ('privacy', {'profiles': {'other': profile()}}),
    ('start', {'preferences': {'papEnabled': False}}),
    ('providers', {'images': {'provider': 'cloud'}}),
    ('missing', {}),
    ('voice', {'preferences': {'voiceEnabled': 1}}),
    ('chat', {'unreviewed': True}),
])
def test_form_boundary_rejects_other_form_fields(step, values):
    with pytest.raises(SettingsError):
        validate_form(step, values)


def test_advanced_provider_edit_and_delete_are_atomic_and_capability_checked(service):
    saved = service.save_form('providers', {'profiles': {'spare': profile()}}, 0)
    saved = service.save_form('chat', {'slots': {'llm': slot('spare')}}, saved['version'])
    before = bytes_before(service)
    with pytest.raises(SettingsError) as caught:
        service.save_form('providers', {'profiles': {'spare': None}}, saved['version'])
    assert caught.value.code == 'IN_USE' and bytes_before(service) == before
    with pytest.raises(SettingsError):
        service.save_form('providers', {'profiles': {'spare': profile(adapter='fishAudio', capabilities={'llm': True})}}, saved['version'])
    assert bytes_before(service) == before
    saved = service.save_form('providers', {'slots': {'llm': None}, 'profiles': {'spare': None}}, saved['version'])
    assert saved['profiles'] == {} and saved['slots']['llm'] is None


def test_origin_change_requires_replacement_or_explicit_deletion(service):
    initial = service.save_form('chat', chat_values('original-private-fixture'), 0)
    before = bytes_before(service)
    with pytest.raises(SettingsError) as caught:
        service.save_form('chat', chat_values(url='https://second.invalid/v1'), initial['version'])
    assert caught.value.code == 'ORIGIN_CHANGE' and bytes_before(service) == before
    replacement = chat_values('new-private-fixture', 'https://second.invalid/v1')
    saved = service.save_form('chat', replacement, initial['version'])
    assert service.secrets.get('chat', 'https://provider.invalid') is None
    assert service.secrets.get('chat', 'https://second.invalid') == {'apiKey': 'new-private-fixture'}
    cleared = chat_values(url='https://third.invalid/v1')
    cleared['secrets'] = {'chat': {'origin': 'https://third.invalid', 'delete': True}}
    service.save_form('chat', cleared, saved['version'])
    assert service.secrets.get('chat', 'https://third.invalid') is None


@pytest.mark.parametrize('update', [
    {'origin': 'https://foreign.invalid', 'values': {'apiKey': 'fixture-key'}},
    {'origin': 'https://provider.invalid', 'values': {'apiKey': ''}},
    {'origin': 'https://provider.invalid', 'values': {}},
    {'origin': 'https://provider.invalid', 'delete': False},
    {'origin': 'https://provider.invalid', 'delete': True, 'values': {'apiKey': 'fixture-key'}},
    {'origin': 'https://provider.invalid', 'token': 'fixture-key'},
])
def test_malformed_secret_update_is_atomic(service, update):
    service.save_form('chat', chat_values('original-private-fixture'), 0)
    before = bytes_before(service)
    with pytest.raises(SettingsError):
        service.save_form('chat', {'secrets': {'chat': update}}, 1)
    assert bytes_before(service) == before


def test_secret_like_profile_extra_and_known_key_in_public_value_are_rejected(service):
    service.save_form('chat', chat_values('arbitrary-private-fixture'), 0)
    before = bytes_before(service)
    for patch in ({'slots': {'llm': slot('chat', 'arbitrary-private-fixture')}},
                  {'profiles': {'chat': profile(bodyExtras={'authorization': 'fixture-secret'})}}):
        with pytest.raises(SettingsError):
            service.save_form('chat', patch, 1)
        assert bytes_before(service) == before


def test_failed_transaction_rolls_back_form_and_credential_images(service):
    service.save_form('chat', chat_values('old-private-fixture'), 0)
    before = bytes_before(service)
    def fail(stage):
        if stage == 'secrets.dat':
            raise SettingsError('STORAGE')
    service.transaction.crash_hook = fail
    with pytest.raises(SettingsError) as caught:
        service.save_form('chat', chat_values('new-private-fixture'), 1)
    assert caught.value.code == 'STORAGE' and bytes_before(service) == before


@pytest.mark.parametrize('value', [True, -1, 10001])
def test_native_pap_limits_use_actual_configuration_admission(value):
    with pytest.raises(SettingsError):
        validate_document({**empty_settings(), 'images': {'dailyLimit': value}})


@pytest.mark.parametrize('value', ['../outside.json', 'C:/', 'C:relative.json', '//server/share/file.json',
                                  'file:///fixture.json', 'C:/parent/../fixture.json', 'bad\0path',
                                  'C:/selected.json:stream', 'C:/NUL.json', 'C:/folder./selected.json'])
def test_selected_paths_are_shape_admitted_without_opening_files(value):
    with pytest.raises(SettingsError):
        validate_form('pap', {'images': {'cardPath': value}})


def test_pap_selected_paths_and_cloud_secret_survive_restart(service, tmp_path, monkeypatch):
    service.save_form('chat', chat_values(), 0)
    card, reference = str(tmp_path / 'selected.json'), str(tmp_path / 'reference.png')
    resolve = Path.resolve
    def guarded(path, *args, **kwargs):
        if path in (Path(card), Path(reference)):
            pytest.fail('No selected asset discovery is allowed.')
        return resolve(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'resolve', guarded)
    saved = service.save_form('pap', {'preferences': {'papEnabled': True},
        'images': {'provider': 'cloud', 'preset': 'cepat', 'cardPath': card, 'referencePath': reference,
                   'cloud': {'accountId': 'a' * 32}},
        'secrets': {'pap-cloudflare': {'origin': 'https://api.cloudflare.com', 'values': {'apiKey': 'cloud-private-fixture'}}}}, 1)
    restored = SettingsService(service.paths, secret_store=SecretStore(service.paths, transform=transform)).read()
    assert restored == saved and restored['images']['cardPath'] == card
    assert service.secrets.get('pap-cloudflare', 'https://api.cloudflare.com') == {'apiKey': 'cloud-private-fixture'}
    assert not Path(card).exists() and 'cloud-private-fixture' not in json.dumps(service.export())


def test_disabled_pap_form_can_persist_explicitly_cleared_paths(service):
    saved = service.save_form('pap', {'preferences': {'papEnabled': False}, 'images': {'cardPath': '', 'referencePath': ''}}, 0)
    assert saved['images'] == {'cardPath': '', 'referencePath': ''}
    with pytest.raises(SettingsError):
        service.save_form('pap', {'preferences': {'papEnabled': True}}, saved['version'])


def test_comfy_enabled_requires_selected_workflow_and_mapping(service, tmp_path):
    paths = {'cardPath': str(tmp_path / 'card.json'), 'referencePath': str(tmp_path / 'reference.png')}
    with pytest.raises(SettingsError):
        service.save_form('pap', {'preferences': {'papEnabled': True}, 'images': {'provider': 'comfyui', **paths}}, 0)
    saved = service.save_form('pap', {'preferences': {'papEnabled': True}, 'images': {'provider': 'comfyui', **paths,
                              'workflowPath': str(tmp_path / 'workflow.json'), 'mappingPath': str(tmp_path / 'mapping.json')}}, 0)
    assert saved['preferences']['papEnabled']


def test_preview_creates_no_files_and_captures_draft_credentials(tmp_path, monkeypatch):
    paths = AppPaths(tmp_path / 'not-created')
    service = SettingsService(paths, secret_store=SecretStore(paths, transform=transform))
    monkeypatch.setattr(service.store, 'read', lambda: pytest.fail('Read-only preview must not quarantine or lock.'))
    monkeypatch.setattr(service.transaction, 'recover', lambda: pytest.fail('Preview must not recover a journal.'))
    values = chat_values('preview-private-fixture')
    candidate, resolver = service.preview_form('chat', values, 0)
    values['secrets']['chat']['values']['apiKey'] = 'mutated-private-fixture'
    assert candidate['version'] == 0 and candidate['slots']['llm'] == slot('chat')
    assert resolver.profile_secrets('chat', profile()) == {'apiKey': 'preview-private-fixture', 'headers': {}, 'slotBodyExtras': {}}
    assert not paths.root.exists()


def test_preview_and_save_admit_same_candidate_without_exposing_later_keys(service):
    initial = service.save_form('chat', chat_values('first-private-fixture'), 0)
    patch = chat_values('draft-private-fixture')
    before = bytes_before(service)
    candidate, resolver = service.preview_form('chat', patch, initial['version'])
    assert bytes_before(service) == before
    saved = service.save_form('chat', patch, initial['version'])
    assert {**candidate, 'version': saved['version']} == saved
    service.save_form('chat', chat_values('later-private-fixture'), saved['version'])
    assert resolver.profile_secrets('chat', profile())['apiKey'] == 'draft-private-fixture'
    assert resolver.profile_secrets('chat', profile('https://foreign.invalid/v1')) == {'headers': {}, 'slotBodyExtras': {}}


def test_preview_preserves_corrupt_settings_or_existing_journal(service):
    service.paths.settings_file.write_bytes(b'{private-corrupt-fixture')
    before = bytes_before(service)
    with pytest.raises(SettingsError):
        service.preview_form('chat', chat_values())
    assert bytes_before(service) == before
    service.transaction.journal.write_bytes(b'private-corrupt-journal')
    before = bytes_before(service)
    with pytest.raises(RecoveryRequired):
        service.preview_form('chat', chat_values())
    assert bytes_before(service) == before


def test_preview_conflicts_on_revision_or_changing_byte_image(service, monkeypatch):
    saved = service.save_form('chat', chat_values('original-private-fixture'), 0)
    with pytest.raises(SettingsError) as caught:
        service.preview_form('chat', chat_values(), saved['version'] - 1)
    assert caught.value.code == 'CONFLICT'
    import amika.settings.service as module
    real = module.read_bounded
    secret_reads = 0
    def changed(path, limit):
        nonlocal secret_reads
        raw = real(path, limit)
        if path == service.paths.secrets_file:
            secret_reads += 1
            if secret_reads == 2:
                return b'different captured image'
        return raw
    before = bytes_before(service)
    monkeypatch.setattr(module, 'read_bounded', changed)
    with pytest.raises(SettingsError) as caught:
        service.preview_form('chat', chat_values(), saved['version'])
    assert caught.value.code == 'CONFLICT' and bytes_before(service) == before
