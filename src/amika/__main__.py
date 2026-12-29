"""Native migration launcher and value-free runtime diagnostics."""

import argparse
import importlib.metadata
import json
import math
import os
from pathlib import Path
import platform
import struct
import sys


# Failed CLI owners stay reachable until process exit; an unconfirmed close
# must never drop the only references to child processes and their channels.
_renderer_save_owners = []


def _frame_probe_budget(seed, timeout, parser):
    """Reject unbounded diagnostic inputs before starting native ownership."""
    if not 0 <= seed <= 0xFFFFFFFF:
        parser.error("Frame seed must be between 0 and 4294967295.")
    if not math.isfinite(timeout) or not 5 <= timeout <= 300:
        parser.error("Frame timeout must be between 5 and 300 seconds.")


def _frame_probe_request(args, parser):
    """Admit one explicit Witch frame diagnostic without normal startup."""
    controls = (args.frame_output, args.frame_seed, args.frame_timeout)
    if not args.avatar_frame_probe:
        if any(value is not None for value in controls):
            parser.error("Frame options require --avatar-frame-probe.")
        return
    if (args.renderer != "native-core"
            or not all((args.avatar, args.core_dll, args.core_sha256, args.shader_dir,
                        args.bank_dir, args.data_dir, args.frame_output))):
        parser.error("The frame check requires --avatar, --renderer native-core, --core-dll, "
                     "--core-sha256, --shader-dir, --bank-dir, --data-dir and --frame-output.")
    conflicts = (args.doctor, args.audio_doctor, args.display_doctor, args.cubism_audit,
        args.native_core_render_probe, args.animate, args.avatar_production_probe,
        args.audio_playback_probe, args.recover_settings, args.recover_avatar_cache,
        args.parent_crash_fixture, args.avatar_lifecycle_probe, args.avatar_display_probe,
        args.prepare_audio_capture, args.audio_capture_probe, args.save_renderer)
    extra_controls = (args.switch_model, args.production_timeout, args.monitor_index,
        args.observe_display_seconds, args.playback, args.capture_seconds, args.output,
        args.report, args.smoke_test, args.screenshot)
    if any(conflicts) or any(value is not None for value in extra_controls):
        parser.error("The frame check owns its output and native lifecycle; choose one diagnostic route.")
    if (args.avatar_profile not in (None, "witch") or args.body_mode not in (None, "full")
            or args.show_wings is False):
        parser.error("The frame check requires the Witch profile, full body and visible wings.")
    args.avatar_profile = "witch"
    args.body_mode = "full"
    args.show_wings = True
    args.frame_seed = 721 if args.frame_seed is None else args.frame_seed
    args.frame_timeout = 90.0 if args.frame_timeout is None else args.frame_timeout
    _frame_probe_budget(args.frame_seed, args.frame_timeout, parser)
    from amika.avatar.character_policy import require_witch_avatar
    try:
        require_witch_avatar(args.avatar)
    except ValueError:
        parser.error("Choose the Witch character: Witch.model3.json or 魔女.model3.json.")
    for path in (args.avatar, args.data_dir, args.frame_output):
        if ".." in path.parts or "\0" in str(path):
            parser.error("Choose explicit frame diagnostic paths without parent traversal.")


