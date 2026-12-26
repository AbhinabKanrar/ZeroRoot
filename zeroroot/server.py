"""HTTP server: login, MJPEG screen stream and input endpoint."""

from __future__ import annotations

import json
import math
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Protocol
from urllib.parse import urlsplit

from .keymap import KEYCODES, MODIFIER_FLAGS
from .security import PasswordBox, RateLimiter, SessionStore

COOKIE_NAME = "rd_session"
BOUNDARY = "rdframe"
MAX_BODY = 64 * 1024
MAX_EVENTS = 200
MAX_TEXT = 2000
MAX_SCROLL = 5000
MAX_NAME = 40

STATIC_DIR = Path(__file__).parent / "static"
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
BUTTONS = ("left", "right", "middle")


class Display(Protocol):
    def capture_jpeg(self) -> bytes | None: ...


class Input(Protocol):
    def move(self, nx: float, ny: float, mods=()) -> None: ...
    def button(self, button: str, down: bool, nx: float, ny: float, mods=()) -> None: ...
    def scroll(self, dx: int, dy: int) -> None: ...
    def key(self, keycode: int, down: bool, mods=()) -> None: ...
    def type_text(self, text: str) -> None: ...
    def release_all(self) -> None: ...


class InvalidEvent(ValueError):
    pass


