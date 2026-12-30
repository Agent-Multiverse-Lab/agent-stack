"""检索指标按真实排名计算，答案判分与召回指标分开汇总。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from backend.services.knowledge_service.evaluation.metrics import EvaluationMetricsCalculator


def test_missing_and_duplicate_chunks_consume_ranks_without_extra_hits():
    chunks = [
        {"chunk_id": "noise", "metadata": {"chunk_id": "a"}},
        {"metadata": {"chunk_id": "a"}},
        {},
        {"chunk_id": "a"},
        {"chunk_id": 42},
    ]

    metrics = EvaluationMetricsCalculator.calculate_retrieval_metrics(chunks, ["a", "42", "a"], k_values=[1, 4, 5])

    assert metrics == pytest.approx({"recall@1": 0, "f1@1": 0, "recall@4": 0.5, "f1@4": 1 / 3, "recall@5": 1, "f1@5": 4 / 7})


def test_unlabelled_query_is_distinct_from_zero_hits():
    calculate = EvaluationMetricsCalculator.calculate_retrieval_metrics
    assert calculate([{"chunk_id": "a"}], [], [10]) == {}
    assert calculate([], ["a"], [10]) == {"recall@10": 0.0, "f1@10": 0.0}


@pytest.mark.parametrize(
    ("retrieval", "answers", "expected"),
    [
        ([{"recall@10": 1.0}], [{"score": 1.0}, {"score": 0.0}], 0.5),
        ([{"recall@10": 1.0}], [{"score": 0.0}], 0.0),
        ([{}, {"recall@1": 0.2}, {"recall@10": 0.5}, {"recall@10": 0.0}], [], 0.25),
        ([{"recall@1": 1.0}], [], None),
        ([], [], None),
    ],
)
def test_answer_scores_take_priority_over_available_recall_at_ten(retrieval, answers, expected):
    assert EvaluationMetricsCalculator.calculate_overall_score(retrieval, answers) == expected


@pytest.mark.parametrize(("answer", "gold", "reason"), [("", "杭州", "未生成答案"), ("杭州", "", "无参考答案")])
def test_incomplete_answers_do_not_call_the_judge(answer, gold, reason):
    judge = AsyncMock()
    result = asyncio.run(EvaluationMetricsCalculator.calculate_answer_metrics("地点", answer, gold, judge))
    assert result == {"score": 0.0, "reasoning": reason}
    judge.ainvoke.assert_not_awaited()


def test_judge_distinguishes_disabled_failed_and_fenced_response():
    calculate = EvaluationMetricsCalculator.calculate_answer_metrics
    judge = AsyncMock()
    judge.ainvoke.side_effect = [TimeoutError(), SimpleNamespace(content='```json\n{"score": 1, "reasoning": "一致"}\n```')]

    assert asyncio.run(calculate("地点", "杭州", "杭州")) == {}
    assert asyncio.run(calculate("地点", "杭州", "杭州", judge)) == {"score": 0.0, "reasoning": "评判失败"}
    assert asyncio.run(calculate("地点", "杭州", "杭州", judge)) == {"score": 1.0, "reasoning": "一致"}
