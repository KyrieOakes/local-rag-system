"""Liveness and dependency-readiness endpoints."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from qdrant_client import QdrantClient

from app.core.config import settings
from app.llm.providers import Provider, configured_model, local_port

router = APIRouter(prefix="/health", tags=["Health"])


@router.get("")
def health_check():
    """Process liveness only; intentionally does not touch dependencies."""
    return {"status": "ok"}


def _check_qdrant() -> None:
    client = QdrantClient(
        url=settings.qdrant_url,
        timeout=settings.dependency_check_timeout_seconds,
    )
    try:
        client.get_collections()
    finally:
        client.close()


class ModelNotListed(Exception):
    pass


def _open_models(request: Request):
    # System proxies can turn a closed loopback port into a gateway error.
    open_url = build_opener(ProxyHandler({})).open if local_port(request.full_url) else urlopen
    return open_url(request, timeout=settings.dependency_check_timeout_seconds)


def _check_openai_compatible_endpoint(base_url: str, api_key: str, model: str) -> None:
    request = Request(f"{base_url.rstrip('/')}/models", headers={"Accept": "application/json"})
    request.add_unredirected_header("Authorization", f"Bearer {api_key}")
    with _open_models(request) as response:
        # A web page on the expected port is not a functioning /models API.
        payload = json.loads(response.read(1024 * 1024))
    models = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(models, list) or any(
        not isinstance(item, dict) or not isinstance(item.get("id"), str) for item in models
    ):
        raise ValueError("Invalid model list")
    if not any(item["id"] == model for item in models):
        raise ModelNotListed


def _reason(exc: Exception) -> str:
    if isinstance(exc, ModelNotListed):
        return "model_missing"
    if isinstance(exc, HTTPError):
        return {401: "unauthorized", 403: "unauthorized", 404: "wrong_endpoint",
                429: "rate_limited"}.get(exc.code, "http_error")
    if isinstance(exc, URLError):
        exc = exc.reason
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, ConnectionRefusedError):
        return "connection_refused"
    if isinstance(exc, ValueError):
        return "invalid_response"
    return "unreachable"


def _dependency_status(check) -> dict:
    try:
        check()
        return {"status": "ok"}
    except Exception as exc:  # dependency clients expose provider-specific exceptions
        return {
            "status": "unavailable",
            "error": type(exc).__name__,
            "reason": _reason(exc),
        }


@router.get("/ready")
def readiness_check(provider: Provider | None = None):
    """Probe the default for launchers, or the selected chat service for the UI."""
    llm = configured_model(provider or settings.llm_provider)
    dependencies = {
        "qdrant": _dependency_status(_check_qdrant),
        "llm": {"status": "unavailable", "reason": "not_configured"} if llm.issue else _dependency_status(
            lambda: _check_openai_compatible_endpoint(llm.base_url, llm.api_key, llm.model)
        ),
        "embedding": _dependency_status(
            lambda: _check_openai_compatible_endpoint(
                settings.embedding_base_url,
                settings.embedding_api_key,
                settings.embedding_model,
            )
        ),
    }
    # Only the authenticated UI variant includes model IDs and local port numbers.
    if provider is not None:
        dependencies["llm"].update(model=llm.model, port=local_port(llm.base_url))
        dependencies["embedding"].update(model=settings.embedding_model, port=local_port(settings.embedding_base_url))
        dependencies["qdrant"].update(port=local_port(settings.qdrant_url))
    ready = all(item["status"] == "ok" for item in dependencies.values())
    payload = {
        "status": "ready" if ready else "not_ready",
        "dependencies": dependencies,
    }
    return JSONResponse(payload, status_code=200 if ready else 503, headers={"Cache-Control": "no-store"})
