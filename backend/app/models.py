"""服务端模型配置与单次请求。调用方负责授权、分批、并发预算和有限重试。"""

import hashlib
import json
import math
import os
import re
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx
from dotenv import dotenv_values

from .config import ROOT

# 对完整 Base URL 做匹配，拒绝凭据、端口、查询、片段和非官方主机。
_BAILIAN = re.compile(
    r"https://(?:dashscope(?:-intl|-us)?\.aliyuncs\.com|"
    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\."
    r"(?:cn-beijing|cn-hongkong|ap-southeast-1|us-east-1)\.maas\.aliyuncs\.com)"
    r"/compatible-mode/v1"
)
DEEPSEEK_URL = "https://api.deepseek.com"
DEEPSEEK_FLASH = "deepseek-flash"
SPLASH_URL = "http://127.0.0.1:8000"
SPLASH_MODEL = "local/UD-Q4_K_M"
_SILICONFLOW = "https://api.siliconflow.cn/v1"
_MODEL_SETTING = re.compile(r"LLM_([1-9][0-9]*)_(?:MODEL|DISPLAY_NAME|BASE_URL|API_KEY)")


def _settings(values: dict[str, str] | None) -> dict[str, str]:
    if values is None:
        values = {**dotenv_values(ROOT / ".env", interpolate=False), **os.environ}
    return {
        k: (v or "").strip()
        for k, v in values.items()
        if k.startswith(("LLM_", "EMBEDDING_", "LOCAL_EMBEDDING_", "LOCAL_RERANK_", "RERANK_"))
    }


def _key_valid(key: str) -> bool:
    return bool(re.fullmatch(r"[a-zA-Z0-9._~+/=-]+", key))


def _number(value: str) -> int:
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,8}", value) else 0


def load_model_registry(values: dict[str, str] | None = None) -> dict:
    """只暴露编号、显示名、配置和本机标志，缺省模型配置错误时不暗中切换。"""
    env = _settings(values)
    keys = [v for k, v in env.items() if k.endswith("_API_KEY") and v]
    ids = {match[1] for key in env if (match := _MODEL_SETTING.fullmatch(key))}
    default = env.get("LLM_DEFAULT_ID", "1")
    if not re.fullmatch(r"[1-9][0-9]*", default):
        default = ""
    models = []
    for number in sorted(ids, key=lambda n: (len(n), n)):
        prefix = f"LLM_{number}_"
        name = env.get(prefix + "DISPLAY_NAME", "")
        endpoint = env.get(prefix + "BASE_URL", "").removesuffix("/")
        key = env.get(prefix + "API_KEY", "")
        if (
            not name.isprintable()
            or any(secret in name for secret in keys)
            or any(
                part in name.lower()
                for part in ("://", "aliyuncs.com", "siliconflow.cn", "deepseek.com")
            )
        ):
            name = ""
        model = env.get(prefix + "MODEL", "")
        local = model == SPLASH_MODEL
        if local:
            # 仅限指定的本机模型与端口。无鉴权也可用，禁止沿用其他服务的凭据。
            valid = endpoint == SPLASH_URL and (
                not key or (_key_valid(key) and keys.count(key) == 1)
            )
        else:
            valid = _key_valid(key) and (
                endpoint == DEEPSEEK_URL
                if model == DEEPSEEK_FLASH
                else _BAILIAN.fullmatch(endpoint)
            )
        models.append(
            {
                "id": number,
                "display_name": name or f"模型 {number}",
                "configured": bool(name and model and valid),
                **({"local": True} if local else {}),
            }
        )
    return {
        "models": models,
        "default_id": default,
        "default_configured": any(m["id"] == default and m["configured"] for m in models),
    }


class _MeterRequired(Exception):
    """缺少计量时不允许真实调用。"""


