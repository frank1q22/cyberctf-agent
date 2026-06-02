from __future__ import annotations

from frank1q22.dispatcher.config import WorkerConfig
from frank1q22.dispatcher.workers.adapters._curl import build_verbose_curl_healthcheck, expand_env, render_curl_command
from frank1q22.dispatcher.workers.base import DriverResult, RegexSessionDriver


class CodexDriver(RegexSessionDriver):
    type_name = "codex"

    def build_healthcheck(self, worker: WorkerConfig) -> list[str]:
        return [
            "curl",
            "-sS",
            "--fail",
            "-o",
            "/dev/null",
            self._healthcheck_url(worker),
            *self._healthcheck_headers(worker),
            "-d",
            self._healthcheck_payload(worker),
        ]

    def build_startup_healthcheck(self, worker: WorkerConfig) -> list[str]:
        return build_verbose_curl_healthcheck(
            self._healthcheck_url(worker),
            headers=self._healthcheck_headers(worker),
            payload=self._healthcheck_payload(worker),
        )

    def describe_startup_healthcheck(self, worker: WorkerConfig) -> str:
        return render_curl_command(
            self._healthcheck_url(worker),
            headers=[
                "-H",
                expand_env("Authorization: Bearer $OPENAI_API_KEY"),
                "-H",
                "content-type: application/json",
            ],
            payload=self._healthcheck_payload(worker),
        )

    def build_execute(self, worker: WorkerConfig, prompt: str, session: str | None) -> DriverResult:
        env = worker.env
        return DriverResult(
            argv=[
                "codex",
                "exec",
                "--dangerously-bypass-approvals-and-sandbox",
                "--skip-git-repo-check",
                "--model",
                env["CODEX_MODEL"],
                "-c",
                'model_provider="frank1q22"',
                "-c",
                'model_providers.frank1q22.name="frank1q22"',
                "-c",
                f'model_providers.frank1q22.wire_api="{self._wire_api(worker)}"',
                "-c",
                'model_reasoning_effort="high"',
                "-c",
                f'model_providers.frank1q22.base_url="{env["CODEX_BASE_URL"]}"',
                "-c",
                'model_providers.frank1q22.env_key="OPENAI_API_KEY"',
                "--",
                prompt,
            ]
        )

    def build_conclude(self, worker: WorkerConfig, prompt: str, session: str) -> list[str]:
        env = worker.env
        return [
            "codex",
            "exec",
            "resume",
            session,
            "--dangerously-bypass-approvals-and-sandbox",
            "--skip-git-repo-check",
            "--model",
            env["CODEX_MODEL"],
            "-c",
            'model_provider="frank1q22"',
            "-c",
            'model_providers.frank1q22.name="frank1q22"',
            "-c",
            f'model_providers.frank1q22.wire_api="{self._wire_api(worker)}"',
            "-c",
            'model_reasoning_effort="high"',
            "-c",
            f'model_providers.frank1q22.base_url="{env["CODEX_BASE_URL"]}"',
            "-c",
            'model_providers.frank1q22.env_key="OPENAI_API_KEY"',
            "--",
            prompt,
        ]

    @staticmethod
    def _healthcheck_url(worker: WorkerConfig) -> str:
        base_url = worker.env["CODEX_BASE_URL"].rstrip("/")
        path = worker.env.get("CODEX_HEALTHCHECK_PATH")
        if path:
            return f"{base_url}/{path.lstrip('/')}"
        if CodexDriver._wire_api(worker) in {"chat", "chat_completions", "chat/completions"}:
            return f"{base_url}/chat/completions"
        return f"{base_url}/responses"

    @staticmethod
    def _healthcheck_headers(worker: WorkerConfig) -> list[str]:
        return [
            "-H",
            f"Authorization: Bearer {worker.env['OPENAI_API_KEY']}",
            "-H",
            "content-type: application/json",
        ]

    @staticmethod
    def _healthcheck_payload(worker: WorkerConfig) -> str:
        model = worker.env["CODEX_MODEL"]
        if CodexDriver._wire_api(worker) in {"chat", "chat_completions", "chat/completions"}:
            return (
                '{"messages":[{"content":"ping","role":"user"}],'
                '"model":"'
                + model
                + '","max_tokens":10}'
            )
        return '{"input":[{"content":"ping","role":"user"}],"model":"' + model + '","stream":false}'

    @staticmethod
    def _wire_api(worker: WorkerConfig) -> str:
        return worker.env.get("CODEX_WIRE_API") or "responses"
