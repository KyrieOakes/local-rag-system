"""M2 独立测评。真实 HTTP、原件、Worker 和数据库，百炼仅使用模拟传输。"""

import hashlib
import json
import re
from collections import Counter
from contextlib import ExitStack
from itertools import groupby
from pathlib import Path
from threading import Lock
from uuid import uuid4

import httpx
from psycopg.rows import dict_row

from backend.app.models import legacy_fixture as load_embedding
from backend.testing import live_server
from tests.m1 import (
    DOCS,
    MANIFEST,
    Upload,
    authenticated,
    content,
    directory,
    fixture,
    get_batch,
    send_file,
    snapshot,
    verify_metadata,
)

PARSE = Path(__file__).resolve().parents[1] / "evaluation" / "parse"


def _work(server, provider):
    from backend.worker import run_once

    run_once(server.settings, provider.client)


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _vector(text):
    # 每一维是能以 float32 精确表示的整数，避免比较时引入舍入误差。
    return list(bytes.fromhex(_digest(text))) * 32


class _Simulation:
    def __init__(self):
        self.calls = []
        self.fail_after = None
        self.statuses = []
        self.lock = Lock()
        self.client = load_embedding(
            {
                "EMBEDDING_MODEL": "text-embedding-v4",
                "EMBEDDING_API_KEY": "simulated-only",
                "EMBEDDING_BASE_URL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                "EMBEDDING_BATCH_SIZE": "2",
                "EMBEDDING_DIMENSIONS": "1024",
            },
            transport=httpx.MockTransport(self.respond),
        )

    def respond(self, request):
        body = json.loads(request.content)
        texts = body["input"]
        assert 1 <= len(texts) <= 2 and body["dimensions"] == 1024
        with self.lock:
            self.calls.append([_digest(text) for text in texts])
            fail = self.fail_after is not None and len(self.calls) > self.fail_after
            self.statuses.append(400 if fail else 200)
        if fail:
            return httpx.Response(400)
        rows = [{"index": i, "embedding": _vector(t)} for i, t in enumerate(texts)]
        return httpx.Response(200, json={"model": body["model"], "data": rows[::-1]})


def simulate():
    return _Simulation()


def send(client, files, mode="local", space_id="team_a"):
    manifest = {
        "space_id": space_id,
        "idempotency_key": uuid4().hex,
        "processing_mode": mode,
        "items": [file.descriptor() for file in files],
    }
    response = client.post("uploads", json=manifest).raise_for_status()
    assert response.status_code == 202
    batch_id = response.json()["batch_id"]
    items = [send_file(client, batch_id, pos, file) for pos, file in enumerate(files, 1)]
    assert items == get_batch(client, batch_id)["items"]
    return items


def _index(client, entry):
    result = (
        client.get(
            f"documents/{entry['document_id']}/index", params={"version_id": entry["version_id"]}
        )
        .raise_for_status()
        .json()
    )
    assert result["version_id"] == entry["version_id"]
    return result


def _load_dataset(case, dataset, server, clients):
    def group(key):
        doc = DOCS[key]
        cloud = case == "BASE-07" or (case == "BASE-06" and key == "A")
        return (
            doc["uploaded_at"],
            doc["uploaded_by"],
            doc["space_id"],
            "cloud" if cloud else "local",
        )

    items = {}
    assert not snapshot(server)["documents"]
    for (when, uploader, space, mode), keys in groupby(sorted(dataset, key=group), key=group):
        server.set_time(when)
        batch = list(keys)
        client = clients[uploader]
        sent = send(client, [fixture(k) for k in batch], mode, space)
        for key, item in zip(batch, sent, strict=True):
            assert item["status"] == "received"
            assert content(client, item).raise_for_status().content == fixture(key).content
            items[key] = item
    server.set_time(MANIFEST["now"])
    versions = {item["version_id"]: key for key, item in items.items()}
    rows = snapshot(server)["versions"]
    assert len(rows) == len(versions) == len(dataset)
    for row in rows:
        verify_metadata(row, versions[row["version_id"]])
    return items


