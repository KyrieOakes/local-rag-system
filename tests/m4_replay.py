"""M4 本机回放。受限模型只理解请求中的字面线索，生成器只复述本次提供的证据。"""

import json
import re
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from time import perf_counter
from uuid import uuid4

import httpx

from backend.testing import live_server
from tests.m1 import DOCS, MANIFEST, Upload, authenticated, fixture, snapshot
from tests.m3 import _publish, simulated_embedding

SPACE = MANIFEST["space_id"]
MODEL = "qwen3.7-plus"
SERVER = "https://dashscope.aliyuncs.com/compatible-mode/v1"
# 模拟供应商回包使用固定字符估算，不能当作真实 tokenizer 产出的 token 或费用。
_UNITS = re.compile(r"[A-Za-z0-9]{1,4}|[ \t]{1,4}|\r\n|.", re.DOTALL)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _plan(question):
    # 不读取资料、用例编号或标准答案，也不向服务指定日期、文档、SQL 或路径。
    compact = re.sub(r"\s+", "", question)
    if re.search(r"多少份|几份|有哪些文件", compact):
        task = "catalog"
    elif re.search(r"对比|相比|变化|怎么变", compact):
        task = "compare"
    elif re.search(r"总结|概览|回顾|干了|做了|进展|梳理|归纳|捋一捋|串起来", compact):
        task = "overview"
    else:
        task = "topic"
    terms = re.findall(r"[A-Za-z]+-\d+|开发日志|会议纪要|接口规范|性能测试|上线|排期", compact)
    return {"operation": task, "terms": list(dict.fromkeys(terms))[:6]}


def _completion(payload):
    # 固定答案策略不按题选择事实。给什么句子就回什么句子，不能补充未检索的内容。
    return [
        _json({"text": item["quote"], "source_ids": [item["id"]]}) + "\n"
        for item in payload["evidence"]
    ]


class Replay:
    def __init__(self):
        self.calls = []
        self.secrets = {f"mock-only-chat-{key}": key for key in ("1", "3", "6")}
        self.config = {"LLM_DEFAULT_ID": "1"}
        for token, key in self.secrets.items():
            self.config.update(
                {
                    f"LLM_{key}_API_KEY": token,
                    f"LLM_{key}_BASE_URL": SERVER,
                    f"LLM_{key}_MODEL": MODEL,
                    f"LLM_{key}_DISPLAY_NAME": f"模拟模型 {key}",
                }
            )

    def client(self):
        from backend.app.chat import load_chat

        return load_chat(self.config, transport=httpx.MockTransport(self.respond))

    def exposed(self, body):
        return any(marker in body for marker in (*self.secrets, SERVER, "Bearer "))

    def respond(self, request):
        assert str(request.url) == SERVER + "/chat/completions"
        key = self.secrets[request.headers["Authorization"].removeprefix("Bearer ")]
        body = json.loads(request.content)
        assert body["model"] == MODEL
        messages = body["messages"]
        assert "X77" not in _json(messages)
        supplied = json.loads(messages[-1]["content"])
        streaming = body.get("stream", False)
        answer = _completion(supplied) if streaming else [_json(_plan(supplied["question"]))]
        incoming = sum(len(_UNITS.findall(message["content"])) for message in messages)
        outgoing = sum(len(_UNITS.findall(chunk)) for chunk in answer)
        usage = {
            "prompt_tokens": incoming,
            "completion_tokens": outgoing,
            "total_tokens": incoming + outgoing,
        }
        self.calls.append(
            {
                "model_id": key,
                "type": "generate" if streaming else "plan",
                "input_units": incoming,
                "output_units": outgoing,
            }
        )
        if not streaming:
            choice = {"message": {"content": answer[0]}, "finish_reason": "stop"}
            return httpx.Response(200, json={"model": MODEL, "choices": [choice], "usage": usage})

        def blocks():
            for text in [*answer, ""]:
                choice = {
                    "index": 0,
                    "delta": {"content": text},
                    "finish_reason": None if text else "stop",
                }
                yield ("data: " + _json({"model": MODEL, "choices": [choice]}) + "\n\n").encode()
            yield (
                "data: " + _json({"model": MODEL, "choices": [], "usage": usage}) + "\n\n"
            ).encode()
            yield b"data: [DONE]\n\n"

        return httpx.Response(200, content=blocks(), headers={"Content-Type": "text/event-stream"})


def _events(response):
    """按 SSE 空行分帧，心跳不算业务进展。"""
    event, data = "", []
    for line in response.iter_lines():
        if not line:
            if data:
                yield event, json.loads("\n".join(data))
            event, data = "", []
        elif line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    assert not data, "SSE 最后一帧未闭合"


def _stream(response):
    assert response.headers["content-type"].startswith("text/event-stream")
    sources, claims, trace, last = {}, {}, [], -1
    result = None
    request_id = None
    for event, payload in _events(response):
        assert not result and event != "error"
        # 即使最终快照是干净的，也不能忽略早先瞬间泄露的进度、警告或候选。
        encoded = _json(payload)
        assert not any(
            marker in encoded for marker in ("X77", "X.md", "mock-only", "Bearer ", SERVER)
        )
        assert payload["seq"] > last and payload["timestamp"]
        last = payload["seq"]
        if not trace:
            assert event == "accepted"
            request_id = payload["request_id"]
        assert request_id and payload["request_id"] == request_id
        trace.append(event)
        if event == "source":
            item = payload["source"]
            assert item["id"] not in sources
            sources[item["id"]] = item
        if event == "claim":
            item = payload["claim"]
            assert item["id"] not in claims
            assert item["source_ids"] and set(item["source_ids"]) <= sources.keys()
            claims[item["id"]] = item
        if event == "done":
            result = payload["result"]
    assert result and result["request_id"] == request_id
    assert list(sources.values()) == result["sources"] and list(claims.values()) == result["claims"]
    return result, trace


