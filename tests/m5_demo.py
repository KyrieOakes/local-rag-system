"""开发文档第 8 章与 8.1 的真实 HTTP 重放。两条链路均在全新本地隔离库运行。"""

import json
from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from docx import Document
from PIL import Image
from pypdf import PdfReader

from backend.app.reading import work_once
from backend.worker import run_once
from tests.m1 import DOCS, MANIFEST, Upload, authenticated, begin, fixture, send_file, snapshot
from tests.m4 import _choose, _minutes, exact_quote
from tests.m4_replay import SPACE, scenario

QUESTION = "我 12 月 12 号好像有几个开发文档，都干了些啥？"
SCHEDULE = "最终到底哪天上线？"
ROOT = Path(__file__).resolve().parents[1]
# 仅供独立文字对照库使用的人工转写。办公库只上传冻结的 PDF 原件。
_TRANSCRIPT = """# 星桥项目交付纪要
2026 年 12 月 14 日
交付计划包含 24 台演示终端。
仓库按到货清单核验设备，测试组另行记录通电结果。
# 星桥仓库收货记录
2026-12-15 第三库区
应收 24 台，实收 22 台。
未到货的 2 台已通知补发。
# 星桥项目复核意见
2026 年 12 月 16 日
测试组已对到货终端完成通电检查。
终端检测台账
批号 XQ-714
通过 19 台，待复核 3 台。
待复核设备不得交付。
"""


def _binary(upload, word):
    title, *lines = upload.content.decode().splitlines()
    title = title.removeprefix("# ")
    out = BytesIO()
    if word:
        document = Document()
        document.add_heading(title, 1)
        for line in lines:
            document.add_paragraph(line)
        document.save(out)
    else:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen.canvas import Canvas

        font = "DemoHeiti"
        if font not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(font, "/System/Library/Fonts/STHeiti Light.ttc"))
        canvas = Canvas(out, pagesize=(595, 842), invariant=1, pageCompression=1)
        for i, text in enumerate([title, *lines]):
            canvas.setFont(font, 22 if i == 0 else 14)
            canvas.drawString(54, 755 - i * 52, text)
        canvas.showPage()
        canvas.save()
    return Upload(str(Path(upload.name).with_suffix(".docx" if word else ".pdf")), out.getvalue())


def review_files(office: bool = True) -> dict[str, Upload]:
    """A-D 为首轮，E 为第二场会议，F 为跨年变体。上传时钟使用 BASE 原始时刻。"""
    items = {k: fixture(k) for k in "ABCDEF"}
    if office:
        items = {k: _binary(v, k in "ADF") for k, v in items.items()}
    return items


def batch_files(office: bool = True) -> dict[str, Upload]:
    """OLD 预先导入。本批 P 至 T 使用完整清单长度，第一次传输只截断 T。"""
    items = {
        "OLD": _minutes("旧纪要", 10, "排期已确定为周三上线。"),
        "P": _minutes("初版纪要", 11, "原定周五上线。"),
        "Q": _minutes("调整纪要", 14, "建议改到下周一。"),
        "R": Upload(
            "联调记录.md", "# 联调记录\n2026-12-14 · 会议纪要\n联调工作已经完成。\n".encode()
        ),
        "S": Upload("终端交付纪要.md", _TRANSCRIPT.encode()),
        "T": Upload("复核补充.txt", "已安排两名复核人员。\n".encode()),
    }
    if office:
        for k in "PQR":
            items[k] = _binary(items[k], k != "R")
        raw = (ROOT / "evaluation/parse/fixtures/PARSE-05.pdf").read_bytes()
        items["S"] = Upload("终端交付纪要.pdf", raw)
    return items


def _publish(session, files, *, outsider=False):
    records = []
    try:
        for key, file in files.items():
            date_key = "F" if outsider else key
            session.server.set_time(
                DOCS[date_key]["uploaded_at"] if date_key in DOCS else "2026-12-10T09:00:00+08:00"
            )
            if outsider:
                with authenticated(session.server, "u2") as other:
                    batch = begin(other, [file], "team_x")
                    item = send_file(other, batch, 1, file)
            else:
                batch = begin(session.client, [file])
                item = send_file(session.client, batch, 1, file)
            assert item["status"] == "received"
            records.append(item)
        assert run_once(session.server.settings, session.embedding) == len(files)
        session.register(files, records)
    finally:
        session.server.set_time(MANIFEST["now"])


