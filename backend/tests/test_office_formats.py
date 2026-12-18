"""办公原件在入库、检索、阅读和预览中应绑定同一版本。"""

from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from docx import Document

from backend.app.reading import work_once
from backend.testing import live_server
from backend.worker import run_once
from tests.m1 import Upload, authenticated, begin, directory, send_file
from tests.m2 import send, simulate

pytestmark = pytest.mark.integration
FIXTURES = Path("evaluation/parse/fixtures")


def word(text="发货编号 ZK-982，尚未验收。"):
    doc = Document()
    doc.add_heading("工作日志", 1)
    doc.add_paragraph("日期：2026-12-14")
    doc.add_paragraph(text)
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


def test_ingest_rejects_spoofed_types_and_old_doc_explicitly():
    with live_server() as server, authenticated(server) as http:
        files = [
            Upload("异常." + ext, b"hello") for ext in ["pdf", "docx", "jpg", "jpeg", "png", "doc"]
        ]
        results = send(http, files)
        assert all(row["status"] == "failed" for row in results)
        assert {row["error_code"] for row in results[:-1]} == {"format_mismatch"}
        assert ".docx" in results[-1]["message"]
        assert not directory(http)


def test_docx_published_version_bound_to_query_cache_and_original():
    with (
        live_server() as server,
        authenticated(server) as http,
        authenticated(server, "u2") as other,
    ):
        f = Upload("物流.DOCX", word())
        batch = begin(http, [f])
        item = send_file(http, batch, 1, f)
        assert item["status"] == "received"
        provider = simulate()
        assert run_once(server.settings, provider.client) == 1
        doc = directory(http)[0]
        assert doc["index_status"] == "ready"
        path = "documents/" + doc["document_id"]
        params = {"version_id": doc["version_id"], "build_id": doc["active_build_id"]}
        assert other.get(path + "/parsed", params=params).status_code == 404
        assert (
            http.get(path + "/parsed", params={**params, "build_id": str(uuid4())}).status_code
            == 409
        )
        original = http.get(path + "/content", params=params).raise_for_status()
        assert (
            original.content == f.content and "wordprocessingml" in original.headers["content-type"]
        )
        data = http.get(path + "/parsed", params=params).raise_for_status().json()
        assert data["build_id"] == params["build_id"] and data["quality"] == "ok"
        block = data["blocks"][-1]
        assert data["text"][block["start_char"] : block["end_char"]] == block["text"]
        assert block["locator"]["paragraph"] == 3 and block["source"] == "native"
        body = {"space_id": "team_a", "question": "ZK-982"}
        hit = http.post("search", json=body).raise_for_status().json()["hits"][0]
        assert hit["locator"] == block["locator"]
        result = (
            http.post("query", json={**body, "question": "总结物流.DOCX"}).raise_for_status().json()
        )
        assert any(
            s["locator"]["paragraph"] == 3 and "ZK-982" in s["quote"] for s in result["sources"]
        )
        assert all(s["quote"] != "工作日志" for s in result["sources"])
        task = (
            http.post("reading-tasks", json={"space_id": "team_a", "batch_id": batch})
            .raise_for_status()
            .json()
        )
        assert work_once(server.settings)
        task_path = "reading-tasks/" + task["task_id"]
        assert http.get(task_path).json()["result"]["coverage"]["read"] == 1
        # 已存正文和位置一起校验，篡改后禁止按原文引用和复用缓存。
        with server.connect() as conn:
            conn.execute(
                "UPDATE parsed_documents SET payload=jsonb_set(payload,'{blocks,2,locator,paragraph}','99')"
            )
        assert http.get(path + "/parsed", params=params).status_code == 503
        assert not http.get(task_path).json()["result"]["sources"]
        for endpoint in ("query", "search"):
            unavailable = http.post(endpoint, json=body)
            assert unavailable.status_code == 503
            assert unavailable.json()["code"] == "integrity_error"
            assert "ZK-982" not in unavailable.text
        assert not provider.calls