@dataclass
class Session:
    server: object
    client: httpx.Client
    embedding: object
    chat: object
    replay: Replay
    mapping: dict = field(default_factory=dict)
    files: dict[str, Upload] = field(default_factory=dict)
    index_batches: list = field(default_factory=list)
    query_batches: list = field(default_factory=list)
    searches: list = field(default_factory=list)
    operations: list = field(default_factory=list)
    requests: list = field(default_factory=list)

    @property
    def labels(self):
        return {item["document_id"]: k for k, item in self.mapping.items()}

    def register(self, files, items):
        """只登记已由真实 Worker 发布的文件，防止预制正式 ID 或版本。"""
        rows = {d["document_id"]: d for d in snapshot(self.server)["documents"]}
        for (name, file), item in zip(files.items(), items, strict=True):
            document_id = item["document_id"]
            record = rows[document_id]
            assert record["active_version_id"] == item["version_id"] and record["active_build_id"]
            self.files[name] = file
            self.mapping[name] = {
                "document_id": document_id,
                "version_id": item["version_id"],
                "build_id": record["active_build_id"],
            }

    def query(self, question, *, stream=False, scope=None, allow_cloud=True, **options):
        body = {
            "question": question,
            "space_id": SPACE,
            "scope": scope or {},
            "allow_cloud": allow_cloud,
            "conversation_id": str(uuid4()),
            **options,
        }
        pos = len(self.replay.calls)
        before = len(self.query_batches)
        start = perf_counter()
        events = []
        if stream:
            with self.client.stream("POST", "query/stream", json=body) as response:
                result, events = _stream(response.raise_for_status())
        else:
            result = self.client.post("query", json=body).raise_for_status().json()
        elapsed = round(1000 * (perf_counter() - start), 3)
        assert not self.replay.exposed(_json(result))
        assert "X77" not in _json(result)
        self.requests.append(
            {
                "trace_id": result["trace_id"],
                "status": result["status"],
                "route": result["route"],
                "operation": result["operation"],
                "coverage": result["coverage"],
                "elapsed_ms": elapsed,
                "events": events,
                "chat": self.replay.calls[pos:],
                "embedding_batches": self.query_batches[before:],
            }
        )
        return result

    def trace(self):
        # 逐请求对齐实际出站、模拟用量与图节点，入库批次另计。绝不写入原始提示和响应。
        with self.server.connect() as conn:
            entries = conn.execute("""
                SELECT trace_id::text, operation, status, input_tokens, output_tokens, total_tokens
                FROM model_usage WHERE operation <> 'embedding' ORDER BY started_at, event_id
            """).fetchall()
            steps = conn.execute("""
                SELECT trace_id::text, stage, item_count, elapsed_ms
                FROM query_steps ORDER BY trace_id, seq
            """).fetchall()
        traces = {req["trace_id"] for req in self.requests if "trace_id" in req}
        assert all(trace in traces and status == "success" for trace, _, status, *_ in entries)
        for req in self.requests:
            if "trace_id" not in req:  # 后台任务通过独立的工作清单返回。
                continue
            trace = req["trace_id"]
            req["steps"] = [
                {"stage": name, "items": n, "elapsed_ms": elapsed}
                for tid, name, n, elapsed in steps
                if tid == trace
            ]
            assert bool(req["steps"]) == (req["route"] == "knowledge")
            expected = Counter(
                (
                    "query.plan" if call["type"] == "plan" else "query.answer",
                    call["input_units"],
                    call["output_units"],
                    call["input_units"] + call["output_units"],
                )
                for call in req["chat"]
            )
            expected[("query_embedding", None, None, None)] += len(req["embedding_batches"])
            actual = Counter(
                (op, inp, out, total) for tid, op, _, inp, out, total in entries if tid == trace
            )
            assert expected == actual
            req["metered_calls"] = sum(actual.values())
        return {
            "mapping": self.mapping,
            "index_batches": self.index_batches,
            "requests": self.requests,
            "operations": dict(Counter(row["event"] for row in self.operations)),
            "retrievals": len(self.searches),
        }


@contextmanager
def scenario(dataset=(), *, mode="cloud", planner_mode="auto", settings=None):
    batches, operations, searches = [], [], []
    embedding = simulated_embedding(batches)
    replay = Replay()
    chat = replay.client()
    with (
        live_server(
            embedding=embedding,
            chat=chat,
            planner_mode=planner_mode,
            query_observer=operations.append,
            search_observer=searches.append,
            settings=settings,
        ) as server,
        ExitStack() as stack,
    ):
        users = {MANIFEST["identity"]} | {DOCS[k]["uploaded_by"] for k in dataset}
        clients = {uid: stack.enter_context(authenticated(server, uid)) for uid in sorted(users)}
        client = clients[MANIFEST["identity"]]
        session = Session(
            server,
            client,
            embedding,
            chat,
            replay,
            query_batches=batches,
            operations=operations,
            searches=searches,
        )
        if dataset:
            session.mapping = _publish(server, embedding, dataset, clients, mode)
            session.files = {k: fixture(k) for k in dataset}
            session.index_batches = batches.copy()
            batches.clear()
        server.set_time(MANIFEST["now"])
        assert not replay.calls and not operations and not searches
        yield session
