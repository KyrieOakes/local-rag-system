"""反例只改临时副本或内存标注，不写入冻结文件。"""

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from evaluation.parse import check


def sample(number):
    data = json.loads((check.ROOT / "manifest.json").read_text(encoding="utf-8"))
    case = data["cases"][number - 1]
    return check.ROOT / case["path"], case["expect"]


class ParseCorpusTests(unittest.TestCase):
    def test_frozen_set(self):
        check.validate()

    def test_missing_file_and_modified_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for meta in ("manifest.json", "sha256.json"):
                shutil.copyfile(check.ROOT / meta, root / meta)
            shutil.copytree(check.ROOT / "fixtures", root / "fixtures")
            path = root / "fixtures/PARSE-02.txt"
            path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n"))
            with self.assertRaisesRegex(ValueError, "PARSE-02"):
                check.read_frozen(root)
            summary_path = root / "sha256.json"
            original = summary_path.read_bytes()
            modified = json.loads(original)
            modified["fixtures/PARSE-02.txt"] = hashlib.sha256(path.read_bytes()).hexdigest()
            summary_path.write_text(json.dumps(modified), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "摘要清单"):
                check.read_frozen(root)
            summary_path.write_bytes(original)
            path.rename(root / path.name)
            with self.assertRaisesRegex(ValueError, "PARSE-02"):
                check.read_frozen(root)

    def test_comment_is_not_a_heading(self):
        path, spec = sample(1)
        spec["headings"].insert(3, {"line": 11, "level": 1, "text": "保留已成功的文件"})
        with self.assertRaisesRegex(ValueError, "标题"):
            check.markdown(path, spec)

    def test_mixed_page_requires_original_screenshot_position(self):
        path, spec = sample(5)
        spec["pages"][2]["image"]["bbox"][1] = 0.55
        with self.assertRaisesRegex(ValueError, "截图位置"):
            check.pdf(path, spec)

    def test_word_image_in_wrong_paragraph(self):
        path, spec = sample(8)
        spec["blocks"][4]["paragraph"] = 3
        with self.assertRaisesRegex(ValueError, "段落"):
            check.word(path, spec)

    def test_skewed_text_requires_original_coordinates(self):
        path, spec = sample(9)
        spec["anchor"]["bbox"] = [0.01, 0.01, 0.15, 0.05]
        with self.assertRaisesRegex(ValueError, "定位框"):
            check.picture(path, spec)

    def test_reordered_pages_are_detected(self):
        path, spec = sample(11)
        ids = spec["page_ids"]
        ids[40], ids[41] = ids[41], ids[40]
        with self.assertRaisesRegex(ValueError, "41"):
            check.pdf(path, spec)

    def test_corruption_cannot_be_labeled_success(self):
        path, spec = sample(12)
        spec["files"]["08.txt"] = "已签收"
        with self.assertRaisesRegex(ValueError, "损坏文件"):
            check.batch(path, spec)
