"""后台阅读的授权、复用、原件恢复与重复派发回归。外发通过 MockTransport 捕获。"""

from uuid import uuid4

import pytest

from backend.app import reading
from backend.worker import run_once
from tests.m1 import Upload, authenticated, fixture, send_file
from tests.m4_replay import SPACE, scenario

pytestmark = pytest.mark.integration


def _batch(s, *files, client=None, mode="cloud"):
    client = client or s.client
    manifest = {
        "space_id": SPACE,
        "idempotency_key": uuid4().hex,
        "processing_mode": mode,
        "items": [f.descriptor() for f in files],
    }
    batch = client.post("uploads", json=manifest).raise_for_status().json()["batch_id"]
    received = [send_file(client, batch, i, f) for i, f in enumerate(files, 1)]
    assert all(r["status"] in {"received", "reused"} for r in received)
    run_once(s.server.settings, s.embedding)
    return batch, received


def _task(s, batch, *, client=None, model="1", ready=False, cloud=True):
    body = {
        "space_id": SPACE,
        "batch_id": batch,
        "model_id": model,
        "ready_only": ready,
        "allow_cloud": cloud,
    }
    response = (client or s.client).post("reading-tasks", json=body).raise_for_status()
    return "reading-tasks/" + response.json()["task_id"]


def _work(s):
    return reading.work_once(s.server.settings, chat=s.chat, embedding=s.embedding)


def _finish(s, url, client=None):
    for _ in range(8):
        if not _work(s):
            break
    else:
        pytest.fail("已完成的任务不应被重复领取")
    result = (client or s.client).get(url).raise_for_status().json()
    assert result["status"] == "completed"
    return result


def test_changed_bytes_hide_only_affected_item_and_recover_without_resending():
    with scenario() as s:
        batch, (_, b) = _batch(s, fixture("A"), fixture("B"))
        path = _task(s, batch)
        before = _finish(s, path)
        assert len(s.replay.calls) == 2
        with s.server.connect() as conn:
            key = conn.execute(
                "SELECT storage_key FROM document_versions WHERE id=%s", (b["version_id"],)
            ).fetchone()[0]
        original = s.server.settings.files / key.hex
        raw = original.read_bytes()
        original.write_bytes(b"x" * len(raw))
        during = s.client.get(path).raise_for_status().json()
        assert during["status"] == "partial" and during["result"]["status"] == "partial"
        assert [item["status"] for item in during["items"]] == ["read", "failed"]
        coverage = during["result"]["coverage"]
        assert (coverage["read"], coverage["failed"], coverage["supported"]) == (1, 1, 1)
        assert "独立重试" in str(during) and "性能测试" not in str(during)
        assert (
            s.client.post(
                "reading-tasks", json={"space_id": SPACE, "batch_id": batch, "allow_cloud": True}
            ).json()
            == during
        )
        assert "性能测试" not in s.client.get(path + "/events").raise_for_status().text
        original.write_bytes(raw)
        assert s.client.get(path).json() == before
        assert not _work(s) and len(s.replay.calls) == 2


def test_cache_is_per_version_and_profile_and_keeps_provider_trace(monkeypatch):
    with scenario() as s:
        batch, [first] = _batch(s, fixture("A"))
        base = _finish(s, _task(s, batch))
        trace = base["items"][0]["trace_id"]
        other, [second] = _batch(s, fixture("A"))
        assert second["status"] == "reused" and first["version_id"] == second["version_id"]
        for path in (_task(s, batch, ready=True), _task(s, other)):
            after = _finish(s, path)
            assert after["items"][0]["trace_id"] == trace
            assert "复用" in after["items"][0]["message"]
            assert after["result"]["sources"] == base["result"]["sources"]
            assert after["result"]["scope"]["batch_id"] == after["batch_id"]
        assert len(s.replay.calls) == 1
        local = _finish(s, _task(s, batch, cloud=False))
        assert local["items"][0]["trace_id"] != trace and len(s.replay.calls) == 1
        changed = _finish(s, _task(s, batch, model="3"))
        assert changed["items"][0]["trace_id"] != trace and len(s.replay.calls) == 2
        profile = s.chat.profile
        monkeypatch.setattr(s.chat, "profile", lambda model, op: profile(model, op) + "-updated")
        fresh = _finish(s, _task(s, batch))
        assert fresh["items"][0]["trace_id"] != trace and len(s.replay.calls) == 3
        replacement = Upload(fixture("A").name, "变更后的正文。".encode(), first["version_id"])
        new_batch, _ = _batch(s, replacement)
        new = _finish(s, _task(s, new_batch))
        assert "变更后的正文" in str(new) and "独立重试" not in str(new)
        assert len(s.replay.calls) == 4


