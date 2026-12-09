"""Run the real chat layout with a disposable profile and explicit Witch model."""

from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QTimer, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from amika.avatar.character_policy import require_witch_avatar
from amika.avatar.physics import _pin_cache
from amika.core.paths import AppPaths
from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime
from amika.desktop.capture import set_capture_exclusion
from amika.providers import ProviderRegistry
from amika.settings.schema import empty_settings
from . import ICON_DIR
from .avatar_loader import AvatarLoader, AvatarSession
from .chat_window import ChatWindow
from .companion_scene import CompanionScene
from .scene_trial_benchmark import SceneTrialBenchmark


_TRIAL_STORAGE = Path(__file__).resolve().parents[3] / '.local'


def prepare_scene_trial(avatar, data_dir, report=None):
    require_witch_avatar(avatar)
    for value in (avatar, data_dir, report):
        if value is not None and ('..' in value.parts or '\0' in str(value)):
            raise ValueError('Use direct model and trial storage paths.')
    avatar, data = avatar.absolute(), data_dir.absolute()
    report = report.absolute() if report is not None else None
    if (not avatar.is_file() or not data.is_relative_to(_TRIAL_STORAGE) or data == _TRIAL_STORAGE
            or data.resolve() != data or data.exists()
            or report is not None and (report.parent != data or report.suffix.lower() != '.json')):
        raise ValueError('Use a Witch model, new .local directory and a JSON report in that directory.')
    with _pin_cache(data.parent, create=True):
        data.mkdir()
    return avatar, data, report


def save_trial_report(path, result):
    with _pin_cache(path.parent), path.open('x', encoding='utf-8') as output:
        json.dump(result, output, indent=2, allow_nan=False)


