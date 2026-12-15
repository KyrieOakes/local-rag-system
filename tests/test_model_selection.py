"""Offline API checks for request-local chat configuration and privacy decisions."""
import asyncio
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from httpx import ASGITransport, AsyncClient

from app.api.model import select_model
from app.core.config import settings
from app.llm.local_llm import get_llm
from app.llm.providers import current_model
from app.main import app
from app.services.upload_digest import collect
from app.services.workspace.model import on_device


class ModelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(
            settings, app_api_key="", llm_provider="cloud",
            llm_model="local-a", llm_base_url="http://127.0.0.1:8000/v1", llm_api_key="test-local-key",
            cloud_llm_model="cloud-b", cloud_llm_base_url="https://example.invalid", cloud_llm_api_key="test-cloud-key",
        ))
        self.client = TestClient(app)

    def test_options_expose_only_safe_configuration_and_require_app_auth(self):
        with patch.object(settings, "app_api_key", "test"):
            self.assertEqual(self.client.get("/rag/models").status_code, 401)
            result = self.client.get("/rag/models", headers={"X-API-Key": "test"})
        self.assertIn("no-store", result.headers["cache-control"])
        self.assertEqual(result.json(), {"default": "cloud", "options": [
            {"provider": "local", "model": "local-a", "remote": False, "issue": None},
            {"provider": "cloud", "model": "cloud-b", "remote": True, "issue": None},
        ]})
        with patch.object(settings, "llm_base_url", "https://other.invalid"):
            self.assertTrue(self.client.get("/rag/models").json()["options"][0]["remote"])

    def test_invalid_or_unconfigured_choice_cannot_silently_fall_back(self):
        with patch.multiple(settings, llm_provider="local", cloud_llm_api_key=""), patch(
                "app.api.rag.query_rag") as query, patch("app.api.rag.query_rag_stream") as stream:
            option = self.client.get("/rag/models").json()["options"][1]
            self.assertIn("CLOUD_LLM_API_KEY", option["issue"])
            for path in ("/rag/query", "/rag/query/stream"):
                for provider in ("cloud", "unknown", "https://example.invalid"):
                    result = self.client.post(path, json={"question": "你好", "provider": provider})
                    self.assertEqual(result.status_code, 422)
            query.assert_not_called()
            stream.assert_not_called()

    def test_json_client_and_privacy_match_selected_provider_then_default(self):
        def answer(**params):
            client = get_llm(101)
            self.assertFalse(params["allow_remote_upload"] or params["allow_remote_fields"])
            return dict(question=params["question"], answer=f"{client['model']} {on_device()}",
                        conversation_id="demo", routing="direct", sources=[])
        with patch("app.api.rag.query_rag", answer), patch(
                "app.llm.local_llm.ChatOpenAI", side_effect=lambda **kw: kw) as factory:
            for choice, expected in [({"provider": "local"}, "local-a True"), ({}, "cloud-b False")]:
                res = self.client.post("/rag/query", json={"question": "你好", **choice})
                self.assertEqual(res.json()["answer"], expected)
                self.assertEqual(factory.call_args.kwargs["max_tokens"], 101)
            self.assertEqual([c.kwargs["api_key"] for c in factory.call_args_list],
                             ["test-local-key", "test-cloud-key"])
            self.assertEqual(settings.llm_provider, "cloud")

    def test_overlapping_sse_requests_keep_model_in_worker_and_after_yield(self):
        async def exercise():
            barrier = asyncio.Barrier(2)

            async def stream(**kwargs):
                yield f"data: {current_model().model}\n\n"
                await asyncio.wait_for(barrier.wait(), 3)
                yield f"data: {await asyncio.to_thread(on_device)} {current_model().model}\n\n"

            with patch("app.api.rag.query_rag_stream", stream):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
                    return await asyncio.gather(*(client.post(
                        "/rag/query/stream", json={"provider": provider, "question": "你好"}
                    ) for provider in ("local", "cloud")))

        local, cloud = asyncio.run(exercise())
        self.assertEqual(local.text, "data: local-a\n\ndata: True local-a\n\n")
        self.assertEqual(cloud.text, "data: cloud-b\n\ndata: False cloud-b\n\n")

    def test_upload_read_threads_inherit_choice_even_when_default_is_cloud(self):
        def read(request, batch, doc):
            return SimpleNamespace(doc=doc, local=on_device())
        with select_model("local"):
            notes = collect(SimpleNamespace(allow_remote=False), None,
                            [{"position": 1}, {"position": 2}], read, None, None)
        self.assertEqual([note.local for note in notes], [True, True])
        self.assertFalse(on_device())

    def test_workspace_read_uses_selected_model_without_granting_permission(self):
        def assist(*args, **kwargs):
            return {"local": on_device(), "consent": kwargs["allow_remote"]}
        with patch("app.api.workspace.assist", assist):
            for provider in ("local", "cloud"):
                res = self.client.post("/workspace/read", json={
                    "provider": provider, "document_id": str(uuid4()), "version_id": "v1", "intent": "summary",
                })
                self.assertEqual(res.json(), {"local": provider == "local", "consent": False})

    def test_manual_brief_does_not_require_a_configured_chat_model(self):
        with patch.multiple(settings, llm_provider="local", cloud_llm_api_key=""), patch(
                "app.api.workspace.read_sources", return_value=[]), patch(
                "app.api.workspace.generate", return_value={"ai_count": 0}) as generate:
            result = self.client.post("/workspace/brief", json={
                "provider": "cloud", "use_ai": False, "mode": "meeting", "revision": "a" * 24,
                "documents": [{"document_id": str(uuid4()), "version_id": "v1"}],
            })
        self.assertEqual(result.status_code, 200)
        self.assertFalse(generate.call_args.kwargs["use_ai"])
