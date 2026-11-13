"""Explicit, reviewable speech-fixture capture checks for source and frozen builds."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import hashlib
import io
import math
import os
from pathlib import Path
import signal
import sys
import threading
import wave

from .capture_worker import CaptureWorker, FAILURE_CODES, MAX_PCM_BYTES, SAMPLE_RATE


REPOSITORY = Path(__file__).resolve().parents[3]
MAX_FIXTURE_BYTES = 16 * 1024 * 1024
MAX_PLAYBACK_BYTES = 32 * 1024 * 1024
_probe_lock = threading.Lock()
_pending_worker = None
_pending_output = None


class ProbeError(RuntimeError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _repository():
    if not getattr(sys, "frozen", False):
        return REPOSITORY
    executable = Path(sys.executable)
    if (executable.name.casefold() != "amika.exe"
            or executable.parent.name.casefold() != "amika"
            or executable.parent.parent.name.casefold() != "dist"
            or executable.resolve(strict=True) != executable):
        raise ProbeError("unsupported_probe_layout")
    return executable.parents[2]


def _storage(output, data_root):
    root_input, output_input = Path(data_root), Path(output)
    if ".." in root_input.parts or ".." in output_input.parts:
        raise ProbeError("unsafe_output")
    root, target = Path(os.path.abspath(root_input)), Path(os.path.abspath(output_input))
    local = _repository() / ".local"
    if (not root.is_relative_to(local) or root == local
            or not target.is_relative_to(root) or target == root
            or target.suffix.casefold() != ".wav"
            or root.resolve() != root or target.parent.resolve() != target.parent):
        raise ProbeError("unsafe_output")
    if os.path.lexists(target):
        raise ProbeError("output_exists")
    return root, target


def _fixture(playback):
    from amika.avatar.physics import _pin_cache
    from amika.avatar.snapshot import _read_pin

    selected = Path(os.path.abspath(playback))
    if selected.suffix.casefold() != ".wav":
        raise ProbeError("invalid_fixture")
    try:
        with _pin_cache(selected.parent), _read_pin(selected) as stream:
            if not 44 <= os.fstat(stream.fileno()).st_size <= MAX_FIXTURE_BYTES + 65536:
                raise ProbeError("fixture_limit")
            with wave.open(stream, "rb") as source:
                frames, rate, channels = (source.getnframes(), source.getframerate(),
                                          source.getnchannels())
                if (source.getsampwidth() != 2 or source.getcomptype() != "NONE"
                        or channels not in (1, 2) or not 8000 <= rate <= 192000):
                    raise ProbeError("invalid_fixture")
                size = frames * channels * 2
                if not frames or frames / rate > 120 or size > MAX_FIXTURE_BYTES:
                    raise ProbeError("fixture_limit")
                pcm = source.readframes(frames)
                if len(pcm) != size or not any(pcm):
                    raise ProbeError("invalid_fixture")
    except FileNotFoundError:
        raise ProbeError("fixture_missing") from None
    except (wave.Error, EOFError, OSError, ValueError, RuntimeError) as error:
        if isinstance(error, ProbeError):
            raise
        raise ProbeError("invalid_fixture") from None
    return pcm, rate, channels


def _inputs(playback, output, seconds, data_root):
    if (type(seconds) not in (int, float) or not math.isfinite(seconds)
            or not 1 <= seconds <= 30):
        raise ProbeError("invalid_duration")
    root, target = _storage(output, data_root)
    pcm, rate, channels = _fixture(playback)
    playback_frames = round((seconds + 5) * rate)
    if playback_frames * channels * 2 > MAX_PLAYBACK_BYTES:
        raise ProbeError("fixture_limit")
    plan = {
        "fixture_frames": len(pcm) // (channels * 2), "fixture_sample_rate": rate,
        "fixture_channels": channels, "fixture_sha256": hashlib.sha256(pcm).hexdigest(),
        "capture_seconds": seconds, "capture_sample_rate": SAMPLE_RATE,
        "capture_channels": 1, "playback_frames": playback_frames,
        "endpoints": "default", "speech_content_reviewed": False,
        "device_switch_verified": False, "acoustic_acceptance_verified": False,
    }
    return root, target, pcm, rate, channels, plan


def _report():
    return {"prepared": False, "reason": "not_prepared", "capture_started": False,
            "playback_started": False, "gate_passed": False,
            "physical_aec_passed": False, "migration_complete": False,
            "owned_worker_stopped": True, "output_saved": False}


def prepare_capture_probe(playback, output, seconds=10.0, *, data_root):
    """Validate the selected fixture/destination without devices or file creation."""
    report = _report()
    try:
        *_, plan = _inputs(playback, output, seconds, data_root)
        report.update(prepared=True, reason="prepared", plan=plan)
    except (ProbeError, OSError, TypeError, ValueError) as error:
        report["reason"] = error.code if isinstance(error, ProbeError) else "invalid_probe"
    return report


@contextmanager
def _output_parent(root, target):
    from amika.avatar.physics import _pin_cache

    with _pin_cache(root, create=True), _pin_cache(target.parent, create=True):
        yield


def _publish_wav(target, pcm):
    """Expose complete WAV bytes only after an exclusive CREATE_NEW handle closes."""
    global _pending_output
    if not pcm or len(pcm) % 2 or len(pcm) > MAX_PCM_BYTES:
        raise ProbeError("capture_invalid_pcm")
    memory = io.BytesIO()
    with wave.open(memory, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(SAMPLE_RATE)
        wav.writeframes(pcm)
    data = memory.getvalue()
    from amika.avatar.recovery import _api

    api = _api()
    handle = api.CreateFileW(str(target), 0x80000000 | 0x40000000 | 0x10000,
                             0, None, 1, 0x00200000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ProbeError("output_storage")
    published = False
    error = None
    try:
        written = wintypes.DWORD()
        buffer = ctypes.create_string_buffer(data)
        if (not api.WriteFile(handle, buffer, len(data), ctypes.byref(written), None)
                or written.value != len(data) or not api.FlushFileBuffers(handle)):
            raise ProbeError("output_storage")
        published = True
    except Exception as caught:
        error = caught if isinstance(caught, ProbeError) else ProbeError("output_storage")
    finally:
        close_allowed = True
        if not published:
            disposition = wintypes.BOOL(True)
            if not api.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition),
                                                 ctypes.sizeof(disposition)):
                error = ProbeError("output_cleanup_failed")
                close_allowed = False
        if not close_allowed or not api.CloseHandle(handle):
            error = ProbeError("output_cleanup_failed")
            _pending_output = api, handle
    if error is not None:
        raise error


def _physical_capture_probe(playback, output, seconds=10.0, *, data_root,
                            worker_factory=None, player_factory=None, timeout_ms=None,
                            cancelled=None):
    """Record only after explicit invocation with a selected nonempty speech WAV.

    This preserves the current default-endpoint Qt/DMO prototype. Successful
    recording is device-operation evidence; acoustic speech/AEC, intelligibility,
    interruption, mute and device switching still require human acceptance.
    """
    global _pending_worker
    report = _report()
    try:
        root, target, pcm, rate, channels, plan = _inputs(playback, output, seconds, data_root)
        timeout_ms = round((seconds + 6) * 1000) if timeout_ms is None else timeout_ms
        if type(timeout_ms) is not int or not 100 <= timeout_ms <= 120000:
            raise ProbeError("invalid_timeout")
    except (ProbeError, OSError, TypeError, ValueError) as error:
        report["reason"] = error.code if isinstance(error, ProbeError) else "invalid_probe"
        return report
    report.update(prepared=True, reason="not_started", plan=plan)
    if cancelled is not None and cancelled.is_set():
        report["reason"] = "capture_cancelled"
        return report
    from PySide6.QtCore import QCoreApplication, QTimer
    if player_factory is None:
        from .qt_playback import PcmPlayer
        player_factory = PcmPlayer
    worker_factory = worker_factory or CaptureWorker
    app = QCoreApplication.instance() or QCoreApplication(["amika-physical-capture-probe"])
    timer, watchdog = QTimer(), QTimer()
    timer.setInterval(20)
    watchdog.setSingleShot(True)
    worker = player = None
    failure = None
    original_sigint = None

    def stop(code):
        nonlocal failure
        failure = failure or code
        if worker is not None:
            worker.cancel()
        app.quit()

    def finished(result):
        # Ring-buffer consumption alone is never physical playback acceptance.
        if failure is None and (worker is None or not worker.poll()):
            stop("playback_failed")

    def poll():
        if cancelled is not None and cancelled.is_set():
            stop("capture_cancelled")
        elif worker is not None and worker.poll():
            app.quit()

    timer.timeout.connect(poll)
    watchdog.timeout.connect(lambda: stop("capture_timeout"))
    try:
        player = player_factory()
        player.finished.connect(finished)
        playback_size = plan["playback_frames"] * channels * 2
        far_end = (pcm * math.ceil(playback_size / len(pcm)))[:playback_size]
        player.play(far_end, rate, channels)
        report["playback_started"] = True
        if failure is None:
            worker = worker_factory(seconds)
            report["capture_attempted"] = True
            report["owned_worker_stopped"] = False
            if threading.current_thread() is threading.main_thread():
                original_sigint = signal.signal(signal.SIGINT, lambda *_: stop("capture_cancelled"))
            timer.start()
            watchdog.start(timeout_ms)
            if not worker.poll():
                app.exec()
    except (Exception, KeyboardInterrupt) as error:
        failure = "capture_cancelled" if isinstance(error, KeyboardInterrupt) else "probe_failed"
    finally:
        timer.stop()
        watchdog.stop()
        if original_sigint is not None:
            signal.signal(signal.SIGINT, original_sigint)
        if worker is not None:
            try:
                report["owned_worker_stopped"] = bool(worker.close(timeout=3.0) and worker.stopped)
            except Exception:
                report["owned_worker_stopped"] = False
            if not report["owned_worker_stopped"]:
                failure = "capture_cleanup_failed"
                _pending_worker = worker
        if player is not None:
            try:
                player.cancel("probe_complete")
                if getattr(player, "sink", None) is not None or getattr(player, "buffer", None) is not None:
                    failure = "playback_cleanup_failed"
            except Exception:
                failure = "playback_cleanup_failed"
    if failure is not None:
        report["reason"] = failure
        return report
    if cancelled is not None and cancelled.is_set():
        report["reason"] = "capture_cancelled"
        return report
    result = worker.result if worker is not None else None
    if result is None or type(result) is not tuple or len(result) != 2 or result[0] is not True:
        report["reason"] = (result[1] if type(result) is tuple and len(result) == 2
                            and type(result[1]) is str and result[1] in FAILURE_CODES
                            else "capture_failed")
        return report
    recorded = result[1]
    if type(recorded) is not bytes or not recorded or len(recorded) % 2 or len(recorded) > round(seconds * SAMPLE_RATE) * 2:
        report["reason"] = "capture_invalid_pcm"
        return report
    report["capture_started"] = True
    try:
        with _output_parent(root, target):
            _publish_wav(target, recorded)
    except Exception as error:
        report["reason"] = error.code if isinstance(error, ProbeError) else "output_storage"
        return report
    report.update(reason="recorded", output_saved=True,
                  recording={"frames": len(recorded) // 2, "seconds": len(recorded) / (SAMPLE_RATE * 2)})
    return report


def physical_capture_probe(playback, output, seconds=10.0, *, data_root,
                           worker_factory=None, player_factory=None, timeout_ms=None,
                           cancelled=None):
    """Run one explicit capture; retain failed cleanup before admitting another."""
    if not _probe_lock.acquire(blocking=False):
        report = _report()
        report.update(reason="capture_busy", owned_worker_stopped=False)
        return report
    try:
        if _pending_worker is not None or _pending_output is not None:
            report = _report()
            report.update(reason="capture_cleanup_failed", owned_worker_stopped=False)
            return report
        return _physical_capture_probe(
            playback, output, seconds, data_root=data_root, worker_factory=worker_factory,
            player_factory=player_factory, timeout_ms=timeout_ms, cancelled=cancelled)
    finally:
        _probe_lock.release()


def retry_capture_cleanup(timeout=3.0):
    """Explicitly retry the retained worker; never open a replacement microphone."""
    global _pending_worker, _pending_output
    if (type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout < 0
            or not _probe_lock.acquire(blocking=False)):
        return False
    try:
        if _pending_worker is not None:
            try:
                stopped = _pending_worker.close(timeout=timeout) and _pending_worker.stopped
            except Exception:
                stopped = False
            if not stopped:
                return False
            _pending_worker = None
        if _pending_output is not None:
            api, handle = _pending_output
            try:
                disposition = wintypes.BOOL(True)
                if (not api.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition),
                                                       ctypes.sizeof(disposition))
                        or not api.CloseHandle(handle)):
                    return False
            except Exception:
                return False
            _pending_output = None
        return True
    finally:
        _probe_lock.release()
