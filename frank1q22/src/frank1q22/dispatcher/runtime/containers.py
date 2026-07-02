from __future__ import annotations

import io
import logging
import os
from pathlib import Path
from pathlib import PurePosixPath
import tarfile
import threading
import uuid

import docker
from docker.errors import APIError, DockerException, NotFound
from docker.models.containers import Container

from frank1q22.dispatcher.config import ContainerConfig
from frank1q22.dispatcher.runtime.process import LocalManagedProcess, ManagedProcess

LOG = logging.getLogger(__name__)


class ContainerManager:
    _PREFIX = "frank1q22-dispatch-"
    _STARTUP_PREFIX = "frank1q22-startup-healthcheck-"
    _TASK_PREFIX = "frank1q22-task-"

    def __init__(self, config: ContainerConfig):
        self._config = config
        self._local = config.mode == "local"
        self._per_task = bool(getattr(config, "per_task", False)) and not self._local
        self._client = None if self._local else docker.from_env()
        self._local_workdir = Path(config.local_workdir).resolve()
        self._ensure_running_locks: dict[str, threading.Lock] = {}
        self._ensure_running_locks_guard = threading.Lock()
        self._image_checked = False

    def close(self) -> None:
        if self._client is not None:
            self._client.close()

    def _run_kwargs(self) -> dict:
        """Assemble docker run kwargs, including optional isolation hardening.

        Only non-empty hardening options are passed so existing deployments that
        do not configure them keep their current behavior.
        """
        kwargs: dict = {
            "detach": True,
            "network_mode": self._config.network_mode,
            "cap_add": self._config.cap_add or None,
        }
        if self._config.cap_drop:
            kwargs["cap_drop"] = self._config.cap_drop
        if self._config.security_opt:
            kwargs["security_opt"] = self._config.security_opt
        if self._config.read_only:
            kwargs["read_only"] = True
        if self._config.mem_limit:
            kwargs["mem_limit"] = self._config.mem_limit
        if self._config.pids_limit:
            kwargs["pids_limit"] = self._config.pids_limit
        return kwargs

    def container_name(self, project_id: str) -> str:
        sanitized = project_id.replace("/", "-")
        return f"{self._PREFIX}{sanitized}"

    @property
    def per_task(self) -> bool:
        return self._per_task

    def acquire_container(self, project_id: str, task_id: str) -> str:
        """Return the container a task should use.

        In per-task mode this creates a fresh ephemeral container scoped to the
        task; otherwise it falls back to the shared per-project container.
        """
        if self._per_task:
            return self._create_task_container(project_id, task_id)
        return self.ensure_running(project_id)

    def release_container(self, container_name: str) -> None:
        """Tear down an ephemeral task container; no-op for shared containers."""
        if self._per_task and container_name.startswith(self._TASK_PREFIX):
            LOG.info("removing task container container=%s", container_name)
            self.remove_container(container_name)

    def ensure_phase_container(self, project_id: str, container_name: str) -> str:
        """Ensure the container for a follow-up phase (e.g. conclude) is running.

        For an ephemeral task container we keep the same one alive; otherwise we
        re-ensure the shared per-project container.
        """
        if self._per_task and container_name.startswith(self._TASK_PREFIX):
            state = self.inspect_state(container_name)
            if state is not None and state != "running":
                self._start_existing(container_name)
            return container_name
        return self.ensure_running(project_id)

    def _create_task_container(self, project_id: str, task_id: str) -> str:
        self.ensure_image_available()
        sanitized = project_id.replace("/", "-")
        name = f"{self._TASK_PREFIX}{sanitized}-{task_id}"
        LOG.info("creating task container project=%s container=%s image=%s", project_id, name, self._config.image)
        try:
            self._client.containers.run(
                self._config.image,
                ["sleep", "infinity"],
                name=name,
                **self._run_kwargs(),
            )
        except APIError as exc:
            if not self._is_name_conflict(exc):
                raise RuntimeError(f"failed to create task container {name}: {exc}") from exc
            LOG.info("task container name conflict, reusing container=%s", name)
            if self.inspect_state(name) != "running":
                self._start_existing(name)
        except DockerException as exc:
            raise RuntimeError(f"failed to create task container {name}: {exc}") from exc
        return name

    def ensure_running(self, project_id: str) -> str:
        name = self.container_name(project_id)
        with self._ensure_running_lock(name):
            return self._ensure_running_locked(project_id, name)

    def _ensure_running_locked(self, project_id: str, name: str) -> str:
        if self._local:
            workdir = self._local_project_dir(project_id)
            workdir.mkdir(parents=True, exist_ok=True)
            LOG.debug("local workspace ready project=%s path=%s", project_id, workdir)
            return name
        self.ensure_image_available()
        state = self.inspect_state(name)
        if state == "running":
            LOG.debug("container already running project=%s container=%s", project_id, name)
            return name
        if state is not None:
            LOG.info("starting existing container project=%s container=%s state=%s", project_id, name, state)
            self._start_existing(name)
            return name
        LOG.info("creating container project=%s container=%s image=%s", project_id, name, self._config.image)
        try:
            self._client.containers.run(
                self._config.image,
                ["sleep", "infinity"],
                name=name,
                **self._run_kwargs(),
            )
            LOG.info("created container project=%s container=%s", project_id, name)
            return name
        except APIError as exc:
            if not self._is_name_conflict(exc):
                raise RuntimeError(f"failed to create container {name}: {exc}") from exc
        LOG.info("container name conflict, reusing existing container project=%s container=%s", project_id, name)
        state = self.inspect_state(name)
        if state == "running":
            return name
        if state is not None:
            LOG.info("starting conflicted existing container project=%s container=%s state=%s", project_id, name, state)
            self._start_existing(name)
            return name
        raise RuntimeError(f"failed to create container {name}")

    def _ensure_running_lock(self, name: str) -> threading.Lock:
        with self._ensure_running_locks_guard:
            lock = self._ensure_running_locks.get(name)
            if lock is None:
                lock = threading.Lock()
                self._ensure_running_locks[name] = lock
            return lock

    def create_startup_container(self) -> str:
        name = f"{self._STARTUP_PREFIX}{uuid.uuid4().hex[:12]}"
        if self._local:
            self._local_project_dir(name).mkdir(parents=True, exist_ok=True)
            return name
        self.ensure_image_available()
        LOG.debug("creating startup healthcheck container container=%s image=%s", name, self._config.image)
        try:
            self._client.containers.run(
                self._config.image,
                ["sleep", "infinity"],
                name=name,
                **self._run_kwargs(),
            )
        except DockerException as exc:
            raise RuntimeError(f"failed to create startup container {name}: {exc}") from exc
        return name

    def ensure_image_available(self) -> None:
        if self._local or self._image_checked:
            return
        assert self._client is not None
        try:
            self._client.images.get(self._config.image)
        except NotFound as exc:
            raise RuntimeError(
                "Docker worker image not found: "
                f"{self._config.image}. Build the project worker image with "
                "`docker build -t cyberagent-ctf-worker:latest container` "
                "or set CYBERAGENT_WORKER_IMAGE to an existing local image."
            ) from exc
        except DockerException as exc:
            raise RuntimeError(f"failed to inspect Docker worker image {self._config.image}: {exc}") from exc
        self._image_checked = True

    def inspect_state(self, name: str) -> str | None:
        if self._local:
            return "running" if self._local_project_dir(name).exists() else None
        container = self._get_container(name)
        if container is None:
            return None
        try:
            container.reload()
        except DockerException as exc:
            raise RuntimeError(f"failed to inspect container {name}: {exc}") from exc
        state = container.attrs.get("State", {}).get("Status")
        return str(state) if state else None

    def cleanup_completed(self, project_id: str) -> bool:
        if self._local:
            return True
        name = self.container_name(project_id)
        state = self.inspect_state(name)
        if state is None:
            return True
        container = self._require_container(name)
        if self._config.completed_action == "remove":
            LOG.info("removing completed project container project=%s container=%s", project_id, name)
            try:
                container.remove(force=True)
            except NotFound:
                return True
            except DockerException as exc:
                LOG.warning("failed to remove container=%s error=%s", name, exc)
                return False
            return self.inspect_state(name) is None
        elif state == "running":
            LOG.info("stopping completed project container project=%s container=%s", project_id, name)
            try:
                container.stop(timeout=1)
            except NotFound:
                return True
            except DockerException as exc:
                LOG.warning("failed to stop container=%s error=%s", name, exc)
                return False
            return self.inspect_state(name) != "running"
        return True

    def cleanup_stopped(self, project_id: str) -> bool:
        if self._local:
            return True
        name = self.container_name(project_id)
        state = self.inspect_state(name)
        if state != "running":
            return True
        LOG.info("stopping stopped project container project=%s container=%s", project_id, name)
        container = self._require_container(name)
        try:
            container.stop(timeout=1)
        except NotFound:
            return True
        except DockerException as exc:
            LOG.warning("failed to stop stopped project container=%s error=%s", name, exc)
            return False
        return self.inspect_state(name) != "running"

    def cleanup_orphan(self, name: str) -> bool:
        if self._local:
            return True
        state = self.inspect_state(name)
        if state is None:
            return True
        LOG.info("removing orphan project container container=%s state=%s", name, state)
        container = self._require_container(name)
        try:
            container.remove(force=True)
        except NotFound:
            return True
        except DockerException as exc:
            LOG.warning("failed to remove orphan container=%s error=%s", name, exc)
            return False
        return self.inspect_state(name) is None

    def managed_container_names(self) -> list[str]:
        if self._local:
            return []
        assert self._client is not None
        try:
            containers = self._client.containers.list(all=True)
        except DockerException as exc:
            LOG.warning("failed to list managed containers error=%s", exc)
            return []
        return sorted(
            container.name
            for container in containers
            if container.name.startswith(self._PREFIX) or container.name.startswith(self._TASK_PREFIX)
        )

    def needs_completed_cleanup(self, project_id: str) -> bool:
        if self._local:
            return False
        name = self.container_name(project_id)
        state = self.inspect_state(name)
        if state is None:
            return False
        if self._config.completed_action == "remove":
            return True
        return state == "running"

    def needs_orphan_cleanup(self, name: str) -> bool:
        if self._local:
            return False
        return self.inspect_state(name) is not None

    def needs_stopped_cleanup(self, project_id: str) -> bool:
        if self._local:
            return False
        return self.inspect_state(self.container_name(project_id)) == "running"

    def build_exec_process(
        self,
        container_name: str,
        env: dict[str, str],
        command: list[str],
        timeout_seconds: int | None = None,
        kill_after_seconds: int = 5,
    ) -> ManagedProcess | LocalManagedProcess:
        if self._local:
            return LocalManagedProcess(command, env, str(self._local_project_dir(container_name)))
        container = self._require_container(container_name)
        argv: list[str] = []
        if timeout_seconds is not None:
            argv.extend(
                [
                    "timeout",
                    "-k",
                    f"{kill_after_seconds}s",
                    f"{timeout_seconds}s",
                ]
            )
        argv.extend(command)
        return ManagedProcess(container, argv, env)

    def write_text_file(self, container_name: str, path: str, content: str) -> str:
        if self._local:
            target = self._local_file_path(container_name, path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            return str(target)
        archive_path, archive = self._text_file_archive(path, content)
        container = self._require_container(container_name)
        try:
            ok = container.put_archive(archive_path, archive)
        except DockerException as exc:
            raise RuntimeError(f"failed to write container file {path}: {exc}") from exc
        if not ok:
            raise RuntimeError(f"failed to write container file {path}")
        return path

    def read_text_file(self, container_name: str, path: str, *, max_bytes: int = 1_048_576) -> str | None:
        """Best-effort read of a UTF-8 text file from the worker.

        Returns ``None`` when the file is absent or cannot be read so callers can
        fall back to parsing process stdout. Never raises for a missing file.
        """
        if self._local:
            try:
                target = self._local_file_path(container_name, path)
            except ValueError:
                return None
            try:
                data = target.read_bytes()
            except (FileNotFoundError, IsADirectoryError, OSError):
                return None
            return data[:max_bytes].decode("utf-8", errors="replace")
        container = self._get_container(container_name)
        if container is None:
            return None
        try:
            exit_code, output = container.exec_run(["cat", path], demux=False)
        except DockerException as exc:
            LOG.debug("read_text_file exec failed container=%s path=%s error=%s", container_name, path, exc)
            return None
        if exit_code != 0 or output is None:
            return None
        if isinstance(output, tuple):
            output = output[0] or b""
        return bytes(output)[:max_bytes].decode("utf-8", errors="replace")

    def remove_container(self, name: str, *, force: bool = True) -> None:
        if self._local:
            return
        container = self._get_container(name)
        if container is None:
            return
        try:
            container.remove(force=force)
        except NotFound:
            return
        except DockerException as exc:
            LOG.warning("failed to remove container=%s error=%s", name, exc)

    def _start_existing(self, name: str) -> None:
        LOG.debug("starting container=%s", name)
        container = self._require_container(name)
        try:
            container.start()
            return
        except DockerException as exc:
            if self.inspect_state(name) == "running":
                return
            raise RuntimeError(f"failed to start container {name}: {exc}") from exc

    def _get_container(self, name: str) -> Container | None:
        assert self._client is not None
        try:
            return self._client.containers.get(name)
        except NotFound:
            return None
        except DockerException as exc:
            raise RuntimeError(f"failed to get container {name}: {exc}") from exc

    def _require_container(self, name: str) -> Container:
        container = self._get_container(name)
        if container is None:
            raise RuntimeError(f"container not found: {name}")
        return container

    def _local_project_dir(self, project_id_or_container_name: str) -> Path:
        name = project_id_or_container_name
        prefix = self._PREFIX
        if name.startswith(prefix):
            name = name[len(prefix):]
        safe = name.replace("/", "-").replace("\\", "-")
        return self._local_workdir / safe

    def _local_file_path(self, container_name: str, path: str) -> Path:
        target = PurePosixPath(path)
        if not target.is_absolute() or target.name in ("", ".", ".."):
            raise ValueError(f"container file path must be absolute: {path}")
        parts = target.parts[1:]
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise ValueError(f"invalid container file path: {path}")
        return self._local_project_dir(container_name).joinpath(*parts)

    @staticmethod
    def _is_name_conflict(exc: APIError) -> bool:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        explanation = str(getattr(exc, "explanation", "") or exc)
        return status_code == 409 or "is already in use" in explanation

    @staticmethod
    def _text_file_archive(path: str, content: str) -> tuple[str, bytes]:
        target = PurePosixPath(path)
        if not target.is_absolute() or target.name in ("", ".", ".."):
            raise ValueError(f"container file path must be absolute: {path}")
        parts = target.parts[1:]
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise ValueError(f"invalid container file path: {path}")
        if len(parts) == 1:
            archive_path = "/"
            archive_parts = parts
        else:
            archive_path = f"/{parts[0]}"
            archive_parts = parts[1:]

        payload = content.encode("utf-8")
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as archive:
            parent = ""
            for part in archive_parts[:-1]:
                parent = f"{parent}/{part}" if parent else part
                info = tarfile.TarInfo(parent)
                info.type = tarfile.DIRTYPE
                info.mode = 0o755
                archive.addfile(info)

            file_name = "/".join(archive_parts)
            info = tarfile.TarInfo(file_name)
            info.size = len(payload)
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(payload))
        return archive_path, stream.getvalue()
