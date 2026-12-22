"""Consent, exact control search, worker protocol and direct-only routing."""
from dataclasses import asdict, replace
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from veyl import ui_controls as ui
from veyl.path_policy import PathDenied
from veyl.permissions import RiskTier
from veyl.router import route_request
from veyl.session import SessionContext
from veyl.window_control import Target
from veyl.window_ocr import WindowArea

AREA = WindowArea(Target(123, 45, 7, "Demo - Notepad"), (10, 20, 500, 400), (640, 480))
BUTTON = ui.Control(50000, "Save as", True, (30, 40, 110, 70))


def response(*records, visited=None, limited=False):
    return json.dumps({"controls": [asdict(r) for r in records],
                       "visited": len(records) if visited is None else visited,
                       "limited": limited}).encode()


class ControlProtocolTests(unittest.TestCase):
    def test_roundtrip_and_exact_normalized_search(self):
        selector = ui.Selector(50000, "SAVE AS")
        a, s, query = ui.parse_request(ui._payload(AREA, selector, "Notepad"))
        self.assertEqual((a, s, query), (AREA, selector, "Notepad"))
        records, limited, visited = ui.parse_result(response(BUTTON), AREA, selector)
        self.assertEqual(records, [BUTTON])
        self.assertFalse(limited)
        self.assertEqual(visited, 1)

    def test_result_refuses_unrelated_or_unapproved_control_data(self):
        for record, selector in (
            (replace(BUTTON, name="Private"), ui.Selector(label="Save as")),
            (replace(BUTTON, kind=50004, name="password"), ui.Selector()),
            (replace(BUTTON, kind=50020), ui.Selector()),
            (replace(BUTTON, bounds=(0, 0, 100, 100)), ui.Selector()),
            (replace(BUTTON, name="x\x1b[31m"), ui.Selector()),
            (replace(BUTTON, enabled=1), ui.Selector()),
        ):
            with self.subTest(record=record), self.assertRaises(PathDenied):
                ui.parse_result(response(record), AREA, selector)

    def test_result_caps_and_strict_schema(self):
        for raw in (b'{"controls":[],"limited":false,"visited":0,"action":"click"}',
                    b'{"controls":[],"controls":[],"limited":false,"visited":0}',
                    response(BUTTON, visited=0), response(BUTTON, visited=ui.MAX_NODES + 1),
                    response(*([BUTTON] * (ui.MAX_RESULTS+1))), b"not json"):
            with self.subTest(raw=raw[:100]), self.assertRaises(PathDenied):
                ui.parse_result(raw, AREA, ui.Selector())
        with patch.object(ui, "MAX_PAYLOAD", 10), self.assertRaisesRegex(PathDenied, "safety limit"):
            ui.parse_result(response(BUTTON), AREA, ui.Selector())

    def test_worker_input_refuses_extra_key_and_invalid_geometry(self):
        payload = ui._payload(AREA, ui.Selector(), "Notepad")
        for bad in (dict(payload, action="Invoke"), dict(payload, bounds=[-1, 0, 20, 20]),
                    dict(payload, selector={"kind": 50020, "label": None}),
                    dict(payload, target={**payload["target"], "pid": False}),
                    dict(payload, window="Notepad\x00")):
            with self.subTest(bad=bad), self.assertRaises(PathDenied):
                ui.parse_request(bad)

    def test_selector_invalid_and_edit_labels_denied(self):
        for label in (" ", "bad\x00", "a"*161, "bad\u202e"):
            with self.assertRaises(PathDenied):
                ui.Selector(label=label)
        with self.assertRaisesRegex(PathDenied, "labels are not read"):
            ui.Selector(ui.EDIT, "password")
        self.assertFalse(ui.Selector(label="Save").matches(BUTTON.kind, BUTTON.name))
        self.assertEqual(ui.clean_label("Safe\x1b\nLabel"), "Safe Label")


class ControlCommandTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ui, "_available", return_value=True))
        self.backend = Mock()
        self.enterContext(patch.object(ui, "WindowOcrBackend", return_value=self.backend))
        self.resolve = self.enterContext(patch.object(ui, "resolve_window_area", return_value=AREA))
        self.worker = self.enterContext(patch.object(ui, "_inspect_worker", return_value=([BUTTON], False, 4)))
        self.approve = Mock(return_value="y")

    def test_consent_before_inspection_and_recheck_after(self):
        def approve(request):
            self.worker.assert_not_called()
            self.assertEqual(request.tier, RiskTier.SENSITIVE_READ)
            self.assertIn("private", request.warning)
            self.assertIn("Inspect once", request.prompt)
            self.assertIn("Demo - Notepad", request.plan)
            return "y"
        reply = ui.run_control_command('find button "Save as" in window Notepad', request_user=approve)
        self.assertIn("button 'Save as'; enabled", reply)
        self.assertIn("x=30, y=40, width=80, height=30", reply)
        self.assertIn("not click targets", reply)
        self.worker.assert_called_once_with(AREA, ui.Selector(50000, "Save as"), "Notepad")
        self.assertEqual(self.resolve.call_count, 3)
        self.assertTrue(self.resolve.call_args.kwargs["require_uncovered"])

    def test_cancel_or_changed_target_never_inspects(self):
        for value in (None, "n", True, "yes", ""):
            with self.subTest(value=value):
                self.assertIn("cancelled", ui.inspect_controls("Notepad", request_user=lambda _: value))
        self.worker.assert_not_called()
        self.resolve.side_effect = [AREA, replace(AREA, bounds=(11, 20, 500, 400))]
        self.assertIn("changed", ui.inspect_controls("Notepad", request_user=self.approve))
        self.worker.assert_not_called()

    def test_post_inspection_change_discards_private_result(self):
        self.resolve.side_effect = [AREA, AREA, replace(AREA, target=replace(AREA.target, pid=99))]
        reply = ui.inspect_controls("Notepad", request_user=self.approve)
        self.assertIn("changed", reply)
        self.assertNotIn("Save as", reply)
        self.worker.assert_called_once()

    def test_reentrant_and_fresh_permission(self):
        def approve(_):
            self.assertIn("in progress", ui.inspect_controls("Notepad", request_user=self.approve))
            return "y"
        ui.inspect_controls("Notepad", request_user=approve)
        ui.inspect_controls("Notepad", request_user=self.approve)
        self.assertEqual(self.worker.call_count, 2)
        self.approve.assert_called_once()

    def test_duplicate_matches_are_explicitly_ambiguous(self):
        self.worker.return_value = ([BUTTON, replace(BUTTON, bounds=(100, 80, 180, 100))], False, 5)
        reply = ui.run_control_command("find button Save as in window Notepad", request_user=self.approve)
        self.assertIn("Multiple matching controls", reply)
        self.assertIn("No unique target", reply)

    def test_partial_single_match_not_claimed_unique(self):
        self.worker.return_value = ([BUTTON], True, 400)
        reply = ui.run_control_command("find button Save as in window Notepad", request_user=self.approve)
        self.assertIn("uniqueness is not confirmed", reply)

    def test_no_match_and_partial_not_proof_absence(self):
        self.worker.return_value = ([], True, 400)
        reply = ui.run_control_command("find control Settings in Notepad window", request_user=self.approve)
        self.assertIn("Partial inspection", reply)
        self.assertIn("absence is not confirmed", reply)
        self.assertIn("separate approved screen search", reply)

    def test_direct_routes_control_before_ocr_and_no_model(self):
        planner = Mock()
        context = SessionContext(Mock())
        with patch("veyl.router.run_screen_command") as screen:
            reply = route_request("where is button Save as in Notepad window?", planner=planner,
                                  context=context, apps=Mock(), window_session=Mock(),
                                  read_command=Mock(), request_user=self.approve)
        self.assertIn("Save as", reply)
        screen.assert_not_called()
        planner.understand.assert_not_called()
        context.executor.assert_not_called()
        self.assertIsNone(context.path)

    def test_natural_suffix_role_and_question_list(self):
        for phrase in ("where is the Save as button in Notepad window?",
                       'find "Save as" button in window Notepad'):
            reply = ui.run_control_command(phrase, request_user=self.approve)
            self.assertIn("Save as", reply)
            self.assertEqual(self.worker.call_args.args[1], ui.Selector(50000, "Save as"))
        ui.run_control_command("what buttons are in Notepad window?", request_user=self.approve)
        self.assertEqual(self.worker.call_args.args[1], ui.Selector(50000))

    def test_model_and_unsupported_actions_never_inspect(self):
        planner = Mock()
        for command, allowed in (("find button Save in window Notepad", False),
                                 ("click button Save in window Notepad", True),
                                 ("find button Save in window Notepad then delete report.txt", True),
                                 ("find Save button in Notepad window then delete report.txt", True),
                                 ("click Save button in Notepad window", True),
                                 ("don't list controls in window Notepad", True)):
            reply = route_request(command, planner=planner, context=SessionContext(Mock()),
                                  apps=Mock(), window_session=Mock(), read_command=Mock(),
                                  request_user=self.approve, allow_model=allowed)
            self.assertIsNotNone(reply)
        self.worker.assert_not_called()
        self.approve.assert_not_called()
        planner.understand.assert_not_called()

    def test_unsupported_control_scope_or_actions_cannot_fall_into_ocr_or_model(self):
        planner = Mock()
        for command in ("find button Save on screen", "find Save button on screen",
                        "list buttons", "list buttons in 'My App' window after that",
                        "click Save in Notepad", "press Enter", "scroll down"):
            with self.subTest(command=command), patch("veyl.router.run_screen_command") as screen:
                reply = route_request(command, planner=planner, context=SessionContext(Mock()),
                                      apps=Mock(), window_session=Mock(), read_command=Mock(),
                                      request_user=self.approve)
                self.assertIn("No control action taken", reply)
                screen.assert_not_called()
        self.worker.assert_not_called()
        planner.understand.assert_not_called()

    def test_filename_and_quoted_text_not_misclassified_as_controls(self):
        for command in ('find button.txt', 'find file called button.txt',
                        'find "button" in window Notepad', 'find "button Save" on screen',
                        'find button.txt in window Notepad'):
            with self.subTest(command=command):
                self.assertFalse(ui.looks_like_control_request(command))

    def test_list_plural_and_status(self):
        for phrase, role in (("list checkboxes in window Notepad", 50002),
                             ("list combo boxes in window Notepad", 50003),
                             ("list edit fields in window Notepad", ui.EDIT)):
            ui.run_control_command(phrase, request_user=self.approve)
            self.assertEqual(self.worker.call_args.args[1].kind, role)
        before = self.worker.call_count
        self.assertIn("No inspection", ui.run_control_command("controls status"))
        self.assertEqual(self.worker.call_count, before)

    def test_dependency_unavailable_does_not_prompt_or_capture(self):
        with patch.object(ui, "_available", return_value=False):
            reply = ui.inspect_controls("Notepad", request_user=self.approve)
        self.assertIn("comtypes", reply)
        self.approve.assert_not_called()
        self.worker.assert_not_called()