@contextmanager
def _post(
    url: str,
    key: str,
    body: dict,
    transport: httpx.BaseTransport | None,
    *,
    meter,
    provider: str,
    operation: str,
    item_count: int,
):
    if meter is None and not isinstance(transport, httpx.MockTransport):
        raise _MeterRequired
    if (
        operation == "embedding"
        and not isinstance(transport, httpx.MockTransport)
        and (provider != "lmstudio" or url != LM_STUDIO + "/embeddings")
    ):
        raise EmbeddingError("embedding_local_only", "向量化仅允许本机 LM Studio。")
    tracking = (
        meter.track(
            provider=provider, model=body["model"], operation=operation, item_count=item_count
        )
        if meter is not None
        else nullcontext()
    )
    with tracking as usage:
        if meter is not None and not callable(getattr(usage, "observe", None)):
            raise _MeterRequired
        # 禁止隐式环境代理、重定向和客户端自动重试，保证每次外发单独计量。
        with httpx.Client(
            timeout=httpx.Timeout(90 if provider == "lmstudio" else 20, connect=5),
            transport=transport,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            response = client.post(
                url, headers={"Authorization": f"Bearer {key}"} if key else {}, json=body
            )
        try:
            payload = response.json()
        except (ValueError, RecursionError):
            response.raise_for_status()
            raise
        if usage is not None:
            if provider == "lmstudio" and isinstance(payload, dict):
                tokens = payload.get("usage")
                if isinstance(tokens, dict) and not (
                    tokens.get("total_tokens") or tokens.get("prompt_tokens")
                ):
                    payload = dict(payload, usage={})
            usage.observe(payload)
        response.raise_for_status()
        if not isinstance(payload, dict):
            raise TypeError
        # 供应商可能已收费，但响应内容仍有误。校验完结果后再结束本次计量。
        yield payload


def _retry_after(response: httpx.Response) -> float | None:
    if response.status_code not in (429, 503):
        return None
    header = response.headers.get("Retry-After", "").strip()
    if not header:
        return None
    try:
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", header):
            seconds = float(header)
        else:
            when = parsedate_to_datetime(header)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = (when - datetime.now(UTC)).total_seconds()
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0.0, min(seconds, 300.0))


def _ordered(rows: list, count: int, field_name: str) -> list:
    """按输入下标绑定结果。拒绝重复、缺失、布尔及越界下标。"""
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError
    ordered = [None] * count
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError
        i = row.get("index")
        if type(i) is not int or not 0 <= i < count or ordered[i] is not None:
            raise ValueError
        if row.get(field_name) is None:
            raise ValueError
        ordered[i] = row[field_name]
    return ordered


def _finite(number) -> bool:
    return type(number) in (int, float) and math.isfinite(number)


