"""One asynchronous updater per installed app. Qt only sends commands and polls snapshots."""

import asyncio
from dataclasses import dataclass, replace
import os
from queue import Empty, SimpleQueue
from threading import Thread
import time

import httpx

from amika import __version__
from amika.core.files import StorageError
from . import download
from .manifest import Release, UpdateError, version_tuple
from .store import Preferences, UpdateStore
from .verify import verify_or_discard

START_DELAY = 30
CHECK_INTERVAL = 6 * 3600
SNOOZE = 24 * 3600


@dataclass(frozen=True)
class Approval:
    release: Release
    language: str


@dataclass(frozen=True)
class Snapshot:
    state: str = 'loading'
    release: Release | None = None
    prefs: Preferences = Preferences()
    received: int = 0
    rate: int = 0
    error: str = ''
    required: int = 0
    retry: str = 'check'
    notice: int = 0
    can_install: bool = False


def _reason(exc):
    if isinstance(exc, UpdateError):
        return exc.code, exc.required
    if isinstance(exc, (httpx.HTTPError, TimeoutError)):
        return 'network', 0
    if getattr(exc, 'winerror', None) == 112 or getattr(exc, 'errno', None) == 28:
        return 'disk_full', 0
    return 'storage', 0


class Session:
    """Owned by a single asyncio loop. No Qt objects or settings secrets cross the boundary."""

    def __init__(self, store, channel, http, publish, helper=None, *, current=__version__,
                 monotonic=time.monotonic, clock=time.time):
        self.store, self.channel, self.http = store, channel, http
        self.publish, self.helper, self.current = publish, helper, current
        self.monotonic, self.clock = monotonic, clock
        self.view = Snapshot(can_install=helper is not None)
        self.next_check = monotonic() + START_DELAY
        self.operation = None
        self.stopping = False
        self.recovering = False

    def _emit(self, *, notice=False, **changes):
        self.view = replace(self.view, **changes, notice=self.view.notice + int(notice))
        self.publish(self.view)

    def _fail(self, exc, retry='check'):
        reason, required = _reason(exc)
        self._emit(state='failed', rate=0, error=reason, required=required, retry=retry)

    def _muted(self, release):
        return self.view.prefs.muted(release.version, self.clock())

    def _prefs(self, **values):
        result = replace(self.view.prefs, **values)
        self.store.save_preferences(result)
        self._emit(prefs=result)

    def restore(self):
        try:
            prefs = self.store.preferences()
        except (OSError, StorageError, UpdateError):
            # Never infer consent from an unreadable file. The new GUI must still
            # be able to acknowledge a completed installation while offline.
            self._emit(prefs=Preferences(auto_check=False), state='failed', error='storage')
        else:
            self._emit(prefs=prefs, state='idle')
        prior = self.store.record('request.json')
        if prior:
            target = version_tuple(prior.get('version'))
            if prior.get('phase') in ('installing', 'requested', 'failed'):
                self.recovering = target == version_tuple(self.current)
                if self.recovering:
                    return
                if target > version_tuple(self.current):
                    self.next_check = self.monotonic() + CHECK_INTERVAL
                    cached = self.store.offer(self.channel, self.current)
                    if (cached and cached.version == prior['version']
                            and cached.sha256 == prior.get('sha256') and self.store.payload(cached).exists()):
                        # Retry goes through signature and file verification. A
                        # previous commit can never authorize another restart.
                        self._emit(state='failed', release=cached, error='interrupted', retry='download')
                    else:
                        self._fail(UpdateError('interrupted'))
                    return
                self.store.file('request.json').unlink(missing_ok=True)
        try:
            release = self.store.offer(self.channel, self.current)
        except UpdateError as exc:
            if exc.code != 'downgrade':
                raise
            release = None
        if release:
            self._admit(release, restored=True)
        else:
            self.store.prune()
            self.store.file('offer.bin').unlink(missing_ok=True)

    def _gui_ready(self):
        if not self.recovering:
            return
        prior = self.store.record('request.json')
        if not prior or version_tuple(prior.get('version')) > version_tuple(self.current):
            return
        self.recovering = False
        self.store.write('ready.json', {'version': self.current, 'pid': os.getpid()})
        self.store.write('request.json', dict(prior, phase='confirmed', error=''))
        self.store.file('offer.bin').unlink(missing_ok=True)
        self.store.prune()
        self._emit(state='confirmed', release=None, error='')

    def _admit(self, release, *, restored=False):
        final = self.store.payload(release)
        partial = self.store.payload(release, partial=True)
        count = partial.stat().st_size if partial.exists() else 0
        if final.exists():
            self._emit(state='verifying', release=release, received=release.size)
            verify_or_discard(self.store, release)
            state, count = 'ready', release.size
        else:
            state = 'paused' if partial.exists() else 'available'
        self._emit(state=state, release=release, received=count, error='', rate=0, required=0,
                   notice=not self._muted(release) and (not restored or state == 'ready'))

    async def _check(self, *, manual):
        self.next_check = self.monotonic() + CHECK_INTERVAL
        previous = self.view
        self._emit(state='checking', error='', required=0, rate=0)
        try:
            release, raw, signature = await download.check(self.http, self.channel, self.current)
        except (httpx.HTTPError, TimeoutError, UpdateError) as exc:
            if (previous.state not in ('available', 'paused', 'ready')
                    or _reason(exc)[0] != 'network'):
                raise
            # A transient refresh failure cannot invalidate a separately
            # authenticated offer. Installation still verifies the staged bytes.
            self._emit(state=previous.state, error='network' if manual else '')
            return
        last = self.view.release
        if last and (not release or version_tuple(release.version) < version_tuple(last.version)):
            raise UpdateError('downgrade')
        if last and release.version == last.version and release.sha256 != last.sha256:
            raise UpdateError('manifest')
        prior = self.store.record('request.json')
        if prior and prior.get('phase') in ('requested', 'installing', 'failed'):
            self.store.file('request.json').unlink(missing_ok=True)
        if not release:
            self._emit(state='current', release=None, received=0)
            return
        self.store.remember(raw, signature)
        self.store.prune(keep=release)
        self._admit(release)
        if (self.view.state in ('available', 'paused') and self.view.prefs.auto_download
                and self.view.prefs.manual_only != release.version and not self._muted(release)):
            await self._transfer()

    def _progress(self, state, received, rate):
        self._emit(state=state, received=received, rate=rate, error='', required=0)

    async def _transfer(self):
        release = self.view.release
        if self.store.offer(self.channel, self.current) != release:
            raise UpdateError('signature')
        if self.view.error == 'interrupted':
            self.store.file('request.json').unlink(missing_ok=True)
        install_dir = self.helper.directory if self.helper else None
        await download.download(self.http, self.store, release, self._progress,
                                install_dir=install_dir)
        self._emit(state='ready', notice=not self._muted(release), rate=0,
                   received=release.size, error='', required=0)

    async def _prepare(self, language):
        self._emit(state='preparing', error='', required=0)
        release = self.view.release
        if not self.helper or self.store.offer(self.channel, self.current) != release:
            raise UpdateError('handoff')
        self.store.require_space(release, install_dir=self.helper.directory)
        verify_or_discard(self.store, release)
        self.store.file('ready.json').unlink(missing_ok=True)
        self.store.request(release, 'requested', language)
        await self.helper.prepare(release.sha256)
        self._emit(state='restarting')

    async def _operate(self, command, value):
        try:
            if command == 'check':
                await self._check(manual=value is True)
            elif command == 'download':
                await self._transfer()
            else:
                await self._prepare(value)
        except Exception as exc:
            failed = self.view.state
            retry = 'download' if failed in ('downloading', 'verifying') or command == 'download' else 'check'
            if command == 'install' and self.view.release:
                try:
                    self.store.request(self.view.release, 'failed', error=_reason(exc)[0])
                except (OSError, UpdateError, StorageError):
                    pass
                retry = 'download'
            if isinstance(exc, UpdateError) and exc.code in ('signature', 'manifest', 'channel', 'downgrade'):
                retry = 'check'
            self._fail(exc, retry)

    async def stop(self):
        if self.operation and not self.operation.done():
            self.operation.cancel()
            try:
                await self.operation
            except asyncio.CancelledError:
                pass

    async def command(self, name, value=None):
        view = self.view
        release = view.release
        working = self.operation and not self.operation.done()
        if name == 'shutdown':
            self.stopping = True
            await self.stop()
            return
        if name == 'gui_ready':
            self._gui_ready()
            return
        if name == 'abort' and view.state == 'restarting':
            self.helper.abort()
            self.store.file('request.json').unlink(missing_ok=True)
            self._emit(state='ready')
            return
        if view.state in ('preparing', 'restarting') or self.recovering:
            return
        if (name in ('later', 'pause', 'cancel', 'download', 'resume', 'retry')
                and value is not None and value != release):
            return
        if name in ('auto_check', 'auto_download') and type(value) is bool:
            self._prefs(**{name: value})
            if name == 'auto_check' and value:
                self.next_check = self.monotonic() + START_DELAY
            return
        if name == 'later' and release:
            self._prefs(snoozed=release.version, until=int(self.clock()) + SNOOZE)
            return
        if name in ('pause', 'cancel') and release and (view.state in ('downloading', 'paused')
                or name == 'cancel' and view.state == 'failed' and view.retry == 'download'):
            await self.stop()
            self._prefs(manual_only=release.version)
            if name == 'cancel':
                self.store.discard(release)
                if view.error == 'interrupted':
                    self.store.file('request.json').unlink(missing_ok=True)
                self._emit(state='available', rate=0, received=0, required=0, error='')
            else:
                partial = self.store.payload(release, partial=True)
                self._emit(state='paused', rate=0, received=partial.stat().st_size if partial.exists() else 0)
            return
        if working:
            return
        if name == 'retry' and view.state == 'failed':
            name = view.retry
        if name == 'check':
            self.next_check = self.monotonic() + CHECK_INTERVAL
        elif name in ('download', 'resume') and release and view.state in ('available', 'paused', 'failed'):
            name = 'download'
            self._prefs(snoozed='', until=0, manual_only='')
        elif name == 'install' and release and view.state == 'ready':
            if (not self.helper or not isinstance(value, Approval)
                    or value.release != release or value.language not in ('en', 'id')):
                raise UpdateError('handoff')
            value = value.language
        else:
            return
        self.operation = asyncio.create_task(self._operate(name, value))
        await asyncio.sleep(0)

    async def tick(self):
        if self.view.prefs.auto_check and self.monotonic() >= self.next_check:
            await self.command('check', False)


