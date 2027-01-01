"""Model calls cannot wait indefinitely for a silent Ollama HTTP server."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import find_spec
import os
import sys
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx

from veyl.ollama_planner import OllamaPlanner, _chat, _generate, model_status
from veyl.performance import ModelSettings
from veyl.session import SessionContext
from veyl.understanding import propose


class ModelTimeoutTests(unittest.TestCase):
    def test_timeout_config_default_and_bounds(self):
        self.assertEqual(ModelSettings.load({}).timeout_seconds, 180)
        self.assertEqual(ModelSettings.load({"VEYL_OLLAMA_TIMEOUT": "60"}).timeout_seconds, 60)
        for raw in ("0", "-1", "601", "forever"):
            settings = ModelSettings.load({"VEYL_OLLAMA_TIMEOUT": raw})
            self.assertEqual(settings.timeout_seconds, 180)
            self.assertIn("VEYL_OLLAMA_TIMEOUT", str(settings.warnings))

    def test_all_transport_calls_use_finite_timeouts_and_close_client(self):
        client = Mock()
        manager = Mock()
        manager.__enter__ = Mock(return_value=client)
        manager.__exit__ = Mock(return_value=False)
        factory = Mock(return_value=manager)
        with patch.dict(sys.modules, {"ollama": SimpleNamespace(Client=factory)}):
            _chat(timeout_seconds=30, model="demo")
            _generate(timeout_seconds=45, model="demo")
            model_status(timeout_seconds=60)
        for call, value in zip(factory.call_args_list, (30, 45, 60), strict=True):
            timeout = call.kwargs["timeout"]
            self.assertEqual((timeout.read, timeout.write, timeout.pool, timeout.connect),
                             (value, value, value, 5))
        self.assertEqual(manager.__exit__.call_count, 3)
        client.chat.assert_called_once_with(model="demo")
        client.generate.assert_called_once_with(model="demo")
        client.ps.assert_called_once_with()

    def test_transport_timeout_is_safe_actionable_and_records_error(self):
        client = Mock()
        manager = Mock()
        manager.__enter__ = Mock(return_value=client)
        manager.__exit__ = Mock(return_value=False)
        client.chat.side_effect = httpx.ReadTimeout("private request")
        planner = OllamaPlanner("test", settings=ModelSettings(timeout_seconds=30))
        context = SessionContext(Mock())
        dispatch = Mock()
        with patch.dict(sys.modules, {"ollama": SimpleNamespace(Client=Mock(return_value=manager))}):
            result = propose("report needs a new name final", planner.understand, context, dispatch)
        self.assertIn("timed out", result)
        self.assertIn("No action taken", result)
        self.assertNotIn("private request", result)
        self.assertIsNone(context.language_dialogue)
        self.assertEqual(planner.performance.inference_calls, 1)
        self.assertEqual(planner.performance.inference_errors, 1)
        self.assertFalse(planner.performance.model_samples)
        manager.__exit__.assert_called_once()
        dispatch.assert_not_called()
        context.executor.assert_not_called()

    def test_warm_up_uses_configured_timeout(self):
        planner = OllamaPlanner("test", settings=ModelSettings(timeout_seconds=75))
        with patch("veyl.ollama_planner._generate", return_value={}) as generate:
            self.assertIn("completed", planner.warm_up())
        self.assertEqual(generate.call_args.kwargs["timeout_seconds"], 75)

    @unittest.skipUnless(find_spec("ollama") is not None, "requires installed Ollama Python client")
    def test_real_client_times_out_against_silent_loopback_server(self):
        received = Event()
        release = Event()
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                received.set()
                release.wait(3)
            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host = f"http://127.0.0.1:{server.server_address[1]}"
            with patch.dict(os.environ, {"OLLAMA_HOST": host, "NO_PROXY": "127.0.0.1",
                                         "no_proxy": "127.0.0.1"}):
                with self.assertRaisesRegex(TimeoutError, "configured timeout"):
                    _chat(timeout_seconds=.5, model="test-model",
                          messages=[{"role":"user", "content":"synthetic test"}])
            self.assertTrue(received.is_set())
        finally:
            release.set()
            server.shutdown()
            server.server_close()
            thread.join(2)
