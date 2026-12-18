"""M7 批量恢复。真实 API、隔离 PostgreSQL 与本机模拟模型。"""

from uuid import uuid4

import httpx
import pytest

from backend.app import reading
from backend.tests.test_reading_cache import _batch, _task, _work
from tests.m1 import Upload, authenticated, fixture
from tests.m4_replay import SPACE, _events, scenario

pytestmark = pytest.mark.integration


def _tasks(client, **filters):
    return client.get("reading-tasks", params={"space_id": SPACE, **filters})


def _reject_once(s, monkeypatch, status=429):
    original = s.chat._transport
    attempts = []

    def respond(request):
        attempts.append(True)
        if len(attempts) != 1:
            return original.handle_request(request)
        if status == "timeout":
            raise httpx.ReadTimeout("simulated")
        return httpx.Response(status, json={"error": "simulated"})

    monkeypatch.setattr(s.chat, "_transport", httpx.MockTransport(respond))
    return attempts


def test_summary_retry_replays_only_failed_positions_once_and_keeps_success_trace(monkeypatch):
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"), fixture("B"))
        url = _task(s, batch)
        assert _work(s)
        first = s.client.get(url).json()
        attempts = _reject_once(s, monkeypatch)
        assert _work(s) and not _work(s)
        failed = s.client.get(url).json()
        assert failed["status"] == "partial"
        assert failed["retryable_count"] == 1
        a, b = failed["items"]
        assert a == first["items"][0] and not a["retryable"]
        assert b["status"] == "failed" and b["retryable"]
        assert failed["result"]["coverage"]["failed"] == 1
        assert failed["result"]["sources"] == first["result"]["sources"]
        retry = url + "/retry"
        body = {"revision": failed["revision"]}
        for positions in ([1], [1, 2], [99], [2, 2]):
            assert s.client.post(retry, json={**body, "positions": positions}).status_code == 409
        assert s.client.get(url).json() == failed
        queued = s.client.post(retry, json=body).raise_for_status().json()
        assert queued["revision"] > failed["revision"] > first["revision"]
        assert queued["items"][0] == a and queued["items"][1]["status"] == "pending"
        assert s.client.post(retry, json=body).status_code == 409
        assert _work(s) and not _work(s)
        after = s.client.get(url).json()
        assert after["status"] == "completed" and after["retryable_count"] == 0
        assert after["items"][0] == a
        assert after["items"][1]["added"] and after["items"][1]["trace_id"] != b["trace_id"]
        assert len(attempts) == 2
        with s.server.connect() as conn:
            assert conn.execute(
                "SELECT count(*),count(DISTINCT trace_id) FROM model_usage WHERE operation='reading.summary'"
            ).fetchone() == (3, 3)


def test_task_resume_cursor_and_list_never_publish_another_owners_or_revoked_originals():
    with scenario() as s, authenticated(s.server, "u2") as other:
        batch, _ = _batch(s, fixture("A"), fixture("B"))
        path = _task(s, batch)
        with s.client.stream("GET", path + "/events") as stream:
            event, payload = next(_events(stream.raise_for_status()))
            assert event == "progress" and payload["seq"] == payload["result"]["revision"]
        assert _work(s)
        midway = s.client.get(path).json()
        with authenticated(s.server) as reopened:
            page = _tasks(reopened, limit=1).raise_for_status().json()
            assert page["total"] == 1 and len(page["items"]) == 1
            row = page["items"][0]
            assert row["coverage"] == midway["result"]["coverage"]
            assert row["revision"] == midway["revision"] > payload["seq"]
            assert "独立重试" not in str(page) and "sources" not in row
            assert _tasks(reopened, offset=1).json()["items"] == []
            assert _tasks(other).status_code == 403
            assert other.get(path + "/events").status_code == 404
            with reopened.stream(
                "GET", path + "/events", headers={"Last-Event-ID": str(payload["seq"])}
            ) as stream:
                event, data = next(_events(stream.raise_for_status()))
                assert event == "progress" and data["result"] == midway
            assert _work(s)
            end = reopened.get(path).json()
            res = reopened.get(path + "/events", params={"after": midway["revision"]})
            [(event, data)] = list(_events(res.raise_for_status()))
            assert event == "done" and data["result"] == end
            assert data["seq"] == end["revision"] and f"id: {data['seq']}" in res.text
            assert reopened.get(path + "/events?after=9999999").status_code == 409
            assert len(s.replay.calls) == 2
            with s.server.connect() as conn:
                conn.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
            assert _tasks(reopened).status_code == 403
            assert reopened.get(path + "/events").status_code == 403
            assert (
                reopened.post(path + "/retry", json={"revision": end["revision"]}).status_code
                == 403
            )


