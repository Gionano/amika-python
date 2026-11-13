"""Deterministic async probe ownership checks without a GUI or native SDK."""

import heapq
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def run_probe(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("async_avatar_probe_under_test",
        Path(__file__).resolve().parents[1] / "scripts" / "probe_live2d.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)

    def run(outcomes, *, switches=0, shutdown_succeeds=True):
        timers, events, loads = [], [], []
        callbacks = {}
        state = {"quit": False, "now": 0, "sequence": 0}

        def schedule(duration, callback):
            state["sequence"] += 1
            heapq.heappush(timers, (state["now"] + duration, state["sequence"], callback))

        class App:
            def __init__(self, argv):
                pass

            def exec(self):
                while timers and not state["quit"]:
                    state["now"], _, callback = heapq.heappop(timers)
                    callback()

            def quit(self):
                events.append("quit")
                state["quit"] = True

        class Overlay:
            resource_cleanup_error = None
            render_error = None
            model = SimpleNamespace(native=SimpleNamespace(GetExpressions=lambda: []))

            def __init__(self, selected):
                self.selected = selected
                self._owns_sdk = True

            def report(self):
                return {"frames": 5, "error_type": None,
                        "resource_cleanup_error_type": None, "fixture": self.selected}

            def grabFramebuffer(self):
                return SimpleNamespace(width=lambda: 16, height=lambda: 8,
                    pixelColor=lambda x, y: SimpleNamespace(alpha=lambda: 0 if x == 0 else 255),
                    save=lambda path: True)

            def close(self):
                if self._owns_sdk:
                    events.append("window-close")
                self._owns_sdk = False

            def isVisible(self):
                return self._owns_sdk

        class Session:
            def __init__(self, cache_root, **kwargs):
                self.window = None
                self.generation = 0
                self.ready = SimpleNamespace(connect=lambda cb: callbacks.update(ready=cb))
                self.failed = SimpleNamespace(connect=lambda cb: callbacks.update(failed=cb))

            def load(self, path):
                self.generation += 1
                generation = self.generation
                loads.append(str(path))
                outcome = outcomes[len(loads) - 1]

                def deliver():
                    if outcome == "ready":
                        if self.window is None:
                            self.window = Overlay(str(path))
                        else:
                            self.window.selected = str(path)
                        callbacks["ready"](generation)
                    else:
                        callbacks["failed"](generation, outcome)

                schedule(10, deliver)
                return generation

            def close(self):
                if self.window is not None:
                    self.window.close()

            def shutdown(self, timeout):
                events.append(("shutdown", timeout))
                self.close()
                return shutdown_succeeds

        monkeypatch.setattr(probe, "QApplication", App)
        monkeypatch.setattr(probe, "AvatarSession", Session)
        monkeypatch.setattr(probe, "binding_audit", lambda: {})
        monkeypatch.setattr(probe, "QTimer", SimpleNamespace(singleShot=schedule))
        argv = ["probe_live2d.py", "--model", "first.model3.json", "--seconds", "0.1",
                "--data-dir", str(tmp_path / "data")]
        for index in range(switches):
            argv += ["--switch-model", f"next-{index}.model3.json"]
        monkeypatch.setattr(probe.sys, "argv", argv)
        status = probe.main()
        return status, json.loads(capsys.readouterr().out), events, loads, state["now"]

    return run


def test_initial_preparation_failure_quits_and_shuts_down_owned_workers(run_probe):
    status, report, events, loads, elapsed = run_probe(["native_preflight_failed"])
    assert status == 1
    assert report["probe_failure_code"] == "native_preflight_failed"
    assert report["models"] == []
    assert report["switches"] == []
    assert report["shutdown"] == {"window_closed": True, "sdk_owner_released": True,
        "cleanup_error_type": None, "owned_avatar_workers_stopped": True}
    assert events == ["quit", ("shutdown", 3.0)]
    assert loads == ["first.model3.json"]
    assert elapsed == 10


def test_failed_switch_retains_only_first_selection_snapshot(run_probe):
    status, report, events, loads, elapsed = run_probe(
        ["ready", "native_preflight_failed"], switches=1)
    assert status == 1
    assert report["probe_failure_code"] == "native_preflight_failed"
    assert len(report["models"]) == 1
    assert report["models"][0]["selection_index"] == 0
    assert report["models"][0]["render"]["fixture"] == "first.model3.json"
    assert report["render"] == report["models"][0]["render"]
    assert report["switches"] == [{"from_selection": 0, "to_selection": 1,
        "succeeded": False, "failure_code": "native_preflight_failed", "active_generation": 2}]
    assert not report["same_process_switch_verified"]
    assert events == ["window-close", "quit", ("shutdown", 3.0)]
    assert loads == ["first.model3.json", "next-0.model3.json"]
    assert elapsed == 120


def test_unstopped_avatar_workers_fail_successful_render_probe(run_probe):
    status, report, events, loads, elapsed = run_probe(["ready"], shutdown_succeeds=False)
    assert status == 1
    assert report["render"]["frames"] == 5
    assert report["shutdown"]["window_closed"]
    assert report["shutdown"]["sdk_owner_released"]
    assert not report["shutdown"]["owned_avatar_workers_stopped"]
    assert "probe_failure_code" not in report
    assert events == ["window-close", "quit", ("shutdown", 3.0)]
    assert loads == ["first.model3.json"]
    assert elapsed == 110
