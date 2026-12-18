"""手动验证百炼。固定输入、单轮、至多十次 HTTP。真实请求可能产生费用。"""

import argparse
import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path
from threading import Lock
from time import perf_counter
from uuid import uuid4

import httpx
import psycopg
from psycopg.rows import dict_row

from backend.app.chat import PROMPT_VERSION, ChatClient
from backend.app.config import ROOT, Settings
from backend.app.database import connect
from backend.app.models import EmbeddingClient
from backend.testing import isolated_settings, live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, send_file
from tests.m4 import inspect_result, review
from tests.m4_replay import Session, _events

TOPIC = "API-204 在沙箱和生产的超时时间分别是多少？"
OVERVIEW = "12 月 12 日的两份开发日志做了什么？"
SUMMARY = "请总结这份资料，保留进展、待办、风险和原有的时间及条件。"
DIGESTS = {
    "A": "07143662be8e320c3ce42ccfa36add9e47482fd041008ecd892ccfca89cd82c0",
    "B": "5e80ffec8e3f21b39f7834f0521fa5d5d819ed5a8d51a1bb9a47b365e516d8e8",
    "D": "fbdf4f055816933c1a4d2bf88fdb8240ecedf07cfd055c1e1996ca6cf63196de",
    "G": "85d693d861943265b909cb75042f694e4a65bcdf33e7dde1e18bdef1536cf58a",
}
LIMITS = {
    "embedding": 4,
    "query.plan": 1,
    "query_embedding": 1,
    "query.answer": 2,
    "reading.summary": 2,
}
LABELS = {"topic": "主题查找", "overview": "工作日回顾", "summary": "指定批次总结"}
OWNER = {"space_id": "team_a", "model_id": "1", "allow_cloud": True}


def _fixtures():
    files = {}
    folder = ROOT / "项目设计/tests/baseline/fixtures"
    for label in "ABDG":
        path = folder / f"{label}.md"
        if (
            path.resolve() != path
            or hashlib.sha256(data := path.read_bytes()).hexdigest() != DIGESTS[label]
        ):
            raise ValueError("冻结原件校验失败，停止外发。")
        files[label] = Upload(path.name, data)
    return files


@dataclass
class _Budget:
    """计量直接落目标账本，原件、版本和检查点仅存在于测试隔离库。"""

    local: Settings
    ledger: Settings
    files: dict
    calls: Counter = field(default_factory=Counter)
    seen: set = field(default_factory=set)
    lock: Lock = field(default_factory=Lock)
    advice: str | None = None
    proposals: dict = field(default_factory=dict)

    def reserve(self, meter, operation):
        if (
            self.local.database != "myrag_test"
            or self.local.schema == self.ledger.schema
            or meter.settings != self.local
            or meter.run_id != self.local.run_id
            or (meter.scope, meter.user_id, meter.space_id) != ("evaluation", "u1", "team_a")
            or (operation != "embedding" and meter.trace_id is None)
        ):
            raise ValueError("仅限本轮隔离库的评测账号和授权空间。")
        key = (operation, meter.trace_id or meter.request_group)
        with self.lock:
            if (
                key in self.seen
                or self.calls[operation] >= LIMITS.get(operation, 0)
                or self.calls.total() >= 10
            ):
                raise ValueError("拒绝额外请求或重试。")
            self.seen.add(key)
            self.calls[operation] += 1
        return replace(meter, settings=self.ledger, build_ids=())


