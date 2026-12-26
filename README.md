# ZeroRoot

Control a Mac from any web browser on the same network: a phone, tablet or another computer. You get the live screen, mouse, touch gestures, keyboard and shortcuts.

Everything uses the Python standard library and built-in macOS frameworks (through `ctypes`). There's no `pip install`, no Homebrew and no external command-line tools.

## Requirements

- macOS (Apple Silicon or Intel)
- Python 3.10 or newer
- The other device must be on the same network

## Run it

```bash
python3 -m zeroroot
```

ZeroRoot prints the addresses to open and a one-time password:

```
ZeroRoot 0.1.0 is running. Open one of these on the other device:
  http://192.168.1.20:8765   (en0)
Password: k7mp3xr9ab
```

On the other device, open the address and enter the password. The Mac's terminal then asks you to approve the connection:

```
>>> 'Alex's iPhone' at 192.168.1.31 wants to control this computer. Allow? [y/N]
```

Requests that aren't answered within 60 seconds are denied.

### Grant macOS permissions (one time)

The first time you run it, macOS asks for two permissions for your terminal app (Terminal, iTerm, VS Code and so on). Grant both in **System Settings → Privacy & Security**, then restart ZeroRoot:

| Permission | Needed for | Without it |
|---|---|---|
| **Screen Recording** | Showing the screen | Viewers only see the desktop background |
| **Accessibility** | Mouse and keyboard control | Input is ignored |

While the screen is being captured, macOS shows its own screen-recording indicator in the menu bar.

### Host console commands

Type these in the terminal where ZeroRoot is running:

| Command | Effect |
|---|---|
| `status` | List connected viewers |
| `kick` | Disconnect everyone |
| `password` | Generate a new password and disconnect everyone |
| `quit` | Stop ZeroRoot (Ctrl+C also works) |

## Using the viewer

| Action | Mouse / keyboard | Touch screen |
|---|---|---|
| Click | Click | Tap |
| Right-click | Right-click, or the **Right-click** button then click | Long-press, or the **Right-click** button then tap |
| Drag | Click and drag | Touch, move, then lift |
| Scroll | Mouse wheel or trackpad | Two-finger drag |
| Type | Type normally | **Keyboard** button |
| Paste text | **Type text to send** box | Same |
| Shortcuts the browser keeps for itself (⌘Tab, ⌘W, ⌘Q…) | **Shortcuts…** menu | Same |

Keys are sent by their physical position, so the Mac's own keyboard layout decides which character appears. When controlling from Windows or Linux, tick **Ctrl→⌘** so Ctrl+C acts as ⌘C.

## Can't connect

If the other device can't open any of the printed addresses:

1. **Use the right address.** Pick the one on your Wi-Fi or Ethernet interface (usually `en0`). Addresses marked "VPN tunnel" belong to a VPN and normally can't be reached from the local network. The other device must be on the same network as the Mac.
2. **Check the macOS firewall.** In System Settings → Network → Firewall → Options, allow incoming connections for Python, or turn the firewall off while testing. When you first start ZeroRoot, macOS may ask whether Python should accept incoming connections; choose Allow.
3. **Check the VPN.** Corporate VPNs (GlobalProtect, Cisco AnyConnect, Zscaler and similar) often block all traffic from the local network while connected. Disconnect the VPN, if your company allows it, and try again.
4. **Check the network.** Office and guest Wi-Fi networks often isolate devices from each other ("client isolation"). Try a home network or a phone hotspot.

To test reachability from the other device, run `curl http://<mac-ip>:8765/` (macOS, Linux or Windows 10+). A timeout means something on the path is blocking the connection; any HTTP response means ZeroRoot is reachable.

## Can see the screen but can't control it

The viewer shows a yellow "View only" notice when the Mac rejects input. macOS only allows programs with the **Accessibility** permission to send mouse and keyboard events.

1. Open System Settings → Privacy & Security → Accessibility.
2. Turn on the app you started ZeroRoot from: Terminal, iTerm or Visual Studio Code. If it's missing, click **+** and add it. If it's already on, turn it off and on again, or remove it with **−** and add it back. macOS sometimes keeps a stale entry after an app updates.
3. If it still doesn't work, also add Python itself. ZeroRoot prints its path at startup when the permission is missing.
4. Quit and restart ZeroRoot (fully quit the terminal app with ⌘Q if needed).

On company-managed Macs, IT can block Accessibility through device management. If the switch is greyed out or turns itself off, you'll need IT to allow it.

## Options

```
python3 -m zeroroot [--host HOST] [--port PORT] [--fps FPS] [--quality Q]
                      [--max-size PIXELS] [--cert CERT --key KEY] [--unattended]
```

| Option | Default | Meaning |
|---|---|---|
| `--host` | `0.0.0.0` | Address to listen on. All network interfaces by default. |
| `--port` | `8765` | Port to listen on |
| `--fps` | `10` | Maximum frames per second (1 to 60) |
| `--quality` | `0.6` | JPEG quality (0.1 to 1.0). Lower uses less bandwidth. |
| `--max-size` | `1600` | Longest side of streamed frames in pixels |
| `--cert`, `--key` | none | Serve over HTTPS with your own PEM certificate and key |
| `--unattended` | off | Skip approval: anyone with the password can connect |

To choose your own password instead of a random one, set the `ZEROROOT_PASSWORD` environment variable (at least 8 characters). It isn't a command-line option, so it doesn't appear in the process list.

## Security

- **Password plus approval.** A viewer needs the password, and the person at the Mac must approve each connection unless you use `--unattended`.
- **Limits on guessing.**
  - After 5 wrong passwords, an address is locked out for 30 seconds, and the lockout doubles each time it happens again.
  - Overall, no more than 20 wrong attempts a minute are allowed across all addresses.
- **Sessions:**
  - Sessions use random tokens in an HttpOnly, SameSite=Strict cookie.
  - Each session is tied to the address of the device that logged in.
  - A session ends after 10 minutes of inactivity, or after 8 hours in any case.
- **Protection from other websites.**
  - The server rejects requests coming from other websites.
  - It sends a strict Content Security Policy and forbids the viewer from being embedded in another page.
- **Strict input checking.** The server accepts only known mouse, keyboard and text events, within fixed limits. Nothing a viewer sends can run commands.
- **Unencrypted by default.** Plain HTTP means someone on the same network could watch the screen and take over the session. Use it only on networks you trust, or pass `--cert`/`--key` for HTTPS.
- **Local network only.** Don't expose the port to the internet, for example through router port forwarding.

Only run ZeroRoot on computers you own or are allowed to control. Check your organisation's policy before running it on a work machine.

## Limitations

- **Main display only:** viewers see and control only the Mac's main display.
- **Older capture method:** it uses the CoreGraphics screen-capture API. Apple has deprecated it in favour of ScreenCaptureKit, but it still works.
- **No audio, clipboard sync or file transfer.**
- **No internet relay:** it doesn't connect across the internet the way TeamViewer and AnyDesk do through their own servers.

## Development

```bash
python3 -m unittest discover -s tests
```

The tests use fake screen and input backends, so they don't touch your real screen or input.
