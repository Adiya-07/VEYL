"""Shared executor adapters: authorization remains in the backend."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from veyl.executor import execute_tool_call
from veyl.permissions import ConfirmationRequest, RiskTier, confirm
from veyl.path_policy import AccessPolicy
from veyl.tools import TOOL_REGISTRY


class FrontendExecutionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.target = self.root / "new.txt"
        self.policy = AccessPolicy({str(self.root): "read_write"})
        for mock in (patch("veyl.executor.AccessPolicy.load", return_value=self.policy),
                     patch("veyl.executor._log")):
            mock.start()
            self.addCleanup(mock.stop)

    def create(self, respond):
        return execute_tool_call("create_file", {"path": str(self.target)}, request_user=respond)

    def test_gui_approval_uses_existing_executor(self):
        def respond(request):
            self.assertIsInstance(request, ConfirmationRequest)
            self.assertEqual(request.tier, RiskTier.REVERSIBLE_WRITE)
            self.assertEqual(request.action, "create_file")
            self.assertIn(repr(str(self.target)), request.plan)
            return "y"
        with patch("builtins.input", side_effect=AssertionError("unexpected terminal input")):
            result = self.create(respond)
        self.assertEqual(result["result"], str(self.target))
        self.assertEqual(self.target.read_bytes(), b"")

    def test_decline_close_and_non_text_responses(self):
        for response in ("n", "", None, True, 1):
            with self.subTest(response=response):
                self.assertIn("declined", self.create(lambda _: response)["error"])
                self.assertFalse(self.target.exists())

    def test_invalid_arguments_never_prompt(self):
        respond = Mock(return_value="y")
        result = execute_tool_call("create_file", {"path": 123}, request_user=respond)
        self.assertIn("Invalid arguments", result["error"])
        respond.assert_not_called()

    def test_blocked_path_never_prompts(self):
        self.policy.rules[str(self.target)] = "blocked"
        respond = Mock(return_value="y")
        self.assertIn("Path blocked", self.create(respond)["error"])
        respond.assert_not_called()

    def test_blocked_tool_cannot_be_approved(self):
        respond = Mock(return_value="y")
        with patch.dict(TOOL_REGISTRY["create_file"], {"tier": RiskTier.BLOCKED}):
            self.assertIn("blocked", self.create(respond)["error"])
        respond.assert_not_called()
        self.assertFalse(self.target.exists())

    def test_read_only_uses_no_prompt(self):
        respond = Mock(side_effect=AssertionError("unexpected prompt"))
        result = execute_tool_call("list_directory", {"directory": str(self.root)}, request_user=respond)
        self.assertEqual(result["result"], [])
        respond.assert_not_called()

    def test_destructive_token_is_enforced_in_backend(self):
        self.target.write_text("original")
        respond = Mock(return_value="y")
        result = execute_tool_call("delete_file", {"path": str(self.target)}, request_user=respond)
        self.assertIn("declined", result["error"])
        self.assertEqual(respond.call_args.args[0].tier, RiskTier.DESTRUCTIVE)
        self.assertEqual(self.target.read_text(), "original")
        self.assertTrue(confirm("delete_file", {}, RiskTier.DESTRUCTIVE,
                                request_user=lambda _: "delete_file"))

    def test_permission_rechecked_after_gui_approval(self):
        def revoke(request):
            self.policy.rules[str(self.target)] = "blocked"
            return "y"
        self.assertIn("error", self.create(revoke))
        self.assertFalse(self.target.exists())

    def test_collision_after_gui_approval(self):
        def collide(request):
            self.target.write_text("other process")
            return "y"
        self.assertIn("error", self.create(collide))
        self.assertEqual(self.target.read_text(), "other process")

    def test_confirmation_failure_fails_closed_and_releases_lock(self):
        def fail(request):
            raise RuntimeError("dialog unavailable")
        self.assertIn("Confirmation unavailable", self.create(fail)["error"])
        self.assertFalse(self.target.exists())
        self.assertIn("result", self.create(lambda _: "y"))

    def test_reentrant_tool_call_refused(self):
        other = self.root / "other.txt"
        def respond(request):
            nested = execute_tool_call("create_file", {"path": str(other)}, request_user=lambda _: "y")
            self.assertIn("busy", nested["error"])
            return "y"
        self.assertIn("result", self.create(respond))
        self.assertFalse(other.exists())

    def test_cancellation_releases_lock(self):
        def cancel(request):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.create(cancel)
        self.assertFalse(self.target.exists())
        self.assertIn("result", self.create(lambda _: "y"))

    def test_changed_source_after_approval_is_refused(self):
        source = self.root / "source.txt"
        folder = self.root / "folder"
        folder.mkdir()
        for action, args, token in (
            ("delete_file", {"path": str(source)}, "delete_file"),
            ("rename_file", {"source": str(source), "new_name": "renamed.txt"}, "y"),
            ("copy_file", {"source": str(source), "destination_folder": str(folder)}, "y"),
            ("move_file", {"source": str(source), "destination_folder": str(folder)}, "y"),
        ):
            with self.subTest(action=action):
                source.write_text("original")
                def change(_):
                    source.write_text("changed after approval")
                    return token
                result = execute_tool_call(action, args, request_user=change)
                self.assertIn("Source changed", result["error"])
                self.assertEqual(source.read_text(), "changed after approval")
                self.assertFalse((folder / source.name).exists())
                self.assertFalse((self.root / "renamed.txt").exists())
