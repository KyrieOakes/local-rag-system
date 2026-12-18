import pytest

from backend.testing import live_server
from tests.m1 import Upload, authenticated, begin, content, directory, fixture, send_file

pytestmark = pytest.mark.integration


def test_queued_local_publication_and_rollback():
    with live_server() as server, authenticated(server) as c, authenticated(server, "u2") as other:
        a = fixture("A")
        item = send_file(c, begin(c, [a]), 1, a)
        doc = directory(c)[0]
        assert doc["index_status"] == "queued" and not doc["active_version_id"]
        from backend.worker import run_once
        from tests.m2 import simulate

        provider = simulate()
        run_once(server.settings, provider.client)
        assert not provider.calls
        assert directory(c)[0]["active_version_id"] == item["version_id"]
        endpoint = "documents/" + doc["document_id"]
        changed = Upload(a.name, b"ABC-209", item["version_id"])
        updated = send_file(c, begin(c, [changed]), 1, changed)
        run_once(server.settings, provider.client)
        row = directory(c)[0]
        assert row["can_rollback"] and row["index_status"] == "ready"
        params = {"version_id": row["version_id"]}
        assert other.get(endpoint + "/index", params=params).status_code == 404
        assert (
            c.get(endpoint + "/index", params={"version_id": item["version_id"]}).status_code == 409
        )
        body = {
            "expected_version_id": row["version_id"],
            "expected_build_id": row["active_build_id"],
        }
        assert other.post(endpoint + "/rollback", json=body).status_code == 404
        assert c.post(endpoint + "/rollback", json=body).status_code == 200
        assert c.post(endpoint + "/rollback", json=body).status_code == 409
        old = directory(c)[0]
        assert old["active_version_id"] == item["version_id"]
        assert old["index_status"] == "rolled_back"
        assert c.get(endpoint + "/index", params=params).json()["chunks"] == []
        assert content(c, updated).content == changed.content
        body["expected_build_id"] = old["active_build_id"]
        assert c.post(endpoint + "/retry", json=body).status_code == 202
        run_once(server.settings, provider.client)
        assert directory(c)[0]["active_version_id"] == updated["version_id"]
        with server.connect() as db:
            assert (
                db.execute(
                    "select count(*) from published_chunks where search_terms @@ plainto_tsquery('simple','abc-209')"
                ).fetchone()[0]
                == 1
            )


def test_lost_lease_and_corruption():
    from backend.worker import claim, run_once
    from tests.m2 import simulate

    with live_server() as server, authenticated(server) as c:
        a = fixture("A")
        send_file(c, begin(c, [a]), 1, a)
        first = claim(server.settings)
        assert len(first) == 1 and not claim(server.settings)
        with server.connect() as db:
            db.execute("update index_builds set lease_until=now()-interval '1 second'")
        next(server.settings.files.iterdir()).write_bytes(b"corrupt")
        run_once(server.settings, simulate().client)
        doc = directory(c)[0]
        assert doc["index_status"] == "failed" and doc["active_version_id"] is None
        assert doc["index_error"]


def test_revoke_before_cloud_prevents_sending():
    from backend.worker import run_once
    from tests.m2 import send, simulate

    p = simulate()
    with live_server(embedding=p.client) as server, authenticated(server) as c:
        send(c, [fixture("A")], mode="cloud")
        with server.connect() as db:
            db.execute("update memberships set enabled=false where user_id='u1'")
        run_once(server.settings, p.client)
        assert not p.calls
        with server.connect() as db:
            assert db.execute("select count(*) from published_chunks").fetchone()[0] == 0
            assert db.execute("select status from index_builds").fetchone()[0] == "failed"
