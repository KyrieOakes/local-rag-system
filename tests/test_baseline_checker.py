"""冻结检查器的离线自检。反例只写入临时目录，不产生业务实测结果。"""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BASELINE = Path(__file__).parent / "baseline"
CHECKER = BASELINE / "check.py"
AUDIT_FAILURE = "BASE-14 未通过 缺少已通过的语义核对及说明"


class BaselineCheckerTests(unittest.TestCase):
    def test_frozen_baseline(self):
        # 检查器自身不受 sha256.json 保护。独立钉住 M0 初始报告中的两个摘要。
        for path, digest in (
            (CHECKER, "1fb8b15057c0332c90e39e135045bae1c166ffd2ea155fad2363c194cb2f57b1"),
            (
                BASELINE / "sha256.json",
                "912e1da5651a2a34d155e6d45797b81372be80b61b9c03388f923f9c7c71595a",
            ),
        ):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), digest, path.name)
        result = subprocess.run(
            [sys.executable, str(CHECKER)], capture_output=True, text=True, check=True
        )
        self.assertIn("8 份资料，24 个场景", result.stdout)
        self.assertIn("未执行应用", result.stdout)

    def assert_rejected(self, phase, observations, diagnostic):
        invalid = {"version": "baseline-v1", "observations": observations}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "negative.json"
            path.write_text(json.dumps(invalid), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(CHECKER), "--phase", str(phase), "--results", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        # 其余漏项也会导致退出码 1，所以必须匹配目标用例的完整报错。
        self.assertIn(diagnostic, result.stdout.splitlines())

    def test_missing_observation(self):
        self.assert_rejected(1, {}, "BASE-01 未通过 缺少实测记录")

    def test_incorrect_source(self):
        quote = (BASELINE / "fixtures/B.md").read_text(encoding="utf-8").splitlines()[2]
        wrong = {"source_ids": ["A"], "version": "B1", "line": 3, "quote": quote}
        self.assert_rejected(2, {"BASE-05": wrong}, "BASE-05 未通过 source_ids")

    def test_missing_semantic_audit(self):
        row = {"route": "knowledge", "source_ids": ["D"]}
        self.assert_rejected(4, {"BASE-14": row}, AUDIT_FAILURE)

    def test_blank_semantic_audit_note(self):
        row = {"route": "knowledge", "source_ids": ["D"], "audit_passed": True, "audit_note": "  "}
        self.assert_rejected(4, {"BASE-14": row}, AUDIT_FAILURE)
