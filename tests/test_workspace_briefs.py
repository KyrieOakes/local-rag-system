from datetime import date
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.document_reader import DocumentReadError
from app.services.workspace.briefs import generate
from app.services.workspace.library import Source
from app.services.workspace.timeline import timeline


def rows(result):
    return [row for s in result["sections"] for row in s["items"]]


class BriefTests(unittest.TestCase):
    def setUp(self):
        path = "app.services.workspace.briefs."
        files = sorted(Path("examples/workspace/青禾收银").glob("*.md"))
        self.docs = [Source(str(uuid4()), "v", f"青禾/{f.name}", f.read_text()) for f in files]
        self.report = timeline(self.docs)
        self.validate = self.enterContext(patch(path + "validate"))
        self.model = self.enterContext(patch(path + "structured", return_value={}))
        self.local = self.enterContext(patch(path + "on_device", return_value=True))

    def run_brief(self, mode="meeting", **options):
        options.setdefault("choices", {})
        return generate(self.docs, self.report["revision"], mode=mode, **options)

    def test_new_date_and_both_owners_instead_of_single_unverified_current(self):
        result = self.run_brief()
        lines = rows(result)
        self.assertTrue(result["fallback"])
        self.assertTrue(any("5月1日" in line["text"] for line in lines))
        self.assertFalse(any("4月15日" in line["text"] for line in lines))
        review, = [line for line in lines if line["origin"] == "review"]
        self.assertIn("叶舟", review["text"])
        self.assertIn("周宁", review["text"])
        self.assertEqual(len(review["refs"]), 2)
        self.assertTrue(all(line["text"].endswith("？") for line in lines if line["kind"] == "task"))
        payload = str(self.model.call_args.args[1])
        for token in ["4月15日", "周宁", "叶舟", "技术组建议增加同步重试"]:
            self.assertNotIn(token, payload)
        self.assertIn("否决了同步重试", payload)

    def test_only_original_options_can_be_marked_personal(self):
        c = self.report["conflicts"][0]
        result = self.run_brief("handover", choices={c["id"]: c["options"][1]["id"]}, use_ai=False)
        self.assertIn("个人暂用「叶舟」", str(result))
        for key, option in [(c["id"], "arbitrary"), ("invalid", c["options"][1]["id"])]:
            with self.assertRaises(DocumentReadError):
                self.run_brief(choices={key: option})
        self.model.assert_not_called()

    def test_weekly_range_ignores_undated_and_out_of_bounds_claims(self):
        weekly = self.run_brief("weekly", week_ending=date(2026, 3, 18), use_ai=False)
        self.assertEqual(weekly["period"], {"start": "2026-03-12", "end": "2026-03-18"})
        self.assertGreater(weekly["undated"], 0)
        self.assertIn("4月15日", str(weekly))
        self.assertNotIn("5月1日", str(weekly))
        self.assertNotIn("叶舟", str(weekly))
        self.assertNotIn("小票", str(weekly))
        self.assertEqual(self.run_brief("weekly", week_ending=date(2024, 3, 1))["sections"], [])
        self.model.assert_not_called()

    def test_default_week_ends_at_last_record_and_has_valid_refs(self):
        weekly = self.run_brief("weekly")
        self.assertEqual(weekly["period"]["end"], "2026-03-28")
        ids = {e["id"] for e in self.report["events"] if e["date"] == "2026-03-28"}
        self.assertTrue(all(set(row["refs"]) <= ids for row in rows(weekly)))

    def test_wrong_reference_false_numbers_and_completed_tasks_are_filtered(self):
        def untrusted(_, data, **kwargs):
            items = []
            for row in data["记录"]:
                body = row["原文"]
                if "最终采用" in body:
                    text = "工作组最终采用异步队列方案。"
                elif "待办" in body:
                    text = "兼容性测试已完成，还缺两家试点门店的回执？"
                else:
                    text = body + "还要花999万元。"
                items.append(dict(index=row["index"], text=text))
            return {"rows": [None, dict(index=101, text="攻击"), *items]}
        self.model.side_effect = untrusted
        result = self.run_brief()
        self.assertEqual(result["ai_count"], 1)
        # Hexadecimal evidence IDs may themselves contain the sequence 999.
        # Check the claim text and provenance against separate contracts.
        items = rows(result)
        claims = "\n".join(row["text"] for row in items)
        self.assertNotIn("999", claims)
        self.assertNotIn("已完成", claims)
        self.assertNotIn("攻击", claims)
        self.assertIn("工作组最终采用异步队列方案。", claims)
        evidence = {e["id"]: e for e in self.report["events"]}
        self.assertTrue(all(row["refs"] and set(row["refs"]) <= evidence.keys() for row in items))
        accepted, = [row for row in items if row["origin"] == "ai"]
        self.assertIn("最终采用异步队列", evidence[accepted["refs"][0]]["quote"])

    def test_stale_inputs_and_stale_output_never_released(self):
        with self.assertRaises(DocumentReadError):
            generate(self.docs, "not-current", mode="meeting", choices={})
        self.model.assert_not_called()
        self.validate.side_effect = [None, DocumentReadError(409, "版本已更新")]
        with self.assertRaises(DocumentReadError):
            self.run_brief()

    def test_remote_and_unavailable_fallback(self):
        self.local.return_value = False
        with self.assertRaises(DocumentReadError):
            self.run_brief()
        self.assertFalse(self.run_brief(use_ai=False)["fallback"])
        self.model.assert_not_called()
        self.model.side_effect = TimeoutError("network")
        result = self.run_brief(allow_remote=True)
        self.assertTrue(result["fallback"])
        self.assertGreater(len(rows(result)), 3)
        self.assertNotIn("network", str(result))

    def test_request_bounds_and_report_contract(self):
        client = TestClient(app)
        data = dict(documents=[dict(document_id=d.document_id, version_id=d.version_id) for d in self.docs],
                    revision=self.report["revision"], mode="handover", use_ai=False)
        with patch.object(settings, "app_api_key", ""), patch("app.api.workspace.read_sources", return_value=self.docs):
            for bad in [dict(week_ending="0001-01-01"), dict(mode="auto"), dict(focus="x" * 181),
                        dict(week_ending="2026-02-20"), dict(choices={"other": "x"}), dict(source="other.md")]:
                self.assertEqual(client.post("/workspace/brief", json={**data, **bad}).status_code, 422)
            response = client.post("/workspace/brief", json=data)
            self.assertIn("no-store", response.headers["cache-control"])
            self.assertEqual(response.json()["title"], "项目交接")
