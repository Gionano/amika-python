"""Explicit native metadata discovery is bounded, owned and off the GUI thread."""

from threading import Event, get_ident

import pytest

from amika.vision.camera_inventory import CameraInventoryWorker


def test_inventory_loads_on_owned_thread_and_delivers_immutable_metadata():
    observed = []
    def load():
        observed.append(get_ident())
        return [('Camera', b'camera-a')]
    owner = CameraInventoryWorker(load)
    owner._thread.join(1)
    assert owner.stopped and observed != [get_ident()]
    assert owner.result == (True, (('Camera', b'camera-a'),))


def test_cancelled_blocked_inventory_retains_owner_and_discards_result():
    entered, release = Event(), Event()
    def load():
        entered.set()
        release.wait(2)
        return (('Camera', b'camera-a'),)
    owner = CameraInventoryWorker(load)
    try:
        assert entered.wait(1)
        assert not owner.close(timeout=0) and not owner.stopped
    finally:
        release.set()
    assert owner.close(timeout=1) and owner.result == (False, 'cancelled')


@pytest.mark.parametrize('value', [None, {}, [('', b'a')], [('Camera', b'')],
    [('Camera', b'a' * 513)], [('a' * 257, b'a')], [('\ud800', b'a')], [('Camera', 'a')],
    [('Camera', b'a')] * 33])
def test_invalid_metadata_is_not_published(value):
    owner = CameraInventoryWorker(lambda: value)
    owner._thread.join(1)
    assert owner.stopped and owner.result == (False, 'unavailable')


def test_only_cameras_with_an_unambiguous_native_identity_are_offered():
    owner = CameraInventoryWorker(lambda: (('Camera A', b'a'), ('Camera B', b'a'), ('Camera C', b'c')))
    owner._thread.join(1)
    assert owner.stopped and owner.result == (True, (('Camera C', b'c'),))
