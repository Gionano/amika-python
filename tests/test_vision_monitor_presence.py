"""Capture permission requires actual registered native monitor presence."""

import pytest

from amika.vision.vision_monitor_presence import VisionMonitorPresence


def test_registration_alone_never_enables_capture():
    changes = []
    presence = VisionMonitorPresence(changes.append)
    assert presence.add('a') and presence.add('b')
    assert not presence.active and not changes
    assert presence.update('a', True)
    assert presence.active and changes == [True]
    assert presence.update('a', True)
    assert changes == [True]


def test_last_monitor_close_disables_capture_without_affecting_other_open_monitor():
    changes = []
    presence = VisionMonitorPresence(changes.append)
    for identity in ('a', 'b'):
        presence.add(identity)
        presence.update(identity, True)
    presence.remove('a')
    assert presence.active and changes == [True]
    presence.remove('b')
    assert not presence.active and changes == [True, False]


def test_duplicate_registration_preserves_live_presence():
    presence = VisionMonitorPresence()
    presence.add('a')
    presence.update('a', True)
    assert not presence.add('a')
    assert presence.active and presence.clients == {'a': True}


@pytest.mark.parametrize('identity', ['', 'a' * 129, 'a\n', 1, [], None])
def test_unknown_or_malformed_identity_does_not_mutate_presence(identity):
    presence = VisionMonitorPresence()
    presence.add('a')
    assert not presence.add(identity)
    assert not presence.update(identity, True)
    assert not presence.remove(identity)
    assert not presence.active and presence.clients == {'a': False}


@pytest.mark.parametrize('active', [1, 0, None, 'true', []])
def test_monitor_status_requires_literal_boolean(active):
    presence = VisionMonitorPresence()
    presence.add('a')
    assert not presence.update('a', active)
    assert not presence.active


def test_hidden_last_monitor_and_unknown_messages_do_not_emit_extra_changes():
    changes = []
    presence = VisionMonitorPresence(changes.append)
    presence.add('a')
    presence.update('a', True)
    presence.update('a', False)
    presence.remove('a')
    assert not presence.update('a', True)
    assert changes == [True, False]
