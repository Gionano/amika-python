"""Native widget tests with a fixture controller and no external providers."""

from dataclasses import replace
from types import SimpleNamespace as Obj

import pytest
from PySide6.QtCore import QObject, QRect, Qt, Signal
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget

from amika.core.paths import AppPaths
from amika.ui.settings_window import SettingsWindow
from amika.ui.update_controller import UpdateController, restart_status
from amika.ui.update_controls import UpdatePopup, popup_rect
from amika.updates.manifest import Release
from amika.updates.service import Approval, Snapshot
from update_versions import NEXT

OFFER = Release('prototype', NEXT, 78_000_000, '0' * 64,
                ('New version', 'More improvements'), ('Versi baru', 'Peningkatan lain'))


@pytest.fixture(scope='module')
def app():
    return QApplication.instance() or QApplication([])


class Controller(QObject):
    changed = Signal()

    def __init__(self):
        super().__init__()
        self.commands = []
        self.view = Snapshot(state='available', release=OFFER)

    def action(self, command, value=None):
        self.commands.append((command, value))


def test_search_and_switches(app, tmp_path, monkeypatch):
    controller = Controller()
    monkeypatch.setattr(app, 'amika_updates', controller, raising=False)
    editor = SettingsWindow(AppPaths(tmp_path))
    try:
        page = editor.info['updates']
        editor.search.setText('changelog')
        editor.navigation.open_first()
        assert editor._page == 'updates'
        assert not editor.save_button.isVisible()
        assert page.auto_check.isChecked() and not page.auto_download.isChecked()
        page.auto_check.click()
        page.auto_download.click()
        page.card.buttons[1].click()
        page.card.buttons[0].click()
        page.card.buttons[2].click()
        assert controller.commands == [('auto_check', False), ('auto_download', True),
                                       ('check', None), ('notes', None), ('download', None)]
        editor.set_language('id')
        editor.search.setText('pembaruan')
        assert not editor.navigation.buttons['updates'].isHidden()
        assert page.card.title.text() == 'Pembaruan Amika tersedia'
        controller.view = replace(controller.view, state='ready', can_install=False)
        controller.changed.emit()
        assert not page.card.buttons[2].isEnabled()
    finally:
        editor.close()
        assert editor.shutdown(5)
        editor.deleteLater()
        app.processEvents()


@pytest.mark.parametrize('area', [QRect(-1680, 20, 1680, 940), QRect(1024, -768, 1024, 736),
                                  QRect(0, 0, 320, 180), QRect(64, 128, 800, 600)])
def test_popup_work_area(area):
    geometry = popup_rect(area, 414, 215)
    assert area.contains(geometry)
    assert area.right() - geometry.right() == geometry.top() - area.top() == 16


@pytest.mark.parametrize('mode,language', [('dark', 'en'), ('light', 'id')])
def test_popup_no_focus_and_progress_actions(app, mode, language):
    edit = QLineEdit()
    edit.show()
    edit.setFocus()
    app.processEvents()
    popup = UpdatePopup()
    commands = []
    popup.card.action.connect(commands.append)
    try:
        view = Snapshot(state='downloading', release=OFFER, received=39_000_000, rate=3_000_000)
        popup.present(view, language, mode)
        app.processEvents()
        assert popup.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        assert popup.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus
        assert not popup.testAttribute(Qt.WidgetAttribute.WA_QuitOnClose)
        assert app.focusWidget() is not popup and not popup.card.close_button.hasFocus()
        assert popup.card.progress.value() == 50 and '13' in popup.card.message.text()
        assert popup.property('darkTheme') == (mode == 'dark')
        for button in popup.card.buttons[:2]:
            button.click()
        popup.card.close_button.click()
        assert commands == ['cancel', 'pause', 'dismiss']
        popup.present(replace(view, state='ready', can_install=True), language, mode)
        assert popup.card.buttons[2].isEnabled()
        assert all(b.isVisible() for b in popup.card.buttons)
        assert OFFER.notes(language)[0] in popup.card.details.text()
    finally:
        popup.hide()
        popup.deleteLater()
        edit.close()
        app.processEvents()


