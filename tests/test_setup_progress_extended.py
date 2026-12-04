"""Version-1 progress resumes optional forms without inspecting model assets."""

from copy import deepcopy
import json

import pytest

from amika.core.paths import AppPaths
from amika.settings.forms import STEP_NAMES, resume_steps
from amika.settings.schema import SettingsError, empty_settings
from amika.setup.progress import SetupProgress


def configured():
    return {**empty_settings(), 'profiles': {'chat': {'adapter': 'openaiCompatible', 'baseUrl': 'https://provider.invalid/v1'}},
            'slots': {'llm': {'profile': 'chat', 'model': 'fixture-model'}}}


def receipt(*steps):
    return {'schemaVersion': 1, 'language': 'id', 'avatarPath': 'C:/explicit/model.model3.json',
            'completedSteps': list(steps)}


def configured_voice_vision():
    document = configured()
    document['profiles'].update({
        'voice': {'adapter': 'fishAudio', 'baseUrl': 'wss://voice.invalid/v1'},
        'camera': {'adapter': 'openaiCompatible', 'baseUrl': 'https://camera.invalid/v1',
                   'flags': {'supportsImages': True}},
    })
    document['slots'].update({'tts': {'profile': 'voice', 'model': 'fixture-model'},
                              'vision': {'profile': 'camera', 'model': 'fixture-model'},
                              'reflection': {'followLlm': True}, 'visionFilter': {'followLlm': True}})
    document['preferences'] = {'voiceEnabled': True, 'visionEnabled': True}
    return document


def test_all_optional_steps_roundtrip_in_legacy_structure(tmp_path):
    progress = SetupProgress(AppPaths(tmp_path))
    for step in STEP_NAMES:
        progress.complete(step, **({'language': 'en'} if step == 'language' else {}))
    restored = SetupProgress(AppPaths(tmp_path)).read()
    assert set(restored) == {'schemaVersion', 'language', 'avatarPath', 'completedSteps'}
    assert restored['schemaVersion'] == 1 and restored['language'] == 'en'
    assert restored['completedSteps'] == list(STEP_NAMES)
    progress.invalidate('voice', 'privacy')
    assert progress.read()['completedSteps'] == [step for step in STEP_NAMES if step not in ('voice', 'privacy')]
    assert not (tmp_path / 'settings.json').exists()


def test_old_completed_slice_resumes_at_voice_and_preserves_receipt():
    document, progress = configured(), receipt('language', 'avatar', 'chat')
    before = deepcopy((document, progress))
    assert resume_steps(document, progress) == STEP_NAMES[3:]
    assert (document, progress) == before


def test_new_empty_progress_starts_at_language():
    progress = receipt()
    progress['avatarPath'] = ''
    assert resume_steps(empty_settings(), progress) == STEP_NAMES


def test_required_changes_retire_stale_completed_start():
    document, progress = configured(), receipt(*STEP_NAMES)
    assert resume_steps(document, progress) == ()
    document['ui']['language'] = 'en'
    assert resume_steps(document, progress) == ()
    progress['completedSteps'].remove('language')
    assert resume_steps(document, progress) == ('language', 'start')
    document['slots']['llm'] = None
    assert resume_steps(document, progress) == ('language', 'chat', 'start')
    progress['avatarPath'] = ''
    assert resume_steps(document, progress) == ('language', 'avatar', 'chat', 'start')


@pytest.mark.parametrize('preference,step', [('voiceEnabled', 'voice'), ('pttEnabled', 'hearing'),
    ('handsFreeEnabled', 'hearing'), ('visionCommentaryEnabled', 'vision'), ('papEnabled', 'pap')])
def test_unconfigured_enabled_optional_feature_retires_only_its_receipt(preference, step):
    document = configured()
    document['preferences'] = {preference: True}
    assert resume_steps(document, receipt(*STEP_NAMES)) == (step,)


def test_local_vision_receipt_is_valid_without_analysis_provider():
    document = configured()
    document['preferences'] = {'visionEnabled': True, 'screenCaptureAllowed': True}
    assert resume_steps(document, receipt(*STEP_NAMES)) == ()


@pytest.mark.parametrize('missing,expected', [
    (None, ()), ('voiceEnabled', ('voice',)), ('tts', ('voice',)),
    ('llm', ('chat', 'voice', 'start')), ('reflection', ('voice',)),
])
def test_automatic_conversation_receipt_requires_voice_tts_chat_and_reflection(missing, expected):
    document = configured_voice_vision()
    document['preferences']['automaticConversationEnabled'] = True
    if missing in document['preferences']:
        document['preferences'][missing] = False
    elif missing:
        document['slots'][missing] = None
    before = deepcopy(document)
    assert resume_steps(document, receipt(*STEP_NAMES)) == expected
    assert document == before


@pytest.mark.parametrize('missing,expected', [
    (None, ()), ('voiceEnabled', ('vision',)), ('tts', ('voice', 'vision')),
    ('visionEnabled', ('vision',)), ('vision', ('vision',)),
    ('visionFilter', ('vision',)),
])
def test_commentary_receipt_requires_voice_tts_enabled_vision_and_filter(missing, expected):
    document = configured_voice_vision()
    document['preferences']['visionCommentaryEnabled'] = True
    if missing in document['preferences']:
        document['preferences'][missing] = False
    elif missing:
        document['slots'][missing] = None
    before = deepcopy(document)
    assert resume_steps(document, receipt(*STEP_NAMES)) == expected
    assert document == before


def test_inherited_memory_writer_remains_ready_but_missing_writer_retires_receipt():
    document = configured()
    document['preferences'] = {'memoryEnabled': True}
    assert resume_steps(document, receipt(*STEP_NAMES)) == ()
    document['slots']['memoryWriter'] = None
    assert resume_steps(document, receipt(*STEP_NAMES)) == ('memory',)


def test_disabled_optional_forms_do_not_need_providers_or_private_paths():
    document = configured()
    document['images'] = {'provider': 'cloud', 'cardPath': '', 'referencePath': ''}
    assert resume_steps(document, receipt(*STEP_NAMES)) == ()


def test_advanced_provider_form_is_not_a_setup_receipt(tmp_path):
    progress = SetupProgress(AppPaths(tmp_path))
    with pytest.raises(ValueError):
        progress.complete('providers')
    assert not progress.path.exists()


@pytest.mark.parametrize('change', [{'completedSteps': ['voice', 'voice']}, {'completedSteps': ['providers']},
                                  {'completedSteps': [[1]]}, {'schemaVersion': True}, {'extra': True}])
def test_invalid_extended_progress_is_preserved(tmp_path, change):
    progress = SetupProgress(AppPaths(tmp_path))
    value = {**receipt(), **change}
    original = json.dumps(value).encode()
    progress.path.write_bytes(original)
    with pytest.raises(ValueError):
        progress.complete('voice')
    assert progress.path.read_bytes() == original
    with pytest.raises(SettingsError):
        resume_steps(configured(), value)
