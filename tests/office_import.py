"""办公集白名单 → 隔离 HTTP 上传 → 真实本地 Worker → 只读核账。

本模块不加载题目、答案或标注。业务端只收到文件、相对路径和普通上传参数。
冻结编号仅在采集端映射，先按上传时钟发布各版，再复核发布版与历史链。
"""

import re
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from datetime import datetime
from hashlib import sha256
from pathlib import Path, PurePosixPath
from time import perf_counter
from uuid import uuid4

from psycopg.rows import dict_row

from backend.app.config import MAX_BATCH, MAX_FILES, MAX_ITEM
from backend.app.index_checks import original_bytes
from backend.app.models import load_embedding
from backend.testing import TestServer, _isolated
from backend.worker import run_once
from tests.m1 import Upload, authenticated, send_file


@dataclass
class Imported:
    """前三项按清单各自的编号映射，builds、actual 均以冻结版号为键。"""

    documents: dict[str, str] = field(default_factory=dict)
    versions: dict[str, str] = field(default_factory=dict)
    batches: dict[str, str] = field(default_factory=dict)
    builds: dict[str, str] = field(default_factory=dict)
    actual: dict[str, dict] = field(default_factory=dict)
    diagnostics: dict = field(default_factory=dict)


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _empty_test_server(server):
    settings = server.settings
    initial = _isolated.get(settings.schema)
    _check(
        initial is not None
        and replace(settings, run_id=initial.run_id) == initial
        and re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/api/v1", server.base_url),
        "只能导入当前活动的本机隔离测试服务",
    )
    with server.connect() as conn:
        target = conn.execute(
            "SELECT current_database(), current_user, current_schema()"
        ).fetchone()
        _check(target == ("myrag_test", "myrag_test", settings.schema), "测试库或隔离环境不符")
        occupied = conn.execute("""
            SELECT EXISTS(SELECT FROM upload_batches) OR EXISTS(SELECT FROM documents)
                OR EXISTS(SELECT FROM index_builds) OR EXISTS(SELECT FROM model_usage)
        """).fetchone()[0]
        _check(not occupied, "必须使用空的隔离测试库")


def _read(root, row):
    # 只解引用这一个白名单路径，拒绝借目录链接跨出原件树。不枚举目录。
    split, version, relative = row["split"], row["version_id"], row["relative_path"]
    _check(split in {"dev", "fixed", "scale"}, "不允许此分组")
    _check("/" not in version and version not in (".", ".."), "版本号无效")
    prefix = f"{split}/corpus/" + ("" if split == "scale" else f"{version}/")
    _check(
        row["path"] == prefix + relative
        and not re.search(r"[\x00-\x1f\x7f\\:]", row["path"])
        and PurePosixPath(relative).suffix in {".txt", ".md"}
        and not {"", ".", ".."}.intersection(relative.split("/")),
        "原件路径与白名单不符",
    )
    path = root
    for part in row["path"].split("/"):
        path = path / part
        _check(not path.is_symlink(), "原件路径包含链接")
    _check(path.is_file() and 0 < path.stat().st_size <= MAX_ITEM, "原件不可用")
    raw = path.read_bytes()
    _check(sha256(raw).hexdigest() == row["sha256"], "原件摘要不符")
    _check(len(raw.decode("utf-8-sig")) == row["char_count"], "原件字符数不符")
    return raw


def _prepare(root, documents, now):
    """预检整个批次集合，任何一份不合格都不创建上传批次。"""
    _check(root.is_dir() and not root.is_symlink(), "原件根目录无效")
    end = datetime.fromisoformat(now)
    _check(end.utcoffset() is not None, "测试时钟需要时区")

    def upload_time(row):
        timestamp = datetime.fromisoformat(row["uploaded_at"])
        _check(timestamp.utcoffset() is not None and timestamp <= end, "上传时钟无效")
        return timestamp

    batches, paths, latest, originals = defaultdict(list), {}, {}, {}
    for row in sorted(documents, key=upload_time):
        doc, version, batch = row["doc_id"], row["version_id"], row["batch_id"]
        user, space = row["uploaded_by"], row["space_id"]
        _check(
            all(isinstance(x, str) and x for x in (doc, version, batch))
            and version not in originals,
            "资料、版本或批次编号无效",
        )
        _check(
            row["processing_mode"] == "local"
            and (user, space) in {("u1", "team_a"), ("u2", "team_x")},
            "身份、空间或本地模式不符",
        )
        _check(type(row["active"]) is bool, "发布状态无效")
        group = batches[batch]
        if group:
            _check(
                all(group[0][k] == row[k] for k in ("uploaded_by", "space_id", "uploaded_at")),
                "批次跨用户、空间或时间",
            )
        path = (space, row["relative_path"])
        _check(paths.setdefault(path, doc) == doc, "同一空间路径对应多份资料")
        if previous := latest.get(doc):
            _check(
                not previous["active"]
                and (previous["space_id"], previous["relative_path"]) == path
                and upload_time(previous) < upload_time(row),
                "历史版或相对路径错误",
            )
        latest[doc] = row
        group.append(row)
        originals[version] = _read(root, row)
    _check(latest and all(row["active"] for row in latest.values()), "缺少发布版")
    for group in batches.values():
        _check(
            len(group) <= MAX_FILES
            and sum(len(originals[r["version_id"]]) for r in group) <= MAX_BATCH,
            "原始批次超出上传上限，无法保持批次身份",
        )
    return batches, originals


