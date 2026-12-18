"""阶段 2 通过真实 HTTP、隔离库、原件和真实 Worker 验收。"""

import pytest

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("case", ["BASE-03", "BASE-05", "BASE-06", "BASE-07"])
def test_business(case):
    from tests.m1 import MANIFEST
    from tests.m2 import observe_case

    actual, _ = observe_case(case)
    wanted = next(row["expect"] for row in MANIFEST["cases"] if row["id"] == case)
    assert actual == wanted


@pytest.mark.parametrize("number", [1, 2, 12])
def test_parsing(number):
    from tests.m2 import observe_parse

    assert observe_parse(number)["passed"] is True
