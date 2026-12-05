"""Avatar drafts stay lexical and preserve explicit action ownership."""

from copy import deepcopy
from pathlib import Path, PureWindowsPath

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QApplication

from amika.avatar.bank_assets import BankFile, BankSelection, _manifest_hash, bank_selection_to_wire
from amika.ui import avatar_settings_form
from amika.ui.avatar_settings_form import AvatarSettingsForm


MODEL = r'C:\selected\avatar\fixture.model3.json'
SOURCE = r'C:\selected\source'
BANK = r'C:\selected\bank'


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication(['avatar-settings-form'])


def dispose(widget, app):
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.fixture
def form(app):
    widget = AvatarSettingsForm(language='en')
    yield widget
    dispose(widget, app)


def native_renderer(*, bank=False):
    metadata = None
    if bank:
        files = (BankFile('banks.json', 2, 'a' * 64), BankFile('effects.json', 2, 'b' * 64))
        metadata = bank_selection_to_wire(BankSelection(Path(BANK), files, _manifest_hash(files)))
    return {'backend': 'native-core', 'core_dll': r'C:\reviewed\Core.dll',
            'core_sha256': 'c' * 64, 'shader_dir': r'C:\reviewed\shaders',
            'bank_directory': BANK if bank else None, 'bank': metadata,
            'framing': {'profile': 'witch', 'body_mode': 'half', 'show_wings': False}}


def snapshot(*, renderer=None):
    return {'avatar_path': MODEL, 'renderer': renderer or {'backend': 'legacy'},
            'revision': {'model': 'saved-model-revision', 'renderer': 'saved-renderer-revision'},
            'progress': {'avatar': {'status': 'saved'}}}


def discovery(*, source=SOURCE, kind='folder', candidates=None):
    return {'source': source, 'kind': kind,
            'candidates': candidates if candidates is not None else ['one/fixture.model3.json']}


def imported():
    return {'model_path': r'C:\owned\imports\new-model\fixture.model3.json',
            'import_id': 'fixture_import-1', 'file_count': 7, 'total_bytes': 1024,
            'receipt_sha256': 'd' * 64}


def choose(combo, value):
    combo.setCurrentIndex(combo.findData(value))


def test_character_profile_offers_only_witch_in_both_languages(form):
    for language in ('en', 'id'):
        form.set_language(language)
        assert form.avatar_profile.count() == 1
        assert form.avatar_profile.currentData() == 'witch'
        assert form.avatar_profile.currentText() == 'Witch'


def test_software_choice_loads_and_survives_language_changes(form):
    software = {'backend': 'legacy', 'graphics': 'software'}
    form.load(snapshot(renderer=software))
    assert not form.dirty and form.backend.currentData() == 'software'
    assert not form.core_dll.isEnabled()
    for language, label in (('id', 'CPU (perangkat lunak)'), ('en', 'CPU (software)')):
        form.set_language(language)
        assert form.backend.currentText() == label
        assert not form.dirty and form.values()['renderer'] == software
    choose(form.backend, 'legacy')
    assert form.dirty and form.values()['renderer'] == {'backend': 'legacy'}
    choose(form.backend, 'software')
    assert not form.dirty


def test_saved_standard_profile_remains_an_explicit_unsaved_witch_draft(form):
    saved = snapshot(renderer=native_renderer())
    saved['renderer']['framing']['profile'] = 'standard'
    before = deepcopy(saved)
    form.load(saved)
    assert form.dirty and form.values()['renderer']['framing']['profile'] == 'witch'
    assert form.saved_revision == saved['revision'] and saved == before
    assert 'Save' in form.status.text()
    updated = deepcopy(saved)
    updated['renderer']['framing']['profile'] = 'witch'
    form.load(updated)
    assert not form.dirty


