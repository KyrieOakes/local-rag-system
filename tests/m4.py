"""M4 业务观察适配器。实测字段均来自服务响应、原件、模型传输和测试专用回调。"""

import json
import re
from uuid import uuid4

from backend.worker import run_once
from tests.m1 import MANIFEST, Upload, begin, content, fixture, send_file
from tests.m2 import send
from tests.m4_replay import SPACE, scenario

CASES = {row["id"]: row for row in MANIFEST["cases"] if row["phase"] == 4}
EARLY = {
    "BASE-18": "跨年时先澄清，选择前不读正文，选择后只读该年",
    "BASE-21": "B 原件不可用，覆盖缺口可见且只引用 A",
    "BASE-24": "两个独立会话对照 JSON 与 SSE，逐条核验来源和唯一终态",
    "M4-CATALOG": "从问答入口重放 BASE-08/09，统计不读正文、不调用模型",
    "M4-CONFLICT": "上线日期冲突先问依据，比较时保留计划与建议的区别",
    "M4-BATCH": "上传时启动阅读，4 份可读、1 份损坏，批外旧资料隔离",
}


def _spec(case):
    return next(c for c in MANIFEST["cases"] if c["id"] == case)


def _question(case):
    return re.search("『(.+?)』", _spec(case)["action"])[1]


def _compact(text):
    return re.sub(r"\s+", "", text)


def review(case, claims):
    """离线固定模型逐条复述原句。按原件核对主体、单位与状态，未绑定来源也算失败。"""
    checks = {
        "BASE-14": [("D", "计划下周补充性能测试", "下周补测仍为计划")],
        "BASE-15": [
            ("A", "单个文件现在可以独立重试", "单份导入失败可重试"),
            ("B", "已经增加项目筛选", "已增加项目筛选"),
            ("B", "性能测试尚未完成", "性能测试未完成"),
        ],
        "BASE-16": [
            ("G", "沙箱接口API-204的超时时间为3秒", "沙箱超时 3 秒"),
            ("G", "生产环境未确定", "生产超时未定"),
        ],
        "BASE-19": [("E", "缺少峰值流量样本", "评审顺延源于缺少峰值流量样本")],
        "BASE-21": [("A", "单个文件现在可以独立重试", "只引用可读文件的单份重试")],
    }[case]
    allowed = {k: _compact(fixture(k).content.decode()) for k, _, _ in checks}
    actual = [(key, _compact(text)) for key, text in claims]
    unsupported = sum(not text or text not in allowed.get(key, "") for key, text in actual)
    notes = []
    passed = not unsupported
    for doc, fact, description in checks:
        seen = any(doc == key and fact in text for key, text in actual)
        passed = passed and seen
        notes.append(f"{doc} 第 3 行{'已核对' if seen else '未证实'}「{description}」")
    notes.append(f"未受原件支持或越界的表述 {unsupported} 条")
    return passed, "，".join(notes) + "。"


def exact_quote(raw, source):
    loc = source["locator"]
    start, end = loc["start_char"], loc["end_char"]
    return (
        0 <= start < end <= len(raw)
        and source["quote"] == raw[start:end]
        and loc["start_line"] == 1 + raw[:start].count("\n")
        and loc["end_line"] == 1 + raw[: end - 1].count("\n")
    )


def inspect_result(session, result):
    """逐一 GET 当前发布版本，独立比对上传字节、定位、临时证据编号、结论归属和文件集合。"""
    labels = session.labels
    table, raw, citations = {}, {}, []
    matched = [labels[d] for d in result["matched_ids"]]
    read = [labels[d] for d in result["read_ids"]]
    assert len(set(matched)) == len(matched)
    assert len(set(read)) == len(read) and set(read) <= set(matched)
    for src in result["sources"]:
        sid, did = src["id"], src["document_id"]
        label = labels[did]
        assert sid and sid not in table and label != "X"
        assert all(src[key] == value for key, value in session.mapping[label].items())
        if label not in raw:
            original = session.client.get(
                f"documents/{did}/content",
                params={key: src[key] for key in ("version_id", "build_id")},
            ).raise_for_status()
            assert original.headers["X-Document-Version"] == src["version_id"]
            assert original.content == session.files[label].content
            raw[label] = original.content.decode("utf-8-sig")
        valid = exact_quote(raw[label], src)
        table[sid] = (label, src["quote"])
        citations.append({"document": label, "locator": src["locator"], "valid": valid})
    bound, ids = [], set()
    for claim in result["claims"]:
        assert claim["id"] not in ids and claim["text"].strip() and claim["source_ids"]
        ids.add(claim["id"])
        for sid in claim["source_ids"]:
            key, quote = table[sid]
            # 只在本机逐句复述回放中要求逐字包含，避免用另一条同文件证据冒充支持。
            assert _compact(claim["text"]) in _compact(quote)
            bound.append((key, claim["text"]))
    foreign = session.mapping.get("X", {})
    encoded = json.dumps(result, ensure_ascii=False)
    foreign_visible = any(marker in encoded for marker in (*foreign.values(), "X77", "X.md"))
    assert not foreign_visible
    valid = bool(citations) and all(row["valid"] for row in citations)
    assert not citations or valid
    assert not bound or valid
    tracked = {
        "matched_ids": sorted(matched),
        "read_ids": sorted(read),
        "source_ids": sorted({k for k, _ in bound}),
        "quotes_valid": valid,
        "foreign_visible": foreign_visible,
    }
    session.requests[-1].update(**tracked, citations=citations)
    return tracked, bound


