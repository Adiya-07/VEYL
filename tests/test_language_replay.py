"""Replay fixed conversations through local routing and inspect actual outcomes."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from pypdf import PdfReader
from veyl.language import normalize_read_command
from veyl.memory import MemoryStore
from veyl.path_policy import AccessPolicy
from veyl.permission_commands import handle_permission
from veyl.permissions import interactive_files
from veyl.router import route_request
from veyl.session import SessionContext


class LanguageReplay(TestCase):
    def setUp(self):
        base = Path(self.enterContext(TemporaryDirectory(dir=Path.home()))).resolve()
        self.root = base / "nexus_test"
        self.demo = self.root / "Demo"
        self.demo.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, VEYL_CONFIRM_FILES="0", VEYL_SEMANTIC="fast"))
        for module in ("language", "semantic", "permission_commands", "workflows", "followups", "discovery_commands"):
            self.enterContext(patch(f"veyl.{module}.DEFAULT_WORKSPACE", self.root))
        for key, name in (("path_policy.CONFIG_PATH", "policy.json"), ("executor.LOG_PATH", "log"),
                          ("undo.UNDO_ROOT", "undo"), ("recovery.RECOVERY_ROOT", "trash")):
            self.enterContext(patch("veyl." + key, base / name))
        AccessPolicy({str(self.root): "read_write", str(self.demo): "blocked"}).save()
        self.context = SessionContext(memory=MemoryStore(base / "memory.db"))
        self.planner = Mock()
        self.apps = Mock()
        self.addCleanup(self.check_local)

    def check_local(self):
        self.assertFalse(self.planner.method_calls, "Unexpected model fallback")
        self.assertFalse(self.apps.method_calls, "Unexpected application action")

    @interactive_files
    def say(self, text, *answers):
        value = normalize_read_command(text)
        output = []
        if handle_permission(value, Mock(side_effect=answers), output.append):
            self.context.clear()
            return "\n".join(output)
        result = self.context.handle(value, show=output.append)
        if result is None:
            result = route_request(value, planner=self.planner, context=self.context, apps=self.apps,
                                   window_session=Mock(), read_command=Mock(), request_user=lambda _: "no")
        return str(result)

    def files(self):
        return sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*") if p.is_file())

    def document(self, expected, *turns):
        for text in turns:
            self.assertEqual(self.files(), [], "Premature write before " + text)
            response = self.say(text)
        self.assertEqual(self.files(), [expected], response)
        self.assertEqual(self.context.resolve(), self.root / expected)
        if expected.endswith(".pdf"):
            self.assertEqual(len(PdfReader(self.root / expected).pages), 1)

    def test_purpose(self):
        self.document("AI Assignment.pdf", "yo i need a assignment file", "pdf", "call it AI Assignment")

    def test_correction(self):
        self.document("ai assignment.pdf", "yo create a file called assignemnt", "no name it - ai assignment", "pdf")

    def test_literal(self):
        self.document("ai=ssignment.txt", "yo i need a file called ai=ssignment", "text")

    def test_typo(self):
        self.document("assignment.txt", "yo i need you to create a fike called assignment", "text")

    def test_change_format(self):
        self.document("class notes.pdf", "i need a file called class notes", "actually make that a pdf instead")

    def test_indirect(self):
        self.document("essay.txt", "could you put together a blank document for me", "text", "name it essay")

    def test_get(self):
        self.document("lab notes.pdf", "can i get a file called lab notes", "pdf")

    def test_preference(self):
        self.document("essay.pdf", "i need a file named essay", "a pdf would be great")

    def test_combined(self):
        self.document("lab notes.pdf", "create a file called essay", "make it a pdf and name it lab notes")

    def test_contrast(self):
        self.document("essay.txt", "create a file called essay", "not pdf, text")

    def test_options(self):
        self.say("i need a file called assignment")
        self.assertIn("pdf", self.say("what are my options?").casefold())
        self.document("assignment.pdf", "pdf")

    def test_cancel(self):
        self.say("i want a file called essay")
        self.say("don't create it")
        self.assertIsNone(self.context.creation_type)
        self.assertIsNone(self.context.language_dialogue)
        self.assertEqual(self.files(), [])

    def test_ambiguous_format(self):
        self.say("create a file called essay")
        self.say("pdf or text")
        self.document("essay.txt", "text")

    def test_no_guess(self):
        self.say("i need a word document")
        self.say("not sure yet")
        self.assertEqual(self.files(), [])

    def test_conditional(self):
        self.say("create a file called essay")
        self.say("maybe pdf if it works")
        self.assertEqual(self.files(), [])

    def test_rename(self):
        self.document("assignment.pdf", "create a file called assignment", "pdf")
        self.say("rename it to ai_assignment")
        self.assertEqual(self.files(), ["ai_assignment.pdf"])

    def test_transfer(self):
        (self.root / "Class").mkdir()
        (self.root / "Backup").mkdir()
        self.document("notes.txt", "create a file called notes", "text")
        self.say("put a copy of it in Backup")
        self.say("move the copy to Class")
        self.assertEqual(self.files(), ["Class/notes.txt", "notes.txt"])
        self.say("undo the move")
        self.assertEqual(self.files(), ["Backup/notes.txt", "notes.txt"])

    def test_read_permissions(self):
        self.assertIn("blocked", self.say("yo check the permissions"))
        self.assertIn("cannot access", self.say("can you access Demo?"))
        self.assertEqual(AccessPolicy.load().rules[str(self.demo)], "blocked")

    def test_permission(self):
        self.say(r"i give you access to nexus_test\Demo", "only for reading", "CONFIRM")
        self.assertEqual(AccessPolicy.load().rules[str(self.demo)], "read_only")

    def test_no_approval(self):
        self.assertIn("unchanged", self.say("i give you access to Demo", "read and write", "yes"))
        self.assertEqual(AccessPolicy.load().rules[str(self.demo)], "blocked")

    def test_variant_polite_request(self):
        self.document('physics.txt', 'hey could i have a file named physics?', 'plain text works for me')

    def test_variant_perfect(self):
        self.document('lab.pdf', 'make a file called lab', 'a PDF would be perfect')

    def test_variant_please(self):
        self.document('lab.pdf', 'make a file called lab', 'pdf please!')

    def test_variant_together(self):
        self.document('AI.pdf', 'could you put together a blank pdf for me?', 'call it AI')

    def test_variant_but(self):
        self.document('Test.txt', 'i need a file called Test', 'not word but plain text')

    def test_variant_can_it_be(self):
        self.document('ai.pdf', 'i need a new file named ai', 'can it be pdf?')

    def test_variant_lets_do(self):
        self.document('essay.pdf', 'create a file called essay', "let's do pdf")

    def test_variant_sounds_good(self):
        self.document('Lab.pdf', 'i need a file called Lab', 'pdf sounds good')

    def test_variant_just(self):
        self.document('draft.txt', 'create a file called draft', 'just a text file')

    def test_variant_make_that(self):
        self.document('work.txt', 'i need a file named work', 'could you make that a text file?')

    def test_variant_bare_name(self):
        self.document('AI.pdf', 'i need a file', 'pdf', 'AI')

    def test_variant_have_document(self):
        self.document('draft.pdf', 'can i have a document?', 'a pdf would be nice', 'name it draft')