def _version(items, version_id):
    [key] = [k for k, item in items.items() if item["version_id"] == version_id]
    return DOCS[key]["version_id"]


def _duplicate(server, client, provider, items, audit):
    [again] = send(client, [fixture("A")])
    assert again["status"] == "reused"
    _work(server, provider)
    listing = directory(client)
    [row] = listing
    current = snapshot(server)
    [doc] = current["documents"]
    assert len(current["versions"]) == 1
    assert row["document_id"] == again["document_id"] == items["A"]["document_id"]
    assert doc["latest_received_version_id"] == again["version_id"] == row["version_id"]
    assert doc["active_version_id"] == row["active_version_id"] == row["version_id"]
    index = _index(client, row)
    assert index["active_build_id"] == doc["active_build_id"] and index["chunks"]
    audit["repeat_status"] = again["status"]
    return {
        "document_count": len(listing),
        "active_version": _version(items, doc["active_version_id"]),
    }


def _quote(server, client, items, audit):
    item = items["B"]
    original = content(client, item).raise_for_status().content.decode("utf-8-sig")
    index = _index(client, item)
    assert index["index_status"] == "ready" and index["active_version_id"] == item["version_id"]
    [found] = [c for c in index["chunks"] if "搜索页" in c["text"]]
    assert original[found["start_char"] : found["end_char"]] == found["text"]
    [(line, quote)] = [
        (i, t)
        for i, t in enumerate(found["text"].splitlines(), found["start_line"])
        if "搜索页" in t
    ]
    assert original.splitlines()[line - 1] == quote and line <= found["end_line"]
    with server.connect() as conn:
        [(doc, version, body)] = conn.execute(
            """
             SELECT document_id::text,version_id::text,body FROM published_chunks
              WHERE space_id=%s AND build_id=%s AND ordinal=%s
        """,
            (MANIFEST["space_id"], index["active_build_id"], found["ordinal"]),
        ).fetchall()
    assert body == found["text"] and version == item["version_id"] and doc == item["document_id"]
    audit["locator"] = {
        k: found[k] for k in ("ordinal", "start_char", "end_char", "start_line", "end_line")
    }
    return {
        "source_ids": [k for k, i in items.items() if i["document_id"] == doc],
        "version": _version(items, version),
        "line": line,
        "quote": quote,
    }


def _failed_replacement(server, client, provider, items, audit):
    old = items["A"]
    before = _index(client, old)
    assert before["active_version_id"] == old["version_id"] and before["chunks"]
    # 首批成功、后续批次失败，不能把已取到的部分向量发布给检索。
    provider.fail_after = len(provider.calls) + 1
    replacement = Upload(
        fixture("A").name, "# 临时版本\n一段内容\n## 复核\n另一段内容\n".encode(), old["version_id"]
    )
    [new] = send(client, [replacement], "cloud")
    assert new["status"] == "received" and new["document_id"] == old["document_id"]
    assert new["version_id"] != old["version_id"]
    _work(server, provider)
    assert len(provider.calls) > provider.fail_after
    assert _index(client, new)["index_status"] == "failed"
    restart = simulate()
    _work(server, restart)
    after = _index(client, new)
    assert after["index_status"] == "failed" and not restart.calls
    [row] = [r for r in directory(client) if r["document_id"] == old["document_id"]]
    assert (
        row["version_id"] == new["version_id"]
        and row["active_version_id"] == after["active_version_id"]
    )
    with server.connect() as conn:
        rows = conn.execute(
            """
            SELECT version_id::text,build_id::text,count(*) FROM published_chunks
             WHERE document_id=%s AND space_id=%s GROUP BY version_id,build_id
        """,
            (old["document_id"], MANIFEST["space_id"]),
        ).fetchall()
    assert (old["version_id"], before["active_build_id"], len(before["chunks"])) in rows
    audit["replacement"] = {
        "version_id": new["version_id"],
        "status": after["index_status"],
        "visible_builds": rows,
        "calls_after_restart": len(restart.calls),
    }
    return {
        "active_version": _version(items, after["active_version_id"]),
        "partial_index_visible": bool(after["chunks"])
        or any(r[0] == new["version_id"] for r in rows),
    }