def test_bad_replacement_holds_back_new_index_and_preserves_existing_word():
    with live_server() as server, authenticated(server) as http:
        provider = simulate()
        first = Upload("同名.docx", word())
        [old] = send(http, [first])
        assert run_once(server.settings, provider.client) == 1
        doc = directory(http)[0]
        bad = Upload(first.name, b"PK\x03\x04damaged", old["version_id"])
        [item] = send(http, [bad])
        assert item["status"] == "received"
        assert run_once(server.settings, provider.client) == 1
        current = directory(http)[0]
        assert current["index_status"] == "needs_review"
        assert current["active_version_id"] == old["version_id"]
        path = "documents/" + doc["document_id"]
        params = {"version_id": old["version_id"], "build_id": doc["active_build_id"]}
        assert http.get(path + "/parsed", params=params).status_code == 200
        assert (
            http.get(path + "/parsed", params={"version_id": old["version_id"]}).status_code == 409
        )
        fixed = Upload(first.name, word("补正后的记录。"), item["version_id"])
        [replacement] = send(http, [fixed])
        assert run_once(server.settings, provider.client) == 1
        assert directory(http)[0]["active_version_id"] == replacement["version_id"]
        assert http.get(path + "/parsed", params=params).status_code == 409
        assert directory(http)[0]["can_rollback"]
        assert not provider.calls


@pytest.mark.parametrize("tampered", [False, True])
def test_pdf_retry_reuses_only_verified_successes(monkeypatch, tampered):
    from backend.app.ingestion import pdf
    from backend.app.ingestion.model import IngestionError

    source = Upload("图文.pdf", (FIXTURES / "PARSE-05.pdf").read_bytes())
    with (
        live_server() as server,
        authenticated(server) as http,
        authenticated(server, "u2") as other,
    ):
        provider = simulate()
        [item] = send(http, [source])
        pages = []
        parse = pdf._page

        def interrupted(document, number, hybrid, layout):
            pages.append(number)
            if number == 3 and pages.count(3) == 1:
                raise IngestionError("第三页暂时不可用。")
            return parse(document, number, hybrid, layout)

        monkeypatch.setattr(pdf, "_page", interrupted)
        run_once(server.settings, provider.client)
        assert directory(http)[0]["index_status"] == "needs_review"
        assert not http.post("search", json={"space_id": "team_a", "question": "XQ-714"}).json()[
            "hits"
        ]
        with server.connect() as conn:
            assert conn.execute("SELECT page FROM parsed_pages ORDER BY page").fetchall() == [
                (1,),
                (2,),
            ]
            if tampered:
                conn.execute("UPDATE parsed_pages SET digest=repeat('1',64) WHERE page=2")
        path = "documents/" + item["document_id"]
        body = {"expected_version_id": item["version_id"], "expected_build_id": None}
        assert other.post(path + "/retry", json=body).status_code == 404
        assert http.post(path + "/retry", json=body).status_code == 202
        assert run_once(server.settings, provider.client) == 1
        doc = directory(http)[0]
        assert doc["index_status"] == "ready" and not provider.calls
        assert pages == ([1, 2, 3, 2, 3] if tampered else [1, 2, 3, 3])
        params = {"version_id": doc["version_id"], "build_id": doc["active_build_id"]}
        data = http.get(path + "/parsed", params=params).raise_for_status().json()
        assert data["metrics"]["cached_pages"] == (1 if tampered else 2)
        page = http.get(path + "/pages/3", params=params).raise_for_status()
        assert page.headers["x-document-version"] == params["version_id"]
        assert page.headers["x-build-id"] == params["build_id"]
        assert page.content.startswith(b"\x89PNG")
        assert other.get(path + "/pages/3", params=params).status_code == 404
        assert http.get(path + "/pages/0", params=params).status_code == 404
        with server.connect() as conn:
            assert conn.execute("SELECT count(*) FROM parsed_pages").fetchone()[0] == 0
            conn.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
        for entry in ("/pages/3", "/content", "/parsed"):
            assert http.get(path + entry, params=params).status_code == 404


