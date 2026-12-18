"""仅以虚构凭证和 MockTransport 测试服务端模型接口。"""

import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from backend.app import models

BAILIAN = "https://dashscope.aliyuncs.com/compatible-mode/v1"
SILICONFLOW = "https://api.siliconflow.cn/v1"
EMBEDDING = {
    "EMBEDDING_BASE_URL": BAILIAN,
    "EMBEDDING_MODEL": "text-embedding-v4",
    "EMBEDDING_REVISION": "v1",
    "EMBEDDING_DIMENSIONS": "64",
    "EMBEDDING_BATCH_SIZE": "10",
    "EMBEDDING_CONCURRENCY": "3",
    "EMBEDDING_API_KEY": "fake-embedding-token",
}
RERANK = {
    "RERANK_MODE": "cloud",
    "RERANK_MODEL": "BAAI/bge-reranker-v2-m3",
    "RERANK_BASE_URL": SILICONFLOW,
    "RERANK_API_KEY": "fake-rerank-token",
    "RERANK_CANDIDATE_LIMIT": "20",
}
CANDIDATES = [
    {"chunk_id": "a", "text": "一号", "processing_mode": "cloud", "score": 12},
    {"chunk_id": "b", "text": "二号", "processing_mode": "cloud", "score": 9},
]


def no_calls(request):
    pytest.fail("未授权或配置无效时发出了请求")


def test_registry_handles_gaps_invalid_default_and_no_secret_fields():
    values = {"LLM_DEFAULT_ID": "3", "LLM_0_MODEL": "ignored", "LLM_2_OTHER": "ignored"}
    for number in [10, 6, 3, 1]:
        values.update(
            {
                f"LLM_{number}_MODEL": "internal-model",
                f"LLM_{number}_DISPLAY_NAME": f"名称{number}",
                f"LLM_{number}_BASE_URL": BAILIAN,
                f"LLM_{number}_API_KEY": "private-credential",
            }
        )
    del values["LLM_3_API_KEY"]
    registry = models.load_model_registry(values)
    assert registry["default_id"] == "3" and not registry["default_configured"]
    assert registry["models"] == [
        {"id": str(i), "display_name": f"名称{i}", "configured": i != 3} for i in (1, 3, 6, 10)
    ]
    for forbidden in ("private-credential", "internal-model", "aliyuncs"):
        assert forbidden not in json.dumps(registry)
    values["LLM_DEFAULT_ID"] = "6"
    assert models.load_model_registry(values)["default_configured"]
    values["LLM_DEFAULT_ID"] = "unknown"
    assert not models.load_model_registry(values)["default_configured"]


def test_public_display_name_cannot_reveal_another_key_or_provider_endpoint():
    for name in ("标签 fake-embedding-token", "dashscope.aliyuncs.com"):
        public = models.load_model_registry(EMBEDDING | {"LLM_1_DISPLAY_NAME": name})
        assert public["models"][0]["display_name"] == "模型 1"


def test_reranker_rejects_an_accidentally_reused_bailian_key():
    values = EMBEDDING | RERANK | {"RERANK_API_KEY": EMBEDDING["EMBEDDING_API_KEY"]}
    reranker = models.load_reranker(values, transport=httpx.MockTransport(no_calls))
    assert not reranker.configured
    assert not reranker.rerank("模拟", CANDIDATES, 2, allow_cloud=True).attempted


def test_file_interpolation_disabled_and_empty_process_key_overrides(monkeypatch, tmp_path):
    monkeypatch.setattr(models, "ROOT", tmp_path)
    for k in EMBEDDING:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PLACEHOLDER_KEY", "fake-token")
    config = EMBEDDING | {"EMBEDDING_API_KEY": "$" + "{PLACEHOLDER_KEY}"}
    (tmp_path / ".env").write_text("\n".join(f"{k}={v}" for k, v in config.items()))
    assert not models.legacy_fixture(models._settings(None)).configured
    monkeypatch.setenv("EMBEDDING_API_KEY", "fake-process-key")
    assert models.legacy_fixture(models._settings(None)).configured
    assert not models.legacy_fixture({}).configured
    monkeypatch.setenv("EMBEDDING_API_KEY", "")
    assert not models.legacy_fixture(models._settings(None)).configured


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("dashscope.aliyuncs.com", "cn-beijing"),
        ("ws-example.cn-beijing.maas.aliyuncs.com", "cn-beijing"),
        ("ws-example.ap-southeast-1.maas.aliyuncs.com", "unknown"),
        ("dashscope-intl.aliyuncs.com", "unknown"),
        ("dashscope.aliyuncs.com.example.org", "unknown"),
    ],
)
def test_embedding_price_market_is_endpoint_specific(host, expected):
    url = f"https://{host}/compatible-mode/v1"
    client = models.legacy_fixture(EMBEDDING | {"EMBEDDING_BASE_URL": url})
    assert client.market == expected


