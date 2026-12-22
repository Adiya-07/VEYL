"""Resolve a visible primary-display window area without activating or capturing it."""
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass

from .app_discovery import _clean
from .path_policy import PathDenied
from .window_control import Target, WindowsBackend

MAX_Z_WINDOWS = 1000


@dataclass(frozen=True)
class WindowArea:
    target: Target
    bounds: tuple[int, int, int, int]
    primary_size: tuple[int, int]

    @property
    def label(self):
        return _clean(self.target.title)


def _overlaps(a, b):
    return max(a[0], b[0]) < min(a[2], b[2]) and max(a[1], b[1]) < min(a[3], b[3])


class WindowOcrBackend(WindowsBackend):
    """Use physical DWM bounds and conservatively check overlapping top-level windows."""
    def __init__(self):
        super().__init__()
        w = self.w
        class MonitorInfo(ctypes.Structure):
            _fields_ = [("cbSize", w.DWORD), ("rcMonitor", w.RECT),
                        ("rcWork", w.RECT), ("dwFlags", w.DWORD)]
        self.monitor_info = MonitorInfo
        self.dwm = ctypes.WinDLL("dwmapi", use_last_error=True)
        self.dwm.DwmGetWindowAttribute.argtypes = [w.HWND, w.DWORD, ctypes.c_void_p, w.DWORD]
        self.dwm.DwmGetWindowAttribute.restype = ctypes.c_long
        for name, args, result in (
            ("IsIconic", [w.HWND], w.BOOL),
            ("GetTopWindow", [w.HWND], w.HWND),
            ("GetWindow", [w.HWND, w.UINT], w.HWND),
            ("MonitorFromPoint", [w.POINT, w.DWORD], w.HANDLE),
            ("GetMonitorInfoW", [w.HANDLE, ctypes.POINTER(MonitorInfo)], w.BOOL),
            ("SetThreadDpiAwarenessContext", [ctypes.c_void_p], ctypes.c_void_p),
        ):
            fn = getattr(self.user, name)
            fn.argtypes, fn.restype = args, result

    @contextmanager
    def _physical_context(self):
        # Per-monitor DPI awareness, scoped to this calling thread only.
        previous = self.user.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        if not previous:
            raise PathDenied("Physical screen coordinates unavailable; try ordinary screen reading.")
        try:
            yield
        finally:
            if not self.user.SetThreadDpiAwarenessContext(previous):
                raise PathDenied("Could not restore window DPI context.")

    def primary_size(self):
        with self._physical_context():
            monitor = self.user.MonitorFromPoint(self.w.POINT(0, 0), 1)
            info = self.monitor_info()
            info.cbSize = ctypes.sizeof(info)
            if not monitor or not self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
                raise PathDenied("Primary monitor geometry unavailable.")
            rect = info.rcMonitor
            if not (info.dwFlags & 1) or rect.left != 0 or rect.top != 0:
                raise PathDenied("Primary monitor origin unavailable.")
            return rect.right, rect.bottom

    def _attribute(self, handle, attribute, value):
        if self.dwm.DwmGetWindowAttribute(handle, attribute, ctypes.byref(value), ctypes.sizeof(value)) != 0:
            raise PathDenied("Window visibility or geometry unavailable.")
        return value

    def visible(self, handle):
        if not self.user.IsWindowVisible(handle) or self.user.IsIconic(handle):
            return False
        # DWMWA_CLOAKED: windows on other virtual desktops, etc.
        return not self._attribute(handle, 14, self.w.DWORD()).value

    def bounds(self, handle):
        rect = self._attribute(handle, 9, self.w.RECT())  # DWMWA_EXTENDED_FRAME_BOUNDS
        return rect.left, rect.top, rect.right, rect.bottom

    def higher_windows(self, handle):
        """Bounded traversal, including untitled overlays."""
        seen = set()
        current = self.user.GetTopWindow(None)
        while current and current != handle:
            if current in seen or len(seen) >= MAX_Z_WINDOWS:
                raise PathDenied("Window stacking order changed or is incomplete.")
            seen.add(current)
            yield current
            current = self.user.GetWindow(current, 2)  # GW_HWNDNEXT
        if current != handle:
            raise PathDenied("Selected window is no longer in desktop stacking order.")


def resolve_window_area(query, backend, *, require_uncovered=False):
    """Resolve exactly one title and verify physical bounds, optionally occlusion."""
    clean = _clean(query)
    if not clean or len(query) > 240:
        raise PathDenied("Specify a window title of at most 240 characters.")
    matches = [row for row in backend.snapshot() if clean.casefold() in _clean(row.title).casefold()]
    if len(matches) != 1:
        raise PathDenied("Choose a unique visible window title; use list running windows to narrow it.")
    target = matches[0]
    if not backend.visible(target.handle):
        raise PathDenied("Selected window is minimized, hidden or cloaked.")
    bounds = backend.bounds(target.handle)
    size = backend.primary_size()
    x1, y1, x2, y2 = bounds
    w, h = size
    if not (0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h):
        raise PathDenied("Move the whole window onto the primary display; no clipped window reading.")
    if require_uncovered:
        for other in backend.higher_windows(target.handle):
            if backend.visible(other):
                other_bounds = backend.bounds(other)
                if other_bounds[2] < other_bounds[0] or other_bounds[3] < other_bounds[1]:
                    raise PathDenied("Overlapping window geometry could not be verified.")
                if _overlaps(bounds, other_bounds):
                    raise PathDenied("Another window overlaps the target. Move VEYL and other windows out of its area.")
    return WindowArea(target, bounds, size)