def test_idle_stream_withdraws_changed_bytes_restores_then_stops_on_version_change(monkeypatch):
    with scenario() as s:
        batch, [first, _] = _batch(s, fixture("A"), fixture("B"))
        path = _task(s, batch)
        assert _work(s)
        with s.server.connect() as conn:
            key = conn.execute(
                "SELECT storage_key FROM document_versions WHERE id=%s", (first["version_id"],)
            ).fetchone()[0]
        original = s.server.settings.files / key.hex
        raw = original.read_bytes()
        checked = []
        verify = reading._verified

        def counted(*args):
            checked.append(True)
            return verify(*args)

        monkeypatch.setattr(reading, "_verified", counted)
        monkeypatch.setattr(reading, "_HEARTBEAT_SECONDS", 0.35, raising=False)
        monkeypatch.setattr(reading, "_POLL_SECONDS", 0.04, raising=False)
        url = path + "/events"
        assert s.client.get(url + "?after=999999").status_code == 409
        assert s.client.get(url, headers={"Last-Event-ID": "invalid"}).status_code == 409
        assert not checked
        with s.client.stream("GET", url, timeout=4) as response:
            frames = _events(response.raise_for_status())
            event, before = next(frames)
            assert event == "progress" and before["result"]["result"]["sources"]
            original.write_bytes(b"x" * len(raw))
            event, hidden = next(frames)
            assert event == "progress" and hidden["seq"] > before["seq"]
            assert "独立重试" not in str(hidden)
            current = hidden["result"]["result"]
            assert current["coverage"]["failed"] == 1
            assert current["coverage"]["pending"] == 1
            assert not current["claims"] and not current["sources"]
            assert len(checked) == 2  # 首帧及首次心跳，期间查询游标无需逐份读盘。
            summary = _tasks(s.client).raise_for_status().json()["items"][0]
            assert summary["coverage"] == current["coverage"] and "hidden_positions" not in summary
            original.write_bytes(raw)
            _, restored = next(frames)
            assert restored["seq"] > hidden["seq"]
            assert restored["result"]["result"]["sources"] == before["result"]["result"]["sources"]
            _batch(s, Upload(fixture("A").name, b"changed", first["version_id"]))
            event, terminal = next(frames)
            assert event == "done" and terminal["seq"] > restored["seq"]
            assert terminal["result"]["status"] == "scope_changed"
            assert not terminal["result"]["result"]["sources"] and "独立重试" not in str(terminal)
        assert len(s.replay.calls) == 1


def test_cancelled_task_does_not_accept_late_commit_or_reissue_a_completed_summary():
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"), fixture("B"))
        url = _task(s, batch)
        assert _work(s)
        task, row, _ = reading._claim(s.server.settings, s.chat)
        stopped = s.client.post(url + "/cancel").raise_for_status().json()
        assert stopped["status"] == "cancelled" and stopped["result"]["coverage"]["read"] == 1
        reading._commit(s.server.settings, task, row, None, uuid4())
        assert s.client.get(url).json() == stopped and not _work(s)
        assert (
            s.client.post(url + "/retry", json={"revision": stopped["revision"]}).status_code == 409
        )
        again = _task(s, batch, ready=True)
        assert _work(s) and _work(s) and not _work(s)
        assert s.client.get(again).json()["items"][0]["trace_id"] == stopped["items"][0]["trace_id"]
        assert len(s.replay.calls) == 2


def test_interrupted_paid_or_ambiguous_request_stays_blocked_even_for_new_task(monkeypatch):
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"))
        url = _task(s, batch)

        def interrupted(*args, **kwargs):
            raise RuntimeError("interrupted")

        with monkeypatch.context() as patch:
            patch.setattr(reading, "_commit", interrupted)
            with pytest.raises(RuntimeError, match="interrupted"):
                _work(s)
        with s.server.connect() as conn:
            conn.execute("UPDATE reading_tasks SET lease_until=now()-interval '1 second'")
        assert not _work(s)
        result = s.client.get(url).json()
        assert result["retryable_count"] == 0 and "用量" in result["items"][0]["message"]
        assert (
            s.client.post(url + "/retry", json={"revision": result["revision"]}).status_code == 409
        )
        dup = _task(s, batch, ready=True)
        assert _work(s) and not _work(s)
        assert s.client.get(dup).json()["retryable_count"] == 0 and len(s.replay.calls) == 1


def test_lost_original_requires_restore_before_manual_retry(monkeypatch):
    with scenario() as s:
        batch, [file] = _batch(s, fixture("A"))
        path = _task(s, batch)
        with s.server.connect() as conn:
            key = conn.execute(
                "SELECT storage_key FROM document_versions WHERE id=%s", (file["version_id"],)
            ).fetchone()[0]
        original = s.server.settings.files / key.hex
        data = original.read_bytes()
        original.write_bytes(b"x" * len(data))
        assert _work(s)
        failed = s.client.get(path).json()
        assert failed["retryable_count"] == 1 and not s.replay.calls
        body = {"revision": failed["revision"], "positions": [1]}
        assert s.client.post(path + "/retry", json=body).status_code == 409
        original.write_bytes(data)
        s.client.post(path + "/retry", json=body).raise_for_status()
        assert _work(s) and not _work(s)
        assert s.client.get(path).json()["items"][0]["added"] and len(s.replay.calls) == 1


def test_timeout_preserves_local_quotes_without_automatic_or_manual_duplicate(monkeypatch):
    with scenario() as s:
        batch, _ = _batch(s, fixture("A"))
        url = _task(s, batch)
        attempts = _reject_once(s, monkeypatch, "timeout")
        assert _work(s) and not _work(s)
        result = s.client.get(url).json()
        assert result["status"] == "partial" and result["result"]["sources"]
        assert result["retryable_count"] == 0
        assert (
            s.client.post(url + "/retry", json={"revision": result["revision"]}).status_code == 409
        )
        assert len(attempts) == 1
