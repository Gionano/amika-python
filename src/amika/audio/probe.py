"""Bounded, silent WASAPI feasibility check; never opens a microphone."""

from PySide6.QtCore import QCoreApplication, QTimer


def silent_playback_probe(*, player_factory=None, timeout_ms=5000):
    """Exercise stream-clock drain and cleanup, without claiming acoustic acceptance."""
    if type(timeout_ms) is not int or not 100 <= timeout_ms <= 10000:
        raise ValueError("Probe timeout must be between 100 and 10000 ms")
    if player_factory is None:
        from .wasapi_player import WasapiPcmPlayer
        player_factory = WasapiPcmPlayer

    app = QCoreApplication.instance() or QCoreApplication(["amika-silent-playback-probe"])
    report = {
        "backend": "wasapi",
        "capture_started": False,
        "physical_aec_passed": False,
        "migration_complete": False,
        "silent_playback": {"played": False, "reason": "not_started", "final_pause_ms": 200},
        "owned_worker_stopped": False,
    }
    player = player_factory()
    completed = False
    timer = QTimer()
    timer.setSingleShot(True)

    def finished(result):
        nonlocal completed
        if completed:
            return
        completed = True
        report["silent_playback"].update(played=result.played, reason=result.reason)
        app.quit()

    def timeout():
        player.cancel("output_timeout")
        if not completed:
            report["silent_playback"]["reason"] = "output_timeout"
        app.quit()

    player.finished.connect(finished)
    timer.timeout.connect(timeout)
    try:
        # 100 ms PCM silence followed by an actual 200 ms PCM pause.
        player.play(bytes(3200), 16000, pause_after_ms=200)
        if not completed:
            timer.start(timeout_ms)
            app.exec()
    except Exception:
        report["silent_playback"].update(played=False, reason="probe_failed")
    finally:
        timer.stop()
        try:
            report["owned_worker_stopped"] = player.close(timeout=2.0)
        except Exception:
            report["owned_worker_stopped"] = False
        report["silent_playback"]["device_evidence"] = dict(player.last_evidence or {})
        if not report["owned_worker_stopped"]:
            report["silent_playback"].update(played=False, reason="worker_cleanup_failed")
    return report
