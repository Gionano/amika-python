"""Reference configuration and Windows registration ownership."""

from ctypes import wintypes
from threading import Event, get_ident

from PySide6.QtWidgets import QApplication

from amika.desktop.shortcuts import DesktopShortcuts, WM_HOTKEY
from amika.desktop.shortcut_config import BINDINGS, load_bindings


class Api:
    def __init__(self, unavailable):
        self.unavailable = unavailable
        self.attempts, self.released = [], []

    def RegisterHotKey(self, hwnd, identity, modifiers, key):
        assert hwnd is None and modifiers & 0x4000
        self.attempts.append((identity, modifiers, key))
        return key not in self.unavailable

    def UnregisterHotKey(self, hwnd, identity):
        assert hwnd is None
        self.released.append(identity)


def test_shortcut_tries_reference_fallbacks_and_dispatches_owned_messages_only():
    app = QApplication.instance() or QApplication([])
    api = Api({ord('M'), 0x78, ord('E'), 0x7A})
    calls = []
    shortcuts = DesktopShortcuts(app, {'microphone': lambda: calls.append('mute'),
                                      'edit': lambda: calls.append('edit'),
                                      'visibility': lambda: calls.append('visibility')},
                                 api=api, decoder=lambda message: message)
    try:
        assert [entry[2] for entry in api.attempts] == [ord('M'), 0x78, 0x79, ord('E'), ord('E'), 0x7A, ord('H')]
        assert shortcuts.label('microphone') == 'Ctrl+Alt+Shift+F10'
        assert not shortcuts.label('edit')
        assert shortcuts.label('visibility') == 'Ctrl+Alt+H'
        mute_id, edit_id, visible_id = api.attempts[0][0], api.attempts[3][0], api.attempts[-1][0]
        event = wintypes.MSG(hWnd=None, message=WM_HOTKEY, wParam=mute_id, lParam=(0x79 << 16) | 7)
        dispatch = shortcuts._filter.nativeEventFilter
        assert dispatch(b'other', event) == (False, 0)
        event.hWnd = 1
        assert dispatch(b'windows_dispatcher_MSG', event) == (False, 0)
        event.hWnd = None
        event.wParam = edit_id
        assert dispatch(b'windows_dispatcher_MSG', event) == (False, 0)
        event.wParam, event.lParam = mute_id, 0
        assert dispatch(b'windows_dispatcher_MSG', event) == (False, 0)
        event.lParam = (0x79 << 16) | 7
        assert dispatch(b'windows_generic_MSG', event) == (True, 0)
        assert not calls
        app.processEvents()
        assert calls == ['mute']
        assert dispatch(b'windows_dispatcher_MSG', event) == (True, 0)
        shortcuts.close()
        app.processEvents()
        assert calls == ['mute'] and api.released == [mute_id, visible_id]
    finally:
        shortcuts.close()


def test_reference_file_and_environment_precedence_keep_fallback_order(tmp_path):
    default_file = tmp_path / 'shortcuts.json'
    default_file.write_text('{"toggleEditMode":{"preferred":"Ctrl+F15"}}', encoding='utf-8')
    selected = tmp_path / 'selected.json'
    selected.write_text('''{
      "toggleMuteMic": {"preferred":"invalid", "fallbacks":[]},
      "toggleEditMode": {"preferred":"Ctrl+F16", "fallbacks":["Alt+F17", "invalid", "Ctrl+Home"]},
      "toggleAvatarVisibility": {"preferred":"Alt+Left", "fallbacks":false}
    }''', encoding='utf-8-sig')
    env = {'DESKTOP_SHORTCUTS_PATH': str(selected), 'SHORTCUT_EDIT_MODE': ' Shift + CmdOrCtrl + F18 ',
           'SHORTCUT_HIDE_AVATAR': 'unsupported'}
    bindings = load_bindings(tmp_path, env)
    assert [item[2] for item in bindings['edit']] == ['Ctrl+Shift+F18', 'Alt+F17', 'Ctrl+Home']
    assert bindings['microphone'] == BINDINGS['microphone'][:1]
    assert [item[2] for item in bindings['visibility']] == ['Alt+Left', 'Ctrl+Alt+Shift+H', 'Ctrl+Alt+Shift+F12']
    assert load_bindings(tmp_path, {})['edit'][0][2] == 'Ctrl+F15'
    assert load_bindings(tmp_path, {'DESKTOP_SHORTCUTS_PATH': str(tmp_path / 'missing')}) == BINDINGS


def test_invalid_document_uses_defaults_without_writing_files(tmp_path):
    path = tmp_path / 'shortcuts.json'
    for contents in (b'[]', b'{bad', b' ' * 16385):
        path.write_bytes(contents)
        assert load_bindings(tmp_path, {}) == BINDINGS
        assert path.read_bytes() == contents
    path.unlink()
    assert load_bindings(tmp_path, {}) == BINDINGS
    assert not path.exists()


def test_selected_root_is_read_off_thread_before_registering_custom_keys(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.delenv('DESKTOP_SHORTCUTS_PATH', raising=False)
    monkeypatch.delenv('SHORTCUT_MUTE_MIC', raising=False)
    (tmp_path / 'shortcuts.json').write_text('''{
      "toggleMuteMic":{"preferred":"Shift+Control+m", "fallbacks":["Alt+F13","option+f13","F14"]}
    }''', encoding='utf-8')
    reader_thread = []

    def read(root, env):
        reader_thread.append(get_ident())
        return load_bindings(root, env)

    monkeypatch.setattr('amika.desktop.shortcuts.load_bindings', read)
    api = Api({0x7C})
    owner = DesktopShortcuts(app, {'microphone': lambda: None}, data_root=tmp_path, api=api)
    try:
        owner._config.result(timeout=3)
        assert len(reader_thread) == 1 and reader_thread[0] != get_ident()
        assert not api.attempts
        owner._poll_config()
        assert [attempt[2] for attempt in api.attempts] == [0x7C, 0x7D]
        assert owner.label('microphone') == 'F14'
    finally:
        owner.close()


def test_late_config_does_not_register_after_close(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    release = Event()

    def read(*_):
        assert release.wait(3)
        return BINDINGS

    monkeypatch.setattr('amika.desktop.shortcuts.load_bindings', read)
    api = Api(set())
    owner = DesktopShortcuts(app, {'edit': lambda: None}, data_root=tmp_path, api=api)
    pending = owner._config
    try:
        owner.close()
        release.set()
        if not pending.cancelled():
            pending.result(timeout=3)
        app.processEvents()
        assert not api.attempts
    finally:
        release.set()
        owner.close()
