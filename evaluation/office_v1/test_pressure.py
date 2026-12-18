"""独立压力库的反例。只用虚构微型数据，绝不写入基准。"""

import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import pressure as p


def _row(name):
    return {
        "doc_id": name, "version_id": name + "-v1", "active": True,
        "space_id": "team_a", "split": "dev", "processing_mode": "local",
        "project": "练习", "uploaded_by": "u1", "uploaded_at": "2026-04-01T10:00:00+08:00",
    }


class PressureTests(unittest.TestCase):
    def test_nested_versions(self):
        a, b, c = map(_row, "abc")
        p._verify_chain({1: [a], 3: [a, b, c]})
        for invalid in (
            [b, a, c], [a, b], [a, b, a],
            [dict(a, version_id="a-v2"), b, c],
            [a, b, dict(c, space_id="team_x")],
            [a, b, dict(c, uploaded_by="u2")],
            [a, b, dict(c, active=False)],
            [a, b, dict(c, processing_mode="cloud")],
            [a, b, dict(c, version_id=b["version_id"])],
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                p._verify_chain({1: [a], 3: invalid})

    def setUp(self):
        self.q = {"id": "练习一", "scope": {"project": "练习"}, "question": "风带破了怎么处理？",
                  "space_id": "team_a", "user_id": "u1", "split": "dev", "eval_tracks": ["retrieval"],
                  "now": "2026-12-16T12:00:00+08:00"}
        self.key = p.Target("练习一", ("风带", "飘带", "WT-809"), "展架清洁无关风向标的维修。")
        self.quote = "换掉布条，挂上临时标记。"
        self.text = "现场说明\r\n" + self.quote + "\n"
        first = self.text.index(self.quote)
        a = {"doc_id": "a", "version_id": "a-v1", "start_char": first, "end_char": first + len(self.quote),
             "start_line": 2, "end_line": 2, "quote": self.quote}
        self.alt = dict(a, doc_id="b", version_id="b-v1")
        self.g = {"id": "练习一", "expected_action": "answer", "expected_doc_ids": ["a", "b"],
                  "evidence_groups": [{"group_id": "g", "alternatives": [a, self.alt]}]}
        self.rows = {name: _row(name) for name in "ab"}
        self.texts = {name: self.text for name in "ab"}

    def audit(self, additions=()):
        return p._audit_target(self.key, self.q, self.g, self.rows, self.texts, additions)

    def test_missing_alternative(self):
        self.audit()
        del self.rows["b"]
        with self.assertRaises(ValueError):
            self.audit()

    def test_invalid_target_or_reference(self):
        for changed, field, value in (
            (self.q, "scope", {"project": "隔壁"}),
            (self.q, "user_id", "u2"),
            (self.q, "eval_tracks", ["answer"]),
            (self.g, "expected_action", "abstain"),
            (self.g, "expected_doc_ids", ["a"]),
            (self.g, "evidence_groups", []),
            (self.alt, "version_id", "b-v0"),
            (self.alt, "start_char", self.alt["start_char"] - 1),
            (self.alt, "end_line", 1),
            (self.rows["b"], "active", False),
            (self.rows["b"], "space_id", "team_x"),
        ):
            with self.subTest(field=field), patch.dict(changed, {field: value}), self.assertRaises(ValueError):
                self.audit()

    def test_no_new_evidence_or_reserved_subject(self):
        # 这里传给 _audit_target 的是预先标准化过的增量，不接受匹配大小写或标点差异的偷渡。
        self.audit([p._norm("展架积灰，换了一块干布。")])
        for fragment in (self.quote, "新到的飘带只在周五用", "检查风 带", "ｗｔ８０９"):
            with self.subTest(fragment=fragment), self.assertRaises(ValueError):
                self.audit([p._norm(fragment)])
        self.key = p.Target("练习一", ("无关线索",), "错误绑定的排除词。")
        with self.assertRaises(ValueError):
            self.audit()

    def test_boilerplate(self):
        body = "在六楼更衣间盘点了备用的线轴，发现棉线受潮，移到柜外通风。接班人要量一量门框宽度，再决定用哪只箱子转运。"
        other = "现场把花坛的水管拉到桥洞外检查，滤网下有碎石。清掉石头后，拿最末一排喷头试过一次，水柱已经越过黄线。"
        p._distinct([body, other])
        for item in ("一笔", body, body + "编号456", body.replace("线轴", "麻绳").replace("箱子", "盒子")):
            with self.subTest(item=item), self.assertRaises(ValueError):
                p._distinct([body, item])

    def test_visible_topic_overlap_each_increment(self):
        cue = p.Target("练习一", ("风带",), "展架清洁无关风向标维修。", ("布条", "标记"))
        data = [["擦架子的布条"], ["路牌标记", "桌上布条"]]
        self.assertEqual(p._overlap(cue, self.q, self.g, data, "练习"), [1, 2])
        with self.assertRaises(ValueError):
            p._overlap(cue, self.q, self.g, data + [["清洁工具"]], "练习")
        with self.assertRaises(ValueError):
            p._overlap(cue, self.q, self.g, data, "标记")

    def test_import_whitelist(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as name:
            folder = Path(name)
            src = folder / "dev" / "corpus" / "练习" / "例子.md"
            src.parent.mkdir(parents=True)
            src.write_bytes(self.text.encode("utf-8-sig"))
            doc = dict(_row("a"), path="dev/corpus/练习/例子.md",
                       sha256=hashlib.sha256(src.read_bytes()).hexdigest())
            self.assertEqual(p._read_corpus(folder, doc), self.text)
            (src.parent / "链接.md").symlink_to(src.name)
            for path in ("dev/corpus/练习/链接.md", "dev/corpus/练习/../练习/例子.md",
                         "dev/gold.jsonl", "/absolute/例子.md", "holdout/corpus/练习/例子.md"):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    p._read_corpus(folder, dict(doc, path=path))
            with self.assertRaises(ValueError):
                p._read_corpus(folder, dict(doc, sha256="0" * 64))
            (folder / "scale").mkdir()
            with self.assertRaises(ValueError):
                p.build(folder)

    def test_round_trip_isolated_scale(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as name:
            root = Path(name)
            source = root / "source"
            (source / "demo").mkdir(parents=True)
            (source / "demo" / "plan.txt").write_text("练习|展厅\nA|周墨|布展\n", encoding="utf-8")
            data = source / "pressure"
            data.mkdir()
            (data / "demo-targets.txt").write_text("1|风带,飘带|布条|展架清洁无关风向标的维修。\n", encoding="utf-8")
            draft = data / "demo.txt"
            draft.write_text("展架积灰|北门旧架顶上的灰一直往下掉，下午移走样机再清洁。最后一格位子偏高，班组拿竹杆缠布条才够到。\n", encoding="utf-8")
            path = "dev/corpus/练习/一.md"
            (root / path).parent.mkdir(parents=True)
            (root / path).write_bytes(self.text.encode())
            doc = dict(_row("a"), path=path, relative_path="练习/一.md",
                       char_count=len(self.text), sha256=p.sha(root / path))
            p.write_rows(root / "dev" / "documents.jsonl", [doc])
            qid = p.code("Q", "demo", 1)
            p.write_rows(root / "dev" / "questions.jsonl", [dict(self.q, id=qid, task="single")])
            self.g["evidence_groups"][0]["alternatives"].pop()
            self.g["expected_doc_ids"] = ["a"]
            p.write_rows(root / "dev" / "gold.jsonl", [dict(self.g, id=qid)])
            with patch.multiple(p, SOURCE=source, UNITS=("demo",), PER_PROJECT=1, SIZES=(1, 2)):
                p.build(root)
                self.assertEqual(p.validate(root)["scoped_question_document_pairs"], {"1": 1, "2": 2})
                target = root / "scale" / "2" / "documents.jsonl"
                extra = root / p.read_rows(target)[1]["path"]
                for f in (target, extra, root / "scale" / "selection.jsonl", root / "scale" / "manifest.json", draft):
                    original = f.read_bytes()
                    f.write_bytes(original.replace("北门".encode(), "风带".encode()) if f == draft else b"{}\n")
                    with self.subTest(file=f.name), self.assertRaises(ValueError):
                        p.validate(root)
                    f.write_bytes(original)


class DocumentRelevance(unittest.TestCase):
    def test_every_increment_has_own_project_overlap(self):
        hooks = {'练习': {'风铃', '支架'}, '展台': {'印章'}}
        self.assertEqual(p._check_note_links([('练习', '竹制风铃'), ('展台', '印章柜')], hooks), 2)
        for note in [('练习', '外组印章'), ('展台', '闲置的凳子')]:
            with self.assertRaisesRegex(ValueError, '无本项目干扰词'):
                p._check_note_links([note], hooks)


if __name__ == "__main__":
    unittest.main()
