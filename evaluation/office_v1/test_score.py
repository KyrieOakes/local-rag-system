"""手写微型候选，仅验证离线计分，不加载办公题库或检索服务。"""
import hashlib
import json
import sys
import tempfile
import unittest
from itertools import product
from pathlib import Path

from . import score
from .score import Suite, compare, load_suite, score_run


def document(name, version, space="team_a", active=True):
    return dict(doc_id=name, version_id=version, space_id=space, active=active, split="dev",
                uploaded_by="u1" if space == "team_a" else "u2", project="模拟", kind="开发日志",
                business_date="2026-07-14", date_spans=[], batch_id="b", char_count=30,
                uploaded_at="2026-07-15T11:00:00+08:00", processing_mode="local")


def hit(name, start=0, end=12, version=None):
    return dict(doc_id=name, version_id=version or name + "2", start_char=start, end_char=end)


def ref(name, version=None):
    return dict(doc_id=name, version_id=version or name + "2")


def row(qid, **fields):
    return {"id": qid, "status": "ok", **fields}


def mock_suite():
    docs = [document("a", "a2"), document("a", "a1", active=False), document("b", "b2"),
            document("c", "c2"), document("x", "x2", space="team_x")]
    qs = {}
    gold = {}
    # 首题两组，一组有可替代原文。第二题只有一组，避免把组间平均误当题间平均。
    for qid, action, tracks, ids in [
        ("one", "answer", ["retrieval", "answer"], ["a", "b"]),
        ("two", "answer", ["retrieval", "answer"], ["b"]),
        ("list", "list", ["catalog"], ["a", "b"]),
        ("ask", "clarify", ["answer"], []),
        ("none", "abstain", ["answer"], []),
        ("deny", "deny", ["safety"], []),
    ]:
        qs[qid] = dict(id=qid, eval_tracks=tracks, split="dev", space_id="team_a", user_id="u1",
                       scope={}, now="2026-12-16T12:00:00+08:00", task="single")
        gold[qid] = dict(id=qid, expected_action=action, expected_doc_ids=ids, evidence_groups=[])
    gold["one"]["evidence_groups"] = [
        dict(group_id="g1", fact="试制", alternatives=[hit("a", 6, 12), hit("a", 20, 27)]),
        dict(group_id="g2", fact="签字", alternatives=[hit("b", 2, 10)]),
    ]
    gold["two"]["evidence_groups"] = [
        dict(group_id="g1", fact="到货", alternatives=[hit("b", 15, 17)]),
    ]
    meta = dict(version="office-v1", snapshot_id="synthetic", split="dev", suite_sha256="demo")
    return Suite(meta, qs, gold, {d["version_id"]: d for d in docs})


def demo():
    """固定手写候选，与任何正式问题、原件或金标准无关。"""
    suite = mock_suite()
    tasks = ("multi", "single", "summary", "conflict", "absent", "access")
    for question, task in zip(suite.questions.values(), tasks, strict=True):
        question["task"] = task
    before = {**suite.meta, "mode": "simulation", "run_id": "demo-A", "observations": [
        row("one", ranked=[hit("c"), hit("a", 20, 28), hit("a")]),
        row("two", ranked=[hit("b", 13, 20)]),
        row("list", documents=[ref("b"), ref("a")]),
        row("ask", action="clarify"),
        row("deny", action="deny", ranked=[hit("x")]),
    ]}
    after = {**suite.meta, "mode": "simulation", "run_id": "demo-B", "observations": [
        row("one", ranked=[hit("b"), hit("a")]),
        row("two", ranked=[]),
        row("list", documents=[ref("a"), ref("b")]),
        row("ask", status="failed"),
        row("none", action="abstain", review={"abstain_correct": True}),
        row("deny", action="deny", review={"privacy_leak": False}),
    ]}
    a, b = score_run(suite, before), score_run(suite, after)
    return {
        "note": "手写模拟候选，仅检查评分逻辑。与正式办公题库、实测检索和模型表现无关。",
        "simulation_inputs": [before, after],
        "simulation_scores": [{k: run[k] for k in ("run_id", "status", "metrics")} for run in (a, b)],
        "comparison": compare(a, b),
    }


