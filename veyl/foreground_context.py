"""On-demand foreground window context; no monitoring or persistence."""
import ctypes
import os
from .app_discovery import _clean
from .path_policy import PathDenied
from .window_control import WindowsBackend


def foreground_window(backend=None, foreground=None):
    if backend is None:
        if os.name != "nt":
            raise PathDenied("Foreground context requires Windows.")
        backend = WindowsBackend()
    if foreground is None:
        from ctypes import wintypes
        foreground = backend.user.GetForegroundWindow
        foreground.argtypes = []
        foreground.restype = wintypes.HWND
    handle = foreground()
    if not handle:
        return "No foreground window available."
    rows = [row for row in backend.snapshot() if row.handle == handle]
    if len(rows) != 1 or foreground() != handle:
        return "Foreground window changed or is unavailable; try again."
    row = rows[0]
    return f"Foreground window: {_clean(row.title)} (PID {row.pid}). Read-only context."
