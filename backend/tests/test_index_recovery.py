"""M2 增量回归。向量请求只进入进程内模拟传输。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import httpx
import pytest

from backend import worker
from backend.testing import live_server
from tests.m1 import Upload, authenticated, directory, fixture
from tests.m2 import send, simulate

pytestmark = pytest.mark.integration


def action(row):
    return {"expected_version_id": row["version_id"], "expected_build_id": row["active_build_id"]}


def test_failure_reuses_successful_vectors_and_blocks_cross_space_retry():
    p = simulate()
    p.fail_after = 1
    text = "# 标题\n样本\n## 小节\n校验"
    with (
        live_server(embedding=p.client) as s,
        authenticated(s) as c,
        authenticated(s, "u2") as other,
    ):
        send(c, [Upload("test.md", text.encode())], "cloud")
        worker.run_once(s.settings, p.client)
        row = directory(c)[0]
        assert row["index_status"] == "failed" and not row["active_build_id"]
        assert p.statuses == [200, 400]
        path = f"documents/{row['document_id']}/retry"
        assert other.post(path, json=action(row)).status_code == 404
        assert c.post(path, json=action(row)).status_code == 202
        assert c.post(path, json=action(row)).status_code == 409
        p.fail_after = None
        worker.run_once(s.settings, p.client)
        assert p.calls == [p.calls[0], p.calls[1], p.calls[1]] and p.calls[0] != p.calls[1]
        assert directory(c)[0]["chunk_count"] == 4
        with s.connect() as db:
            assert (
                db.execute(
                    "select count(*) from published_chunks where vector_dims(embedding)=1024"
                ).fetchone()[0]
                == 4
            )
            assert db.execute("select count(*) from model_usage").fetchone()[0] == 3


def test_transient_limits_stop_after_three_no_duplicate_writes():
    p = simulate()
    calls = []

    def respond(req):
        calls.append(1)
        return httpx.Response(429)

    limited = replace(p.client, _transport=httpx.MockTransport(respond))
    with live_server(embedding=limited) as s, authenticated(s) as c:
        send(c, [fixture("A")], "cloud")
        for i in range(3):
            assert worker.run_once(s.settings, limited) == 1
            with s.connect() as db:
                status, attempts, code, future = db.execute(
                    "select status,attempts,error_code,next_run_at>now() from index_builds"
                ).fetchone()
                assert future and status == ("queued" if i < 2 else "failed")
                assert attempts == i + 1 and code == "embedding_rate_limit"
                db.execute("update index_builds set next_run_at=now()")
        assert worker.run_once(s.settings, limited) == 0 and len(calls) == 3
        with s.connect() as db:
            assert db.execute("select count(*) from chunks").fetchone()[0] == 2
            assert db.execute("select count(*) from published_chunks").fetchone()[0] == 0


def test_cloud_not_inherited_by_local_and_version_conflict_is_safe():
    p = simulate()
    with live_server(embedding=p.client) as s, authenticated(s) as c:
        [orig] = send(c, [fixture("A")])
        [duplicate] = send(c, [fixture("A")], "cloud")
        assert duplicate["status"] == "skipped"
        worker.run_once(s.settings, p.client)
        assert not p.calls
        new = replace(fixture("A"), replace_version=orig["version_id"])
        send(c, [new], "cloud")
        worker.run_once(s.settings, p.client)
        row = directory(c)[0]
        assert row["processing_mode"] == "cloud" and not row["can_rollback"]
        assert len(p.calls) == 1
        assert (
            c.post(f"documents/{row['document_id']}/rollback", json=action(row)).status_code == 409
        )
        send(c, [replace(new, replace_version=row["version_id"])])
        worker.run_once(s.settings, p.client)
        assert directory(c)[0]["processing_mode"] == "local" and len(p.calls) == 1
        with s.connect() as db:
            assert (
                db.execute(
                    "select count(*) from published_chunks where embedding is not null"
                ).fetchone()[0]
                == 0
            )


@pytest.mark.parametrize("tamper", ["body", "dimensions", "profile"])
def test_invalid_previous_version_keeps_current(tamper):
    p = simulate()
    with live_server(embedding=p.client) as s, authenticated(s) as c:
        [first] = send(c, [fixture("A")], "cloud")
        worker.run_once(s.settings, p.client)
        old = directory(c)[0]["active_build_id"]
        send(c, [Upload("A.md", b"updated", first["version_id"])], "cloud")
        worker.run_once(s.settings, p.client)
        row = directory(c)[0]
        assert row["can_rollback"]
        with s.connect() as db:
            sql = {
                "body": "update chunks set body=repeat('x',length(body)) where build_id=%s",
                "dimensions": "update chunks set embedding='[1,2]'::vector where build_id=%s",
                "profile": "update index_builds set profile='changed' where id=%s",
            }[tamper]
            db.execute(sql, (old,))
        assert (
            c.post(f"documents/{row['document_id']}/rollback", json=action(row)).status_code == 409
        )
        assert directory(c)[0]["active_build_id"] == row["active_build_id"]


def test_competing_workers_and_simultaneous_rollback():
    p = simulate()
    with live_server(embedding=p.client) as s, authenticated(s) as c:
        [first] = send(c, [fixture("A")], "cloud")
        with ThreadPoolExecutor(2) as pool:
            assert sum(pool.map(lambda _: worker.run_once(s.settings, p.client), range(2))) == 1
        assert len(p.calls) == 1
        send(c, [Upload("A.md", b"updated", first["version_id"])], "cloud")
        worker.run_once(s.settings, p.client)
        row = directory(c)[0]
        url = f"documents/{row['document_id']}/rollback"
        with ThreadPoolExecutor(2) as pool:
            codes = list(pool.map(lambda _: c.post(url, json=action(row)).status_code, range(2)))
        assert sorted(codes) == [200, 409]
        assert directory(c)[0]["active_version_id"] == first["version_id"]


def test_cancel_before_embedding_does_not_block_other_documents(monkeypatch):
    p = simulate()
    with live_server(embedding=p.client) as s, authenticated(s) as c:
        [first, _] = send(c, [fixture("A"), fixture("B")], "cloud")
        orig = worker._embeddings

        def change(settings, client, group):
            send(c, [Upload("A.md", b"local", first["version_id"])], "local")
            return orig(settings, client, group)

        monkeypatch.setattr(worker, "_embeddings", change)
        worker.run_once(s.settings, p.client)
        rows = {r["title"]: r for r in directory(c)}
        assert rows["A.md"]["processing_mode"] == "local"
        assert rows["B.md"]["index_status"] == "ready"
        assert len(p.calls) == 1 and len(p.calls[0]) == 2
        worker.run_once(s.settings, p.client)
        assert len(p.calls) == 1


def test_600_token_structure_policy_and_stable_date_evidence():
    p = simulate()
    with live_server(embedding=p.client) as s, authenticated(s) as c:
        data = "2026-12-12 · 开发日志\n" + "复核" * 200
        send(c, [Upload("date.md", data.encode())])
        worker.run_once(s.settings, p.client)
        with s.connect() as db:
            count, profile, fields = db.execute(
                "select chunk_count,chunk_profile,metadata from index_builds"
            ).fetchone()
            assert profile == "structure-600-0-v1" and count == 1
            assert fields["business_date"] == {
                "value": "2026-12-12",
                "line": 1,
                "source": "dated_header",
            }
            assert fields["kind"]["value"] == "开发日志"


def test_replacement_during_network_does_not_wait_or_write_stale_vectors():
    from threading import Event

    p = simulate()
    start, release = Event(), Event()

    def hold(request):
        start.set()
        assert release.wait(8)
        return p.respond(request)

    controlled = replace(p.client, _transport=httpx.MockTransport(hold))
    with live_server(embedding=controlled) as s, authenticated(s) as c:
        [a, b] = send(c, [fixture("A"), fixture("B")], "cloud")
        with ThreadPoolExecutor(2) as pool:
            processing = pool.submit(worker.run_once, s.settings, controlled)
            assert start.wait(4)
            try:
                changing = pool.submit(send, c, [Upload("A.md", b"new", a["version_id"])])
                assert changing.result(timeout=2)[0]["status"] == "received"
            finally:
                release.set()
            processing.result(timeout=5)
        assert len(p.calls) == 2 and len(p.calls[1]) == 1
        with s.connect() as db:
            assert (
                db.execute(
                    "select count(*) from chunks c join index_builds b on c.build_id=b.id where b.version_id=%s and c.embedding is not null",
                    (a["version_id"],),
                ).fetchone()[0]
                == 0
            )
            assert db.execute(
                "select distinct document_id::text from published_chunks"
            ).fetchall() == [(b["document_id"],)]


def test_retry_does_not_export_corrupted_staging():
    p = simulate()
    p.fail_after = 0
    with live_server(embedding=p.client) as s, authenticated(s) as c:
        send(c, [fixture("A")], "cloud")
        worker.run_once(s.settings, p.client)
        row = directory(c)[0]
        with s.connect() as db:
            db.execute("update chunks set body=repeat('x',length(body))")
        p.fail_after = None
        assert c.post(f"documents/{row['document_id']}/retry", json=action(row)).status_code == 202
        worker.run_once(s.settings, p.client)
        assert len(p.calls) == 1 and directory(c)[0]["index_status"] == "failed"