def _ids(session, result, field):
    observed = [session.labels[k] for k in result[field]]
    assert len(set(observed)) == len(observed)
    return sorted(observed)


def _compact(text):
    return "".join(text.split())


_FACTS = {
    "A": ("单个文件现在可以独立重试",),
    "B": ("已经增加项目筛选", "性能测试尚未完成"),
    "D": ("计划下周补充性能测试",),
    "E": ("还缺少峰值流量样本", "评审顺延"),
    "P": ("原定周五上线",),
    "Q": ("建议改到下周一",),
    "R": ("联调工作已经完成",),
    "S": (
        "交付计划包含24台演示终端",
        "应收24台，实收22台",
        "批号XQ-714",
        "通过19台，待复核3台",
        "待复核设备不得交付",
    ),
    "T": ("已安排两名复核人员",),
}


class _Audit:
    """按服务返回的版本取原件与静态预览，再从原始字节独立核对引用。"""

    def __init__(self, session):
        self.session = session
        self.originals = {}
        self.pages = {}
        self.events = []
        self.image = None

    def _get(self, key, endpoint):
        row = self.session.mapping[key]
        url = f"documents/{row['document_id']}/{endpoint}"
        return self.session.client.get(
            url, params={k: row[k] for k in ("version_id", "build_id")}
        ).raise_for_status()

    def _original(self, key):
        file = self.session.files[key]
        original = self._get(key, "content")
        assert original.headers["X-Document-Version"] == self.session.mapping[key]["version_id"]
        assert original.content == file.content
        if file.name.endswith((".txt", ".md")):
            return file.content.decode("utf-8-sig"), [], []
        payload = self._get(key, "parsed").json()
        assert all(payload[k] == v for k, v in self.session.mapping[key].items())
        assert payload["quality"] == "ok" and not payload["review"]
        if file.name.endswith(".docx"):
            units = [p.text for p in Document(BytesIO(file.content)).paragraphs]
        else:
            units = [page.extract_text() for page in PdfReader(BytesIO(file.content)).pages]
        return payload["text"], payload["blocks"], units

    def _check(self, key, src):
        if key not in self.originals:
            self.originals[key] = self._original(key)
        text, blocks, units = self.originals[key]
        assert exact_quote(text, src)
        if not blocks:
            return
        loc, quote = src["locator"], _compact(src["quote"])
        (block,) = [
            b
            for b in blocks
            if b["start_char"] <= loc["start_char"] and b["end_char"] >= loc["end_char"]
        ]
        assert all(loc.get(k) == v for k, v in block["locator"].items())
        assert src["source"] == block["source"] and src["confidence"] == block["confidence"]
        if "paragraph" in loc:
            assert 1 <= loc["paragraph"] <= len(units) and quote in _compact(
                units[loc["paragraph"] - 1]
            )
            return
        page = loc["page"]
        assert 1 <= page <= len(units)
        if src["source"] == "native":
            assert quote in _compact(units[page - 1])
        else:
            assert key == "S" and page in (2, 3) and quote in _compact(_TRANSCRIPT)
            assert 0 < src["confidence"] <= 1
        x, y, right, bottom = loc["bbox"]
        assert 0 <= x < right <= 1 and 0 <= y < bottom <= 1
        if (key, page) not in self.pages:
            response = self._get(key, f"pages/{page}")
            assert response.headers["content-type"] == "image/png"
            with Image.open(BytesIO(response.content)) as picture:
                self.pages[key, page] = picture.convert("L")
        image = self.pages[key, page]
        region = (
            int(x * image.width),
            int(y * image.height),
            round(right * image.width),
            round(bottom * image.height),
        )
        lo, hi = image.crop(region).getextrema()
        assert lo < hi, "引用区域没有可见内容"
        if key == "S" and "通过19台，待复核3台" in quote:
            assert page == 3 and src["source"] == "ocr"
            assert 0.1 <= x < right <= 0.9 and 0.35 <= y < bottom <= 0.57
            self.image = {"page": page, "bbox": loc["bbox"], "confidence": src["confidence"]}

    def check(self, label, result, keys, *, status="answered", facts=True):
        session = self.session
        assert result["status"] == status
        response = json.dumps(result, ensure_ascii=False)
        for excluded in ("OLD", "X"):
            assert all(
                token not in response for token in session.mapping.get(excluded, {}).values()
            )
        assert "周三上线" not in response
        matched = _ids(session, result, "matched_ids")
        read = _ids(session, result, "read_ids")
        assert set(read) <= set(matched)
        for doc in result["documents"]:
            name = session.labels[doc["document_id"]]
            assert name in matched and all(doc[k] == v for k, v in session.mapping[name].items())
        sources, statements, citations = {}, {}, []
        for src in result["sources"]:
            name = session.labels[src["document_id"]]
            assert name in read and name in keys and src["id"] not in sources
            assert all(src[k] == v for k, v in session.mapping[name].items())
            self._check(name, src)
            sources[src["id"]] = (name, _compact(src["quote"]))
            citations.append(
                {
                    "file": name,
                    "source": src.get("source", "native"),
                    "locator": src["locator"],
                    "confidence": src.get("confidence"),
                    "sha256": sha256(src["quote"].encode()).hexdigest(),
                }
            )
        for claim in result["claims"]:
            assert claim["source_ids"] and claim["text"].strip()
            for sid in claim["source_ids"]:
                name, quote = sources[sid]
                assert _compact(claim["text"]) == quote
                statements.setdefault(name, []).append(quote)
        if facts:
            assert sorted(statements) == sorted(keys)
            assert result["coverage"]["supported"] == len(statements)
            for name, quotes in statements.items():
                for fact in _FACTS[name]:
                    assert any(fact in quote for quote in quotes), (
                        f"{label} 未核实 {name} 的必要事实"
                    )
        self.events.append(
            {
                "name": label,
                "status": result["status"],
                "matched": matched,
                "read": read,
                "source_files": sorted(statements),
                "citations": citations,
                "quotes": len(sources),
                "claims": len(result["claims"]),
                "coverage": result["coverage"],
            }
        )
        return sorted(statements)

    def finish(self):
        s = self.session
        with s.server.connect() as conn:
            calls = conn.execute("SELECT count(*) FROM model_usage").fetchone()[0]
        assert not calls and not s.replay.calls and not s.query_batches and not s.index_batches
        assert not any(
            x["event"] in ("generate", "plan") and x.get("model_id") for x in s.operations
        )
        for image in self.pages.values():
            image.close()
        return {
            "model_calls": calls,
            "events": self.events,
            "page_previews": len(self.pages),
            "requests": [
                {k: row[k] for k in ("operation", "status", "elapsed_ms")} for row in s.requests
            ],
        }