def _coord(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidEvent("coordinates must be numbers")
    return min(1.0, max(0.0, float(value)))


def _int(value, limit: int) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InvalidEvent("expected a number")
    return int(max(-limit, min(limit, value)))


def _mods(value) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or any(m not in MODIFIER_FLAGS for m in value):
        raise InvalidEvent("invalid modifiers")
    return tuple(dict.fromkeys(value))


def parse_events(payload) -> list[tuple]:
    """Validate an input batch from the browser and convert it into backend calls."""
    if not isinstance(payload, dict) or not isinstance(payload.get("events"), list):
        raise InvalidEvent("expected {'events': [...]}")
    events = payload["events"]
    if len(events) > MAX_EVENTS:
        raise InvalidEvent("too many events")
    parsed = []
    for event in events:
        if not isinstance(event, dict):
            raise InvalidEvent("event must be an object")
        kind = event.get("t")
        if kind == "move":
            parsed.append(("move", _coord(event.get("x")), _coord(event.get("y")), _mods(event.get("m"))))
        elif kind in ("down", "up"):
            button = event.get("b")
            if button not in BUTTONS:
                raise InvalidEvent("invalid button")
            parsed.append(
                ("button", button, kind == "down", _coord(event.get("x")), _coord(event.get("y")), _mods(event.get("m")))
            )
        elif kind == "scroll":
            parsed.append(("scroll", _int(event.get("dx", 0), MAX_SCROLL), _int(event.get("dy", 0), MAX_SCROLL)))
        elif kind == "key":
            code = event.get("code")
            if code not in KEYCODES or not isinstance(event.get("down"), bool):
                raise InvalidEvent("invalid key")
            parsed.append(("key", KEYCODES[code], event["down"], _mods(event.get("m"))))
        elif kind == "text":
            text = event.get("s")
            if not isinstance(text, str) or not text or len(text) > MAX_TEXT:
                raise InvalidEvent("invalid text")
            parsed.append(("text", text))
        else:
            raise InvalidEvent("unknown event type")
    return parsed


def apply_events(backend: Input, events: list[tuple]) -> None:
    for event in events:
        kind, args = event[0], event[1:]
        if kind == "move":
            backend.move(*args)
        elif kind == "button":
            backend.button(*args)
        elif kind == "scroll":
            backend.scroll(*args)
        elif kind == "key":
            backend.key(*args)
        elif kind == "text":
            backend.type_text(*args)


def clean_name(value) -> str:
    if not isinstance(value, str):
        return "Unknown device"
    name = "".join(ch for ch in value if ch.isprintable()).strip()[:MAX_NAME]
    return name or "Unknown device"


class FrameSource:
    """Captures frames on one background thread and shares them with all viewers.

    Capturing only runs while at least one viewer is subscribed, and unchanged frames
    are not re-sent.
    """

    def __init__(self, capture: Callable[[], bytes | None], fps: float):
        self._capture = capture
        self._interval = 1.0 / fps
        self._cond = threading.Condition()
        self._subscribers = 0
        self._seq = 0
        self._frame: bytes | None = None
        self._thread: threading.Thread | None = None
        self._stopped = False

    def subscribe(self) -> None:
        with self._cond:
            self._subscribers += 1
            if self._thread is None and not self._stopped:
                self._thread = threading.Thread(target=self._run, name="frame-capture", daemon=True)
                self._thread.start()

    def unsubscribe(self) -> None:
        with self._cond:
            self._subscribers -= 1

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            self._cond.notify_all()

    @property
    def stopped(self) -> bool:
        return self._stopped

    def wait_next(self, last_seq: int, timeout: float) -> tuple[int, bytes] | None:
        with self._cond:
            self._cond.wait_for(lambda: self._seq != last_seq or self._stopped, timeout)
            if self._seq == last_seq or self._frame is None:
                return None
            return self._seq, self._frame

    def _run(self) -> None:
        while True:
            with self._cond:
                if self._subscribers <= 0 or self._stopped:
                    self._thread = None
                    return
            started = time.monotonic()
            try:
                frame = self._capture()
            except Exception:
                frame = None
            if frame:
                with self._cond:
                    if frame != self._frame:
                        self._frame = frame
                        self._seq += 1
                        self._cond.notify_all()
            time.sleep(max(0.0, self._interval - (time.monotonic() - started)))


class AppState:
    def __init__(
        self,
        display: Display,
        input_backend: Input,
        passwords: PasswordBox,
        sessions: SessionStore,
        limiter: RateLimiter,
        approver: Callable[[str, str], bool],
        fps: float = 10.0,
        secure_cookies: bool = False,
        log: Callable[[str], None] = print,
        input_allowed: Callable[[], bool] = lambda: True,
    ):
        self.input = input_backend
        self.input_allowed = input_allowed
        self._warned_no_input = False
        self.passwords = passwords
        self.sessions = sessions
        self.limiter = limiter
        self.approver = approver
        self.secure_cookies = secure_cookies
        self.log = log
        self.frames = FrameSource(display.capture_jpeg, fps)
        self.input_lock = threading.Lock()


class ZeroRootServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, state: AppState):
        self.state = state
        super().__init__(address, Handler)

    def server_close(self) -> None:
        self.state.frames.stop()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: ZeroRootServer
    protocol_version = "HTTP/1.1"
    server_version = "ZeroRoot"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 - signature defined by the base class
        pass

    @property
    def state(self) -> AppState:
        return self.server.state

    @property
    def client_ip(self) -> str:
        return self.client_address[0]

    # ── helpers ─────────────────────────────────────────────────────────────
    def _send(self, status: int, body: bytes, content_type: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in {**SECURITY_HEADERS, **(headers or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, payload: dict, headers: dict | None = None) -> None:
        self._send(status, json.dumps(payload).encode("utf-8"), "application/json", headers)

    def _token(self) -> str | None:
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        morsel = cookie.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def _session(self):
        return self.state.sessions.get(self._token(), self.client_ip)

    def _cookie(self, value: str, max_age: int | None = None) -> str:
        parts = [f"{COOKIE_NAME}={value}", "HttpOnly", "SameSite=Strict", "Path=/"]
        if max_age is not None:
            parts.append(f"Max-Age={max_age}")
        if self.state.secure_cookies:
            parts.append("Secure")
        return "; ".join(parts)

    def _same_origin(self) -> bool:
        # Blocks other websites from driving this server through the viewer's browser.
        origin = self.headers.get("Origin")
        host = self.headers.get("Host")
        return bool(origin and host and urlsplit(origin).netloc == host)

    def _read_body(self) -> bytes | None:
        """Read the whole request body so keep-alive connections stay in sync."""
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return None
        return self.rfile.read(length) if length else b""

    def _read_json(self):
        if not self._body or self.headers.get_content_type() != "application/json":
            return None
        try:
            return json.loads(self._body)
        except (ValueError, UnicodeDecodeError):
            return None

    # ── routing ─────────────────────────────────────────────────────────────
    def do_GET(self):
        path = urlsplit(self.path).path
        if path in STATIC_FILES:
            filename, content_type = STATIC_FILES[path]
            self._send(200, (STATIC_DIR / filename).read_bytes(), content_type)
        elif path == "/api/me":
            session = self._session()
            if session:
                self._json(200, {"name": session.name})
            else:
                self._json(401, {"error": "not logged in"})
        elif path == "/api/stream":
            self._stream()
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlsplit(self.path).path
        self._body = self._read_body()
        if self._body is None:
            self._json(413, {"error": "request body too large"})
            return
        if not self._same_origin():
            self._json(403, {"error": "cross-origin request rejected"})
            return
        if path == "/api/login":
            self._login()
        elif path == "/api/logout":
            self._logout()
        elif path == "/api/input":
            self._input()
        else:
            self._json(404, {"error": "not found"})

    # ── endpoints ───────────────────────────────────────────────────────────
    def _login(self):
        state = self.state
        retry = state.limiter.retry_after(self.client_ip)
        if retry > 0:
            self._json(429, {"error": "too many attempts", "retry_after": math.ceil(retry)})
            return
        payload = self._read_json()
        if not isinstance(payload, dict) or not isinstance(payload.get("password"), str):
            self._json(400, {"error": "invalid request"})
            return
        name = clean_name(payload.get("name"))
        if not state.passwords.verify(payload["password"].strip()):
            state.limiter.record_failure(self.client_ip)
            state.log(f"Failed login from {name!r} at {self.client_ip}")
            self._json(401, {"error": "wrong password"})
            return
        state.limiter.record_success(self.client_ip)
        if not state.approver(name, self.client_ip):
            state.log(f"Connection from {name!r} at {self.client_ip} was not approved")
            self._json(403, {"error": "the host did not approve the connection"})
            return
        session = state.sessions.create(name, self.client_ip)
        state.log(f"*** {name!r} at {self.client_ip} is now CONTROLLING this computer ***")
        self._json(200, {"name": name}, {"Set-Cookie": self._cookie(session.token)})

    def _logout(self):
        session = self._session()
        if session:
            self.state.sessions.revoke(session.token)
            self.state.log(f"{session.name!r} at {session.ip} disconnected")
            with self.state.input_lock:
                self.state.input.release_all()
        self._json(200, {"ok": True}, {"Set-Cookie": self._cookie("", max_age=0)})

    def _input(self):
        if not self._session():
            self._json(401, {"error": "not logged in"})
            return
        payload = self._read_json()
        try:
            events = parse_events(payload)
        except InvalidEvent as exc:
            self._json(400, {"error": str(exc)})
            return
        if not self.state.input_allowed():
            if not self.state._warned_no_input:
                self.state._warned_no_input = True
                self.state.log(
                    "! Ignoring mouse and keyboard input: this app lacks the Accessibility permission.\n"
                    "  Grant it in System Settings > Privacy & Security > Accessibility, then restart ZeroRoot."
                )
            self._json(403, {"error": "no-input-permission"})
            return
        self.state._warned_no_input = False
        with self.state.input_lock:
            apply_events(self.state.input, events)
        self._json(200, {"ok": True})

    def _stream(self):
        session = self._session()
        if not session:
            self._json(401, {"error": "not logged in"})
            return
        frames = self.state.frames
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", f"multipart/x-mixed-replace; boundary={BOUNDARY}")
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.send_header("Connection", "close")
        self.end_headers()
        frames.subscribe()
        last_seq = -1
        try:
            while not frames.stopped and self.state.sessions.get(session.token, self.client_ip):
                frame = frames.wait_next(last_seq, timeout=2.0)
                if frame is None:
                    continue
                last_seq, data = frame
                self.wfile.write(
                    f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(data)}\r\n\r\n".encode()
                )
                self.wfile.write(data)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        finally:
            frames.unsubscribe()
