"""Authenticated recovery of interrupted permanent avatar imports on Windows."""

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import PurePosixPath
import re
import struct

from .physics import _pin_cache
from .recovery import (
    MAX_FRAME_BYTES, MAX_RECOVERY_RECORDS, MAX_ROOT_ENTRIES,
    OwnerIdentity, RecoveryError, _empty_output_identity, _frame, _identity,
    _node, _owner, _owner_state, _plain_frame, _root_tag, process_identity,
)


_MAGIC = b"AMIKA-AVATAR-IMPORT-OWNER\0\x01"
_NAME = re.compile(r"([0-9a-f]{32})\.import-owner\Z")
# A frame stores one full relative path. Account for JSON escapes and DPAPI
# overhead for every admitted node, including long non-ASCII paths.
MAX_IMPORT_JOURNAL_BYTES = 64 * 1024 * 1024


@dataclass
class ImportRecoveryReport:
    recovered: int = 0
    complete: int = 0
    live: int = 0
    preserved: int = 0


class ImportJournal:
    def __init__(self, root, directory, model):
        self.path = root / f"{directory.name}.import-owner"
        self.directory = directory
        owner = process_identity()
        contents = _MAGIC + _frame({"root": _root_tag(root), "directory": directory.name,
                                  "model": model, "pid": owner.pid, "created": owner.created})
        with self.path.open("xb") as stream:
            self.identity = _empty_output_identity(stream, self.path)
            if stream.write(contents) != len(contents):
                raise RecoveryError()
            stream.flush()
            os.fsync(stream.fileno())
        self.offset = len(contents)
        self.digest = sha256(contents)
        self.sequence = 0
        self.pending_frame = b""

    def _append(self, kind, name, identity=None):
        frame = _frame({"kind": kind, "name": name, "identity": identity,
                        "sequence": self.sequence, "previous": self.digest.hexdigest()})
        with _node(self.path, exclusive=True, writable=True, limit=MAX_IMPORT_JOURNAL_BYTES) as marker:
            if marker.identity != self.identity or marker.size != self.offset:
                raise RecoveryError("owner_mismatch")
            self.pending_frame = frame
            marker.append(frame, self.offset, limit=MAX_IMPORT_JOURNAL_BYTES)
        self.digest.update(frame)
        self.offset += len(frame)
        self.sequence += 1
        self.pending_frame = b""

    def claim_directory(self, relative):
        with _node(self.directory / relative, directory=True, deletable=False) as node:
            self._append("directory", relative, node.identity)

    def claim_file(self, relative, stream):
        self._append("file", relative, _empty_output_identity(stream, self.directory / relative))

    def commit(self):
        self._append("complete", "", None)
        self.remove()

    def remove(self):
        with _pin_cache(self.path.parent):
            try:
                with _node(self.path, exclusive=True, limit=MAX_IMPORT_JOURNAL_BYTES) as marker:
                    if marker.identity != self.identity or marker.size < self.offset:
                        raise RecoveryError("owner_mismatch")
                    raw = marker.read(MAX_IMPORT_JOURNAL_BYTES)
                    if (sha256(memoryview(raw)[:self.offset]).digest() != self.digest.digest()
                            or not self.pending_frame.startswith(raw[self.offset:])):
                        raise RecoveryError("owner_mismatch")
                    marker.delete()
            except FileNotFoundError:
                return


def _claims(raw, root, name, cancelled):
    from .import_store import BACKUP_NAME, MAX_ENTRIES, RECEIPT_NAME, _alias, _relative

    if not raw.startswith(_MAGIC):
        raise RecoveryError("untrusted_journal")
    offset = len(_MAGIC)
    record, claims, aliases, complete = None, {}, set(), False
    digest = sha256(_MAGIC)
    sequence = 0
    while offset + 4 <= len(raw):
        if cancelled is not None and cancelled.is_set():
            raise RecoveryError("cancelled")
        length = struct.unpack_from("<I", raw, offset)[0]
        end = offset + 4 + length
        if not 1 <= length <= MAX_FRAME_BYTES or complete:
            raise RecoveryError("untrusted_journal")
        if end > len(raw):
            break
        value = _plain_frame(raw[offset + 4:end])
        if record is None:
            if (type(value) is not dict or set(value) != {"root", "directory", "model", "pid", "created"}
                    or value["root"] != _root_tag(root) or value["directory"] != name):
                raise RecoveryError("untrusted_journal")
            model = _relative(value["model"])
            parts = model.split("/")
            if len(parts) != 2 or parts[0] != "content" or not model.endswith(".model3.json"):
                raise RecoveryError("untrusted_journal")
            record = _owner(OwnerIdentity(value["pid"], value["created"])), model
        else:
            if (type(value) is not dict or set(value) != {"kind", "name", "identity", "sequence", "previous"}
                    or type(value["sequence"]) is not int or value["sequence"] != sequence
                    or value["previous"] != digest.hexdigest()):
                raise RecoveryError("untrusted_journal")
            kind, relative = value["kind"], value["name"]
            if kind == "complete":
                if relative != "" or value["identity"] is not None or RECEIPT_NAME not in claims:
                    raise RecoveryError("untrusted_journal")
                complete = True
            else:
                if len(claims) >= MAX_ENTRIES + 5:
                    raise RecoveryError("untrusted_journal")
                if relative != "" or kind != "directory":
                    _relative(relative)
                    parent = PurePosixPath(relative).parent.as_posix()
                    parent = "" if parent == "." else parent
                    if claims.get(parent, (None,))[0] != "directory":
                        raise RecoveryError("untrusted_journal")
                if (kind not in ("directory", "file") or _alias(relative) in aliases
                        or (kind == "directory" and relative not in ("", "content")
                            and not relative.startswith("content/"))
                        or (kind == "file" and relative not in (BACKUP_NAME, RECEIPT_NAME)
                            and not relative.startswith("content/"))):
                    raise RecoveryError("untrusted_journal")
                native = _identity(value["identity"])
                if claims and native[0] != claims[""][1][0]:
                    raise RecoveryError("untrusted_journal")
                aliases.add(_alias(relative))
                claims[relative] = kind, native
            sequence += 1
        digest.update(raw[offset:end])
        offset = end
    if record is None or complete and offset != len(raw):
        raise RecoveryError("untrusted_journal")
    return (*record, claims, complete)


