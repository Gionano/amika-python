"""Real native ownership, journal recovery and bounded image admission."""

import os

import pytest
from PySide6.QtCore import QByteArray, QBuffer, QIODevice
from PySide6.QtGui import QImage, QColor

from amika.pap.contracts import ImageResult, PapError
from amika.pap.storage import PapStorage, OutputStore, read_selected, selected_json, inspect_image


def png(width=8, height=6):
    image = QImage(width, height, QImage.Format.Format_ARGB32)
    image.fill(QColor('purple'))
    value = QByteArray()
    buffer = QBuffer(value)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    assert image.save(buffer, 'PNG')
    buffer.close()
    return bytes(value)


def test_quota_charge_survives_restart_and_old_owned_snapshots_are_bounded(tmp_path):
    store = PapStorage(tmp_path)
    assert store.root == tmp_path / 'pap'
    assert store.load_state() is None
    for count in range(1, 8):
        store.save_state({'dailyRecords': {'date': '2026-11-15', 'count': count},
                          'lastCompletedTime': 1234, 'jobs': [{'state': 'submitting'}]})
    assert len(list(store.root.glob('state-*.json'))) == 3
    assert store.close()
    restored = PapStorage(tmp_path)
    try:
        state = restored.load_state()
        assert state['dailyRecords']['count'] == 7
        assert state['jobs'][0]['state'] == 'submitting'
    finally:
        assert restored.close()


def test_owned_partial_quota_publication_recovers_conservatively(tmp_path):
    store = PapStorage(tmp_path)
    store.load_state()
    intended = {'dailyRecords': {'date': '2026-11-15', 'count': 2}, 'version': 1}
    store.save_state(intended)
    path = next(store.root.glob('state-*.json'))
    assert store.close()
    with path.open('r+b') as stream:
        stream.truncate(9)
    recovered = PapStorage(tmp_path)
    try:
        assert recovered.load_state() == intended
    finally:
        assert recovered.close()


def test_corrupt_or_replaced_quota_is_preserved_and_never_reset(tmp_path):
    store = PapStorage(tmp_path)
    store.load_state()
    store.save_state({'dailyRecords': {'date': '2026-11-15', 'count': 20}})
    path = next(store.root.glob('state-*.json'))
    assert store.close()
    original = path.read_bytes()
    replacement = path.with_suffix('.replacement')
    replacement.write_bytes(original)
    path.unlink()
    replacement.rename(path)
    with pytest.raises(PapError, match='storage'):
        PapStorage(tmp_path).load_state()
    assert path.read_bytes() == original


def test_only_one_native_pap_writer_can_open(tmp_path):
    first = PapStorage(tmp_path)
    first.load_state()
    try:
        with pytest.raises(PapError) as error:
            PapStorage(tmp_path).load_state()
        assert error.value.code == 'BUSY'
    finally:
        assert first.close()


def test_owned_output_tokens_round_trip_without_paths_and_refuse_tampering(tmp_path):
    output = OutputStore(tmp_path)
    assert output.root == tmp_path / 'pap' / 'outputs'
    result = output.publish(ImageResult(png(), seed=42))
    assert result.width == 8 and result.height == 6
    assert 'path' not in result.public()
    assert output.read(result.token) == png()
    path = output.root / result.token
    with path.open('r+b') as stream:
        stream.seek(0)
        stream.write(b'bad')
    with pytest.raises(PapError):
        output.read(result.token)
    assert path.read_bytes().startswith(b'bad')


def test_save_as_copies_only_authenticated_bytes_and_preserves_existing_destination(tmp_path):
    store = OutputStore(tmp_path)
    data = png()
    result = store.publish(ImageResult(data, seed=22))
    chosen = tmp_path / 'saved.png'
    assert store.save_as(result.token, chosen) is True
    assert chosen.read_bytes() == data
    with pytest.raises(PapError):
        store.save_as(result.token, chosen)
    assert chosen.read_bytes() == data
    assert not list(tmp_path.glob('.amika-photo-*.tmp'))

    for invalid in (tmp_path / 'saved.jpg', tmp_path / 'CONIN$.png',
                    tmp_path / 'original.png:alternate.png', tmp_path / 'child' / '..' / 'saved.png'):
        with pytest.raises(PapError) as caught:
            store.save_as(result.token, invalid)
        assert caught.value.code == 'BAD_REQUEST'
    (store.root / result.token).write_bytes(b'tampered')
    with pytest.raises(PapError):
        store.save_as(result.token, tmp_path / 'unsafe.png')
    assert not (tmp_path / 'unsafe.png').exists()
    assert chosen.read_bytes() == data


def test_save_as_flush_failure_clears_the_incomplete_destination(tmp_path, monkeypatch):
    store = OutputStore(tmp_path)
    data = png()
    result = store.publish(ImageResult(data))
    target = tmp_path / 'retry.png'

    def refuse_flush(_descriptor):
        raise OSError('simulated disk write failure')

    with monkeypatch.context() as fault:
        fault.setattr(os, 'fsync', refuse_flush)
        with pytest.raises(PapError):
            store.save_as(result.token, target)
    assert not target.exists() and not list(tmp_path.glob('.amika-photo-*.tmp'))
    assert store.read(result.token) == data
    assert store.save_as(result.token, target) and target.read_bytes() == data


@pytest.mark.parametrize('token', ('../photo.png', 'C:/private.png', 'photo.png', '', 'a' * 32 + '.svg'))
def test_output_token_cannot_escape_namespace(tmp_path, token):
    with pytest.raises(PapError) as error:
        OutputStore(tmp_path).read(token)
    assert error.value.code == 'BAD_REQUEST'
    assert not (tmp_path / 'pap').exists()