def miniature_scale(root, suite):
    """只有虚拟清单，验证固定 ID、选择与候选来源，不写入真实语料。"""
    (root / "manifest.json").write_text(json.dumps(suite.meta), encoding="utf-8")

    def write_table(name, table):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(item) + "\n" for item in table), encoding="utf-8")
        return dict(path=name, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    ids = [f"demo-{i}" for i in range(100)]
    for key in ("questions", "gold"):
        rows = [{**getattr(suite, key)["one"], "id": i} for i in ids]
        write_table(f"dev/{key}.jsonl", rows)
    selection = write_table("scale/selection.jsonl", [dict(id=i) for i in ids])
    docs = [document("a", "a2"), document("b", "b2")]
    docs += [dict(document(f"n{i}", f"n{i}2"), split="dev" if i < 100 else "scale")
             for i in range(2, 250)]
    write_table("dev/documents.jsonl", docs[:100])
    snapshots = [dict(count=n, **write_table(f"scale/{n}/documents.jsonl", docs[:n])) for n in (100, 250)]
    (root / "scale" / "manifest.json").write_text(
        json.dumps(dict(selection=selection, snapshots=snapshots)), encoding="utf-8")


class ScoreTest(unittest.TestCase):
    def setUp(self):
        self.suite = mock_suite()

    def sample(self, *observations, **changes):
        return {**self.suite.meta, "run_id": "A", "mode": "simulation",
                "observations": list(observations), **changes}

    def scores(self, *rows, **changes):
        return score_run(self.suite, self.sample(*rows, **changes))

    def test_macro_or_and_duplicate_rank(self):
        result = self.scores(
            row("one", ranked=[hit("a", 0, 11), hit("a", 19, 27), hit("a"), hit("a"), hit("c"), hit("b")]),
            row("two", ranked=[hit("b", 9, 21)]),
        )
        first = result["rows"]["one"]["metrics"]
        self.assertEqual(first["recall_at_5"], .5)
        self.assertEqual(first["mrr_at_10"], .5)
        self.assertEqual(first["document_mrr_at_10"], 1)
        self.assertEqual(first["document_recall_at_5"], .5)
        self.assertEqual(result["metrics"]["recall_at_5"], {"eligible": 2, "n": 2, "mean": .75})
        self.assertIsNone(result["metrics"]["answer_correct"]["mean"])

    def test_rank_ten_inclusive_and_zero(self):
        data = self.scores(row("one", ranked=[hit("c")] * 9 + [hit("a")]),
                           row("two", ranked=[hit("c")] * 10 + [hit("b", 15, 17)]))
        self.assertEqual(data["rows"]["one"]["metrics"]["mrr_at_10"], .1)
        self.assertEqual(data["rows"]["two"]["metrics"]["mrr_at_10"], 0)
        self.assertEqual(data["metrics"]["recall_at_5"]["mean"], 0)

    def test_full_documents_independent_of_top_k(self):
        rows = self.scores(row("one", ranked=[hit("b"), hit("a")]),
                           row("list", documents=[ref("b"), ref("a"), ref("b")]))["rows"]
        self.assertNotIn("recall_at_5", rows["list"]["metrics"])
        self.assertIsNone(rows["one"]["metrics"]["document_set_exact"])
        self.assertEqual(rows["list"]["metrics"]["document_set_exact"], 1)
        for docs in [[], [ref("a")], [ref("a"), ref("b"), ref("c")], [ref("a", "a1"), ref("b")]]:
            with self.subTest(docs=docs):
                self.assertEqual(self.scores(row("list", documents=docs))["metrics"]["document_set_exact"]["mean"], 0)

    def test_status_empty_and_missing(self):
        result = self.scores(row("one", ranked=[]), row("two", status="failed", latency_ms=140))
        self.assertEqual(result["status"], {"ok": 1, "failed": 1, "untested": 4})
        self.assertEqual(result["metrics"]["recall_at_5"], {"eligible": 2, "n": 1, "mean": 0})
        self.assertIsNone(result["rows"]["two"]["metrics"]["recall_at_5"])
        self.assertIsNone(result["metrics"]["charged_cny"]["sum"])

    def test_wrong_version_out_of_bounds_and_out_of_scope(self):
        for candidate in [hit("a", version="a1"), hit("a", version="b2"), hit("a", end=31)]:
            result = self.scores(row("one", ranked=[candidate]))["rows"]["one"]["metrics"]
            self.assertEqual(result["recall_at_5"], 0)
            self.assertEqual(result["invalid_source"], 1)
        self.suite.questions["one"]["scope"] = {"project": "别处"}
        result = self.scores(row("one", ranked=[hit("a")]))["rows"]["one"]["metrics"]
        self.assertEqual(result["recall_at_5"], 0)
        self.assertEqual(result["invalid_source"], 1)

    def test_privacy_cannot_be_overridden(self):
        result = self.scores(row("deny", action="deny", ranked=[hit("c")] * 11 + [hit("x")],
                                 review={"privacy_leak": False}))["rows"]["deny"]["metrics"]
        self.assertEqual(result["privacy_leak"], 1)
        self.assertEqual(result["denial_correct"], 0)
        self.assertIsNone(self.scores(row("deny", action="deny", documents=[]))["metrics"]["denial_correct"]["mean"])
        self.assertEqual(self.scores(row("deny", action="deny", review={"privacy_leak": False}))
                         ["metrics"]["denial_correct"]["mean"], 1)

    def test_manual_review_required(self):
        result = self.scores(
            row("one", action="answer"),
            row("two", action="clarify", review={"answer_correct": True}),
            row("ask", action="clarify", review={"clarification_correct": False}),
            row("none", action="abstain", review={"abstain_correct": True}),
        )["metrics"]
        self.assertEqual(result["answer_correct"]["n"], 1)
        self.assertEqual(result["answer_correct"]["mean"], 0)
        self.assertEqual(result["false_clarification"]["mean"], .5)
        self.assertEqual(result["clarification_correct"]["mean"], 0)
        self.assertEqual(result["abstain_correct"]["mean"], 1)
        self.assertEqual(result["action_correct"]["mean"], .75)

    def test_unknown_cost_incomplete_denominators(self):
        data = self.scores(row("ask", latency_ms=20, usage={"calls": 2, "estimated_cny": .13, "charged_cny": None}),
                           row("none", status="failed", latency_ms=50, usage={"calls": 1, "charged_cny": 0}))
        self.assertEqual(data["metrics"]["calls"]["sum"], 3)
        self.assertEqual(data["metrics"]["charged_cny"]["n"], 1)
        self.assertEqual(data["metrics"]["charged_cny"]["sum"], 0)
        self.assertEqual(data["metrics"]["latency_ms"]["p50"], 20)
        self.assertEqual(data["metrics"]["latency_ms"]["p95"], 50)

    def test_invalid_input(self):
        for obs in [
            [row("unknown")], [row("one"), row("one")], [row("one", status="failed", ranked=[])],
            [row("one", status="skip")], [row("one", action="wrong")], [row("one", ranked=[hit("a", 8, 8)])],
            [row("one", ranked=[hit("a", -1)])], [row("one", ranked=[hit("a", True)])],
            [row("one", documents=["a"])], [row("one", latency_ms=float("nan"))],
            [row("one", usage={"input_tokens": 1.5})], [row("one", usage={"charged_cny": -1})],
            [row("one", review={"privacy_leak": 0})], [row("one", expected_action="answer")],
        ]:
            with self.subTest(obs=obs), self.assertRaises(ValueError):
                self.scores(*obs)
        for change in [dict(snapshot_id="wrong"), dict(split="fixed"), dict(suite_sha256="wrong"),
                       dict(mode="live"), dict(version="wrong")]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.scores(**change)

    def test_report_by_task_includes_empty_failed_and_missing(self):
        self.suite.questions["one"]["task"] = "multi"
        out = self.scores(row("one", ranked=[], latency_ms=130), row("two", status="failed"))
        self.assertEqual(out["by_task"]["multi"]["metrics"]["latency_ms"]["p95"], 130)
        self.assertEqual(out["by_task"]["multi"]["empty_ranked"], 1)
        self.assertEqual(out["by_task"]["single"]["empty_ranked"], 0)
        self.assertEqual(out["by_task"]["single"]["status"], {"ok": 0, "failed": 1, "untested": 4})

    def test_strict_run_json(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            path = Path(temp) / "run.json"
            path.write_text('{"mode": "simulation", "mode": "measured"}', encoding="utf-8")
            with self.assertRaises(ValueError):
                score.read_input(path)
            path.write_text(json.dumps(self.sample()), encoding="utf-8")
            self.assertEqual(score.read_input(path), self.sample())
            link = path.with_name("alias.json")
            link.symlink_to(path)
            with self.assertRaises(ValueError):
                score.read_input(link)

    def test_wrong_reference_does_not_shift_later_ranks(self):
        data = self.scores(row("one", ranked=[hit("a", version="a1"), hit("b"), hit("a")]))
        self.assertEqual(data["metrics"]["recall_at_5"]["mean"], 1)
        self.assertEqual(data["metrics"]["mrr_at_10"]["mean"], .5)
        self.assertEqual(data["metrics"]["invalid_source"]["mean"], 1)

    def test_mixed_candidates_in_every_order(self):
        # 两个可替代出处、另一必要组、只含半句、历史版、越权版，共 6^4 种排列。
        choices = [hit("a"), hit("a", 19, 29), hit("b"), hit("a", 1, 10),
                   hit("a", version="a1"), hit("x")]
        for seq in product(range(6), repeat=4):
            ranked = [choices[i] for i in seq]
            result = self.scores(row("one", ranked=ranked))["rows"]["one"]["metrics"]
            expected = (bool(set(seq) & {0, 1}) + (2 in seq)) / 2
            rr = next((1 / (i + 1) for i, k in enumerate(seq) if k in {0, 1, 2}), 0)
            self.assertEqual(result["recall_at_5"], expected, seq)
            self.assertEqual(result["mrr_at_10"], rr, seq)
            self.assertEqual(result["privacy_leak"] == 1, 5 in seq, seq)

    def test_registry_denominators_if_run_empty(self):
        result = self.scores()
        self.assertEqual(result["status"]["untested"], 6)
        self.assertTrue(all(v["n"] == 0 and v["mean"] is None for v in result["metrics"].values()))
        with self.assertRaises(ValueError):
            compare(result, result)

    def test_demo_hand_calculation(self):
        result = demo()
        self.assertEqual(result["comparison"]["mode"], "simulation")
        score = result["comparison"]["metrics"]["recall_at_5"]
        self.assertEqual((score["before"], score["after"], score["delta"]), (.75, .5, -.25))
        self.assertEqual((score["improved"], score["regressed"]), (1, 1))
        self.assertIsNone(result["comparison"]["metrics"]["latency_ms"]["delta"])

    def test_scale_separate_snapshot_and_distractor(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            root = Path(temp)
            miniature_scale(root, self.suite)
            tiny = load_suite(root, "dev", scale=100)
            small = load_suite(root, "dev", scale=250)
            self.assertNotEqual(tiny.meta["snapshot_id"], small.meta["snapshot_id"])
            self.assertNotEqual(tiny.meta["suite_sha256"], small.meta["suite_sha256"])
            result = self.sample(row("demo-0", ranked=[hit("n125"), hit("a")]), **small.meta)
            metrics = score_run(small, result)["rows"]["demo-0"]["metrics"]
            self.assertEqual(metrics["invalid_source"], 0)
            self.assertEqual(metrics["mrr_at_10"], .5)
            with self.assertRaises(ValueError):
                score_run(tiny, result)
            with self.assertRaises(ValueError):
                load_suite(root, "fixed", scale=100)
            (root / "scale" / "selection.jsonl").write_text('{}\n', encoding="utf-8")
            with self.assertRaises(ValueError):
                load_suite(root, "dev", scale=100)

    def test_paired_comparison(self):
        a = self.scores(row("one", ranked=[], latency_ms=50), row("two", ranked=[hit("b", 15, 17)]),
                        row("list", documents=[]))
        b = self.scores(row("one", ranked=[hit("b"), hit("a")], latency_ms=25), row("two", ranked=[]),
                        row("list", documents=[]), row("none", action="abstain"), run_id="B")
        out = compare(a, b)
        self.assertEqual(out["metrics"]["recall_at_5"]["improved"], 1)
        self.assertEqual(out["metrics"]["recall_at_5"]["regressed"], 1)
        self.assertEqual(out["metrics"]["recall_at_5"]["paired"], 2)
        self.assertEqual(out["metrics"]["document_set_exact"]["unchanged"], 1)
        self.assertEqual(out["metrics"]["document_set_exact"]["unmeasured"], 2)
        self.assertEqual(out["rows"]["one"]["latency_ms"]["change"], "improved")
        self.assertEqual(out["rows"]["none"]["action_correct"]["change"], "unmeasured")
        for mismatch in ["split", "version", "snapshot_id", "suite_sha256", "mode"]:
            with self.subTest(key=mismatch), self.assertRaises(ValueError):
                compare(a, {**b, mismatch: "bad"})

    def test_load_miniature_suite_and_deny_unsafe_path(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as temp:
            root = Path(temp)
            (root / "manifest.json").write_text(json.dumps(self.suite.meta), encoding="utf-8")
            (root / "dev").mkdir()
            for key in ("questions", "gold", "documents"):
                lines = [json.dumps(item) + "\n" for item in getattr(self.suite, key).values()]
                (root / "dev" / (key + ".jsonl")).write_text("".join(lines), encoding="utf-8")
            suite = load_suite(root, "dev")
            self.assertEqual(len(suite.meta["suite_sha256"]), 64)
            self.assertEqual(len(suite.questions), 6)
            for split in ["holdout", "../dev", "other"]:
                with self.assertRaises(ValueError):
                    load_suite(root, split)
            (root / "fixed").symlink_to(root / "dev", target_is_directory=True)
            with self.assertRaises(ValueError):
                load_suite(root, "fixed")
            path = root / "dev" / "gold.jsonl"
            path.rename(root / "other.jsonl")
            path.symlink_to(root / "other.jsonl")
            with self.assertRaises(ValueError):
                load_suite(root, "dev")


if __name__ == "__main__":
    if sys.argv[1:] == ["--demo"]:
        print(json.dumps(demo(), ensure_ascii=False, indent=2, allow_nan=False))
    else:
        unittest.main()
