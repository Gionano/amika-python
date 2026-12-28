"""Pure admission and revision-safe patches for native setup/settings forms."""

from copy import deepcopy

from .schema import (IMAGE_PATH_FIELDS, PREFERENCE_FIELDS, SLOT_NAMES, SettingsError,
                     bounded, endpoint, identifier, object_fields, validate_document,
                     validate_images, validate_personality, validate_preferences, validate_profile,
                     validate_slot, validate_vision)
from .secrets import validate_secret_values
from amika.setup.progress import REQUIRED_SETUP_STEPS, STEP_NAMES


DEFAULT_PREFERENCES = {name: False for name in PREFERENCE_FIELDS}
FORM_SLOTS = {
    'language': (), 'personality': (), 'chat': ('llm', 'surface', 'reflection', 'router', 'planner'),
    'voice': ('tts', 'surface', 'reflection', 'router'), 'hearing': ('stt',),
    'vision': ('vision', 'visionFilter'), 'pap': ('planner',),
    'memory': ('memoryWriter', 'memoryEmbedding'), 'privacy': (), 'start': (),
    'providers': SLOT_NAMES,
}
FORM_PREFERENCES = {
    'language': (), 'personality': (), 'chat': (), 'voice': ('voiceEnabled', 'automaticConversationEnabled'),
    'hearing': ('pttEnabled', 'handsFreeEnabled'),
    'vision': ('visionEnabled', 'visionCommentaryEnabled'), 'pap': ('papEnabled',),
    'memory': ('memoryEnabled',), 'privacy': ('screenCaptureAllowed', 'cameraCaptureAllowed'),
    'start': (), 'providers': (),
}


def form_preferences(document):
    """Return defaults without changing a legacy version-1 document."""
    supplied = document.get('preferences', {})
    validate_preferences(supplied)
    return {**DEFAULT_PREFERENCES, **supplied}


def _has_secret_string(value):
    if isinstance(value, str):
        return bool(value)
    return isinstance(value, dict) and any(_has_secret_string(item) for item in value.values())


def validate_form(step, values):
    if step not in FORM_SLOTS:
        raise SettingsError()
    allowed = set()
    if FORM_SLOTS[step]:
        allowed.update(('profiles', 'slots', 'secrets'))
    if FORM_PREFERENCES[step]:
        allowed.add('preferences')
    if step == 'language':
        allowed.add('ui')
    if step in ('pap', 'memory'):
        allowed.add('images' if step == 'pap' else 'memory')
    if step == 'vision':
        allowed.add('vision')
    if step == 'personality':
        allowed.add('personality')
    object_fields(values, allowed)
    checked = deepcopy(bounded(values))
    if 'ui' in checked:
        object_fields(checked['ui'], ('language', 'theme'))
        if checked['ui'].get('theme', 'system') not in ('system', 'light', 'dark'):
            raise SettingsError()
        if checked['ui'].get('language') not in ('id', 'en'):
            raise SettingsError()
    if 'preferences' in checked:
        object_fields(checked['preferences'], FORM_PREFERENCES[step])
        validate_preferences(checked['preferences'])
    if 'images' in checked:
        validate_images(checked['images'])
    if 'vision' in checked:
        validate_vision(checked['vision'])
    if 'personality' in checked:
        checked['personality'] = validate_personality(checked['personality'])
    if 'memory' in checked:
        candidate = {'schemaVersion': 1, 'profiles': {}, 'slots': {},
                     'ui': {'language': 'id'}, 'memory': checked['memory']}
        validate_document(candidate)
    profiles = checked.get('profiles', {})
    if type(profiles) is not dict or len(profiles) > 32:
        raise SettingsError()
    for profile_id, profile in profiles.items():
        identifier(profile_id)
        if profile_id == 'pap-cloudflare':
            raise SettingsError()
        if profile is not None:
            admitted, _ = validate_profile(profile)
            if 'id' in admitted and admitted['id'] != profile_id:
                raise SettingsError()
            profiles[profile_id] = admitted
    slots = object_fields(checked.get('slots', {}), FORM_SLOTS[step])
    for name, slot in slots.items():
        slots[name], _ = validate_slot(slot)
    secrets = checked.get('secrets', {})
    if type(secrets) is not dict or len(secrets) > 33:
        raise SettingsError()
    for profile_id, update in secrets.items():
        identifier(profile_id)
        object_fields(update, ('origin', 'values', 'delete'))
        if profile_id == 'pap-cloudflare' and step != 'pap':
            raise SettingsError()
        origin = update.get('origin')
        if endpoint(origin, websocket=isinstance(origin, str) and origin.startswith(('ws:', 'wss:'))) != origin:
            raise SettingsError()
        if 'delete' in update:
            if update['delete'] is not True or 'values' in update:
                raise SettingsError()
        elif 'values' in update:
            update['values'] = validate_secret_values(update['values'])
            if not _has_secret_string(update['values']):
                raise SettingsError()
        else:
            raise SettingsError()
    return checked


