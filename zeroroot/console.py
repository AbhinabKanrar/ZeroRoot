"""Terminal console on the host: approves connections and accepts commands."""

from __future__ import annotations

import queue
import select
import sys
import threading
from dataclasses import dataclass, field
from typing import Callable

HELP = """Commands:
  status    show connected viewers
  kick      disconnect all viewers
  password  generate a new password (also disconnects all viewers)
  quit      stop ZeroRoot"""


@dataclass
class _Request:
    name: str
    ip: str
    done: threading.Event = field(default_factory=threading.Event)
    approved: bool = False


class ConsoleApprover:
    """Asks the person at the host to approve each connection; denies after a timeout."""

    def __init__(self, timeout: float = 60.0):
        self.timeout = timeout
        self.requests: queue.Queue[_Request] = queue.Queue()
        self._serial = threading.Lock()

    def __call__(self, name: str, ip: str) -> bool:
        with self._serial:
            request = _Request(name, ip)
            self.requests.put(request)
            request.done.wait(self.timeout)
            request.done.set()
            return request.approved


def run_console(approver: ConsoleApprover | None, state, on_quit: Callable[[], None]) -> None:
    """Read commands from stdin until the user quits or stdin closes. Runs on the main thread."""
    pending: _Request | None = None
    stdin_open = True
    print(HELP, flush=True)
    while True:
        if pending is None and approver is not None:
            try:
                pending = approver.requests.get_nowait()
                print(f"\n>>> {pending.name!r} at {pending.ip} wants to control this computer. Allow? [y/N] ", end="", flush=True)
            except queue.Empty:
                pass
        if pending is not None and pending.done.is_set():
            print("\nRequest timed out and was denied.", flush=True)
            pending = None
            continue

        if not stdin_open:
            threading.Event().wait(0.3)
            continue
        ready, _, _ = select.select([sys.stdin], [], [], 0.3)
        if not ready:
            continue
        line = sys.stdin.readline()
        if line == "":
            stdin_open = False
            if pending is not None:
                pending.done.set()
                pending = None
            continue
        answer = line.strip().lower()

        if pending is not None:
            if answer in ("y", "yes"):
                pending.approved = True
                pending.done.set()
                pending = None
            elif answer in ("", "n", "no"):
                pending.done.set()
                pending = None
                print("Denied.", flush=True)
            else:
                print("Please answer y or n: ", end="", flush=True)
            continue

        if answer == "status":
            sessions = state.sessions.active()
            if not sessions:
                print("No viewers connected.")
            for session in sessions:
                print(f"  {session.name!r} at {session.ip}")
        elif answer == "kick":
            _kick(state)
        elif answer == "password":
            _kick(state)
            print(f"New password: {state.passwords.rotate()}")
        elif answer in ("quit", "exit", "q"):
            on_quit()
            return
        elif answer in ("help", "?"):
            print(HELP)
        elif answer:
            print("Unknown command. Type 'help'.")
        sys.stdout.flush()


def _kick(state) -> None:
    sessions = state.sessions.revoke_all()
    with state.input_lock:
        state.input.release_all()
    print(f"Disconnected {len(sessions)} viewer(s).")