def _publish(server, client, expected):
    """一轮可含多个批次。不能只跑一次领取，也不能把失败重试当成已发布。"""
    count = 0
    while count < expected:
        jobs = run_once(server.settings, client)
        _check(jobs > 0, "原件已接收但 Worker 没有取得全部任务")
        count += jobs
    with server.connect() as conn:
        pending = conn.execute("""
            SELECT count(*) FROM index_builds
            WHERE published_at IS NULL OR status NOT IN ('ready','superseded')
        """).fetchone()[0]
    _check(count == expected and not pending, "Worker 未完整发布本轮全部版本")


def _send(server, batches, originals, data):
    embedding = load_embedding({})
    latest, pending = {}, set()
    worker_ms = 0.0
    start = perf_counter()
    with ExitStack() as stack:
        clients = {}
        for key, group in batches.items():
            # 必须在替换前发布历史版，避免“排队中被覆盖”成为虚假的历史版。
            if any(r["doc_id"] in pending for r in group):
                before = perf_counter()
                _publish(server, embedding, len(pending))
                worker_ms += (perf_counter() - before) * 1000
                pending.clear()
            first = group[0]
            user = first["uploaded_by"]
            server.set_time(first["uploaded_at"])
            if user not in clients:
                clients[user] = stack.enter_context(authenticated(server, user))
            client = clients[user]
            files = [
                Upload(r["relative_path"], originals[r["version_id"]], latest.get(r["doc_id"]))
                for r in group
            ]
            response = client.post(
                "uploads",
                json={
                    "space_id": first["space_id"],
                    "idempotency_key": uuid4().hex,
                    "processing_mode": "local",
                    "items": [f.descriptor() for f in files],
                },
            ).raise_for_status()
            _check(response.status_code == 202, "创建批次失败")
            batch = data.batches[key] = response.json()["batch_id"]
            for position, (row, file) in enumerate(zip(group, files, strict=True), 1):
                doc = row["doc_id"]
                item = send_file(client, batch, position, file)
                _check(
                    item["status"] == "received" and item["document_id"] and item["version_id"],
                    f"上传失败或被跳过：{row['version_id']}",
                )
                _check(
                    data.documents.setdefault(doc, item["document_id"]) == item["document_id"],
                    "替换后资料编号改变",
                )
                latest[doc] = data.versions[row["version_id"]] = item["version_id"]
                pending.add(doc)
    before = perf_counter()
    _publish(server, embedding, len(pending))
    worker_ms += (perf_counter() - before) * 1000
    data.diagnostics.update(
        worker_ms=round(worker_ms, 3),
        upload_ms=round((perf_counter() - start) * 1000 - worker_ms, 3),
    )


# 从持久化内容和发布视图独立计数，避免块、片段 JOIN 互相放大。
_OBSERVE = """
    SELECT d.id::text AS doc,d.owner_id,d.space_id,d.relative_path,d.title,
           d.latest_received_version_id::text AS latest,d.active_version_id::text AS current_version,
           d.active_build_id::text AS current_build,v.id::text AS version,v.storage_key,
           v.content_hash,v.size_bytes,v.uploaded_by,v.uploaded_at,v.status AS received,
           u.id::text AS batch,u.user_id,u.space_id AS batch_space,u.created_at,
           u.processing_mode AS mode,i.position,i.status AS item_status,i.relative_path AS path,
           i.conflict_policy,i.expected_version_id::text AS replaced,
           b.id::text AS build,b.processing_mode,b.status,b.metadata,b.published_at,
           b.previous_build_id::text AS previous,b.chunk_count,b.block_count,b.attempts,
           b.parser_profile,b.chunk_profile,b.keyword_profile,
           chunks.n AS chunks,chunks.tokens,chunks.vectors,blocks.n AS blocks,
           coalesce(visible.n,0) AS visible
    FROM documents d JOIN document_versions v ON v.document_id=d.id
    JOIN upload_items i ON (i.document_id,i.version_id)=(d.id,v.id)
    JOIN upload_batches u ON u.id=i.batch_id
    JOIN index_builds b ON (b.document_id,b.version_id)=(d.id,v.id)
    JOIN (SELECT build_id,count(*) n,sum(token_count) tokens,count(embedding) vectors
          FROM chunks GROUP BY build_id) chunks ON chunks.build_id=b.id
    JOIN (SELECT build_id,count(*) n FROM blocks GROUP BY build_id) blocks ON blocks.build_id=b.id
    LEFT JOIN (SELECT build_id,count(*) n FROM published_chunks GROUP BY build_id) visible
           ON visible.build_id=b.id
"""


