"""Win32 wakeups for the bounded, latest-frame scene transport."""

import multiprocessing
import pickle

import pytest

from amika.avatar.frame_ready import FrameReadyEvent
from amika.avatar.scene_frames import SceneFrame, SceneFrameBuffer


_winapi = pytest.importorskip("_winapi")


def _publish_in_child(frames):
    frames.publish(1, 1, b"abcd")


def test_multiple_frame_publications_coalesce_into_one_ready_event():
    frames = SceneFrameBuffer(multiprocessing.get_context("spawn"), 5)
    handle = frames.frame_ready_handle
    assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
    assert frames.publish(1, 1, b"abcd") == 1
    assert frames.publish(1, 1, b"efgh") == 2
    assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0
    assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT
    assert frames.read() == SceneFrame(5, 2, 1, 1, b"efgh")
    with frames._locks[1 - frames._latest.value]:
        assert frames.publish(1, 1, b"ijkl") == 0
    assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_TIMEOUT


def test_spawned_publisher_wakes_reader_and_leaves_reader_handle_usable():
    context = multiprocessing.get_context("spawn")
    frames = SceneFrameBuffer(context, 17)
    process = context.Process(target=_publish_in_child, args=(frames,))
    process.start()
    try:
        assert _winapi.WaitForSingleObject(frames.frame_ready_handle, 6000) == _winapi.WAIT_OBJECT_0
        assert frames.read() == SceneFrame(17, 1, 1, 1, b"abcd")
        process.join(6)
        assert process.exitcode == 0
        assert _winapi.WaitForSingleObject(frames.frame_ready_handle, 0) == _winapi.WAIT_TIMEOUT
    finally:
        if process.is_alive():
            process.terminate()
            process.join(3)
        process.close()


def test_event_can_only_be_transferred_at_spawn_and_closes_after_last_owner():
    event = FrameReadyEvent()
    with pytest.raises(RuntimeError):
        pickle.dumps(event)
    handle = event.handle
    del event
    with pytest.raises(OSError) as failure:
        _winapi.WaitForSingleObject(handle, 0)
    assert failure.value.winerror == 6