class UpdateWorker:
    """GUI-facing mailbox. Snapshot replacement coalesces progress without growing a queue."""

    def __init__(self, root, channel, helper=None, *, transport=None):
        self.store, self.channel, self.helper = UpdateStore(root), channel, helper
        self.transport = transport
        self.snapshot = Snapshot()
        self.commands = SimpleQueue()
        self.thread = Thread(target=self._run, name='amika-updates', daemon=True)

    def start(self):
        self.thread.start()

    def send(self, command, value=None):
        self.commands.put((command, value))

    def _publish(self, snapshot):
        self.snapshot = snapshot

    def _run(self):
        try:
            with self.store.owner():
                asyncio.run(self._loop())
        except Exception as exc:
            self.snapshot = Snapshot(state='disabled', error=_reason(exc)[0])

    async def _loop(self):
        async with download.client(self.transport) as http:
            session = Session(self.store, self.channel, http, self._publish, self.helper)
            try:
                session.restore()
            except (UpdateError, OSError, StorageError) as exc:
                session._fail(exc)
            try:
                while not session.stopping:
                    try:
                        name, value = self.commands.get_nowait()
                    except Empty:
                        await session.tick()
                        await asyncio.sleep(.075)
                        continue
                    try:
                        await session.command(name, value)
                    except Exception as exc:
                        session._fail(exc)
            finally:
                await session.stop()

    def shutdown(self, timeout=3):
        self.send('shutdown')
        self.thread.join(timeout)
        return not self.thread.is_alive()
