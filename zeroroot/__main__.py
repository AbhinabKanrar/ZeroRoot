"""Command-line entry point: python3 -m zeroroot"""

from __future__ import annotations

import argparse
import os
import socket
import ssl
import sys
import threading

from . import __version__
from .console import ConsoleApprover, run_console
from .security import MIN_PASSWORD_LENGTH, PasswordBox, RateLimiter, SessionStore
from .server import AppState, ZeroRootServer

PASSWORD_ENV = "ZEROROOT_PASSWORD"


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="zeroroot",
        description="Control this Mac from a web browser on your local network.",
    )
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all interfaces)")
    parser.add_argument("--port", type=int, default=8765, help="port to listen on (default: 8765)")
    parser.add_argument("--fps", type=float, default=10.0, help="maximum frames per second (default: 10)")
    parser.add_argument("--quality", type=float, default=0.6, help="JPEG quality from 0.1 to 1.0 (default: 0.6)")
    parser.add_argument(
        "--max-size", type=int, default=1600, help="longest side of streamed frames in pixels (default: 1600)"
    )
    parser.add_argument("--cert", help="TLS certificate (PEM) to serve over HTTPS")
    parser.add_argument("--key", help="TLS private key (PEM) for --cert")
    parser.add_argument(
        "--unattended",
        action="store_true",
        help="allow anyone with the password to connect without approval at this computer",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    args = parser.parse_args(argv)
    if not 0.1 <= args.quality <= 1.0:
        parser.error("--quality must be between 0.1 and 1.0")
    if not 1 <= args.fps <= 60:
        parser.error("--fps must be between 1 and 60")
    if not 320 <= args.max_size <= 8192:
        parser.error("--max-size must be between 320 and 8192")
    if bool(args.cert) != bool(args.key):
        parser.error("--cert and --key must be used together")
    return args


TUNNEL_PREFIXES = ("utun", "ipsec", "ppp", "tun", "tap", "gif", "stf")


def _interface_addresses() -> list[tuple[str, str]]:
    """Return (interface, IPv4 address) pairs using the OS getifaddrs() call."""
    import ctypes
    import ctypes.util

    class Sockaddr(ctypes.Structure):
        _fields_ = [("sa_len", ctypes.c_uint8), ("sa_family", ctypes.c_uint8),
                    ("sin_port", ctypes.c_uint16), ("sin_addr", ctypes.c_uint8 * 4)]

    class Ifaddrs(ctypes.Structure):
        pass

    Ifaddrs._fields_ = [("ifa_next", ctypes.POINTER(Ifaddrs)), ("ifa_name", ctypes.c_char_p),
                        ("ifa_flags", ctypes.c_uint), ("ifa_addr", ctypes.POINTER(Sockaddr))]

    libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    head = ctypes.POINTER(Ifaddrs)()
    if libc.getifaddrs(ctypes.byref(head)) != 0:
        return []
    pairs = []
    try:
        node = head
        while node:
            entry = node.contents
            if entry.ifa_addr and entry.ifa_addr.contents.sa_family == socket.AF_INET:
                pairs.append((entry.ifa_name.decode(), ".".join(map(str, entry.ifa_addr.contents.sin_addr))))
            node = entry.ifa_next
    finally:
        libc.freeifaddrs(head)
    return pairs


def _lan_addresses() -> list[tuple[str, str]]:
    """Return (address, label) pairs, real network interfaces first and VPN tunnels last."""
    try:
        pairs = _interface_addresses()
    except (OSError, AttributeError):
        pairs = []
    if not pairs:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                # UDP connect sends no packets; it only picks the outgoing interface.
                probe.connect(("192.0.2.1", 9))
                pairs = [("?", probe.getsockname()[0])]
        except OSError:
            return []
    result = []
    for name, address in pairs:
        if address.startswith("127.") or address.startswith("169.254."):
            continue
        vpn = name.startswith(TUNNEL_PREFIXES)
        result.append((vpn, name, address))
    result.sort()
    return [(address, f"{name}, VPN tunnel: usually unreachable" if vpn else name)
            for vpn, name, address in result]


def _check_permissions(macos) -> None:
    if not macos.has_screen_capture_access():
        macos.request_screen_capture_access()
        print(
            "! Screen Recording permission is missing. Viewers will only see the desktop background.\n"
            "  Grant it in System Settings > Privacy & Security > Screen Recording for this terminal app,\n"
            "  then restart ZeroRoot."
        )
    if not macos.has_input_access():
        macos.request_input_access()
        print(
            "! Accessibility permission is missing. Mouse and keyboard control will not work.\n"
            "  Grant it in System Settings > Privacy & Security > Accessibility for the app that\n"
            f"  started ZeroRoot (Terminal, iTerm or VS Code) and for Python ({sys.executable}).\n"
            "  If it's already listed and on, turn it off and on again (or remove it with '-' and re-add it),\n"
            "  then restart ZeroRoot."
        )


def main(argv=None) -> int:
    args = _parse_args(argv)
    if sys.platform != "darwin":
        print("ZeroRoot currently supports macOS only.", file=sys.stderr)
        return 1
    if not args.unattended and not sys.stdin.isatty():
        print("Approving connections needs an interactive terminal. Use --unattended to skip approval.", file=sys.stderr)
        return 1

    from . import macos

    try:
        passwords = PasswordBox(os.environ.get(PASSWORD_ENV) or None)
    except ValueError:
        print(f"{PASSWORD_ENV} must be at least {MIN_PASSWORD_LENGTH} characters.", file=sys.stderr)
        return 1

    _check_permissions(macos)
    display = macos.MacDisplay(quality=args.quality, max_pixel_size=args.max_size)
    approver = None if args.unattended else ConsoleApprover()
    state = AppState(
        display=display,
        input_backend=macos.MacInput(display),
        passwords=passwords,
        sessions=SessionStore(),
        limiter=RateLimiter(),
        approver=approver or (lambda name, ip: True),
        fps=args.fps,
        secure_cookies=bool(args.cert),
        log=lambda message: print(f"\n{message}", flush=True),
        input_allowed=macos.has_input_access,
    )

    try:
        server = ZeroRootServer((args.host, args.port), state)
    except OSError as exc:
        print(f"Could not listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    scheme = "http"
    if args.cert:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(args.cert, args.key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        scheme = "https"

    thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
    thread.start()

    hosts = _lan_addresses() if args.host in ("0.0.0.0", "") else [(args.host, "")]
    print(f"\nZeroRoot {__version__} is running. Open one of these on the other device:")
    for host, label in hosts or [("<this-mac-ip>", "")]:
        suffix = f"   ({label})" if label else ""
        print(f"  {scheme}://{host}:{server.server_address[1]}{suffix}")
    if any("VPN" in label for _, label in hosts):
        print("! A VPN is active. Corporate VPNs often block connections from the local network;")
        print("  if the other device can't connect, see 'Can't connect' in the README.")
    print(f"Password: {passwords.value}")
    if args.unattended:
        print("! Unattended mode: anyone with the password can control this computer without approval.")
    if scheme == "http":
        print("! Traffic is not encrypted. Use only on networks you trust, or pass --cert/--key for HTTPS.")
    print()

    try:
        run_console(approver, state, on_quit=lambda: None)
    except KeyboardInterrupt:
        pass
    finally:
        print("\nStopping ZeroRoot...")
        state.sessions.revoke_all()
        state.input.release_all()
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
