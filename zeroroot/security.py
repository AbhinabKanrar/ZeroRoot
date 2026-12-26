"""Passwords, login rate limiting and viewer sessions."""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field

# No 0/o, 1/l/i so the password is easy to read aloud and type on a phone.
_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
MIN_PASSWORD_LENGTH = 8


def generate_password(length: int = 10) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


class PasswordBox:
    def __init__(self, password: str | None = None):
        if password is not None and len(password) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
        self._lock = threading.Lock()
        self._password = password or generate_password()

    @property
    def value(self) -> str:
        with self._lock:
            return self._password

    def verify(self, candidate: str) -> bool:
        return hmac.compare_digest(candidate.encode("utf-8"), self.value.encode("utf-8"))

    def rotate(self) -> str:
        with self._lock:
            self._password = generate_password()
            return self._password


class RateLimiter:
    """Locks out an IP after repeated failures, with growing lockouts, plus a global cap.

    The global cap stops an attacker on many addresses from guessing faster than
    `global_max` attempts per `window` seconds.
    """

    def __init__(self, max_failures=5, base_lockout=30.0, global_max=20, window=60.0, clock=time.monotonic):
        self.max_failures = max_failures
        self.base_lockout = base_lockout
        self.global_max = global_max
        self.window = window
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._lockouts: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}
        self._recent: deque[float] = deque()
        self._global_locked_until = 0.0

    def retry_after(self, ip: str) -> float:
        """Seconds the caller must wait, or 0 if a login attempt is allowed now."""
        with self._lock:
            now = self._clock()
            wait = max(self._locked_until.get(ip, 0.0), self._global_locked_until) - now
            return max(0.0, wait)

    def record_failure(self, ip: str) -> None:
        with self._lock:
            now = self._clock()
            self._recent.append(now)
            while self._recent and self._recent[0] <= now - self.window:
                self._recent.popleft()
            if len(self._recent) >= self.global_max:
                self._global_locked_until = now + self.window
                self._recent.clear()
            failures = self._failures.get(ip, 0) + 1
            if failures >= self.max_failures:
                lockouts = self._lockouts.get(ip, 0)
                self._locked_until[ip] = now + self.base_lockout * (2**lockouts)
                self._lockouts[ip] = lockouts + 1
                failures = 0
            self._failures[ip] = failures

    def record_success(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)
            self._lockouts.pop(ip, None)
            self._locked_until.pop(ip, None)


@dataclass
class Session:
    token: str
    name: str
    ip: str
    created: float
    last_seen: float = field(default=0.0)


class SessionStore:
    def __init__(self, idle_timeout=600.0, max_age=8 * 3600.0, clock=time.monotonic):
        self.idle_timeout = idle_timeout
        self.max_age = max_age
        self._clock = clock
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}

    def create(self, name: str, ip: str) -> Session:
        now = self._clock()
        session = Session(secrets.token_urlsafe(32), name, ip, now, now)
        with self._lock:
            self._sessions[session.token] = session
        return session

    def get(self, token: str | None, ip: str) -> Session | None:
        """Return the live session for a token, refreshing its idle timer.

        Sessions are bound to the IP that logged in, so a stolen cookie is useless elsewhere.
        """
        if not token:
            return None
        with self._lock:
            session = self._sessions.get(token)
            if session is None:
                return None
            now = self._clock()
            if now - session.last_seen > self.idle_timeout or now - session.created > self.max_age:
                del self._sessions[token]
                return None
            if session.ip != ip:
                return None
            session.last_seen = now
            return session

    def revoke(self, token: str | None) -> Session | None:
        with self._lock:
            return self._sessions.pop(token, None) if token else None

    def revoke_all(self) -> list[Session]:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
            return sessions

    def active(self) -> list[Session]:
        with self._lock:
            now = self._clock()
            return [
                s
                for s in self._sessions.values()
                if now - s.last_seen <= self.idle_timeout and now - s.created <= self.max_age
            ]
