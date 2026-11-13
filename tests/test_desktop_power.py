"""Queued Windows power-event fixtures; never put the host into a power state."""

import ctypes
from ctypes import wintypes
import os
import threading

import pytest
from PySide6.QtCore import QByteArray, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from amika.desktop import power


class Application(QObject):
    aboutToQuit = Signal()

    def __init__(self):
        super().__init__()
        self.installed = []
        self.removed = []

    def installNativeEventFilter(self, native_filter):
        self.installed.append(native_filter)

    def removeNativeEventFilter(self, native_filter):
        self.removed.append(native_filter)


@pytest.fixture
def events():
    qt = QApplication.instance() or QApplication([])
    app = Application()
    observer = power.PowerEvents(app, decoder=lambda message: message)
    seen = []
    observer.suspended.connect(lambda: seen.append(("suspend", threading.get_ident())))
    observer.resumed.connect(lambda: seen.append(("resume", threading.get_ident())))
    yield qt, app, observer, seen
    observer.close()
    qt.processEvents()


def send(observer, code, event_type=b"windows_generic_MSG"):
    assert observer._filter.nativeEventFilter(event_type, code) == (False, 0)


def names(seen):
    return [name for name, _ in seen]


def test_suspend_and_resume_consumers_wait_for_the_qt_event_loop(events):
    qt, app, observer, seen = events
    send(observer, power.PBT_APMSUSPEND)
    send(observer, power.PBT_APMRESUMEAUTOMATIC)
    assert seen == [] and app.installed == [observer._filter]
    qt.processEvents()
    assert names(seen) == ["suspend", "resume"]
    assert all(thread == threading.get_ident() for _, thread in seen)


def test_repeated_window_broadcasts_and_paired_resume_notifications_emit_once(events):
    qt, _, observer, seen = events
    for code in [4, 4, 18, 7, 18, 6, 4, 4, 7, 18, 7]:
        send(observer, code)
    qt.processEvents()
    assert names(seen) == ["suspend", "resume", "suspend", "resume"]


@pytest.mark.parametrize("code", [6, 7, 18])
def test_unsolicited_resume_does_not_restart_an_active_session(events, code):
    qt, _, observer, seen = events
    send(observer, code)
    qt.processEvents()
    assert seen == []
    send(observer, power.PBT_APMSUSPEND)
    send(observer, code)
    qt.processEvents()
    assert names(seen) == ["suspend", "resume"]


@pytest.mark.parametrize("code", [0, 1, 2, 3, 5, 8, 10, 0x8013, None, True, "4", -1, 2**64])
def test_query_rejected_unrelated_and_invalid_codes_are_not_power_transitions(events, code):
    qt, _, observer, seen = events
    send(observer, code)
    qt.processEvents()
    assert seen == []


@pytest.mark.parametrize("event_type", [b"xcb_generic_event_t", b"", "windows_generic_MSG", None])
def test_other_native_event_types_do_not_even_decode_the_pointer(events, event_type):
    qt, _, observer, seen = events
    decoded = []
    observer._filter._decoder = lambda message: decoded.append(message) or 4
    send(observer, object(), event_type)
    qt.processEvents()
    assert seen == [] and decoded == []


def test_dispatcher_message_and_qbytearray_are_accepted(events):
    qt, _, observer, seen = events
    send(observer, 4, QByteArray(b"windows_dispatcher_MSG"))
    send(observer, 18, QByteArray(b"windows_generic_MSG"))
    qt.processEvents()
    assert names(seen) == ["suspend", "resume"]


def test_close_unregisters_once_and_fences_queued_and_future_notifications(events):
    qt, app, observer, seen = events
    send(observer, 4)
    observer.close()
    observer.close()
    send(observer, 18)
    qt.processEvents()
    assert observer.closed and app.removed == [observer._filter] and seen == []


def test_about_to_quit_unregisters_before_queued_callbacks(events):
    qt, app, observer, seen = events
    send(observer, 4)
    app.aboutToQuit.emit()
    qt.processEvents()
    assert observer.closed and app.removed == [observer._filter] and seen == []


def test_deferred_delete_unregisters_without_a_dangling_native_filter():
    qt = QApplication.instance() or QApplication([])
    app = Application()
    observer = power.PowerEvents(app, decoder=lambda message: message)
    native_filter = observer._filter
    observer.deleteLater()
    qt.sendPostedEvents(observer, QEvent.Type.DeferredDelete)
    assert app.removed == [native_filter]
    assert native_filter.nativeEventFilter(b"windows_generic_MSG", 4) == (False, 0)


def test_application_destruction_fences_an_observer_retained_by_python():
    qt = QApplication.instance() or QApplication([])
    app, parent = Application(), QObject()
    observer = power.PowerEvents(app, parent=parent, decoder=lambda message: message)
    app.deleteLater()
    qt.sendPostedEvents(app, QEvent.Type.DeferredDelete)
    assert observer.closed and observer._app is None
    assert observer._filter.nativeEventFilter(b"windows_generic_MSG", 4) == (False, 0)
    observer.close()


def test_decoder_errors_cannot_escape_a_native_callback(events):
    qt, _, observer, seen = events

    def broken(message):
        raise RuntimeError("diagnostic decoder failure")

    observer._filter._decoder = broken
    send(observer, 4)
    qt.processEvents()
    assert seen == []


def test_queued_power_notifications_always_reach_the_qt_thread(events):
    qt, _, observer, seen = events
    worker = threading.Thread(target=lambda: (send(observer, 4), send(observer, 18)))
    worker.start()
    worker.join(timeout=1)
    assert not worker.is_alive() and seen == []
    qt.processEvents()
    assert names(seen) == ["suspend", "resume"]
    assert all(thread == threading.get_ident() for _, thread in seen)


@pytest.mark.skipif(os.name != "nt", reason="Windows MSG layout and readable-page admission")
def test_actual_native_msg_copy_accepts_broadcast_only_and_never_dereferences_lparam():
    message = wintypes.MSG()
    message.message = power.WM_POWERBROADCAST
    message.wParam = power.PBT_APMSUSPEND
    message.lParam = -1  # Deliberately invalid; the decoder only copies this integer.
    assert power._decode_message(ctypes.addressof(message)) == power.PBT_APMSUSPEND
    message.wParam = power.PBT_APMRESUMEAUTOMATIC
    assert power._decode_message(ctypes.addressof(message)) == power.PBT_APMRESUMEAUTOMATIC
    message.message = 0x0400
    assert power._decode_message(ctypes.addressof(message)) is None


@pytest.mark.parametrize("pointer", [None, False, True, 0, -1, 123, 2**80, "65536", b"65536"])
def test_native_msg_decoder_rejects_null_reserved_or_non_pointer_values(pointer):
    assert power._decode_message(pointer) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows virtual memory bounds")
def test_native_msg_decoder_rejects_unmapped_page_without_dereferencing_it():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    api.VirtualAlloc.restype = ctypes.c_void_p
    api.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    api.VirtualFree.restype = wintypes.BOOL
    address = api.VirtualAlloc(None, 4096, 0x2000, 0x01)  # Reserved, not committed/readable.
    assert address is not None
    try:
        assert power._decode_message(address) is None
    finally:
        assert api.VirtualFree(address, 0, 0x8000)