def test_constructor_load_and_values_never_access_files_or_prepare_native(app, monkeypatch):
    from amika.avatar import bank_assets, renderer_selection
    from amika.providers.registry import ProviderRegistry
    from amika.settings.service import SettingsService

    saved = snapshot(renderer=native_renderer(bank=True))

    def forbidden(*args, **kwargs):
        raise AssertionError('Draft form performed I/O or native preparation')

    with monkeypatch.context() as patch:
        for method in ('open', 'read_bytes', 'read_text', 'stat', 'exists', 'is_file', 'is_dir', 'resolve'):
            patch.setattr(Path, method, forbidden)
        patch.setattr(renderer_selection, 'prepare_renderer_selection', forbidden)
        patch.setattr(avatar_settings_form, 'prepare_renderer_selection', forbidden, raising=False)
        patch.setattr(bank_assets, 'prepare_bank_selection', forbidden)
        patch.setattr(SettingsService, 'read', forbidden)
        patch.setattr(ProviderRegistry, '__init__', forbidden)
        widget = AvatarSettingsForm(language='en')
        widget.load(saved)
        assert widget.values() == {'model_path': MODEL, 'renderer': saved['renderer']}
        widget.source_path.setText(SOURCE)
        assert widget.set_candidates(discovery())
        assert widget.request_discovery() and widget.request_import() and widget.request_validation()
        assert widget.set_imported(imported())
        widget.set_language('id')
        assert widget.values()['renderer'] == saved['renderer']
    dispose(widget, app)


def test_dirty_tracking_is_canonical_while_revisions_fence_every_edit_and_load(form):
    saved = snapshot(renderer=native_renderer())
    form.load(saved)
    first = form.revision
    edits = []
    form.changed.connect(edits.append)
    form.model_path.setText('  c:/SELECTED/avatar/fixture.model3.json  ')
    form.core_dll.setText('c:/REVIEWED/Core.dll')
    form.core_sha256.setText('  ' + 'C' * 64 + '  ')
    assert not form.dirty and form.revision > first
    assert edits == sorted(set(edits)) and edits[-1] == form.revision
    form.model_path.setText(r'C:\selected\other.model3.json')
    assert form.dirty
    before_load, edit_count = form.revision, len(edits)
    form.load(saved)
    assert form.revision > before_load and len(edits) == edit_count and not form.dirty
    assert form.saved_revision == saved['revision'] and form.draft_revision == form.revision
    saved['revision']['model'] = 'external-mutation'
    saved['progress']['avatar']['status'] = 'external-mutation'
    assert form.saved_revision['model'] == 'saved-model-revision'
    assert form.progress['avatar']['status'] == 'saved'


def test_model_and_renderer_drafts_remain_independent(form):
    form.load(snapshot(renderer=native_renderer()))
    renderer = form.values()['renderer']
    changed_model = r'C:\selected\other.model3.json'
    form.model_path.setText(changed_model)
    assert form.values()['renderer'] == renderer
    choose(form.body_mode, 'full')
    assert form.values()['model_path'] == changed_model
    choose(form.backend, 'legacy')
    assert form.values() == {'model_path': changed_model, 'renderer': {'backend': 'legacy'}}
    assert not form.core_dll.isEnabled()
    choose(form.backend, 'native-core')
    assert form.values()['renderer']['framing']['body_mode'] == 'full'
    assert form.core_dll.text() == renderer['core_dll'] and form.core_dll.isEnabled()


def test_empty_loaded_selection_is_clean_but_cannot_validate(form):
    events = []
    form.validate_requested.connect(lambda: events.append('validate'))
    assert not form.dirty and not form.validate_button.isEnabled()
    with pytest.raises(ValueError):
        form.values()
    assert not form.request_validation() and not events
    assert form.status.textFormat() == Qt.TextFormat.PlainText


