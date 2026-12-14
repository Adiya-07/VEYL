import unittest
from unittest.mock import Mock, patch

from veyl.app_discovery import discover_apps, format_inventory, Inventory, InstalledApp
from veyl.app_commands import run_app_command


class Key:
    def __init__(self, data):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class Registry:
    HKEY_CURRENT_USER = "user"
    HKEY_LOCAL_MACHINE = "machine"
    KEY_READ = 1
    KEY_WOW64_64KEY = 2
    KEY_WOW64_32KEY = 4
    REG_SZ = 1
    REG_EXPAND_SZ = 2

    def __init__(self):
        self.data = {
            "Uninstall": {
                "a": {"DisplayName": "Visual Studio Code", "Publisher": "Microsoft",
                      "DisplayVersion": "1.0", "UninstallString": "do not run"},
                "b": {"DisplayName": "Hidden component", "SystemComponent": 1},
                "c": {"DisplayName": "Example\nApp", "Publisher": "Example"},
            },
            "App Paths": {"code.exe": {"": "C:/example/code.exe"}},
        }
        self.read_names = []

    def OpenKey(self, parent, name, reserved, access):
        if isinstance(parent, Key):
            return Key(parent.data[name])
        if parent == self.HKEY_LOCAL_MACHINE:
            raise FileNotFoundError()
        return Key(self.data[name.rsplit("\\", 1)[-1]])

    def QueryInfoKey(self, key):
        return len(key.data), 0, 0

    def EnumKey(self, key, index):
        return list(key.data)[index]

    def QueryValueEx(self, key, name):
        self.read_names.append(name)
        if name not in key.data:
            raise FileNotFoundError()
        value = key.data[name]
        return value, self.REG_SZ if isinstance(value, str) else 4


class DiscoveryTests(unittest.TestCase):
    def test_deduplicates_views_and_excludes_hidden_entries(self):
        reg = Registry()
        result = discover_apps(reg)
        self.assertEqual([a.name for a in result.apps],
                         ["code.exe", "Example App", "Visual Studio Code"])
        self.assertFalse(result.incomplete)
        self.assertNotIn("UninstallString", reg.read_names)
        self.assertNotIn("", reg.read_names)

    def test_limit_is_reported(self):
        with patch("veyl.app_discovery.MAX_KEYS", 1):
            self.assertTrue(discover_apps(Registry()).incomplete)

    def test_discovery_commands_do_not_launch(self):
        controller = Mock()
        inventory = Inventory((InstalledApp("Visual Studio Code"), InstalledApp("Firefox")))
        with patch("veyl.app_commands.discover_apps", return_value=inventory):
            result = run_app_command("yo list installed apps real quick", controller)
            self.assertIn("Visual Studio Code", result)
            result = run_app_command("find installed app code", controller)
            self.assertIn("Visual Studio Code", result)
            self.assertNotIn("Firefox", result)
            self.assertIn("not launch approval", result)
            self.assertIsNone(run_app_command("don't list installed apps", controller))
        controller.open.assert_not_called()
        controller.close.assert_not_called()

    def test_partial_inventory_notice(self):
        self.assertIn("incomplete", format_inventory(Inventory((), True)))