def _choose_option(session, question, cid, first, option, scope=None):
    return _choose(
        session, question, cid, first["clarification"], option, scope=scope, allow_cloud=False
    )


def _review(session, office):
    files = review_files(office)
    audit = _Audit(session)
    _publish(session, {"X": files["F"]}, outsider=True)
    _publish(session, {k: files[k] for k in "ABCD"})
    initial = session.query(QUESTION, allow_cloud=False, stream=True)
    events = session.requests[-1]["events"]
    assert events.count("done") == 1 and events.index("progress") < events.index(
        "source"
    ) < events.index("claim") < events.index("done")
    business = audit.check("工作日期", initial, "AB")
    assert _ids(session, initial, "matched_ids") == _ids(session, initial, "read_ids") == business
    first = initial["scope"]
    assert (
        first["date_field"] == "business_date"
        and first["date_from"] == first["date_to"] == "2026-12-12"
    )
    assert "2025" not in initial["message"] and not initial["clarification"]
    assert all(initial["coverage"][k] == 2 for k in ("matched", "read", "supported"))

    # “当天”由当前已选日期范围传入；不依赖尚未交付的多轮指代恢复。
    upload_scope = {k: first[k] for k in ("date_from", "date_to")} | {"date_field": "uploaded_at"}
    catalog = session.query("当天我上传了几份开发日志？", scope=upload_scope, allow_cloud=False)
    audit.check("上传日期", catalog, "", facts=False)
    uploaded = _ids(session, catalog, "matched_ids")
    assert catalog["operation"] == "catalog" and catalog["scope"]["date_field"] == "uploaded_at"
    assert catalog["scope"]["uploaded_by_me"] and uploaded == ["A", "C"]
    assert (
        catalog["coverage"]["matched"] == 2 and not catalog["read_ids"] and not catalog["sources"]
    )
    assert sorted(session.labels[d["document_id"]] for d in catalog["documents"]) == uploaded

    def chosen(keys):
        return {"document_ids": [session.mapping[k]["document_id"] for k in keys]}

    topic = "当时性能测试怎么安排的？"
    narrow = session.query(topic, scope=chosen("AB"), allow_cloud=False)
    audit.check("限两份日志", narrow, "B")
    assert "下周" not in json.dumps(narrow, ensure_ascii=False)
    expanded = session.query(topic, scope=chosen("ABD"), allow_cloud=False)
    audit.check("加入会议", expanded, "BD")

    _publish(session, {"E": files["E"]})
    candidates = session.query(
        "我记得有次会上说过测试的事，是哪次？", scope={"kind": "会议纪要"}, allow_cloud=False
    )
    meetings = audit.check("会议候选", candidates, "DE")
    selected = session.query("为什么顺延？", scope=chosen("E"), allow_cloud=False)
    meeting_choice = audit.check("勾选会议", selected, "E")
    assert _ids(session, selected, "read_ids") == meeting_choice

    _publish(session, {"F": files["F"]})
    start = len(session.operations)
    cid = str(uuid4())
    ambiguity = session.query(QUESTION, conversation_id=cid, allow_cloud=False)
    audit.check("跨年", ambiguity, "", status="clarify", facts=False)
    assert not ambiguity["read_ids"] and not ambiguity["sources"]
    assert not any(r["event"] == "read" for r in session.operations[start:])
    options = ambiguity["clarification"]["options"]
    years = sorted(o["year"] for o in options)
    assert years == [2025, 2026]
    selected = _choose_option(
        session, QUESTION, cid, ambiguity, next(o for o in options if o["year"] == 2026)
    )
    year_choice = audit.check("选择年份", selected, "AB")
    assert _ids(session, selected, "read_ids") == year_choice
    return {
        "business": business,
        "uploaded": uploaded,
        "years": years,
        "year_choice": year_choice,
        "meetings": meetings,
        "meeting_choice": meeting_choice,
        "sse": dict(Counter(events)),
        **audit.finish(),
    }


