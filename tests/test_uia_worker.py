"""Synthetic accessibility provider and Windows COM binding smoke test."""
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from veyl import ui_controls as ui, uia_worker as worker
from veyl.path_policy import PathDenied
from veyl.window_control import Target
from veyl.window_ocr import WindowArea

AREA = WindowArea(Target(123, 45, 7, "Demo"), (10, 20, 500, 400), (640, 480))


class Node:
    def __init__(self, name="", kind=50000, *, children=(), pid=45, password=False,
                 offscreen=False, bounds=(30, 40, 100, 60), enabled=True):
        self._name = name
        self.name_reads = 0
        self.children = list(children)
        self.parent = None
        for child in children:
            child.parent = self
        self.CachedProcessId = self.CurrentProcessId = pid
        self.CachedIsPassword = self.CurrentIsPassword = password
        self.CachedIsOffscreen = self.CurrentIsOffscreen = offscreen
        self.CachedControlType = self.CurrentControlType = kind
        self.CachedIsEnabled = self.CurrentIsEnabled = enabled
        self.CachedBoundingRectangle = self.CurrentBoundingRectangle = SimpleNamespace(
            **dict(zip(("left", "top", "right", "bottom"), bounds)))

    @property
    def CurrentName(self):
        self.name_reads += 1
        return self._name


class Walker:
    def GetFirstChildElementBuildCache(self, node, cache):
        return node.children[0] if node.children else None

    def GetNextSiblingElementBuildCache(self, node, cache):
        siblings = node.parent.children
        index = siblings.index(node) + 1
        return siblings[index] if index < len(siblings) else None


class Cache:
    def __init__(self):
        self.properties = []

    def AddProperty(self, prop):
        self.properties.append(prop)


class Automation:
    def __init__(self, *nodes):
        self.root = Node(kind=50032, children=nodes)
        self.root.CurrentNativeWindowHandle = AREA.target.handle
        self.ControlViewWalker = Walker()
        self.cache = Cache()

    def ElementFromHandle(self, hwnd):
        assert hwnd == AREA.target.handle
        return self.root

    def CreateCacheRequest(self):
        return self.cache


