"""上传对照的正确性约束，无时间阈值。"""

import pytest

from tests.e0 import fault_checks, measure_batch

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("workers", [1, 3])
def test_partial_failure_and_reuse(workers):
    from backend.testing import live_server

    with live_server() as server:
        result = measure_batch(server, workers)
    assert result["extra_versions"] == 0


def test_interrupted_retry_and_concurrent_replacement():
    from backend.testing import live_server

    with live_server() as server:
        fault_checks(server)