def _verify(server, batches, originals, data):
    with server.connect() as conn, conn.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(_OBSERVE).fetchall()
        counts = cursor.execute("""
            SELECT (SELECT count(*) FROM documents) AS documents,
                   (SELECT count(*) FROM document_versions) AS versions,
                   (SELECT count(*) FROM upload_batches) AS batches,
                   (SELECT count(*) FROM upload_items) AS items,
                   (SELECT count(*) FROM index_builds) AS builds,
                   (SELECT count(*) FROM model_usage) AS model_calls
        """).fetchone()
    by_version = {r["version"]: r for r in rows}
    _check(
        counts["documents"] == len(data.documents) == len(set(data.documents.values()))
        and counts["batches"] == len(data.batches) == len(set(data.batches.values()))
        and counts["items"]
        == counts["versions"]
        == counts["builds"]
        == len(originals)
        == len(rows)
        == len(by_version)
        == len(set(data.versions.values()))
        and set(by_version) == set(data.versions.values())
        and counts["model_calls"] == 0,
        "导入计数、版本一一映射或模型调用核账失败",
    )
    prior = {}
    for batch, group in batches.items():
        for position, row in enumerate(group, 1):
            doc, version = row["doc_id"], row["version_id"]
            saved = by_version[data.versions[version]]
            active = saved["current_version"] == saved["version"]
            previous, previous_build = prior.get(doc, (None, None))
            _check(
                saved["doc"] == data.documents[doc]
                and saved["batch"] == data.batches[batch]
                and saved["position"] == position
                and saved["space_id"] == saved["batch_space"] == row["space_id"]
                and saved["owner_id"]
                == saved["user_id"]
                == saved["uploaded_by"]
                == row["uploaded_by"]
                and saved["uploaded_at"]
                == saved["created_at"]
                == datetime.fromisoformat(row["uploaded_at"])
                and saved["path"] == saved["relative_path"] == row["relative_path"]
                and saved["received"] == saved["item_status"] == "received"
                and saved["mode"] == saved["processing_mode"] == "local"
                and not saved["vectors"]
                and original_bytes(server.settings, saved) == originals[version],
                f"原件、时钟、权限或上传批次不符：{version}",
            )
            _check(
                saved["conflict_policy"] == ("replace" if previous else "skip")
                and saved["replaced"] == previous
                and saved["previous"] == previous_build
                and saved["published_at"] is not None
                and saved["latest"] == saved["current_version"]
                and active == row["active"] == (saved["current_build"] == saved["build"])
                and saved["status"] == ("ready" if active else "superseded")
                and saved["visible"] == (saved["chunks"] if active else 0)
                and saved["chunks"] == saved["chunk_count"] > 0
                and saved["blocks"] == saved["block_count"] > 0,
                f"发布历史、片段或可见版本不符：{version}",
            )
            prior[doc] = saved["version"], saved["build"]
            data.builds[version] = saved["build"]
            data.actual[version] = {
                **{
                    k: saved[k]
                    for k in (
                        "status",
                        "metadata",
                        "chunk_count",
                        "block_count",
                        "size_bytes",
                        "uploaded_by",
                        "space_id",
                        "relative_path",
                        "title",
                        "processing_mode",
                        "attempts",
                        "parser_profile",
                        "chunk_profile",
                        "keyword_profile",
                    )
                },
                "uploaded_at": saved["uploaded_at"].isoformat(),
                "active": active,
                "token_count": saved["tokens"],
            }
    active = [r for r in data.actual.values() if r["active"]]
    data.diagnostics.update(counts, active=len(active), historical=len(rows) - len(active))
    # token_count 是切块器对片段的估算，和模型账单分列。
    for key in ("chunk_count", "block_count", "size_bytes", "token_count"):
        data.diagnostics[key] = sum(r[key] for r in data.actual.values())
        data.diagnostics["active_" + key] = sum(r[key] for r in active)


def import_documents(
    server: TestServer,
    documents,
    *,
    root=Path("evaluation/office_v1"),
    now="2026-12-16T12:00:00+08:00",
) -> Imported:
    """调用者传入已核验的 documents.jsonl 行，拥有隔离服务生命周期，失败须丢弃该库。"""
    start = perf_counter()
    _empty_test_server(server)
    batches, originals = _prepare(Path(root), documents, now)
    data = Imported()
    data.diagnostics["prepare_ms"] = round((perf_counter() - start) * 1000, 3)
    try:
        _send(server, batches, originals, data)
        verify = perf_counter()
        _verify(server, batches, originals, data)
        data.diagnostics["verify_ms"] = round((perf_counter() - verify) * 1000, 3)
        data.diagnostics["total_ms"] = round((perf_counter() - start) * 1000, 3)
        return data
    finally:
        server.set_time(now)
