"""Screen capture and input injection on macOS using only system frameworks via ctypes."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from ctypes import (
    POINTER,
    Structure,
    c_bool,
    c_byte,
    c_double,
    c_int32,
    c_int64,
    c_long,
    c_size_t,
    c_uint16,
    c_uint32,
    c_uint64,
    c_void_p,
)

from .keymap import MODIFIER_FLAGS, RETURN_KEYCODE

if sys.platform != "darwin":
    raise ImportError("zeroroot.macos only works on macOS")

_CF = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
_CG = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
_IIO = ctypes.CDLL("/System/Library/Frameworks/ImageIO.framework/ImageIO")


class CGPoint(Structure):
    _fields_ = [("x", c_double), ("y", c_double)]


class CGSize(Structure):
    _fields_ = [("width", c_double), ("height", c_double)]


class CGRect(Structure):
    _fields_ = [("origin", CGPoint), ("size", CGSize)]


def _fn(lib, name, restype, *argtypes):
    func = getattr(lib, name)
    func.restype = restype
    func.argtypes = list(argtypes)
    return func


# CoreFoundation
CFRelease = _fn(_CF, "CFRelease", None, c_void_p)
CFDataCreateMutable = _fn(_CF, "CFDataCreateMutable", c_void_p, c_void_p, c_long)
CFDataGetLength = _fn(_CF, "CFDataGetLength", c_long, c_void_p)
CFDataGetBytePtr = _fn(_CF, "CFDataGetBytePtr", c_void_p, c_void_p)
CFStringCreateWithCString = _fn(_CF, "CFStringCreateWithCString", c_void_p, c_void_p, ctypes.c_char_p, c_uint32)
CFNumberCreate = _fn(_CF, "CFNumberCreate", c_void_p, c_void_p, c_long, c_void_p)
CFDictionaryCreate = _fn(
    _CF, "CFDictionaryCreate", c_void_p, c_void_p, POINTER(c_void_p), POINTER(c_void_p), c_long, c_void_p, c_void_p
)
_kCFStringEncodingUTF8 = 0x08000100
_kCFNumberSInt64Type = 4
_kCFNumberFloat64Type = 6
_kCFTypeDictionaryKeyCallBacks = ctypes.addressof(c_byte.in_dll(_CF, "kCFTypeDictionaryKeyCallBacks"))
_kCFTypeDictionaryValueCallBacks = ctypes.addressof(c_byte.in_dll(_CF, "kCFTypeDictionaryValueCallBacks"))

# CoreGraphics: displays, images and permissions
CGMainDisplayID = _fn(_CG, "CGMainDisplayID", c_uint32)
CGDisplayBounds = _fn(_CG, "CGDisplayBounds", CGRect, c_uint32)
# Deprecated in favour of ScreenCaptureKit, but still functional and callable without Objective-C.
CGDisplayCreateImage = _fn(_CG, "CGDisplayCreateImage", c_void_p, c_uint32)
CGImageRelease = _fn(_CG, "CGImageRelease", None, c_void_p)
CGPreflightScreenCaptureAccess = _fn(_CG, "CGPreflightScreenCaptureAccess", c_bool)
CGRequestScreenCaptureAccess = _fn(_CG, "CGRequestScreenCaptureAccess", c_bool)
CGPreflightPostEventAccess = _fn(_CG, "CGPreflightPostEventAccess", c_bool)
CGRequestPostEventAccess = _fn(_CG, "CGRequestPostEventAccess", c_bool)

# CoreGraphics: events
CGEventCreateMouseEvent = _fn(_CG, "CGEventCreateMouseEvent", c_void_p, c_void_p, c_uint32, CGPoint, c_uint32)
CGEventCreateKeyboardEvent = _fn(_CG, "CGEventCreateKeyboardEvent", c_void_p, c_void_p, c_uint16, c_bool)
CGEventCreateScrollWheelEvent2 = _fn(
    _CG, "CGEventCreateScrollWheelEvent2", c_void_p, c_void_p, c_uint32, c_uint32, c_int32, c_int32, c_int32
)
CGEventKeyboardSetUnicodeString = _fn(_CG, "CGEventKeyboardSetUnicodeString", None, c_void_p, c_long, POINTER(c_uint16))
CGEventSetFlags = _fn(_CG, "CGEventSetFlags", None, c_void_p, c_uint64)
CGEventSetIntegerValueField = _fn(_CG, "CGEventSetIntegerValueField", None, c_void_p, c_uint32, c_int64)
CGEventPost = _fn(_CG, "CGEventPost", None, c_uint32, c_void_p)

# ImageIO
CGImageDestinationCreateWithData = _fn(
    _IIO, "CGImageDestinationCreateWithData", c_void_p, c_void_p, c_void_p, c_size_t, c_void_p
)
CGImageDestinationAddImage = _fn(_IIO, "CGImageDestinationAddImage", None, c_void_p, c_void_p, c_void_p)
CGImageDestinationFinalize = _fn(_IIO, "CGImageDestinationFinalize", c_bool, c_void_p)
_kQuality = c_void_p.in_dll(_IIO, "kCGImageDestinationLossyCompressionQuality").value
_kMaxPixelSize = c_void_p.in_dll(_IIO, "kCGImageDestinationImageMaxPixelSize").value

_kCGHIDEventTap = 0
_kCGScrollEventUnitPixel = 0
_kCGMouseEventClickState = 1

_BUTTONS = {
    # name: (CGMouseButton, down type, up type, dragged type)
    "left": (0, 1, 2, 6),
    "right": (1, 3, 4, 7),
    "middle": (2, 25, 26, 27),
}
_MOUSE_MOVED = 5
_DOUBLE_CLICK_SECONDS = 0.4
_DOUBLE_CLICK_DISTANCE = 6.0
_UNICODE_CHUNK = 20


def _cfstring(text: str) -> int:
    return CFStringCreateWithCString(None, text.encode("utf-8"), _kCFStringEncodingUTF8)


def _cfnumber(value, number_type) -> int:
    raw = c_double(value) if number_type == _kCFNumberFloat64Type else c_int64(value)
    return CFNumberCreate(None, number_type, ctypes.byref(raw))


def _flags(mods) -> int:
    flags = 0
    for mod in mods:
        flags |= MODIFIER_FLAGS[mod]
    return flags


def has_screen_capture_access() -> bool:
    return bool(CGPreflightScreenCaptureAccess())


def request_screen_capture_access() -> bool:
    return bool(CGRequestScreenCaptureAccess())


def has_input_access() -> bool:
    return bool(CGPreflightPostEventAccess())


def request_input_access() -> bool:
    return bool(CGRequestPostEventAccess())


class MacDisplay:
    """Captures the main display as JPEG bytes."""

    def __init__(self, quality: float = 0.6, max_pixel_size: int = 1600):
        self.display_id = CGMainDisplayID()
        self._jpeg_type = _cfstring("public.jpeg")
        quality_num = _cfnumber(quality, _kCFNumberFloat64Type)
        size_num = _cfnumber(max_pixel_size, _kCFNumberSInt64Type)
        keys = (c_void_p * 2)(_kQuality, _kMaxPixelSize)
        values = (c_void_p * 2)(quality_num, size_num)
        self._options = CFDictionaryCreate(
            None, keys, values, 2, _kCFTypeDictionaryKeyCallBacks, _kCFTypeDictionaryValueCallBacks
        )
        CFRelease(quality_num)
        CFRelease(size_num)

    def bounds(self) -> tuple[float, float, float, float]:
        rect = CGDisplayBounds(self.display_id)
        return rect.origin.x, rect.origin.y, rect.size.width, rect.size.height

    def capture_jpeg(self) -> bytes | None:
        image = CGDisplayCreateImage(self.display_id)
        if not image:
            return None
        data = CFDataCreateMutable(None, 0)
        dest = CGImageDestinationCreateWithData(data, self._jpeg_type, 1, None)
        try:
            if not dest:
                return None
            CGImageDestinationAddImage(dest, image, self._options)
            if not CGImageDestinationFinalize(dest):
                return None
            return ctypes.string_at(CFDataGetBytePtr(data), CFDataGetLength(data))
        finally:
            if dest:
                CFRelease(dest)
            CFRelease(data)
            CGImageRelease(image)


class MacInput:
    """Injects mouse, scroll and keyboard events into the main display."""

    def __init__(self, display: MacDisplay):
        self._display = display
        self._lock = threading.Lock()
        self._held: set[str] = set()
        self._last_down: tuple[str, float, float, float] | None = None
        self._last_pos = (0.5, 0.5)
        self._click_count = 1

    def _point(self, nx: float, ny: float) -> CGPoint:
        self._last_pos = (nx, ny)
        x, y, w, h = self._display.bounds()
        # Keep the pointer strictly inside the display so events at the edge are not dropped.
        return CGPoint(x + min(nx * w, w - 1), y + min(ny * h, h - 1))

    def _post(self, event, mods=()) -> None:
        if not event:
            return
        CGEventSetFlags(event, _flags(mods))
        CGEventPost(_kCGHIDEventTap, event)
        CFRelease(event)

    def move(self, nx: float, ny: float, mods=()) -> None:
        with self._lock:
            point = self._point(nx, ny)
            held = [name for name in ("left", "right", "middle") if name in self._held]
            if held:
                cg_button, _, _, dragged = _BUTTONS[held[0]]
                event = CGEventCreateMouseEvent(None, dragged, point, cg_button)
            else:
                event = CGEventCreateMouseEvent(None, _MOUSE_MOVED, point, 0)
            self._post(event, mods)

    def button(self, button: str, down: bool, nx: float, ny: float, mods=()) -> None:
        with self._lock:
            point = self._point(nx, ny)
            cg_button, down_type, up_type, _ = _BUTTONS[button]
            if down:
                now = time.monotonic()
                last = self._last_down
                repeat = (
                    last is not None
                    and last[0] == button
                    and now - last[1] < _DOUBLE_CLICK_SECONDS
                    and abs(point.x - last[2]) < _DOUBLE_CLICK_DISTANCE
                    and abs(point.y - last[3]) < _DOUBLE_CLICK_DISTANCE
                )
                self._click_count = min(self._click_count + 1, 3) if repeat else 1
                self._last_down = (button, now, point.x, point.y)
                self._held.add(button)
            elif button in self._held:
                self._held.discard(button)
            else:
                return
            event = CGEventCreateMouseEvent(None, down_type if down else up_type, point, cg_button)
            if event:
                CGEventSetIntegerValueField(event, _kCGMouseEventClickState, self._click_count)
            self._post(event, mods)

    def scroll(self, dx: int, dy: int) -> None:
        with self._lock:
            self._post(CGEventCreateScrollWheelEvent2(None, _kCGScrollEventUnitPixel, 2, dy, dx, 0))

    def key(self, keycode: int, down: bool, mods=()) -> None:
        with self._lock:
            self._post(CGEventCreateKeyboardEvent(None, keycode, down), mods)

    def type_text(self, text: str) -> None:
        with self._lock:
            for index, line in enumerate(text.split("\n")):
                if index:
                    self._post(CGEventCreateKeyboardEvent(None, RETURN_KEYCODE, True))
                    self._post(CGEventCreateKeyboardEvent(None, RETURN_KEYCODE, False))
                for chunk in _utf16_chunks(line):
                    buffer = (c_uint16 * len(chunk))(*chunk)
                    for down in (True, False):
                        event = CGEventCreateKeyboardEvent(None, 0, down)
                        if event:
                            CGEventKeyboardSetUnicodeString(event, len(chunk), buffer)
                        self._post(event)

    def release_all(self) -> None:
        """Release any mouse buttons a disconnected viewer left pressed."""
        for button in list(self._held):
            self.button(button, False, *self._last_pos)


def _utf16_chunks(text: str):
    chunk: list[int] = []
    for char in text:
        encoded = char.encode("utf-16-le")
        units = [int.from_bytes(encoded[i : i + 2], "little") for i in range(0, len(encoded), 2)]
        if len(chunk) + len(units) > _UNICODE_CHUNK:
            yield chunk
            chunk = []
        chunk.extend(units)
    if chunk:
        yield chunk
