"""Bounded, hash-verified HTTPS downloads with identity-bound resumable partials."""

from contextlib import ExitStack
from dataclasses import dataclass
import hashlib
import os
import re
import time
from urllib.parse import urljoin, urlsplit

import httpx

from amika.avatar.snapshot import _read_pin
from .engine_store import (CHUNK_BYTES, EngineInstallError, file_record, guard,
                           open_write, read_json, pin_mutable as _pin_cache, delete_owned, json_bytes,
                           json_exists)


_DOWNLOAD_BUDGET_BYTES_PER_SECOND = 64 * 1024
_MAX_DOWNLOAD_SECONDS = 24 * 60 * 60
_MAX_TRANSFER_RETRIES = 12


def download_budget_seconds(size_bytes):
    """Budget for a slow connection, subject to a finite transfer limit."""
    rate = _DOWNLOAD_BUDGET_BYTES_PER_SECOND
    return min(_MAX_DOWNLOAD_SECONDS, (size_bytes + rate - 1) // rate)


@dataclass(frozen=True)
class EngineProgress:
    phase: str
    component_id: str = ""
    completed_bytes: int = 0
    total_bytes: int = 0


def _url(value):
    try:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.fragment or any(ord(c) < 32 for c in value)):
            raise ValueError()
        return value
    except (TypeError, ValueError):
        raise EngineInstallError("unsafe_download_url") from None


def _source(component):
    return {"url": _url(component.url), "sha256": component.sha256,
            "size_bytes": component.size_bytes}


