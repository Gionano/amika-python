"""Authenticated loopback supervisor for an isolated Godot 4 + GDCubism desktop avatar."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time
from typing import Callable

from amika.core.process_lifetime import ensure_process_lifetime
from amika.desktop.capture import set_capture_exclusion
from amika.desktop.wallpaper import (
    SavedWindowState,
    WallpaperError,
    attach_to_wallpaper,
    detach_from_wallpaper,
)


VALID_MODES = frozenset({"floating", "wallpaper"})
MAX_LINE_BYTES = 64 * 1024


class GodotBridgeError(RuntimeError):
    pass


@dataclass(frozen=True)
class GodotStatus:
    mode: str
    hwnd: int
    pid: int
    fps: float
    model_loaded: bool
    click_through: bool


class GodotDesktopBridge:
    """Supervise a Godot 4 + GDCubism desktop window over authenticated 127.0.0.1 JSONL."""

    def __init__(
        self,
        godot_exe: str | Path,
        project_dir: str | Path,
        *,
        on_event: Callable[[dict], None] | None = None,
        capture_exclusion_fn=set_capture_exclusion,
        attach_wallpaper_fn=attach_to_wallpaper,
        detach_wallpaper_fn=detach_from_wallpaper,
        process_lifetime_fn=ensure_process_lifetime,
        popen_factory=subprocess.Popen,
    ):
        self.godot_exe = Path(godot_exe)
        self.project_dir = Path(project_dir)
        self._on_event = on_event
        self._capture_exclusion_fn = capture_exclusion_fn
        self._attach_wallpaper_fn = attach_wallpaper_fn
        self._detach_wallpaper_fn = detach_wallpaper_fn
        self._process_lifetime_fn = process_lifetime_fn
        self._popen_factory = popen_factory

        self._token = secrets.token_hex(24)
        self._server: socket.socket | None = None
        self._conn: socket.socket | None = None
        self._proc: subprocess.Popen | None = None
        self._reader_thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._ready_event = threading.Event()
        self._closed = False

        self.mode = "floating"
        self.hwnd = 0
        self.fps = 0.0
        self.model_loaded = False
        self.click_through = False
        self._wallpaper_state: SavedWindowState | None = None
        self._last_error: str | None = None
        self._pending_acks: dict[str, tuple[threading.Event, dict]] = {}

    @property
    def pid(self) -> int:
        return int(self._proc.pid) if self._proc is not None else 0

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def status(self) -> GodotStatus:
        return GodotStatus(
            mode=self.mode,
            hwnd=self.hwnd,
            pid=self.pid,
            fps=self.fps,
            model_loaded=self.model_loaded,
            click_through=self.click_through,
        )

    def start(self, *, timeout: float = 20.0, extra_args: tuple[str, ...] = ()) -> GodotStatus:
        if self._proc is not None:
            raise GodotBridgeError("Godot bridge is already started.")
        if not self.godot_exe.is_file():
            raise GodotBridgeError(f"Godot executable not found: {self.godot_exe}")
        if not (self.project_dir / "project.godot").is_file():
            raise GodotBridgeError(f"Godot project not found: {self.project_dir}")

        self._process_lifetime_fn()
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        server.settimeout(timeout)
        port = server.getsockname()[1]
        self._server = server

        cmd = [
            str(self.godot_exe),
            "--path",
            str(self.project_dir),
            *extra_args,
            "--",
            f"--amika-port={port}",
            f"--amika-token={self._token}",
        ]
        try:
            self._proc = self._popen_factory(
                cmd,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            server.settimeout(0.25)
            deadline = time.monotonic() + timeout
            conn = None
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    raise GodotBridgeError(f"Godot exited early (code={self._proc.returncode})")
                try:
                    conn, _ = server.accept()
                    break
                except socket.timeout:
                    continue
            if conn is None:
                raise GodotBridgeError("Godot failed to connect: timed out")
            conn.settimeout(0.25)
            self._conn = conn
        except GodotBridgeError:
            self.shutdown(timeout=2.0)
            raise
        except Exception as error:
            self.shutdown(timeout=2.0)
            raise GodotBridgeError(f"Godot failed to connect: {error}") from error
        finally:
            try:
                server.close()
            except OSError:
                pass
            self._server = None

        self._reader_thread = threading.Thread(
            target=self._read_loop, name="amika-godot-ipc", daemon=True,
        )
        self._reader_thread.start()

        if not self._ready_event.wait(timeout=timeout):
            self.shutdown(timeout=2.0)
            raise GodotBridgeError(self._last_error or "Timed out waiting for Godot ready handshake.")
        if self._last_error:
            err = self._last_error
            self.shutdown(timeout=2.0)
            raise GodotBridgeError(err)

        if self.hwnd and self._capture_exclusion_fn is not None:
            self._capture_exclusion_fn(self.hwnd, True)
        return self.status()

    def _send(self, payload: dict, *, wait_ack: bool = False, timeout: float = 5.0) -> dict | None:
        conn = self._conn
        if conn is None or self._closed:
            raise GodotBridgeError("Godot IPC channel is closed.")
        msg = dict(payload)
        req_id = msg.setdefault("id", secrets.token_hex(8))
        msg["token"] = self._token
        raw = (json.dumps(msg, separators=(",", ":"), ensure_ascii=True) + "\n").encode("utf-8")
        if len(raw) > MAX_LINE_BYTES:
            raise GodotBridgeError("IPC payload exceeds maximum line size.")

        ack_event = None
        if wait_ack:
            ack_event = threading.Event()
            with self._lock:
                self._pending_acks[req_id] = (ack_event, {})

        try:
            with self._send_lock:
                conn.sendall(raw)
        except OSError as error:
            if wait_ack:
                with self._lock:
                    self._pending_acks.pop(req_id, None)
            raise GodotBridgeError(f"IPC send failed: {error}") from error

        if not wait_ack:
            return None
        if not ack_event.wait(timeout=timeout):
            with self._lock:
                self._pending_acks.pop(req_id, None)
            raise GodotBridgeError(f"Timed out waiting for ack on {msg.get('kind')}.")
        with self._lock:
            _, response = self._pending_acks.pop(req_id, (ack_event, {}))
        if response.get("ok") is False:
            raise GodotBridgeError(str(response.get("error") or "command_failed"))
        return response

    def load_model(self, model_path: str | Path, *, timeout: float = 15.0) -> dict:
        path = Path(model_path).resolve()
        if not path.is_file():
            raise GodotBridgeError(f"Model file not found: {path}")
        resp = self._send({"kind": "load_model", "path": str(path)}, wait_ack=True, timeout=timeout)
        self.model_loaded = True
        return resp or {}

    def set_pose(
        self,
        *,
        mouth_open: float = 0.0,
        expression: str | None = None,
        body_x: float = 0.0,
        body_y: float = 0.0,
        body_z: float = 0.0,
        head_x: float = 0.0,
        head_y: float = 0.0,
        head_z: float = 0.0,
        eye_blink: float | None = None,
    ) -> None:
        payload: dict = {
            "kind": "set_pose",
            "mouth_open": float(mouth_open),
            "body_x": float(body_x),
            "body_y": float(body_y),
            "body_z": float(body_z),
            "head_x": float(head_x),
            "head_y": float(head_y),
            "head_z": float(head_z),
        }
        if expression is not None:
            payload["expression"] = str(expression)
        if eye_blink is not None:
            payload["eye_blink"] = float(eye_blink)
        self._send(payload, wait_ack=False)

    def set_bounds(self, x: int, y: int, width: int, height: int) -> None:
        self._send(
            {"kind": "set_bounds", "x": int(x), "y": int(y), "width": int(width), "height": int(height)},
            wait_ack=True,
        )

    def set_click_through(self, enabled: bool) -> None:
        self._send({"kind": "set_click_through", "enabled": bool(enabled)}, wait_ack=True)
        self.click_through = bool(enabled)

    def set_mode(
        self,
        mode: str,
        *,
        bounds: tuple[int, int, int, int] | None = None,
    ) -> GodotStatus:
        if mode not in VALID_MODES:
            raise ValueError(f"Unsupported Godot display mode: {mode}")
        if mode == self.mode:
            return self.status()

        if mode == "wallpaper":
            if not self.hwnd:
                raise GodotBridgeError("Godot window handle is unavailable for wallpaper mode.")
            self._send({"kind": "set_mode", "mode": "wallpaper"}, wait_ack=True)
            if self._capture_exclusion_fn is not None:
                self._capture_exclusion_fn(self.hwnd, False)
            try:
                self._wallpaper_state = self._attach_wallpaper_fn(
                    self.hwnd, bounds=bounds, expected_pid=self.pid or None,
                )
            except WallpaperError as error:
                self._send({"kind": "set_mode", "mode": "floating"}, wait_ack=True)
                if self._capture_exclusion_fn is not None:
                    self._capture_exclusion_fn(self.hwnd, True)
                raise GodotBridgeError(f"Wallpaper attach failed: {error}") from error
            self.mode = "wallpaper"
        else:
            if self._wallpaper_state is not None:
                self._detach_wallpaper_fn(
                    self._wallpaper_state, bounds=bounds, topmost=True, expected_pid=self.pid or None,
                )
                self._wallpaper_state = None
            self._send({"kind": "set_mode", "mode": "floating"}, wait_ack=True)
            if self.hwnd and self._capture_exclusion_fn is not None:
                self._capture_exclusion_fn(self.hwnd, True)
            self.mode = "floating"
        return self.status()

    def _read_loop(self) -> None:
        buf = bytearray()
        conn = self._conn
        while not self._closed and conn is not None:
            try:
                chunk = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not chunk:
                break
            buf.extend(chunk)
            while b"\n" in buf:
                raw_line, _, rest = buf.partition(b"\n")
                buf = bytearray(rest)
                if len(raw_line) > MAX_LINE_BYTES:
                    self._last_error = "ipc_line_too_large"
                    self._ready_event.set()
                    return
                try:
                    msg = json.loads(raw_line.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    continue
                if not isinstance(msg, dict) or msg.get("token") != self._token:
                    self._last_error = "invalid_ipc_token"
                    self._ready_event.set()
                    return
                self._handle_event(msg)
        self._ready_event.set()

    def _handle_event(self, msg: dict) -> None:
        kind = msg.get("kind")
        if kind == "ready":
            hwnd = msg.get("hwnd", 0)
            if type(hwnd) is int and hwnd > 0:
                self.hwnd = hwnd
            self._ready_event.set()
        elif kind == "ack":
            req_id = msg.get("id")
            with self._lock:
                entry = self._pending_acks.get(req_id)
                if entry is not None:
                    entry[1].update(msg)
                    entry[0].set()
        elif kind == "metrics":
            fps = msg.get("fps")
            if isinstance(fps, (int, float)):
                self.fps = float(fps)
        if self._on_event is not None:
            try:
                self._on_event(msg)
            except Exception:
                pass

    def shutdown(self, *, timeout: float = 3.0) -> bool:
        self._closed = True
        if self._wallpaper_state is not None:
            try:
                self._detach_wallpaper_fn(self._wallpaper_state, topmost=False, expected_pid=self.pid or None)
            except Exception:
                pass
            self._wallpaper_state = None
        if self._conn is not None:
            try:
                raw = (json.dumps({"kind": "shutdown", "id": "bye", "token": self._token}) + "\n").encode("utf-8")
                self._conn.sendall(raw)
            except OSError:
                pass
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None
        if self._server is not None:
            try:
                self._server.close()
            except OSError:
                pass
            self._server = None

        stopped = True
        if self._proc is not None:
            deadline = time.monotonic() + max(0.2, timeout)
            while self._proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.05)
            if self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                    self._proc.wait(timeout=1.0)
            stopped = self._proc.poll() is not None
            self._proc = None
        if self._reader_thread is not None and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=1.0)
        return stopped
