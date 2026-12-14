"""Approved window state changes, with fresh target checks."""
import ctypes
import os
from dataclasses import dataclass

from .path_policy import PathDenied
from .permissions import confirm, RiskTier
from .app_discovery import _clean


@dataclass(frozen=True)
class Target:
    handle: int
    pid: int
    thread: int
    title: str


class WindowsBackend:
    def __init__(self):
        if os.name != "nt":
            raise PathDenied("Window control requires Windows.")
        from ctypes import wintypes as w
        self.w = w
        self.user = ctypes.WinDLL("user32", use_last_error=True)
        self.callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        for name, args, result in (
            ("EnumWindows", [self.callback, w.LPARAM], w.BOOL),
            ("IsWindowVisible", [w.HWND], w.BOOL),
            ("GetWindowTextW", [w.HWND, w.LPWSTR, ctypes.c_int], ctypes.c_int),
            ("GetWindowThreadProcessId", [w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD),
            ("ShowWindowAsync", [w.HWND, ctypes.c_int], w.BOOL),
            ("SetForegroundWindow", [w.HWND], w.BOOL),
        ):
            fn = getattr(self.user, name)
            fn.argtypes, fn.restype = args, result

    def snapshot(self):
        rows = []
        errors = []
        @self.callback
        def visit(handle, _):
            try:
                if self.user.IsWindowVisible(handle):
                    buf = ctypes.create_unicode_buffer(512)
                    pid = self.w.DWORD()
                    thread = self.user.GetWindowThreadProcessId(handle, ctypes.byref(pid))
                    if thread and pid.value and self.user.GetWindowTextW(handle, buf, len(buf)):
                        rows.append(Target(handle, pid.value, thread, buf.value))
                return len(rows) <= 1000
            except Exception as exc:
                errors.append(exc)
                return False
        if not self.user.EnumWindows(visit, 0) or errors:
            raise PathDenied("Window enumeration incomplete; no action taken.")
        return rows

    def apply(self, action, target):
        if action == "focus":
            return bool(self.user.SetForegroundWindow(target.handle))
        return bool(self.user.ShowWindowAsync(target.handle,
                    {"minimize": 6, "maximize": 3, "restore": 9}[action]))


def control_window(action, query, *, request_user=None, backend=None, expected=None, validate=None):
    if action not in {"focus", "minimize", "maximize", "restore"}:
        raise PathDenied("Unsupported window action.")
    query = _clean(query).casefold()
    if not query:
        raise PathDenied("Specify a window title.")
    backend = backend if backend is not None else WindowsBackend()
    def matches():
        return [row for row in backend.snapshot() if query in _clean(row.title).casefold()]
    candidates = matches()
    if len(candidates) != 1:
        raise PathDenied("Choose a unique window title; no action taken.")
    target = candidates[0]
    if expected is not None and target != expected:
        raise PathDenied("Remembered window identity changed; no action taken.")
    if validate is not None:
        validate()
    if not confirm("control_window", {"action": action, "title": _clean(target.title),
                   "pid": target.pid}, RiskTier.REVERSIBLE_WRITE, request_user=request_user):
        return "Window action cancelled."
    if matches() != [target]:
        raise PathDenied("Window identity changed after approval.")
    if validate is not None:
        validate()
    if not backend.apply(action, target):
        return "Windows did not accept the window action."
    return f"Window {action} requested: {_clean(target.title)}."
