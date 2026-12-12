"""History summaries identify the last cited group without sending message bodies."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.rag import conversation_store as cs
from app.schemas.clarification import RecoveryQuery, RecoveryTask


class HistoryHintTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / 'history.db'
        self.store = cs.ConversationStore(self.path)
        self.enterContext(patch.object(cs, "_store", self.store))
        self.task = RecoveryTask(
            session_id="one", revision=1, collection=settings.qdrant_collection, status="COMPLETED",
            query=RecoveryQuery(original_query="银行接口", target="接口", known_clues=["银行"],
                                uncertain_clues=[], exclusions=[]))
        self.a = dict(source="甲项目/评审.md", group_id="project:甲项目", version_id="v", document_id="doc",
                      evidence_id="e", content="尚未公开的材料", quote="测试引文")
        self.b = {**self.a, "source": "乙项目/总结.md", "group_id": "project:乙项目"}

    def save(self, cid, refs, **updates):
        self.assertTrue(self.store.save_exchange(
            cid, "银行接口", "不传输正文", sources=refs, task=self.task.model_copy(update=updates)))

    def test_api_keeps_same_titles_distinct_without_returning_content(self):
        self.save("a", [self.a, {**self.a, "source": "甲项目/讨论.md"}], status="INSUFFICIENT")
        self.save("b", [self.b], selected_group="project:乙项目")
        response = TestClient(app).get("/conversations")
        self.assertEqual(response.status_code, 200)
        self.assertEqual({r["id"]: r["last_source_group"] for r in response.json()},
                         {"a": "甲项目", "b": "乙项目"})
        self.assertEqual({r["title"] for r in response.json()}, {"银行接口"})
        for row in response.json():
            self.assertEqual(set(row), {"id", "title", "created_at", "updated_at",
                                        "message_count", "last_source_group"})
        self.assertNotIn("不传输正文", response.text)
        self.assertNotIn("测试引文", response.text)

    def test_history_follows_only_the_last_exchange_and_survives_restart(self):
        self.save("a", [self.a])
        self.save("a", [self.b])
        self.assertEqual(cs.ConversationStore(self.path).list_conversations()[0]["last_source_group"], "乙项目")
        self.assertTrue(self.store.save_exchange("a", "早上好", "你好"))
        row, = self.store.list_conversations()
        self.assertNotIn("last_source_group", row)
        self.assertNotIn("awaiting_choice", row)
        self.assertEqual(row["message_count"], 6)

    def test_meeting_label_and_collection_boundary(self):
        self.save("m", [{**self.a, "source": "vcsum-0224/transcript.md", "group_id": "vcsum:0224"}])
        self.assertEqual(self.store.list_conversations()[0]["last_source_group"], "会议 0224")
        with patch.object(settings, "qdrant_collection", "another_test_collection"):
            self.assertNotIn("last_source_group", self.store.list_conversations()[0])

    def test_mixed_or_incomplete_citations_never_guess_a_project(self):
        for index, refs in enumerate((
            [self.a, self.b], [self.a, {"source": "旧文件"}], [], [{**self.a, "version_id": None}],
            [{**self.a, "group_id": "project:乙项目"}], [{**self.a, "group_id": "doc:doc", "source": "单篇.md"}],
            [{**self.a, "content": "字" * 50000}],
        )):
            self.save(str(index), refs)
        self.save("different", [self.b], selected_group="project:甲项目")
        self.assertTrue(all("last_source_group" not in c for c in self.store.list_conversations()))

    def test_bad_legacy_metadata_has_no_effect_on_other_rows(self):
        for cid in ("corrupt", "wrong-shape", "bad-task", "okay"):
            self.save(cid, [self.a])
        with self.store._get_conn() as db:
            db.execute("UPDATE messages SET sources = '{' WHERE conversation_id = 'corrupt'")
            db.execute("UPDATE messages SET sources = ? WHERE conversation_id = 'wrong-shape'",
                       (json.dumps(["bad entry"]),))
            db.execute("UPDATE clarification_sessions SET task = '[]' WHERE conversation_id = 'bad-task'")
        result = {r['id']: r.get('last_source_group') for r in self.store.list_conversations()}
        self.assertEqual(result, {"corrupt": None, "wrong-shape": None, "bad-task": None, "okay": "甲项目"})
