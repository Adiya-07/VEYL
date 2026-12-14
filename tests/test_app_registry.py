"""Application registration tests; synthetic PE files are never executed."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from veyl.app_registry import register_app, registered_app, revoke_app, list_registered_apps
from veyl.app_commands import run_app_command
from veyl.path_policy import AccessPolicy, PathDenied


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "registry"
        self.exe = self.base / "Editor.exe"
        self.make_pe(self.exe)
        policy = patch("veyl.app_registry.AccessPolicy.load", return_value=AccessPolicy({}))
        self.policy = policy.start()
        self.addCleanup(policy.stop)

    @staticmethod
    def make_pe(path):
        data = bytearray(128)
        data[:2] = b"MZ"
        data[60:64] = (64).to_bytes(4, "little")
        data[64:68] = b"PE\0\0"
        path.write_bytes(data)

    def register(self, alias="editor", request_user=lambda _: "register_application"):
        return register_app(alias, str(self.exe), request_user=request_user, root=self.root)

    def test_register_persists_exact_identity(self):
        self.assertIn("Registered editor", self.register("Editor"))
        record = registered_app("EDITOR", root=self.root)
        self.assertEqual(record["path"], str(self.exe))
        self.assertEqual(len(record["fingerprint"]["sha256"]), 64)
        self.assertIn(str(self.exe), list_registered_apps(root=self.root))

    def test_cancel_and_wrong_confirmation(self):
        for response in (None, "y", "REGISTER_APPLICATION"):
            self.assertIn("cancelled", self.register(request_user=lambda _: response))
        self.assertFalse(self.root.exists())

    def test_duplicate_and_reserved_aliases(self):
        self.register()
        with self.assertRaises(PathDenied):
            self.register("EDITOR")
        for alias in ("notepad", "it", "../bad", "all"):
            with self.assertRaises(PathDenied):
                self.register(alias)
        self.assertEqual(len(list(self.root.glob("*.json"))), 1)

    def test_changed_executable_refused(self):
        self.register()
        self.exe.write_bytes(self.exe.read_bytes() + b"updated")
        with self.assertRaisesRegex(PathDenied, "changed"):
            registered_app("editor", root=self.root)

    def test_executable_changed_during_confirmation(self):
        def mutate(_):
            self.exe.write_bytes(self.exe.read_bytes() + b"updated")
            return "register_application"
        with self.assertRaises(PathDenied):
            self.register(request_user=mutate)
        self.assertFalse(self.root.exists())

    def test_invalid_file_and_known_shell_refused(self):
        approval = Mock(return_value="register_application")
        bad = self.base / "bad.exe"
        bad.write_bytes(b"not a PE file" * 12)
        shell = self.base / "cmd.exe"
        self.make_pe(shell)
        script = self.base / "script.bat"
        self.make_pe(script)
        for path in (bad, shell, script, self.base / "missing.exe", Path("relative.exe")):
            with self.assertRaises(PathDenied):
                register_app("editor", str(path), request_user=approval, root=self.root)
        approval.assert_not_called()

    def test_explicit_path_restriction(self):
        self.policy.return_value = AccessPolicy({str(self.base): "blocked"})
        with self.assertRaisesRegex(PathDenied, "restriction"):
            self.register()

    def test_revocation_preserves_executable(self):
        self.register()
        self.assertIn("cancelled", revoke_app("editor", root=self.root, request_user=lambda _: None))
        registered_app("editor", root=self.root)
        self.assertIn("Revoked", revoke_app("editor", root=self.root, request_user=lambda _: "y"))
        self.assertTrue(self.exe.is_file())
        with self.assertRaises(PathDenied):
            registered_app("editor", root=self.root)

    def test_malformed_registration_fails_closed(self):
        self.register()
        file = next(self.root.glob("*.json"))
        record = json.loads(file.read_text(encoding="utf-8"))
        record["fingerprint"]["sha256"] = "wrong"
        file.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(PathDenied):
            registered_app("editor", root=self.root)
        with self.assertRaises(PathDenied):
            list_registered_apps(root=self.root)

    def test_registration_commands_never_launch_or_use_model(self):
        controller = Mock()
        classifier = Mock()
        approval = Mock(return_value="register_application")
        with patch("veyl.app_registry.REGISTRY_ROOT", self.root):
            command = f'register app "editor" at "{self.exe}"'
            self.assertIn("Registered", run_app_command(command, controller,
                             request_user=approval, classify=classifier))
            self.assertIn("editor", run_app_command("show registered apps", controller))
            self.assertIn("Use register app", run_app_command(
                'register app "another" at "bad.exe" and launch it', controller))
            self.assertIsNone(run_app_command("don't revoke app \"editor\"", controller))
            self.assertIn("Revoked", run_app_command('revoke app "editor"', controller,
                             request_user=lambda _: "y", classify=classifier))
        controller.open.assert_not_called()
        controller.close.assert_not_called()
        classifier.assert_not_called()
