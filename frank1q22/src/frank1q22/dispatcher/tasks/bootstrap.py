from __future__ import annotations

import logging
import time
import uuid

from frank1q22.dispatcher.config import DispatchConfig, WorkerConfig
from frank1q22.dispatcher.contracts import (
    parse_json_output,
    validate_bootstrap_execute_payload,
)
from frank1q22.dispatcher.prompting import format_hints, load_prompt, render_prompt
from frank1q22.dispatcher.protocol.client import CairnClient
from frank1q22.dispatcher.runtime.cancellation import TaskCancellation
from frank1q22.dispatcher.runtime.containers import ContainerManager
from frank1q22.dispatcher.runtime.heartbeat import HeartbeatLease
from frank1q22.dispatcher.tasks.common import (
    INTENT_DIR_ENV,
    RESULT_FILE_ENV,
    allocate_result_file,
    best_effort_release,
    cancel_reason,
    did_timeout,
    intent_workspace_dir,
    project_allows_conclude_fallback,
    preview,
    read_result_file,
    run_healthcheck,
    run_worker_process,
    write_conclude_result_with_fact_id,
)
from frank1q22.dispatcher.workers.registry import get_driver
from frank1q22.server.models import Intent, ProjectDetail

LOG = logging.getLogger(__name__)