class EngineDownloader:
    """Call only from an owned worker. Default transport has no ambient auth/proxy."""

    def __init__(self, store, transport=None, *, deadline_seconds=None):
        if deadline_seconds is not None and (type(deadline_seconds) not in (int, float)
                or not 0 < deadline_seconds <= _MAX_DOWNLOAD_SECONDS):
            raise ValueError("Invalid download deadline.")
        self.store = store
        self.transport = transport
        self.deadline_seconds = deadline_seconds

    def _paths(self, component):
        if (not isinstance(component.sha256, str)
                or re.fullmatch(r"[0-9a-f]{64}", component.sha256) is None
                or type(component.size_bytes) is not int or component.size_bytes <= 0):
            raise EngineInstallError("invalid_component")
        base = f"downloads/{component.sha256}"
        return (self.store.path(base + ".blob"), self.store.path(base + ".part"),
                self.store.path(base + ".json"))

    def download(self, component, *, cancel=None, on_progress=None):
        self._paths(component)
        seconds = self.deadline_seconds
        if seconds is None:
            seconds = max(7200, download_budget_seconds(component.size_bytes))
        deadline = time.monotonic() + seconds

        for attempt in range(_MAX_TRANSFER_RETRIES + 1):
            try:
                return self._download_once(component, cancel=cancel, on_progress=on_progress,
                                           deadline=deadline)
            except (httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError):
                guard(cancel)
                if time.monotonic() >= deadline:
                    raise EngineInstallError("download_deadline") from None
                if attempt == _MAX_TRANSFER_RETRIES:
                    raise EngineInstallError("download_interrupted") from None

    def _download_once(self, component, *, cancel, on_progress, deadline):
        source = _source(component)
        target, partial, metadata_path = self._paths(component)
        expected = {"size_bytes": component.size_bytes, "sha256": component.sha256}
        progress = on_progress or (lambda _: None)

        def check():
            guard(cancel)
            if time.monotonic() >= deadline:
                raise EngineInstallError("download_deadline")

        with _pin_cache(target.parent, create=True), ExitStack() as stack:
            check()
            if target.exists():
                cached = file_record(target, cancel=cancel)
                if cached == expected:
                    progress(EngineProgress("verified", component.id, component.size_bytes,
                                            component.size_bytes))
                    return target
                if (cached["size_bytes"] >= component.size_bytes
                        or not partial.exists() or not json_exists(metadata_path)):
                    raise EngineInstallError("cached_download_changed")
            offset, etag, digest = 0, None, hashlib.sha256()
            if partial.exists() or json_exists(metadata_path):
                if not partial.exists() or not json_exists(metadata_path):
                    raise EngineInstallError("partial_identity_missing")
                metadata = read_json(metadata_path)
                if (not isinstance(metadata, dict)
                        or set(metadata) != {"version", "source", "length", "sha256", "etag"}
                        or metadata["version"] != 1 or type(metadata["version"]) is not int
                        or metadata["source"] != source
                        or type(metadata["length"]) is not int
                        or not 0 <= metadata["length"] <= component.size_bytes
                        or metadata["etag"] is not None and not _strong_etag(metadata["etag"])):
                    raise EngineInstallError("partial_identity_mismatch")
                record = file_record(partial, cancel=cancel)
                if record != {"size_bytes": metadata["length"], "sha256": metadata["sha256"]}:
                    raise EngineInstallError("partial_changed")
                offset, etag = metadata["length"], metadata["etag"]
                with _read_pin(partial, snapshot_file=True) as stream:
                    while chunk := stream.read(CHUNK_BYTES):
                        check()
                        digest.update(chunk)
            if offset < component.size_bytes:
                transport = self.transport
                if transport is None:
                    transport = stack.enter_context(httpx.Client(trust_env=False,
                        follow_redirects=False, timeout=httpx.Timeout(30, connect=15)))
                headers = {"Accept-Encoding": "identity"}
                if offset:
                    headers["Range"] = f"bytes={offset}-{component.size_bytes - 1}"
                    if etag:
                        headers["If-Range"] = etag
                url = source["url"]
                for redirects in range(6):
                    check()
                    response_stack = ExitStack()
                    response_context = transport.stream("GET", url, headers=headers)
                    response = response_stack.enter_context(response_context)
                    if response.status_code not in (301, 302, 303, 307, 308):
                        stack.callback(response_stack.close)
                        break
                    location = response.headers.get("location")
                    response_stack.close()
                    if not location or redirects == 5:
                        raise EngineInstallError("download_redirect_limit")
                    url = _url(urljoin(url, location))
                encoding = response.headers.get("content-encoding", "identity")
                if encoding.lower() != "identity":
                    raise EngineInstallError("download_encoding")
                response_etag = response.headers.get("etag")
                if response_etag is not None and not _strong_etag(response_etag):
                    response_etag = None
                if offset and etag and response_etag != etag:
                    raise EngineInstallError("download_etag_changed")
                if response.status_code == 206:
                    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)",
                                         response.headers.get("content-range", ""))
                    if (not match or int(match[1]) != offset
                            or int(match[2]) != component.size_bytes - 1
                            or int(match[3]) != component.size_bytes):
                        raise EngineInstallError("download_content_range")
                elif response.status_code != 200 or offset:
                    # Do not truncate an admitted partial when a server ignores Range.
                    raise EngineInstallError("download_resume_rejected" if offset else "download_http")
                declared = response.headers.get("content-length")
                if declared is not None and (not declared.isdecimal()
                        or int(declared) != component.size_bytes - offset):
                    raise EngineInstallError("download_content_length")
                if not partial.exists():
                    with open_write(partial):
                        pass
                previous_metadata = dict(metadata) if json_exists(metadata_path) else None
                metadata = {"version": 1, "source": source, "length": offset,
                            "sha256": digest.hexdigest(), "etag": response_etag}
                self.store.write_json(metadata_path, metadata, replace=json_exists(metadata_path),
                                      expected=previous_metadata)
                with open_write(partial, append=True) as stream:
                    stream.seek(0)
                    current_size = os.fstat(stream.fileno()).st_size
                    current_digest = hashlib.file_digest(stream, "sha256").hexdigest()
                    if current_size != offset or current_digest != digest.hexdigest():
                        raise EngineInstallError("partial_changed")
                    stream.seek(0, os.SEEK_END)
                    progress(EngineProgress("downloading", component.id, offset, component.size_bytes))
                    for chunk in response.iter_raw(chunk_size=CHUNK_BYTES):
                        check()
                        if not isinstance(chunk, bytes) or len(chunk) > CHUNK_BYTES:
                            raise EngineInstallError("download_chunk_limit")
                        if offset + len(chunk) > component.size_bytes:
                            raise EngineInstallError("download_size")
                        stream.write(chunk)
                        stream.flush()
                        os.fsync(stream.fileno())
                        digest.update(chunk)
                        offset += len(chunk)
                        previous_metadata = dict(metadata)
                        metadata.update(length=offset, sha256=digest.hexdigest())
                        self.store.write_json(metadata_path, metadata, replace=True,
                                              expected=previous_metadata)
                        progress(EngineProgress("downloading", component.id, offset,
                                                component.size_bytes))
                    check()
            progress(EngineProgress("verifying", component.id, offset, component.size_bytes))
            if file_record(partial, cancel=cancel) != expected:
                raise EngineInstallError("download_checksum")
            check()
            # Recovery may append a verified source prefix left by abrupt death.
            from .engine_install import _publish
            _publish(partial, target, expected, cancel=cancel)
            if file_record(target, cancel=cancel) != expected:
                raise EngineInstallError("download_publication_changed")
            delete_owned(partial, expected)
            raw_metadata = json_bytes(metadata)
            delete_owned(metadata_path, {"size_bytes": len(raw_metadata),
                "sha256": hashlib.sha256(raw_metadata).hexdigest()})
            progress(EngineProgress("verified", component.id, offset, component.size_bytes))
            return target

    def reset_partial(self, component):
        """Explicit retry reset deletes only bytes still matching their owned ledger."""
        _, partial, metadata_path = self._paths(component)
        with _pin_cache(partial.parent):
            metadata = read_json(metadata_path)
            if (metadata.get("source") != _source(component)
                    or file_record(partial) != {"size_bytes": metadata.get("length"),
                                               "sha256": metadata.get("sha256")}):
                raise EngineInstallError("partial_changed")
            delete_owned(partial, {"size_bytes": metadata.get("length"),
                                   "sha256": metadata.get("sha256")})
            raw_metadata = json_bytes(metadata)
            delete_owned(metadata_path, {"size_bytes": len(raw_metadata),
                "sha256": hashlib.sha256(raw_metadata).hexdigest()})


def _strong_etag(value):
    return (isinstance(value, str) and len(value) <= 1024 and len(value) >= 2
            and value.startswith('"') and value.endswith('"')
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))