def _drain(session):
    """分别核算真正发布的构建数，以及后台逐份阅读的派发次数。"""
    jobs = run_once(session.server.settings, session.embedding)
    for n in range(12):
        if not work_once(session.server.settings, chat=session.chat, embedding=session.embedding):
            return jobs, n
    raise AssertionError("没有新资料时后台阅读没有停止")


def _counts(snapshot):
    result = snapshot["result"]
    coverage = result["coverage"]
    items = Counter(item["status"] for item in snapshot["items"])
    assert coverage["matched"] == len(snapshot["items"]) == 5
    assert coverage["supported"] == coverage["read"] and not coverage["skipped"]
    keys = ("read", "failed", "pending")
    assert all(coverage[k] == items[k] for k in keys)
    return [coverage[k] for k in keys]


def _receipts(session, task_id):
    with session.server.connect() as conn:
        return conn.execute(
            """
            SELECT position,document_id,version_id,build_id,trace_id,md5(outcome::text)
              FROM reading_items WHERE task_id=%s AND status='read' ORDER BY position
        """,
            (task_id,),
        ).fetchall()


def _dispute(session, audit, batch):
    cid = str(uuid4())
    scope = {"batch_id": batch}
    question = session.query(SCHEDULE, conversation_id=cid, scope=scope, allow_cloud=False)
    audit.check("排期需确认", question, "PQ", status="clarify", facts=False)
    assert not question["claims"]
    options = question["clarification"]["options"]
    assert any("周五" in o["label"] for o in options) and any(
        "下周一" in o["label"] for o in options
    )
    compare = next(o for o in options if "对比" in o["label"])
    selected = _choose_option(session, SCHEDULE, cid, question, compare, scope)
    assert _ids(session, selected, "read_ids") == ["P", "Q"]
    return audit.check("比较两种说法", selected, "PQ")