@pytest.mark.parametrize('field,value', [
    ('model_path', 'relative.model3.json'), ('model_path', r'C:\selected\..\fixture.model3.json'),
    ('model_path', r'C:\selected\fixture.json'), ('model_path', 'C:\\selected\\bad\0.model3.json'),
    ('core_dll', 'Core.dll'), ('shader_directory', r'C:\selected\..\shaders'),
    ('bank_directory', 'relative-bank'), ('core_sha256', 'unreviewed'),
])
def test_invalid_lexical_drafts_refuse_values_and_validation(form, field, value):
    form.load(snapshot(renderer=native_renderer()))
    events = []
    form.validate_requested.connect(lambda: events.append('validate'))
    getattr(form, field).setText(value)
    with pytest.raises(ValueError):
        form.values()
    assert form.dirty and not form.request_validation() and not events


def test_validation_emits_only_an_explicit_request_without_changing_draft(form):
    form.load(snapshot(renderer=native_renderer()))
    events = []
    form.validate_requested.connect(lambda: events.append('validate'))
    before, revision = form.values(), form.revision
    form.validate_button.click()
    assert events == ['validate'] and form.values() == before and form.revision == revision
    assert not form.dirty and form.progress == {'avatar': {'status': 'saved'}}


def test_transient_sources_advance_revision_without_changing_saved_selection(form):
    form.load(snapshot())
    before, revision = form.values(), form.revision
    form.source_path.setText(SOURCE)
    form.set_candidates(discovery())
    assert not form.dirty and form.values() == before and form.revision > revision
    form.source_path.setText(SOURCE + '-new')
    assert form.candidates.count() == 0 and not form.import_button.isEnabled()
    before_result = form.revision
    assert not form.set_candidates(discovery())
    assert form.revision == before_result and form.candidates.count() == 0
    form.source_path.setText(SOURCE)
    form.set_candidates(discovery())
    choose(form.source_kind, 'zip')
    assert form.candidates.count() == 0 and not form.import_button.isEnabled()
    assert not form.set_candidates(discovery())


def test_multiple_candidates_need_explicit_selection_and_import_preserves_model(form):
    form.load(snapshot())
    form.source_path.setText(SOURCE)
    candidates = ['one/fixture.model3.json', 'two/fixture.model3.json']
    events = []
    form.import_requested.connect(lambda source, candidate: events.append((source, candidate)))
    form.set_candidates(discovery(candidates=candidates))
    assert form.candidates.currentData() is None and not form.import_button.isEnabled()
    assert not form.request_import() and not events
    choose(form.candidates, candidates[1])
    before, revision = form.values(), form.revision
    assert form.import_button.isEnabled() and form.request_import()
    assert events == [(SOURCE, candidates[1])]
    assert form.values() == before and form.revision == revision and not form.dirty
    assert form.last_import is None


def test_single_and_empty_candidate_results_enable_only_admitted_imports(form):
    form.source_path.setText(SOURCE)
    form.set_candidates(discovery())
    assert form.candidates.currentData() == 'one/fixture.model3.json'
    assert form.import_button.isEnabled()
    form.candidates.addItem('unadmitted.model3.json', 'unadmitted.model3.json')
    choose(form.candidates, 'unadmitted.model3.json')
    assert not form.request_import()
    form.set_candidates(discovery(candidates=[]))
    assert form.candidates.currentData() is None and not form.import_button.isEnabled()
    assert 'No model candidate' in form.status.text()
    assert not form.request_import()


@pytest.mark.parametrize('candidates', [
    ['../escape.model3.json'], [r'C:\absolute.model3.json'], ['fixture.json'],
    ['model:stream.model3.json'], ['one.model3.json', 'ONE.model3.json'],
    [False], ['bad\0.model3.json'], [f'{index}.model3.json' for index in range(257)],
])
def test_malformed_discovery_cannot_replace_admitted_candidates(form, candidates):
    form.source_path.setText(SOURCE)
    form.set_candidates(discovery())
    revision = form.revision
    with pytest.raises(ValueError):
        form.set_candidates(discovery(candidates=candidates))
    assert form.revision == revision and form.candidates.currentData() == 'one/fixture.model3.json'
    assert form.request_import()


