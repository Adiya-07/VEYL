"""Headless checks for the actual desktop command/approval bridge."""
from threading import Event, get_ident
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from veyl.desktop_job import DesktopJob
from veyl.permissions import RiskTier, confirm
from veyl.window import VeylWindow


def await_completion(job, dialog):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        completion = job.poll(dialog)
        if completion is not None:
            return completion
        sleep(.005)
    raise AssertionError("Desktop worker did not complete")


class DesktopJobTests(unittest.TestCase):
    def test_nonblocking_and_single_flight(self):
        job = DesktopJob()
        started, release = Event(), Event()
        owner = get_ident()

        def command():
            started.set()
            release.wait(3)
            return get_ident()

        try:
            self.assertTrue(job.start(command))
            self.assertTrue(started.wait(2))
            self.assertTrue(job.busy)
            self.assertFalse(job.start(Mock()))
            self.assertIsNone(job.poll(Mock()))
        finally:
            release.set()
        kind, worker = await_completion(job, Mock())
        self.assertEqual(kind, "result")
        self.assertNotEqual(worker, owner)
        self.assertFalse(job.busy)
        self.assertTrue(job.start(lambda: "next"))
        self.assertEqual(await_completion(job, Mock()), ("result", "next"))

    def test_confirmation_runs_on_main_thread_and_keeps_typed_delete_rules(self):
        owner = get_ident()
        for response, expected in ((None, False), ("y", False), ("delete_file", True)):
            with self.subTest(response=response):
                job = DesktopJob()
                dialog = Mock()
                def respond(request):
                    self.assertEqual(get_ident(), owner)
                    self.assertTrue(job.busy)
                    self.assertEqual(request.tier, RiskTier.DESTRUCTIVE)
                    return response
                dialog.side_effect = respond
                job.start(lambda: confirm("delete_file", {"path": "/test"}, RiskTier.DESTRUCTIVE,
                                           request_user=lambda request: job.confirm(request, dialog)))
                self.assertEqual(await_completion(job, dialog), ("result", expected))
                dialog.assert_called_once()

    def test_confirmation_failure_refuses_and_worker_failure_recovers(self):
        job = DesktopJob()
        dialog = Mock(side_effect=RuntimeError("dialog failed"))
        job.start(lambda: confirm("copy_file", {}, RiskTier.REVERSIBLE_WRITE,
                                  request_user=lambda request: job.confirm(request, dialog)))
        self.assertEqual(await_completion(job, dialog), ("result", False))
        job.start(Mock(side_effect=ValueError("failed")))
        kind, result = await_completion(job, dialog)
        self.assertEqual(kind, "error")
        self.assertEqual(str(result), "failed")
        self.assertFalse(job.busy)
        self.assertTrue(job.start(lambda: "recovered"))
        self.assertEqual(await_completion(job, dialog), ("result", "recovered"))

    def test_direct_confirmation_does_not_queue(self):
        job = DesktopJob()
        dialog = Mock(return_value="y")
        request = object()
        self.assertEqual(job.confirm(request, dialog), "y")
        dialog.assert_called_once_with(request)
        self.assertIsNone(job.poll(dialog))

    def test_close_does_not_claim_to_cancel_active_command(self):
        gui = SimpleNamespace(root=Mock(), job=SimpleNamespace(busy=True))
        with patch("veyl.window.messagebox.showinfo") as notice:
            VeylWindow.close(gui)
        notice.assert_called_once()
        gui.root.destroy.assert_not_called()
        gui.job.busy = False
        VeylWindow.close(gui)
        gui.root.destroy.assert_called_once()

    def test_gui_submit_disables_inputs_and_restores_them_on_completion(self):
        gui = VeylWindow.__new__(VeylWindow)
        gui.root, gui.entry, gui.results, gui.status = Mock(), Mock(), Mock(), Mock()
        gui.root.winfo_children.return_value = []
        gui.entry.get.return_value = "long request"
        gui.buttons = [Mock(), Mock()]
        gui.job = DesktopJob()
        started, release = Event(), Event()
        def run(text):
            started.set()
            release.wait(3)
            return "done"
        gui.run = Mock(side_effect=run)
        try:
            gui.submit()
            self.assertTrue(started.wait(2))
            gui.entry.configure.assert_called_with(state="disabled")
            gui.results.insert.assert_called_with("end", "You: long request\n")
            for button in gui.buttons:
                button.configure.assert_called_with(state="disabled")
            gui.submit()
            gui.run.assert_called_once_with("long request")
        finally:
            release.set()
        deadline = monotonic() + 3
        while gui.job.busy and monotonic() < deadline:
            gui.poll_job()
            sleep(.005)
        self.assertFalse(gui.job.busy)
        gui.results.insert.assert_called_with("end", "done\n\n")
        gui.entry.configure.assert_called_with(state="normal")
        for button in gui.buttons:
            button.configure.assert_called_with(state="normal")

    def test_sensitive_gui_confirmation_is_bridged_with_warning(self):
        gui = VeylWindow.__new__(VeylWindow)
        gui.root = Mock()
        gui.job = DesktopJob()
        owner = get_ident()
        def reject(title, detail, **kwargs):
            self.assertEqual(get_ident(), owner)
            self.assertIn("private visible text", detail)
            self.assertIn("primary display", detail)
            return False
        with patch("veyl.window.messagebox.askyesno", side_effect=reject) as dialog:
            gui.job.start(lambda: confirm("read_screen", {"scope": "primary display"},
                                           RiskTier.SENSITIVE_READ, request_user=gui.confirm))
            self.assertEqual(await_completion(gui.job, gui.show_confirmation), ("result", False))
            dialog.assert_called_once()

    def test_gui_history_uses_local_read_only_view_and_discards_pending_approval(self):
        gui = VeylWindow.__new__(VeylWindow)
        gui.context = Mock()
        gui.planner = Mock()
        gui.window_session = Mock()
        gui.apps = Mock()
        with patch("veyl.window.history_text", return_value="local history"):
            self.assertEqual(gui.run("history"), "local history")
        gui.context.handle.assert_not_called()
        gui.planner.understand.assert_not_called()
        self.assertIsNone(gui.context.workflow)
        self.assertIsNone(gui.context.file_choice)
