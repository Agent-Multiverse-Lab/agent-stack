"""固定模型回放的负载参数和采样统计。"""

from collections import Counter
from itertools import product
from math import ceil


def matrix(env):
    def values(name, default, limit):
        items = list(dict.fromkeys(int(n) for n in env.get(name, default).split(",")))
        if any(not 1 <= n <= limit for n in items):
            raise ValueError(f"{name} 取值范围为 1 到 {limit}")
        return items

    plan = list(product(values("PERF_WORKERS", "1,2", 4), values("PERF_USERS", "1,3", 16), values("PERF_ROUNDS", "2", 20)))
    if sum(users * rounds for _, users, rounds in plan) > 500:
        raise ValueError("单批次最多采集 500 次请求")
    return plan


def summarize(samples, seconds):
    if not samples or seconds <= 0:
        raise ValueError("缺少有效采样窗口")
    errors = Counter(row["error"] for row in samples if "error" in row)
    valid = [row for row in samples if "error" not in row]
    result = {
        "requests": len(samples), "errors": errors.total(), "error_types": dict(errors),
        "error_rate": errors.total() / len(samples), "elapsed_s": round(seconds, 4),
        "completed_per_second": round(len(valid) / seconds, 4),
    }
    for key in ("queue_ms", "first_ms", "total_ms"):
        values = sorted(row[key] for row in valid)
        result[key] = {
            f"p{q}": round(values[ceil(len(values) * q / 100) - 1], 2) if values else None
            for q in (50, 95)
        }
    return result