def slot_available(document, name):
    """Check native capability/model admission without constructing a provider."""
    from amika.providers.adapters import deep_merge
    from amika.providers.registry import CAPABILITIES, SLOT_CAPABILITIES
    from amika.providers.speech_text import ELEVEN_MODELS, valid_voice
    from .service import resolve_slot
    slot = resolve_slot(document, name)
    if not slot or not slot.get('profile'):
        return False
    source = document['profiles'].get(slot['profile'])
    if not source:
        return False
    profile = deep_merge(source, source.get('models', {}).get(slot['model']))
    adapter = profile['adapter']
    capabilities = dict(CAPABILITIES[adapter])
    for capability, flag in (('images', 'supportsImages'), ('jsonMode', 'supportsJsonMode'), ('stt', 'supportsStt')):
        if flag in profile.get('flags', {}):
            capabilities[capability] = profile['flags'][flag]
    capabilities.update(profile.get('capabilities', {}))
    required = SLOT_CAPABILITIES[name]
    operation = 'llm' if name == 'vision' else required
    implemented = adapter == 'openaiCompatible' if operation == 'stt' else CAPABILITIES[adapter].get(operation)
    if not implemented or not capabilities.get(required) or name == 'vision' and not capabilities.get('llm'):
        return False
    if adapter == 'elevenLabs':
        params = slot.get('params', {})
        if slot['model'] not in ELEVEN_MODELS or not valid_voice(params.get('voice')) or params.get('format', 'mp3') != 'mp3':
            return False
    return True


def _pap_configured(document):
    images = document.get('images', {})
    if not all(images.get(field) for field in IMAGE_PATH_FIELDS[:2]):
        return False
    provider = images.get('provider', 'auto')
    if provider in ('auto', 'comfyui', 'comfyui-managed') and not all(images.get(field) for field in IMAGE_PATH_FIELDS[2:]):
        return False
    if provider == 'cloud' and not images.get('cloud', {}).get('accountId'):
        return False
    return True


def _form_configured(step, document):
    """Admit a form's own capabilities without blocking prerequisite revocation."""
    prefs = form_preferences(document)
    if step == 'chat':
        return slot_available(document, 'llm')
    if step == 'voice':
        return ((not prefs['voiceEnabled'] or slot_available(document, 'tts'))
                and (not prefs['automaticConversationEnabled'] or
                     slot_available(document, 'llm') and slot_available(document, 'reflection')))
    if step == 'hearing':
        return not (prefs['pttEnabled'] or prefs['handsFreeEnabled']) or slot_available(document, 'stt')
    if step == 'vision':
        return (not prefs['visionCommentaryEnabled']
                or slot_available(document, 'vision') and slot_available(document, 'visionFilter'))
    if step == 'pap':
        return not prefs['papEnabled'] or _pap_configured(document)
    if step == 'memory':
        return not prefs['memoryEnabled'] or slot_available(document, 'memoryWriter')
    return True


def _step_configured(step, document):
    """Retire receipts when an enabled feature's cross-form prerequisites lapse."""
    if not _form_configured(step, document):
        return False
    prefs = form_preferences(document)
    if step == 'voice' and prefs['automaticConversationEnabled']:
        return prefs['voiceEnabled'] and slot_available(document, 'tts')
    if step == 'vision' and prefs['visionCommentaryEnabled']:
        return (prefs['voiceEnabled'] and slot_available(document, 'tts')
                and prefs['visionEnabled'])
    return True