def test_profile_tracks_compatibility_only():
    client = models.legacy_fixture(EMBEDDING)
    assert client.configured and (client.dimensions, client.batch_size, client.concurrency) == (
        64,
        10,
        3,
    )
    assert "fake-embedding-token" not in repr(client) + client.profile
    assert "aliyuncs" not in client.profile
    rotation = EMBEDDING | {
        "EMBEDDING_API_KEY": "other",
        "EMBEDDING_BATCH_SIZE": "5",
        "LLM_1_MODEL": "new",
    }
    assert models.legacy_fixture(rotation).profile == client.profile
    for update in [
        {"EMBEDDING_REVISION": "v2"},
        {"EMBEDDING_DIMENSIONS": "1024"},
        {"EMBEDDING_BASE_URL": "https://ws-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"},
    ]:
        changed = models.legacy_fixture(EMBEDDING | update)
        assert changed.configured and changed.profile != client.profile


@pytest.mark.parametrize(
    "extra",
    [
        {"EMBEDDING_DIMENSIONS": "x"},
        {"EMBEDDING_DIMENSIONS": "65"},
        {"EMBEDDING_BATCH_SIZE": "11"},
        {"EMBEDDING_CONCURRENCY": "0"},
        {"EMBEDDING_API_KEY": "", "LLM_1_API_KEY": "fake-other-token"},
        {"EMBEDDING_API_KEY": "fake\nkey"},
        {"EMBEDDING_MODEL": ""},
        {"EMBEDDING_BASE_URL": BAILIAN.replace("https:", "http:")},
        {"EMBEDDING_BASE_URL": BAILIAN.replace(".com/", ".com.example.org/")},
        {"EMBEDDING_BASE_URL": BAILIAN.replace("dashscope.", "name@dashscope.")},
        {"EMBEDDING_BASE_URL": SILICONFLOW},
        {"EMBEDDING_BASE_URL": BAILIAN + "?query=bad"},
    ],
)
def test_invalid_embedding_config_is_local_failure(extra):
    client = models.legacy_fixture(EMBEDDING | extra, transport=httpx.MockTransport(no_calls))
    assert not client.configured
    with pytest.raises(models.EmbeddingError) as err:
        client.embed(["模拟"])
    assert err.value.code == "embedding_config" and not err.value.retryable


@pytest.mark.parametrize(
    "batch", [[], [""], ["  "], ["文\0字"], ["x"] * 11, ["x" * 8193], [1], "text"]
)
def test_input_validation_precedes_request(batch):
    client = models.legacy_fixture(EMBEDDING, transport=httpx.MockTransport(no_calls))
    with pytest.raises(models.EmbeddingError, match="输入"):
        client.embed(batch)


def payload():
    return {
        "model": "text-embedding-v4",
        "data": [{"index": 1, "embedding": [0.2] * 64}, {"index": 0, "embedding": [0.1] * 64}],
        "usage": {"total_tokens": 7},
    }


class FakeMeter:
    """只在内存记录回调顺序，检查用量提取发生在向量与排名校验之前。"""

    def __init__(self):
        self.events = []

    @contextmanager
    def track(self, **metadata):
        self.events.append(("start", metadata))
        try:
            yield self
        except Exception:
            self.events.append(("failed", None))
            raise
        else:
            self.events.append(("ok", None))

    def observe(self, data):
        self.events.append(("observe", data))


@pytest.mark.parametrize("valid", [False, True])
def test_embedding_meter_sees_full_response_and_final_validation(valid):
    meter = FakeMeter()
    body = payload()
    if not valid:
        body["data"][0]["embedding"] = []

    def call(request):
        meter.events.append(("sent", None))
        return httpx.Response(200, json=body)

    client = models.legacy_fixture(EMBEDDING, transport=httpx.MockTransport(call))
    if valid:
        assert client.embed(["模拟", "测试"], meter=meter).tokens == 7
    else:
        with pytest.raises(models.EmbeddingError) as error:
            client.embed(["模拟", "测试"], meter=meter)
        assert error.value.code == "embedding_response"
    assert meter.events == [
        (
            "start",
            {
                "provider": "bailian",
                "model": EMBEDDING["EMBEDDING_MODEL"],
                "operation": "embedding",
                "item_count": 2,
            },
        ),
        ("sent", None),
        ("observe", body),
        ("ok" if valid else "failed", None),
    ]


