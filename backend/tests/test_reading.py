"""后台清单在接收前锁定；执行前后和恢复时都受同一身份、空间及版本限制。"""

from uuid import uuid4

import pytest

from backend.app.reading import work_once
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, begin, fixture, send_file
from tests.m2 import send
from tests.m3 import simulated_embedding

pytestmark = pytest.mark.integration


def task_for(client, batch, **extra):
    return (
        client.post(
            "reading-tasks",
            json={"space_id": "team_a", "batch_id": batch, "allow_cloud": False, **extra},
        )
        .raise_for_status()
        .json()
    )


def test_read_as_ready_cancel_and_recover_without_rereading():
    with (
        live_server() as server,
        authenticated(server) as http,
        authenticated(server, "u2") as other,
    ):
        batch = begin(http, [fixture("A"), fixture("B")])
        task = task_for(http, batch)
        path = "reading-tasks/" + task["task_id"]
        assert task["result"]["coverage"]["pending"] == 2
        assert task_for(http, batch) == task
        assert not work_once(server.settings)
        assert other.get(path).status_code == 404
        send_file(http, batch, 1, fixture("A"))
        run_once(server.settings, simulated_embedding())
        assert work_once(server.settings)
        assert not work_once(server.settings)
        out = http.get(path).raise_for_status().json()
        assert out["result"]["coverage"]["read"] == 1
        assert "独立重试" in str(out["result"]["claims"])
        subset = task_for(http, batch, ready_only=True)
        assert subset["result"]["coverage"]["skipped"] == 1
        cancelled = http.post(path + "/cancel").raise_for_status().json()
        assert cancelled["status"] == "cancelled"
        assert cancelled == http.post(path + "/cancel").raise_for_status().json()
        send_file(http, batch, 2, fixture("B"))
        run_once(server.settings, simulated_embedding())
        for _ in range(3):
            if not work_once(server.settings):
                break
        assert http.get(path).json() == cancelled
        assert "项目筛选" not in str(http.get("reading-tasks/" + subset["task_id"]).json())
        with server.connect() as conn:
            conn.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
        assert http.get(path).status_code == 403
        assert http.post(path + "/cancel").status_code == 403


def test_stale_cache_disappears_and_bad_task_rejected():
    with live_server() as server, authenticated(server) as http:
        assert (
            http.post(
                "reading-tasks", json={"space_id": "team_a", "batch_id": str(uuid4())}
            ).status_code
            == 404
        )
        batch = begin(http, [fixture("B")])
        old = send_file(http, batch, 1, fixture("B"))
        run_once(server.settings, simulated_embedding())
        task = task_for(http, batch)
        path = "reading-tasks/" + task["task_id"]
        assert work_once(server.settings)
        assert http.get(path).json()["status"] == "completed"
        send(http, [Upload(fixture("B").name, b"new text", old["version_id"])])
        run_once(server.settings, simulated_embedding())
        after = http.get(path).raise_for_status().json()
        assert after["status"] == "scope_changed" and not after["result"]["sources"]
        assert "性能测试" not in str(after)


def test_cached_references_are_hidden_if_original_disappears():
    with live_server() as server, authenticated(server) as http:
        batch = begin(http, [fixture("B")])
        send_file(http, batch, 1, fixture("B"))
        run_once(server.settings, simulated_embedding())
        task = task_for(http, batch)
        path = "reading-tasks/" + task["task_id"]
        assert work_once(server.settings)
        assert http.get(path).json()["status"] == "completed"
        with server.connect() as db:
            storage = db.execute("SELECT storage_key FROM document_versions").fetchone()[0]
        (server.settings.files / storage.hex).unlink()
        after = http.get(path).raise_for_status().json()
        assert after["status"] == "partial" and after["result"]["coverage"]["failed"] == 1
        assert not after["result"]["sources"] and not after["result"]["claims"]