def _binding(server, provider, items, audit):
    labels = {v["document_id"]: k for k, v in items.items()}
    with server.connect() as conn:
        rows = conn.execute(
            """
            SELECT document_id::text,version_id::text,body,embedding::text,start_char,end_char
              FROM published_chunks WHERE space_id=%s ORDER BY document_id,ordinal
        """,
            (MANIFEST["space_id"],),
        ).fetchall()
    wrong = 0
    counts = Counter()
    assert any(len(set(batch)) == 2 for batch in provider.calls)
    assert Counter(t for batch in provider.calls for t in batch) == Counter(
        _digest(r[2]) for r in rows
    )
    # 此题冻结集内每段文字均唯一，可用其摘要独立还原每批输入所对应的文件。
    sources = {_digest(r[2]): labels[r[0]] for r in rows}
    assert len(sources) == len(rows)
    audit["batch_documents"] = [[sources[digest] for digest in batch] for batch in provider.calls]
    assert any(len(set(documents)) == 2 for documents in audit["batch_documents"])
    for doc, version, text, vector, start, end in rows:
        key = labels[doc]
        assert version == items[key]["version_id"]
        assert fixture(key).content.decode("utf-8-sig")[start:end] == text
        counts[key] += 1
        if not vector or json.loads(vector) != _vector(text):
            wrong += 1
    audit["checked_chunks"] = dict(counts)
    return {"wrong_vector_bindings": wrong, "indexed_ids": sorted(counts)}


def observe_case(case):
    if case not in ("BASE-03", "BASE-05", "BASE-06", "BASE-07"):
        raise ValueError("请选择已接入 M2 的用例")
    spec = next(c for c in MANIFEST["cases"] if c["id"] == case)
    dataset = spec.get("dataset", MANIFEST["default_dataset"])
    users = {MANIFEST["identity"]} | {DOCS[k]["uploaded_by"] for k in dataset}
    provider = simulate()
    with live_server(embedding=provider.client) as server, ExitStack() as stack:
        clients = {u: stack.enter_context(authenticated(server, u)) for u in sorted(users)}
        client = clients[MANIFEST["identity"]]
        items = _load_dataset(case, dataset, server, clients)
        audit = {
            "mapping": {
                k: {"document_id": i["document_id"], "version_id": i["version_id"]}
                for k, i in items.items()
            }
        }
        _work(server, provider)
        if case == "BASE-03":
            actual = _duplicate(server, client, provider, items, audit)
        elif case == "BASE-05":
            actual = _quote(server, client, items, audit)
        elif case == "BASE-06":
            actual = _failed_replacement(server, client, provider, items, audit)
        else:
            actual = _binding(server, provider, items, audit)
        if case in ("BASE-03", "BASE-05"):
            assert not provider.calls
        audit["simulated_batches_sha256"] = provider.calls
        audit["simulated_http_status"] = provider.statuses
        audit["database"] = snapshot(server)
        return actual, audit


def _blocks(server, client, item):
    index = _index(client, item)
    assert index["index_status"] == "ready" and index["active_version_id"] == item["version_id"]
    text = content(client, item).raise_for_status().content.decode("utf-8-sig")
    with server.connect() as conn, conn.cursor(row_factory=dict_row) as cur:
        blocks = cur.execute(
            """
            SELECT ordinal,kind,body AS text,heading_level,heading_path,start_line,end_line,start_char,end_char
              FROM blocks WHERE build_id=%s ORDER BY ordinal
        """,
            (index["active_build_id"],),
        ).fetchall()
    lines = [i for i, row in enumerate(text.splitlines(keepends=True), 1) for _ in row]
    for parts in (blocks, index["chunks"]):
        assert parts
        for i, part in enumerate(parts, 1):
            start, end = part["start_char"], part["end_char"]
            assert part["ordinal"] == i and 0 <= start < end <= len(text)
            assert text[start:end] == part["text"]
            assert (part["start_line"], part["end_line"]) == (lines[start], lines[end - 1])
    return blocks


