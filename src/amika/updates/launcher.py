"""Start the independently frozen supervisor before entering the worker Job Object."""

import asyncio
import hashlib
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import sys
from threading import Thread

from amika import __version__
from amika.core.files import StorageError, atomic_write
from .manifest import UpdateError
from .store import UpdateStore, pinned_file
from .windows import registered, spawn


class HelperLink:
    def __init__(self, proc, directory):
        self.proc, self.directory = proc, directory
        self.replies = SimpleQueue()
        self.prepared = False
        self._reader = Thread(target=self._read, name='updater-replies', daemon=True)
        self._reader.start()

    def _read(self):
        try:
            with self.proc.stdout as stream:
                while line := stream.readline(32):
                    self.replies.put(line.strip())
        except OSError:
            pass
        finally:
            self.replies.put(b'closed')

    def _send(self, data):
        try:
            self.proc.stdin.write(data + b'\n')
            self.proc.stdin.flush()
        except (OSError, ValueError):
            raise UpdateError('handoff') from None

    async def prepare(self, digest):
        self._send(b'prepare ' + digest.encode('ascii'))
        try:
            async with asyncio.timeout(30):
                while True:
                    try:
                        reply = self.replies.get_nowait()
                    except Empty:
                        await asyncio.sleep(.05)
                        continue
                    if reply != b'prepared':
                        raise UpdateError('handoff')
                    self.prepared = True
                    return
        except TimeoutError:
            self.finish(False)
            raise UpdateError('handoff') from None

    def abort(self):
        self.prepared = False
        self._send(b'abort')

    def finish(self, authorized):
        try:
            if authorized and self.prepared:
                self._send(b'commit')
                return True
            return not authorized
        except UpdateError:
            return False
        finally:
            self.prepared = False
            try:
                self.proc.stdin.close()
            except OSError:
                pass


def stage_helper(store, source, digest):
    """A digest embedded in the main executable binds the separately shipped helper."""
    if len(digest) != 64:
        raise UpdateError('handoff')
    staged = store.file(f'helper-{digest}.exe')
    if not staged.exists():
        with pinned_file(source) as stream:
            if os.fstat(stream.fileno()).st_size > 64 * 1024**2:
                raise UpdateError('handoff')
            data = stream.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise UpdateError('handoff')
        atomic_write(staged, data)
    return staged


def start_helper(root, channel):
    try:
        executable = registered(channel, __version__)
        if executable != Path(sys.executable):
            return None
        store = UpdateStore(root)
        digest = getattr(sys, '_amika_updater_sha256', '')
        staged = stage_helper(store, executable.with_name('AmikaUpdater.exe'), digest)
        with pinned_file(staged) as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
                raise UpdateError('handoff')
            proc = spawn([staged, '--supervise', channel], pipes=True)
        try:
            store.prune(helper=staged.name)
        except (OSError, UpdateError):
            pass
        return HelperLink(proc, executable.parent)
    except (OSError, ValueError, StorageError, UpdateError):
        # A missing registration or damaged helper must not prevent a manual repair.
        return None