def test_blurred_image_never_reaches_model_or_reading_even_when_cloud_enabled():
    provider = simulate()
    with live_server(embedding=provider.client) as server, authenticated(server) as http:
        bad = Upload("复核.jpeg", (FIXTURES / "PARSE-10.jpg").read_bytes())
        [item] = send(http, [bad], mode="cloud")
        run_once(server.settings, provider.client)
        row = directory(http)[0]
        assert row["index_status"] == "needs_review" and not row["active_build_id"]
        assert not provider.calls
        with server.connect() as conn:
            for table in ("model_usage", "chunks", "blocks"):
                assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        path = "documents/" + item["document_id"]
        params = {"version_id": item["version_id"]}
        data = http.get(path + "/parsed", params=params).raise_for_status().json()
        assert data["quality"] == "needs_review" and data["review"]
        assert http.get(path + "/pages/1", params=params).status_code == 200
        assert (
            http.get(path + "/parsed", params=dict(params, build_id=data["build_id"])).status_code
            == 409
        )
        for entry in ("query", "search"):
            response = http.post(entry, json={"space_id": "team_a", "question": "申请金额"})
            assert "601.80" not in response.text and "FY-082" not in response.text


def test_review_pending_appears_in_batch_only_under_current_membership():
    with live_server() as server, authenticated(server) as http:
        bad = Upload("损坏.pdf", b"%PDF-1.7\ninvalid")
        batch = begin(http, [bad])
        item = send_file(http, batch, 1, bad)
        assert run_once(server.settings, simulate().client) == 1
        task = (
            http.post("reading-tasks", json={"space_id": "team_a", "batch_id": batch})
            .raise_for_status()
            .json()
        )
        [failed] = task["items"]
        assert failed["status"] == "failed" and failed["needs_review"]
        assert (
            failed["document_id"] == item["document_id"]
            and failed["version_id"] == item["version_id"]
        )
        assert not task["result"]["sources"]
        with server.connect() as conn:
            conn.execute("UPDATE memberships SET enabled=false WHERE user_id='u1'")
        response = http.get("reading-tasks/" + task["task_id"])
        assert response.status_code == 403 and failed["document_id"] not in response.text


def test_identifier_and_following_value_inside_one_picture():
    with live_server() as server, authenticated(server) as http:
        files = [
            Upload("验收.docx", (FIXTURES / "PARSE-08.docx").read_bytes()),
            Upload("调拨.png", (FIXTURES / "PARSE-09.png").read_bytes()),
            Upload("交付.pdf", (FIXTURES / "PARSE-05.pdf").read_bytes()),
        ]
        send(http, files)
        assert run_once(server.settings, simulate().client) == 3
        for question, code, target in (
            ("工单 QH-052 待补发几台？", "QH-052", "待补发5台"),
            ("DB-781 余下几件没有签收？", "DB-781", "余下4件未签收"),
            ("XQ-714 待复核多少台？", "XQ-714", "待复核3台"),
        ):
            response = (
                http.post("query", json={"space_id": "team_a", "question": question})
                .raise_for_status()
                .json()
            )
            assert len(response["sources"]) == 1
            source = response["sources"][0]
            assert code in source["quote"] and target in source["quote"].replace(" ", "")
            assert source["source"] == "ocr" and source["locator"]["bbox"]
            assert source["locator"]["end_line"] > source["locator"]["start_line"]
            assert any(target in c["text"].replace(" ", "") for c in response["claims"])
            params = {"version_id": source["version_id"], "build_id": source["build_id"]}
            doc = http.get("documents/" + source["document_id"] + "/parsed", params=params).json()
            loc = source["locator"]
            assert doc["text"][loc["start_char"] : loc["end_char"]] == source["quote"]
        assert not http.post(
            "query", json={"space_id": "team_a", "question": "ZQ-999 待补发几台？"}
        ).json()["sources"]


def test_hidden_word_content_rejected_before_external_index_or_local_preview():
    provider = simulate()
    doc = Document()
    doc.add_paragraph("凭证登记")
    doc.add_paragraph().add_run("不可显示的编号 AC-449").font.hidden = True
    out = BytesIO()
    doc.save(out)
    with live_server(embedding=provider.client) as server, authenticated(server) as http:
        [item] = send(http, [Upload("登记.docx", out.getvalue())], mode="cloud")
        assert run_once(server.settings, provider.client) == 1
        row = directory(http)[0]
        assert row["index_status"] == "needs_review" and not row["active_build_id"]
        assert not row["chunk_count"] and "AC-449" not in str(row)
        path = "documents/" + item["document_id"]
        params = {"version_id": item["version_id"]}
        preview = http.get(path + "/parsed", params=params)
        assert preview.status_code in (404, 409) and "AC-449" not in preview.text
        assert not provider.calls
        with server.connect() as conn:
            for table in ("model_usage", "parsed_documents", "chunks", "blocks"):
                assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
