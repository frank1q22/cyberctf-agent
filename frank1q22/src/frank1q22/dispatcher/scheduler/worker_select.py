from __future__ import annotations

import random

from frank1q22.dispatcher.config import WorkerConfig


def choose_worker(candidates: list[WorkerConfig], running_counts: dict[str, int]) -> list[WorkerConfig]:
    grouped = sorted(
        candidates,
        key=lambda worker: (
            worker.priority,
            running_counts.get(worker.name, 0),
            random.random(),
        ),
    )
    return grouped


def choose_workers(
    candidates: list[WorkerConfig],
    running_counts: dict[str, int],
    n: int = 1,
) -> list[WorkerConfig]:
    """Return the top-N eligible workers in selection order.

    ``choose_worker`` already orders by priority, current load, then a random
    tiebreak. Best-of-N sampling considers the first ``n`` of that order so the
    scheduler can diversify which worker takes a task instead of always binding
    the single highest-priority one.
    """
    ordered = choose_worker(candidates, running_counts)
    return ordered[: max(1, n)]
