"""并发问答只能改变调度。身份、时间、题序和每次费用仍然必须独立。"""

from threading import Barrier, Event
from time import sleep

import pytest

from tests.office_parallel import concurrency, dispatch, expand_slots, validated_events


@pytest.mark.parametrize("bad", ["0", "-1", "13", "3.2", "0x08", "", None, True])
def test_invalid_parallelism_cannot_start_a_batch(bad):
    with pytest.raises(ValueError):
        concurrency(bad)


def test_completion_order_is_independent_from_question_order():
    first = Barrier(3, timeout=3)
    seen = []

    def ask(lane, q):
        if q < 3:
            first.wait()
        if q == 0:
            sleep(0.06)
        return lane, q

    finished = dispatch(range(8), [1, 2, 3], ask, lambda r: seen.append(r[1]))
    assert [q for _, q in finished] == list(range(8))
    assert seen[0] != 0 and sorted(seen) == list(range(8))
    assert {l for l, _ in finished} == {1, 2, 3}


def test_budget_stop_drains_but_does_not_refill():
    calls = []
    resumed = Event()

    def ask(lane, q):
        calls.append(q)
        if q == 1:
            resumed.wait(2)
        return q

    def pay(q):
        if q == 0:
            resumed.set()
            raise RuntimeError("达到费用观察线")

    with pytest.raises(RuntimeError, match="观察线"):
        dispatch(range(20), [1, 2], ask, pay)
    assert 0 in calls and set(calls) <= {0, 1}


def test_reject_mixed_traces_even_on_the_same_lane():
    events = [{"trace_id": "A"}, {"trace_id": "B"}]
    with pytest.raises(ValueError, match="计量"):
        validated_events(events, "A")
    assert validated_events([{"trace_id": "A", "provider": "deepseek"}], "A") == [
        {"provider": "deepseek"}
    ]


@pytest.mark.parametrize("expected", [None, "", " ", "B"])
def test_normal_response_with_model_usage_must_supply_matching_trace(expected):
    with pytest.raises(ValueError, match="计量"):
        validated_events([{"trace_id": "A"}], expected)
    assert validated_events([], expected) == []


def test_http_failure_without_response_can_still_preserve_a_single_trace():
    calls = [{"trace_id": "A", "operation": "judge_intent"}]
    assert validated_events(calls, None, http_error=True) == [{"operation": "judge_intent"}]
    for bad in (None, "", " ", "B"):
        with pytest.raises(ValueError, match="计量"):
            validated_events([*calls, {"trace_id": bad}], None, http_error=True)


@pytest.mark.integration
def test_widen_only_the_disposable_test_database():
    from backend.testing import live_server

    with live_server() as server:
        expand_slots(server, 8)
        with server.connect() as c:
            assert c.execute("SELECT count(*) FROM chat_slots").fetchone() == (8,)
            assert c.execute("SELECT current_database()").fetchone() == ("myrag_test",)