def _batch(session, office):
    files = batch_files(office)
    audit = _Audit(session)
    _publish(session, {"OLD": files["OLD"]})
    client = session.client
    batch = begin(client, [files[k] for k in "PQRST"])
    request = {"batch_id": batch, "space_id": SPACE, "allow_cloud": False}
    response = client.post("reading-tasks", json=request).raise_for_status()
    assert response.status_code == 202
    initial = response.json()
    assert initial["batch_id"] == batch and _counts(initial) == [0, 0, 5]
    assert [i["position"] for i in initial["items"]] == list(range(1, 6))
    assert [i["filename"] for i in initial["items"]] == [files[k].name for k in "PQRST"]
    task = initial["task_id"]
    url = f"reading-tasks/{task}"
    first = send_file(client, batch, 1, files["P"])
    assert _drain(session) == (1, 1)
    session.register({"P": files["P"]}, [first])
    early = client.get(url).raise_for_status().json()
    assert _counts(early) == [1, 0, 4]
    audit.check("首份可见", early["result"], "P", status="partial")

    items = [send_file(client, batch, i, files[k]) for i, k in enumerate("QRS", 2)]
    # 保留完整清单，只截断第 5 项的传输。真实服务决定错误类别和是否允许原位重试。
    repaired = files["T"]
    interrupted = Upload(repaired.name, repaired.content[:-1])
    failure = send_file(client, batch, 5, interrupted)
    assert failure["status"] == "failed" and failure["retryable"] and not failure["version_id"]
    assert _drain(session) == (3, 3)
    session.register({k: files[k] for k in "QRS"}, items)
    partial = client.get(url).raise_for_status().json()
    assert partial["status"] == "partial" and _counts(partial) == [4, 1, 0]
    assert partial["items"][-1]["status"] == "failed"
    assert partial["items"][0]["trace_id"] == early["items"][0]["trace_id"]
    assert any("分歧" in note for note in partial["result"]["warnings"])
    audit.check("缺一项", partial["result"], "PQRS", status="partial")
    if office:
        assert audit.image and audit.image["page"] == 3
    comparison = _dispute(session, audit, batch)
    before = snapshot(session.server)
    receipts = _receipts(session, task)
    assert len(receipts) == 4 and all(r[4] for r in receipts)

    # 主动关闭 HTTP 会话，重新登录，重新订阅同一任务。服务不得重读已完成项。
    client.close()
    with authenticated(session.server) as new:
        session.client = new
        resumed = new.get(url).raise_for_status().json()
        repeated = new.post("reading-tasks", json=request).raise_for_status().json()
        assert resumed == partial == repeated
        assert _drain(session) == (0, 0)
        assert receipts == _receipts(session, task)
        fixed = send_file(new, batch, 5, repaired)
        assert fixed["status"] == "received"
        retried = _drain(session)
        assert retried == (1, 1)
        session.register({"T": repaired}, [fixed])
        final = new.get(url).raise_for_status().json()
        assert final["status"] == "completed" and _counts(final) == [5, 0, 0]
        audit.check("恢复后", final["result"], "PQRST")
        assert _drain(session) == (0, 0)
        assert new.get(url).raise_for_status().json() == final

    after = snapshot(session.server)
    for name in ("documents", "versions"):
        assert all(item in after[name] for item in before[name])
        assert len(after[name]) - len(before[name]) == 1
    now = _receipts(session, task)
    stable = len(now) == 5 and now[:4] == receipts and final["items"][:4] == partial["items"][:4]
    assert stable and now[-1][0] == 5
    for field in ("claims", "sources"):
        original = partial["result"][field]
        updated = final["result"][field]
        assert updated[: len(original)] == original
    previous = {s["id"] for s in partial["result"]["sources"]}
    added = [s for s in final["result"]["sources"] if s["id"] not in previous]
    changed = sorted({session.labels[s["document_id"]] for s in added})
    assert changed == ["T"]
    trace = [initial, early, partial, resumed, final]
    old_visible = any("周三上线" in json.dumps(item, ensure_ascii=False) for item in trace)
    assert not old_visible and all(
        row["task_id"] == task and row["batch_id"] == batch for row in trace
    )
    return {
        "initial": _counts(initial),
        "early": _counts(early),
        "partial": _counts(partial),
        "complete": _counts(final),
        "old_visible": old_visible,
        "failure": failure["error_code"],
        "reconnected": resumed == partial,
        "before_after_stable": stable,
        "comparison": comparison,
        "retried": changed,
        "new_versions": len(after["versions"]) - len(before["versions"]),
        "extra_reads": retried[1],
        "added_sources": len(added),
        "image_page": (audit.image or {}).get("page"),
        "screenshot": audit.image,
        **audit.finish(),
    }


