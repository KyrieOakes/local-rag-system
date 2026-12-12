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

    def test_running_dependencies_left_alone(self):
        with patch.object(launcher, "listening", return_value=True), patch.object(
            launcher.subprocess, "run"
        ) as command:
            launcher.start_dependencies()
            command.assert_not_called()
