from copy import deepcopy

import pytest

from evaluation.e4 import evaluate, quantile


def sample():
    return {
        "mode": "stream",
        "wait": 10,
        "events": [
            {"seq": i, "event": e, "ms": ms}
            for i, (e, ms) in enumerate(
                [
                    ("accepted", 1),
                    ("progress", 3),
                    ("source", 20),
                    ("source", 30),
                    ("claim", 5100),
                    ("claim", 10100),
                    ("done", 10200),
                ],
                1,
            )
        ],
        "dom": {
            "accepted": 2,
            "progress": 5,
            "source": 24,
            "claim": 5130,
            "second": 10112,
            "done": 10220,
            "cancel": 5,
        },
        "dispatches": 1,
        "error": None,
    }


def test_timing_counts_evidence_not_progress():
    row = sample()
    result = evaluate(row)
    assert not result["errors"] and result["useful_ms"] == 24
    assert quantile([100, 200, 300], 0.95) == 300
    assert quantile([], 0.95) is None


@pytest.mark.parametrize(
    "fault", ["duplicate", "flushed", "dom_late", "no_progress", "absent", "disconnected"]
)
def test_invalid_measurements_cannot_pass(fault):
    row = deepcopy(sample())
    if fault == "duplicate":
        row["events"][1]["seq"] = 1
    elif fault == "flushed":
        for frame in row["events"]:
            frame["ms"] = 10200
    elif fault == "dom_late":
        row["dom"]["claim"] = 10220
    elif fault == "no_progress":
        row["dom"].pop("progress")
    elif fault == "absent":
        row["dom"].pop("source")
    else:
        row["events"].pop()
    assert evaluate(row)["errors"]
