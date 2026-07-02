from __future__ import annotations

import unittest

from frank1q22.dispatcher.config import WorkerConfig
from frank1q22.dispatcher.contracts import extract_reason_plan
from frank1q22.dispatcher.scheduler.worker_select import choose_workers


class ExtractReasonPlanTests(unittest.TestCase):
    def test_plan_from_wrapped_payload(self) -> None:
        plan = extract_reason_plan(
            {"accepted": True, "data": {"plan": "  先枚举服务  ", "intents": []}}
        )
        self.assertEqual(plan, "先枚举服务")

    def test_plan_from_bare_payload(self) -> None:
        self.assertEqual(extract_reason_plan({"plan": "策略", "intents": []}), "策略")

    def test_missing_plan_returns_none(self) -> None:
        self.assertIsNone(extract_reason_plan({"accepted": True, "data": {"intents": []}}))

    def test_blank_plan_returns_none(self) -> None:
        self.assertIsNone(extract_reason_plan({"data": {"plan": "   "}}))

    def test_non_dict_is_safe(self) -> None:
        self.assertIsNone(extract_reason_plan(["not", "a", "dict"]))  # type: ignore[arg-type]


def _worker(name: str, priority: int) -> WorkerConfig:
    return WorkerConfig(
        name=name,
        type="mock",
        task_types=["explore"],
        max_running=2,
        priority=priority,
        env={},
    )


class ChooseWorkersTests(unittest.TestCase):
    def test_n1_returns_single_highest_priority(self) -> None:
        candidates = [_worker("a", 1), _worker("b", 0), _worker("c", 2)]
        top = choose_workers(candidates, {}, n=1)
        self.assertEqual(len(top), 1)
        self.assertEqual(top[0].name, "b")

    def test_n_caps_at_pool_size(self) -> None:
        candidates = [_worker("a", 0), _worker("b", 1)]
        top = choose_workers(candidates, {}, n=5)
        self.assertEqual({w.name for w in top}, {"a", "b"})

    def test_zero_or_negative_treated_as_one(self) -> None:
        candidates = [_worker("a", 0), _worker("b", 1)]
        self.assertEqual(len(choose_workers(candidates, {}, n=0)), 1)


if __name__ == "__main__":
    unittest.main()
