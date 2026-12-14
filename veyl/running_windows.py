"""Read-only snapshot of visible top-level Windows windows."""
from dataclasses import dataclass
import os

from .app_discovery import _clean
from .path_policy import PathDenied

MAX_WINDOWS = 1000


@dataclass(frozen=True)
class RunningWindow:
    title: str
    pid: int


def _windows():
    if os.name != "nt":
        raise PathDenied("Running window discovery requires Windows.")
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user.EnumWindows.restype = wintypes.BOOL
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    user.IsWindowVisible.restype = wintypes.BOOL
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.GetWindowTextW.restype = ctypes.c_int
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetWindowThreadProcessId.restype = wintypes.DWORD
    rows = []
    errors = []

    @callback_type
    def visit(hwnd, _):
        try:
            if user.IsWindowVisible(hwnd):
                buf = ctypes.create_unicode_buffer(512)
                if user.GetWindowTextW(hwnd, buf, len(buf)):
                    pid = wintypes.DWORD()
                    if user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid)) and pid.value:
                        rows.append(RunningWindow(buf.value, pid.value))
            return len(rows) <= MAX_WINDOWS
        except Exception as exc:
            errors.append(exc)
            return False

    ok = user.EnumWindows(visit, 0)
    if errors:
        raise RuntimeError("Window enumeration failed.") from errors[0]
    if not ok and len(rows) <= MAX_WINDOWS:
        raise OSError("Window enumeration failed.")
    return rows


def discover_windows(provider=None):
    rows = (provider or _windows)()
    found = set()
    incomplete = False
    for index, row in enumerate(rows):
        if index >= MAX_WINDOWS:
            incomplete = True
            break
        title = _clean(row.title)
        if title and type(row.pid) is int and row.pid > 0:
            found.add(RunningWindow(title, row.pid))
    return tuple(sorted(found, key=lambda x: (x.title.casefold(), x.pid, x.title))), incomplete


def format_windows(snapshot, query=None):
    rows, incomplete = snapshot
    if query is not None:
        query = _clean(query).casefold()
        if not query:
            raise PathDenied("Specify a window title.")
        rows = tuple(row for row in rows if query in row.title.casefold())
    header = f"{len(rows)} matching visible windows. Read-only snapshot; not launch approval."
    if incomplete:
        header += " Snapshot may be incomplete."
    lines = [f"{row.title} (PID {row.pid})" for row in rows[:100]]
    if len(rows) > 100:
        lines.append("Showing first 100; use find window NAME to narrow results.")
    return "\n".join([header, *lines])
