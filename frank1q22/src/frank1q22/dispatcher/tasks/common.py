from __future__ import annotations

import logging
import re
import time
import uuid
from dataclasses import dataclass

from frank1q22.dispatcher.config import WorkerConfig
from frank1q22.dispatcher.protocol.client import CairnClient
from frank1q22.dispatcher.runtime.cancellation import TaskCancellation
from frank1q22.dispatcher.runtime.containers import ContainerManager
from frank1q22.dispatcher.runtime.heartbeat import HeartbeatLease
from frank1q22.dispatcher.runtime.process import ProcessResult

HEALTHCHECK_COMMUNICATE_GRACE_SECONDS = 10
PROCESS_COMMUNICATE_GRACE_SECONDS = 15
LOG_PREVIEW_LIMIT = 1200
GRAPH_SNAPSHOT_ROOT = "/tmp/frank1q22-prompts"
LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class HealthcheckRun:
    result: ProcessResult
    duration_ms: int


@dataclass(slots=True)
class ConcludeWriteResult:
    status: str
    fact_id: str | None = None


def preview(text: str, limit: int = LOG_PREVIEW_LIMIT) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[:limit] + "..."


def did_timeout(result: ProcessResult) -> bool:
    return not result.cancelled and (result.timed_out or result.returncode in (124, 137))


def cancel_reason(result: ProcessResult, cancellation: TaskCancellation | None = None) -> str | None:
    if result.cancelled:
        return result.cancel_reason or "cancelled"
    if cancellation is not None:
        return cancellation.reason
    return None


def communicate_timeout(timeout_seconds: int, grace_seconds: int = PROCESS_COMMUNICATE_GRACE_SECONDS) -> int:
    return timeout_seconds + grace_seconds


def write_graph_snapshot_reference(
    container_manager: ContainerManager,
    container_name: str,
    graph_yaml: str,
    *,
    phase: str,
) -> str:
    path = f"{GRAPH_SNAPSHOT_ROOT}/{phase}-{uuid.uuid4().hex[:12]}/graph.yaml"
    visible_path = container_manager.write_text_file(container_name, path, graph_yaml)
    return (
        "The graph YAML snapshot is stored in this file inside the current worker environment:\n\n"
        f"{visible_path}\n\n"
        "Before using the graph, read the entire file and treat its contents as the YAML snapshot "
        "for this Graph section."
    )


def run_healthcheck(
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    command: list[str],
    *,
    timeout_seconds: int,
    lease: HeartbeatLease | None = None,
    cancellation: TaskCancellation | None = None,
) -> HealthcheckRun:
    process = container_manager.build_exec_process(
        container_name,
        dict(worker.env),
        command,
        timeout_seconds=timeout_seconds,
    )
    process.start()
    if lease is not None:
        lease.attach_process(process)
    if cancellation is not None:
        cancellation.attach_process(process)
    started = time.perf_counter()
    try:
        result = process.communicate(timeout=communicate_timeout(timeout_seconds, HEALTHCHECK_COMMUNICATE_GRACE_SECONDS))
    finally:
        if lease is not None:
            lease.attach_process(None)
        if cancellation is not None:
            cancellation.attach_process(None)
    duration_ms = int((time.perf_counter() - started) * 1000)
    return HealthcheckRun(result=result, duration_ms=duration_ms)


RESULT_FILE_ROOT = "/tmp/frank1q22-results"
RESULT_FILE_ENV = "FRANK1Q22_RESULT_FILE"
INTENT_WORKSPACE_ROOT = "/tmp/frank1q22-workspace"
INTENT_DIR_ENV = "FRANK1Q22_INTENT_DIR"

_SAFE_SEGMENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def intent_workspace_dir(intent_id: str) -> str:
    """Return a stable per-intent scratch directory inside the worker.

    Concurrent explore tasks share one project container; giving each intent its
    own directory keeps their artifacts (scripts, payloads, dumps referenced by
    the typed ``artifacts`` fact field) from colliding.
    """
    safe = _SAFE_SEGMENT_RE.sub("-", intent_id).strip("-") or "intent"
    return f"{INTENT_WORKSPACE_ROOT}/intent-{safe}"


def allocate_result_file(phase: str) -> str:
    """Return a unique in-worker path the model may write its final JSON to.

    Uniqueness per task avoids reading a stale result left by a prior task in a
    reused container.
    """
    return f"{RESULT_FILE_ROOT}/{phase}-{uuid.uuid4().hex[:12]}/result.json"