def _measure(fn, office):
    import traceback

    started = perf_counter()
    try:
        with scenario(mode="local") as session:
            details = fn(session, office)
    except Exception as exc:  # noqa: BLE001 — 继续独立场景，只存异常类型和代码行，不写正文或令牌。
        trace = traceback.extract_tb(exc.__traceback__)
        details = {
            "error": type(exc).__name__,
            "where": [f"{Path(x.filename).name}#{x.lineno}" for x in trace[-3:]],
        }
    return {
        **details,
        "passed": "error" not in details,
        "elapsed_ms": round(1000 * (perf_counter() - started), 3),
    }


def run() -> dict:
    """两种格式各两个独立库。配对比较已核实的必要事实、文件范围、覆盖与重试结果。"""
    data = {}
    comparisons = {
        "review": ("business", "uploaded", "meetings", "meeting_choice", "years", "year_choice"),
        "batch": (
            "initial",
            "early",
            "partial",
            "complete",
            "comparison",
            "retried",
            "new_versions",
        ),
    }
    for mode in ("text", "office"):
        data[mode] = {
            name: _measure(fn, mode == "office")
            for name, fn in (("review", _review), ("batch", _batch))
        }
    paired = {}
    for name, fields in comparisons.items():
        text, office = data["text"][name], data["office"][name]

        def signature(record):
            return [
                (p["name"], p["status"], p["matched"], p["read"], p["source_files"], p["coverage"])
                for p in record["events"]
            ]

        paired[name] = (
            text["passed"]
            and office["passed"]
            and all(text[k] == office[k] for k in fields)
            and signature(text) == signature(office)
        )
    return {"passed": all(paired.values()), "paired": paired, **data}


def summary(data) -> str:
    text = [
        "## 两条真实 HTTP 演示",
        "",
        (
            "逐次使用独立测试库和固定时钟。文字版与办公版比较相同问题、可见资料、必要事实及范围。"
            "文字版的截图内容由人工转写，办公版直接上传原始 PDF。均采用本地检索与原句摘录。"
        ),
        "",
        "| 场景 | 文字版 | 办公版 | 配对一致 |",
        "|---|---:|---:|---:|",
    ]
    for name, title in (("review", "工作日期、上传日期与选择"), ("batch", "上传、增量阅读及恢复")):
        cells = []
        for mode in ("text", "office"):
            row = data[mode][name]
            cells.append(
                f"通过，{row['elapsed_ms']:.1f} ms" if row["passed"] else f"失败，{row['error']}"
            )
        paired = "是" if data["paired"][name] else "否"
        text.append(f"| {title} | {cells[0]} | {cells[1]} | {paired} |")
    if data["paired"]["review"]:
        row = data["office"]["review"]
        text.extend(
            [
                "",
                (
                    f"工作日期命中 {'、'.join(row['business'])}，上传日期命中 {'、'.join(row['uploaded'])}。"
                    "日志中未完成的性能测试在会议中仍是计划。两场会议用显式范围选择，跨年用澄清反馈选择。"
                    f"首题收到 {row['sse']['done']} 个流式终态。未将显式选择计为自动多轮指代。"
                ),
            ]
        )
    if data["paired"]["batch"]:
        row = data["office"]["batch"]
        path = " → ".join(
            "/".join(map(str, row[k])) for k in ("initial", "early", "partial", "complete")
        )
        text.extend(
            [
                "",
                (
                    f"按已读、失败、待处理记录进度为 {path}。"
                    f"批外旧纪要未进入回答，原计划与建议分别附出处。第 {row['image_page']} 页截图的数量和待复核状态可定位。"
                    f"截断传输触发 {row['failure']}，重建 HTTP 会话后恢复同一任务。"
                    f"仅补交 {'、'.join(row['retried'])}，新增 {row['new_versions']} 个版本、{row['extra_reads']} 次分项阅读，"
                    "已完成项的版本、阅读记录及依据保持不变。未模拟修复内部结构损坏的文件。"
                ),
            ]
        )
    if data["passed"]:
        calls = sum(
            data[m][k]["model_calls"] for m in ("text", "office") for k in ("review", "batch")
        )
        text.extend(
            [
                "",
                f"模型 HTTP 调用合计 {calls} 次。OCR 在本机执行。耗时包含隔离服务、原件导入及独立核验。",
            ]
        )
    return "\n".join(text) + "\n"