class Owner(QWidget):
    launch_window_ready = Signal(object)

    def __init__(self):
        super().__init__()
        self._chat_owners, self._settings_owners, self._engine_owners = [], [], []
        self._step_dirty, self._avatar_requests = {}, {}
        self._avatar_dirty = self._launch_pending = self._closing = False
        self.chat_window = self._settings_pending = self._start_request = self.test_future = None
        self.optional_forms = Obj(forms={})
        self.theme, self.language = Obj(mode='light'), 'en'


def test_restart_gates_active_and_unsaved_work(app):
    owner = Owner()
    empty = Obj(busy=False)
    hearing = Obj(busy=False, listening=False)
    chat = Obj(_closing=False, _settings_owners=[], input=Obj(toPlainText=lambda: ''),
               pap=Obj(busy=False), _active=None, voice_input=empty, hearing=hearing,
               chat_vision=empty, vision_commentary=empty, speech=Obj(settled=True),
               vision=Obj(settings_settled=True), automation=Obj(_job=None),
               memory=Obj(busy=False), _settings_load_runtime=None)
    owner._chat_owners.append(chat)
    assert restart_status(owner) == 'idle'
    for service in [hearing, chat.pap, chat.voice_input]:
        service.busy = True
        assert restart_status(owner) == 'interrupt'
        service.busy = False
    chat.speech.settled = False
    assert restart_status(owner) == 'interrupt'
    chat.speech.settled = True
    chat.vision.settings_settled = False
    assert restart_status(owner) == 'interrupt'
    chat.vision.settings_settled = True
    chat.automation._job = object()
    assert restart_status(owner) == 'interrupt'
    chat.automation._job = None
    chat.memory.busy = True
    assert restart_status(owner) == 'busy'
    chat.memory.busy = False
    chat._settings_load_runtime = object()
    assert restart_status(owner) == 'busy'
    chat._settings_load_runtime = None
    chat._active = object()
    assert restart_status(owner) == 'interrupt'
    engine = Obj(runtime=Obj(work_pending=True))
    page = Obj(closed=False, forms=Obj(forms={'voice': Obj(dirty=False)}),
               busy=False, _engine_owners=[engine])
    chat._settings_owners.append(page)
    assert restart_status(owner) == 'busy'
    page.forms.forms['voice'].dirty = True
    assert restart_status(owner) == 'draft'
    page.forms.forms['voice'].dirty = False
    chat.input.toPlainText = lambda: 'unsent'
    assert restart_status(owner) == 'draft'
    owner.deleteLater()


def test_dismiss_transfer_and_ready_notification(app):
    owner = Owner()
    requests = []
    worker = Obj(snapshot=Snapshot(state='available', release=OFFER, notice=1, can_install=True),
                 start=lambda: None, send=lambda *args: requests.append(args),
                 shutdown=lambda: True, helper=None)
    controller = UpdateController(owner, 'prototype', None, worker=worker)
    try:
        controller.tick()
        assert not controller.popup.isVisible()
        owner.show()
        owner.launch_window_ready.emit(owner)
        controller.tick()
        assert controller.popup.isVisible()
        controller.action('later')
        assert requests == [('gui_ready',), ('later', OFFER)]
        controller.tick()
        assert not controller.popup.isVisible()
        worker.snapshot = replace(worker.snapshot, state='downloading', notice=2)
        controller.tick()
        controller.action('dismiss')
        assert not controller.popup.isVisible() and requests[-1] == ('later', OFFER)
        worker.snapshot = replace(worker.snapshot, received=2000)
        controller.tick()
        assert not controller.popup.isVisible()
        worker.snapshot = replace(worker.snapshot, state='ready', notice=3)
        controller.tick()
        assert controller.popup.isVisible()
        controller.action('install')
        assert requests[-1] == ('install', Approval(OFFER, 'en'))
    finally:
        assert controller.shutdown(True)
        owner.close()
        owner.deleteLater()
        app.processEvents()
