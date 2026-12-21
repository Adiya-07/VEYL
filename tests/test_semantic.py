import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from veyl.semantic import run_semantic
from veyl.path_policy import AccessPolicy


class SemanticTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / "demo.txt"
        self.file.write_text("demo")
        self.policy = AccessPolicy({str(self.root): "read_write"})
        self.execute = Mock(return_value={"result": "ok"})
        self.read = Mock()

    def run_request(self, text, intent, target="", destination=""):
        classify = Mock(return_value=json.dumps(dict(intent=intent, target=target, destination=destination)))
        return run_semantic(text, classify, self.read, self.policy, self.root, self.execute)

    def test_slang_rename(self):
        self.assertEqual(self.run_request("yo change demo.txt name to study.txt pls", "rename", "demo.txt", "study.txt"), "ok")
        self.execute.assert_called_once_with("rename_file", {"source": str(self.file), "new_name": "study.txt"})

    def test_read_intent(self):
        self.run_request("lemme see what i deleted", "recycle_bin")
        self.read.assert_called_once_with("recycle bin")
        self.execute.assert_not_called()

    def test_ambiguous_stem(self):
        (self.root / "demo.py").write_text("demo")
        result = self.run_request("rename demo to study.txt", "rename", "demo", "study.txt")
        self.assertIn("demo.txt", result)
        self.assertIn("demo.py", result)
        self.execute.assert_not_called()

    def test_fuzzy_suggestion_only(self):
        result = self.run_request("rename demmo.txt to study.txt", "rename", "demmo.txt", "study.txt")
        self.assertIn("demo.txt", result)
        self.execute.assert_not_called()

    def test_invented_path(self):
        self.run_request("rename demo to study.txt", "rename", str(self.file), "study.txt")
        self.execute.assert_not_called()

    def test_negation(self):
        self.run_request("don't delete demo.txt", "delete", "demo.txt")
        self.execute.assert_not_called()

    def test_blocked_file(self):
        self.policy.rules[str(self.file)] = "blocked"
        self.run_request("delete demo.txt", "delete", "demo.txt")
        self.execute.assert_not_called()

    def test_bulk(self):
        self.run_request("move everything to backup", "move", "everything", "backup")
        self.execute.assert_not_called()

    def test_rename_preserves_extension(self):
        self.run_request("rename demo.txt to study", "rename", "demo.txt", "study")
        self.execute.assert_called_once_with("rename_file", {"source": str(self.file), "new_name": "study.txt"})

    def test_unapproved_intent(self):
        self.run_request("empty bin", "empty_bin")
        self.execute.assert_not_called()
        self.read.assert_not_called()

    def test_malformed_output(self):
        run_semantic("rename demo.txt", lambda _: "not JSON", self.read, self.policy, self.root, self.execute)
        self.execute.assert_not_called()
