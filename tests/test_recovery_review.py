import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from evaluation.review_recovery_answers import grades, paired, review


class AnswerReviewTests(unittest.TestCase):
    def test_bad_grades_cannot_silently_drop_a_case(self):
        self.assertEqual(grades("[[1,0,3]]", 1), [[1, 0, 3]])
        for raw in ("[]", "[[true,0,3]]", "[[1,1,6]]", "[[1,1]]", "{}"):
            with self.assertRaises(ValueError):
                grades(raw, 1)

    def test_review_is_paired_blinded_and_cached_by_input(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        runs = ["old-build", "new-build"]
        (root / "cases.jsonl").write_text(json.dumps(dict(case_id="dev01", question="哪种方案？")))
        for run in runs:
            folder = root / run
            folder.mkdir()
            (folder / "config.json").write_text(json.dumps(dict(dataset="same")))
            row = dict(case_id="dev01", arm="E+", selected=None, actions=["ANSWER"],
                       answer="分批查询。", refs=[dict(quote="分批查询")])
            (folder / "dev01.json").write_text(json.dumps([row]))
        model = Mock()
        model.invoke.side_effect = [Mock(content=""), Mock(content="[[1,1,5],[1,1,4]]")]
        with patch("builtins.print"):
            for _ in range(2):
                review(root, runs, model)
        # The empty response must be retried, then the completed pair reused.
        self.assertEqual(model.invoke.call_count, 2)
        payload = model.invoke.call_args.args[0][-1].content
        self.assertNotIn("old-build", payload)
        self.assertNotIn("new-build", payload)
        self.assertEqual(len(json.loads(payload)), 2)
        row["actions"] = ["INSUFFICIENT"]
        (folder / "dev01.json").write_text(json.dumps([row]))
        self.assertEqual(list(paired(root, runs)), [])
        (folder / "config.json").write_text(json.dumps(dict(dataset="changed")))
        with self.assertRaises(ValueError):
            list(paired(root, runs))