def doctor():
    packages = {}
    for package in ("PySide6", "live2d-py", "PyOpenGL", "httpx", "pyinstaller"):
        try:
            packages[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            packages[package] = None
    return {"platform": platform.system(), "python": platform.python_version(),
            "bits": struct.calcsize("P") * 8, "frozen": bool(getattr(sys, "frozen", False)),
            "packages": packages, "migration_complete": False}


def _renderer_request(args, parser):
    """Admit explicit CLI choices without accessing model, SDK or user files."""
    controls = (args.bank_dir, args.avatar_profile, args.body_mode, args.show_wings)
    artifacts = (args.core_dll, args.core_sha256, args.shader_dir)
    if args.native_core_render_probe:
        if args.renderer is not None or args.save_renderer or any(v is not None for v in controls):
            parser.error("Production renderer options cannot be combined with the Core rendering check.")
        return None
    if any(v is not None for v in (*artifacts, *controls)) and args.renderer != "native-core":
        parser.error("Core artifact and avatar control options require --renderer native-core.")
    if args.save_renderer and (args.renderer is None or args.data_dir is None):
        parser.error("--save-renderer requires an explicit --renderer and --data-dir.")
    if args.renderer is None:
        return None
    if args.renderer in ("legacy", "software"):
        from amika.avatar.renderer_selection import compatibility_selection
        return compatibility_selection(args.renderer)
    if not all(artifacts):
        parser.error("The native renderer requires --core-dll, --core-sha256 and --shader-dir.")
    from amika.avatar.renderer_selection import renderer_selection
    try:
        return renderer_selection({"backend": "native-core",
            "core_dll": str(args.core_dll.absolute()), "core_sha256": args.core_sha256,
            "shader_dir": str(args.shader_dir.absolute()),
            "bank_directory": None if args.bank_dir is None else str(args.bank_dir.absolute()),
            "bank": None, "framing": {"profile": args.avatar_profile or "witch",
                "body_mode": args.body_mode or "full",
                "show_wings": True if args.show_wings is None else args.show_wings}})
    except (ValueError, TypeError):
        parser.error("Invalid explicit renderer paths, reviewed Core SHA256 or avatar controls.")


def _save_renderer_choice(root, selection, *, model_path=None, task_factory=None):
    """Complete a requested durable save before the interactive Qt event loop."""
    from amika.avatar.file_worker import AvatarFileTask, CODES
    from amika.avatar.renderer_selection import renderer_selection
    factory = AvatarFileTask if task_factory is None else task_factory
    task = None
    try:
        args = (root, selection) if model_path is None else (root, selection, model_path)
        task = factory("renderer_save", args, timeout=60.0)
        task.wait(62.0)
        stopped = task.close(timeout=3.0) and task.stopped
        result = task.result
        if not stopped:
            _renderer_save_owners.append(task)
            return None, "cleanup_failed"
        if result is None or result.valid is not True:
            code = getattr(result, "code", "worker_failed")
            return None, code if type(code) is str and code in CODES else "worker_failed"
        if result.code != "ok":
            return None, "worker_protocol"
        return renderer_selection(result.value), None
    except (ValueError, TypeError, RuntimeError, OSError, AttributeError):
        if task is not None:
            try:
                stopped = task.close(timeout=3.0) and task.stopped
            except Exception:
                stopped = False
            if not stopped:
                _renderer_save_owners.append(task)
                return None, "cleanup_failed"
        return None, "worker_failed"


def _launcher_paths(data_dir, *, prototype):
    from amika.core.paths import AppPaths

    frozen = getattr(sys, 'frozen', False)
    if frozen and sys.platform == 'win32':
        from amika.desktop.uninstall_data import hold_launcher_marker
        hold_launcher_marker(prototype=prototype)
    if data_dir:
        return AppPaths(data_dir)
    if frozen:
        return AppPaths.for_current_user(prototype=prototype)
    return AppPaths(Path(__file__).resolve().parents[2] / '.local/data')


def _review_installer_components(app, paths, handoff, *, smoke_ms=None, installer_only=False,
                                 screenshot=None):
    if handoff is None:
        return None
    from amika.ui.engine_settings_window import EngineSettingsWindow

    # The launcher must stay alive between the component dialog and setup/chat.
    previous = app.quitOnLastWindowClosed()
    app.setQuitOnLastWindowClosed(False)
    try:
        options = {}
        if installer_only:
            from PySide6.QtCore import QLocale
            options = {'installer_only': True,
                       'language': 'id' if QLocale.system().name().startswith('id') else 'en'}
        dialog = EngineSettingsWindow(paths, handoff=handoff, **options)
        if smoke_ms is not None:
            from PySide6.QtCore import QTimer
            def finish_review():
                if screenshot is not None:
                    dialog.screenshot_saved = dialog.grab().save(str(screenshot))
                dialog.reject()

            dialog.setEnabled(False)
            QTimer.singleShot(smoke_ms, dialog, finish_review)
        dialog.exec()
        return dialog
    finally:
        app.setQuitOnLastWindowClosed(previous)


def _component_setup_only(app, paths, handoff, args, emit):
    """Never start the main application or translate a dismissed review into success."""
    from amika.setup.installer_handoff import ComponentExit

    dialog = None
    code = ComponentExit.INVALID_HANDOFF
    clean = True
    results = {}
    try:
        if handoff is not None:
            dialog = _review_installer_components(
                app, paths, handoff, smoke_ms=args.smoke_test, installer_only=True,
                screenshot=args.screenshot)
            results = dialog.component_results()
            code = dialog.exit_code()
    except (ValueError, RuntimeError, OSError):
        code = ComponentExit.FAILED
    finally:
        if dialog is not None:
            from amika.ui.probe_cleanup import dispose_probe_roots
            clean = dispose_probe_roots([dialog], cleanup_confirmed=dialog.shutdown(timeout=5.0),
                                        application=app)
            if not clean or (args.screenshot and not getattr(dialog, 'screenshot_saved', False)):
                code = ComponentExit.FAILED
    if args.smoke_test:
        if not emit({'component_setup_shown': dialog is not None, 'setup_shown': False,
                     'outcome': code.name.lower(), 'components': results,
                     'cleanup_confirmed': clean, 'migration_complete': False}):
            return int(ComponentExit.FAILED)
    return int(code)


def main(argv=None, *, prototype=True):
    argv = tuple(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Amika native migration prototype")
    components = parser.add_mutually_exclusive_group()
    components.add_argument('--install-components', action='store_true',
                            help='Review pending optional components before starting Amika')
    components.add_argument('--component-setup-only', action='store_true',
                            help='Review the installer selection, report the result and exit')
    components.add_argument('--after-component-setup', action='store_true', help=argparse.SUPPRESS)
    components.add_argument('--after-update', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument("--doctor", action="store_true", help="Print runtime information without user data")
    parser.add_argument("--setup-doctor", action="store_true", help="Offline read-only check of engine catalog, hardware, and installed receipts in --data-dir")
    parser.add_argument("--verify-hashes", action="store_true", help="Rehash installed engine receipt files during --setup-doctor")
    parser.add_argument("--chat-probe", action="store_true", help="Test native typed chat with HTTP fixtures in new isolated .local storage; no real provider or audio")
    parser.add_argument("--voice-probe", action="store_true", help="Test native staged voice with provider/PCM device fixtures in new isolated .local storage; no physical audio")
    parser.add_argument("--automation-probe", action="store_true", help="Test native reflection/readiness with provider/device fixtures in new isolated .local storage; no physical audio")
    parser.add_argument("--input-probe", action="store_true", help="Test native PTT/STT with provider/capture fixtures in new isolated .local storage; no physical microphone")
    parser.add_argument("--hearing-probe", action="store_true", help="Test native VAD/listening with capture/provider fixtures in new isolated .local storage; no physical microphone")
    parser.add_argument("--vision-probe", action="store_true", help="Test native vision monitor with capture/provider fixtures in new isolated .local storage; no physical screen or camera")
    parser.add_argument("--chat-vision-probe", action="store_true", help="Test fresh native chat vision with capture/provider fixtures in new isolated .local storage")
    parser.add_argument("--vision-commentary-probe", action="store_true", help="Test private visual reflection and native commentary with isolated capture/provider/playback fixtures")
    parser.add_argument("--memory-probe", action="store_true", help="Test native evidence-backed memory with isolated writer/embedding/playback fixtures")
    parser.add_argument("--pap-probe", action="store_true", help="Test native photo planning and jobs with isolated image/provider fixtures")
    parser.add_argument("--settings-probe", action="store_true", help="Test persisted native setup/settings with isolated provider and renderer fixtures")
    parser.add_argument("--engine-probe", action="store_true", help="Test native engine review and verified installation with isolated download/hardware fixtures")
    parser.add_argument("--chat", action="store_true", help="Open native chat and asynchronously load settings from an explicit --data-dir")
    parser.add_argument("--scene-trial", choices=("widgets", "qt-quick"),
                        help="Open a disposable Witch chat trial; use --report to benchmark it")
    parser.add_argument("--audio-doctor", action="store_true", help="Check native audio APIs without microphone capture")
    parser.add_argument("--display-doctor", action="store_true", help="Read anonymous native monitor geometry and DPI without capturing pixels")
    parser.add_argument("--cubism-audit", action="store_true", help="Inspect public Cubism capability blockers without loading a model")
    parser.add_argument("--native-core-render-probe", action="store_true", help="Explicit official Core Qt/OpenGL rendering check with external reviewed SDK files")
    parser.add_argument("--animate", action="store_true", help="Evaluate selected assets and scripted authored controllers during --native-core-render-probe")
    parser.add_argument("--core-dll", type=Path, help="Explicit official Windows x64 Core DLL for the native renderer or rendering check")
    parser.add_argument("--core-sha256", help="Reviewed SHA256 of the selected official Core DLL")
    parser.add_argument("--shader-dir", type=Path, help="Explicit repository-local official Standard shader directory")
    parser.add_argument("--renderer", choices=("native-core", "legacy", "software"),
                        help="Choose the avatar renderer explicitly. Use software to draw on the CPU.")
    parser.add_argument("--bank-dir", type=Path, help="Explicit native animation bank folder; no automatic bank discovery")
    parser.add_argument("--avatar-profile", choices=("witch",), help="Witch native model framing profile")
    parser.add_argument("--body-mode", choices=("full", "half"), help="Explicit native body framing mode")
    parser.add_argument("--show-wings", action=argparse.BooleanOptionalAction, default=None, help="Native wing control when supported by the selected model's expression catalogue")
    parser.add_argument("--save-renderer", action="store_true", help="Explicitly admit and persist the selected renderer in --data-dir before launching")
    parser.add_argument("--avatar-production-probe", action="store_true", help="Verify the normal native avatar route with fixture playback, switching, recovery and owned shutdown; no physical audio")
    parser.add_argument("--avatar-frame-probe", action="store_true", help="Save deterministic native Witch keyframes with explicit isolated inputs; no physical audio")
    parser.add_argument("--frame-output", type=Path, help="New repository-local directory for the frame report and PNG keyframes")
    parser.add_argument("--frame-seed", type=int, help="Deterministic unsigned 32-bit frame seed; default 721")
    parser.add_argument("--frame-timeout", type=float, help="Bound --avatar-frame-probe in seconds; default 90")
    parser.add_argument("--switch-model", "--switch-avatar", type=Path, action="append", help="Additional explicitly selected model for --avatar-production-probe; repeat for successive switches")
    parser.add_argument("--production-timeout", type=float, help="Bound --avatar-production-probe in seconds")
    parser.add_argument("--audio-playback-probe", action="store_true", help="Play 300 ms of silence through WASAPI and verify stream-clock drain; no microphone")
    parser.add_argument("--recover-settings", action="store_true", help="Explicitly recover a verified abandoned settings transaction")
    parser.add_argument("--recover-avatar-cache", action="store_true", help="Recover authenticated snapshots of dead owners in explicitly selected storage")
    parser.add_argument("--parent-crash-fixture", choices=("bootstrap", "partial", "renderer"), help=argparse.SUPPRESS)
    parser.add_argument("--avatar-lifecycle-probe", action="store_true", help="Explicit controlled Qt context teardown and simulated power notifications; no OS suspend or GPU reset")
    parser.add_argument("--avatar-display-probe", action="store_true", help="Test the selected avatar's framebuffer and owned-background GDI capture exclusion")
    parser.add_argument("--monitor-index", type=int, action="append", help="Anonymous monitor index from --display-doctor; repeat for up to eight monitors")
    parser.add_argument("--observe-display-seconds", type=float, help="Passively observe native screen/power changes after display checks; never initiate system changes")
    parser.add_argument("--prepare-audio-capture", action="store_true", help="Validate an explicitly selected WAV and output plan without playback or microphone access")
    parser.add_argument("--audio-capture-probe", action="store_true", help="Explicitly record default-microphone DMO audio while playing a selected speech WAV")
    parser.add_argument("--playback", type=Path, help="Explicit PCM16 WAV fixture for capture diagnostics")
    parser.add_argument("--capture-seconds", type=float, help="Explicit capture duration, 1..30 seconds")
    parser.add_argument("--output", type=Path, help="New WAV destination inside explicitly selected repository .local data storage")
    parser.add_argument("--report", type=Path, help="Save a diagnostic or smoke result to an explicit JSON path")
    parser.add_argument("--data-dir", type=Path, help="Use explicitly selected isolated application storage")
    parser.add_argument("--avatar", type=Path, help="Explicitly probe a local model3.json without importing it")
    parser.add_argument("--smoke-test", type=int, metavar="MS", help="Close the prototype after a bounded GUI check")
    parser.add_argument("--screenshot", type=Path, help="Save the prototype window during the smoke check")
    parser.add_argument("--remove-windows-startup", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--remove-prototype-data", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--remove-user-data", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.install_components or args.component_setup_only or args.after_component_setup or args.after_update:
        defaults = vars(parser.parse_args([]))
        allowed = {'install_components', 'component_setup_only', 'after_component_setup', 'after_update',
                   'data_dir', 'smoke_test', 'report', 'screenshot'}
        if any(value != defaults[key] for key, value in vars(args).items() if key not in allowed):
            parser.error('Use component launcher options separately from other modes.')
        if args.component_setup_only and args.smoke_test is not None and not args.data_dir:
            parser.error('Component smoke tests require an isolated --data-dir.')
    if args.scene_trial:
        defaults = vars(parser.parse_args([]))
        allowed = {"scene_trial", "avatar", "data_dir", "report"}
        if (not args.avatar or not args.data_dir or getattr(sys, "frozen", False)
                or any(value != defaults[name] for name, value in vars(args).items()
                       if name not in allowed)):
            parser.error("The source trial requires --avatar and --data-dir, with optional --report.")
        if os.name != "nt" or struct.calcsize("P") != 8 or sys.getwindowsversion().build < 19041:
            parser.error("The scene trial requires Windows 10 build 19041+ or Windows 11 x64.")
        # The source trial and its Qt Quick dependencies stay out of the frozen bundle.
        scene_trial = importlib.import_module('amika.ui.scene_trial')
        try:
            model, data, report = scene_trial.prepare_scene_trial(args.avatar, args.data_dir, args.report)
        except (OSError, ValueError):
            parser.error("Select a Witch model and new repository .local data and report paths.")
        result = scene_trial.run_scene_trial(args.scene_trial, model, data, benchmark=report is not None)
        if report:
            try:
                scene_trial.save_trial_report(report, result)
            except (OSError, ValueError):
                parser.error("The trial report could not be written.")
            print(json.dumps(result, allow_nan=False), flush=True)
        return 0 if result["valid"] else 1
    if args.remove_prototype_data or args.remove_user_data:
        expected_flag = "--remove-prototype-data" if args.remove_prototype_data else "--remove-user-data"
        if (argv != (expected_flag,) or sys.platform != "win32"
                or not getattr(sys, "frozen", False)):
            parser.error("Data removal requires the packaged Windows launcher and no other options.")
        from amika.desktop.uninstall_data import remove_current_user_data
        try:
            if args.remove_prototype_data:
                remove_current_user_data()
            else:
                remove_current_user_data(prototype=False)
        except (OSError, RecursionError):
            return 1
        return 0
    if args.remove_windows_startup:
        from amika.desktop.windows_startup import StartupConflict, frozen_windows_startup
        startup = frozen_windows_startup()
        if argv != ('--remove-windows-startup',) or startup is None:
            parser.error("Startup cleanup requires the packaged Windows launcher and no other options.")
        try:
            return int(startup.set_registered(False))
        except StartupConflict:
            return 0
        except OSError:
            return 1
    if args.chat_probe or args.voice_probe or args.automation_probe or args.input_probe or args.hearing_probe or args.vision_probe or args.chat_vision_probe or args.vision_commentary_probe or args.memory_probe or args.pap_probe or args.settings_probe or args.engine_probe:
        probe = ('engine_probe' if args.engine_probe else 'settings_probe' if args.settings_probe else 'pap_probe' if args.pap_probe else 'memory_probe' if args.memory_probe else 'vision_commentary_probe' if args.vision_commentary_probe else 'chat_vision_probe' if args.chat_vision_probe else 'vision_probe' if args.vision_probe else 'hearing_probe' if args.hearing_probe else 'input_probe' if args.input_probe else 'automation_probe' if args.automation_probe
            else 'voice_probe' if args.voice_probe else 'chat_probe')
        defaults = vars(parser.parse_args([]))
        if (not args.data_dir or not args.report or any(value != defaults[name]
                for name, value in vars(args).items() if name not in {probe, 'data_dir', 'report'})):
            parser.error(f"The fixture requires only --{probe.replace('_', '-')}, --data-dir and --report.")
        if args.engine_probe:
            from amika.setup.engine_probe import run_engine_probe as run_probe
        elif args.settings_probe:
            from amika.settings.probe import run_settings_probe as run_probe
        elif args.pap_probe:
            from amika.pap.probe import run_pap_probe as run_probe
        elif args.memory_probe:
            from amika.memory.probe import run_memory_probe as run_probe
        elif args.vision_commentary_probe:
            from amika.vision.commentary_probe import run_vision_commentary_probe as run_probe
        elif args.chat_vision_probe:
            from amika.vision.chat_probe import run_chat_vision_probe as run_probe
        elif args.vision_probe:
            from amika.vision.probe import run_vision_probe as run_probe
        elif args.hearing_probe:
            from amika.conversation.hearing_probe import run_hearing_probe as run_probe
        elif args.input_probe:
            from amika.conversation.input_probe import run_input_probe as run_probe
        elif args.automation_probe:
            from amika.conversation.automation_probe import run_automation_probe as run_probe
        elif args.voice_probe:
            from amika.conversation.voice_probe import run_voice_probe as run_probe
        else:
            from amika.conversation.probe import run_chat_probe as run_probe
        try:
            result = run_probe(args.data_dir, args.report)
        except (ValueError, RuntimeError, OSError):
            parser.error("Choose new repository .local fixture data and report paths.")
        print(json.dumps(result, allow_nan=False), flush=True)
        return 0 if result['valid'] else 1
    if args.chat:
        defaults = vars(parser.parse_args([]))
        allowed = {'chat', 'data_dir', 'smoke_test', 'screenshot', 'report'}
        if not args.data_dir or any(value != defaults[name]
                for name, value in vars(args).items() if name not in allowed):
            parser.error("Native chat requires an explicit --data-dir and only optional smoke/report controls.")
    if args.verify_hashes and not args.setup_doctor:
        parser.error("--verify-hashes requires --setup-doctor.")
    if args.setup_doctor:
        defaults = vars(parser.parse_args([]))
        allowed = {"setup_doctor", "data_dir", "verify_hashes", "report"}
        if not args.data_dir or any(value != defaults[name]
                for name, value in vars(args).items() if name not in allowed):
            parser.error("Setup diagnostics require --setup-doctor with --data-dir and only optional --verify-hashes/--report.")
        from amika.setup.doctor import run_setup_doctor
        report = run_setup_doctor(args.data_dir, verify_hashes=args.verify_hashes)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, allow_nan=False), flush=True)
        return 0 if report["ok"] else 1
    _frame_probe_request(args, parser)
    selection = _renderer_request(args, parser)
    if args.avatar_frame_probe:
        from amika.avatar.frame_probe import run_frame_probe
        try:
            result = run_frame_probe(args.avatar.absolute(), selection,
                data_dir=args.data_dir.absolute(), output=args.frame_output.absolute(),
                seed=args.frame_seed, timeout=args.frame_timeout)
        except (ValueError, RuntimeError, OSError):
            parser.error("Invalid frame diagnostic selections, paths or budget.")
        print(json.dumps(result, allow_nan=False), flush=True)
        return 0 if result.get("valid") is True else 1
    if (args.switch_model is not None or args.production_timeout is not None) and not args.avatar_production_probe:
        parser.error("Switch/production timeout options require --avatar-production-probe.")
    diagnostics = (args.doctor, args.audio_doctor, args.display_doctor, args.cubism_audit,
        args.native_core_render_probe, args.audio_playback_probe, args.recover_settings,
        args.recover_avatar_cache, args.parent_crash_fixture, args.avatar_lifecycle_probe,
        args.avatar_display_probe, args.prepare_audio_capture, args.audio_capture_probe)
    if (selection is not None or args.save_renderer or args.avatar_production_probe) and any(diagnostics):
        parser.error("Production renderer selection requires the normal avatar route or --avatar-production-probe.")
    if args.avatar_production_probe:
        if not all((args.avatar, args.data_dir, args.report)) or args.renderer != "native-core":
            parser.error("The production check requires --renderer native-core, --avatar, --data-dir and --report.")
        if args.save_renderer or args.smoke_test is not None:
            parser.error("The production check owns its launch/cleanup budget; do not combine save or smoke options.")
    if args.animate and not args.native_core_render_probe:
        parser.error("--animate requires --native-core-render-probe.")
    if args.native_core_render_probe:
        if not all((args.avatar, args.core_dll, args.core_sha256, args.shader_dir, args.data_dir, args.report)):
            parser.error("Core rendering requires --avatar, --core-dll, --core-sha256, --shader-dir, --data-dir and --report.")
        from amika.avatar.native_gl_probe import _local, render_probe
        try:
            report_path = _local(str(args.report.absolute()), ".json")
            if report_path.exists():
                parser.error("Choose a new Core rendering report.")
            result = render_probe(args.avatar, args.core_dll.absolute(), args.core_sha256,
                args.shader_dir.absolute(), args.data_dir.absolute(),
                screenshot=None if args.screenshot is None else args.screenshot.absolute(),
                animate=args.animate)
            from amika.avatar.physics import _pin_cache
            with _pin_cache(report_path.parent, create=True):
                with report_path.open("x", encoding="utf-8") as output:
                    json.dump(result, output, indent=2)
        except (ValueError, OSError):
            parser.error("Invalid Core rendering paths or report storage.")
        print(json.dumps(result), flush=True)
        return 0 if result["valid"] else 1
    capture_requested = args.prepare_audio_capture or args.audio_capture_probe
    if args.prepare_audio_capture and args.audio_capture_probe:
        parser.error("Choose capture preparation or explicit recording.")
    if not capture_requested and (args.playback or args.output or args.capture_seconds is not None):
        parser.error("Capture fixture options require --prepare-audio-capture or --audio-capture-probe.")
    if not args.avatar_display_probe and (args.monitor_index is not None or args.observe_display_seconds is not None):
        parser.error("Monitor/observation options require --avatar-display-probe.")

    if (args.avatar_lifecycle_probe or args.avatar_display_probe or args.avatar_production_probe or args.display_doctor
            or args.cubism_audit or capture_requested) and args.report:
        from amika.avatar.crash_fixture import _repository
        report_path = Path(os.path.abspath(args.report))
        if (".." in args.report.parts or not report_path.is_relative_to(_repository() / ".local")
                or report_path.resolve() != report_path):
            parser.error("Diagnostic reports must remain inside the repository's .local directory.")
        if args.avatar_production_probe:
            try:
                if report_path.suffix.lower() != ".json" or report_path.exists() or report_path.is_symlink():
                    parser.error("Choose a new .json production report inside repository .local storage.")
            except OSError:
                parser.error("Production report storage could not be admitted.")
            args.report = report_path

    def emit(value):
        if args.report:
            try:
                if args.avatar_production_probe:
                    from amika.avatar.physics import _pin_cache
                    with _pin_cache(args.report.parent, create=True):
                        with args.report.open("x", encoding="utf-8") as output:
                            json.dump(value, output, indent=2, allow_nan=False)
                else:
                    args.report.parent.mkdir(parents=True, exist_ok=True)
                    args.report.write_text(json.dumps(value, indent=2), encoding="utf-8")
            except (OSError, ValueError, RuntimeError):
                print(json.dumps({"code": "REPORT_STORAGE"}), flush=True)
                return False
        print(json.dumps(value), flush=True)
        return True

    if args.doctor:
        return 0 if emit(doctor()) else 1
    if args.cubism_audit:
        from amika.avatar.capabilities import audit_cubism
        audit = audit_cubism()
        return 0 if emit(audit.to_report()) and audit.inspected else 1
    if args.display_doctor:
        from PySide6.QtWidgets import QApplication
        from amika.desktop.display import inventory_report, screen_inventory
        display_app = QApplication.instance() or QApplication(["amika-display-doctor"])
        try:
            report = inventory_report(screen_inventory(display_app), observed=True)
            report["qt_platform"] = display_app.platformName()
            report["native_windows_platform"] = display_app.platformName() == "windows"
            return 0 if emit(report) else 1
        finally:
            display_app.quit()
    if capture_requested:
        if not args.playback or not args.output or not args.data_dir:
            parser.error("Capture diagnostics require explicitly selected --playback, --output and --data-dir.")
        from amika.audio.capture_probe import prepare_capture_probe, physical_capture_probe
        probe = prepare_capture_probe if args.prepare_audio_capture else physical_capture_probe
        report = probe(args.playback, args.output,
                       10.0 if args.capture_seconds is None else args.capture_seconds,
                       data_root=args.data_dir)
        good = report["prepared"] if args.prepare_audio_capture else (
            report["output_saved"] and report["owned_worker_stopped"])
        return 0 if emit(report) and good else 1
    if args.avatar_lifecycle_probe:
        if not args.avatar or not args.data_dir:
            parser.error("Avatar lifecycle diagnostics require explicitly selected --avatar and --data-dir.")
        from amika.avatar.lifecycle_probe import avatar_lifecycle_probe
        report = avatar_lifecycle_probe(args.avatar, args.data_dir)
        written = emit(report)
        return 0 if (written and report["context_recovery_verified"]
                     and report["power_notification_recovery_verified"]) else 1
    if args.avatar_display_probe:
        if not args.avatar or not args.data_dir:
            parser.error("Avatar display diagnostics require explicitly selected --avatar and --data-dir.")
        from amika.avatar.desktop_probe import avatar_display_probe
        try:
            report = avatar_display_probe(args.avatar, args.data_dir,
                monitor_indices=args.monitor_index,
                observe_seconds=0 if args.observe_display_seconds is None else args.observe_display_seconds)
        except ValueError:
            parser.error("Invalid display diagnostic paths, monitor indices or duration.")
        return 0 if (emit(report) and report["gdi_exclusion_verified"]
                     and report["framebuffers_verified"]) else 1
    if args.recover_avatar_cache:
        from dataclasses import asdict
        from amika.avatar.file_worker import AvatarFileTask
        if not args.data_dir:
            parser.error("Avatar recovery requires an explicitly selected --data-dir.")
        # Lexical paths only here; filesystem admission and recovery stay in the
        # worker, and completion requires its socket/process handles to close.
        cache = Path(os.path.abspath(args.data_dir)) / "cache/avatar-prepared"
        task = AvatarFileTask("recover", (cache,), timeout=20.0)
        task.wait(22.0)
        cleaned = task.close(timeout=3.0) and task.stopped
        result = task.result
        if not cleaned or result is None or not result.valid:
            emit({"recovery": None, "owned_worker_stopped": cleaned,
                  "code": result.code if result else "worker_failed"})
            return 1
        report = {"recovery": asdict(result.value), "owned_worker_stopped": True}
        return 0 if emit(report) and result.value.failed == 0 else 1
    if args.parent_crash_fixture:
        if not args.data_dir or not args.report:
            parser.error("Crash fixtures require explicitly selected --data-dir and --report.")
        if args.parent_crash_fixture == "renderer" and not args.avatar:
            parser.error("The renderer crash fixture requires --avatar.")
        from amika.avatar.crash_fixture import run_parent_crash_fixture
        return run_parent_crash_fixture(args.parent_crash_fixture, args.data_dir, args.report, args.avatar)
    if args.audio_playback_probe:
        from amika.audio.probe import silent_playback_probe
        report = silent_playback_probe()
        written = emit(report)
        return (0 if report["silent_playback"]["played"] else 2) if written else 1
    if args.audio_doctor:
        from PySide6.QtCore import QCoreApplication
        from amika.audio.dmo import probe_dmo
        from amika.audio.qt_playback import probe_qt_audio
        audio_app = QCoreApplication([sys.argv[0]])
        report = {"qt": probe_qt_audio(), "dmo": probe_dmo(), "physical_aec_passed": False}
        written = emit(report)
        audio_app.quit()
        return (0 if report["dmo"]["available"] else 2) if written else 1
    if args.recover_settings:
        from amika.core.paths import AppPaths
        from amika.settings.service import SettingsService
        if not args.data_dir:
            parser.error("Settings recovery requires an explicitly selected --data-dir.")
        try:
            recovered = SettingsService(AppPaths(args.data_dir)).recover_transaction(explicit=True)
        except (ValueError, RuntimeError) as error:
            emit({"recovered": False, "code": getattr(error, "code", "STORAGE")})
            return 1
        return 0 if emit({"recovered": bool(recovered)}) else 1
    from amika.avatar.character_policy import require_witch_avatar
    try:
        for selected_avatar in ((args.avatar,) if args.avatar else ()) + tuple(args.switch_model or ()):
            require_witch_avatar(selected_avatar)
    except ValueError:
        parser.error("Choose the Witch character: Witch.model3.json or 魔女.model3.json.")
    if os.name != "nt":
        parser.error("This prototype targets Windows x64.")
    if struct.calcsize("P") != 8 or sys.getwindowsversion().build < 19041:
        parser.error("Windows 10 build 19041+ or Windows 11 x64 is required.")
    if args.smoke_test is not None and not 100 <= args.smoke_test <= 60000:
        parser.error("Smoke check duration must be between 100 and 60000 ms.")
    if args.screenshot and not args.smoke_test and not args.avatar_production_probe:
        parser.error("A screenshot requires --smoke-test.")
    if args.report and not args.smoke_test and not args.avatar_production_probe:
        parser.error("A report requires --doctor, --audio-doctor, --audio-playback-probe, or --smoke-test.")
    try:
        paths = _launcher_paths(args.data_dir, prototype=prototype)
    except (RuntimeError, OSError):
        emit({"gui_started": False, "code": "ownership_failed", "migration_complete": False})
        return 1
    if getattr(sys, 'frozen', False):
        from amika.desktop.diagnostics import desktop_diagnostics
        from amika.desktop.windowed import set_taskbar_identity, show_startup_error

        try:
            with desktop_diagnostics(paths):
                set_taskbar_identity(prototype=prototype)
                return _run_gui(paths, args, argv, prototype, parser, selection, emit)
        except Exception:
            if not args.smoke_test and not args.avatar_production_probe:
                show_startup_error()
            emit({'gui_started': False, 'code': 'GUI_FAILED', 'migration_complete': False})
            return 1
    return _run_gui(paths, args, argv, prototype, parser, selection, emit)


def _update_channel(argv, prototype):
    # Source launches, custom data roots, installer-only work and probes stay offline.
    if (sys.platform == 'win32' and getattr(sys, 'frozen', False)
            and argv in ((), ('--after-update',), ('--after-component-setup',))):
        return 'prototype' if prototype else 'stable'
    return None


def _run_gui(paths, args, argv, prototype, parser, selection, emit):
    channel = _update_channel(argv, prototype)
    helper = None
    if channel:
        # The supervisor alone must outlive the kill-on-close worker job below.
        from amika.updates.launcher import start_helper
        helper = start_helper(paths.root, channel)
    try:
        return _serve_gui(paths, args, argv, prototype, parser, selection, emit, channel, helper)
    finally:
        if helper and not helper.proc.stdin.closed:
            helper.finish(False)


def _serve_gui(paths, args, argv, prototype, parser, selection, emit, channel, helper):
    from PySide6.QtCore import QTimer
    from PySide6.QtGui import QIcon, QSurfaceFormat
    from PySide6.QtWidgets import QApplication, QMessageBox
    from amika.core.process_lifetime import ProcessLifetimeError, ensure_process_lifetime
    from amika.ui import ICON_DIR

    try:
        ensure_process_lifetime()
    except ProcessLifetimeError:
        emit({"gui_started": False, "code": "ownership_failed", "migration_complete": False})
        return 1

    surface = QSurfaceFormat()
    surface.setVersion(3, 3)
    surface.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    surface.setAlphaBufferSize(8)
    surface.setSamples(0)
    QSurfaceFormat.setDefaultFormat(surface)
    if args.save_renderer:
        selection, code = _save_renderer_choice(paths.root, selection,
            **({"model_path": Path(os.path.abspath(args.avatar))} if args.avatar else {}))
        if code is not None:
            emit({"gui_started": False, "code": code, "renderer_saved": False,
                  "migration_complete": False})
            return 1
    handoff = None
    if (channel or (not (args.chat or args.avatar or args.after_component_setup or args.after_update)
                    and (args.install_components or args.component_setup_only or not args.smoke_test))):
        from amika.setup.installer_handoff import read_installer_handoff
        handoff = read_installer_handoff(paths.root)
    app = QApplication([sys.argv[0]])
    if channel and handoff is not None:
        # Preserve interrupted selections for an explicit Local engines visit.
        app.deferred_components = (paths.root, handoff)
        handoff = None
    app.setApplicationName("Amika Python Prototype" if prototype else "Amika")
    app.setOrganizationName("Amika")
    app.setWindowIcon(QIcon(str(ICON_DIR / "icon.png")))
    if args.component_setup_only:
        return _component_setup_only(app, paths, handoff, args, emit)
    if args.avatar_production_probe:
        from amika.avatar.production_probe import run_production_probe
        try:
            result = run_production_probe(app, paths, args.avatar, selection,
                switch_models=tuple(args.switch_model or ()),
                timeout=90.0 if args.production_timeout is None else args.production_timeout,
                screenshot=args.screenshot)
        except (ValueError, RuntimeError, OSError):
            parser.error("Invalid production diagnostic selections, paths or budget.")
        return 0 if emit(result) and result.get("valid") is True else 1
    from amika.desktop.power import PowerEvents
    power = PowerEvents(app)
    session = None
    window = None
    setup_launch = not (args.chat or args.avatar)
    component_window = None
    avatar_tray = None
    avatar_shortcuts = None
    if args.chat:
        from amika.ui.chat_window import ChatWindow
        window = ChatWindow(paths, show_tray=True)
        window.load_saved_settings()
    elif args.avatar:
        from amika.ui.avatar_loader import AvatarSession
        options = {"renderer_settings": paths.root, "placement_path": paths.avatar_placement_file}
        if selection is not None:
            options["renderer_selection"] = selection
        session = AvatarSession(paths.child("cache/avatar-prepared"), **options)
        if not args.smoke_test:
            from amika.desktop.shortcuts import register_desktop_shortcuts
            from amika.ui.tray import avatar_hotkey_handlers, show_avatar_tray
            avatar_shortcuts = register_desktop_shortcuts(app, avatar_hotkey_handlers(lambda: session),
                                                          data_root=paths.root)
            avatar_tray = show_avatar_tray(app, session)
            if avatar_tray is not None and avatar_shortcuts is not None:
                avatar_tray.avatar_actions.shortcut = avatar_shortcuts.label
    else:
        from amika.ui.setup_window import SetupWindow
        try:
            setup_options = {"renderer_selection": selection} if selection is not None else {}
            if not argv or argv in (('--install-components',), ('--after-component-setup',),
                                    ('--after-update',)):
                from amika.desktop.windows_startup import frozen_windows_startup
                startup = frozen_windows_startup()
                if startup is not None:
                    setup_options["windows_startup"] = startup
            component_window = _review_installer_components(app, paths, handoff, smoke_ms=args.smoke_test)
            window = SetupWindow(paths, **setup_options)
        except (ValueError, RuntimeError, OSError):
            QMessageBox.critical(None, "Amika", "Application data could not be loaded. Preserve it and retry with an isolated data directory.")
            return 1
    updater = None
    if channel:
        from amika.ui.update_controller import UpdateController
        updater = UpdateController(window, channel, helper)
    completed = False
    smoke_started = False
    startup_window = None
    scene_pacing = None
    result = None

    def current_avatar_session():
        return session if session is not None else getattr(window, "avatar_session", None)

    def suspend_avatar():
        current = current_avatar_session()
        if current is not None:
            current.suspend()

    def resume_avatar():
        current = current_avatar_session()
        if current is not None:
            current.resume()

    power.suspended.connect(suspend_avatar)
    power.resumed.connect(resume_avatar)

    def finish(code=None):
        nonlocal completed, result
        if completed:
            return
        completed = True
        try:
            display = window
            chat = getattr(window, "chat_window", None)
            if chat is not None and not window.isVisible() and chat.isVisible():
                display = chat
            result = {"gui_started": bool(display and display.isVisible()), "migration_complete": False}
            if args.install_components:
                result['component_setup_shown'] = component_window is not None
            if setup_launch or args.chat:
                result.update(startup_window=startup_window,
                              setup_visible=setup_launch and window.isVisible())
            if code is not None:
                result.update(gui_started=False, code=code)
            if scene_pacing is not None:
                result["scene_pacing"] = scene_pacing.report()
            if args.avatar and window is not None:
                result["avatar"] = window.report()
                result["gui_started"] = (result["gui_started"] and result["avatar"]["frames"] > 0
                                          and result["avatar"]["error_type"] is None)
            active = current_avatar_session()
            if chat is not None and display is chat and active is not None and chat.scene_binding.session is active:
                from dataclasses import asdict

                image = active.scene_image()
                affinity = chat.scene_binding.affinity
                result.update(scene_target=active.presentation_target,
                              scene_frame_size=[image.width(), image.height()],
                              scene_capture_exclusion=asdict(affinity) if affinity else None)
                if active.window is not None:
                    result["avatar"] = active.window.report()
                if active.presentation_target == "scene" and image.isNull():
                    result.update(gui_started=False, code="SCENE_FRAME_MISSING")
            if args.screenshot and display is not None and display.isVisible():
                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                if not display.grab().save(str(args.screenshot)):
                    raise OSError()
        except Exception:
            result = {"gui_started": False, "code": "SMOKE_STORAGE_OR_RENDER", "migration_complete": False}
        finally:
            if window is not None:
                window.close()
            app.exit(0 if result["gui_started"] else 1)

    def start_window_smoke(display):
        nonlocal scene_pacing
        scene = getattr(display, "scene", None)
        if scene is not None:
            from amika.ui.scene_pacing import ScenePacing
            scene_pacing = ScenePacing(warmup_ms=1000 if args.smoke_test >= 5000 else 0)
            scene.painted_frame_observer = scene_pacing.observe
        QTimer.singleShot(args.smoke_test, finish)

    if session is not None:
        def ready(generation):
            nonlocal window, smoke_started
            if completed or generation != session.generation:
                return
            window = session.window
            if args.smoke_test and not smoke_started:
                smoke_started = True
                QTimer.singleShot(args.smoke_test, finish)

        def failed(generation, code):
            if completed or generation != session.generation:
                return
            if not args.smoke_test:
                QMessageBox.warning(None, "Amika", "The selected avatar could not be loaded. Select a valid local model and retry.")
            finish(code)

        session.ready.connect(ready)
        session.failed.connect(failed)
        session.active_closed.connect(app.quit)
        session.load(args.avatar)
        # Bound readiness separately from the render duration being measured.
        QTimer.singleShot(60000 + (args.smoke_test or 0), lambda: finish("AVATAR_TIMEOUT"))
    elif args.chat:
        window.show()
        startup_window = "chat"
        if args.smoke_test:
            start_window_smoke(window)
    else:
        if args.smoke_test:
            startup_timer = QTimer(window)
            startup_timer.setSingleShot(True)
            startup_timer.timeout.connect(lambda: finish("STARTUP_TIMEOUT"))

            def start_smoke(display):
                nonlocal startup_window
                if completed or startup_window is not None or not display.isVisible():
                    return
                startup_window = "setup" if display is window else "chat"
                startup_timer.stop()
                start_window_smoke(display)

            window.launch_window_ready.connect(start_smoke)
            startup_timer.start(60000)
        window.open_from_launcher()
    exit_code = app.exec()
    if avatar_shortcuts is not None:
        avatar_shortcuts.close()
    if avatar_tray is not None:
        avatar_tray.hide()
    power.close()
    if window is not None:
        window.close()
    cleaned = (session.shutdown(timeout=3.0) if session is not None else
               window.shutdown() if args.chat else window.shutdown_avatar_loading())
    if component_window is not None:
        cleaned = component_window.shutdown(timeout=3.0) and cleaned
    if updater is not None:
        cleaned = updater.shutdown(cleaned and exit_code == 0) and cleaned
    if result is not None:
        if session is not None:
            result["avatar_lifecycle"] = session.lifecycle_report()
        if args.avatar and window is not None:
            result["avatar"] = window.report()
            result["native_shutdown"] = dict(getattr(window, "shutdown_flags", {}))
            if (result["avatar"].get("resource_cleanup_error_type")
                    or not all(result["native_shutdown"].get(key) is True for key in
                               ("window_closed", "sdk_owner_released", "snapshot_pins_released"))):
                cleaned = False
        result["owned_chat_workers_stopped" if args.chat else "owned_avatar_workers_stopped"] = cleaned
        if not cleaned:
            result.update(gui_started=False, code="CHAT_CLEANUP" if args.chat else "AVATAR_CLEANUP")
        if not emit(result):
            return 1
        return 0 if result["gui_started"] else 1
    return exit_code if cleaned else 1


if __name__ == "__main__":
    from multiprocessing import freeze_support
    freeze_support()
    raise SystemExit(main())
