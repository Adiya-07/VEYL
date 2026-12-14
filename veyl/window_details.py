"""Read-only window geometry and state, without screen capture."""
import ctypes
from .window_control import WindowsBackend
from .app_discovery import _clean
from .path_policy import PathDenied


def _details(backend, target):
    w = backend.w
    user = backend.user
    rect = w.RECT()
    user.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
    user.GetWindowRect.restype = w.BOOL
    for name in ("IsIconic", "IsZoomed"):
        fn = getattr(user, name)
        fn.argtypes = [w.HWND]
        fn.restype = w.BOOL
    if not user.GetWindowRect(target.handle, ctypes.byref(rect)):
        raise PathDenied("Window bounds unavailable.")
    state = "minimized" if user.IsIconic(target.handle) else (
        "maximized" if user.IsZoomed(target.handle) else "normal")
    return state, (rect.left, rect.top, rect.right, rect.bottom)


def inspect_window(query, backend=None, details=None, *, expected=None):
    query = _clean(query).casefold()
    if not query:
        raise PathDenied("Specify a window title.")
    backend = backend if backend is not None else WindowsBackend()
    details = details if details is not None else _details

    def matches():
        return [row for row in backend.snapshot() if query in _clean(row.title).casefold()]

    rows = matches()
    if len(rows) != 1:
        raise PathDenied("Choose a unique visible window title.")
    target = rows[0]
    if expected is not None and target != expected:
        raise PathDenied("Remembered window identity changed.")
    state, (left, top, right, bottom) = details(backend, target)
    if matches() != [target]:
        raise PathDenied("Window identity changed; try again.")
    if right < left or bottom < top:
        raise PathDenied("Invalid window bounds.")
    return (f"Window: {_clean(target.title)} (PID {target.pid}); state: {state}; "
            f"bounds: ({left}, {top}) to ({right}, {bottom}); "
            f"size: {right-left} x {bottom-top}. Read-only; DPI-dependent coordinates.")
