"""Deterministic IPC and mode-switching tests for GodotDesktopBridge."""

from __future__ import annotations

import json
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from amika.desktop.godot_bridge import GodotBridgeError, GodotDesktopBridge
from amika.desktop.wallpaper import SavedWindowState


class FakeGodotProcess:
    """In-process TCP peer implementing the Godot prototype JSONL protocol."""

    def __init__(self, cmd, stdout=None, stderr=None, *, bad_token=False):
        self.cmd = cmd
        self.pid = 7777
        self._returncode = None
        self.received = []
        self._bad_token = bad_token
        port = int(next(a.split("=", 1)[1] for a in cmd if a.startswith("--amika-port=")))
        token = next(a.split("=", 1)[1] for a in cmd if a.startswith("--amika-token="))
        self._token = "wrong-token" if bad_token else token
        self._thread = threading.Thread(target=self._run, args=(port,), daemon=True)
        self._thread.start()

    def _run(self, port):
        sock = socket.create_connection(("127.0.0.1", port), timeout=5)
        sock.settimeout(0.2)
        try:
            self._send(sock, {"kind": "ready", "hwnd": 123456, "token": self._token})
            buf = bytearray()
            while self._returncode is None:
                try:
                    chunk = sock.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                while b"\n" in buf:
                    line, _, rest = buf.partition(b"\n")
                    buf = bytearray(rest)
                    msg = json.loads(line.decode("utf-8"))
                    self.received.append(msg)
                    kind = msg.get("kind")
                    if kind == "shutdown":
                        self._returncode = 0
                        return
                    if kind in ("load_model", "set_mode", "set_bounds", "set_click_through"):
                        self._send(sock, {"kind": "ack", "id": msg["id"], "ok": True, "token": self._token})
                    elif kind == "set_pose":
                        self._send(sock, {"kind": "metrics", "fps": 60.0, "token": self._token})
        finally:
            sock.close()
            if self._returncode is None:
                self._returncode = 0

    @staticmethod
    def _send(sock, obj):
        sock.sendall((json.dumps(obj) + "\n").encode("utf-8"))

    def poll(self):
        return self._returncode

    def terminate(self):
        self._returncode = 0

    def kill(self):
        self._returncode = -9

    def wait(self, timeout=None):
        self._returncode = 0
        return 0


def test_godot_bridge_handshake_pose_and_floating_wallpaper_toggle(tmp_path):
    exe = tmp_path / "godot.exe"
    exe.write_bytes(b"fake")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "project.godot").write_text("[application]\n", encoding="utf-8")
    model = tmp_path / "witch.model3.json"
    model.write_text("{}", encoding="utf-8")

    exclusion_calls = []
    attached = []
    detached = []
    lifetime_calls = []

    def fake_attach(hwnd, *, bounds=None, expected_pid=None):
        attached.append((hwnd, bounds, expected_pid))
        return SavedWindowState(hwnd=hwnd, parent_hwnd=0, style=1, ex_style=2, worker_hwnd=999)

    def fake_detach(saved, *, bounds=None, topmost=True, expected_pid=None):
        detached.append((saved.hwnd, bounds, topmost, expected_pid))
        return True

    bridge = GodotDesktopBridge(
        exe,
        proj,
        capture_exclusion_fn=lambda h, e: exclusion_calls.append((h, e)) or SimpleNamespace(applied=True),
        attach_wallpaper_fn=fake_attach,
        detach_wallpaper_fn=fake_detach,
        process_lifetime_fn=lambda: lifetime_calls.append(True),
        popen_factory=FakeGodotProcess,
    )
    status = bridge.start(timeout=5.0)
    try:
        assert lifetime_calls == [True]
        assert status.hwnd == 123456
        assert status.mode == "floating"
        assert exclusion_calls == [(123456, True)]

        bridge.load_model(model)
        assert bridge.model_loaded is True

        bridge.set_pose(mouth_open=0.75, expression="bright-smile", body_x=4.5, head_y=-2.0)
        deadline = time.monotonic() + 2.0
        while bridge.fps == 0.0 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert bridge.fps == 60.0

        wp = bridge.set_mode("wallpaper", bounds=(0, 0, 1920, 1080))
        assert wp.mode == "wallpaper"
        assert attached == [(123456, (0, 0, 1920, 1080), 7777)]
        assert exclusion_calls[-1] == (123456, False)

        fl = bridge.set_mode("floating", bounds=(100, 100, 420, 620))
        assert fl.mode == "floating"
        assert detached == [(123456, (100, 100, 420, 620), True, 7777)]
        assert exclusion_calls[-1] == (123456, True)
    finally:
        assert bridge.shutdown(timeout=2.0)


def test_godot_bridge_rejects_unauthenticated_peer(tmp_path):
    exe = tmp_path / "godot.exe"
    exe.write_bytes(b"fake")
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "project.godot").write_text("[application]\n", encoding="utf-8")

    bridge = GodotDesktopBridge(
        exe,
        proj,
        capture_exclusion_fn=None,
        process_lifetime_fn=lambda: None,
        popen_factory=lambda *a, **kw: FakeGodotProcess(*a, bad_token=True, **kw),
    )
    with pytest.raises(GodotBridgeError, match="invalid_ipc_token"):
        bridge.start(timeout=5.0)
