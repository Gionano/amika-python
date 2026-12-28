from contextlib import contextmanager
from dataclasses import replace
import hashlib
import os
import threading
from types import SimpleNamespace

import httpx
import pytest

from amika.setup.engine_download import EngineDownloader
from amika.setup.engine_manifest import EngineComponent
from amika.setup.engine_store import EngineInstallError, EngineInstallStore, read_json


def component(data=b"fixture-data", *, url="https://fixture.invalid/model.bin"):
    return EngineComponent("fixture", "Fixture", url, hashlib.sha256(data).hexdigest(),
        len(data), "MIT", "https://fixture.invalid/license", "diffusion", "models/fixture.bin",
        True, ("sdcpp",), "diffusion", version="1.0")


class Response:
    def __init__(self, data=(), *, status=200, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self.chunks = tuple(data)

    def iter_raw(self, chunk_size):
        yield from self.chunks


class Transport:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []

    @contextmanager
    def stream(self, method, url, *, headers):
        self.requests.append((method, url, dict(headers)))
        if not self.responses:
            raise AssertionError("Unexpected network request")
        yield self.responses.pop(0)


def test_verified_download_reuse_never_contacts_transport(tmp_path):
    data = b"fixture-data"
    transport = Transport(Response([data], headers={"content-length": str(len(data))}))
    store = EngineInstallStore(tmp_path)
    downloader = EngineDownloader(store, transport)
    result = downloader.download(component(data))
    assert result.read_bytes() == data
    assert downloader.download(component(data)) == result
    assert len(transport.requests) == 1
    assert not result.with_suffix(".part").exists()


def test_cancelled_download_retains_identity_then_resumes_exact_range(tmp_path):
    data = b"abcdefgh"
    cancelled = threading.Event()
    transport = Transport(Response([data[:4], data[4:]], headers={"etag": '"stable"'}),
        Response([data[4:]], status=206,
                 headers={"etag": '"stable"', "content-range": "bytes 4-7/8"}))
    downloader = EngineDownloader(EngineInstallStore(tmp_path), transport)
    with pytest.raises(EngineInstallError, match="cancelled"):
        downloader.download(component(data), cancel=cancelled,
            on_progress=lambda p: cancelled.set() if p.phase == "downloading"
                and p.completed_bytes == 4 else None)
    target, partial, meta = downloader._paths(component(data))
    assert not target.exists() and partial.read_bytes() == data[:4]
    assert read_json(meta)["length"] == 4
    cancelled.clear()
    assert downloader.download(component(data)).read_bytes() == data
    assert transport.requests[1][2]["Range"] == "bytes=4-7"
    assert transport.requests[1][2]["If-Range"] == '"stable"'


def test_truncated_response_resumes_from_verified_prefix(tmp_path):
    data = b"abcdefgh"

    class TruncatedResponse(Response):
        def iter_raw(self, chunk_size):
            yield data[:4]
            raise httpx.RemoteProtocolError("truncated body")

    transport = Transport(TruncatedResponse(headers={"etag": '"stable"'}),
        Response([data[4:]], status=206,
                 headers={"etag": '"stable"', "content-range": "bytes 4-7/8"}))
    downloader = EngineDownloader(EngineInstallStore(tmp_path), transport)

    assert downloader.download(component(data)).read_bytes() == data
    assert transport.requests[1][2]["Range"] == "bytes=4-7"
    assert transport.requests[1][2]["If-Range"] == '"stable"'


def test_failed_network_retries_stop_at_the_original_deadline(tmp_path, monkeypatch):
    from amika.setup import engine_download

    clock = [0]
    monkeypatch.setattr(engine_download, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    class InterruptedResponse(Response):
        def iter_raw(self, chunk_size):
            clock[0] += 1
            raise httpx.ReadTimeout("body idle")
            yield

    transport = Transport(*[InterruptedResponse() for _ in range(3)])
    downloader = EngineDownloader(EngineInstallStore(tmp_path), transport, deadline_seconds=2)

    with pytest.raises(EngineInstallError, match="download_deadline"):
        downloader.download(component())
    assert len(transport.requests) == 2


@pytest.mark.parametrize("override,expected_length", [(None, 4), (7200, 0)])
def test_large_download_uses_size_budget_unless_deadline_is_explicit(
        tmp_path, monkeypatch, override, expected_length):
    from amika.setup import engine_download

    clock = [0]
    monkeypatch.setattr(engine_download, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    large = replace(component(b"abcdefgh"), size_bytes=2_271_145_830)

    class SlowResponse(Response):
        def iter_raw(self, chunk_size):
            clock[0] = 7201
            yield b"abcd"
            clock[0] = 24 * 60 * 60 + 1
            yield b"efgh"

    store = EngineInstallStore(tmp_path)
    downloader = EngineDownloader(store, Transport(SlowResponse()), deadline_seconds=override)
    with pytest.raises(EngineInstallError, match="download_deadline"):
        downloader.download(large)
    target, partial, metadata = downloader._paths(large)
    assert not target.exists()
    assert partial.read_bytes() == b"abcd"[:expected_length]
    assert read_json(metadata)["length"] == expected_length


@pytest.mark.parametrize("headers,status,code", [
    ({"etag": '"changed"', "content-range": "bytes 4-7/8"}, 206, "download_etag_changed"),
    ({"etag": '"stable"', "content-range": "bytes 3-7/8"}, 206, "download_content_range"),
    ({"etag": '"stable"', "content-range": "bytes 4-6/8"}, 206, "download_content_range"),
    ({"etag": '"stable"'}, 200, "download_resume_rejected"),
])
def test_resume_mismatch_preserves_partial(tmp_path, headers, status, code):
    data = b"abcdefgh"
    store = EngineInstallStore(tmp_path)
    downloader = EngineDownloader(store, Transport(Response([data[4:]], status=status, headers=headers)))
    target, partial, meta = downloader._paths(component(data))
    store.write_json(meta, {"version": 1, "source": {"url": component(data).url,
        "sha256": component(data).sha256, "size_bytes": 8}, "length": 4,
        "sha256": hashlib.sha256(data[:4]).hexdigest(), "etag": '"stable"'})
    partial.write_bytes(data[:4])
    with pytest.raises(EngineInstallError, match=code):
        downloader.download(component(data))
    assert partial.read_bytes() == data[:4] and not target.exists()


@pytest.mark.parametrize("mutation", ["source", "content", "orphan"])
def test_unknown_partial_never_contacts_network_or_deletes(tmp_path, mutation):
    data = b"abcdefgh"
    store = EngineInstallStore(tmp_path)
    transport = Transport()
    downloader = EngineDownloader(store, transport)
    _, partial, meta = downloader._paths(component(data))
    source = {"url": component(data).url, "sha256": component(data).sha256, "size_bytes": 8}
    store.write_json(meta, {"version": 1, "source": source, "length": 4,
        "sha256": hashlib.sha256(data[:4]).hexdigest(), "etag": None})
    partial.write_bytes(data[:4])
    if mutation == "source":
        value = read_json(meta)
        value["source"]["url"] += "?different"
        store.write_json(meta, value, replace=True)
    elif mutation == "content":
        partial.write_bytes(b"bad!")
    else:
        meta.unlink()
    before = partial.read_bytes()
    with pytest.raises(EngineInstallError):
        downloader.download(component(data))
    assert partial.read_bytes() == before and transport.requests == []


@pytest.mark.parametrize("response,code", [
    (Response([b"longer than admitted"]), "download_size"),
    (Response([b"bad-bytes!!!"]), "download_checksum"),
    (Response([b"fixture-data"], headers={"content-length": "13"}), "download_content_length"),
    (Response([b"fixture-data"], headers={"content-encoding": "gzip"}), "download_encoding"),
    (Response(status=404), "download_http"),
])
def test_download_bounds(tmp_path, response, code):
    with pytest.raises(EngineInstallError, match=code):
        EngineDownloader(EngineInstallStore(tmp_path), Transport(response)).download(component())


def test_redirect_requires_https_and_has_bounded_hops(tmp_path):
    transport = Transport(Response(status=302, headers={"location": "http://unsafe.invalid/model"}))
    with pytest.raises(EngineInstallError, match="unsafe_download_url"):
        EngineDownloader(EngineInstallStore(tmp_path), transport).download(component())
    transport = Transport(*(Response(status=302, headers={"location": "/loop"}) for _ in range(6)))
    with pytest.raises(EngineInstallError, match="download_redirect_limit"):
        EngineDownloader(EngineInstallStore(tmp_path), transport).download(component())
    assert len(transport.requests) == 6


def test_hardlinked_cache_is_rejected_without_touching_other_name(tmp_path):
    store = EngineInstallStore(tmp_path)
    downloader = EngineDownloader(store, Transport())
    target, _, _ = downloader._paths(component())
    target.parent.mkdir(parents=True)
    other = tmp_path / "other"
    other.write_bytes(b"fixture-data")
    os.link(other, target)
    with pytest.raises((EngineInstallError, ValueError)):
        downloader.download(component())
    assert other.read_bytes() == b"fixture-data"


def test_interrupted_final_publication_resumes_only_matching_prefix(tmp_path):
    data = b"abcdefgh"
    store = EngineInstallStore(tmp_path)
    downloader = EngineDownloader(store, Transport())
    target, partial, meta = downloader._paths(component(data))
    store.write_json(meta, {"version": 1, "source": {"url": component(data).url,
        "sha256": component(data).sha256, "size_bytes": 8}, "length": 8,
        "sha256": component(data).sha256, "etag": None})
    partial.write_bytes(data)
    target.write_bytes(data[:3])
    assert downloader.download(component(data)).read_bytes() == data
    assert not partial.exists()


def test_interrupted_final_publication_unknown_prefix_is_preserved(tmp_path):
    data = b"abcdefgh"
    store = EngineInstallStore(tmp_path)
    downloader = EngineDownloader(store, Transport())
    target, partial, meta = downloader._paths(component(data))
    store.write_json(meta, {"version": 1, "source": {"url": component(data).url,
        "sha256": component(data).sha256, "size_bytes": 8}, "length": 8,
        "sha256": component(data).sha256, "etag": None})
    partial.write_bytes(data)
    target.write_bytes(b"bad")
    with pytest.raises(EngineInstallError, match="publication_conflict"):
        downloader.download(component(data))
    assert target.read_bytes() == b"bad" and partial.read_bytes() == data


def test_url_credentials_and_plain_http_rejected(tmp_path):
    for url in ("http://fixture.invalid/a", "https://user:secret@fixture.invalid/a"):
        with pytest.raises(EngineInstallError, match="unsafe_download_url"):
            EngineDownloader(EngineInstallStore(tmp_path), Transport()).download(replace(component(), url=url))


def test_download_pre_append_swap_preserves_replaced_prefix(tmp_path, monkeypatch):
    from amika.setup import engine_download
    data = b"abcdefgh"
    store = EngineInstallStore(tmp_path)
    downloader = EngineDownloader(store, Transport(Response([data[4:]], status=206,
        headers={"etag": '"stable"', "content-range": "bytes 4-7/8"})))
    _, partial, metadata = downloader._paths(component(data))
    store.write_json(metadata, {"version": 1, "source": {"url": component(data).url,
        "sha256": component(data).sha256, "size_bytes": 8}, "length": 4,
        "sha256": hashlib.sha256(data[:4]).hexdigest(), "etag": '"stable"'})
    partial.write_bytes(data[:4])
    original = engine_download.open_write

    @contextmanager
    def swapped(path, **kwargs):
        if path == partial and kwargs.get("append"):
            partial.write_bytes(b"evil")
        with original(path, **kwargs) as stream:
            yield stream

    monkeypatch.setattr(engine_download, "open_write", swapped)
    with pytest.raises(EngineInstallError, match="partial_changed"):
        downloader.download(component(data))
    assert partial.read_bytes() == b"evil"