def run_bootstrap_task(
    config: DispatchConfig,
    client: CairnClient,
    container_manager: ContainerManager,
    project: ProjectDetail,
    intent: Intent,
    worker: WorkerConfig,
    cancellation: TaskCancellation,
) -> str:
    driver = get_driver(worker.type)
    task_started = time.perf_counter()
    task_id = uuid.uuid4().hex[:12]
    container_name: str | None = None
    healthcheck_timeout = config.runtime.healthcheck_timeout
    lease = HeartbeatLease.for_intent(client, project.project.id, intent.id, worker.name, config.runtime.interval)
    lease.start()
    try:
        container_name = container_manager.acquire_container(project.project.id, task_id)

        LOG.info(
            "starting container exec project=%s intent=%s worker=%s phase=bootstrap_healthcheck timeout=%ss",
            project.project.id,
            intent.id,
            worker.name,
            healthcheck_timeout,
        )
        healthcheck = run_healthcheck(
            container_manager,
            container_name,
            worker,
            driver.build_healthcheck(worker),
            timeout_seconds=healthcheck_timeout,
            lease=lease,
            cancellation=cancellation,
        )
        cancelled = cancel_reason(healthcheck.result, cancellation)
        if cancelled is not None:
            LOG.info(
                "bootstrap cancelled during healthcheck project=%s intent=%s worker=%s reason=%s",
                project.project.id,
                intent.id,
                worker.name,
                cancelled,
            )
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return "cancelled"
        if lease.failure is not None:
            LOG.warning(
                "heartbeat lost during bootstrap healthcheck project=%s intent=%s worker=%s status=%s",
                project.project.id,
                intent.id,
                worker.name,
                lease.failure.status_code,
            )
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return "failed"
        if healthcheck.result.returncode != 0:
            LOG.warning(
                "worker unhealthy project=%s intent=%s worker=%s healthcheck_ms=%s stderr=%s",
                project.project.id,
                intent.id,
                worker.name,
                healthcheck.duration_ms,
                preview(healthcheck.result.stderr),
            )
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return "unhealthy"

        prompt = render_prompt(
            load_prompt(config.runtime.prompt_group, "bootstrap.md"),
            _bootstrap_prompt_replacements(project),
        )

        session = driver.prepare_session()
        execute = driver.build_execute(worker, prompt, session)
        session = execute.session
        result_file = allocate_result_file("bootstrap")
        intent_dir = intent_workspace_dir(intent.id)
        execute_started = time.perf_counter()
        first = run_worker_process(
            container_manager,
            container_name,
            worker,
            execute.argv,
            phase="bootstrap",
            timeout_seconds=config.tasks.bootstrap.timeout,
            lease=lease,
            cancellation=cancellation,
            extra_env={RESULT_FILE_ENV: result_file, INTENT_DIR_ENV: intent_dir},
        )
        execute_ms = int((time.perf_counter() - execute_started) * 1000)
        session = driver.extract_session(session, first.stdout, first.stderr)
        cancelled = cancel_reason(first, cancellation)
        if cancelled is not None:
            LOG.info(
                "bootstrap cancelled project=%s intent=%s worker=%s reason=%s execute_ms=%s",
                project.project.id,
                intent.id,
                worker.name,
                cancelled,
                execute_ms,
            )
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return "cancelled"
        if lease.failure is not None:
            LOG.warning(
                "heartbeat lost during bootstrap project=%s intent=%s worker=%s status=%s execute_ms=%s",
                project.project.id,
                intent.id,
                worker.name,
                lease.failure.status_code,
                execute_ms,
            )
            best_effort_release(client, project.project.id, intent.id, worker.name)
            return "failed"
        if not did_timeout(first) and first.returncode == 0:
            try:
                model_output = read_result_file(container_manager, container_name, result_file)
                if model_output is None:
                    model_output = driver.extract_response_text(first.stdout, first.stderr)
                payload = parse_json_output(model_output)
                kind, data = validate_bootstrap_execute_payload(payload)
            except Exception as exc:
                LOG.warning(
                    "bootstrap parse failed project=%s intent=%s worker=%s error=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    exc,
                    execute_ms,
                    int((time.perf_counter() - task_started) * 1000),
                    preview(first.stdout),
                    preview(first.stderr),
                )
                return _try_conclude_fallback(
                    config,
                    client,
                    container_manager,
                    container_name,
                    worker,
                    driver,
                    project,
                    intent,
                    session,
                    lease,
                    cancellation,
                )
            if kind == "rejected":
                LOG.warning(
                    "bootstrap rejected project=%s intent=%s worker=%s execute_ms=%s total_ms=%s stdout_preview=%s",
                    project.project.id,
                    intent.id,
                    worker.name,
                    execute_ms,
                    int((time.perf_counter() - task_started) * 1000),
                    preview(first.stdout),
                )
                best_effort_release(client, project.project.id, intent.id, worker.name)
                return "rejected"
            if kind == "fact":
                return _write_bootstrap_fact_result(
                    client,
                    project.project.id,
                    intent.id,
                    worker.name,
                    data["fact_description"],
                    data.get("attack_path", []),
                    source="bootstrap",
                    phase_ms=execute_ms,
                    total_ms=int((time.perf_counter() - task_started) * 1000),
                )
            return _write_bootstrap_complete_result(
                client,
                project.project.id,
                intent.id,
                worker.name,
                data["fact_description"],
                data["complete_description"],
                data.get("attack_path", []),
                source="bootstrap",
                phase_ms=execute_ms,
                total_ms=int((time.perf_counter() - task_started) * 1000),
            )
        if did_timeout(first):
            LOG.warning(
                "bootstrap timed out project=%s intent=%s worker=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
                project.project.id,
                intent.id,
                worker.name,
                execute_ms,
                int((time.perf_counter() - task_started) * 1000),
                preview(first.stdout),
                preview(first.stderr),
            )
            return _try_conclude_fallback(
                config,
                client,
                container_manager,
                container_name,
                worker,
                driver,
                project,
                intent,
                session,
                lease,
                cancellation,
            )
        LOG.warning(
            "bootstrap command failed project=%s intent=%s worker=%s code=%s execute_ms=%s total_ms=%s stdout_preview=%s stderr_preview=%s",
            project.project.id,
            intent.id,
            worker.name,
            first.returncode,
            execute_ms,
            int((time.perf_counter() - task_started) * 1000),
            preview(first.stdout),
            preview(first.stderr),
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    except Exception:
        LOG.exception("bootstrap task crashed project=%s intent=%s worker=%s", project.project.id, intent.id, worker.name)
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    finally:
        lease.stop()
        if container_name is not None:
            container_manager.release_container(container_name)


def _try_conclude_fallback(
    config: DispatchConfig,
    client: CairnClient,
    container_manager: ContainerManager,
    container_name: str,
    worker: WorkerConfig,
    driver,
    project: ProjectDetail,
    intent: Intent,
    session: str | None,
    lease: HeartbeatLease,
    cancellation: TaskCancellation,
) -> str:
    if not driver.supports_conclude() or not session:
        LOG.info(
            "bootstrap conclude fallback unavailable project=%s intent=%s worker=%s supports_conclude=%s has_session=%s",
            project.project.id,
            intent.id,
            worker.name,
            driver.supports_conclude(),
            bool(session),
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    if lease.failure is not None:
        LOG.warning(
            "bootstrap conclude fallback skipped because heartbeat already lost project=%s intent=%s worker=%s",
            project.project.id,
            intent.id,
            worker.name,
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    if cancellation.is_cancelled:
        LOG.info(
            "bootstrap conclude fallback skipped because task was cancelled project=%s intent=%s worker=%s reason=%s",
            project.project.id,
            intent.id,
            worker.name,
            cancellation.reason,
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "cancelled"

    if not project_allows_conclude_fallback(
        client,
        project.project.id,
        worker_name=worker.name,
        intent_id=intent.id,
    ):
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"

    container_name = container_manager.ensure_phase_container(project.project.id, container_name)

    prompt = render_prompt(
        load_prompt(config.runtime.prompt_group, "bootstrap_conclude.md"),
        _bootstrap_prompt_replacements(project),
    )
    conclude_argv = driver.build_conclude(worker, prompt, session)
    LOG.info("starting bootstrap conclude fallback project=%s intent=%s worker=%s", project.project.id, intent.id, worker.name)
    result_file = allocate_result_file("bootstrap_conclude")
    conclude_started = time.perf_counter()
    result = run_worker_process(
        container_manager,
        container_name,
        worker,
        conclude_argv,
        phase="bootstrap_conclude",
        timeout_seconds=config.tasks.bootstrap.conclude_timeout,
        lease=lease,
        cancellation=cancellation,
        extra_env={RESULT_FILE_ENV: result_file, INTENT_DIR_ENV: intent_workspace_dir(intent.id)},
    )
    conclude_ms = int((time.perf_counter() - conclude_started) * 1000)
    cancelled = cancel_reason(result, cancellation)
    if cancelled is not None:
        LOG.info(
            "bootstrap conclude cancelled project=%s intent=%s worker=%s reason=%s conclude_ms=%s",
            project.project.id,
            intent.id,
            worker.name,
            cancelled,
            conclude_ms,
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "cancelled"
    if lease.failure is not None:
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    if result.timed_out or result.returncode != 0:
        LOG.warning(
            "bootstrap conclude failed project=%s intent=%s worker=%s code=%s timed_out=%s conclude_ms=%s stdout_preview=%s stderr_preview=%s",
            project.project.id,
            intent.id,
            worker.name,
            result.returncode,
            result.timed_out,
            conclude_ms,
            preview(result.stdout),
            preview(result.stderr),
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    try:
        model_output = read_result_file(container_manager, container_name, result_file)
        if model_output is None:
            model_output = driver.extract_response_text(result.stdout, result.stderr)
        payload = parse_json_output(model_output)
        kind, data = validate_bootstrap_execute_payload(payload)
    except Exception as exc:
        LOG.warning(
            "bootstrap conclude parse failed project=%s intent=%s worker=%s error=%s conclude_ms=%s stdout_preview=%s stderr_preview=%s",
            project.project.id,
            intent.id,
            worker.name,
            exc,
            conclude_ms,
            preview(result.stdout),
            preview(result.stderr),
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "failed"
    if kind == "rejected":
        LOG.warning(
            "bootstrap conclude rejected project=%s intent=%s worker=%s conclude_ms=%s stdout_preview=%s",
            project.project.id,
            intent.id,
            worker.name,
            conclude_ms,
            preview(result.stdout),
        )
        best_effort_release(client, project.project.id, intent.id, worker.name)
        return "rejected"
    assert data is not None
    if kind == "complete":
        return _write_bootstrap_complete_result(
            client,
            project.project.id,
            intent.id,
            worker.name,
            data["fact_description"],
            data["complete_description"],
            data.get("attack_path", []),
            source="bootstrap_conclude",
            phase_ms=conclude_ms,
        )
    return _write_bootstrap_fact_result(
        client,
        project.project.id,
        intent.id,
        worker.name,
        data["fact_description"],
        data.get("attack_path", []),
        source="bootstrap_conclude",
        phase_ms=conclude_ms,
    )


def _bootstrap_prompt_replacements(project: ProjectDetail) -> dict[str, str]:
    facts = {fact.id: fact.description for fact in project.facts}
    hints = [
        {
            "id": hint.id,
            "content": hint.content,
            "creator": hint.creator,
            "created_at": hint.created_at,
        }
        for hint in project.hints
    ]
    return {
        "origin": facts.get("origin", ""),
        "goal": facts.get("goal", ""),
        "hints": format_hints(hints),
    }


def _write_bootstrap_complete_result(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    fact_description: str,
    complete_description: str,
    attack_path: list[dict[str, str]],
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
) -> str:
    path_steps = _bootstrap_attack_path_descriptions(attack_path, fact_description)
    conclude = write_conclude_result_with_fact_id(
        client,
        project_id,
        intent_id,
        worker_name,
        path_steps[0],
        source=source,
        phase_ms=phase_ms,
        total_ms=total_ms,
    )
    if conclude.status != "success":
        return "failed"
    if conclude.fact_id is None:
        LOG.warning(
            "bootstrap complete deferred because conclude response omitted fact id project=%s intent=%s worker=%s source=%s",
            project_id,
            intent_id,
            worker_name,
            source,
        )
        return "success"

    final_fact_id = _write_remaining_bootstrap_path(
        client,
        project_id,
        conclude.fact_id,
        worker_name,
        path_steps[1:],
        source=source,
    )

    response = client.complete(project_id, [final_fact_id], complete_description, worker_name)
    if response.status_code in (403, 409):
        LOG.info(
            "bootstrap complete deferred project=%s intent=%s worker=%s source=%s status=%s fact_id=%s",
            project_id,
            intent_id,
            worker_name,
            source,
            response.status_code,
            conclude.fact_id,
        )
        return "success"
    if not response.ok:
        LOG.warning(
            "bootstrap complete write failed project=%s intent=%s worker=%s source=%s fact_id=%s status=%s body=%s",
            project_id,
            intent_id,
            worker_name,
            source,
            final_fact_id,
            response.status_code,
            response.text,
        )
        return "success"
    if total_ms is None:
        LOG.info(
            "bootstrap completed project=%s intent=%s worker=%s source=%s from=%s phase_ms=%s",
            project_id,
            intent_id,
            worker_name,
            source,
            [final_fact_id],
            phase_ms,
        )
    else:
        LOG.info(
            "bootstrap completed project=%s intent=%s worker=%s source=%s from=%s phase_ms=%s total_ms=%s",
            project_id,
            intent_id,
            worker_name,
            source,
            [final_fact_id],
            phase_ms,
            total_ms,
        )
    return "success"


def _write_bootstrap_fact_result(
    client: CairnClient,
    project_id: str,
    intent_id: str,
    worker_name: str,
    fact_description: str,
    attack_path: list[dict[str, str]],
    *,
    source: str,
    phase_ms: int,
    total_ms: int | None = None,
) -> str:
    path_steps = _bootstrap_attack_path_descriptions(attack_path, fact_description)
    conclude = write_conclude_result_with_fact_id(
        client,
        project_id,
        intent_id,
        worker_name,
        path_steps[0],
        source=source,
        phase_ms=phase_ms,
        total_ms=total_ms,
    )
    if conclude.status != "success":
        return "failed"
    if conclude.fact_id is not None:
        _write_remaining_bootstrap_path(
            client,
            project_id,
            conclude.fact_id,
            worker_name,
            path_steps[1:],
            source=source,
        )
    return "success"


def _write_remaining_bootstrap_path(
    client: CairnClient,
    project_id: str,
    previous_fact_id: str,
    worker_name: str,
    step_descriptions: list[str],
    *,
    source: str,
) -> str:
    current_fact_id = previous_fact_id
    for index, description in enumerate(step_descriptions, start=2):
        create = client.create_intent(
            project_id,
            [current_fact_id],
            f"攻击路径步骤 {index}",
            worker_name,
        )
        if not create.ok or not isinstance(create.data, dict):
            LOG.warning(
                "bootstrap attack path intent create failed project=%s step=%s worker=%s source=%s from=%s status=%s body=%s",
                project_id,
                index,
                worker_name,
                source,
                current_fact_id,
                create.status_code,
                create.text,
            )
            return current_fact_id
        intent_id = create.data.get("id")
        if not isinstance(intent_id, str) or not intent_id:
            LOG.warning(
                "bootstrap attack path intent create omitted id project=%s step=%s worker=%s source=%s data=%s",
                project_id,
                index,
                worker_name,
                source,
                create.data,
            )
            return current_fact_id
        conclude = write_conclude_result_with_fact_id(
            client,
            project_id,
            intent_id,
            worker_name,
            description,
            source=f"{source}_attack_path",
            phase_ms=0,
        )
        if conclude.status != "success" or conclude.fact_id is None:
            LOG.warning(
                "bootstrap attack path conclude failed project=%s step=%s intent=%s worker=%s source=%s",
                project_id,
                index,
                intent_id,
                worker_name,
                source,
            )
            return current_fact_id
        current_fact_id = conclude.fact_id
    return current_fact_id


def _bootstrap_attack_path_descriptions(attack_path: list[dict[str, str]], fact_description: str) -> list[str]:
    descriptions = [_format_attack_path_step(step) for step in attack_path]
    fact_description = fact_description.strip()
    if not descriptions:
        return [fact_description]
    if not _is_duplicate_path_summary(fact_description, descriptions[-1]):
        descriptions.append(fact_description)
    return descriptions


def _format_attack_path_step(step: dict[str, str]) -> str:
    title = step.get("title", "").strip()
    description = step.get("description", "").strip()
    if not title:
        return description
    if description.startswith(title):
        return description
    return f"{title}：{description}"


def _is_duplicate_path_summary(summary: str, last_step: str) -> bool:
    left = " ".join(summary.split())
    right = " ".join(last_step.split())
    if not left or not right:
        return False
    return left == right or left in right or right in left
