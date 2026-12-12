"""No private data, model, or vector store required."""
from datetime import date
from hashlib import md5, sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from evaluation.build_showcase import (ARMS, COUNTS, PUBLIC_SETTINGS, build, digest, paired)
from evaluation.recovery_metrics.__main__ import report


class ReplayApiTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("app.api.evaluation.REPLAYS", self.directory))
        self.enterContext(patch.object(settings, "app_api_key", ""))
        self.local = TestClient(app, client=("127.0.0.1", 50000))
        self.data = b'{"cases":[]}'
        self.key = sha256(self.data).hexdigest()
        self.path = self.directory / (self.key + ".json")
        self.url = "/evaluation/replays/" + self.key

    def test_verified_bytes_and_cache_policy(self):
        self.path.write_bytes(self.data)
        response = self.local.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, self.data)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertIn("x-request-id", response.headers)

    def test_untrusted_client_requires_configured_api_key(self):
        self.path.write_bytes(self.data)
        remote = TestClient(app, client=("192.0.2.1", 50000))
        self.assertEqual(remote.get(self.url).status_code, 403)
        with patch.object(settings, "app_api_key", "test-secret"):
            self.assertEqual(self.local.get(self.url).status_code, 401)
            self.assertEqual(remote.get(self.url, headers={"X-API-Key": "test-secret"}).status_code, 200)

    def test_invalid_key_missing_or_modified(self):
        self.assertEqual(self.local.get(self.url + ".json").status_code, 422)
        self.assertEqual(self.local.get(self.url).status_code, 404)
        self.path.write_text("modified")
        response = self.local.get(self.url)
        self.assertEqual(response.status_code, 409)
        self.assertNotIn("modified", response.text)
        self.assertNotIn(str(self.directory), response.text)

    def test_symlinks_and_oversize(self):
        target = self.directory / "elsewhere.json"
        target.write_bytes(self.data)
        self.path.symlink_to(target)
        self.assertEqual(self.local.get(self.url).status_code, 404)
        self.path.unlink()
        self.path.write_bytes(self.data)
        with patch("app.api.evaluation.MAX_BYTES", len(self.data) - 1):
            self.assertEqual(self.local.get(self.url).status_code, 409)


class ShowcaseExportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.dest = self.root / "public" / "snapshot.json"
        self.run = "sample"
        self.day = date(2026, 1, 1)
        self.registry = self.enterContext(patch("evaluation.build_showcase.ChecksumStore")).return_value
        self.registry.list_for_scan_root.side_effect = self.index
        for split in ("dev", "test"):
            self.sample(split)

    def index(self, root, collection):
        return [dict(source=f.name, pipeline_fingerprint="index", chunk_count=1,
                     content_md5=md5(f.read_bytes()).hexdigest()) for f in Path(root).glob("*.md")]

    def sample(self, split):
        root = self.root / split
        folder = root / self.run
        folder.mkdir(parents=True)
        corpus = root / "corpus"
        corpus.mkdir()
        filename = "private.md"
        (corpus / filename).write_text("private-quote")
        cases = []
        for kind, count in COUNTS.items():
            for _ in range(count if split == "dev" else count * 2 // 3):
                cid = split + str(len(cases))
                absent = kind == "absent"
                gold = dict(start=0, end=7, source=filename, utterance=None)
                cases.append(dict(case_id=cid, kind=kind, source_type="project", split=split,
                                  target=None if absent else "x", facts=[] if absent else ["private"],
                                  evidence=[] if absent else [gold], allowed=["ANSWER"],
                                  question="private-question", clue="选项甲"))
                row = dict(case_id=cid, actions=["ANSWER"], reason="grounded_answer",
                           refs=[dict(group="x", source=filename, utterance=None,
                                      quote="private-quote", claim_index=0)],
                           groups=["x"], raw=[["x"]], rerank=[], selected=None, first=1, total=2,
                           asks=1, extra=0, labels=[["选项甲", "选项乙"]], answer="private-answer")
                if absent:
                    row.update(actions=["INSUFFICIENT"], reason="no_fact", answer="原文不足", refs=[])
                trials = [dict(row, arm=key) for key in ARMS]
                (folder / (cid + ".json")).write_text(json.dumps(trials))
        (root / "cases.jsonl").write_text("\n".join(map(json.dumps, cases)))
        files = {r["source"]: r["content_md5"] for r in self.index(corpus, "")}
        config = {k: "demo" for k in PUBLIC_SETTINGS}
        config.update(qdrant_collection=f"memory_eval_zh_{split}_v1", extra="private-config")
        meta = dict(arms=list(ARMS), prompts="p", code="c", runner="r", implementation="i",
                    dataset=digest([files, cases, ["index"]]), routes=digest([None] * len(cases)), config=config)
        (folder / "config.json").write_text(json.dumps(meta))
        report(root, self.run)

    def test_export_keeps_raw_records_out_of_git_and_binds_replay(self):
        build(self.run, self.day, self.root, self.dest)
        self.assertNotIn("private", self.dest.read_text())
        summary = json.loads(self.dest.read_text())["splits"]["test"]
        self.assertEqual(summary["count"], 24)
        self.assertEqual(summary["arms"][-1]["success"]["d"], 20)
        self.assertEqual(summary["arms"][-1]["refusal"]["d"], 4)
        self.assertIsNone(summary["sources"]["meeting"]["success"]["percent"])
        key = summary["replayKey"]
        data = (self.root / "replays" / (key + ".json")).read_bytes()
        self.assertEqual(key, sha256(data).hexdigest())
        row = json.loads(data)["cases"][0]["trials"]["D"]
        self.assertEqual(row["turns"][0]["reply"], "第一个")
        self.assertEqual(row["refs"][0]["matches"], ["private"])

    def test_changes_are_paired_and_exclude_absent(self):
        def outcomes(*scores):
            return {i: dict(success=n, kind="absent" if i == 3 else "unique")
                    for i, n in enumerate(scores)}
        self.assertEqual(paired(outcomes(0, 1, 1, 0), outcomes(1, 0, 1, 1)), {"gained": 1, "lost": 1})
        with self.assertRaises(ValueError):
            paired(outcomes(0), outcomes(1, 1))

    def test_invalid_run_or_mixed_manifests(self):
        with self.assertRaises(ValueError):
            build("../sample", self.day, self.root, self.dest)
        path = self.root / "dev" / self.run / "config.json"
        path.write_text(json.dumps(dict(json.loads(path.read_text()), code="other")))
        with self.assertRaisesRegex(ValueError, "manifests"):
            build(self.run, self.day, self.root, self.dest)
        self.assertFalse(self.dest.exists())

    def test_reject_changed_cases_and_stale_metrics(self):
        path = self.root / "test" / "cases.jsonl"
        original = path.read_text()
        path.write_text(original.replace("private-question", "different"))
        with self.assertRaisesRegex(ValueError, "benchmark"):
            build(self.run, self.day, self.root, self.dest)
        path.write_text(original)
        path = path.parent / self.run / "test0.json"
        path.write_text(path.read_text().replace("private-answer", "wrong"))
        with self.assertRaisesRegex(ValueError, "Scores"):
            build(self.run, self.day, self.root, self.dest)
        self.assertFalse(self.dest.exists())

    def test_reject_incomplete_trial(self):
        path = self.root / "dev" / self.run / "dev0.json"
        path.write_text(json.dumps(json.loads(path.read_text())[1:]))
        with self.assertRaisesRegex(ValueError, "missing trials"):
            build(self.run, self.day, self.root, self.dest)
        self.assertFalse(self.dest.exists())