@dataclass(frozen=True)
class _Restricted:
    """只转发本轮四份冻结文件、固定问题以及由题面摘取的检索词。"""

    client: EmbeddingClient | ChatClient
    budget: _Budget

    def __getattr__(self, name):
        return getattr(self.client, name)

    def embed(self, texts, *, meter):
        if meter.query_embedding:
            compact = "".join(TOPIC.split())
            words = texts[0].split() if len(texts) == 1 else []
            allowed = compact.replace("分别", "").rstrip("？")
            if not words or any(word not in compact and word not in allowed for word in words):
                raise ValueError("向量输入不在实测题目内。")
        elif not all(
            any(text.encode() in f.content for f in self.budget.files.values()) for text in texts
        ):
            raise ValueError("拒绝未冻结的原件。")
        op = "query_embedding" if meter.query_embedding else "embedding"
        return self.client.embed(texts, meter=self.budget.reserve(meter, op))

    def plan(self, question, *, model_id, meter, cancelled):
        if model_id != "1" or question != TOPIC:
            raise ValueError("规划请求不在本轮范围。")
        result = self.client.plan(
            question,
            model_id=model_id,
            meter=self.budget.reserve(meter, "query.plan"),
            cancelled=cancelled,
        )
        self.budget.advice = result["operation"]
        return result

    def generate(self, question, evidence, *, model_id, operation, meter, cancelled):
        allowed = {TOPIC: {"topic", "compare"}, OVERVIEW: {"overview"}, SUMMARY: {"summary"}}
        labels = "ABDG" if question == TOPIC else "AB"
        lines = {self.budget.files[key].content.decode().splitlines()[-1]: key for key in labels}
        if (
            model_id != "1"
            or operation not in allowed.get(question, set())
            or not evidence
            or any(e["quote"] not in lines for e in evidence)
        ):
            raise ValueError("生成请求超出本轮授权。")
        op = "reading.summary" if operation == "summary" else "query.answer"
        # 单独审核模型给出的候选。后端会补足原文，不能把程序补充算作模型成功。
        refs = {entry["id"]: entry["quote"] for entry in evidence}
        accepted = self.budget.proposals.setdefault(str(meter.trace_id), [])
        for claim in self.client.generate(
            question,
            evidence,
            model_id=model_id,
            operation=operation,
            meter=self.budget.reserve(meter, op),
            cancelled=cancelled,
        ):
            cites = [refs[ref] for ref in claim["source_ids"]]
            actual = "".join(claim["text"].split()).rstrip("。！!.")
            ok = all(actual == "".join(quote.split()).rstrip("。！!.") for quote in cites)
            accepted.append([lines[quote] for quote in cites] if ok else [])
            yield claim


def _validate(embedding, chat, ledger, confirm_bailian):
    live = ledger.schema == "app"
    if live and not confirm_bailian:
        raise ValueError("未确认真实百炼计费。")
    if type(embedding) is not EmbeddingClient or type(chat) is not ChatClient:
        raise ValueError("仅支持已登记的百炼客户端。")
    for transport in (embedding._transport, chat._transport):
        if (live and transport is not None) or (
            not live and not isinstance(transport, httpx.MockTransport)
        ):
            raise ValueError("真实与模拟传输必须使用各自的账本。")
    if (
        not embedding.configured
        or embedding.market != "cn-beijing"
        or embedding.batch_size < 2
        or embedding.model != "text-embedding-v4"
        or embedding.dimensions != 1024
        or chat.market("1") != "cn-beijing"
        or chat._get("1")[0] != "qwen3.7-plus"
    ):
        raise ValueError("仅支持北京地域百炼的指定模型和维度。")
    return live


def _usage(ledger, run_id):
    with connect(ledger, row_factory=dict_row) as db:
        return db.execute(
            """
            SELECT event_id,trace_id,started_at,operation,provider,model,profile,item_count,
                   status,attempt,error_code,latency_ms,input_tokens,output_tokens,total_tokens,
                   cached_tokens,reasoning_tokens,token_source,price_version,input_rate,
                   output_rate,cache_rate,estimated_cny,actual_cny
            FROM model_usage WHERE scope='evaluation' AND user_id='u1' AND space_id='team_a'
              AND run_id=%s ORDER BY started_at,event_id
        """,
            (run_id,),
        ).fetchall()


def _upload(client, files):
    body = {
        "space_id": "team_a",
        "processing_mode": "cloud",
        "idempotency_key": uuid4().hex,
        "items": [f.descriptor() for f in files],
    }
    batch = client.post("uploads", json=body).raise_for_status().json()["batch_id"]
    items = [send_file(client, batch, pos, f) for pos, f in enumerate(files, 1)]
    if any(item["status"] != "received" for item in items):
        raise ValueError("实测原件未全部接收。")
    return batch, items


