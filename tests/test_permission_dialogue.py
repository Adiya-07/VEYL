from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from veyl.language import normalize_read_command
from veyl.path_policy import AccessPolicy
from veyl.permission_commands import access_question, handle_permission, parse_permission
from veyl.session import SessionContext


class PermissionDialogueTests(TestCase):
    def setUp(self):
        parent = Path(self.enterContext(TemporaryDirectory(dir=Path.home()))).resolve()
        self.root = parent / "nexus_test"
        self.demo = self.root / "Demo"
        self.demo.mkdir(parents=True)
        self.enterContext(patch("veyl.permission_commands.DEFAULT_WORKSPACE", self.root))
        self.enterContext(patch("veyl.path_policy.CONFIG_PATH", parent / "policy.json"))
        self.rules = {str(self.root): "read_write", str(self.demo): "blocked"}
        AccessPolicy(self.rules).save()

    def test_workspace_forms_and_levels(self):
        for name, answer, mode in [(r"nexus_test\\Demo", "1", "read_only"),
                                   ("Demo", "read and write", "read_write"),
                                   ("nexus_test/Demo", "read-only", "read_only")]:
            ask = Mock(side_effect=[answer, "CONFIRM"])
            output = []
            self.assertTrue(handle_permission("i give you access to " + name, ask, output.append))
            self.assertIn(str(self.demo), ask.call_args_list[0].args[0])
            self.assertEqual(AccessPolicy.load().rules, {**self.rules, str(self.demo): mode})
            self.assertIn("Next:", output[-1])

    def test_no_confirmation_no_changes(self):
        for answers in (["cancel"], ["read only", "yes"], ["2", "cancel"]):
            self.assertTrue(handle_permission("yo grant access to Demo", Mock(side_effect=answers), Mock()))
            self.assertEqual(AccessPolicy.load().rules, self.rules)
        for value in ("../other", r"nexus_test\..\Demo", "missing"):
            ask = Mock()
            handle_permission("i give you access to " + value, ask, Mock())
            ask.assert_not_called()
        self.assertEqual(AccessPolicy.load().rules, self.rules)

    def test_questions_and_negations_never_grant(self):
        self.assertEqual(normalize_read_command("yo check the permissions"), "permissions")
        self.assertIn("cannot access", access_question("can you access Demo?"))
        for phrase in ("don't grant access to Demo", "grant access to Demo and delete it",
                       "can you access Demo?", "I give you access to Demo?"):
            self.assertIsNone(parse_permission(phrase))
        self.assertEqual(AccessPolicy.load().rules, self.rules)

    def test_more_restrictive_parent_and_concurrent_edits(self):
        AccessPolicy({**self.rules, str(self.root): "blocked"}).save()
        lines = []
        handle_permission("i grant you read and write access to Demo", lambda _: "CONFIRM", lines.append)
        self.assertIn("cannot access", " ".join(lines))
        def concurrent(_):
            AccessPolicy(self.rules).save()
            return "CONFIRM"
        handle_permission("allow read only access to Demo", concurrent, Mock())
        self.assertEqual(AccessPolicy.load().rules, self.rules)

    def test_hints_are_read_only_and_suppressed_on_failure(self):
        path = self.root / "file.pdf"
        path.touch()
        execute = Mock(return_value={"result": str(path)})
        context = SessionContext(execute)
        context.execute("create_file", {"path": str(path)})
        self.assertIn("rename it", context.with_suggestions("done"))
        self.assertEqual(context.with_suggestions("other"), "other")
        self.assertIn("pages", context.handle("what next?"))
        execute.assert_called_once()
        path.unlink()
        self.assertNotIn("rename it", context.handle("what next?"))
        execute.return_value = {"error": "declined"}
        context.execute("delete_file", {"path": str(path)})
        self.assertEqual(context.with_suggestions("declined"), "declined")
        execute.return_value = {"result": "deleted"}
        context.execute("delete_file", {"path": str(path)})
        self.assertIn("recycle bin", context.with_suggestions("deleted"))

    def test_suggestion_during_draft_keeps_pending_name(self):
        context = SessionContext(Mock())
        context.offer_creation_type(self.root / "Notes")
        self.assertIn("Notes", context.handle("what can I do next?"))
        self.assertIsNotNone(context.creation_type)
        context.executor.assert_not_called()