def test_selected_json_is_bounded_and_does_not_accept_duplicate_fields(tmp_path):
    path = tmp_path / 'selected.json'
    path.write_bytes(b'{"whitelist":{},"whitelist":{}}')
    with pytest.raises(PapError):
        selected_json(path)
    path.write_bytes(b'{"name":"Witch"}')
    assert selected_json(path) == {'name': 'Witch'}
    with pytest.raises(PapError):
        read_selected(path, 2)


def test_selected_hardlink_and_unsigned_output_remain_untouched(tmp_path):
    original = tmp_path / 'original.json'
    original.write_bytes(b'{}')
    linked = tmp_path / 'linked.json'
    try:
        os.link(original, linked)
    except OSError:
        pytest.skip('Hardlinks are unavailable on this filesystem.')
    with pytest.raises(PapError):
        read_selected(linked)
    assert original.read_bytes() == linked.read_bytes() == b'{}'
    output = OutputStore(tmp_path)
    output.root.mkdir(parents=True)
    token = 'a' * 32 + '.png'
    path = output.root / token
    path.write_bytes(png())
    with pytest.raises(PapError):
        output.read(token)
    assert path.read_bytes() == png()


def test_image_type_dimensions_and_corruption_are_verified_before_publication(tmp_path):
    assert inspect_image(png()) == (8, 6, 'png')
    output = OutputStore(tmp_path)
    for data, mime in ((b'not an image', 'image/png'), (png(), 'image/jpeg')):
        with pytest.raises(PapError):
            output.publish(ImageResult(data, mime=mime))
    assert not output.root.exists()


def test_native_publication_cleanup_owner_survives_error_translation_and_close(tmp_path, monkeypatch):
    from amika.memory.errors import MemoryError as NativeStorageError
    from amika.pap import storage

    class Handle:
        allowed = False
        closed = False

        def close(self):
            self.closed = self.allowed
            return self.closed

    handle = Handle()
    store = PapStorage(tmp_path)
    store.load_state()

    def failed(*args, **kwargs):
        raise NativeStorageError('MEMORY_STORAGE', retained_owners=(handle,))

    monkeypatch.setattr(storage, '_publish', failed)
    with pytest.raises(PapError) as error:
        store.save_state({'dailyRecords': {'date': '2026-11-15', 'count': 1}})
    assert error.value.code == 'CLEANUP' and error.value.owners == (handle,)
    assert store.retained_owners == [handle]
    assert not store.close() and not handle.closed
    handle.allowed = True
    assert store.close() and handle.closed


def test_stack_cleanup_owner_can_establish_close_proof_on_explicit_retry(tmp_path):
    from amika.memory.errors import MemoryError as NativeStorageError

    class Handle:
        allowed = False
        closed = False
        calls = 0

        def close(self):
            assert not self.closed
            self.calls += 1
            self.closed = self.allowed
            return self.closed

    handle = Handle()

    class Stack:
        calls = 0

        def close(self):
            self.calls += 1
            raise NativeStorageError('MEMORY_STORAGE', retained_owners=(handle,))

    store = PapStorage(tmp_path)
    stack = store._stack = Stack()
    assert not store.close() and store.retained_owners == [handle]
    assert not store.close() and not handle.closed
    handle.allowed = True
    assert store.close() and handle.closed and not store.retained_owners
    assert store.close() and stack.calls == 1 and handle.calls == 2


@pytest.mark.parametrize('native_error', [False, True])
def test_nested_storage_owner_cleanup_error_retains_actual_child_until_retry(tmp_path, native_error):
    from amika.memory.errors import MemoryError as NativeStorageError

    class Handle:
        allowed = False
        closed = False
        calls = 0

        def close(self):
            assert not self.closed
            self.calls += 1
            self.closed = self.allowed
            return self.closed

    handle = Handle()

    class Parent:
        fail = True
        closed = False
        calls = 0

        def close(self):
            assert not self.closed
            self.calls += 1
            if self.fail:
                if native_error:
                    raise NativeStorageError('MEMORY_STORAGE', retained_owners=(handle,))
                raise PapError('CLEANUP', owners=(handle,))
            self.closed = True
            return True

    store = PapStorage(tmp_path)
    parent = Parent()
    store.retained_owners = [parent]
    assert not store.close()
    assert parent in store.retained_owners and handle in store.retained_owners
    parent.fail = False
    assert not store.close() and parent.closed and not handle.closed
    assert store.retained_owners == [handle]
    handle.allowed = True
    assert store.close() and handle.closed and not store.retained_owners
    assert store.close() and parent.calls == 2 and handle.calls == 2


@pytest.mark.parametrize('owned', [False, True])
def test_opaque_stack_cleanup_failure_never_becomes_confirmed_close(tmp_path, owned):
    from amika.memory.errors import MemoryError as NativeStorageError

    class Handle:
        closed = False

        def close(self):
            self.closed = True
            return True

    handle = Handle()

    class Stack:
        def close(self):
            try:
                raise OSError('Unconfirmed writer lease disposal')
            except OSError:
                if owned:
                    raise NativeStorageError('MEMORY_STORAGE', retained_owners=(handle,)) from None
                raise

    store = PapStorage(tmp_path)
    store._stack = Stack()
    assert not store.close()
    assert not store.close() and not store.retained_owners
    assert handle.closed is owned
    assert not store.close()