class SceneTrial(QObject):
    def __init__(self, app, presenter, model, data, *, benchmark=False):
        super().__init__(app)
        self.app = app
        self.presenter = presenter
        self.model = model
        self.paths = AppPaths(data)
        self.session = self.loader = self.lease = None
        self.capture_exclusion = None
        self.environment = None
        self.failure = None
        self.ready = False
        self._last_image = None
        self._paint_sequence = 0
        cache = self.paths.child('cache/avatar-prepared')
        scene_factory = CompanionScene
        if presenter == 'qt-quick':
            from .quick_companion_scene import QuickCompanionScene
            scene_factory = QuickCompanionScene
            self.loader = AvatarLoader(cache, self, renderer_selection={'backend': 'legacy'})
        else:
            self.session = AvatarSession(cache, self, renderer_selection={'backend': 'legacy'})
        self.window = ChatWindow(self.paths, scene_factory=scene_factory,
                                 avatar_session=(lambda: self.session) if self.session else None,
                                 registry_factory=lambda: ProviderRegistry(empty_settings(), None))
        self.window.setWindowTitle('Amika · Qt Quick trial' if self.loader else 'Amika · Widgets trial')
        self.scene = self.window.scene
        self.measurement = None
        self._tick_timer = QTimer(self, interval=20)
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick_timer.timeout.connect(self._tick)
        self._startup_timer = QTimer(self, interval=60_000, singleShot=True)
        self._startup_timer.timeout.connect(lambda: self._fail('avatar_startup_timeout'))
        if benchmark:
            self.measurement = SceneTrialBenchmark(presenter, self.playback, 1, self._done)
            self.window.installEventFilter(self)
        if self.loader is not None:
            self.loader.prepared.connect(self._prepared)
            self.loader.failed.connect(self._load_failed)
            self.scene.avatar_error.connect(self._fail)
            self.scene.avatar_frame_presented.connect(self._quick_frame)
        else:
            self.session.failed.connect(self._load_failed)
            self.scene.painted_frame_observer = self._widget_frame

    def open(self):
        bounds = self.window.frameGeometry()
        bounds.moveCenter(self.window.screen().availableGeometry().center())
        self.window.move(bounds.topLeft())
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()
        self._startup_timer.start()
        if self.loader is not None:
            self.capture_exclusion = set_capture_exclusion(int(self.window.winId()))
            if not self.capture_exclusion.applied:
                self.window.sidebar.show_error('Capture exclusion is unavailable in this window.')
            self.loader.load(self.model)
        else:
            self.session.load(self.model, presentation_target='scene')
        if self.measurement:
            self._tick_timer.start()

    def _prepared(self, generation, lease):
        self.lease = lease
        self.scene.start_avatar(lease, model_session=generation)

    def _load_failed(self, _generation, code):
        self._fail(code)

    def _fail(self, code):
        if self.failure is not None:
            return
        self.failure = code
        self._startup_timer.stop()
        self.window.sidebar.show_error(f'Witch could not continue ({code}).')
        if self.measurement:
            self.measurement.finish(code)

    def _quick_frame(self, sequence, at):
        size = self.scene.physical_frame_size
        self._observe(sequence, (size.width(), size.height()), at=at)

    def _widget_frame(self, image):
        key = image.cacheKey()
        if key != self._last_image:
            self._last_image = key
            self._paint_sequence += 1
            self._observe(self._paint_sequence, (image.width(), image.height()))

    def _observe(self, sequence, size, *, at=None):
        self.ready = True
        if self.measurement is None:
            self._startup_timer.stop()
            return
        if self.environment is None:
            if not self.window.isActiveWindow():
                return
            if self.loader is not None:
                lease = self.lease
                vendor, renderer = self.scene.gl_vendor, self.scene.gl_renderer
            else:
                proxy = self.session.window
                lease = proxy._lease
                report = proxy.report()
                vendor, renderer = report.get('gl_vendor'), report.get('gl_renderer')
            if not vendor or not renderer:
                self._fail('gl_adapter_unavailable')
                return
            self._startup_timer.stop()
            self.measurement.set_renderer({'vendor': vendor, 'renderer': renderer})
            self.environment = self._viewport()
            self.environment['model_sha256'] = sha256(lease.manifest_json.encode('utf-8')).hexdigest()
        self.measurement.observe(sequence, size, timestamp=at)

    def _viewport(self):
        ratio = self.window.devicePixelRatioF()
        return {
            'window_logical_size': [self.window.width(), self.window.height()],
            'pane_physical_size': [round(self.scene.width() * ratio), round(self.scene.height() * ratio)],
            'device_pixel_ratio': ratio, 'refresh_hz': self.window.screen().refreshRate(), 'fps_cap': 60,
        }

    def playback(self, event):
        if self.loader is not None:
            return self.scene.apply_playback_event(event)
        proxy = self.session.window
        return proxy is not None and proxy.send_playback_event(event)

    def _tick(self):
        if self.environment is not None:
            if (not self.window.isVisible() or self.window.isMinimized()
                    or not self.window.isActiveWindow()):
                self._fail('trial_not_foreground')
                return
            if any(value != self.environment[key] for key, value in self._viewport().items()):
                self._fail('trial_viewport_changed')
                return
        self.measurement.tick()

    def _done(self, _result):
        self._tick_timer.stop()
        self._startup_timer.stop()
        self.app.quit()

    def eventFilter(self, watched, event):
        if watched is self.window and event.type() == QEvent.Type.Close:
            self.measurement.finish('trial_window_closed')
        return False

    def shutdown(self):
        if self.measurement:
            self.measurement.finish('trial_interrupted')
        self._startup_timer.stop()
        affinity = self.capture_exclusion if self.loader else self.window.scene_binding.affinity
        clean_chat = self.window.shutdown()
        if self.loader is not None:
            if clean_chat and self.lease is not None:
                self.loader.release(self.lease)
                self.lease = None
            clean_avatar = self.loader.shutdown() and self.lease is None
        else:
            clean_avatar = self.session.shutdown()
        cleaned = clean_chat and clean_avatar
        result = (self.measurement.result if self.measurement else
                  {'presenter': self.presenter, 'failure': self.failure})
        if not cleaned:
            result['failure'] = result['failure'] or 'trial_cleanup_failed'
        result.update(environment=self.environment, capture_exclusion=asdict(affinity) if affinity else None,
                      owned_workers_stopped=cleaned, valid=self.ready and result['failure'] is None)
        return result


def run_scene_trial(presenter, model, data, *, benchmark):
    try:
        ensure_process_lifetime()
    except ProcessLifetimeError as error:
        return {'presenter': presenter, 'failure': error.code, 'valid': False}
    app = QApplication(['amika-scene-trial'])
    app.setWindowIcon(QIcon(str(ICON_DIR / 'icon.png')))
    trial = SceneTrial(app, presenter, model, data, benchmark=benchmark)
    trial.open()
    app.exec()
    return trial.shutdown()
