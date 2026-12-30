import pytest

from test.support.load_metrics import matrix, summarize


def test_capacity_counts_failures_in_rate_only():
    rows = [{"queue_ms": i, "first_ms": 2 * i, "total_ms": 3 * i} for i in range(20, 0, -1)]
    stats = summarize(rows + [{"error": "timeout"}], 4)
    assert stats["requests"] == 21 and stats["completed_per_second"] == 5
    assert stats["errors"] == 1 and stats["error_rate"] == 1 / 21
    assert stats["queue_ms"] == {"p50": 10, "p95": 19}
    assert stats["total_ms"]["p95"] == 57
    assert summarize([{"error": "timeout"}], 1)["first_ms"]["p95"] is None


def test_capacity_plan_is_bounded():
    assert matrix({"PERF_WORKERS": "1,2,2", "PERF_USERS": "3"}) == [(1, 3, 2), (2, 3, 2)]
    for env in ({"PERF_WORKERS": "0"}, {"PERF_USERS": "-1"}, {"PERF_USERS": "16", "PERF_ROUNDS": "20"}):
        with pytest.raises(ValueError):
            matrix(env)
