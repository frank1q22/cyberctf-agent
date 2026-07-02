"""Lightweight, append-only trace store for dispatcher task spans.

Every dispatched task produces one structured span recording its project,
task type, worker, outcome, and wall-clock duration. Logs are line-oriented
JSON (JSONL) so they can be tailed live and aggregated offline into solve-rate
and cost-per-task reports. This is the data substrate required for A/B
experiments (does auto-prompting help?) and for any future process reward or
budget-governance work; without it the dispatcher only emits free-text logs.

The writer is thread-safe and best-effort: tracing must never crash or block
the scheduler, so all IO errors are swallowed after a single warning.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class TaskSpan:
    project_id: str
    task_type: str
    worker_name: str
    outcome: str
    duration_ms: int
    intent_id: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))


class TraceWriter:
    """Append-only JSONL span writer. Disabled writers are cheap no-ops."""

    def __init__(self, path: Path | None):
        self._path = path
        self._lock = threading.Lock()
        self._disabled = path is None
        self._warned = False
        if path is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:  # pragma: no cover - defensive
                LOG.warning("trace writer disabled, cannot create dir=%s error=%s", path.parent, exc)
                self._disabled = True

    @property
    def enabled(self) -> bool:
        return not self._disabled

    def record(self, span: TaskSpan) -> None:
        if self._disabled or self._path is None:
            return
        line = json.dumps(asdict(span), ensure_ascii=False)
        with self._lock:
            try:
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
            except OSError as exc:  # pragma: no cover - defensive
                if not self._warned:
                    LOG.warning("trace write failed path=%s error=%s (further warnings suppressed)", self._path, exc)
                    self._warned = True


class ProjectBudgetTracker:
    """Tracks per-project task count and wall-clock to enforce a kill switch.

    A project that exceeds ``max_tasks`` dispatched tasks or ``max_seconds``
    of wall-clock since first activity is considered over budget. The
    scheduler then stops dispatching new tasks for it and cancels any running
    ones. ``0`` disables the corresponding limit.
    """

    def __init__(self, max_tasks: int = 0, max_seconds: int = 0):
        self._max_tasks = max(0, max_tasks)
        self._max_seconds = max(0, max_seconds)
        self._task_counts: dict[str, int] = {}
        self._first_seen: dict[str, float] = {}
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self._max_tasks > 0 or self._max_seconds > 0

    def note_dispatch(self, project_id: str) -> None:
        with self._lock:
            self._task_counts[project_id] = self._task_counts.get(project_id, 0) + 1
            self._first_seen.setdefault(project_id, time.monotonic())

    def over_budget(self, project_id: str) -> str | None:
        if not self.active:
            return None
        with self._lock:
            count = self._task_counts.get(project_id, 0)
            first = self._first_seen.get(project_id)
        if self._max_tasks and count >= self._max_tasks:
            return f"tasks={count}>={self._max_tasks}"
        if self._max_seconds and first is not None:
            elapsed = time.monotonic() - first
            if elapsed >= self._max_seconds:
                return f"elapsed={elapsed:.0f}s>={self._max_seconds}s"
        return None

    def forget(self, project_id: str) -> None:
        with self._lock:
            self._task_counts.pop(project_id, None)
            self._first_seen.pop(project_id, None)