def _ms(start):
    return round(1000 * (perf_counter() - start), 3)


def _stream(client, start, events):
    result, sources, claims = None, {}, {}
    payload = {**OWNER, "question": OVERVIEW}
    with client.stream("POST", "query/stream", json=payload) as response:
        response.raise_for_status()
        for event, data in _events(response):
            if (
                event
                not in {
                    "accepted",
                    "progress",
                    "scope",
                    "coverage",
                    "source",
                    "claim",
                    "warning",
                    "done",
                }
                or result
            ):
                raise ValueError("流提前终止或事件越界。")
            events.append({"event": event, "seq": data["seq"], "elapsed_ms": _ms(start)})
            if event == "source":
                source = data["source"]
                if source["id"] in sources:
                    raise ValueError("重复来源。")
                sources[source["id"]] = source
            if event == "claim":
                claim = data["claim"]
                if claim["id"] in claims or not set(claim["source_ids"]) <= sources.keys():
                    raise ValueError("结论重复或未先收到引用。")
                claims[claim["id"]] = claim
            if event == "done":
                result = data["result"]
    if (
        not result
        or events[0]["event"] != "accepted"
        or list(sources.values()) != result["sources"]
        or list(claims.values()) != result["claims"]
    ):
        raise ValueError("流式结果与终态不一致。")
    return result


def _batch(session, batch):
    from backend.app.reading import work_once

    response = session.client.post("reading-tasks", json={**OWNER, "batch_id": batch})
    if response.status_code != 202:
        raise ValueError("未建立阅读任务。")
    task_id = response.json()["task_id"]
    for _ in range(3):
        if not work_once(session.server.settings, chat=session.chat, embedding=session.embedding):
            break
    task = session.client.get(f"reading-tasks/{task_id}").raise_for_status().json()
    with session.server.connect() as db:
        ids = db.execute(
            "SELECT trace_id FROM reading_items WHERE task_id=%s ORDER BY position", (task_id,)
        ).fetchall()
    return task, [str(x[0]) for x in ids if x[0]]


def _audit(session, result, key):
    session.requests.append({})
    tracked, bound = inspect_result(session, result)
    expected = ["G"] if key == "topic" else ["A", "B"]
    passed, note = review("BASE-16" if key == "topic" else "BASE-15", bound)
    full_scope = key == "topic" or (tracked["read_ids"] == tracked["matched_ids"] == expected)
    passed = passed and tracked["source_ids"] == expected and tracked["quotes_valid"] and full_scope
    # 仅保存已经与本轮原件逐字比对过的公开结果，不保存原始供应商报文。
    sources = {}
    for src in result["sources"]:
        label = session.labels[src["document_id"]]
        if src["quote"].encode() not in session.files[label].content:
            raise ValueError("引用未通过核验。")
        sources[src["id"]] = {
            "id": f"s{len(sources) + 1}",
            "document": label,
            "quote": src["quote"],
            "line": src["locator"]["start_line"],
        }
    claims = []
    for item in result["claims"]:
        refs = [sources[sid] for sid in item["source_ids"]]
        if not refs or not all(item["text"] in src["quote"] for src in refs):
            raise ValueError("结论未通过原句核验。")
        claims.append({"text": item["text"], "source_ids": [src["id"] for src in refs]})
    return {
        **tracked,
        "audit_passed": passed,
        "audit_note": note,
        "status": result["status"],
        "claims": claims,
        "sources": list(sources.values()),
        "coverage": result["coverage"],
        "warning_count": len(result["warnings"]),
    }


