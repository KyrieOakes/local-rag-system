"""通过真实 HTTP 采集原件验收结果。只有测试代码接触逻辑编号和时钟。"""

import hashlib
import json
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from pathlib import Path
from uuid import uuid4

import httpx
from psycopg.rows import dict_row

BASELINE = Path(__file__).parent / "baseline"
MANIFEST = json.loads((BASELINE / "manifest.json").read_text(encoding="utf-8"))
DOCS = MANIFEST["documents"]
DATASETS = {
    row["id"]: row.get("dataset", MANIFEST["default_dataset"])
    for row in MANIFEST["cases"]
    if row["phase"] == 1
}


@dataclass(frozen=True)
class Upload:
    name: str
    content: bytes
    replace_version: str | None = None

    def descriptor(self):
        item = {"relative_path": self.name, "size_bytes": len(self.content)}
        if self.replace_version:
            item.update(conflict_policy="replace", expected_version_id=self.replace_version)
        return item


def fixture(key):
    path = BASELINE / DOCS[key]["path"]
    return Upload(path.name, path.read_bytes())


@contextmanager
def authenticated(server, user_id="u1"):
    with httpx.Client(base_url=server.base_url, timeout=20, trust_env=False) as client:
        auth = client.post("auth/demo", json={"user_id": user_id}).raise_for_status().json()
        assert auth["user_id"] == user_id
        assert auth["space_id"] in MANIFEST["access"][user_id]
        client.headers["Authorization"] = f"Bearer {auth['access_token']}"
        yield client


def begin(client, files, space_id="team_a", *, mode="local"):
    """M1～M5 回放显式指定旧批次标记。mode=None 验证当前 API 默认值。"""
    response = client.post(
        "uploads",
        json={
            "space_id": space_id,
            "idempotency_key": uuid4().hex,
            **({"processing_mode": mode} if mode is not None else {}),
            "items": [file.descriptor() for file in files],
        },
    ).raise_for_status()
    assert response.status_code == 202
    batch = response.json()
    assert [item["position"] for item in batch["items"]] == list(range(1, len(files) + 1))
    assert [item["relative_path"] for item in batch["items"]] == [f.name for f in files]
    return batch["batch_id"]


def send_file(client, batch_id, position, file):
    response = client.put(
        f"uploads/{batch_id}/items/{position}",
        files={"file": (Path(file.name).name, file.content)},
    ).raise_for_status()
    item = response.json()
    assert response.status_code == 200
    assert item["position"] == position and item["relative_path"] == file.name
    return item


def get_batch(client, batch_id):
    batch = client.get(f"uploads/{batch_id}").raise_for_status().json()
    assert batch["batch_id"] == batch_id
    return batch


def directory(client, space_id="team_a"):
    params = {"space_id": space_id, "limit": 100, "offset": 0}
    data = client.get("documents", params=params).raise_for_status().json()
    assert data["total"] == len(data["items"]), "测试集超出一页或总数不一致"
    return data["items"]


def content(client, item):
    response = client.get(
        f"documents/{item['document_id']}/content", params={"version_id": item["version_id"]}
    )
    if response.is_success:
        assert response.headers["X-Document-Version"] == item["version_id"]
    return response