@pytest.mark.parametrize("valid", [False, True])
def test_rerank_meter_sees_billed_usage_even_when_falling_back(valid):
    meter = FakeMeter()
    body = {
        "results": [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.2}],
        "meta": {"tokens": {"input_tokens": 13}},
    }
    if not valid:
        body["results"].pop()
    provider = models.load_reranker(
        RERANK, transport=httpx.MockTransport(lambda req: httpx.Response(200, json=body))
    )
    result = provider.rerank("模拟", CANDIDATES, 1, allow_cloud=True, meter=meter)
    assert result.attempted and result.applied is valid
    assert result.candidates[0] == CANDIDATES[int(valid)]
    assert meter.events == [
        (
            "start",
            {
                "provider": "siliconflow",
                "model": RERANK["RERANK_MODEL"],
                "operation": "rerank",
                "item_count": 2,
            },
        ),
        ("observe", body),
        ("ok" if valid else "failed", None),
    ]


def test_rejected_inputs_do_not_create_usage():
    meter = FakeMeter()
    provider = models.legacy_fixture(EMBEDDING, transport=httpx.MockTransport(no_calls))
    with pytest.raises(models.EmbeddingError, match="输入"):
        provider.embed([""], meter=meter)
    reranker = models.load_reranker(RERANK, transport=httpx.MockTransport(no_calls))
    assert not reranker.rerank("模拟", CANDIDATES, 1, meter=meter).attempted
    assert not reranker.rerank(
        "模拟", [CANDIDATES[0] | {"processing_mode": "local"}], 1, allow_cloud=True, meter=meter
    ).attempted
    assert meter.events == []


@pytest.mark.parametrize("transport", [None, httpx.BaseTransport()])
def test_only_mocktransport_can_run_without_meter(monkeypatch, transport):
    def forbidden(*args, **kwargs):
        pytest.fail("缺少计量时不应建立请求")

    monkeypatch.setattr(httpx.Client, "post", forbidden)
    with pytest.raises(models.EmbeddingError, match="计量") as error:
        models.legacy_fixture(EMBEDDING, transport=transport).embed(["模拟"])
    assert not error.value.retryable
    reranker = models.load_reranker(RERANK, transport=transport)
    result = reranker.rerank("模拟", CANDIDATES, 1, allow_cloud=True)
    assert not result.attempted and not result.applied and result.error_code == "meter_required"


@pytest.mark.parametrize(
    ("status", "header", "expected"),
    [
        (429, "12", 12.0),
        (429, "0", 0.0),
        (503, "0.5", 0.5),
        (503, "99999999", 300.0),
        (429, "-15", None),
        (429, "nan", None),
        (429, "invalid", None),
        (500, "12", None),
        (503, "Tue, 15 Nov 1994 12:45:26 GMT", 0.0),
        (429, "future", "future"),
    ],
)
def test_retry_after_for_throttling_and_service_unavailability(status, header, expected):
    if header == "future":
        header = format_datetime(datetime.now(UTC) + timedelta(seconds=45), usegmt=True)
    body = {"usage": {"total_tokens": 4}}
    meter = FakeMeter()

    def call(request):
        return httpx.Response(status, json=body, headers={"Retry-After": header})

    provider = models.legacy_fixture(EMBEDDING, transport=httpx.MockTransport(call))
    with pytest.raises(models.EmbeddingError) as error:
        provider.embed(["模拟"], meter=meter)
    assert error.value.retryable
    if expected == "future":
        assert 40 <= error.value.retry_after <= 45
    else:
        assert error.value.retry_after == expected
    assert meter.events[1:] == [("observe", body), ("failed", None)]


def test_embeddings_are_bound_by_index():
    seen = []

    def respond(request):
        seen.append(request.url)
        assert request.method == "POST" and str(request.url) == BAILIAN + "/embeddings"
        assert request.headers["Authorization"] == "Bearer fake-embedding-token"
        assert json.loads(request.content) == {
            "input": ["先", "后"],
            "model": "text-embedding-v4",
            "dimensions": 64,
            "encoding_format": "float",
        }
        return httpx.Response(200, json=payload())

    client = models.legacy_fixture(EMBEDDING | RERANK, transport=httpx.MockTransport(respond))
    result = client.embed(["先", "后"])
    assert len(seen) == 1
    assert result.model == client.model and result.tokens == 7
    assert result.vectors == [[0.1] * 64, [0.2] * 64]


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "duplicate",
        "out_of_range",
        "index_bool",
        "bad_dimension",
        "nan",
        "overflow",
        "zero",
        "bool",
        "wrong_model",
        "wrong_shape",
        "missing_model",
    ],
)
def test_broken_response_never_returns_partial_results(bad):
    body = payload()
    row = body["data"][0]
    if bad == "missing":
        body["data"].pop()
    elif bad == "wrong_shape":
        body["data"] = None
    elif bad == "missing_model":
        del body["model"]
    elif bad == "wrong_model":
        body["model"] = "other"
    elif bad in {"out_of_range", "duplicate", "index_bool"}:
        row["index"] = {"out_of_range": 2, "duplicate": 0, "index_bool": True}[bad]
    else:
        row["embedding"] = {
            "bad_dimension": [1] * 63,
            "nan": [float("nan")] * 64,
            "overflow": [1e80] * 64,
            "zero": [0] * 64,
            "bool": [True] * 64,
        }[bad]
    transport = httpx.MockTransport(lambda req: httpx.Response(200, content=json.dumps(body)))
    with pytest.raises(models.EmbeddingError) as err:
        models.legacy_fixture(EMBEDDING, transport=transport).embed(["一", "二"])
    assert err.value.code == "embedding_response" and not err.value.retryable