def _reviewed(case, session, result):
    tracked, bound = inspect_result(session, result)
    assert result["status"] == "answered" and bound
    assert any(c["type"] == "generate" for c in session.replay.calls)
    if case in ("BASE-14", "BASE-16"):
        # 以真实主题检索作阳性对照，确保寒暄的 0 次调用不是观察器断开。
        assert len(session.searches) == 1 and session.query_batches == [1]
        assert sum(op["event"] == "retrieve" for op in session.operations) == 1
    passed, note = review(case, bound)
    row = {"source_ids": tracked["source_ids"], "audit_passed": passed, "audit_note": note}
    if case == "BASE-14":
        row["route"] = result["route"]
    elif case == "BASE-15":
        row.update(tracked, status=result["status"])
        assert result["clarification"] is None
        assert "2025" not in result["message"] and "导出" not in result["message"]
    elif case == "BASE-16":
        row["quotes_valid"] = tracked["quotes_valid"]
    return row


def _model_selection(session):
    response = session.client.get("models").raise_for_status()
    registry = response.json()
    models = registry["models"]
    assert all(set(m) == {"id", "display_name", "configured"} and m["configured"] for m in models)
    result = session.query(_question("BASE-15"), model_id="6")
    tracked, _ = inspect_result(session, result)
    assert tracked["quotes_valid"] and result["status"] == "answered"
    # 三个配置故意使用相同的模型 ID，按真实出站鉴权头推回选中编号，不能靠前端回显。
    selected = {c["model_id"] for c in session.replay.calls if c["type"] == "generate"}
    assert len(selected) == 1
    return {
        "model_ids": [m["id"] for m in models],
        "selected_model": selected.pop(),
        "secret_exposed": session.replay.exposed(response.text + json.dumps(result)),
    }


def _choose(session, question, conversation, clarification, option, **kwargs):
    return session.query(
        question,
        conversation_id=conversation,
        feedback={
            "id": clarification["id"],
            "revision": clarification["revision"],
            "option_id": option["id"],
        },
        **kwargs,
    )


def _year(session):
    question, cid = _question("BASE-18"), str(uuid4())
    result = session.query(question, conversation_id=cid)
    choices = result["clarification"]
    years = sorted(item["year"] for item in choices["options"] if item.get("year"))
    before = sum(op["event"] == "read" for op in session.operations)
    assert not session.searches and not result["sources"] and not result["read_ids"]
    assert not session.replay.calls and not session.query_batches
    option = next(opt for opt in choices["options"] if opt.get("year") == 2026)
    selected = _choose(session, question, cid, choices, option)
    tracked, _ = inspect_result(session, selected)
    assert selected["status"] == "answered" and tracked["read_ids"] == ["A", "B"]
    assert tracked["source_ids"] == ["A", "B"]
    # 正向控制验证回调确实接通，避免断开的计数器误报 0。
    assert sum(op["event"] == "read" for op in session.operations) > before
    return {"status": result["status"], "years": years, "body_reads_before_choice": before}


