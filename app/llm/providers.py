"""Resolve chat endpoints exclusively from server configuration."""
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import urlsplit

from app.core.config import settings

Provider = Literal["local", "cloud"]


def local_port(url: str) -> int | None:
    try:
        address = urlsplit(url)
        if address.hostname in {"127.0.0.1", "localhost", "::1"}:
            return address.port or {"http": 80, "https": 443}.get(address.scheme)
    except ValueError:
        pass
    return None


@dataclass(frozen=True)
class ChatModel:
    provider: Provider
    model: str
    base_url: str = field(repr=False)
    api_key: str = field(repr=False)

    @property
    def on_device(self) -> bool:
        return self.provider == "local" and local_port(self.base_url) is not None

    @property
    def issue(self) -> str | None:
        prefix = "CLOUD_LLM" if self.provider == "cloud" else "LLM"
        for name, value in (("MODEL", self.model), ("BASE_URL", self.base_url), ("API_KEY", self.api_key)):
            if not value.strip():
                return f"请在 .env 中设置 {prefix}_{name}，然后重启后端。"
        return None


def configured_model(provider: Provider) -> ChatModel:
    if provider == "cloud":
        return ChatModel(provider, settings.cloud_llm_model, settings.cloud_llm_base_url, settings.cloud_llm_api_key)
    return ChatModel(provider, settings.llm_model, settings.llm_base_url, settings.llm_api_key)


# The memory worker and non-HTTP callers keep the process default.
request_model: ContextVar[ChatModel | None] = ContextVar("request_model", default=None)


def current_model() -> ChatModel:
    return request_model.get() or configured_model(settings.llm_provider)