def read_result_file(
    container_manager: ContainerManager,
    container_name: str,
    result_file: str | None,
) -> str | None:
    """Return the contract JSON the worker wrote to ``result_file``, if any.

    Workers emit verbose logs to stdout, which makes JSON extraction brittle.
    When the worker writes its final answer to ``result_file`` we read that exact
    file and use it directly (it already is the contract object, so no driver
    stdout extraction is needed). Returns ``None`` when the file is missing or
    empty so callers transparently fall back to stdout parsing.
    """
    if not result_file:
        return None
    try:
        content = container_manager.read_text_file(container_name, result_file)
    except Exception as exc:  # pragma: no cover - defensive
        LOG.debug("result file read errored container=%s path=%s error=%s", container_name, result_file, exc)
        return None
    if content and content.strip():
        LOG.debug("using result file output container=%s path=%s", container_name, result_file)
        return content
    return None


def run_worker_process(
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    argv: list[str],
    *,
    phase: str,
    timeout_seconds: int,
    lease: HeartbeatLease | None = None,
    cancellation: TaskCancellation | None = None,
    extra_env: dict[str, str] | None = None,
) -> ProcessResult:
    LOG.info(
        "starting container exec container=%s worker=%s phase=%s timeout=%ss",
        container_name,
        worker.name,
        phase,
        timeout_seconds,
    )
    env = dict(worker.env)
    if extra_env:
        env.update(extra_env)
    process = container_manager.build_exec_process(
        container_name,
        env,
        argv,
        timeout_seconds=timeout_seconds,
    )
    process.start()
    if lease is not None:
        lease.attach_process(process)
    if cancellation is not None:
        cancellation.attach_process(process)
    try:
        return process.communicate(timeout=communicate_timeout(timeout_seconds))
    finally:
        if lease is not None:
            lease.attach_process(None)
        if cancellation is not None:
            cancellation.attach_process(None)


def project_allows_conclude_fallback(client: CairnClient, project_id: str, *, worker_name: str, intent_id: str) -> bool:
    project = client.get_project(project_id)
    if project.project.status == "active":
        return True
    LOG.info(
        "skip conclude fallback because project is no longer active project=%s intent=%s worker=%s status=%s",
        project_id,
        intent_id,
        worker_name,
        project.project.status,
    )
    return False


def best_effort_release_reason(client: CairnClient, project_id: str, worker_name: str) -> None:
    response = client.release_reason(project_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "reason release failed project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released reason project=%s worker=%s", project_id, worker_name)
    else:
        LOG.info(
            "reason release skipped project=%s worker=%s status=%s",
            project_id,
            worker_name,
            response.status_code,
        )


def write_conclude_result(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
    fact_type: str | None = None,
    artifacts: list[str] | None = None,
    verified: bool = False,
) -> str:
    return write_conclude_result_with_fact_id(
        client,
        project_id,
        intent_id,
        worker_name,
        description,
        source=source,
        phase_ms=phase_ms,
        total_ms=total_ms,
        fact_type=fact_type,
        artifacts=artifacts,
        verified=verified,
    ).status


def write_conclude_result_with_fact_id(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    description: str,
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
    fact_type: str | None = None,
    artifacts: list[str] | None = None,
    verified: bool = False,
) -> ConcludeWriteResult:
    response = client.conclude(
        project_id,
        intent_id,
        worker_name,
        description,
        fact_type=fact_type,
        artifacts=artifacts,
        verified=verified,
    )
    if response.ok:
        fact_id: str | None = None
        if isinstance(response.data, dict):
            fact = response.data.get("fact")
            if isinstance(fact, dict):
                candidate = fact.get("id")
                if isinstance(candidate, str) and candidate:
                    fact_id = candidate
        if total_ms is None:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
            )
        else:
            LOG.info(
                "intent concluded project=%s intent=%s worker=%s source=%s phase_ms=%s total_ms=%s",
                project_id,
                intent_id,
                worker_name,
                source,
                phase_ms,
                total_ms,
            )
        return ConcludeWriteResult(status="success", fact_id=fact_id)
    if response.status_code == 403:
        LOG.info(
            "project became inactive during conclude project=%s intent=%s worker=%s",
            project_id,
            intent_id,
            worker_name,
        )
    else:
        LOG.warning(
            "conclude write failed project=%s intent=%s worker=%s status=%s body=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
            response.text,
        )
    best_effort_release(client, project_id, intent_id, worker_name)
    return ConcludeWriteResult(status="failed", fact_id=None)


def best_effort_release(client: CairnClient, project_id: str, intent_id: str, worker_name: str) -> None:
    response = client.release(project_id, intent_id, worker_name)
    if not response.ok and response.status_code not in (403, 409):
        LOG.warning(
            "release failed project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )
    elif response.ok:
        LOG.info("released intent project=%s intent=%s worker=%s", project_id, intent_id, worker_name)
    else:
        LOG.info(
            "release skipped project=%s intent=%s worker=%s status=%s",
            project_id,
            intent_id,
            worker_name,
            response.status_code,
        )
