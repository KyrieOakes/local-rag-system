import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evaluation.run_workspace_eval import (
    AREAS, EXPECTED, Run, fingerprint, fixtures, summarize,
)


class WorkspaceReportTests(unittest.TestCase):
    def test_checked_in_report_matches_fictional_materials_and_counts(self):
        path = Path("frontend/src/evaluation/workspace.json")
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema"], 2)
        self.assertEqual(data["fixture"], fingerprint(fixtures()))
        self.assertEqual(data["documents"], len(EXPECTED))
        self.assertEqual(data["summary"], summarize(data["cases"]))
        self.assertEqual(set(data["summary"]["areas"]), set(AREAS))
        self.assertEqual({row["id"] for row in data["cases"]}, {
            "organize", "ideas", "payment", "ledger", "stop", "order", "dates", "owners",
            "foreign", "explain", "reason", "isolation", "versions", "meeting", "handover",
            "weekly", "empty", "manual", "chat_date", "chat_owner", "chat_switch", "chat_unset",
        })
        for row in data["cases"]:
            self.assertTrue(row["checks"])
            self.assertEqual(row["passed"], all(c["ok"] for c in row["checks"]))

    def test_pair_comparison_records_unmatched_and_successful_picks(self):
        data = json.loads(Path("frontend/src/evaluation/workspace.json").read_text(encoding="utf-8"))
        expected = {"payment": "青禾收银", "ledger": "远帆财务"}
        self.assertEqual(len(data["pairs"]), len(expected))
        self.assertEqual({row["case"]: row["target"] for row in data["pairs"]}, expected)
        passed = {row["id"]: row["passed"] for row in data["cases"]}
        for pair in data["pairs"]:
            self.assertEqual(set(pair), {"case", "target", "picked", "first"})
            for key in ("first", "picked"):
                self.assertIn(pair[key], {None, "青禾收银", "远帆财务", "山岚书屋"})
            if passed[pair["case"]]:
                self.assertEqual(pair["picked"], pair["target"])

    def test_incomplete_first_call_is_visible_in_both_denominators(self):
        run = Run(None, {})
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            run.recovery("payment", "模拟失败", [], "青禾收银", "结果")
        self.assertEqual(run.pairs, [{"case": "payment", "target": "青禾收银", "first": None, "picked": None}])
        self.assertEqual(summarize(run.cases)["total"], [0, 1])

    def test_independent_registry_cannot_read_extra_files(self):
        with TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            with self.assertRaises(ValueError):
                fixtures(root)
            (root / "extra.md").write_text("not an acceptance document")
            with self.assertRaisesRegex(ValueError, "非验收文件"):
                fixtures(root)

    def test_failures_remain_in_denominator_without_raw_exception_text(self):
        run = Run(None, {})
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            with run.case("review", "failure", "检查错误", boundary=True) as check:
                check("第一项", True)
                raise RuntimeError("private/value/123")
            with run.case("find", "normal", "普通任务") as check:
                check("第一项", True)
            with run.case("brief", "invalid", "没有校验条件"):
                pass
        self.assertNotIn("private/value/123", str(run.cases))
        total = summarize(run.cases)
        self.assertEqual(total["total"], [1, 3])
        self.assertEqual(total["boundary"], [0, 1])
        self.assertEqual(total["task"], [1, 2])

    def test_report_contains_only_curated_case_fields(self):
        raw = Path("frontend/src/evaluation/workspace.json").read_text(encoding="utf-8")
        for row in json.loads(raw)["cases"]:
            self.assertEqual(set(row), {"id", "title", "type", "area", "checks", "passed", "milliseconds"})
            for check in row["checks"]:
                self.assertEqual(set(check), {"label", "ok"})
        for value in ("/Users/", "api_key", "version_id", "conversation_id", "auth_token"):
            self.assertNotIn(value, raw)