def _exercise(session, files, report):
    start = perf_counter()
    batch, first = _upload(session.client, [files[k] for k in "AB"])
    _, second = _upload(session.client, [files[k] for k in "DG"])
    run_once(session.server.settings, session.embedding)
    session.register(files, first + second)
    with session.server.connect() as db:
        documents, chunks, vectors = db.execute(
            "SELECT count(DISTINCT document_id), count(*), count(embedding) FROM published_chunks"
        ).fetchone()
    if documents != len(files) or chunks != vectors:
        raise ValueError("冻结原件未完成发布或向量缺失。")
    report.update(documents=documents, chunks=chunks)
    report["index_ms"] = _ms(start)
    for key in LABELS:
        report["stage"] = key
        start = perf_counter()
        row = report["results"][key] = {"events": []}
        if key == "topic":
            body = {**OWNER, "question": TOPIC}
            result = session.client.post("query", json=body).raise_for_status().json()
            row["model_plan"] = session.chat.budget.advice
            row["operation"] = result["operation"]
        elif key == "overview":
            result = _stream(session.client, start, row["events"])
        else:
            task, traces = _batch(session, batch)
            row["task_status"] = task["status"]
            result = task["result"]
        row["elapsed_ms"] = _ms(start)
        row["trace_ids"] = traces if key == "summary" else [result["trace_id"]]
        row.update(_audit(session, result, key))
        proposals = [
            item
            for trace in row["trace_ids"]
            for item in session.chat.budget.proposals.get(trace, [])
        ]
        row["model_candidates"] = len(proposals)
        row["model_rejected"] = proposals.count([])
        row["model_sources"] = sorted({source for ids in proposals for source in ids})
        row["model_supported"] = (
            bool(proposals) and all(proposals) and row["model_sources"] == row["source_ids"]
        )
    with session.server.connect() as db, db.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """SELECT trace_id,seq,stage,item_count,elapsed_ms FROM query_steps
                       WHERE run_id=%s ORDER BY recorded_at,seq""",
            (report["run_id"],),
        )
        report["steps"] = cur.fetchall()
    report["stage"] = "complete"


def _passed(report, rows):
    if report["stage"] != "complete" or not 1 <= len(rows) <= 10:
        return False
    step_ids = {str(s["trace_id"]) for s in report["steps"]}
    results = report["results"]
    if results["summary"]["task_status"] != "completed" or results["topic"]["operation"] != "topic":
        return False
    for key, row in results.items():
        if not row["audit_passed"] or not row["model_supported"] or row["status"] != "answered":
            return False
        if (
            len(set(row["trace_ids"])) != (2 if key == "summary" else 1)
            or not set(row["trace_ids"]) <= step_ids
        ):
            return False
    if any(row["status"] != "success" or row["attempt"] != 1 for row in rows):
        return False
    index = [r for r in rows if r["operation"] == "embedding"]
    if (
        not 1 <= len(index) <= LIMITS["embedding"]
        or sum(r["item_count"] for r in index) != report["chunks"]
    ):
        return False
    actual = Counter((str(r["trace_id"]), r["operation"]) for r in rows if r not in index)
    expected = Counter()
    for key, operations in {
        "topic": ["query.plan", "query_embedding", "query.answer"],
        "overview": ["query.answer"],
        "summary": ["reading.summary"],
    }.items():
        for trace in results[key]["trace_ids"]:
            expected.update((trace, op) for op in operations)
    return actual == expected


def _total(rows, field):
    values = [row[field] for row in rows]
    return str(sum(values)) if values and None not in values else "未提供"