def test_discovery_emits_source_only_and_requires_a_valid_zip_path(form):
    events = []
    form.discover_requested.connect(events.append)
    form.source_path.setText('relative')
    assert not form.request_discovery() and not events
    choose(form.source_kind, 'zip')
    form.source_path.setText(SOURCE)
    assert not form.request_discovery() and not events
    form.source_path.setText('  C:/selected/fixture.ZIP  ')
    revision = form.revision
    assert form.request_discovery() and events == [r'C:\selected\fixture.ZIP']
    assert form.revision == revision and form.candidates.count() == 0


def test_import_receipt_updates_only_model_draft_and_preserves_saved_baseline(form):
    form.load(snapshot(renderer=native_renderer(bank=True)))
    before, revision = form.values(), form.revision
    progress, saved_revision = deepcopy(form.progress), deepcopy(form.saved_revision)
    receipt = imported()
    assert form.set_imported(receipt)
    assert form.values() == {'model_path': receipt['model_path'], 'renderer': before['renderer']}
    assert form.dirty and form.revision > revision
    assert form.progress == progress and form.saved_revision == saved_revision
    assert '7 files (1024 bytes)' in form.status.text()
    assert 'Save this selection' in form.status.text()
    receipt['import_id'] = 'external-mutation'
    assert form.last_import['import_id'] == 'fixture_import-1'
    revision = form.revision
    assert form.set_imported(imported()) and form.revision > revision
    form.model_path.setText(MODEL)
    assert form.last_import is None and form.status.text() == '' and not form.dirty


@pytest.mark.parametrize('field,value', [
    ('model_path', '../fixture.model3.json'), ('import_id', '../escape'), ('import_id', True),
    ('file_count', True), ('file_count', 0), ('file_count', 100001),
    ('total_bytes', -1), ('total_bytes', 2**40 + 1), ('receipt_sha256', 'not-a-hash'),
])
def test_malformed_import_receipt_cannot_mutate_draft(form, field, value):
    form.load(snapshot())
    form.set_imported(imported())
    before, revision, last = form.values(), form.revision, deepcopy(form.last_import)
    receipt = imported()
    receipt[field] = value
    with pytest.raises(ValueError):
        form.set_imported(receipt)
    assert form.values() == before and form.revision == revision and form.last_import == last


def test_busy_fences_worker_actions_while_drafts_remain_editable(form):
    form.load(snapshot(renderer=native_renderer()))
    form.source_path.setText(SOURCE)
    form.set_candidates(discovery())
    events = []
    form.discover_requested.connect(lambda *_: events.append('discover'))
    form.import_requested.connect(lambda *_: events.append('import'))
    form.validate_requested.connect(lambda: events.append('validate'))
    revision = form.revision
    form.set_busy(True)
    assert not any(button.isEnabled() for button in
                   (form.discover_button, form.import_button, form.validate_button))
    assert not form.request_discovery() and not form.request_import() and not form.request_validation()
    assert not events and form.revision == revision
    assert all(field.isEnabled() for field in (form.model_path, form.source_path, form.source_kind,
                                              form.candidates, form.core_dll, form.core_sha256,
                                              form.shader_directory, form.bank_directory, form.body_mode))
    form.model_path.setText(r'C:\selected\edited.model3.json')
    choose(form.body_mode, 'full')
    assert form.revision > revision and form.dirty
    form.set_busy(False)
    assert all(button.isEnabled() for button in
               (form.discover_button, form.import_button, form.validate_button))


def test_language_changes_preserve_values_revisions_and_candidate_paths(form):
    form.load(snapshot(renderer=native_renderer()))
    form.source_path.setText(SOURCE)
    paths = ['one/fixture.model3.json', 'two/fixture.model3.json']
    form.set_candidates(discovery(candidates=paths))
    form.model_path.setText(imported()['model_path'])
    before, revision = form.values(), form.revision
    state = form.snapshot()
    form.set_language('id')
    assert form.values() == before and form.revision == revision and form.snapshot() == state
    assert form.candidates.itemText(0) == 'Pilih model'
    assert [form.candidates.itemText(index) for index in (1, 2)] == paths
    assert form.validate_button.text() == 'Validasi avatar terpilih'
    form.set_language('en')
    assert form.values() == before and form.revision == revision
    assert form.candidates.itemText(0) == 'Choose model'
    assert form.status.text() == 'Choose one of the 2 discovered models.'
    with pytest.raises(ValueError):
        form.set_language('unsupported')
    assert form.values() == before and form.revision == revision


