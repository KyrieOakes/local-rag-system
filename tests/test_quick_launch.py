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

    def test_cloud_launch_skips_splash_and_preserves_provider(self):
        from app.core.config import settings
        with patch.object(settings, "llm_provider", "cloud"), patch.object(
            launcher, "listening", return_value=True
        ) as listening, patch.object(launcher.subprocess, "Popen") as spawn, patch(
            "sys.argv", ["demo"]
        ), patch.object(launcher.Path, "is_file", return_value=True), patch.object(
            launcher.shutil, "which", return_value="/bin/node"
        ):
            launcher.start_dependencies()
            self.assertNotIn(8000, [c.args[0] for c in listening.call_args_list])
            spawn.return_value.poll.return_value = 0
            spawn.return_value.returncode = 0
            self.assertEqual(launcher.main(), 0)
            self.assertEqual(spawn.call_args_list[0].kwargs["env"]["LLM_PROVIDER"], "cloud")
            self.assertIn(settings.cloud_llm_model, launcher.service_names()[0][1])

    def test_old_chats_are_not_automatically_backfilled_to_cloud(self):
        from app.rag import memory_worker as worker
        from app.core.config import settings
        with patch.multiple(settings, llm_provider="cloud", memory_worker_enabled=True,
                            cloud_memory_worker_enabled=False), patch.object(
            worker, "_worker", None
        ), patch.object(worker, "ConversationMemoryWorker") as start:
            worker.start_memory_worker()
            start.assert_not_called()
            with patch.object(settings, "cloud_memory_worker_enabled", True):
                worker.start_memory_worker()
                start.return_value.start.assert_called_once()

    def test_running_dependencies_left_alone(self):
        with patch.object(launcher, "listening", return_value=True), patch.object(
            launcher.subprocess, "run"
        ) as command:
            launcher.start_dependencies()
            command.assert_not_called()