def _write(out, report, rows):
    report["unknown_calls"] = {
        key: sum(row[key] is None for row in rows)
        for key in ("total_tokens", "estimated_cny", "actual_cny")
    }
    for file, value in (("answers.json", report), ("usage.json", rows)):
        (out / file).write_text(
            json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8"
        )
    mode = "百炼实测" if report["live"] else "模拟传输"
    lines = [
        f"# M4 · 问答与批次总结 · {mode}",
        "",
        (
            f"实验标签 {report['run_id']}，本轮{'通过' if report['passed'] else '未通过'}。"
            f"当前步骤 {report['stage']}。提示词 {PROMPT_VERSION}。"
        ),
        "",
        (
            "使用冻结的 A、B、D、G，按同一测试时钟分 A+B 和 D+G 两批导入。"
            "仅总结 A+B。北京地域 text-embedding-v4，1,024 维，问答及总结选用编号 1 的 qwen3.7-plus。"
            "精排关闭，自动规划。单轮，不重试。未使用 M2.5 数据。"
        ),
        "",
        "[回答、逐条原文、事件到达时间与步骤](answers.json) · [逐次用量及费率快照](usage.json)",
        "",
        "| 场景 | 状态 | 总耗时（毫秒） | 引用资料 | 模型逐句支持 | 程序核验 |",
        "|---|---|---:|---|---|---|",
    ]
    for key, label in LABELS.items():
        r = report["results"].get(key, {})
        verdict = {True: "通过", False: "未通过"}.get(r.get("model_supported"), "未完成")
        lines.append(
            f"| {label} | {r.get('status', '未完成')} | {r.get('elapsed_ms', '—')} | "
            f"{'、'.join(r.get('source_ids', [])) or '—'} | {verdict} | {r.get('audit_note', '未完成')} |"
        )
    lines.extend(
        [
            "",
            "模型必须自己引出所需原句，程序补足的原文不计入模型成绩。按版本、原文及关键短语自动核验，真实回答仍需独立人工复核。",
            "",
            "耗时来自本机 HTTP 客户端，批次含后台处理和终态查询。未测浏览器渲染。",
            "",
            "| 操作 | 调用 | 成功 | 输入 token | 输出 token | 总 token | 标价估算（元） | 实扣（元） |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for op in [*LIMITS, "合计"]:
        part = [r for r in rows if op == "合计" or r["operation"] == op]
        counts = " | ".join(
            _total(part, k)
            for k in (
                "input_tokens",
                "output_tokens",
                "total_tokens",
                "estimated_cny",
                "actual_cny",
            )
        )
        lines.append(
            f"| {op} | {len(part)} | {sum(r['status'] == 'success' for r in part)} | {counts} |"
        )
    lines.extend(
        [
            "",
            (
                "单项数据缺失时该列合计显示未提供，未知用量和实扣均不按零计算。"
                "通过 trace_id 对照步骤及模型调用。样本只用于验证接入，不能外推整库质量。"
            ),
        ]
    )
    if report["live"]:
        lines.extend(
            [
                "",
                "需显式确认成本后执行一次 `python -m tests.live_m4 --confirm-bailian`。",
            ]
        )
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def collect(out: Path, embedding, chat, ledger: Settings, run_id: str, *, confirm_bailian=False):
    live = _validate(embedding, chat, ledger, confirm_bailian)
    files = _fixtures()
    if _usage(ledger, run_id):
        raise ValueError("相同评测标签已经有请求，拒绝重复运行。")
    out.mkdir(parents=True, exist_ok=False)
    report = {
        "live": live,
        "run_id": run_id,
        "stage": "index",
        "digests": DIGESTS,
        "prompt_version": PROMPT_VERSION,
        "results": {},
        "passed": False,
    }
    try:
        with isolated_settings() as config:
            local = replace(config, run_id=run_id)
            budget = _Budget(local, ledger, files)
            emb, gen = _Restricted(embedding, budget), _Restricted(chat, budget)
            with (
                live_server(settings=local, embedding=emb, chat=gen, planner_mode="auto") as server,
                authenticated(server) as client,
            ):
                client.timeout = httpx.Timeout(100, connect=5)
                _exercise(Session(server, client, emb, gen, None), files, report)
    except (
        AssertionError,
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        ImportError,
        httpx.HTTPError,
        psycopg.Error,
    ) as exc:
        report["failure_type"] = type(exc).__name__
    finally:
        rows = _usage(ledger, run_id)
        report["passed"] = _passed(report, rows)
        _write(out, report, rows)
    return report


def main(argv=None):
    """旧版结果可离线回放，禁止重新向云端提交向量请求。"""
    parser = argparse.ArgumentParser(description="M5.5 已停用旧版云向量实验。", allow_abbrev=False)
    parser.parse_args(argv)
    parser.error("请使用 python -B -m tests.live_local reports/M5.5/新目录。")


if __name__ == "__main__":
    main()
