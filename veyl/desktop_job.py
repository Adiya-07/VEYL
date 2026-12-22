"""Single-flight desktop commands and a main-thread confirmation bridge."""
from concurrent.futures import Future
from queue import Empty, Queue
from threading import Thread, get_ident


class DesktopJob:
    def __init__(self):
        self.owner = get_ident()
        self.events = Queue()
        self.busy = False

    def _check_owner(self):
        if get_ident() != self.owner:
            raise RuntimeError("Desktop events must be handled on the UI thread.")

    def start(self, action):
        self._check_owner()
        if self.busy:
            return False
        self.busy = True

        def work():
            try:
                result = action()
            except BaseException as exc:
                self.events.put(("error", exc))
            else:
                self.events.put(("result", result))

        try:
            Thread(target=work, name="veyl-desktop-command").start()
        except Exception:
            self.busy = False
            raise
        return True

    def confirm(self, request, dialog):
        if get_ident() == self.owner:
            return dialog(request)
        future = Future()
        self.events.put(("confirmation", (request, future)))
        return future.result()

    def poll(self, dialog):
        """Call exclusively from Tk's event loop. Return a completion, if any."""
        self._check_owner()
        while True:
            try:
                kind, payload = self.events.get_nowait()
            except Empty:
                return None
            if kind == "confirmation":
                request, future = payload
                try:
                    response = dialog(request)
                except Exception:
                    response = None  # A failed dialog is never approval.
                future.set_result(response)
            else:
                self.busy = False
                return kind, payload