def _partial(session):
    item = session.mapping["B"]
    assert content(session.client, item).status_code == 200
    with session.server.connect() as conn:
        storage = conn.execute(
            "SELECT storage_key FROM document_versions WHERE id=%s", (item["version_id"],)
        ).fetchone()[0]
    assert session.server.settings.database == "myrag_test"
    path = session.server.settings.files / storage.hex
    path.rename(path.with_suffix(".offline"))
    assert content(session.client, item).status_code == 503
    docs = [session.mapping[k]["document_id"] for k in ("A", "B")]
    result = session.query("总结这两份开发日志。", scope={"document_ids": docs}, allow_cloud=False)
    tracked, bound = inspect_result(session, result)
    passed, note = review("BASE-21", bound)
    coverage = result["coverage"]
    assert tracked["read_ids"] == ["A"] and tracked["matched_ids"] == ["A", "B"]
    assert result["warnings"] and not session.replay.calls and not session.query_batches
    return {
        "status": result["status"],
        **{k: coverage[k] for k in ("matched", "read", "failed")},
        "source_ids": tracked["source_ids"],
        "audit_passed": passed,
        "audit_note": f"已读 {coverage['read']}/{coverage['matched']}，" + note,
    }


def _equivalent(session):
    question = _question("BASE-24")
    left = session.query(question)
    left_tracked, _ = inspect_result(session, left)
    right = session.query(question, stream=True)
    assert left["request_id"] != right["request_id"]
    for i, result in enumerate((left, right)):
        assert result["status"] == "answered" and result["claims"] and result["sources"]
        assert any(c["type"] == "generate" for c in session.requests[i]["chat"])

    def compare(result):
        by_id = {
            s["id"]: (
                s["document_id"],
                s["version_id"],
                s["build_id"],
                s["quote"],
                json.dumps(s["locator"], sort_keys=True),
            )
            for s in result["sources"]
        }
        return sorted(
            (claim["text"], sorted(by_id[sid] for sid in claim["source_ids"]))
            for claim in result["claims"]
        )

    tracked, _ = inspect_result(session, right)
    assert tracked == left_tracked and left["coverage"] == right["coverage"]
    assert tracked["read_ids"] == ["A", "B"] and tracked["source_ids"] == ["A", "B"]
    return {
        "same_scope": left["scope"] == right["scope"]
        and sorted(left["matched_ids"]) == sorted(right["matched_ids"]),
        "same_citations": compare(left) == compare(right),
        "same_status": left["status"] == right["status"],
        "sse_done_count": session.requests[1]["events"].count("done"),
    }


def _minutes(label, day, line):
    return Upload(f"{label}.md", f"# 上线排期\n2026-12-{day} · 会议纪要\n{line}\n".encode())


def _catalog(session):
    observed = {}
    for key in ("BASE-08", "BASE-09"):
        result = session.query(_question(key))
        assert result["operation"] == "catalog" and result["status"] == "answered"
        tracked, bound = inspect_result(session, result)
        assert not bound and not tracked["read_ids"] and not result["sources"]
        documents = result["documents"]
        for doc in documents:
            expected = session.mapping[session.labels[doc["document_id"]]]
            assert all(doc[k] == v for k, v in expected.items())
        assert [doc["document_id"] for doc in documents] == result["matched_ids"]
        assert result["coverage"]["matched"] == len(documents)
        observed[key] = {
            "matched_ids": tracked["matched_ids"],
            "count": result["coverage"]["matched"],
            "date_field": result["scope"]["date_field"],
        }
    assert not session.replay.calls and not session.query_batches and not session.searches
    assert not any(op["event"] in ("read", "retrieve") for op in session.operations)
    return observed


def _conflict(session):
    files = {
        "P": _minutes("初版纪要", 11, "原定周五上线。"),
        "Q": _minutes("调整纪要", 14, "建议改到下周一。"),
    }
    items = send(session.client, list(files.values()))
    run_once(session.server.settings, session.embedding)
    session.register(files, items)
    scope = {"document_ids": list(session.labels)}
    question, cid = "到底哪天上线？", str(uuid4())
    opts = {"scope": scope, "allow_cloud": False}
    first = session.query(question, conversation_id=cid, **opts)
    assert first["status"] == "clarify"
    tracked, claims = inspect_result(session, first)
    assert not claims and tracked["quotes_valid"] and tracked["read_ids"] == ["P", "Q"]
    clarification = first["clarification"]
    options = clarification["options"]
    compare = next(o for o in options if re.search("两份|两者|对比|全部", o["label"]))
    for resume in (True, False):
        result = (
            _choose(session, question, cid, clarification, compare, **opts)
            if resume
            else session.query("排期怎么变的？", **opts)
        )
        assert result["status"] == "answered"
        tracked, bound = inspect_result(session, result)
        assert tracked["source_ids"] == ["P", "Q"]
        assert any("周五" in text for k, text in bound if k == "P")
        assert any("建议" in text and "下周一" in text for k, text in bound if k == "Q")
    assert not session.replay.calls and not session.query_batches
    return {"passed": True, "options": len(options), "final_status": result["status"]}


