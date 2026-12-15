"""FastAPI 应用入口与健康检查端点测试。"""

import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from fastapi.testclient import TestClient

from app.api.health import _open_models
from app.core.config import settings
from app.main import app


class HealthApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_root_returns_service_message(self):
        response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"message": "Local RAG System 正在运行"})

    def test_health_returns_ok(self):
        response = self.client.get("/health")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_health_rejects_unsupported_method(self):
        response = self.client.post("/health")

        self.assertEqual(response.status_code, 405)

    @patch("app.api.health._check_openai_compatible_endpoint")
    @patch("app.api.health._check_qdrant")
    def test_readiness_returns_dependency_status(
        self,
        qdrant_check,
        endpoint_check,
    ):
        response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ready")
        self.assertEqual(qdrant_check.call_count, 1)
        self.assertEqual(endpoint_check.call_count, 2)

    @patch("app.api.health._check_openai_compatible_endpoint")
    @patch("app.api.health._check_qdrant", side_effect=RuntimeError("offline"))
    def test_readiness_returns_503_when_dependency_is_unavailable(
        self,
        _qdrant_check,
        _endpoint_check,
    ):
        response = self.client.get("/health/ready")

        self.assertEqual(response.status_code, 503)
        body = response.json()
        self.assertEqual(body["status"], "not_ready")
        self.assertEqual(body["dependencies"]["qdrant"]["status"], "unavailable")

    @patch("app.api.health.urlopen")
    @patch("app.api.health.build_opener")
    def test_only_loopback_model_checks_bypass_system_proxy(self, opener, urlopen):
        local = Request("http://127.0.0.1:1234/v1/models")
        cloud = Request("https://example.invalid/models")
        _open_models(local)
        _open_models(cloud)
        self.assertEqual(opener.call_args.args[0].proxies, {})
        opener.return_value.open.assert_called_once_with(local, timeout=settings.dependency_check_timeout_seconds)
        urlopen.assert_called_once_with(cloud, timeout=settings.dependency_check_timeout_seconds)

    @patch("app.api.health._check_qdrant")
    @patch("app.api.health._open_models")
    def test_selected_models_check_ports_without_exposing_secrets(self, urlopen, _qdrant):
        urlopen.side_effect = [io.BytesIO(b'{"data":[{"id":"local-chat"}]}'),
                               URLError(ConnectionRefusedError("private address"))]
        with patch.multiple(settings, llm_provider="cloud", llm_model="local-chat",
                            llm_base_url="http://127.0.0.1:8000/v1", llm_api_key="placeholder",
                            embedding_base_url="http://localhost:4321/v1", embedding_model="test-embed",
                            app_api_key="app-test"):
            url = "/health/ready?provider=local"
            self.assertEqual(self.client.get(url).status_code, 401)
            response = self.client.get(url, headers={"X-API-Key": "app-test"})
        self.assertEqual(response.status_code, 503)
        self.assertNotRegex(response.text, "private address|placeholder|localhost|127.0.0.1")
        self.assertEqual([call.args[0].full_url for call in urlopen.call_args_list], [
            "http://127.0.0.1:8000/v1/models", "http://localhost:4321/v1/models"])
        data = response.json()["dependencies"]
        self.assertEqual(data["llm"], {"status": "ok", "model": "local-chat", "port": 8000})
        self.assertEqual(data["embedding"]["reason"], "connection_refused")
        self.assertEqual(data["embedding"]["port"], 4321)

    @patch("app.api.health._check_qdrant")
    @patch("app.api.health._open_models")
    def test_public_check_rejects_wrong_model_and_html_on_live_port(self, urlopen, _qdrant):
        urlopen.side_effect = [io.BytesIO(b'{"data":[{"id":"other-model"}]}'), io.BytesIO(b"<html>")]
        with patch.multiple(settings, app_api_key="app-test", llm_provider="local", llm_model="sample"):
            response = self.client.get("/health/ready")
        self.assertEqual(response.status_code, 503)
        data = response.json()["dependencies"]
        self.assertEqual(data["llm"]["reason"], "model_missing")
        self.assertEqual(data["embedding"]["reason"], "invalid_response")
        self.assertNotRegex(response.text, "other-model|sample|port|<html>")

    @patch("app.api.health._check_qdrant")
    @patch("app.api.health._open_models")
    def test_cloud_auth_and_embedding_timeout_are_distinct(self, urlopen, _qdrant):
        urlopen.side_effect = [HTTPError("https://example.invalid", 401, "secret", {}, None),
                               URLError(TimeoutError())]
        with patch.multiple(settings, llm_provider="local", cloud_llm_api_key="cloud-test",
                            cloud_llm_base_url="https://example.invalid"):
            response = self.client.get("/health/ready?provider=cloud")
        data = response.json()["dependencies"]
        self.assertEqual(data["llm"]["reason"], "unauthorized")
        self.assertEqual(data["embedding"]["reason"], "timeout")
        self.assertNotRegex(response.text, "example.invalid|secret|cloud-test")

    @patch("app.api.health._check_qdrant")
    @patch("app.api.health._open_models")
    def test_missing_key_does_not_probe_cloud_and_bad_provider_is_rejected(self, urlopen, _qdrant):
        urlopen.return_value = io.BytesIO(b'{"data":[{"id":"embed"}]}')
        with patch.multiple(settings, llm_provider="local", cloud_llm_api_key="", embedding_model="embed"):
            self.assertEqual(self.client.get("/health/ready?provider=other").status_code, 422)
            response = self.client.get("/health/ready?provider=cloud")
        data = response.json()["dependencies"]
        self.assertEqual(data["llm"]["reason"], "not_configured")
        self.assertEqual(data["embedding"]["status"], "ok")
        urlopen.assert_called_once()

    def test_openapi_exposes_core_routes(self):
        response = self.client.get("/openapi.json")

        self.assertEqual(response.status_code, 200)
        paths = response.json()["paths"]
        self.assertIn("/health", paths)
        self.assertIn("/health/ready", paths)
        self.assertIn("/documents/upload", paths)
        self.assertIn("/rag/query", paths)
        self.assertIn("/rag/query/stream", paths)
        self.assertIn("/conversations", paths)

    def test_optional_api_key_protects_non_health_routes(self):
        with patch.object(settings, "app_api_key", "test-secret"):
            rejected = self.client.get("/documents")
            health_like_non_route = self.client.get("/health-private")
            unknown_health_child = self.client.get("/health/private")
            accepted_by_middleware = self.client.post(
                "/rag/query",
                headers={"X-API-Key": "test-secret"},
                json={},
            )
            health = self.client.get("/health")

        self.assertEqual(rejected.status_code, 401)
        self.assertEqual(health_like_non_route.status_code, 401)
        self.assertEqual(unknown_health_child.status_code, 401)
        # Missing question reaches Pydantic validation, proving middleware
        # accepted the supplied key without invoking external dependencies.
        self.assertEqual(accepted_by_middleware.status_code, 422)
        self.assertEqual(health.status_code, 200)

    def test_api_key_rejection_keeps_cors_headers(self):
        origin = "http://127.0.0.1:5173"
        with patch.object(settings, "app_api_key", "test-secret"):
            response = self.client.get(
                "/documents",
                headers={"Origin": origin},
            )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(
            response.headers["Access-Control-Allow-Origin"],
            origin,
        )

    def test_responses_include_request_id(self):
        response = self.client.get(
            "/health",
            headers={"X-Request-ID": "request-test-1"},
        )

        self.assertEqual(response.headers["X-Request-ID"], "request-test-1")


if __name__ == "__main__":
    unittest.main()
