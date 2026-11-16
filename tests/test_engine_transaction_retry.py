"""Pending-name retries preserve exact transaction bytes and permanent failures."""

from contextlib import contextmanager
import hashlib
import os

import pytest

from amika.setup import engine_store as store_module
from amika.setup.engine_store import EngineInstallError, EngineInstallStore, json_bytes


def pending_fixture(tmp_path):
    store = EngineInstallStore(tmp_path)
    path = store.path("metadata.json")
    before, after = {"v": 1}, {"v": 2}
    store.write_json(path, before)
    transaction = path.with_name(path.name + ".transaction")
    store.write_json(transaction, {"version": 1, "before": before, "after": after})
    return store, path, transaction


@pytest.mark.parametrize("code", [5, 32])
@pytest.mark.parametrize("operation", ["finish", "read"])
def test_transient_windows_open_denial_retries_and_validates_actual_transaction(tmp_path, monkeypatch, code, operation):
    if os.name != "nt":
        pytest.skip("Windows pending-name behavior")
    store, path, transaction = pending_fixture(tmp_path)
    original, calls = store_module._read_pin, []
    @contextmanager
    def read_pin(selected, **kwargs):
        if selected == transaction:
            calls.append(True)
            if len(calls) == 1:
                raise OSError(code, "The snapshot file could not be pinned.")
        with original(selected, **kwargs) as stream:
            yield stream
    monkeypatch.setattr(store_module, "_read_pin", read_pin)
    if operation == "finish":
        store.finish_json(path)
        assert path.read_bytes() == json_bytes({"v": 2}) and not transaction.exists()
    else:
        assert store_module.read_json(path) == {"v": 2}
        assert path.read_bytes() == json_bytes({"v": 1}) and transaction.exists()
    assert calls == [True, True]


@pytest.mark.parametrize("operation", ["finish", "read"])
def test_actual_absence_after_delete_pending_denial_does_not_replay_transaction(tmp_path, monkeypatch, operation):
    if os.name != "nt":
        pytest.skip("Windows pending-name behavior")
    store, path, transaction = pending_fixture(tmp_path)
    raw = transaction.read_bytes()
    expected = {"size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    original, calls = store_module._read_pin, []
    @contextmanager
    def read_pin(selected, **kwargs):
        if selected == transaction:
            calls.append(True)
            if len(calls) == 1:
                store_module.delete_owned(transaction, expected)
                raise OSError(5, "The snapshot file could not be pinned.")
        with original(selected, **kwargs) as stream:
            yield stream
    monkeypatch.setattr(store_module, "_read_pin", read_pin)
    if operation == "finish":
        store.finish_json(path)
    else:
        assert store_module.read_json(path) == {"v": 1}
    assert len(calls) >= 2 and not transaction.exists()
    assert path.read_bytes() == json_bytes({"v": 1})


def test_permanent_open_denial_is_bounded_and_preserves_metadata_and_transaction(tmp_path, monkeypatch):
    store, path, transaction = pending_fixture(tmp_path)
    raw = transaction.read_bytes()
    calls, elapsed, sleeps = [], [0.], []
    def clock():
        elapsed[0] += .1
        return elapsed[0]
    @contextmanager
    def denied(selected, **kwargs):
        calls.append(selected)
        raise OSError(5, "The snapshot file could not be pinned.")
        yield
    monkeypatch.setattr(store_module, "_read_pin", denied)
    monkeypatch.setattr(store_module.time, "monotonic", clock)
    monkeypatch.setattr(store_module.time, "sleep", sleeps.append)
    with pytest.raises(OSError):
        store.finish_json(path)
    assert 1 <= len(calls) <= 3 and all(0 < delay <= .005 for delay in sleeps)
    assert path.read_bytes() == json_bytes({"v": 1}) and transaction.read_bytes() == raw


def test_open_retry_never_accepts_a_transaction_for_different_current_bytes(tmp_path, monkeypatch):
    if os.name != "nt":
        pytest.skip("Windows pending-name behavior")
    store, path, transaction = pending_fixture(tmp_path)
    raw = transaction.read_bytes()
    original, calls = store_module._read_pin, []
    @contextmanager
    def read_pin(selected, **kwargs):
        if selected == transaction:
            calls.append(True)
            if len(calls) == 1:
                path.write_bytes(b"unknown metadata must survive")
                raise OSError(5, "The snapshot file could not be pinned.")
        with original(selected, **kwargs) as stream:
            yield stream
    monkeypatch.setattr(store_module, "_read_pin", read_pin)
    with pytest.raises(EngineInstallError, match="metadata_changed"):
        store.finish_json(path)
    assert len(calls) == 2 and path.read_bytes() == b"unknown metadata must survive"
    assert transaction.read_bytes() == raw


def test_read_errors_after_handle_admission_are_not_retried(tmp_path, monkeypatch):
    store, path, transaction = pending_fixture(tmp_path)
    raw = transaction.read_bytes()
    original, calls = store_module._read_pin, []
    class FailedRead:
        def read(self, _):
            raise OSError(5, "The snapshot file could not be pinned.")
    @contextmanager
    def read_pin(selected, **kwargs):
        calls.append(selected)
        with original(selected, **kwargs):
            yield FailedRead()
    monkeypatch.setattr(store_module, "_read_pin", read_pin)
    with pytest.raises(OSError):
        store.finish_json(path)
    assert calls == [transaction] and transaction.read_bytes() == raw
    assert path.read_bytes() == json_bytes({"v": 1})


@pytest.mark.parametrize("code,message", [(13, "The snapshot file could not be pinned."),
    (5, "The snapshot file handle did not close."), (2, "A different operation failed.")])
def test_non_acquisition_or_unreviewed_errors_are_not_retried(tmp_path, monkeypatch, code, message):
    if os.name != "nt" and code == 2:
        pytest.skip("Windows acquisition error discrimination")
    store, path, transaction = pending_fixture(tmp_path)
    raw, calls = transaction.read_bytes(), []
    @contextmanager
    def fail(selected, **kwargs):
        calls.append(selected)
        raise OSError(code, message)
        yield
    monkeypatch.setattr(store_module, "_read_pin", fail)
    with pytest.raises(OSError):
        store.finish_json(path)
    assert calls == [transaction] and transaction.read_bytes() == raw
    assert path.read_bytes() == json_bytes({"v": 1})


def test_close_errors_after_verified_read_are_not_retried_or_published(tmp_path, monkeypatch):
    store, path, transaction = pending_fixture(tmp_path)
    raw = transaction.read_bytes()
    original, calls = store_module._read_pin, []
    @contextmanager
    def read_pin(selected, **kwargs):
        calls.append(selected)
        with original(selected, **kwargs) as stream:
            yield stream
        raise OSError(5, "The snapshot file could not be pinned.")
    monkeypatch.setattr(store_module, "_read_pin", read_pin)
    with pytest.raises(OSError):
        store.finish_json(path)
    assert calls == [transaction] and transaction.read_bytes() == raw
    assert path.read_bytes() == json_bytes({"v": 1})


def test_native_successive_transaction_updates_keep_exact_expected_versions(tmp_path):
    store = EngineInstallStore(tmp_path)
    path = store.path("metadata.json")
    store.write_json(path, {"step": 0})
    for index in range(1, 101):
        store.write_json(path, {"step": index}, replace=True, expected={"step": index - 1})
        assert path.read_bytes() == json_bytes({"step": index})
