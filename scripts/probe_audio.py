"""Non-capturing audio diagnostic; recording/playback require explicit options."""

import argparse
import json
import multiprocessing
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def main(argv=None) -> int:
    from amika.audio.dmo import probe_dmo

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="Emit a structured capability report")
    parser.add_argument(
        "--wasapi-silent-playback", action="store_true",
        help="Play 300 ms of silence through a native stream clock; no microphone capture",
    )
    parser.add_argument(
        "--silent-playback",
        action="store_true",
        help="Explicitly test a silent output stream and its final 200 ms pause; no microphone capture",
    )
    parser.add_argument(
        "--capture-seconds",
        type=float,
        help="Explicitly open the default microphone for 1..30 seconds",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="WAV recording destination inside this repository (required for capture)",
    )
    parser.add_argument(
        "--playback",
        type=Path,
        help="Explicit nonempty PCM16 speech WAV far-end fixture; required for capture/preparation",
    )
    parser.add_argument("--data-dir", type=Path, help="Explicit isolated .local storage for capture checks")
    parser.add_argument("--prepare-capture", action="store_true", help="Validate capture inputs without opening devices")
    args = parser.parse_args(argv)
    if args.wasapi_silent_playback:
        if (args.silent_playback or args.capture_seconds is not None or args.output or args.playback
                or args.data_dir or args.prepare_capture):
            parser.error("Choose only --wasapi-silent-playback for the native silent probe")
        from amika.audio.probe import silent_playback_probe
        report = silent_playback_probe()
        print(json.dumps(report, indent=2))
        return 0 if report["silent_playback"]["played"] else 2
    if args.silent_playback and args.capture_seconds is not None:
        parser.error("Choose --silent-playback or --capture-seconds")
    if args.capture_seconds is not None and not 1 <= args.capture_seconds <= 30:
        parser.error("--capture-seconds must be between 1 and 30")
    if args.capture_seconds is not None and args.output is None:
        parser.error("--output is required when explicitly recording microphone audio")
    if args.capture_seconds is None and (args.output or args.playback or args.data_dir or args.prepare_capture):
        parser.error("Capture options require --capture-seconds")
    if args.capture_seconds is not None:
        if args.playback is None or args.data_dir is None:
            parser.error("Capture requires explicitly selected --playback and --data-dir; no fallback tone")
        from amika.audio.capture_probe import physical_capture_probe, prepare_capture_probe
        probe = prepare_capture_probe if args.prepare_capture else physical_capture_probe
        report = probe(args.playback, args.output, args.capture_seconds, data_root=args.data_dir)
        print(json.dumps(report, indent=2))
        return 0 if report["prepared" if args.prepare_capture else "output_saved"] else 2
    try:
        from PySide6.QtCore import QCoreApplication, QTimer
        from amika.audio.qt_playback import PcmPlayer, probe_qt_audio
    except ImportError:
        print(json.dumps({"qt": {"available": False}, "dmo": probe_dmo(), "gate_passed": False}))
        return 2
    app = QCoreApplication.instance() or QCoreApplication(["amika-audio-probe"])
    report = {"qt": probe_qt_audio(), "dmo": probe_dmo(), "gate_passed": False}
    if args.silent_playback:
        player = PcmPlayer()

        def played(result):
            report["silent_playback"] = {
                "qt_buffer_consumed": player.qt_buffer_consumed,
                "played": result.played,
                "reason": result.reason,
                "final_pause_ms": 200,
                "capture_started": False,
            }
            app.quit()

        player.finished.connect(played)
        player.play(bytes(3200), 16000, pause_after_ms=200)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(lambda: player.cancel("output_timeout"))
        timeout.start(5000)
        if "silent_playback" not in report:
            app.exec()
        timeout.stop()
        print(json.dumps(report, indent=2))
        return 0 if report.get("silent_playback", {}).get("qt_buffer_consumed") else 2
    print(json.dumps(report, indent=2))
    return 0 if report["dmo"]["available"] else 2


if __name__ == "__main__":
    multiprocessing.freeze_support()
    raise SystemExit(main())