def _markdown(blocks):
    headings = []
    path = []
    for b in blocks:
        if b["kind"] == "heading":
            level = b["heading_level"]
            title = b["text"].removeprefix("#" * level + " ")
            path = path[: level - 1] + [title]
            headings.append({"line": b["start_line"], "level": level, "text": title})
        assert b["heading_path"] == path
    [code] = [b for b in blocks if b["kind"] == "code"]
    [paragraph] = [b for b in blocks if b["kind"] == "paragraph"]
    lines = code["text"].splitlines()
    fence = chr(96) * 3
    assert lines[0].startswith(fence) and lines[-1] == fence
    assert all(b["kind"] in {"heading", "code", "list_item", "paragraph"} for b in blocks)
    return {
        "headings": headings,
        "list": [
            {"line": b["start_line"], "text": b["text"].removeprefix("- ")}
            for b in blocks
            if b["kind"] == "list_item"
        ],
        "code": {
            "lines": [code["start_line"], code["end_line"]],
            "language": lines[0][3:],
            "text": "\n".join(lines[1:-1]),
        },
        "paragraph": {"line": paragraph["start_line"], "text": paragraph["text"]},
    }


def _plain(blocks, raw):
    endings = {b"\r\n": "CRLF", b"\r": "CR", b"\n": "LF"}
    assert all(b["kind"] == "paragraph" for b in blocks)
    return {
        "encoding": "utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8",
        "line_endings": [endings[s] for s in re.findall(rb"\r\n|\r|\n", raw)],
        "paragraphs": [
            {"lines": [b["start_line"], b["end_line"]], "text": "\n".join(b["text"].splitlines())}
            for b in blocks
        ],
    }


def _batch(server, client, provider, files, sent):
    observed = {}
    failed = []
    for item in sent:
        key = item["relative_path"]
        if item["status"] == "failed":
            assert item["error_code"] == "invalid_encoding" and item["version_id"] is None
            observed[key] = None
            failed.append(key)
        else:
            [block] = _blocks(server, client, item)
            observed[key] = block["text"]
    before = snapshot(server)
    retry = send(client, files)
    _work(server, provider)
    after = snapshot(server)
    for item, again in zip(sent, retry, strict=True):
        assert again["status"] == ("failed" if item["status"] == "failed" else "reused")
        assert (
            again["document_id"] == item["document_id"]
            and again["version_id"] == item["version_id"]
        )
    with server.connect() as db:
        builds = db.execute("SELECT count(*) FROM index_builds").fetchone()[0]
    assert builds == len(before["versions"]) and after["documents"] == before["documents"]
    return {
        "files": observed,
        "failed_files": failed,
        "completed_count": sum(bool(r["active_version_id"]) for r in after["documents"]),
        "duplicate_imports_after_retry": len(after["versions"]) - len(before["versions"]),
    }


def observe_parse(number):
    if number not in (1, 2, 12):
        raise ValueError("请选择已接入 M2 的解析用例")
    cases = json.loads((PARSE / "manifest.json").read_bytes())["cases"]
    spec = next(c for c in cases if c["id"] == f"PARSE-{number:02d}")
    path = PARSE / spec["path"]
    paths = sorted(path.glob("*.txt")) if number == 12 else [path]
    files = [Upload(p.name, p.read_bytes()) for p in paths]
    provider = simulate()
    with live_server(embedding=provider.client) as server, authenticated(server) as client:
        server.set_time(MANIFEST["now"])
        sent = send(client, files)
        _work(server, provider)
        if number == 12:
            actual = _batch(server, client, provider, files, sent)
        else:
            blocks = _blocks(server, client, sent[0])
            actual = _markdown(blocks) if number == 1 else _plain(blocks, files[0].content)
        assert not provider.calls
        details = (
            {k: v for k, v in actual.items() if k != "files"}
            if number == 12
            else {
                "blocks": [
                    {
                        k: b[k]
                        for k in (
                            "ordinal",
                            "kind",
                            "start_line",
                            "end_line",
                            "start_char",
                            "end_char",
                        )
                    }
                    for b in blocks
                ]
            }
        )
        return {
            "id": spec["id"],
            "passed": actual == spec["expect"],
            "file_count": len(files),
            **details,
        }