class WorkerLaunchTests(unittest.TestCase):
    def test_fixed_process_args_no_shell_and_bounded_timeout(self):
        with patch.object(ui.subprocess, "run", return_value=Mock(returncode=0, stdout=response(BUTTON))) as run:
            rows, _, _ = ui._inspect_worker(AREA, ui.Selector(), "Notepad")
        self.assertEqual(rows, [BUTTON])
        args, kwargs = run.call_args
        self.assertEqual(args[0], [sys.executable, "-E", "-s", "-m", "veyl.uia_worker"])
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["timeout"], ui.WORKER_TIMEOUT)
        self.assertEqual(Path(kwargs["cwd"]), Path(ui.__file__).resolve().parent.parent)
        self.assertNotIn("script", json.loads(kwargs["input"]))

    def test_timeout_failure_and_error_text_never_exposed(self):
        with patch.object(ui.subprocess, "run", side_effect=subprocess.TimeoutExpired("worker", 12)):
            with self.assertRaisesRegex(PathDenied, "timed out"):
                ui._inspect_worker(AREA, ui.Selector(), "Notepad")
        with patch.object(ui.subprocess, "run", return_value=Mock(returncode=1, stdout=b"private")):
            with self.assertRaises(PathDenied) as exc:
                ui._inspect_worker(AREA, ui.Selector(), "Notepad")
            self.assertNotIn("private", str(exc.exception))
