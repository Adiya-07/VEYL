"""Explicit, ephemeral window references; never written to disk."""
from time import monotonic

from .app_discovery import _clean
from .path_policy import PathDenied
from .window_control import WindowsBackend, control_window
from .window_details import inspect_window


class WindowSession:
    TTL = 120

    def __init__(self, *, clock=monotonic, backend_factory=WindowsBackend):
        self.clock = clock
        self.backend_factory = backend_factory
        self.clear()

    def clear(self):
        self.target = None
        self.expires = 0

    def remember(self, query):
        self.clear()
        query = _clean(query).casefold()
        if not query:
            raise PathDenied("Specify a window title.")
        rows = [row for row in self.backend_factory().snapshot()
                if query in _clean(row.title).casefold()]
        if len(rows) != 1:
            raise PathDenied("Choose a unique visible window title.")
        self.target = rows[0]
        self.expires = self.clock() + self.TTL
        return f"Remembered window: {_clean(self.target.title)} (PID {self.target.pid}); expires in two minutes."

    def follow(self, action, *, request_user=None):
        if self.target is None or self.clock() >= self.expires:
            self.clear()
            raise PathDenied("No current remembered window. Say 'remember window NAME'.")
        target = self.target
        expires = self.expires

        def validate():
            if self.target is not target or self.expires != expires or self.clock() >= expires:
                raise PathDenied("Remembered window expired or was cleared; no action taken.")

        try:
            backend = self.backend_factory()
            query = _clean(target.title)
            if action == "inspect":
                result = inspect_window(query, backend=backend, expected=target)
                validate()
                return result
            return control_window(action, query, backend=backend, expected=target,
                                  request_user=request_user, validate=validate)
        except (OSError, ValueError, RuntimeError, KeyboardInterrupt, EOFError):
            self.clear()
            raise