def _recover_directory(directory, owner, model, claims, cancelled):
    from .import_store import MAX_ENTRIES, MAX_JSON_BYTES, RECEIPT_NAME, _metadata, _receipt_records

    with ExitStack() as stack:
        try:
            root = stack.enter_context(_node(directory, directory=True))
        except FileNotFoundError:
            return "recovered"
        if claims.get("") != ("directory", root.identity):
            return "preserved"
        items, files, receipt = [], {}, None
        queue = [""]
        while queue:
            current = queue.pop()
            with os.scandir(directory / current) as entries:
                for entry in entries:
                    if cancelled is not None and cancelled.is_set():
                        return "preserved"
                    relative = f"{current}/{entry.name}" if current else entry.name
                    kind, expected = claims.get(relative, (None, None))
                    if kind is None or len(items) >= MAX_ENTRIES + 4:
                        return "preserved"
                    handles = stack.enter_context(ExitStack())
                    node = handles.enter_context(_node(directory / relative, directory=kind == "directory"))
                    if node.identity != expected:
                        return "preserved"
                    items.append((relative, node, handles))
                    if kind == "directory":
                        queue.append(relative)
                    else:
                        files[relative] = node.size
                    if relative == RECEIPT_NAME:
                        try:
                            raw = node.read(MAX_JSON_BYTES)
                            receipt, _ = _receipt_records(_metadata(raw), directory.name, model, len(raw))
                        except ValueError:
                            pass
        if (cancelled is not None and cancelled.is_set()) or _owner_state(owner) != "dead":
            return "preserved"
        if receipt is not None:
            # The final receipt is the publication boundary even if the owner
            # died before appending the completion frame.
            files.pop(RECEIPT_NAME)
            return "complete" if files == {name: row["size"] for name, row in receipt.items()} else "preserved"
        for _, node, handles in sorted(items, key=lambda item: item[0].count("/"), reverse=True):
            node.delete()
            handles.close()
        root.delete()
    return "recovered"


def recover_imports(data_root, *, cancelled=None):
    """Remove claimed incomplete imports belonging to dead processes only."""
    from .import_store import _absolute

    report = ImportRecoveryReport()
    if os.name != "nt":
        return report
    root = _absolute(data_root) / "avatar-imports"
    try:
        with _pin_cache(root):
            names = []
            with os.scandir(root) as entries:
                for index, entry in enumerate(entries):
                    if cancelled is not None and cancelled.is_set():
                        return report
                    if index >= MAX_ROOT_ENTRIES:
                        report.preserved += 1
                        break
                    match = _NAME.fullmatch(entry.name)
                    if match is not None:
                        names.append((entry.name, match[1]))
            for marker_name, name in names[:MAX_RECOVERY_RECORDS]:
                if cancelled is not None and cancelled.is_set():
                    break
                try:
                    with _node(root / marker_name, exclusive=True, limit=MAX_IMPORT_JOURNAL_BYTES) as marker:
                        owner, model, claims, complete = _claims(
                            marker.read(MAX_IMPORT_JOURNAL_BYTES), root, name, cancelled)
                        state = _owner_state(owner)
                        if state == "live":
                            outcome = "live"
                        elif state != "dead":
                            outcome = "preserved"
                        elif complete:
                            outcome = "complete"
                        else:
                            outcome = _recover_directory(root / name, owner, model, claims, cancelled)
                        if outcome in ("complete", "recovered"):
                            marker.delete()
                except (OSError, ValueError, TypeError, RuntimeError):
                    outcome = "preserved"
                setattr(report, outcome, getattr(report, outcome) + 1)
            report.preserved += max(0, len(names) - MAX_RECOVERY_RECORDS)
    except FileNotFoundError:
        pass
    return report