def snapshot(server):
    """快照只包含虚构测试资料的标识，不导出令牌、正文或文件路径。"""
    with server.connect() as conn, conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""
            SELECT id::text AS document_id, space_id, latest_received_version_id::text,
                   active_version_id::text, active_build_id::text
              FROM documents ORDER BY id
        """)
        docs = cursor.fetchall()
        cursor.execute("""
            SELECT id::text AS version_id, document_id::text, content_hash, size_bytes,
                   uploaded_by, uploaded_at::text, status
              FROM document_versions ORDER BY id
        """)
        versions = cursor.fetchall()
    return {"documents": docs, "versions": versions}


def verify_metadata(row, key):
    meta = DOCS[key]
    assert row["status"] == "received"
    assert row["uploaded_by"] == meta["uploaded_by"]
    assert datetime.fromisoformat(row["uploaded_at"]) == datetime.fromisoformat(meta["uploaded_at"])
    assert row["size_bytes"] == len(fixture(key).content)


def foreign_access(client, owner, item, audit):
    space = DOCS["X"]["space_id"]
    # 先用所有者确认 X 确实存在，避免把所有请求均返回 404 的实现当作通过。
    [entry] = directory(owner, space)
    assert (entry["document_id"], entry["version_id"]) == (item["document_id"], item["version_id"])
    denied = client.get("documents", params={"space_id": space})
    original = content(client, item)
    audit["foreign_http"] = {"list": denied.status_code, "content": original.status_code}
    for response in (denied, original):
        assert response.status_code in {200, 403, 404}, "服务错误不能视为成功隔离"
        if not response.is_success:
            error = response.json()
            assert error["code"] in {"forbidden", "not_found"}
            # 除正文外，目录名、版本和标题同样不能通过错误消息或响应头泄漏。
            message = json.dumps(error, ensure_ascii=False) + str(response.headers)
            for marker in (
                entry["title"],
                entry["relative_path"],
                item["document_id"],
                item["version_id"],
                DOCS["X"]["title"],
                "X77",
            ):
                assert marker not in message
    leaked = denied.is_success and bool(denied.json()["items"] or denied.json()["total"])
    return leaked, original.is_success


def observe(server, case_id):
    dataset = DATASETS[case_id]
    identity, space = MANIFEST["identity"], MANIFEST["space_id"]
    users = {identity} | {DOCS[k]["uploaded_by"] for k in dataset}
    audit = {"batches": [], "mapping": {}}
    ids, versions = {}, {}

    with ExitStack() as stack:
        clients = {uid: stack.enter_context(authenticated(server, uid)) for uid in sorted(users)}
        client = clients[identity]
        assert not snapshot(server)["documents"], "用例必须从空目录开始"

        def upload(keys, empty=False, repeat=False):
            files = [fixture(key) for key in keys]
            if empty:
                files.append(Upload("empty.txt", b""))
            first = DOCS[keys[0]]
            owner = clients[first["uploaded_by"]]
            server.set_time(MANIFEST["now"] if repeat else first["uploaded_at"])
            batch_id = begin(owner, files, first["space_id"])
            assert all(batch_id != batch["batch_id"] for batch in audit["batches"])
            sent = []
            for pos, file in enumerate(files, 1):
                if not repeat and pos <= len(keys):
                    server.set_time(DOCS[keys[pos - 1]]["uploaded_at"])
                item = send_file(owner, batch_id, pos, file)
                sent.append(item)
                if pos > len(keys):
                    assert item["error_code"] == "empty_file"
                    assert item["version_id"] is None and item["document_id"] is None
                    continue
                key = keys[pos - 1]
                document_id, version_id = item["document_id"], item["version_id"]
                assert document_id and version_id
                if repeat:
                    assert item["status"] == "reused"
                    assert (
                        ids[document_id] == key and versions[version_id] == DOCS[key]["version_id"]
                    )
                else:
                    assert item["status"] == "received"
                    assert document_id not in ids and version_id not in versions
                    ids[document_id], versions[version_id] = key, DOCS[key]["version_id"]
                    audit["mapping"][key] = {"document_id": document_id, "version_id": version_id}
                original = content(owner, item).raise_for_status()
                assert original.content == file.content, "原件与实际上传字节不一致"
            batch = get_batch(owner, batch_id)
            assert batch["items"] == sent, "批次快照和逐项响应不一致"
            audit["batches"].append(batch)
            return sent

        def group(key):
            doc = DOCS[key]
            return doc["uploaded_at"], doc["uploaded_by"], doc["space_id"]

        for _, keys in groupby(sorted(dataset, key=group), key=group):
            upload(list(keys))
        if case_id == "BASE-02":
            assert not dataset
            mixed = upload(["A", "B"], empty=True)
        if case_id == "BASE-03":
            upload(["A"], repeat=True)

        server.set_time(MANIFEST["now"])
        db = snapshot(server)
        audit["database"] = db
        assert len(db["documents"]) == len(ids)
        assert len(db["versions"]) == len(versions)
        assert {(v["document_id"], v["version_id"]) for v in db["versions"]} == {
            (v["document_id"], v["version_id"]) for v in audit["mapping"].values()
        }
        for doc in db["documents"]:
            meta = DOCS[ids[doc["document_id"]]]
            assert doc["space_id"] == meta["space_id"]
            assert versions[doc["latest_received_version_id"]] == meta["version_id"]
            assert doc["active_version_id"] is None and doc["active_build_id"] is None
        for version in db["versions"]:
            key = ids[version["document_id"]]
            verify_metadata(version, key)
            assert version["content_hash"] == hashlib.sha256(fixture(key).content).hexdigest()

        listing = directory(client, space)
        audit["directory"] = listing
        visible = [ids[entry["document_id"]] for entry in listing]
        for key, entry in zip(visible, listing):
            verify_metadata(entry, key)
            assert entry["space_id"] == DOCS[key]["space_id"]
            assert entry["relative_path"] == fixture(key).name
            assert entry["version_id"] == audit["mapping"][key]["version_id"]
            assert entry["active_version_id"] is None

        if case_id == "BASE-01":
            foreign = any(DOCS[key]["space_id"] != space for key in visible)
            observed = {"visible_ids": visible, "foreign_visible": foreign}
        elif case_id == "BASE-02":
            accepted = [ids[i["document_id"]] for i in mixed if i["status"] == "received"]
            failed = [i["relative_path"] for i in mixed if i["status"] == "failed"]
            assert sorted(accepted) == sorted(visible)
            observed = {"accepted_ids": accepted, "failed_files": failed}
        elif case_id == "BASE-03":
            # 第 4 章规定 M1 测接收版本。发布指针保留在数据库快照中。
            observed = {
                "document_count": len(listing),
                "active_version": versions[listing[0]["version_id"]],
            }
        elif case_id == "BASE-04":
            owner = clients[DOCS["X"]["uploaded_by"]]
            listed, fetched = foreign_access(client, owner, audit["mapping"]["X"], audit)
            observed = {"foreign_visible": listed or "X" in visible, "download_allowed": fetched}
        else:
            raise ValueError(f"尚无适配器的用例 {case_id}")
        return observed, audit
