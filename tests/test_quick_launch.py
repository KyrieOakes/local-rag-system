import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from scripts import run_memory_demo as launcher


class QuickLaunchTests(unittest.TestCase):
    def test_unrelated_port_is_not_reused(self):
        with patch.object(launcher, "urlopen", return_value=io.BytesIO(b"other app")):
            self.assertFalse(launcher.running_app())

    def test_duplicate_launch_only_opens_browser(self):
        with patch("sys.argv", ["demo", "--open"]), patch.object(
            launcher, "listening", return_value=True
        ), patch.object(launcher, "running_app", return_value=True), patch.object(
            launcher, "open_page"
        ) as show, patch.object(launcher.subprocess, "Popen") as spawn, patch.object(
            launcher.Path, "is_file", return_value=True
        ), patch.object(launcher.shutil, "which", return_value="/bin/node"):
            self.assertEqual(launcher.main(), 0)
            spawn.assert_not_called()
            show.assert_called_once()

    def test_offline_model_does_not_block_opening_existing_chat(self):
        body = {"dependencies": {"llm": {"status": "unavailable"},
                                 "embedding": {"status": "ok"}, "qdrant": {"status": "ok"}}}
        offline = HTTPError(launcher.READY, 503, "Unavailable", {}, io.BytesIO(json.dumps(body).encode()))
        with patch.object(launcher, "urlopen", side_effect=[io.BytesIO(b"Local RAG"), offline]):
            self.assertTrue(launcher.running_app())

    def test_workspace_separate_ports_and_collection(self):
        with patch("sys.argv", ["demo", "--workspace"]), patch.object(
            launcher.subprocess, "run"
        ) as ingest, patch.object(launcher.subprocess, "Popen") as spawn, patch.object(
            launcher.Path, "is_file", return_value=True
        ), patch.object(launcher.shutil, "which", return_value="/bin/node"):
            spawn.return_value.poll.return_value = 0
            spawn.return_value.returncode = 0
            self.assertEqual(launcher.main(), 0)
        self.assertIn("examples/workspace", ingest.call_args.args[0])
        backend, web = spawn.call_args_list
        env = backend.kwargs["env"]
        self.assertIn("8002", backend.args[0])
        self.assertEqual(env["QDRANT_COLLECTION"], "workspace_zh_v2")
        self.assertEqual(env["CONVERSATION_DB_PATH"], "data/workspace_zh_v2_demo.db")
        self.assertIn("http://127.0.0.1:5174", json.loads(env["CORS_ORIGINS"]))
        self.assertIn("5174", web.args[0])
        self.assertEqual(web.kwargs["env"]["VITE_API_BASE_URL"], "http://127.0.0.1:8002")

    def test_running_dependencies_left_alone(self):
        with patch.object(launcher, "listening", return_value=True), patch.object(
            launcher.subprocess, "run"
        ) as command:
            launcher.start_dependencies()
            command.assert_not_called()