def test_never_reuse_other_members_outcome_even_when_document_is_shared():
    with scenario() as s, authenticated(s.server, "u2") as other:
        batch, [item] = _batch(s, fixture("B"))
        url = _task(s, batch)
        owner = _finish(s, url)
        with s.server.connect() as conn:
            conn.execute(
                "INSERT INTO memberships(user_id,space_id,role) VALUES('u2','team_a','owner')"
            )
        assert other.get(url).status_code == 404
        shared, [other_item] = _batch(s, fixture("B"), client=other)
        assert other_item["status"] == "reused" and item["version_id"] == other_item["version_id"]
        copy = _finish(s, _task(s, shared, client=other), client=other)
        assert owner["items"][0]["trace_id"] != copy["items"][0]["trace_id"]
        assert len(s.replay.calls) == 2


def test_concurrent_claim_skips_same_build_then_reclaims_expired_lease():
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"))
        first = _task(s, batch)
        job = reading._claim(s.server.settings, s.chat)
        assert job and first.endswith(str(job[0]["id"]))
        duplicate = _task(s, batch, ready=True)
        # 第一任务尚在处理，不应再派发相同生成，也不能阻塞其他可读资料。
        independent, _ = _batch(s, fixture("B"), mode="local")
        third = _task(s, independent, cloud=False)
        assert _work(s)
        assert s.client.get(third).json()["status"] == "completed"
        assert not _work(s) and not s.replay.calls
        with s.server.connect() as conn:
            conn.execute(
                "UPDATE reading_tasks SET lease_until=now()-interval '1 second' WHERE id=%s",
                (job[0]["id"],),
            )
        a, b = _finish(s, first), _finish(s, duplicate)
        assert a["items"][0]["trace_id"] == b["items"][0]["trace_id"]
        assert len(s.replay.calls) == 1


def test_expired_lease_with_registered_generation_never_resends(monkeypatch):
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"))
        path = _task(s, batch)

        def crash(*args, **kwargs):
            raise RuntimeError("simulate worker interruption")

        with monkeypatch.context() as patch:
            patch.setattr(reading, "_commit", crash)
            with pytest.raises(RuntimeError, match="interruption"):
                _work(s)
        assert len(s.replay.calls) == 1
        with s.server.connect() as conn:
            trace = conn.execute(
                "SELECT trace_id FROM model_usage WHERE operation='reading.summary'"
            ).fetchone()[0]
            conn.execute("UPDATE reading_tasks SET lease_until=now()-interval '1 second'")
        assert not _work(s) and not _work(s)
        after = s.client.get(path).raise_for_status().json()
        assert after["status"] == "partial" and after["result"]["coverage"]["failed"] == 1
        assert after["items"][0]["trace_id"] == str(trace)
        assert "用量" in after["items"][0]["message"] and len(s.replay.calls) == 1


def test_cached_locator_must_still_identify_the_original_line():
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"), mode="local")
        path = _task(s, batch, cloud=False)
        _finish(s, path)
        with s.server.connect() as conn:
            conn.execute("""
                UPDATE reading_items SET outcome=jsonb_set(
                  outcome,'{sources,0,locator,start_line}','999'::jsonb)
            """)
        result = s.client.get(path).json()["result"]
        assert result["status"] == "partial" and not result["claims"] and not result["sources"]
        fresh = _finish(s, _task(s, batch, ready=True, cloud=False))
        assert fresh["result"]["sources"][0]["locator"]["start_line"] == 3


def test_interrupted_charge_also_blocks_already_queued_duplicate(monkeypatch):
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"))
        urls = [_task(s, batch), _task(s, batch, ready=True)]

        def interrupted(*args, **kwargs):
            raise RuntimeError("interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(reading, "_commit", interrupted)
            with pytest.raises(RuntimeError, match="interrupted"):
                _work(s)
        with s.server.connect() as conn:
            conn.execute(
                "UPDATE reading_tasks SET lease_until=now()-interval '1 second' WHERE lease IS NOT NULL"
            )
        for _ in range(4):
            _work(s)
        results = [s.client.get(url).json() for url in urls]
        assert len(s.replay.calls) == 1
        assert all(result["status"] == "partial" for result in results)
        assert len({result["items"][0]["trace_id"] for result in results}) == 1
        assert all("用量" in result["items"][0]["message"] for result in results)