def test_snapshot_and_clear_secrets_do_not_expose_or_change_drafts(form):
    form.load(snapshot())
    form.model_path.setText(imported()['model_path'])
    before, revision = form.values(), form.revision
    assert form.snapshot() == {'revision': revision, 'dirty': True}
    form.clear_secrets()
    assert form.values() == before and form.revision == revision


def test_bank_manifest_survives_matching_path_and_cannot_return_after_path_change(form):
    saved = snapshot(renderer=native_renderer(bank=True))
    form.load(saved)
    expected = deepcopy(saved['renderer']['bank'])
    saved['renderer']['bank']['files'][0]['sha256'] = 'e' * 64
    form.bank_directory.setText('c:/SELECTED/bank')
    assert form.values()['renderer']['bank'] == expected and not form.dirty
    output = form.values()
    output['renderer']['bank']['files'][0]['sha256'] = 'e' * 64
    assert form.values()['renderer']['bank'] == expected
    form.bank_directory.setText(r'C:\selected\other-bank')
    assert form.values()['renderer']['bank'] is None and form.dirty
    form.bank_directory.setText(BANK)
    assert form.values()['renderer']['bank'] is None and form.dirty


def test_explicit_bank_reselection_requires_readmission_even_for_the_same_path(form, monkeypatch):
    form.load(snapshot(renderer=native_renderer(bank=True)))
    revision = form.revision
    monkeypatch.setattr(avatar_settings_form.QFileDialog, 'getExistingDirectory', lambda *_: BANK)
    form.bank_button.click()
    assert form.bank_directory.text() == BANK and form.values()['renderer']['bank'] is None
    assert form.revision > revision and form.dirty


def test_browse_callbacks_only_collect_explicit_paths_and_cancellation_preserves_drafts(form, monkeypatch):
    form.load(snapshot(renderer=native_renderer()))
    events = []
    form.discover_requested.connect(lambda *_: events.append('discover'))
    form.import_requested.connect(lambda *_: events.append('import'))
    form.validate_requested.connect(lambda: events.append('validate'))
    selected_file = [imported()['model_path']]
    selected_folder = [SOURCE]
    monkeypatch.setattr(avatar_settings_form.QFileDialog, 'getOpenFileName', lambda *_: (selected_file[0], ''))
    monkeypatch.setattr(avatar_settings_form.QFileDialog, 'getExistingDirectory', lambda *_: selected_folder[0])
    form.model_button.click()
    assert form.model_path.text() == selected_file[0]
    form.folder_button.click()
    assert form.source_path.text() == SOURCE and form.source_kind.currentData() == 'folder'
    selected_file[0] = r'C:\selected\models.zip'
    form.zip_button.click()
    assert form.source_path.text() == selected_file[0] and form.source_kind.currentData() == 'zip'
    selected_file[0] = r'C:\selected\Core.dll'
    form.core_button.click()
    assert form.core_dll.text() == selected_file[0]
    selected_folder[0] = r'C:\selected\shaders'
    form.shader_button.click()
    assert form.shader_directory.text() == selected_folder[0]
    assert not events and form.candidates.count() == 0 and form.last_import is None
    before, revision = form.values(), form.revision
    selected_file[0] = selected_folder[0] = ''
    for callback in (form.choose_model, form.choose_folder, form.choose_zip,
                     form.choose_core, form.choose_shaders, form.choose_bank):
        callback()
    assert form.values() == before and form.revision == revision and not events
    assert str(PureWindowsPath(form.model_path.text())) == imported()['model_path']