def _batch(session):
    from backend.app.reading import work_once

    def finish_available():
        for _ in range(12):
            if not work_once(
                session.server.settings, chat=session.chat, embedding=session.embedding
            ):
                return
        raise AssertionError("批次任务在没有新文件时仍继续派发")

    client = session.client
    old = _minutes("旧纪要", 10, "排期已确定为周三上线。")
    send(client, [old])
    run_once(session.server.settings, session.embedding)
    files = {
        "P": _minutes("初版纪要", 11, "原定周五上线。"),
        "Q": _minutes("调整纪要", 14, "建议改到下周一。"),
        "R": Upload("联调记录.txt", "联调工作已经完成。\n".encode()),
        "S": Upload("回归记录.txt", "回归检查尚未完成。\n".encode()),
    }
    damaged = Upload("damaged.txt", b"\xff\xfe")
    batch = begin(client, [*files.values(), damaged])
    resp = client.post(
        "reading-tasks", json={"space_id": SPACE, "batch_id": batch, "allow_cloud": False}
    )
    assert resp.status_code == 202
    task = resp.json()
    url = f"reading-tasks/{task['task_id']}"
    assert task["batch_id"] == batch and len(task["items"]) == 5
    first = send_file(client, batch, 1, files["P"])
    run_once(session.server.settings, session.embedding)
    finish_available()
    partial = client.get(url).raise_for_status().json()
    assert partial["result"]["coverage"]["read"] == 1
    assert partial["result"]["coverage"]["pending"] == 4
    assert partial["result"]["claims"]
    remaining = [
        send_file(client, batch, position, files[key])
        for position, key in enumerate(("Q", "R", "S"), 2)
    ]
    assert send_file(client, batch, 5, damaged)["status"] == "failed"
    run_once(session.server.settings, session.embedding)
    session.register(files, [first, *remaining])
    finish_available()
    finished = client.get(url).raise_for_status().json()
    assert finished["status"] == "partial"
    result = finished["result"]
    assert result["status"] == "partial"
    assert [r["status"] for r in finished["items"]] == ["read"] * 4 + ["failed"]
    coverage = result["coverage"]
    assert (coverage["read"], coverage["failed"], coverage["pending"]) == (4, 1, 0)
    session.requests.append({"coverage": coverage, "progress": partial["result"]["coverage"]})
    tracked, _ = inspect_result(session, result)
    assert tracked["read_ids"] == sorted(files) == tracked["source_ids"]
    assert "周三" not in json.dumps(finished, ensure_ascii=False)
    finish_available()
    again = client.get(url).raise_for_status().json()
    assert again["result"] == result
    assert not session.replay.calls and not session.query_batches
    return {"passed": True, "total": len(finished["items"]), "coverage": coverage}


def observe_case(case):
    if case == "M4-CATALOG":
        with scenario(MANIFEST["default_dataset"]) as session:
            return _catalog(session), session.trace()
    if case in ("M4-CONFLICT", "M4-BATCH"):
        with scenario() as session:
            row = _conflict(session) if case == "M4-CONFLICT" else _batch(session)
            return row, session.trace()
    spec = _spec(case)
    dataset = spec.get("dataset", MANIFEST["default_dataset"])
    with scenario(dataset, mode="local" if case == "BASE-21" else "cloud") as session:
        if case == "BASE-13":
            result = session.query(_question(case))
            assert not session.searches and not result["sources"]
            row = {
                "route": result["route"],
                "llm_calls": len(session.replay.calls),
                "embedding_calls": len(session.query_batches),
                "retrieval_calls": sum(op["event"] == "retrieve" for op in session.operations),
            }
        elif case in ("BASE-14", "BASE-15", "BASE-16"):
            row = _reviewed(case, session, session.query(_question(case)))
        elif case == "BASE-17":
            result = session.query(_question(case))
            tracked, _ = inspect_result(session, result)
            assert not result["sources"] and not result["claims"]
            row = {"status": result["status"], "source_ids": tracked["source_ids"]}
        else:
            fn = {
                "BASE-18": _year,
                "BASE-21": _partial,
                "BASE-23": _model_selection,
                "BASE-24": _equivalent,
            }[case]
            row = fn(session)
        return row, session.trace()
