"""M1 增量测试。仅在随机测试 schema 和临时目录上运行。"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend.app.database import connect
from backend.testing import isolated_settings

pytestmark = pytest.mark.integration


@pytest.fixture
def api():
    from backend.app.main import create_app

    with (
        isolated_settings() as settings,
        TestClient(create_app(settings), base_url="http://127.0.0.1/api/v1/") as client,
    ):
        login = client.post("auth/demo", json={"user_id": "u1"}).json()
        client.headers["Authorization"] = "Bearer " + login["access_token"]
        yield client, settings


def manifest(*paths, size=3, **fields):
    return {
        "space_id": "team_a",
        "idempotency_key": uuid4().hex,
        "items": [dict(relative_path=p, size_bytes=size, **fields) for p in paths],
    }


def post(client, body):
    result = client.post("uploads", json=body)
    assert result.status_code == 202
    return result.json()


def put(client, batch, position=1, body=b"new"):
    response = client.put(
        f"uploads/{batch['batch_id']}/items/{position}",
        files={"file": ("original.txt", body)},
    )
    assert response.status_code == 200
    return response.json()


def test_paths_validation_and_partial_retries(api):
    client, settings = api
    batch = post(
        client,
        manifest(
            "a/文件.txt",
            "b/文件.txt",
            "../a.txt",
            "a/文件.txt",
            "/absolute.md",
            "a.exe",
            "a\\..\\b.txt",
            "x.md",
        ),
    )
    assert [item["status"] for item in batch["items"]] == [
        "pending",
        "pending",
        "failed",
        "skipped",
        "failed",
        "failed",
        "failed",
        "pending",
    ]
    first, second = put(client, batch, 1), put(client, batch, 2)
    assert first["document_id"] != second["document_id"]
    assert put(client, batch, 8, b"bad-size")["error_code"] == "size_mismatch"
    assert put(client, batch, 8)["status"] == "received"
    assert put(client, batch, 3)["status"] == "failed"
    assert all(p.name != "a" for p in settings.files.iterdir())
    result = client.get("documents", params={"space_id": "team_a", "q": "文件", "limit": 1})
    assert result.json()["total"] == 2 and len(result.json()["items"]) == 1


def test_idempotency_copy_and_content_version_binding(api):
    client, _ = api
    body = manifest("one.md")
    batch = post(client, body)
    first = put(client, batch, body=b"old")
    assert put(client, batch) == first
    assert post(client, body)["items"] == [first]
    body["items"][0]["relative_path"] = "other.md"
    assert client.post("uploads", json=body).status_code == 409
    assert put(client, post(client, manifest("one.md")))["status"] == "skipped"
    copy = put(client, post(client, manifest("one.md", conflict_policy="copy")))
    assert copy["document_id"] != first["document_id"] and copy["status"] == "received"
    assert copy["relative_path"] != first["relative_path"]
    url = f"documents/{first['document_id']}/content"
    assert client.get(url, params={"version_id": copy["version_id"]}).status_code == 404
    original = client.get(url, params={"version_id": first["version_id"]})
    assert (
        original.content == b"old" and original.headers["X-Document-Version"] == first["version_id"]
    )


def test_membership_rechecked_for_batch_content_and_listing(api):
    client, settings = api
    batch = post(client, manifest("a.txt", "b.txt"))
    item = put(client, batch)
    path = f"documents/{item['document_id']}/content"
    with connect(settings) as conn:
        conn.execute("UPDATE memberships SET enabled = false WHERE user_id='u1'")
    for res in [
        client.get("documents?space_id=team_a"),
        client.get(path, params={"version_id": item["version_id"]}),
        client.get("uploads/" + batch["batch_id"]),
        client.put(f"uploads/{batch['batch_id']}/items/2", files={"file": ("b.txt", b"new")}),
        client.post("uploads", json=manifest("c.md")),
    ]:
        assert res.status_code in (403, 404)
        assert set(res.json()) == {"request_id", "code", "message", "retryable"}
        assert item["version_id"] not in res.text
    client.headers.clear()
    assert client.get("documents?space_id=team_a", headers={"X-User": "u1"}).status_code == 401


def test_readiness_requires_m4_tables(api):
    client, settings = api
    with connect(settings) as conn:
        conn.execute("ALTER TABLE checkpoints RENAME TO unavailable_checkpoints")
    result = client.get("health/ready")
    assert result.status_code == 503
    assert result.json()["database"] is False


def test_server_limits_and_corrupt_original(api):
    client, settings = api
    assert client.get("health/ready").json()["status"] == "ok"
    assert client.post("uploads", json=manifest(*["f.txt"] * 101)).status_code == 422
    assert client.post("uploads", json=manifest(*["f.txt"] * 21, size=10485760)).status_code == 413
    batch = post(client, manifest("f.md"))
    item = put(client, batch)
    file = next(p for p in settings.files.rglob("*") if p.is_file())
    file.write_bytes(b"xxxx")
    response = client.get(
        f"documents/{item['document_id']}/content", params={"version_id": item["version_id"]}
    )
    assert response.status_code == 503
    assert b"xxxx" not in response.content


@pytest.mark.parametrize("order", [(1, 2), (2, 1)])
def test_copy_respects_other_paths_in_same_manifest(api, order):
    client, _ = api
    put(client, post(client, manifest("A.md")))
    body = manifest("A.md", "A (2).md")
    body["items"][0]["conflict_policy"] = "copy"
    batch = post(client, body)
    results = {i: put(client, batch, i, b"one" if i == 1 else b"two") for i in order}
    assert results[1]["relative_path"] == "A (3).md"
    assert results[2]["relative_path"] == "A (2).md"
    assert all(row["status"] == "received" for row in results.values())


def test_copy_respects_filename_byte_limit(api):
    client, _ = api
    name = "项" * 84 + ".md"
    put(client, post(client, manifest(name)))
    copy = put(client, post(client, manifest(name, conflict_policy="copy")))
    assert copy["status"] == "received"
    assert copy["relative_path"].endswith(" (2).md")
    assert len(copy["relative_path"].encode()) <= 255


def test_failed_batch_update_leaves_no_orphans(api):
    client, settings = api
    batch = post(client, manifest("uncommitted.txt"))
    with connect(settings) as conn:
        conn.execute(
            "ALTER TABLE upload_items ADD CONSTRAINT simulated_failure CHECK(status <> 'received')"
        )
    response = client.put(f"uploads/{batch['batch_id']}/items/1", files={"file": ("a.txt", b"new")})
    assert response.status_code == 503
    assert client.get("documents?space_id=team_a").json()["total"] == 0
    assert not list(settings.files.iterdir())


def test_isolated_schemas_do_not_block_each_other():
    from backend.app.originals import _current

    with (
        isolated_settings() as first,
        isolated_settings() as second,
        connect(first) as a,
        connect(second) as b,
    ):
        b.execute("SET LOCAL lock_timeout='100ms'")
        assert _current(a, "team_a", "A.md") is None
        assert _current(b, "team_a", "A.md") is None


def test_commit_acknowledgement_lost_retains_confirmed_original(api, monkeypatch):
    from backend.app import uploads

    client, settings = api
    batch = post(client, manifest("ack.txt"))

    @contextmanager
    def lost_ack(*args, **kwargs):
        with connect(*args, **kwargs) as conn:
            yield conn
        raise psycopg.OperationalError("模拟提交后连接中断")

    with monkeypatch.context() as patch:
        patch.setattr(uploads, "connect", lost_ack)
        res = client.put(f"uploads/{batch['batch_id']}/items/1", files={"file": ("a.txt", b"new")})
        assert res.status_code == 503
    replay = put(client, batch)
    assert replay["status"] == "received"
    assert [p.read_bytes() for p in settings.files.iterdir()] == [b"new"]


def test_failed_disk_write_does_not_replace_existing_document(api, monkeypatch):
    from backend.app import originals

    client, settings = api
    original = put(client, post(client, manifest("a.txt")), body=b"old")
    batch = post(
        client,
        manifest("a.txt", conflict_policy="replace", expected_version_id=original["version_id"]),
    )

    def fail(_fd):
        raise OSError("模拟落盘失败")

    with monkeypatch.context() as patch:
        patch.setattr(originals.os, "fsync", fail)
        failed = put(client, batch)
        assert failed["error_code"] == "storage_failure" and failed["retryable"]
    assert [p.read_bytes() for p in settings.files.iterdir()] == [b"old"]
    assert (
        client.get("documents?space_id=team_a").json()["items"][0]["version_id"]
        == original["version_id"]
    )
    new = put(client, batch)
    assert new["status"] == "received" and new["version_id"] != original["version_id"]


def test_concurrent_first_upload_and_idempotent_manifest(api):
    client, settings = api
    body = manifest("a.txt")
    with ThreadPoolExecutor(max_workers=2) as executor:
        a, replay = list(executor.map(lambda _: post(client, body), range(2)))
        assert a == replay
        b = post(client, manifest("a.txt"))
        results = list(executor.map(lambda batch: put(client, batch), [a, b]))
    assert {item["status"] for item in results} == {"received", "reused"}
    assert len({item["version_id"] for item in results}) == 1
    assert [p.read_bytes() for p in settings.files.iterdir()] == [b"new"]
