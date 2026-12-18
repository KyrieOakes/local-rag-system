"""M1 真实 HTTP 验收。每一题使用全新服务、数据库模式及临时原件目录。"""

import json
from pathlib import Path

import pytest

MANIFEST = Path(__file__).parent / "baseline" / "manifest.json"
CASES = [
    case for case in json.loads(MANIFEST.read_text(encoding="utf-8"))["cases"] if case["phase"] == 1
]


@pytest.mark.integration
@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_m1_http(case):
    from backend.testing import live_server
    from tests.m1 import observe

    with live_server() as server:
        observed, _ = observe(server, case["id"])

    # 只有测试进程在实测完成后比对预期。导出命令还会运行完整的冻结检查器。
    for field, expected in case["expect"].items():
        actual = observed[field]
        assert type(actual) is type(expected)
        if isinstance(expected, list):
            assert sorted(actual) == sorted(expected)
        else:
            assert actual == expected
