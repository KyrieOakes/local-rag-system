import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from langchain_core.documents import Document

from app.core.config import settings
from app.main import app
from app.rag.candidate_aggregator import aggregate_candidates
from app.rag.evidence_evaluator import evaluate
from app.rag.record_facts import facts
from app.rag.recovery_pipeline import resolve
from app.schemas.clarification import RecoveryTask, RecoveryQuery
from app.services.workspace.library import Source
from app.services.workspace.timeline import classify, timeline


def sample(text, name="甲组/会议.md", key="one"):
    return Source(key, "version", name, text)


class TimelineTests(TestCase):
    def test_record_date_is_not_calendar_target(self):
        doc = sample("会议日期：2026-01-12\n确认上线日期为2026年2月26日。\n")
        event, = timeline([doc])["events"]
        self.assertEqual(event["date"], "2026-01-12")
        self.assertEqual(event["date_basis"], "2026-01-12")
        self.assertEqual(list(facts(event["quote"]))[0].value, "2026-02-26")
        self.assertEqual(doc.text[event["offset"]:].strip(), event["quote"])

    def test_unknown_and_impossible_dates_are_left_undated(self):
        raw = sample("预计2025年2月上线。\n会议日期：2026年2月30日\n最终选用了短方案。")
        self.assertEqual([e["date"] for e in timeline([raw])["events"]], [None, None])
        self.assertFalse(list(facts("预计上线日期为2026-02-28。")))

    def test_sort_and_conservative_stages(self):
        a = sample("2026年1月2日，建议改为批处理。\n2025年12月5日，提议未通过。\n待办：检查数据。")
        rows = timeline([a])["events"]
        self.assertEqual([r["kind"] for r in rows], ["rejected", "proposal", "task"])
        self.assertNotEqual(classify("还没有决定上线日期。"), "decision")
        self.assertNotEqual(classify("是否应该批准新计划？"), "decision")

    def test_change_requires_explicit_dated_revision(self):
        a = sample("日期：2026-02-12\n确认上线日期为2026年3月15日。")
        for prefix, verb, field in [("日期：2026-02-16\n", "延期至", "revisions"),
                                    ("日期：2026-02-16\n", "为", "conflicts"),
                                    ("日期：2026-02-12\n", "延期至", "conflicts"),
                                    ("", "延期至", "conflicts")]:
            b = sample(prefix + "上线日期" + verb + "2026年4月16日。", "甲组/b.md", "b")
            data = timeline([b, a])
            report, = data[field]
            self.assertEqual(report["field"], "上线日期")
            self.assertEqual(len(report["options"]), 2)

    def test_separate_projects_do_not_conflict_or_share_an_owner(self):
        a = sample("验收负责人是李天。")
        b = sample("验收负责人是苏荷。", "乙组/会议.md", "b")
        self.assertFalse(timeline([a, b])["conflicts"])
        c = sample("验收负责人是苏荷。", "甲组/b.md", "c")
        conflict, = timeline([a, c])["conflicts"]
        self.assertEqual({o["value"] for o in conflict["options"]}, {"李天", "苏荷"})

    def test_combined_loose_notes_can_be_compared(self):
        a = sample("验收负责人是李天。", "提测.md")
        b = sample("验收负责人是苏荷。", "复盘.md", "b")
        self.assertEqual(timeline([a, b])["conflicts"][0]["field"], "验收负责人")
        self.assertFalse(timeline([a, sample("验收负责人是苏荷。", "乙组/复盘.md", "b")])["conflicts"])

    def test_repeating_an_adjusted_date_does_not_undo_revision(self):
        inputs = [sample("日期：2026-02-12\n确认上线日期为2026年3月15日。"),
                  sample("日期：2026-02-18\n上线日期延期至2026年4月16日。", "甲组/b.md", "b"),
                  sample("日期：2026-02-20\n上线日期为2026年4月16日。", "甲组/c.md", "c")]
        result = timeline(inputs)
        self.assertEqual(len(result["revisions"]), 1)
        self.assertFalse(result["conflicts"])

    def test_synthetic_workbench_has_both_a_change_and_unresolved_ownership(self):
        files = Path("examples/workspace/青禾收银").glob("*.md")
        data = timeline([sample(f.read_text(), str(f.relative_to(f.parents[1])), f.stem) for f in files])
        self.assertEqual([r["field"] for r in data["conflicts"]], ["验收负责人"])
        rev, = data["revisions"]
        self.assertEqual(rev["options"][-1]["value"], "2026-05-01")
        self.assertIsNone(data["events"][-1]["date"])
        self.assertEqual(len(set(r["id"] for r in data["events"])), len(data["events"]))

    def test_request_needs_distinct_ids_and_current_versions(self):
        doc = dict(document_id=str(uuid4()), version_id="old")
        client = TestClient(app)
        with patch.object(settings, "app_api_key", ""), patch(
            "app.services.workspace.library.ChecksumStore"
        ) as db:
            db.return_value.get_by_document_id.return_value = {"version_id": "new"}
            for docs in [[], [doc, doc], [dict(doc, source="input")], [doc] * 25]:
                self.assertEqual(client.post("/workspace/timeline", json={"documents": docs}).status_code, 422)
            response = client.post("/workspace/timeline", json={"documents": [doc]})
            self.assertEqual(response.status_code, 409)
            self.assertIn("no-store", response.headers["Cache-Control"])

    def test_chat_founder_variants_show_both_even_when_model_selected_one(self):
        query = RecoveryQuery(original_query="星河设计的创始人叫什么？", target="叫什么",
                              known_clues=["星河设计"], uncertain_clues=[], exclusions=[])
        task = RecoveryTask(query=query, session_id="abc", collection="test")
        first = "有请星河设计创始人林玉"
        def decide(result):
            return evaluate(result, lambda _: json.dumps(dict(action="ANSWER", refs=[1], quotes=[first])))
        for second, action in [("我是星河设计和星河科技的创始人林雨 Jenny", "INSUFFICIENT"),
                               ("我是其它品牌的创始人林雨 Jenny", "ANSWER")]:
            docs = [(Document(page_content=t, metadata=dict(source="abc", group_id="one")), 1)
                    for t in (first, second)]
            result = resolve(task, aggregate_candidates(docs, query), None, decide=decide)
            self.assertEqual(result.actions[-1], action)
            if action == "INSUFFICIENT":
                self.assertIn("林雨", result.answer)
                self.assertIn("林玉", result.answer)
                self.assertEqual(len(result.citations), 2)