class UiaWorkerTests(unittest.TestCase):
    def test_only_visible_supported_same_process_metadata(self):
        button = Node("Save as")
        edit = Node("SECRET", ui.EDIT)
        password_child = Node("SECRET_CHILD")
        password = Node("SECRET_PASSWORD", ui.EDIT, password=True, children=(password_child,))
        foreign_child = Node("SECRET_FOREIGN_CHILD")
        foreign = Node("SECRET_FOREIGN", pid=99, children=(foreign_child,))
        hidden = Node("SECRET_HIDDEN", offscreen=True)
        outside = Node("SECRET_OUTSIDE", bounds=(0, 0, 8, 8))
        doc_button = Node("Document button")
        document = Node("SECRET_DOCUMENT", 50030, children=(doc_button,))
        text = Node("SECRET_TEXT", 50020)
        disabled = Node("Disabled", enabled=False)
        automation = Automation(button, edit, password, foreign, hidden, outside, document, text, disabled)
        result = worker.collect_controls(automation, AREA, ui.Selector())
        self.assertEqual([r["name"] for r in result["controls"]], ["Save as", "", "Document button", "Disabled"])
        self.assertFalse(result["controls"][-1]["enabled"])
        for node in (edit, password, password_child, foreign, foreign_child, hidden, outside, document, text):
            self.assertEqual(node.name_reads, 0)
        self.assertNotIn(30005, automation.cache.properties)  # Name not cached.
        self.assertEqual(automation.cache.properties, list(worker.CACHE_PROPERTIES))

    def test_type_filter_does_not_fetch_unrelated_role_names(self):
        button, menu = Node("Save"), Node("Private menu", 50011)
        result = worker.collect_controls(Automation(button, menu), AREA, ui.Selector(50000, "Save"))
        self.assertEqual(len(result["controls"]), 1)
        self.assertEqual(menu.name_reads, 0)

    def test_stale_password_visibility_or_geometry_never_reads_name(self):
        a, b, c = Node("secret"), Node("secret"), Node("secret")
        a.CurrentIsPassword = True
        b.CurrentIsOffscreen = True
        c.CurrentBoundingRectangle = SimpleNamespace(left=0, top=0, right=1, bottom=1)
        result = worker.collect_controls(Automation(a, b, c), AREA, ui.Selector())
        self.assertEqual(result["controls"], [])
        self.assertTrue(result["limited"])
        self.assertEqual(sum(node.name_reads for node in (a, b, c)), 0)

    def test_enabled_state_is_live_not_cached(self):
        node = Node("Save", enabled=True)
        node.CurrentIsEnabled = False
        result = worker.collect_controls(Automation(node), AREA, ui.Selector())
        self.assertFalse(result["controls"][0]["enabled"])

    def test_control_role_change_refuses_stale_label(self):
        node = Node("private data")
        node.CurrentControlType = ui.EDIT
        result = worker.collect_controls(Automation(node), AREA, ui.Selector())
        self.assertEqual(result["controls"], [])
        self.assertEqual(node.name_reads, 0)
        self.assertTrue(result["limited"])

    def test_stale_sensitive_container_does_not_read_children(self):
        child = Node("private data")
        container = Node(kind=50033, children=(child,))
        container.CurrentIsPassword = True
        result = worker.collect_controls(Automation(container), AREA, ui.Selector())
        self.assertEqual(result["controls"], [])
        self.assertEqual(child.name_reads, 0)
        self.assertTrue(result["limited"])

    def test_control_changed_while_reading_label_is_discarded(self):
        class ChangingNode(Node):
            @property
            def CurrentName(self):
                self.CurrentIsPassword = True
                return super().CurrentName
        node = ChangingNode("private data")
        result = worker.collect_controls(Automation(node), AREA, ui.Selector())
        self.assertEqual(result["controls"], [])
        self.assertTrue(result["limited"])

    def test_root_becoming_sensitive_discards_all_records(self):
        class ChangingNode(Node):
            @property
            def CurrentName(self):
                self.parent.CurrentIsPassword = True
                return super().CurrentName
        with self.assertRaisesRegex(PathDenied, "root changed"):
            worker.collect_controls(Automation(ChangingNode("private")), AREA, ui.Selector())

    def test_node_result_and_depth_limits(self):
        nodes = [Node(f"Item {i}") for i in range(7)]
        with patch.object(worker, "MAX_NODES", 3):
            result = worker.collect_controls(Automation(*nodes), AREA, ui.Selector())
            self.assertEqual(result["visited"], 3)
            self.assertTrue(result["limited"])
        with patch.object(worker, "MAX_RESULTS", 2):
            result = worker.collect_controls(Automation(*nodes), AREA, ui.Selector())
            self.assertEqual(len(result["controls"]), 2)
            self.assertTrue(result["limited"])
        deep = Node("Deep button")
        parent = Node(kind=50033, children=(deep,))
        with patch.object(worker, "MAX_DEPTH", 1):
            result = worker.collect_controls(Automation(parent), AREA, ui.Selector())
        self.assertTrue(result["limited"])
        self.assertEqual(deep.name_reads, 0)

    def test_root_identity_must_match(self):
        automation = Automation(Node("Private"))
        automation.root.CurrentProcessId = 99
        with self.assertRaisesRegex(PathDenied, "root"):
            worker.collect_controls(automation, AREA, ui.Selector())

    @unittest.skipUnless(sys.platform == "win32", "Windows UI Automation COM smoke test")
    def test_native_com_binding_without_desktop_inspection(self):
        result = subprocess.run([sys.executable, "-E", "-s", "-m", "veyl.uia_worker", "--probe"],
                                cwd=str(Path(worker.__file__).resolve().parent.parent),
                                capture_output=True, timeout=40, check=False)
        self.assertEqual(result.returncode, 0, "Windows UI Automation initialization failed: " + result.stderr.decode(errors="replace")[-500:])
        self.assertEqual(result.stdout, b"ready")
