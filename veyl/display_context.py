"""On-demand display inventory without capturing screen content."""
import ctypes
import os
from .path_policy import PathDenied


def native_displays():
    if os.name != "nt":
        raise PathDenied("Display discovery requires Windows.")
    from ctypes import wintypes as w
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(w.BOOL, w.HANDLE, w.HDC, ctypes.POINTER(w.RECT), w.LPARAM)
    rows = []
    @callback
    def visit(handle, dc, rect, data):
        r = rect.contents
        rows.append((r.left, r.top, r.right, r.bottom))
        return len(rows) <= 64
    user.EnumDisplayMonitors.argtypes = [w.HDC, ctypes.POINTER(w.RECT), callback, w.LPARAM]
    user.EnumDisplayMonitors.restype = w.BOOL
    if not user.EnumDisplayMonitors(None, None, visit, 0):
        raise PathDenied("Display enumeration incomplete.")
    return rows


def display_inventory(provider=None):
    rows = list((provider or native_displays)())
    if len(rows) > 64:
        raise PathDenied("Display inventory exceeds limit.")
    if not rows:
        return "No displays detected."
    lines = [f"Detected displays: {len(rows)} (DPI-dependent coordinates)."]
    for index, (left, top, right, bottom) in enumerate(sorted(rows), 1):
        if right <= left or bottom <= top:
            raise PathDenied("Invalid display bounds.")
        lines.append(f"Display {index}: {right-left} x {bottom-top}, origin ({left}, {top})")
    return "\n".join(lines)
