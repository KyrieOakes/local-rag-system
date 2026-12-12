"""Local catalogue, stale versions, privacy boundaries and starter questions."""
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.core.inference_coordinator import inference_coordinator
from app.main import app
from app.services.document_reader import DocumentReadError
from app.services.workspace import library, ideas
from app.services.workspace.model import on_device


def item(doc_id, source, version="v1"):
    return dict(document_id=doc_id, source=source, version_id=version,
                collection_name="one", stored_path="/private/not-a-response")


class CatalogueTests(unittest.TestCase):
    def setUp(self):
        self.rows = [item("a", "小溪/访谈.md"), item("b", "小溪/复盘.md"),
                     item("c", "松林/记录.md"), item("d", "vcsum-12/transcript.md"),
                     item("e", "单页.txt")]
        self.enterContext(patch.object(library, "registry", return_value=self.rows))
        self.stamp = self.enterContext(patch.object(library, "_preview_stamp", return_value=(1, 20)))
        self.active = self.enterContext(patch.object(library, "active_versions",
                                                    side_effect=lambda c, ids: {i: "v1" for i in ids}))
        self.text = self.enterContext(patch.object(library, "text_of", side_effect={
            "a": "银行接口项目聚焦支付。", "b": "银行接口项目最终采用异步队列。",
            "c": "银行接口项目最终采用分片并行。", "d": "孩子们在幼儿园学习。孩子们喜欢绘本。",
            "e": "《入门指南》介绍设备的操作方法。"
        }.__getitem__))
        self.enterContext(patch.object(settings, "app_api_key", ""))
        self.enterContext(patch.object(settings, "llm_provider", "local"))
        self.enterContext(patch.object(settings, "llm_base_url", "http://127.0.0.1:8000/v1"))
        self.client = TestClient(app)
        for func in [library._preview, ideas._ideas]:
            func.cache_clear()
            self.addCleanup(func.cache_clear)

    def test_uses_registered_groups_and_does_not_disclose_paths(self):
        response = self.client.get("/workspace")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotIn("private", response.text)
        self.assertNotIn("_sample", response.text)
        a, b, c, d = response.json()["groups"]
        self.assertEqual([a["name"], b["name"], c["name"], d["name"]], ["小溪", "松林", "会议 12", "单页"])
        self.assertEqual(len(a["documents"]), 2)
        self.assertTrue(a["recall"])
        self.assertIn(b["id"], a["related"])
        self.assertEqual(a["topics"][0], "银行接口")

    def test_focused_questions_are_based_on_available_fields(self):
        prompt = library.project_question
        self.assertEqual(prompt("月湖", "上线日期延期至2026年9月3日。"), "月湖的上线日期后来改到什么时候了？")
        self.assertEqual(prompt("月湖", "验收负责人是叶秋。"), "月湖的验收负责人是谁？")
        self.assertNotIn("改到", prompt("月湖", "建议上线日期延期至2026年9月3日。"))
        self.assertIn("确认", prompt("月湖", "待确认：是否启用纸质发票。"))
        self.assertFalse(prompt("月湖", ""))
        self.assertFalse(prompt("月湖", "本周天气很好。"))
        self.assertIn("小溪", library.catalogue()["groups"][0]["project_question"])

    def test_preview_incremental_and_removal(self):
        first = library.catalogue()
        library.catalogue()
        self.assertEqual(self.text.call_count, 5)
        self.rows[0]["version_id"] = "v2"
        self.active.side_effect = lambda c, ids: {k: "v2" if k == "a" else "v1" for k in ids}
        self.assertNotEqual(first["revision"], library.catalogue()["revision"])
        self.assertEqual(self.text.call_count, 6)
        self.rows.clear()
        self.assertEqual(library.catalogue()["groups"], [])

    def test_isolates_unreadable_files_and_bounds_sampling(self):
        self.stamp.side_effect = [DocumentReadError(409, "原件已变更"), (1, 10), (1, 11), (1, 50), (1, 25)]
        with patch.object(library, "PREVIEW_BYTES", 10):
            data = library.catalogue()
        self.assertEqual(self.text.call_count, 1)
        self.assertEqual(data["groups"][0]["documents"][0]["problem"], "原件已变更")
        self.assertFalse(data["groups"][-1]["question"])

    def test_version_race_fails_closed(self):
        self.active.side_effect = lambda *_: {}
        self.assertEqual(self.client.get("/workspace").status_code, 409)

    def test_no_mixing_an_unrelated_launch_date_into_a_question(self):
        question = library._question("会议", "孩子", "孩子们在幼儿园。\n系统上线日期延期。")
        self.assertNotIn("上线", question)
        self.assertNotIn("建议", question)
        self.assertNotIn("书续借项", library.topics("图书续借项目正在试点。图书续借项目有进展。"))

    def test_ideas_validate_model_topics_and_cache(self):
        data = library.catalogue()
        keys = [g["id"] for g in data["groups"][:3]]
        reply = {"ideas": [
            {"index": 1, "topic": "银行接口", "question": "银行接口采用了什么方案？"},
            {"index": 2, "topic": "量子信息", "question": "量子信息项目做了什么？"},
            {"index": 3, "topic": "孩子", "question": "孩子的上线时间是几点？"},
        ]}
        with patch.object(ideas, "structured", return_value=reply) as model:
            for _ in range(2):
                self.assertEqual(list(ideas.suggest(data["revision"], keys)["ideas"]), keys[:1])
            self.assertEqual(model.call_count, 1)
        self.rows.pop()
        with self.assertRaises(DocumentReadError):
            ideas.suggest(data["revision"], keys)

    def test_never_auto_submit_cloud_or_busy(self):
        with patch.object(settings, "llm_provider", "cloud"):
            self.assertEqual(ideas.suggest("", [])["status"], "manual")
        with patch.object(settings, "llm_base_url", "https://untrusted.invalid/v1"):
            self.assertFalse(on_device())
        with inference_coordinator.interactive():
            self.assertEqual(ideas.suggest("", [])["status"], "busy")

    def test_api_auth_and_unknown_keys(self):
        with patch.object(settings, "app_api_key", "test"):
            self.assertEqual(self.client.get("/workspace").status_code, 401)
        self.assertEqual(self.client.post("/workspace/ideas", json={
            "revision": "0" * 24, "groups": ["../path"]}).status_code, 422)