@pytest.mark.parametrize(
    "status,retry", [(302, False), (401, False), (429, True), (503, True), (200, False), (0, True)]
)
def test_failures_are_redacted_and_no_implicit_retries(status, retry):
    calls = []

    def respond(request):
        calls.append(request.url)
        if not status:
            raise httpx.ReadTimeout("secret-body", request=request)
        return httpx.Response(
            status, text="secret-body", headers={"Location": "https://example.org"}
        )

    client = models.legacy_fixture(EMBEDDING, transport=httpx.MockTransport(respond))
    with pytest.raises(models.EmbeddingError) as err:
        client.embed(["敏感测试内容"])
    assert len(calls) == 1 and err.value.retryable is retry
    for forbidden in ("secret-body", "敏感测试内容", "fake-embedding-token", "aliyuncs"):
        assert forbidden not in str(err.value) + repr(err.value) + err.value.message


def test_cloud_rerank_needs_scope_and_separate_credentials():
    for update in [
        {"RERANK_MODE": "off"},
        {"RERANK_MODE": "local"},
        {"RERANK_API_KEY": ""},
        {"RERANK_BASE_URL": BAILIAN},
        {"RERANK_CANDIDATE_LIMIT": "0"},
    ]:
        client = models.load_reranker(
            EMBEDDING | RERANK | update, transport=httpx.MockTransport(no_calls)
        )
        result = client.rerank("模拟", CANDIDATES, 2, allow_cloud=True)
        assert not result.attempted and not result.applied and result.candidates == CANDIDATES
    client = models.load_reranker(RERANK, transport=httpx.MockTransport(no_calls))
    assert not client.rerank("模拟", CANDIDATES, 2).attempted
    for change in [{"processing_mode": "local"}, {"chunk_id": "b"}]:
        mixed = [CANDIDATES[0] | change, CANDIDATES[1]]
        assert not client.rerank("模拟", mixed, 2, allow_cloud=True).attempted


def test_siliconflow_reranks_only_the_authorized_text():
    def respond(req):
        assert str(req.url) == SILICONFLOW + "/rerank"
        assert req.headers["Authorization"] == "Bearer fake-rerank-token"
        assert json.loads(req.content) == {
            "model": "BAAI/bge-reranker-v2-m3",
            "query": "模拟",
            "documents": ["一号", "二号"],
            "top_n": 2,
            "return_documents": False,
        }
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.7},
                    {"index": 0, "relevance_score": 0.1},
                ]
            },
        )

    client = models.load_reranker(EMBEDDING | RERANK, transport=httpx.MockTransport(respond))
    assert "fake-rerank-token" not in repr(client)
    result = client.rerank("模拟", CANDIDATES, 1, allow_cloud=True)
    assert result.applied and result.attempted
    assert [c["chunk_id"] for c in result.candidates] == ["b"]
    assert result.candidates[0]["score"] == 9


@pytest.mark.parametrize("bad", ["missing", "duplicate", "unknown", "score", "timeout"])
def test_rerank_falls_back_to_original_order(bad):
    def respond(req):
        if bad == "timeout":
            raise httpx.ReadTimeout("模拟", request=req)
        rows = [{"index": 1, "relevance_score": 0.9}, {"index": 0, "relevance_score": 0.1}]
        if bad == "missing":
            rows.pop()
        elif bad == "score":
            rows[1]["relevance_score"] = "invalid"
        else:
            rows[1]["index"] = {"unknown": 2, "duplicate": 1}[bad]
        return httpx.Response(200, json={"results": rows})

    client = models.load_reranker(RERANK, transport=httpx.MockTransport(respond))
    result = client.rerank("模拟", CANDIDATES, 2, allow_cloud=True)
    assert result.attempted and not result.applied and result.candidates == CANDIDATES