def apply_form(step, values, document, records):
    """Apply an admitted sparse form inside the settings writer transaction."""
    from .service import resolve_slot
    # A local capture edit can preserve an older commentary preference with an unavailable provider.
    check_commentary = step == 'vision' and (
        not {'slots', 'profiles', 'secrets'}.isdisjoint(values)
        or (values.get('preferences', {}).get('visionCommentaryEnabled', False)
            and not document.get('preferences', {}).get('visionCommentaryEnabled', False)))
    if 'personality' in values:
        document['personality'] = deepcopy(values['personality'])
    for section in ('ui', 'preferences', 'images', 'memory', 'vision'):
        if section in values:
            current = deepcopy(document.get(section, {}))
            current.update(deepcopy(values[section]))
            if section == 'images' and 'cloud' in values[section]:
                current['cloud'] = {**document.get('images', {}).get('cloud', {}),
                                    **values[section]['cloud']}
            document[section] = current
    for name, slot in values.get('slots', {}).items():
        document['slots'][name] = deepcopy(slot)
    associated = {slot['profile'] for name in FORM_SLOTS[step]
                  if (slot := resolve_slot(document, name)) and slot.get('profile')}
    for profile_id in (*values.get('profiles', {}), *values.get('secrets', {})):
        if step != 'providers' and profile_id not in associated and not (step == 'pap' and profile_id == 'pap-cloudflare'):
            raise SettingsError()
    updates = values.get('secrets', {})
    for profile_id, profile in values.get('profiles', {}).items():
        if profile is None:
            if any(slot and slot.get('profile') == profile_id for slot in document['slots'].values()):
                raise SettingsError('IN_USE')
            document['profiles'].pop(profile_id, None)
            records.pop(profile_id, None)
            continue
        origin = endpoint(profile['baseUrl'], websocket=profile['adapter'] == 'fishAudio')
        old_record = records.get(profile_id)
        if old_record and old_record['origin'] != origin and profile_id not in updates:
            raise SettingsError('ORIGIN_CHANGE')
        document['profiles'][profile_id] = deepcopy(profile)
    for profile_id, update in updates.items():
        profile = document['profiles'].get(profile_id)
        if profile_id == 'pap-cloudflare':
            origin = 'https://api.cloudflare.com'
        elif profile is not None:
            origin = endpoint(profile['baseUrl'], websocket=profile['adapter'] == 'fishAudio')
        else:
            raise SettingsError('NOT_FOUND')
        if update['origin'] != origin:
            raise SettingsError()
        if update.get('delete'):
            records.pop(profile_id, None)
        else:
            previous = records.get(profile_id)
            existing = previous['values'] if previous and previous['origin'] == origin else {}
            records[profile_id] = {'origin': origin, 'values': {**existing, **deepcopy(update['values'])}}
    checked = validate_document(document, persisted='version' in document)
    changed_slots, changed_profiles = set(values.get('slots', {})), set(values.get('profiles', {}))
    for name, slot in checked['slots'].items():
        actual = resolve_slot(checked, name)
        affected = (name in changed_slots or actual and actual.get('profile') in changed_profiles
                    or slot and slot.get('followLlm') and 'llm' in changed_slots)
        if affected and slot and not slot_available(checked, name):
            raise SettingsError('NOT_FOUND' if slot.get('profile') not in checked['profiles'] and not slot.get('followLlm') else 'INVALID_SETTINGS')
    if step == 'chat' and not _form_configured('chat', checked):
        raise SettingsError()
    if (step in ('voice', 'hearing', 'pap', 'memory') or check_commentary) and not _form_configured(step, checked):
        raise SettingsError()
    return checked, records


def resume_steps(document, progress):
    """Revalidate receipts without reopening the initial language choice after an edit."""
    checked = validate_document(document, persisted='version' in document)
    if (type(progress) is not dict or set(progress) != {'schemaVersion', 'language', 'avatarPath', 'completedSteps'}
            or type(progress.get('schemaVersion')) is not int or progress['schemaVersion'] != 1
            or progress.get('language') not in ('id', 'en')
            or not isinstance(progress.get('avatarPath'), str) or len(progress['avatarPath']) > 4096
            or type(progress.get('completedSteps')) is not list
            or any(not isinstance(step, str) or step not in STEP_NAMES for step in progress['completedSteps'])
            or len(set(progress['completedSteps'])) != len(progress['completedSteps'])):
        raise SettingsError()
    completed = set(progress['completedSteps'])
    if not progress['avatarPath']:
        completed.discard('avatar')
    for step in ('chat', 'voice', 'hearing', 'vision', 'pap', 'memory'):
        if not _step_configured(step, checked):
            completed.discard(step)
    if not REQUIRED_SETUP_STEPS.issubset(completed):
        completed.discard('start')
    return tuple(step for step in STEP_NAMES if step not in completed)
