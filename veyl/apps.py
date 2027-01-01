"""Windows application control using built-in and explicitly registered executables."""
import ctypes
import os
import subprocess
from pathlib import Path
from types import MappingProxyType

from .path_policy import PathDenied
from .permissions import confirm, RiskTier

APPS = MappingProxyType({"notepad": "notepad.exe", "calculator": "calc.exe",
                         "paint": "mspaint.exe", "file explorer": "explorer.exe"})
ALIASES = MappingProxyType({"notes": "notepad", "calc": "calculator",
                            "ms paint": "paint", "explorer": "file explorer"})


def _windows_directory():
    if os.name != "nt":
        raise PathDenied("Application control currently requires Windows.")
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetSystemWindowsDirectoryW(buffer, len(buffer))
    if not 0 < length < len(buffer):
        raise PathDenied("Windows directory unavailable.")
    return Path(buffer.value)


def _executable(name):
    root = _windows_directory()
    path = root / APPS[name] if name == "file explorer" else root / "System32" / APPS[name]
    if not path.is_file():
        raise PathDenied("Supported application is not installed at its expected location.")
    return path


def _require_windows():
    if os.name != "nt":
        raise PathDenied("Application control currently requires Windows.")


def _launch(path):
    return subprocess.Popen([str(path)], executable=str(path), cwd=str(path.parent),
                            shell=False, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _request_close(process):
    """Send ordinary close requests only to visible windows owned by this live process."""
    from ctypes import wintypes

    if os.name != "nt":
        raise PathDenied("Application control currently requires Windows.")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    windows = []

    @callback_type
    def collect(hwnd, _):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == process.pid and user32.IsWindowVisible(hwnd):
            windows.append(hwnd)
        return True

    if not user32.EnumWindows(collect, 0):
        raise PathDenied("Cannot enumerate application windows.")
    count = 0
    for hwnd in windows:
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if process.poll() is None and pid.value == process.pid:
            count += bool(user32.PostMessageW(hwnd, 0x0010, 0, 0))  # WM_CLOSE
    return count


class AppController:
    def __init__(self):
        self.processes = {}
        self.current = None

    def forget(self):
        """Drop the conversational reference without closing any process."""
        self.current = None

    def _name(self, value):
        name = value.strip().casefold()
        if name in {"it", "that app", "this app"}:
            name = self.current
            if name is None:
                raise PathDenied("No current application reference. Specify its name.")
        name = ALIASES.get(name, name)
        if name not in APPS:
            from .app_registry import registered_names
            if name not in registered_names():
                raise PathDenied("Choose a built-in or explicitly registered application.")
        return name

    def list_apps(self):
        lines = []
        for name in APPS:
            try:
                _executable(name)
                status = "available"
            except PathDenied:
                status = "unavailable"
            process = self.processes.get(name)
            if process is not None and process.poll() is None:
                status += "; VEYL-launched process running"
            lines.append(name + ": " + status)
        return "\n".join(lines)

    def resolve_launch(self, value):
        name = self._name(value)
        record = None
        if name in APPS:
            path = _executable(name)
        else:
            _require_windows()
            from .app_registry import registered_app
            record = registered_app(name)
            path = Path(record["path"])
        return name, path, record

    def open(self, value, *, request_user=None, expected=None):
        name, path, record = self.resolve_launch(value)
        if expected is not None and expected != (name, path, record):
            raise PathDenied("Application changed during review.")
        previous = self.processes.get(name)
        if previous is not None and previous.poll() is None:
            self.current = name
            return f"{name} already has a VEYL-launched process."
        plan = {"application": name, "executable": str(path), "arguments": []}
        if record is not None:
            plan["sha256"] = record["fingerprint"]["sha256"]
        if not confirm("open_application", plan,
                       RiskTier.REVERSIBLE_WRITE, request_user=request_user):
            return "Application launch cancelled."
        if record is not None:
            from .app_registry import registered_app
            if registered_app(name) != record:
                raise PathDenied("Application registration changed after approval.")
        elif _executable(name) != path:
            raise PathDenied("Application location changed.")
        process = _launch(path)
        self.processes[name] = process
        self.current = name
        return f"Launch requested: {name}. Windows may hand off to an existing application."

    def close(self, value, *, request_user=None):
        name = self._name(value)
        process = self.processes.get(name)
        # Explorer is a shared shell, not an independently owned app window.
        if name == "file explorer":
            raise PathDenied("Close File Explorer manually.")
        if process is None or process.poll() is not None:
            raise PathDenied("No live VEYL-launched process. Close the application manually.")
        if not confirm("close_application", {"application": name,
                       "note": "Normal close request; the app may prompt to save."},
                       RiskTier.REVERSIBLE_WRITE, request_user=request_user):
            return "Application close cancelled."
        if self.processes.get(name) is not process:
            raise PathDenied("Application process changed after approval.")
        if process.poll() is not None:
            return f"{name} process already exited."
        count = _request_close(process)
        if not count:
            raise PathDenied("No owned visible window could be closed. Close it manually.")
        return f"Close requested for {name}; respond to any save dialog in the app."