class EmbeddingError(Exception):
    def __init__(
        self, code: str, message: str, retryable: bool = False, retry_after: float | None = None
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    model: str
    tokens: int | None


def _input_valid(text: str) -> bool:
    if not isinstance(text, str) or not text.strip() or "\0" in text:
        return False
    try:
        # 本地按 UTF-8 字节保守限制单条长度，避免缺少分词器时低估 token。
        return len(text.encode("utf-8")) <= 8192
    except UnicodeError:
        return False


@dataclass(frozen=True)
class EmbeddingClient:
    """兼容历史离线模拟。非回环的真实请求在 _post 统一拒绝。"""

    local = False
    model: str
    revision: str
    dimensions: int
    batch_size: int
    concurrency: int
    _url: str = field(repr=False)
    _key: str = field(repr=False)
    _transport: httpx.BaseTransport | None = field(repr=False)

    @property
    def configured(self) -> bool:
        return bool(
            self.model == "text-embedding-v4"
            and self.revision
            and self.dimensions in (64, 128, 256, 512, 768, 1024, 1536, 2048)
            and 1 <= self.batch_size <= 10
            and self.concurrency >= 1
            and _BAILIAN.fullmatch(self._url)
            and _key_valid(self._key)
        )

    @property
    def market(self) -> str:
        """仅已核实的北京端点匹配北京费率。"""
        if _BAILIAN.fullmatch(self._url):
            host = urlsplit(self._url).hostname
            if host == "dashscope.aliyuncs.com" or host.endswith(".cn-beijing.maas.aliyuncs.com"):
                return "cn-beijing"
        return "unknown"

    @property
    def profile(self) -> str:
        data = json.dumps(
            [self._url, self.model, self.revision, self.dimensions], separators=(",", ":")
        )
        return hashlib.sha256(data.encode()).hexdigest()

    def embed(self, texts: list[str], *, meter=None) -> EmbeddingResult:
        """校验每个向量与输入下标，任何一条异常即拒绝整批。"""
        vendor = "LM Studio" if self.local else "百炼"
        if not self.configured:
            raise EmbeddingError(
                "embedding_config", f"{vendor}向量配置不完整，请检查后端设置并重启。"
            )
        if (
            not isinstance(texts, list)
            or not 1 <= len(texts) <= self.batch_size
            or not all(map(_input_valid, texts))
        ):
            raise EmbeddingError("embedding_input", "向量输入为空、过长或超出批量限制。")
        body = {
            "model": self.model,
            "input": texts,
            **({} if self.local else {"dimensions": self.dimensions}),
            "encoding_format": "float",
        }
        try:
            with _post(
                self._url + "/embeddings",
                self._key,
                body,
                self._transport,
                meter=meter,
                provider="lmstudio" if self.local else "bailian",
                operation="embedding",
                item_count=len(texts),
            ) as data:
                if data.get("model") != self.model:
                    raise ValueError
                vectors = _ordered(data.get("data"), len(texts), "embedding")
                for vector in vectors:
                    # pgvector 按非零单精度向量做余弦相似度检索。
                    if (
                        not isinstance(vector, list)
                        or len(vector) != self.dimensions
                        or not all(_finite(x) and abs(x) <= 3.4028234e38 for x in vector)
                        or not any(abs(x) >= 1.40129846e-45 for x in vector)
                    ):
                        raise ValueError
                usage = data.get("usage")
                tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
                if type(tokens) is not int or tokens < 0 or (self.local and tokens == 0):
                    tokens = None
                return EmbeddingResult(vectors, data["model"], tokens)
        except _MeterRequired:
            failure = EmbeddingError("meter_required", f"{vendor}向量请求缺少计量，已阻止发送。")
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                failure = EmbeddingError(
                    "embedding_rate_limit",
                    f"{vendor}向量服务限流，请稍后重试。",
                    True,
                    _retry_after(exc.response),
                )
            elif status in (401, 403):
                failure = EmbeddingError(
                    "embedding_auth", f"{vendor}向量鉴权失败，请核对密钥、地域和授权。"
                )
            elif status in (408, 500, 502, 503, 504):
                failure = EmbeddingError(
                    "embedding_unavailable",
                    f"{vendor}向量服务暂不可用。",
                    True,
                    _retry_after(exc.response),
                )
            else:
                failure = EmbeddingError(
                    "embedding_rejected", f"{vendor}向量请求被拒绝，请核对配置。"
                )
        except httpx.TimeoutException:
            failure = EmbeddingError("embedding_timeout", f"{vendor}向量请求超时。", True)
        except httpx.TransportError:
            failure = EmbeddingError("embedding_unavailable", f"无法连接{vendor}向量服务。", True)
        except (TypeError, ValueError, OverflowError, RecursionError, httpx.DecodingError):
            failure = EmbeddingError(
                "embedding_response", f"{vendor}返回无效的向量结果，未发布索引。"
            )
        # 在 except 之外抛出，避免异常链中携带原始请求或响应。
        raise failure


LM_STUDIO = "http://127.0.0.1:1234/v1"
LOCAL_MODEL = "text-embedding-qwen3-embedding-4b"
QUERY_PREFIX = (
    "Instruct: Given a user question, retrieve relevant passages from enterprise documents "
    "and meeting notes that answer the question.\nQuery: "
)


class LocalEmbeddingClient(EmbeddingClient):
    local = True
    market = "local"

    @property
    def configured(self):
        return (
            self._url == LM_STUDIO
            and self.model == LOCAL_MODEL
            and not self._key
            and self.dimensions == 2560
            and bool(self.revision)
            and 1 <= self.batch_size <= 16
            and 1 <= self.concurrency <= 4
        )

    def embed_query(self, question: str, *, meter=None):
        if not _input_valid(question):
            raise EmbeddingError("embedding_input", "请输入有效问题。")
        return self.embed([QUERY_PREFIX + question], meter=meter)


def load_local_embedding(values=None, *, transport=None) -> LocalEmbeddingClient:
    env = _settings(values)
    enabled = values is None or env.get("LOCAL_EMBEDDING_ENABLED") == "true"
    return LocalEmbeddingClient(
        model=env.get("LOCAL_EMBEDDING_MODEL", LOCAL_MODEL) if enabled else "",
        revision="Q4_K_M-2b0cf8f17b4c-query-v1",
        dimensions=2560,
        batch_size=_number(env.get("LOCAL_EMBEDDING_BATCH_SIZE", "8")),
        concurrency=_number(env.get("LOCAL_EMBEDDING_CONCURRENCY", "2")),
        _url=env.get("LOCAL_EMBEDDING_BASE_URL", LM_STUDIO),
        _key="",
        _transport=transport,
    )


def load_embedding(values: dict[str, str] | None = None, *, transport=None) -> EmbeddingClient:
    return load_local_embedding(values, transport=transport)


def legacy_fixture(values, *, transport=None):
    """M2 至 M5 的协议模拟。_post 拒绝所有真实云端向量请求。"""
    env = _settings(values)
    return EmbeddingClient(
        model=env.get("EMBEDDING_MODEL", ""),
        revision=env.get("EMBEDDING_REVISION", "v1"),
        dimensions=_number(env.get("EMBEDDING_DIMENSIONS", "1024")),
        batch_size=_number(env.get("EMBEDDING_BATCH_SIZE", "10")),
        concurrency=_number(env.get("EMBEDDING_CONCURRENCY", "3")),
        _url=env.get("EMBEDDING_BASE_URL", "").removesuffix("/"),
        _key=env.get("EMBEDDING_API_KEY", ""),
        _transport=transport,
    )


@dataclass(frozen=True)
class RerankResult:
    candidates: list[dict]
    attempted: bool
    applied: bool
    error_code: str | None = None


@dataclass(frozen=True)
class Reranker:
    mode: str
    model: str
    candidate_limit: int
    _url: str = field(repr=False)
    _key: str = field(repr=False)
    _transport: httpx.BaseTransport | None = field(repr=False)

    @property
    def configured(self) -> bool:
        return bool(
            (
                self.mode == "local"
                and re.fullmatch(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/v1", self._url)
                and int(self._url.split(":")[-1].split("/")[0]) <= 65535
                and re.fullmatch(r"[A-Za-z0-9_./+-]{1,100}", self.model)
                and not self._key
                and self.candidate_limit > 0
            )
            or self.mode == "cloud"
            and self._url == _SILICONFLOW
            and self.model == "BAAI/bge-reranker-v2-m3"
            and _key_valid(self._key)
            and self.candidate_limit > 0
        )

    def rerank(
        self,
        query: str,
        candidates: list[dict],
        limit: int,
        *,
        allow_cloud: bool = False,
        meter=None,
    ) -> RerankResult:
        """云端重排须独立授权，本地服务不使用云端密钥。"""
        fallback = candidates[: max(0, limit)]
        if (
            not self.configured
            or (self.mode == "cloud" and allow_cloud is not True)
            or not fallback
            or not query.strip()
        ):
            return RerankResult(fallback, False, False)
        ids = set()
        for item in candidates:
            cid = item.get("chunk_id")
            if (
                (self.mode == "cloud" and item.get("processing_mode") != "cloud")
                or not isinstance(cid, str)
                or not cid
                or cid in ids
                or not isinstance(item.get("text"), str)
                or not item["text"].strip()
            ):
                return RerankResult(fallback, False, False)
            ids.add(cid)
        selected = candidates[: self.candidate_limit]
        body = {
            "model": self.model,
            "query": query,
            "documents": [c["text"] for c in selected],
            "top_n": len(selected),
            "return_documents": False,
        }
        try:
            with _post(
                self._url + "/rerank",
                self._key,
                body,
                self._transport,
                meter=meter,
                provider="siliconflow" if self.mode == "cloud" else "local_rerank",
                operation="rerank",
                item_count=len(selected),
            ) as data:
                scores = _ordered(data.get("results"), len(selected), "relevance_score")
                if not all(_finite(s) for s in scores):
                    raise ValueError
                order = sorted(range(len(selected)), key=lambda i: -scores[i])
                ranked = [selected[i] for i in order] + candidates[len(selected) :]
                return RerankResult(ranked[:limit], True, True)
        except _MeterRequired:
            return RerankResult(fallback, False, False, "meter_required")
        except (httpx.HTTPError, TypeError, ValueError, OverflowError, RecursionError):
            return RerankResult(fallback, True, False)


def load_reranker(values: dict[str, str] | None = None, *, transport=None) -> Reranker:
    env = _settings(values)
    key = env.get("RERANK_API_KEY", "")
    if any(k.endswith("_API_KEY") and k != "RERANK_API_KEY" and v == key for k, v in env.items()):
        key = ""
    return Reranker(
        mode=env.get("RERANK_MODE", "off"),
        model=env.get("RERANK_MODEL", ""),
        candidate_limit=_number(env.get("RERANK_CANDIDATE_LIMIT", "20")),
        _url=env.get("RERANK_BASE_URL", "").removesuffix("/"),
        _key=key,
        _transport=transport,
    )


def load_local_reranker(values=None, *, transport=None):
    env = _settings(values)
    return Reranker(
        mode="local",
        model=env.get("LOCAL_RERANK_MODEL", "BAAI/bge-reranker-v2-m3"),
        candidate_limit=_number(env.get("RERANK_CANDIDATE_LIMIT", "20")),
        _url=env.get("LOCAL_RERANK_BASE_URL", "http://127.0.0.1:8082/v1").removesuffix("/"),
        _key="",
        _transport=transport,
    )
