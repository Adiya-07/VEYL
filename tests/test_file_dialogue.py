"""Regression coverage for stem matching and safe clarification."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from veyl.path_policy import AccessPolicy, PathDenied
from veyl.resolver import AmbiguousFile, resolve_unique
from veyl.session import SessionContext
from veyl.semantic import run_local_intent
from veyl.language import run_file_intent
from veyl.pdf_commands import run_pdf_command
from veyl.conversion_commands import run_conversion_command
from veyl.image_commands import run_image_command
from veyl.media_commands import run_media_command
from veyl.archive_commands import run_archive_command
from veyl.nlu import parse_intent
from veyl.app_commands import run_app_command


class FileDialogueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.policy = AccessPolicy({str(self.root): "read_write"})
        self.execute = Mock(return_value={"result": "ok"})
        self.session = SessionContext(executor=self.execute)
        self.pdf = self.root / "report.pdf"
        self.txt = self.root / "report.txt"
        self.pdf.write_text("pdf")
        self.txt.write_text("text")
        for module in ("session", "language", "semantic", "pdf_commands", "image_commands",
                       "media_commands", "archive_commands", "conversion_commands"):
            p = patch(f"veyl.{module}.AccessPolicy.load", return_value=self.policy)
            p.start()
            self.addCleanup(p.stop)

    def local(self, text):
        return run_local_intent(text, Mock(), self.policy, self.root,
                                self.execute, self.session)

    def test_unique_stem_nested_case_and_explicit_parent(self):
        self.txt.unlink()
        folder = self.root / "nested"
        folder.mkdir()
        dest = folder / "REPORT.PDF"
        self.pdf.rename(dest)
        self.assertEqual(resolve_unique("report", self.policy, self.root), dest)
        self.assertEqual(resolve_unique(str(folder / "report"), self.policy, self.root), dest)
        self.assertEqual(self.local("please rename report to final"), "ok")
        self.execute.assert_called_once_with("rename_file", {"source": str(dest), "new_name": "final.PDF"})

    def test_same_stem_asks_and_extension_reply_resumes(self):
        self.assertIn("Which file", self.local("rename report to final"))
        self.execute.assert_not_called()
        self.assertEqual(self.session.handle("the PDF one"), "ok")
        self.execute.assert_called_once_with("rename_file", {"source": str(self.pdf), "new_name": "final.pdf"})
        self.assertIsNone(self.session.handle("pdf"))

    def test_legacy_parser_clarifies(self):
        with patch("veyl.language.DEFAULT_WORKSPACE", self.root):
            self.assertIn("Which file", run_file_intent("rename report to final", self.execute, self.session))
            self.assertEqual(self.session.handle("txt"), "ok")
        self.execute.assert_called_once_with("rename_file", {"source": str(self.txt), "new_name": "final.txt"})

    def test_same_extension_in_two_folders_needs_number(self):
        folder = self.root / "a"
        folder.mkdir()
        dup = folder / self.pdf.name
        dup.write_text("duplicate")
        self.assertIn("Which file", self.local("delete report"))
        self.assertIn("Choose one", self.session.handle("pdf"))
        self.execute.assert_not_called()
        self.assertEqual(self.session.handle("1"), "ok")
        self.execute.assert_called_once_with("delete_file", {"path": str(dup)})

    def test_cancel_stale_expire_and_new_command(self):
        self.local("delete report")
        self.assertIn("cancelled", self.session.handle("cancel"))
        self.local("delete report")
        self.pdf.write_text("different")
        self.assertIn("changed", self.session.handle("pdf"))
        self.local("delete report")
        with patch("veyl.session.monotonic", return_value=10**12):
            self.assertIn("expired", self.session.handle("pdf"))
        self.local("delete report")
        self.assertIsNone(self.session.handle("show installed apps"))
        self.assertIsNone(self.session.handle("pdf"))
        self.execute.assert_not_called()

    def test_read_only_collision_never_silently_picks_writable(self):
        self.policy.rules[str(self.pdf)] = "read_only"
        self.assertIn("Which file", self.local("delete report"))
        self.assertIn("read-only", self.session.handle("pdf"))
        self.execute.assert_not_called()

    def test_extensionless_file_counts_as_collision(self):
        exact = self.root / "report"
        exact.write_text("literal extensionless")
        with self.assertRaises(AmbiguousFile) as exc:
            resolve_unique("report", self.policy, self.root)
        self.assertEqual(set(exc.exception.candidates), {exact, self.pdf, self.txt})

    def test_fuzzy_match_only_suggests(self):
        self.assertIn("report.pdf", self.local("delete reporr"))
        self.execute.assert_not_called()

    def test_pdf_page_count_stem_and_extension_reply(self):
        execute = Mock(return_value={"result": 4})
        self.assertIn("Which file", run_pdf_command("how many pages are in report?", execute, self.session, self.policy, self.root))
        execute.assert_not_called()
        self.assertEqual(self.session.handle("pdf"), "4 page(s).")
        execute.assert_called_once_with("pdf_page_count", {"source": str(self.pdf)})

    def test_cross_format_handlers_ask_before_execution(self):
        for handler, command in [(run_conversion_command, "convert report to jpg"),
                                 (run_image_command, "resize report to 300"),
                                 (run_media_command, "trim report from 1 to 2"),
                                 (run_archive_command, "zip report")]:
            with self.subTest(command=command):
                self.assertIn("Which file", handler(command, self.session, policy=self.policy, workspace=self.root))
                self.session.handle("cancel")
        self.execute.assert_not_called()

    def test_unquoted_multiword_and_passive_requests(self):
        source = self.root / "annual report.txt"
        source.write_text("report")
        self.assertEqual(self.local("could you rename annual report to final report please"), "ok")
        self.execute.assert_called_once_with("rename_file", {"source": str(source), "new_name": "final report.txt"})
        self.assertIsNone(parse_intent("rename annual report to final and delete it"))
        self.assertIsNone(parse_intent("delete annual report if needed"))
        self.assertEqual(parse_intent("I need report moved to backup", extended=True)["intent"], "move")

    def test_app_conditional_does_not_execute(self):
        controller, classify = Mock(), Mock()
        self.assertIsNone(run_app_command("open notepad if needed", controller, classify=classify))
        controller.open.assert_not_called()
        classify.assert_not_called()

    def test_gui_resumes_cross_format_compress_through_router(self):
        from veyl.window import VeylWindow
        gui = VeylWindow.__new__(VeylWindow)
        gui.context = self.session
        gui.apps, gui.window_session, gui.planner = Mock(), Mock(), Mock()
        gui.confirm = Mock(return_value="y")
        image = self.root / "report.png"
        image.write_bytes(b"image")
        with patch("veyl.image_commands.DEFAULT_WORKSPACE", self.root), \
             patch("veyl.media_commands.DEFAULT_WORKSPACE", self.root), \
             patch("veyl.pdf_commands.DEFAULT_WORKSPACE", self.root), \
             patch("veyl.pdf_advanced.inspect_input", return_value=(self.pdf, (), 1)), \
             patch("veyl.pdf_advanced.compress_pdf") as compress:
            compress.return_value.status = "already optimized"
            self.assertIn("Which file", gui.run("compress report"))
            self.assertIn("did not make", gui.run("pdf"))
            compress.assert_called_once()
        gui.planner.classify.assert_not_called()

    def test_gui_cancel_does_not_run_old_command(self):
        from veyl.window import VeylWindow
        gui = VeylWindow.__new__(VeylWindow)
        gui.context = self.session
        gui.apps, gui.window_session, gui.planner = Mock(), Mock(), Mock()
        gui.confirm = Mock()
        with patch("veyl.language.DEFAULT_WORKSPACE", self.root):
            self.assertIn("Which file", gui.run("rename report to final"))
            self.assertIn("cancelled", gui.run("cancel"))
        self.assertIsNone(self.session.file_choice)
        self.execute.assert_not_called()

    def test_pdf_polite_request_and_extensionless_creation(self):
        self.txt.unlink()
        execute = Mock(return_value={"result": 4})
        self.assertEqual(run_pdf_command("could you tell me how many pages are in report?", execute, self.session, self.policy, self.root), "4 page(s).")
        self.assertEqual(run_pdf_command("bro how many pages are in report?", execute, self.session, self.policy, self.root), "4 page(s).")
        execute.reset_mock()
        execute.return_value = {"result": str(self.root / "blank.pdf")}
        self.assertIn("Saved:", run_pdf_command("please create a PDF called blank", execute, self.session, self.policy, self.root))
        execute.assert_called_once_with("pdf_create", {"path": str(self.root / "blank.pdf"), "pages": 1})

    def test_local_planner_initializes_without_ollama(self):
        import sys
        from veyl.ollama_planner import OllamaPlanner
        with patch.dict(sys.modules, {"ollama": None}):
            planner = OllamaPlanner()
            self.assertTrue(planner.model)
            with self.assertRaisesRegex(RuntimeError, "Ollama client unavailable"):
                planner.classify("rename report to final")
            self.assertIn("Which file", self.local("rename report to final"))

    def test_choice_does_not_authorize_destructive_action(self):
        from veyl.executor import execute_tool_call
        confirmation = Mock(return_value="y")
        with patch("veyl.executor._log"):
            result = run_local_intent("delete report", Mock(), self.policy, self.root,
                                      lambda name, args: execute_tool_call(name, args, request_user=confirmation),
                                      self.session)
            self.assertIn("Which file", result)
            confirmation.assert_not_called()
            self.assertIn("declined", self.session.handle("pdf"))
        confirmation.assert_called_once()
        self.assertTrue(self.pdf.is_file())
        self.assertTrue(self.txt.is_file())
